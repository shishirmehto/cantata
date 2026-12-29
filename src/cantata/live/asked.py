"""When a Live line that commits asks the user first.

Return, a typed line break and Space on a control commit what was prepared. The planner's gate judges them next to the
task. A Live line has no task, so the gate also asks `why`, which goes by what the user said (`Asked`) and by the
control that has keyboard focus. This only adds questions: what the gate asks or refuses by itself stays.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable

from ..brain.loop import TEXT_ROLES
from ..commands import Command, element_describe, element_name
from ..decide.local import readings, risky
from ..elements import names_at
from ..safety.gate import TEXT_VERBS, has_line_break

# What fields for messages and for searches are called, in the languages of the gate's risk words (decide/local.py).
MESSAGE = re.compile(
    r"messag|mensa[gj]|nachricht|comment|comentari|kommentar|\bchats?\b|сообщени|комментари|\bчат|رسال|تعليق|دردشة|"
    r"संदेश|मैसेज|टिप्पणी|चैट|消息|訊息|短信|簡訊|私信|留言|评论|評論|聊天|メッセージ|コメント|チャット|메시지|댓글|채팅"
)
SEARCH = re.compile(
    r"\bsearch|\bbusca|\bbusqueda|\bpesquis|\b(?:re)?cherch|\bsuche|durchsuch|\bпоиск|\bискать|بحث|खोज|搜索|搜尋|検索|검색"
)
OWN_NAMES = ("title", "label", "placeholder")


@dataclass
class Asked:
    """What the user asked for. A request is everything said until a model turn that ran a line ends."""

    said: str = ""  # the request in full, after what was left of the one directly before it
    left: str = ""  # what the user said since confirming a line that commits: the yes completes what came before it
    acted: bool = False  # a line ran for it
    ended: bool = False  # its turn ended too: the next words are a new request
    known: bool = False  # the words of what was said last are here

    def hear(self, words: str, known: bool = True) -> None:
        if self.ended:
            self.said, self.left, self.acted, self.ended = self.left + "\n", "", False, False
        self.said += words
        self.left += words
        self.known = known

    def line(self, cmd: Command, ran: bool, confirmed: bool) -> None:
        self.acted = self.acted or ran
        if not ran:
            self.left = self.said  # refused or failed: the next request may still be about it
        elif confirmed and (cmd.verb not in TEXT_VERBS or has_line_break(cmd.args["text"])):
            self.left = ""  # a confirmed click on Send finishes a send as Return does

    def turn_ended(self) -> None:
        self.ended = self.acted


def returns(cmd: Command) -> bool:
    """`cmd`, which types or presses Space or Return, has a Return in it."""
    if cmd.verb in TEXT_VERBS:
        return has_line_break(cmd.args["text"])
    return "return" in cmd.args.get("keys", ()) or cmd.args.get("key") == "return"


def as_reported(field: dict) -> dict:
    """A field from the app's list, named as the app reports the focused one: by one name."""
    name = next((field[k] for k in (*OWN_NAMES, "help", "ancestor") if field.get(k)), "")
    return {"role": field["role"], "title": name, "dialog": field.get("dialog", "")}


def why(cmd: Command, focus: dict, asked: Asked) -> str:
    """Why `cmd`, which types or presses Return or Space, asks before it reaches `focus`, or ""."""
    if not returns(cmd) and focus["role"] in TEXT_ROLES:
        return ""  # a space in a text field
    what = element_describe(focus)
    if returns(cmd) and ("Secure" in focus["role"] or any(MESSAGE.search(r) for r in readings(element_name(focus)))):
        return f"target is {what}"
    if risky(asked.said):
        return f"target is {what}, to send, delete, pay or sign in"
    return "" if asked.known else f"target is {what}, your words are not known"


def is_search(focus: dict, elements: Iterable[dict]) -> bool:
    """Whether the focused field is for searches, by its role or its own name. The client reports one name: that of
    something around it when the field has none. `elements`, which the app lists, keeps the two apart."""
    if focus["role"] == "AXSearchField":
        return True
    keys = (*OWN_NAMES, "help", "ancestor")
    listed = [names_at(0, 0, e) for e in elements]
    alike = [e for e in listed if e["role"] == focus["role"] and focus.get("title") in [e.get(k, "") for k in keys]]
    return bool(alike) and all(_says_search(" ".join(e.get(k, "") for k in OWN_NAMES)) for e in alike)


def _says_search(name: str) -> bool:
    """`Search messages`, but not `Message #search`: the first word says what the field is for."""
    found = [(SEARCH.search(r), MESSAGE.search(r)) for r in readings(name)]
    return any(s for s, _ in found) and not any(m and (not s or m.start() < s.start()) for s, m in found)
