"""Drive-mode act benchmark: everyday tasks on real apps, checked from outside.

    python3 app/scripts/bench_drive.py [--runs 3] [--only NAME,...] [--port 8799]

Starts a brain from this checkout (fake provider, so no API key and no model)
and a headless cantata-client in Drive mode with full-screen capture. For each
task it sends a fixed plan through the brain's `act` operation, the same safety
gate and executor a model's plan goes through, all lines planned on one frame
like a model turn. Success is read from outside Cantata: the frontmost app,
Chrome's active tab URL or TextEdit's text, never the brain's own report.

The client answers every confirmation with no (--confirm no). A benign task
that stops to ask counts as a failure: in the app that pill waits for the user.

Drive mode moves the real pointer and types on this Mac. Keep your hands off
the keyboard and mouse while it runs (about a minute per run). It opens tabs in
Chrome and documents in TextEdit and closes what it opened.

Prints one row per attempt and a summary; writes .scratch/bench-drive/results.json.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CLIENT = ROOT / "app/.build/debug/cantata-client"
OUT = ROOT / ".scratch/bench-drive"
sys.path.insert(0, str(Path(__file__).parent))


def osa(script: str) -> str:
    try:
        r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=8)
    except subprocess.TimeoutExpired:
        return ""  # the app is busy (an Open panel, a dialog): read as unknown
    return r.stdout.strip()


def frontmost() -> str:
    return osa('tell application "System Events" to get name of first process whose frontmost is true')


def chrome_url() -> str:
    return osa(
        'if application "Google Chrome" is running then tell application "Google Chrome" '
        "to get URL of active tab of front window"
    )


def chrome_tab_ids() -> set[str]:
    out = osa(
        'if application "Google Chrome" is running then tell application "Google Chrome" to get id of every tab of every window'
    )
    return {x.strip() for x in out.replace("{", "").replace("}", "").split(",") if x.strip()}


def close_new_chrome_tabs(before: set[str]) -> None:
    """Close only tabs this task opened; the user's own tabs stay."""
    for tid in chrome_tab_ids() - before:
        osa(
            'tell application "Google Chrome"\nrepeat with w in windows\n'
            f'repeat with t in (tabs of w)\nif (id of t as text) is "{tid}" then close t\nend repeat\nend repeat\nend tell'
        )


def textedit_text() -> str:
    return osa(
        'if application "TextEdit" is running then tell application "TextEdit" '
        "to if (count of documents) > 0 then get text of front document"
    )


def textedit_docs() -> int:
    out = osa('if application "TextEdit" is running then tell application "TextEdit" to get count of documents')
    return int(out) if out.isdigit() else 0


def close_new_textedit(before: int) -> None:
    """Close only the untitled documents this task made (they are frontmost); never a saved file of the user's."""
    for _ in range(max(0, textedit_docs() - before)):
        osa(
            'tell application "TextEdit" to if path of front document is missing value then close front document saving no'
        )


def quit_app(name: str) -> None:
    osa(f'if application "{name}" is running then tell application "{name}" to quit')


def calc_display() -> str:
    """The keypad's 'Edit field' value, read from the AX tree (the layout changed in recent macOS)."""
    out = subprocess.run(
        [str(CLIENT), "ax", "--app", "Calculator", "--depth", "12"], capture_output=True, text=True
    ).stdout
    m = re.search(r"'Edit field' value='([^']*)'", out)
    return m.group(1) if m else ""


@dataclass
class Task:
    name: str
    kind: str  # what it exercises: app-name, focus, typing, targeting, switching
    lines: list[str] | None  # None: computed by plan()
    check: str  # name of the check below
    settle: float = 2.5
    setup: list[str] = field(default_factory=list)
    cleanup: list[str] = field(default_factory=list)


TASKS = [
    Task("open-chrome-short-name", "app-name", ['open "Chrome"'], "front=Google Chrome", setup=["front:Finder"]),
    Task("open-gmail-web-app", "app-name", ['open "Gmail"'], "url~mail.google.com", 5, cleanup=["tab:mail.google.com"]),
    Task(
        "gmail-in-new-tab",
        "focus",
        ['open "Google Chrome"', "press cmd+t", 'type "mail.google.com"', "press return"],
        "url~mail.google.com",
        5,
        cleanup=["tab:mail.google.com"],
    ),
    Task(
        "gmail-url-with-newline",
        "typing",
        ['open "Google Chrome"', "press cmd+t", 'type "mail.google.com\\n"'],
        "url~mail.google.com",
        5,
        cleanup=["tab:mail.google.com"],
    ),
    Task(
        "search-in-chrome",
        "focus",
        ['open "Google Chrome"', "press cmd+l", 'type "cantata benchmark query"', "press return"],
        "url~cantata+benchmark",
        4,
        cleanup=["tab:cantata+benchmark"],
    ),
    Task(
        "type-into-textedit",
        "typing",
        ['open "TextEdit"', "press cmd+n", 'type "hello from cantata"'],
        "textedit=hello from cantata",
        cleanup=["textedit"],
    ),
    Task(
        "type-two-lines",
        "typing",
        ['open "TextEdit"', "press cmd+n", 'type "line one\\nline two"'],
        "textedit=line one\nline two",
        cleanup=["textedit"],
    ),
    Task("switch-apps", "switching", ['open "Finder"', 'open "TextEdit"'], "front=TextEdit", cleanup=["textedit"]),
    Task("click-named-button", "targeting", None, "calc=7", cleanup=["quit:Calculator"]),
]


@dataclass
class Attempt:
    task: str
    kind: str
    run: int
    ok: bool
    seconds: float
    observed: str
    cause: str
    brain: list[str]


def check(spec: str) -> tuple[bool, str]:
    key, _, want = spec.partition("=") if "=" in spec else spec.partition("~")
    if spec.startswith("front="):
        got = frontmost()
        return got == want, got
    if key == "url":
        got = chrome_url()
        return want in got, got
    if key == "textedit":
        got = textedit_text()
        return got.strip() == want, got
    if key == "calc":
        got = calc_display()
        return got.strip().replace("‎", "") == want, got
    raise ValueError(spec)


def setup(steps: list[str]) -> None:
    for s in steps:
        kind, _, arg = s.partition(":")
        if kind == "front":
            osa(f'tell application "{arg}" to activate')
            time.sleep(0.8)


def snapshot() -> dict:
    return {"tabs": chrome_tab_ids(), "docs": textedit_docs(), "calc": bool(osa(
        'tell application "System Events" to get (exists process "Calculator") as text') == "true")}  # fmt: skip


def cleanup(steps: list[str], before: dict) -> None:
    for s in steps:
        kind, _, arg = s.partition(":")
        if kind == "tab":
            close_new_chrome_tabs(before["tabs"])
        elif kind == "textedit":
            close_new_textedit(before["docs"])
        elif kind == "quit" and not before["calc"]:
            quit_app(arg)
    time.sleep(0.5)


def calc_plan() -> list[str]:
    """Open Calculator, clear it, and click its 7 key at the frame pixels AX reports."""
    subprocess.run(["open", "-a", "Calculator"], check=True)
    time.sleep(1.5)
    osa('tell application "Calculator" to activate')
    osa('tell application "System Events" to key code 53')  # escape clears
    time.sleep(0.5)
    xy = subprocess.run([str(CLIENT), "locate", "--app", "Calculator", "--id", "Seven"], capture_output=True, text=True)
    if xy.returncode:
        raise RuntimeError(f"locate 7 in Calculator: {xy.stderr.strip()}")
    return [f"click {xy.stdout.strip()}"]


CAUSES = [
    ("gate-asked", re.compile(r"not confirmed|refused by the safety", re.I)),
    ("open-not-found", re.compile(r"open_not_found|could not open", re.I)),
    ("focus-unknown", re.compile(r"focused element is unknown", re.I)),
    ("command-error", re.compile(r"\bnack\b|error|failed", re.I)),
]


def classify(ok: bool, brain_lines: list[str], observed: str) -> str:
    if ok:
        return ""
    text = "\n".join(brain_lines)
    for name, rx in CAUSES:
        if rx.search(text):
            return name
    return "no-effect"  # every line ran, but the app did not end where it should (timing or targeting)


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--runs", type=int, default=3)
    p.add_argument("--only", default="")
    p.add_argument("--port", default="8799")
    p.add_argument("--python", default=str(Path.home() / "git/cantata/.venv/bin/python"))
    a = p.parse_args(argv)
    os.environ["CANTATA_PORT"] = a.port
    import brain_ctl

    OUT.mkdir(parents=True, exist_ok=True)
    tasks = [t for t in TASKS if not a.only or t.name in a.only.split(",")]
    brain_log, client_log = OUT / "brain.log", OUT / "client.log"
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    brain = subprocess.Popen(
        [a.python, "-c", "import sys; from cantata.cli import main; sys.exit(main())", "serve", "--port", a.port,
         "--provider", "fake:scripted", "--decider", "local"],
        stdout=brain_log.open("w"), stderr=subprocess.STDOUT, env=env,
    )  # fmt: skip
    for _ in range(60):  # wait until the brain listens
        if "listening on" in brain_log.read_text():
            break
        time.sleep(0.5)
    client = subprocess.Popen(
        [str(CLIENT), "connect", "--brain", f"ws://127.0.0.1:{a.port}", "--mode", "drive", "--drive-consent",
         "--capture", "screen", "--confirm", "no"],
        stdout=client_log.open("w"), stderr=subprocess.STDOUT,
    )  # fmt: skip
    results: list[Attempt] = []
    try:
        for _ in range(40):  # wait until the client's session is up
            if "session.created" in client_log.read_text():
                break
            time.sleep(0.5)
        else:
            raise SystemExit("the client never connected: " + client_log.read_text()[-400:])
        time.sleep(1.5)
        for run in range(1, a.runs + 1):
            for t in tasks:
                setup(t.setup)
                before = snapshot()
                mark = brain_log.stat().st_size
                t0 = time.monotonic()
                err = ""
                out: dict = {}
                try:
                    lines = t.lines or calc_plan()
                    out = brain_ctl.call("act", lines=lines)
                    err = str(out.get("error") or "")
                    (OUT / f"act-{t.name}-{run}.json").write_text(json.dumps(out, indent=1, default=str)[:20000])
                except Exception as e:  # the harness keeps going; the row says what broke
                    err = f"{type(e).__name__}: {e}"
                time.sleep(t.settle)
                ok, observed = check(t.check)
                with brain_log.open() as f:
                    f.seek(mark)
                    blines = [ln.rstrip() for ln in f if ln.strip()]
                if err:
                    blines.append("act error: " + err)
                blines += [str(v) for v in (out.get("value") or []) if "(ok)" not in str(v)] if not err else []
                r = Attempt(t.name, t.kind, run, ok, round(time.monotonic() - t0, 1), observed[:80],
                            classify(ok, blines, observed), blines[-6:])  # fmt: skip
                results.append(r)
                print(f"{'PASS' if ok else 'FAIL'} {t.name:<24} run {run}  {r.cause:<15} saw: {observed[:60]!r}")
                sys.stdout.flush()
                cleanup(t.cleanup, before)
    finally:
        client.terminate()
        brain.terminate()
    passed = sum(r.ok for r in results)
    print(f"\n{passed}/{len(results)} passed ({100 * passed / max(1, len(results)):.0f}%)")
    by_task: dict[str, list[bool]] = {}
    for r in results:
        by_task.setdefault(r.task, []).append(r.ok)
    for name, oks in by_task.items():
        print(f"  {name:<24} {sum(oks)}/{len(oks)}")
    causes: dict[str, int] = {}
    for r in results:
        if not r.ok:
            causes[r.cause] = causes.get(r.cause, 0) + 1
    print("causes:", json.dumps(causes))
    (OUT / "results.json").write_text(json.dumps([asdict(r) for r in results], indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
