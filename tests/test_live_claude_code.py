"""Live on the user's Claude plan: `claude-code-live:` over the transcript core and a fake `claude`."""

import asyncio
import json
import sys
from io import BytesIO

import pytest
from PIL import Image

from cantata.config import Config
from cantata.live import make_backend
from cantata.live.agent import TOOLS
from cantata.live.transcript import TranscriptLiveBackend
from cantata.providers.base import ProviderError
from cantata.providers.claude_code import ClaudeCodeProvider
from cantata.types import Frame

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="no Claude Code CLI is trusted on Windows yet")

# A fake `claude` for both ways the planner drives the CLI: one process per call (stdin closes after
# the task) and a warm process (`/clear` before or after each task). It records every start and task
# and answers task N with reply N.
FAKE = r"""
import json, sys

CFG = json.loads(CONFIG)


def out(ev):
    print(json.dumps(ev), flush=True)


def record(**kw):
    with open(CFG["record"], "a") as f:
        f.write(json.dumps(kw) + "\n")


INIT = {"type": "system", "subtype": "init", "tools": [], "mcp_servers": []}
record(kind="start", argv=sys.argv[1:])
while line := sys.stdin.readline():
    content = json.loads(line)["message"]["content"]
    text = content if isinstance(content, str) else [c["text"] for c in content if c.get("type") == "text"][-1]
    if text == "/clear":
        out({"type": "conversation_reset", "new_conversation_id": "c", "trigger": "clear"})
        out(INIT)
        out({"type": "result", "subtype": "success", "is_error": False, "result": "", "num_turns": 0})
        continue
    with open(CFG["record"]) as f:
        n = sum(1 for r in f if json.loads(r)["kind"] == "task")
    images = 0 if isinstance(content, str) else sum(1 for c in content if c.get("type") == "image")
    record(kind="task", text=text, images=images)
    reply = CFG["replies"][min(n, len(CFG["replies"]) - 1)]
    out(INIT)
    start = {"model": "claude-fake-1", "usage": {"input_tokens": 7}}
    out({"type": "stream_event", "event": {"type": "message_start", "message": start}})
    delta = {"type": "text_delta", "text": reply}
    out({"type": "stream_event", "event": {"type": "content_block_delta", "delta": delta}})
    out({"type": "result", "subtype": "success", "is_error": False, "result": reply, "num_turns": 1})
"""


class Fake:
    def __init__(self, tmp_path, *replies):
        self.record = tmp_path / "record.jsonl"
        self.path = tmp_path / "bin" / "claude"
        self.path.parent.mkdir()
        config = json.dumps({"record": str(self.record), "replies": list(replies)})
        self.path.write_text(f"#!{sys.executable}\nCONFIG = {json.dumps(config)}\n{FAKE}")
        self.path.chmod(0o755)

    def records(self, kind):
        rows = [json.loads(line) for line in self.record.read_text().splitlines()] if self.record.exists() else []
        return [r for r in rows if r["kind"] == kind]


@pytest.fixture(autouse=True)
def private_claude_home(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-home"))  # never the user's own


def screen() -> Frame:
    out = BytesIO()
    Image.new("RGB", (1280, 800), "white").save(out, "JPEG")
    return Frame(out.getvalue(), 1280, 800, 1.0, seq=1)


async def one_request(turns, text: str) -> list[tuple]:
    """Run one request as LiveAgent does: answer each tool call with ok and the same screen."""
    seen = []
    async with asyncio.timeout(20):
        async for ev in turns.turn(text, screen()):
            if ev.kind == "tool_call":
                seen.append((ev.name, ev.args))
                await turns.tool_result(ev.call_id, ev.name, {"ok": True}, screen(), "")
    return seen


@posix_only
@pytest.mark.parametrize("vendor", ["claude-code-live", "claude-live"])
def test_both_names_build_a_transcript_backend_on_the_claude_code_planner(tmp_path, vendor):
    fake = Fake(tmp_path, "done")
    backend = make_backend(f"{vendor}:claude-haiku-5-5", Config(claude_bin=str(fake.path)), silence_ms=900)
    assert isinstance(backend, TranscriptLiveBackend)
    assert backend.name == "claude-code-live:claude-haiku-5-5"
    provider = backend.turns.provider
    assert isinstance(provider, ClaudeCodeProvider)
    assert (provider.model, provider.claude_bin) == ("claude-haiku-5-5", str(fake.path))


def test_without_a_trusted_claude_live_does_not_start_and_says_how_to_install_it(monkeypatch):
    monkeypatch.setattr("cantata.live.claude_code.find_claude", lambda config: None)
    with pytest.raises(ProviderError, match="could not find a trusted Claude Code CLI"):
        make_backend("claude-code-live:claude-haiku-5-5", Config())


@posix_only
def test_a_spoken_request_runs_step_by_step_on_claude_code_with_one_screenshot_per_step(tmp_path):
    fake = Fake(tmp_path, "act: click 385 28\n", "say: Opened Docs.\ndone\n")
    backend = make_backend("claude-code-live:claude-haiku-5-5", Config(claude_bin=str(fake.path)))
    turns = backend.turns

    async def go():
        await turns.open("You are Cantata Live.", TOOLS)
        try:
            return await one_request(turns, "open the docs tab")
        finally:
            await turns.close()

    assert asyncio.run(go()) == [("act", {"lines": ["click 385 28"]}), ("say", {"text": "Opened Docs."})]
    tasks = fake.records("task")
    assert [t["text"].splitlines()[0] for t in tasks] == [
        "Cantata Live, request 1, step 1.",
        "Cantata Live, request 1, step 2.",
    ]
    assert [t["images"] for t in tasks] == [1, 1]
    # One system text for the whole session, with the text-line tools and every tool of the CLI off.
    prompts = {s["argv"][s["argv"].index("--system-prompt") + 1] for s in fake.records("start")}
    assert len(prompts) == 1 and "You cannot call functions here" in prompts.pop()
    for start in fake.records("start"):
        argv = start["argv"]
        assert argv[argv.index("--tools") + 1] == "" and "--strict-mcp-config" in argv
