"""Auto provider: several planner models at once, each task routed to the best one.

`auto:` holds every model in `config.auto_members` that is connected here: a
trusted Claude Code CLI for `claude-code:` (the user's Claude plan), a trusted
Codex CLI for `chatgpt:` (the user's ChatGPT plan), a key for API vendors. By
default Claude is `claude-code:haiku`: an Anthropic key is used only when the
members name an `anthropic:` model. Each task is sorted into a kind by its
words, and each kind prefers a vendor order:

- quick: a short, single UI step ("open Safari", "scroll down"). Gemini first:
  the fastest and cheapest planner.
- code: code, terminals, git, editors. The ChatGPT plan (Codex) first.
- write: emails, replies, summaries, documents. Claude first.
- general: everything else. Claude first.

Fallback: when a model fails before it writes anything (an HTTP error, a rate
limit, a CLI signed out), the same turn goes to the next model that writes
coordinates in the same space, and the failed one sits out `COOLDOWN_S`. A
plan that reached its usage limit (PlanLimit: the ChatGPT plan through Codex,
the Claude plan through Claude Code) sits out `PLAN_LIMIT_COOLDOWN_S`, so the
next tasks go straight to the next model instead of failing first. A model
that fails after it started writing is not retried: its lines may already
have run.

Coordinate space: the brain asks `route(task)` at the start of every turn and
reads `coordinate_space` after it, so the system prompt always matches the
model that answers. A turn only falls back to a model of that space.
"""

from __future__ import annotations

import re
import time
from typing import Any, AsyncIterator, Callable, Sequence

from ..config import split_spec
from .base import Frame, Message, PlanLimit, Provider, ProviderError, StreamTiming, ToolSpec

COOLDOWN_S = 120.0
PLAN_LIMIT_COOLDOWN_S = 1800.0  # a plan limit lasts hours; try that plan again after this
COOLING: dict[str, float] = {}  # spec -> monotonic time its cooldown ends

KINDS = ("quick", "code", "write", "general")

# Vendor order per task kind. Members of other vendors (openrouter:, ollama:,
# ...) come after these, in config order.
PREFERENCE: dict[str, tuple[str, ...]] = {
    "quick": ("gemini", "openai", "chatgpt", "claude-code", "anthropic"),
    "code": ("chatgpt", "openai", "claude-code", "anthropic", "gemini"),
    "write": ("claude-code", "anthropic", "chatgpt", "openai", "gemini"),
    "general": ("claude-code", "anthropic", "chatgpt", "openai", "gemini"),
}

VENDOR_FAMILY = {"claude": "anthropic", "codex": "chatgpt", "google": "gemini", "openai-responses": "openai"}
KEY_VENDORS = {"anthropic", "openai", "gemini", "openrouter", "deepseek", "vercel"}

_CODE = re.compile(
    r"\b(code|coding|terminal|shell|bash|zsh|git|github|commit|pull request|python|javascript|typescript|"
    r"swift|rust|script|compile|debug|bug|stack ?trace|unit tests?|tests|vs ?code|xcode|npm|pip|docker|repo|"
    r"repository|sql|regex|json)\b",
    re.I,
)
_WRITE = re.compile(
    r"\b(write|draft|reply|respond|email|e-mail|mail|message|compose|summari[sz]e|summary|rewrite|proofread|"
    r"essay|letter|post|tweet|doc|document|notes?|blog|translate|caption)\b",
    re.I,
)
_QUICK_VERBS = re.compile(
    r"^(please\s+)?(open|close|quit|launch|start|switch( to)?|go to|show|hide|scroll|click|press|play|pause|"
    r"mute|unmute|minimi[sz]e|maximi[sz]e|next|previous|search for|find|select|copy|paste|undo|redo|zoom)\b",
    re.I,
)
# What may follow a quick verb when the task only names its target: "open
# Xcode", "switch to the Terminal window", not "find the bug in main.py".
_FILLER = {"the", "a", "an", "my", "this", "that", "app", "window", "tab", "page", "up", "down", "please"}
QUICK_TARGET_WORDS = 2


def task_kind(task: str) -> str:
    """Sort a task into one of KINDS by its words. Pure, for tests and logs."""
    text = " ".join(task.split())
    verb = _QUICK_VERBS.match(text)
    if verb:
        target = [w for w in text[verb.end() :].split() if w.lower() not in _FILLER]
        if len(target) <= QUICK_TARGET_WORDS:
            return "quick"  # a launch or a single UI step, whatever app it names
    if _CODE.search(text):
        return "code"
    if _WRITE.search(text):
        return "write"
    return "general"


def family(spec: str) -> str:
    vendor, _ = split_spec(spec)
    return VENDOR_FAMILY.get(vendor, vendor)


def connected(spec: str, config: Any) -> bool:
    """Is this member usable here without asking anything? Looks only: never
    starts Codex or calls a model."""
    vendor = family(spec)
    if vendor == "chatgpt":
        from .chatgpt import find_codex

        return find_codex(config) is not None
    if vendor == "claude-code":
        from .claude_code import find_claude

        return find_claude(config) is not None
    if vendor in KEY_VENDORS:
        return config.api_key(vendor) is not None
    return True  # local servers and the like: a failed call falls back


def member_specs(model: str, config: Any) -> list[str]:
    """The members an `auto:` spec names, else config.auto_members. Nested
    auto: and scripted fake: members are dropped (the session and CLI guards
    against scripted models look at the outer vendor only)."""
    specs = [s.strip() for s in model.split(",") if s.strip()] if model else list(config.auto_members)
    return [s for s in specs if family(s) not in ("auto", "fake")]


def order(specs: Sequence[str], kind: str) -> list[str]:
    pref = PREFERENCE.get(kind, PREFERENCE["general"])
    rank = {v: i for i, v in enumerate(pref)}
    return sorted(specs, key=lambda s: (rank.get(family(s), len(pref)), specs.index(s)))


class AutoProvider:
    supports_images = True
    supports_audio_in = False

    def __init__(
        self,
        members: dict[str, Callable[[], Provider]],
        *,
        clock: Callable[[], float] = time.monotonic,
        cooldown_s: float = COOLDOWN_S,
        cool_until: dict[str, float] | None = None,
        unavailable: str = "auto: no model is connected",
    ):
        self._factories = members
        self._built: dict[str, Provider] = {}
        self._broken: dict[str, str] = {}
        # Shared by every auto: in this process (the app builds one per task),
        # so a model that just failed also sits out the next task.
        self._cool_until = COOLING if cool_until is None else cool_until
        self._clock = clock
        self.cooldown_s = cooldown_s
        self.unavailable = unavailable
        self._picked: str = next(iter(members), "")
        self.kind = "general"
        self.timing = StreamTiming()

    @property
    def members(self) -> list[str]:
        return list(self._factories)

    @property
    def name(self) -> str:
        return f"auto:{self._picked}"

    @property
    def coordinate_space(self) -> str:
        return self._space(self._picked) or "pixels"

    @property
    def served_model(self) -> str:
        """The model that answered the last turn, as its vendor reports it; "" when unknown."""
        member = self._built.get(self._picked)
        return str(getattr(member, "served_model", "") or "")

    def _member(self, spec: str) -> Provider:
        p = self._built.get(spec)
        if p is None:
            p = self._built[spec] = self._factories[spec]()
        return p

    def _space(self, spec: str) -> str | None:
        """The member's coordinate space; None when it cannot be built (then it cools down)."""
        if not spec:
            return None
        try:
            return getattr(self._member(spec), "coordinate_space", "pixels")
        except Exception as exc:
            self._broken[spec] = f"{spec}: {exc}"
            self._cool(spec)
            return None

    def _cool(self, spec: str, seconds: float | None = None) -> None:
        until = self._clock() + (self.cooldown_s if seconds is None else seconds)
        self._cool_until[spec] = max(self._cool_until.get(spec, 0.0), until)  # a short cooldown never cuts a long one

    def _cooling(self, spec: str) -> bool:
        return self._cool_until.get(spec, 0.0) > self._clock()

    def candidates(self, kind: str) -> list[str]:
        """Members in preference order for `kind`; cooling ones go last."""
        ranked = order(self.members, kind)
        return [s for s in ranked if not self._cooling(s)] + [s for s in ranked if self._cooling(s)]

    def route(self, task: str) -> str:
        """Pick the member for this task's next turn. Returns its spec."""
        self.kind = task_kind(task)
        ranked = self.candidates(self.kind)
        usable = [s for s in ranked if self._space(s)]
        # When every member sits out, the one back soonest: never a plan known to be at its limit first.
        soonest = min(usable, key=lambda s: self._cool_until.get(s, 0.0), default=ranked[0] if ranked else "")
        self._picked = next((s for s in usable if not self._cooling(s)), soonest)
        return self._picked

    async def stream(
        self,
        messages: list[Message],
        *,
        images: Sequence[Frame] = (),
        tools: Sequence[ToolSpec] = (),
        max_tokens: int = 800,
    ) -> AsyncIterator[str]:
        if not self.members:
            raise ProviderError(self.unavailable)
        first = self._picked
        space = self.coordinate_space
        tries = [first] + [s for s in self.candidates(self.kind) if s != first and not self._cooling(s)]
        failures: list[str] = []
        for spec in tries:
            if self._space(spec) != space:
                continue  # this turn's prompt asked for `space`: another space waits for the next turn
            member = self._member(spec)
            self._picked = spec
            wrote = False
            try:
                deltas = member.stream(messages, images=images, tools=tools, max_tokens=max_tokens)
                try:
                    async for delta in deltas:
                        wrote = True
                        self.timing = getattr(member, "timing", self.timing)
                        yield delta
                finally:  # the brain closes this stream on stop: close the member's too
                    aclose = getattr(deltas, "aclose", None)
                    if aclose is not None:
                        await aclose()
                self.timing = getattr(member, "timing", self.timing)
                return
            except Exception as exc:
                self._cool(spec, PLAN_LIMIT_COOLDOWN_S if isinstance(exc, PlanLimit) else None)
                if wrote:
                    raise
                failures.append(f"{spec}: {exc}")
        detail = "; ".join(failures + list(self._broken.values())) or "no member could be started"
        if any(not self._cooling(s) and self._space(s) for s in self.members):
            # A model in another coordinate space is still ready: the brain
            # builds the prompt again for it and retries the turn.
            raise RouteAgain(f"auto: the models for this turn failed before writing ({detail})")
        raise ProviderError(f"auto: every connected model failed this turn ({detail})")


class RouteAgain(ProviderError):
    """Every member in this turn's coordinate space failed before writing, and
    another connected member is ready: route again and redo the turn."""


def create(model: str, config: Any) -> AutoProvider:
    """`auto:` uses config.auto_members; `auto:a,b` names the members itself
    (each a full provider spec, e.g. auto:anthropic:claude-haiku-5-5,gemini:gemini-3.1-flash-lite)."""
    from . import VENDORS, get_provider

    specs = member_specs(model, config)
    unknown = [s for s in specs if split_spec(s)[0] not in VENDORS]
    if unknown:
        raise ValueError(
            f"auto: {', '.join(unknown)} is not a provider spec. Name each member as vendor:model, "
            "e.g. auto:anthropic:claude-haiku-5-5,gemini:gemini-3.1-flash-lite"
        )
    usable = [s for s in specs if connected(s, config)]
    # With nothing connected it still builds, so commands that need no
    # planner (act, Insert typing) keep working; a task says what to do.
    return AutoProvider(
        {s: (lambda s=s: get_provider(s, config)) for s in usable},
        unavailable=(
            "auto: no model is connected. Install the Claude Code CLI and sign in (claude, then /login) to use your "
            "Claude plan, or the Codex CLI (codex login) to use your ChatGPT plan, or set OPENAI_API_KEY or "
            "GEMINI_API_KEY. ANTHROPIC_API_KEY is used only when auto_members names an anthropic: model. "
            "Members tried: " + ", ".join(specs or ["none"])
        ),
    )
