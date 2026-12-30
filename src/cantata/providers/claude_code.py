"""Claude via the user's own Claude Code: plans through their `claude` CLI.

`claude-code:` runs the Claude Code CLI the user installed and signed in to
themselves, in headless print mode, so a Claude Pro or Max plan can plan for
Cantata without an API key. It runs only when the user picks it or picks
Auto, whose default Claude member is `claude-code:haiku`. `anthropic:` with an
API key stays a separate provider; name both in `auto_members` and Auto falls
back to the key whenever Claude Code fails before it writes.

Terms. Anthropic's Claude Code legal page bars apps from offering Claude.ai
login or routing requests through plan credentials on behalf of their users,
and says this does not prevent "an end user from signing in to the unmodified
Claude Code binary with their own Claude subscription". Cantata stays on that
side of the line:

- It runs the binary as installed, unmodified, found the same way as Codex
  (`chatgpt.trusted_executable`): never installed, downloaded or patched.
- It never reads, copies or forwards Claude credentials or session tokens,
  and never signs in: sign-in happens only in `claude` itself (`/login`).
  The child gets a trimmed environment with no API keys, so the CLI uses the
  user's own sign-in.
- Every tool is off (`--tools ""`), no MCP server is loaded
  (`--strict-mcp-config`), user and project settings (hooks, plugins) are not
  read (`--setting-sources ""`), no session is saved (`--no-session-persistence`),
  and it runs in an empty folder. Claude Code still keeps each screenshot it
  receives under its projects folder for that folder; Cantata removes it
  when the conversation is reset after each call, and when the child stops. A CLI whose start-up event lists any tool or MCP server is
  stopped. The model only writes text, which goes through the same
  LineParser, safety gate and modes as every provider.

Warm child. Starting `claude` costs about half a second, so one `claude -p`
process (stream-json in, stream-json out with partial messages) stays alive
per CLI, model and system prompt, and text deltas reach the brain while the
model writes. Every `stream()` call still starts an empty conversation: the
child is sent `/clear` as soon as a call ends (the CLI takes about 0.35 s to
reset right after a turn, which then overlaps the brain's acting), and the
next call goes on only after the CLI reported `conversation_reset`, so
nothing from one call reaches the next. A CLI that
does not report it is stopped. `warm()` starts the child before the first call:
Live does so when it starts and when the user starts to speak. A child that fails, times out or is stopped
mid-turn is killed and never reused; a reused child that died while idle gets
one retry on a new child. At most 2 children wait idle, each is stopped after
5 minutes idle or when its event loop shuts down, and each has its own empty
folder, removed with it; the next brain removes those of a brain that was
killed. Planner text never starts with "/", so it cannot run
a slash command.
"""

from __future__ import annotations

import asyncio
import atexit
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, AsyncIterator, Sequence

from ..redact import redact
from .base import Frame, Message, PlanLimit, ProviderError, StreamTiming, ToolSpec
from .chatgpt import _candidate_dirs, _path_dirs, _safe_owner, child_env, ownership_issue, trusted_executable

SIGN_IN_HINT = "Open Terminal, run `claude`, and sign in with /login, then try again."
NOT_FOUND = (
    "Cantata could not find a trusted Claude Code CLI. Install it yourself (see code.claude.com), sign in, "
    "or set claude_bin / CANTATA_CLAUDE_BIN to its absolute path."
)
_AUTH_WORDS = ("authenticat", "login", "log in", "oauth", "credential", "not signed in", "unauthorized", "401")
_LIMIT_WORDS = ("hit your", "usage limit reached", "out of usage credits")  # the CLI's words, as of 2.1.358
MAX_LINE = 16 * 1024 * 1024
IDLE_S = 300.0  # an idle child is stopped after this long
MAX_IDLE = 2  # idle children kept; the least recently used beyond this is stopped
RESET_S = 5.0  # a reused child whose reset takes longer is stopped, and the call starts a new one
CLEAR = {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": "/clear"}]}}


def log(msg: str) -> None:
    print(f"claude-code: {msg}", file=sys.stderr, flush=True)  # brain.log; never prompt or screen content


def find_claude(config: Any = None, env: dict[str, str] | None = None, home: Path | None = None) -> str | None:
    """Absolute path to the user's Claude Code CLI, or None. Looks only; never installs.
    Same rules as chatgpt.find_codex: an explicit `claude_bin` / CANTATA_CLAUDE_BIN
    must be a trusted absolute path; else the usual install folders, then
    absolute PATH folders, each candidate trusted."""
    if ownership_issue():
        return None
    env = dict(os.environ) if env is None else env
    home = home or Path.home()
    explicit = (getattr(config, "claude_bin", "") or env.get("CANTATA_CLAUDE_BIN") or "").strip()
    if explicit:
        p = os.path.expanduser(explicit)
        return trusted_executable(p) if os.path.isabs(p) else None
    seen: set[str] = set()
    for folder in [str(home / ".claude/local"), *_candidate_dirs(home), *_path_dirs(env)]:
        if folder in seen or not _safe_owner(Path(folder)):
            continue
        seen.add(folder)
        found = trusted_executable(os.path.join(folder, "claude"))
        if found:
            return found
    return None


def claude_env(claude: str) -> dict[str, str]:
    """The Codex child environment (no API keys, trusted PATH), plus where
    Claude Code keeps its own settings when the user moved them."""
    out = child_env(claude)
    if os.environ.get("CLAUDE_CONFIG_DIR"):
        out["CLAUDE_CONFIG_DIR"] = os.environ["CLAUDE_CONFIG_DIR"]
    return out


def argv(claude: str, system: str, model: str) -> list[str]:
    out = [
        claude,
        "-p",
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--verbose",
        "--include-partial-messages",
        "--tools",
        "",
        "--strict-mcp-config",
        "--setting-sources",
        "",
        "--no-session-persistence",
        "--system-prompt",
        system,
    ]
    if model:
        out += ["--model", model]
    return out


def user_message(messages: list[Message], images: Sequence[Frame]) -> dict:
    """One stream-json user message: the frames, then the non-system text.
    Text that starts with "/" would run as a slash command, so it gets a prefix."""
    text = "\n\n".join(m.content for m in messages if m.role != "system")
    if text.lstrip().startswith("/"):
        text = "Request:\n" + text
    content: list[dict] = [
        {"type": "image", "source": {"type": "base64", "media_type": f.mime, "data": f.b64()}} for f in images
    ]
    content.append({"type": "text", "text": text or "Look at the screen and choose the next commands."})
    return {"type": "user", "message": {"role": "user", "content": content}}


def failure(text: str) -> ProviderError:
    """A plain-words error from a failed result. Never echoes more than a short, redacted snippet."""
    low = text.lower()
    if any(w in low for w in _AUTH_WORDS):
        return ProviderError(f"Claude Code is not signed in. {SIGN_IN_HINT}")
    if any(w in low for w in _LIMIT_WORDS):  # its words name the limit and when it resets
        says = redact(text.strip())[:160].rstrip(".")
        return PlanLimit(
            f"Your Claude plan is at its usage limit. Claude Code says: {says}. Ask again after it resets."
        )
    return ProviderError(f"Claude Code failed: {redact(text.strip())[:200] or 'no detail'}")


def plan_limit(info: dict) -> PlanLimit:
    """The error for a turn the user's plan refused, with the local time its limit resets."""
    at = info.get("resetsAt")
    when = f" It resets at {time.strftime('%H:%M', time.localtime(at))}." if isinstance(at, (int, float)) else ""
    return PlanLimit(f"Your Claude plan has reached its usage limit.{when}")


class _Gone(ProviderError):
    """The child closed its output or its input before the call finished."""


Key = tuple[str, str, str]  # (claude_bin, model, system prompt): one child serves one key


class _Child:
    """One warm `claude -p` process, its private empty folder, and the event loop it runs on."""

    def __init__(self, key: Key, proc: asyncio.subprocess.Process, workdir: str):
        self.key, self.proc, self.workdir = key, proc, workdir
        own = _own_child_folder(workdir)
        self.cli_project = _cli_project_dir(own) if own else None  # where Claude Code keeps its screenshots
        self.loop = asyncio.get_running_loop()
        self.dead = False
        self.idle_timer: asyncio.TimerHandle | None = None
        self.resetting: asyncio.Task | None = None  # the /clear sent when its last call ended
        self.watcher = self.loop.create_task(self._watch())

    @classmethod
    async def spawn(cls, key: Key) -> _Child:
        claude, model, system = key
        try:
            _sweep_stale_folders()
        except Exception as exc:  # housekeeping never fails a call
            log(f"could not sweep old folders ({type(exc).__name__})")
        workdir = tempfile.mkdtemp(prefix=f"cantata-claude-{os.getpid()}-")
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv(claude, system, model),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                cwd=workdir,
                env=claude_env(claude),
                limit=MAX_LINE,
            )
        except BaseException as exc:
            shutil.rmtree(workdir, ignore_errors=True)
            if isinstance(exc, OSError):
                raise ProviderError(f"could not start Claude Code ({exc.strerror or 'error'})") from exc
            raise
        log(f"started a child ({len(_IDLE)} idle)")
        return cls(key, proc, workdir)

    async def _watch(self) -> None:
        """Clean up after a child that exits on its own; stop it before its event loop closes."""
        try:
            await self.proc.wait()
        except asyncio.CancelledError:
            self.kill("its event loop is shutting down")
            await self.proc.wait()
            raise
        self.kill(f"it exited (code {self.proc.returncode})")

    async def send(self, msg: dict) -> None:
        assert self.proc.stdin is not None
        try:
            self.proc.stdin.write((json.dumps(msg) + "\n").encode())
            await self.proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError) as exc:
            raise _Gone("Claude Code stopped before it finished the turn") from exc

    async def event(self) -> dict:
        """The next stream-json event. Refuses a start-up event that lists any tool or MCP server."""
        assert self.proc.stdout is not None
        while True:
            line = await self.proc.stdout.readline()
            if not line:
                raise _Gone("Claude Code stopped before it finished the turn")
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if not isinstance(ev, dict):
                continue
            if (
                ev.get("type") == "system"
                and ev.get("subtype") == "init"
                and (ev.get("tools") or ev.get("mcp_servers"))
            ):
                raise ProviderError("Claude Code started with tools on, so Cantata stopped it")
            return ev

    async def clear(self) -> None:
        """Start an empty conversation, or kill the child: a CLI that does not report the reset is never used."""
        try:
            await self.send(CLEAR)
            reset = False
            while (ev := await self.event()).get("type") != "result":
                reset = reset or ev.get("type") == "conversation_reset"
            if not reset or ev.get("is_error"):
                raise ProviderError("Claude Code did not start a new conversation, so Cantata stopped it")
            _remove_cli_project_dir(self.cli_project)  # the last call's screenshots
        except BaseException as exc:
            self.kill(f"its reset failed ({type(exc).__name__})")
            raise

    async def ready(self) -> None:
        """Wait for the reset sent when this child's last call ended (it raises, and the child is dead, if it failed).
        A reset that hangs costs at most RESET_S: the child is stopped and the caller starts a new one."""
        task, self.resetting = self.resetting, None
        try:
            async with asyncio.timeout(RESET_S):
                await (task if task is not None else self.clear())
        except TimeoutError as exc:
            self.kill(f"its reset took over {RESET_S:.0f} s")
            raise _Gone("Claude Code did not reset in time") from exc

    def kill(self, reason: str) -> None:
        """Stop the process and remove its folder. Safe from any state and any loop, any number of times."""
        if self in _IDLE:
            _IDLE.remove(self)
        if self.dead:
            return
        self.dead = True
        if self.idle_timer is not None:
            self.idle_timer.cancel()
        if self.resetting is not None and self.resetting is not _current_task():
            try:
                self.resetting.cancel()
            except RuntimeError:  # its event loop is closed
                pass
        try:
            self.proc.kill()
        except (ProcessLookupError, RuntimeError):
            pass
        shutil.rmtree(self.workdir, ignore_errors=True)
        _remove_cli_project_dir(self.cli_project)
        log(f"stopped a child: {reason} ({len(_IDLE)} idle)")


def _sweep_stale_folders() -> None:
    """Remove the empty folders of children whose brain was killed (SIGTERM skips atexit), and what Claude
    Code kept for them. Once per brain. Only folders `_own_child_folder` accepts: never a link."""
    global _swept
    if _swept:
        return
    _swept = True
    root = tempfile.gettempdir()
    try:
        names = os.listdir(root)
    except OSError:
        return
    for name in names:
        match = _CHILD_FOLDER.fullmatch(name)
        folder = _own_child_folder(os.path.join(root, name)) if match else None
        if folder is None or not _brain_gone(int(match.group(1))):
            continue
        _remove_cli_project_dir(_cli_project_dir(folder))
        try:
            os.rmdir(folder)  # only an empty folder: never anything a child left in it
        except OSError:
            pass


# A child folder's name: tempfile.mkdtemp(prefix=f"cantata-claude-{pid}-").
_CHILD_FOLDER = re.compile(r"cantata-claude-([0-9]+)-[a-z0-9_]+")


def _brain_gone(pid: int) -> bool:
    """Whether the brain with this pid (from a folder name) has exited. Never this brain."""
    if pid <= 1 or pid == os.getpid():
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except (OSError, OverflowError):
        pass  # alive and owned by someone else, or no pid at all: leave it
    return False


def _own_child_folder(path: str) -> str | None:
    """`path` resolved, if it is a child folder of Cantata's: a real directory (not a link) of this user,
    directly in the temp folder, named like one. None for anything else."""
    if not hasattr(os, "getuid"):  # no ownership check on this platform: never remove anything
        return None
    try:
        st = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        return None
    real = os.path.realpath(path)
    if os.path.dirname(real) != os.path.realpath(tempfile.gettempdir()):
        return None
    return real if _CHILD_FOLDER.fullmatch(os.path.basename(real)) else None


def _projects_root() -> str:
    home = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
    return os.path.realpath(os.path.join(home, "projects"))


def _cli_project_dir(child_folder: str) -> Path:
    """Where Claude Code keeps data, such as the images it received, for a session started in
    `child_folder` (a path `_own_child_folder` returned): its path with every other character as "-"."""
    slug = "".join(c if c.isascii() and c.isalnum() else "-" for c in child_folder)
    return Path(_projects_root(), slug)


def _remove_cli_project_dir(project: Path | None) -> None:
    """Remove `project` only if it is a real directory (not a link) of this user directly in Claude Code's
    projects folder, named for one of Cantata's child folders."""
    if project is None or "-cantata-claude-" not in project.name or not hasattr(os, "getuid"):
        return
    try:
        st = os.lstat(project)
    except OSError:
        return
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        return
    if os.path.realpath(project) != os.path.join(_projects_root(), project.name):
        return
    shutil.rmtree(project, ignore_errors=True)


def _current_task() -> asyncio.Task | None:
    try:
        return asyncio.current_task()
    except RuntimeError:  # no running loop: atexit
        return None


_swept = False

# Idle children, least recently used first. A busy child is never here, so overlapping calls never share one.
_IDLE: list[_Child] = []
_WARMING: set[Key] = set()  # keys whose child `_warm` is starting


def _take(key: Key) -> _Child | None:
    """The most recently used idle child for `key` on this event loop, out of the pool."""
    loop = asyncio.get_running_loop()
    for c in [c for c in _IDLE if c.loop.is_closed()]:
        c.kill("its event loop closed")
    child = next((c for c in reversed(_IDLE) if c.key == key and c.loop is loop), None)
    if child is not None:
        _IDLE.remove(child)
        if child.idle_timer is not None:
            child.idle_timer.cancel()
    return child


def _release(child: _Child) -> None:
    if child.dead:  # it exited on its own after its result, while the caller read the last lines
        return
    child.resetting = child.loop.create_task(child.clear())  # now, while the caller acts on the reply
    child.resetting.add_done_callback(lambda t: t.cancelled() or t.exception())  # a failed reset already killed it
    child.idle_timer = child.loop.call_later(IDLE_S, child.kill, f"idle for {IDLE_S:.0f} s")
    _IDLE.append(child)
    while len(_IDLE) > MAX_IDLE:
        _IDLE[0].kill(f"more than {MAX_IDLE} were idle")


async def _warm(key: Key) -> None:
    """Have an idle child for `key`, started and reset while the user still speaks."""
    if key in _WARMING or any(c.key == key and c.loop is asyncio.get_running_loop() for c in _IDLE):
        return
    _WARMING.add(key)
    try:
        _release(await _Child.spawn(key))
    finally:
        _WARMING.discard(key)


async def _ready(key: Key) -> _Child:
    """A child for `key` whose conversation was just reset. An idle child may have died
    without its exit being seen yet, so its failed reset gets one retry on a new child."""
    child = _take(key)
    if child is not None:
        try:
            await child.ready()
            return child
        except _Gone:
            pass
        except BaseException:
            # A cancel can land as the reset finishes: the child is out of the pool and no caller holds it.
            child.kill("the call ended before it began")
            raise
    child = await _Child.spawn(key)
    await child.clear()
    return child


@atexit.register
def kill_all() -> None:
    """Stop every idle child (exit, tests). A busy child is stopped by the call that holds it."""
    for child in list(_IDLE):
        child.kill("Cantata is closing")


async def close_all() -> None:
    """Stop every idle child and wait until those on this event loop have exited."""
    loop = asyncio.get_running_loop()
    mine = [c for c in _IDLE if c.loop is loop]
    kill_all()
    await asyncio.gather(*(c.proc.wait() for c in mine))


class ClaudeCodeProvider:
    """Plans with the user's own Claude Code sign-in."""

    supports_images = True
    supports_audio_in = False
    coordinate_space = "pixels"

    def __init__(self, model: str = "", *, claude_bin: str | None = None, turn_timeout_s: float = 90.0):
        self.model = "" if model in ("", "default") else model
        self.name = f"claude-code:{self.model or 'default'}"
        self.claude_bin = claude_bin
        self.turn_timeout_s = turn_timeout_s
        self.timing = StreamTiming()
        self.served_model = ""  # the model the CLI reports for the last call, "" until known

    async def warm(self, system: str) -> None:
        """A call with this system prompt may follow in a second or two: have its child ready. No model call."""
        if self.claude_bin:
            await _warm((self.claude_bin, self.model, system))

    async def stream(
        self,
        messages: list[Message],
        *,
        images: Sequence[Frame] = (),
        tools: Sequence[ToolSpec] = (),
        max_tokens: int = 800,
    ) -> AsyncIterator[str]:
        if not self.claude_bin:
            raise ProviderError(NOT_FOUND)
        self.timing = StreamTiming()
        self.served_model = ""
        system = "\n\n".join(m.content for m in messages if m.role == "system")
        # The deadline guards each await on its own, never a span with a yield in
        # it: that could cancel the brain's own task while it handles a line.
        deadline = asyncio.get_running_loop().time() + self.turn_timeout_s
        child: _Child | None = None
        try:
            async with asyncio.timeout_at(deadline):
                child = await _ready((self.claude_bin, self.model, system))
            async with asyncio.timeout_at(deadline):
                await child.send(user_message(messages, images))
            async for delta in self._read(child, deadline):
                yield delta
        except BaseException as exc:
            if child is not None:
                child.kill(f"the call ended before its result ({type(exc).__name__})")
            if isinstance(exc, TimeoutError):
                raise ProviderError(f"Claude Code did not finish within {self.turn_timeout_s:g} s") from exc
            raise
        _release(child)

    async def _read(self, child: _Child, deadline: float) -> AsyncIterator[str]:
        rejected: dict | None = None  # this turn's rate-limit report, when the plan refused it
        while True:
            if asyncio.get_running_loop().time() >= deadline:
                raise TimeoutError  # even when the next line is already buffered
            async with asyncio.timeout_at(deadline):
                ev = await child.event()
            kind = ev.get("type")
            if kind == "system" and ev.get("subtype") == "init":
                self.timing.mark_headers()
            elif kind == "stream_event":
                inner = ev.get("event") or {}
                delta = inner.get("delta") or {}
                if inner.get("type") == "content_block_delta" and delta.get("type") == "text_delta":
                    text = delta.get("text")
                    if text:
                        self.timing.mark_token()
                        yield text
                elif inner.get("type") == "message_start":
                    message = inner.get("message") or {}
                    self.served_model = self.served_model or str(message.get("model") or "")
                    self.timing.input_tokens = (message.get("usage") or {}).get("input_tokens")
                elif inner.get("type") == "message_delta":
                    self.timing.output_tokens = (inner.get("usage") or {}).get("output_tokens")
            elif kind == "rate_limit_event":
                info = ev.get("rate_limit_info") or {}
                if info.get("status") == "rejected":
                    rejected = info
            elif kind == "result":
                if ev.get("is_error") or ev.get("subtype") != "success":
                    if rejected is not None:
                        raise plan_limit(rejected)
                    raise failure(str(ev.get("result") or ev.get("subtype") or ""))
                usage = ev.get("modelUsage")
                if not self.served_model and isinstance(usage, dict) and usage:
                    self.served_model = str(next(iter(usage)))
                if isinstance(ev.get("duration_api_ms"), (int, float)):
                    self.timing.api_ms = float(ev["duration_api_ms"])
                self.timing.mark_done()
                return


def create(model: str, config: Any) -> ClaudeCodeProvider:
    return ClaudeCodeProvider(model, claude_bin=find_claude(config))
