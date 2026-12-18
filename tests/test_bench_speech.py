"""bench speech, offline: a scripted Live backend and generated PCM, no `say`,
no network, no client. Waits use time.monotonic() deadlines in the bench."""

from __future__ import annotations

import array
import asyncio
import json
import math
import time
from argparse import Namespace

import pytest

from cantata import instant
from cantata.bench_live import voiced_span
from cantata.bench_speech import (
    PHRASES,
    bench_provider,
    bench_speech,
    rate_limits,
    run_one,
    select_phrases,
    thread_usage,
)
from cantata.config import Config
from cantata.live.agent import voiced
from cantata.live.base import LiveEvent, Usage
from cantata.server.session import Session

RATE = 24_000
BY_ID = {p.id: p for p in PHRASES}


def tone(seconds: float = 0.48) -> bytes:
    n = int(RATE * seconds)
    return array.array("h", (int(8000 * math.sin(2 * math.pi * 440 * i / RATE)) for i in range(n))).tobytes()


class Scripted:
    """A Live backend that answers each utterance like a model: after
    `silence_s` of quiet it thinks `think_s`, calls `calls`, and (when `turn`)
    ends its turn `finish_s` after the last tool result, with usage."""

    max_fps = 1.0
    audio_rate = RATE
    prefers_crops = False
    result_frames = False

    def __init__(self, calls, *, turn=True, think_s=0.3, finish_s=0.2, silence_s=0.2):
        self.name = "scripted:test"
        self.model = "test"
        self.calls, self.turn = calls, turn
        self.think_s, self.finish_s, self.silence_s = think_s, finish_s, silence_s
        self.q: asyncio.Queue[LiveEvent] = asyncio.Queue()
        self.results: list[dict] = []
        self.running = False
        self._speaking = False
        self._quiet = 0.0

    async def connect(self, system, tools):
        pass

    async def send_audio(self, pcm, rate):
        if voiced(pcm):
            self._speaking, self._quiet = True, 0.0
            return
        if not self._speaking:
            return
        self._quiet += len(pcm) / 2 / rate
        if self._quiet >= self.silence_s:
            self._speaking = False
            asyncio.get_running_loop().create_task(self._respond())

    async def _respond(self):
        self.running = self.turn
        await self.q.put(LiveEvent("transcript_in", text="heard", final=True))
        await asyncio.sleep(self.think_s)
        for i, (name, args) in enumerate(self.calls):
            await self.q.put(LiveEvent("tool_call", call_id=f"c{i}", name=name, args=dict(args)))
        if self.turn and not self.calls:
            await self._finish()

    async def _finish(self):
        await asyncio.sleep(self.finish_s)
        await self.q.put(LiveEvent("usage", usage=Usage(in_text=10, out_text=5)))
        await self.q.put(LiveEvent("turn_complete"))
        self.running = False

    async def send_frame(self, frame, note=""):
        return True

    async def send_text(self, text):
        pass

    async def send_tool_result(self, call_id, name, result):
        self.results.append(result)
        if self.turn and len(self.results) == len(self.calls):
            await self._finish()

    async def events(self):
        while True:
            ev = await self.q.get()
            yield ev
            if ev.kind == "closed":
                return

    async def close(self):
        await self.q.put(LiveEvent("closed"))


def maker(*backends):
    """A make_backend stand-in handing out `backends` in order."""
    made = list(backends)

    def make(spec, cfg, **kw):
        return made.pop(0)

    return make


def run(phrase_id, backend, *, settle=1.5, timeout=5.0, seconds=0.48):
    pcm = tone(seconds)
    return asyncio.run(
        run_one(
            Config(),
            "scripted:test",
            BY_ID[phrase_id],
            "Test",
            pcm,
            voiced_span(pcm, RATE),
            timeout=timeout,
            settle=settle,
            make=maker(backend),
        )
    )


def test_phrases_are_twenty_with_unique_ids_and_instant_lines_match_the_grammar():
    assert len(PHRASES) == 20
    assert len({p.id for p in PHRASES}) == 20
    assert [p.category for p in PHRASES].count("instant") == 8
    for p in PHRASES:
        assert p.expect, p.id
        if p.category == "instant":
            intent = instant.match(p.text, platform="macos")
            assert intent is not None, p.id
            assert instant.plan(intent, 1280, 800, None) == list(p.expect), p.id
        else:
            assert all(k == k.lower() for k in p.expect), p.id
    assert [p.id for p in select_phrases("instant")] == [p.id for p in PHRASES[:8]]
    assert len(select_phrases("model")) == 12
    assert [p.id for p in select_phrases("zoom-in, go-back")] == ["zoom-in", "go-back"]
    with pytest.raises(ValueError, match="unknown phrase 'nope'"):
        select_phrases("next-tab,nope")


def test_first_action_and_completion_are_timed_from_speech_end():
    backend = Scripted([("act", {"lines": ['click @"search box"']})], think_s=0.3, finish_s=0.2, silence_s=0.2)
    r = run("click-search", backend, seconds=1.2)
    # 0.2 s of silence to end the utterance, then 0.3 s of thinking: about 500 ms
    # after speech end (from speech start it would be about 1700 ms).
    assert 400 <= r.first_action_ms <= 1100, r
    assert r.completion_source == "turn_complete"
    assert 150 <= r.completion_ms - r.first_action_ms <= 800, r
    assert r.matched and r.model_turns == 1
    assert (r.tokens_in, r.tokens_out) == (10, 5)
    assert r.acks[0]["line"] == "click 640 322"
    assert r.heard == "heard" and r.errors == [] and r.backend == "Scripted"


def test_an_instant_command_with_no_model_turn_completes_at_its_last_line():
    backend = Scripted([("act", {"lines": ["press control+tab"]})], turn=False, think_s=0.05)
    t0 = time.monotonic()
    r = run("next-tab", backend, settle=0.3, timeout=5.0)
    assert time.monotonic() - t0 < 3.0  # the settle window ended it, not the timeout
    assert r.completion_source == "last_ack" and not r.timed_out
    assert r.completion_ms == r.first_action_ms
    assert r.matched and r.model_turns == 0


def test_a_spoken_answer_with_no_action_completes_at_turn_complete():
    backend = Scripted([("say", {"text": "Inbox, Docs and News tabs and a search box"})])
    r = run("whats-on-screen", backend)
    assert r.first_action_ms is None and r.first_response_ms is not None
    assert r.completion_source == "turn_complete" and r.completion_ms >= r.first_response_ms
    assert r.matched


def test_an_instant_scroll_matches_by_direction_whatever_point_and_amount_the_model_picks():
    down = run(
        "scroll-down", Scripted([("act", {"lines": ['scroll @"page" 0 5']})], turn=False, think_s=0.05), settle=0.3
    )
    up = run(
        "scroll-down", Scripted([("act", {"lines": ['scroll @"page" 0 -5']})], turn=False, think_s=0.05), settle=0.3
    )
    assert [a["line"] for a in down.acks] == ["scroll 640 322 0 5"]
    assert down.matched and not up.matched


def test_the_stub_acknowledges_lines_and_never_posts_input(monkeypatch):
    posted = []
    monkeypatch.setattr(Session, "brain", lambda self, *a, **k: posted.append("brain"))
    monkeypatch.setattr(Session, "request", lambda self, *a, **k: posted.append("request"))
    backend = Scripted([("act", {"lines": ['click @"search box"', 'type "hello"', "press enter"]})])
    r = run("type-hello", backend)
    assert posted == []
    assert backend.results[0]["done"] == ["click 640 322 (ok)", 'type "hello" (ok)', "press enter (ok)"]
    assert [a["line"] for a in r.acks] == ["click 640 322", 'type "hello"', "press enter"]
    assert r.errors == []


def test_the_cost_guard_stops_phrases_that_call_the_model():
    order = [(BY_ID[i], "Test") for i in ("click-search", "docs-tab", "next-tab", "previous-tab")]
    pcm = tone()
    wavs = {(p.id, "Test"): (pcm, voiced_span(pcm, RATE)) for p, _ in order}
    backends = [Scripted([("act", {"lines": ["press control+tab"]})], think_s=0.05) for _ in order]
    rows, info = asyncio.run(
        bench_provider(
            Config(),
            "scripted:test",
            order,
            wavs,
            timeout=5.0,
            settle=0.3,
            max_model_turns=1,
            make=maker(*backends),
            log=lambda line: None,
        )
    )
    # docs-tab is a model phrase past the cap; previous-tab is an instant phrase,
    # but next-tab showed this provider calls its model for those too.
    assert [r.phrase for r in rows] == ["click-search", "next-tab"]
    assert info["skipped"] == 2 and info["model_turns"] == 2


def test_bench_speech_writes_results_from_cached_wavs_with_the_fake_backend(tmp_path, capsys):
    wav_dir = tmp_path / "wav"
    wav_dir.mkdir()
    import wave

    with wave.open(str(wav_dir / "next-tab_Test.wav"), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(tone())
    args = Namespace(
        phrases="next-tab",
        voices="Test",
        providers="fake:oracle",
        out_dir=str(tmp_path),
        timeout=5.0,
        settle=0.3,
        max_model_turns=12,
        json=None,
    )
    assert asyncio.run(bench_speech(args, Config())) == 0
    body = json.loads((tmp_path / "results.json").read_text())
    (row,) = body["runs"]
    assert row["phrase"] == "next-tab" and row["matched"] and row["acks"][0]["line"] == "press control+tab"
    assert body["summary"][0]["n"] == 1 and "Synthetic voices" in body["label"]
    assert "Synthetic voices" in capsys.readouterr().out


class Codex:
    """A Codex app-server stand-in for the plan-usage reads."""

    def __init__(self, replies):
        self.replies = replies
        self.asked = []

    async def request(self, method, params, timeout=60):
        self.asked.append((method, params))
        reply = self.replies[method]
        if isinstance(reply, Exception):
            raise reply
        return reply(params) if callable(reply) else reply


def test_plan_usage_keeps_numbers_only_and_sums_credits_per_thread():
    limits = {
        "rateLimits": {
            "primary": {"usedPercent": 12.5, "windowMinutes": 300, "resetsAt": 1766000000},
            "planType": "plus",
            "accountId": 42,
            "email": "someone@example.com",
            "accessToken": "secret",
        },
        "credits": [{"balance": 7, "userId": 9}],
    }
    client = Codex({"account/rateLimits/read": limits})
    got = asyncio.run(rate_limits(client))
    assert got == {
        "numbers": {
            "rateLimits.primary.usedPercent": 12.5,
            "rateLimits.primary.windowMinutes": 300,
            "rateLimits.primary.resetsAt": 1766000000,
            "credits[0].balance": 7,
        }
    }

    class Backend:
        thread_ids = ["t1", "t2"]

    def usage(params):
        return {"estimatedUsageCreditsMicros": 1500} if params["threadId"] == "t1" else {"other": 1}

    client = Codex({"account/usage/read": usage})
    assert asyncio.run(thread_usage(client, Backend())) == (1500, "no estimatedUsageCreditsMicros in the reply")
    assert [p["threadId"] for _, p in client.asked] == ["t1", "t2"]

    class Owned:
        thread_id = "t3"

    Owned.client = Codex({"account/usage/read": RuntimeError("not supported")})
    stray = Codex({})
    assert asyncio.run(thread_usage(stray, Owned())) == (None, "RuntimeError: not supported")
    assert stray.asked == []
