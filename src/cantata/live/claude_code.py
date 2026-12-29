"""Live on the user's own Claude plan: `claude-code-live:<model>` (alias `claude-live`).

The voice never leaves the Mac: the transcript core (transcript.py) transcribes each utterance with
the local speech model, runs instant commands itself, and hands the rest to the `claude-code:`
planner through ProviderTurns, one stateless Claude Code call per step with the newest screenshot
and the list of what accessibility reports on it.
Every terms guarantee of providers/claude_code.py holds unchanged: the user's own `claude` binary
and sign-in, tools and MCP off, text only. The system text is fixed for the whole Live session, so
the planner's warm `claude -p` child is reused from step to step and request to request.
"""

from __future__ import annotations

from typing import Any

from ..providers.base import ProviderError
from ..providers.claude_code import NOT_FOUND, ClaudeCodeProvider, find_claude
from .transcript import ProviderTurns, TranscriptLiveBackend, transcript_backend


TURN_TIMEOUT_S = 30.0  # of one step: someone is waiting, and it takes 1 to 5 s; a planner turn may take 90 s


def create(model: str, config: Any, silence_ms: int = 700, **kw: Any) -> TranscriptLiveBackend:
    claude = find_claude(config)
    if not claude:
        raise ProviderError(NOT_FOUND)  # say so when Live starts, not after the first request
    provider = ClaudeCodeProvider(model, claude_bin=claude, turn_timeout_s=TURN_TIMEOUT_S)
    turns = ProviderTurns(provider, name=f"claude-code-live:{provider.model or 'default'}")
    return transcript_backend(turns, config, silence_ms=silence_ms, stt=kw.get("stt"))
