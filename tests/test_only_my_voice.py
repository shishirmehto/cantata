"""Only my voice: Live acts on the enrolled person's speech, on nobody else's, and on a stop from anyone.

The voices are two buzzes of different pitch, and the speaker model is their spectrum, so nothing here needs the
real model. scripts/bench_voiceprint.py measures that one on recorded people."""

import array
import asyncio
import io
import json
import math
import os
import sys
import threading
import types

import pytest
from test_live_transcript import FakeTurns, ScriptedSTT, after_stop, mac_session, until
from test_live_transcript import quick_results as quick_results

from cantata import cli
from cantata.audio import local_speech
from cantata.live import voiceprint
from cantata.live.transcript import transcript_backend
from cantata.live.voiceprint import VoiceGate, VoiceprintError
from cantata.server.session import HEADER

np = pytest.importorskip("numpy", reason="the local-stt extra needs Python 3.12 or 3.13")

ME, OTHER = 20, 7  # samples in half a wave


def quiet(seconds: float, rate: int = 24_000) -> bytes:
    return bytes(2 * int(seconds * rate))


def voice(who: int, seconds: float, rate: int = 24_000) -> bytes:
    """PCM16 with a 4 Hz syllable rhythm, as in test_live_transcript.speech."""
    out = array.array("h", bytes(2 * int(seconds * rate)))
    for i in range(len(out)):
        level = 2200 * (0.7 + 0.3 * math.sin(2 * math.pi * 4 * i / rate))
        out[i] = int(level) * (1 if (i // who) % 2 else -1)
    return out.tobytes()


def spectrum(wave):
    """Stands in for the speaker model: the same buzz gives the same vector, whatever its length."""
    power = np.abs(np.fft.rfft(wave)) ** 2
    bands = np.array([band.sum() for band in np.array_split(power, voiceprint.SIZE)])
    return voiceprint.unit(bands.astype(np.float32))


READING = b"".join(voice(ME, 3.0) + quiet(1.0) for _ in range(4))


@pytest.fixture
def enrolled(monkeypatch, tmp_path):
    """A Mac with the runtime, the model and a voiceprint of ME. Returns the data folder."""
    monkeypatch.setattr(local_speech, "python_supported", lambda: True)
    monkeypatch.setattr(local_speech, "runtime_available", lambda: True)
    monkeypatch.setattr(local_speech, "has_files", lambda model: True)
    monkeypatch.setattr(voiceprint, "embedder", lambda: spectrum)
    home = tmp_path / "home"
    voiceprint.save(voiceprint.path_in(home), voiceprint.enroll(READING, 24_000, spectrum))
    return home


class LiveApp:
    """A session whose client asked for Live over the wire, with the transcript core behind it."""

    def __init__(self, monkeypatch, home, turns, stt):
        self.session, self.client = mac_session()
        self.session.cfg.data_dir = str(home)
        self.events: list[dict] = []
        send = self.client.send

        async def record(msg):
            if isinstance(msg, str):
                self.events.append(json.loads(msg))
            await send(msg)

        self.client.send = record
        monkeypatch.setattr(
            "cantata.live.make_backend", lambda spec, cfg, **kw: transcript_backend(turns, cfg, stt=stt)
        )

    async def start(self, **data):
        await self.session.receive(json.dumps({"type": "live.start", "data": data}))

    async def hear(self, pcm: bytes):
        pcm = quiet(0.3) + pcm + quiet(0.9)
        for n, i in enumerate(range(0, len(pcm), 4800)):
            await self.session.receive(HEADER.pack(2, self.session.clock.now(), n) + pcm[i : i + 4800])

    def data(self, kind: str) -> list[dict]:
        return [e["data"] for e in self.events if e["type"] == kind]

    @property
    def ignored(self) -> int:
        return sum(1 for d in self.data("live.activity") if d.get("ignored"))


def test_live_acts_on_the_enrolled_voice_and_shows_a_hint_for_another_one(monkeypatch, enrolled):
    turns = FakeTurns([])
    app = LiveApp(monkeypatch, enrolled, turns, ScriptedSTT("delete my files", "close the window", "next tab"))

    async def run():
        await app.start(only_my_voice=True)
        await app.hear(voice(OTHER, 1.5))
        await app.hear(voice(OTHER, 0.6))
        await until(lambda: app.ignored == 2)
        await app.hear(voice(ME, 0.6))
        await until(lambda: app.client.lines)
        await app.session.live_stop()

    asyncio.run(run())
    assert app.data("live.state")[0]["only_my_voice"] is True
    assert app.client.lines == ["press control+tab"] and turns.texts == []
    assert [d["text"] for d in app.data("live.transcript")] == ["next tab"]  # what others said is not passed on
    assert {"who": "user", "active": False, "ignored": True} in app.data("live.activity")


@pytest.mark.parametrize(
    "said",
    [
        voice(ME, 3.5) + voice(OTHER, 2.0),
        voice(OTHER, 2.0) + voice(ME, 3.5),
        voice(ME, 3.5) + quiet(0.4) + voice(OTHER, 2.0) + quiet(0.4) + voice(ME, 3.5),
        voice(ME, 12.0) + voice(OTHER, 2.0),
    ],
    ids=["me-then-other", "other-then-me", "other-in-the-middle", "other-after-a-long-request"],
)
def test_an_utterance_with_somebody_elses_words_in_it_is_ignored(monkeypatch, enrolled, said):
    turns = FakeTurns([])
    app = LiveApp(monkeypatch, enrolled, turns, ScriptedSTT("open my notes and delete them all", "next tab"))

    async def run():
        await app.start(only_my_voice=True)
        await app.hear(said)
        await until(lambda: app.ignored == 1)
        await app.hear(voice(ME, 12.0))  # a long request of my own is fine
        await until(lambda: app.client.lines)
        await app.session.live_stop()

    asyncio.run(run())
    assert turns.texts == [] and app.client.lines == ["press control+tab"]


def test_a_stop_from_anyone_stops_the_running_turn(monkeypatch, enrolled):
    turns = FakeTurns(["wait", ("act", {"lines": ["press tab"]})])
    app = LiveApp(monkeypatch, enrolled, turns, ScriptedSTT("fill in the form", "Stop!"))

    async def run():
        await app.start(only_my_voice=True)
        await app.hear(voice(ME, 1.0))
        await until(lambda: turns.texts)
        await app.hear(voice(OTHER, 0.4))
        await until(lambda: app.session.fresh_after is not None)  # Session.stop ran
        await after_stop(app.session)
        turns.gate.set()
        await asyncio.sleep(0.05)
        await app.session.live_stop()

    asyncio.run(run())
    assert app.client.lines == [] and turns.results == [] and app.ignored == 0


def test_the_check_runs_beside_the_transcription(monkeypatch, enrolled):
    checked = threading.Event()

    class WaitsForTheCheck(ScriptedSTT):
        async def transcribe(self, pcm, rate):
            assert await asyncio.to_thread(checked.wait, 3), "the check waits for the transcript"
            return await super().transcribe(pcm, rate)

    def embed(wave):
        checked.set()
        return spectrum(wave)

    app = LiveApp(monkeypatch, enrolled, FakeTurns(), WaitsForTheCheck("next tab"))

    async def run():
        await app.start(only_my_voice=True)
        app.session.live.backend.voice_gate.embed = embed
        await app.hear(voice(ME, 0.6))
        await until(lambda: app.client.lines)
        await app.session.live_stop()

    asyncio.run(run())
    assert app.client.lines == ["press control+tab"]


def test_a_stop_during_the_check_drops_what_was_said_before_it(monkeypatch, enrolled):
    go = threading.Event()
    stt = ScriptedSTT("next tab")
    app = LiveApp(monkeypatch, enrolled, FakeTurns(), stt)

    def slow(wave):
        go.wait(3)
        return spectrum(wave)

    async def run():
        await app.start(only_my_voice=True)
        app.session.live.backend.voice_gate.embed = slow
        await app.hear(voice(ME, 0.6))
        await until(lambda: stt.calls == 1)
        await app.session.stop()
        await after_stop(app.session)
        go.set()
        await asyncio.sleep(0.1)
        await app.session.live_stop()

    asyncio.run(run())
    assert app.client.lines == []


def test_speech_that_cannot_be_checked_is_ignored_with_the_hint(monkeypatch, enrolled):
    def broken(wave):
        raise RuntimeError("no such operator")

    app = LiveApp(monkeypatch, enrolled, FakeTurns(), ScriptedSTT("next tab"))

    async def run():
        await app.start(only_my_voice=True)
        app.session.live.backend.voice_gate.embed = broken
        await app.hear(voice(ME, 0.6))
        await until(lambda: app.ignored == 1)
        await app.session.live_stop()

    asyncio.run(run())
    assert app.client.lines == []


def test_a_client_that_does_not_ask_for_it_gets_everyone(monkeypatch, enrolled):
    app = LiveApp(monkeypatch, enrolled, FakeTurns(), ScriptedSTT("next tab"))

    async def run():
        await app.start()  # an app from before the setting
        await app.hear(voice(OTHER, 0.6))
        await until(lambda: app.client.lines)
        await app.session.live_stop()

    asyncio.run(run())
    assert app.client.lines == ["press control+tab"] and app.data("live.state")[0]["only_my_voice"] is False


def test_the_setting_changes_while_live_runs_and_says_what_is_in_force(monkeypatch, enrolled):
    app = LiveApp(monkeypatch, enrolled, FakeTurns(), ScriptedSTT("close the window", "next tab"))

    async def run():
        await app.start()
        agent = app.session.live
        await app.start(only_my_voice=True)
        await app.hear(voice(OTHER, 0.6))
        await until(lambda: app.ignored == 1)
        await app.start(only_my_voice=False)
        await app.hear(voice(OTHER, 0.6))
        await until(lambda: app.client.lines)
        voiceprint.path_in(enrolled).unlink()
        await app.start(only_my_voice=True)
        same = app.session.live is agent
        await app.session.live_stop()
        return same

    assert asyncio.run(run())  # Live never restarted
    assert app.client.lines == ["press control+tab"]
    states = [(d["on"], d.get("only_my_voice"), d.get("error")) for d in app.data("live.state")]
    assert states == [
        (True, False, None),
        (True, True, None),
        (True, False, None),
        (True, False, voiceprint.NO_VOICEPRINT),
        (False, None, None),
    ]


def test_live_does_not_start_without_a_voiceprint(monkeypatch, enrolled):
    voiceprint.path_in(enrolled).unlink()
    app = LiveApp(monkeypatch, enrolled, FakeTurns(), ScriptedSTT())
    asyncio.run(app.start(only_my_voice=True))
    assert app.session.live is None
    assert [(d["on"], d["error"]) for d in app.data("live.state")] == [(False, voiceprint.NO_VOICEPRINT)]


def test_a_brain_without_on_device_speech_says_so(monkeypatch, enrolled):
    monkeypatch.setattr(local_speech, "runtime_available", lambda: False)
    monkeypatch.setitem(sys.modules, "numpy", None)  # it comes with the same extra
    app = LiveApp(monkeypatch, enrolled, FakeTurns(), ScriptedSTT())
    asyncio.run(app.start(only_my_voice=True))
    assert [(d["on"], d["error"]) for d in app.data("live.state")] == [(False, local_speech.NO_RUNTIME)]


def test_a_live_model_that_gets_the_microphone_itself_never_claims_to_filter(monkeypatch, enrolled):
    from cantata.live.fake import FakeLiveBackend

    app = LiveApp(monkeypatch, enrolled, FakeTurns(), ScriptedSTT())
    monkeypatch.setattr("cantata.live.make_backend", lambda spec, cfg, **kw: FakeLiveBackend())

    async def run():
        await app.start(only_my_voice=True)
        await app.session.live_stop()

    asyncio.run(run())
    assert [(d["on"], d.get("only_my_voice")) for d in app.data("live.state")][0] == (True, False)


# ------------------------------------------------------------------ enrolment and the file
@pytest.fixture
def command(monkeypatch, enrolled, tmp_path, capsys):
    """`cantata voiceprint ACTION` on the enrolled Mac: (exit code, output)."""
    config = tmp_path / "config.toml"
    config.write_text(f"data_dir = {json.dumps(str(enrolled))}\n", encoding="utf-8")

    def run(action: str, recording: bytes = b"") -> tuple[int, str]:
        monkeypatch.setattr("sys.stdin", types.SimpleNamespace(buffer=io.BytesIO(recording)))
        return cli.main(["voiceprint", "--config", str(config), action]), capsys.readouterr().out.strip()

    return run


def test_enroll_check_and_delete(command, enrolled):
    assert command("status") == (0, "ready")
    assert command("delete") == (0, "missing") and command("status") == (0, "missing")
    assert os.listdir(enrolled) == []
    assert command("enroll", READING) == (0, "ready") and command("status") == (0, "ready")
    assert os.listdir(enrolled) == ["voiceprint.json"]  # numbers only, never the recording
    saved = json.loads((enrolled / "voiceprint.json").read_text(encoding="utf-8"))
    assert set(saved) == {"version", "model", "vector"} and len(saved["vector"]) == 192


def test_the_voiceprint_is_private_to_the_user(enrolled):
    path = voiceprint.path_in(enrolled)
    assert (path.stat().st_mode & 0o777, enrolled.stat().st_mode & 0o777) == (0o600, 0o700)


@pytest.mark.parametrize(
    "recording, why",
    [
        (b"", "heard only 0 s of speech"),
        (voice(ME, 3.0) + quiet(1.0), "heard only 3 s of speech"),
        ((voice(ME, 3.0) + quiet(1.0)) * 2 + (voice(OTHER, 3.0) + quiet(1.0)) * 2, "more than one voice"),
    ],
)
def test_a_recording_that_cannot_be_used_keeps_the_earlier_voiceprint(command, enrolled, recording, why):
    before = voiceprint.path_in(enrolled).read_bytes()
    code, out = command("enroll", recording)
    assert code == 1 and out.startswith("error Cantata heard") and why in out and "\n" not in out
    assert voiceprint.path_in(enrolled).read_bytes() == before and os.listdir(enrolled) == ["voiceprint.json"]


@pytest.mark.parametrize(
    "content",
    [
        "",
        "[]",
        '{"model": "another-model", "vector": [1]}',
        json.dumps({"model": voiceprint.MODEL.folder, "vector": [0.0] * 192}),
        json.dumps({"model": voiceprint.MODEL.folder, "vector": ["a"] * 192}),
        json.dumps({"model": voiceprint.MODEL.folder, "vector": [1.0] * 191}),
    ],
)
def test_a_broken_voiceprint_counts_as_none(command, enrolled, content):
    voiceprint.path_in(enrolled).write_text(content, encoding="utf-8")
    assert command("status") == (0, "missing")
    with pytest.raises(VoiceprintError, match="cannot be used. Record your voice first"):
        VoiceGate.load(enrolled)


def test_status_says_what_is_missing(command, monkeypatch):
    monkeypatch.setattr(local_speech, "has_files", lambda model: False)
    assert command("status") == (0, "missing")
    assert command("enroll", READING) == (1, f"error {voiceprint.NO_MODEL}")
    monkeypatch.setattr(local_speech, "runtime_available", lambda: False)
    assert command("status") == (0, "needs-runtime")
    monkeypatch.setattr(local_speech, "python_supported", lambda: False)
    assert command("status") == (0, "unavailable")


def test_install_fetches_the_pinned_voice_model(command, monkeypatch):
    fetched = []
    monkeypatch.setattr(local_speech, "fetch", lambda model, progress: fetched.append(model) or progress(0.5))
    assert command("install") == (0, "progress 0.50\nready")
    assert fetched == [voiceprint.MODEL]


# ------------------------------------------------------------------ the check
@pytest.mark.parametrize(
    "seconds, similarity, mine",
    [(0.4, 0.25, False), (0.4, 0.33, True), (2.0, 0.33, False), (2.0, 0.45, True)],
)
def test_short_speech_needs_less_likeness_than_long_speech(seconds, similarity, mine):
    utterance = quiet(0.3, 16_000) + voice(ME, seconds, 16_000) + quiet(0.7, 16_000)

    async def check():
        gate = VoiceGate(np.array([1.0, 0.0]), lambda wave: np.array([similarity, math.sqrt(1 - similarity**2)]))
        return await gate.check(utterance)

    assert asyncio.run(check()) is mine


def test_only_the_speech_of_an_utterance_is_compared():
    click = array.array("h", [9000, -9000] * 140).tobytes()  # 17 ms
    pcm = quiet(3.0, 16_000) + click + quiet(1.0, 16_000) + voice(ME, 1.5, 16_000) + quiet(2.0, 16_000)
    wave, seconds = voiceprint.speech_only(voiceprint.floats(pcm))
    assert seconds == pytest.approx(1.5, abs=0.05)
    assert len(wave) / 16_000 == pytest.approx(1.5 + 0.16, abs=0.05)  # and 80 ms on each side
