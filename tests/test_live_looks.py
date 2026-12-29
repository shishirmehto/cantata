"""Live on a model that points at the screenshot itself (ProviderTurns): what it writes runs line by
line while it writes, as pixels of the screen it saw, through the same safety gate as every line."""

import asyncio
import json
import time

import pytest
from test_live_transcript import (
    FakeTurns,
    MacClient,
    ScriptedProvider,
    ScriptedSTT,
    drive,
    frame,
    jpeg,
    live,
    mac_session,
    opened,
    say,
    until,
)

from cantata.config import Config
from cantata.live.agent import SCREEN_TOOLS, LiveAgent
from cantata.live.resolve import Resolver
from cantata.live.transcript import ProviderTurns, transcript_backend
from cantata.providers.base import ProviderError
from cantata.types import Frame


@pytest.fixture(autouse=True)
def quick_results(monkeypatch):
    monkeypatch.setattr("cantata.live.agent.POST_ACTION_WAIT_S", 0.05)


SEARCH = {"role": "AXSearchField", "placeholder": "Search", "x": 900, "y": 40, "w": 200, "h": 28}
BUTTONS = [
    {"role": "AXButton", "title": "Send", "x": 700, "y": 120, "w": 60, "h": 30},
    {"role": "AXButton", "title": "Bold", "x": 600, "y": 120, "w": 60, "h": 30},
]


class Desktop(MacClient):
    """The app in Background mode: it answers what accessibility says, after `names_s` (None: it cannot
    say), and what the user confirms."""

    def __init__(self, elements=(), approve=False, names_s: float | None = 0, mode="background", **kw):
        super().__init__(**kw)
        self.elements = list(elements)
        self.names_s = names_s
        self.mode = mode
        self.approve = approve
        self.asked: list[str] = []

    async def send(self, msg):
        ev = json.loads(msg)
        if ev["type"] == "ax.query":
            found = None if self.names_s is None else {"elements": self.elements, "frame": [1280, 800]}
            asyncio.get_running_loop().call_later(
                self.names_s or 0, self.session.resolve, ev["data"]["query_id"], found
            )
        elif ev["type"] == "confirm.request":
            self.asked.append(ev["data"]["summary"])
            self.session.resolve(ev["data"]["confirm_id"], self.approve)
        await super().send(msg)


class Writer(ScriptedProvider):
    """Writes each reply piece by piece. A callable piece is waited for, and an exception is raised."""

    def __init__(self, *replies):
        super().__init__("")
        self.scripts = list(replies)

    async def stream(self, messages, *, images=(), tools=(), max_tokens=800):
        self.calls.append((messages, list(images)))
        pieces = self.scripts.pop(0) if self.scripts else ["done"]
        for piece in [pieces] if isinstance(pieces, str) else pieces:
            if callable(piece):
                await piece()
            elif isinstance(piece, Exception):
                raise piece
            else:
                yield piece


async def request(client, provider, words="do it", screen=None):
    """One spoken request in the app, until its turn is over: (the turns, messages the model got)."""
    s, _ = mac_session()
    s.ws, client.session = client, s
    s.modes, s.mode, s.capabilities = {"dry-run", "background"}, client.mode, {"ax.query"}
    if screen is not None:
        s.ring.push(screen(s))
    turns = ProviderTurns(provider, name="claude-code-live:sonnet")
    resolver = Resolver(s.ax_query, None, s.ring.newest)
    agent = LiveAgent(s, transcript_backend(turns, Config(), stt=ScriptedSTT(words)), resolver, None)
    s.live = agent
    await agent.start()
    await until(lambda: agent.backend.frame is not None)
    await say(agent)
    await until(lambda: turns.history, 10)
    await until(lambda: agent.backend.q.empty())
    await asyncio.sleep(0.02)
    await agent.close()
    return turns, [messages[1].content for messages, _ in provider.calls]


def test_a_control_accessibility_does_not_know_is_clicked_where_the_model_sees_it():
    client, provider = Desktop(BUTTONS), Writer("act: click 152 552\ndone")
    turns, _ = asyncio.run(request(client, provider))
    assert client.lines == ["click 152 552"] and client.asked == []
    assert len(provider.calls) == 1  # no second look at a request that is done
    assert turns.history[0][1].startswith("done")
    system = provider.calls[0][0][0].content
    assert "X Y are pixels in the screenshot" in system
    assert "find:" not in system and "check:" not in system  # it sees the screen itself


def test_a_line_runs_while_the_model_still_writes_the_next_one():
    client = Desktop()
    first = lambda: until(lambda: client.lines == ["click 10 10"])  # noqa: E731
    provider = Writer(["act: click 1", "0 10\nact: ty", first, 'pe "hello"\ndone'])
    asyncio.run(request(client, provider))
    assert client.lines == ["click 10 10", 'type "hello"']


def test_a_reply_that_breaks_off_never_runs_its_half_line():
    client = Desktop()
    ran = lambda: until(lambda: client.lines)  # noqa: E731
    asyncio.run(request(client, Writer(["act: press tab\n", ran, "act: click 40 4", ProviderError("Claude stopped")])))
    assert client.lines == ["press tab"]
    assert client.shown == ["Claude stopped"]


def test_nothing_after_a_failed_line_runs():
    client = Desktop(errors={"click": "off_target: nothing there"})
    provider = Writer('act: click 10 10\nact: type "for the wrong field"\ndone', "say: I cannot reach it\ndone")
    _, asked = asyncio.run(request(client, provider))
    assert client.lines == ["click 10 10"] and client.shown == ["I cannot reach it"]
    assert "off_target" in asked[1]


@pytest.mark.parametrize("x, asked", [(730, ["click 730 135"]), (630, [])])
def test_a_click_is_checked_by_the_name_of_what_it_lands_on(x, asked):
    client = Desktop(BUTTONS)
    asyncio.run(request(client, Writer(f"act: click {x} 135\ndone")))
    assert client.asked == asked
    assert client.lines == ([] if asked else ["click 630 135"])  # not confirmed: never sent


def test_every_click_waits_for_slow_names_and_not_only_the_first_line_of_a_screen():
    client = Desktop(BUTTONS, names_s=0.6)
    asyncio.run(request(client, Writer("act: press tab\nact: click 630 135\nact: click 730 135\ndone")))
    assert client.lines == ["press tab", "click 630 135"] and client.asked == ["click 730 135"]


@pytest.mark.parametrize(
    "words, line, asked",
    [
        ("answer her", 'click 730 135 "Send button"', True),  # what the model calls it
        ("send it to Lena", "click 730 135", True),  # the model did not say: what the user asked for
        ("write that I am late but do not send it", 'click 730 135 "message field"', False),
        ("mute the video", "click 730 135", False),
    ],
)
@pytest.mark.parametrize("names_s, elements", [(None, []), (0, []), (0, [SEARCH])], ids=["failed", "none", "no-hit"])
def test_a_click_on_something_with_no_name_asks_only_when_words_say_it_is_risky(words, line, asked, names_s, elements):
    client = Desktop(elements, names_s=names_s)
    asyncio.run(request(client, Writer(f"act: {line}\ndone"), words))
    assert (len(client.asked), client.lines) == ((1, []) if asked else (0, ["click 730 135"]))


def test_one_malformed_element_does_not_hide_the_names_of_the_others():
    broken = [{"role": "AXButton", "title": "Bold", "x": None, "y": 1, "w": 5, "h": 5}, {"title": "no role"}]
    client = Desktop([*broken, *BUTTONS])
    asyncio.run(request(client, Writer("act: click 730 135\ndone")))
    assert client.asked == ["click 730 135"] and client.lines == []


def test_a_line_after_a_mode_change_runs_under_the_gate_of_the_new_mode():
    client = Desktop(BUTTONS, mode="dry-run")  # where nothing asks

    async def background():
        await until(lambda: client.lines == ["click 630 135"] and not client.session.turn_busy())
        await client.session.call("set_mode", mode="background")

    asyncio.run(request(client, Writer(["act: click 630 135\n", background, "act: click 730 135\ndone"])))
    assert client.lines == ["click 630 135"] and client.asked == ["click 730 135"]


def test_return_asks_when_something_else_acted_since_the_request_clicked_its_field(monkeypatch):
    monkeypatch.setattr("cantata.server.dispatch.SessionBrain.FOCUS_WAIT_S", 0.05)
    client = Desktop([SEARCH, *BUTTONS])

    async def another_client_acts():
        await until(lambda: client.lines == ["click 1000 54"] and not client.session.turn_busy())
        await client.session.call("act", lines=["click 630 135"])

    asyncio.run(request(client, Writer(["act: click 1000 54\n", another_client_acts, "act: press enter\ndone"])))
    assert client.lines == ["click 1000 54", "click 630 135"] and len(client.asked) == 1


def test_return_in_a_field_the_request_just_clicked_neither_asks_nor_waits_for_a_focus_report():
    client = Desktop([SEARCH])  # its client never reports focus
    provider = Writer('act: click 1000 54\nact: type "flight receipts"\nact: press enter\ndone')
    asyncio.run(request(client, provider, "search my mail for flight receipts"))
    assert client.lines == ["click 1000 54", 'type "flight receipts"', "press enter"] and client.asked == []


def test_a_click_where_the_screen_changed_since_the_model_saw_it_does_not_run():
    client = Desktop()

    def old(s):
        return Frame(jpeg("black"), 1280, 800, s.clock.now() - 2, meta={"display": 0})

    async def changes():
        client.session.ring.push(Frame(jpeg("white"), 1280, 800, client.session.clock.now(), meta={"display": 0}))

    async def fresh():  # the app takes frames all the time: acting after a refusal waits for one
        await asyncio.sleep(0.05)
        client.session.ring.push(Frame(jpeg("white"), 1280, 800, client.session.clock.now(), meta={"display": 0}))

    async def run():
        pump = asyncio.create_task(forever(fresh))
        try:
            return await request(
                client, Writer([changes, "act: click 640 400\ndone"], "act: click 30 30\ndone"), screen=old
            )
        finally:
            pump.cancel()

    async def forever(step):
        await until(lambda: client.session is not None and client.session.live is not None and client.session.live.seen)
        while True:
            await step()

    _, asked = asyncio.run(run())
    assert client.lines == ["click 30 30"]
    assert "stale_target" in asked[1]


def test_an_answer_written_after_done_is_shown():
    client = Desktop()
    asyncio.run(request(client, Writer("act: press tab\ndone\nsay: Two results\nact: press escape")))
    assert client.shown == ["Two results"] and client.lines == ["press tab"]


def test_a_command_line_counts_without_its_act():
    provider = ScriptedProvider(
        'click 385 28 "Docs tab"\nclick: 40 50\ntype "tea"\nThe box is ready.\nsay "Typed"\ncircle 5 5 30\ndone'
    )
    turns = opened(provider)
    seen = asyncio.run(drive(turns, "order tea", frame(1)))
    assert [step for step in seen if step[0] == "call"] == [
        ("call", "act", {"lines": ['click 385 28 "Docs tab"', "click 40 50", 'type "tea"']}),
        ("call", "say", {"text": "Typed"}),
        ("call", "draw", {"lines": ["circle 5 5 30"]}),
    ]


def test_a_model_that_points_on_a_grid_is_told_so_and_acts_in_pixels():
    provider = ScriptedProvider('act: click 500 500 "Docs tab"\nact: scroll 500 250 0 300\nact: press tab\ndone')
    provider.coordinate_space = "norm1000"
    turns = ProviderTurns(provider, name="gemini-live-text:x")
    asyncio.run(turns.open("Click. X Y are pixels in the screenshot, 0 0 at its top left.", SCREEN_TOOLS))
    assert "0-1000 grid" in turns.system and "are pixels" not in turns.system
    seen = asyncio.run(drive(turns, "click it", frame(1)))
    assert seen[0] == ("call", "act", {"lines": ['click 640 400 left "Docs tab"', "scroll 640 200 0 300", "press tab"]})


def test_a_reply_with_no_line_cantata_can_run_is_asked_again():
    provider = ScriptedProvider("I would click the button.", "act: press tab\ndone")
    turns = opened(provider)
    seen = asyncio.run(drive(turns, "next field", frame(1)))
    assert ("call", "act", {"lines": ["press tab"]}) in seen
    assert "nothing ran" in provider.calls[1][0][1].content


def test_what_the_user_says_while_an_action_settles_is_in_the_next_step():
    provider = ScriptedProvider("act: press tab", "act: press escape\ndone", "done")
    turns = opened(provider)
    words = ["no, the other field"]

    async def run():
        looks = 0
        async for ev in turns.turn("next field", frame(1)):
            if ev.kind == "look":
                looks += 1
                said = words.pop() if looks == 2 else ""
                await turns.tool_result(ev.call_id, "", {"ok": True}, frame(looks), said)
            elif ev.kind == "tool_call":
                await turns.tool_result(ev.call_id, ev.name, {"ok": True}, None)

    asyncio.run(run())
    assert "Said while you worked: no, the other field" in provider.calls[1][0][1].content
    assert '"no, the other field"' in provider.calls[2][0][1].content.splitlines()[-1]  # asked before it ends


def test_the_user_is_told_when_a_request_runs_out_of_steps():
    client, provider = Desktop(), Writer(*["act: press tab\n"] * 8)
    asyncio.run(request(client, provider))
    assert len(client.lines) == 8
    assert client.shown == ["Cantata stopped after 8 steps and may not have finished. Say what is left to do."]


def test_the_user_is_told_once_when_the_model_keeps_them_waiting_and_not_while_an_action_runs(monkeypatch):
    monkeypatch.setattr("cantata.live.transcript.SLOW_S", 0.05)

    async def run(*script, hold=()):
        s, client = mac_session(hold=set(hold))
        turns = FakeTurns(list(script))
        agent = await live(s, turns, ScriptedSTT("fill in the form"))
        await say(agent)
        await until(lambda: turns.texts and (client.lines or not hold))
        client.shown.clear()  # what a slow machine told before the line ran
        await asyncio.sleep(0.3)
        shown = list(client.shown)
        await agent.close()
        return shown

    assert asyncio.run(run("wait")) == ["Still waiting for the model. Say stop to end this."]
    assert asyncio.run(run(("act", {"lines": ["press tab"]}), hold=["press tab"])) == []


def test_live_says_when_it_has_to_listen_with_a_slow_speech_model():
    async def run(why):
        s, client = mac_session()
        stt = ScriptedSTT()
        stt.slow_because = why
        agent = await live(s, FakeTurns(), stt)
        await asyncio.sleep(0.05)
        await agent.close()
        return client.shown

    why = "The speech model parakeet:v3 is not downloaded."
    assert asyncio.run(run(why)) == [f"Live listens with scripted, which takes seconds for each request. {why}"]
    assert asyncio.run(run("")) == []


def test_a_realtime_model_still_may_not_click_a_place_it_only_guessed():
    async def run():
        s, client = mac_session()
        agent = await live(s, FakeTurns([("act", {"lines": ["click 640 400"]})]), ScriptedSTT("click the thing"))
        await say(agent)
        await until(lambda: agent.backend.turns.results)
        await agent.close()
        return agent.backend.turns.results[0][2], client.lines

    result, lines = asyncio.run(run())
    assert not result["ok"] and "not raw coordinates" in result["error"] and lines == []


def test_stop_while_the_model_writes_ends_it_and_nothing_more_runs():
    client = Desktop()
    ended = []

    class Endless(ScriptedProvider):
        async def stream(self, messages, **kw):
            self.calls.append((messages, []))
            try:
                yield "act: press tab\n"
                await until(lambda: client.lines)
                await client.session.stop()
                await asyncio.sleep(5)
                yield "act: press escape\n"
            finally:
                ended.append(time.monotonic())

    turns, _ = asyncio.run(request(client, Endless("")))
    assert client.lines == ["press tab"] and ended
    assert turns.history == [
        ("do it", 'stopped by the user: act: press tab -> {"ok": true, "done": ["press tab (ok)"]}')
    ]
