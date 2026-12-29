"""Return in Live, for a model that picks from the list of the screen and writes several lines in one reply.

The app reports keyboard focus over a second after a click. A Return in a search field that was just clicked does not
wait for that. Every other one does, and asks wherever it asks when each line waits (test_live_return.py)."""

import asyncio
import re

import pytest
import test_live_return as base
from test_live_return import (
    COUGHS,
    ENDS,
    HARMLESS,
    MESSAGE,
    NOTE,
    SCREEN,
    SEARCH,
    acts,
    live,
)
from test_live_return import quick as quick
from test_live_transcript import ScriptedProvider, ScriptedSTT

from cantata.live.transcript import ProviderTurns, TranscriptLiveBackend


class Looks(TranscriptLiveBackend):
    """The transcript core with its own turns. The test is the model: each `act` call is one of its replies."""

    hears, starts_to_speak, coughs, ends = (
        base.Text.hears,
        base.Text.starts_to_speak,
        base.Text.coughs,
        base.Text.ends,
    )

    def __init__(self):
        self.inbox, self.results, self.writing = asyncio.Queue(), [], False
        self.provider = ScriptedProvider("")
        self.provider.stream = self.reply
        super().__init__(ProviderTurns(self.provider, name="claude-code-live:sonnet"), ScriptedSTT())

    async def reply(self, messages, **kw):
        if self.writing:
            self.results.append(messages)  # the model is asked again: the lines of its last reply are over
        lines = await self.inbox.get()
        self.writing = lines is not None
        listed = {name: n for n, name in re.findall(r'(#\d+) \w+ "([^"]*)"', messages[-1].content)}
        for line in lines or ["done"]:
            yield re.sub(r'@"([^"]*)"', lambda m: listed[m.group(1)], line if lines is None else f"act: {line}") + "\n"

    async def calls(self, name, args):
        await self.inbox.put(args["lines"])


class Silent(base.Mac):
    """The app never says where keyboard focus is: what a reply knows of it before the first report comes."""

    async def report(self):
        await asyncio.sleep(3600)


@pytest.fixture(autouse=True)
def looks(monkeypatch):
    monkeypatch.setitem(base.BACKENDS, "looks", Looks)


@pytest.fixture
def no_report(monkeypatch):
    monkeypatch.setattr(base, "Mac", Silent)
    monkeypatch.setattr("cantata.server.dispatch.SessionBrain.FOCUS_WAIT_S", 0.1)


SEND = acts('click @"Note"', 'type "See you at five"', "press enter")
LOOK_UP = acts('click @"Search"', 'type "Lisbon trams"', "press enter")
UNKNOWN = "press enter (the focused element is unknown)"


@pytest.mark.parametrize("said", ["look up Lisbon trams", "look up how to send a parcel"])
def test_a_search_in_one_reply_runs_before_the_app_reports_focus(no_report, said):
    app = live(said, LOOK_UP, backend="looks")
    assert app.asked == [] and app.lines == ["click 250 25", 'type "Lisbon trams"', "press enter"]


@pytest.mark.parametrize("said", ["send it to Lena", "start a new line"])
def test_a_quick_return_in_any_other_field_waits_for_the_report_and_asks_without_one(no_report, said):
    app = live(said, SEND, backend="looks", approve=False)
    assert app.asked == [UNKNOWN] and app.lines == ["click 400 620", 'type "See you at five"']


def test_send_it_to_lena_in_one_reply_asks_once():
    app = live("send it to Lena", SEND, backend="looks")
    assert app.asked == ['press enter (textarea "Note", to send, delete, pay or sign in)']
    assert app.lines == ["click 400 620", 'type "See you at five"', "press enter"]


class Stuck(base.Mac):
    """A click does not move keyboard focus."""

    async def send(self, msg):
        focus = self.focus
        await super().send(msg)
        self.focus = focus


@pytest.mark.parametrize("backend", ["looks", "text"])
@pytest.mark.parametrize("lines", [SEND, LOOK_UP], ids=["a note", "a search"])
def test_a_quick_return_asks_when_the_click_left_focus_in_a_message_field(monkeypatch, lines, backend):
    monkeypatch.setattr(base, "Mac", Stuck)
    app = live("look up Lisbon trams", lines, backend=backend, focus=MESSAGE, approve=False)
    assert app.asked == ['press enter (textarea "Message")'] and len(app.lines) == 2


def at_the_centre_of(e, **names):
    return {
        "role": "AXTextField",
        "x": e["x"] + e["w"] // 2 - 5,
        "y": e["y"] + e["h"] // 2 - 5,
        "w": 10,
        "h": 10,
        **names,
    }


@pytest.mark.parametrize(
    "screen, lines",
    [
        (SCREEN, [*LOOK_UP, 'type "hi"', "press enter"]),  # the first Return may have opened a chat
        (SCREEN, ['click @"Search"', 'type "Lena\\n"', 'type "hi"', "press enter"]),
        (SCREEN, ['click @"Search"', "press tab", "press enter"]),
        (SCREEN, ['click @"Lena Ortiz"', "press enter"]),
        (SCREEN, ['right_click @"Search"', "press enter"]),
        ([*SCREEN, at_the_centre_of(SEARCH, title="To")], ['click @"Search"', "press enter"]),
        ([*SCREEN, at_the_centre_of(SEARCH, role="AXButton", title="Go")], ['click @"Search"', "press enter"]),
    ],
    ids=[
        "a second return",
        "after a typed line break",
        "after tab",
        "a control",
        "a menu",
        "two fields",
        "a button on it",
    ],
)
def test_a_return_whose_field_is_not_sure_waits_for_the_report_and_asks_without_one(no_report, screen, lines):
    app = live("look up Lena", acts(*lines), backend="looks", screen=screen, approve=False)
    assert app.asked[-1] == UNKNOWN and len(app.asked) == 1


@pytest.mark.parametrize("said, lines", HARMLESS.values(), ids=HARMLESS)
def test_ordinary_use_runs_with_no_question(said, lines):
    said = said.replace("open", "show me")  # "open ..." is an instant command here: no model
    app = live(said, acts(*lines), backend="looks")
    assert app.asked == [] and len(app.lines) == len(lines)


OPEN_NOTE, RETURN = acts('click @"Note"'), acts("press enter")
IN_ONE = acts('click @"Note"', 'type "hi"', "press enter", 'type "bye"', "press enter")


@pytest.mark.parametrize("approve", [True, False])
@pytest.mark.parametrize(
    "steps",
    [
        ["send it to Lena", IN_ONE],
        ["send it to Lena and Sam", RETURN, RETURN],
        ["send it to Lena", ENDS, "yes, that one", IN_ONE],
        ["send it to Lena", OPEN_NOTE, ENDS, "say hi", IN_ONE],
        ["send it to Lena", acts('click @"Note"', 'type "please pay by Friday"'), ENDS, "yes", RETURN],
        ["send it to Lena", IN_ONE, ENDS, "start a new line", IN_ONE, ENDS, "and one more", IN_ONE],
        ["send it to Lena", RETURN, ENDS, "no, the other one", IN_ONE],
        ["tell Lena hi", acts('click @"Search"', 'type "Lena"', "press enter", 'click @"Message"', 'type "hi\\n"')],
        ["tick the box", acts('click @"Lena Ortiz"', "press space")],
        ["delete the draft", acts('click @"Lena Ortiz"', "press space")],
        ["start a new line", COUGHS, IN_ONE],
        ["look up how to pay", LOOK_UP, ENDS, "now pay it", IN_ONE],
        ["start a new line", base.SomebodyElse("send it to everyone"), IN_ONE],
    ],
    ids=lambda steps: str(steps[0]) + f" ({len(steps)})" if isinstance(steps, list) else str(steps),
)
def test_it_asks_what_it_asks_when_each_line_waits_for_the_report(steps, approve):
    def play(backend):
        app = live(*steps, backend=backend, focus=NOTE, approve=approve)
        return app.asked, app.lines

    assert play("looks") == play("text")
