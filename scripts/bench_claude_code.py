"""Planner latency through ClaudeCodeProvider: main's one child per call against this branch's warm child.

Makes real calls on your own Claude Code sign-in. From the repo root:

    .venv/bin/python scripts/bench_claude_code.py --n 12 --out /tmp/claude-code-bench.jsonl
    .venv/bin/python scripts/bench_claude_code.py --n 10 --gap 0.3
    .venv/bin/python scripts/bench_claude_code.py --reset-proof

Modes run interleaved, one call each per round: "before" is the provider at --before-ref (loaded from git),
"after" is this checkout's provider on its warm child, and "after-first" is an "after" call that had to start
the child. Each call sends the same task and a synthetic 1280x800 screenshot with three tabs; "hit" means the
reply clicked inside the Docs tab.

--gap S measures the warm child when the next call comes soon, as when the brain acts for S seconds and plans
again: each round's "after" call follows an "after-lead" call on the same child by S seconds. (Interleaved
rounds alone give each warm child seconds of rest, which hides the CLI's own post-turn work.)

--reset-proof checks that the per-call reset empties the conversation: on one warm child, call 1 plants a word
and an image, call 2 asks for the word and must answer NONE. It prints each call's input tokens (input + cache
read + cache creation) next to a cold call of call 2's text, which should match call 2. Exits 1 on FAIL.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import io
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from types import ModuleType

from cantata.providers import claude_code as cc
from cantata.types import Frame, Message

ROOT = Path(__file__).resolve().parent.parent
TABS = [("Inbox", 80, 280), ("Docs", 290, 490), ("News", 500, 700)]
TAB_Y = (8, 48)
SYSTEM = (
    "You operate a Mac for the user with command lines. Grammar: `click X Y` clicks pixel X,Y of the "
    "attached 1280x800 screenshot. Send exactly the commands needed."
)
TEXT_PROMPT = "The user said: 'switch to the second tab'. Reply with one line: click X Y"


def screenshot() -> Frame:
    from PIL import Image, ImageDraw, ImageFont

    im = Image.new("RGB", (1280, 800), (245, 245, 245))
    d = ImageDraw.Draw(im)
    try:
        f = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial.ttf", 18)
    except OSError:
        f = ImageFont.load_default()
    d.rectangle([0, 0, 1280, 56], fill=(222, 222, 226))
    for i, (name, x0, x1) in enumerate(TABS):
        fill = (255, 255, 255) if i == 0 else (205, 205, 210)
        d.rounded_rectangle([x0, TAB_Y[0], x1, TAB_Y[1]], 8, fill=fill, outline=(170, 170, 175))
        d.text((x0 + 16, 18), name, fill=(20, 20, 20), font=f)
    d.rectangle([0, 56, 1280, 100], fill=(255, 255, 255))
    d.rounded_rectangle([120, 64, 1160, 92], 14, fill=(238, 238, 242))
    d.text((140, 67), "https://example.com/inbox", fill=(90, 90, 90), font=f)
    d.text((540, 260), "Example Search", fill=(30, 30, 30), font=f)
    d.rounded_rectangle([340, 300, 940, 344], 22, outline=(150, 150, 160), width=2, fill=(255, 255, 255))
    d.text((364, 312), "Search", fill=(150, 150, 150), font=f)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=80)
    return Frame(jpeg=buf.getvalue(), width=1280, height=800, t=0.0)


def correct(text: str) -> bool:
    """True when the first click lands inside the Docs tab."""
    m = re.search(r"click\s+(\d+)\s*,?\s+(\d+)", text)
    if not m:
        return False
    x, y = int(m.group(1)), int(m.group(2))
    return TABS[1][1] <= x <= TABS[1][2] and TAB_Y[0] <= y <= TAB_Y[1]


def load_before(ref: str) -> ModuleType:
    """The provider module at `ref`, imported as a sibling of this one so its relative imports work."""
    src = subprocess.run(
        ["git", "show", f"{ref}:src/cantata/providers/claude_code.py"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    name = "cantata.providers._claude_code_before"
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader=None))
    mod.__package__ = "cantata.providers"
    sys.modules[name] = mod
    exec(compile(src, f"{ref}:src/cantata/providers/claude_code.py", "exec"), mod.__dict__)
    read = mod.ClaudeCodeProvider._read

    def tapped(self, stdout):  # the old provider drops duration_api_ms: read it off its stdout too
        return read(self, _ApiTap(stdout, self.timing))

    mod.ClaudeCodeProvider._read = tapped
    return mod


class _ApiTap:
    """A StreamReader stand-in that copies the result's duration_api_ms onto `timing`."""

    def __init__(self, reader, timing):
        self.reader, self.timing = reader, timing

    async def readline(self) -> bytes:
        line = await self.reader.readline()
        try:
            ev = json.loads(line)
        except ValueError:
            return line
        if isinstance(ev, dict) and ev.get("type") == "result" and isinstance(ev.get("duration_api_ms"), (int, float)):
            self.timing.api_ms = float(ev["duration_api_ms"])
        return line


async def one_call(p, messages: list[Message], images=()) -> dict:
    t0 = time.monotonic()
    text, error = "", None
    try:
        text = "".join([d async for d in p.stream(messages, images=images)])
    except Exception as exc:
        error = f"{type(exc).__name__}: {str(exc)[:200]}"
    t = p.timing
    return {
        "total_s": round(time.monotonic() - t0, 3),
        "ttft_s": round(t.first_token_at - t0, 3) if t.first_token_at else None,
        "api_ms": getattr(t, "api_ms", None),
        "served_model": getattr(p, "served_model", None) or None,
        "in_tok": t.input_tokens,
        "out_tok": t.output_tokens,
        "hit": correct(text),
        "text": text[:120],
        "error": error,
    }


def pct(xs: list[float], q: float) -> float | None:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))] if xs else None


def summary(rows: list[dict]) -> None:
    print(
        f"\n{'mode':12} {'n':>3} {'err':>3} {'hit':>3}  {'total p50/p95 s':>16}  {'ttft p50/p95 s':>15}"
        f"  {'api p50/p95 s':>14}  {'total-api p50/p95 s':>20}"
    )
    for mode in ("before", "after-first", "after-lead", "after"):
        got = [r for r in rows if r["mode"] == mode]
        ok = [r for r in got if not r["error"]]
        if not got:
            continue
        total = [r["total_s"] for r in ok]
        ttft = [r["ttft_s"] for r in ok if r["ttft_s"] is not None]
        api = [r["api_ms"] for r in ok if r["api_ms"] is not None]

        def two(xs):
            return f"{pct(xs, 0.5) or 0:.2f}/{pct(xs, 0.95) or 0:.2f}"

        over = [r["total_s"] - r["api_ms"] / 1000 for r in ok if r["api_ms"] is not None]
        print(
            f"{mode:12} {len(got):3} {len(got) - len(ok):3} {sum(r['hit'] for r in ok):3}  {two(total):>16}  "
            f"{two(ttft):>15}  {two([a / 1000 for a in api]):>14}  {two(over):>20}"
        )


async def bench(args: argparse.Namespace, claude: str) -> None:
    before = load_before(args.before_ref)
    msgs = [Message("system", SYSTEM), Message("user", TEXT_PROMPT)]
    frame = screenshot()
    out = open(args.out, "a") if args.out else None
    rows = []

    async def record(mode: str, i: int, p) -> None:
        row = {"mode": mode, "round": i, "model": args.model, "gap_s": args.gap, **await one_call(p, msgs, (frame,))}
        rows.append(row)
        print(json.dumps(row), flush=True)
        if out:
            out.write(json.dumps(row) + "\n")
            out.flush()

    for i in range(args.n):
        for mode in ("before", "after") if i % 2 == 0 else ("after", "before"):
            if mode == "before":
                await record("before", i, before.ClaudeCodeProvider(args.model, claude_bin=claude))
                continue
            p = cc.ClaudeCodeProvider(args.model, claude_bin=claude)
            if args.gap is not None:
                await record("after-lead" if cc._IDLE else "after-first", i, p)
                await asyncio.sleep(args.gap)
            await record("after" if cc._IDLE else "after-first", i, p)  # one key here, so any idle child is ours
    await cc.close_all()
    summary(rows)


async def reset_proof(model: str, claude: str) -> bool:
    usage: list[tuple[int, dict]] = []
    read = cc._Child.event

    async def tapped(self):  # record each reply's input usage, with the pid that answered
        ev = await read(self)
        inner = ev.get("event") or {}
        if ev.get("type") == "stream_event" and inner.get("type") == "message_start":
            usage.append((self.proc.pid, (inner.get("message") or {}).get("usage") or {}))
        return ev

    cc._Child.event = tapped
    system = Message("system", "Answer briefly.")
    plant = [system, Message("user", "Remember the word PELICAN. Reply ok.")]
    ask = [system, Message("user", "What word did I ask you to remember? Reply with the word, or NONE.")]
    p = cc.ClaudeCodeProvider(model, claude_bin=claude)
    calls = [("1 plant (warm child)", plant, (screenshot(),)), ("2 ask (same child)", ask, ())]
    calls.append(("2 ask (cold child)", ask, ()))
    replies = []
    for label, msgs, images in calls:
        if label.endswith("(cold child)"):
            await cc.close_all()
        seen = len(usage)
        row = await one_call(p, msgs, images)
        pid, u = usage[seen] if len(usage) > seen else (0, {})
        tokens = sum(u.get(k) or 0 for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
        replies.append((pid, row["text"].strip(), tokens))
        print(f"{label:22} pid {pid:>6}  input tokens {tokens:>6}  reply {row['text'].strip()!r} {row['error'] or ''}")
    await cc.close_all()
    same_child = replies[0][0] == replies[1][0] != replies[2][0]
    forgot = "NONE" in replies[1][1].upper() and "PELICAN" not in replies[1][1].upper()
    print(f"\nsame warm child for calls 1 and 2: {same_child}; call 2 answered NONE: {forgot}")
    print(f"call 2 input tokens warm {replies[1][2]} vs cold {replies[2][2]} (equal when nothing carried over)")
    print("PASS" if same_child and forgot else "FAIL")
    return same_child and forgot


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="claude-haiku-5-5")
    ap.add_argument("--n", type=int, default=12, help="rounds; each runs one call per mode")
    ap.add_argument("--out", help="append one JSON line per call to this file")
    ap.add_argument("--before-ref", default="origin/main", help="git ref whose provider is 'before'")
    ap.add_argument("--gap", type=float, help="seconds between an after-lead call and the measured after call")
    ap.add_argument("--reset-proof", action="store_true", help="prove the per-call reset instead of timing")
    args = ap.parse_args()
    claude = cc.find_claude()
    if not claude:
        print(cc.NOT_FOUND, file=sys.stderr)
        return 1
    if args.reset_proof:
        return 0 if asyncio.run(reset_proof(args.model, claude)) else 1
    asyncio.run(bench(args, claude))
    return 0


if __name__ == "__main__":
    sys.exit(main())
