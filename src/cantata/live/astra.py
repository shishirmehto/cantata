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
exactly as for the `chatgpt:` planner (see providers/chatgpt.py).
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import math
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Sequence

from ..providers.base import ProviderError
from ..providers.chatgpt import CodexClient, find_codex, launch_argv, shared_client
from ..types import Frame, ToolSpec
from .base import LiveEvent, Usage, log, resample_pcm16

DEFAULT_MODEL = "gpt-6.3-astra"
WAV_RATE = 16_000  # speech needs no more; fewer audio bytes per turn
PREROLL_S = 0.3  # keep the start of a word the VAD caught late
MAX_UTTERANCE_S = 30.0  # also while the user keeps talking: a request goes out by then
MIN_VOICED_S = 0.25  # less voiced audio than this is noise, not a request
GAP_S = 0.3  # quiet between utterances that wait for the same turn
MAX_QUEUED_S = 60.0  # newest audio kept when many utterances wait for one turn
FLOOR_MIN = 1e-3  # -60 dBFS; digital silence must not pin the floor at zero
FLOOR_SEED_MAX = 0.02  # a loud first chunk is speech, not the room
FLOOR_RISE_DB_S = 6.0  # toward a louder quiet chunk
FLOOR_FALL_S = 1.0  # the floor falls only to what a whole second of quiet stayed under: a dropout is not the room
VOICE_MARGIN = 3.16  # voiced means +10 dB over the noise floor
STEADY_S = 3.0  # this long a voiced sound with no syllable rhythm is a fan, not a voice
STEADY_DB = 3.0  # chunk levels within this spread (10th to 90th percentile) are steady; speech swings far more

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


def rms(pcm: bytes) -> float:
    """RMS of PCM16LE over the whole chunk, as a fraction of full scale."""
    import array

    a = array.array("h")
    a.frombytes(pcm[: len(pcm) // 2 * 2])
    return math.sqrt(sum(x * x for x in a) / len(a)) / 32768 if a else 0.0


def dbfs(level: float) -> float:
    return 20 * math.log10(max(level, FLOOR_MIN))


def count(value: Any) -> int:
    """A token count from Codex; anything else counts as 0 rather than stopping the reader."""
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def tokens(last: dict) -> str:
    """One model call's tokens, from Codex's thread/tokenUsage `last` breakdown."""
    i, c, o, r = (
        count(last.get(k)) for k in ("inputTokens", "cachedInputTokens", "outputTokens", "reasoningOutputTokens")
    )
    return f"{i} in ({c} cached), {o} out ({r} reasoning)"


def spread_db(levels: list[float]) -> float:
    """10th to 90th percentile of chunk levels in dB."""
    s = sorted(levels)
    return s[int(0.9 * (len(s) - 1))] - s[int(0.1 * (len(s) - 1))]


@dataclass
class NoiseFloor:
    """Room level, and whether sound over it is a voice.

    Between utterances quiet chunks move the floor: up slowly toward a louder room, down once a
    whole second stayed under it. Sound over the floor never moves it by being loud. Speech swings
    with its syllables; a fan that switches on holds one level. Once the last STEADY_S of an
    utterance held steady, that level becomes the floor, so the fan is quiet from then on and the
    utterance ends. If it was steady from its start, it was only the fan (see noise)."""

    level: float | None = None
    quiet: list[tuple[float, float]] = field(default_factory=list)  # (rms, s) of the last FLOOR_FALL_S of quiet
    run: list[tuple[float, float]] = field(default_factory=list)  # (dBFS, s) of each chunk of the open utterance
    noise: bool = False  # the open utterance was steady noise from its start

    def voiced(self, pcm: bytes, seconds: float, speaking: bool) -> bool:
        r = rms(pcm)
        if self.level is None:
            self.level = min(max(r, FLOOR_MIN), FLOOR_SEED_MAX)
        loud = r > max(0.01, self.level * VOICE_MARGIN)
        if not speaking:
            if not loud:
                self._room(r, seconds)
                return False
            self.run, self.noise = [], False
        self.run.append((dbfs(r), seconds))
        recent = last_seconds(self.run, STEADY_S)
        if loud and recent and spread_db(recent) < STEADY_DB:
            self.level = 10 ** (sorted(recent)[len(recent) // 2] / 20)
            self.quiet = []
            self.noise = spread_db([d for d, _ in self.run]) < STEADY_DB
            return False
        return loud

    def _room(self, r: float, seconds: float) -> None:
        self.quiet.append((r, seconds))
        while sum(s for _, s in self.quiet[1:]) >= FLOOR_FALL_S:
            self.quiet.pop(0)
        level = self.level or FLOOR_MIN
        if r > level:
            self.level = min(r, level * 10 ** (FLOOR_RISE_DB_S * seconds / 20))
        elif sum(s for _, s in self.quiet) >= FLOOR_FALL_S:
            self.level = max(FLOOR_MIN, min(level, max(q for q, _ in self.quiet)))


def last_seconds(chunks: list[tuple[float, float]], seconds: float) -> list[float]:
    """Values of the newest (value, s) chunks that span `seconds`, or [] if all of them span less."""
    total = 0.0
    for n, (_, s) in enumerate(reversed(chunks), 1):
        total += s
        if total >= seconds:
            return [v for v, _ in chunks[-n:]]
    return []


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
        self.pending: dict[str, dict] = {}  # call_id -> Codex request awaiting its result
        self._speech: list[bytes] = []
        self._preroll: list[bytes] = []
        self._speaking = False
        self._quiet_s = 0.0
        self._voiced_s = 0.0
        self._calls = 0
        self.floor = NoiseFloor()
        self.waiting: list[bytes] = []  # 16 kHz utterances Astra has not heard yet, oldest first
        self._fresh = False  # waiting starts with a request said while no turn ran: TURN_TEXT, not MORE_TEXT
        self._refused = ""  # the running turn refused a steer: speech waits for it to end
        self._wake = asyncio.Event()  # something to send, or close
        self._tasks: set[asyncio.Task] = set()
        self.closed = False
        self._turns = 0  # turn number for the log
        self._turn_calls = 0  # tool calls the current turn made
        self.running = False  # from turn/start until that turn completes or is interrupted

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
        if not self.client.account:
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

    # ----------------------------------------------------------------- input
    async def send_audio(self, pcm: bytes, rate: int) -> None:
        if self.closed:
            return
        dur = len(pcm) / 2 / rate
        if self.floor.voiced(pcm, dur, self._speaking):
            if not self._speaking:  # Astra keeps working: speech is added to its turn when it ends
                self._speaking = True
                self._voiced_s = 0.0
                self._speech = list(self._preroll)
                await self.q.put(LiveEvent("activity", active=True))
            self._quiet_s = 0.0
            self._voiced_s += dur
            self._speech.append(pcm)
        elif not self._speaking:
            self._preroll.append(pcm)
            while len(self._preroll) > 1 and sum(len(p) for p in self._preroll[1:]) / 2 / rate >= PREROLL_S:
                self._preroll.pop(0)
            return
        else:
            self._speech.append(pcm)
            self._quiet_s += dur
        spoken = sum(len(p) for p in self._speech) / 2 / rate
        if self._quiet_s >= self.silence_s or spoken >= MAX_UTTERANCE_S:
            await self._end_utterance(rate)

    async def _end_utterance(self, rate: int) -> None:
        self._speaking = False
        self._preroll = []
        speech, self._speech = b"".join(self._speech), []
        self._quiet_s = 0.0
        await self.q.put(LiveEvent("activity", active=False))
        if self._voiced_s < MIN_VOICED_S:
            log(f"dropped {self._voiced_s:.2f} s of voice: under {MIN_VOICED_S} s, a click or a cough")
            return
        pcm16 = resample_pcm16(speech, rate, WAV_RATE)
        seconds = len(pcm16) / 2 / WAV_RATE
        floor = f"noise floor {dbfs(self.floor.level or 0):.0f} dBFS"
        if self.floor.noise:
            log(f"dropped {seconds:.1f} s of steady noise, {floor}")
            return
        if not self.running and not self.waiting:
            route = "new turn"
            self._fresh = True
        elif self.turn_id and self._refused != self.turn_id and not self.waiting:
            route = f"steer turn {self._turns}"
        else:
            route = f"held behind {len(self.waiting)} waiting until turn {self._turns} can take it"
        log(f"utterance {seconds:.1f} s, voiced {self._voiced_s:.1f} s, {floor} -> {route}")
        where = "sent to Astra" if not self.running else "added to what Astra is doing"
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
            if not self.waiting or (self.running and (not self.turn_id or self._refused == self.turn_id)):
                self._wake.clear()
                await self._wake.wait()
                continue
            batch, self.waiting = self.waiting, []
            pcm16 = bytes(int(GAP_S * WAV_RATE) * 2).join(batch)
            if self.running:
                turn_id = self.turn_id
                try:
                    await self.client.request("turn/steer", {  # type: ignore[union-attr]
                        "threadId": self.thread_id, "expectedTurnId": turn_id,
                        "input": [audio_item(pcm16), *self._screen(), {"type": "text", "text": MORE_TEXT, "text_elements": []}]})  # fmt: skip
                    log(f"steered turn {self._turns} with {len(batch)} utterances")
                    await self.q.put(
                        LiveEvent("stage", name="turn input", text=f"steered turn {self._turns}")
                    )  # after: a refused steer waits for the next turn
                    continue
                except ProviderError as exc:
                    log(f"steer refused ({str(exc)[:80]}), held for the next turn")
                    self._refused = turn_id
            else:
                log(f"turn {self._turns + 1} carries {len(batch)} utterances, {len(pcm16) / 2 / WAV_RATE:.1f} s")
                await self.q.put(
                    LiveEvent("stage", name="turn input", text=f"turn {self._turns + 1}")
                )  # before: speech heard while it starts is not in it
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
        try:
            turn = await self.client.request("turn/start", params)  # type: ignore[union-attr]
        except ProviderError:
            log(f"turn {self._turns} did not start")
            self.running = False
            raise
        turn_id = str(((turn or {}).get("turn") or {}).get("id") or "")
        if self.closed:  # Live closed while this turn was starting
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

    async def _interrupt(self) -> None:
        if self.running:
            log(f"interrupted turn {self._turns} (Live closed)")
        for call_id in list(self.pending):
            await self.q.put(LiveEvent("tool_cancel", args={"ids": [call_id]}))
            req = self.pending.pop(call_id)
            if self.client:
                await self.client.reply(req, {"success": False, "contentItems": [
                    {"type": "inputText", "text": "Stopped: this turn is no longer running."}]})  # fmt: skip
        turn_id, self.turn_id = self.turn_id, ""
        self.running = False
        await self._stop_turn(turn_id)

    async def _read(self, queue: asyncio.Queue) -> None:
        """Codex notifications and requests for this thread, as LiveEvents."""
        while (msg := await queue.get()) is not None:
            method = msg.get("method")
            params = msg.get("params") or {}
            if "id" in msg:  # a request from Codex
                live = bool(self.turn_id) and params.get("turnId") == self.turn_id  # turnId is required
                if method == "item/tool/call" and not live:
                    # From a turn Live already stopped: never act on it.
                    await self.client.reply(msg, {"success": False, "contentItems": [  # type: ignore[union-attr]
                        {"type": "inputText", "text": "Stopped: this turn is no longer running."}]})  # fmt: skip
                elif method == "item/tool/call" and params.get("tool") in self.tools and not params.get("namespace"):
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
                else:
                    await self.client.reply(msg, error={"code": -32601, "message": "not supported by Cantata"})  # type: ignore[union-attr]
            elif method == "item/agentMessage/delta":
                await self.q.put(LiveEvent("transcript_out", text=str(params.get("delta") or "")))
            elif method == "thread/tokenUsage/updated":
                last = (params.get("tokenUsage") or {}).get("last") or {}
                usage = Usage(in_text=count(last.get("inputTokens")), out_text=count(last.get("outputTokens")))
                await self.q.put(LiveEvent("usage", usage=usage, text=tokens(last)))
            elif method == "turn/completed":
                t = params.get("turn") or {}
                if t.get("status") == "failed":
                    err = t.get("error") or {}
                    await self.q.put(LiveEvent("error", text=f"Codex turn failed: {err.get('message') or 'unknown'}"))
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
                err = params.get("error") or {}
                await self.q.put(LiveEvent("error", text=f"Codex error: {err.get('message') or 'unknown'}"))
        await self.q.put(LiveEvent("closed"))


def create(model: str, config: Any, silence_ms: int = 700, **kw) -> AstraLiveBackend:
    data_dir = Path(getattr(config, "data_dir", "") or Path.home() / ".cantata").expanduser()
    return AstraLiveBackend(
        model or DEFAULT_MODEL,
        codex_bin=find_codex(config),
        workdir=str(data_dir / "chatgpt-workdir"),
        effort=getattr(config, "codex_effort", "low"),
        silence_ms=max(silence_ms, 700),  # one turn per utterance: wait out a pause mid-sentence
        **kw,
    )
