"""Benchmark the parts of Cantata that run on this Mac: no network, no key, no input posted.

    .venv/bin/python scripts/bench_offline.py [--stt parakeet:v3,whisper:turbo] [--rounds 1]

1. Speech to text: macOS `say` speaks each phrase in each voice, and every
   installed speech model transcribes it. The time runs from "the audio is
   complete" to "the text is ready", with the model already loaded.
2. Instant commands: how long the matcher takes to recognise a request that
   needs no model. This is matching only, not the click or scroll that follows.

`say` voices are clean and synthetic. Expect a real voice in a real room to be
transcribed less accurately.
"""

from __future__ import annotations

import argparse
import re
import statistics
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from cantata import instant  # noqa: E402
from cantata.audio import local_speech  # noqa: E402

VOICES = ("Samantha", "Daniel", "Karen", "Moira", "Rishi")
PHRASES = (
    "Scroll down",
    "Open Safari",
    "Go to the next tab",
    "Search for flights to Lisbon in the browser",
    "Reply to the last email and say I will be there at five",
    "Find the budget spreadsheet in my downloads folder and open it",
)
INSTANT = ("scroll down", "next tab", "zoom in", "press cmd+t", "type hello", "open Safari")


def p95(xs: list[float]) -> float:
    return sorted(xs)[max(0, -(-95 * len(xs) // 100) - 1)]


def words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", text.lower().replace("5", "five"))


def speak(phrase: str, voice: str, folder: Path) -> tuple[bytes, float]:
    path = folder / "phrase.wav"
    subprocess.run(["say", "-v", voice, "-o", str(path), "--data-format=LEI16@16000", phrase], check=True)
    with wave.open(str(path)) as w:
        return w.readframes(w.getnframes()), w.getnframes() / w.getframerate()


def installed_voices() -> list[str]:
    listing = subprocess.run(["say", "-v", "?"], capture_output=True, text=True, check=True).stdout
    names = {line.split()[0] for line in listing.splitlines() if line.strip()}
    return [v for v in VOICES if v in names]


def bench_stt(specs: list[str], rounds: int) -> None:
    voices = installed_voices()
    with tempfile.TemporaryDirectory() as tmp:
        clips = [(p, *speak(p, v, Path(tmp))) for v in voices for p in PHRASES]
    print(f"Speech to text: {len(PHRASES)} phrases x {len(voices)} voices ({', '.join(voices)}) x {rounds} rounds")
    print(f"clip length: median {statistics.median(s for _, _, s in clips):.1f} s")
    for spec in specs:
        if why := local_speech.problem(spec):
            print(f"  {spec}: skipped ({why})")
            continue
        model = local_speech.Model(spec)
        model.transcribe(clips[0][1], local_speech.RATE)  # warm up
        times, right = [], 0
        for _ in range(rounds):
            for phrase, pcm, _ in clips:
                t0 = time.perf_counter()
                text = model.transcribe(pcm, local_speech.RATE)
                times.append((time.perf_counter() - t0) * 1000)
                right += words(text) == words(phrase)
        print(
            f"  {spec}: median {statistics.median(times):.0f} ms, p95 {p95(times):.0f} ms, "
            f"every word right {right}/{len(times)}"
        )


def bench_instant(n: int = 2000) -> None:
    times = []
    for _ in range(n):
        for text in INSTANT:
            t0 = time.perf_counter()
            hit = instant.match(text)
            times.append((time.perf_counter() - t0) * 1000)
            if hit is None:
                raise SystemExit(f"{text!r} is no longer an instant command: update INSTANT")
    print(f"Instant commands: median {statistics.median(times):.3f} ms, p95 {p95(times):.3f} ms ({len(times)} matches)")


def main() -> int:
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--stt", default=",".join(local_speech.MODELS), help="comma list of speech models")
    a.add_argument("--rounds", type=int, default=1)
    args = a.parse_args()
    if sys.platform != "darwin":
        print("this benchmark uses the macOS `say` voices", file=sys.stderr)
        return 2
    bench_stt([s for s in args.stt.split(",") if s], args.rounds)
    bench_instant()
    return 0


if __name__ == "__main__":
    sys.exit(main())
