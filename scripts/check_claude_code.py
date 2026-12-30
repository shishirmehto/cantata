"""Does Cantata still work on the user's own Claude plan? One verdict from five small model calls.

verify-cantata's `claude` suite runs this. From the repo root:

    .venv/bin/python scripts/check_claude_code.py [--model haiku] [--out DIR]

It makes real calls through the `claude` CLI you installed and signed in to, never with an API key:

1. Sign-in: `claude auth status`, in the environment the planner gives the CLI, reports a Claude plan. No model call.
2. Planner: the brain, with its real prompt, safety gate and dry-run input, is asked to click the Docs tab
   of a synthetic screenshot through `claude-code:`. One call. The click must land in the tab.
3. Live: one step of `claude-code-live:` on the same kind of screenshot (bench_claude_code_live.py). One call.
   Its first action must go for the Docs tab.
4. Reset: bench_claude_code.py's --reset-proof. Three calls. Nothing from one call may reach the next.

It stops at the first problem, so a broken path costs few calls. A CLI that reports an API key when it starts is
stopped before it gets a task. No screen is captured and no input is posted. The last line says what happened.
Exit 0: pass. 1: fail. 4: this Mac cannot run it now (no trusted CLI, no Claude plan sign-in, or the plan is
at its usage limit).
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import subprocess
import sys
from pathlib import Path

import bench_claude_code
import bench_claude_code_live

from cantata.act.executor import Executor
from cantata.act.quartz import DryRunBackend
from cantata.brain import Brain, BrainConfig
from cantata.capture.ring import FrameRing
from cantata.clock import SessionClock
from cantata.config import Config
from cantata.decide.local import LocalDecider
from cantata.live import make_backend
from cantata.live.agent import SCREEN_PROMPT, SCREEN_TOOLS
from cantata.live.transcript import TRANSCRIPT_PREAMBLE
from cantata.providers import claude_code as cc
from cantata.providers import get_provider
from cantata.safety.gate import SafetyGate
from cantata.safety.killswitch import KillSwitch
from cantata.types import DisplayGeometry

UNREACHABLE = 4  # verify.sh's exit code for a precondition this Mac does not meet


class Failed(Exception):
    """A path did not work."""


class Unreachable(Exception):
    """This Mac cannot run the check now, which says nothing about Cantata."""


@dataclasses.dataclass
class Seen:
    """What the CLI reported over this run."""

    calls: int = 0
    plan_limit: bool = False


def watch_cli() -> Seen:
    """Count this run's model calls, and refuse a CLI that would use an API key. Its start-up event comes with
    the empty reset the provider sends first, so a refused CLI never gets a task."""
    seen = Seen()
    read = cc._Child.event

    async def event(self):
        ev = await read(self)
        kind = ev.get("type")
        if kind == "system" and ev.get("subtype") == "init" and ev.get("apiKeySource") != "none":
            raise cc.ProviderError(f"the CLI reported API key source {str(ev.get('apiKeySource'))[:40]}, wanted none")
        elif kind == "stream_event" and (ev.get("event") or {}).get("type") == "message_start":
            seen.calls += 1
        elif kind == "rate_limit_event" and (ev.get("rate_limit_info") or {}).get("status") == "rejected":
            seen.plan_limit = True
        return ev

    cc._Child.event = event
    return seen


def plan_cli() -> str:
    """The trusted `claude`, when it is signed in with a Claude plan. Prints nothing else it reports (email, org)."""
    claude = cc.find_claude()
    if not claude:
        raise Unreachable("no trusted Claude Code CLI (CANTATA_CLAUDE_BIN, the usual install folders, PATH)")
    try:
        out = subprocess.run(
            [claude, "auth", "status", "--json"],
            env=cc.claude_env(claude),
            cwd=Path.home(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
        ).stdout
        status = json.loads(out)
        method = str(status["authMethod"]) if status["loggedIn"] else ""
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as exc:
        raise Unreachable(f"`claude auth status` did not report a sign-in ({type(exc).__name__})") from exc
    if not method:
        raise Unreachable("Claude Code is not signed in: run `claude`, then /login")
    if method != "claude.ai":
        raise Unreachable(f"Claude Code is signed in with {method[:40]}, not a Claude plan: this suite uses no API key")
    print("sign-in: a Claude plan")
    return claude


def check_served(asked: str, served: str | None) -> None:
    if asked not in (served or ""):
        raise Failed(f"asked for {asked}, the CLI reported {served or 'no model'}")


async def planner(model: str, out: Path | None) -> str:
    """One dry-run brain turn. Returns the model that served it."""
    clock, ring, killswitch = SessionClock(), FrameRing(), KillSwitch()
    shot = bench_claude_code.screenshot()
    if out:
        (out / "screen.jpg").write_bytes(shot.jpeg)
    display = DisplayGeometry(1, 0, 0, shot.width, shot.height, 1.0)  # one point per pixel
    ring.push(dataclasses.replace(shot, t=clock.now(), display=display))
    provider, decider, posted = get_provider(f"claude-code:{model}"), LocalDecider(), DryRunBackend()
    brain = Brain(
        provider=provider,
        decider=decider,
        ring=ring,
        executor=Executor(posted, clock, killswitch),
        gate=SafetyGate(decider),
        clock=clock,
        killswitch=killswitch,
        config=BrainConfig(max_turns=1),
    )
    result = await brain.run("click the Docs tab")
    if result.status == "error":
        raise Failed(f"planner: {result.error}")
    check_served(model, provider.served_model)
    clicks = [f"click {e.x:.0f} {e.y:.0f}" for e in posted.posted if e.kind == "mouse_down"]
    if not clicks or not bench_claude_code.correct(clicks[0]):
        raise Failed(f"planner: wanted a click in the Docs tab, got {clicks[0] if clicks else 'no click'}")
    print(f"planner: {clicks[0]} is in the Docs tab")
    return provider.served_model


async def live(model: str) -> None:
    turns = make_backend(f"claude-code-live:{model}", Config()).turns
    turns.max_steps = 1
    await turns.open(TRANSCRIPT_PREAMBLE + SCREEN_PROMPT, SCREEN_TOOLS)
    try:
        row = await bench_claude_code_live.request(turns, "check", 1, model)
    finally:
        await turns.close()
    print(f"live: {json.dumps(row)}")
    if row["error"]:
        raise Failed(f"live: {row['error']}")
    check_served(model, row["served_model"])
    if not row["hit"]:
        raise Failed(f"live: wanted an action on the Docs tab, got {row['calls'] or 'no action'}")


async def check(model: str, out: Path | None, seen: Seen) -> str:
    claude = plan_cli()
    try:
        served = await planner(model, out)
        await live(model)
        if not await bench_claude_code.reset_proof(model, claude):
            raise Failed("reset: a call saw the one before it, or got no answer")
    except Failed as exc:
        if seen.plan_limit or "not signed in" in str(exc):
            raise Unreachable(str(exc)) from exc
        raise
    finally:
        await cc.close_all()
    return f"planner and Live acted on the right tab, no call saw another; {seen.calls} {served} calls, no API key"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="haiku")
    ap.add_argument("--out", type=Path, help="existing folder for the screenshot the planner saw")
    args = ap.parse_args()
    try:
        note, code = asyncio.run(check(args.model, args.out, watch_cli())), 0
    except Failed as exc:
        note, code = str(exc), 1
    except Unreachable as exc:
        note, code = str(exc), UNREACHABLE
    print(" ".join(note.split()))
    return code


if __name__ == "__main__":
    sys.exit(main())
