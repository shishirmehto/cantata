"""`cantata bench speech`: how fast each Live provider answers spoken requests.

Each run is in process, with no client and no UI: a real `Session` whose
frame ring holds a synthetic 1280x800 screen (tabs Inbox, Docs and News, an
address bar, a search box), and a real `LiveAgent` on the provider under test.
The rest is stubbed:

  act      `Session.live_act` records the session-clock time of each line and
           answers `<line> (ok)`. No input is ever posted. 170 ms after each
           acknowledgement a changed frame enters the ring, the way an app
           answers on a real Mac, so post-action waits behave as there.
           Lines a `draw` call sends are drawings, not actions.
  find     every @"target" resolves to one fixed point
  check    always yes
  task     delegation is refused (it would start the planner on another model)

The only network is the Live provider itself. A WAV per phrase and voice
(macOS `say`, cached in --out-dir) goes to `LiveAgent.feed_audio` as 24 kHz
PCM16 in 40 ms chunks at real-time pace: 1 s of silence first, so a noise
floor seeds as on a live mic, then the WAV, then silence until the run
completes or --timeout passes.

Clocks (session clock, ms from speech end, which is when the chunk holding
the last voiced sample was fed):
  first action    the first acknowledged line; one before speech end (the
                  model acted mid-sentence) is negative and the row is
                  marked early_action
  completion      the first `turn_complete` after the last tool call and its
                  result (after speech end when no tool ran), with no tool
                  running, and never before the last line or say. OpenAI
                  Realtime ends a response at each function call, so only a
                  turn_complete after the last result ends the run. A backend
                  that reports `running` (Astra, Terra) and has no model turn
                  running completes at its last line once --settle s pass
                  with no `turn_complete` ("last_ack": an instant command).
                  A backend that does not report it waits for `turn_complete`
                  or the timeout.

Plan usage, ChatGPT specs only and best effort: `account/rateLimits/read`
before and after each provider block and `account/usage/read` per Codex
thread a run used. Only numbers under known key names are kept, and an
error is kept as its class name only.
"""

from __future__ import annotations

import asyncio
import contextvars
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
from typing import Any, Callable, Literal, NamedTuple

from PIL import Image, ImageDraw, ImageFont

from .bench_live import make_wav, median, p95, read_wav, voiced_span
from .commands import Command, parse_line
from .config import split_spec
from .decide.base import Answer
from .live import Found, LiveAgent, LiveEvent, make_backend
from .live.agent import REF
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
LEAD_S = 1.0  # silence before each phrase: a live mic hears the room before the user speaks
ACK_FRAME_S = 0.17
STUB_POINT = (640, 322)  # the search box's centre
SCREEN = (1280, 800)
CHATGPT_VENDORS = {"chatgpt-live", "astra"}
DEFAULT_PROVIDERS = "chatgpt-live:gpt-6.3-astra,chatgpt-live:gpt-6.1-terra"
DEFAULT_VOICES = "Samantha,Rishi,Aman"


@dataclass(frozen=True)
class Phrase:
    """One spoken request.

    instant: `expect` is the lines instant.plan writes for it on the synthetic
    screen with no pointer (macOS keys). A run matches when its acknowledged
    lines parse to the same commands (a scroll: the same direction).
    model: `expect` is rules, `verb:word`; the run matches when one
    acknowledged line meets one rule (see RULE_VERBS). A phrase whose rules
    are all `say:` is a question: it matches when the reply (words, say or
    drawing) has one of the words."""

    id: str
    text: str
    category: Literal["instant", "model"]
    expect: tuple[str, ...]

    @property
    def answer(self) -> bool:
        return self.category == "model" and all(r.startswith("say:") for r in self.expect)


# Model-phrase rules, `verb:word`, each met by one acknowledged line, parsed:
#   click:W   a click or double click whose @"target" (or find ref) has the whole word W
#   type:W    a type line whose text has the whole word W;  open:W  the same for open
#   press:K   a press of chord K (cmd+[ is command+[)
#   scroll:D  a scroll with D (down or up) as its vertical direction
#   say:W     the reply in words, say or a drawing has the whole word W
RULE_VERBS = ("click", "type", "open", "press", "scroll", "say")


PHRASES: tuple[Phrase, ...] = (
    Phrase("next-tab", "next tab", "instant", ("press control+tab",)),
    Phrase("previous-tab", "previous tab", "instant", ("press control+shift+tab",)),
    Phrase("scroll-down", "scroll down", "instant", ("scroll 640 400 0 360",)),
    Phrase("scroll-up", "scroll up", "instant", ("scroll 640 400 0 -360",)),
    Phrase("page-down", "page down", "instant", ("scroll 640 400 0 680",)),
    Phrase("open-safari", "open Safari", "instant", ('open "Safari"',)),
    Phrase("zoom-in", "zoom in", "instant", ("press cmd+=",)),
    Phrase("zoom-out", "zoom out", "instant", ("press cmd+-",)),
    Phrase("click-search", "click the search box", "model", ("click:search",)),
    Phrase(
        "second-tab",
        "switch to the second tab",
        "model",
        ("click:docs", "click:second", "press:cmd+2", "press:control+tab"),
    ),
    Phrase("docs-tab", "click the Docs tab", "model", ("click:docs",)),
    Phrase("news-tab", "open the News tab", "model", ("click:news", "press:cmd+3")),
    Phrase("type-hello", "type hello in the search box", "model", ("type:hello",)),
    Phrase("search-weather", "search for weather", "model", ("type:weather",)),
    Phrase("address-bar", "click the address bar", "model", ("click:address", "click:url", "press:cmd+l")),
    Phrase(
        "whats-on-screen",
        "what's on my screen",
        "model",
        ("say:inbox", "say:docs", "say:news", "say:search", "say:example"),
    ),
    Phrase("go-back", "go back", "model", ("press:cmd+[", "press:cmd+left", "click:back")),
    Phrase("close-window", "close this window", "model", ("press:cmd+w", "click:close")),
    Phrase(
        "scroll-bottom",
        "scroll down to the bottom of the page",
        "model",
        ("scroll:down", "press:end", "press:cmd+down", "press:fn+right"),
    ),
    Phrase("open-claude", "open Claude desktop", "model", ("open:claude", "click:claude")),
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
    """One round per voice. Each round has every phrase once, in list order,
    so the first round covers every phrase before any repeats; the voice
    rotates with the phrase, so across rounds each phrase hears every voice."""
    return [(p, voices[(k + r) % len(voices)]) for r in range(len(voices)) for k, p in enumerate(phrases)]


# ----------------------------------------------------------------- screen
TABS = (("Inbox", 80, 280), ("Docs", 290, 490), ("News", 500, 700))


@lru_cache(maxsize=2)
def screen_jpeg(variant: int) -> bytes:
    """The synthetic screen; variants differ in one dark block (bottom right)."""
    im = Image.new("RGB", SCREEN, (245, 245, 245))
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


class Ack(NamedTuple):
    t: float
    line: str  # as acknowledged: @"target" already a point
    targets: tuple[str, ...]  # what its @"target" or find ref named


# Set while LiveAgent.tool_draw runs: its lines reach live_act like actions.
DRAWING: contextvars.ContextVar[bool] = contextvars.ContextVar("bench_speech_drawing", default=False)


class Stage:
    """A Session with no client: the synthetic screen in its ring, acts that
    are only recorded, and a tap on everything the agent emits."""

    def __init__(self, cfg):
        s = self.s = Session(cfg)
        s.platform = "macos"  # instant zoom lines use cmd, as on the user's Mac
        self.acks: list[Ack] = []  # actions only
        self.drawn: list[tuple[float, str]] = []
        self.said: list[tuple[float, str]] = []
        self.events: list[tuple[float, LiveEvent]] = []
        # tool_call, result and turn_complete in the order they happened: clocks can tie (Windows)
        self.order: list[tuple[str, float]] = []
        self._targets: tuple[str, ...] = ()  # of the line live_act runs next
        self.variant = 0
        self.push()
        s.live_act = self.live_act
        s.emit = self.emit
        s.start = self.start
        s.stop = self.stop

    def push(self) -> None:
        self.s.ring.push(Frame(screen_jpeg(self.variant), *SCREEN, t=self.s.clock.now()))

    def _changed(self) -> None:
        self.variant ^= 1
        self.push()

    def attach(self, agent: LiveAgent, backend) -> None:
        """Tap the agent's events, its tool results, the targets each line
        names, and mark its drawings."""
        on_event, draw, resolve, reply = agent._on_event, agent.tool_draw, agent._resolve_line, backend.send_tool_result

        async def tap(ev: LiveEvent) -> None:
            now = self.s.clock.now()
            self.events.append((now, ev))
            if ev.kind in ("tool_call", "turn_complete"):
                self.order.append((ev.kind, now))
            await on_event(ev)

        async def send_tool_result(*a, **k):
            self.order.append(("result", self.s.clock.now()))  # before the call: a reply can end the turn inside it
            return await reply(*a, **k)

        async def resolve_line(line):
            resolved, err = await resolve(line)
            named = []
            for m in REF.finditer(line):
                found = agent.refs.get(m.group(3)) if m.group(3) else None
                named.append(m.group(1) or m.group(2) or (found.label if found else ""))
            self._targets = tuple(n for n in named if n)
            return resolved, err

        async def tool_draw(*a, **k):
            token = DRAWING.set(True)
            try:
                return await draw(*a, **k)
            finally:
                DRAWING.reset(token)

        agent._on_event, agent.tool_draw, agent._resolve_line = tap, tool_draw, resolve_line
        backend.send_tool_result = send_tool_result

    async def live_act(self, lines):
        drawing = DRAWING.get()
        out = []
        for line in lines:
            if drawing:
                self.drawn.append((self.s.clock.now(), line))
            else:
                self.acks.append(Ack(self.s.clock.now(), line, self._targets))
            out.append(f"{line} (ok)")
        self._targets = ()
        asyncio.get_running_loop().call_later(ACK_FRAME_S, self._changed)
        return out

    async def emit(self, kind, **data):
        if kind.startswith("computer.") and kind != "computer.label.updated":
            raise RuntimeError(f"bench speech never sends {kind}")
        if kind == "say":
            self.said.append((self.s.clock.now(), str(data.get("text") or "")))

    async def start(self, text, user=False, **kw):
        raise ValueError("delegation is off in bench speech")

    async def stop(self, notify=True):
        return None

    def words(self) -> str:
        """Everything the model replied with besides actions (memory only)."""
        out = [ev.text for _, ev in self.events if ev.kind == "transcript_out"]
        return " ".join(out + [t for _, t in self.said] + [line for _, line in self.drawn])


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
    first_action_ms: float | None = None  # negative: acted before speech end
    first_response_ms: float | None = None  # first action, say or drawing
    early_action: bool = False
    completion_ms: float | None = None
    completion_source: str = "none"  # turn_complete | last_ack | none
    timed_out: bool = False
    matched: bool = False
    model_turns: int = 0
    tool_calls: list[str] = field(default_factory=list)
    acks: list[dict] = field(default_factory=list)  # {"ms": from speech end, "line": ...}, actions only
    drawn: int = 0  # drawing lines (not actions)
    heard_overlap: float | None = None  # share of the phrase's words in the final transcript
    tokens_in: int = 0
    tokens_out: int = 0
    credits_micros: int | None = None
    usage_error: str = ""
    errors: list[str] = field(default_factory=list)


def _command(line: str) -> tuple[str, dict] | None:
    p = parse_line(line, width=SCREEN[0], height=SCREEN[1])
    return (p.verb, p.args) if isinstance(p, Command) else None


def _sign(v) -> int:
    return (v > 0) - (v < 0)


def _scroll(line: str) -> tuple[int, int] | None:
    """(sign of dx, sign of dy) of a scroll line, else None."""
    c = _command(line)
    if c is None or c[0] != "scroll":
        return None
    return _sign(c[1].get("dx", 0)), _sign(c[1].get("dy", 0))


def same_line(got: str, want: str) -> bool:
    """The same command once parsed (`ctrl+tab` is `control+tab`, `open Safari`
    is `open "Safari"`); a scroll in the same direction: a model aims at an
    element and picks its own amount, the instant grammar uses the centre."""
    if (want_dir := _scroll(want)) is not None:
        return _scroll(got) == want_dir
    g, w = _command(got), _command(want)
    return got == want if g is None or w is None else g == w


def oracle(phrase: Phrase) -> list[tuple[str, dict]]:
    """The fake backend's answer: what a perfect model would do (offline runs).
    `act` refuses raw coordinates, so a scroll aims at @"page"."""
    if phrase.category == "model":
        verb, _, word = phrase.expect[0].partition(":")
        if verb == "say":
            return [("say", {"text": f"I see {word}"})]
        line = {
            "click": f'click @"{word}"',
            "type": f'type "{word}"',
            "open": f'open "{word}"',
            "press": f"press {word}",
            "scroll": f'scroll @"page" 0 {5 if word == "down" else -5}',
        }[verb]
        return [("act", {"lines": [line]})]
    lines = []
    for line in phrase.expect:
        if (d := _scroll(line)) is not None:
            line = f'scroll @"page" {5 * d[0]} {5 * d[1]}'
        lines.append(line)
    return [("act", {"lines": lines})]


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def meets(rule: str, ack: Ack) -> bool:
    """Whether one acknowledged line meets one model-phrase rule (RULE_VERBS)."""
    verb, _, want = rule.partition(":")
    cmd = _command(ack.line)
    if cmd is None:
        return False
    got, args = cmd
    if verb == "click":
        return got in ("click", "double") and any(want in _words(t) for t in ack.targets)
    if verb in ("type", "open"):
        return got == verb and want in _words(str(args.get("text", "")))
    if verb == "press":
        return cmd == _command(f"press {want}")
    if verb == "scroll":
        return got == "scroll" and _sign(args.get("dy", 0)) == (1 if want == "down" else -1)
    return False


def matches(phrase: Phrase, stage: Stage) -> bool:
    if phrase.category == "instant":
        lines = [a.line for a in stage.acks]
        return len(lines) == len(phrase.expect) and all(map(same_line, lines, phrase.expect))
    if phrase.answer:
        said = _words(stage.words())
        return any(rule.partition(":")[2] in said for rule in phrase.expect)
    return any(meets(rule, ack) for ack in stage.acks for rule in phrase.expect)


def overlap(said: str, heard: str) -> float:
    words = lambda s: set(re.findall(r"[a-z0-9']+", s.lower().replace("’", "'")))  # noqa: E731
    want = words(said)
    return round(len(want & words(heard)) / len(want), 2) if want else 0.0


def completion(order, acks, responses, speech_end: float, now: float, settle: float, running):
    """(time, source) once the run is complete, else None (see the module doc).
    `order`: tool_call, result and turn_complete as they happened.
    `running`: the backend's own flag, None when it does not report one."""
    last_tool = max((i for i, (kind, _) in enumerate(order) if kind != "turn_complete"), default=-1)
    tc = next(
        (
            t
            for i, (kind, t) in enumerate(order[last_tool + 1 :])
            if kind == "turn_complete" and (last_tool >= 0 or t > speech_end)
        ),
        None,
    )
    if tc is not None:
        return max([tc, *responses]), "turn_complete"
    if running is False and acks and now - acks[-1].t >= settle:
        return acks[-1].t, "last_ack"
    return None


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


def _running(backend) -> bool | None:
    value = getattr(backend, "running", None)
    return value if isinstance(value, bool) else None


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
    lead_s: float = LEAD_S,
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
        stage.attach(agent, backend)
        await agent.start()
        s.live = agent
        speech_end, done = await feed(stage, agent, backend, pcm, span, timeout=timeout, settle=settle, lead_s=lead_s)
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


async def feed(stage: Stage, agent, backend, pcm: bytes, span, *, timeout: float, settle: float, lead_s: float):
    """Feed `lead_s` of silence, the WAV, then silence, at real-time pace
    (monotonic deadlines, never counts of short sleeps).
    Returns (speech end, (t, source) or None)."""
    s = stage.s
    chunk = int(RATE * CHUNK_S) * 2
    lead = round(lead_s / CHUNK_S)
    audio = bytes(lead * chunk) + pcm
    n = math.ceil(len(audio) / chunk)
    end_i = lead + max(0, (round(span[1] * RATE) - 1) // (chunk // 2))  # chunk of the last voiced sample
    end_i = min(n - 1, end_i)
    silence = bytes(chunk)
    t0 = time.monotonic()
    speech_end = s.clock.now()
    i = 0
    while True:
        await asyncio.sleep(max(0.0, t0 + i * CHUNK_S - time.monotonic()))
        agent.feed_audio(audio[i * chunk : (i + 1) * chunk] if i < n else silence)
        if i == end_i:
            speech_end = s.clock.now()
        i += 1
        if i < n:
            continue
        now = s.clock.now()
        responses = [a.t for a in stage.acks] + [t for t, _ in stage.said + stage.drawn]
        done = completion(stage.order, stage.acks, responses, speech_end, now, settle, _running(backend))
        if done is not None and not agent.tasks:
            return speech_end, done
        if now - speech_end > timeout:
            return speech_end, None


def measure(row: Run, stage: Stage, agent, backend, phrase: Phrase, speech_end: float, done) -> None:
    def ms(t):
        return None if t is None else round((t - speech_end) * 1000)

    first = stage.acks[0].t if stage.acks else None
    responses = [a.t for a in stage.acks] + [t for t, _ in stage.said + stage.drawn]
    row.first_action_ms = ms(first)
    row.first_response_ms = ms(min(responses, default=None))
    row.early_action = first is not None and first < speech_end
    row.timed_out = done is None
    if done is not None:
        row.completion_ms, row.completion_source = ms(done[0]), done[1]
    row.acks = [{"ms": ms(a.t), "line": a.line} for a in stage.acks]
    row.drawn = len(stage.drawn)
    calls = [ev for _, ev in stage.events if ev.kind == "tool_call"]
    row.tool_calls = [c.name for c in calls]
    heard = [ev.text for _, ev in stage.events if ev.kind == "transcript_in" and ev.final]
    row.heard_overlap = overlap(phrase.text, heard[-1]) if heard else None
    for _, ev in stage.events:
        if ev.kind == "usage" and ev.usage:
            u = ev.usage
            row.tokens_in += u.in_text + u.in_audio + u.in_image
            row.tokens_out += u.out_text + u.out_audio
    turns = sum(1 for _, ev in stage.events if ev.kind == "turn_complete")
    running = _running(backend)
    # A backend that does not report `running` had a model turn once its model called a tool.
    called = running is None and any(c.name != "instant" for c in calls)
    row.model_turns = turns or int(called or bool(row.tokens_in or row.tokens_out) or bool(running))
    row.matched = matches(phrase, stage)
    row.errors += agent.metrics.errors[-5:]


# ------------------------------------------------------------- plan usage
# The numeric fields read from account/rateLimits/read (Codex app-server, 2026-12): rateLimits.primary and
# .secondary carry usedPercent, windowDurationMins and resetsAt. Nothing under any other key is kept.
KNOWN_KEYS = frozenset({"rateLimits", "primary", "secondary", "usedPercent", "windowDurationMins", "resetsAt"})
ROLLOVER_S = 60  # resetsAt jitters by a second between reads; a new window moves it by its length


def numbers(o: Any, path: str = "") -> dict[str, float]:
    """Numeric leaves under known key names, by dotted path. Lists, strings,
    booleans and every other key are dropped."""
    out: dict[str, float] = {}
    if isinstance(o, dict):
        for k, v in o.items():
            if k in KNOWN_KEYS:
                out.update(numbers(v, f"{path}.{k}" if path else k))
    elif isinstance(o, (int, float)) and not isinstance(o, bool) and path:
        out[path] = o
    return out


def credits(o: Any) -> int | None:
    """The first numeric estimatedUsageCreditsMicros anywhere in a reply."""
    if isinstance(o, dict):
        v = o.get("estimatedUsageCreditsMicros")
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return int(v)
        o = list(o.values())
    if isinstance(o, list):
        for v in o:
            if (found := credits(v)) is not None:
                return found
    return None


async def rate_limits(client) -> dict:
    try:
        return {"numbers": numbers(await client.request("account/rateLimits/read", {}, 20))}
    except Exception as exc:
        return {"error": type(exc).__name__}


def window_deltas(before: dict[str, float], after: dict[str, float]) -> dict[str, dict]:
    """Per rate-limit window: the change in usedPercent, or that the window
    rolled over between the reads (its resetsAt moved). Timestamps are never
    diffed."""
    out: dict[str, dict] = {}
    for key, used in after.items():
        if not key.endswith(".usedPercent") or key not in before:
            continue
        window = key.removesuffix(".usedPercent")
        r0, r1 = before.get(window + ".resetsAt"), after.get(window + ".resetsAt")
        if r0 is not None and r1 is not None and abs(r1 - r0) > ROLLOVER_S:
            out[window] = {"rolled_over": True}
        else:
            out[window] = {"used_percent": round(used - before[key], 4)}
    return out


async def thread_usage(client, backend) -> tuple[int | None, str]:
    # Ask the app-server that owns the thread when the backend holds its own.
    owner = getattr(backend, "client", None) or getattr(getattr(backend, "turns", None), "client", None)
    client = owner or client
    total, errors = None, []
    for tid in thread_ids(backend):
        try:
            reply = await client.request("account/usage/read", {"threadId": tid}, 20)
        except Exception as exc:
            errors.append(type(exc).__name__)
            continue
        if (value := credits(reply)) is not None:
            total = (total or 0) + value
        else:
            errors.append("no estimatedUsageCreditsMicros")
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
    lead_s: float = LEAD_S,
) -> tuple[list[Run], dict]:
    """All runs of one provider. Before each run: once the provider used
    `max_model_turns` model turns, no phrase that might call its model is
    sent. That is every model phrase, and every instant phrase unless an
    earlier instant phrase ran with no model turn (Terra; on Astra each is one)."""
    info: dict[str, Any] = {"provider": spec, "skipped": 0, "max_model_turns": max_model_turns}
    client = None
    if make is make_backend:
        try:
            client = await plan_client(cfg, spec)
        except Exception as exc:
            info["plan_error"] = type(exc).__name__
    if client is not None:
        info["rate_limits_before"] = await rate_limits(client)
    rows: list[Run] = []
    turns = 0
    instant_local: bool | None = None  # unknown until an instant phrase ran
    for phrase, voice in order:
        may_call_model = phrase.category == "model" or instant_local is not True
        if may_call_model and turns >= max_model_turns:
            info["skipped"] += 1
            continue
        pcm, span = wavs[(phrase.id, voice)]
        row = await run_one(
            cfg, spec, phrase, voice, pcm, span, timeout=timeout, settle=settle, client=client, make=make, lead_s=lead_s
        )
        turns += row.model_turns
        if phrase.category == "instant" and instant_local is not False:
            instant_local = row.model_turns == 0
        rows.append(row)
        log(run_line(row))
    info["model_turns"] = turns
    ran = {r.phrase for r in rows}
    info["never_ran"] = list(dict.fromkeys(p.id for p, _ in order if p.id not in ran))
    if client is not None:
        after = info["rate_limits_after"] = await rate_limits(client)
        before = info["rate_limits_before"].get("numbers") or {}
        info["rate_limit_windows"] = window_deltas(before, after.get("numbers") or {})
    return rows, info


# ----------------------------------------------------------------- report
def _ms(v) -> str:
    return "-" if v is None else f"{v:.0f}"


def run_line(r: Run) -> str:
    verdict = "match" if r.matched else "MISS "
    done = f"{_ms(r.completion_ms)} ms ({r.completion_source})" if not r.timed_out else "TIMEOUT"
    early = " EARLY" if r.early_action else ""
    err = f" | {r.errors[0][:100]}" if r.errors else ""
    return (
        f"{r.provider:<30} {r.phrase:<16} {r.voice:<10} {verdict} act {_ms(r.first_action_ms):>5} ms{early}  "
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
        spent = [r.credits_micros for r in rs if r.credits_micros is not None]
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
                "early": sum(r.early_action for r in rs),
                "timeouts": sum(r.timed_out for r in rs),
                "model_turns": sum(r.model_turns for r in rs),
                "tokens_in": sum(r.tokens_in for r in rs),
                "tokens_out": sum(r.tokens_out for r in rs),
                "credits_micros": sum(spent) if spent else None,
            }
        )
    return out


def _windows(b: dict) -> str:
    err = b["rate_limits_after"].get("error") or b["rate_limits_before"].get("error")
    if err:
        return f"unavailable ({err})"
    parts = []
    for window, d in (b.get("rate_limit_windows") or {}).items():
        name = window.removeprefix("rateLimits.")
        parts.append(f"{name} rolled over" if d.get("rolled_over") else f"{name} {d['used_percent']:+g}% used")
    return ", ".join(parts) or "no window reported"


def table(rows: list[Run], blocks: list[dict]) -> str:
    head = (
        f"{'provider':<30} {'category':<8} {'n':>3} {'match':>5} {'act p50/p95 ms':>15} {'done p50/p95 ms':>16} "
        f"{'no act':>6} {'early':>5} {'t/o':>3} {'turns':>5} {'tokens in/out':>14} {'credits µ':>9}"
    )
    lines = [LABEL, "", head, "-" * len(head)]
    for g in summary(rows):
        lines.append(
            f"{g['provider']:<30} {g['category']:<8} {g['n']:>3} {g['matched']:>5} "
            f"{_ms(g['act_p50_ms']) + ' / ' + _ms(g['act_p95_ms']):>15} "
            f"{_ms(g['done_p50_ms']) + ' / ' + _ms(g['done_p95_ms']):>16} {g['no_action']:>6} {g['early']:>5} "
            f"{g['timeouts']:>3} {g['model_turns']:>5} {str(g['tokens_in']) + '/' + str(g['tokens_out']):>14} "
            f"{'-' if g['credits_micros'] is None else g['credits_micros']:>9}"
        )
    for b in blocks:
        rs = [r for r in rows if r.provider == b["provider"]]
        silence = sorted({r.silence_ms for r in rs if r.silence_ms is not None})
        kinds = sorted({r.backend for r in rs if r.backend})
        lines += [
            "",
            f"{b['provider']}: ran on {', '.join(kinds) or '-'}, end-of-speech silence "
            f"{'/'.join(map(str, silence)) or '-'} ms, {b['model_turns']} model turns",
        ]
        if b["skipped"]:
            lines.append(
                f"  cost guard: {b['skipped']} runs not sent after {b['model_turns']} model turns "
                f"(--max-model-turns {b['max_model_turns']})"
            )
        if b.get("never_ran"):
            lines.append(f"  never ran: {', '.join(b['never_ran'])}")
        if "plan_error" in b:
            lines.append(f"  plan usage unavailable ({b['plan_error']})")
        if "rate_limits_after" in b:
            lines.append(f"  rate limits over the block: {_windows(b)}")
        if errs := sorted({r.usage_error for r in rs if r.usage_error}):
            lines.append(f"  account/usage/read: {errs[0]}" + (f" (+{len(errs) - 1} more)" if len(errs) > 1 else ""))
    return "\n".join(lines)


# -------------------------------------------------------------------- CLI
_VOICE_LINE = re.compile(r"^(.*?)\s+[a-z]{2,3}_[A-Za-z0-9]+\s+#")


def parse_voices(listing: str) -> set[str]:
    """Voice names in `say -v '?'` output, full ("Rishi (English (India))")
    and short ("Rishi"): `say -v` takes either."""
    names: set[str] = set()
    for line in listing.splitlines():
        if m := _VOICE_LINE.match(line):
            name = m.group(1).strip()
            names |= {name, name.split(" (")[0]}
    return names


def installed_voices() -> set[str] | None:
    """The voices `say` has, or None without `say`. An unknown `say -v` name
    still exits 0 and speaks in the default voice, so names are checked first."""
    if shutil.which("say") is None:
        return None
    out = subprocess.run(["say", "-v", "?"], capture_output=True, text=True, check=True).stdout
    return parse_voices(out)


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
    known = installed_voices()
    if known is not None and (unknown := [v for v in voices if v not in known]):
        print(f"voice {unknown[0]!r} is not installed (`say -v '?'` lists the installed voices)")
        return 2
    missing = [(p, v) for p in phrases for v in voices if not (wav_dir / f"{p.id}_{v}.wav").exists()]
    if missing and known is None:
        print(f"no WAV for {missing[0][0].id} ({missing[0][1]}) in {wav_dir}, and macOS `say` is not here")
        return 2
    try:
        wavs = prepare_wavs(phrases, voices, wav_dir)
    except subprocess.CalledProcessError as exc:
        print(f"`say` failed: {exc}")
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
