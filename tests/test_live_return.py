"""Return in Live asks before it sends, deletes, pays or signs in, and runs with no question otherwise."""

import asyncio
import json

import pytest
import test_live_names as names
from test_live_transcript import SAID, MacClient, ScriptedSTT, mac_session, until

from cantata.config import Config
from cantata.live.agent import LiveAgent
from cantata.live.base import LiveEvent
from cantata.live.resolve import Resolver
from cantata.live.transcript import TranscriptLiveBackend

MESSAGE = {"role": "AXTextArea", "label": "Message", "x": 100, "y": 700, "w": 600, "h": 40}
NOTE = {"role": "AXTextArea", "label": "Note", "x": 100, "y": 600, "w": 600, "h": 40}
SEARCH = {"role": "AXTextField", "label": "Search", "x": 100, "y": 100, "w": 300, "h": 30}
ADDRESS = {"role": "AXTextField", "label": "Address and search bar", "x": 500, "y": 10, "w": 500, "h": 30}
FIND = {"role": "AXTextField", "label": "Find", "x": 900, "y": 60, "w": 200, "h": 30}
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
                self.focus = next(
                    e for e in self.screen if 0 <= x - e["x"] < e["w"] and 0 <= y - e["y"] < e["h"]
                )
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


class Gemini(names.Gemini):
    async def hears(self, text):
        half = len(text) // 2  # its transcript comes in pieces, cut anywhere
        for piece in (text[:half], text[half:]):
            await self.inbox.put({"serverContent": {"inputTranscription": {"text": piece}}})
        return 2

    async def ends(self):
        await self.inbox.put({"serverContent": {"turnComplete": True}})


class OpenAI(names.OpenAI):
    async def hears(self, text):
        await self.inbox.put(json.dumps({"type": "input_audio_buffer.speech_started"}))
        done = {"type": "conversation.item.input_audio_transcription.completed", "transcript": text}
        await self.inbox.put(json.dumps(done))
        return 1

    async def ends(self):
        await self.inbox.put(json.dumps({"type": "response.done", "response": {"status": "completed"}}))


class Astra(names.Astra):
    """Astra gets the audio itself: Cantata never has the user's words."""

    async def hears(self, text):
        for i in range(0, len(SAID), 4800):
            await self.send_audio(SAID[i : i + 4800], 24000)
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

    async def open(self, system, tools): ...

    async def warm(self): ...

    async def turn(self, text, frame, notes=()):
        while (call := await self.inbox.get()) is not None:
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
        for i in range(0, len(SAID), 4800):
            await self.send_audio(SAID[i : i + 4800], 24000)
        return 1

    async def calls(self, name, args):
        await self.inbox.put((name, args))

    async def ends(self):
        await self.inbox.put(None)


BACKENDS = {"gemini": Gemini, "openai": OpenAI, "astra": Astra, "text": Text}
ENDS = object()  # the model's turn ends


def acts(*lines):
    return list(lines)


def live(*steps, backend="gemini", screen=SCREEN, focus=None, approve=True, capabilities=("ax.query",)):
    """Play a Live conversation: a string is what the user says, a list is one `act` call of the model. Returns the app:
    what it was asked to confirm, and the lines that ran."""

    async def run():
        s, _ = mac_session()
        app = Mac(screen, focus, approve)
        s.ws, app.session = app, s
        s.modes, s.mode, s.capabilities = {"dry-run", "background"}, "background", set(capabilities)
        model = BACKENDS[backend]()
        s.live = agent = LiveAgent(s, model, Resolver(s.ax_query, None, s.ring.newest), None)
        seen: list[str] = []
        agent._on_event = lambda ev, handle=agent._on_event: seen.append(ev.kind) or handle(ev)
        await agent.start()
        reports = asyncio.create_task(app.report())
        for step in steps:
            if step is ENDS:
                n = seen.count("turn_complete") + 1
                await model.ends()
                await until(lambda: seen.count("turn_complete") >= n)  # noqa: B023 - awaited here
            elif isinstance(step, str):
                n = seen.count("transcript_in")
                n += await model.hears(step)
                await until(lambda: seen.count("transcript_in") >= n)  # noqa: B023 - awaited here
            else:
                n = len(model.results) + 1
                await model.calls("act", {"lines": step})
                await until(lambda: len(model.results) >= n)  # noqa: B023 - awaited here
        reports.cancel()
        s.live = None
        await agent.close()
        return app

    return asyncio.run(run())


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr("cantata.live.agent.POST_ACTION_WAIT_S", 0.01)
    monkeypatch.setattr("cantata.server.dispatch.FOCUS_REPORT_LAG_S", 0.0)


HEARD = [b for b in BACKENDS if b != "astra"]  # the backends that give Cantata the user's words


@pytest.mark.parametrize("backend", HEARD)
def test_return_asks_when_the_user_asked_to_send(backend):
    app = live("send it to Lena", acts('click @"Note"', 'type "See you at five"', "press enter"), backend=backend)
    assert len(app.asked) == 1 and app.lines == ["click 400 620", 'type "See you at five"', "press enter"]


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("line", ["press enter", 'type "See you at five\\n"'])
def test_return_in_a_message_field_asks_whatever_was_said(backend, line):
    app = live("tell her I am on my way", acts('click @"Message"', line), backend=backend, approve=False)
    assert len(app.asked) == 1 and app.lines == ["click 400 720"]


@pytest.mark.parametrize("backend", HEARD)
def test_an_answer_to_the_models_question_still_counts_as_the_request_to_send(backend):
    app = live(
        "send it to Lena", ENDS, "yes, that one", acts('click @"Note"', 'type "hi"', "press enter"), backend=backend
    )
    assert len(app.asked) == 1
