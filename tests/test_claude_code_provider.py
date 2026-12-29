import asyncio
import json
import os
import sys
import time
from pathlib import Path

import pytest

from cantata.config import Config
from cantata.providers import claude_code, get_provider
from cantata.providers.auto import AutoProvider, connected
from cantata.providers.base import Message, PlanLimit, ProviderError
from cantata.providers.claude_code import ClaudeCodeProvider, argv, find_claude
from cantata.types import Frame

# The fake CLI is a script with a shebang, and no CLI is trusted on Windows yet (chatgpt.ownership_issue).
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

# The fake `claude`. It records its start and every stdin message to a JSONL file, answers "/clear" the way
# Claude Code 2.1 does, and answers each other user message with the next scripted turn. Turns are numbered
# across every process the test starts, by counting the user messages already recorded. A turn is
# {"events": [...]} (default: one reply whose input_tokens is the number of user messages in this
# conversation), "sleep" (seconds before answering), "pace" (seconds between events) and "exit" (seconds after
# answering, then it exits). Like Claude Code, it keeps each image it receives under its projects folder.
FAKE = r"""
import json, os, sys, time

CFG = json.loads(CONFIG)


def record(**kw):
    with open(CFG["record"], "a") as f:
        f.write(json.dumps(kw) + "\n")


def out(ev):
    print(json.dumps(ev), flush=True)


def init():
    return {"type": "system", "subtype": "init", "tools": CFG["tools"], "mcp_servers": []}


def reply(conversation):
    start = {"model": "claude-fake-1", "usage": {"input_tokens": conversation}}
    text = "click 1 2\n"
    return [
        init(),
        {"type": "stream_event", "event": {"type": "message_start", "message": start}},
        {"type": "stream_event", "event": {"type": "content_block_delta",
                                           "delta": {"type": "text_delta", "text": "click 1 "}}},
        {"type": "stream_event", "event": {"type": "content_block_delta",
                                           "delta": {"type": "text_delta", "text": "2\n"}}},
        {"type": "stream_event", "event": {"type": "message_delta", "usage": {"output_tokens": 4}}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}},
        {"type": "result", "subtype": "success", "is_error": False, "result": text, "num_turns": 1,
         "duration_api_ms": 420},
    ]


record(kind="start", pid=os.getpid(), argv=sys.argv[1:], env=dict(os.environ), cwd=os.getcwd())
conversation = 0
while line := sys.stdin.readline():
    msg = json.loads(line)
    content = msg["message"]["content"]
    text = content if isinstance(content, str) else content[-1]["text"]
    if text == "/clear":
        with open(CFG["record"]) as f:
            n_clear = sum(1 for r in f if json.loads(r)["kind"] == "clear")
        record(kind="clear", pid=os.getpid())
        conversation = 0
        if n_clear in CFG["hang_clears"]:
            time.sleep(60)  # this reset never finishes
        if CFG["reset"]:
            out({"type": "conversation_reset", "new_conversation_id": "c", "trigger": "clear"})
        out(init())
        out({"type": "result", "subtype": "success", "is_error": False, "result": "", "num_turns": 0})
        if CFG["stall"]:
            time.sleep(60)  # reported the reset, then stops reading stdin
        continue
    with open(CFG["record"]) as f:
        n = sum(1 for r in f if json.loads(r)["kind"] == "user")
    record(kind="user", pid=os.getpid(), message=msg)
    if not isinstance(content, str) and any(c.get("type") == "image" for c in content):
        slug = "".join(c if c.isascii() and c.isalnum() else "-" for c in os.path.realpath(os.getcwd()))
        saved = os.path.join(os.environ["CLAUDE_CONFIG_DIR"], "projects", slug, "s1", "tool-results")
        os.makedirs(saved, exist_ok=True)
        with open(os.path.join(saved, "image-1.jpg"), "wb") as f:
            f.write(b"jpg")
    conversation += 1
    turn = CFG["turns"][n] if n < len(CFG["turns"]) else {}
    time.sleep(turn.get("sleep", 0))
    for ev in turn.get("events") or reply(conversation):
        out(ev)
        time.sleep(turn.get("pace", 0))
    if "exit" in turn:
        time.sleep(turn["exit"])
        sys.exit(0)
"""


class Fake:
    """A fake `claude` on disk and what it recorded."""

    def __init__(self, tmp_path, turns=(), reset=True, tools=(), stall=False, hang_clears=()):
        self.record = tmp_path / "record.jsonl"
        self.path = tmp_path / "bin" / "claude"
        self.path.parent.mkdir(exist_ok=True)
        config = {
            "record": str(self.record),
            "turns": list(turns),
            "reset": reset,
            "tools": list(tools),
            "stall": stall,
            "hang_clears": list(hang_clears),  # which /clear messages, counted from 0 across processes, never finish
        }
        self.path.write_text(f"#!{sys.executable}\nCONFIG = {json.dumps(json.dumps(config))}\n{FAKE}")
        self.path.chmod(0o755)
        self.bin = str(self.path)

    def records(self, kind=None):
        if not self.record.exists():
            return []
        rows = [json.loads(line) for line in self.record.read_text().splitlines()]
        return [r for r in rows if kind is None or r["kind"] == kind]

    def pids(self):
        return [r["pid"] for r in self.records("start")]


@pytest.fixture(autouse=True)
def no_child_outlives_a_test(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-home"))  # never the user's own
    yield
    claude_code.kill_all()


def owned_by_someone_else(monkeypatch, *names):
    """os.lstat reports another owner for paths with these names."""
    real_lstat = os.lstat

    def lstat(path, *args, **kwargs):
        st = real_lstat(path, *args, **kwargs)
        if os.path.basename(path) in names:
            times = (int(st.st_atime), int(st.st_mtime), int(st.st_ctime))
            return os.stat_result(
                (st.st_mode, st.st_ino, st.st_dev, st.st_nlink, st.st_uid + 1, st.st_gid, st.st_size, *times)
            )
        return st

    monkeypatch.setattr(claude_code.os, "lstat", lstat)


async def settled():
    """Wait for the reset each idle child got when its call ended."""
    for child in list(claude_code._IDLE):
        if child.resetting is not None:
            await asyncio.wait({child.resetting})


def saved_images(tmp_path):
    return sorted(p.name for p in (tmp_path / "claude-home").glob("projects/*/*/tool-results/*"))


async def text(p, msgs=MSGS, images=(FRAME,)):
    return "".join([d async for d in p.stream(msgs, images=images)])


def collect(p, images=(FRAME,), msgs=MSGS):
    return asyncio.run(text(p, msgs, images))


def gone(pid, wait=3.0):
    """True once no process has this pid: it was stopped and reaped."""
    end = time.monotonic() + wait
    while time.monotonic() < end:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def utc(monkeypatch):
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@posix_only
def test_streams_text_and_runs_locked_down(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-should-not-pass")
    fake = Fake(tmp_path, turns=[{"events": OK}])
    p = ClaudeCodeProvider("haiku", claude_bin=fake.bin)
    assert collect(p) == "click 1 2\n"
    [start] = fake.records("start")
    a = start["argv"]
    assert a[a.index("--tools") + 1] == "" and a[a.index("--setting-sources") + 1] == ""
    assert {"-p", "--strict-mcp-config", "--no-session-persistence", "--include-partial-messages"} <= set(a)
    assert a[a.index("--system-prompt") + 1] == "You write Cantata command lines."
    assert a[a.index("--model") + 1] == "haiku"
    [sent] = fake.records("user")
    content = sent["message"]["message"]["content"]
    assert content[0]["type"] == "image" and content[0]["source"]["data"] == FRAME.b64()
    assert content[-1] == {"type": "text", "text": "Task: open Safari"}
    assert "ANTHROPIC_API_KEY" not in start["env"]  # the CLI uses the user's own sign-in
    assert os.path.basename(start["cwd"]).startswith("cantata-claude-")
    assert p.timing.first_token_at is not None and p.timing.input_tokens == 9


@posix_only
def test_signed_out_says_how_to_sign_in(tmp_path):
    fake = Fake(
        tmp_path,
        turns=[
            {
                "events": [
                    {
                        "type": "result",
                        "subtype": "success",
                        "is_error": True,
                        "result": "Failed to authenticate: OAuth expired",
                    }
                ]
            }
        ],
    )
    with pytest.raises(ProviderError, match="not signed in.*/login"):
        collect(ClaudeCodeProvider(claude_bin=fake.bin))


@posix_only
def test_other_failures_are_short_and_redacted(tmp_path):
    failed = {
        "type": "result",
        "subtype": "error_during_execution",
        "is_error": True,
        "result": "boom sk-ant-api03-" + "x" * 40,
    }
    fake = Fake(tmp_path, turns=[{"events": [failed]}])
    with pytest.raises(ProviderError) as e:
        collect(ClaudeCodeProvider(claude_bin=fake.bin))
    assert "boom" in str(e.value) and "xxxxxxxxxx" not in str(e.value)


@posix_only
def test_a_cli_that_stops_early_fails_the_turn(tmp_path):
    fake = Fake(tmp_path, turns=[{"events": OK[:3], "exit": 0}])
    with pytest.raises(ProviderError, match="stopped before"):
        collect(ClaudeCodeProvider(claude_bin=fake.bin))


def test_no_cli_found_is_a_clear_error():
    with pytest.raises(ProviderError, match="could not find a trusted Claude Code CLI"):
        collect(ClaudeCodeProvider())


@posix_only
def test_find_claude_takes_only_a_trusted_absolute_path(tmp_path, monkeypatch):
    fake = Fake(tmp_path)
    assert find_claude(env={"CANTATA_CLAUDE_BIN": fake.bin}, home=tmp_path) == fake.bin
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


def test_the_grounding_model_counts_as_connected_only_with_its_key(monkeypatch):
    for name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    assert not connected(Config().grounder, Config())
    monkeypatch.setenv("GEMINI_API_KEY", "not-a-real-key")
    assert connected(Config().grounder, Config())


@posix_only
def test_a_warmed_up_process_serves_the_first_call_and_warming_again_starts_no_other(tmp_path):
    fake = Fake(tmp_path)
    p = ClaudeCodeProvider(claude_bin=fake.bin)

    async def go():
        await asyncio.gather(*(p.warm(MSGS[0].content) for _ in range(3)))
        await p.warm(MSGS[0].content)
        await settled()
        warmed = fake.pids(), len(fake.records("user"))
        got = await text(p)
        await settled()
        return warmed, got

    (warmed, asked), got = asyncio.run(go())
    assert len(warmed) == 1 and asked == 0  # no model call to warm up
    assert got == "click 1 2\n" and fake.pids() == warmed


@posix_only
def test_calls_share_one_process_and_each_starts_an_empty_conversation(tmp_path):
    fake = Fake(tmp_path)
    p = ClaudeCodeProvider(claude_bin=fake.bin)

    async def go():
        got = [(await text(p), p.timing.input_tokens) for _ in range(2)]
        await settled()
        return got

    assert asyncio.run(go()) == [("click 1 2\n", 1), ("click 1 2\n", 1)]  # 1: only this call's message
    assert len(fake.pids()) == 1
    # The reset goes out as soon as a call ends, so it overlaps whatever the caller does next.
    assert [r["kind"] for r in fake.records()] == ["start", "clear", "user", "clear", "user", "clear"]


@posix_only
def test_a_different_system_prompt_gets_its_own_process(tmp_path):
    fake = Fake(tmp_path)
    p = ClaudeCodeProvider(claude_bin=fake.bin)
    other = [Message("system", "You answer questions."), MSGS[1]]

    async def go():
        for msgs in (MSGS, other, MSGS):
            await text(p, msgs)

    asyncio.run(go())
    starts = fake.records("start")
    assert [s["argv"][s["argv"].index("--system-prompt") + 1] for s in starts] == [
        "You write Cantata command lines.",
        "You answer questions.",
    ]
    assert [u["pid"] for u in fake.records("user")] == [starts[0]["pid"], starts[1]["pid"], starts[0]["pid"]]


@posix_only
def test_overlapping_calls_get_their_own_processes(tmp_path):
    fake = Fake(tmp_path, turns=[{"sleep": 0.3}, {"sleep": 0.3}])
    planner, decider = ClaudeCodeProvider(claude_bin=fake.bin), ClaudeCodeProvider(claude_bin=fake.bin)

    async def go():
        return await asyncio.gather(text(planner), text(decider))

    assert asyncio.run(go()) == ["click 1 2\n", "click 1 2\n"]
    assert sorted(u["pid"] for u in fake.records("user")) == sorted(fake.pids()) and len(fake.pids()) == 2


@posix_only
def test_a_stream_closed_mid_turn_kills_its_process(tmp_path):
    fake = Fake(tmp_path)
    p = ClaudeCodeProvider(claude_bin=fake.bin)

    async def go():
        s = p.stream(MSGS, images=(FRAME,))
        first = await s.__anext__()
        await s.aclose()
        killed = await asyncio.to_thread(gone, fake.pids()[0])
        return first, killed, await text(p)

    assert asyncio.run(go()) == ("click 1 ", True, "click 1 2\n")
    assert len(fake.pids()) == 2


@posix_only
@pytest.mark.parametrize("pause", [0.0, 0.8], ids=["dies-during-reset", "already-exited"])
def test_a_child_that_exited_while_idle_is_replaced(tmp_path, pause):
    fake = Fake(tmp_path, turns=[{"exit": 0.3}])  # answers, then exits 0.3 s later while idle
    p = ClaudeCodeProvider(claude_bin=fake.bin)

    async def go():
        first = await text(p)
        await asyncio.sleep(pause)
        return [first, await text(p)]

    assert asyncio.run(go()) == ["click 1 2\n", "click 1 2\n"]
    assert [u["pid"] for u in fake.records("user")] == fake.pids()  # the second call ran on a new process


@posix_only
def test_a_cli_that_does_not_report_the_reset_is_never_used(tmp_path):
    fake = Fake(tmp_path, reset=False)
    p = ClaudeCodeProvider(claude_bin=fake.bin)

    async def go():
        for _ in range(2):
            with pytest.raises(ProviderError):
                await text(p)

    asyncio.run(go())
    assert len(fake.pids()) == 2 and all(gone(pid) for pid in fake.pids())
    assert fake.records("user") == []  # the task never reached a CLI that kept its conversation


@posix_only
def test_a_cli_that_starts_with_tools_is_refused(tmp_path):
    fake = Fake(tmp_path, tools=["Bash"])
    with pytest.raises(ProviderError, match="tools"):
        collect(ClaudeCodeProvider(claude_bin=fake.bin))
    assert gone(fake.pids()[0]) and fake.records("user") == []


@posix_only
def test_a_plan_at_its_limit_raises_plan_limit_with_the_reset_time(tmp_path, utc):
    info = {"status": "rejected", "resetsAt": 1_800_000_000, "rateLimitType": "five_hour"}  # 08:00 UTC
    refused = [
        OK[0],
        {"type": "rate_limit_event", "rate_limit_info": info},
        {"type": "result", "subtype": "success", "is_error": True, "result": "usage limit"},
    ]
    fake = Fake(tmp_path, turns=[{"events": refused}])
    with pytest.raises(PlanLimit, match="08:00"):
        collect(ClaudeCodeProvider(claude_bin=fake.bin))


@posix_only
def test_reports_the_served_model_and_the_api_time(tmp_path):
    no_model = {"type": "stream_event", "event": {"type": "message_start", "message": {"usage": {"input_tokens": 3}}}}
    done = {"type": "result", "subtype": "success", "is_error": False, "result": "done\n", "duration_api_ms": 250}
    done["modelUsage"] = {"claude-fake-2": {"inputTokens": 3}}
    fake = Fake(tmp_path, turns=[{}, {"events": [OK[0], no_model, event("done\n"), done]}])
    p = ClaudeCodeProvider(claude_bin=fake.bin)

    async def go():
        return [(await text(p), p.served_model, p.timing.api_ms) for _ in range(2)]

    assert asyncio.run(go()) == [("click 1 2\n", "claude-fake-1", 420.0), ("done\n", "claude-fake-2", 250.0)]


@posix_only
def test_planner_text_never_runs_a_slash_command(tmp_path):
    fake = Fake(tmp_path)
    msgs = [MSGS[0], Message("user", "/clear")]
    assert collect(ClaudeCodeProvider(claude_bin=fake.bin), msgs=msgs) == "click 1 2\n"
    [sent] = fake.records("user")
    assert sent["message"]["message"]["content"][-1]["text"] == "Request:\n/clear"


@posix_only
def test_each_event_loop_gets_a_working_child(tmp_path):
    fake = Fake(tmp_path)
    p = ClaudeCodeProvider(claude_bin=fake.bin)
    assert [collect(p), collect(p)] == ["click 1 2\n", "click 1 2\n"]
    assert len(fake.pids()) == 2


@posix_only
def test_an_idle_child_exits_after_the_idle_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr(claude_code, "IDLE_S", 0.2)
    fake = Fake(tmp_path)
    p = ClaudeCodeProvider(claude_bin=fake.bin)

    async def go():
        await text(p)
        return await asyncio.to_thread(gone, fake.pids()[0])

    assert asyncio.run(go())


@posix_only
def test_at_most_two_children_wait_idle(tmp_path):
    fake = Fake(tmp_path)
    p = ClaudeCodeProvider(claude_bin=fake.bin)

    async def go():
        for n in range(3):
            await text(p, [Message("system", f"prompt {n}"), MSGS[1]])
        return [await asyncio.to_thread(gone, pid, 0.3) for pid in fake.pids()]

    assert asyncio.run(go()) == [True, False, False]  # the least recently used one was stopped


@posix_only
def test_a_turn_past_its_deadline_fails_and_the_next_call_works(tmp_path):
    fake = Fake(tmp_path, turns=[{}, {"sleep": 3.0}])
    p = ClaudeCodeProvider(claude_bin=fake.bin)

    async def go():
        await text(p)  # warm: the deadline below never has to cover a process start on a busy machine
        p.turn_timeout_s = 1.0
        with pytest.raises(ProviderError, match="did not finish within"):
            await text(p)
        p.turn_timeout_s = 30.0
        return await text(p)

    assert asyncio.run(go()) == "click 1 2\n"
    assert gone(fake.pids()[0]) and len(fake.pids()) == 2  # the late child was killed, not reused


@posix_only
def test_a_slow_consumer_gets_a_provider_error_never_a_cancellation(tmp_path):
    fake = Fake(tmp_path)
    p = ClaudeCodeProvider(claude_bin=fake.bin)

    async def go():
        await text(p)  # warm, so the deadline below covers only the turn
        p.turn_timeout_s = 1.0
        got = []
        try:
            async for delta in p.stream(MSGS, images=(FRAME,)):
                got.append(delta)
                await asyncio.sleep(0.8)  # handling each line; together longer than the deadline
        except ProviderError as exc:
            got.append(str(exc))
        return got, asyncio.current_task().cancelling()

    got, cancelling = asyncio.run(go())
    assert got[0] == "click 1 " and "did not finish within" in got[-1] and cancelling == 0


@posix_only
def test_a_child_that_exits_after_its_result_is_never_pooled(tmp_path):
    fake = Fake(tmp_path, turns=[{"exit": 0}])  # answers the first task, then exits at once
    p = ClaudeCodeProvider(claude_bin=fake.bin)

    async def slow(n):
        got = []
        async for delta in p.stream([Message("system", f"prompt {n}"), MSGS[1]], images=(FRAME,)):
            got.append(delta)
            await asyncio.sleep(0.3)  # the exit lands while the caller still reads
        return "".join(got)

    async def go():
        replies = [await asyncio.wait_for(slow(n), 10) for n in range(3)]
        return replies, [c.dead for c in claude_code._IDLE]

    assert asyncio.run(go()) == (["click 1 2\n"] * 3, [False, False])


@posix_only
def test_a_cli_that_stops_reading_fails_the_call_on_time(tmp_path):
    fake = Fake(tmp_path, stall=True)
    p = ClaudeCodeProvider(claude_bin=fake.bin, turn_timeout_s=2.0)
    big = Frame(b"x" * 2_000_000, 4, 2, 0.0)  # more than a pipe buffer holds
    t0 = time.monotonic()
    with pytest.raises(ProviderError, match="did not finish within"):
        collect(p, images=(big,))
    assert time.monotonic() - t0 < 8  # the fake sleeps 60 s: only the deadline ends the call
    assert fake.pids() and gone(fake.pids()[0])


@posix_only
def test_folders_of_a_killed_brain_are_removed_once(tmp_path, monkeypatch):
    monkeypatch.setattr(claude_code.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(claude_code, "_swept", False)
    dead = 99_999_999  # no such pid
    stale, kept = tmp_path / f"cantata-claude-{dead}-a", tmp_path / f"cantata-claude-{dead}-b"
    alive = tmp_path / f"cantata-claude-{os.getppid()}-c"
    for d in (stale, kept, alive):
        d.mkdir()
        claude_code._cli_project_dir(os.path.realpath(d)).mkdir(parents=True)  # what Claude Code kept for it
    (kept / "note").write_text("not ours to delete")
    fake = Fake(tmp_path)
    assert collect(ClaudeCodeProvider(claude_bin=fake.bin)) == "click 1 2\n"
    assert not stale.exists() and kept.exists() and alive.exists()
    projects = tmp_path / "claude-home" / "projects"
    assert sorted(d.name.rsplit("-", 2)[1] for d in projects.iterdir()) == [str(os.getppid())]
    [start] = fake.records("start")
    assert os.path.basename(start["cwd"]).startswith(f"cantata-claude-{os.getpid()}-")


@posix_only
def test_the_screenshots_claude_code_keeps_are_removed_after_each_call(tmp_path):
    fake = Fake(tmp_path)
    p = ClaudeCodeProvider(claude_bin=fake.bin)

    async def go():
        during = [saved_images(tmp_path) async for _ in p.stream(MSGS, images=(FRAME,))][0]
        await settled()  # the reset that follows the call
        after_reset = saved_images(tmp_path)
        stream = p.stream(MSGS, images=(FRAME,))
        await anext(stream)
        await stream.aclose()  # stopped mid-turn: the child is killed
        return during, after_reset, saved_images(tmp_path)

    assert asyncio.run(go()) == (["image-1.jpg"], [], [])


@posix_only
def test_cancelling_the_caller_mid_reply_always_cancels_it(tmp_path):
    long = [OK[0], OK[1], *[event(f"w{n} ") for n in range(60)], OK[-1]]
    fake = Fake(tmp_path, turns=[{"events": long, "pace": 0.005}] * 8)

    async def go():
        outcomes = []
        for n in range(8):
            p = ClaudeCodeProvider(claude_bin=fake.bin)  # its own timing, so the wait below sees this reply
            task = asyncio.create_task(text(p))
            async with asyncio.timeout(10):  # a call that failed before its first token ends the wait
                while not p.timing.first_token_at and not task.done():
                    await asyncio.sleep(0.001)
            await asyncio.sleep(0.01 * n)
            task.cancel()
            [res] = await asyncio.gather(task, return_exceptions=True)
            outcomes.append(type(res).__name__)
        return outcomes

    assert asyncio.run(go()) == ["CancelledError"] * 8
    assert all(gone(pid) for pid in fake.pids())


@posix_only
def test_a_cancel_that_lands_as_the_reset_finishes_stops_the_child(tmp_path):
    fake = Fake(tmp_path)
    p = ClaudeCodeProvider(claude_bin=fake.bin)

    async def go():
        await text(p)
        await settled()
        [child] = claude_code._IDLE
        reset = child.resetting = asyncio.get_running_loop().create_future()  # a reset we finish by hand
        task = asyncio.create_task(claude_code._ready(child.key))
        await asyncio.sleep(0)  # now waiting for that reset
        reset.set_result(None)  # the reset succeeds ...
        task.cancel()  # ... and the caller is cancelled in the same moment
        [res] = await asyncio.gather(task, return_exceptions=True)
        return type(res).__name__, child.dead, claude_code._IDLE

    assert asyncio.run(go()) == ("CancelledError", True, [])


@posix_only
def test_the_sweep_never_follows_a_link_or_touches_another_user_s_folder(tmp_path, monkeypatch):
    temp = tmp_path / "tmp"
    temp.mkdir()
    monkeypatch.setattr(claude_code.tempfile, "tempdir", str(temp))
    monkeypatch.setattr(claude_code, "_swept", False)
    dead = 99_999_999  # no such pid
    victim = tmp_path / "work" / "my-project"  # a real project with Claude Code history
    victim.mkdir(parents=True)
    history = claude_code._cli_project_dir(os.path.realpath(victim))
    history.mkdir(parents=True)
    link = temp / f"cantata-claude-{dead}-link"
    link.symlink_to(victim)
    other_user = temp / f"cantata-claude-{dead}-other"
    stale = temp / f"cantata-claude-{dead}-stale"
    not_a_pid = temp / "cantata-claude-x-123"
    no_such_pid = [temp / "cantata-claude-2147483648-y", temp / "cantata-claude-99999999999999999999-x"]
    for d in (other_user, stale, not_a_pid, *no_such_pid):
        d.mkdir()
        claude_code._cli_project_dir(os.path.realpath(d)).mkdir(parents=True)
    with monkeypatch.context() as m:
        owned_by_someone_else(m, other_user.name)
        claude_code._sweep_stale_folders()
    assert link.is_symlink() and victim.is_dir() and history.is_dir()
    assert all(d.is_dir() for d in no_such_pid)  # a pid no process can have: left alone, and no crash
    assert other_user.is_dir() and claude_code._cli_project_dir(os.path.realpath(other_user)).is_dir()
    assert not_a_pid.is_dir() and claude_code._cli_project_dir(os.path.realpath(not_a_pid)).is_dir()
    assert not stale.exists() and not claude_code._cli_project_dir(os.path.realpath(stale)).exists()


@posix_only
def test_a_linked_outside_or_foreign_project_folder_is_never_removed(tmp_path, monkeypatch):
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep").write_text("history")
    projects = Path(claude_code._projects_root())
    projects.mkdir(parents=True)
    linked = projects / "-tmp-cantata-claude-1-ab"
    linked.symlink_to(victim)
    outside = tmp_path / "-tmp-cantata-claude-2-cd"
    outside.mkdir()
    users_own = projects / "-Users-me-my-project"
    users_own.mkdir()
    foreign = projects / "-tmp-cantata-claude-3-ef"
    foreign.mkdir()
    with monkeypatch.context() as m:
        owned_by_someone_else(m, foreign.name)
        for project in (linked, outside, users_own, foreign):
            claude_code._remove_cli_project_dir(project)
    assert (victim / "keep").exists() and linked.is_symlink() and outside.is_dir() and users_own.is_dir()
    assert foreign.is_dir()


@posix_only
def test_a_reset_that_hangs_costs_a_few_seconds_then_a_new_child_answers(tmp_path, monkeypatch):
    monkeypatch.setattr(claude_code, "RESET_S", 0.5)
    fake = Fake(tmp_path, hang_clears=[1])  # the reset after the first call never finishes
    p = ClaudeCodeProvider(claude_bin=fake.bin)

    async def go():
        first = await text(p)
        t0 = time.monotonic()
        second = await text(p)
        return first, second, time.monotonic() - t0

    first, second, waited = asyncio.run(go())
    assert (first, second) == ("click 1 2\n", "click 1 2\n")
    assert waited < 5 and len(fake.pids()) == 2 and gone(fake.pids()[0])


@posix_only
def test_a_cancel_in_the_same_step_as_the_next_line_still_cancels(tmp_path, monkeypatch):
    """Python 3.11's wait_for could hand back the line and drop the cancel: the stream then ran on."""
    fake = Fake(tmp_path)
    read = claude_code._Child.event
    state = {"consumer": None, "fired": False}

    async def event(self):
        ev = await read(self)
        delta = (ev.get("event") or {}).get("delta") or {}
        if not state["fired"] and delta.get("text") == "2\n":
            state["fired"] = True
            loop = asyncio.get_running_loop()
            arrived = loop.create_future()
            loop.call_soon(lambda: (arrived.set_result(None), state["consumer"].cancel()))
            await arrived  # the line arrives in the very step the caller is cancelled
        return ev

    monkeypatch.setattr(claude_code._Child, "event", event)

    async def go():
        got = []

        async def consume():
            async for delta in ClaudeCodeProvider(claude_bin=fake.bin).stream(MSGS, images=(FRAME,)):
                got.append(delta)

        state["consumer"] = asyncio.create_task(consume())
        [res] = await asyncio.gather(state["consumer"], return_exceptions=True)
        return type(res).__name__, got

    assert asyncio.run(go()) == ("CancelledError", ["click 1 "])
