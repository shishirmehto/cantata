"""Live on a text model: speech is transcribed on the Mac, instant commands run without a model,
and everything else goes to the model with the newest screen."""

import asyncio
import json
from io import BytesIO

from PIL import Image

from cantata.config import Config
from cantata.live.agent import LiveAgent
from cantata.live.fake import FakeLiveBackend
from cantata.server.session import Session
from cantata.types import Frame


class MacClient:
    """The app's side of the socket: answers each computer.commands, failing the lines in `errors`."""

    def __init__(self, errors: dict[str, str] | None = None):
        self.errors = errors or {}  # verb -> client error
        self.lines: list[str] = []
        self.session: Session | None = None

    async def send(self, msg):
        if not isinstance(msg, str):
            return
        ev = json.loads(msg)
        if ev["type"] != "computer.commands":
            return
        for item in ev["data"]["cmds"]:
            self.lines.append(item["line"])
            error = self.errors.get(item["line"].split()[0])
            reply = {"ok": False, "error": error} if error else {"ok": True}
            self.session.resolve(item["cmd_id"], reply)


def jpeg(color: str = "black", w: int = 1280, h: int = 800) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (w, h), color).save(buf, "JPEG")
    return buf.getvalue()


def mac_session(errors: dict[str, str] | None = None) -> tuple[Session, MacClient]:
    """A session with a connected app in dry-run mode, a screen frame and a pointer from an earlier push to talk."""
    client = MacClient(errors)
    s = Session(Config(provider="fake:scripted", decider="local", grounder="", live_provider="fake:fixture"), client)
    client.session = s
    s.displays = {0: {"id": 0, "origin": [0, 0], "width_pt": 1280, "height_pt": 800}}
    s.ring.push(Frame(jpeg(), 1280, 800, s.clock.now(), meta={"display": 0}))
    s.request_pointer = {"x": 100.0, "y": 100.0}  # stale by the time Live hears anything
    return s, client


def test_instant_tool_runs_a_matched_command_through_live_act_and_reports_failures():
    async def run():
        s, client = mac_session({"open": "open_not_found: no app named that"})
        agent = LiveAgent(s, FakeLiveBackend(), None, None)
        return client.lines, [
            await agent.tool_instant(text)
            for text in ("next tab", "click", "open Cloud desktop", "open the settings and turn on dark mode")
        ]

    lines, (tab, click, missing, task) = asyncio.run(run())
    assert lines == ["press control+tab", 'open "Cloud desktop"']  # never a click at the old pointer
    assert tab == {"matched": True, "ok": True, "kind": "press", "done": ["press control+tab (ok)"], "error": ""}
    assert (click["matched"], click["ok"], click["kind"], click["done"]) == (True, False, "click", [])
    assert click["error"].startswith("Point at what to click")
    assert (missing["matched"], missing["ok"], missing["kind"]) == (True, False, "open")
    assert missing["error"] == 'open "Cloud desktop" (error: open_not_found: no app named that)'
    assert task == {"ok": True, "matched": False}
