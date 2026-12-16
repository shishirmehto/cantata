"""Live mode on Astra through Codex: speech goes in as audio with the screen,
tool calls come out as Live tool calls, and each result carries a fresh frame."""

import asyncio
import base64
import io
import struct
import wave

from cantata.live import TOOLS, make_backend
from cantata.live.astra import AstraLiveBackend
from cantata.types import Frame


class FakeCodex:
    def __init__(self):
        self.account = {"type": "chatgpt"}
        self.closed = False
        self.requests: list[tuple[str, dict]] = []
        self.replies: list[tuple[dict, dict | None]] = []
        self.queue: asyncio.Queue = asyncio.Queue()

    async def request(self, method, params, timeout=60):
        self.requests.append((method, params))
        if method == "thread/start":
            return {"thread": {"id": "th_1"}}
        if method == "turn/start":
            return {"turn": {"id": f"tu_{len(self.requests)}"}}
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


def test_talking_over_a_running_turn_cancels_its_action_and_refuses_its_late_calls():
    async def run():
        codex = FakeCodex()
        b = AstraLiveBackend(client=codex)
        await b.connect("live prompt", TOOLS)
        await feed(b, tone(0.5) + silence(1.0))  # "delete the draft"
        await b.turn_task
        old_turn = b.turn_id
        await codex.queue.put({"id": 7, "method": "item/tool/call", "params": {
            "threadId": "th_1", "turnId": old_turn, "tool": "act", "arguments": {"lines": ["press delete"]}}})  # fmt: skip
        await next_event(b, "tool_call")
        await b.send_text("[Cantata note] a delegated task ended")  # never a second turn beside a running one
        starts_before = [m for m, _ in codex.requests].count("turn/start")
        await feed(b, tone(0.5) + silence(1.0))  # "no, stop": barge-in
        await b.turn_task
        await codex.queue.put({"id": 9, "method": "item/tool/call", "params": {
            "threadId": "th_1", "turnId": old_turn, "tool": "act", "arguments": {"lines": ["press delete"]}}})  # fmt: skip
        await codex.queue.put({"method": "turn/completed", "params": {"threadId": "th_1", "turn": {"id": old_turn}}})
        events = []
        async for ev in b.events():
            events.append(ev.kind)
            if ev.kind == "turn_complete":
                break
        return codex, old_turn, b.turn_id, starts_before, events

    codex, old_turn, new_turn, starts_before, events = asyncio.run(run())
    assert starts_before == 1
    assert new_turn and new_turn != old_turn
    assert ("turn/interrupt", {"threadId": "th_1", "turnId": old_turn}) in codex.requests
    assert events[events.index("tool_cancel") :].count("tool_call") == 0
    assert "interrupted" in events
    replies = {req["id"]: result for req, result in codex.replies}
    assert replies[7]["success"] is False and replies[9]["success"] is False
