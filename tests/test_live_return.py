"""Return in Live asks before it sends, deletes, pays or signs in, and runs with no question otherwise."""

import asyncio
import json
from types import SimpleNamespace

import pytest
import test_live_names as names
from test_live_transcript import SAID, MacClient, ScriptedSTT, mac_session, speech, until

from cantata import instant
from cantata.live.agent import LiveAgent
from cantata.live.base import LiveEvent
from cantata.live.resolve import Resolver
from cantata.live.transcript import TranscriptLiveBackend
from cantata.providers.base import ProviderError

MESSAGE = {"role": "AXTextArea", "label": "Message", "x": 100, "y": 700, "w": 600, "h": 40}
NOTE = {"role": "AXTextArea", "label": "Note", "x": 100, "y": 600, "w": 600, "h": 40}
SEARCH = {"role": "AXTextField", "label": "Search", "x": 100, "y": 10, "w": 300, "h": 30}
ADDRESS = {"role": "AXTextField", "label": "Address and search bar", "x": 500, "y": 60, "w": 500, "h": 30}
FIND = {"role": "AXTextField", "label": "Find", "x": 900, "y": 110, "w": 200, "h": 30}
RESULT = {"role": "AXLink", "title": "Lisbon trams", "x": 100, "y": 200, "w": 300, "h": 30}
LENA = {"role": "AXButton", "title": "Lena Ortiz", "x": 100, "y": 300, "w": 300, "h": 30}
SCREEN = [MESSAGE, NOTE, SEARCH, ADDRESS, FIND, RESULT, LENA]
SHORTCUTS = {"press cmd+t": ADDRESS, "press cmd+l": ADDRESS, "press cmd+f": FIND}  # where they put keyboard focus


class Mac(MacClient):
    """The app in Background mode. Focus follows the lines it runs, and it reports focus as the real app does: by one
    name, which for a field with no name of its own is the name of something around it."""

    def __init__(self, screen, focus, approve):
        super().__init__()
        self.screen, self.focus, self.approve = screen, focus, approve
        self.asked: list[str] = []
        self.ran = ""  # the last command it ran

    async def send(self, msg):
        ev = json.loads(msg) if isinstance(msg, str) else {"type": ""}
        if ev["type"] == "ax.query":
            self.session.resolve(ev["data"]["query_id"], {"elements": self.screen, "frame": [1280, 800]})
        elif ev["type"] == "confirm.request":
            self.asked.append(ev["data"]["summary"])
            self.session.resolve(ev["data"]["confirm_id"], self.approve)
        await super().send(msg)
        for item in ev["data"]["cmds"] if ev["type"] == "computer.commands" else ():
            self.ran = item["cmd_id"]
            verb, *at = item["line"].split()
            if verb == "click":
                x, y = map(int, at[:2])
                self.focus = next(e for e in self.screen if 0 <= x - e["x"] < e["w"] and 0 <= y - e["y"] < e["h"])
            self.focus = SHORTCUTS.get(item["line"], self.focus)

    async def report(self):
        while True:
            state = {"held": [], "pointer": {"x": 0, "y": 0}}
            if (f := self.focus) is not None:
                name = next((f[k] for k in ("title", "label", "placeholder", "help", "ancestor") if f.get(k)), "")
                state["ax_focus"] = {"role": f["role"], "title": name, "context": f.get("dialog", "")}
                if self.ran:
                    state["ax_focus"]["after_cmd"] = self.ran
            await self.session.receive(json.dumps({"type": "client.state", "data": state}))
            await asyncio.sleep(0.02)


def quiet(seconds):
    return bytes(2 * int(seconds * 24000))


VOICE, COUGH = quiet(0.3) + speech(0.4), quiet(0.3) + speech(0.05) + quiet(0.9)


async def listen(backend, pcm):
    for i in range(0, len(pcm), 4800):  # 100 ms chunks, as the app sends them
        await backend.send_audio(pcm[i : i + 4800], 24000)


def halves(text):
    """A transcript in two pieces, cut anywhere, with whether each is the last."""
    n = len(text) // 2
    return (text[:n], False), (text[n:], True)


class Gemini(names.Gemini):
    async def hears(self, text):
        await self.starts_to_speak()
        for piece, last in halves(text):
            await self.inbox.put({"serverContent": {"inputTranscription": {"text": piece, "finished": last}}})
        return 2

    async def starts_to_speak(self):
        await self.inbox.put({"voiceActivity": {"type": "ACTIVITY_START"}})

    async def coughs(self):
        await self.starts_to_speak()
        await self.inbox.put({"voiceActivity": {"type": "ACTIVITY_END"}})

    async def says(self, text):
        await self.inbox.put({"serverContent": {"outputTranscription": {"text": text}}})

    async def cut_short(self):
        await self.inbox.put({"serverContent": {"interrupted": True}})
        await self.ends()

    async def ends(self):
        await self.inbox.put({"serverContent": {"turnComplete": True}})


class OpenAI(names.OpenAI):
    async def hears(self, text):
        await self.starts_to_speak()
        kind = "conversation.item.input_audio_transcription"
        for piece, _ in halves(text):
            await self.inbox.put(json.dumps({"type": f"{kind}.delta", "delta": piece}))
        await self.inbox.put(json.dumps({"type": f"{kind}.completed", "transcript": text}))
        return 3

    async def starts_to_speak(self):
        await self.inbox.put(json.dumps({"type": "input_audio_buffer.speech_started"}))

    async def coughs(self):
        await self.starts_to_speak()
        await self.inbox.put(json.dumps({"type": "input_audio_buffer.speech_stopped"}))
        done = {"type": "conversation.item.input_audio_transcription.completed", "transcript": ""}
        await self.inbox.put(json.dumps(done))

    async def calls(self, name, args):
        await super().calls(name, args)
        await self.ends()  # one response per step: the result of a call starts the next

    async def says(self, text):
        await self.inbox.put(json.dumps({"type": "response.output_text.delta", "delta": text}))

    async def cut_short(self):
        await self.ends("cancelled")

    async def ends(self, status="completed"):
        await self.inbox.put(json.dumps({"type": "response.done", "response": {"status": status}}))


class Astra(names.Astra):
    """Astra gets the audio itself: Cantata never has the user's words."""

    async def hears(self, text):
        await listen(self, SAID)
        await until(lambda: self.turn_id)
        return 1

    async def ends(self):
        turn = {"id": self.turn_id, "status": "completed"}
        await self.codex.queue.put({"method": "turn/completed", "params": {"turn": turn}})


class Text(TranscriptLiveBackend):
    """The transcript core. The test is the text model: it makes the calls and ends the turn."""

    served_model = ""

    def __init__(self):
        self.inbox, self.results, self.answered = asyncio.Queue(), [], asyncio.Event()
        self.name = "claude-code-live:sonnet"
        super().__init__(self, ScriptedSTT())

    async def open(self, system, tools):
        return None

    async def warm(self):
        return None

    async def turn(self, text, frame, notes=()):
        while (call := await self.inbox.get()) is not None:
            if isinstance(call, Exception):
                raise call
            self.answered.clear()
            yield LiveEvent("tool_call", call_id=f"c{len(self.results)}", name=call[0], args=call[1])
            await self.answered.wait()

    async def tool_result(self, call_id, name, result, frame, said="", notes=()):
        self.results.append(result)
        self.answered.set()

    async def close(self):
        if not self.closed:
            await super().close()

    async def hears(self, text):
        self.stt.texts.append(text)
        await listen(self, SAID)
        return 1

    async def starts_to_speak(self):
        await listen(self, VOICE)

    async def coughs(self):
        await listen(self, COUGH)

    async def calls(self, name, args):
        await self.inbox.put((name, args))

    async def says(self, text):
        await self.calls("say", {"text": text})

    async def cut_short(self):
        await self.inbox.put(ProviderError("the model is not answering"))

    async def ends(self):
        await self.inbox.put(None)


BACKENDS = {"gemini": Gemini, "openai": OpenAI, "astra": Astra, "text": Text}
ENDS = object()  # the model's turn ends
SPEAKS = object()  # the user starts to speak: the words come later
CUT = object()  # it ends early: the user speaks over it, or the model fails
COUGHS = object()  # a sound that is no speech


class SomebodyElse(str):
    """What another person says. Only my voice is on for it, and rejects it."""


async def rejects(pcm16):
    return False


class Says(str):
    """What the model says to the user."""


def acts(*lines):
    return "act", {"lines": list(lines)}


def live(
    *steps, backend="gemini", screen=SCREEN, focus=None, approve=True, capabilities=("ax.query",), mode="background"
):
    """Play a Live conversation: a string is what the user says, a tuple is a tool call of the model. Returns the app:
    what it was asked to confirm, and the lines that ran."""

    async def run():
        s, _ = mac_session()
        app = Mac(screen, focus, approve)
        s.ws, app.session = app, s
        s.modes, s.mode, s.capabilities, s.consent = {"dry-run", mode}, mode, set(capabilities), True
        model = BACKENDS[backend]()
        s.live = agent = LiveAgent(s, model, Resolver(s.ax_query, None, s.ring.newest), None)
        seen: list[str] = []
        agent._on_event = lambda ev, handle=agent._on_event: seen.append(ev.kind) or handle(ev)
        await agent.start()
        reports = asyncio.create_task(app.report())
        for step in steps:
            if step is ENDS or step is CUT:
                n = seen.count("turn_complete") + 1
                await (model.ends() if step is ENDS else model.cut_short())
                await until(lambda: seen.count("turn_complete") >= n)  # noqa: B023 - awaited here
            elif step is SPEAKS:
                n = seen.count("activity") + 1
                await model.starts_to_speak()
                await until(lambda: seen.count("activity") >= n)  # noqa: B023 - awaited here
            elif step is COUGHS:
                n = seen.count("activity") + 2
                await model.coughs()
                await until(lambda: seen.count("activity") >= n)  # noqa: B023 - awaited here
            elif isinstance(step, SomebodyElse):
                n = seen.count("activity") + 3  # the speech starts, ends and is ignored
                model.voice_gate = SimpleNamespace(check=rejects)
                await model.hears(step)
                await until(lambda: seen.count("activity") >= n)  # noqa: B023 - awaited here
                model.voice_gate = None
            elif isinstance(step, Says):
                told = "tool_call" if backend == "text" else "transcript_out"
                n, results = seen.count(told) + 1, len(model.results)
                await model.says(step)
                await until(lambda: seen.count(told) >= n)  # noqa: B023 - awaited here
                await until(lambda: backend != "text" or len(model.results) > results)  # noqa: B023 - awaited here
            elif isinstance(step, str):
                n, ran = seen.count("transcript_in"), len(agent.metrics.tool_calls)
                n += await model.hears(step)
                await until(lambda: seen.count("transcript_in") >= n)  # noqa: B023 - awaited here
                if backend == "text" and instant.match(step) and model._turn is None:  # else it waits for the turn
                    await until(lambda: len(agent.metrics.tool_calls) > ran)  # noqa: B023 - awaited here
            else:
                n = len(model.results) + 1
                await model.calls(*step)
                await until(lambda: len(model.results) >= n)  # noqa: B023 - awaited here
        reports.cancel()
        s.live = None
        await agent.close()
        app.events = seen
        return app

    return asyncio.run(run())


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr("cantata.live.agent.POST_ACTION_WAIT_S", 0.01)
    monkeypatch.setattr("cantata.server.dispatch.FOCUS_REPORT_LAG_S", 0.0)


HEARD = [b for b in BACKENDS if b != "astra"]  # the backends that give Cantata the user's words


# ------------------------------------------------------------------ each backend
@pytest.mark.parametrize("backend", HEARD)
@pytest.mark.parametrize("said", ["send it to Lena", "send"])
def test_return_asks_when_the_user_asked_to_send(said, backend):
    app = live(said, acts('click @"Note"', 'type "See you at five"', "press enter"), backend=backend)
    assert app.asked == ['press enter (textarea "Note", to send, delete, pay or sign in)']
    assert app.lines == ["click 400 620", 'type "See you at five"', "press enter"]


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("line", ["press enter", 'type "See you at five\\n"'])
def test_return_in_a_message_field_asks_whatever_was_said(backend, line):
    app = live("tell her I am on my way", acts('click @"Message"', line), backend=backend, approve=False)
    assert app.asked == [f'{line} (textarea "Message")'] and app.lines == ["click 400 720"]


@pytest.mark.parametrize("backend", HEARD)
def test_an_answer_to_the_models_question_still_counts_as_the_request_to_send(backend):
    app = live(
        "send it to Lena", ENDS, "yes, that one", acts('click @"Note"', 'type "hi"', "press enter"), backend=backend
    )
    assert len(app.asked) == 1


@pytest.mark.parametrize("backend", HEARD)
def test_a_finished_send_does_not_make_later_requests_ask(backend):
    send = ["send it to Lena", acts('click @"Note"', "press enter"), ENDS]
    app = live(
        *send, "start a new line", acts("press enter"), ENDS, "and one more", acts("press enter"), backend=backend
    )
    assert len(app.asked) == 1 and app.lines.count("press enter") == 3


@pytest.mark.parametrize("backend", BACKENDS)
def test_search_and_return_run_with_no_question(backend):
    app = live("look up Lisbon trams", acts('click @"Search"', 'type "Lisbon trams"', "press enter"), backend=backend)
    assert app.asked == [] and app.lines == ["click 250 25", 'type "Lisbon trams"', "press enter"]


# ------------------------------------------------------------------ what runs with no question
HARMLESS = {
    "search": ("look up Lisbon trams", ['click @"Search"', 'type "Lisbon trams"', "press enter"]),
    "search, one line": ("look up Lisbon trams", ['click @"Search"', 'type "Lisbon trams\\n"']),
    "address bar": ("go to example.org", ["press cmd+l", 'type "example.org"', "press enter"]),
    "new tab": ("open example.org in a new tab", ["press cmd+t", 'type "example.org"', "press enter"]),
    "find in page": ("where does it say tram", ["press cmd+f", 'type "tram"', "press enter"]),
    "open a result": ("open the first result", ['click @"Lisbon trams"']),
    "shortcuts": ("a new tab, please", ["press cmd+t", "press cmd+l", "press cmd+f"]),
    "copy and paste": ("copy all of that into my note", ["press cmd+a", "press cmd+c", 'click @"Note"', "press cmd+v"]),
    "new line": ("start a new line in my note", ['click @"Note"', "press enter", 'type "Milk and eggs"']),
    "search for risky words": (
        "look up how to send a parcel",
        ['click @"Search"', 'type "parcels to Norway"', "press enter"],
    ),
    "risky words in the address bar": (
        "open the post office site",
        ["press cmd+l", 'type "example.org"', "press enter"],
    ),
    "all but the commit": (
        "send it to Lena",
        ['click @"Message"', 'type "See you at five, Lena"', "press space", 'move @"Note"', 'scroll @"Note" 0 5'],
    ),
}


@pytest.mark.parametrize("said, lines", HARMLESS.values(), ids=HARMLESS)
def test_ordinary_use_runs_with_no_question(said, lines):
    app = live(said, acts(*lines))
    assert app.asked == [] and len(app.lines) == len(lines)


def field(role="AXTextArea", **names):
    """A field the user already works in, listed as the app lists it: with text in it."""
    return {"role": role, "value": "See you at five", "x": 100, "y": 500, "w": 600, "h": 40, **names}


@pytest.mark.parametrize(
    "focus",
    [
        field("AXSearchField", title="Pages"),
        field(title="Search mail"),
        field(label="Search or start a new chat"),
        field(title="Pages", placeholder="Search"),
        field(label="Adress- und Suchleiste"),
        *(field(label=name) for name in ("Search messages", "Buscar mensajes", "搜索消息", "Поиск сообщений")),
        *(field(label=name) for name in ("Nachrichten durchsuchen", "メッセージを検索", "메시지 검색", "संदेश खोजें")),
        *(field(label=name) for name in ("Buscar", "Rechercher", "Suche", "Pesquisar", "Поиск")),
        *(field(label=name) for name in ("بحث", "खोजें", "搜索", "搜尋", "検索", "검색")),
    ],
    ids=lambda f: " ".join(filter(None, (f.get(k) for k in ("role", "title", "label", "placeholder")))),
)
def test_a_search_field_runs_return_with_no_question(focus):
    app = live("look up how to send a parcel", acts("press enter"), focus=focus, screen=[focus, NOTE])
    assert app.asked == [] and app.lines == ["press enter"]


# ------------------------------------------------------------------ what asks
@pytest.mark.parametrize(
    "said, line, focus",
    [
        ("send it", "press cmd+enter", MESSAGE),
        ("send it", "press shift+enter", NOTE),
        ("send it", "press control+enter", NOTE),
        ("send it", "hold enter", NOTE),
        ("send it", 'type "See you at five\\n"', NOTE),
        ("delete the draft", "press space", LENA),
        ("pay the bill", "press enter", LENA),
        ("log in", "press enter", field("AXTextField", title="Name")),
        ("schick es an Lena", "press enter", NOTE),
        ("take the note about the trams, " * 40 + "and send it to Lena", "press enter", NOTE),
        ("carry on", "press enter", field("AXSecureTextField", title="PIN")),
        ("carry on", "press enter", field("AXTextField", title="Name", dialog="Delete Report 12?")),
    ],
)
def test_a_line_that_commits_asks_once(said, line, focus):
    app = live(said, acts(line), focus=focus, screen=[focus, *SCREEN])
    assert len(app.asked) == 1 and app.lines == [line]


@pytest.mark.parametrize(
    "focus",
    [
        field(title="Message"),
        field(label="Type a message"),
        field(placeholder="iMessage"),
        field(label="Message #search"),
        field(label="Message to job-search"),
        *(field(label=name) for name in ("#search へのメッセージ", "search へのメッセージ", "#search 메시지")),
        *(field(label=name) for name in ("给 #search 的消息", "#खोज के लिए संदेश", "Message #検索", "Message 検索チーム")),
        field(label="Add a comment"),
        field(label="Chat"),
        *(field(label=name) for name in ("Mensaje", "Écrire un message", "Nachricht an Lena", "Mensagem", "Сообщение")),
        *(
            field(label=name)
            for name in ("اكتب رسالة", "संदेश लिखें", "输入消息", "輸入訊息", "メッセージを入力", "메시지 입력")
        ),
        field(ancestor="Messages with Lena"),
        field(ancestor="Search messages"),
    ],
    ids=lambda f: next(f[k] for k in ("title", "label", "placeholder", "ancestor") if k in f),
)
def test_a_message_field_asks(focus):
    app = live("say I am on my way", acts('type "On my way"', "press enter"), focus=focus, screen=[focus, SEARCH])
    assert len(app.asked) == 1


@pytest.mark.parametrize(
    "focus, listed",
    [
        (field(ancestor="Search"), True),  # the field has no name: something around it is called Search
        (field(help="Search"), True),
        (field(title="Research notes"), True),
        (field(title="Search"), False),  # the app does not list it, so whose name it is cannot be known
    ],
)
def test_only_the_fields_own_name_makes_it_a_search_field(focus, listed):
    screen = [{**SEARCH, "role": focus["role"]}] if focus.get("ancestor") else []
    app = live("send it to Lena", acts("press enter"), focus=focus, screen=[*screen, *([focus] if listed else [])])
    assert len(app.asked) == 1


def test_an_app_that_lists_nothing_has_no_search_fields():
    app = live("send it to Lena", acts("press enter"), focus=SEARCH, capabilities=())
    assert len(app.asked) == 1


@pytest.mark.parametrize("said", ["send it to Lena", "look up Lisbon trams"])
def test_return_with_unknown_focus_asks_as_before(monkeypatch, said):
    monkeypatch.setattr("cantata.server.dispatch.SessionBrain.FOCUS_WAIT_S", 0.2)
    app = live(said, acts("press enter"))
    assert app.asked == ["press enter (the focused element is unknown)"]


# ------------------------------------------------------------------ which request counts
OPEN_NOTE, RETURN = acts('click @"Note"'), acts("press enter")


@pytest.mark.parametrize(
    "steps, asked",
    [
        # Two people, two messages: a yes to the first is no yes to the second.
        (["send it to Lena and Sam", RETURN, RETURN], 2),
        # The model opens the chat before it asks what to write.
        (["send it to Lena", OPEN_NOTE, ENDS, "say hi", RETURN], 1),
        # A yes to what is typed is no yes to sending it.
        (["send it to Lena", acts('type "please pay by Friday"'), ENDS, "yes", RETURN], 2),
        # What comes on top of a request during its turn belongs to it.
        (["send it to Lena", RETURN, "and forward it to Sam", ENDS, "yes, Sam Reed", RETURN], 2),
        # A request that ran and committed nothing risky is over, and so is the send two requests back.
        (["send it to Lena", ENDS, "open my note", OPEN_NOTE, ENDS, "a new line", RETURN], 0),
        (["open my note", OPEN_NOTE, ENDS, "a new line", RETURN, ENDS, "one more", RETURN], 0),
    ],
)
def test_the_request_that_counts(steps, asked):
    assert len(live(*steps, focus=NOTE).asked) == asked


@pytest.mark.parametrize(
    "steps",
    [
        ["send it to Lena", RETURN, ENDS, "no, the other one", RETURN],
        ["send it to Lena", OPEN_NOTE, ENDS, "yes, that one", OPEN_NOTE, RETURN, ENDS, "no, the other one", RETURN],
    ],
)
def test_after_a_no_the_next_request_still_counts_as_the_send(steps):
    app = live(*steps, focus=NOTE, approve=False)
    assert len(app.asked) == 2 and "press enter" not in app.lines


@pytest.mark.parametrize("backend", HEARD)
def test_voices_in_the_room_during_a_long_turn_do_not_end_the_request(backend):
    steps = [step for _ in range(4) for step in (OPEN_NOTE, "mm")] + [RETURN]
    assert len(live("send it to Lena", *steps, backend=backend).asked) == 1


def test_an_instant_command_between_the_question_and_the_answer_changes_nothing():
    steps = ["send it to Lena", Says("Which Lena?"), ENDS, "scroll down", "yes, that one", RETURN]
    assert len(live(*steps, backend="text", focus=NOTE).asked) == 1


ANSWERED = [("did Lena reply?", "Yes, an hour ago."), ("what time is it?", "Ten past nine."), ("is it raining?", "No.")]


@pytest.mark.parametrize("backend", HEARD)
@pytest.mark.parametrize("answered, asked", [(ANSWERED, 0), (ANSWERED[:1], 1)])
def test_a_question_answered_in_words_is_over(answered, asked, backend):
    """Its risky word counts for the next request only."""
    questions = [step for question, answer in answered for step in (question, Says(answer), ENDS)]
    app = live(*questions, "start a new line", RETURN, ENDS, "and one more", RETURN, backend=backend, focus=NOTE)
    assert len(app.asked) == asked


@pytest.mark.parametrize("backend", HEARD)
def test_a_job_handed_to_the_planner_is_over(monkeypatch, backend):
    async def start(self, title, **kw):
        return {"task_id": self.tasks.add(title).id, "state": "active"}

    monkeypatch.setattr("cantata.server.session.Session.start", start)
    delegate = ("task", {"op": "delegate", "text": "send the weekly report to the team"})
    steps = ["send the weekly report to the team", delegate, ENDS, "what time is it?", Says("Ten past nine."), ENDS]
    assert live(*steps, "start a new line", RETURN, backend=backend, focus=NOTE).asked == []


@pytest.mark.parametrize("backend", HEARD)
@pytest.mark.parametrize(
    "first, second",
    [
        ((Says("Which Lena?"), ENDS), (Says("The first one or the second?"), ENDS)),
        ((Says("Which Lena?"), ENDS), (ENDS,)),  # it lets the user think
        ((OPEN_NOTE, Says("Which Lena?"), ENDS), (OPEN_NOTE, Says("And what should I write?"), ENDS)),
        ((Says("Which Lena?"), Says(" There are two."), ENDS), (Says("レナさんはどちらですか？"), ENDS)),
        ((CUT,), (CUT,)),
    ],
    ids=["asks", "says nothing more", "acts and asks", "asks, then says more", "cut short"],
)
def test_until_the_model_answers_or_acts_the_user_still_talks_about_the_same_request(first, second, backend):
    steps = ["send it to Lena", *first, "hm, let me see", *second, "the second one", RETURN]
    assert len(live(*steps, backend=backend, focus=NOTE).asked) == 1


@pytest.mark.parametrize("backend", HEARD)
def test_a_question_is_over_once_the_model_acts_on_the_answer(backend):
    steps = ["send it to Lena", Says("Which Lena?"), ENDS, "never mind, open my note", OPEN_NOTE, ENDS]
    more = ["scroll to the top, please", acts('scroll @"Note" 0 -5'), ENDS, "start a new line", RETURN]
    assert live(*steps, *more, backend=backend, focus=NOTE).asked == []


def test_the_answer_to_a_question_counts_all_of_the_request_it_belongs_to():
    steps = ["send it to Lena", OPEN_NOTE, ENDS, "hm", Says("The first one or the second?"), ENDS]
    assert len(live(*steps, "the second one", RETURN, focus=NOTE).asked) == 1


@pytest.mark.parametrize("backend", HEARD)
def test_a_send_with_a_yes_is_finished_even_when_the_model_asks_what_is_next(backend):
    steps = ["send it to Lena", RETURN, Says("Sent. Anything else?"), ENDS, "start a new line", RETURN]
    assert len(live(*steps, backend=backend, focus=NOTE).asked) == 1


@pytest.mark.parametrize("backend", HEARD)
def test_a_cough_that_the_model_answers_is_no_request(backend):
    steps = ["send it to Lena", OPEN_NOTE, Says("Which Lena?"), ENDS, COUGHS, OPEN_NOTE, Says("I am here."), ENDS]
    if backend == "text":  # a cough starts no turn there
        steps = steps[:5]
    assert len(live(*steps, "the second one", RETURN, backend=backend, focus=NOTE).asked) == 1


# ------------------------------------------------------------------ a request said while another turn runs
DURING = ["bring up my note", OPEN_NOTE, "send it to Lena", ENDS]  # its own turn follows
WHICH = [OPEN_NOTE, Says("Which Lena?"), ENDS]


@pytest.mark.parametrize(
    "backend, steps",
    [
        *((backend, [*DURING, *WHICH]) for backend in HEARD),
        *((backend, [*DURING, COUGHS, *WHICH]) for backend in HEARD),
        ("text", [*DURING, "mm", *WHICH]),
        # A command waits for the running turn, and what is said after it waits behind it.
        ("text", ["bring up my note", OPEN_NOTE, "next tab", "send it to Lena", ENDS, OPEN_NOTE, COUGHS, *WHICH]),
        ("text", ["bring up my note", OPEN_NOTE, "next tab", "send it to Lena", ENDS, OPEN_NOTE, "mm", *WHICH]),
    ],
)
def test_a_send_said_while_another_turn_runs_is_a_request_of_its_own(backend, steps):
    app = live(*steps, "the second one", RETURN, backend=backend, focus=NOTE)
    assert app.asked == ['press enter (textarea "Note", to send, delete, pay or sign in)']


def test_a_yes_does_not_cover_what_still_waits_for_its_turn():
    steps = ["send it to Lena", OPEN_NOTE, "next tab", "forward it to Sam", RETURN, ENDS, *WHICH, "Sam Reed", RETURN]
    assert len(live(*steps, backend="text", focus=NOTE).asked) == 2


# ------------------------------------------------------------------ which yes finishes a request
REPLY = {"role": "AXButton", "title": "Reply", "x": 700, "y": 300, "w": 80, "h": 30}
SEND = {"role": "AXButton", "title": "Send", "x": 700, "y": 400, "w": 80, "h": 30}


@pytest.mark.parametrize(
    "line",
    [
        'click @"Reply"',
        'double @"Reply"',
        'drag @"Note" @"Reply"',
        "press cmd+delete",
        'type "Dear Lena\\nsee you at five"',
    ],
)
def test_a_yes_to_anything_but_a_key_that_commits_is_no_yes_to_the_send(line):
    steps = ["reply to Lena", acts(line), OPEN_NOTE, ENDS, "say see you at five", RETURN]
    app = live(*steps, focus=NOTE, screen=[*SCREEN, REPLY])
    assert len(app.asked) == 2 and app.asked[1].startswith("press enter")


@pytest.mark.parametrize("focus", [None, field("AXTextField", title="Name", dialog="Delete Report 12?")])
def test_a_yes_to_a_space_that_presses_no_known_control_is_no_yes_to_the_send(monkeypatch, focus):
    monkeypatch.setattr("cantata.server.dispatch.SessionBrain.FOCUS_WAIT_S", 0.2)
    steps = ["send it to Lena", acts("press space"), OPEN_NOTE, ENDS, "yes, go ahead", RETURN]
    app = live(*steps, focus=focus, screen=[*SCREEN, *filter(None, [focus])])
    assert len(app.asked) == 2 and app.asked[1].startswith("press enter")


@pytest.mark.parametrize(
    "line, focus",
    [
        ("press enter", NOTE),
        ("press cmd+enter", NOTE),
        ("hold enter", NOTE),
        ("press space", SEND),
        ("press cmd+shift+d", NOTE),
    ],
)
def test_a_yes_to_a_key_that_commits_finishes_the_request(line, focus):
    steps = ["send it to Lena", acts(line), ENDS, "start a new line in my note", OPEN_NOTE, RETURN]
    assert len(live(*steps, focus=focus, screen=[*SCREEN, SEND]).asked) == 1


def test_after_a_confirmed_click_on_send_the_next_return_asks_once():
    sent = ["send it to Lena", acts('click @"Send"', 'click @"Note"'), ENDS]
    app = live(*sent, "start a new line", RETURN, ENDS, "and one more", RETURN, focus=NOTE, screen=[*SCREEN, SEND])
    assert len(app.asked) == 2 and app.lines.count("press enter") == 2


def test_a_yes_while_the_words_are_on_their_way_does_not_cover_them():
    steps = ["send it to Lena", Says("Which Lena?"), ENDS, SPEAKS, RETURN, "both of them", RETURN]
    assert len(live(*steps, focus=NOTE).asked) == 2


def test_cmd_space_is_a_shortcut_and_presses_no_control():
    app = live("send it to Lena", acts("press cmd+space"), focus=LENA, mode="drive")
    assert app.asked == [] and app.lines == ["press cmd+space"]


def test_return_said_as_an_instant_command_is_judged_too():
    assert live("press enter", backend="text", focus=NOTE).asked == []
    assert live("press enter", backend="text", focus=MESSAGE).asked == ['press return (textarea "Message")']


def test_each_instant_command_is_a_request_of_its_own():
    app = live("type reply later", "press enter", "next tab", "press enter", backend="text", focus=NOTE)
    first, second = 'type "reply later"', 'press return (textarea "Note", to send, delete, pay or sign in)'
    assert app.asked == [first, second]  # the gate itself asks for the first


# ------------------------------------------------------------------ words that are not here
EARLY = ["gemini", "openai"]  # their model can act before the transcript comes


@pytest.mark.parametrize("backend", EARLY)
@pytest.mark.parametrize("line", ["press enter", 'type "See you at five\\n"'])
def test_return_asks_while_the_words_of_the_request_are_on_their_way(line, backend):
    before = ["start a new line", RETURN, ENDS]
    app = live(*before, SPEAKS, acts(line), backend=backend, focus=NOTE)
    assert app.asked == [f'{line} (textarea "Note", your words are not known)']


def test_return_asks_when_there_are_never_any_words():
    app = live("start a new line", OPEN_NOTE, RETURN, backend="astra")
    assert app.asked == ['press enter (textarea "Note", your words are not known)']


@pytest.mark.parametrize("said, backend", [(SPEAKS, "gemini"), (SPEAKS, "openai"), ("tick the box", "astra")])
def test_space_on_a_control_asks_without_the_words(said, backend):
    app = live(said, acts("press space"), backend=backend, focus=LENA)
    assert app.asked == ['press space (button "Lena Ortiz", your words are not known)']


@pytest.mark.parametrize("backend", HEARD)
def test_space_on_a_control_runs_once_the_words_are_here_and_harmless(backend):
    app = live("tick the box", acts("press space"), backend=backend, focus=LENA)
    assert app.asked == [] and app.lines == ["press space"]


@pytest.mark.parametrize("backend", EARLY)
def test_without_the_words_only_a_commit_outside_a_search_asks(backend):
    lines = ['click @"Note"', 'type "Milk and eggs"', "press space", 'click @"Search"', 'type "trams"', "press enter"]
    app = live(SPEAKS, acts(*lines), backend=backend)
    assert app.asked == [] and len(app.lines) == len(lines)


@pytest.mark.parametrize("backend", HEARD)
def test_a_cough_does_not_leave_the_words_unknown(backend):
    app = live("start a new line", RETURN, ENDS, COUGHS, "and one more", RETURN, backend=backend, focus=NOTE)
    assert app.asked == []


@pytest.mark.parametrize("backend, asked", [("gemini", 1), ("openai", 0), ("text", 0)])
def test_a_cough_during_the_turn(backend, asked):
    """OpenAI sends an empty transcript for it. Gemini says nothing more, so it can still be speech."""
    assert len(live("start a new line", COUGHS, RETURN, backend=backend, focus=NOTE).asked) == asked


@pytest.mark.parametrize("line, focus", [("press enter", NOTE), ("press space", LENA)])
def test_with_a_transcript_core_the_words_always_come_before_the_line(line, focus):
    """Claude on the user's plan: the model gets the transcript, so what is said meanwhile is never its request."""
    app = live("go on", acts(line), SPEAKS, acts(line), backend="text", focus=focus)
    assert app.asked == [] and app.lines == [line, line]
    assert app.events.index("transcript_in") < app.events.index("tool_call")


def test_what_only_my_voice_rejects_is_no_request_and_leaves_the_words_known():
    def conversation(said_by):
        during, after = said_by("send it to everyone"), said_by("delete it all")
        steps = ["start a new line", during, RETURN, ENDS, after, "and one more", RETURN]
        return live(*steps, backend="text", focus=NOTE)

    app = conversation(SomebodyElse)
    assert app.asked == [] and app.lines == ["press enter", "press enter"]
    assert len(conversation(str).asked) == 2  # the same words from the user


# ------------------------------------------------------------------ everything else keeps its rules
def test_a_line_from_an_mcp_client_is_judged_as_before():
    async def run():
        s, _ = mac_session()
        app = Mac(SCREEN, MESSAGE, True)
        s.ws, app.session = app, s
        s.modes, s.mode, s.capabilities = {"dry-run", "background"}, "background", {"ax.query"}
        s.live = LiveAgent(s, Gemini(), Resolver(s.ax_query, None, s.ring.newest), None)
        s.live.asked.hear("send it to Lena")
        reports = asyncio.create_task(app.report())
        await asyncio.sleep(0.05)
        await s.call("act", lines=['type "hi"', "press enter"])
        reports.cancel()
        return app

    app = asyncio.run(run())
    assert app.asked == [] and app.lines == ['type "hi"', "press enter"]
