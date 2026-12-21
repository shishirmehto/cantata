"""Live on a ChatGPT text model through Codex (CodexTurns): requests go to Codex as the newest
screen and text, threads stay small, and Codex can do nothing but call the Live tools.

Everything runs against FakeCodex: no test starts Codex or reads the real ~/.codex."""

import asyncio
import json
import time
from contextlib import aclosing

import pytest
from test_live_astra import bubble, frames_sent
from test_live_transcript import ScriptedSTT, jpeg, mac_session, say, take_input, until
from test_protocol_spec import errors as schema_errors

import cantata.live
from cantata.audio import app_names
from cantata.config import Config
from cantata.live import TOOLS, LiveAgent, make_backend
from cantata.live import astra, codex_turns
from cantata.live.astra import AstraLiveBackend
from cantata.live.codex_turns import CodexTurns
from cantata.live.transcript import TranscriptLiveBackend, transcript_backend
from cantata.providers import chatgpt
from cantata.providers.base import PlanLimit, ProviderError
from cantata.types import Frame


@pytest.fixture(autouse=True)
def no_real_codex(monkeypatch, tmp_path):
    """Nothing here may start Codex, look for it, or read the user's Codex folder."""

    def refuse(*args, **kwargs):
        raise AssertionError("a test tried to reach the real Codex CLI")

    for module in (chatgpt, astra, codex_turns):
        for name in ("shared_client", "launch_argv"):
            if hasattr(module, name):
                monkeypatch.setattr(module, name, refuse)
    monkeypatch.setattr(astra, "find_codex", lambda config: "/nonexistent/codex")
    monkeypatch.setattr(codex_turns, "find_codex", lambda config: "/nonexistent/codex")
    (tmp_path / "codex").mkdir()
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))  # empty: no model list
    monkeypatch.setattr("cantata.live.agent.POST_ACTION_WAIT_S", 0.05)
    monkeypatch.setattr(app_names, "installed_apps", lambda: app_names.Apps(user=[], system=[]))


# ------------------------------------------------------------------ a scripted Codex app-server
class FakeCodex:
    """The Codex app-server: each turn/start plays the next script on its thread.

    A step builds one message from (thread id, turn id); a request (a tool call) waits for
    Cantata's reply before the next step, as Codex does. An asyncio.Event step waits for the event."""

    def __init__(self, *scripts, model="gpt-6.1-terra"):
        self.scripts = list(scripts)
        self.model = model
        self.login: dict | None = {"type": "chatgpt"}  # who Codex says is signed in, asked now (account/read)
        self.account = self.login  # what it said when it started
        self.closed = False
        self.requests: list[tuple[str, dict]] = []
        self.replies: list[tuple[dict, dict | None, dict | None]] = []
        self.queues: dict[str, asyncio.Queue] = {}
        self.unsubscribed: list[str] = []
        self.threads: list[str] = []  # every thread thread/start created
        self.failing_starts = 0  # thread/starts still to refuse
        self.start_gate: asyncio.Event | None = None  # set: thread/start answers once it opens
        self.turn_gate: asyncio.Event | None = None  # set: turn/start answers once it opens
        self.on_turn_start = None  # called once turn/start has answered, before the request resumes
        self._answered: dict[int, asyncio.Event] = {}
        self._threads = self._turns = 0
        self._ids = 100

    async def request(self, method, params, timeout=60):
        self.requests.append((method, params))
        if method == "thread/start":
            if self.failing_starts:
                self.failing_starts -= 1
                raise ProviderError("Codex thread/start failed: busy")
            self._threads += 1
            self.threads.append(thread_id := f"th_{self._threads}")  # Codex creates it now, and may answer later
            if self.start_gate is not None:
                await self.start_gate.wait()
            return {"thread": {"id": thread_id}, "model": self.model}
        if method == "turn/start":
            self._turns += 1
            turn_id = f"tu_{self._turns}"
            if self.turn_gate is not None:
                await self.turn_gate.wait()
            script = self.scripts.pop(0) if self.scripts else [completed()]
            asyncio.get_running_loop().create_task(self._play(params["threadId"], turn_id, script))
            if self.on_turn_start is not None:
                asyncio.get_running_loop().call_soon(self.on_turn_start)
            return {"turn": {"id": turn_id}}
        return {}

    async def _play(self, thread_id, turn_id, script):
        await asyncio.sleep(0)
        for step in script:
            if isinstance(step, asyncio.Event):
                await step.wait()
                continue
            msg = step(thread_id, turn_id)
            if "id" in msg:
                self._ids += 1
                msg["id"] = self._ids
                self._answered[msg["id"]] = asyncio.Event()
            if (queue := self.queues.get(thread_id)) is None:
                return
            queue.put_nowait(msg)
            if "id" in msg:
                await self._answered[msg["id"]].wait()

    async def read_account(self):
        self.requests.append(("account/read", {}))
        self.account = self.login
        return self.account

    async def reply(self, request, result=None, error=None):
        self.replies.append((request, result, error))
        if (answered := self._answered.get(request.get("id"))) is not None:
            answered.set()

    def subscribe(self, thread_id):
        self.queues[thread_id] = asyncio.Queue()
        return self.queues[thread_id]

    def unsubscribe(self, thread_id):
        self.queues.pop(thread_id, None)
        self.unsubscribed.append(thread_id)

    def sent(self, method: str) -> list[dict]:
        return [p for m, p in self.requests if m == method]


def call(tool, args, namespace=None):
    return lambda th, tu: {"id": 0, "method": "item/tool/call", "params": {
        "threadId": th, "turnId": tu, "callId": "call_x", "namespace": namespace, "tool": tool, "arguments": args}}  # fmt: skip


def note(method, **params):
    return lambda th, tu: {"method": method, "params": {"threadId": th, "turnId": tu, **params}}


def asks(method, **params):
    return lambda th, tu: {"id": 0, "method": method, "params": {"threadId": th, "turnId": tu, **params}}


def tokens(total, inp=0, cached=0, out=0, reasoning=0):
    last = {"totalTokens": inp + out, "inputTokens": inp, "cachedInputTokens": cached, "cacheWriteInputTokens": 0,
            "outputTokens": out, "reasoningOutputTokens": reasoning}  # fmt: skip
    return note("thread/tokenUsage/updated", tokenUsage={"total": {"totalTokens": total}, "last": last, "modelContextWindow": 500000})  # fmt: skip


def started(kind, **item):
    return note("item/started", item={"type": kind, "id": "item_1", **item})


def failed(info, message):
    return note("error", error={"message": message, "codexErrorInfo": info, "additionalDetails": None}, willRetry=False)


def completed(status="completed", error=None):
    return lambda th, tu: {"method": "turn/completed", "params": {"threadId": th, "turn": {"id": tu, "status": status, "error": error}}}  # fmt: skip


def frame(n: int) -> Frame:
    return Frame(jpeg(), 1280, 800, float(n), seq=n)


async def opened(codex: FakeCodex, **kw) -> CodexTurns:
    turns = CodexTurns(client=codex, **kw)
    await turns.open("Live prompt", TOOLS)
    return turns


async def drive(turns: CodexTurns, text: str, screen: Frame | None, answer=None) -> list:
    """One request as TranscriptLiveBackend runs it: each tool call answered with answer(name, args),
    which gives (result, the screen after it, what the user said meanwhile)."""
    answer = answer or (lambda name, args: ({"ok": True}, None, ""))
    events, replies = [], []
    async with asyncio.timeout(5):
        async with aclosing(turns.turn(text, screen)) as stream:
            async for ev in stream:
                events.append(ev)
                if ev.kind == "tool_call":
                    result, after, said = answer(ev.name, ev.args)
                    replies.append(asyncio.create_task(turns.tool_result(ev.call_id, ev.name, result, after, said)))
        await asyncio.gather(*replies)
    return events


def tool_replies(codex: FakeCodex) -> list[dict]:
    return [result for request, result, _ in codex.replies if request["method"] == "item/tool/call"]


# ------------------------------------------------------------------ requests and tool calls
def test_a_request_goes_to_codex_as_the_newest_screen_and_text_after_a_fixed_header():
    codex = FakeCodex([completed()])

    async def run():
        turns = await opened(codex)
        await drive(turns, "/compact open a tab", frame(1))

    asyncio.run(run())
    (start,) = codex.sent("thread/start")
    assert start["baseInstructions"].startswith("You are running inside Cantata through the Codex CLI")
    assert start["baseInstructions"].endswith("Live prompt")
    assert (start["model"], start["sandbox"], start["approvalPolicy"], start["ephemeral"]) == (
        "gpt-6.1-terra",
        "read-only",
        "never",
        True,
    )
    assert [t["name"] for t in start["dynamicTools"]] == [t.name for t in TOOLS]
    (turn,) = codex.sent("turn/start")
    assert (turn["threadId"], turn["effort"]) == ("th_1", "low")
    assert turn["input"] == [
        {"type": "image", "url": frame(1).data_url()},
        {
            "type": "text",
            "text": "Cantata Live, request 1.\n\nWhat the user said (transcribed on the Mac):\n/compact open a tab\n\n"
            "The image is the current screen.",
            "text_elements": [],
        },
    ]


def test_tool_calls_become_live_tools_and_results_go_back_with_the_screen_after_and_what_the_user_said():
    codex = FakeCodex([call("act", {"lines": ["press cmd+t"]}), call("say", '{"text": "Done"}'), completed()])

    def answer(name, args):
        if name == "act":
            return {"ok": True, "done": ["press cmd+t (ok)"]}, frame(2), "/stop, open Mail instead"
        return {"ok": False, "error": "busy"}, None, ""

    async def run():
        turns = await opened(codex)
        return await drive(turns, "open a tab", frame(1), answer)

    events = asyncio.run(run())
    assert [(e.name, e.args) for e in events if e.kind == "tool_call"] == [
        ("act", {"lines": ["press cmd+t"]}),
        ("say", {"text": "Done"}),
    ]
    act, said = tool_replies(codex)
    assert act == {
        "success": True,
        "contentItems": [
            {"type": "inputText", "text": '{"ok": true, "done": ["press cmd+t (ok)"]}'},
            {
                "type": "inputText",
                "text": "The user said more while you worked (transcribed on the Mac). It may add to, correct, or "
                "cancel the request:\n/stop, open Mail instead",
            },
            {"type": "inputImage", "imageUrl": frame(2).data_url()},
        ],
    }
    assert said == {"success": False, "contentItems": [{"type": "inputText", "text": '{"ok": false, "error": "busy"}'}]}
    assert codex.sent("turn/steer") == [] and codex.sent("turn/interrupt") == []


def test_speech_during_a_turn_reaches_codex_with_the_next_tool_result_and_never_steers_or_stops_it():
    gate = asyncio.Event()
    codex = FakeCodex([gate, call("act", {"lines": ["press tab"]}), completed()])

    async def run():
        s, client = mac_session()
        turns = CodexTurns(client=codex)
        agent = LiveAgent(s, transcript_backend(turns, Config(), stt=ScriptedSTT("fill in the form", "next tab")), None, None)  # fmt: skip
        s.live = agent
        await agent.start()
        await until(lambda: agent.backend.frame is not None)
        await say(agent)
        await until(lambda: codex.sent("turn/start"))
        await say(agent)  # an instant phrase, said while the turn runs
        await until(lambda: agent.user_text == "next tab")
        gate.set()
        await until(lambda: tool_replies(codex) and not turns.running)
        await agent.close()
        return client.lines

    lines = asyncio.run(run())
    assert lines == ["press tab"]  # what was said meanwhile never ran as an instant command
    (act,) = tool_replies(codex)
    assert act["contentItems"][1]["text"].endswith("cancel the request:\nnext tab")
    assert len(codex.sent("turn/start")) == 1
    assert codex.sent("turn/steer") == [] and codex.sent("turn/interrupt") == []


def test_the_user_taking_the_mouse_mid_act_ends_the_request_and_nothing_more_acts():
    codex = FakeCodex([call("act", {"lines": ["press tab"]}), call("act", {"lines": ["press down"]}), completed()])

    async def run():
        s, client = mac_session(hold={"press tab"})
        turns = CodexTurns(client=codex)
        agent = LiveAgent(s, transcript_backend(turns, Config(), stt=ScriptedSTT("fill in the form")), None, None)
        s.live = agent
        await agent.start()
        await until(lambda: agent.backend.frame is not None)
        await say(agent)
        await until(lambda: "press tab" in client.lines)
        await take_input(s)
        await until(lambda: not agent.backend.running)
        live = s.live is agent
        await agent.close()
        return live, client.lines, turns.history

    live, lines, history = asyncio.run(run())
    assert live and lines == ["press tab"]
    assert tool_replies(codex) == [codex_turns.STOPPED_REPLY]  # Stop ended the turn before the act answered
    assert codex.sent("turn/interrupt") == [{"threadId": "th_1", "turnId": "tu_1"}]
    assert history == [("fill in the form", 'stopped by the user: act {"lines": ["press tab"]}')]


def test_a_tool_result_stopped_by_the_user_ends_the_request():
    codex = FakeCodex([call("act", {"lines": ["press tab"]}), call("act", {"lines": ["press down"]}), completed()])

    async def run():
        turns = await opened(codex)
        stopped = lambda name, args: ({"ok": False, "error": "stopped by the user"}, frame(2), "")  # noqa: E731
        return turns, await drive(turns, "fill in the form", frame(1), stopped)

    turns, events = asyncio.run(run())
    assert [e.args for e in events if e.kind == "tool_call"] == [{"lines": ["press tab"]}]
    assert codex.sent("turn/interrupt") == [{"threadId": "th_1", "turnId": "tu_1"}]
    assert turns.history == [("fill in the form", 'stopped by the user: act {"lines": ["press tab"]}')]


def test_a_tool_call_that_gets_no_answer_ends_the_request_after_the_answer_wait(monkeypatch):
    monkeypatch.setattr(codex_turns, "ANSWER_WAIT_S", 0.2)
    codex = FakeCodex([call("act", {"lines": ["press tab"]}), completed()])

    async def run():
        turns = await opened(codex)
        with pytest.raises(ProviderError) as err:
            async with asyncio.timeout(5), aclosing(turns.turn("fill in the form", frame(1))) as stream:
                async for _ in stream:
                    pass  # LiveAgent never answers the call
        return str(err.value)

    assert asyncio.run(run()) == "no result for act in 0 s"
    assert tool_replies(codex) == [codex_turns.STOPPED_REPLY]
    assert codex.sent("turn/interrupt") == [{"threadId": "th_1", "turnId": "tu_1"}]


@pytest.mark.parametrize("ending", ["a shell step", "no answer in time"])
def test_an_act_in_flight_stops_when_live_ends_the_request_itself(monkeypatch, ending):
    monkeypatch.setattr(codex_turns, "ANSWER_WAIT_S", 0.2 if ending == "no answer in time" else 60)
    codex = FakeCodex([call("act", {"lines": ["press tab", "press down", "press up"]}), completed()])

    async def run():
        s, client = mac_session(hold={"press tab"})
        turns = CodexTurns(client=codex)
        agent = LiveAgent(s, transcript_backend(turns, Config(), stt=ScriptedSTT("fill in the form")), None, None)
        s.live = agent
        await agent.start()
        await until(lambda: agent.backend.frame is not None)
        await say(agent)
        await until(lambda: "press tab" in client.lines)  # the act's first line runs
        held = s.cmd_id
        if ending == "a shell step":
            codex.queues["th_1"].put_nowait(started("commandExecution", command="ls")("th_1", "tu_1"))
        await until(lambda: not agent.backend.running)
        s.resolve(held, {"ok": True})  # the first line finishes after the request ended
        deadline = time.monotonic() + 0.3
        while time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        await agent.close()
        return client.lines

    assert asyncio.run(run()) == ["press tab"]


def test_stop_while_codex_starts_the_turn_still_interrupts_it_once_it_is_named():
    codex = FakeCodex([call("act", {"lines": ["press tab"]}), completed()])
    codex.turn_gate = asyncio.Event()

    async def run():
        turns = await opened(codex)
        request = asyncio.create_task(drive(turns, "fill in the form", frame(1)))
        await until(lambda: codex.sent("turn/start"))
        request.cancel()  # the user pressed Stop
        await asyncio.gather(request, return_exceptions=True)
        codex.turn_gate.set()  # Codex names the turn only now
        await until(lambda: codex.sent("turn/interrupt"))
        return turns

    turns = asyncio.run(run())
    assert codex.sent("turn/interrupt") == [{"threadId": "th_1", "turnId": "tu_1"}]
    assert turns.history == [("fill in the form", "stopped by the user")]


def test_stop_as_codex_names_the_turn_still_interrupts_it():
    codex = FakeCodex([call("act", {"lines": ["press tab"]}), completed()])

    async def run():
        turns = await opened(codex)
        request = asyncio.create_task(drive(turns, "fill in the form", frame(1)))
        codex.on_turn_start = request.cancel  # the user presses Stop as Codex's answer comes in
        await asyncio.gather(request, return_exceptions=True)
        await until(lambda: codex.sent("turn/interrupt"))
        return turns

    turns = asyncio.run(run())
    assert codex.sent("turn/interrupt") == [{"threadId": "th_1", "turnId": "tu_1"}]
    assert turns.history == [("fill in the form", "stopped by the user")]


def test_a_request_stops_at_its_tool_call_cap_and_both_the_user_and_the_model_hear_why():
    codex = FakeCodex(
        [note("item/agentMessage/delta", delta="Tabbing through the form.")]
        + [call("act", {"lines": [f"press {key}"]}) for key in ("tab", "down", "up")]
        + [completed()]
    )

    async def run():
        s, client = mac_session()
        sent = []
        send = client.send
        client.send = lambda msg: sent.append(msg) or send(msg)
        turns = CodexTurns(client=codex, max_calls=2)
        agent = LiveAgent(s, transcript_backend(turns, Config(), stt=ScriptedSTT("tab through the form")), None, None)
        s.live = agent
        await agent.start()
        await until(lambda: agent.backend.frame is not None)
        await say(agent)
        frames = lambda: [json.loads(m) for m in sent if isinstance(m, str)]  # noqa: E731
        await until(lambda: len(bubble(frames())) == 3 and not agent.backend.running)
        await agent.close()
        return client.lines, turns.history, bubble(frames())

    lines, history, shown = asyncio.run(run())
    assert lines == ["press tab", "press down"]
    assert tool_replies(codex)[2] == {
        "success": False,
        "contentItems": [
            {
                "type": "inputText",
                "text": "Not run: this request reached 2 tool calls, the most Cantata allows in one request, "
                "so Cantata stopped it. The user says what comes next.",
            }
        ],
    }
    assert codex.sent("turn/interrupt") == [{"threadId": "th_1", "turnId": "tu_1"}]
    assert shown == [  # the notice comes after the model's last words, so it stays up
        ("agent", "Tabbing through the form."),
        ("final", "Tabbing through the form."),
        ("say", "Cantata stopped this request after 2 steps, the most one request may take. Say what to do next."),
    ]
    steps = 'act {"lines": ["press tab"]}; act {"lines": ["press down"]}; wrote "Tabbing through the form."'
    assert history == [("tab through the form", f"stopped after 2 tool calls: {steps}")]


# ------------------------------------------------------------------ threads
def test_requests_share_a_thread_until_its_token_total_passes_the_budget_then_a_new_one_recaps_them():
    codex = FakeCodex(
        [call("act", {"lines": ["press tab"]}), tokens(600), completed()],
        [note("item/agentMessage/delta", delta="Printing now"), tokens(1300), completed()],
        [completed()],
    )

    async def run():
        turns = await opened(codex, budget=1000)
        for n, text in enumerate(("open the report", "print it", "close it"), 1):
            await drive(turns, text, frame(n))
        return turns

    turns = asyncio.run(run())
    starts = codex.sent("turn/start")
    assert [s["threadId"] for s in starts] == ["th_1", "th_1", "th_2"]
    assert turns.thread_ids == ["th_1", "th_2"] and codex.unsubscribed == ["th_1"]
    assert codex.sent("thread/unsubscribe") == [{"threadId": "th_1"}]  # Codex can unload it
    assert [[item["type"] for item in s["input"]] for s in starts] == [["image", "text"]] * 3
    assert starts[2]["input"][0]["url"] == frame(3).data_url()  # only the newest screen
    assert "Earlier requests" not in starts[1]["input"][1]["text"]  # the thread still holds them
    assert starts[2]["input"][1]["text"] == (
        "Cantata Live, request 3.\n"
        "Earlier requests, oldest first:\n"
        '- "open the report" -> completed: act {"lines": ["press tab"]}\n'
        '- "print it" -> completed: wrote "Printing now"\n'
        "\nWhat the user said (transcribed on the Mac):\nclose it\n\nThe image is the current screen."
    )


def test_a_new_thread_recaps_what_the_user_said_while_an_earlier_request_ran():
    codex = FakeCodex([call("act", {"lines": ["press cmd+o"]}), completed()], [completed()])

    async def run():
        turns = await opened(codex, budget=0)
        answer = lambda name, args: ({"ok": True}, frame(2), "no wait, the March report")  # noqa: E731
        await drive(turns, "open the April report", frame(1), answer)
        await drive(turns, "print it", frame(3))

    asyncio.run(run())
    assert codex.sent("turn/start")[1]["input"][1]["text"] == (
        "Cantata Live, request 2.\n"
        "Earlier requests, oldest first:\n"
        '- "open the April report / no wait, the March report" -> completed: act {"lines": ["press cmd+o"]}\n'
        "\nWhat the user said (transcribed on the Mac):\nprint it\n\nThe image is the current screen."
    )


def test_a_token_total_that_arrives_after_the_turn_ended_still_retires_the_thread():
    codex = FakeCodex([completed(), tokens(5000, inp=4900, out=100)], [completed()])

    async def run():
        turns = await opened(codex, budget=1000)
        await drive(turns, "first", frame(1))
        await until(lambda: not codex.queues["th_1"].empty())  # Codex sent the total after turn/completed
        await turns.warm()  # the user starts to speak
        await until(lambda: len(codex.sent("thread/start")) == 2)
        return await drive(turns, "second", frame(2))

    events = asyncio.run(run())
    assert [s["threadId"] for s in codex.sent("turn/start")] == ["th_1", "th_2"]
    assert len(codex.sent("thread/start")) == 2  # the one warm() started
    assert [(e.usage.in_text, e.usage.out_text) for e in events if e.kind == "usage"] == [(4900, 100)]


def test_a_zero_budget_starts_a_fresh_thread_for_every_request():
    codex = FakeCodex()

    async def run():
        turns = await opened(codex, budget=0)
        for n in range(1, 4):
            await drive(turns, f"request {n}", frame(n))
        return turns

    turns = asyncio.run(run())
    assert [s["threadId"] for s in codex.sent("turn/start")] == ["th_1", "th_2", "th_3"]
    assert turns.thread_ids == ["th_1", "th_2", "th_3"]


def test_warm_starts_the_next_thread_once_while_the_user_speaks_and_the_next_request_uses_it():
    codex = FakeCodex()

    async def run():
        turns = await opened(codex, budget=0)
        await turns.warm()  # the thread from open has served nothing yet
        unused = len(codex.sent("thread/start"))
        await drive(turns, "first", frame(1))
        codex.start_gate = asyncio.Event()
        await asyncio.gather(turns.warm(), turns.warm())  # two utterances begin
        second = asyncio.create_task(drive(turns, "second", frame(2)))
        await asyncio.sleep(0.01)
        await turns.warm()  # speech during the request
        codex.start_gate.set()
        await second
        await turns.warm()
        await until(lambda: len(codex.sent("thread/start")) == 3)
        methods = [m for m, _ in codex.requests if m in ("thread/start", "turn/start")]
        await drive(turns, "third", frame(3))
        return unused, methods, [m for m, _ in codex.requests if m in ("thread/start", "turn/start")]

    unused, warmed, everything = asyncio.run(run())
    assert unused == 1
    assert warmed == ["thread/start", "turn/start", "thread/start", "turn/start", "thread/start"]
    assert everything == warmed + ["turn/start"]  # the third request paid no thread/start
    assert [s["threadId"] for s in codex.sent("turn/start")] == ["th_1", "th_2", "th_3"]


def test_a_thread_that_starts_after_live_closed_is_unloaded_too():
    codex = FakeCodex()

    async def run():
        turns = await opened(codex, budget=0)
        await drive(turns, "first", frame(1))
        codex.start_gate = asyncio.Event()
        await turns.warm()  # the user starts to speak: the next thread starts
        await until(lambda: len(codex.threads) == 2)
        await turns.close()  # ... and turns Live off
        codex.start_gate.set()  # Codex answers: the thread exists
        await until(lambda: len(codex.sent("thread/unsubscribe")) == 2)

    asyncio.run(run())
    assert [p["threadId"] for p in codex.sent("thread/unsubscribe")] == codex.threads == ["th_1", "th_2"]


def test_a_failed_warm_start_does_not_stop_the_next_request():
    codex = FakeCodex()

    async def run():
        turns = await opened(codex, budget=0)
        await drive(turns, "first", frame(1))
        codex.failing_starts = 1
        await turns.warm()
        await until(lambda: len(codex.sent("thread/start")) == 2)
        await asyncio.sleep(0)
        await drive(turns, "second", frame(2))

    asyncio.run(run())
    assert len(codex.sent("thread/start")) == 3
    assert [s["threadId"] for s in codex.sent("turn/start")] == ["th_1", "th_2"]


def test_a_request_after_codex_stopped_starts_it_again_on_a_new_thread(monkeypatch):
    first, second = FakeCodex([completed()]), FakeCodex([completed()], model="gpt-6.1-terra-2026-12")
    started = []

    async def shared_client(argv, cwd):
        started.append(argv)
        return second

    monkeypatch.setattr(codex_turns, "shared_client", shared_client)

    async def run():
        turns = CodexTurns(client=first, argv=["/nonexistent/codex", "app-server"])
        await turns.open("Live prompt", TOOLS)
        await drive(turns, "open a tab", frame(1))
        first.closed = True  # the Codex child exited
        return await drive(turns, "and another", frame(2))

    events = asyncio.run(run())
    assert started == [["/nonexistent/codex", "app-server"]]
    assert (len(first.sent("turn/start")), len(second.sent("thread/start")), len(second.sent("turn/start"))) == (
        1,
        1,
        1,
    )
    assert [(e.kind, e.text) for e in events if e.kind == "model"] == [("model", "gpt-6.1-terra-2026-12")]


def test_live_works_again_once_the_user_signs_in_after_codex_came_back_signed_out(monkeypatch):
    first, second = FakeCodex([completed()]), FakeCodex([completed()])
    second.account = second.login = None  # the user signed out while Codex was down

    async def shared_client(argv, cwd):
        return second

    monkeypatch.setattr(codex_turns, "shared_client", shared_client)

    async def run():
        turns = CodexTurns(client=first, argv=["/nonexistent/codex", "app-server"])
        await turns.open("Live prompt", TOOLS)
        await drive(turns, "open a tab", frame(1))
        first.closed = True
        told = [(e.kind, e.name, e.text) for e in await drive(turns, "request 2", frame(2))]
        sent = [method for method, _ in second.requests if method != "account/read"]
        second.login = {"type": "chatgpt"}  # the user runs `codex login`; Codex keeps running
        await drive(turns, "request 3", frame(3))
        return told, sent

    told, sent_signed_out = asyncio.run(run())
    assert told == [("error", "notice", codex_turns.SIGNED_OUT)]
    assert sent_signed_out == []
    assert len(second.sent("turn/start")) == 1


def test_each_request_while_codex_is_signed_out_tells_the_user_how_to_sign_in(monkeypatch):
    first, second = FakeCodex(), FakeCodex()
    second.account = second.login = None

    async def shared_client(argv, cwd):
        return second

    monkeypatch.setattr(codex_turns, "shared_client", shared_client)

    async def run():
        s, client = mac_session()
        sent = frames_sent(client)
        turns = CodexTurns(client=first, argv=["/nonexistent/codex", "app-server"])
        stt = ScriptedSTT("fill in the form", "fill in the form")
        agent = LiveAgent(s, transcript_backend(turns, Config(), stt=stt), None, None)
        s.live = agent
        await agent.start()
        await until(lambda: agent.backend.frame is not None)
        first.closed = True  # Codex exited; it comes back signed out
        said = lambda: [json.loads(m)["data"]["text"] for m in sent if '"type": "say"' in m]  # noqa: E731
        for n in (1, 2):
            await say(agent)
            await until(lambda n=n: len(said()) == n and not agent.backend.running)
        live = s.live is agent
        await agent.close()
        return live, said()

    live, said = asyncio.run(run())
    assert live
    hint = "Run `codex login` in Terminal and choose Sign in with ChatGPT."
    assert said == [f"The Codex CLI is not signed in, so Live cannot answer. {hint}"] * 2
    assert second.sent("thread/start") == second.sent("turn/start") == []


@pytest.mark.parametrize("backend", ["codex_turns", "astra"])
def test_live_starts_once_the_user_signs_in_after_a_signed_out_start(monkeypatch, backend):
    codex = FakeCodex(model="gpt-6.3-astra")
    codex.account = codex.login = None

    async def shared_client(argv, cwd):
        return codex

    monkeypatch.setattr(codex_turns, "shared_client", shared_client)
    monkeypatch.setattr(astra, "shared_client", shared_client)

    async def start():
        live = CodexTurns if backend == "codex_turns" else AstraLiveBackend
        b = live(argv=["/nonexistent/codex", "app-server"])
        try:
            await (b.open if backend == "codex_turns" else b.connect)("Live prompt", TOOLS)
        except ProviderError as exc:
            return str(exc)
        await b.close()
        return "started"

    async def run():
        out = [await start()]  # Live on while signed out
        codex.login = {"type": "chatgpt"}  # `codex login`; the same Codex keeps running
        return out + [await start()]  # Live off and on

    signed_out, started = asyncio.run(run())
    assert signed_out.startswith("the Codex CLI is not signed in. Run `codex login`")
    assert started == "started"


# ------------------------------------------------------------------ served model, plan limit, safety
def test_the_served_model_comes_from_thread_start_and_follows_a_reroute():
    codex = FakeCodex(
        [note("model/rerouted", fromModel="gpt-6.1-terra-2026-12", toModel="gpt-6.2-sol", reason="x"), completed()],
        [completed()],
        model="gpt-6.1-terra-2026-12",
    )

    async def run():
        turns = await opened(codex)
        at_open = turns.served_model
        first = await drive(turns, "open a tab", frame(1))
        second = await drive(turns, "and another", frame(2))
        return turns, at_open, first, second

    turns, at_open, first, second = asyncio.run(run())
    assert at_open == "gpt-6.1-terra-2026-12"
    assert [(e.kind, e.text) for e in first if e.kind == "model"] == [("model", "gpt-6.2-sol")]
    assert [e for e in second if e.kind == "model"] == []
    assert turns.served_model == "gpt-6.2-sol"


@pytest.mark.parametrize(
    "script",
    [
        [failed("usageLimitExceeded", "You've hit your usage limit. Try again at 5:40 PM."), completed()],
        [
            completed(
                "failed",
                {
                    "message": "You've hit your usage limit. Try again at 5:40 PM.",
                    "codexErrorInfo": "usageLimitExceeded",
                },
            )
        ],  # fmt: skip
    ],
    ids=["error notification", "failed turn"],
)
def test_a_reached_plan_limit_raises_plan_limit(script):
    codex = FakeCodex(script)

    async def run():
        turns = await opened(codex)
        with pytest.raises(PlanLimit) as err:
            await drive(turns, "open a tab", frame(1))
        return str(err.value)

    assert asyncio.run(run()) == "ChatGPT plan limit reached. You've hit your usage limit. Try again at 5:40 PM."


def test_a_rate_limit_is_an_ordinary_error_and_a_retried_error_is_none():
    codex = FakeCodex(
        [failed("rateLimitExceeded", "Rate limit reached"), completed()],
        [note("error", error={"message": "stream lost", "codexErrorInfo": None}, willRetry=True), completed()],
    )

    async def run():
        turns = await opened(codex)
        with pytest.raises(ProviderError) as err:
            await drive(turns, "open a tab", frame(1))
        await drive(turns, "open a tab", frame(2))
        return err.value

    error = asyncio.run(run())
    assert type(error) is ProviderError and str(error) == "Codex error: Rate limit reached"


@pytest.mark.parametrize(
    "step, reply",
    [
        (started("commandExecution", command="ls"), None),
        (started("mcpToolCall", server="x", tool="y"), None),
        (started("dynamicToolCall", tool="shell", arguments={}), None),
        (call("shell", {"cmd": "ls"}), (None, {"code": -32601, "message": "not supported by Cantata"})),
        (
            call("act", {"lines": ["press tab"]}, namespace="other"),
            (None, {"code": -32601, "message": "not supported by Cantata"}),
        ),  # fmt: skip
        (asks("item/commandExecution/requestApproval", itemId="i", command="ls"), ({"decision": "cancel"}, None)),
    ],
    ids=["shell", "mcp", "tool not offered", "call not offered", "namespaced call", "approval"],
)
def test_anything_but_an_offered_live_tool_stops_the_turn_with_an_error(step, reply):
    codex = FakeCodex([step, completed()], [completed()])

    async def run():
        turns = await opened(codex)
        with pytest.raises(ProviderError, match="which Cantata does not allow; the turn was stopped"):
            await drive(turns, "list my files", frame(1))
        await drive(turns, "open a tab", frame(2))

    asyncio.run(run())
    assert codex.sent("turn/interrupt") == [{"threadId": "th_1", "turnId": "tu_1"}]
    assert [(result, error) for _, result, error in codex.replies] == ([reply] if reply else [])
    assert [s["threadId"] for s in codex.sent("turn/start")] == ["th_1", "th_2"]  # the stopped thread is retired


def under(turn_id, step):
    """`step` as Codex sends it for another turn of the same thread."""

    def build(th, tu):
        msg = step(th, tu)
        msg["params"]["turnId"] = turn_id
        return msg

    return build


@pytest.mark.parametrize(
    "step, reply",
    [
        (started("commandExecution", command="ls"), None),
        (started("fileChange", changes=[]), None),
        (call("shell", {"cmd": "ls"}), (None, {"code": -32601, "message": "not supported by Cantata"})),
        (asks("item/commandExecution/requestApproval", itemId="i", command="ls"), ({"decision": "cancel"}, None)),
    ],
    ids=["shell", "patch", "call not offered", "approval"],
)
def test_anything_outside_the_allowlist_stops_the_turn_whatever_turn_it_names(step, reply):
    codex = FakeCodex([under("tu_0", step), completed()])

    async def run():
        turns = await opened(codex)
        with pytest.raises(ProviderError, match="which Cantata does not allow; the turn was stopped"):
            await drive(turns, "list my files", frame(1))

    asyncio.run(run())
    assert codex.sent("turn/interrupt") == [{"threadId": "th_1", "turnId": "tu_0"}, {"threadId": "th_1", "turnId": "tu_1"}]  # fmt: skip
    assert [(result, error) for _, result, error in codex.replies] == ([reply] if reply else [])


def test_a_step_outside_the_allowlist_that_comes_after_its_turn_ended_stops_the_next_request():
    codex = FakeCodex([completed(), started("commandExecution", command="ls")], [completed()])

    async def run():
        turns = await opened(codex)
        await drive(turns, "first", frame(1))
        await until(lambda: not codex.queues["th_1"].empty())
        with pytest.raises(ProviderError, match="Codex started a commandExecution step"):
            await drive(turns, "second", frame(2))
        await drive(turns, "third", frame(3))

    asyncio.run(run())
    assert codex.sent("turn/interrupt") == [{"threadId": "th_1", "turnId": "tu_1"}]
    assert [s["threadId"] for s in codex.sent("turn/start")] == ["th_1", "th_2"]  # the second never reached Codex


def test_each_model_call_logs_its_tokens_as_numbers_only(capsys):
    codex = FakeCodex(
        [call("act", {"lines": ['type "marmalade"']}), tokens(9000, 6100, 4096, 42, 30), completed()],
    )

    async def run():
        turns = await opened(codex)
        return await drive(turns, 'type "marmalade"', frame(1), lambda n, a: ({"ok": True}, None, "quokka"))

    events = asyncio.run(run())
    (usage,) = [e.usage for e in events if e.kind == "usage"]
    assert (usage.in_text, usage.out_text) == (6100, 42)
    logged = [line for line in capsys.readouterr().err.splitlines() if line.startswith("live: ")]
    assert "live: tokens: 6100 in (4096 cached), 42 out (30 reasoning), thread total 9000" in logged
    assert not [line for line in logged if "marmalade" in line or "quokka" in line], logged


# ------------------------------------------------------------------ routing
def models_cache(tmp_path, text: str) -> None:
    (tmp_path / "codex" / "models_cache.json").write_text(text, encoding="utf-8")


CACHE = json.dumps(
    {
        "identity": {"note": "never read"},
        "models": [
            {"slug": "gpt-6.3-astra", "input_modalities": ["text", "image", "audio"]},
            {"slug": "gpt-6.1-terra", "input_modalities": ["text", "image"]},
        ],
    }
)


def route(spec: str, silence_ms: int = 300) -> tuple[str, str, float]:
    """(backend class, its name, seconds of quiet that end an utterance)."""
    b = make_backend(spec, None, silence_ms=silence_ms)
    silence = b.silence_s if isinstance(b, AstraLiveBackend) else b.segmenter.silence_s
    if isinstance(b, TranscriptLiveBackend):
        assert isinstance(b.turns, CodexTurns)
    return type(b).__name__, b.name, silence


def test_chatgpt_live_goes_to_astra_only_for_a_model_that_hears_audio(tmp_path):
    models_cache(tmp_path, CACHE)
    assert route("chatgpt-live:gpt-6.3-astra") == ("AstraLiveBackend", "chatgpt-live:gpt-6.3-astra", 0.7)
    assert route("chatgpt-live:gpt-6.1-terra") == ("TranscriptLiveBackend", "chatgpt-live:gpt-6.1-terra", 0.7)
    assert route("astra:gpt-6.1-terra") == ("TranscriptLiveBackend", "chatgpt-live:gpt-6.1-terra", 0.7)
    assert route("chatgpt-live:gpt-9-unknown")[0] == "TranscriptLiveBackend"
    assert route("chatgpt-text-live:gpt-6.3-astra") == ("TranscriptLiveBackend", "chatgpt-text-live:gpt-6.3-astra", 0.7)  # fmt: skip
    assert route("chatgpt-text-live:") == ("TranscriptLiveBackend", "chatgpt-text-live:gpt-6.1-terra", 0.7)
    assert route("chatgpt-live:gpt-6.1-terra", silence_ms=1200)[2] == 1.2  # a longer wait in config is kept


@pytest.mark.parametrize("cache", [None, "{not json", '{"models": {"gpt-6.3-astra": ["audio"]}}', '["models"]'])
def test_without_a_readable_model_list_no_audio_leaves_the_mac(tmp_path, cache):
    if cache is not None:
        models_cache(tmp_path, cache)
    assert route("chatgpt-live:gpt-6.3-astra") == ("TranscriptLiveBackend", "chatgpt-live:gpt-6.3-astra", 0.7)


# ------------------------------------------------------------------ what the app shows
def test_live_state_names_the_served_model_and_follows_a_change(monkeypatch):
    codex = FakeCodex(
        [note("model/rerouted", fromModel="gpt-6.1-terra-2026-12", toModel="gpt-6.2-sol", reason="x"), completed()],
        model="gpt-6.1-terra-2026-12",
    )
    turns = CodexTurns(client=codex, name="chatgpt-live:gpt-6.1-terra")
    monkeypatch.setattr(cantata.live, "make_backend", lambda spec, cfg, **kw: transcript_backend(turns, cfg, stt=ScriptedSTT()))  # fmt: skip

    async def run():
        s, client = mac_session()
        sent = []
        send = client.send
        client.send = lambda msg: sent.append(msg) or send(msg)
        await s.live_start("chatgpt-live:gpt-6.1-terra")
        await until(lambda: s.live.backend.frame is not None)
        await s.live.backend.send_text("[Cantata note] Delegated task #1 ended (done): ok")
        await until(lambda: sum('"live.state"' in m for m in sent if isinstance(m, str)) == 2)
        await s.live_stop()
        return [json.loads(m) for m in sent if isinstance(m, str) and '"live.state"' in m]

    states = asyncio.run(run())
    assert [{k: f["data"].get(k) for k in ("on", "provider", "model", "fps")} for f in states] == [
        {"on": True, "provider": "chatgpt-live:gpt-6.1-terra", "model": "gpt-6.1-terra-2026-12", "fps": 4.0},
        {"on": True, "provider": "chatgpt-live:gpt-6.1-terra", "model": "gpt-6.2-sol", "fps": 4.0},
        {"on": False, "provider": "chatgpt-live:gpt-6.1-terra", "model": None, "fps": None},
    ]
    assert [schema_errors(f) for f in states] == [[], [], []]


def test_a_plan_limit_reaches_the_user_as_a_plan_limit_error():
    codex = FakeCodex([failed("usageLimitExceeded", "Try again at 5:40 PM.")])

    async def run():
        s, client = mac_session()
        sent = []
        send = client.send
        client.send = lambda msg: sent.append(msg) or send(msg)
        agent = LiveAgent(s, transcript_backend(CodexTurns(client=codex), Config(), stt=ScriptedSTT()), None, None)
        s.live = agent
        await agent.start()
        await until(lambda: agent.backend.frame is not None)
        await agent.backend.send_text("[Cantata note] Delegated task #1 ended (done): ok")
        await until(lambda: any('"say"' in m for m in sent if isinstance(m, str)))
        await agent.close()
        return [json.loads(m) for m in sent if isinstance(m, str)]

    frames = asyncio.run(run())
    text = "ChatGPT plan limit reached. Try again at 5:40 PM."
    (error,) = [f for f in frames if f["type"] == "error"]
    assert error["data"] == {"code": "plan_limit", "message": text}
    assert [f["data"] for f in frames if f["type"] == "say"] == [{"text": text}]  # what the app shows today
    assert schema_errors(error) == []


def test_the_model_that_stops_its_own_delegated_job_is_not_told_again_and_no_turn_starts_for_it(monkeypatch):
    """The model asked for the stop and was answered ok: a "task ended" note would only start a
    second Codex turn (tokens on the user's plan) to say what the model already knows, and the
    note read the task before Stop marked it, so it said "active"."""
    from cantata.providers.fake import FakeProvider

    monkeypatch.setattr(app_names, "installed_apps", lambda: app_names.Apps(user=[], system=[]))
    planner = FakeProvider(script='done "ok"\n', first_token_s=30)  # the delegated job is still thinking
    monkeypatch.setattr("cantata.server.session.get_provider", lambda *_: planner)
    gate = asyncio.Event()
    codex = FakeCodex(
        [call("task", {"op": "delegate", "text": "book the flight"}), gate, call("task", {"op": "stop"}),
         call("act", {"lines": ["press tab"]}), completed()],
    )  # fmt: skip

    async def run():
        s, client = mac_session()
        turns = CodexTurns(client=codex)
        backend = transcript_backend(turns, Config(), stt=ScriptedSTT("book the flight"))
        agent = LiveAgent(s, backend, None, None)
        s.live = agent
        await agent.start()
        await until(lambda: backend.frame is not None)
        await say(agent)
        await until(lambda: s.job is not None and not s.job.done())
        gate.set()  # the model stops the delegated job, then acts
        await until(lambda: client.lines and not backend.running)
        deadline = time.monotonic() + 0.5  # time for a note to start another turn
        while time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        texts = [item.get("text", "") for p in codex.sent("turn/start") for item in p["input"]]
        replies = [item.get("text", "") for r in tool_replies(codex) for item in r["contentItems"]]
        await agent.close()
        return client.lines, len(codex.sent("turn/start")), texts + replies

    lines, turn_starts, said_to_model = asyncio.run(run())
    assert lines == ["press tab"]
    assert turn_starts == 1
    assert not [t for t in said_to_model if "Delegated task" in t and "ended" in t]
