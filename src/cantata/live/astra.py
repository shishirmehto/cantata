"""Live mode on the user's ChatGPT plan: GPT-6.3 Astra through their own Codex CLI.

No realtime API and no API key. Cantata listens on the Mac (energy VAD on the
mic stream). When an utterance ends, one Codex turn starts with the raw audio
of what was said and the newest screen frame. Astra answers with the Live
tools (act, find, check, say, ...). Each tool result goes back with a fresh
screenshot, so Astra watches the screen act after act within the same turn,
the way a realtime model would, until it ends its turn.

A new utterance while a turn runs interrupts it (barge-in) and starts the
next one. All turns of a Live session share one Codex thread, so "then open
the second result" can refer back to the first request.

Spec: `chatgpt-live:gpt-6.3-astra` (alias `astra:`). Codex runs locked down
exactly as for the `chatgpt:` planner (see providers/chatgpt.py).
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import wave
from pathlib import Path
from typing import Any, AsyncIterator, Sequence

from ..providers.base import ProviderError
from ..providers.chatgpt import CodexClient, find_codex, launch_argv, shared_client
from ..types import Frame, ToolSpec
from .agent import voiced
from .base import LiveEvent, Usage, resample_pcm16

DEFAULT_MODEL = "gpt-6.3-astra"
WAV_RATE = 16_000  # speech needs no more; fewer audio bytes per turn
PREROLL_S = 0.3  # keep the start of a word the VAD caught late
MAX_UTTERANCE_S = 30.0  # also while the user keeps talking: a request goes out by then
MIN_VOICED_S = 0.25  # less voiced audio than this is noise, not a request

PREAMBLE = (
    "You are running inside Cantata through the Codex CLI, as its Live mode. Each user message carries the "
    "user's voice as audio (that audio is the request; there is no transcript) and the current screen. "
    "Use only the tools listed here. After each tool call you get its result and a fresh screenshot: look at it "
    "before the next call. End your turn when the request is done or you need the user.\n\n"
)
TURN_TEXT = "The attached audio is the user speaking now. The image is the current screen."


def wav_data_url(pcm: bytes, rate: int) -> str:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return "data:audio/wav;base64," + base64.b64encode(buf.getvalue()).decode()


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
        self.turn_task: asyncio.Task | None = None
        self.pending: dict[str, dict] = {}  # call_id -> Codex request awaiting its result
        self._speech: list[bytes] = []
        self._preroll: list[bytes] = []
        self._speaking = False
        self._quiet_s = 0.0
        self._voiced_s = 0.0
        self._calls = 0
        self.generation = 0  # bumped by each new turn and each interrupt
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
        asyncio.get_running_loop().create_task(self._read(self.client.subscribe(self.thread_id)))

    async def close(self) -> None:
        await self._interrupt()
        if self.client and self.thread_id:
            self.client.unsubscribe(self.thread_id)
        await self.q.put(LiveEvent("closed"))

    # ----------------------------------------------------------------- input
    async def send_audio(self, pcm: bytes, rate: int) -> None:
        dur = len(pcm) / 2 / rate
        if voiced(pcm):
            if not self._speaking:
                self._speaking = True
                self._voiced_s = 0.0
                self._speech = list(self._preroll)
                await self.q.put(LiveEvent("activity", active=True))
                if self.running:  # the user talks over Astra: stop it now (fail closed), not when they finish
                    await self._interrupt()
                    await self.q.put(LiveEvent("interrupted"))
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
            return  # a click or a cough: no request
        pcm16 = resample_pcm16(speech, rate, WAV_RATE)
        await self.q.put(LiveEvent("transcript_in", text="(spoken request sent to Astra as audio)", final=True))
        await self._start_turn([{"type": "audio", "url": wav_data_url(pcm16, WAV_RATE)}], TURN_TEXT)

    async def send_frame(self, frame: Frame, note: str = "") -> bool:
        self.frame = frame
        return False  # kept for the next turn or tool result, not sent on its own

    async def send_text(self, text: str) -> None:
        if not self.running:  # never a second turn beside a running one
            await self._start_turn([], text)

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
    async def _start_turn(self, media: list[dict], text: str) -> None:
        if self.running:
            await self._interrupt()  # barge-in: the newest request wins
            await self.q.put(LiveEvent("interrupted"))
        items = list(media)
        if self.frame is not None:
            items.append({"type": "image", "url": self.frame.data_url()})
        items.append({"type": "text", "text": text, "text_elements": []})
        params: dict[str, Any] = {"threadId": self.thread_id, "input": items}
        if self.effort:
            params["effort"] = self.effort
        self.generation += 1
        self.running = True
        self.turn_task = asyncio.get_running_loop().create_task(self._turn(params, self.generation))

    async def _turn(self, params: dict, generation: int) -> None:
        try:
            turn = await self.client.request("turn/start", params)  # type: ignore[union-attr]
        except ProviderError as exc:
            if generation == self.generation:
                self.running = False
            await self.q.put(LiveEvent("error", text=str(exc)))
            await self.q.put(LiveEvent("turn_complete"))
            return
        turn_id = str(((turn or {}).get("turn") or {}).get("id") or "")
        if generation != self.generation:  # the user spoke again while this turn was starting
            await self._stop_turn(turn_id)
            return
        self.turn_id = turn_id

    async def _stop_turn(self, turn_id: str) -> None:
        if self.client and turn_id and not self.client.closed:
            try:
                await self.client.request("turn/interrupt", {"threadId": self.thread_id, "turnId": turn_id}, 5)
            except ProviderError:
                pass

    async def _interrupt(self) -> None:
        self.generation += 1  # a turn still starting is stopped as soon as Codex names it
        for call_id in list(self.pending):
            await self.q.put(LiveEvent("tool_cancel", args={"ids": [call_id]}))
            req = self.pending.pop(call_id)
            if self.client:
                await self.client.reply(req, {"success": False, "contentItems": [
                    {"type": "inputText", "text": "Interrupted: the user said something new."}]})  # fmt: skip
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
                    # From a turn the user talked over: never act on it.
                    await self.client.reply(msg, {"success": False, "contentItems": [  # type: ignore[union-attr]
                        {"type": "inputText", "text": "Interrupted: the user said something new."}]})  # fmt: skip
                elif method == "item/tool/call" and params.get("tool") in self.tools and not params.get("namespace"):
                    self._calls += 1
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
                usage = Usage(in_text=int(last.get("inputTokens") or 0), out_text=int(last.get("outputTokens") or 0))
                await self.q.put(LiveEvent("usage", usage=usage))
            elif method == "turn/completed":
                t = params.get("turn") or {}
                if t.get("status") == "failed":
                    err = t.get("error") or {}
                    await self.q.put(LiveEvent("error", text=f"Codex turn failed: {err.get('message') or 'unknown'}"))
                if str(t.get("id") or "") == self.turn_id:
                    self.turn_id = ""
                    self.running = False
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
