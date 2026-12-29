#!/usr/bin/env python3
"""How often Only my voice (live/voiceprint.py) is wrong, and how long a check takes, on recorded speech.

    .venv/bin/python scripts/bench_voiceprint.py FOLDER [--cut | --long] [--half a|b] [--noise DB] [--enrol-from FOLDER] [--model FILE]

FOLDER holds one speaker's clips as SPEAKER_anything.wav, mono 16 kHz, at least 6 clips each. Each speaker enrols
on about 16 s of speech, through the same code as `cantata voiceprint enroll`. Every other clip then goes through
the Live segmenter and the check, against the voiceprint of the speaker (wrong when rejected) and of everybody else
(wrong when accepted). --cut also tries the first 0.4 to 3 s of voice of each clip, for sets with only whole
sentences. --long instead joins a speaker's clips into requests with 3 to 20 s of speech, and puts somebody else's
words before, after or inside a request. --half keeps half of the speakers: choose bars on one half and report the other. --noise adds pink noise
at that signal-to-noise ratio, to the test clips only. --enrol-from enrols on the clips of the same names there,
such as another microphone's. --model tries another ONNX model that takes Kaldi filter banks.

It needs the local-stt extra and `cantata voiceprint install`. It downloads and records nothing. Good sets: VCTK
0.92 (CC BY 4.0, one room, two microphones), EdAcc (CC BY-SA 4.0, video calls) and CMU ARCTIC (Indian voices).
"""

from __future__ import annotations

import argparse
import collections
import itertools
import statistics
import time
import wave
import zlib
from pathlib import Path
from typing import Callable

import numpy as np

from cantata.live import voiceprint
from cantata.live.speech import RATE, Segmenter, Utterance

CUTS_S = [0.4, 0.6, 0.8, 1.0, 1.5, 2.0, 3.0]
EDGES_S = [0.25, 0.5, 0.75, 1.0, 1.5, 2.0, 2.8, 5.0, 8.0, 15.0, 30.0]
LONG_S = [3.0, 6.0, 10.0, 20.0]
MIXED_S = [0.5, 1.0, 1.5, 2.0, 3.0]
ENROL_S = 16.0


def read(path: Path) -> np.ndarray:
    with wave.open(str(path)) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (RATE, 1, 2), f"{path}: not mono 16 kHz PCM16"
        return voiceprint.floats(w.readframes(w.getnframes()))


def pcm(x: np.ndarray) -> bytes:
    return (np.clip(x, -1, 1) * 32767).astype("<i2").tobytes()


def quiet(x: np.ndarray, seconds: float, rng: np.random.Generator) -> np.ndarray:
    """The room of recording x, from its quietest 20 ms frames."""
    frames = x[: len(x) // 320 * 320].reshape(-1, 320)
    level = (frames**2).mean(1)
    calm = np.flatnonzero(level <= np.percentile(level, 15))
    return frames[rng.choice(calm, int(seconds * 50))].reshape(-1)


def pink(n: int, rng: np.random.Generator) -> np.ndarray:
    spectrum = np.fft.rfft(rng.standard_normal(n)) / np.sqrt(np.maximum(1, np.arange(n // 2 + 1)))
    out = np.fft.irfft(spectrum, n)
    return out / out.std()


def loud(x: np.ndarray) -> float:
    """The level of the voice in x: the RMS of its louder third."""
    return float(np.sqrt(np.sort(x**2)[-len(x) // 3 :].mean()))


def cut(x: np.ndarray, seconds: float, slack: float = 1.6) -> np.ndarray | None:
    """x from its first voice to where it holds `seconds` of voice, or None when it is too short or has long pauses."""
    level = 10 * np.log10((x[: len(x) // 320 * 320].reshape(-1, 320) ** 2).mean(1) + 1e-12)
    voiced = np.flatnonzero(level > max(level.max() - 25, min(np.percentile(level, 10) + 10, level.max() - 15)))
    need = round(seconds * 50)
    if len(voiced) <= need or voiced[need] - voiced[0] > slack * need:
        return None
    return x[voiced[0] * 320 : voiced[need] * 320]


def utterances(x: np.ndarray, noise: float | None, rng: np.random.Generator) -> list[bytes]:
    """What Live hears of clip x, said in its own quiet room."""
    x = np.concatenate([quiet(x, 0.6, rng), x, quiet(x, 1.0, rng)])
    if noise is not None:
        x = x + pink(len(x), rng) * loud(x) / 10 ** (noise / 20)
    data, segmenter, step = pcm(x), Segmenter(voiceprint.SILENCE_S), RATE // 25 * 2
    events = [e for i in range(0, len(data), step) for e in segmenter.feed(data[i : i + step], RATE)]
    return [e.pcm16 for e in events if isinstance(e, Utterance)]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", type=Path)
    ap.add_argument("--cut", action="store_true")
    ap.add_argument("--long", action="store_true")
    ap.add_argument("--half", choices=["a", "b"])
    ap.add_argument("--noise", type=float)
    ap.add_argument("--enrol-from", type=Path)
    ap.add_argument("--model", type=Path)
    args = ap.parse_args()
    embed = voiceprint.embedder(args.model)

    clips: dict[str, list[Path]] = collections.defaultdict(list)
    for path in sorted(args.folder.glob("*.wav")):
        clips[path.stem.split("_")[0]].append(path)
    names = sorted(s for s, c in clips.items() if len(c) >= 6)
    if args.half:
        names = names[args.half == "b" :: 2]

    prints, tests, spare, rngs = {}, [], {}, {}
    for name in names:
        rng = rngs[name] = np.random.default_rng(zlib.crc32(name.encode()))
        enrol, seconds, rest = [], 0.0, []
        for path in (clips[name][i] for i in rng.permutation(len(clips[name]))):
            x = read(path)
            spoken = voiceprint.speech_only(x)[1]
            if seconds < ENROL_S and spoken >= 1.2:
                source = read(args.enrol_from / path.name) if args.enrol_from else x
                enrol += [source[: 6 * RATE], quiet(source, 1.0, rng)]
                seconds += min(spoken, 6)
            else:
                rest.append(x)
        try:
            prints[name] = voiceprint.enroll(pcm(np.concatenate(enrol)), RATE, embed)
        except (voiceprint.VoiceprintError, ValueError) as exc:
            print(f"{name}: not enrolled, {exc}")
            continue
        spare[name] = [x for x in rest if voiceprint.speech_only(x)[1] >= 0.6]
        for x in rest if not args.long else []:
            for part in [x] + [c for s in CUTS_S if args.cut and (c := cut(x, s)) is not None]:
                tests += [(name, u) for u in utterances(part, args.noise, rng)]

    order = sorted(prints)
    gates = voiceprint.VoiceGate(np.stack([prints[n] for n in order]).T, embed)  # one column for each voiceprint

    def judge(data: bytes) -> tuple[float, np.ndarray, float]:
        """Seconds of speech, by how much the worst window is over its bar for each voiceprint, and ms."""
        start = time.perf_counter()
        over = np.min([similar - voiceprint.bar_for(s) for s, similar in gates.compare(data)], axis=0)
        ms = (time.perf_counter() - start) * 1000
        return voiceprint.speech_only(voiceprint.floats(data))[1], over, ms

    if args.long:
        tests = [
            (name, u)
            for name in order
            for seconds in LONG_S
            for _ in range(3)
            if (x := talk(spare[name], seconds, rngs[name])) is not None
            for u in utterances(x, args.noise, rngs[name])
        ]
    rows = collections.defaultdict(lambda: ([], [], []))  # bucket -> own, others, ms
    for name, data in tests:
        spoken, over, ms = judge(data)
        edge = next((lo for lo, hi in zip(EDGES_S, EDGES_S[1:]) if lo <= spoken < hi), None)
        if edge is None:
            continue
        own, others, times = rows[edge]
        own.append(over[order.index(name)])
        others += [v for n, v in zip(order, over) if n != name]
        times.append(ms)

    print(f"{args.folder.name}: {len(order)} speakers, {len(tests)} utterances")
    print("speech        own voice rejected   others accepted      check, ms p50 / p95")
    for lo, hi in zip(EDGES_S, EDGES_S[1:]):
        if lo not in rows:
            continue
        own, others, times = rows[lo]
        no, yes = sum(v < 0 for v in own), sum(v >= 0 for v in others)
        p95 = sorted(times)[int(0.95 * (len(times) - 1))]
        print(
            f"{lo:>4}-{hi:<4} s  {100 * no / len(own):5.1f} % ({no}/{len(own)})".ljust(35),
            f"{100 * yes / max(1, len(others)):5.1f} % of {len(others)}".ljust(21),
            f"{statistics.median(times):.0f} / {p95:.0f}",
        )
    if args.long:
        mixed(order, spare, rngs, judge)


def talk(clips: list[np.ndarray], seconds: float, rng: np.random.Generator) -> np.ndarray | None:
    """`seconds` of voice from one speaker's clips, 0.15 to 0.45 s apart and as loud as somebody near the microphone,
    or None when there is not enough."""
    parts, have = [], 0.0
    for i in rng.permutation(len(clips)):
        x = clips[i]
        voice = np.flatnonzero((x[: len(x) // 320 * 320].reshape(-1, 320) ** 2).mean(1) > (x**2).max() / 10**3.5)
        x = x[voice[0] * 320 : (voice[-1] + 1) * 320]
        parts += [x, quiet(clips[i], rng.uniform(0.15, 0.45), rng)]
        have += voiceprint.speech_only(x)[1]
        if have >= seconds * 1.1:
            x = cut(np.concatenate(parts), seconds, slack=3)
            return x if x is None else x * 0.1 / loud(x)
    return None


def mixed(names: list[str], clips: dict, rngs: dict, judge: Callable) -> None:
    """How often an utterance of one speaker passes with somebody else's words before, after or inside it."""
    passed = collections.defaultdict(list)
    for name in names:
        rng = rngs[name]
        for seconds, db, own in itertools.product(MIXED_S, (0, -15), (3, 3, 6, 6)):
            other = names[(names.index(name) + rng.integers(1, len(names))) % len(names)]
            me, them = talk(clips[name], own, rng), talk(clips[other], seconds, rng)
            if me is None or them is None:
                continue
            them = them * loud(me) / loud(them) * 10 ** (db / 20)
            gap = quiet(clips[name][0], 0.2, rng)
            at = int(rng.choice([0, len(me) // 2, len(me)]))
            heard = utterances(np.concatenate([me[:at], gap, them, gap, me[at:]]), None, rng)
            if len(heard) == 1:  # Live heard one utterance, not two
                passed[seconds, db].append(judge(heard[0])[1][names.index(name)] >= 0)
    print("somebody else's words in it   accepted, as loud    accepted, 15 dB quieter")
    for seconds in MIXED_S:
        cells = [f"{100 * np.mean(v):5.1f} % of {len(v)}" for db in (0, -15) if (v := passed[seconds, db])]
        print(f"{seconds:>4} s".ljust(29), "        ".join(cells))


if __name__ == "__main__":
    main()
