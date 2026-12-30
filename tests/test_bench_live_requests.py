"""scripts/bench_live_requests.py: each of its requests can be done, and the bench scores it."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

from live_bench_apps import APPS, ORACLE  # noqa: E402

from cantata.commands import parse_line  # noqa: E402


@pytest.mark.parametrize("app", APPS, ids=lambda a: a.name)
def test_each_request_can_be_done_and_a_click_elsewhere_does_not_do_it(app):
    asked, idle = app(), app()
    idle.click(640, 700)
    assert not idle.done()
    effects = []
    for line in ORACLE[app.name]:
        a = parse_line(line, width=1280, height=800).args
        verb = line.split()[0]
        if verb in ("click", "double"):
            effects.append(asked.click(a["x"], a["y"], 2 if verb == "double" else 1))
        elif verb == "type":
            effects.append(asked.type(a["text"]))
        elif verb == "press":
            effects.append(asked.press(tuple(a["keys"])))
        else:
            assert any(answer in a["text"] for answer in app.answers)
    assert asked.done() or app.answers
    assert set(effects) <= {"right"}


def bench(tmp_path, cases: str) -> list[dict]:
    claude = tmp_path / "bin" / "claude"  # never called: --oracle writes the replies
    claude.parent.mkdir()
    claude.write_text(f"#!{sys.executable}\nimport sys\nsys.stdin.read()\n")
    claude.chmod(0o755)
    env = {"CANTATA_CLAUDE_BIN": str(claude), "CLAUDE_CONFIG_DIR": str(tmp_path / "home"), "PATH": "/usr/bin:/bin"}
    argv = [sys.executable, str(SCRIPTS / "bench_live_requests.py"), "--oracle", "--cases", cases]
    r = subprocess.run([*argv, "--out", str(tmp_path / "out")], capture_output=True, text=True, timeout=90, env=env)
    assert r.returncode == 0, r.stderr
    return [json.loads(line) for line in (tmp_path / "out" / "rows.jsonl").read_text().splitlines()]


needs_claude = pytest.mark.skipif(sys.platform == "win32", reason="claude-code-live: needs a trusted Claude Code CLI")


@needs_claude
def test_the_bench_runs_a_request_through_live_and_scores_it(tmp_path):
    rows = bench(tmp_path, "search,question")
    assert [(row["case"], row["done"], row["calls"], row["asked"], row["wrong"]) for row in rows] == [
        ("search", True, 1, 0, []),
        ("question", True, 1, 0, []),
    ]
    assert all(0.7 < row["first_s"] < 5 for row in rows)  # never before the 700 ms of quiet that end a request


@needs_claude
def test_the_bench_runs_conversations_and_counts_what_got_done(tmp_path):
    rows = bench(tmp_path, "four,dropped,stopped")
    assert [(row["case"], row["done"], row["goals"], row["wrong"]) for row in rows] == [
        ("four", True, [4, 4], []),
        ("dropped", True, [3, 3], []),
        ("stopped", True, [1, 3], []),  # nothing after Stop
    ]
