"""Speech-to-text on this computer: a small catalog of open models, run by
ONNX Runtime on the CPU through onnx-asr.

Specs: `parakeet:v3`, `canary:180m-flash`, `whisper:small`, `whisper:turbo`.
A model is fetched once with `cantata speech-model install <spec>`, pinned to
one revision and checked against the hashes below. After that nothing leaves
the machine to transcribe.

Needs the `local-stt` extra (onnx-asr, onnxruntime, numpy). Cantata.dmg's
brain ships with it (hashed in scripts/brain-lock.txt) and install.sh adds it
on Python 3.12 or 3.13. Nothing installs Python packages at runtime: only
the model files are downloaded, each checked against its SHA-256.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.metadata
import os
import shutil
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

import httpx

RATE = 16_000
THREADS = 4  # more is slower for Parakeet on the machines measured
CHUNK = 1 << 20


UNSUPPORTED = (
    "On-device speech needs Python 3.12 or 3.13; Cantata runs on "
    f"{sys.version_info[0]}.{sys.version_info[1]} here. Install Python 3.13, delete the .venv folder in the Cantata folder, then run: make app"
)


NO_RUNTIME = (
    "On-device speech is not part of this brain (the local-stt extra). Cantata.dmg includes it; "
    "for a source install with Python 3.12 or 3.13, run in the Cantata folder: make app"
)


class LocalSpeechError(RuntimeError):
    """The local model cannot run. The message is for the user."""


@dataclass(frozen=True)
class LocalModel:
    folder: str
    repo: str
    revision: str
    files: dict[str, tuple[str, int, str]]  # saved name: (name in the repo, bytes, sha256)
    kind: str  # onnx-asr's model type
    variant: str  # the file name suffix onnx-asr looks for
    languages: tuple[str, ...] = ()  # must be told the language, one of these; () detects it
    hears: tuple[str, ...] = ()  # the only languages it knows; () for the many Whisper knows


MODELS = {
    "parakeet:v3": LocalModel(
        "parakeet-tdt-0.6b-v3-int8",
        "istupakov/parakeet-tdt-0.6b-v3-onnx",
        "36f28a2de19134f6ff12d6fe9da639041b92ae7f",
        {
            "config.json": ("config.json", 131, "7bca5613d27a6afbd685bc7fed04a216e75370c5e62db1d14dbd97bbdc8b29cd"),
            "vocab.txt": ("vocab.txt", 93939, "d58544679ea4bc6ac563d1f545eb7d474bd6cfa467f0a6e2c1dc1c7d37e3c35d"),
            "decoder_joint-model.int8.onnx": (
                "decoder_joint-model.int8.onnx",
                18202004,
                "eea7483ee3d1a30375daedc8ed83e3960c91b098812127a0d99d1c8977667a70",
            ),
            "encoder-model.int8.onnx": (
                "encoder-model.int8.onnx",
                652183999,
                "6139d2fa7e1b086097b277c7149725edbab89cc7c7ae64b23c741be4055aff09",
            ),
        },
        "nemo-conformer-tdt",
        "int8",
        hears=tuple("bg cs da de el en es et fi fr hr hu it lt lv mt nl pl pt ro ru sk sl sv uk".split()),
    ),
    # The int8 encoder invents text on CPUs without VNNI (Intel Macs), so this
    # pairs the full-precision encoder with the int8 decoder.
    "canary:180m-flash": LocalModel(
        "canary-180m-flash-mix",
        "istupakov/canary-180m-flash-onnx",
        "a9b578f6113a23995e1e75224ead44db1582e74b",
        {
            "config.json": ("config.json", 193, "9aaa81c1b2c812b338e9ad4fbe008ce5e8f0dea54adcf7730b5409af0e494734"),
            "vocab.txt": ("vocab.txt", 53555, "2dae6fc7815f9640645e0c765522b278ee0cef49b482d91f6913e334628d3e77"),
            "decoder-model.mix.onnx": (
                "decoder-model.int8.onnx",
                85218444,
                "e606b2a5560c1d6f2438c81bca47788ba2a23fa084d2175bb3671d164dc80a2a",
            ),
            "encoder-model.mix.onnx": (
                "encoder-model.onnx",
                497039619,
                "412ba7a5e2c8c4b925ac3a3d7c2447e631c4d19c7908311a0709c3db36eb051f",
            ),
        },
        "nemo-conformer-aed",
        "mix",
        ("en", "de", "es", "fr"),
    ),
    "whisper:small": LocalModel(
        "whisper-small-quantized",
        "onnx-community/whisper-small",
        "36050c46d777d46dc4b5f43f6d90574fc38f8732",
        {
            "config.json": ("config.json", 2227, "457854d452f17661e197d74aee12b8e74fb75ba30ebfaa7426d0d61ea1e08a18"),
            "vocab.json": ("vocab.json", 1036584, "50d6a919f0a0601d56a04eb583c780d18553aa388254ba3158eb6a00f13e2c1a"),
            "added_tokens.json": (
                "added_tokens.json",
                34604,
                "9715fd2243b6f06a5858b5e32950d2853f73dd5bc201aafcf76f5082a2d8acd1",
            ),
            "encoder_model_quantized.onnx": (
                "onnx/encoder_model_quantized.onnx",
                92326160,
                "a43a83f3c5361cd591cfa7c36f14b43cf7cb22f47a415cc14a8d557be800fa92",
            ),
            "decoder_model_merged_quantized.onnx": (
                "onnx/decoder_model_merged_quantized.onnx",
                156750845,
                "ec07c3cbb64172c39791e26ee870a65ac22b458c36722bfe2776b3dbf741e0c9",
            ),
        },
        "whisper",
        "quantized",
    ),
    "whisper:turbo": LocalModel(
        "whisper-large-v3-turbo-quantized",
        "onnx-community/whisper-large-v3-turbo",
        "360ebcde2559d60bb474678be3c1de9ef347d01a",
        {
            "config.json": ("config.json", 1332, "35cd83669f75bc2867f3b3a4461850392d5e308cd6ea951c3700539883c28df1"),
            "vocab.json": ("vocab.json", 1036558, "e2aa043ef015641d363d8288e7c241c85e36a5c761fb303598e0710233344387"),
            "added_tokens.json": (
                "added_tokens.json",
                34648,
                "3c51f66c4c21f9e126970078f11ae77a78c74aee8df606ee9daba86e467108e0",
            ),
            "encoder_model_quantized.onnx": (
                "onnx/encoder_model_quantized.onnx",
                644822195,
                "d2f853dc3254fdc0079f55dd4433ea716ac98ec5574d3b475f288f2a77cebba9",
            ),
            "decoder_model_merged_quantized.onnx": (
                "onnx/decoder_model_merged_quantized.onnx",
                439936716,
                "61481bd3be3a445d5a4b9070e8f8b2c6cc4fbbbbdc9f0e7ed048a132b8b84e0d",
            ),
        },
        "whisper",
        "quantized",
    ),
}
DEFAULT = "parakeet:v3"


def is_local(spec: str) -> bool:
    return spec in MODELS


def models_root() -> Path:
    root = os.environ.get("CANTATA_MODELS_DIR")
    if root:
        return Path(root).expanduser()
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/Cantata/models"
    return Path.home() / ".cantata/models"


def model_dir(spec: str) -> Path:
    return models_root() / MODELS[spec].folder


def other_copies() -> list[Path]:
    """Model folders of another app that may hold the same files (Handy)."""
    return [Path.home() / "Library/Application Support/com.pais.handy/models"] if sys.platform == "darwin" else []


def python_supported() -> bool:
    """The versions the extra's pins have wheels for (pyproject.toml)."""
    return (3, 12) <= sys.version_info[:2] < (3, 14)


def runtime_available() -> bool:
    """Whether the `local-stt` extra is installed. pip and uv write INSTALLER
    after a package's files, so an interrupted install does not count."""
    try:
        return all(
            importlib.metadata.distribution(d).read_text("INSTALLER") for d in ("onnx-asr", "onnxruntime", "numpy")
        )
    except importlib.metadata.PackageNotFoundError:
        return False


def problem(spec: str) -> str | None:
    """Why this model cannot run now and what to do about it, or None."""
    fix = f"Download it in Settings > Voice, or run: cantata speech-model install {spec}"
    if not python_supported():
        return UNSUPPORTED
    if not runtime_available():
        return NO_RUNTIME
    if not installed(spec):
        return f"The speech model {spec} is not downloaded. {fix}"
    return None


def installed(spec: str) -> bool:
    return has_files(MODELS[spec])


def has_files(model: LocalModel) -> bool:
    """Sizes only: the hashes were checked when the files were written."""
    folder = models_root() / model.folder
    return all(
        (folder / n).is_file() and (folder / n).stat().st_size == size for n, (_, size, _) in model.files.items()
    )


def install(
    spec: str,
    progress: Callable[[float], None] = lambda _: None,
    *,
    copies: Iterable[Path] | None = None,
    http: httpx.Client | None = None,
) -> Path:
    return fetch(MODELS[spec], progress, copies=copies, http=http)


def fetch(
    model: LocalModel,
    progress: Callable[[float], None] = lambda _: None,
    *,
    copies: Iterable[Path] | None = None,
    http: httpx.Client | None = None,
) -> Path:
    """Copy or download the model. A file appears under its name only after
    its hash matched, so a stopped download never looks installed."""
    folder = models_root() / model.folder
    folder.mkdir(parents=True, exist_ok=True)
    total = sum(size for _, size, _ in model.files.values())
    done = 0
    client = http or httpx.Client(follow_redirects=True, timeout=httpx.Timeout(30.0))
    try:
        for name, (remote, size, sha) in model.files.items():
            target, part = folder / name, folder / (name + ".part")

            # This file's values, bound here (the helper runs within this iteration).
            def save(chunks: Iterable[bytes], part=part, target=target, size=size, sha=sha, done=done) -> bool:
                digest, got = hashlib.sha256(), 0
                with part.open("wb") as f:
                    for chunk in chunks:
                        got += len(chunk)
                        if got > size:
                            return False
                        f.write(chunk)
                        digest.update(chunk)
                        progress(min(1.0, (done + got) / total))
                if digest.hexdigest() != sha:
                    return False
                part.replace(target)
                return True

            def read(path: Path) -> Iterable[bytes]:
                with path.open("rb") as f:
                    while chunk := f.read(CHUNK):
                        yield chunk

            sources = [target, *(d / model.folder / remote for d in (other_copies() if copies is None else copies))]
            try:
                ok = any(p.is_file() and p.stat().st_size == size and save(read(p)) for p in sources)
                if not ok:
                    with client.stream(
                        "GET", f"https://huggingface.co/{model.repo}/resolve/{model.revision}/{remote}"
                    ) as resp:
                        resp.raise_for_status()
                        ok = save(resp.iter_bytes(CHUNK))
            except httpx.HTTPError as exc:
                raise LocalSpeechError(
                    f"Download failed ({type(exc).__name__}). Check your connection and try again."
                ) from exc
            except OSError as exc:
                raise LocalSpeechError(f"Cannot save the speech model: {exc.strerror or exc}") from exc
            finally:
                part.unlink(missing_ok=True)
            if not ok:
                raise LocalSpeechError(f"The downloaded file {name} is not the expected one. Try again.")
            done += size
    finally:
        if http is None:
            client.close()
    return folder


def remove(spec: str) -> None:
    shutil.rmtree(model_dir(spec), ignore_errors=True)


def user_languages() -> list[str]:
    """The languages the user prefers, as ISO 639-1 codes, best first."""
    wanted = [os.environ.get("CANTATA_SPEECH_LANGUAGE", "")]
    if sys.platform == "darwin":
        try:
            from Foundation import NSLocale

            wanted += list(NSLocale.preferredLanguages())
        except ImportError:
            pass
    wanted.append(os.environ.get("LANG", ""))
    codes = [tag.replace("_", "-").split("-")[0].split(".")[0].lower() for tag in wanted]
    return [code for code in codes if code not in ("", "c", "posix")]  # LANG=C.UTF-8 names no language


def language(supported: tuple[str, ...]) -> str:
    """The user's first preferred language the model knows, else its first."""
    return next((code for code in user_languages() if code in supported), supported[0])


def for_live(spec: str, spoken: str = "") -> tuple[str, str]:
    """The speech model for Live when the talk keys use `spec`, and why it is a slow one ("" when it is not).

    In Live every request waits for the transcript. A Whisper model works through 30 s of audio for any
    utterance, so a two-word request takes it seconds (whisper:turbo 2.7 s, parakeet:v3 0.06 s on an M3 Pro).
    Live therefore uses DEFAULT instead, unless that is not downloaded or does not know the user's language
    (`spoken`, or the first one the user prefers)."""
    if not is_local(spec):
        return DEFAULT, ""
    if MODELS[spec].kind != "whisper":
        return spec, ""
    code = (spoken or next(iter(user_languages()), "en")).split("-")[0].lower()
    if code not in MODELS[DEFAULT].hears:
        return spec, f"{DEFAULT}, the fast one, does not know the language {code}"
    if (why := problem(DEFAULT)) and not problem(spec):
        return spec, why
    return DEFAULT, ""


class Model:
    def __init__(self, spec: str):
        import numpy as np
        import onnx_asr
        import onnxruntime as ort

        m = MODELS[spec]
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = min(THREADS, os.cpu_count() or 1)
        opts.log_severity_level = 3
        self.np, self.spec = np, spec
        self.options = {"language": language(m.languages)} if m.languages else {}
        self.asr = onnx_asr.load_model(
            m.kind, str(model_dir(spec)), quantization=m.variant, sess_options=opts, providers=["CPUExecutionProvider"]
        )

    def transcribe(self, pcm: bytes, rate: int) -> str:
        np = self.np
        wave = np.frombuffer(pcm[: len(pcm) // 2 * 2], np.int16).astype(np.float32) / 32768
        if rate != RATE and len(wave):
            at = np.arange(int(len(wave) * RATE / rate)) * rate / RATE
            wave = np.interp(at, np.arange(len(wave)), wave).astype(np.float32)
        if len(wave) < RATE // 10:
            return ""
        return str(self.asr.recognize(wave, sample_rate=RATE, **self.options)).strip()


_model: Model | None = None
_lock = threading.Lock()  # one load, and one utterance at a time


def _run(spec: str, pcm: bytes | None, rate: int = RATE) -> str:
    global _model
    with _lock:
        if _model is None or _model.spec != spec:
            if why := problem(spec):
                raise LocalSpeechError(why)
            _model = None  # free the other one first
            _model = Model(spec)
        return _model.transcribe(pcm, rate) if pcm is not None else ""


def preload(spec: str) -> None:
    """Load the model in the background, so the first request does not wait."""
    if problem(spec) is None:
        threading.Thread(target=_run, args=(spec, None), name="speech-model", daemon=True).start()


class LocalTranscription:
    def __init__(self, spec: str, slow_because: str = ""):
        self.name = spec
        self.slow_because = slow_because  # why Live listens with a slow model (for_live)
        self.last_ms = 0.0

    async def warm(self) -> None:
        """Load the model now (seconds), so the first request does not wait."""
        await asyncio.to_thread(_run, self.name, None)

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        t0 = time.perf_counter()
        text = await asyncio.to_thread(_run, self.name, pcm, rate)
        self.last_ms = (time.perf_counter() - t0) * 1000
        return text
