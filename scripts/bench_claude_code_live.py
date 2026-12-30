"""Live on the Claude plan: how long from a transcribed request to Live's first action.

Makes real calls on your own Claude Code sign-in. From the repo root:

    .venv/bin/python scripts/bench_claude_code_live.py --n 10 --gap 0.5
    .venv/bin/python scripts/bench_claude_code_live.py --n 10 --before-ref origin/main

One Live session (`claude-code-live:<model>`, the real Live prompt, the transcript preamble and the
text-line tools) gets the same request --n times, each with a synthetic 1280x800 screenshot of three
tabs, --gap seconds apart (the user acting and speaking again). Each request runs one model step:
"first" is the time from the request to its first tool call, which is when Live starts acting.
Transcription runs on this Mac before this and is not timed here (bench_live_requests.py times all of
it). "hit" means the first step clicked the Docs tab. Rows print as JSON lines; a summary follows.

--before-ref also runs a second Live session on the planner provider at that git ref (for example
main's, which starts one `claude` process per call), request for request in turn with this
checkout's, so both see the same API conditions.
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

from cantata.config import Config
from cantata.elements import ElementTable
from cantata.live import make_backend
from cantata.live.agent import SCREEN_PROMPT, SCREEN_TOOLS
from cantata.live.tasks import Tasks
from cantata.live.transcript import TRANSCRIPT_PREAMBLE, ProviderTurns
from cantata.providers.claude_code import NOT_FOUND, find_claude
from cantata.types import Frame

TABS = [("Inbox", 80, 280), ("Docs", 290, 490), ("News", 500, 700)]
DOCS = 2
LISTED = ElementTable(
    "bench",
    0,
    1280,
    800,
    {n: {"role": "AXTab", "title": t, "x": a, "y": 8, "w": b - a, "h": 40} for n, (t, a, b) in enumerate(TABS, 1)},
)
REQUEST = "switch to the second tab"


def screenshot() -> Frame:
    from PIL import Image, ImageDraw

    im = Image.new("RGB", (1280, 800), (245, 245, 245))
    d = ImageDraw.Draw(im)
    for name, x0, x1 in TABS:
        d.rectangle([x0, 8, x1, 48], outline=(90, 90, 90), fill=(225, 225, 230))
        d.text((x0 + 20, 20), name, fill=(10, 10, 10))
    out = io.BytesIO()
    im.save(out, "JPEG", quality=80)
    return Frame(out.getvalue(), 1280, 800, time.monotonic())


def hit(name: str, args: dict) -> bool:
    """The call is an act line that clicks the Docs tab."""
    return name == "act" and any(re.match(rf"click\s+#{DOCS}\b", line) for line in args.get("lines") or [])


def pct(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))] if xs else 0.0


def load_provider(ref: str) -> ModuleType:
    """providers/claude_code.py at `ref`, imported as a sibling so its relative imports work."""
    root = Path(__file__).resolve().parent.parent
    src = subprocess.run(
        ["git", "show", f"{ref}:src/cantata/providers/claude_code.py"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    name = "cantata.providers._claude_code_ref"
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader=None))
    mod.__package__ = "cantata.providers"
    sys.modules[name] = mod
    exec(compile(src, f"{ref}:src/cantata/providers/claude_code.py", "exec"), mod.__dict__)
    return mod


async def request(turns, mode: str, i: int, model: str) -> dict:
    t0 = time.monotonic()
    first, calls, error = None, [], None
    try:
        tasks = Tasks()
        tasks.hear(REQUEST)
        tasks.begin()
        async for ev in turns.turn(tasks, screenshot()):
            if ev.kind == "look":
                await turns.tool_result(ev.call_id, "", {"ok": True, "elements": LISTED}, screenshot())
            elif ev.kind == "tool_call":
                first = first or time.monotonic() - t0
                calls.append((ev.name, ev.args))
                await turns.tool_result(ev.call_id, ev.name, {"ok": True}, screenshot())
    except Exception as exc:
        error = f"{type(exc).__name__}: {str(exc)[:160]}"
    return {
        "mode": mode,
        "round": i,
        "model": model,
        "served_model": turns.served_model or None,
        "first_s": round(first, 3) if first else None,
        "total_s": round(time.monotonic() - t0, 3),
        "hit": any(hit(n, a) for n, a in calls),
        "calls": [f"{n}: {json.dumps(a)[:80]}" for n, a in calls],
        "error": error,
    }


async def bench(args: argparse.Namespace, claude: str) -> None:
    sessions = {"this": make_backend(f"claude-code-live:{args.model}", Config(claude_bin=claude)).turns}
    if args.before_ref:
        before = load_provider(args.before_ref).ClaudeCodeProvider(args.model, claude_bin=claude)
        sessions[args.before_ref] = ProviderTurns(before, name=f"claude-code-live:{args.model}")
    for turns in sessions.values():
        turns.max_steps = 1  # time Live's first action, one model step per request
        await turns.open(TRANSCRIPT_PREAMBLE + SCREEN_PROMPT, SCREEN_TOOLS)
    rows = []
    try:
        for i in range(args.n):
            order = list(sessions.items())
            for mode, turns in order if i % 2 == 0 else order[::-1]:
                row = await request(turns, mode, i, args.model)
                rows.append(row)
                print(json.dumps(row), flush=True)
                await asyncio.sleep(args.gap)
    finally:
        for turns in sessions.values():
            await turns.close()
        from cantata.providers import claude_code

        if hasattr(claude_code, "close_all"):
            await claude_code.close_all()
    print()
    for mode in sessions:
        got = [r for r in rows if r["mode"] == mode]
        firsts = [r["first_s"] for r in got if r["first_s"]]
        print(
            f"{mode:12} {len(got)} requests, {sum(r['hit'] for r in got)} hit, "
            f"{sum(1 for r in got if r['error'])} errors; first action p50 {pct(firsts, 0.5):.2f} s, "
            f"p95 {pct(firsts, 0.95):.2f} s (request 1: {got[0]['first_s']} s)"
        )


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="claude-haiku-5-5")
    ap.add_argument("--n", type=int, default=10)
    ap.add_argument("--gap", type=float, default=0.5, help="seconds between one request's end and the next")
    ap.add_argument("--before-ref", help="also time the planner provider at this git ref, interleaved")
    args = ap.parse_args()
    claude = find_claude()
    if not claude:
        print(NOT_FOUND, file=sys.stderr)
        return 1
    asyncio.run(bench(args, claude))
    return 0


if __name__ == "__main__":
    sys.exit(main())
