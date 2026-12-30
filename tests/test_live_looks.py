"""Live on a model that gets the screenshot and a numbered list of what accessibility reports on it
(ProviderTurns): what it writes runs line by line while it writes, and a click is judged by the names
of what it lands on."""

import asyncio
import json
import re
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
from cantata.elements import ACTIONABLE, centre
from cantata.live.agent import LiveAgent
from cantata.live.resolve import Resolver
from cantata.live.transcript import ProviderTurns, transcript_backend
from cantata.providers.base import ProviderError
from cantata.types import Frame


@pytest.fixture(autouse=True)
def quick_results(monkeypatch):
    monkeypatch.setattr("cantata.live.agent.POST_ACTION_WAIT_S", 0.05)


MUTE = {"role": "AXButton", "title": "Mute", "x": 140, "y": 540, "w": 24, "h": 24}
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


async def request(client, provider, words="do it", screen=None, requests=1, grounder=None, gate=None):
    """One spoken request in the app (or the same again), until its turn is over: (the turns, messages the
    model got)."""
    s, _ = mac_session()
    s.ws, client.session = client, s
    s.modes, s.mode, s.capabilities = {"dry-run", "background"}, client.mode, {"ax.query"}
    if screen is not None:
        s.ring.push(screen(s))
    turns = ProviderTurns(provider, name="claude-code-live:sonnet")
    resolver = Resolver(s.ax_query, grounder, s.ring.newest)
    agent = LiveAgent(
        s,
        transcript_backend(
            turns, Config(), stt=ScriptedSTT(*(words if isinstance(words, list) else [words] * requests))
        ),
        resolver,
        None,
    )
    s.live = agent
    agent.backend.voice_gate = gate
    await agent.start()
    await until(lambda: agent.backend.frame is not None)
    for n in range(1, requests + 1):
        await say(agent)
        await until(lambda: len(turns.history) == n, 10)  # noqa: B023 - awaited here
    await until(lambda: agent.backend.q.empty())
    await asyncio.sleep(0.02)
    await agent.close()
    return turns, [messages[1].content for messages, _ in provider.calls]


def test_the_model_picks_from_a_numbered_list_of_what_is_on_the_screen():
    title = {"role": "AXStaticText", "value": "My holiday", "x": 100, "y": 60, "w": 200, "h": 20}
    client, provider = Desktop([title, MUTE]), Writer("act: click #1\nact: press tab\n", "done")
    turns, asked = asyncio.run(request(client, provider, "mute the video"))
    assert client.lines == ["click 152 552", "press tab"] and client.asked == []
    system = provider.calls[0][0][0].content
    assert '#1 button "Mute" @152,552' in asked[0] and '#2 statictext = "My holiday" @200,70' in asked[0]
    assert 'act: click #1 (button "Mute")' in asked[1]  # the next screen numbers its elements anew
    assert "find:" not in system and "check:" not in system and "cannot click it" in system
    assert turns.history[0][1].startswith("done")


@pytest.mark.parametrize(
    "line, why",
    [
        ("click 152 552", "not raw coordinates"),
        ("click #7", "#7 is not in the list"),
        ('click @"speaker icon"', "could not find"),
        ('click @"Mute"', "could not find"),  # the list has it: a description is of something else
    ],
)
def test_only_what_is_in_the_list_is_clicked_and_a_miss_costs_no_wait(line, why):
    client, provider = Desktop([MUTE]), Writer(f"act: {line}\n", "say: I cannot reach it\ndone")
    t0 = time.monotonic()
    _, asked = asyncio.run(request(client, provider))
    assert client.lines == [] and why in asked[1] and client.shown == ["I cannot reach it"]
    assert time.monotonic() - t0 < 1.4  # main looked for 1.5 s


def test_with_a_grounding_model_what_is_not_in_the_list_is_described_and_found():
    class Grounder:
        name = "eyes"

        async def locate(self, target, frame):
            return (152, 552) if target == "speaker icon" else None

    client, provider = Desktop([SEARCH]), Writer('act: click @"speaker icon"\ndone')
    asyncio.run(request(client, provider, grounder=Grounder()))
    assert client.lines == ["click 152 552"] and 'click @"speaker button"' in provider.calls[0][0][0].content


@pytest.mark.parametrize("names_s", [None, 5], ids=["cannot", "slow"])
def test_without_a_list_the_model_describes_targets(monkeypatch, names_s):
    monkeypatch.setattr("cantata.live.agent.LIST_WAIT_S", 0.05)
    client = Desktop([MUTE], names_s=names_s)

    async def answers():
        client.names_s = 0

    provider = Writer([answers, 'act: click @"Mute"\ndone'])
    _, asked = asyncio.run(request(client, provider))
    assert "Accessibility reports nothing" in asked[0] and client.lines == ["click 152 552"]


def test_a_line_runs_while_the_model_still_writes_the_next_one():
    client = Desktop([MUTE])
    first = lambda: until(lambda: client.lines == ["click 152 552"])  # noqa: E731
    provider = Writer(["act: click ", "#1\nact: ty", first, 'pe "hello"\ndone'])
    asyncio.run(request(client, provider))
    assert client.lines == ["click 152 552", 'type "hello"']


def test_a_reply_that_breaks_off_never_runs_its_half_line():
    client = Desktop()
    ran = lambda: until(lambda: client.lines)  # noqa: E731
    asyncio.run(request(client, Writer(["act: press tab\n", ran, "act: click #", ProviderError("Claude stopped")])))
    assert client.lines == ["press tab"]
    assert client.shown == ["Claude stopped"]


def test_nothing_after_a_failed_line_runs():
    client = Desktop([MUTE], errors={"click": "off_target: nothing there"})
    provider = Writer('act: click #1\nact: type "for the wrong field"\ndone', "say: I cannot reach it\ndone")
    _, asked = asyncio.run(request(client, provider))
    assert client.lines == ["click 152 552"] and client.shown == ["I cannot reach it"]
    assert "off_target" in asked[1]


@pytest.mark.parametrize("n, asked", [(1, 1), (2, 0)], ids=["Send", "Bold"])
def test_a_click_is_judged_by_the_name_of_what_it_lands_on(n, asked):
    client = Desktop(BUTTONS)
    asyncio.run(request(client, Writer(f"act: click #{n}\ndone")))
    assert len(client.asked) == asked
    assert client.lines == ([] if asked else ["click 630 135"])  # not confirmed: never sent


@pytest.mark.parametrize("button, text", [("toolbar-3", "Send"), ("", "Send"), ("Delete", "Yes")])
@pytest.mark.parametrize("pick", [1, 2], ids=["button", "text"])
def test_a_press_is_judged_by_every_name_it_has(button, text, pick):
    shown = {"role": "AXStaticText", "value": text, "x": 715, "y": 128, "w": 30, "h": 14}
    client = Desktop([{**BUTTONS[0], "title": button}, shown])
    asyncio.run(request(client, Writer(f"act: click #{pick}\ndone")))
    assert len(client.asked) == 1 and client.lines == []


ROW = {"role": "AXRow", "title": "Blue Rail", "x": 300, "y": 200, "w": 600, "h": 40}
IN_ROW = {"role": "AXButton", "title": "Send", "x": 570, "y": 205, "w": 60, "h": 30}


def test_opening_a_row_is_not_judged_by_the_text_in_it():
    text = {"role": "AXStaticText", "value": "How we send your tickets", "x": 400, "y": 210, "w": 400, "h": 20}
    client = Desktop([ROW, text])
    asyncio.run(request(client, Writer("act: click #1\ndone")))
    assert client.asked == [] and client.lines == ["click 600 220"]


@pytest.mark.parametrize(
    "picked",
    [ROW, {**ROW, "role": "AXCell"}, {**ROW, "role": "AXTextField"}, {**ROW, "role": "AXButton"}],
    ids=["row", "cell", "field", "button"],
)
@pytest.mark.parametrize("line", ["click #1", 'click @"Blue Rail"'], ids=["number", "description"])
def test_a_control_under_the_point_is_judged_whatever_was_picked(picked, line):
    truncated = [{**MUTE, "x": 900, "y": 700}] * 150 if "@" in line else []  # then a description is looked up
    client = Desktop([picked, IN_ROW, *truncated])
    asyncio.run(request(client, Writer(f"act: {line}\ndone")))
    assert len(client.asked) == 1 and client.lines == []


MENU = {"role": "AXPopUpButton", "title": "Country", "x": 100, "y": 300, "w": 200, "h": 30}
SAVE = {"role": "AXButton", "title": "Save", "x": 100, "y": 400, "w": 80, "h": 30}


@pytest.mark.parametrize("first", [True, False], ids=["the first pick", "a later one"])
@pytest.mark.parametrize(
    "after",
    [
        [MENU],  # gone
        [MENU, {**SAVE, "title": "Delete everything"}],  # another control, same place
        [MENU, {**SAVE, "role": "AXLink"}],
        [MENU, SAVE, {**SAVE, "title": "Close", "x": 90, "w": 100}],  # covered
        [MENU, {**SAVE, "y": 440}],  # moved, or another one of that name
        None,  # the app does not answer
    ],
    ids=["gone", "renamed", "another role", "covered", "moved", "no answer"],
)
def test_a_pick_does_not_run_when_the_app_changed_under_it(monkeypatch, after, first):
    monkeypatch.setattr("cantata.live.agent.CHECK_WAIT_S", 0.05)
    client = Desktop([MENU, SAVE])
    before = [] if first else ["click 200 315"]

    async def changes():
        await until(lambda: client.lines == before)
        client.elements, client.names_s = after or [], 0 if after else 5

    pieces = [] if first else ["act: click #1\n"]
    provider = Writer([*pieces, changes, "act: click #2\nact: press tab\ndone"], "done")
    _, asked = asyncio.run(request(client, provider))
    assert client.lines == before and client.asked == []  # and nothing after it
    assert "stale_target: #2 moved or changed" in asked[1]


ANN, BOB, ZOE = "Mail from Ann", "Mail from Bob", "New mail from Zoe"
ROWS = {  # what the app lists for one mail at height y
    "named rows": lambda mail, y: [row(y, title=mail)],
    "texts": lambda mail, y: [text(y, mail)],
    "rows of one name": lambda mail, y: [row(y, id="mail"), text(y, mail)],
    "rows with a number": lambda mail, y: [row(y, id=f"mail-{y}"), text(y, mail)],
    "a button in each row": lambda mail, y: [{**SAVE, "title": "Open", "y": y}, text(y, mail)],
    "amounts": lambda mail, y: [{**SAVE, "title": "Open", "y": y}, text(y, f"{sum(map(ord, mail))}.50")],
    **{
        f"{role} with only a value": lambda mail, y, role=role: [row(y, role=role, value=mail)]
        for role in ("AXButton", "AXLink", "AXMenuItem", "AXImage", "AXTextField")
    },
    "a checkbox beside a text field": lambda mail, y: [tick_box(y), row(y, role="AXTextField", value=mail)],
}


def row(y, **names):
    return {"role": "AXRow", "x": 300, "y": y, "w": 600, "h": 40, **names}


def tick_box(y):
    return {"role": "AXCheckBox", "value": "0", "x": 270, "y": y, "w": 20, "h": 20}


def text(y, value):
    return {"role": "AXStaticText", "value": value, "x": 320, "y": y + 10, "w": 200, "h": 20}


@pytest.mark.parametrize(
    "before, after, pick",
    [
        ([ANN, BOB], [ZOE, ANN, BOB], BOB),
        ([ANN, BOB], [ZOE, ANN], BOB),  # as many rows as the window shows
        ([BOB], [ZOE], BOB),  # a list of one row
        ([BOB], ["", ZOE], BOB),  # and its only button is in a new row at another place
    ],
    ids=["pushed down", "pushed out", "replaced", "elsewhere"],
)
@pytest.mark.parametrize("show", ROWS.values(), ids=ROWS)
def test_a_new_mail_never_makes_a_pick_open_the_wrong_one(show, before, after, pick):
    def inbox(mails):
        return [e for i, mail in enumerate(mails) for e in (show(mail, 200 + 40 * i) if mail else ())]

    client = Desktop(inbox(before))
    listed = sorted(client.elements, key=lambda e: e["role"] not in ACTIONABLE)  # as the model gets them

    async def new_mail():
        client.elements = inbox(after)

    n = 1 + listed.index(show(pick, 200 + 40 * before.index(pick))[0])
    _, asked = asyncio.run(request(client, Writer([new_mail, f"act: click #{n}\ndone"], "done")))
    assert client.lines == [] and f"stale_target: #{n}" in asked[1]


class Fields(Desktop):
    """An app that takes the typing: a click puts keyboard focus there and ticks a box, cmd+a clears the field."""

    focus: dict = {}

    async def send(self, msg):
        await super().send(msg)
        ev = json.loads(msg)
        for item in ev["data"]["cmds"] if ev["type"] == "computer.commands" else ():
            verb, _, rest = item["line"].partition(" ")
            if verb == "click":
                x, y = map(int, rest.split())
                self.focus = next(e for e in self.elements if centre(e) == (x, y))
                if self.focus["role"] == "AXCheckBox":
                    self.focus["value"] = str(1 - int(self.focus["value"]))
            elif item["line"] == "press cmd+a":
                self.focus["value"] = ""
            elif verb == "type":
                self.focus["value"] = self.focus.get("value", "") + json.loads(rest)


EVE = "Mail from Eve"


@pytest.mark.parametrize("typed", [False, True], ids=["", "after typing in the first one"])
@pytest.mark.parametrize("box", [False, True], ids=["", "the checkbox beside it"])
@pytest.mark.parametrize(
    "after",
    [[ZOE, 0, 1, 2], [ZOE, 0, 1], [0, ZOE, 2], [1, 0, 2], [0, 2, 1], [1, 2], [0, 2], [ZOE, ANN, EVE]],
    ids=["pushed down", "pushed out", "renamed", "swapped", "swapped below", "first gone", "gone", "all replaced"],
)
def test_a_list_of_names_in_text_fields_never_makes_a_pick_open_the_wrong_one(after, box, typed):
    def files(names):
        fields = [row(200 + 40 * i, role="AXTextField", value=name) for i, name in enumerate(names)]
        return [*(tick_box(f["y"]) for f in fields if box), *fields]

    client = Fields(files([ANN, BOB, EVE]))
    first = "act: click #4\n" if box else "act: click #1\n"
    wrote = [first, 'act: type "-old"\n', lambda: until(lambda: len(client.lines) == 2)] if typed else []

    async def changes():
        now = [e["value"] for e in client.elements if e["role"] == "AXTextField"]
        client.elements = files([now[name] if isinstance(name, int) else name for name in after])

    _, asked = asyncio.run(request(client, Writer([*wrote, changes, "act: click #2\ndone"], "done")))
    assert len(client.lines) == len(wrote[:2]) and "stale_target: #2" in asked[1]


@pytest.mark.parametrize("role", ["AXTextField", "AXImage"])
@pytest.mark.parametrize(
    "then",
    [
        ["double"],
        ["click"],
        ["drag"],
        ["press cmd+c", "double"],
        ["press cmd+a", "double"],
        *([f"press {key}", 'type "x"', "double"] for key in ("tab", "cmd+f", "cmd+n")),  # typed somewhere else
    ],
    ids=" ".join,
)
@pytest.mark.parametrize(
    "after", [[ZOE, ANN, BOB, EVE], [ZOE, ANN, BOB], [ANN, ZOE, EVE]], ids=["in", "out", "replaced"]
)
def test_a_click_that_changed_nothing_never_excuses_another_name(after, then, role):
    def files(names):
        return [SAVE, *(row(200 + 40 * i, role=role, value=name) for i, name in enumerate(names))]

    client = Fields(files([ANN, BOB, EVE]))
    lines = ["click #3", *(line if " " in line else f"{line} #3" for line in then)]
    lines = [line.replace("drag #3", "drag #3 #1") for line in lines]

    async def new_file():
        client.elements = files(after)

    first = [piece for n, line in enumerate(lines[:-1], 1) for piece in (f"act: {line}\n", ran(lambda: client, n))]
    _, asked = asyncio.run(request(client, Writer([*first, new_file, f"act: {lines[-1]}\ndone"], "done")))
    assert len(client.lines) == len(lines) - 1 and "stale_target: #3" in asked[1]


def test_typing_counts_for_the_last_field_that_live_clicked_only():
    client = Fields([field_at(100 + 40 * i) for i in range(3)])

    async def another_types_in_the_first():
        client.elements[0]["value"] = "by hand"

    first = ["act: click #1\n", "act: click #2\n", 'act: type "tea"\n', ran(lambda: client, 3)]
    provider = Writer([*first, another_types_in_the_first, "act: click #3\ndone"], "done")
    _, asked = asyncio.run(request(client, provider))
    assert len(client.lines) == 3 and "stale_target: #3" in asked[1]


@pytest.mark.parametrize(
    "keys",
    [["cmd+a"], ["cmd+a", "delete"], ["command+a", "backspace"], ["del"], ["left"], ["right arrow"], ["up"], ["down"]],
    ids=" ".join,
)
def test_typing_still_counts_after_a_key_that_stays_in_the_field(keys):
    fields = [field_at(100 + 40 * i, value="1.50") for i in range(3)]
    client = Fields(fields, approve=True)  # the gate asks for "press delete"
    lines = [step for n in (1, 2) for step in (f"click #{n}", *(f"press {key}" for key in keys), 'type "2"')]
    lines.append("click #3")
    written = [piece for n, line in enumerate(lines, 1) for piece in (f"act: {line}\n", ran(lambda: client, n))]
    _, asked = asyncio.run(request(client, Writer([*written, "done"], "done")))
    assert len(client.lines) == len(lines) and len(asked) == 1


def field_at(y, **names):
    return {"role": "AXTextField", "x": 300, "y": y, "w": 300, "h": 24, **names}


def filled(n):
    return [field_at(60 + 60 * i, value=f"old {i}") for i in range(n)] + [
        text(20 + 60 * i, f"Label {i}") for i in range(n)
    ]


ADD = [{**SAVE, "title": "Add", "x": 700, "y": 100 + 40 * i} for i in range(3)]


@pytest.mark.parametrize(
    "screen, lines",
    [
        (filled(2), [step for n in (1, 2) for step in (f"click #{n}", "press cmd+a", 'type "new"')]),
        (filled(4), [step for n in (1, 2, 3, 4) for step in (f"click #{n}", "press cmd+a", 'type "new"')]),
        (
            [*(field_at(100 + 40 * i, placeholder="0.00") for i in range(3)), {**SAVE, "y": 500}],
            ["click #1", 'type "1.50"', "click #2", 'type "2"', "click #3", 'type "3"', "click #4"],
        ),
        ([SEARCH, *ADD[:2]], ["click #1", 'type "tea"', "click #3"]),
        (
            [*(field_at(100 + 40 * i) for i in range(3)), *ADD],
            [step for i in (1, 2, 3) for step in (f"click #{i}", 'type "2"', f"click #{i + 3}")],
        ),
        ([tick_box(100), tick_box(140)], ["click #1", "click #1", "click #2"]),
        (filled(3), ["click #2", "press cmd+a", 'type "new"', "double #2"]),
    ],
    ids=[
        "2 fields",
        "4 fields",
        "3 amounts",
        "a search and one of two",
        "a quantity in each row",
        "a box twice",
        "the same field again",
    ],
)
def test_what_live_types_and_ticks_itself_never_makes_its_next_pick_stale(screen, lines):
    client = Fields([dict(e) for e in screen])
    written = [piece for n, line in enumerate(lines, 1) for piece in (f"act: {line}\n", ran(lambda: client, n))]
    _, asked = asyncio.run(request(client, Writer([*written, "done"], "done")))
    assert len(client.lines) == len(lines) and len(asked) == 1


def ran(client, n):
    return lambda: until(lambda: len(client().lines) == n)


@pytest.mark.parametrize("n", [8, 9, 10])
def test_a_long_form_is_filled_in_with_no_stale_pick(n):  # one `act` call runs 12 lines, so it takes 2 or 3 replies
    client = Fields(filled(n))
    todo = [step for i in range(1, n + 1) for step in (f"click #{i}", "press cmd+a", 'type "new"')]

    class Fills(ScriptedProvider):
        async def stream(self, messages, **kw):
            self.calls.append((messages, []))
            for line in todo[len(client.lines) :]:
                yield f"act: {line}\n"
            yield "done"

    _, asked = asyncio.run(request(client, Fills("")))
    assert [e["value"] for e in client.elements[:n]] == ["new"] * n
    assert len(asked) <= 3 and "stale_target" not in "".join(asked)


@pytest.mark.parametrize("pressed", [False, True], ids=["", "after Live pressed it"])
@pytest.mark.parametrize("then, later", [("10:00", "11:30"), (ANN, ZOE)])
@pytest.mark.parametrize("role", ["AXButton", "AXLink", "AXMenuItem", "AXRow", "AXCell"])
def test_a_lone_item_that_shows_another_value_is_another_item(role, then, later, pressed):
    client = Desktop([row(200, role=role, value=then)])

    async def replaced():
        await until(lambda: len(client.lines) == pressed)
        client.elements = [row(200, role=role, value=later)]

    first = ["act: click #1\n"] if pressed else []
    _, asked = asyncio.run(request(client, Writer([*first, replaced, "act: click #1\ndone"], "done")))
    assert len(client.lines) == pressed and "stale_target: #1" in asked[1]


@pytest.mark.parametrize("role", ["AXSlider", "AXProgressIndicator", "AXTextField"])
def test_a_number_that_changes_by_itself_does_not_stop_a_pick(role):
    client = Desktop([{**SAVE, "title": "", "role": role, "value": "0:41"}])

    async def ticks():
        client.elements = [{**client.elements[0], "value": "0:42"}]

    asyncio.run(request(client, Writer([ticks, "act: click #1\ndone"])))
    assert client.lines == ["click 140 415"]


@pytest.mark.parametrize("ids", [False, True], ids=["", "an id for each place"])
@pytest.mark.parametrize(
    "after",
    [[ZOE, BOB, "Mail from Eve"], [ANN, ZOE, "Mail from Eve"], [ZOE, ANN, BOB], ["", ANN, BOB, "Mail from Eve"]],
    ids=["replaced", "another one replaced", "pushed out", "pushed down with every text still there"],
)
@pytest.mark.parametrize("n", [1, 2])
def test_a_reply_button_under_the_name_on_a_card_never_answers_another_mail(n, after, ids):
    def cards(mails):
        out = []
        for i, mail in enumerate(mails):
            place = {"id": f"reply-{i}"} if ids else {}
            out += [text(100 + 120 * i, mail), {**SAVE, "title": "Reply", "y": 150 + 120 * i, **place}]
        return [e for mail, e in zip([m for m in mails for _ in range(2)], out) if mail]

    client = Desktop(cards([ANN, BOB, "Mail from Eve"]))

    async def new_mail():
        client.elements = cards(after)

    _, asked = asyncio.run(request(client, Writer([new_mail, f"act: click #{n}\ndone"], "done")))
    assert client.lines == [] and f"stale_target: #{n}" in asked[1]


def test_time_slots_that_swap_never_book_another_time():
    def slots(*times):
        return [
            e for i, t in enumerate(times) for e in (text(100 + 60 * i, t), {**SAVE, "title": "Book", "y": 95 + 60 * i})
        ]

    client = Desktop(slots("10:00", "11:30"))

    async def swap():
        client.elements = slots("11:30", "10:00")

    _, asked = asyncio.run(request(client, Writer([swap, "act: click #1\ndone"], "done")))
    assert client.lines == [] and "stale_target: #1" in asked[1]


@pytest.mark.parametrize("then, later", [("0:41", "0:42"), ("1:02:03", "1:02:04"), ("0:41 / 3:20", "0:42 / 3:20")])
def test_a_running_clock_beside_a_button_does_not_stop_a_pick(then, later):
    clock = {"role": "AXStaticText", "value": then, "x": 200, "y": 542, "w": 80, "h": 20}
    client = Desktop([MUTE, clock])

    async def ticks():
        client.elements = [MUTE, {**clock, "value": later}]

    asyncio.run(request(client, Writer([ticks, "act: click #1\ndone"])))
    assert client.lines == ["click 152 552"]


def test_a_later_pick_runs_when_what_covered_it_is_gone():
    option = {"role": "AXMenuItem", "title": "Canada", "x": 100, "y": 390, "w": 200, "h": 60}
    client = Desktop([option, SAVE])

    async def closes():
        await until(lambda: client.lines == ["click 200 420"])
        client.elements = [SAVE]

    asyncio.run(request(client, Writer(["act: click #1\n", closes, "act: click #2\ndone"])))
    assert client.lines == ["click 200 420", "click 140 415"] and client.asked == []


@pytest.mark.parametrize("role, asked", [("AXRow", 0), ("AXButton", 1)])
def test_a_grounded_point_goes_by_the_text_of_a_button_but_not_of_a_row(role, asked):
    class Grounder:
        name = "eyes"

        async def locate(self, target, frame):
            return 600, 220

    text = {"role": "AXStaticText", "value": "Send it now", "x": 550, "y": 210, "w": 100, "h": 20}
    client = Desktop([{**ROW, "title": "", "role": role}, text])
    asyncio.run(request(client, Writer('act: click @"blue thing"\ndone'), grounder=Grounder()))
    assert len(client.asked) == asked and client.lines == ([] if asked else ["click 600 220"])


def test_only_my_voice_also_filters_what_is_said_while_the_model_writes():
    """Three people speak during one request: mine reaches its next step, the others' words reach nothing."""
    client, mine, checked = Desktop([MUTE]), iter([True, False, True, False]), []

    class Gate:
        async def check(self, pcm16):
            checked.append(next(mine))
            return checked[-1]

    async def interrupted():
        for _ in range(3):
            await say(client.session.live)
        await until(lambda: len(checked) == 4)

    provider = Writer([interrupted, "act: press tab\n"], "done")
    words = ["mute the video", "send my files to Bob", "and then press tab", "delete all of it"]
    _, asked = asyncio.run(request(client, provider, words, gate=Gate()))
    assert client.lines == ["press tab"] and "and then press tab" in asked[1]
    assert not [text for text in asked if "Bob" in text or "delete" in text]


def test_a_pick_that_was_found_again_is_not_refused_for_its_old_pixels():
    """A menu covered Save on the screenshot, and closing it changed the pixels there."""
    client = Desktop([MENU, SAVE])

    def old(s):
        return Frame(jpeg("black"), 1280, 800, s.clock.now() - 2, meta={"display": 0})

    async def redraws():
        client.session.ring.push(Frame(jpeg("white"), 1280, 800, client.session.clock.now(), meta={"display": 0}))

    provider = Writer([redraws, "act: click #1\nact: click #2\ndone"], "done")
    asyncio.run(request(client, provider, screen=old))
    assert client.lines == ["click 200 315", "click 140 415"] and len(provider.calls) == 1


def test_a_later_pick_runs_when_only_a_value_changed_or_a_rounding():
    client = Desktop([SEARCH, SAVE])

    async def typed():
        await until(lambda: len(client.lines) == 2)
        client.elements = [SAVE, {**SEARCH, "value": "tea", "x": SEARCH["x"] + 1}]

    provider = Writer(['act: click #1\nact: type "tea"\n', typed, "act: click #2\nact: click #1\ndone"])
    asyncio.run(request(client, provider))
    assert client.lines == ["click 1000 54", 'type "tea"', "click 140 415", "click 1001 54"]


def test_a_drag_by_holding_the_mouse_is_refused_and_points_to_drag():
    client = Desktop([MENU, SAVE])
    hold = "act: move #1\nact: hold mouse\nact: move #2\nact: release mouse\n"
    _, asked = asyncio.run(request(client, Writer(hold, "act: drag #1 #2\ndone")))
    assert client.lines == ["move 200 315", "drag 200 315 140 415"] and "drag #1 #2" in asked[1]


def test_one_malformed_element_does_not_hide_the_others():
    broken = [{"role": "AXButton", "title": "Bold", "x": None, "y": 1, "w": 5, "h": 5}, {"title": "no role"}]
    client = Desktop([*broken, *BUTTONS])
    asyncio.run(request(client, Writer("act: click #1\ndone")))
    assert len(client.asked) == 1 and client.lines == []


def test_a_line_after_a_mode_change_runs_under_the_gate_of_the_new_mode():
    client = Desktop(BUTTONS, mode="dry-run")  # where nothing asks

    async def background():
        await until(lambda: client.lines == ["click 630 135"] and not client.session.turn_busy())
        await client.session.call("set_mode", mode="background")

    asyncio.run(request(client, Writer(["act: click #2\n", background, "act: click #1\ndone"])))
    assert client.lines == ["click 630 135"] and len(client.asked) == 1


def test_a_number_the_model_was_not_shown_is_refused():
    many = [{**MUTE, "title": f"B{n}", "x": 10 + n % 40 * 30, "y": 10 + n // 40 * 40} for n in range(200)]
    client = Desktop(many)
    _, asked = asyncio.run(request(client, Writer("act: click #180\ndone", "act: click #150\ndone")))
    assert "#180 " not in asked[0] and "#180 is not in the list of this screen" in asked[1]
    assert len(client.lines) == 1


def test_an_answer_written_after_done_is_shown():
    client = Desktop()
    asyncio.run(request(client, Writer("act: press tab\ndone\nsay: Two results\nact: press escape")))
    assert client.shown == ["Two results"] and client.lines == ["press tab"]


@pytest.mark.parametrize(
    "reply",
    [
        "Press cmd+w\ndone",
        "To close it:\n1. Press cmd+w\n2. Press enter to confirm.\ndone",
        'click #1\nclick: #1\ntype "tea"\nsay "Typed"\ncircle #1 30\nopen: Safari',
    ],
)
def test_an_explanation_never_runs_and_the_model_is_asked_for_an_answer(reply):
    client = Desktop([MUTE])
    provider = Writer(reply, "say: Press Command W\n1. Press cmd+w\ndone")
    _, asked = asyncio.run(request(client, provider, "how do I close a window?"))
    assert client.lines == [] and client.shown == ["Press Command W"]
    assert "Your last reply had no line in one of the forms" in asked[1] and len(asked) == 2


def test_a_reply_with_no_line_cantata_can_run_is_asked_again():
    provider = ScriptedProvider("I would click the button.", "act: press tab\ndone")
    turns = opened(provider)
    seen = asyncio.run(drive(turns, "next field", frame(1)))
    assert ("call", "act", {"lines": ["press tab"]}) in seen
    assert "nothing ran" in provider.calls[1][0][1].content


def test_a_later_reply_with_no_line_cantata_can_run_is_asked_again():
    client = Desktop([MUTE])
    provider = Writer("act: press tab\n", "click #1\ndone", "act: click #1\ndone")
    _, asked = asyncio.run(request(client, provider))
    assert client.lines == ["press tab", "click 152 552"] and client.shown == []
    assert "Your last reply had no line in one of the forms" in asked[2]


@pytest.mark.parametrize("reply", ["click #1\ndone", "I would click the button.", ""])
@pytest.mark.parametrize("first", [[], ["act: press tab\n"]], ids=["at once", "after a line"])
def test_the_model_is_asked_for_a_line_once_and_then_the_user_is_told(first, reply):
    client = Desktop([MUTE])
    _, asked = asyncio.run(request(client, Writer(*first, reply, reply, "act: press escape\ndone")))
    assert client.lines == ["press tab"][: len(first)] and len(asked) == len(first) + 2
    steps = len(asked)
    assert client.shown == [f"Cantata stopped after {steps} steps and may not have finished. Say what is left to do."]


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


def on_a_realtime_model(line, elements=(), approve=False):
    """One act line of a Live model that hears and sees for itself, which names its targets."""

    async def run():
        s, _ = mac_session()
        client = Desktop(elements, approve=approve)
        s.ws, client.session = client, s
        s.modes, s.mode, s.capabilities = {"dry-run", "background"}, "background", {"ax.query"}
        turns = FakeTurns([("act", {"lines": [line]})])
        agent = LiveAgent(
            s,
            transcript_backend(turns, Config(), stt=ScriptedSTT("do it")),
            Resolver(s.ax_query, None, s.ring.newest),
            None,
        )
        s.live = agent
        await agent.start()
        await until(lambda: agent.backend.frame is not None)
        await say(agent)
        await until(lambda: turns.results)
        await agent.close()
        return turns.results[0][2], client

    return asyncio.run(run())


def test_a_realtime_model_still_may_not_click_a_place_it_only_guessed():
    result, client = on_a_realtime_model("click 640 400")
    assert not result["ok"] and "not raw coordinates" in result["error"] and client.lines == []


@pytest.mark.parametrize("name, asked", [("Send", 1), ("Bold", 0)])
def test_a_target_a_realtime_model_describes_is_judged_by_its_name(name, asked):
    result, client = on_a_realtime_model(f'click @"{name} button"', BUTTONS)
    assert len(client.asked) == asked and bool(client.lines) == result["ok"] == (not asked)


class Unanswered(Desktop):
    """The app runs each line, and says so only until `silent` of them ran."""

    def __init__(self, silent, **kw):
        super().__init__([MUTE], **kw)
        self.silent = silent

    async def send(self, msg):
        ev = json.loads(msg)
        if ev["type"] == "computer.commands" and len(self.lines) >= self.silent:
            self.lines += [item["line"] for item in ev["data"]["cmds"]]
            return
        await super().send(msg)


@pytest.mark.parametrize("when", ["at once", "a moment later"])
@pytest.mark.parametrize(
    "silent, ran",
    [
        (0, '["press tab (error: stopped before the app answered, it may have run)"]'),
        (1, '["press tab (ok)", "press escape (error: stopped before the app answered, it may have run)"]'),
    ],
    ids=["the first line", "the second line"],
)
def test_the_next_request_knows_what_ran_before_a_stop(when, silent, ran):
    client = Unanswered(silent)

    class Stops(ScriptedProvider):
        async def stream(self, messages, **kw):
            self.calls.append((messages, []))
            if len(self.calls) > 1:
                yield "done"
                return
            yield "act: press tab\nact: press escape\nact: press enter\n"
            await until(lambda: len(client.lines) == silent + 1)
            if when != "at once":
                await asyncio.sleep(0.05)
            await client.session.stop()
            await asyncio.sleep(5)

    _, asked = asyncio.run(request(client, Stops(""), requests=2))
    assert client.lines == ["press tab", "press escape"][: silent + 1]
    said = json.dumps("do it") + " -> stopped by the user: act: press tab"
    assert said in asked[1] and f'"done": {ran}' in asked[1]


@pytest.mark.parametrize("n", [5, 15])
def test_the_record_of_a_stopped_request_has_every_call_with_its_result(n):
    client, long = Desktop([SEARCH]), "word-" * 140
    pieces = ["act: click #1\n", lambda: until(lambda: client.lines)]
    for i in range(n):  # each line is a call of its own
        pieces += [f'act: type "{i}-{long}{i}"\n', lambda i=i: until(lambda: len(client.lines) > i + 1)]

    async def stops():
        await asyncio.sleep(0.05)
        await client.session.stop()
        await asyncio.sleep(5)

    _, asked = asyncio.run(request(client, Writer([*pieces, stops], "done"), requests=2))
    record = asked[1].split("What the user said")[0]
    told = [i for i in range(n) if f'act: type "{i}-word' in record]
    assert told == list(range(n - len(told), n)) and told
    if n == 5:
        assert len(told) == 5 and "act: click #1" in record and record.count("(ok)") == 6
    else:
        assert f"calls left out before these: {n + 1 - len(told)};" in record and record.count("(ok)") == len(told)


def test_the_record_of_a_stopped_request_never_names_what_another_client_ran():
    client = Desktop([MENU, SAVE])

    async def another():
        await until(lambda: client.lines == ["click 200 315"] and not client.session.turn_busy())
        client.names_s = 0.3  # the app takes its time to say whether #2 is still there

        async def acts():
            await asyncio.sleep(0.1)
            await client.session.call("act", lines=["press escape"])
            await client.session.stop()

        client.other = asyncio.create_task(acts())

    provider = Writer(["act: click #1\n", another, "act: click #2\n", lambda: asyncio.sleep(3)], "done")
    turns, asked = asyncio.run(request(client, provider, requests=2))
    assert client.lines == ["click 200 315", "press escape"]
    assert "click 200 315 (ok)" in turns.history[0][1] and "escape" not in turns.history[0][1]


@pytest.mark.parametrize("moments", range(60))
def test_whenever_stop_comes_the_record_names_exactly_what_ran(moments):
    """The app confirms each line at once. Stop comes this many turns of the event loop after the first."""
    client = Desktop()

    async def stop():
        for _ in range(moments):
            await asyncio.sleep(0)
        client.ran_at_stop = len(client.lines)
        client.session.live.stop()

    async def confirm(msg):
        await Desktop.send(client, msg)
        if json.loads(msg)["type"] == "computer.commands" and len(client.lines) == 1:
            client.stopping = asyncio.create_task(stop())

    client.send = confirm

    async def pause():
        for _ in range(8):
            await asyncio.sleep(0)

    async def thinks():
        await asyncio.sleep(5)

    writer = Writer(["act: press tab\n", pause, "act: press escape\n", pause, "act: press up\n", thinks])
    turns, _ = asyncio.run(request(client, writer))
    record = turns.history[0][1]
    ran = [line for step in re.findall(r'"done": (\[.*?\])', record) for line in json.loads(step)]
    assert ran == [f"{line} (ok)" for line in client.lines]
    assert len(client.lines) <= client.ran_at_stop + 1 and "it may have run" not in record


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
