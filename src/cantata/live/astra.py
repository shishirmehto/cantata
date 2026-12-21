"""Live mode on the user's ChatGPT plan: GPT-6.3 Astra through their own Codex CLI.

No realtime API and no API key. Cantata listens on the Mac (energy VAD on the
mic stream). When an utterance ends, one Codex turn starts with the raw audio
of what was said and the newest screen frame. Astra answers with the Live
tools (act, find, check, say, ...). Each tool result goes back with a fresh
screenshot, so Astra watches the screen act after act within the same turn,
the way a realtime model would, until it ends its turn.

Speech never interrupts Astra. An utterance that ends while a turn runs is
added to that turn (turn/steer) once the turn has an id, and Astra decides
whether it adds to, corrects or cancels the request. If the steer or the
turn/start is refused, the speech waits and one next turn carries everything
said meanwhile, in the order it was said. All turns of a Live session share
one Codex thread, so "then open the second result" can refer back to the
first request.

Spec: `chatgpt-live:gpt-6.3-astra` (alias `astra:`). Codex runs locked down
exactly as for the `chatgpt:` planner (see providers/chatgpt.py). A
`chatgpt-live:` model that Codex's model list does not say hears audio, such
as GPT-6.1 Terra, runs on the transcript path instead (codex_turns.py). If
Codex names such a model for the thread, Live does not start; if it reroutes a
turn to one, the turn stops and no more voice goes out (_deafen).
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import re
import wave
from pathlib import Path
from typing import Any, AsyncIterator, Sequence

from ..providers.base import PlanLimit, ProviderError
from ..providers.chatgpt import ALLOWED_ITEMS, ChatGPTProvider, CodexClient, find_codex, launch_argv, shared_client
from ..types import Frame, ToolSpec
from .base import LiveEvent, Usage, log
from .speech import RATE as WAV_RATE
from .speech import Dropped, Segmenter, Started, Utterance

DEFAULT_MODEL = "gpt-6.3-astra"
PLAN_LIMIT = "usageLimitExceeded"  # CodexErrorInfo for a reached plan limit; rateLimitExceeded is an ordinary error
GAP_S = 0.3  # quiet between utterances that wait for the same turn
MAX_QUEUED_S = 60.0  # newest audio kept when many utterances wait for one turn

PREAMBLE = (
    "You are running inside Cantata through the Codex CLI, as its Live mode. Each user message carries the "
    "user's voice as audio (that audio is the request; there is no transcript) and the current screen. "
    "Use only the tools listed here. After each tool call you get its result and a fresh screenshot: look at it "
    "before the next call. End your turn when the request is done or you need the user.\n\n"
)
TURN_TEXT = "The attached audio is the user speaking now. The image is the current screen."
MORE_TEXT = (
    "The attached audio is the user, who said more while you were working. It may add to, correct, or cancel "
    "the request. Look at the screen and decide what still needs doing."
)


def wav_data_url(pcm: bytes, rate: int) -> str:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return "data:audio/wav;base64," + base64.b64encode(buf.getvalue()).decode()


def audio_item(pcm16: bytes) -> dict[str, str]:
    return {"type": "audio", "url": wav_data_url(pcm16, WAV_RATE)}


def failure(what: str, error: Any) -> ProviderError:
    """A Codex TurnError as PlanLimit for a reached ChatGPT plan limit, else ProviderError."""
    error = error if isinstance(error, dict) else {}
    message = str(error.get("message") or "unknown")[:200]
    info = error.get("codexErrorInfo")
    if info == PLAN_LIMIT or (isinstance(info, dict) and PLAN_LIMIT in info):
        return PlanLimit(f"ChatGPT plan limit reached. {message}")
    return ProviderError(f"{what}: {message}")


def tool_spec(t: ToolSpec) -> dict[str, Any]:
    return {
        "type": "function",
        "name": t.name,
        "description": t.description,
        "inputSchema": t.parameters or {"type": "object"},
    }


class AstraLiveBackend:
    max_fps = 1.0  # frames only refresh what the next turn or tool result shows
    audio_rate = 24_000
    prefers_crops = False
    result_frames = True  # each tool result goes back with the screen

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        *,
        codex_bin: str | None = None,
        workdir: str | None = None,
        effort: str = "low",
        silence_ms: int = 700,
        argv: list[str] | None = None,
        client: CodexClient | None = None,
    ):
        self.model = model or DEFAULT_MODEL
        self.name = f"chatgpt-live:{self.model}"
        self.codex_bin = codex_bin
        self.workdir = workdir
        self.effort = effort
        self.silence_s = silence_ms / 1000
        self._argv = argv
        self.client = client
        self.q: asyncio.Queue[LiveEvent] = asyncio.Queue()
        self.thread_id = ""
        self.tools: set[str] = set()
        self.frame: Frame | None = None
        self.turn_id = ""
        self._ended = ""  # a turn/completed read while the running turn had no id yet
        self._failed = ""  # the turn an error notification ended: its failed turn/completed says it again
        self.pending: dict[str, dict] = {}  # call_id -> Codex request awaiting its result
        self.segmenter = Segmenter(self.silence_s)
        self._calls = 0
        self.waiting: list[bytes] = []  # 16 kHz utterances Astra has not heard yet, oldest first
        self._fresh = False  # waiting starts with a request said while no turn ran: TURN_TEXT, not MORE_TEXT
        self._refused = ""  # the running turn refused a steer: speech waits for it to end
        self._wake = asyncio.Event()  # something to send, or close
        self._tasks: set[asyncio.Task] = set()
        self.closed = False
        self._turns = 0  # turn number for the log
        self._turn_calls = 0  # tool calls the current turn made
        self.running = False  # from turn/start until that turn completes or is interrupted
        self._interrupts = 0  # turns Live stopped: a turn stopped while it starts is interrupted once named
        self._stops = 0  # the user's Stops (drop_speech): speech said before one never reaches Astra
        self._speech_stops = 0  # Stops before the speech now being said began
        self.served_model = ""  # the model Codex says serves the thread, once it names one
        self._deaf = ""  # Codex rerouted Live to this model, which does not hear audio: no voice goes out

    @property
    def _speaking(self) -> bool:
        return self.segmenter.speaking

    # ------------------------------------------------------------- lifecycle
    async def connect(self, system: str, tools: Sequence[ToolSpec]) -> None:
        if self.client is None:
            if self._argv is None:
                if not self.codex_bin:
                    raise ProviderError("Live with Astra needs the Codex CLI signed in with ChatGPT (codex login)")
                self._argv = await asyncio.to_thread(launch_argv, self.codex_bin)
            if self.workdir:
                Path(self.workdir).mkdir(mode=0o700, parents=True, exist_ok=True)
            self.client = await shared_client(self._argv, self.workdir)
        if not self.client.account and not await self.client.read_account():
            raise ProviderError("the Codex CLI is not signed in. Run `codex login` and choose Sign in with ChatGPT.")
        self.tools = {t.name for t in tools}
        params: dict[str, Any] = {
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
            params["cwd"] = self.workdir
        started = await self.client.request("thread/start", params)
        self.thread_id = str(((started or {}).get("thread") or {}).get("id") or "")
        if not self.thread_id:
            raise ProviderError("Codex thread/start returned no thread id")
        served = str((started or {}).get("model") or "")
        if served and not same_model(served, self.model) and not hears_audio(served):  # create() checked self.model
            raise ProviderError(
                f"Codex would serve Live with {served}, not {self.model}, and {served} does not hear audio, so Live "
                f"did not start. To use {served}, set the Live provider to chatgpt-text-live:{served}."
            )
        self.served_model = served
        for coro in (self._read(self.client.subscribe(self.thread_id)), self._pump()):
            task = asyncio.get_running_loop().create_task(coro)
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def close(self) -> None:
        self.closed = True
        self.waiting = []
        self._wake.set()
        await self._interrupt()
        if self.client and self.thread_id:
            self.client.unsubscribe(self.thread_id)
        await self.q.put(LiveEvent("closed"))

    def drop_speech(self) -> None:
        """The user's Stop (LiveAgent.stop): nothing said before it may act after it, as on the
        transcript path. The running turn ends at once (a turn still starting is interrupted once
        Codex names it). The speech waiting for Astra is dropped, and so are speech in a turn/steer
        or turn/start that Codex refuses after the stop (_pump) and an utterance still being said.
        LiveAgent answers the calls it was running, each with what ran."""
        if self.closed:
            return
        self._stops += 1
        self.waiting = []
        task = asyncio.get_running_loop().create_task(self._stop_turn(self._end_turn("stopped by the user")))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # ----------------------------------------------------------------- input
    async def send_audio(self, pcm: bytes, rate: int) -> None:
        if self.closed:
            return
        for ev in self.segmenter.feed(pcm, rate):
            if isinstance(ev, Started):  # Astra keeps working: speech is added to its turn when it ends
                self._speech_stops = self._stops
                await self.q.put(LiveEvent("activity", active=True))
            else:
                await self._end_utterance(ev)

    async def _end_utterance(self, ev: Utterance | Dropped) -> None:
        await self.q.put(LiveEvent("activity", active=False))
        if isinstance(ev, Dropped):
            if ev.reason == "noise":
                log(f"dropped {ev.seconds:.1f} s of steady noise, noise floor {ev.floor_dbfs:.0f} dBFS")
            return  # a click or a cough: no request
        pcm16, seconds = ev.pcm16, ev.seconds
        if self._speech_stops != self._stops:
            log(f"utterance {seconds:.1f} s dropped: it began before Stop")
            return
        if self._deaf:
            log(f"utterance {seconds:.1f} s not sent: {self._deaf[:60]} does not hear audio")
            await self.q.put(LiveEvent("error", name="notice", text=self._deaf_notice()))
            return
        floor = f"noise floor {ev.floor_dbfs:.0f} dBFS"
        if not self.running and not self.waiting:
            route = "new turn"
            self._fresh = True
        elif self.turn_id and self._refused != self.turn_id and not self.waiting:
            route = f"steer turn {self._turns}"
        else:
            route = f"held behind {len(self.waiting)} waiting until turn {self._turns} can take it"
        log(f"utterance {seconds:.1f} s, voiced {ev.voiced_s:.1f} s, {floor} -> {route}")
        where = f"sent to {self.model}" if not self.running else f"added to what {self.model} is doing"
        await self.q.put(LiveEvent("transcript_in", text=f"(your voice, {seconds:.1f} s, {where})", final=True))
        self.waiting.append(pcm16)
        self._cap()
        self._wake.set()

    def _cap(self) -> None:
        """Hold at most MAX_QUEUED_S of speech: the oldest goes first."""
        dropped = 0
        while len(self.waiting) > 1 and sum(len(p) for p in self.waiting) / 2 / WAV_RATE > MAX_QUEUED_S:
            self.waiting.pop(0)
            dropped += 1
        if dropped:
            log(f"dropped the {dropped} oldest waiting utterances: over {MAX_QUEUED_S:.0f} s held")

    async def _pump(self) -> None:
        """The one sender of speech, so Astra hears utterances in the order they were said.

        Everything waiting goes out together: as a steer once the running turn has an id, or as
        one new turn once no turn runs. What Codex refuses goes back to the front of `waiting`, and
        newer speech queues behind it until the running turn ends. The loop condition checks
        `closed`, and each request goes out in the same step as that check."""
        failed_starts = 0
        while not self.closed:
            if self._deaf:
                self.waiting = []  # never audio to a model that does not hear it
            if not self.waiting or (self.running and (not self.turn_id or self._refused == self.turn_id)):
                self._wake.clear()
                await self._wake.wait()
                continue
            batch, self.waiting = self.waiting, []
            stops = self._stops
            pcm16 = bytes(int(GAP_S * WAV_RATE) * 2).join(batch)
            if self.running:
                turn_id = self.turn_id
                try:
                    await self.client.request("turn/steer", {  # type: ignore[union-attr]
                        "threadId": self.thread_id, "expectedTurnId": turn_id,
                        "input": [audio_item(pcm16), *self._screen(), {"type": "text", "text": MORE_TEXT, "text_elements": []}]})  # fmt: skip
                    log(f"steered turn {self._turns} with {len(batch)} utterances")
                    continue
                except ProviderError as exc:
                    log(f"steer refused ({str(exc)[:80]}), held for the next turn")
                    self._refused = turn_id
            else:
                log(f"turn {self._turns + 1} carries {len(batch)} utterances, {len(pcm16) / 2 / WAV_RATE:.1f} s")
                try:
                    await self._begin([audio_item(pcm16)], TURN_TEXT if self._fresh else MORE_TEXT)
                    self._fresh = False
                    failed_starts = 0
                    continue
                except ProviderError as exc:
                    self._fresh = True  # Astra never heard it
                    failed_starts += 1
                    if failed_starts == 2:
                        failed_starts = 0
                        log(f"turn/start failed twice, dropped {len(batch) + len(self.waiting)} utterances")
                        self.waiting = []
                        await self.q.put(LiveEvent("error", text=f"Astra did not hear that: {exc}"))
                        await self.q.put(LiveEvent("turn_complete"))
                        continue
            if self._stops != stops:  # the user stopped while Codex had it: said before Stop, so dropped
                log(f"dropped {len(batch)} utterances Codex refused after Stop")
                continue
            self.waiting[:0] = batch
            self._cap()

    def _screen(self) -> list[dict]:
        return [{"type": "image", "url": self.frame.data_url()}] if self.frame is not None else []

    async def send_frame(self, frame: Frame, note: str = "") -> bool:
        self.frame = frame
        return False  # kept for the next turn or tool result, not sent on its own

    async def send_text(self, text: str) -> None:
        if self.running or self.closed or self.waiting:  # never a second turn beside a running one
            return
        try:
            await self._begin([], text)
        except ProviderError as exc:
            await self.q.put(LiveEvent("error", text=str(exc)))
            await self.q.put(LiveEvent("turn_complete"))
        self._wake.set()  # speech said while this turn started

    async def send_tool_result(self, call_id: str, name: str, result: dict) -> None:
        req = self.pending.pop(call_id, None)
        if req is None or self.client is None:
            return
        items: list[dict] = [{"type": "inputText", "text": json.dumps(result, default=str)[:4000]}]
        if self.frame is not None:
            items.append({"type": "inputImage", "imageUrl": self.frame.data_url()})
        await self.client.reply(req, {"success": bool(result.get("ok", True)), "contentItems": items})

    # ---------------------------------------------------------------- output
    async def events(self) -> AsyncIterator[LiveEvent]:
        while True:
            ev = await self.q.get()
            yield ev
            if ev.kind == "closed":
                return

    # ----------------------------------------------------------------- turns
    async def _begin(self, media: list[dict], text: str) -> None:
        """Start a turn with the newest screen. Raises ProviderError if Codex refuses it."""
        items = [*media, *self._screen()]
        items.append({"type": "text", "text": text, "text_elements": []})
        params: dict[str, Any] = {"threadId": self.thread_id, "input": items}
        if self.effort:
            params["effort"] = self.effort
        self.running = True
        self._turns += 1
        self._turn_calls = 0
        interrupts = self._interrupts
        try:
            turn = await self.client.request("turn/start", params)  # type: ignore[union-attr]
        except ProviderError:
            log(f"turn {self._turns} did not start")
            if self._interrupts == interrupts:  # else a stop ended it already, and another may run
                self.running = False
            raise
        turn_id = str(((turn or {}).get("turn") or {}).get("id") or "")
        if self.closed or self._interrupts != interrupts:  # Live closed or stopped it while it started
            log(f"turn {self._turns} interrupted once named")
            await self._stop_turn(turn_id)
        elif turn_id == self._ended:  # Codex finished it before its id arrived
            log(f"turn {self._turns} completed before it was named")
            self.running = False
        else:
            self.turn_id = turn_id

    async def _stop_turn(self, turn_id: str) -> None:
        if self.client and turn_id and not self.client.closed:
            try:
                await self.client.request("turn/interrupt", {"threadId": self.thread_id, "turnId": turn_id}, 5)
            except ProviderError:
                pass

    async def _interrupt(self, why: str = "Live closed") -> None:
        turn_id = self._end_turn(why)
        for call_id in list(self.pending):
            await self.q.put(LiveEvent("tool_cancel", args={"ids": [call_id]}))
            req = self.pending.pop(call_id)
            if self.client:
                await self.client.reply(req, {"success": False, "contentItems": [
                    {"type": "inputText", "text": "Stopped: this turn is no longer running."}]})  # fmt: skip
        await self._stop_turn(turn_id)

    def _end_turn(self, why: str) -> str:
        """End the running turn now, without waiting, and return its id: from here on a call of it
        is answered as stopped, and a turn still starting is interrupted once Codex names it (_begin)."""
        turn_id, self.turn_id = self.turn_id, ""
        self._interrupts += 1
        if self.running:
            log(f"interrupted turn {self._turns} ({why})")
        self.running = False
        return turn_id

    async def _deafen(self, model: str) -> None:
        """Codex now serves Live with `model`, which does not hear audio: stop the turn, send no more
        voice, and tell the user. No fallback: turning Live off and on starts over."""
        self._deaf = model
        self.waiting = []
        await self._interrupt(f"{model[:60]} does not hear audio")
        await self.q.put(LiveEvent("error", name="notice", text=self._deaf_notice()))

    def _deaf_notice(self) -> str:
        return (
            f"Codex now serves Live with {self._deaf}, which does not hear audio, so Cantata stopped sending your "
            f"voice. Turn Live off and on to use {self.model} again."
        )

    async def _refuse(self, what: str, params: dict) -> None:
        """Codex stepped outside what Cantata allows (the locked-down chatgpt: planner's allowlist):
        stop the running turn and the turn that did it, and say so."""
        other = str(params.get("turnId") or "")
        if other and other != self.turn_id:
            await self._stop_turn(other)
        await self._interrupt("outside the allowlist")
        self._wake.set()  # speech that waited goes out in a new turn
        await self.q.put(LiveEvent("error", text=f"{what}, which Cantata does not allow; the turn was stopped"))

    async def _read(self, queue: asyncio.Queue) -> None:
        """Codex notifications and requests for this thread, as LiveEvents."""
        while (msg := await queue.get()) is not None:
            method = msg.get("method")
            params = msg.get("params") or {}
            if "id" in msg:  # a request from Codex
                live = bool(self.turn_id) and params.get("turnId") == self.turn_id  # turnId is required
                tool = params.get("tool")
                if method != "item/tool/call" or tool not in self.tools or params.get("namespace"):
                    await ChatGPTProvider._deny(self.client, msg)  # type: ignore[arg-type]
                    await self._refuse(f"Codex asked for {tool or method or 'a tool'}", params)
                elif not live:
                    # From a turn Live already stopped: never act on it.
                    await self.client.reply(msg, {"success": False, "contentItems": [  # type: ignore[union-attr]
                        {"type": "inputText", "text": "Stopped: this turn is no longer running."}]})  # fmt: skip
                else:
                    self._calls += 1
                    self._turn_calls += 1
                    call_id = f"astra_{self._calls}"
                    self.pending[call_id] = msg
                    args = params.get("arguments")
                    if isinstance(args, str):
                        try:
                            args = json.loads(args)
                        except ValueError:
                            args = {}
                    await self.q.put(LiveEvent("tool_call", call_id=call_id, name=params["tool"],
                                               args=args if isinstance(args, dict) else {}))  # fmt: skip
            elif method == "item/started":
                item = params.get("item") or {}
                kind = item.get("type")
                offered = item.get("tool") in self.tools and not item.get("namespace")
                if kind not in ALLOWED_ITEMS or (kind == "dynamicToolCall" and not offered):
                    await self._refuse(f"Codex started a {kind} step", params)
            elif method == "item/agentMessage/delta":
                await self.q.put(LiveEvent("transcript_out", text=str(params.get("delta") or "")))
            elif method == "model/rerouted" and (to := str(params.get("toModel") or "")):
                log(f"Codex rerouted turn {self._turns} from {str(params.get('fromModel') or '?')[:60]} to {to[:60]}")
                self.served_model = to
                await self.q.put(LiveEvent("model", text=to))
                if not same_model(to, self.model) and not self._deaf and not hears_audio(to):
                    await self._deafen(to)
            elif method == "thread/tokenUsage/updated":
                last = (params.get("tokenUsage") or {}).get("last") or {}
                usage = Usage(in_text=int(last.get("inputTokens") or 0), out_text=int(last.get("outputTokens") or 0))
                await self.q.put(LiveEvent("usage", usage=usage))
            elif method == "turn/completed":
                t = params.get("turn") or {}
                if t.get("status") == "failed" and str(t.get("id") or "") != self._failed:
                    await self.q.put(error_event(failure("Codex turn failed", t.get("error"))))
                current = str(t.get("id") or "") == self.turn_id
                if self.running and not self.turn_id:
                    self._ended = str(t.get("id") or "")
                if current:
                    log(f"turn {self._turns} completed: {t.get('status') or 'unknown'}, {self._turn_calls} tool calls")
                    self.turn_id = ""
                    self.running = False
                    self._wake.set()  # one new turn carries what waited
                await self.q.put(LiveEvent("turn_complete"))
            elif method == "error" and not params.get("willRetry"):
                self._failed = str(params.get("turnId") or "")
                await self.q.put(error_event(failure("Codex error", params.get("error"))))
        await self.q.put(LiveEvent("closed"))


def error_event(exc: ProviderError) -> LiveEvent:
    """The error for LiveAgent: a reached plan limit goes to the app as one (plan_limit)."""
    return LiveEvent("error", name="plan_limit" if isinstance(exc, PlanLimit) else "", text=str(exc))


DATE_SUFFIX = re.compile(r"-\d{4}(?:-?\d{2}){0,2}")  # -2026, -2026-12, -2026-12-01, -20261201


def same_model(served: str, model: str) -> bool:
    """`served` is `model`, perhaps under a dated name such as gpt-6.3-astra-2026-12. Any other
    suffix (gpt-6.3-astra-mini) names another model, which must hear audio on its own."""
    return served == model or (served.startswith(model) and DATE_SUFFIX.fullmatch(served[len(model) :]) is not None)


def hears_audio(model: str) -> bool:
    """True when Codex's model list (models_cache.json in CODEX_HOME, ~/.codex by default) gives
    `model` audio input; a name the list lacks, such as a dated one, is looked up as the longest
    slug it dates (same_model). Only the list's `models` array is looked at. No list, an
    unreadable one, or a model it does not name is False: audio never goes to a model that may not
    hear it."""
    path = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "models_cache.json"
    try:
        models = json.loads(path.read_text(encoding="utf-8")).get("models")
    except (OSError, ValueError, AttributeError):
        return False
    named = {
        m["slug"]: m.get("input_modalities")
        for m in (models if isinstance(models, list) else ())
        if isinstance(m, dict) and isinstance(m.get("slug"), str) and same_model(model, m["slug"])
    }
    if not named:
        return False
    modalities = named[max(named, key=len)]  # the exact slug, else the longest one `model` extends
    return isinstance(modalities, list) and "audio" in modalities


def create(model: str, config: Any, silence_ms: int = 700, **kw) -> Any:
    """Astra for a model that hears audio, else Live on the transcript path (codex_turns.create)."""
    model = model or DEFAULT_MODEL
    if not hears_audio(model):
        from . import codex_turns

        return codex_turns.create(model, config, silence_ms, name=f"chatgpt-live:{model}")
    data_dir = Path(getattr(config, "data_dir", "") or Path.home() / ".cantata").expanduser()
    return AstraLiveBackend(
        model,
        codex_bin=find_codex(config),
        workdir=str(data_dir / "chatgpt-workdir"),
        effort=getattr(config, "codex_effort", "low"),
        silence_ms=max(silence_ms, 700),  # one turn per utterance: wait out a pause mid-sentence
        **kw,
    )
