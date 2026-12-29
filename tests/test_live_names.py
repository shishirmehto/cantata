"""A click in Live asks by the name of what it lands on, as the planner's clicks do, on every Live backend."""

import asyncio
import json
from types import SimpleNamespace

import pytest
from test_live_astra import FakeCodex
from test_live_transcript import MacClient, ScriptedProvider, ScriptedSTT, mac_session, say, until

from cantata.config import Config
from cantata.live.agent import LiveAgent
from cantata.live.astra import AstraLiveBackend
from cantata.live.gemini import GeminiLiveBackend
from cantata.live.openai import OpenAIRealtimeBackend
from cantata.live.resolve import Resolver
from cantata.live.transcript import ProviderTurns, transcript_backend

BUTTONS = [
    {"role": "AXButton", "title": title, "x": 100 * n, "y": 100, "w": 60, "h": 30}
    for n, title in enumerate(("Bold", "Send", "Delete", "Pay", "Italic"), 1)
]
ICON = {"role": "AXButton", "title": "Bin", "help": "Move to Trash", "x": 700, "y": 100, "w": 30, "h": 30}
OK = {"role": "AXButton", "title": "OK", "dialog": "Delete Report 12?", "x": 600, "y": 500, "w": 80, "h": 30}
CANCEL = {**OK, "title": "Cancel", "x": 500}
TEXT = {"role": "AXStaticText", "value": "Submit order", "x": 900, "y": 100, "w": 90, "h": 20}
CLOSE_BY = {"role": "AXButton", "title": "Underline", "x": 200, "y": 130, "w": 60, "h": 2}  # just below Send
BOX = {"role": "AXTextField", "label": "Search", "x": 100, "y": 300, "w": 300, "h": 30}


class Desktop(MacClient):
    """The app in Background mode: it says what accessibility lists, and what the user answers."""

    def __init__(self, approve=False):
        super().__init__()
        self.approve = approve
        self.elements = [*BUTTONS, ICON, OK, CANCEL, TEXT, CLOSE_BY, BOX]
        self.asked: list[str] = []
        self.stop_at = ""
        self.silent = False  # accessibility gets no answer from the app

    def relist(self, elements):
        if elements is not None:
            self.elements = elements

    async def send(self, msg):
        ev = json.loads(msg)
        if ev["type"] == "ax.query":
            found = None if self.silent else {"elements": self.elements, "frame": [1280, 800]}
            self.session.resolve(ev["data"]["query_id"], found)
        elif ev["type"] == "computer.commands" and ev["data"]["cmds"][0]["line"] == self.stop_at:
            self.lines.append(self.stop_at)
            asyncio.get_running_loop().call_soon(self.session.live.stop)  # and the app never answers
            return
        elif ev["type"] == "confirm.request":
            self.asked.append(ev["data"]["summary"])
            self.session.resolve(ev["data"]["confirm_id"], self.approve)
        await super().send(msg)


class Gemini(GeminiLiveBackend):
    """The real adapter on a scripted connection."""

    def __init__(self):
        super().__init__(api_key="k")
        self.inbox, self.results = asyncio.Queue(), []

    async def connect(self, system, tools):
        async def answered(responses):
            self.results += [r["response"] for r in responses]

        async def nothing(*a, **kw):
            return True

        self.session = SimpleNamespace(
            recv_message=self.inbox.get, send_tool_response=answered, send_frame=nothing, close=nothing
        )

    async def calls(self, name, args):
        await self.inbox.put({"toolCall": {"functionCalls": [{"id": "c", "name": name, "args": args}]}})


class OpenAI(OpenAIRealtimeBackend):
    def __init__(self):
        super().__init__(api_key="k")
        self.inbox, self.results = asyncio.Queue(), []

    async def connect(self, system, tools):
        async def sent(payload):
            item = json.loads(payload).get("item") or {}
            if item.get("type") == "function_call_output":
                self.results.append(json.loads(item["output"]))

        self._ws = SimpleNamespace(recv=self.inbox.get, send=sent)

    async def calls(self, name, args):
        done = {"type": "response.function_call_arguments.done", "call_id": "c", "name": name}
        await self.inbox.put(json.dumps({**done, "arguments": json.dumps(args)}))


class Astra(AstraLiveBackend):
    def __init__(self):
        self.codex = FakeCodex()
        super().__init__(client=self.codex)

    @property
    def results(self):
        return [json.loads(result["contentItems"][0]["text"]) for _, result in self.codex.replies]

    async def calls(self, name, args):
        if not self.turn_id:
            await self.send_text("do it")
        params = {"threadId": "th_1", "turnId": self.turn_id, "tool": name, "arguments": args}
        await self.codex.queue.put({"id": 7, "method": "item/tool/call", "params": params})


BACKENDS = {"gemini": Gemini, "openai": OpenAI, "astra": Astra}


class Grounder:
    """A model that finds on the screenshot what accessibility does not list."""

    name = "eyes"

    def __init__(self, *point, meanwhile=lambda: None):
        self.point, self.meanwhile = point, meanwhile

    looks = 0

    async def locate(self, target, frame):
        self.looks += 1
        self.meanwhile()
        return self.point


def live(
    *calls,
    backend="gemini",
    approve=False,
    listed=True,
    eyes=(),
    then=None,
    before=None,
    stop_at="",
    responds=False,
    silent_after=99,
):
    """The model makes these tool calls, one after the other: (their results, the app). `eyes`: where the
    grounding model finds any target. `then`: what the app lists after that, or after the first call, and `before`:
    until then. `stop_at`: the user stops Cantata as this line runs. `responds`: each line changes the screen.
    `silent_after`: the app lists nothing any more after so many calls."""

    async def run():
        s, _ = mac_session()
        client = Desktop(approve)
        client.relist(before)
        client.stop_at, client.responds = stop_at, responds
        s.ws, client.session = client, s
        s.modes, s.mode, s.capabilities = {"dry-run", "background"}, "background", {"ax.query", "draw"}
        model = BACKENDS[backend]()
        ax, grounder = s.ax_query if listed else None, None
        if eyes:
            grounder = client.eyes = Grounder(*eyes, meanwhile=lambda: client.relist(then))
        s.live = agent = LiveAgent(s, model, Resolver(ax, grounder, s.ring.newest), None)
        await agent.start()
        for n, (name, args) in enumerate(calls, 1):
            await model.calls(name, args)
            await until(lambda: len(model.results) == n)  # noqa: B023 - awaited here
            client.relist(then)
            client.silent = n >= silent_after
        s.live = None
        await agent.close()
        return model.results, client

    return asyncio.run(run())


def act(*lines):
    return "act", {"lines": list(lines)}


@pytest.fixture(autouse=True)
def quick_results(monkeypatch):
    monkeypatch.setattr("cantata.live.agent.POST_ACTION_WAIT_S", 0.01)


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("name", ["Send", "Delete", "Pay"])
def test_a_click_on_a_named_risky_control_asks_and_does_not_run_unconfirmed(name, backend):
    [result], client = live(act(f'click @"{name}"'), backend=backend)
    assert len(client.asked) == 1 and client.lines == []
    assert not result["ok"] and "not confirmed" in result["error"]


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_click_on_a_find_ref_asks_by_the_name_that_was_found(backend):
    [found, result], client = live(("find", {"target": "Send button"}), act("click @t1"), backend=backend)
    assert found["ref"] == "t1" and not result["ok"]
    assert len(client.asked) == 1 and client.lines == []


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("name, asked", [("Send", 1), ("Delete button", 1), ("speaker button", 0)])
def test_what_only_the_grounding_model_finds_goes_by_what_was_asked_for(name, asked, backend):
    described = [act(f'click @"{name}"')]
    by_ref = [("find", {"target": name}), act("click @t1")]
    for calls in (described, by_ref):
        results, client = live(*calls, backend=backend, listed=False, eyes=(640, 700))
        assert len(client.asked) == asked and results[-1]["ok"] == (not asked)
        assert client.lines == ([] if asked else ["click 640 700"])


BOLD = BUTTONS[0]


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize(
    "then",
    [[], [{**BOLD, "y": 160}], [{**BOLD, "title": "Send"}], [BOLD, {**BOLD, "title": "Send", "x": 90, "w": 90}]],
    ids=["gone", "moved", "renamed", "covered"],
)
def test_a_find_ref_does_not_act_when_its_target_changed(then, backend):
    find = ("find", {"target": "Bold"})
    [_, result], client = live(find, act("click @t1", "press tab"), backend=backend, then=then)
    assert not result["ok"] and "stale_target: t1 moved or changed" in result["error"]
    assert client.lines == [] and client.asked == []


def test_a_find_ref_from_the_grounding_model_is_judged_by_what_is_there_now():
    calls = [("find", {"target": "speaker button"}), act("click @t1")]
    [_, result], client = live(*calls, eyes=(130, 115), then=[{**BOLD, "title": "Send"}])
    assert len(client.asked) == 1 and client.lines == [] and not result["ok"]


@pytest.mark.parametrize("changes, looks", [(False, 1), (True, 2)])
def test_the_grounding_model_looks_again_only_when_the_screen_changed(changes, looks):
    calls = [("find", {"target": "speaker icon"}), act("click @t1"), act("move @t1")]
    results, client = live(*calls, eyes=(640, 700), responds=changes)
    assert client.lines == ["click 640 700", "move 640 700"] and all(r["ok"] for r in results)
    assert client.eyes.looks == looks


def test_a_ref_from_the_grounding_model_is_stale_when_the_app_stops_answering():
    calls = [("find", {"target": "speaker icon"}), act("click @t1")]
    [found, result], client = live(*calls, eyes=(640, 700), silent_after=1)
    assert found["ref"] == "t1" and "stale_target: t1" in result["error"] and client.lines == []


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize(
    "line, drawn",
    [
        ('answer "PR #59 is merged"', 'answer "PR #59 is merged"'),
        (
            'answer "Choose option #1 or @t1, then @\\"Bold\\" (#2)"',
            'answer "Choose option #1 or @t1, then @\\"Bold\\" (#2)"',
        ),
        ('label @"Bold" "Step #2"', 'label 130 115 "Step #2"'),
        ('step 1 @"Bold" "See @t9"', 'step 1 130 115 "See @t9"'),
    ],
)
def test_a_number_or_a_name_in_a_text_stays_as_it_is(line, drawn, backend):
    [result], client = live(("draw", {"lines": [line]}), backend=backend)
    assert result["ok"], result
    assert client.lines == [drawn]


@pytest.mark.parametrize("backend", BACKENDS)
def test_holding_the_mouse_is_refused_and_points_to_drag(backend):
    [result], client = live(act('move @"Bold"', "hold mouse", 'move @"Italic"', "release mouse"), backend=backend)
    assert not result["ok"] and "drag" in result["error"] and client.lines == ["move 130 115"]


def test_a_find_ref_still_acts_when_something_else_changed():
    then = [BOX, {**BOLD, "value": "1"}, {**ICON, "title": "Archive"}, TEXT]
    [_, result], client = live(("find", {"target": "Bold"}), act("click @t1"), then=then)
    assert result["ok"] and client.lines == ["click 130 115"]


@pytest.mark.parametrize(
    "point, asked",
    [((230, 115), 1), ((640, 515), 1), ((130, 115), 0), ((640, 700), 0)],
    ids=["on Send", 'on OK under "Delete Report 12?"', "on Bold", "on nothing listed"],
)
def test_a_harmless_description_is_judged_by_the_control_it_lands_on_too(point, asked):
    [result], client = live(act('click @"paper plane icon"'), eyes=point)
    assert len(client.asked) == asked and result["ok"] == (not asked)
    assert client.lines == ([] if asked else ["click {} {}".format(*point)])


@pytest.mark.parametrize(
    "button, asked",
    [
        (OK, 1),
        ({**OK, "title": ""}, 1),
        ({**OK, "title": "", "label": "OK"}, 1),
        ({**OK, "title": "", "dialog": "", "ancestor": "Delete Report 12?"}, 1),
        (CANCEL, 0),
        ({**CANCEL, "title": "", "label": "Cancel"}, 0),
    ],
    ids=["OK", "unnamed", "OK as label", "unnamed in a named group", "Cancel", "Cancel as label"],
)
def test_the_models_words_never_excuse_the_control_they_land_on(monkeypatch, button, asked):
    async def no_risk(*a, **kw):  # the local score reads the dialog text and asks for Cancel too: only the names here
        return 0.0, 0.0, "none"

    monkeypatch.setattr("cantata.safety.gate.SafetyGate.risk", no_risk)
    spot = {**button, "x": 600}
    [result], client = live(act('click @"Close"'), eyes=(640, 515), then=[spot])
    assert len(client.asked) == asked and result["ok"] == (not asked)


def test_every_control_under_a_grounded_point_is_judged_by_its_own_dialog():
    """A small control of the page behind, without a dialog, over the OK button of a delete dialog."""
    behind = {"role": "AXButton", "title": "Close", "x": 630, "y": 510, "w": 20, "h": 10}
    for then in ([behind, OK], [OK, behind]):
        _, client = live(act('click @"Close"'), eyes=(640, 515), then=then)
        assert len(client.asked) == 1 and client.lines == []


def test_a_grounded_point_is_judged_by_a_list_that_was_empty_before():
    _, client = live(act('click @"speaker button"'), eyes=(230, 115), then=[BUTTONS[1]], before=[])
    assert len(client.asked) == 1 and client.lines == []


def test_a_grounded_point_is_judged_by_what_is_listed_after_the_model_looked():
    bold, send = BUTTONS[0], {**BUTTONS[0], "title": "Send"}
    for then, asked in (([send], 1), ([bold], 0), ([], 0)):
        _, client = live(act('click @"paper plane icon"'), eyes=(130, 115), then=then)
        assert len(client.asked) == asked


@pytest.mark.parametrize("line", ["click 230 115", "click 100 100", "drag @t1 100 100", "scroll 230 115 0 300"])
def test_raw_coordinates_are_refused_even_at_a_ref(line):
    [_, result], client = live(("find", {"target": "Send"}), act(line))
    assert not result["ok"] and "not raw coordinates" in result["error"]
    assert client.asked == [] and client.lines == []


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_stopped_act_still_tells_the_model_what_ran(backend):
    [result], client = live(act('click @"Bold"', "press tab", "press escape"), backend=backend, stop_at="press tab")
    assert client.lines == ["click 130 115", "press tab"]
    assert result == {
        "ok": False,
        "error": "stopped by the user",
        "done": ["click 130 115 (ok)", "press tab (error: stopped before the app answered, it may have run)"],
    }


def test_a_text_models_click_asks_by_name_too():
    async def run():
        s, _ = mac_session()
        client = Desktop()
        s.ws, client.session = client, s
        s.modes, s.mode, s.capabilities = {"dry-run", "background"}, "background", {"ax.query"}
        turns = ProviderTurns(ScriptedProvider("act: click #2", "done"), name="claude-code-live:sonnet")
        backend = transcript_backend(turns, Config(), stt=ScriptedSTT("press the button"))
        s.live = agent = LiveAgent(s, backend, Resolver(s.ax_query, None, s.ring.newest), None)
        await agent.start()
        await until(lambda: backend.frame is not None)
        await say(agent)
        await until(lambda: turns.history)
        s.live = None
        await agent.close()
        return client

    client = asyncio.run(run())
    assert len(client.asked) == 1 and client.lines == []


@pytest.mark.parametrize(
    "line",
    [
        'double @"Send"',
        'click @"Bin"',  # its help says "Move to Trash"
        'click @"Send" right',
        'drag @"Bold" @"Bin"',
        'click @"OK"',  # under "Delete Report 12?"
        'click @"Submit order"',  # a text goes by what it says
    ],
)
def test_every_pointer_line_is_judged_by_its_target(line):
    [_, result], client = live(("find", {"target": "Send"}), act(line))
    assert len(client.asked) == 1 and client.lines == [] and not result["ok"]


def test_a_target_found_earlier_does_not_name_a_later_click():
    """Refs stay for the whole Live session, and another control can be where one was."""
    [_, result], client = live(("find", {"target": "Send"}), act('click @"Underline"'))
    assert client.asked == [] and client.lines == ["click 230 131"] and result["ok"]


def test_a_confirmed_click_runs():
    [result], client = live(act('click @"Send"'), approve=True)
    assert len(client.asked) == 1 and client.lines == ["click 230 115"] and result["ok"]


def test_harmless_targets_do_not_ask():
    lines = ['click @"Bold"', 'move @"Send"', 'click @"search field"', 'type "hello"', 'drag @"Bold" @"Italic"']
    [result], client = live(act(*lines))
    assert client.asked == [] and result["ok"]
    assert client.lines == ["click 130 115", "move 230 115", "click 250 315", 'type "hello"', "drag 130 115 530 115"]
