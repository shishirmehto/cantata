"""bench speech, offline: a scripted Live backend and generated PCM, no `say`,
no network, no client. Waits use time.monotonic() deadlines in the bench."""

from __future__ import annotations

import array
import asyncio
import json
import math
import time
import wave
from argparse import Namespace
from dataclasses import asdict

import pytest

import cantata.bench_speech as bs
from cantata import instant
from cantata.bench_live import voiced_span
from cantata.cli import build_parser, cmd_bench
from cantata.config import Config
from cantata.live.agent import voiced
from cantata.live.base import LiveEvent, Usage
from cantata.providers.base import ProviderError
from cantata.server.session import Session

RATE = 24_000
BY_ID = {p.id: p for p in bs.PHRASES}


def tone(seconds: float = 0.48) -> bytes:
    n = int(RATE * seconds)
    return array.array("h", (int(8000 * math.sin(2 * math.pi * 440 * i / RATE)) for i in range(n))).tobytes()


class Scripted:
    """A Live backend that answers like a model. After `silence_s` of quiet
    (or, with `on_voice`, as soon as it hears speech) it thinks `think_s`,
    then makes each call in turn, waiting for its result and `gap_s` before
    the next. With `turn` it then says `words`, sends usage and ends its turn
    after `finish_s`. `reports_running=False` leaves out `running`, as the
    Gemini, OpenAI and fake backends do. `per_response` ends a response at
    each call (turn_complete right after it), as OpenAI Realtime does."""

    max_fps = 1.0
    audio_rate = RATE
    prefers_crops = False
    result_frames = False

    def __init__(
        self,
        calls,
        *,
        turn=True,
        think_s=0.1,
        finish_s=0.1,
        gap_s=0.0,
        silence_s=0.2,
        words="",
        transcript="heard",
        reports_running=True,
        on_voice=False,
        per_response=False,
    ):
        self.name = "scripted:test"
        self.model = "test"
        self.calls, self.turn = list(calls), turn
        self.think_s, self.finish_s, self.gap_s, self.silence_s = think_s, finish_s, gap_s, silence_s
        self.words, self.transcript, self.on_voice = words, transcript, on_voice
        self.reports_running = reports_running
        self.per_response = per_response
        if reports_running:
            self.running = False
        self.q: asyncio.Queue[LiveEvent] = asyncio.Queue()
        self.results: list[dict] = []
        self.quiet_before_speech_s = 0.0
        self._heard_voice = False
        self._speaking = False
        self._quiet = 0.0
        self._next = 0

    def _running(self, value):
        if self.reports_running:
            self.running = value

    async def connect(self, system, tools):
        pass

    async def send_audio(self, pcm, rate):
        if voiced(pcm):
            if self.on_voice and not self._heard_voice:
                asyncio.get_running_loop().create_task(self._respond())
            self._heard_voice = True
            self._speaking, self._quiet = True, 0.0
            return
        if not self._heard_voice:
            self.quiet_before_speech_s += len(pcm) / 2 / rate
        if not self._speaking:
            return
        self._quiet += len(pcm) / 2 / rate
        if self._quiet >= self.silence_s:
            self._speaking = False
            if not self.on_voice:
                asyncio.get_running_loop().create_task(self._respond())

    async def _respond(self):
        self._running(self.turn)
        await self.q.put(LiveEvent("transcript_in", text=self.transcript, final=True))
        await asyncio.sleep(self.think_s)
        await self._call_next()

    async def _call_next(self):
        if self._next < len(self.calls):
            name, args = self.calls[self._next]
            self._next += 1
            await self.q.put(LiveEvent("tool_call", call_id=f"c{self._next}", name=name, args=dict(args)))
            if self.per_response:
                await self.q.put(LiveEvent("turn_complete"))
        elif self.turn:
            await asyncio.sleep(self.finish_s)
            if self.words:
                await self.q.put(LiveEvent("transcript_out", text=self.words))
            await self.q.put(LiveEvent("usage", usage=Usage(in_text=10, out_text=5)))
            await self.q.put(LiveEvent("turn_complete"))
            self._running(False)

    async def send_frame(self, frame, note=""):
        return True

    async def send_text(self, text):
        pass

    async def send_tool_result(self, call_id, name, result):
        self.results.append(result)
        asyncio.get_running_loop().create_task(self._after_result())

    async def _after_result(self):
        await asyncio.sleep(self.gap_s)
        await self._call_next()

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


def run(phrase_id, backend, *, settle=1.5, timeout=5.0, seconds=0.3, **kw):
    pcm = tone(seconds)
    return asyncio.run(
        bs.run_one(
            Config(),
            "scripted:test",
            BY_ID[phrase_id],
            "Test",
            pcm,
            voiced_span(pcm, RATE),
            timeout=timeout,
            settle=settle,
            make=maker(backend),
            **({"lead_s": 0.2} | kw),
        )
    )


def lines(r):
    return [a["line"] for a in r.acks]


def act(*lines_):
    return ("act", {"lines": list(lines_)})


# ------------------------------------------------------------- phrase data
def test_phrases_are_twenty_with_unique_ids_and_instant_lines_match_the_grammar():
    assert len(bs.PHRASES) == 20
    assert len({p.id for p in bs.PHRASES}) == 20
    assert [p.category for p in bs.PHRASES].count("instant") == 8
    for p in bs.PHRASES:
        assert p.expect, p.id
        if p.category == "instant":
            intent = instant.match(p.text, platform="macos")
            assert intent is not None, p.id
            assert instant.plan(intent, 1280, 800, None) == list(p.expect), p.id
            continue
        for rule in p.expect:
            verb, _, word = rule.partition(":")
            assert verb in bs.RULE_VERBS and word, (p.id, rule)
            if verb == "press":
                assert bs._command(f"press {word}") is not None, (p.id, rule)
            elif verb == "scroll":
                assert word in ("down", "up"), (p.id, rule)
            else:
                assert word == word.lower() and word.isalnum(), (p.id, rule)
    assert [p.id for p in bs.PHRASES if p.answer] == ["whats-on-screen"]
    assert [p.id for p in bs.select_phrases("instant")] == [p.id for p in bs.PHRASES[:8]]
    assert len(bs.select_phrases("model")) == 12
    assert [p.id for p in bs.select_phrases("zoom-in, go-back")] == ["zoom-in", "go-back"]
    with pytest.raises(ValueError, match="unknown phrase 'nope'"):
        bs.select_phrases("next-tab,nope")


# ------------------------------------------------------------------ timing
def test_first_action_and_completion_are_timed_from_speech_end():
    backend = Scripted([act('click @"search box"')], think_s=0.3, finish_s=0.2)
    r = run("click-search", backend, seconds=1.2)
    # 0.2 s of silence to end the utterance, then 0.3 s of thinking: about 500 ms
    # after speech end (from speech start it would be about 1700 ms).
    assert 400 <= r.first_action_ms <= 1100, r
    assert r.completion_source == "turn_complete"
    assert 150 <= r.completion_ms - r.first_action_ms <= 800, r
    assert r.matched and r.model_turns == 1 and not r.early_action
    assert (r.tokens_in, r.tokens_out) == (10, 5)
    assert lines(r) == ["click 640 322"]
    assert r.errors == [] and r.backend == "Scripted"


def test_an_instant_command_with_no_model_turn_completes_at_its_last_line():
    backend = Scripted([act("press control+tab")], turn=False, think_s=0.05)
    t0 = time.monotonic()
    r = run("next-tab", backend, settle=0.3, timeout=5.0)
    assert time.monotonic() - t0 < 3.0  # the settle window ended it, not the timeout
    assert r.completion_source == "last_ack" and not r.timed_out
    assert r.completion_ms == r.first_action_ms
    assert r.matched and r.model_turns == 0


def test_a_backend_that_does_not_report_running_is_waited_for_until_its_turn_ends():
    backend = Scripted([act('click @"search box"'), act('type "x"')], gap_s=0.6, reports_running=False)
    r = run("click-search", backend, settle=0.3)
    assert lines(r) == ["click 640 322", 'type "x"']
    assert r.completion_source == "turn_complete" and r.model_turns == 1


def test_a_backend_that_ends_a_response_at_each_call_completes_after_its_last_result():
    calls = [act('click @"search box"'), act('type "weather"'), act("press enter")]
    backend = Scripted(calls, gap_s=0.3, per_response=True, reports_running=False)
    r = run("search-weather", backend)
    assert lines(r) == ["click 640 322", 'type "weather"', "press enter"]
    assert r.completion_source == "turn_complete" and r.completion_ms >= r.acks[-1]["ms"]
    assert r.model_turns == 4 and r.matched  # three responses that called a tool, then the last one


def test_a_turn_still_running_at_the_timeout_counts_as_a_model_turn():
    backend = Scripted([act('click @"search box"')], finish_s=30, reports_running=False)
    r = run("click-search", backend, settle=0.3, timeout=1.5)
    assert r.timed_out and r.model_turns == 1


def test_the_lead_in_silence_lets_a_noise_floor_seed_before_speech():
    backend = Scripted([act('click @"search box"')], think_s=0.05, finish_s=0.05)
    r = run("click-search", backend, lead_s=bs.LEAD_S)
    assert backend.quiet_before_speech_s >= 1.0
    assert 150 <= r.first_action_ms <= 900, r  # still timed from speech end, not from the first sample


def test_an_action_before_speech_end_is_kept_and_marked_early():
    backend = Scripted([act('click @"search box"')], on_voice=True, think_s=0.2, finish_s=0.1)
    r = run("click-search", backend, seconds=1.2)
    assert r.early_action and r.first_action_ms < 0
    assert r.completion_source == "turn_complete" and not r.timed_out


# ----------------------------------------------------------------- matching
@pytest.mark.parametrize(
    "phrase, line",
    [("next-tab", "press ctrl+tab"), ("zoom-in", "press command+="), ("open-safari", "open Safari")],
)
def test_an_instant_phrase_matches_any_line_that_parses_to_the_same_command(phrase, line):
    r = run(phrase, Scripted([act(line)], turn=False, think_s=0.05), settle=0.3)
    assert r.matched, lines(r)


def test_an_instant_scroll_matches_by_direction_whatever_point_and_amount_the_model_picks():
    down = run("scroll-down", Scripted([act('scroll @"page" 0 5')], turn=False, think_s=0.05), settle=0.3)
    up = run("scroll-down", Scripted([act('scroll @"page" 0 -5')], turn=False, think_s=0.05), settle=0.3)
    assert lines(down) == ["scroll 640 322 0 5"]
    assert down.matched and not up.matched


def test_an_action_phrase_matches_only_when_a_line_ran():
    refused = run("click-search", Scripted([], words="I won't click the search box"))
    rejected = run("click-search", Scripted([act('click 10 10 "search"')]))
    assert not refused.matched and not rejected.matched
    assert lines(rejected) == []


@pytest.mark.parametrize(
    "phrase, line, matched",
    [
        ("scroll-bottom", 'click @"Send button"', False),  # "end" inside "Send" is no keyword
        ("scroll-bottom", 'scroll @"page" 0 5', True),
        ("scroll-bottom", 'scroll @"page" 0 -5', False),
        ("go-back", "press backspace", False),
        ("go-back", "press command+[", True),
        ("close-window", 'clik @"close button"', False),  # never ran
        ("close-window", 'click @"Close button"', True),
    ],
)
def test_a_model_phrase_matches_only_the_expected_command_on_the_expected_target(phrase, line, matched):
    r = run(phrase, Scripted([act(line)]))
    assert r.matched is matched, lines(r)


def test_a_click_on_a_found_ref_matches_on_what_was_found():
    r = run("click-search", Scripted([("find", {"target": "search box"}), act("click @t1")]))
    assert lines(r) == ["click 640 322"] and r.matched


def test_a_question_answered_in_words_matches():
    r = run("whats-on-screen", Scripted([], words="An Inbox tab and a search box"))
    assert r.first_action_ms is None and r.matched
    assert r.completion_source == "turn_complete"


def test_a_drawing_is_not_an_action():
    backend = Scripted([("draw", {"lines": ['circle @"search box" 30']}), act('click @"search box"')], gap_s=0.3)
    r = run("click-search", backend)
    assert lines(r) == ["click 640 322"]
    assert r.drawn == 1 and r.first_response_ms < r.first_action_ms


# ------------------------------------------------------------------ safety
def test_the_stub_acknowledges_lines_and_never_posts_input(monkeypatch):
    posted = []
    monkeypatch.setattr(Session, "brain", lambda self, *a, **k: posted.append("brain"))
    monkeypatch.setattr(Session, "request", lambda self, *a, **k: posted.append("request"))
    backend = Scripted([act('click @"search box"', 'type "hello"', "press enter")])
    r = run("type-hello", backend)
    assert posted == []
    assert backend.results[0]["done"] == ["click 640 322 (ok)", 'type "hello" (ok)', "press enter (ok)"]
    assert lines(r) == ["click 640 322", 'type "hello"', "press enter"]
    assert r.errors == []


def test_a_row_keeps_how_well_the_words_were_heard_but_not_the_words():
    r = run("click-search", Scripted([act('click @"search box"')], transcript="Click the search bar."))
    assert r.heard_overlap == 0.75
    assert "Click the search bar" not in json.dumps(asdict(r))


# -------------------------------------------------------------- cost guard
def guarded(phrase_ids, cap, backends):
    order = [(BY_ID[i], "Test") for i in phrase_ids]
    pcm = tone()
    wavs = {(p.id, "Test"): (pcm, voiced_span(pcm, RATE)) for p, _ in order}
    return asyncio.run(
        bs.bench_provider(
            Config(),
            "scripted:test",
            order,
            wavs,
            timeout=5.0,
            settle=0.3,
            max_model_turns=cap,
            make=maker(*backends),
            log=lambda line: None,
            lead_s=0.2,
        )
    )


IDS = ("next-tab", "click-search", "docs-tab", "previous-tab")


def test_the_cost_guard_stops_phrases_that_call_the_model_and_names_what_never_ran():
    # Astra: every phrase is a model turn, instant ones included.
    rows, info = guarded(IDS, 2, [Scripted([act("press control+tab")], think_s=0.05) for _ in range(2)])
    assert [r.phrase for r in rows] == ["next-tab", "click-search"]
    assert info["skipped"] == 2 and info["model_turns"] == 2
    assert info["never_ran"] == ["docs-tab", "previous-tab"]


def test_past_the_cap_instant_phrases_still_run_where_they_call_no_model():
    # Terra: next-tab ran with no model turn, so previous-tab may run past the cap.
    local = lambda: Scripted([act("press control+tab")], turn=False, think_s=0.05)  # noqa: E731
    model = Scripted([act('click @"search box"')], think_s=0.05)
    rows, info = guarded(IDS, 1, [local(), model, local()])
    assert [r.phrase for r in rows] == ["next-tab", "click-search", "previous-tab"]
    assert info["never_ran"] == ["docs-tab"]


def test_a_cap_of_zero_sends_nothing_that_might_call_the_model():
    rows, info = guarded(("next-tab", "click-search"), 0, [])
    assert rows == [] and info["never_ran"] == ["next-tab", "click-search"]


def test_the_default_cap_fits_one_round_of_every_phrase():
    assert build_parser().parse_args(["bench", "speech"]).max_model_turns == len(bs.PHRASES)
    order = bs.run_order(bs.PHRASES, ["A", "B", "C"])
    assert [p.id for p, _ in order[: len(bs.PHRASES)]] == [p.id for p in bs.PHRASES]


# -------------------------------------------------------------- plan usage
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


TID = "019b2c3d-4e5f-7a8b-9c0d-1e2f3a4b5c6d"


def test_plan_usage_keeps_known_numbers_only_and_error_class_names():
    limits = {
        "ordinaryUsageAllowed": True,
        "rateLimits": {
            "primary": {"usedPercent": 12.5, "windowDurationMins": 300, "resetsAt": 1766000000},
            "planType": "plus",
            "credits": {"hasCredits": False, "balance": "0"},
            "byId": {TID: {"usedPercent": 3}},
        },
        "accountId": 42,
        "email": "someone@example.com",
    }
    got = asyncio.run(bs.rate_limits(Codex({"account/rateLimits/read": limits})))
    assert got == {
        "numbers": {
            "rateLimits.primary.usedPercent": 12.5,
            "rateLimits.primary.windowDurationMins": 300,
            "rateLimits.primary.resetsAt": 1766000000,
        }
    }
    failing = Codex({"account/rateLimits/read": ProviderError("no limits for someone@example.com")})
    assert asyncio.run(bs.rate_limits(failing)) == {"error": "ProviderError"}

    class Backend:
        thread_ids = ["t1", "t2", "t3"]

    def usage(params):
        if params["threadId"] == "t3":
            raise ProviderError(f"thread {TID} not found")
        return {"usage": {TID: {"estimatedUsageCreditsMicros": 1500}}} if params["threadId"] == "t1" else {}

    client = Codex({"account/usage/read": usage})
    assert asyncio.run(bs.thread_usage(client, Backend())) == (1500, "no estimatedUsageCreditsMicros; ProviderError")

    nested = Codex({"account/usage/read": {"tokenUsage": {"estimatedUsageCreditsMicros": 700}}})
    assert asyncio.run(bs.thread_usage(nested, Backend())) == (2100, "")

    class Owned:
        thread_id = "t4"

    Owned.client = Codex({"account/usage/read": RuntimeError("not supported")})
    stray = Codex({})
    assert asyncio.run(bs.thread_usage(stray, Owned())) == (None, "RuntimeError")
    assert stray.asked == []


def test_rate_limit_deltas_are_per_window_and_say_when_a_window_rolled_over():
    before = {
        "rateLimits.primary.usedPercent": 10,
        "rateLimits.primary.resetsAt": 100,
        "rateLimits.secondary.usedPercent": 90,
        "rateLimits.secondary.resetsAt": 200,
    }
    after = dict(before) | {
        "rateLimits.primary.usedPercent": 13,
        "rateLimits.primary.resetsAt": 101,  # resetsAt jitters by a second between reads
        "rateLimits.secondary.usedPercent": 13,
        "rateLimits.secondary.resetsAt": 900,
    }
    assert bs.window_deltas(before, after) == {
        "rateLimits.primary": {"used_percent": 3},
        "rateLimits.secondary": {"rolled_over": True},
    }


# --------------------------------------------------------------------- CLI
def speech_args(tmp_path, **kw):
    return Namespace(
        **{
            "phrases": "next-tab",
            "voices": "Test",
            "providers": "fake:oracle",
            "out_dir": str(tmp_path),
            "timeout": 5.0,
            "settle": 0.3,
            "max_model_turns": 20,
            "json": None,
        }
        | kw
    )


def test_bench_speech_writes_results_from_cached_wavs_with_the_fake_backend(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(bs, "installed_voices", lambda: {"Test"})
    wav_dir = tmp_path / "wav"
    wav_dir.mkdir()
    with wave.open(str(wav_dir / "next-tab_Test.wav"), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(tone())
    assert asyncio.run(bs.bench_speech(speech_args(tmp_path), Config())) == 0
    body = json.loads((tmp_path / "results.json").read_text())
    (row,) = body["runs"]
    assert row["phrase"] == "next-tab" and row["matched"] and row["acks"][0]["line"] == "press control+tab"
    assert body["summary"][0]["n"] == 1 and "Synthetic voices" in body["label"]
    assert "Synthetic voices" in capsys.readouterr().out


def test_a_voice_say_does_not_have_stops_the_bench(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(bs, "installed_voices", lambda: {"Samantha", "Rishi"})
    args = speech_args(tmp_path, voices="Samantha,NoSuchVoice")
    assert asyncio.run(bs.bench_speech(args, Config())) == 2
    assert "NoSuchVoice" in capsys.readouterr().out
    assert not (tmp_path / "wav").exists()


def test_say_voice_list_parsing():
    listing = (
        "Samantha (English (US)) en_US    # Hello! My name is Samantha.\n"
        "Bad News            en_US    # Hello! My name is Bad News.\n"
        "Albert              en_US    # Hello! My name is Albert.\n"
        "Eddy (Spanish (Mexico)) es_MX    # ¡Hola! Me llamo Eddy.\n"
    )
    assert bs.parse_voices(listing) == {
        "Samantha (English (US))",
        "Samantha",
        "Bad News",
        "Albert",
        "Eddy (Spanish (Mexico))",
        "Eddy",
    }


def test_bench_speech_refuses_the_singular_provider_flag(monkeypatch, capsys):
    called = []

    async def fake_bench(args, cfg):
        called.append(args)
        return 0

    monkeypatch.setattr(bs, "bench_speech", fake_bench)
    args = build_parser().parse_args(["bench", "speech", "--provider", "gemini-live:gemini-4-live"])
    assert cmd_bench(args) == 2
    assert called == [] and "--providers" in capsys.readouterr().err
