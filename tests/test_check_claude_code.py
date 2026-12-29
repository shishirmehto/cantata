"""scripts/check_claude_code.py (verify-cantata's `claude` suite) against a fake `claude`: when it passes,
fails, and says this Mac cannot run it."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="no Claude Code CLI is trusted on Windows yet")

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "check_claude_code.py"
PLAN = {"loggedIn": True, "authMethod": "claude.ai", "email": "someone@example.com"}

# Reports the sign-in in CFG["auth"], and answers each task by what it asks, counting tasks in CFG["record"].
FAKE = r"""
import json, sys

CFG = json.loads(CONFIG)


def out(ev):
    print(json.dumps(ev), flush=True)


if sys.argv[1:3] == ["auth", "status"]:
    print(json.dumps(CFG["auth"]))
    sys.exit()
while line := sys.stdin.readline():
    text = json.loads(line)["message"]["content"][-1]["text"]
    init = {"type": "system", "subtype": "init", "tools": [], "mcp_servers": [], "apiKeySource": CFG["key_source"]}
    if text == "/clear":
        out({"type": "conversation_reset"})
        out(init)
        out({"type": "result", "subtype": "success", "is_error": False, "result": ""})
        continue
    with open(CFG["record"], "a") as f:
        f.write("task\n")
    out(init)
    if CFG["limit"]:
        out({"type": "rate_limit_event", "rate_limit_info": {"status": "rejected"}})
        out({"type": "result", "subtype": "success", "is_error": True, "result": "limit"})
        continue
    kinds = {"click the Docs tab": "planner", "Cantata Live": "live", "PELICAN": "plant", "What word": "ask"}
    reply = CFG["replies"][next(kind for words, kind in kinds.items() if words in text)]
    start = {"model": CFG["model"], "usage": {"input_tokens": 7}}
    out({"type": "stream_event", "event": {"type": "message_start", "message": start}})
    delta = {"type": "text_delta", "text": reply}
    out({"type": "stream_event", "event": {"type": "content_block_delta", "delta": delta}})
    out({"type": "result", "subtype": "success", "is_error": False, "result": reply})
"""
REPLIES = {"planner": 'click 385 28\ndone "ok"\n', "live": 'act: click @"Docs tab"\n', "plant": "ok", "ask": "NONE"}


def run(tmp_path, replies=None, **config) -> tuple[int, str, int]:
    """(exit code, last line, tasks the CLI got) of one run against a fake CLI with this behaviour."""
    record = tmp_path / "tasks"
    record.touch()
    config = {"auth": PLAN, "key_source": "none", "limit": False, "model": "claude-haiku-9", **config}
    config |= {"record": str(record), "replies": {**REPLIES, **(replies or {})}}
    claude = tmp_path / "bin" / "claude"
    claude.parent.mkdir()
    claude.write_text(f"#!{sys.executable}\nCONFIG = {json.dumps(json.dumps(config))}\n{FAKE}")
    claude.chmod(0o755)
    return check(tmp_path, str(claude)) + (len(record.read_text().splitlines()),)


def check(tmp_path, claude_bin: str) -> tuple[int, str]:
    env = {**os.environ, "CANTATA_CLAUDE_BIN": claude_bin, "CLAUDE_CONFIG_DIR": str(tmp_path / "claude-home")}
    r = subprocess.run([sys.executable, str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60)
    assert "someone@example.com" not in r.stdout + r.stderr
    return r.returncode, r.stdout.splitlines()[-1] if r.stdout else r.stderr


def test_passes_when_every_path_works(tmp_path):
    code, note, tasks = run(tmp_path)
    assert (code, tasks) == (0, 5), note
    assert note.endswith("5 claude-haiku-9 calls, no API key")


@pytest.mark.parametrize(
    "config, said, tasks",
    [
        ({"replies": {"planner": "click 180 28\n"}}, "planner: wanted a click in the Docs tab, got click 180", 1),
        ({"replies": {"planner": "I cannot do that.\n"}}, "planner: wanted a click in the Docs tab, got no click", 1),
        ({"replies": {"live": "say: hello\n"}}, "live: wanted an action on the Docs tab", 2),
        ({"replies": {"ask": "PELICAN"}}, "reset: a call saw the one before it", 5),
        ({"model": "claude-opus-9"}, "asked for haiku, the CLI reported claude-opus-9", 1),
        ({"key_source": "ANTHROPIC_API_KEY"}, "API key source ANTHROPIC_API_KEY", 0),
    ],
)
def test_fails_when_a_path_is_broken(tmp_path, config, said, tasks):
    code, note, got = run(tmp_path, **config)
    assert (code, got) == (1, tasks), note
    assert said in note


@pytest.mark.parametrize(
    "config, said, tasks",
    [
        ({"auth": {"loggedIn": False, "authMethod": "none"}}, "not signed in", 0),
        ({"auth": {"loggedIn": True, "authMethod": "api_key"}}, "signed in with api_key, not a Claude plan", 0),
        ({"auth": "garbage"}, "did not report a sign-in", 0),
        ({"limit": True}, "reached its usage limit", 1),
    ],
)
def test_unreachable_when_this_mac_has_no_usable_plan(tmp_path, config, said, tasks):
    code, note, got = run(tmp_path, **config)
    assert (code, got) == (4, tasks), note
    assert said in note


def test_unreachable_without_a_cli(tmp_path):
    code, note = check(tmp_path, str(tmp_path / "missing"))
    assert (code, note.split(" (")[0]) == (4, "no trusted Claude Code CLI")
