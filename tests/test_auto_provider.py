import asyncio

import pytest

from cantata.config import Config
from cantata.providers import get_provider
from cantata.providers.auto import AutoProvider, RouteAgain, task_kind
from cantata.providers.base import Message, PlanLimit, ProviderError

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
    return AutoProvider({m.name: (lambda m=m: m) for m in members}, clock=clock, cool_until={})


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
        ("find a flight to Lisbon", "general"),
        ("search for cheap flights to Lisbon", "general"),
        ("move the cursor to the corner", "general"),
        ("build a playlist for my run", "general"),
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
    p = AutoProvider({"anthropic:claude-haiku-5-5": broken, gpt.name: lambda: gpt}, clock=lambda: 0.0, cool_until={})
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


def connect(monkeypatch, *, claude=False, codex=False, **keys):
    """Only these CLIs and keys exist, whatever this computer has."""
    for k in KEYS:
        monkeypatch.delenv(k, raising=False)
    for k, v in keys.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(
        "cantata.providers.claude_code.find_claude", lambda config=None: "/x/claude" if claude else None
    )
    monkeypatch.setattr("cantata.providers.chatgpt.find_codex", lambda config=None: "/x/codex" if codex else None)


def test_create_keeps_only_connected_members(monkeypatch):
    connect(monkeypatch, claude=True, GEMINI_API_KEY="AIza-test")
    p = get_provider("auto:", Config())
    assert p.members == ["claude-code:haiku", "gemini:gemini-3.1-flash-lite"]
    p.route("open Safari")
    assert p.name == "auto:gemini:gemini-3.1-flash-lite"
    p.route("plan my weekend trip")
    assert p.name == "auto:claude-code:haiku"


def test_an_anthropic_key_is_used_only_when_the_members_name_it(monkeypatch):
    connect(monkeypatch, claude=True, ANTHROPIC_API_KEY="sk-ant-test")
    assert get_provider("auto:", Config()).members == ["claude-code:haiku"]
    named = Config(auto_members=["claude-code:haiku", "anthropic:claude-haiku-5-5"])
    assert get_provider("auto:", named).members == ["claude-code:haiku", "anthropic:claude-haiku-5-5"]


def test_create_with_codex_includes_the_chatgpt_plan(monkeypatch):
    connect(monkeypatch, codex=True)
    p = get_provider("auto:", Config())
    assert p.members == ["chatgpt:"]


def test_with_nothing_connected_it_builds_and_a_task_says_what_to_do(monkeypatch):
    connect(monkeypatch)
    p = get_provider("auto:", Config())  # act and Insert typing need no planner
    p.route("open Safari")
    with pytest.raises(ProviderError, match=r"no model is connected.*claude, then /login.*codex login.*OPENAI_API_KEY"):
        collect(p)
    # What the app shows is cut at 300 characters: the advice and every member must fit.
    from cantata.server.session import failure_message

    brain, _ = _brain(get_provider("auto:", Config()))
    shown = failure_message(asyncio.run(brain.run("open Safari")))
    assert shown.startswith("Task failed") and shown.endswith("gemini:gemini-3.1-flash-lite")


def test_unknown_member_is_refused_by_name():
    with pytest.raises(ValueError, match="claude-haiku-5-5 is not a provider spec"):
        get_provider("auto:claude-haiku-5-5", Config())


def test_cooldown_outlives_one_task():
    """The app builds a new provider per task: a model that just failed still sits out."""
    shared = {}
    claude = Scripted("anthropic:claude-haiku-5-5", fail=ProviderError("HTTP 429"))
    gpt = Scripted("openai:gpt-6-luna")
    first = AutoProvider({claude.name: lambda: claude, gpt.name: lambda: gpt}, clock=lambda: 0.0, cool_until=shared)
    first.route("write a note")
    collect(first)
    second = AutoProvider({claude.name: lambda: claude, gpt.name: lambda: gpt}, clock=lambda: 10.0, cool_until=shared)
    assert second.route("write a note") == "openai:gpt-6-luna"


def test_spec_can_name_members_but_not_scripted_or_nested_ones(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    p = get_provider("auto:openai:gpt-6-luna,auto:,fake:demo", Config())
    assert p.members == ["openai:gpt-6-luna"]


def test_brain_redoes_the_turn_in_the_next_models_space():
    """Claude (pixels) fails before writing; the brain routes again, rebuilds
    the prompt for Gemini's 0-1000 grid and the click lands where Gemini meant."""
    from cantata.providers.fake import FakeProvider

    class Down(FakeProvider):
        async def stream(self, messages, **kw):
            self.calls.append({"messages": messages})
            raise ProviderError("HTTP 529")
            yield ""

    claude = Down("claude")
    claude.name, claude.coordinate_space = "anthropic:claude-haiku-5-5", "pixels"
    gemini = FakeProvider("gemini", script='click 500 500\ndone "ok"\n')
    gemini.name, gemini.coordinate_space = "gemini:gemini-3.1-flash-lite", "norm1000"
    p = AutoProvider({claude.name: lambda: claude, gemini.name: lambda: gemini}, clock=lambda: 0.0, cool_until={})

    brain, backend = _brain(p)
    result = asyncio.run(brain.run("plan my weekend"))
    assert result.status == "done", result.error
    assert len(claude.calls) == 1 and len(gemini.calls) == 1
    assert brain.space == "norm1000"
    assert "1000" in gemini.calls[0]["messages"][0].content
    down = next(e for e in backend.posted if e.kind == "mouse_down")
    assert (round(down.x), round(down.y)) == (757, 491)  # the middle of the 1512x982 display, not (591, 591)
    # Nothing had been written yet, so no "coordinates changed scale" note.
    assert not any("another scale" in m.content for m in gemini.calls[0]["messages"])


def test_a_mid_task_switch_tells_the_new_model_the_scale_changed():
    from cantata.providers.fake import FakeProvider

    class FailsSecond(FakeProvider):
        async def stream(self, messages, **kw):
            if self.calls:
                self.calls.append({"messages": messages})
                raise ProviderError("HTTP 529")
            async for d in super().stream(messages, **kw):
                yield d

    claude = FailsSecond("claude", script="click 640 415\n")
    claude.name, claude.coordinate_space = "anthropic:claude-haiku-5-5", "pixels"
    gemini = FakeProvider("gemini", script='done "ok"\n')
    gemini.name, gemini.coordinate_space = "gemini:gemini-3.1-flash-lite", "norm1000"
    p = AutoProvider({claude.name: lambda: claude, gemini.name: lambda: gemini}, clock=lambda: 0.0, cool_until={})
    brain, _ = _brain(p, max_turns=3)
    result = asyncio.run(brain.run("plan my weekend"))
    assert result.status == "done", result.error
    assert "Write every X Y in a 0-1000 grid" in gemini.calls[0]["messages"][1].content


def _brain(p, max_turns=2):
    from cantata.act.executor import Executor
    from cantata.act.quartz import DryRunBackend
    from cantata.brain import Brain, BrainConfig
    from cantata.capture.ring import FrameRing
    from cantata.clock import SessionClock
    from cantata.decide.fake import FakeDecider
    from cantata.safety.gate import SafetyGate
    from cantata.safety.killswitch import KillSwitch
    from cantata.types import DisplayGeometry, Frame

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
        config=BrainConfig(max_turns=max_turns),
        printer=lambda msg: None,
    )
    return brain, backend


def test_a_plan_at_its_limit_sits_out_far_longer_than_an_error():
    t = [0.0]
    chatgpt = Scripted("chatgpt:", fail=PlanLimit("Your ChatGPT plan has reached its usage limit"))
    claude = Scripted("claude-code:", text=("press cmd+t\n",))
    p = auto(chatgpt, claude, now=lambda: t[0])
    assert p.route("run the unit tests in the terminal") == "chatgpt:"  # code tasks prefer the ChatGPT plan
    assert collect(p) == "press cmd+t\n"  # the same turn went to Claude Code
    t[0] = 600.0  # an HTTP error would have cooled down by now; a plan limit has not
    assert p.route("run the unit tests in the terminal") == "claude-code:"
    t[0] = 1801.0
    assert p.route("run the unit tests in the terminal") == "chatgpt:"


def test_reports_the_model_the_member_says_served_the_turn():
    member = Scripted("claude-code:")
    member.served_model = "claude-haiku-5-5"
    p = auto(member)
    p.route("open Safari")
    collect(p)
    assert p.served_model == "claude-haiku-5-5"
    assert auto(Scripted("openai:gpt-6-luna")).served_model == ""


def test_when_every_model_sits_out_the_one_back_soonest_gets_the_turn():
    t = [0.0]
    chatgpt = Scripted("chatgpt:", fail=PlanLimit("Your ChatGPT plan has reached its usage limit"))
    key = Scripted("anthropic:claude-haiku-5-5", fail=ProviderError("HTTP 529"))
    shared = {}
    p = AutoProvider({chatgpt.name: lambda: chatgpt, key.name: lambda: key}, clock=lambda: t[0], cool_until=shared)
    p.route("run the unit tests in the terminal")
    with pytest.raises(ProviderError):
        collect(p)  # the plan is at its limit and the key had a bad moment: this turn fails
    key.fail = None
    t[0] = 10.0
    assert p.route("run the unit tests in the terminal") == key.name  # back in 110 s, not 1790
    assert collect(p) == "click 1 2\n" and chatgpt.calls == 1
    assert shared["chatgpt:"] == 1800.0
