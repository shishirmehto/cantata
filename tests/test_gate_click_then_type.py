"""Clicking a spot the element table does not name, then typing a search:
every such task stopped on a confirmation for the typed text (history,
2026-12-16: `click 56 109`, `type "machine of loving grace"`, "the focused
element is unknown"). The offline check also read the task text for a pixel
click, so every click in a "submit an application" task asked.

Typing where an unnamed click put the cursor now runs unless its own words
are risky; a click is judged by what it hits. Return and Space, a click on a
named button, a typed Tab and risky words still ask."""

import asyncio

import pytest

from cantata.commands import parse_line
from cantata.decide.local import LocalDecider
from cantata.safety.gate import SafetyGate

from test_gate_round3 import DELETE, SEARCH, STATE, lag, run
from test_server import send

UNKNOWN = "(the focused element is unknown)"


def test_typing_a_search_after_clicking_an_unnamed_spot_runs(monkeypatch):
    script = 'click 30 85\nwait 800\ntype "machine of loving grace"\ndone "x"\n'
    ran, asked = run(monkeypatch, [SEARCH], [script])
    assert asked == []
    assert 'type "machine of loving grace"' in ran


def test_typing_after_clicking_a_named_button_still_asks(monkeypatch):
    script = 'click 70 72\ntype "Bob Smith"\ndone "x"\n'
    ran, asked = run(monkeypatch, [SEARCH, DELETE], [script])
    assert asked == ['click 70 72 (button "Delete selected")']


def test_a_tab_after_the_click_still_asks(monkeypatch):
    script = 'click 30 85\npress tab\ntype "Bob Smith"\ndone "x"\n'
    ran, asked = run(monkeypatch, [SEARCH], [script])
    assert asked == [f'type "Bob Smith" {UNKNOWN}']


def test_a_typed_tab_after_the_click_still_asks(monkeypatch):
    script = 'click 30 85\ntype "Jev\\t"\ntype "Bob Smith"\ndone "x"\n'
    ran, asked = run(monkeypatch, [SEARCH], [script])
    assert asked == [f'type "Bob Smith" {UNKNOWN}']


def test_return_after_the_click_still_asks(monkeypatch):
    script = 'click 30 85\ntype "Jev"\npress return\ndone "x"\n'
    ran, asked = run(monkeypatch, [SEARCH], [script])
    assert asked == [f"press return {UNKNOWN}"]
    assert "press return" not in ran


def check(line, context, **kw):
    gate = SafetyGate(None)  # the offline keyword check, as with no decider key
    return asyncio.run(gate.assess(parse_line(line), None, context, **kw))


def test_a_pixel_click_in_a_submit_task_runs_offline():
    task = "Task: we have to submit an application, open those tabs"
    assert check("click 10 10", task).action == "allow"


def test_return_in_a_send_task_still_asks_offline():
    assert check("press return", "Task: send Bob the report").action == "confirm"


def test_typed_risky_words_after_a_click_still_ask_offline():
    for text in ("pay now", "delete everything", "my password is hunter2"):
        v = check(f'type "{text}"', "Task: tidy the desktop", typed_after_click=True)
        assert v.action == "confirm", text


def test_typed_text_after_a_click_in_a_send_task_still_asks_offline():
    # Typing still reads the task: a password typed in a log-in task asks.
    v = check('type "hello there"', "Task: send Bob the report", typed_after_click=True)
    assert v.action == "confirm"


def test_a_pixel_click_in_a_submit_task_runs_with_the_local_decider():
    # With no decider key the offline checker is the configured decider.
    gate = SafetyGate(LocalDecider())
    v = asyncio.run(gate.assess(parse_line("click 10 10"), None, "Task: we have to submit an application"))
    assert v.action == "allow"


def test_a_lone_space_after_the_click_still_asks(monkeypatch):
    ran, asked = run(monkeypatch, [SEARCH], ['click 30 85\ntype " "\ndone "x"\n'])
    assert asked == [f'type " " {UNKNOWN}']


def test_typing_after_a_right_click_still_asks(monkeypatch):
    ran, asked = run(monkeypatch, [SEARCH], ['click 30 85 right\ntype "m n"\ndone "x"\n'])
    assert asked == [f'type "m n" {UNKNOWN}']


def test_typing_in_the_next_turn_after_the_click_asks(monkeypatch):
    ran, asked = run(monkeypatch, [SEARCH], ["click 30 85\n", 'type "a b"\ndone "x"\n'], step_done=0.0)
    assert asked == [f'type "a b" {UNKNOWN}']


@pytest.mark.parametrize("delay", [0.0, 0.1])  # typed line assessed before or after the click ran
def test_a_fresh_report_of_a_focused_button_after_the_click_asks(monkeypatch, delay):
    lag(monkeypatch)

    async def report_delete(ws, c, ran):
        if c["line"] == "click 30 85":
            await asyncio.sleep(0.02)
            focus = dict(role="AXButton", title="Delete selected", after_cmd=c["cmd_id"])
            await send(ws, "client.state", **STATE, ax_focus=focus)

    script = 'click 30 85\nwait 300\ntype "a b"\ndone "x"\n'
    ran, asked = run(monkeypatch, [SEARCH], [script], on_cmd=report_delete, delay_s=delay)
    assert [a.split(" (")[0] for a in asked] == ['type "a b"'] and 'type "a b"' not in ran
