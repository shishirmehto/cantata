"""How long Live waits before the text and before Return in "click a field, type two words, press Return".

macOS only, no model, no key, no input and no screen. From the repo root, after `make venv`:

    .venv/bin/python scripts/bench_focus_wait.py --n 7

The safety gate judges the text (it has a space) and the Return by the element with keyboard focus,
so each waits for the app's report of it. Two brains run the same three lines in turn, one `act` call
each, as Live and MCP do: the one at --before-ref and this checkout's. Each line goes through the real gate and the real macOS client
session (app/Tests/CantataClientTests/FocusWaitBench.swift). Only the app under the client is a fake
one: focus goes to the clicked field --delays seconds after the click. "before" also takes the proof
of a handled command away from the client, which leaves the reports of an app without this change.

"text" is the time from the click to the text, and "Return" from the text to the Return, both as the
app gets them. The second table moves focus on to a Delete button some time after the click. A Return
that lands there is a press that the gate did not judge.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import statistics
import subprocess
import sys
import tarfile
import tempfile
from io import BytesIO
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BEFORE, AFTER = "before", "after"
OLD_APP, OLD_BRAIN = "old app, new brain", "new app, old brain"
SIDES = {BEFORE: (BEFORE, False), AFTER: (AFTER, True), OLD_APP: (AFTER, False), OLD_BRAIN: (BEFORE, True)}


async def serve(text: str) -> None:
    """One brain on a free loopback port: it runs the three lines in each session that connects."""
    from websockets.asyncio.server import serve as listen
    from websockets.exceptions import ConnectionClosed

    from cantata.config import Config
    from cantata.server import Hub

    hub = Hub(Config(provider="fake", decider="fake", stt="fake:x"))
    async with listen(hub.websocket, "127.0.0.1", 0, max_size=None) as server:
        print(json.dumps(dict(port=server.sockets[0].getsockname()[1])), flush=True)
        while True:
            while not hub.sessions:
                await asyncio.sleep(0.01)
            s = next(iter(hub.sessions))
            with contextlib.suppress(ConnectionClosed):
                await s.ring.wait_first()
                for line in ("click 200 200", f'type "{text}"', "press return"):
                    await s.call("act", lines=[line])
                await s.emit("say", text="bench done")
            while s in hub.sessions:
                await asyncio.sleep(0.01)


def start_brain(src: Path, cwd: str, text: str) -> tuple[subprocess.Popen, str]:
    env = dict(os.environ, PYTHONPATH=str(src), CANTATA_FAKE_ANSWERS=json.dumps({"risk": 0.4}))
    p = subprocess.Popen(
        [sys.executable, __file__, "--serve", "--text", text],
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    return p, f"ws://127.0.0.1:{json.loads(p.stdout.readline())['port']}/v1/session"


def middle(values: list[float]) -> str:
    return f"{statistics.median(values):5.2f} s ({min(values):.2f} to {max(values):.2f})" if values else "never"


def waits(rows: list[dict]) -> tuple[list[float], list[float]]:
    text, ret = [], []
    for r in rows:
        at = [t for t, _ in r["arrived"]]
        text += [at[1] - at[0]] if len(at) > 1 else []
        ret += [at[2] - at[1]] if len(at) > 2 else []
    return text, ret


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--n", type=int, default=7, help="runs per side and delay")
    p.add_argument("--delays", default="0.02,0.1,0.3,0.6,1.0", help="seconds after the click")
    p.add_argument("--then-delete", default="0.05,0.1,0.15,0.2,0.25,0.3,0.4,0.5,0.7,0.9,1.1,1.3,1.6,2.0")
    p.add_argument("--n-delete", type=int, default=3)
    p.add_argument("--before-ref", default="origin/main")
    p.add_argument("--text", default="hello world", help="one word needs no wait before it, only the Return does")
    p.add_argument("--serve", action="store_true", help=argparse.SUPPRESS)
    a = p.parse_args()
    if a.serve:
        asyncio.run(serve(a.text))
        return
    delays, later = ([float(x) for x in s.split(",")] for s in (a.delays, a.then_delete))
    plan = [(side, d, None) for _ in range(a.n) for d in delays for side in (BEFORE, AFTER)]
    plan += [(side, delays[0], None) for _ in range(a.n) for side in (OLD_APP, OLD_BRAIN)]
    plan += [(side, 0.02, t) for _ in range(a.n_delete) for t in later for side in (BEFORE, AFTER)]
    load = os.getloadavg()[0]
    brains: dict[str, tuple[subprocess.Popen, str]] = {}
    with tempfile.TemporaryDirectory() as tmp:
        old = subprocess.run(["git", "archive", a.before_ref, "src"], cwd=ROOT, check=True, capture_output=True).stdout
        with tarfile.open(fileobj=BytesIO(old)) as tar:
            tar.extractall(tmp, filter="data")
        try:
            brains = {
                BEFORE: start_brain(Path(tmp) / "src", tmp, a.text),
                AFTER: start_brain(ROOT / "src", tmp, a.text),
            }
            out = Path(tmp) / "rows.jsonl"
            out.touch()
            runs = [
                dict(url=brains[SIDES[side][0]][1], givesProof=SIDES[side][1], focus=d, thenDelete=t)
                for side, d, t in plan
            ]
            (Path(tmp) / "plan.json").write_text(json.dumps(dict(out=str(out), runs=runs)))
            subprocess.run(
                [ROOT / "app/scripts/test.sh", "--filter", "FocusWaitBench"],
                env=dict(os.environ, CANTATA_FOCUS_BENCH=str(Path(tmp) / "plan.json")),
                check=True,
                stdout=subprocess.DEVNULL,
            )
            rows = [json.loads(line) for line in out.read_text().splitlines()]
        finally:
            for proc, _ in brains.values():
                proc.kill()
                proc.wait()
    errors = [r["error"] for r in rows if "error" in r]
    done = list(zip(plan, rows, strict=True))
    print(
        f"load {load:.0f} at the start, {os.getloadavg()[0]:.0f} at the end. {len(rows)} runs, {len(errors)} errors {errors[:3]}"
    )
    print(f"\n{'focus moves':<13}{'side':<21}{'text':<26}{'Return':<26}{'both':<26}{'ran':<7}reports")
    cells = [(d, side) for d in delays for side in (BEFORE, AFTER)] + [(delays[0], OLD_APP), (delays[0], OLD_BRAIN)]
    for d, side in cells:
        got = [r for (s, x, t), r in done if (s, x, t) == (side, d, None)]
        text, ret = waits(got)
        both = [x + y for x, y in zip(text, ret)] if len(text) == len(ret) else []
        states = statistics.median(r["states"] for r in got)
        print(
            f"{d:<5} s      {side:<21}{middle(text):<26}{middle(ret):<26}{middle(both):<26}{len(ret)}/{len(got):<5}{states:.0f}"
        )
    print("\nfocus goes on to Delete: what got the text and the Return")
    for side in (BEFORE, AFTER):
        got = [(t, r) for (s, _, t), r in done if s == side and t is not None]
        for what in ("type on", "return on"):
            on = [(t, w.removeprefix(what + " ")) for t, r in got for _, w in r["arrived"] if w.startswith(what)]
            bad = sorted({t for t, w in on if w == "Delete selected"})
            print(
                f"{side:<8}{what:<11}field {sum(w == 'Message' for _, w in on):>3}, Delete {sum(w == 'Delete selected' for _, w in on):>3}, "
                f"refused or asked {len(got) - len(on):>3} of {len(got)}" + (f"  (Delete at {bad} s)" if bad else "")
            )


if __name__ == "__main__":
    main()
