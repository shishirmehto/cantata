"""Return in Live, for a model that picks from the list of the screen and writes several lines in one reply.

Each line that presses what has keyboard focus waits until the app reports focus, over a second after a click, and
asks wherever it asks when the lines come one by one (test_live_return.py)."""

import asyncio
import json
import re
import time

import pytest
import test_live_return as base
from test_live_return import (
    COUGHS,
    ENDS,
    HARMLESS,
    MESSAGE,
    NOTE,
    acts,
    live,
)
from test_live_return import quick as quick
from test_live_transcript import ScriptedProvider, ScriptedSTT, until

from cantata.live.transcript import ProviderTurns, TranscriptLiveBackend
from cantata.server.dispatch import FOCUS_REPORT_LAG_S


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


class Late(base.Mac):
    """The app reports focus as `publishState` of ClientSession.swift does: every 0.5 s it sends what it read 0.5 s
    before, when that is new or the last report is a second old."""

    async def report(self):
        read, sent, sent_t = {}, {}, 0.0
        while True:
            if read != sent or time.monotonic() - sent_t >= 1:
                await self.session.receive(json.dumps({"type": "client.state", "data": {"held": [], "ax_focus": read}}))
                sent, sent_t = read, time.monotonic()
            read = {"role": self.focus["role"], "title": self.focus["label"], "after_cmd": self.ran or None}
            await asyncio.sleep(0.5)


@pytest.fixture(autouse=True)
def looks(monkeypatch):
    monkeypatch.setitem(base.BACKENDS, "looks", Looks)


@pytest.fixture
def late(monkeypatch):
    monkeypatch.setattr(base, "Mac", Late)
    monkeypatch.setattr(base, "until", lambda cond: until(cond, 10))
    monkeypatch.setattr("cantata.server.dispatch.FOCUS_REPORT_LAG_S", FOCUS_REPORT_LAG_S)


SEND = acts('click @"Note"', 'type "See you at five"', "press enter")
LOOK_UP = acts('click @"Search"', 'type "Lisbon trams"', "press enter")


def test_click_type_return_in_one_reply_asks_nothing_for_a_search(late):
    app = live("look up Lisbon trams", LOOK_UP, backend="looks", focus=NOTE)
    assert app.asked == [] and app.lines == ["click 250 25", 'type "Lisbon trams"', "press enter"]


def test_click_type_return_in_one_reply_asks_once_to_send(late):
    app = live("send it to Lena", SEND, backend="looks", focus=MESSAGE)
    assert app.asked == ['press enter (textarea "Note", to send, delete, pay or sign in)']
    assert app.lines == ["click 400 620", 'type "See you at five"', "press enter"]


@pytest.mark.parametrize("lines", [SEND, LOOK_UP], ids=["a note", "a search"])
def test_a_return_asks_when_the_app_does_not_say_where_focus_is(monkeypatch, lines):
    monkeypatch.setattr(base.Mac, "report", lambda app: asyncio.sleep(0))
    monkeypatch.setattr("cantata.server.dispatch.SessionBrain.FOCUS_WAIT_S", 0.1)
    app = live("look up Lisbon trams", acts(lines[0], "press enter"), backend="looks", approve=False)
    assert app.asked == ["press enter (the focused element is unknown)"] and len(app.lines) == 1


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


@pytest.mark.parametrize(
    "steps, meanwhile",
    [([RETURN, RETURN], {1: "and forward it to Sam"}), ([OPEN_NOTE, "forward it to Sam", RETURN, RETURN], {})],
    ids=["while cantata asks", "while the model writes the line"],
)
def test_a_yes_does_not_cover_what_the_user_says(steps, meanwhile):
    app = live("send it to Lena", *steps, backend="looks", focus=NOTE, meanwhile=meanwhile)
    assert app.asked == ['press enter (textarea "Note", to send, delete, pay or sign in)'] * 2
