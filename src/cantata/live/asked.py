"""When a Live line that commits asks the user first.

Return, a typed line break and Space on a control commit what was prepared. The planner's gate judges them next to the
task. For a Live line the gate also asks `why`, which goes by the control that has keyboard focus, by the last eight
things the user said, and by what they said for every task that is open or was so lately (`Asked`). This only adds
questions: what the gate asks or refuses stays.

A model can act on a task early, or call it done too early, so a line is judged by all of them, and a yes covers one
task. That costs questions: after "delete the last word", or a yes to a click on Send, each Return outside a search field
asks during the next seven things the user says. A Live model that hears the user itself keeps no task list, and there a
yes covers all that was said before. A send with eight or more things said after it no longer asks, in a field whose
name says nothing about messages.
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
from .tasks import LAST, Tasks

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


@dataclass
class Asked:
    """What the user said last, and for their tasks. Only a yes to a key that commits takes it off, or their Stop."""

    heard: list[str] = field(default_factory=lambda: [""])  # oldest first; the last one can still get words
    later: int = 0  # how many at the end the model did not have when it wrote the line that runs
    known: bool = False  # the words of what was said last are here
    tasks: Tasks | None = None  # from a backend that keeps a list

    @property
    def said(self) -> str:
        return "\n".join([*filter(str.strip, self.heard)][-LAST:] + (self.tasks.words if self.tasks else []))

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

    def line(self) -> None:
        """The model's line starts. What waits on the list is not what it is for."""
        self.later = (len(self.tasks.waiting) if self.tasks else 0) + (not self.heard[-1].strip())

    def yes(self) -> None:
        """The user said yes to a key that commits: it covers the task that runs, and no other."""
        if self.tasks and self.tasks.now:
            self.tasks.now.words = ""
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
