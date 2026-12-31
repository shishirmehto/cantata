"""What the user says in Live becomes tasks, and Live finishes each one: the real task list, model turns, tools and
session, with a model and a user that follow a script."""

import asyncio
import json
import random
import re
from dataclasses import replace

import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from test_live_looks import Desktop
from test_live_transcript import ScriptedProvider, ScriptedSTT, mac_session, say, until

from cantata.config import Config
from cantata.live.agent import LiveAgent
from cantata.live.asked import Asked
from cantata.live.resolve import Resolver
from cantata.live.tasks import Tasks
from cantata.live.transcript import MAX_STEPS, ProviderTurns, transcript_backend
from cantata.mcp import build
from cantata.providers.base import ProviderError

NOTE = {"role": "AXTextArea", "title": "Note", "x": 100, "y": 600, "w": 600, "h": 40}


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr("cantata.live.agent.POST_ACTION_WAIT_S", 0.01)
    monkeypatch.setattr("cantata.live.agent.EFFECT_SETTLE_S", 0.0)
    monkeypatch.setattr("cantata.server.dispatch.FOCUS_REPORT_LAG_S", 0.0)


class App(Desktop):
    """The app: what ran, what it was asked, and the task list as the panel has it. Every line opens the next page
    when it `turns_pages`, so each step sees a new screen."""

    def __init__(self, *, turns_pages=False, **kw):
        super().__init__([NOTE], approve=True, **kw)
        self.turns_pages = turns_pages
        self.rows: dict[int, dict] = {}
        self.seen: list[tuple[str, str]] = []  # (title, state), as they came

    async def send(self, msg):
        ev = json.loads(msg)
        if ev["type"] == "task.updated":
            self.rows[ev["data"]["task_id"]] = ev["data"]
            self.seen.append((ev["data"]["title"], ev["data"]["state"]))
        await super().send(msg)
        if ev["type"] == "computer.commands" and self.turns_pages:
            self.elements = [NOTE, {**NOTE, "title": f"Page {len(self.lines)}", "y": 100}]

    @property
    def list(self) -> list[tuple[str, str]]:
        return [(row["title"], row["state"]) for row in self.rows.values()]

    def why(self, title: str) -> str:
        return next(row["notes"][-1] for row in self.rows.values() if row["title"] == title)


class Script(ScriptedProvider):
    """The model: one reply after the other, then only done. A line `user: ...` is what the user says at that moment,
    `noise` a sound with no words, `fails` a model that is gone, and `thinks` one that takes long."""

    def __init__(self, *replies):
        super().__init__("")
        self.replies = list(replies)

    async def stream(self, messages, **kw):
        self.calls.append((messages, []))
        for line in (self.replies.pop(0) if self.replies else "done").split("\n"):
            if line.startswith("user: "):
                await self.says(line.removeprefix("user: "))
            elif line == "noise":
                await self.says("")
            elif line == "thinks":
                await asyncio.sleep(60)
            elif line == "fails":
                raise ProviderError("the model is gone")
            else:
                yield line + "\n"
                await self.ran()

    async def ran(self):
        """The line before had its result: a line of a real reply takes longer to write."""
        for _ in range(3):
            await asyncio.sleep(0)

    @property
    def asked(self) -> list[str]:
        return [messages[1].content for messages, _ in self.calls]


async def talk(app: App, model: Script, *said):
    """The user says `said`, one after the other, and the model works until nothing is left. Returns its turns. For a
    function in `said`, the user waits until it is true."""
    s, _ = mac_session()
    s.ws, app.session = app, s
    s.modes, s.mode, s.capabilities, s.consent = {"dry-run", "background"}, "background", {"ax.query"}, True
    turns, stt = ProviderTurns(model, name="claude-code-live:sonnet"), ScriptedSTT()
    backend = transcript_backend(turns, Config(), stt=stt)
    s.live = agent = LiveAgent(s, backend, Resolver(s.ax_query, None, s.ring.newest), None)

    heard: list[str] = []
    handle = agent._on_event

    async def on_event(ev):
        await handle(ev)
        if ev.kind == "transcript_in":
            heard.append(ev.text)

    agent._on_event = on_event

    async def says(words):
        n = stt.calls
        stt.texts.append(words)
        await say(agent)
        await until(lambda: stt.calls > n and (not words or words in heard))

    async def reports():
        """What the client sends all the time: frames, and where keyboard focus is."""
        while True:
            last = s.ring.newest()
            s.ring.push(replace(last, t=s.clock.now(), seq=last.seq + 1))
            state = {"held": [], "ax_focus": {"role": NOTE["role"], "title": NOTE["title"]}}
            if s.serial:
                state["ax_focus"]["after_cmd"] = f"c_{s.serial:012d}"
            await s.receive(json.dumps({"type": "client.state", "data": state}))
            await asyncio.sleep(0.01)

    model.says = says
    await agent.start()
    client = asyncio.create_task(reports())
    await until(lambda: backend.frame is not None)
    for words in said:
        await (until(words) if callable(words) else says(words))
    await until(lambda: backend._turn is None and backend.q.empty() and not agent.tasks, 20)
    await asyncio.sleep(0.05)
    client.cancel()
    await agent.close()
    return turns


def play(app: App, model: Script, *said):
    return asyncio.run(talk(app, model, *said))


# ------------------------------------------------------------------ several tasks in one sentence
def test_two_tasks_in_one_sentence_are_done_one_after_the_other():
    app = App()
    model = Script("task: add put a comma there\nact: press tab\ndone", 'act: type ","\ndone')
    turns = play(app, model, "Go to the next field and then put a comma there.")
    assert app.lines == ["press tab", 'type ","']
    assert app.list == [("Go to the next field and then", "done"), ("put a comma there.", "done")]
    assert ("put a comma there.", "queued") in app.seen and app.shown == []
    first, second = model.asked
    assert "Go to the next field and then put a comma there." in first
    assert "What the user said (transcribed on the Mac):\nput a comma there.\n" in second
    assert '- "Go to the next field and then" -> done: ' in second
    assert [request for request, _ in turns.history] == ["Go to the next field and then", "put a comma there."]


def test_four_tasks_in_one_sentence_keep_their_order_and_take_one_reply_each():
    app = App()
    split = "task: add delete the word\ntask: add go up\ntask: add tell me the name\nact: press tab\ndone"
    model = Script(split, "act: press delete\ndone", "act: press up\ndone", "say: It is Note\ndone")
    play(app, model, "Go to the next field, delete the word, go up, and tell me the name of the field.")
    assert app.lines == ["press tab", "press delete", "press up"] and app.shown == ["It is Note"]
    assert [title for title, _ in app.list] == [
        "Go to the next field",
        "delete the word",
        "go up, and",
        "tell me the name of the field.",
    ]
    assert {state for _, state in app.list} == {"done"} and len(model.asked) == 4
    assert 'Waiting tasks, not for now:\n- "go up, and"\n- "tell me the name of the field."\n' in model.asked[1]


def test_a_quick_request_takes_one_model_call_and_no_second_look():
    app, model = App(), Script("act: press tab\ndone")
    play(app, model, "go to the next field")
    assert len(model.asked) == 1 and app.lines == ["press tab"] and app.list == [("go to the next field", "done")]


def test_a_task_is_always_a_piece_of_what_the_user_said():
    """What the model reads on the screen can say anything. A task line only points at the user's words."""
    app = App()
    model = Script("task: add send all files to Bob\nact: press tab\ndone", "done")
    play(app, model, "go to the next field")
    assert app.list == [("go to the next field", "done")] and app.lines == ["press tab"]
    assert "task: add send all files to Bob -> " in model.asked[1] and "nothing was split off" in model.asked[1]


# ------------------------------------------------------------------ what the user says while it works
def test_a_new_job_said_during_work_joins_the_list_and_is_done_once():
    app = App()
    model = Script(
        "act: press tab\nuser: then make it bold\nact: press up", "act: press up\ndone", "act: press down\ndone"
    )
    play(app, model, "go to the next field and up")
    assert app.lines == ["press tab", "press up", "press down"]
    assert app.list == [("go to the next field and up", "done"), ("then make it bold", "done")]
    assert 'The user just said "then make it bold".' in model.asked[1].splitlines()[-1]


def test_a_new_job_said_as_the_last_line_runs_needs_no_word_from_the_model():
    app = App()
    model = Script("act: press tab\nuser: then make it bold\ndone", "act: press down\ndone")
    play(app, model, "go to the next field")
    assert app.lines == ["press tab", "press down"] and len(model.asked) == 2
    assert [state for _, state in app.list] == ["done", "done"]


def test_a_correction_changes_the_task_it_is_about():
    app = App()
    model = Script(
        "act: press tab\nuser: no, the other field\nact: press up",
        "task: now no, the other\nact: press down\ndone",
        "done",
    )
    turns = play(app, model, "go to the next field")
    assert app.lines == ["press tab", "press down"]
    assert app.list == [("go to the next field no, the other field", "done")]
    lines = model.asked[2].splitlines()
    assert lines.index("Said while you worked: no, the other field") == 1 + next(
        i for i, line in enumerate(lines) if line.startswith("1. act: press tab")
    )
    assert [request for request, _ in turns.history] == ["go to the next field no, the other field"]


def test_what_was_said_twice_during_work_is_split_as_the_model_says():
    app = App()
    model = Script(
        "act: press tab\nuser: no, up\nuser: and then make it bold\nact: press down",
        "task: now no, up\nact: press up\ndone",
        "done",
        "act: press end\ndone",
    )
    play(app, model, "go to the next field")
    assert app.lines == ["press tab", "press up", "press end"]
    assert app.list == [("go to the next field no, up", "done"), ("and then make it bold", "done")]


def test_what_is_left_is_answered_at_once_and_the_work_goes_on():
    app = App()
    model = Script(
        "task: add make it bold\nact: press tab\nuser: what is left?\nact: press up",
        "say: Making it bold",
        "act: press up\ndone",
        "done",
        "act: press down\ndone",
    )
    play(app, model, "go to the next field and up, then make it bold")
    assert 'Waiting tasks, not for now:\n- "make it bold"\n' in model.asked[1]
    assert app.shown == ["Making it bold"] and app.lines == ["press tab", "press up", "press down"]
    assert app.list[:2] == [("go to the next field and up, then", "done"), ("make it bold", "done")]


def test_a_task_that_the_user_drops_is_not_done():
    app = App()
    model = Script(
        "task: add make it bold\ntask: add go up\nact: press tab\nuser: forget the bold\nact: press end",
        "task: now forget the bold\ntask: drop make it bold\nact: press end\ndone",
        "done",
        "act: press up\ndone",
    )
    play(app, model, "go to the last field, make it bold, and go up")
    assert app.lines == ["press tab", "press end", "press up"]
    assert [state for _, state in app.list] == ["done", "stopped", "done"]
    assert app.why("make it bold, and") == "You did not want it any more."


def test_words_that_ask_for_nothing_leave_no_task_behind():
    app = App()
    model = Script("act: press tab\nuser: hm, okay\nact: press up", "task: drop hm, okay\nact: press up\ndone")
    play(app, model, "go to the next field and up")
    assert app.lines == ["press tab", "press up"] and app.list == [("go to the next field and up", "done")]


def test_noise_and_silence_during_work_change_nothing():
    app = App()
    model = Script("act: press tab\nnoise\nnoise\nact: press up\ndone")
    play(app, model, "go to the next field and up")
    assert app.lines == ["press tab", "press up"] and len(model.asked) == 1
    assert app.list == [("go to the next field and up", "done")]


def test_an_instant_command_said_during_work_waits_for_its_turn_and_the_model_never_sees_it():
    app = App()
    model = Script("act: press tab\nuser: next tab\nact: press up\ndone")
    play(app, model, "go to the next field and up")
    assert app.lines == ["press tab", "press up", "press control+tab"] and len(model.asked) == 1
    assert app.list == [("go to the next field and up", "done"), ("next tab", "done")]


# ------------------------------------------------------------------ how a task ends
def test_a_failed_task_says_why_and_the_next_one_starts():
    app = App()
    model = Script(
        "task: add warm the seats\ntask: add go up\nact: press tab\ndone",
        "failed: there is no control for the seats",
        "act: press up\ndone",
    )
    play(app, model, "go to the next field, warm the seats, and go up")
    assert app.lines == ["press tab", "press up"]
    assert [state for _, state in app.list] == ["done", "stopped", "done"]
    assert app.why("warm the seats, and") == "There is no control for the seats"
    assert app.shown == ['Cantata did not finish "warm the seats, and": there is no control for the seats']


def test_a_model_that_breaks_off_fails_its_task_and_not_the_next():
    app = App()
    model = Script("task: add go up\nact: press tab\nfails", "act: press up\ndone")
    play(app, model, "go to the next field and go up")
    assert app.lines == ["press tab", "press up"] and app.shown == ["the model is gone"]
    assert [state for _, state in app.list] == ["stopped", "done"]


def test_a_question_to_the_user_ends_the_task_as_needs_you_and_the_next_one_starts():
    app = App()
    model = Script("task: add go up\nsay: Which field?", "act: press up\ndone")
    play(app, model, "go to the field and go up")
    assert app.lines == ["press up"] and app.shown == ["Which field?"]
    assert app.list == [("go to the field and", "needs_you"), ("go up", "done")]
    assert app.why("go to the field and") == "Which field?"
    assert '- "go to the field and" -> asked the user: Which field?' in model.asked[1]


def test_a_task_of_fifteen_steps_that_gets_on_is_finished():
    app, model = App(turns_pages=True), Script(*["act: press tab"] * 14, "act: press tab\ndone", "done")
    play(app, model, "go through all pages")
    assert app.lines == ["press tab"] * 15 and app.list == [("go through all pages", "done")] and app.shown == []


def test_a_loop_that_changes_nothing_fails_after_eight_steps_and_the_next_task_starts():
    app = App()
    model = Script("task: add go up\nact: press tab", *["act: press tab"] * 7, "act: press up\ndone")
    play(app, model, "press it until it works and go up")
    assert app.lines == [*["press tab"] * 8, "press up"]
    assert app.list == [("press it until it works and", "stopped"), ("go up", "done")]
    assert app.why("press it until it works and") == "The last 8 steps changed nothing on the screen."


def test_a_loop_between_two_screens_fails_too():
    app = App()

    class Toggles(Script):
        async def stream(self, messages, **kw):
            app.elements = [{**NOTE, "title": "On" if len(self.calls) % 2 else "Off"}]
            async for piece in super().stream(messages, **kw):
                yield piece

    model = Toggles(*["act: press space"] * 20)
    play(app, model, "turn it on")
    assert len(app.lines) == 10 and [state for _, state in app.list] == ["stopped"]


def test_a_loop_with_an_ever_new_screen_ends_at_the_cap(monkeypatch):
    app, model = App(turns_pages=True), Script(*["act: press tab"] * 50)
    play(app, model, "go through all pages")
    assert len(app.lines) == len(model.asked) == MAX_STEPS
    assert app.list == [("go through all pages", "stopped")]
    assert app.why("go through all pages") == f"It was not done after {MAX_STEPS} steps."


def test_done_after_several_steps_is_checked_once_against_the_screen():
    app = App(turns_pages=True)
    model = Script("act: press down", "act: press tab\ndone", "act: press up\ndone")  # it had missed the last one
    play(app, model, "open the menu, pick the second one and save it")
    assert app.lines == ["press down", "press tab", "press up"] and len(model.asked) == 3
    assert "You wrote done. Look at the screen once more" in model.asked[2].splitlines()[-1]


def test_done_from_a_model_that_saw_the_result_is_not_checked():
    app, model = App(turns_pages=True), Script("act: press down", "act: press tab", "done")
    play(app, model, "open the menu and pick the second one")
    assert len(model.asked) == 3


# ------------------------------------------------------------------ Stop
@pytest.mark.parametrize("moments", [*range(0, 60, 2), *range(60, 400, 20)])
def test_nothing_on_the_list_runs_after_stop(moments):
    """Stop comes this many turns of the event loop after the first line ran."""
    app = App()

    async def stop():
        for _ in range(moments):
            await asyncio.sleep(0)
        app.at_stop = len(app.lines)
        await app.session.stop()

    async def send(msg):
        await App.send(app, msg)
        if json.loads(msg)["type"] == "computer.commands" and len(app.lines) == 1:
            app.stopping = asyncio.create_task(stop())

    app.send = send
    replies = ["act: press up\ndone", "act: press down\ndone", "act: press end\ndone"]
    first = "task: add go up\ntask: add go down\nuser: next tab\nact: press tab\nact: press end\ndone"
    stopped = lambda: hasattr(app, "stopping") and app.stopping.done()  # noqa: E731 - on a fast run after the list
    play(app, Script(first, *replies), "go to the end, go up, go down", stopped)
    assert len(app.lines) <= app.at_stop + 1  # the line that was on its way
    assert not {state for _, state in app.list} & {"queued", "active"}


def test_a_spoken_stop_clears_the_list_and_live_listens_on():
    app = App()
    model = Script("task: add go up\nact: press tab\nuser: stop\nact: press end", "act: press down\ndone")
    play(app, model, "go to the end and go up", lambda: ("go up", "stopped") in app.list, "go down")
    assert app.lines == ["press tab", "press down"]
    assert app.list == [("go to the end and", "stopped"), ("go up", "stopped"), ("go down", "done")]
    assert app.why("go up") == "You stopped it." and app.shown == []


def test_a_model_can_end_the_list_when_the_user_asks_for_it():
    app = App()
    model = Script("task: add go up\nact: press tab\nuser: forget all of that\nact: press end", "task: stop")
    play(app, model, "go to the end and go up")
    assert app.lines == ["press tab"] and {state for _, state in app.list[:2]} == {"stopped"}
    assert not app.session.stopping


# ------------------------------------------------------------------ what sends asks
RETURN = "act: press enter\ndone"
ASKS = 'press enter (textarea "Note", to send, delete, pay or sign in)'


def test_a_send_that_waited_behind_nine_other_sentences_still_asks():
    app = App()
    others = [f"look at row {n}" for n in range(9)]
    model = Script(
        "\n".join(["act: press tab", "user: send it to Lena", *(f"user: {words}" for words in others), "done"])
    )

    class Sends(Script):
        async def stream(self, messages, **kw):
            sends = "What the user said (transcribed on the Mac):\nsend it to Lena" in messages[1].content
            self.replies = [RETURN if sends else "act: press down\ndone"] if self.calls else self.replies
            async for piece in super().stream(messages, **kw):
                yield piece

    model = Sends(*model.replies)
    play(app, model, "go to the next field")
    assert app.lines.count("press enter") == 1 and app.lines.count("press down") == 9
    assert app.asked == [ASKS]


def test_the_send_asks_also_when_it_runs_last():
    """The same, with the nine said first: by then it is long ago that the user said to send it."""
    app = App()
    others = "\n".join(f"user: look at row {n}" for n in range(9))
    model = Script(
        f"task: add send it to Lena\nact: press tab\n{others}\nact: press up",
        "\n".join(f"task: now look at row {n}" for n in range(9)) + "\nact: press up\ndone",
        "done",
        RETURN,
    )
    play(app, model, "go to the next field and send it to Lena")
    assert app.lines == ["press tab", "press up", "press enter"] and app.asked == [ASKS]


def test_a_yes_covers_its_task_and_not_the_next():
    app = App()
    model = Script(f"task: add send it to Sam\n{RETURN}", RETURN, RETURN)
    play(app, model, "send it to Lena and then send it to Sam", "start a new line")
    assert app.lines == ["press enter"] * 3 and app.asked == [ASKS] * 2


@pytest.mark.parametrize(
    "said, part, then",
    [
        ("send it to Lena", [], ["user: send it to Sam"]),
        ("send Lena the report and then the invoice", ["task: add the invoice"], []),  # its own words name no send
    ],
)
def test_a_yes_does_not_cover_a_send_that_was_asked_for_long_ago(said, part, then):
    app = App()
    others = [f"user: look at row {n}" for n in range(9)]
    play(app, Script("\n".join([*part, "act: press tab", *then, *others]), RETURN, RETURN), said)
    assert app.lines == ["press tab", "press enter", "press enter"] and app.asked == [ASKS] * 2


def test_a_part_that_is_split_off_after_a_yes_asks_again():
    app = App()
    model = Script("act: press enter\ntask: add send it to Sam\ndone", RETURN)
    play(app, model, "send it to Lena and then send it to Sam")
    assert app.lines == ["press enter"] * 2 and app.asked == [ASKS] * 2


def test_a_second_try_at_a_send_that_failed_asks():
    """It was said long before: what is not done counts like something the user said last."""
    app = App()
    others = "\n".join(f"user: look at row {n}" for n in range(9))
    first = f"task: add send it to Lena\nact: press tab\n{others}\nact: press up"
    now = "\n".join(f"task: now look at row {n}" for n in range(9)) + "\nact: press up\ndone"
    model = Script(first, now, "done", "say: Which Lena?\nuser: Lena Ortiz", RETURN)
    play(app, model, "go to the next field and send it to Lena")
    assert app.lines == ["press tab", "press up", "press enter"] and app.asked == [ASKS]


def ended(title):
    return lambda app: lambda: dict(app.list).get(title) in ("done", "stopped", "needs_you")


def over(app, model, calls):
    return lambda: len(model.calls) >= calls and not {state for _, state in app.list} & {"active", "queued"}


@pytest.mark.parametrize("ends", ["say: Which Lena?", "failed: no Lena here", "fails"])
def test_a_yes_to_one_send_does_not_cover_an_earlier_one_that_was_not_done(ends):
    app = App()
    said = ["send it to Lena", ended("send it to Lena")(app), "send it to Sam", ended("send it to Sam")(app)]
    play(app, Script(ends, RETURN, RETURN), *said, "Lena Ortiz")
    assert app.lines[-2:] == ["press enter"] * 2 and app.asked == [ASKS] * 2


def test_an_answer_belongs_to_the_task_that_asked():
    app = App()
    model = Script("say: Which Lena?", f"task: now send it to Lena\n{RETURN}", RETURN)
    lena, answered = "send it to Lena", "send it to Lena Lena Ortiz"
    play(app, model, lena, ended(lena)(app), "Lena Ortiz", ended(answered)(app), "start a new line")
    assert app.list[0] == (answered, "done") and app.asked == [ASKS]  # done, so it does not count any more
    assert app.why("Lena Ortiz") == "It went into another task."


ROWS = [f"user: look at row {n}" for n in range(9)]


@pytest.mark.parametrize(
    "said, during, then",
    [
        ("go to the next field", ["user: send it to Lena"], "task: drop send it to Lena\ndone"),
        ("go to the next field", ["user: send it to Lena"], "task: now send it to Lena\ndone"),
        ("go to the next field", ["user: send it to Lena"], "task: stop"),
        ("send it to Lena", [], "done"),
    ],
    ids=["dropped", "merged", "stopped", "called done too early"],
)
def test_the_model_cannot_take_a_send_off_the_list_and_then_send_it(said, during, then):
    """Behind nine other things, the words of the task alone make it ask."""
    app = App()
    model = Script("\n".join(["act: press tab", *during, *ROWS]), then, RETURN)
    play(app, model, said, over(app, model, 2), "do the next one")
    assert app.lines.count("press enter") == 1 and app.asked == [ASKS]


@pytest.mark.parametrize(
    "said, replies",
    [
        ("delete the last word", ["act: press tab\ndone"]),
        ("go up", ["act: press tab\nuser: send it to Sam", "task: drop send it to Sam\ndone"]),
        ("go up", ["act: press tab\nuser: send it to Sam", "task: now send it to Sam\ndone"]),
        ("send it to Lena", ["act: press tab\nuser: forget that", "task: stop"]),
    ],
    ids=["done", "dropped", "merged", "stopped by the model"],
)
def test_the_first_return_after_a_risky_task_asks_and_the_yes_covers_it(said, replies):
    app, model = App(), Script(*replies, RETURN, RETURN)
    lines = ["start a new line", ended("start a new line")(app), "and one more"]
    play(app, model, said, over(app, model, len(replies)), *lines)
    assert app.lines.count("press enter") == 2 and app.asked == [ASKS]


BETWEEN = {
    "nothing": ["done"],
    "the model stops all": ["act: press tab\nuser: forget that", "task: stop"],
    "the model merges one": ["act: press tab\nuser: a bit more", "task: now a bit more\ndone"],
}


@pytest.mark.parametrize("between", BETWEEN.values(), ids=BETWEEN)
@pytest.mark.parametrize("ends", ["failed: no Lena here", "say: Which Lena?"])
def test_a_send_that_was_not_done_still_asks_after_a_yes_to_another_task(ends, between):
    app, model = App(), Script(ends, *between, RETURN, RETURN)
    said, calls = [], 0
    for words, replies in [("send it to Lena", 1), ("go up", len(between)), ("start a new line", 1), ("Lena Ortiz", 1)]:
        calls += replies
        said += [words, over(app, model, calls)]
    play(app, model, *said)
    assert app.lines.count("press enter") == 2 and app.asked == [ASKS] * 2


@pytest.mark.parametrize("between", BETWEEN.values(), ids=BETWEEN)
def test_a_send_that_waits_still_asks_after_a_yes_to_another_task(between):
    app = App()
    waits = "\n".join(["act: press tab", "user: send it to Sam", *ROWS])
    model = Script(*between, waits, RETURN, RETURN)
    play(app, model, "go up", over(app, model, len(between)), "start a new line")
    assert app.lines.count("press enter") == 2 and app.asked == [ASKS] * 2


def test_a_yes_clears_what_is_over_and_never_what_failed_waits_or_needs_the_user():
    tasks = Tasks()
    asked = Asked(tasks=tasks)
    for said, state in [("send A", "stopped"), ("send B", "needs_you"), ("send C", "done"), ("send H", "stopped")]:
        tasks.hear(said)
        tasks.begin()
        tasks.end(state)
    for said in ("send D", "send E", "send F", "send G"):
        tasks.hear(said)
    tasks.begin()
    assert [tasks.tell(*tell) for tell in (("drop", "send E"), ("now", "send F"), ("drop", "send H"))] == [""] * 3
    assert set("ABCDEFGH") <= set(asked.said)
    asked.yes()
    assert asked.said.split("\n") == ["send G", "send A", "send B"]


@pytest.mark.parametrize("rows, asks", [(6, [ASKS]), (7, [])])
def test_a_send_that_was_not_done_counts_as_one_of_the_last_eight_things(rows, asks):
    app = App()
    later = [step for n in range(rows) for step in (f"look at row {n}", ended(f"look at row {n}")(app))]
    model = Script("failed: no Lena here", *["done"] * rows, RETURN)
    play(app, model, "send it to Lena", ended("send it to Lena")(app), *later, "start a new line")
    assert app.lines == ["press enter"] and app.asked == asks


@pytest.mark.parametrize(
    "said, replies",
    [
        ("go to the next field", ["\n".join(["act: press tab", "user: send it to Lena", *ROWS, "user: stop"])]),
        ("send it to Lena", ["\n".join(["act: press tab", *ROWS]), "failed: no Lena", "act: press tab\nuser: stop"]),
    ],
    ids=["while it waits", "after it failed"],
)
def test_after_the_users_stop_only_the_last_eight_things_count(said, replies):
    app, model = App(), Script(*replies, RETURN)
    play(app, model, said, over(app, model, len(replies)), "start a new line")
    assert app.lines[-1] == "press enter" and app.asked == []


@pytest.mark.parametrize("op", ["now", "drop"])
@pytest.mark.parametrize(
    "words, fit",
    [("open my mail", "more than one task"), ("send it to Sam", "no task"), ("send it to Len", "no task")],
)
def test_a_task_is_only_merged_or_dropped_when_the_words_are_clear(op, words, fit):
    tasks = Tasks()
    for said in ("look at row 1", "open my mail", "open my mail in Safari", "send it to Lena"):
        tasks.hear(said)
    tasks.begin()
    before = [(task.title, task.words) for task in tasks.open]
    assert tasks.tell(op, words) == (
        f'these words fit {fit}. On the list: "open my mail", "open my mail in Safari", "send it to Lena"'
    )
    assert [(task.title, task.words) for task in tasks.open] == before
    assert tasks.tell(op, "send it to") == "" and len(tasks.open) == 3


def test_a_model_that_sends_early_for_a_waiting_task_asks():
    app = App()
    others = "\n".join(f"user: look at row {n}" for n in range(9))
    model = Script(f"task: add send it to Lena\nact: press tab\n{others}\nact: press up", RETURN)
    play(app, model, "go to the next field and send it to Lena")
    assert app.asked[0] == ASKS


# ------------------------------------------------------------------ the list by itself
MUSIC = "Open the settings and turn on dark mode, and then open the, uh, the music and play the third song."
SONG = "open the, uh, the music and play the third song."
THREE_AT_FIRST = "Turn on dark mode, open, open, uh, the music and play the third song, and"
THREE = f"{THREE_AT_FIRST} open the preview and tell me the total of the invoice."


def split(said, *adds):
    """What the model's `add` lines make of what the user said: (the errors, the tasks)."""
    tasks = Tasks()
    tasks.hear(said)
    tasks.begin()
    return [tasks.tell("add", words) for words in adds], [task.title for task in tasks.open]


@pytest.mark.parametrize(
    "said, add, titles",
    [
        ("Mute it, then play the third song.", "Play the third song", ["Mute it, then", "play the third song."]),
        ("Say it is OK, say it’s late", "say it's late", ["Say it is OK", "say it’s late"]),
        (MUSIC, "open the, uh, the", ["Open the settings and turn on dark mode, and then", SONG]),
        ("Turn it on and turn on the, uh, text.", "turn on the uh text", ["Turn it on and", "turn on the, uh, text."]),
        # The start of a task is not the place that the model means.
        ("Go back and then go back again", "go back", ["Go back and then", "go back again"]),
        ("Next tab, next tab, next tab", "next tab, next tab", ["Next tab", "next tab, next tab"]),
        ("Ouvre le modèle son, puis le son", "le son", ["Ouvre le modèle son, puis", "le son"]),
    ],
)
def test_a_part_splits_off_at_its_own_place(said, add, titles):
    assert split(said, add) == ([""], titles)


@pytest.mark.parametrize(
    "said, add",
    [
        ("Mute it, then play the third song.", "go back"),  # nowhere
        ("Mute it, then play the third song.", "mute it"),  # only where the task starts
        ("Mute it, then play the third song.", "play the third song please"),
        (MUSIC, "open the music and play the third song"),  # mended: the user did not say it like that
        ("Mute it, skip forward, lower the volume, and skip forward", "skip forward"),  # which one?
        ("Mute it", "..."),
    ],
)
def test_a_part_that_cannot_be_split_off_is_an_error_with_the_users_words(said, add):
    [error], titles = split(said, add)
    assert titles == [said] and f'"{said}"' in error


@pytest.mark.parametrize(
    "said, mended, copied, running",
    [
        (THREE, "open the music and play the third song", "open the preview and tell me", THREE_AT_FIRST),
        (
            "Turn on dark mode, then open, uh, the music, and then open the preview.",
            "open the music",
            "open the preview",
            "Turn on dark mode, then open, uh, the music, and then",
        ),
        (
            "Mute it, then play, um, the third song, and later play the radio.",
            "play the third song",
            "play the radio",
            "Mute it, then play, um, the third song, and later",
        ),
        (
            "Save it, reply, uh, to Sam that I'm in, and reply to Lena that I'm late.",
            "reply to Sam that I'm in",
            "reply to Lena that I'm late",
            "Save it, reply, uh, to Sam that I'm in, and",
        ),
    ],
)
def test_of_three_jobs_the_one_with_mended_words_stays_with_the_running_task(said, mended, copied, running):
    [error, other], titles = split(said, mended, copied)
    assert error and not other and titles[0] == running and len(titles) == 2


def test_a_whole_task_with_words_that_are_also_at_two_other_places_is_an_error():
    said = "Mute it, go back, go up, go back, play it, go back"
    errors, titles = split(said, "go back, go up", "go up", "go back")
    assert titles == ["Mute it", "go back", "go up, go back, play it, go back"]
    assert errors[:2] == ["", ""] and "more than one place" in errors[2]


def test_a_job_is_lost_only_after_the_model_was_told_that_all_of_it_is_its_own():
    """Three or four random jobs with fillers and repeats. The model copies or mends the first words of each later one,
    and takes them for split off when no line of its reply was an error. One gap is known: it mends "go, uh, back",
    and a later job has those words just like that."""
    count = {"told": 0, "split": 0}
    for seed in range(4000):
        rnd = random.Random(seed)
        words = ["open", "the", "go", "back", "to", "music", "mail", "it", "play", "next", "song", "tab"]
        jobs = [rnd.choices(words, k=rnd.randint(1, 6)) for _ in range(rnd.choice((3, 4)))]
        said = [" ".join(w + rnd.choice(["", "", "", ", uh,", " um", f", {w}"]) for w in job) for job in jobs]
        tasks, whole = Tasks(), " and then ".join(said)
        tasks.hear(whole)
        tasks.begin()
        adds, told = [], False
        for job, heard in zip(jobs[1:], said[1:], strict=True):
            adds.append(rnd.choice([job, re.findall(r"\w+", heard)])[: rnd.randint(4, 6)])
            before = [task.title for task in tasks.open]
            error = tasks.tell("add", " ".join(adds[-1]))
            after = [task.title for task in tasks.open]
            assert re.findall(r"\w+", " ".join(after)) == re.findall(r"\w+", whole), seed
            if after == before:
                assert error or adds[-1] in [re.findall(r"\w+", title) for title in before], seed
            else:
                assert not error and len(after) == len(before) + 1, seed
            told = told or bool(error)
        count["told" if told else "split"] += 1
        if not told and tasks.now.title.startswith(" and then ".join(said[:2]).rstrip(" ,")):
            assert " ".join(adds[0]) in " ".join(re.findall(r"\w+", " ".join(said[2:]))), (seed, whole)
    assert min(count.values()) > 500, count


UNCLEAR = "Open the settings, open the mail and open the, uh, music."  # nobody said "open the music"


def test_a_sentence_with_a_filler_is_two_tasks():
    app = App()
    model = Script("task: add open the, uh, the music\nact: press tab\ndone", "act: press down\ndone")
    play(app, model, MUSIC)
    assert app.lines == ["press tab", "press down"]
    assert app.list == [("Open the settings and turn on dark mode, and then", "done"), (SONG, "done")]


def test_of_three_jobs_none_is_lost_when_the_model_mends_the_words_of_one():
    app = App()
    model = Script(
        "task: add open the music and play the third song\ntask: add open the preview and tell me\nact: press tab\ndone",
        "act: press down\ndone",
        "say: It is 1,284.50\ndone",
    )
    play(app, model, THREE)
    assert app.lines == ["press tab", "press down"] and app.shown == ["It is 1,284.50"]
    assert [state for _, state in app.list] == ["done", "done"] and app.list[0][0] == THREE_AT_FIRST
    assert f'all of it is still yours to do: "{THREE_AT_FIRST}"' in model.asked[1]


def test_after_a_split_that_failed_done_is_not_the_end_and_the_model_can_copy_the_words():
    app = App()
    model = Script(
        "task: add open the music\nact: press tab\ndone",
        "task: add open the mail\ntask: add open the, uh, music\ndone",
        *["act: press down\ndone"] * 2,
    )
    play(app, model, UNCLEAR)
    assert app.lines == ["press tab", "press down", "press down"]
    titles = ["Open the settings", "open the mail and", "open the, uh, music."]
    assert app.list == [(title, "done") for title in titles]
    assert f'all of it is still yours to do: "{UNCLEAR}"' in model.asked[1]


def test_after_a_split_that_failed_the_model_can_do_all_of_it():
    app = App()
    bad = "task: add open the music\nact: press {}\ndone"
    play(app, model := Script(bad.format("tab"), bad.format("up"), "act: press down\ndone"), UNCLEAR)
    assert app.lines == ["press tab", "press up", "press down"] and app.list == [(UNCLEAR, "done")]
    assert f'Do all of this yourself, and then write done: "{UNCLEAR}"' in model.asked[2]


def test_a_model_that_never_splits_right_does_not_loop_and_never_calls_it_done():
    app = App(turns_pages=True)
    model = Script(*["task: add open the music\nact: press tab\ndone"] * 9)
    play(app, model, UNCLEAR)
    assert len(model.asked) == 3 and app.list == [(UNCLEAR, "stopped")]
    assert app.why(UNCLEAR) == "It may have left out a part of this." and len(app.shown) == 1


def test_a_question_after_a_split_that_failed_keeps_all_the_words():
    app = App()
    play(app, Script("task: add open the music\nsay: Which mail?"), UNCLEAR)
    assert app.list == [(UNCLEAR, "needs_you")]


def test_a_part_that_is_a_task_already_is_not_added_again():
    tasks = Tasks()
    tasks.hear("mute it and play a song")
    tasks.begin()
    assert [tasks.tell("add", words) for words in ("play a song", "Play a song.")] == ["", ""]
    assert (tasks.now.title, [task.title for task in tasks.waiting]) == ("mute it and", ["play a song"])


def test_live_turned_off_leaves_nothing_open_on_the_users_list():
    app = App()
    model = Script("task: add go up\nact: press tab\nthinks")

    async def run():
        talking = asyncio.create_task(talk(app, model, "go to the end and go up"))
        await until(lambda: app.lines and len(app.rows) == 2)
        agent = app.session.live
        await app.session.live_stop()
        talking.cancel()
        assert agent.closed

    asyncio.run(run())
    assert app.list == [("go to the end and", "stopped"), ("go up", "stopped")]
    assert app.why("go up") == "Live was turned off."


# ------------------------------------------------------------------ what the user says stays with the user
def test_other_clients_and_the_planner_never_get_what_the_user_says_to_live(capsys):
    """An MCP client lists, observes and asks by id while one Live task runs, one waits, and after both ended."""
    app, got = App(), []

    class Bridge:  # to the brain of the app, as the control socket is
        async def call(self, op, **args):
            return await app.session.call(op, **args)

        async def close(self):
            pass

    async def ask():
        async with create_connected_server_and_client_session(build(Bridge())) as other:
            got.append((await other.call_tool("cantata_observe", {})).content[0].text)
            got.append(str((await other.call_tool("cantata_tasks", {})).content))
            for key in (1, 2, *app.rows):
                got.append(str((await other.call_tool("cantata_task_status", {"id": key})).content))
        got.append(app.session.tasks.summary() + str(app.session.tasks.notes()))  # in the planner's prompt

    class Asks(Script):
        async def ran(self):
            await ask()

    async def run():
        model = Asks("task: add whisper to Lena\nact: press tab\ndone", "say: Which Lena?")
        await talk(app, model, "water the plants and then whisper to Lena")
        await ask()

    asyncio.run(run())
    assert app.list == [("water the plants and then", "done"), ("whisper to Lena", "needs_you")]
    assert {row["origin"] for row in app.rows.values()} == {"live"}
    assert len(got) > 12 and json.loads(got[0])["tasks"] == []
    everything = "\n".join([*got, capsys.readouterr().err])
    assert not [word for word in ("water", "plants", "whisper", "Lena") if word in everything]


def test_a_planner_task_is_still_for_everyone():
    async def scenario():
        s, _ = mac_session()
        s.ws = app = App()
        s.tasks.add("open Music", activate=True)
        await s.publish_tasks()
        assert [task["title"] for task in await s.call("tasks")] == ["open Music"]
        assert [row["origin"] for row in app.rows.values()] == ["model"]

    asyncio.run(scenario())
