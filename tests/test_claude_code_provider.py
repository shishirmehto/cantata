import asyncio
import json
import os
import sys

import pytest

from cantata.config import Config
from cantata.providers import get_provider
from cantata.providers.auto import AutoProvider, connected
from cantata.providers.base import Message, ProviderError
from cantata.providers.claude_code import ClaudeCodeProvider, argv, find_claude
from cantata.types import Frame

# The stub CLI is a script with a shebang, and no CLI is trusted on Windows yet (chatgpt.ownership_issue).
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="no Claude Code CLI is trusted on Windows yet")

MSGS = [Message("system", "You write Cantata command lines."), Message("user", "Task: open Safari")]
FRAME = Frame(b"jpg", 4, 2, 0.0)


def event(text):
    return {
        "type": "stream_event",
        "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": text}},
    }


OK = [
    {"type": "system", "subtype": "init", "tools": [], "mcp_servers": []},
    {"type": "stream_event", "event": {"type": "message_start", "message": {"usage": {"input_tokens": 9}}}},
    event("click 1 "),
    event("2\n"),
    {"type": "assistant", "message": {"content": [{"type": "text", "text": "click 1 2\n"}]}},
    {"type": "result", "subtype": "success", "is_error": False, "result": "click 1 2\n"},
]


def stub(tmp_path, lines, name="claude"):
    """A fake `claude`: records its argv, stdin and environment, then prints `lines`."""
    record = tmp_path / "record.json"
    script = tmp_path / "bin" / name
    script.parent.mkdir(exist_ok=True)
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        f"json.dump({{'argv': sys.argv[1:], 'stdin': sys.stdin.read(), 'env': dict(os.environ), "
        f"'cwd': os.getcwd()}}, open({str(record)!r}, 'w'))\n"
        f"for l in {json.dumps([json.dumps(x) for x in lines])}: print(l, flush=True)\n"
    )
    script.chmod(0o755)
    return str(script), record


def collect(p, images=(FRAME,)):
    async def go():
        return "".join([d async for d in p.stream(MSGS, images=images)])

    return asyncio.run(go())


@posix_only
def test_streams_text_and_runs_locked_down(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-should-not-pass")
    claude, record = stub(tmp_path, OK)
    p = ClaudeCodeProvider("haiku", claude_bin=claude)
    assert collect(p) == "click 1 2\n"
    seen = json.loads(record.read_text())
    a = seen["argv"]
    assert a[a.index("--tools") + 1] == "" and a[a.index("--setting-sources") + 1] == ""
    assert {"-p", "--strict-mcp-config", "--no-session-persistence", "--include-partial-messages"} <= set(a)
    assert a[a.index("--system-prompt") + 1] == "You write Cantata command lines."
    assert a[a.index("--model") + 1] == "haiku"
    msg = json.loads(seen["stdin"])
    content = msg["message"]["content"]
    assert content[0]["type"] == "image" and content[0]["source"]["data"] == FRAME.b64()
    assert content[-1] == {"type": "text", "text": "Task: open Safari"}
    assert "ANTHROPIC_API_KEY" not in seen["env"]  # the CLI uses the user's own sign-in
    assert os.path.basename(seen["cwd"]).startswith("cantata-claude-")
    assert p.timing.first_token_at is not None and p.timing.input_tokens == 9


@posix_only
def test_signed_out_says_how_to_sign_in(tmp_path):
    claude, _ = stub(
        tmp_path,
        [{"type": "result", "subtype": "success", "is_error": True, "result": "Failed to authenticate: OAuth expired"}],
    )
    with pytest.raises(ProviderError, match="not signed in.*/login"):
        collect(ClaudeCodeProvider(claude_bin=claude))


@posix_only
def test_other_failures_are_short_and_redacted(tmp_path):
    claude, _ = stub(
        tmp_path,
        [
            {
                "type": "result",
                "subtype": "error_during_execution",
                "is_error": True,
                "result": "boom sk-ant-api03-" + "x" * 40,
            }
        ],
    )
    with pytest.raises(ProviderError) as e:
        collect(ClaudeCodeProvider(claude_bin=claude))
    assert "boom" in str(e.value) and "xxxxxxxxxx" not in str(e.value)


@posix_only
def test_a_cli_that_stops_early_fails_the_turn(tmp_path):
    claude, _ = stub(tmp_path, OK[:3])
    with pytest.raises(ProviderError, match="stopped before"):
        collect(ClaudeCodeProvider(claude_bin=claude))


def test_no_cli_found_is_a_clear_error():
    with pytest.raises(ProviderError, match="could not find a trusted Claude Code CLI"):
        collect(ClaudeCodeProvider())


@posix_only
def test_find_claude_takes_only_a_trusted_absolute_path(tmp_path, monkeypatch):
    claude, _ = stub(tmp_path, OK)
    assert find_claude(env={"CANTATA_CLAUDE_BIN": claude}, home=tmp_path) == claude
    assert find_claude(env={"CANTATA_CLAUDE_BIN": "bin/claude"}, home=tmp_path) is None


def test_spec_needs_no_model():
    p = get_provider("claude-code:", Config())
    assert p.name == "claude-code:default"
    assert "--model" not in argv("/x/claude", "sys", "")


def test_auto_prefers_claude_code_and_falls_back_to_the_api_key():
    cc = ClaudeCodeProvider()  # no CLI: fails before writing

    class Key:
        name, coordinate_space = "anthropic:claude-haiku-5-5", "pixels"

        async def stream(self, messages, **kw):
            yield "press cmd+t\n"

    key = Key()
    p = AutoProvider({"claude-code:": lambda: cc, key.name: lambda: key}, clock=lambda: 0.0, cool_until={})
    assert p.route("draft a reply") == "claude-code:"
    assert collect(p) == "press cmd+t\n"
    assert p.route("draft a reply") == "anthropic:claude-haiku-5-5"  # Claude Code cools down


def test_auto_counts_claude_code_connected_only_with_a_cli(monkeypatch):
    monkeypatch.setattr("cantata.providers.claude_code.find_claude", lambda config=None: None)
    assert not connected("claude-code:", Config())
    monkeypatch.setattr("cantata.providers.claude_code.find_claude", lambda config=None: "/x/claude")
    assert connected("claude-code:", Config())
