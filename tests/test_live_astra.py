"""Live mode on Astra through Codex: speech goes in as audio with the screen,
tool calls come out as Live tool calls, and each result carries a fresh frame."""

import asyncio
import base64
import io
import struct
import wave

from cantata.live import TOOLS, make_backend
from cantata.live.astra import AstraLiveBackend
from cantata.providers.base import ProviderError
from cantata.types import Frame


class FakeCodex:
    def __init__(self):
        self.account = {"type": "chatgpt"}
        self.closed = False
        self.requests: list[tuple[str, dict]] = []
        self.replies: list[tuple[dict, dict | None]] = []
        self.queue: asyncio.Queue = asyncio.Queue()
        self.turn_gate: asyncio.Event | None = None  # set: turn/start answers only once it opens
        self.steer_fails = False

    async def request(self, method, params, timeout=60):
        self.requests.append((method, params))
        if method == "thread/start":
            return {"thread": {"id": "th_1"}}
        if method == "turn/start":
            turn_id = f"tu_{len(self.requests)}"
            if self.turn_gate is not None:
                await self.turn_gate.wait()
            return {"turn": {"id": turn_id}}
        if method == "turn/steer":
            if self.steer_fails:
                raise ProviderError("Codex turn/steer failed: no active turn")
            return {"turnId": params["expectedTurnId"]}
        return {}

    async def reply(self, request, result=None, error=None):
        self.replies.append((request, result))

    def subscribe(self, thread_id):
        return self.queue

    def unsubscribe(self, thread_id):
        pass


def tone(seconds: float, rate: int = 24000, amp: int = 8000) -> bytes:
    n = int(seconds * rate)
    return b"".join(struct.pack("<h", amp if (i // 20) % 2 else -amp) for i in range(n))


def silence(seconds: float, rate: int = 24000) -> bytes:
    return bytes(int(seconds * rate) * 2)


async def feed(b: AstraLiveBackend, pcm: bytes) -> None:
    for i in range(0, len(pcm), 4800):  # 100 ms chunks, as the agent sends them
        await b.send_audio(pcm[i : i + 4800], 24000)


def noise(seconds: float, rate: int = 24000, rms: float = 0.012) -> bytes:
    return tone(seconds, rate, amp=int(rms * 32768))


def wav_seconds(item: dict) -> float:
    wav = base64.b64decode(item["url"].split(",", 1)[1])
    with wave.open(io.BytesIO(wav)) as w:
        return w.getnframes() / w.getframerate()


def calls(codex: FakeCodex, method: str) -> list[dict]:
    return [p for m, p in codex.requests if m == method]


async def settle() -> None:
    for _ in range(10):
        await asyncio.sleep(0)


async def next_event(b, kind):
    async for ev in b.events():
        if ev.kind == kind:
            return ev


def test_spoken_request_goes_to_astra_as_audio_with_the_screen():
    async def run():
        codex = FakeCodex()
        b = AstraLiveBackend(client=codex, silence_ms=700)
        await b.connect("live prompt", TOOLS)
        await b.send_frame(Frame(b"\xff\xd8jpeg", 1280, 800, 0.0, seq=1))
        await feed(b, silence(0.5) + tone(1.0) + silence(1.0))
        await asyncio.sleep(0)
        return codex, b

    codex, b = asyncio.run(run())
    method, start = codex.requests[0]
    assert method == "thread/start"
    assert start["model"] == "gpt-6.3-astra"
    assert [t["name"] for t in start["dynamicTools"]] == [t.name for t in TOOLS]
    method, turn = codex.requests[1]
    assert method == "turn/start" and turn["effort"] == "low"
    kinds = [item["type"] for item in turn["input"]]
    assert kinds == ["audio", "image", "text"]
    wav = base64.b64decode(turn["input"][0]["url"].split(",", 1)[1])
    with wave.open(io.BytesIO(wav)) as w:
        assert w.getframerate() == 16000
        seconds = w.getnframes() / 16000
    assert 1.0 <= seconds <= 2.4  # the speech, its pre-roll and the closing quiet; not the leading silence


def test_tool_calls_become_live_tools_and_results_carry_a_fresh_frame():
    async def run():
        codex = FakeCodex()
        b = AstraLiveBackend(client=codex)
        await b.connect("live prompt", TOOLS)
        await b.send_text("open a new tab")
        await b.turn_task
        req = {"id": 7, "method": "item/tool/call",
               "params": {"threadId": "th_1", "turnId": b.turn_id, "tool": "act", "arguments": {"lines": ["press cmd+t"]}}}  # fmt: skip
        await codex.queue.put(req)
        ev = await next_event(b, "tool_call")
        await b.send_frame(Frame(b"\xff\xd8after", 1280, 800, 1.0, seq=2))
        await b.send_tool_result(ev.call_id, ev.name, {"ok": True})
        await codex.queue.put({"method": "turn/completed", "params": {"threadId": "th_1", "turn": {"id": "x"}}})
        done = await next_event(b, "turn_complete")
        return codex, ev, done

    codex, ev, done = asyncio.run(run())
    assert (ev.name, ev.args) == ("act", {"lines": ["press cmd+t"]})
    request, result = codex.replies[0]
    assert request["id"] == 7 and result["success"] is True
    assert [c["type"] for c in result["contentItems"]] == ["inputText", "inputImage"]
    assert result["contentItems"][1]["imageUrl"] == Frame(b"\xff\xd8after", 1280, 800, 1.0).data_url()
    assert done.kind == "turn_complete"


def test_astra_is_a_live_provider_spec():
    b = make_backend("chatgpt-live:gpt-6.3-astra", None, silence_ms=300)
    assert b.name == "chatgpt-live:gpt-6.3-astra"
    assert b.silence_s == 0.7  # a pause mid-sentence must not cut the request in two


async def running_turn_with_a_pending_act(codex: FakeCodex, b: AstraLiveBackend) -> str:
    await b.connect("live prompt", TOOLS)
    await feed(b, tone(0.5) + silence(1.0))  # "open Safari"
    await b.turn_task
    turn = b.turn_id
    await codex.queue.put({"id": 7, "method": "item/tool/call", "params": {
        "threadId": "th_1", "turnId": turn, "tool": "act", "arguments": {"lines": ["open Safari"]}}})  # fmt: skip
    await next_event(b, "tool_call")
    return turn


def test_speaking_while_astra_works_steers_the_running_turn_and_never_interrupts_it():
    async def run():
        codex = FakeCodex()
        b = AstraLiveBackend(client=codex)
        turn = await running_turn_with_a_pending_act(codex, b)
        await b.send_frame(Frame(b"\xff\xd8now", 1280, 800, 1.0, seq=2))
        await feed(b, tone(0.8, amp=6000) + silence(1.0))  # "and search for weather in Bangalore"
        await settle()
        kinds = []
        while not b.q.empty():
            kinds.append(b.q.get_nowait().kind)
        return codex, turn, kinds

    codex, turn, kinds = asyncio.run(run())
    assert calls(codex, "turn/interrupt") == []
    assert len(calls(codex, "turn/start")) == 1
    (steer,) = calls(codex, "turn/steer")
    assert (steer["threadId"], steer["expectedTurnId"]) == ("th_1", turn)
    assert [item["type"] for item in steer["input"]] == ["audio", "image", "text"]
    assert 1.0 <= wav_seconds(steer["input"][0]) <= 2.2
    assert steer["input"][1]["url"] == Frame(b"\xff\xd8now", 1280, 800, 1.0).data_url()
    assert "said more while you were working" in steer["input"][2]["text"]
    assert codex.replies == []  # the pending act is left to finish
    assert "tool_cancel" not in kinds and "interrupted" not in kinds


def test_a_failed_steer_queues_the_speech_for_a_new_turn_after_the_running_one():
    async def run():
        codex = FakeCodex()
        codex.steer_fails = True
        b = AstraLiveBackend(client=codex)
        turn = await running_turn_with_a_pending_act(codex, b)
        await feed(b, tone(0.8) + silence(1.0))
        await settle()
        starts_before = len(calls(codex, "turn/start"))
        await b.send_tool_result("astra_1", "act", {"ok": True})
        await codex.queue.put({"method": "turn/completed", "params": {
            "threadId": "th_1", "turn": {"id": turn, "status": "completed"}}})  # fmt: skip
        await next_event(b, "turn_complete")
        await settle()
        return codex, starts_before

    codex, starts_before = asyncio.run(run())
    assert len(calls(codex, "turn/steer")) == 1 and calls(codex, "turn/interrupt") == []
    assert starts_before == 1
    first, second = calls(codex, "turn/start")
    assert [item["type"] for item in second["input"]] == ["audio", "text"]
    assert 1.0 <= wav_seconds(second["input"][0]) <= 2.2
    assert "said more while you were working" in second["input"][-1]["text"]


def test_speech_while_the_turn_is_still_starting_is_queued_into_one_next_turn():
    async def run():
        codex = FakeCodex()
        codex.turn_gate = asyncio.Event()
        b = AstraLiveBackend(client=codex)
        await b.connect("live prompt", TOOLS)
        await feed(b, tone(0.5) + silence(1.0))  # turn/start goes out and hangs
        await settle()
        await feed(b, tone(1.0, amp=6000) + silence(1.0))  # two more utterances meanwhile
        await feed(b, tone(0.6, amp=7000) + silence(1.0))
        await settle()
        during = [m for m, _ in codex.requests]
        codex.turn_gate.set()
        await b.turn_task
        turn = b.turn_id
        await codex.queue.put({"method": "turn/completed", "params": {
            "threadId": "th_1", "turn": {"id": turn, "status": "completed"}}})  # fmt: skip
        await next_event(b, "turn_complete")
        await settle()
        return codex, during

    codex, during = asyncio.run(run())
    assert during == ["thread/start", "turn/start"]
    assert calls(codex, "turn/steer") == [] and calls(codex, "turn/interrupt") == []
    first, second = calls(codex, "turn/start")
    audio = [item for item in second["input"] if item["type"] == "audio"]
    assert len(audio) == 1  # both utterances in order, in one clip with a short gap
    one = wav_seconds(first["input"][0])
    assert 1.0 + 0.6 + 0.3 <= wav_seconds(audio[0]) <= 1.0 + 0.6 + 0.3 + 2 * 1.0 + 0.2
    assert one < 2.0
    assert "said more while you were working" in second["input"][-1]["text"]


def test_steady_room_noise_does_not_hold_the_utterance_open():
    async def run():
        codex = FakeCodex()
        b = AstraLiveBackend(client=codex, silence_ms=700)
        await b.connect("live prompt", TOOLS)
        await feed(b, noise(3.0))  # a fan just above the old fixed threshold
        await feed(b, tone(1.0))
        await feed(b, noise(1.0))
        await settle()
        sent_by_then = calls(codex, "turn/start")
        await feed(b, noise(2.0))
        await settle()
        return sent_by_then, calls(codex, "turn/start")

    sent_by_then, starts = asyncio.run(run())
    assert len(sent_by_then) == 1  # out about silence_s after the speech, not at 30 s
    assert len(starts) == 1  # the noise itself never becomes a request
    assert 1.0 <= wav_seconds(starts[0]["input"][0]) <= 2.2


def test_a_long_sentence_over_room_noise_goes_out_whole():
    async def run():
        codex = FakeCodex()
        b = AstraLiveBackend(client=codex, silence_ms=700)
        await b.connect("live prompt", TOOLS)
        await feed(b, noise(3.0) + tone(8.0) + noise(1.5))
        await settle()
        return calls(codex, "turn/start")

    starts = asyncio.run(run())
    assert len(starts) == 1
    assert 8.0 <= wav_seconds(starts[0]["input"][0]) <= 9.2
