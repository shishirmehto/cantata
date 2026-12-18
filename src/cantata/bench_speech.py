"""`cantata bench speech`: how fast each Live provider answers spoken requests.

Each run is in process, with no client and no UI: a real `Session` whose
frame ring holds a synthetic 1280x800 screen (tabs Inbox, Docs and News, an
address bar, a search box), and a real `LiveAgent` on the provider under test.
The rest is stubbed:

  act      `Session.live_act` records the session-clock time of each line and
           answers `<line> (ok)`. No input is ever posted. 170 ms after each
           acknowledgement a changed frame enters the ring, the way an app
           answers on a real Mac, so post-action waits behave as there.
  find     every @"target" resolves to one fixed point
  check    always yes
  task     delegation is refused (it would start the planner on another model)

The only network is the Live provider itself. A WAV per phrase and voice
(macOS `say`, cached in --out-dir) goes to `LiveAgent.feed_audio` as 24 kHz
PCM16 in 40 ms chunks at real-time pace, then silence until the run completes
or --timeout passes.

Clocks (session clock, ms from speech end, which is when the chunk holding
the last voiced 20 ms frame was fed):
  first action    the first acknowledged line after speech end
  completion      the first `turn_complete` after the first action (after
                  speech end when nothing acted); with no `turn_complete`
                  within --settle s of the last line and no model turn
                  running, the last line ("last_ack": an instant command)

Plan usage, ChatGPT specs only and best effort: `account/rateLimits/read`
before and after each provider block (numbers only) and
`account/usage/read` per Codex thread a run used.
"""

from __future__ import annotations

import asyncio
import copy
import io
import json
import math
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Literal

from PIL import Image, ImageDraw, ImageFont

from .bench_live import make_wav, median, p95, read_wav, voiced_span
from .config import split_spec
from .decide.base import Answer
from .live import Found, LiveAgent, LiveEvent, make_backend
from .live.base import resample_pcm16
from .redact import redact
from .server.session import Session
from .types import Frame

LABEL = (
    "Synthetic voices (macOS say) on a synthetic 1280x800 screen. No input is posted: each acknowledged line "
    "only puts a changed frame in the ring 170 ms later, so the screen never shows the effect a model looks for."
)
RATE = 24_000
CHUNK_S = 0.04
ACK_FRAME_S = 0.17
STUB_POINT = (640, 322)  # the search box's centre
CHATGPT_VENDORS = {"chatgpt-live", "astra"}
DEFAULT_PROVIDERS = "chatgpt-live:gpt-6.3-astra,chatgpt-live:gpt-6.1-terra"
DEFAULT_VOICES = "Samantha,Rishi,Aman"


@dataclass(frozen=True)
class Phrase:
    """One spoken request.

    instant: `expect` is the exact lines instant.plan writes for it on the
    synthetic screen with no pointer (macOS keys). A run matches when its
    acknowledged lines equal these (a scroll: the same direction).
    model: `expect` is words, any one of which the model's first act or say
    should mention (case-insensitive)."""

    id: str
    text: str
    category: Literal["instant", "model"]
    expect: tuple[str, ...]


PHRASES: tuple[Phrase, ...] = (
    Phrase("next-tab", "next tab", "instant", ("press control+tab",)),
    Phrase("previous-tab", "previous tab", "instant", ("press control+shift+tab",)),
    Phrase("scroll-down", "scroll down", "instant", ("scroll 640 400 0 360",)),
    Phrase("scroll-up", "scroll up", "instant", ("scroll 640 400 0 -360",)),
    Phrase("page-down", "page down", "instant", ("scroll 640 400 0 680",)),
    Phrase("open-safari", "open Safari", "instant", ('open "Safari"',)),
    Phrase("zoom-in", "zoom in", "instant", ("press cmd+=",)),
    Phrase("zoom-out", "zoom out", "instant", ("press cmd+-",)),
    Phrase("click-search", "click the search box", "model", ("search",)),
    Phrase("second-tab", "switch to the second tab", "model", ("docs", "second", "+2", "control+tab", "ctrl+tab")),
    Phrase("docs-tab", "click the Docs tab", "model", ("docs",)),
    Phrase("news-tab", "open the News tab", "model", ("news",)),
    Phrase("type-hello", "type hello in the search box", "model", ("hello",)),
    Phrase("search-weather", "search for weather", "model", ("weather",)),
    Phrase("address-bar", "click the address bar", "model", ("address", "url", "cmd+l")),
    Phrase("whats-on-screen", "what's on my screen", "model", ("inbox", "docs", "news", "search", "example")),
    Phrase("go-back", "go back", "model", ("back", "cmd+[", "cmd+left")),
    Phrase("close-window", "close this window", "model", ("cmd+w", "close")),
    Phrase("scroll-bottom", "scroll down to the bottom of the page", "model", ("scroll", "end", "cmd+down")),
    Phrase("open-claude", "open Claude desktop", "model", ("claude",)),
)


def select_phrases(spec: str) -> tuple[Phrase, ...]:
    """`all`, `instant`, `model`, or a comma list of phrase ids."""
    spec = (spec or "all").strip()
    if spec == "all":
        return PHRASES
    if spec in ("instant", "model"):
        return tuple(p for p in PHRASES if p.category == spec)
    by_id = {p.id: p for p in PHRASES}
    ids = [i.strip() for i in spec.split(",") if i.strip()]
    if unknown := [i for i in ids if i not in by_id]:
        raise ValueError(f"unknown phrase {unknown[0]!r}; known: all, instant, model, {', '.join(by_id)}")
    return tuple(by_id[i] for i in ids)


def run_order(phrases, voices) -> list[tuple[Phrase, str]]:
    """Every phrase once per round, the voice rotating with the phrase, so a
    cost guard that stops early has still heard each phrase and every voice."""
    return [(p, voices[(k + r) % len(voices)]) for r in range(len(voices)) for k, p in enumerate(phrases)]


# ----------------------------------------------------------------- screen
TABS = (("Inbox", 80, 280), ("Docs", 290, 490), ("News", 500, 700))


@lru_cache(maxsize=2)
def screen_jpeg(variant: int) -> bytes:
    """The synthetic screen; variants differ in one dark block (bottom right)."""
    im = Image.new("RGB", (1280, 800), (245, 245, 245))
    d = ImageDraw.Draw(im)
    try:
        font = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial.ttf", 18)
    except OSError:
        font = ImageFont.load_default()
    d.rectangle([0, 0, 1280, 56], fill=(222, 222, 226))
    for i, (name, x0, x1) in enumerate(TABS):
        fill = (255, 255, 255) if i == 0 else (205, 205, 210)
        d.rounded_rectangle([x0, 8, x1, 48], 8, fill=fill, outline=(170, 170, 175))
        d.text((x0 + 16, 18), name, fill=(20, 20, 20), font=font)
    d.rectangle([0, 56, 1280, 100], fill=(255, 255, 255))
    d.rounded_rectangle([120, 64, 1160, 92], 14, fill=(238, 238, 242))
    d.text((140, 67), "https://example.com/inbox", fill=(90, 90, 90), font=font)
    d.text((540, 260), "Example Search", fill=(30, 30, 30), font=font)
    d.rounded_rectangle([340, 300, 940, 344], 22, outline=(150, 150, 160), width=2, fill=(255, 255, 255))
    d.text((364, 312), "Search", fill=(150, 150, 150), font=font)
    if variant:
        d.rectangle([1120, 700, 1260, 780], fill=(40, 40, 40))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=80)
    return buf.getvalue()


# ------------------------------------------------------------------ stubs
class StubResolver:
    """Every @"target" is at one fixed point; nothing reads a real screen."""

    def __init__(self):
        self.stats = {"stub": 0}

    async def find(self, target, wait_s: float = 0.0):
        self.stats["stub"] += 1
        return Found(*STUB_POINT, label=str(target)[:80], via="stub", ms=0.0)


class YesDecider:
    name = "stub"

    async def decide(self, questions, **kw):
        return [Answer(q.name, q.kind, probability=1.0) for q in questions]


class Stage:
    """A Session with no client: the synthetic screen in its ring, acts that
    are only recorded, and a tap on everything the agent emits."""

    def __init__(self, cfg):
        s = self.s = Session(cfg)
        s.platform = "macos"  # instant zoom lines use cmd, as on the user's Mac
        self.acks: list[tuple[float, str]] = []
        self.events: list[tuple[float, LiveEvent]] = []
        self.said: list[float] = []
        self.refused: list[str] = []
        self.variant = 0
        self.push()
        s.live_act = self.live_act
        s.emit = self.emit
        s.start = self.start
        s.stop = self.stop

    def push(self) -> None:
        self.s.ring.push(Frame(screen_jpeg(self.variant), 1280, 800, t=self.s.clock.now()))

    def _changed(self) -> None:
        self.variant ^= 1
        self.push()

    async def live_act(self, lines):
        out = []
        for line in lines:
            self.acks.append((self.s.clock.now(), line))
            out.append(f"{line} (ok)")
        asyncio.get_running_loop().call_later(ACK_FRAME_S, self._changed)
        return out

    async def emit(self, kind, **data):
        if kind.startswith("computer.") and kind != "computer.label.updated":
            raise RuntimeError(f"bench speech never sends {kind}")
        if kind == "say":
            self.said.append(self.s.clock.now())

    async def start(self, text, user=False, **kw):
        self.refused.append("delegate")
        raise ValueError("delegation is off in bench speech")

    async def stop(self, notify=True):
        return None


# ------------------------------------------------------------- one run
@dataclass
class Run:
    provider: str
    phrase: str
    category: str
    voice: str
    backend: str = ""  # the class that ran it: a spec's vendor picks the module, not the model
    silence_ms: int | None = None  # the backend's end-of-speech silence; inside every number
    speech_s: float = 0.0
    first_action_ms: float | None = None
    first_response_ms: float | None = None  # first action or say
    completion_ms: float | None = None
    completion_source: str = "none"  # turn_complete | last_ack | none
    timed_out: bool = False
    matched: bool = False
    model_turns: int = 0
    tool_calls: list[str] = field(default_factory=list)
    acks: list[dict] = field(default_factory=list)  # {"ms": from speech end, "line": ...}
    heard: str = ""
    tokens_in: int = 0
    tokens_out: int = 0
    credits_micros: int | None = None
    usage_error: str = ""
    errors: list[str] = field(default_factory=list)


def oracle(phrase: Phrase) -> list[tuple[str, dict]]:
    """The fake backend's answer: what a perfect model would do (offline runs).
    `act` refuses raw coordinates, so a scroll aims at @"page"."""
    if phrase.category == "model":
        return [("act", {"lines": [f'click @"{phrase.expect[0]}"']})]
    lines = []
    for line in phrase.expect:
        if (d := _scroll(line)) is not None:
            line = f'scroll @"page" {5 * d[0]} {5 * d[1]}'
        lines.append(line)
    return [("act", {"lines": lines})]


def _sign(v: int) -> int:
    return (v > 0) - (v < 0)


def _scroll(line: str) -> tuple[int, int] | None:
    """(sign of dx, sign of dy) of a `scroll X Y DX DY` line, else None."""
    parts = line.split()
    if len(parts) != 5 or parts[0] != "scroll":
        return None
    try:
        return _sign(int(parts[3])), _sign(int(parts[4]))
    except ValueError:
        return None


def completion(acks, turns, speech_end: float, now: float, settle: float, busy: bool) -> tuple[float, str] | None:
    """(time, source) once the run is complete, else None. See the module doc."""
    first = next((t for t, _ in acks if t >= speech_end), None)
    after = first if first is not None else speech_end
    if (tc := next((t for t in turns if t > after), None)) is not None:
        return tc, "turn_complete"
    if first is not None and not busy and now - acks[-1][0] >= settle:
        return acks[-1][0], "last_ack"
    return None


def same_line(got: str, want: str) -> bool:
    """Equal, or for a scroll the same direction: a model aims at an element
    and picks its own amount, the instant grammar uses the frame centre."""
    want_dir = _scroll(want)
    return got == want or (want_dir is not None and _scroll(got) == want_dir)


def matches(phrase: Phrase, lines: list[str], calls: list[LiveEvent]) -> bool:
    if phrase.category == "instant":
        return len(lines) == len(phrase.expect) and all(map(same_line, lines, phrase.expect))
    first = next((c.args for c in calls if c.name in ("act", "say")), None)
    text = json.dumps(first, ensure_ascii=False) if first is not None else (lines[0] if lines else "")
    return any(k.lower() in text.lower() for k in phrase.expect)


def thread_ids(backend) -> list[str]:
    """Codex threads the backend used: `thread_id` (Astra) or `thread_ids`,
    on the backend or its `turns` client (Terra)."""
    out: list[str] = []
    for obj in (backend, getattr(backend, "turns", None)):
        if obj is None:
            continue
        ids = getattr(obj, "thread_ids", None)
        out += [str(i) for i in ids if i] if isinstance(ids, (list, tuple)) else []
        if isinstance(tid := getattr(obj, "thread_id", None), str) and tid:
            out.append(tid)
    return list(dict.fromkeys(out))


async def run_one(
    cfg,
    spec: str,
    phrase: Phrase,
    voice: str,
    pcm: bytes,
    span: tuple[float, float],
    *,
    timeout: float,
    settle: float,
    client=None,
    make: Callable[..., Any] = make_backend,
) -> Run:
    stage = Stage(cfg)
    s = stage.s
    row = Run(spec, phrase.id, phrase.category, voice, speech_s=round(len(pcm) / 2 / RATE, 2))
    kw = {"script": [oracle(phrase)]} if split_spec(spec)[0] == "fake" else {}
    backend = None
    try:
        backend = make(spec, cfg, silence_ms=cfg.live_silence_ms, **kw)
        row.backend = type(backend).__name__
        if (silence_s := getattr(backend, "silence_s", None)) is not None:
            row.silence_ms = round(silence_s * 1000)
        agent = LiveAgent(s, backend, StubResolver(), YesDecider())
        inner = agent._on_event

        async def tap(ev: LiveEvent) -> None:
            stage.events.append((s.clock.now(), ev))
            await inner(ev)

        agent._on_event = tap
        await agent.start()
        s.live = agent
        speech_end, done = await feed(stage, agent, backend, pcm, span, timeout=timeout, settle=settle)
        measure(row, stage, agent, backend, phrase, speech_end, done)
        if client is not None:
            row.credits_micros, row.usage_error = await thread_usage(client, backend)
    except Exception as exc:
        row.errors.append(redact(f"{type(exc).__name__}: {exc}")[:200])
    finally:
        if s.live is None and backend is not None:
            try:
                await backend.close()
            except Exception:
                pass
        await s.close()
    return row


async def feed(stage: Stage, agent, backend, pcm: bytes, span, *, timeout: float, settle: float):
    """Feed the WAV, then silence, at real-time pace (monotonic deadlines,
    never counts of short sleeps). Returns (speech end, (t, source) or None)."""
    s = stage.s
    chunk = int(RATE * CHUNK_S) * 2
    n = math.ceil(len(pcm) / chunk)
    end_i = min(n - 1, max(0, (round(span[1] * RATE) - 1) // (chunk // 2)))  # chunk of the last voiced sample
    silence = bytes(chunk)
    t0 = time.monotonic()
    speech_end = s.clock.now()
    i = 0
    while True:
        await asyncio.sleep(max(0.0, t0 + i * CHUNK_S - time.monotonic()))
        agent.feed_audio(pcm[i * chunk : (i + 1) * chunk] if i < n else silence)
        if i == end_i:
            speech_end = s.clock.now()
        i += 1
        if i < n:
            continue
        now = s.clock.now()
        busy = bool(agent.tasks) or bool(getattr(backend, "running", False))
        turns = [t for t, ev in stage.events if ev.kind == "turn_complete"]
        done = completion(stage.acks, turns, speech_end, now, settle, busy)
        if done is not None and not agent.tasks:
            return speech_end, done
        if now - speech_end > timeout:
            return speech_end, None


def measure(row: Run, stage: Stage, agent, backend, phrase: Phrase, speech_end: float, done) -> None:
    def ms(t):
        return None if t is None else round((t - speech_end) * 1000)

    first = next((t for t, _ in stage.acks if t >= speech_end), None)
    said = next((t for t in stage.said if t >= speech_end), None)
    row.first_action_ms = ms(first)
    row.first_response_ms = ms(min((t for t in (first, said) if t is not None), default=None))
    row.timed_out = done is None
    if done is not None:
        row.completion_ms, row.completion_source = ms(done[0]), done[1]
    row.acks = [{"ms": ms(t), "line": line} for t, line in stage.acks]
    calls = [ev for _, ev in stage.events if ev.kind == "tool_call"]
    row.tool_calls = [c.name for c in calls]
    heard = [ev.text for _, ev in stage.events if ev.kind == "transcript_in" and ev.final]
    row.heard = heard[-1][:200] if heard else ""
    for _, ev in stage.events:
        if ev.kind == "usage" and ev.usage:
            u = ev.usage
            row.tokens_in += u.in_text + u.in_audio + u.in_image
            row.tokens_out += u.out_text + u.out_audio
    turns = sum(1 for _, ev in stage.events if ev.kind == "turn_complete")
    running = bool(getattr(backend, "running", False))
    row.model_turns = turns or int(bool(row.tokens_in or row.tokens_out or running))
    row.matched = matches(phrase, [line for _, line in stage.acks], calls)
    row.errors += agent.metrics.errors[-5:]


# ------------------------------------------------------------- plan usage
_PRIVATE_KEY = re.compile(r"id$|email|account|user|token", re.I)


def numbers(o: Any, path: str = "") -> dict[str, float]:
    """Numeric leaves of a JSON reply by dotted path. Keys that name ids,
    emails, accounts, users or tokens are dropped, and so is every string."""
    out: dict[str, float] = {}
    if isinstance(o, dict):
        for k, v in o.items():
            if not _PRIVATE_KEY.search(str(k)):
                out.update(numbers(v, f"{path}.{k}" if path else str(k)))
    elif isinstance(o, list):
        for i, v in enumerate(o):
            out.update(numbers(v, f"{path}[{i}]"))
    elif isinstance(o, (int, float)) and not isinstance(o, bool):
        out[path] = o
    return out


def _short(exc: Exception) -> str:
    return redact(f"{type(exc).__name__}: {exc}")[:200]


async def rate_limits(client) -> dict:
    try:
        return {"numbers": numbers(await client.request("account/rateLimits/read", {}, 20))}
    except Exception as exc:
        return {"error": _short(exc)}


async def thread_usage(client, backend) -> tuple[int | None, str]:
    # Ask the app-server that owns the thread when the backend holds its own.
    owner = getattr(backend, "client", None) or getattr(getattr(backend, "turns", None), "client", None)
    client = owner or client
    total, errors = None, []
    for tid in thread_ids(backend):
        try:
            reply = await client.request("account/usage/read", {"threadId": tid}, 20)
        except Exception as exc:
            errors.append(_short(exc))
            continue
        value = numbers(reply)
        hits = [v for k, v in value.items() if k.split(".")[-1] == "estimatedUsageCreditsMicros"]
        if hits:
            total = (total or 0) + int(hits[0])
        else:
            errors.append("no estimatedUsageCreditsMicros in the reply")
    return total, "; ".join(errors)


async def plan_client(cfg, spec: str):
    """The shared Codex app-server for a ChatGPT spec (the one the backend
    uses), or None for other providers."""
    if split_spec(spec)[0] not in CHATGPT_VENDORS:
        return None
    from .providers.chatgpt import find_codex, launch_argv, shared_client

    codex = find_codex(cfg)
    if not codex:
        return None
    argv = await asyncio.to_thread(launch_argv, codex)
    workdir = Path(getattr(cfg, "data_dir", "") or Path.home() / ".cantata").expanduser() / "chatgpt-workdir"
    workdir.mkdir(mode=0o700, parents=True, exist_ok=True)
    return await shared_client(argv, str(workdir))


# --------------------------------------------------------------- a block
async def bench_provider(
    cfg,
    spec: str,
    order: list[tuple[Phrase, str]],
    wavs: dict,
    *,
    timeout: float,
    settle: float,
    max_model_turns: int,
    make: Callable[..., Any] = make_backend,
    log: Callable[[str], None] = print,
) -> tuple[list[Run], dict]:
    """All runs of one provider. Once it used `max_model_turns` model turns,
    no phrase that would call its model runs: every model phrase, and instant
    phrases too once one of them called the model (on Astra all do)."""
    info: dict[str, Any] = {"provider": spec, "skipped": 0, "max_model_turns": max_model_turns}
    client = None
    if make is make_backend:
        try:
            client = await plan_client(cfg, spec)
        except Exception as exc:
            info["plan_error"] = _short(exc)
    if client is not None:
        info["rate_limits_before"] = await rate_limits(client)
    rows: list[Run] = []
    turns, instant_calls_model = 0, False
    for phrase, voice in order:
        if turns >= max_model_turns and (phrase.category == "model" or instant_calls_model):
            info["skipped"] += 1
            continue
        pcm, span = wavs[(phrase.id, voice)]
        row = await run_one(
            cfg, spec, phrase, voice, pcm, span, timeout=timeout, settle=settle, client=client, make=make
        )
        turns += row.model_turns
        instant_calls_model |= phrase.category == "instant" and row.model_turns > 0
        rows.append(row)
        log(run_line(row))
    info["model_turns"] = turns
    if client is not None:
        after = info["rate_limits_after"] = await rate_limits(client)
        before = info["rate_limits_before"].get("numbers") or {}
        info["rate_limit_deltas"] = {
            k: round(v - before[k], 4)
            for k, v in (after.get("numbers") or {}).items()
            if k in before and v != before[k]
        }
    return rows, info


# ----------------------------------------------------------------- report
def _ms(v) -> str:
    return "-" if v is None else f"{v:.0f}"


def run_line(r: Run) -> str:
    verdict = "match" if r.matched else "MISS "
    done = f"{_ms(r.completion_ms)} ms ({r.completion_source})" if not r.timed_out else "TIMEOUT"
    err = f" | {r.errors[0][:100]}" if r.errors else ""
    return (
        f"{r.provider:<30} {r.phrase:<16} {r.voice:<10} {verdict} act {_ms(r.first_action_ms):>5} ms  "
        f"done {done}  turns {r.model_turns}  tok {r.tokens_in}/{r.tokens_out}{err}"
    )


def summary(rows: list[Run]) -> list[dict]:
    groups: dict[tuple[str, str], list[Run]] = {}
    for r in rows:
        groups.setdefault((r.provider, r.category), []).append(r)
    out = []
    for (provider, category), rs in groups.items():
        act = [r.first_action_ms for r in rs]
        done = [r.completion_ms for r in rs]
        credits = [r.credits_micros for r in rs if r.credits_micros is not None]
        out.append(
            {
                "provider": provider,
                "category": category,
                "n": len(rs),
                "matched": sum(r.matched for r in rs),
                "act_p50_ms": median(act),
                "act_p95_ms": p95(act),
                "done_p50_ms": median(done),
                "done_p95_ms": p95(done),
                "no_action": sum(r.first_action_ms is None for r in rs),
                "timeouts": sum(r.timed_out for r in rs),
                "model_turns": sum(r.model_turns for r in rs),
                "tokens_in": sum(r.tokens_in for r in rs),
                "tokens_out": sum(r.tokens_out for r in rs),
                "credits_micros": sum(credits) if credits else None,
            }
        )
    return out


def table(rows: list[Run], blocks: list[dict]) -> str:
    head = (
        f"{'provider':<30} {'category':<8} {'n':>3} {'match':>5} {'act p50/p95 ms':>15} {'done p50/p95 ms':>16} "
        f"{'no act':>6} {'t/o':>3} {'turns':>5} {'tokens in/out':>14} {'credits µ':>9}"
    )
    lines = [LABEL, "", head, "-" * len(head)]
    for g in summary(rows):
        lines.append(
            f"{g['provider']:<30} {g['category']:<8} {g['n']:>3} {g['matched']:>5} "
            f"{_ms(g['act_p50_ms']) + ' / ' + _ms(g['act_p95_ms']):>15} "
            f"{_ms(g['done_p50_ms']) + ' / ' + _ms(g['done_p95_ms']):>16} {g['no_action']:>6} {g['timeouts']:>3} "
            f"{g['model_turns']:>5} {str(g['tokens_in']) + '/' + str(g['tokens_out']):>14} "
            f"{'-' if g['credits_micros'] is None else g['credits_micros']:>9}"
        )
    for b in blocks:
        rs = [r for r in rows if r.provider == b["provider"]]
        silence = sorted({r.silence_ms for r in rs if r.silence_ms is not None})
        kinds = sorted({r.backend for r in rs if r.backend})
        lines += [
            "",
            f"{b['provider']}: ran on {', '.join(kinds) or '-'}, end-of-speech silence "
            f"{'/'.join(map(str, silence)) or '-'} ms",
        ]
        if b["skipped"]:
            lines.append(
                f"  cost guard: {b['skipped']} runs not sent after {b['model_turns']} model turns "
                f"(--max-model-turns {b['max_model_turns']})"
            )
        if "plan_error" in b:
            lines.append(f"  plan usage unavailable: {b['plan_error']}")
        if "rate_limits_after" in b:
            deltas = b.get("rate_limit_deltas") or {}
            err = b["rate_limits_after"].get("error") or b["rate_limits_before"].get("error")
            text = err or ", ".join(f"{k} {v:+g}" for k, v in deltas.items()) or "no change"
            lines.append(f"  rate limits over the block: {text}")
        if errs := sorted({r.usage_error for r in rs if r.usage_error}):
            lines.append(f"  account/usage/read: {errs[0]}" + (f" (+{len(errs) - 1} more)" if len(errs) > 1 else ""))
    return "\n".join(lines)


# -------------------------------------------------------------------- CLI
def prepare_wavs(phrases, voices, wav_dir: Path) -> dict:
    """(phrase id, voice) -> (24 kHz PCM16, voiced span); WAVs cached by name."""
    wav_dir.mkdir(parents=True, exist_ok=True)
    wavs = {}
    for p in phrases:
        for v in voices:
            path = wav_dir / f"{p.id}_{v}.wav"
            if not path.exists():
                make_wav(p.text, path, voice=v)
            pcm, rate = read_wav(path)
            if rate != RATE:
                pcm = resample_pcm16(pcm, rate, RATE)
            wavs[(p.id, v)] = (pcm, voiced_span(pcm, RATE))
    return wavs


async def bench_speech(args, cfg, make: Callable[..., Any] = make_backend) -> int:
    try:
        phrases = select_phrases(args.phrases)
    except ValueError as exc:
        print(exc)
        return 2
    voices = [v.strip() for v in args.voices.split(",") if v.strip()]
    providers = [p.strip() for p in args.providers.split(",") if p.strip()]
    if not phrases or not voices or not providers:
        print("bench speech needs at least one phrase, voice and provider")
        return 2
    out_dir = Path(args.out_dir or tempfile.mkdtemp(prefix="cantata-bench-speech-"))
    wav_dir = out_dir / "wav"
    missing = [(p, v) for p in phrases for v in voices if not (wav_dir / f"{p.id}_{v}.wav").exists()]
    if missing and shutil.which("say") is None:
        print(f"no WAV for {missing[0][0].id} ({missing[0][1]}) in {wav_dir}, and macOS `say` is not here")
        return 2
    try:
        wavs = prepare_wavs(phrases, voices, wav_dir)
    except subprocess.CalledProcessError as exc:
        print(f"`say` failed (is every voice in --voices installed?): {exc}")
        return 2
    cfg = copy.copy(cfg)
    cfg.log_sessions = False
    order = run_order(phrases, voices)
    print(f"{LABEL}\n{len(phrases)} phrases x {len(voices)} voices x {len(providers)} providers; WAVs in {wav_dir}\n")
    rows: list[Run] = []
    blocks: list[dict] = []
    try:
        for spec in providers:
            got, info = await bench_provider(
                cfg,
                spec,
                order,
                wavs,
                timeout=args.timeout,
                settle=args.settle,
                max_model_turns=args.max_model_turns,
                make=make,
            )
            rows += got
            blocks.append(info)
    finally:
        if any(split_spec(p)[0] in CHATGPT_VENDORS for p in providers):
            from .providers.chatgpt import close_all

            await close_all()
    print()
    print(table(rows, blocks))
    out = out_dir / "results.json"
    body = {"label": LABEL, "summary": summary(rows), "providers": blocks, "runs": [asdict(r) for r in rows]}
    out.write_text(json.dumps(body, indent=1), encoding="utf-8")
    print(f"\nper-run rows: {out}")
    if args.json:
        shutil.copy(out, args.json)
    return 0 if rows else 1
