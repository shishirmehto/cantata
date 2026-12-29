"""Utterances in the Live microphone stream, found on the Mac.

An energy VAD over a noise floor that follows the room. `Segmenter.feed`
takes each PCM16 chunk as it arrives and returns what happened in it: voice
started, an utterance ended (its audio at 16 kHz), or an utterance ended that
is no request (too little voice, or a steady sound such as a fan). It is
synchronous and keeps no clock of its own beyond time.monotonic() for when
the voice last sounded, so every Live backend that listens on the Mac shares
it.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Literal

from .base import resample_pcm16

RATE = 16_000  # utterances come out at this rate: speech needs no more
PREROLL_S = 0.3  # keep the start of a word the VAD caught late
MAX_UTTERANCE_S = 30.0  # also while the user keeps talking: a request goes out by then
MIN_VOICED_S = 0.25  # less voiced audio than this is noise, not a request
FLOOR_MIN = 1e-3  # -60 dBFS; digital silence must not pin the floor at zero
FLOOR_SEED_MAX = 0.02  # a loud first chunk is speech, not the room
FLOOR_RISE_DB_S = 6.0  # toward a louder quiet chunk
FLOOR_FALL_S = 1.0  # the floor falls only to what a whole second of quiet stayed under: a dropout is not the room
VOICE_MARGIN = 3.16  # voiced means +10 dB over the noise floor
STEADY_S = 3.0  # this long a voiced sound with no syllable rhythm is a fan, not a voice
STEADY_DB = 3.0  # chunk levels within this spread (10th to 90th percentile) are steady; speech swings far more


def rms(pcm: bytes) -> float:
    """RMS of PCM16LE over the whole chunk, as a fraction of full scale."""
    import array

    a = array.array("h")
    a.frombytes(pcm[: len(pcm) // 2 * 2])
    return math.sqrt(sum(x * x for x in a) / len(a)) / 32768 if a else 0.0


def dbfs(level: float) -> float:
    return 20 * math.log10(max(level, FLOOR_MIN))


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


@dataclass(frozen=True)
class Started:
    """Voice began: an utterance is open."""


@dataclass(frozen=True)
class Utterance:
    """What the user said, from just before the voice to the quiet that ended it."""

    pcm16: bytes  # mono PCM16 at RATE
    seconds: float
    voiced_s: float
    floor_dbfs: float  # the room's level when it ended
    speech_end_t: float  # time.monotonic() when its last voiced chunk arrived


@dataclass(frozen=True)
class Dropped:
    """An utterance ended but is no request."""

    reason: Literal["short", "noise"]  # short: under MIN_VOICED_S of voice (a click, a cough); noise: a steady sound
    seconds: float
    floor_dbfs: float


class Segmenter:
    """Splits a PCM16 stream into utterances.

    An utterance opens on the first voiced chunk (with PREROLL_S of what came before) and ends
    after `silence_s` of quiet, or at MAX_UTTERANCE_S while the user keeps talking. Each end is
    an Utterance or a Dropped, never both."""

    def __init__(self, silence_s: float):
        self.silence_s = silence_s
        self.floor = NoiseFloor()
        self.speaking = False
        self._speech: list[bytes] = []
        self._preroll: list[bytes] = []
        self._quiet_s = 0.0
        self._voiced_s = 0.0
        self._voiced_t = 0.0

    def feed(self, pcm: bytes, rate: int) -> list[Started | Utterance | Dropped]:
        """What this chunk of mono PCM16 at `rate` started or ended, in order."""
        events: list[Started | Utterance | Dropped] = []
        dur = len(pcm) / 2 / rate
        if self.floor.voiced(pcm, dur, self.speaking):
            if not self.speaking:
                self.speaking = True
                self._voiced_s = 0.0
                self._speech = list(self._preroll)
                events.append(Started())
            self._quiet_s = 0.0
            self._voiced_s += dur
            self._voiced_t = time.monotonic()
            self._speech.append(pcm)
        elif not self.speaking:
            self._preroll.append(pcm)
            while len(self._preroll) > 1 and sum(len(p) for p in self._preroll[1:]) / 2 / rate >= PREROLL_S:
                self._preroll.pop(0)
            return events
        else:
            self._speech.append(pcm)
            self._quiet_s += dur
        spoken = sum(len(p) for p in self._speech) / 2 / rate
        if self._quiet_s >= self.silence_s or spoken >= MAX_UTTERANCE_S:
            events.append(self._end(rate))
        return events

    def _end(self, rate: int) -> Utterance | Dropped:
        self.speaking = False
        self._preroll = []
        speech, self._speech = b"".join(self._speech), []
        self._quiet_s = 0.0
        floor = dbfs(self.floor.level or 0)
        if self._voiced_s < MIN_VOICED_S:
            return Dropped("short", len(speech) / 2 / rate, floor)
        pcm16 = resample_pcm16(speech, rate, RATE)
        seconds = len(pcm16) / 2 / RATE
        if self.floor.noise:
            return Dropped("noise", seconds, floor)
        return Utterance(pcm16, seconds, self._voiced_s, floor, self._voiced_t)
