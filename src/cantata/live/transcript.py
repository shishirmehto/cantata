"""Live on a text model: the Mac hears, transcribes, and runs what it can by itself.

    mic PCM -> Segmenter (speech.py) -> utterance -> local speech model (Parakeet)
            -> transcript -> instant command? -> Session.live_instant, no model
                          -> else TextTurns.turn(text, newest frame) -> tool calls -> LiveAgent

The voice never leaves the Mac: only the transcript and the screen go to the
model. TextTurns is the seam for that model. ProviderTurns runs any planner
Provider (stateless per step, tools written as text lines); other clients,
such as a Claude Code session, implement TextTurns themselves.

Speech never interrupts running work. Speech said while a model turn runs (a
turn ran at any point from its start to its end) always goes to the model, never
to an instant command: with the next tool result, or, when the turn ended first,
as a new turn; what is held when a turn ends goes as one turn, in the order said.
Stop (drop_speech) drops everything said before it, held, queued or being
transcribed, and ends the running turn: nothing said before Stop acts after it.
Log lines (`live: ` on stderr, brain.log) carry counts, kinds and times only,
never what the user said.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from contextlib import aclosing
from dataclasses import dataclass
from typing import Any, AsyncIterator, Protocol, Sequence

from ..audio import app_names, local_speech
from ..audio.local_speech import LocalTranscription
from ..audio.stt import STT
from ..audio.utterance import clean_transcript
from ..providers.base import PlanLimit, Provider, ProviderError
from ..types import Frame, Message, ToolSpec
from .agent import STOPPED
from .base import LiveEvent, Usage, log
from .speech import RATE, Dropped, Segmenter, Started, Utterance

TRANSCRIPT_PREAMBLE = (
    "You are running inside Cantata as its Live mode. Each user message carries what the user said, "
    'transcribed on their Mac (it may contain recognition errors, such as "Cloud" for "Claude"), and the '
    "current screen. Lines that start with [Cantata note] come from Cantata, not from the user.\n\n"
)
NOTE = "[Cantata note]"
ANSWER_WAIT_S = 120.0  # at most for a tool's answer from LiveAgent: a confirmation alone waits 60 s
RAN_NOTES = 6  # notes on instant commands the next model turn carries, newest
FORWARDED = {"tool_call", "transcript_out", "usage", "error", "model"}  # what a model turn may say to LiveAgent


class TextTurns(Protocol):
    """A text model that runs Live turns for TranscriptLiveBackend.

    The backend calls open once, then turn for each request while no other turn runs, and
    tool_result once for each tool call a turn yielded. It may call close at any time, also
    before open finished and more than once."""

    name: str  # the Live spec the UI shows, e.g. "chatgpt-live:gpt-6.1-terra"
    served_model: str  # what the vendor says served the last call; "" until known. A turn that
    # changes it yields LiveEvent("model", text=<the new one>) so the UI label follows.

    async def open(self, system: str, tools: Sequence[ToolSpec]) -> None:
        """Prepare for turns: `system` is the Live prompt, `tools` the Live tools (agent.TOOLS).
        Raises ProviderError when this model cannot run Live (no images, not signed in)."""

    async def warm(self) -> None:
        """The user started to speak: a turn may follow in a second or two. May pre-start a session
        or a process. Idempotent: called on every utterance."""

    def turn(self, text: str, frame: Frame | None) -> AsyncIterator[LiveEvent]:
        """One request, as an async generator. `text` is what the user said (with [Cantata note]
        lines), `frame` the newest screen. Yields tool_call, transcript_out, usage, model and error
        events, and returns when the turn ends. A tool_call's result comes back through
        tool_result. Raises PlanLimit when the plan's usage limit is reached and ProviderError for
        other failures. Closing the generator stops the model: the backend closes it (or cancels
        it mid-await) when the user presses Stop and when Live closes, with no tool_result for a
        call still out."""

    async def tool_result(self, call_id: str, name: str, result: dict, frame: Frame | None, note: str = "") -> None:
        """The result of a tool call the running turn yielded, with the screen after it. `note` is
        what the user said since the last boundary: the model must see it before the turn ends.
        A call_id the running turn did not yield is ignored."""

    async def close(self) -> None:
        """Stop the model and free what it holds."""


@dataclass(frozen=True)
class Heard:
    """An utterance waiting for transcription."""

    n: int  # its number, for the log
    utterance: Utterance
    in_turn: bool  # a model turn ran at some point while it was said: it goes to the model
    stops: int  # Stops before it began: a later Stop drops it


class TranscriptLiveBackend:
    """A LiveBackend that listens on the Mac and sends text and the screen to a TextTurns."""

    audio_rate = 24_000
    prefers_crops = False
    result_frames = True  # each tool result goes back with the screen
    max_fps = 4.0  # send_frame only keeps the newest frame, so a turn starts on a fresh screen

    def __init__(self, turns: TextTurns, stt: STT, *, silence_ms: int = 700):
        self.turns = turns
        self.name = turns.name
        self.model = turns.name.partition(":")[2] or turns.name
        self.stt = stt
        self.segmenter = Segmenter(silence_ms / 1000)
        self.q: asyncio.Queue[LiveEvent] = asyncio.Queue()
        self.frame: Frame | None = None
        self.closed = False
        self._utterances: asyncio.Queue[Heard] = asyncio.Queue()
        self._heard = 0  # utterances so far, for the log
        self._speech_in_turn = False  # a model turn ran at some point during the speech so far
        self._stops = 0  # the user's Stops so far
        self._speech_stops = 0  # Stops before the speech so far began
        self._held: list[str] = []  # said or noted while a model turn ran, oldest first
        self._ran: list[str] = []  # notes on instant commands since the model's last turn
        self._turn: asyncio.Task | None = None  # the running model turn
        self._turns = 0
        self._turn_calls: set[str] = set()  # tool calls the running turn yielded, still unanswered
        self._instants = 0
        self._instant: dict[str, asyncio.Future[dict]] = {}  # call_id -> its result
        self._tasks: set[asyncio.Task] = set()  # the worker and warm-ups

    @property
    def served_model(self) -> str:
        return self.turns.served_model

    @property
    def running(self) -> bool:
        """A model turn runs (an instant command is no model turn)."""
        return self._turn is not None

    # ------------------------------------------------------------- lifecycle
    async def connect(self, system: str, tools: Sequence[ToolSpec]) -> None:
        if isinstance(self.stt, LocalTranscription) and (why := local_speech.problem(self.stt.name)):
            hint = f"cantata speech-model install {self.stt.name}"
            raise ProviderError(why if hint in why else f"{why} Then run: {hint}")
        await self.turns.open(TRANSCRIPT_PREAMBLE + system, tools)
        warm = getattr(self.stt, "warm", None)
        if warm is not None:
            self._spawn(warm())
        self._spawn(self._work())

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        tasks = [t for t in (*self._tasks, self._turn) if t is not None and t is not asyncio.current_task()]
        for t in tasks:
            t.cancel()
        for f in self._instant.values():
            f.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        try:
            await self.turns.close()
        except Exception as exc:
            log(f"closing the model failed: {type(exc).__name__}")
        self.q.put_nowait(LiveEvent("closed"))

    def _spawn(self, coro) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._background_done)

    def _background_done(self, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and (exc := task.exception()) is not None:
            log(f"background step failed: {type(exc).__name__}")

    # ----------------------------------------------------------------- input
    async def send_audio(self, pcm: bytes, rate: int) -> None:
        if self.closed:
            return
        for ev in self.segmenter.feed(pcm, rate):
            if isinstance(ev, Started):
                self._speech_in_turn = self._turn is not None
                self._speech_stops = self._stops
                self.q.put_nowait(LiveEvent("activity", active=True))
                self._spawn(self.turns.warm())
                continue
            self.q.put_nowait(LiveEvent("activity", active=False))
            if isinstance(ev, Dropped):
                if ev.reason == "noise":
                    log(f"dropped {ev.seconds:.1f} s of steady noise, noise floor {ev.floor_dbfs:.0f} dBFS")
                continue
            self._heard += 1
            log(f"utterance {self._heard}: speech end, {ev.seconds:.1f} s, voiced {ev.voiced_s:.1f} s")
            self._utterances.put_nowait(Heard(self._heard, ev, self._speech_in_turn, self._speech_stops))

    async def send_frame(self, frame: Frame, note: str = "") -> bool:
        self.frame = frame
        return False  # kept for the next turn or tool result, not sent on its own

    async def send_text(self, text: str) -> None:
        """A note from Cantata (a delegated task ended): a turn of its own, or held for the running one."""
        if self.closed:
            return
        if self._turn is not None:
            self._held.append(text)
        else:
            self._start_turn(text, None)

    async def send_tool_result(self, call_id: str, name: str, result: dict) -> None:
        if (future := self._instant.get(call_id)) is not None:
            if not future.done():
                future.set_result(result)
            return
        if call_id not in self._turn_calls:
            return  # from a turn that already ended
        self._turn_calls.discard(call_id)
        note = "\n".join(self._held)
        self._held = []
        await self.turns.tool_result(call_id, name, result, self.frame, note)

    def drop_speech(self) -> None:
        """The user's Stop (LiveAgent.stop): nothing said before it may act after it. Drops held
        speech and utterances waiting for transcription (one being transcribed or still being said
        is dropped when it comes up), ends the running turn, and takes back the tool calls and
        instant commands LiveAgent has not picked up yet. LiveAgent answers the ones it has."""
        if self.closed:
            return
        self._stops += 1
        dropped = len(self._held)
        self._held = []
        while not self._utterances.empty():
            self._utterances.get_nowait()
            dropped += 1
        pending = [self.q.get_nowait() for _ in range(self.q.qsize())]
        for ev in pending:
            if ev.kind not in ("tool_call", "instant"):
                self.q.put_nowait(ev)
            elif (future := self._instant.get(ev.call_id)) is not None and not future.done():
                future.set_result({"ok": False, "error": STOPPED})
        if (turn := self._turn) is not None:
            self._turn = None
            self._turn_calls.clear()
            turn.cancel()
            self._tasks.add(turn)  # close() still waits for it to wind down
            turn.add_done_callback(self._background_done)
        log(f"stop: dropped {dropped} held or queued utterances" + (", ended the turn" if turn else ""))

    # ---------------------------------------------------------------- output
    async def events(self) -> AsyncIterator[LiveEvent]:
        while True:
            ev = await self.q.get()
            yield ev
            if ev.kind == "closed":
                return

    # ---------------------------------------------------------------- worker
    async def _work(self) -> None:
        """The one consumer of utterances, so they are handled in the order they were said."""
        while True:
            heard = await self._utterances.get()
            try:
                await self._hear(heard)
            except Exception as exc:
                log(f"utterance {heard.n}: failed, {type(exc).__name__}")
                self.q.put_nowait(LiveEvent("error", text=f"Cantata could not take that in: {type(exc).__name__}"))

    async def _hear(self, heard: Heard) -> None:
        n, u = heard.n, heard.utterance
        if self._stale(heard):
            return
        text = clean_transcript(await self.stt.transcribe(u.pcm16, RATE))
        if self._stale(heard):
            return
        words = len(text.split())
        log(f"utterance {n}: transcript ready +{ms_since(u.speech_end_t)} ms after speech end, {words} words")
        if not text:
            return
        text, _ = app_names.fix(text)
        self.q.put_nowait(LiveEvent("transcript_in", text=text, final=True))
        if heard.in_turn or self._turn is not None:
            self._to_model(n, text, u.speech_end_t)
            return
        result = await self._run_instant(text)
        if result is None:
            log(f"utterance {n}: no answer from the instant command in {ANSWER_WAIT_S:.0f} s")
            return  # it may still run: never also hand it to the model
        kind = str(result.get("kind") or "")
        if result.get("matched") and result.get("ok"):
            log(f"utterance {n}: instant hit ({kind})")
            done = "; ".join(str(s) for s in result.get("done") or ())
            self._ran.append(f"{NOTE} Cantata ran {kind} directly for the user: {done}"[:300])
            del self._ran[:-RAN_NOTES]
            return
        error = str(result.get("error") or "")
        if error == STOPPED:
            log(f"utterance {n}: stopped by the user")
            return
        if self._stale(heard):
            return
        log(f"utterance {n}: instant miss" + (f" ({kind} failed)" if result.get("matched") else ""))
        said = text + (f"\n{NOTE} Cantata tried it directly: {error}" if error else "")
        self._to_model(n, said, u.speech_end_t)  # a note may have started a turn meanwhile

    def _stale(self, heard: Heard) -> bool:
        """Said before a later Stop: it may not act."""
        if heard.stops == self._stops:
            return False
        log(f"utterance {heard.n}: dropped, said before Stop")
        return True

    def _to_model(self, n: int, said: str, speech_end_t: float) -> None:
        """Hold what utterance n said for the running turn's next tool result, or start a turn with it."""
        if self._turn is not None:
            self._held.append(said)
            log(f"utterance {n}: held for turn {self._turns}")
        else:
            self._start_turn(said, speech_end_t)

    async def _run_instant(self, text: str) -> dict | None:
        """Ask LiveAgent to run `text` as an instant command; its result comes back through
        send_tool_result. None when no answer came within ANSWER_WAIT_S."""
        self._instants += 1
        call_id = f"instant_{self._instants}"
        future = asyncio.get_running_loop().create_future()
        self._instant[call_id] = future
        try:
            self.q.put_nowait(LiveEvent("instant", call_id=call_id, name="instant", args={"text": text}))
            return await asyncio.wait_for(future, ANSWER_WAIT_S)
        except TimeoutError:
            return None
        finally:
            self._instant.pop(call_id, None)

    # ----------------------------------------------------------------- turns
    def _start_turn(self, said: str, speech_end_t: float | None) -> None:
        text = "\n".join([*self._ran, said])
        self._ran = []
        self._turns += 1
        if self.segmenter.speaking:
            self._speech_in_turn = True  # what the user is saying now goes to the model too
        self._turn = asyncio.get_running_loop().create_task(self._run_turn(self._turns, text, speech_end_t))

    async def _run_turn(self, n: int, text: str, speech_end_t: float | None) -> None:
        t0 = time.monotonic()
        log(f"turn {n}: input" + (f" +{ms_since(speech_end_t)} ms after speech end" if speech_end_t else ""))
        calls = 0
        try:
            async with aclosing(self.turns.turn(text, self.frame)) as events:
                async for ev in events:
                    if ev.kind not in FORWARDED:
                        continue
                    if ev.kind == "tool_call":
                        calls += 1
                        self._turn_calls.add(ev.call_id)
                        if calls == 1:
                            log(f"turn {n}: first tool call +{ms_since(t0)} ms after turn input")
                    self.q.put_nowait(ev)
        except PlanLimit as exc:
            log(f"turn {n}: the plan's usage limit was reached")
            self.q.put_nowait(LiveEvent("error", name="plan_limit", text=str(exc)))
        except Exception as exc:
            log(f"turn {n}: failed, {type(exc).__name__}")
            self.q.put_nowait(LiveEvent("error", text=str(exc)[:300]))
        finally:
            log(f"turn {n}: end, {calls} tool calls, {time.monotonic() - t0:.1f} s")
            if self._turn is asyncio.current_task():  # else Stop already let it go
                self._turn = None
                if self._turn_calls:  # the turn ended itself (an error, a cap): its calls in flight stop too
                    self.q.put_nowait(LiveEvent("tool_cancel", args={"ids": sorted(self._turn_calls)}))
                self._turn_calls.clear()
            self.q.put_nowait(LiveEvent("turn_complete"))
        if self._held and not self.closed:  # one turn carries everything said meanwhile
            held, self._held = self._held, []
            self._start_turn("\n".join(held), None)


def ms_since(t: float) -> int:
    return round((time.monotonic() - t) * 1000)


def local_stt(config: Any) -> LocalTranscription:
    """The speech model on this Mac: config.stt when it names one, else local_speech.DEFAULT.
    Never a cloud speech service: in Live the voice stays on the Mac."""
    spec = getattr(config, "stt", "") or ""
    return LocalTranscription(spec if local_speech.is_local(spec) else local_speech.DEFAULT)


def transcript_backend(
    turns: TextTurns, config: Any, *, silence_ms: int = 700, stt: STT | None = None
) -> TranscriptLiveBackend:
    """A Live backend over `turns` that transcribes with `stt`, by default the local speech model.
    An utterance ends after `silence_ms` of quiet: below about 700 ms a pause mid-sentence splits
    one request in two, and every instant command waits this long."""
    return TranscriptLiveBackend(turns, stt or local_stt(config), silence_ms=silence_ms)


# --------------------------------------------------------------- ProviderTurns
TOOL_LINES = {
    "act": "act: <one Cantata command line>   (consecutive act lines become one act call, in order)",
    "find": "find: <target>",
    "check": "check: <yes/no question>",
    "say": "say: <short message>",
    "draw": "draw: <one draw line>             (consecutive draw lines become one draw call)",
    "task": "task: <delegate|add|status|stop> <text>",
}
TEXT_TOOLS = """You cannot call functions here. Write each tool call as one line of plain text, one call per line, in one of these forms:
{lines}
done                              (the request is finished once the lines above ran)

Cantata runs your lines in order. It stops at the first that fails, or when the user says more while it works. Unless you wrote done, or only say lines, you then get the results and a new screenshot and write the next lines. Write nothing else: no explanations and no code fences."""
TASK_OPS = {"delegate", "add", "status", "stop"}
HISTORY_ENTRIES = 6
HISTORY_CHARS = 1500
STEP_LINES = 20  # this request's calls and results shown to the model
RESULT_CHARS = 600  # of each result shown to the model: enough for an error naming lines that did not run
_BULLET = re.compile(r"^(?:[-*•>]+\s*|\d+[.)]\s+)")
_CALL = re.compile(r"^([a-z]+)\s*:\s*(.*)$", re.I)
_DONE = re.compile(r"^done\b", re.I)


def remember(history: list[tuple[str, str]], text: str, notes: list[str], steps: list[str], outcome: str) -> None:
    """Add a request and what came of it to `history` (oldest first), which keeps the newest
    HISTORY_ENTRIES within about HISTORY_CHARS."""
    request = " / ".join([text, *notes])[:300]
    last = "; ".join(s[:120] for s in steps[-3:])
    history.append((request, f"{outcome}: {last}" if last else outcome))
    del history[:-HISTORY_ENTRIES]
    while len(history) > 1 and sum(len(q) + len(a) for q, a in history) > HISTORY_CHARS:
        history.pop(0)


def recap(history: list[tuple[str, str]]) -> list[str]:
    """Message lines that tell the model about earlier requests: text only, no screenshots."""
    if not history:
        return []
    return ["Earlier requests, oldest first:", *(f"- {json.dumps(q, ensure_ascii=False)} -> {a}" for q, a in history)]


def parse_step(text: str, tools: set[str]) -> tuple[list[tuple[str, dict]], bool, int]:
    """(calls, done, ignored lines) in one reply written in the TEXT_TOOLS grammar.

    Bullets, numbering and backticks around a line are dropped. Lines after done, lines in no
    form, and forms of tools not offered are ignored."""
    calls: list[tuple[str, dict]] = []
    done = False
    ignored = 0
    for raw in text.splitlines():
        line = _BULLET.sub("", raw.strip()).strip().strip("`").strip()
        if not line:
            continue
        if done:
            ignored += 1
            continue
        if _DONE.match(line):
            done = True
            continue
        m = _CALL.match(line)
        kind, arg = (m.group(1).lower(), m.group(2).strip()) if m else ("", "")
        if kind not in tools or not arg:
            ignored += 1
        elif kind in ("act", "draw"):
            if calls and calls[-1][0] == kind:
                calls[-1][1]["lines"].append(arg)
            else:
                calls.append((kind, {"lines": [arg]}))
        elif kind == "task":
            op, _, rest = arg.partition(" ")
            if op.lower() in TASK_OPS:
                calls.append(("task", {"op": op.lower(), "text": rest.strip()}))
            else:
                ignored += 1
        else:
            calls.append((kind, {{"find": "target", "check": "question", "say": "text"}[kind]: arg}))
    return calls, done, ignored


def call_text(kind: str, args: dict) -> str:
    """A call as the model wrote it."""
    if kind in ("act", "draw"):
        return "\n".join(f"{kind}: {line}" for line in args["lines"])
    if kind == "task":
        return f"task: {args['op']} {args['text']}".rstrip()
    return f"{kind}: {next(iter(args.values()))}"


def result_text(result: dict) -> str:
    """A tool result as the model reads it: ok and error first, so the cut never hides why it failed."""
    first = {key: result[key] for key in ("ok", "error") if key in result}
    return json.dumps({**first, **result}, default=str)[:RESULT_CHARS]


class ProviderTurns:
    """TextTurns over any planner Provider (providers/base.py): one stateless stream() per step.

    The system text is built once in open and never changes, so a provider that keeps a warm
    process keyed by it can reuse that process. Everything else goes in the user message, which
    always starts with a fixed header line, never with the user's words (a leading "/" would be a
    command to some CLIs). Each step sends exactly one image, the newest screen; a turn without
    one raises ProviderError before any model call. Tools are text lines (TEXT_TOOLS), dispatched
    one at a time: each waits for the previous result."""

    def __init__(self, provider: Provider, *, name: str, max_steps: int = 8):
        self.provider = provider
        self.name = name
        self.max_steps = max_steps
        self.served_model = ""
        self.system = ""
        self.tools: set[str] = set()
        self.history: list[tuple[str, str]] = []  # (request, outcome) of earlier requests, oldest first
        self._requests = 0
        self._calls = 0
        self._waiting: dict[str, asyncio.Future] = {}  # call_id -> (result, frame, note)

    async def open(self, system: str, tools: Sequence[ToolSpec]) -> None:
        if not getattr(self.provider, "supports_images", False):
            raise ProviderError(f"{self.name} cannot see the screen, so it cannot run Live")
        self.tools = {t.name for t in tools if t.name in TOOL_LINES}
        lines = "\n".join(line for tool, line in TOOL_LINES.items() if tool in self.tools)
        self.system = system + "\n\n" + TEXT_TOOLS.format(lines=lines)

    async def warm(self) -> None:
        return None  # stateless: every step is a fresh stream()

    async def turn(self, text: str, frame: Frame | None) -> AsyncIterator[LiveEvent]:
        if frame is None:
            raise ProviderError("no screen frame yet: Live needs Screen Recording to see the screen")
        self._requests += 1
        request = self._requests
        notes: list[str] = []
        steps: list[str] = []  # this request's calls and results
        outcome = "not finished"
        try:
            step, budget = 0, self.max_steps
            while step < budget:
                step += 1
                user = self._user_message(request, step, text, notes, steps)
                t0 = time.monotonic()
                async with aclosing(
                    self.provider.stream(
                        [Message("system", self.system), Message("user", user)],
                        images=[frame],
                    )
                ) as deltas:
                    reply = "".join([d async for d in deltas])
                self.served_model = getattr(self.provider, "served_model", "") or ""
                timing = getattr(self.provider, "timing", None)
                if timing is not None and (timing.input_tokens or timing.output_tokens):
                    usage = Usage(in_text=timing.input_tokens or 0, out_text=timing.output_tokens or 0)
                    yield LiveEvent("usage", usage=usage)
                calls, done, ignored = parse_step(reply, self.tools)
                log(f"request {request} step {step}: {len(calls)} calls, {ignored} lines ignored, {ms_since(t0)} ms")
                heard = failed = False
                for kind, args in calls:
                    self._calls += 1
                    call_id = f"text_{self._calls}"
                    future = asyncio.get_running_loop().create_future()
                    self._waiting[call_id] = future
                    try:
                        yield LiveEvent("tool_call", call_id=call_id, name=kind, args=args)
                        result, after, note = await asyncio.wait_for(future, ANSWER_WAIT_S)
                    except TimeoutError:
                        raise ProviderError(f"no result for {kind} in {ANSWER_WAIT_S:.0f} s") from None
                    finally:
                        self._waiting.pop(call_id, None)
                    frame = after or frame
                    steps.append(f"{call_text(kind, args)} -> {result_text(result)}")
                    if note:
                        notes.append(note)
                        heard = True
                    if result.get("error") == STOPPED:
                        outcome = STOPPED  # the user stopped it: no further step
                        return
                    if result.get("ok") is False:
                        failed = True
                    if heard or failed:
                        break  # the rest was written before this result: plan again
                if heard:
                    budget = max(budget, step + 1)  # what the user said gets a step
                elif not failed and (done or all(kind == "say" for kind, _ in calls)):
                    outcome = "done" if done else "answered"
                    return
            outcome = f"stopped after {step} steps"
        except (asyncio.CancelledError, GeneratorExit):
            outcome = STOPPED  # the backend ends a turn early only for Stop or close
            raise
        finally:
            remember(self.history, text, notes, steps, outcome)

    async def tool_result(self, call_id: str, name: str, result: dict, frame: Frame | None, note: str = "") -> None:
        future = self._waiting.get(call_id)
        if future is not None and not future.done():
            future.set_result((result, frame, note))

    async def close(self) -> None:
        for future in self._waiting.values():
            future.cancel()

    def _user_message(self, request: int, step: int, text: str, notes: list[str], steps: list[str]) -> str:
        out = [f"Cantata Live, request {request}, step {step}.", *recap(self.history)]
        out += ["", "What the user said (transcribed on the Mac):", text]
        out += [f"Said while you worked: {note}" for note in notes]
        if steps:
            out += ["", "Your lines so far for this request, with results:"]
            out += [f"{i}. {s}" for i, s in enumerate(steps[-STEP_LINES:], max(1, len(steps) - STEP_LINES + 1))]
        out += ["", "The image is the current screen. Write the next lines, or done."]
        return "\n".join(out)
