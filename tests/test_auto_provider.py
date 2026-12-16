import asyncio

import pytest

from cantata.config import Config
from cantata.providers import get_provider
from cantata.providers.auto import AutoProvider, RouteAgain, task_kind
from cantata.providers.base import Message, ProviderError

MSGS = [Message("system", "sys"), Message("user", "Task: do it")]
KEYS = ("ANTHROPIC_API_KEY", "CLAUDE_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY")


class Scripted:
    """A member that writes `text`, or raises `fail` after `after` deltas."""

    def __init__(self, name, space="pixels", text=("click 1 2\n",), fail=None, after=0):
        self.name, self.coordinate_space = name, space
        self.text, self.fail, self.after = text, fail, after
        self.calls = 0
        self.closed = False

    async def stream(self, messages, *, images=(), tools=(), max_tokens=800):
        self.calls += 1
        try:
            for i, t in enumerate(self.text):
                if self.fail and i == self.after:
                    raise self.fail
                yield t
            if self.fail and self.after >= len(self.text):
                raise self.fail
        finally:
            self.closed = True


def auto(*members, now=None):
    clock = now or (lambda: 0.0)
    return AutoProvider({m.name: (lambda m=m: m) for m in members}, clock=clock)


def collect(p):
    async def go():
        return "".join([d async for d in p.stream(MSGS)])

    return asyncio.run(go())


@pytest.mark.parametrize(
    "task,kind",
    [
        ("open Safari", "quick"),
        ("scroll down", "quick"),
        ("open Terminal", "quick"),
        ("open Xcode", "quick"),
        ("open Cursor", "quick"),
        ("open Mail", "quick"),
        ("switch to the Notes app", "quick"),
        ("find the bug in main.py", "code"),
        ("open Terminal and run the tests", "code"),
        ("commit my changes and push the branch in the terminal", "code"),
        ("fix the failing test in VS Code", "code"),
        ("reply to Dana's email saying I'll be late", "write"),
        ("summarize this page", "write"),
        ("find a cheap flight to Lisbon for next Friday and compare the prices", "general"),
        ("", "general"),
    ],
)
def test_task_kind(task, kind):
    assert task_kind(task) == kind


def test_each_kind_goes_to_its_preferred_vendor():
    p = auto(
        Scripted("anthropic:claude-haiku-5-5"),
        Scripted("chatgpt:default"),
        Scripted("gemini:gemini-3.1-flash-lite", space="norm1000"),
    )
    assert p.route("open Safari") == "gemini:gemini-3.1-flash-lite"
    assert p.coordinate_space == "norm1000"
    assert p.route("run the tests in the terminal") == "chatgpt:default"
    assert p.route("draft an email to the team") == "anthropic:claude-haiku-5-5"
    assert p.route("plan my weekend trip") == "anthropic:claude-haiku-5-5"
    assert p.name == "auto:anthropic:claude-haiku-5-5"
    assert p.coordinate_space == "pixels"


def test_a_missing_vendor_falls_to_the_next_preference():
    p = auto(Scripted("anthropic:claude-haiku-5-5"), Scripted("openai:gpt-6-luna"))
    assert p.route("open Safari") == "openai:gpt-6-luna"
    assert p.route("write a poem") == "anthropic:claude-haiku-5-5"


def test_failure_before_any_text_falls_back_and_cools_down():
    t = [0.0]
    claude = Scripted("anthropic:claude-haiku-5-5", fail=ProviderError("HTTP 429"))
    gpt = Scripted("openai:gpt-6-luna", text=("press cmd+t\n",))
    p = auto(claude, gpt, now=lambda: t[0])
    p.route("write a note")
    assert collect(p) == "press cmd+t\n"
    assert p.name == "auto:openai:gpt-6-luna"
    # Claude sits out the next turn, then comes back.
    assert p.route("write a note") == "openai:gpt-6-luna"
    t[0] = 121.0
    assert p.route("write a note") == "anthropic:claude-haiku-5-5"


def test_fallback_stays_in_the_same_coordinate_space():
    claude = Scripted("anthropic:claude-haiku-5-5", fail=ProviderError("down"))
    gemini = Scripted("gemini:gemini-3.1-flash-lite", space="norm1000")
    p = auto(claude, gemini)
    p.route("write a note")
    with pytest.raises(RouteAgain):
        collect(p)
    assert gemini.calls == 0
    # The next turn routes to Gemini, and the prompt switches space with it.
    assert p.route("write a note") == "gemini:gemini-3.1-flash-lite"
    assert p.coordinate_space == "norm1000"


def test_when_every_member_failed_the_turn_fails():
    p = auto(Scripted("anthropic:claude-haiku-5-5", fail=ProviderError("down")))
    p.route("write a note")
    with pytest.raises(ProviderError, match="every connected model failed") as e:
        collect(p)
    assert not isinstance(e.value, RouteAgain)


def test_a_member_that_cannot_be_built_is_skipped():
    def broken():
        raise ValueError("bad base URL")

    gpt = Scripted("openai:gpt-6-luna")
    p = AutoProvider({"anthropic:claude-haiku-5-5": broken, gpt.name: lambda: gpt}, clock=lambda: 0.0)
    assert p.route("write a note") == "openai:gpt-6-luna"
    assert collect(p) == "click 1 2\n"


def test_failure_after_text_is_not_retried():
    claude = Scripted("anthropic:claude-haiku-5-5", text=("click 1 2\n", "x"), fail=ProviderError("cut"), after=1)
    gpt = Scripted("openai:gpt-6-luna")
    p = auto(claude, gpt)
    p.route("write a note")
    with pytest.raises(ProviderError, match="cut"):
        collect(p)
    assert gpt.calls == 0


def test_closing_the_stream_closes_the_member():
    claude = Scripted("anthropic:claude-haiku-5-5", text=("a", "b", "c"))
    p = auto(claude)
    p.route("hi")

    async def go():
        s = p.stream(MSGS)
        assert await s.__anext__() == "a"
        await s.aclose()

    asyncio.run(go())
    assert claude.closed


def test_create_keeps_only_connected_members(monkeypatch):
    for k in KEYS:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr("cantata.providers.chatgpt.find_codex", lambda config=None: None)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-test")
    p = get_provider("auto:", Config())
    assert p.members == ["anthropic:claude-haiku-5-5", "gemini:gemini-3.1-flash-lite"]
    p.route("open Safari")
    assert p.name == "auto:gemini:gemini-3.1-flash-lite"


def test_create_with_codex_includes_the_chatgpt_plan(monkeypatch):
    for k in KEYS:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr("cantata.providers.chatgpt.find_codex", lambda config=None: "/usr/local/bin/codex")
    p = get_provider("auto:", Config())
    assert p.members == ["chatgpt:"]


def test_create_with_nothing_connected_says_what_to_do(monkeypatch):
    for k in KEYS:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr("cantata.providers.chatgpt.find_codex", lambda config=None: None)
    with pytest.raises(ValueError, match="no model is connected"):
        get_provider("auto:", Config())


def test_spec_can_name_members_but_not_scripted_or_nested_ones(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    p = get_provider("auto:openai:gpt-6-luna,auto:,fake:demo", Config())
    assert p.members == ["openai:gpt-6-luna"]


def test_brain_redoes_the_turn_in_the_next_models_space():
    """Claude (pixels) fails before writing; the brain routes again, rebuilds
    the prompt for Gemini's 0-1000 grid and the click lands where Gemini meant."""
    from cantata.act.executor import Executor
    from cantata.act.quartz import DryRunBackend
    from cantata.brain import Brain, BrainConfig
    from cantata.capture.ring import FrameRing
    from cantata.clock import SessionClock
    from cantata.decide.fake import FakeDecider
    from cantata.providers.fake import FakeProvider
    from cantata.safety.gate import SafetyGate
    from cantata.safety.killswitch import KillSwitch
    from cantata.types import DisplayGeometry, Frame

    class Down(FakeProvider):
        async def stream(self, messages, **kw):
            self.calls.append({"messages": messages})
            raise ProviderError("HTTP 529")
            yield ""

    claude = Down("claude")
    claude.name, claude.coordinate_space = "anthropic:claude-haiku-5-5", "pixels"
    gemini = FakeProvider("gemini", script='click 500 500\ndone "ok"\n')
    gemini.name, gemini.coordinate_space = "gemini:gemini-3.1-flash-lite", "norm1000"
    p = AutoProvider({claude.name: lambda: claude, gemini.name: lambda: gemini}, clock=lambda: 0.0)

    clock, ring, backend, ks = SessionClock(), FrameRing(), DryRunBackend(), KillSwitch()
    ring.push(Frame(b"\xff\xd8jpeg", 1280, 831, clock.now(), display=DisplayGeometry(1, 0, 0, 1512, 982, 2.0)))
    decider = FakeDecider({"risk": 0, "step_done": 0.9})
    brain = Brain(
        provider=p,
        decider=decider,
        ring=ring,
        executor=Executor(backend, clock, ks),
        gate=SafetyGate(decider),
        clock=clock,
        killswitch=ks,
        config=BrainConfig(max_turns=2),
        printer=lambda msg: None,
    )
    result = asyncio.run(brain.run("plan my weekend"))
    assert result.status == "done", result.error
    assert len(claude.calls) == 1 and len(gemini.calls) == 1
    assert brain.space == "norm1000"
    assert "1000" in gemini.calls[0]["messages"][0].content
    down = next(e for e in backend.posted if e.kind == "mouse_down")
    assert (round(down.x), round(down.y)) == (757, 491)  # the middle of the 1512x982 display, not (591, 591)
