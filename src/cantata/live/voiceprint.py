"""Only my voice: Live acts only on speech that sounds like the person who enrolled.

    enrol   sentences read out loud -> utterances (speech.py) -> speech only -> one embedding per second of it
            -> their mean, the voiceprint -> data_dir/voiceprint.json, for this user account only
    check   an utterance -> speech only -> windows of 2 s -> embeddings -> cosine similarity with the voiceprint
            -> mine when every window is

The voiceprint is 192 numbers. The recording it is made from is dropped, and nothing leaves this computer.
The model is CAM++ (3D-Speaker, Apache-2.0) on ONNX Runtime, fetched once like the speech models and checked
against its hash.

Short speech says little about who spoke, so the less there is, the lower the bar (bar_for): a short command in
doubt runs. scripts/bench_voiceprint.py measures what each bar costs.

Live acts on the whole utterance, so all of it is compared. Two people who talk without a pause make one utterance,
and it is rejected whole: cutting the other person out would run half a sentence.

This is a convenience, not security: a recording of the user passes, and so may a similar voice. A second of somebody
else's speech inside the user's own passes half of the time, and half a second always does.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Iterator

from ..audio import local_speech
from .base import log
from .speech import RATE, Segmenter, Utterance

if TYPE_CHECKING:
    import numpy as np

FILE_NAME = "voiceprint.json"
MODEL = local_speech.LocalModel(
    "campplus-zh-en-advanced",
    "csukuangfj/speaker-embedding-models",
    "7829dca2f727a909e19d85983779c16db91a8f98",
    {
        "model.onnx": (
            "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx",
            28281165,
            "53cab20ba8f2eb2f6e2d89ecc18e88ef3222169b61b4419cbc13666744a4574b",
        )
    },
    "campplus",
    "",
)
SIZE = 192  # numbers in an embedding
THREADS = 2  # Parakeet uses 4 at the same time
FRAME = RATE // 50  # 20 ms
WINDOW_S = 2.0  # speech compared at once. Shorter misses the user more often, longer misses somebody else's words
PEAK_S = 1.0  # speech is loud next to what is around it, so that a quiet second voice counts too
PIECE_S = 1.0  # enrolled in pieces as long as a command: they match short commands better than whole sentences
MIN_ENROL_S = 8.0  # speech, without the pauses
MIN_ALIKE = 0.30  # the least alike sentences of one reader: 0.36 or more in tests; with a second reader 0.26 or less
SILENCE_S = 0.7  # as in Live (transcript.MIN_SILENCE_MS)
NO_VOICEPRINT = "Record your voice first, in Settings > Voice."
NO_MODEL = "The voice model is missing. Record your voice again in Settings > Voice, or run: cantata voiceprint install"

Embed = Callable[["np.ndarray"], "np.ndarray"]  # mono float32 speech at RATE -> a vector of length 1


class VoiceprintError(RuntimeError):
    """Only my voice cannot run, or a recording cannot be used. The message is for the user."""


def bar_for(speech_s: float) -> float:
    """The similarity that counts as the enrolled voice, by seconds of speech."""
    return min(0.35, max(0.30, 0.25 + 0.10 * speech_s))


def path_in(data_dir: str | Path) -> Path:
    return Path(data_dir).expanduser() / FILE_NAME


# ---------------------------------------------------------------- the voiceprint
def save(path: Path, vector: "np.ndarray") -> None:
    """Replace the file in one step. mkstemp makes it readable by this user only."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "model": MODEL.folder, "vector": [round(float(v), 6) for v in vector]}, f)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def load(path: Path) -> "np.ndarray":
    import numpy as np

    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        vector = np.asarray(raw["vector"], np.float32)
        if raw["model"] == MODEL.folder and vector.shape == (SIZE,) and np.isfinite(vector).all() and vector.any():
            return unit(vector)
    except FileNotFoundError:
        raise VoiceprintError(NO_VOICEPRINT) from None
    except (OSError, ValueError, KeyError, TypeError):
        pass
    raise VoiceprintError("Your voiceprint cannot be used. " + NO_VOICEPRINT)


def problem(data_dir: str | Path) -> str | None:
    """Why Only my voice cannot run now and what to do about it, or None."""
    if not local_speech.python_supported():
        return local_speech.UNSUPPORTED
    if not local_speech.runtime_available():
        return local_speech.NO_RUNTIME
    try:
        load(path_in(data_dir))
    except VoiceprintError as exc:
        return str(exc)
    return None if local_speech.has_files(MODEL) else NO_MODEL


# ---------------------------------------------------------------- speech to a vector
def speech_only(wave: "np.ndarray") -> tuple["np.ndarray", float]:
    """The parts of a recording that hold a voice, with 80 ms around each, and how many seconds of it are voiced."""
    import numpy as np

    n = len(wave) // FRAME
    if not n:
        return wave[:0], 0.0
    frames = wave[: n * FRAME].reshape(n, FRAME)
    level = 20 * np.log10(np.sqrt((frames**2).mean(1)) + 1e-6)
    reach = int(PEAK_S * RATE / FRAME)
    near = np.lib.stride_tricks.sliding_window_view(np.pad(level, reach, mode="edge"), 2 * reach + 1).max(1)
    room = np.sort(level)[min(n // 10, 25)]  # an utterance ends with 0.7 s of it
    voiced = level > np.maximum(near - 25, min(room + 10, level.max() - 15))
    edges = np.diff(np.concatenate([[0], voiced.astype(np.int8), [0]]))
    for start, end in zip(np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)):
        if end - start < 3:  # a click or a breath
            voiced[start:end] = False
    kept = np.convolve(voiced, np.ones(9))[4:-4] > 0
    return frames[kept].reshape(-1), float(voiced.sum()) * FRAME / RATE


def floats(pcm16: bytes) -> "np.ndarray":
    import numpy as np

    return np.frombuffer(pcm16[: len(pcm16) // 2 * 2], np.int16).astype(np.float32) / 32768


def unit(vector: "np.ndarray") -> "np.ndarray":
    import numpy as np

    return vector / np.linalg.norm(vector)


def embedder(file: Path | None = None) -> Embed:
    """The speaker model, loaded (about 0.2 s). `file`: another model, to compare."""
    import numpy as np
    import onnxruntime as ort
    from onnx_asr.preprocessors.numpy_preprocessor import create_numpy_preprocessor

    options = ort.SessionOptions()
    options.intra_op_num_threads = min(THREADS, os.cpu_count() or 1)
    options.log_severity_level = 3
    file = file or local_speech.models_root() / MODEL.folder / "model.onnx"
    session = ort.InferenceSession(str(file), options, providers=["CPUExecutionProvider"])
    features = create_numpy_preprocessor("wespeaker")  # Kaldi filter banks, which CAM++ takes too

    def embed(wave: "np.ndarray") -> "np.ndarray":
        fbank, _ = features(wave[None] * 32768, np.array([len(wave)], np.int64))
        fbank = (fbank - fbank.mean(1, keepdims=True)).astype(np.float32)
        return unit(session.run(None, {session.get_inputs()[0].name: fbank})[0][0])

    return embed


def enroll(pcm16: bytes, rate: int, embed: Embed) -> "np.ndarray":
    """The voiceprint of the person who reads in this recording."""
    import numpy as np

    segmenter = Segmenter(SILENCE_S)  # the same cuts as in Live
    chunk = rate // 25 * 2
    pcm16 += bytes(rate * 2)  # a quiet second ends the last sentence
    pieces, sentences, total = [], [], 0.0
    for at in range(0, len(pcm16), chunk):
        for event in segmenter.feed(pcm16[at : at + chunk], rate):
            if isinstance(event, Utterance):
                wave, seconds = speech_only(floats(event.pcm16))
                if not seconds:
                    continue
                total += seconds
                step = int(PIECE_S * RATE)
                part = [embed(wave[i : i + step]) for i in range(0, max(1, len(wave) - step // 2), step)]
                pieces += part
                if seconds >= 1:  # enough of one to compare
                    sentences.append(unit(np.mean(part, axis=0)))
    if total < MIN_ENROL_S:
        raise VoiceprintError(
            f"Cantata heard only {total:.0f} s of speech. Read all the sentences out loud, close to the microphone."
        )
    alike = np.stack(sentences) @ np.stack(sentences).T if sentences else np.zeros(1)
    if alike.min() < MIN_ALIKE:
        raise VoiceprintError("Cantata heard more than one voice, or too much noise. Try again in a quiet place.")
    return unit(np.mean(pieces, axis=0))


# ---------------------------------------------------------------- Live
class VoiceGate:
    """Whether an utterance is the enrolled person's. TranscriptLiveBackend.voice_gate while Only my voice is on."""

    def __init__(self, vector: "np.ndarray", embed: Embed):
        self.vector = vector
        self.embed = embed

    @classmethod
    def load(cls, data_dir: str | Path) -> VoiceGate:
        if why := problem(data_dir):
            raise VoiceprintError(why)
        import numpy as np  # after the check: a brain without the local-stt extra has none

        gate = cls(load(path_in(data_dir)), embedder())
        gate.embed(np.sin(np.arange(RATE, dtype=np.float32)))  # the first run is slow: not in the first request
        return gate

    def compare(self, pcm16: bytes) -> Iterator[tuple[float, "np.ndarray"]]:
        """The speech of an utterance in windows that overlap by half or more: the seconds of speech in each, and
        how similar it is to the voiceprint (1 is the same). All are WINDOW_S long, so that no short rest is judged
        on its own. Less speech than that is one window."""
        wave, seconds = speech_only(floats(pcm16))
        size = int(WINDOW_S * RATE)
        last = max(0, len(wave) - size)
        steps = math.ceil(last / (size / 2))
        for i in range(steps + 1):
            at = last * i // max(1, steps)
            yield min(seconds, WINDOW_S), self.embed(wave[at : at + size]) @ self.vector

    def check(self, pcm16: bytes) -> asyncio.Future[bool]:
        """Whether the enrolled person said this, worked out on another thread while it is transcribed. Never raises:
        what cannot be checked counts as somebody else's, and the user sees the hint."""

        def run() -> bool:
            try:
                for n, (seconds, similarity) in enumerate(self.compare(pcm16), 1):
                    if not similarity >= bar_for(seconds):
                        log(f"voice differs: {similarity:.2f} of {bar_for(seconds):.2f} in part {n}, {seconds:.1f} s")
                        return False
            except Exception as exc:
                log(f"voice check failed: {type(exc).__name__}")
                return False
            log(f"voice matches: {n} parts, the last {similarity:.2f} of {bar_for(seconds):.2f}")
            return True

        return asyncio.get_running_loop().run_in_executor(None, run)
