"""When a Live line that commits asks the user first.

Return, a typed line break and Space on a control commit what was prepared. The planner's gate judges them next to the
task. A Live line has no task, so the gate also asks `why`, which goes by the control that has keyboard focus and by
the last eight things the user said (`Asked`). This only adds questions: what the gate asks or refuses stays.

Cantata cannot tell which request a line belongs to, so it does not guess. That costs a question now and then: after
"did Lena reply?", or a yes to a click on Send, Return outside a search field may ask during the next seven things the
user says. It also has a limit: a send with eight or more things said after it no longer asks, in a field whose name
says nothing about messages.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable

from ..brain.loop import TEXT_ROLES
from ..commands import Command, element_describe, element_name
from ..decide.local import readings, risky
from ..elements import names_at
from ..safety.gate import CHORD_MODIFIERS, TEXT_VERBS, has_line_break

# What fields for messages and for searches are called, in the languages of the gate's risk words (decide/local.py).
MESSAGE = re.compile(
    r"messag|mensa[gj]|nachricht|comment|comentari|kommentar|\bchats?\b|сообщени|комментари|\bчат|رسال|تعليق|دردشة|"
    r"संदेश|मैसेज|टिप्पणी|चैट|消息|訊息|短信|簡訊|私信|留言|评论|評論|聊天|メッセージ|コメント|チャット|메시지|댓글|채팅"
)
SEARCH = re.compile(
    r"\bsearch|\bbusca|\bbusqueda|\bpesquis|\b(?:re)?cherch|\bsuch(?:e|leiste)|durchsuch|\bпоиск|\bискать|بحث|खोज|"
    r"搜索|搜尋|検索|검색"
)
VERB_LAST = re.compile("[ऀ-ॿぁ-ヿ가-힣]|nachrichten durchsuchen")  # from a message word on: its language, or the name
OWN_NAMES = ("title", "label", "placeholder")
LAST = 8  # how many things the user said count


@dataclass
class Asked:
    """The last things the user said. Only a yes to a key that commits takes them off the list."""

    heard: list[str] = field(default_factory=lambda: [""])  # oldest first; the last one can still get words
    later: int = 0  # how many at the end the model did not have when it wrote the line that runs
    known: bool = False  # the words of what was said last are here

    @property
    def said(self) -> str:
        return "\n".join([*filter(str.strip, self.heard)][-LAST:])

    def next(self) -> None:
        """What the user says from here on is a new thing. A sound with no words is none."""
        if self.heard[-1].strip():
            self.heard = [*self.heard[-LAST:], ""]
            self.later += 1

    def hear(self, words: str, final: bool = True) -> None:
        self.heard[-1] += words
        self.known = True
        if final:
            self.next()

    def line(self, not_given: int) -> None:
        """The model's line starts. The last `not_given` things did not reach the model yet."""
        self.later = not_given + (not self.heard[-1].strip())

    def yes(self) -> None:
        """The user said yes to a key that commits."""
        if self.known:
            self.heard = self.heard[max(0, len(self.heard) - self.later) :] or [""]
            self.later = len(self.heard)


def commits(keys: set[str], focus: dict | None) -> bool:
    """Whether `keys` commit: Return anywhere, and Space on a control. Cmd+Space opens Spotlight."""
    if "return" in keys:
        return True
    return "space" in keys and not keys & CHORD_MODIFIERS and focus is not None and focus["role"] not in TEXT_ROLES


def why(cmd: Command, focus: dict, asked: Asked) -> str:
    """Why `cmd`, which types or presses Return or Space, asks before it reaches `focus`, or ""."""
    if cmd.verb in TEXT_VERBS:
        keys = {"return" if has_line_break(cmd.args["text"]) else "space"}
    else:
        keys = set(cmd.args.get("keys") or [cmd.args["key"]])
    if not commits(keys, focus):
        return ""
    what = element_describe(focus)
    if "return" in keys and (
        "Secure" in focus["role"] or any(MESSAGE.search(r) for r in readings(element_name(focus)))
    ):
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
    """`Search messages`, but not `Message #search`: what comes first says what the field is for, and what comes last
    where the verb does (`メッセージを検索`, but not `#search へのメッセージ`)."""
    found = [(r, SEARCH.search(r), MESSAGE.search(r)) for r in readings(name)]
    return any(s for _, s, _ in found) and all(
        s and (m.start() < s.start() if VERB_LAST.match(r, m.start()) else not r[: s.start()].strip())
        for r, s, m in found
        if m
    )
