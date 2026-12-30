"""A `settled` focus report counts at once: the client has proof that the app handled the line before it.

Every other report still counts only 1.2 s after that line. The tests make that time endless
(FOCUS_REPORT_LAG_S), so a line that runs can only have been judged by a settled report.
"""

import asyncio
import json
import time

import pytest

from test_elements import client
from test_server import send

LINES = ["click 20 20", 'type "hello world"', "press return"]
FIELD = dict(role="AXTextArea", title="Message")
DELETE = dict(role="AXButton", title="Delete selected")
STATE = dict(held=[], frontmost_app="Notes", pointer=dict(x=1, y=1))


def settled(focus, cmd):
    return dict(focus, after_cmd=cmd["cmd_id"], settled=True)


async def play(monkeypatch, report, *, lag=60.0, wait=0.5, lines=LINES, refuse=None, times=1):
    """Runs `lines` one `act` call at a time. After each acknowledged command the client sends the ax_focus
    `report(cmd, ran)`, `times` times. Every question is refused. Returns (commands that reached the
    client, questions, what the caller is told, seconds from each command to the next)."""
    monkeypatch.setenv("CANTATA_FAKE_ANSWERS", json.dumps({"risk": 0.4}))
    monkeypatch.setattr("cantata.server.dispatch.FOCUS_REPORT_LAG_S", lag)
    monkeypatch.setattr("cantata.server.dispatch.SessionBrain.FOCUS_WAIT_S", wait)
    ran, asked, at, tasks = [], [], [], []

    async def tell(ws, focus):
        for _ in range(times):
            await asyncio.sleep(0.05)
            await send(ws, "client.state", **STATE, ax_focus=focus)

    async def app(ws):
        while True:
            event = json.loads(await ws.recv())
            if event["type"] == "computer.commands":
                for c in event["data"]["cmds"]:
                    ran.append(c)
                    at.append(time.monotonic())
                    result = dict(cmd_id=c["cmd_id"], at=1, ok=c["line"] != refuse)
                    if c["line"] == refuse:
                        result["error"] = "stale_target"
                    await send(ws, "computer.command.results", results=[result])
                    tasks.append(asyncio.create_task(tell(ws, report(c, ran))))
            elif event["type"] == "confirm.request":
                asked.append(event["data"]["summary"])
                await send(ws, "confirm.reply", confirm_id=event["data"]["confirm_id"], approved=False)

    async with client(decider="fake") as (ws, s):
        tasks.append(asyncio.create_task(app(ws)))
        told = []
        try:
            async with asyncio.timeout(30):
                for line in lines:
                    told += await s.call("act", lines=[line])
        finally:
            for task in tasks:
                task.cancel()
    return ran, asked, told, [b - a for a, b in zip(at, at[1:])]


def run(*args, **kw):
    return asyncio.run(play(*args, **kw))


def test_text_and_return_run_on_settled_reports_and_name_them(monkeypatch):
    ran, asked, _, _ = run(monkeypatch, lambda c, _: settled(FIELD, c), wait=20)
    assert asked == [] and [c["line"] for c in ran] == LINES
    # The client runs each line only while the element of that report has focus.
    assert [c.get("focus_after") for c in ran] == [None, ran[0]["cmd_id"], ran[1]["cmd_id"]]


def test_a_report_that_is_not_settled_does_not_count_early(monkeypatch):
    ran, asked, _, _ = run(monkeypatch, lambda c, _: dict(FIELD, after_cmd=c["cmd_id"]))
    assert [c["line"] for c in ran] == ["click 20 20"]
    assert asked[0] == 'type "hello world" (the focused element is unknown)'


def test_an_app_that_reports_nothing_settled_waits_1_2_s_as_before(monkeypatch):
    # An older app sends the same focus again and again.
    ran, asked, _, gaps = run(monkeypatch, lambda c, _: dict(FIELD, after_cmd=c["cmd_id"]), lag=1.2, wait=20, times=60)
    assert asked == [] and [c["line"] for c in ran] == LINES
    assert all(gap >= 1.2 for gap in gaps)
    assert not any("focus_after" in c for c in ran)


def test_a_settled_report_for_an_earlier_line_does_not_count(monkeypatch):
    # Two lines close together: the app settled the click, and the text may have moved focus since.
    ran, asked, _, _ = run(monkeypatch, lambda c, ran: settled(FIELD, ran[0]))
    assert [c["line"] for c in ran] == LINES[:2]
    assert asked == ["press return (the focused element is unknown)"]


def test_a_settled_report_of_a_button_asks_with_its_name(monkeypatch):
    ran, asked, _, _ = run(monkeypatch, lambda c, ran: settled(FIELD if len(ran) == 1 else DELETE, c), wait=20)
    assert [c["line"] for c in ran] == LINES[:2]
    assert asked == ['press return (button "Delete selected")']


@pytest.mark.parametrize(
    "claim",
    [
        dict(settled=True),  # it names no command
        dict(settled=True, after_cmd="c_999999999999"),  # a command this session never sent
        dict(settled="true", after_cmd="c_000000000001"),
        dict(settled=1, after_cmd="c_000000000001"),
    ],
)
def test_a_settled_report_that_proves_nothing_does_not_count(monkeypatch, claim):
    ran, asked, _, _ = run(monkeypatch, lambda c, _: dict(FIELD, **claim), lines=LINES[:2])
    assert [c["line"] for c in ran] == ["click 20 20"] and len(asked) == 1


def test_the_caller_hears_that_focus_moved_before_the_return(monkeypatch):
    ran, asked, told, _ = run(monkeypatch, lambda c, _: settled(FIELD, c), wait=20, refuse="press return")
    assert asked == [] and told[-1] == "press return (error: stale_target)"
