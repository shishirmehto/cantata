"""Live on a ChatGPT text model, such as GPT-6.1 Terra, through the user's own Codex CLI.

CodexTurns is the TextTurns (transcript.py) for the Codex app-server. The Mac hears and
transcribes; each request goes to Codex as the newest screen plus text, and the Live tools are
Codex dynamic tools. Each tool result goes back with the screen after it, and speech held while
the turn ran rides along as text. Speech never steers or interrupts a turn: the transcript core
holds it until the next tool boundary.

Bounded context. Requests share one Codex thread until the thread's token total (every call's
tokens, summed) passes `budget`. The next request then starts a new thread, whose first message
recaps the earlier requests in text, with no screenshots. warm() starts that thread while the
user is still speaking.

Codex runs locked down exactly as for the `chatgpt:` planner (providers/chatgpt.py). A thread
item outside ALLOWED_ITEMS, a tool Cantata did not offer, or any other request from Codex stops
the turn with an error.

Specs: `chatgpt-text-live:<model>` always takes this path. `chatgpt-live:<model>` takes it for
every model that Codex's model list does not say can hear audio (astra.create).
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any, AsyncIterator, Sequence

from ..providers.base import ProviderError
from ..providers.chatgpt import (
    ALLOWED_ITEMS,
    INSTALL_HINT,
    SIGN_IN_HINT,
    ChatGPTProvider,
    CodexClient,
    find_codex,
    launch_argv,
    shared_client,
)
from ..types import Frame, ToolSpec
from .agent import STOPPED
from .astra import failure, tool_spec
from .base import LiveEvent, Usage, log
from .transcript import ANSWER_WAIT_S, TranscriptLiveBackend, recap, remember, transcript_backend

VENDOR = "chatgpt-text-live"
DEFAULT_MODEL = "gpt-6.1-terra"
# A thread serves requests until its token total passes this. The total sums every call, and each
# call resends the whole thread, so it grows faster than the thread. Estimated, not measured yet
# (the `tokens:` log lines measure it): a 1280x800 frame is about 1.1k tokens and the prompt and
# tools about 1k, so a request with three tool calls (four calls) totals about 20k in a new thread,
# and the next request about 40k more. A thread so serves about two requests: a follow-up ("then
# the second one") still sees the request before it, and no call resends older screenshots.
TOKEN_BUDGET = 40_000
# The most tool calls one request may make. ProviderTurns stops a request after 8 model steps, each of
# which may carry several calls; Codex mostly makes one call per model call, so 12 is about the same
# amount of work. Each call adds a screenshot to the thread and every later call resends it, so a
# request's tokens grow with the square of its calls: at the estimates above, 12 calls in a new
# thread total about 110k tokens, most of them cached. Past the cap Cantata stops the request.
MAX_CALLS = 12
# An utterance ends after this much quiet. Shorter splits a request at a pause mid-sentence; the
# first part then reaches the model alone and can act on half a request (held speech only reaches
# it at the next tool boundary). Longer delays every instant command ("next tab") by the
# difference. 700 ms is what Astra waits, so a request ends at the same point on either path.
SILENCE_MS = 700

PREAMBLE = (
    "You are running inside Cantata through the Codex CLI, as its Live mode. Use only the tools listed here. "
    "After each tool call you get its result and a fresh screenshot: look at it before the next call. "
    "End your turn when the request is done or you need the user.\n\n"
)
SAID_MORE = (
    "The user said more while you worked (transcribed on the Mac). It may add to, correct, or cancel the request:"
)
STOPPED_REPLY = {"success": False, "contentItems": [{"type": "inputText", "text": "Stopped: this turn is no longer running."}]}  # fmt: skip
WAKE: dict = {}  # put on a thread's queue so its turn sees that the user stopped it
CAPPED = "Cantata stopped this request after {n} steps, the most one request may take. Say what to do next."
SIGNED_OUT = f"The Codex CLI is not signed in, so Live cannot answer. {SIGN_IN_HINT}"


@dataclass
class CodexThread:
    """One Codex thread Live sends requests to."""

    id: str
    model: str  # the model Codex says serves it
    queue: asyncio.Queue  # its notifications and requests (CodexClient.subscribe)
    tokens: int = 0  # ThreadTokenUsage.total.totalTokens: every call so far, summed
    requests: int = 0
    clean: bool = True  # every turn on it completed; a stopped or failed turn retires it
    backlog: list = field(default_factory=list)  # what it sent between turns, oldest first (_settle)


class CodexTurns:
    """TextTurns over the Codex app-server. See the module docstring."""

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        *,
        name: str = "",
        codex_bin: str | None = None,
        workdir: str | None = None,
        effort: str = "low",
        budget: int = TOKEN_BUDGET,
        max_calls: int = MAX_CALLS,
        argv: list[str] | None = None,
        client: CodexClient | None = None,
    ):
        self.model = model or DEFAULT_MODEL
        self.name = name or f"{VENDOR}:{self.model}"
        self.codex_bin = codex_bin
        self.workdir = workdir
        self.effort = effort
        self.budget = budget  # 0: a new thread for every request
        self.max_calls = max_calls
        self._argv = argv
        self.client = client
        self.served_model = ""
        self.running = False  # a model turn runs
        self.thread_ids: list[str] = []  # every thread used, oldest first
        self.history: list[tuple[str, str]] = []  # (request, outcome), for the recap in a new thread
        self._params: dict[str, Any] = {}  # thread/start, the same for every thread
        self._tools: set[str] = set()
        self._thread: CodexThread | None = None
        self._next: asyncio.Task[CodexThread] | None = None  # the next thread, started by warm()
        self._requests = 0
        self._calls = 0
        self._pending: dict[str, dict] = {}  # call_id -> the item/tool/call request it answers
        self._notes: list[str] = []  # what the user said while the running request ran
        self._stopped = False  # the user stopped one of the running request's tools

    # ------------------------------------------------------------- lifecycle
    async def open(self, system: str, tools: Sequence[ToolSpec]) -> None:
        if self.client is None:
            if self._argv is None:
                if not self.codex_bin:
                    raise ProviderError(INSTALL_HINT)
                self._argv = await asyncio.to_thread(launch_argv, self.codex_bin)
            if self.workdir:
                Path(self.workdir).mkdir(mode=0o700, parents=True, exist_ok=True)
            self.client = await shared_client(self._argv, self.workdir)
        if not self.client.account and not await self.client.read_account():
            raise ProviderError(f"the Codex CLI is not signed in. {SIGN_IN_HINT}")
        self._tools = {t.name for t in tools}
        self._params = {
            "baseInstructions": PREAMBLE + system,
            "sandbox": "read-only",
            "approvalPolicy": "never",
            "ephemeral": True,
            "dynamicTools": [tool_spec(t) for t in tools],
            "config": {"web_search": "disabled"},
            "serviceName": "cantata",
            "model": self.model,
        }
        if self.workdir:
            self._params["cwd"] = self.workdir
        self._thread = await self._start_thread()
        self.served_model = self._thread.model

    async def warm(self) -> None:
        """Start the next request's thread now when it needs a new one. A thread is all it starts."""
        if self.client is None:
            return
        if self._thread is not None and not self.running:  # a running turn reads the queue itself
            self._settle(self._thread)
        if self._rotates():
            self._starting()

    async def close(self) -> None:
        for req in self._pending.values():
            await self.client.reply(req, STOPPED_REPLY)  # type: ignore[union-attr]
        self._pending.clear()
        task, self._next = self._next, None
        if task is not None:  # left to finish: Codex creates the thread whether or not Live waits for it
            task.add_done_callback(self._retire_started)
        thread, self._thread = self._thread, None
        if thread is not None:
            self._retire(thread)

    # ----------------------------------------------------------------- turns
    async def turn(self, text: str, frame: Frame | None) -> AsyncIterator[LiveEvent]:
        if frame is None:
            raise ProviderError("no screen frame yet: Live needs Screen Recording to see the screen")
        if self.client is None:
            raise ProviderError("Live on ChatGPT is not connected")
        if self.client.closed and self._argv is not None and not await self._restart():
            log("request not sent: the Codex CLI is not signed in")
            yield LiveEvent("error", name="notice", text=SIGNED_OUT)  # the user is told, each request
            return
        self._requests += 1
        request = self._requests
        steps: list[str] = []
        said: list[str] = []
        notes = self._notes = []
        outcome = "not finished"
        thread: CodexThread | None = None
        starting: asyncio.Future | None = None  # the turn/start request
        turn_id = ""
        finished = False  # Codex completed the turn: nothing to interrupt
        self._stopped = False
        self.running = True
        try:
            if self._thread is not None:  # first what it sent after its last turn: the newest token total
                for ev in await self._catch_up(self._thread):
                    yield ev
            thread = await self._take_thread()
            if thread.model and thread.model != self.served_model:
                self.served_model = thread.model
                yield LiveEvent("model", text=thread.model)
            items = [
                {"type": "image", "url": frame.data_url()},
                {"type": "text", "text": self._message(request, text, thread), "text_elements": []},
            ]
            params: dict[str, Any] = {"threadId": thread.id, "input": items}
            if self.effort:
                params["effort"] = self.effort
            # Shielded: Stop while Codex starts the turn still learns its id, to interrupt it (finally).
            starting = asyncio.ensure_future(self.client.request("turn/start", params))
            turn_id = turn_id_of(await asyncio.shield(starting))
            if not turn_id:
                raise ProviderError("Codex turn/start returned no turn id")
            thread.requests += 1
            while True:
                if not self._pending:
                    msg = await thread.queue.get()
                else:  # Codex waits for a tool's answer: bounded, as in ProviderTurns
                    try:
                        msg = await asyncio.wait_for(thread.queue.get(), ANSWER_WAIT_S)
                    except TimeoutError:
                        tool = (next(iter(self._pending.values())).get("params") or {}).get("tool")
                        raise ProviderError(f"no result for {tool} in {ANSWER_WAIT_S:.0f} s") from None
                if msg is None:
                    raise ProviderError("the Codex CLI stopped mid-turn")
                method = msg.get("method")
                params = msg.get("params") or {}
                if method == "thread/tokenUsage/updated":  # the thread's total, also from a turn that ended
                    if (usage := self._usage(thread, params)) is not None:
                        yield usage
                    continue
                if (refused := await self._refuse(msg)) is not None:
                    if (other := turn_of(msg)) not in ("", turn_id):  # the turn doing it stops too
                        fire(self.client, "turn/interrupt", {"threadId": thread.id, "turnId": other})
                    raise refused
                if self._stopped:  # the request ends here, as in ProviderTurns: nothing more acts
                    if method == "item/tool/call":
                        await self.client.reply(msg, STOPPED_REPLY)
                    outcome = STOPPED
                    return
                if turn_of(msg) not in ("", turn_id):  # from an earlier turn: never acted on
                    if method == "item/tool/call":
                        await self.client.reply(msg, STOPPED_REPLY)
                    continue
                if "id" in msg:  # a call of an offered tool: _refuse denied every other request
                    tool = params.get("tool")
                    if len(steps) >= self.max_calls:  # stop the request: tell the model, then the user
                        await self.client.reply(msg, capped_reply(self.max_calls))
                        outcome = f"stopped after {self.max_calls} tool calls"
                        log(f"request {request}: {outcome}")
                        yield LiveEvent("error", name="notice", text=CAPPED.format(n=self.max_calls))
                        return
                    self._calls += 1
                    call_id = f"codex_{self._calls}"
                    self._pending[call_id] = msg
                    args = arguments(params.get("arguments"))
                    steps.append(f"{tool} {json.dumps(args, ensure_ascii=False)}")
                    yield LiveEvent("tool_call", call_id=call_id, name=tool, args=args)
                elif method == "item/agentMessage/delta":
                    said.append(str(params.get("delta") or ""))
                    yield LiveEvent("transcript_out", text=said[-1])
                elif method == "model/rerouted" and (to := str(params.get("toModel") or "")):
                    log(f"Codex rerouted the turn from {str(params.get('fromModel') or '?')[:60]} to {to[:60]}")
                    thread.model = self.served_model = to
                    yield LiveEvent("model", text=to)
                elif method == "error" and not params.get("willRetry"):
                    raise failure("Codex error", params.get("error"))
                elif method == "turn/completed":
                    finished = True
                    t = params.get("turn") or {}
                    if t.get("status") == "failed":
                        raise failure("Codex turn failed", t.get("error"))
                    outcome = str(t.get("status") or "completed")
                    return
        except (asyncio.CancelledError, GeneratorExit):
            outcome = STOPPED  # the backend ends a turn early only for Stop or close
            raise
        finally:
            self.running = False
            for call_id in [c for c, req in self._pending.items() if turn_of(req) == turn_id]:
                await self.client.reply(self._pending.pop(call_id), STOPPED_REPLY)
            if thread is not None and not finished:  # stopped, failed, Live closed: stop Codex, retire the thread
                thread.clean = False
                if turn_id:
                    fire(self.client, "turn/interrupt", {"threadId": thread.id, "turnId": turn_id})
                elif starting is not None:  # stopped before it read the id Codex gave, or will give
                    starting.add_done_callback(partial(self._interrupt_named, thread.id))
            if "".join(said).strip():
                steps.append(f"wrote {json.dumps(''.join(said).strip()[:100], ensure_ascii=False)}")
            remember(self.history, text, notes, steps, outcome)

    async def tool_result(self, call_id: str, name: str, result: dict, frame: Frame | None, note: str = "") -> None:
        req = self._pending.pop(call_id, None)
        if req is None or self.client is None:
            return
        items = [{"type": "inputText", "text": json.dumps(result, default=str)[:4000]}]
        if note:
            self._notes.append(note)  # a later thread's recap keeps it
            items.append({"type": "inputText", "text": f"{SAID_MORE}\n{note}"})
        if frame is not None:
            items.append({"type": "inputImage", "imageUrl": frame.data_url()})
        if result.get("error") == STOPPED and self._thread is not None:
            # The user stopped this tool (Stop, or took the mouse): end the request. Flagged before
            # the reply goes out, so a call Codex makes once it has the reply is never acted on.
            self._stopped = True
            self._thread.queue.put_nowait(WAKE)
        await self.client.reply(req, {"success": bool(result.get("ok", True)), "contentItems": items})

    def _interrupt_named(self, thread_id: str, starting: asyncio.Future) -> None:
        """turn/start answered after its request ended: interrupt the turn it names."""
        if not starting.cancelled() and starting.exception() is None and (turn_id := turn_id_of(starting.result())):
            fire(self.client, "turn/interrupt", {"threadId": thread_id, "turnId": turn_id})  # type: ignore[arg-type]

    async def _restart(self) -> bool:
        """Codex stopped (it crashed, or was updated): start it again, as the chatgpt: planner does on
        its next step. Its threads went with it, so the next request starts a new one. False when
        it came back signed out: it is kept out of self.client, so the next request asks again."""
        log("the Codex CLI stopped: starting it again")
        if self._next is not None:
            self._next.cancel()
        self._thread = self._next = None
        client = await shared_client(self._argv, self.workdir)  # type: ignore[arg-type]
        if not client.account and not await client.read_account():
            return False
        self.client = client
        return True

    async def _refuse(self, msg: dict) -> ProviderError | None:
        """The error for a message outside what Cantata allows, whatever turn it names, else None.
        A request is denied first. Only a call of an offered Live tool, and items of the kinds
        in ALLOWED_ITEMS, pass."""
        method = msg.get("method")
        params = msg.get("params") or {}
        if "id" in msg:
            tool = params.get("tool")
            if method == "item/tool/call" and tool in self._tools and not params.get("namespace"):
                return None
            await ChatGPTProvider._deny(self.client, msg)  # type: ignore[arg-type]
            return ProviderError(f"Codex asked for {tool or method or 'a tool'}, which Cantata does not allow; the turn was stopped")  # fmt: skip
        if method == "item/started":
            item = params.get("item") or {}
            kind = item.get("type")
            offered = item.get("tool") in self._tools and not item.get("namespace")
            if kind not in ALLOWED_ITEMS or (kind == "dynamicToolCall" and not offered):
                return ProviderError(f"Codex started a {kind} step, which Cantata does not allow; the turn was stopped")  # fmt: skip
        return None

    def _settle(self, thread: CodexThread) -> None:
        """Move what `thread` sent since its last turn into its backlog, taking in each token total
        on the way: Codex may send a turn's total after turn/completed, and whether the next request
        needs a new thread depends on it. Never awaits, so warm() can call it."""
        while not thread.queue.empty():
            msg = thread.queue.get_nowait()
            thread.backlog.append(msg)
            if msg is None:  # Codex stopped
                thread.clean = False
            elif msg.get("method") == "thread/tokenUsage/updated":
                total = ((msg.get("params") or {}).get("tokenUsage") or {}).get("total") or {}
                thread.tokens = max(thread.tokens, number(total.get("totalTokens")))

    async def _catch_up(self, thread: CodexThread) -> list[LiveEvent]:
        """Handle what `thread` sent between turns, before the next request picks its thread: the
        usage to report, a late tool call to answer as stopped, anything outside the allowlist."""
        self._settle(thread)
        late, thread.backlog = thread.backlog, []
        events = []
        for msg in late:
            if not msg:  # Codex stopped, or WAKE
                continue
            if msg.get("method") == "thread/tokenUsage/updated":
                if (usage := self._usage(thread, msg.get("params") or {})) is not None:
                    events.append(usage)
            elif (refused := await self._refuse(msg)) is not None:
                thread.clean = False
                if other := turn_of(msg):
                    fire(self.client, "turn/interrupt", {"threadId": thread.id, "turnId": other})  # type: ignore[arg-type]
                raise refused
            elif msg.get("method") == "item/tool/call":
                await self.client.reply(msg, STOPPED_REPLY)  # type: ignore[union-attr]
        return events

    # --------------------------------------------------------------- threads
    def _rotates(self) -> bool:
        """The next request needs a new thread."""
        t = self._thread
        return t is None or not t.clean or (t.requests > 0 and t.tokens >= self.budget)

    async def _start_thread(self) -> CodexThread:
        started = await self.client.request("thread/start", self._params)  # type: ignore[union-attr]
        thread_id = str(((started or {}).get("thread") or {}).get("id") or "")
        if not thread_id:
            raise ProviderError("Codex thread/start returned no thread id")
        self.thread_ids.append(thread_id)
        model = str((started or {}).get("model") or "")
        return CodexThread(thread_id, model, self.client.subscribe(thread_id))  # type: ignore[union-attr]

    def _starting(self) -> asyncio.Task[CodexThread]:
        """The start of the next thread: the one under way or done, else a new one. One at a time."""
        task = self._next
        if task is None or (task.done() and (task.cancelled() or task.exception() is not None)):
            task = self._next = asyncio.ensure_future(self._start_thread())
            task.add_done_callback(lambda t: t.cancelled() or t.exception())
        return task

    async def _take_thread(self) -> CodexThread:
        """The thread for the next request: the current one, or the next (warm() may have started it)."""
        if not self._rotates():
            return self._thread  # type: ignore[return-value]
        old, self._thread = self._thread, None
        if old is not None:
            self._retire(old)
        # Shielded: a turn stopped while the thread starts leaves the start in _next for the next turn.
        self._thread = await asyncio.shield(self._starting())
        self._next = None
        log(f"thread {len(self.thread_ids)} for request {self._requests}" + (f", after {old.tokens} tokens" if old else ""))  # fmt: skip
        return self._thread

    def _retire_started(self, task: asyncio.Task[CodexThread]) -> None:
        if not task.cancelled() and task.exception() is None:
            self._retire(task.result())

    def _retire(self, thread: CodexThread) -> None:
        if self.client is not None:
            self.client.unsubscribe(thread.id)
            fire(self.client, "thread/unsubscribe", {"threadId": thread.id})  # Codex unloads it

    def _message(self, request: int, text: str, thread: CodexThread) -> str:
        out = [f"Cantata Live, request {request}."]
        if thread.requests == 0:  # a new thread: the model has not seen the earlier requests
            out += recap(self.history)
        out += ["", "What the user said (transcribed on the Mac):", text, "", "The image is the current screen."]
        return "\n".join(out)

    def _usage(self, thread: CodexThread, params: dict) -> LiveEvent | None:
        usage = params.get("tokenUsage") or {}
        total, last = usage.get("total") or {}, usage.get("last") or {}
        thread.tokens = max(thread.tokens, number(total.get("totalTokens")))
        n = {
            k: number(last.get(k))
            for k in ("inputTokens", "cachedInputTokens", "outputTokens", "reasoningOutputTokens")
        }
        log(
            f"tokens: {n['inputTokens']} in ({n['cachedInputTokens']} cached), {n['outputTokens']} out "
            f"({n['reasoningOutputTokens']} reasoning), thread total {thread.tokens}"
        )
        if not (n["inputTokens"] or n["outputTokens"]):
            return None
        return LiveEvent("usage", usage=Usage(in_text=n["inputTokens"], out_text=n["outputTokens"]))


def turn_id_of(started: Any) -> str:
    """The turn id in a turn/start answer; "" when it names none."""
    return str(((started or {}).get("turn") or {}).get("id") or "")


def turn_of(msg: dict) -> str:
    """The turn a Codex message belongs to; "" when it names none."""
    params = msg.get("params") or {}
    if msg.get("method") == "turn/completed":
        return str((params.get("turn") or {}).get("id") or "")
    return str(params.get("turnId") or "")


def arguments(raw: Any) -> dict:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = {}
    return raw if isinstance(raw, dict) else {}


def number(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def capped_reply(n: int) -> dict:
    text = f"Not run: this request reached {n} tool calls, the most Cantata allows in one request, so Cantata stopped it. The user says what comes next."  # fmt: skip
    return {"success": False, "contentItems": [{"type": "inputText", "text": text}]}


def fire(client: CodexClient, method: str, params: dict) -> None:
    """Send a request without waiting for its answer, so a stop is never held up."""
    if client.closed:
        return
    try:
        task = asyncio.ensure_future(client.request(method, params, 5))
        task.add_done_callback(lambda t: t.cancelled() or t.exception())
    except RuntimeError:
        pass  # the event loop is shutting down


def create(model: str, config: Any, silence_ms: int = SILENCE_MS, *, name: str = "") -> TranscriptLiveBackend:
    """Live on `model` through Codex, heard and transcribed on the Mac. `silence_ms` below SILENCE_MS
    is raised to it (config.live_silence_ms defaults to 300, tuned for realtime models)."""
    data_dir = Path(getattr(config, "data_dir", "") or Path.home() / ".cantata").expanduser()
    turns = CodexTurns(
        model or DEFAULT_MODEL,
        name=name or f"{VENDOR}:{model or DEFAULT_MODEL}",
        codex_bin=find_codex(config),
        workdir=str(data_dir / "chatgpt-workdir"),
        effort=getattr(config, "codex_effort", "low"),
    )
    return transcript_backend(turns, config, silence_ms=max(silence_ms, SILENCE_MS))
