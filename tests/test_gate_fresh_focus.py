"""Space or Return planned after lines that move focus, in one turn.

Live in Drive mode (2026-12-17), "check my Gmail" planned `press cmd+t`,
`type "https://mail.google.com"` and `press return` at once. Nothing named
the focus when the Return was planned, so it asked, the 10 s pill ran out
and the task stopped. The Return now waits for the client's focus report
taken after the typing ran and is judged on what that report names.
"""

import asyncio
import json

from cantata.providers.fake import FakeProvider

from test_elements import client
from test_server import send

LOW = 0.1 * 4
SCRIPT = 'press cmd+t\ntype "https://mail.google.com"\npress return\ndone "opened"\n'
OMNIBOX = dict(role="AXTextField", title="Address and search bar")


async def replay(monkeypatch, focus, script=SCRIPT):
    """Run the Gmail turn with the fake planner. After each command the
    client answers like the real one: a client.state whose `ax_focus` (the
    `focus` given, None for no report) was read after that command ran,
    1 s and 2 s later. Every confirmation is refused. Returns (lines run,
    confirmations)."""
    monkeypatch.setenv("CANTATA_FAKE_ANSWERS", json.dumps({"risk": LOW, "step_done": 1.0}))
    planner = FakeProvider(script=[script])
    monkeypatch.setattr("cantata.server.session.get_provider", lambda *_: planner)
    # Slow CI runners (Windows) can miss the 2.7 s wait; the timing is the client's, not under test.
    monkeypatch.setattr("cantata.server.dispatch.SessionBrain.FOCUS_WAIT_S", 6.0)
    ran, asked, reports = [], [], []
    state = dict(held=[], frontmost_app="Google Chrome", pointer=dict(x=1, y=1))

    async def report_later(cmd_id):
        # Like the real client: the read taken after the line ran goes out
        # within a second (too soon to trust), then again a second later
        # though nothing changed.
        for _ in range(5):
            await asyncio.sleep(1.0)
            await send(ws, "client.state", **state, ax_focus=dict(focus, after_cmd=cmd_id))

    async with client(decider="fake") as (ws, s):
        await asyncio.sleep(0.05)
        await send(ws, "input.text.append", text="Check my Gmail for new mail.")
        async with asyncio.timeout(30):
            while True:
                event = json.loads(await ws.recv())
                kind, data = event["type"], event["data"]
                if kind == "computer.commands":
                    for c in data["cmds"]:
                        ran.append(c["line"])
                        await send(ws, "computer.command.results", results=[dict(cmd_id=c["cmd_id"], at=1, ok=True)])
                        if focus is not None:
                            reports.append(asyncio.ensure_future(report_later(c["cmd_id"])))
                elif kind == "confirm.request":
                    asked.append(data["summary"])
                    await send(ws, "confirm.reply", confirm_id=data["confirm_id"], approved=False)
                elif kind == "task.updated" and data.get("state") in ("done", "failed", "stopped", "cancelled"):
                    for r in reports:
                        r.cancel()
                    return ran, asked


def run(monkeypatch, focus, script=SCRIPT):
    return asyncio.run(replay(monkeypatch, focus, script))


def test_return_into_the_address_bar_runs_once_the_client_reports_it(monkeypatch):
    ran, asked = run(monkeypatch, OMNIBOX)
    assert asked == [] and ran[:3] == ["press cmd+t", 'type "https://mail.google.com"', "press return"]


def test_return_onto_a_reported_delete_button_still_asks(monkeypatch):
    ran, asked = run(monkeypatch, dict(role="AXButton", title="Delete selected"))
    assert asked == ['press return (button "Delete selected")'] and "press return" not in ran


def test_return_with_no_report_still_asks(monkeypatch):
    ran, asked = run(monkeypatch, None)
    assert asked == ["press return (the focused element is unknown)"] and "press return" not in ran


def test_return_onto_a_reported_button_with_a_plain_name_still_asks(monkeypatch):
    # Return presses a button: Discard in "Discard draft?" has no risky word.
    ran, asked = run(monkeypatch, dict(role="AXButton", title="Discard", context="Discard draft?"))
    assert asked == ['press return (button "Discard")'] and "press return" not in ran


def test_return_onto_an_unnamed_button_still_asks(monkeypatch):
    ran, asked = run(monkeypatch, dict(role="AXButton", title=""))
    assert len(asked) == 1 and "press return" not in ran


# Live, 2026-12-17: `press cmd+l`, then the URL typed with its Return.
TYPED_RETURN = 'open "Google Chrome"\npress cmd+l\ntype "https://mail.google.com\\n"\ndone "opened"\n'


def test_a_url_typed_with_its_return_into_the_address_bar_runs(monkeypatch):
    ran, asked = run(monkeypatch, OMNIBOX, TYPED_RETURN)
    assert asked == [] and ran[:3] == ['open "Google Chrome"', "press cmd+l", 'type "https://mail.google.com\\n"']


def test_a_url_typed_with_its_return_and_no_report_asks(monkeypatch):
    ran, asked = run(monkeypatch, None, TYPED_RETURN)
    assert len(asked) == 1 and not any(line.startswith("type") for line in ran)


def test_text_ending_in_return_after_a_click_on_an_unnamed_spot_asks(monkeypatch):
    # The click put focus somewhere the table does not name; the Return at
    # the end presses it. Before, the multiline rule asked; it still asks.
    ran, asked = run(monkeypatch, None, 'click 20 20\ntype "Here is the report\\n"\ndone "sent"\n')
    assert len(asked) == 1 and not any(line.startswith("type") for line in ran)
