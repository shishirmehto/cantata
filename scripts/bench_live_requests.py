"""Live on the Claude plan, end to end: from the end of speech to the first right action, and to the end.

Eight spoken requests (scripts/live_bench_apps.py) on eight small drawn apps with the accessibility
elements a real app reports, which for icon buttons and some switches is nothing, and seven conversations
(--cases talks) with several tasks. From the repo root:

    .venv/bin/python scripts/bench_live_requests.py --rounds 1 --before-ref origin/main
    .venv/bin/python scripts/bench_live_requests.py --rounds 1 --cases mute,switch
    .venv/bin/python scripts/bench_live_requests.py --cases talks --typed --before-ref origin/main
    .venv/bin/python scripts/bench_live_requests.py --oracle      # offline: no model, no speech model

It makes real calls on your own Claude Code sign-in and prints how many. Nothing touches the real
screen, pointer, keyboard or microphone: each side is one process with a real brain Session in
Background mode, started as the app starts it, and this script plays the app. The voice is macOS
`say`, streamed in real time in 100 ms chunks through Cantata's own end-of-speech detection and
speech model. Lines the brain sends change the drawn app after 170 ms, the next of 4 frames a second
shows it, `ax.query` is answered from the same drawing, and a confirmation is counted and approved.

--before-ref adds a second side that runs the brain at that git ref, request for request in turn
with this checkout's (the order alternates), so both see the same network and API conditions.

A request counts as done when the app reached the asked state with nothing wrong done on the way.
Times are from the last voiced sample. "first" is the first action that brought the request closer,
"finished" is when the app reached the asked state, "calls" the model calls of the request.
"goals" is how many of the things asked for in a conversation were done. After "Stop" none may follow.
--typed gives Live the words themselves, with a stand-in for the voice, so it needs no speech model.
"""

from __future__ import annotations

import argparse
import array
import asyncio
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
import wave
from contextlib import aclosing
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RATE = 24_000
CHUNK_S = 0.1
ACK_S = 0.025
APPEAR_S = 0.17  # an app answers in about this long (median)
FRAME_S = 0.25
KEYS = ("ANTHROPIC", "OPENAI", "GEMINI", "GOOGLE", "GROQ", "DEEPSEEK", "OPENROUTER", "JEV", "DEXTER", "AI_GATEWAY")


# ------------------------------------------------------------------ one side
class Desk:
    """The app's side of the socket, over one drawn app at a time."""

    def __init__(self, ax_s: float):
        self.session = None
        self.app = None
        self.ax_s = ax_s
        self.seq = 0
        self.t0 = time.monotonic()
        self.events: list[dict] = []
        self.asked = 0
        self.serial = 0
        self.shots: list[tuple[float, bytes]] = []  # (when it is on screen, the screen)
        self.tasks: set[asyncio.Task] = set()

    def show(self, app) -> None:
        self.app, self.events, self.asked = app, [], 0
        self.shots = [(0.0, app.jpeg())]

    def note(self, line: str, effect: str) -> None:
        self.events.append({"t": time.monotonic(), "line": line, "effect": effect})
        if self.app.done() and not any(e.get("done") for e in self.events):
            self.events[-1]["done"] = True

    def note_say(self, text: str, effect: str, done: bool = False) -> None:
        self.events.append({"t": time.monotonic(), "say": text, "effect": effect, "done": done or self.app.done()})

    async def tell(self, kind: str, **data) -> None:
        await self.session.receive(json.dumps({"type": kind, "data": data}))

    async def send(self, msg) -> None:
        if not isinstance(msg, str):
            return
        ev = json.loads(msg)
        kind, data = ev["type"], ev["data"]
        if kind == "say":
            text = data["text"]
            if hasattr(self.app, "tell"):
                self.note_say(text, self.app.tell(text))
            else:
                told = any(a in text for a in self.app.answers)
                self.note_say(text, "right" if told else "", told)
        elif answer := {
            "computer.commands": self.run,
            "ax.query": self.look,
            "confirm.request": self.confirm,
        }.get(kind):
            task = asyncio.create_task(answer(data))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)

    async def confirm(self, data) -> None:
        self.asked += 1
        self.events.append({"t": time.monotonic(), "asked": data["summary"], "effect": ""})
        await asyncio.sleep(1.0)  # a quick user
        await self.tell("confirm.reply", confirm_id=data["confirm_id"], approved=True)

    async def look(self, data) -> None:
        await asyncio.sleep(self.ax_s)
        await self.tell("ax.result", query_id=data["query_id"], elements=self.app.elements(), frame=[1280, 800])

    async def run(self, data) -> None:
        for item in data["cmds"]:
            await asyncio.sleep(ACK_S)
            self.serial = int(item["cmd_id"][2:])
            error = self.act(item["line"])
            result = {"cmd_id": item["cmd_id"], "ok": not error, "at": self.now()}
            await self.tell("computer.command.results", results=[{**result, **({"error": error} if error else {})}])

    def act(self, line: str) -> str:
        """Do one line in the drawn app; the client's error, or ""."""
        from cantata.commands import Command, parse_line

        cmd = parse_line(line, width=1280, height=800)
        if not isinstance(cmd, Command):
            return "bad_command"
        a, app = cmd.args, self.app
        if cmd.verb in ("click", "double"):
            count = 2 if cmd.verb == "double" else a["count"]
            effect = app.click(a["x"], a["y"], count) if a.get("button", "left") == "left" else ""
        elif cmd.verb == "type":
            effect = app.type(a["text"])
        elif cmd.verb == "press":
            effect = app.press(tuple(a["keys"]))
        elif cmd.verb == "open" and not app.open(a["text"]):
            self.note(line, "")
            return "open_not_found: no app or folder has that name"
        else:
            effect = ""
        self.note(line, effect)
        self.shots.append((time.monotonic() + APPEAR_S, app.jpeg()))
        return ""

    def now(self) -> float:
        return time.monotonic() - self.t0

    async def frames(self) -> None:
        from cantata.server.session import HEADER

        while True:
            now = time.monotonic()
            while len(self.shots) > 1 and self.shots[1][0] <= now:
                self.shots.pop(0)
            self.seq += 1
            await self.session.receive(HEADER.pack(1, self.now(), self.seq) + self.shots[0][1])
            await asyncio.sleep(FRAME_S)

    async def states(self) -> None:
        """Report focus as `publishState` of ClientSession.swift does: every 0.5 s it sends what it read 0.5 s before,
        when that is new or the last report is a second old."""
        read = sent = None
        sent_t = 0.0
        while True:
            if read and (read != sent or time.monotonic() - sent_t >= 1):
                await self.tell("client.state", **read)
                sent, sent_t = read, time.monotonic()
            read = {"held": [], "frontmost_app": self.app.app}
            if (f := self.app.focused()) is not None:
                ax = f.ax or {}
                title = ax.get("title") or ax.get("label") or ax.get("placeholder") or ""
                read["ax_focus"] = {"role": f.role, "title": title, "after_cmd": f"c_{self.serial:012d}"}
            await asyncio.sleep(0.5)


def tap(provider, calls: list[dict], left: dict) -> None:
    """Record each model call: when, how long, and what came back. None is made once `left` is used up."""
    from cantata.providers.base import ProviderError

    inner = provider.stream

    async def stream(messages, **kw):
        if len(calls) >= left["calls"]:
            left["cut"] = True
            raise ProviderError("the bench reached --max-calls")
        row = {"t": time.monotonic(), "user": messages[-1].content, "reply": "", "first_s": None, "s": None}
        calls.append(row)
        try:
            async with aclosing(inner(messages, **kw)) as deltas:
                async for delta in deltas:
                    row["first_s"] = row["first_s"] or time.monotonic() - row["t"]
                    row["reply"] += delta
                    yield delta
        finally:
            row["s"] = time.monotonic() - row["t"]
            timing = getattr(provider, "timing", None)
            row["tokens_in"] = getattr(timing, "input_tokens", None)
            row["tokens_out"] = getattr(timing, "output_tokens", None)

    provider.stream = stream


def picked(line: str, seen) -> str:
    """A click by the number of the element there, as the model has to write it."""
    from cantata.commands import parse_line

    p = parse_line(line, width=1280, height=800)
    if p.verb not in ("click", "double") or seen is None or seen.elements is None:
        return line
    x, y = p.args["x"], p.args["y"]
    there = {
        n: e["w"] * e["h"]
        for n, e in seen.elements.elements.items()
        if e["x"] <= x < e["x"] + e["w"] and e["y"] <= y < e["y"] + e["h"]
    }
    return f"{p.verb} #{min(there, key=there.get)}" if there else line


def oracle(provider, desk: Desk) -> None:
    from live_bench_apps import ORACLE, Talk

    async def stream(messages, **kw):
        if isinstance(desk.app, Talk):
            async for line in follow(desk, messages):
                yield line
            return
        for line in (*ORACLE[desk.app.name], "done"):
            line = picked(line, desk.session.live.seen)
            verb, _, rest = line.partition(" ")
            yield (f"say: {rest}\n" if verb == "say" else f"{line}\n" if verb == "done" else f"act: {line}\n")
            await asyncio.sleep(0.02)

    provider.stream = stream


async def follow(desk: Desk, messages):
    """A model that does what the user said in a Talk, one goal after the other, in the grammar it is offered."""
    from live_bench_apps import CANADA, Form, Setup

    talk, system, user = desk.app, messages[0].content, messages[-1].content
    asked = user.partition("What the user said (transcribed on the Mac):\n")[2]
    asked = asked.partition("\n")[0] + "".join(l for l in asked.splitlines() if l.startswith("Said while you worked"))
    keeps_a_list = "add|now|drop" in system
    news = user.partition("The user just said ")[2] if keeps_a_list else ""
    for words in ("No, make it Denmark", "What is left?"):
        if words in news:
            yield f"task: now {words}\n"
            asked += f" {words}"
    if "Skip the dark mode" in news:
        yield "task: drop turn on dark mode\ntask: drop Skip the dark mode\n"
    first = keeps_a_list and "step 1." in user.partition("\n")[0]
    goals = (*talk.goals, *talk.taken_back) if first else talk.goals
    todo = [g for g in goals if g.words.lower() in asked.lower() and not talk.reached(g)]
    todo.sort(key=lambda g: asked.lower().find(g.words.lower()))
    if talk.name == "corrected" and "Denmark" not in asked and talk.front.saved != "Canada":
        todo = [CANADA]
    if first:
        for goal in todo[1:]:
            yield f"task: add {goal.words}\n"
        todo = todo[:1]
    lines, last = todo[0].lines if todo else (), len(todo) < 2
    if todo and todo[0].app not in ("", talk.app):
        lines, last = (f'open "{todo[0].app}"',), False
    elif todo and isinstance(talk.front, Form) and not talk.front.open:
        lines, last = ("click 600 426",), False
    elif todo and isinstance(talk.front, Setup):
        page = talk.front.page
        lines, last = (f"click 500 {250 + (2 - page) % 3 * 60}", "click 480 480"), page == len(talk.front.ROOMS) - 1
    for line in lines:
        verb, _, rest = line.partition(" ")
        if verb == "failed:" and keeps_a_list:
            yield f"{line}\n"
            return
        yield f"say: {rest}\n" if verb in ("say", "failed:") else f"act: {picked(line, desk.session.live.seen)}\n"
        await asyncio.sleep(0.02)
    if last:
        yield "done\n"


def voice(seconds: float = 0.6) -> bytes:
    """A stand-in for a voice, for --oracle: a 4 Hz syllable rhythm."""
    import math

    n = int(seconds * RATE)
    loud = (
        int((0.7 + 0.3 * math.sin(2 * math.pi * 4 * i / RATE)) * 2200) * (1 if i // 20 % 2 else -1) for i in range(n)
    )
    return array.array("h", loud).tobytes()


def spoken(text: str, folder: Path, name: str) -> bytes:
    path = folder / f"{name}.wav"
    if not path.exists():
        subprocess.run(["say", "-v", "Samantha", "-o", str(path), f"--data-format=LEI16@{RATE}", text], check=True)
    with wave.open(str(path)) as w:
        return w.readframes(w.getnframes())


def last_voiced(pcm: bytes) -> float:
    """Seconds into `pcm` at which the voice ends."""
    a = array.array("h", pcm)
    return next((i for i in range(len(a) - 1, -1, -1) if abs(a[i]) > 500), len(a)) / RATE


async def side(args) -> None:
    """Read case names from stdin, run each, and write one JSON row per case."""
    from live_bench_apps import APPS, TALKS, Talk

    from cantata.config import Config
    from cantata.server.session import Session

    folder = Path(args.folder)
    os.environ.setdefault("CANTATA_DATA_DIR", str(folder / "data"))
    desk = Desk(args.ax_ms / 1000)
    s = Session(Config(provider=f"claude-code:{args.model}", decider="local", stt=args.stt), desk)
    s.cfg.data_dir = str(folder / "data")
    desk.session = s
    apps = {a.name: a for a in (*APPS, *TALKS)}
    desk.show(next(iter(apps.values()))())
    await s.create(
        {
            "modes": ["dry-run", "background", "drive"],
            "mode": "background",
            "platform": "macos",
            "displays": [{"id": 0, "width_pt": 1280, "height_pt": 800, "scale": 1, "origin": [0, 0]}],
            "capabilities": ["ax.query", "ax.elements", "live", "voice.out"],
        }
    )

    async def refuse(*a, **kw):
        raise ValueError("no planner in this bench")

    s.start = refuse
    stop, stopped = s.stop, []

    async def stops(*a, **kw):
        stopped.append(time.monotonic())
        await stop(*a, **kw)

    s.stop = stops
    pumps = [asyncio.create_task(desk.frames()), asyncio.create_task(desk.states())]
    calls: list[dict] = []
    left = {"calls": 0, "cut": False}  # what the bench allows for this case
    words: list[str] = []  # what the user says next, for a side without a speech model
    if args.oracle or args.typed:

        class Heard:
            name = "scripted"

            async def transcribe(self, pcm, rate):
                return words.pop(0)

        from cantata.live import transcript

        transcript.local_stt = lambda config: Heard()
    await s.live_start(f"claude-code-live:{args.model}")
    backend = s.live.backend
    if args.oracle:
        oracle(backend.turns.provider, desk)
    tap(backend.turns.provider, calls, left)
    if warm := getattr(backend.stt, "warm", None):
        await warm()  # loading the speech model takes seconds, once per start of the app
    loop = asyncio.get_running_loop()
    print(json.dumps({"ready": True, "stt": backend.stt.name}), flush=True)
    while order := (await loop.run_in_executor(None, sys.stdin.readline)).split():
        case, left["calls"], left["cut"] = order[0], int(order[1]), False
        app = apps[case]()
        desk.show(app)
        calls.clear()
        stopped.clear()
        talk = isinstance(app, Talk)
        later = list(app.later) if talk else []
        said = len(later) + 1
        words[:] = [app.say, *(more for _, more in later)]

        def speech(text: str, name: str) -> bytes:
            return voice() if args.oracle or args.typed else spoken(text, folder, name)

        # A quiet room first, as the microphone hears it before the user speaks.
        pcm = bytes(2 * RATE) + speech(app.say, case)
        turns, heard = backend._turns, backend._heard
        start = time.monotonic()
        speech_end = start + last_voiced(pcm)
        step = int(CHUNK_S * RATE) * 2
        pcm += bytes(-len(pcm) % step)
        ended = None  # since when nothing is left to do
        for i in range(10_000):  # the microphone never stops: silence follows the voice
            quiet = i * step - len(pcm) >= 2 * RATE  # a second, so that what is said next is an utterance of its own
            if later and quiet and sum("line" in e for e in desk.events) >= later[0][0]:
                pcm = pcm.ljust(i * step, b"\0") + speech(later.pop(0)[1], f"{case}-{len(later)}")
                pcm += bytes(-len(pcm) % step)
            chunk = pcm[i * step : (i + 1) * step] or bytes(step)
            await asyncio.sleep(max(0.0, start + (i + 1) * CHUNK_S - time.monotonic()))
            s.live.feed_audio(chunk)
            over = backend._turns > turns and backend._turn is None and not desk.tasks
            over = over and backend._heard - heard >= said
            ended = (ended or time.monotonic()) if over else None
            if over and time.monotonic() - ended >= (1.0 if talk else 0.0):  # a talk goes on with its next task
                break
            if time.monotonic() - speech_end > args.timeout:
                break
        ended = ended or time.monotonic()
        right = next((e["t"] for e in desk.events if e["effect"] == "right"), None)
        finished = next((e["t"] for e in desk.events if e.get("done")), None)
        wrong = [e.get("line") for e in desk.events if e["effect"] == "wrong"]
        done = finished is not None and (app.done() or bool(app.answers))
        if talk and app.stops:  # a line that was on its way when Stop came still arrives
            late = (
                [e["line"] for e in desk.events if "line" in e and e["t"] > stopped[0] + 2 * ACK_S] if stopped else []
            )
            wrong, done = wrong + late, bool(stopped)
        row = {
            "case": case,
            "heard": s.live.user_text,
            "utterances": backend._heard - heard,
            "done": done and not wrong,
            "goals": [sum(map(app.reached, app.goals)), len(app.goals)] if talk else [int(done), 1],
            "first_s": round(right - speech_end, 3) if right else None,
            "finished_s": round(finished - speech_end, 3) if finished else None,
            "ended_s": round(ended - speech_end, 3),
            "calls": len(calls),
            "cut": left["cut"],  # --max-calls ended it: not a result
            "asked": desk.asked,
            "wrong": wrong,
            "input_s": round(calls[0]["t"] - speech_end, 3) if calls else None,
            "model": [
                {k: round(v, 3) if isinstance(v, float) else v for k, v in {**c, "t": c["t"] - speech_end}.items()}
                for c in calls
            ],
            "events": [{**e, "t": round(e["t"] - speech_end, 3)} for e in desk.events],
            "errors": list(s.live.metrics.errors),
        }
        s.live.metrics.errors.clear()
        print(json.dumps(row), flush=True)
    for pump in pumps:
        pump.cancel()
    await s.live_stop()
    from cantata.providers.claude_code import close_all

    await close_all()


# ------------------------------------------------------------------ the bench
async def start(name: str, src: Path, args, folder: Path) -> asyncio.subprocess.Process:
    env = {k: v for k, v in os.environ.items() if not k.startswith(KEYS)}
    env["PYTHONPATH"] = f"{src}{os.pathsep}{Path(__file__).resolve().parent}"
    argv = [sys.executable, __file__, "--side", "--folder", str(folder), "--model", args.model, "--stt", args.stt]
    argv += ["--ax-ms", str(args.ax_ms), "--timeout", str(args.timeout)]
    argv += [flag for flag, on in (("--oracle", args.oracle), ("--typed", args.typed)) if on]
    pipe = asyncio.subprocess.PIPE
    with open(folder / f"{name}.log".replace("/", "-"), "w") as log:  # the child has its own handle
        proc = await asyncio.create_subprocess_exec(*argv, stdin=pipe, stdout=pipe, stderr=log, env=env, limit=1 << 26)
    line = await proc.stdout.readline()
    if not line:
        raise SystemExit(f"{name} did not start: see {log.name}")
    print(f"{name}: {line.decode().strip()}", file=sys.stderr)
    return proc


def spread(xs: list[float]) -> str:
    return f"{statistics.median(xs):5.2f} ({min(xs):.2f} to {max(xs):.2f})" if xs else "    -"


def report(rows: list[dict], names: list[str]) -> str:
    out = []
    for name in names:
        got = [r for r in rows if r["side"] == name]
        if not got:
            continue
        out.append(
            f"{name:12} {sum(r['done'] for r in got)}/{len(got)} done"
            f" | goals {sum(r['goals'][0] for r in got)}/{sum(r['goals'][1] for r in got)}"
            f" | wrong {sum(len(r['wrong']) for r in got)}"
            f" | first right action s {spread([r['first_s'] for r in got if r['first_s'] is not None])}"
            f" | finished s {spread([r['finished_s'] for r in got if r['done'] and r['finished_s'] is not None])}"
            f" | turn over s {spread([r['ended_s'] for r in got])}"
            f" | calls {statistics.mean(r['calls'] for r in got):.2f} (at most {max(r['calls'] for r in got)})"
            f" | asked {sum(r['asked'] for r in got)}"
        )
    return "\n".join(out)


async def bench(args) -> int:
    from live_bench_apps import APPS, TALKS

    names = [a.name for a in (*APPS, *TALKS)]
    cases = args.cases.split(",") if args.cases else [a.name for a in APPS]
    cases = [a.name for a in TALKS] if cases == ["talks"] else cases
    if unknown := [c for c in cases if c not in names]:
        raise SystemExit(f"unknown case {unknown[0]!r}; known: {', '.join(names)}")
    folder = Path(args.out or tempfile.mkdtemp(prefix="cantata-live-requests-"))
    (folder / "data").mkdir(parents=True, exist_ok=True)
    sources = {"this": ROOT / "src"}
    if args.before_ref:
        before = folder / "before"
        before.mkdir(exist_ok=True)
        tar = subprocess.run(["git", "archive", args.before_ref, "src"], cwd=ROOT, check=True, capture_output=True)
        subprocess.run(["tar", "-x", "-C", str(before)], input=tar.stdout, check=True)
        sources = {args.before_ref: before / "src", **({} if args.only_before else sources)}
    sides = {name: await start(name, src, args, folder) for name, src in sources.items()}
    rows: list[dict] = []
    try:
        with open(folder / "rows.jsonl", "a") as record:
            for r in range(args.rounds):
                for i, case in enumerate(cases):
                    order = list(sides.items())
                    for name, proc in order if (r + i) % 2 == 0 else order[::-1]:
                        left = args.max_calls - sum(row["calls"] for row in rows)
                        proc.stdin.write(f"{case} {left}\n".encode())
                        await proc.stdin.drain()
                        line = await proc.stdout.readline()
                        if not line:
                            raise SystemExit(f"{name} stopped: see {folder}")
                        row = {"side": name, "round": r + 1, **json.loads(line)}
                        rows.append(row)
                        record.write(json.dumps(row) + "\n")
                        record.flush()
                        shown = {
                            k: row[k] for k in "done goals first_s finished_s ended_s calls asked wrong cut".split()
                        }
                        print(f"{name:12} {case:9} {json.dumps(shown)}", flush=True)
    finally:
        for proc in sides.values():
            proc.stdin.close()
        await asyncio.gather(*(asyncio.wait_for(p.wait(), 20) for p in sides.values()), return_exceptions=True)
    print(f"\n{report(rows, list(sides))}\n{sum(r['calls'] for r in rows)} model calls; rows in {folder}/rows.jsonl")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="sonnet")
    ap.add_argument("--rounds", type=int, default=1)
    ap.add_argument("--cases", default="", help="comma list, or talks; the eight requests by default")
    ap.add_argument("--before-ref", help="also run the brain at this git ref, in turn with this checkout's")
    ap.add_argument("--only-before", action="store_true", help="with --before-ref: run only that side")
    ap.add_argument("--stt", default="parakeet:v3", help="the talk keys' speech model in the config")
    ap.add_argument("--ax-ms", type=float, default=60.0, help="how long the app takes to answer ax.query")
    ap.add_argument(
        "--max-calls", type=int, default=200, help="make no more model calls than this, both sides together"
    )
    ap.add_argument("--timeout", type=float, default=60.0, help="seconds after the end of speech")
    ap.add_argument("--out", help="folder for the rows, the voices and each side's log; a new one by default")
    ap.add_argument("--oracle", action="store_true", help="offline: a scripted model that knows each answer")
    ap.add_argument("--typed", action="store_true", help="no speech model: Live gets the words themselves")
    ap.add_argument("--side", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--folder", help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args.side:
        asyncio.run(side(args))
        return 0
    return asyncio.run(bench(args))


if __name__ == "__main__":
    sys.exit(main())
