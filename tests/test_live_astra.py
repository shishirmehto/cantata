"""Live mode on Astra through Codex: speech goes in as audio with the screen,
tool calls come out as Live tool calls, and each result carries a fresh frame."""

import asyncio
import base64
import io
import json
import math
import random
import struct
import time
import wave

import pytest
from test_live_transcript import after_stop, mac_session, take_input, until

from cantata.live import TOOLS, LiveAgent, make_backend
from cantata.live.astra import AstraLiveBackend, hears_audio
from cantata.providers.base import ProviderError
from cantata.server.session import LiveStartError
from cantata.types import Frame


@pytest.fixture(autouse=True)
def codex_home(monkeypatch, tmp_path):
    """No test reads the user's ~/.codex: Codex's model list is the one a test writes here."""
    home = tmp_path / "codex"
    home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(home))
    return home


def models_list(home, **modalities) -> None:
    models = [{"slug": slug, "input_modalities": kinds} for slug, kinds in modalities.items()]
    (home / "models_cache.json").write_text(json.dumps({"models": models}))


class FakeCodex:
    def __init__(self, model: str = ""):
        self.model = model  # what thread/start says serves the thread; "" names none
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
            return {"thread": {"id": "th_1"}, **({"model": self.model} if self.model else {})}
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
        await b.send_text("open a new tab")  # returns once Codex has named the turn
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


def test_astra_is_a_live_provider_spec(monkeypatch, tmp_path):
    models = [{"slug": "gpt-6.3-astra", "input_modalities": ["text", "image", "audio"]}]
    (tmp_path / "models_cache.json").write_text(json.dumps({"models": models}))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))  # Codex's model list says Astra hears audio
    monkeypatch.setattr("cantata.live.astra.find_codex", lambda config: "/nonexistent/codex")
    b = make_backend("chatgpt-live:gpt-6.3-astra", None, silence_ms=300)
    assert b.name == "chatgpt-live:gpt-6.3-astra"
    assert b.silence_s == 0.7  # a pause mid-sentence must not cut the request in two


async def running_turn_with_a_pending_act(codex: FakeCodex, b: AstraLiveBackend) -> str:
    await b.connect("live prompt", TOOLS)
    await feed(b, tone(0.5) + silence(1.0))  # "open Safari"
    await settle()  # the turn starts and Codex names it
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


def test_speech_while_the_turn_is_still_starting_is_steered_in_order_once_it_has_an_id():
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
        await settle()
        return codex, during

    codex, during = asyncio.run(run())
    assert during == ["thread/start", "turn/start"]
    assert calls(codex, "turn/interrupt") == [] and len(calls(codex, "turn/start")) == 1
    (steer,) = calls(codex, "turn/steer")  # both utterances in order, in one clip with a short gap
    assert 1.0 + 0.6 + 0.3 <= wav_seconds(steer["input"][0]) <= 1.0 + 0.6 + 0.3 + 2 * 1.0 + 0.2
    assert "said more while you were working" in steer["input"][-1]["text"]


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
        await feed(b, noise(3.0) + speech(8.0, rms=0.05) + noise(1.5))  # 12 dB over the room, no pause
        await settle()
        return calls(codex, "turn/start")

    starts = asyncio.run(run())
    assert len(starts) == 1
    assert 8.0 <= wav_seconds(starts[0]["input"][0]) <= 9.2


def speech(seconds: float, rate: int = 24000, rms: float = 0.05) -> bytes:
    """A voice without a pause: a 4 Hz syllable rhythm swinging between 40% and 100% of its peak."""
    peak = rms / 0.73 * 32768
    out = []
    for i in range(int(seconds * rate)):
        env = 0.7 + 0.3 * math.sin(2 * math.pi * 4 * i / rate)
        out.append(struct.pack("<h", int(env * peak) * (1 if (i // 20) % 2 else -1)))
    return b"".join(out)


def gnoise(seconds: float, rms: float, seed: int, rate: int = 24000) -> bytes:
    r = random.Random(seed)
    return b"".join(
        struct.pack("<h", max(-32768, min(32767, int(r.gauss(0, rms * 32768))))) for _ in range(int(seconds * rate))
    )


async def feed40(b: AstraLiveBackend, pcm: bytes) -> None:
    for i in range(0, len(pcm), 1920):  # 40 ms chunks, as the Mac client sends them
        await b.send_audio(pcm[i : i + 1920], 24000)


class GatedCodex(FakeCodex):
    """turn/steer answers once steer_gate opens; turn/start fails start_fails times first."""

    def __init__(self):
        super().__init__()
        self.steer_gate = asyncio.Event()
        self.steer_gate.set()
        self.start_fails = 0

    async def request(self, method, params, timeout=60):
        if method == "turn/steer":
            self.requests.append((method, params))
            await self.steer_gate.wait()
            if self.steer_fails:
                raise ProviderError("Codex turn/steer failed: no active turn")
            return {"turnId": params["expectedTurnId"]}
        if method == "turn/start" and self.start_fails:
            self.requests.append((method, params))
            if self.turn_gate is not None:
                await self.turn_gate.wait()
            self.start_fails -= 1
            raise ProviderError("Codex turn/start failed: rate limited")
        return await super().request(method, params, timeout)


def speech_sent(codex: FakeCodex) -> list[tuple[str, float]]:
    return [(m, round(wav_seconds(p["input"][0]), 1)) for m, p in codex.requests
            if m in ("turn/start", "turn/steer") and p["input"][0]["type"] == "audio"]  # fmt: skip


def completed(turn: str) -> dict:
    return {"method": "turn/completed", "params": {"threadId": "th_1", "turn": {"id": turn, "status": "completed"}}}


def test_nothing_goes_to_astra_after_close():
    async def run():
        codex = GatedCodex()
        codex.steer_gate.clear()
        b = AstraLiveBackend(client=codex)
        await running_turn_with_a_pending_act(codex, b)
        await feed(b, tone(0.8) + silence(1.0))  # steer in flight
        await settle()
        await feed(b, tone(0.8) + silence(1.0))  # said while that steer is in flight
        await feed(b, tone(0.8) + silence(0.3))  # still being said at close
        await settle()
        await b.close()
        at_close = len(codex.requests)
        codex.steer_gate.set()
        await settle()
        await feed(b, silence(1.0) + tone(1.0) + silence(1.0))
        await b.send_text("hi")
        await settle()
        return [m for m, _ in codex.requests[at_close:]]

    after = asyncio.run(run())
    assert after == []


def test_a_fan_switching_on_never_becomes_a_request():
    async def run(fan: bytes):
        codex = FakeCodex()
        b = AstraLiveBackend(client=codex)
        await b.connect("live prompt", TOOLS)
        await feed(b, silence(2.0) + fan)
        await settle()
        return len(calls(codex, "turn/start")), b._speaking

    for level in (0.015, 0.03, 0.1):
        assert asyncio.run(run(noise(40.0, rms=level))) == (0, False)
    assert asyncio.run(run(gnoise(20.0, 10 ** (-35 / 20), seed=2))) == (0, False)


def test_a_mic_dropout_changes_nothing():
    async def run():
        codex = FakeCodex()
        b = AstraLiveBackend(client=codex)
        await b.connect("live prompt", TOOLS)
        await feed40(b, noise(3.0) + silence(0.04) + noise(20.0))
        await settle()
        kinds = []
        while not b.q.empty():
            kinds.append(b.q.get_nowait().kind)
        return calls(codex, "turn/start"), kinds

    starts, kinds = asyncio.run(run())
    assert starts == [] and "activity" not in kinds


def test_a_ten_second_sentence_without_a_pause_arrives_whole():
    async def run():
        codex = FakeCodex()
        b = AstraLiveBackend(client=codex)
        await b.connect("live prompt", TOOLS)
        room = 0.012
        await feed40(b, gnoise(3.0, room, 1) + speech(10.0, rms=room * 4) + gnoise(1.5, room, 3))  # 12 dB over
        await settle()
        return speech_sent(codex)

    ((method, seconds),) = asyncio.run(run())
    assert method == "turn/start" and 10.0 <= seconds <= 11.2


def test_a_turn_that_fails_to_start_is_retried_once_with_everything_said_in_order():
    async def run():
        codex = GatedCodex()
        codex.start_fails = 1
        codex.turn_gate = asyncio.Event()
        b = AstraLiveBackend(client=codex)
        await b.connect("live prompt", TOOLS)
        await feed(b, silence(0.5) + tone(1.0) + silence(1.0))  # its turn/start will fail
        await settle()
        await feed(b, tone(0.6) + silence(1.0))  # said while that start is in flight
        await settle()
        codex.turn_gate.set()
        await settle()
        return codex, b

    codex, b = asyncio.run(run())
    failed, retry = calls(codex, "turn/start")
    assert calls(codex, "turn/steer") == []
    assert 2.0 + 0.3 + 1.6 - 0.2 <= wav_seconds(retry["input"][0]) <= 2.0 + 0.3 + 1.6 + 0.2
    assert retry["input"][-1]["text"].startswith("The attached audio is the user speaking now")
    assert b.waiting == [] and b.turn_id


def test_a_turn_that_fails_to_start_twice_is_reported_and_not_retried_again():
    async def run():
        codex = GatedCodex()
        codex.start_fails = 5
        b = AstraLiveBackend(client=codex)
        await b.connect("live prompt", TOOLS)
        await feed(b, silence(0.5) + tone(1.0) + silence(1.0))
        await settle()
        kinds = []
        while not b.q.empty():
            kinds.append(b.q.get_nowait().kind)
        return codex, b, kinds

    codex, b, kinds = asyncio.run(run())
    assert len(calls(codex, "turn/start")) == 2
    assert "error" in kinds and b.running is False and b.waiting == []


def test_speech_refused_at_the_end_of_a_turn_goes_out_in_one_next_turn_in_order():
    async def run():
        codex = GatedCodex()
        codex.steer_gate.clear()
        b = AstraLiveBackend(client=codex)
        turn = await running_turn_with_a_pending_act(codex, b)
        await feed(b, tone(0.8) + silence(1.0))  # steer in flight
        await settle()
        await feed(b, tone(0.6) + silence(1.0))
        await settle()
        await codex.queue.put(completed(turn))  # the turn ends before Codex answers the steer
        await settle()
        await feed(b, tone(1.5) + silence(1.0))  # said after the turn ended
        await settle()
        codex.steer_fails = True
        codex.steer_gate.set()  # the steer to the finished turn is refused
        await settle()
        return speech_sent(codex)

    sent = asyncio.run(run())
    assert [m for m, _ in sent] == ["turn/start", "turn/steer", "turn/start"]
    gap = 0.3
    assert 1.8 + 1.6 + 2.5 + 2 * gap - 0.2 <= sent[-1][1] <= 1.8 + 1.6 + 2.5 + 2 * gap + 0.2  # all three, in order


def test_speech_said_while_the_turn_starts_reaches_astra_before_later_speech():
    async def run():
        codex = FakeCodex()
        codex.turn_gate = asyncio.Event()
        b = AstraLiveBackend(client=codex)
        await b.connect("live prompt", TOOLS)
        await feed(b, silence(0.5) + tone(1.0) + silence(1.0))  # turn 1 starting
        await settle()
        await feed(b, tone(0.6) + silence(1.0))  # A: said before the turn has an id
        await settle()
        codex.turn_gate.set()
        await settle()
        await feed(b, tone(2.0) + silence(1.0))  # B: said after A
        await settle()
        return speech_sent(codex)

    assert asyncio.run(run()) == [("turn/start", 2.0), ("turn/steer", 1.6), ("turn/steer", 3.0)]


def test_speech_held_while_steers_are_refused_is_capped():
    async def run():
        codex = GatedCodex()
        codex.steer_fails = True  # a Codex CLI without turn/steer: every steer is refused
        b = AstraLiveBackend(client=codex)
        await b.connect("live prompt", TOOLS)
        await b.send_text("go")
        await settle()
        for _ in range(20):
            await feed(b, speech(5.0) + silence(1.0))
            await settle()
        return codex, len(b.waiting), sum(len(p) for p in b.waiting) / 2 / 16000

    codex, n, held = asyncio.run(run())
    assert len(calls(codex, "turn/steer")) == 1  # refused once: the rest waits for the turn to end
    assert 50.0 <= held <= 60.0 and n >= 8


def test_speech_waits_for_the_id_of_a_turn_a_note_started_after_a_refused_steer():
    async def run():
        codex = GatedCodex()
        codex.steer_fails = True
        b = AstraLiveBackend(client=codex)
        turn = await running_turn_with_a_pending_act(codex, b)
        await feed(b, tone(0.8) + silence(1.0))  # refused: held for the next turn
        await settle()
        await codex.queue.put(completed(turn))
        await settle()  # the next turn carries it
        await codex.queue.put(completed(b.turn_id))
        await settle()
        codex.steer_fails = False
        codex.turn_gate = asyncio.Event()
        note = asyncio.create_task(b.send_text("[Cantata note] task ended"))
        await settle()
        await feed(b, tone(0.6) + silence(1.0))  # said while the note's turn starts
        await settle()
        before_id = [p["expectedTurnId"] for p in calls(codex, "turn/steer")]
        codex.turn_gate.set()
        await note
        await settle()
        return before_id, [p["expectedTurnId"] for p in calls(codex, "turn/steer")], b.turn_id

    before_id, steers, note_turn = asyncio.run(run())
    assert len(before_id) == 1  # only the refused one
    assert steers[1:] == [note_turn] and note_turn


def test_no_turn_start_goes_out_after_close_while_the_worker_is_starting_one():
    async def run():
        codex = FakeCodex()
        b = AstraLiveBackend(client=codex)
        await b.connect("live prompt", TOOLS)
        await feed(b, tone(0.8) + silence(1.0))
        await asyncio.sleep(0)  # the worker picks the utterance up and starts its turn
        await b.close()
        at_close = len(codex.requests)
        await settle()
        return [m for m, _ in codex.requests[at_close:]]

    assert asyncio.run(run()) == []


def test_a_turn_that_completes_before_its_id_arrives_does_not_hold_speech_forever():
    async def run():
        codex = GatedCodex()
        codex.turn_gate = asyncio.Event()
        b = AstraLiveBackend(client=codex)
        await b.connect("live prompt", TOOLS)
        await feed(b, tone(0.5) + silence(1.0))
        await settle()
        await codex.queue.put(completed("tu_2"))  # read before the turn/start answer
        await settle()
        codex.turn_gate.set()
        await settle()
        codex.turn_gate = None
        await feed(b, tone(0.8) + silence(1.0))
        await settle()
        return speech_sent(codex)

    assert [m for m, _ in asyncio.run(run())] == ["turn/start", "turn/start"]


def screen(color: str) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (320, 200), color).save(buf, "JPEG")
    return buf.getvalue()


def act_on_astra(live_act, lines=("press cmd+t",), stop_after_s=None):
    """One Astra `act` through the real LiveAgent. `live_act(s, line)` stands in for the client:
    it returns the line's status and may push frames (`shot(s, color)`). Returns the reply, the status of
    each line the client ran, and the colour of the screen the result carries."""
    from cantata.config import Config
    from cantata.live.agent import LiveAgent
    from cantata.server.session import Session

    async def run():
        s = Session(Config(provider="fake:scripted", decider="local", grounder="", live_provider="fake:fixture"))
        before = shot(s, "black")
        codex = FakeCodex()
        b = AstraLiveBackend(client=codex)
        agent = LiveAgent(s, b, None, None)
        await agent.start()
        s.live = agent  # Stop reaches Live's tools, as after live.start
        await b.send_frame(before)  # what Astra holds while the action runs
        acks: list[str] = []
        tasks: list[asyncio.Task] = []

        async def client(lines):
            status = await live_act(s, lines[0], tasks)
            acks.append(status)
            if stop_after_s is not None:
                tasks.append(asyncio.create_task(stop_later(s, stop_after_s)))
            return [status]

        s.live_act = client
        await b.send_text("open a new tab")
        await codex.queue.put({"id": 7, "method": "item/tool/call", "params": {
            "threadId": "th_1", "turnId": b.turn_id, "tool": "act", "arguments": {"lines": list(lines)}}})  # fmt: skip
        deadline = time.monotonic() + 5  # a deadline, not a count of sleeps: Windows runs sub-tick timers at once
        while not codex.replies and time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        s.live = None
        await agent.close()
        [(request, result)] = codex.replies
        items = result["contentItems"]
        shown = colors.get(items[1]["imageUrl"]) if len(items) > 1 else None
        return request, result, acks, shown

    return asyncio.run(run())


colors: dict[str, str] = {}


def shot(s, color: str) -> Frame:
    """Push a frame of one colour, as the client sends a changed screen."""
    frame = Frame(screen(color), 320, 200, s.clock.now())
    colors[frame.data_url()] = color
    return s.ring.push(frame)


async def stop_later(s, seconds):
    await asyncio.sleep(seconds)
    await s.stop()


def responds_after(seconds, color="white"):
    """The page shows the action's effect this long after the client acknowledges it."""

    async def respond(s):
        await asyncio.sleep(seconds)
        shot(s, color)

    async def live_act(s, line, tasks):
        tasks.append(asyncio.create_task(respond(s)))
        return f"{line} (ok)"

    return live_act


def test_an_act_result_carries_the_screen_after_the_click_not_before_it():
    """The screen changes about 170 ms after a click. A result sent with the frame from before the click
    makes Astra think the click missed, so it clicks again."""
    request, result, acks, shown = act_on_astra(responds_after(0.15))
    assert request["id"] == 7 and result["success"] is True
    assert shown == "white"  # the app's response, not the black screen from before the click


def test_a_screen_change_before_the_acknowledgement_is_not_the_actions_effect():
    """The cursor moves while the user confirms, or an earlier line's effect lands while the gate waits:
    that frame predates the action and must not stand in for its effect."""
    effect = responds_after(0.15)

    async def live_act(s, line, tasks):
        shot(s, "gray")  # changed before the action ran
        await asyncio.sleep(0.05)
        return await effect(s, line, tasks)

    request, result, acks, shown = act_on_astra(live_act, lines=('type "jev"', "press return"))
    assert acks == ['type "jev" (ok)', "press return (ok)"]
    assert shown == "white"  # taken after the last line ran, not the gray frame from before it


def test_the_pointer_landing_on_the_target_is_not_the_clicks_effect():
    """Drive moves the real pointer and frames show it: that frame arrives right after the
    acknowledgement, before the app responds to the click."""
    effect = responds_after(0.15)

    async def live_act(s, line, tasks):
        async def pointer_moves():
            await asyncio.sleep(0.01)
            shot(s, "gray")

        tasks.append(asyncio.create_task(pointer_moves()))
        return await effect(s, line, tasks)

    request, result, acks, shown = act_on_astra(live_act, lines=("press return",))  # a click needs the resolver
    assert shown == "white"  # the app's response, not the gray pointer frame at +10 ms


def test_a_stop_while_the_result_waits_still_reports_what_ran():
    request, result, acks, shown = act_on_astra(responds_after(1.0), stop_after_s=0.1)
    assert result["success"] is True
    assert json.loads(result["contentItems"][0]["text"]) == {"ok": True, "done": ["press cmd+t (ok)"]}


def test_an_act_with_no_visible_effect_answers_within_the_bound():
    async def live_act(s, line, tasks):
        return f"{line} (ok)"

    started = time.monotonic()
    request, result, acks, shown = act_on_astra(live_act, lines=("press cmd+c",))
    assert result["success"] is True
    assert time.monotonic() - started < 3.0  # one 1.2 s bound, not a hang


# ------------------------------------------------------------------ what the user is told
def frames_sent(client) -> list:
    """Record what the brain sends the app."""
    sent = []
    send = client.send
    client.send = lambda msg: sent.append(msg) or send(msg)
    return sent


def bubble(frames: list[dict]) -> list[tuple[str, str]]:
    """What the Cue's one bubble shows, in order (ClientSession): Cantata's answers (say) and the
    model's words (live.transcript, role agent). The last one stays up."""
    out = []
    for f in frames:
        if f["type"] == "say":
            out.append(("say", f["data"]["text"]))
        elif f["type"] == "live.transcript" and f["data"]["role"] == "agent":
            out.append(("final" if f["data"]["final"] else "agent", f["data"]["text"]))
    return out


def test_a_plan_limit_on_astra_reaches_the_user_once_as_a_plan_limit_error():
    limit = {"message": "You've hit your usage limit. Try again at 5:40 PM.", "codexErrorInfo": "usageLimitExceeded"}

    async def run():
        s, client = mac_session()
        sent = frames_sent(client)
        codex = FakeCodex()
        b = AstraLiveBackend(client=codex)
        agent = LiveAgent(s, b, None, None)
        s.live = agent
        await agent.start()
        await b.send_text("open a new tab")
        tid = b.turn_id
        await codex.queue.put({"method": "item/agentMessage/delta", "params": {"threadId": "th_1", "turnId": tid, "delta": "On it"}})  # fmt: skip
        await codex.queue.put({"method": "error", "params": {"threadId": "th_1", "turnId": tid, "error": limit, "willRetry": False}})  # fmt: skip
        await codex.queue.put({"method": "turn/completed", "params": {"threadId": "th_1", "turn": {"id": tid, "status": "failed", "error": limit}}})  # fmt: skip
        frames = lambda: [json.loads(m) for m in sent if isinstance(m, str)]  # noqa: E731
        await until(lambda: len(bubble(frames())) == 3)  # the turn's end reached the app
        errors = list(agent.metrics.errors)
        await agent.close()
        return errors, frames()

    errors, frames = asyncio.run(run())
    text = "ChatGPT plan limit reached. You've hit your usage limit. Try again at 5:40 PM."
    assert [f["data"] for f in frames if f["type"] == "error"] == [{"code": "plan_limit", "message": text}]
    assert bubble(frames) == [("agent", "On it"), ("final", "On it"), ("say", text)]  # the limit stays up
    assert errors == [text]


def act(n, tid, line):
    return {"id": n, "method": "item/tool/call", "params": {"threadId": "th_1", "turnId": tid, "tool": "act", "arguments": {"lines": [line]}}}  # fmt: skip


def test_the_user_taking_the_mouse_mid_act_stops_the_astra_turn_and_nothing_more_acts():
    async def run():
        s, client = mac_session(hold={"press tab"})
        codex = FakeCodex()
        b = AstraLiveBackend(client=codex)
        agent = LiveAgent(s, b, None, None)
        s.live = agent
        await agent.start()
        await b.send_text("fill in the form")
        tid = b.turn_id
        await codex.queue.put(act(7, tid, "press tab"))
        await until(lambda: "press tab" in client.lines)
        await take_input(s)
        await until(lambda: len(codex.replies) == 1)
        await codex.queue.put(act(8, tid, "press down"))  # Codex's next call, sent before the interrupt lands
        await until(lambda: len(codex.replies) == 2)
        live = s.live is agent
        await agent.close()
        return live, client.lines, codex, tid

    live, lines, codex, tid = asyncio.run(run())
    assert live and lines == ["press tab"]
    assert [result["contentItems"][0]["text"] for _, result in codex.replies] == [
        '{"ok": false, "error": "stopped by the user"}',
        "Stopped: this turn is no longer running.",
    ]
    assert calls(codex, "turn/interrupt") == [{"threadId": "th_1", "turnId": tid}]


def test_speech_that_waited_behind_a_refused_steer_is_dropped_when_the_user_stops_the_turn():
    async def run():
        s, client = mac_session(hold={"press tab"})
        codex = FakeCodex()
        codex.steer_fails = True
        b = AstraLiveBackend(client=codex, silence_ms=700)
        agent = LiveAgent(s, b, None, None)
        s.live = agent
        await agent.start()
        await b.send_text("fill in the form")
        tid = b.turn_id
        await codex.queue.put(act(7, tid, "press tab"))
        await until(lambda: "press tab" in client.lines)
        await feed(b, silence(0.3) + tone(1.0) + silence(1.0))  # said while Astra works; Codex refuses the steer
        await until(lambda: b._refused == tid)
        await take_input(s)
        await until(lambda: calls(codex, "turn/interrupt"))
        deadline = time.monotonic() + 0.3  # time for a new turn to start, if one would
        while time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        starts = len(calls(codex, "turn/start"))
        await agent.close()
        return starts, client.lines

    starts, lines = asyncio.run(run())
    assert (starts, lines) == (1, ["press tab"])  # said before the stop: it never reaches Astra


@pytest.mark.parametrize("stop", ["Stop", "taking the mouse"])
def test_stop_while_astra_thinks_ends_the_turn_and_drops_what_waited(stop):
    async def run():
        s, client = mac_session()
        codex = FakeCodex()
        codex.steer_fails = True
        b = AstraLiveBackend(client=codex, silence_ms=700)
        agent = LiveAgent(s, b, None, None)
        s.live = agent
        await agent.start()
        await b.send_text("fill in the form")
        tid = b.turn_id
        await feed(b, silence(0.3) + tone(1.0) + silence(1.0))  # said while Astra thinks; the steer is refused
        await until(lambda: b._refused == tid)
        await (s.stop() if stop == "Stop" else take_input(s))  # no tool call is out
        await after_stop(s)
        await codex.queue.put(act(7, tid, "press tab"))  # Astra's next call
        await until(lambda: len(codex.replies) == 1)
        await codex.queue.put(completed(tid))  # the turn ends: what waited would go out now
        deadline = time.monotonic() + 0.3
        while time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        out = (client.lines, calls(codex, "turn/interrupt"), len(calls(codex, "turn/start")), b.running)
        await agent.close()
        return tid, out, codex.replies[0][1]["contentItems"][0]["text"]

    tid, (lines, interrupts, starts, running), reply = asyncio.run(run())
    assert (lines, starts, running) == ([], 1, False)
    assert interrupts == [{"threadId": "th_1", "turnId": tid}]
    assert reply == "Stopped: this turn is no longer running."


@pytest.mark.parametrize("carrier", ["turn/steer", "turn/start"])
def test_speech_in_flight_at_a_stop_is_dropped_when_codex_refuses_it(carrier):
    async def run():
        s, client = mac_session(hold={"press tab"})
        codex = GatedCodex()
        b = AstraLiveBackend(client=codex, silence_ms=700)
        agent = LiveAgent(s, b, None, None)
        s.live = agent
        await agent.start()
        if carrier == "turn/steer":  # said while Astra works
            await b.send_text("fill in the form")
            await codex.queue.put(act(7, b.turn_id, "press tab"))
            await until(lambda: "press tab" in client.lines)
            codex.steer_gate.clear()
        else:  # said while no turn runs: it starts one
            codex.start_fails, codex.turn_gate = 1, asyncio.Event()
        await feed(b, silence(0.3) + tone(1.0) + silence(1.0))
        await until(lambda: calls(codex, carrier))  # out, and not answered yet
        await take_input(s)  # the user takes the mouse
        codex.steer_fails = True  # the turn is gone: Codex refuses the steer
        codex.steer_gate.set()
        if codex.turn_gate is not None:
            codex.turn_gate.set()  # turn/start fails
        deadline = time.monotonic() + 0.3  # time for the speech to go out again, if it would
        while time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        out = (len(calls(codex, "turn/start")), len(calls(codex, "turn/steer")), b.waiting)
        await agent.close()
        return out

    assert asyncio.run(run()) == (1, 1 if carrier == "turn/steer" else 0, [])


def test_speech_still_being_said_at_a_stop_never_reaches_astra_and_the_next_does():
    async def run():
        s, client = mac_session(hold={"press tab"})
        codex = FakeCodex()
        b = AstraLiveBackend(client=codex, silence_ms=700)
        agent = LiveAgent(s, b, None, None)
        s.live = agent
        await agent.start()
        await b.send_text("fill in the form")
        await codex.queue.put(act(7, b.turn_id, "press tab"))
        await until(lambda: "press tab" in client.lines)
        await feed(b, silence(0.3) + tone(1.0))  # the user is mid-sentence ...
        await take_input(s)  # ... and takes the mouse
        await feed(b, tone(0.3) + silence(1.0))  # the sentence ends after the stop
        deadline = time.monotonic() + 0.3
        while time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        before = len(calls(codex, "turn/start"))
        await feed(b, tone(1.0) + silence(1.0))  # said after the stop: a new request
        await until(lambda: len(calls(codex, "turn/start")) == 2)
        starts = [[i["type"] for i in p["input"]] for p in calls(codex, "turn/start")]
        await agent.close()
        return before, starts, calls(codex, "turn/steer")

    before, starts, steers = asyncio.run(run())
    assert (before, steers) == (1, [])
    assert starts == [["text"], ["audio", "image", "text"]]


def test_astras_own_task_stop_stops_the_delegated_job_and_its_turn_goes_on():
    async def run():
        s, client = mac_session()
        s.job = job = asyncio.create_task(asyncio.Event().wait())  # a delegated job runs
        codex = FakeCodex()
        b = AstraLiveBackend(client=codex)
        agent = LiveAgent(s, b, None, None)
        s.live = agent
        await agent.start()
        await b.send_text("stop that job and press tab instead")
        tid = b.turn_id
        stop = {"id": 7, "method": "item/tool/call", "params": {"threadId": "th_1", "turnId": tid, "tool": "task", "arguments": {"op": "stop"}}}  # fmt: skip
        await codex.queue.put(stop)
        await until(lambda: len(codex.replies) == 1)
        await codex.queue.put(act(8, tid, "press tab"))
        await until(lambda: len(codex.replies) == 2)
        out = (client.lines, calls(codex, "turn/interrupt"), job.cancelled(), s.stopping, b.running)
        await agent.close()
        return out, [json.loads(r["contentItems"][0]["text"]) for _, r in codex.replies]

    (lines, interrupts, job_stopped, stopping, running), replies = asyncio.run(run())
    assert lines == ["press tab"] and interrupts == [] and running
    assert replies == [{"ok": True}, {"ok": True, "done": ["press tab (ok)"]}]
    assert job_stopped and not stopping


ASTRA_HEARS = {"gpt-6.3-astra": ["text", "image", "audio"], "gpt-6.1-terra": ["text", "image"]}


def test_live_on_astra_does_not_start_when_codex_would_serve_a_model_that_does_not_hear(codex_home, monkeypatch):
    import cantata.live

    models_list(codex_home, **ASTRA_HEARS)
    codex = FakeCodex(model="gpt-6.1-terra")
    monkeypatch.setattr(cantata.live, "make_backend", lambda spec, cfg, **kw: AstraLiveBackend(client=codex))

    async def run():
        s, client = mac_session()
        sent = frames_sent(client)
        with pytest.raises(LiveStartError):
            await s.live_start("chatgpt-live:gpt-6.3-astra")
        return s.live, [json.loads(m)["data"] for m in sent if isinstance(m, str) and '"live.state"' in m]

    live, states = asyncio.run(run())
    assert live is None and calls(codex, "turn/start") == []
    assert [(st["on"], st["error"]) for st in states] == [
        (
            False,
            "ProviderError: Codex would serve Live with gpt-6.1-terra, not gpt-6.3-astra, and gpt-6.1-terra does not "
            "hear audio, so Live did not start. To use gpt-6.1-terra, set the Live provider to "
            "chatgpt-text-live:gpt-6.1-terra.",
        )
    ]


def test_once_codex_reroutes_astra_to_a_model_that_does_not_hear_no_more_voice_goes_out(codex_home):
    models_list(codex_home, **ASTRA_HEARS)

    async def run():
        s, client = mac_session()
        sent = frames_sent(client)
        codex = FakeCodex()
        b = AstraLiveBackend(client=codex, silence_ms=700)
        agent = LiveAgent(s, b, None, None)
        s.live = agent
        await agent.start()
        await feed(b, silence(0.5) + tone(1.0) + silence(1.0))
        await until(lambda: b.turn_id)
        tid = b.turn_id
        await codex.queue.put({"method": "model/rerouted", "params": {"threadId": "th_1", "turnId": tid,
                               "fromModel": "gpt-6.3-astra", "toModel": "gpt-6.1-terra", "reason": "highRiskCyberActivity"}})  # fmt: skip
        await until(lambda: not b.running)
        await feed(b, tone(1.0) + silence(1.0))  # the user speaks again
        frames = lambda: [json.loads(m) for m in sent if isinstance(m, str)]  # noqa: E731
        await until(lambda: len([f for f in frames() if f["type"] == "say"]) == 2)
        await agent.close()
        return codex, tid, frames()

    codex, tid, frames = asyncio.run(run())
    assert [[item["type"] for item in p["input"]] for p in calls(codex, "turn/start")] == [["audio", "text"]]
    assert calls(codex, "turn/steer") == []
    assert calls(codex, "turn/interrupt") == [{"threadId": "th_1", "turnId": tid}]
    assert [f["data"]["model"] for f in frames if f["type"] == "live.state"] == ["gpt-6.1-terra"]
    told = (
        "Codex now serves Live with gpt-6.1-terra, which does not hear audio, so Cantata stopped sending your voice. "
        "Turn Live off and on to use gpt-6.3-astra again."
    )
    assert [f["data"]["text"] for f in frames if f["type"] == "say"] == [told, told]


def shell(tid):
    return {"method": "item/started", "params": {"threadId": "th_1", "turnId": tid,
                                                 "item": {"type": "commandExecution", "id": "i1", "command": "ls"}}}  # fmt: skip


def rerouted(tid, to="gpt-6.1-terra"):
    return {"method": "model/rerouted", "params": {"threadId": "th_1", "turnId": tid, "fromModel": "gpt-6.3-astra",
                                                   "toModel": to, "reason": "x"}}  # fmt: skip


@pytest.mark.parametrize("stopper", [rerouted, shell], ids=["reroute to a model that does not hear", "a shell step"])
def test_a_turn_stopped_before_codex_names_it_is_interrupted_once_named_and_never_acts(codex_home, stopper):
    models_list(codex_home, **ASTRA_HEARS)

    async def run():
        s, client = mac_session()
        codex = FakeCodex()
        codex.turn_gate = asyncio.Event()
        b = AstraLiveBackend(client=codex, silence_ms=700)
        agent = LiveAgent(s, b, None, None)
        s.live = agent
        await agent.start()
        await feed(b, silence(0.3) + tone(1.0) + silence(1.0))
        await until(lambda: calls(codex, "turn/start"))
        tid = f"tu_{len(codex.requests)}"  # the id turn/start answers with, once the gate opens
        await codex.queue.put(stopper(tid))  # comes in before that answer
        await until(lambda: not b.running)
        codex.turn_gate.set()
        await until(lambda: calls(codex, "turn/interrupt"))
        await codex.queue.put(act(7, tid, "press tab"))  # the stopped turn goes on calling
        await until(lambda: len(codex.replies) == 1)
        await settle()
        out = (client.lines, calls(codex, "turn/interrupt"), b.running, codex.replies[0][1]["contentItems"][0]["text"])
        await agent.close()
        return tid, out

    tid, (lines, interrupts, running, reply) = asyncio.run(run())
    assert (lines, running, reply) == ([], False, "Stopped: this turn is no longer running.")
    assert {(i["threadId"], i["turnId"]) for i in interrupts} == {("th_1", tid)}  # a shell step names it at once


DATED = [
    ("gpt-6.3-astra-2026-12", True),
    ("gpt-6.4-astra-2027-01", True),
    ("gpt-6.3-astra-20261201", True),
    ("gpt-6.1-terra-2026-12", False),
    ("gpt-6.3-astra-mini", False),  # another model, not a date: Codex's list must say it hears
    ("gpt-6.3-astra-2026-12-mini", False),
]


@pytest.mark.parametrize("model, hears", DATED)
def test_only_a_dated_name_borrows_the_audio_of_the_model_it_dates(codex_home, model, hears):
    models_list(codex_home, **ASTRA_HEARS, **{"gpt-6.4-astra": ["text", "image", "audio"]})
    assert hears_audio(model) is hears


@pytest.mark.parametrize("served, hears", DATED)
def test_live_on_astra_starts_when_codex_names_a_dated_model_that_hears(codex_home, served, hears):
    models_list(codex_home, **ASTRA_HEARS, **{"gpt-6.4-astra": ["text", "image", "audio"]})

    async def run():
        b = AstraLiveBackend(client=FakeCodex(model=served))
        try:
            await b.connect("live prompt", TOOLS)
        except ProviderError:
            return "refused"
        await b.close()
        return b.served_model

    assert asyncio.run(run()) == (served if hears else "refused")


@pytest.mark.parametrize("served, hears", DATED)
def test_a_reroute_to_a_dated_model_that_hears_keeps_the_voice(codex_home, served, hears):
    models_list(codex_home, **ASTRA_HEARS, **{"gpt-6.4-astra": ["text", "image", "audio"]})

    async def run():
        codex = FakeCodex()
        b = AstraLiveBackend(client=codex)
        await b.connect("live prompt", TOOLS)
        await b.send_text("open a tab")
        tid = b.turn_id
        await codex.queue.put({"method": "model/rerouted", "params": {"threadId": "th_1", "turnId": tid,
                               "fromModel": "gpt-6.3-astra", "toModel": served, "reason": "x"}})  # fmt: skip
        await until(lambda: b.served_model == served)
        await settle()
        out = (b._deaf, b.running, calls(codex, "turn/interrupt"))
        await b.close()
        return tid, out

    tid, (deaf, running, interrupts) = asyncio.run(run())
    if hears:
        assert (deaf, running, interrupts) == ("", True, [])
    else:
        assert (deaf, running, interrupts) == (served, False, [{"threadId": "th_1", "turnId": tid}])


def test_the_astra_label_names_the_model_codex_says_serves_it(codex_home):
    models_list(codex_home, **ASTRA_HEARS)

    async def run():
        b = AstraLiveBackend(client=FakeCodex(model="gpt-6.3-astra"))
        await b.connect("live prompt", TOOLS)
        return b.served_model

    assert asyncio.run(run()) == "gpt-6.3-astra"


# ------------------------------------------------------------------ safety
@pytest.mark.parametrize(
    "msg, replies, error",
    [
        (
            {"method": "item/started", "params": {"item": {"type": "commandExecution", "id": "i1", "command": "ls"}}},
            [],
            "Codex started a commandExecution step, which Cantata does not allow; the turn was stopped",
        ),
        (
            {"id": 9, "method": "item/commandExecution/requestApproval", "params": {"itemId": "i1", "command": "ls"}},
            [{"decision": "cancel"}],
            "Codex asked for item/commandExecution/requestApproval, which Cantata does not allow; the turn was stopped",
        ),
        (
            {"id": 9, "method": "item/tool/call", "params": {"tool": "shell", "arguments": {"cmd": "ls"}}},
            [None],  # an error reply: -32601
            "Codex asked for shell, which Cantata does not allow; the turn was stopped",
        ),
    ],
    ids=["shell", "approval", "call not offered"],
)
def test_astra_stops_the_turn_on_anything_outside_the_allowlist(msg, replies, error):
    async def run():
        codex = FakeCodex()
        b = AstraLiveBackend(client=codex)
        await b.connect("live prompt", TOOLS)
        await b.send_text("list my files")
        tid = b.turn_id
        msg["params"].update(threadId="th_1", turnId=tid)
        await codex.queue.put(msg)
        ev = await asyncio.wait_for(next_event(b, "error"), 3)
        return codex, b, tid, ev

    codex, b, tid, ev = asyncio.run(run())
    assert ev.text == error
    assert calls(codex, "turn/interrupt") == [{"threadId": "th_1", "turnId": tid}]
    assert [result for _, result in codex.replies] == replies
    assert not b.running
