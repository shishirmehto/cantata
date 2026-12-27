"""Claude via the user's own Claude Code (opt-in): plans through their `claude` CLI.

`claude-code:` runs the Claude Code CLI the user installed and signed in to
themselves, in headless print mode, so a Claude Pro or Max plan can plan for
Cantata without an API key. It is off unless picked, and the API key stays
the default: put both in `auto_members` (`claude-code:` first) and Auto
falls back to the key whenever Claude Code fails before it writes.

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
  read (`--setting-sources ""`), nothing is saved (`--no-session-persistence`),
  and it runs in an empty folder. The model only writes text, which goes
  through the same LineParser, safety gate and modes as every provider.

Each `stream()` call is one `claude -p` process with one user message
(stream-json in, stream-json out with partial messages), so text deltas reach
the brain while the model writes.
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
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
    """One stream-json user message: the frames, then the non-system text."""
    text = "\n\n".join(m.content for m in messages if m.role != "system")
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
        system = "\n\n".join(m.content for m in messages if m.role == "system")
        with tempfile.TemporaryDirectory(prefix="cantata-claude-") as workdir:
            try:
                proc = await asyncio.create_subprocess_exec(
                    *argv(self.claude_bin, system, self.model),
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                    cwd=workdir,
                    env=claude_env(self.claude_bin),
                    limit=MAX_LINE,
                )
            except OSError as exc:
                raise ProviderError(f"could not start Claude Code ({exc.strerror or 'error'})") from exc
            try:
                assert proc.stdin is not None and proc.stdout is not None
                proc.stdin.write((json.dumps(user_message(messages, images)) + "\n").encode())
                await proc.stdin.drain()
                proc.stdin.close()
                async with asyncio.timeout(self.turn_timeout_s):
                    async for delta in self._read(proc.stdout):
                        yield delta
            except TimeoutError as exc:
                raise ProviderError(f"Claude Code did not finish within {self.turn_timeout_s:.0f} s") from exc
            finally:
                if proc.returncode is None:
                    proc.kill()
                await proc.wait()

    async def _read(self, stdout: asyncio.StreamReader) -> AsyncIterator[str]:
        while True:
            line = await stdout.readline()
            if not line:
                raise ProviderError("Claude Code stopped before it finished the turn")
            try:
                ev = json.loads(line)
            except ValueError:
                continue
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
                    usage = (inner.get("message") or {}).get("usage") or {}
                    self.timing.input_tokens = usage.get("input_tokens")
                elif inner.get("type") == "message_delta":
                    self.timing.output_tokens = (inner.get("usage") or {}).get("output_tokens")
            elif kind == "result":
                if ev.get("is_error") or ev.get("subtype") != "success":
                    raise failure(str(ev.get("result") or ev.get("subtype") or ""))
                self.timing.mark_done()
                return


def create(model: str, config: Any) -> ClaudeCodeProvider:
    return ClaudeCodeProvider(model, claude_bin=find_claude(config))
