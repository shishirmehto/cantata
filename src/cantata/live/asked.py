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
QUESTION = re.compile("[?？؟]")
OWN_NAMES = ("title", "label", "placeholder")


@dataclass
class Asked:
    """What the user asked for. A request is everything said until a model turn ends, after what was left of the one
    directly before it. A turn that leaves it `open` ends nothing: what the user says next still belongs to it."""

    said: str = ""  # the request in full
    left: str = ""  # what the user said since a yes to a key that commits: the yes completes what came before it
    acted: bool = False  # a line ran for it
    ended: bool = False  # its turn ended, and the user said nothing since
    open: bool = False  # the model's last words to the user were a question, or it was cut short
    known: bool = False  # the words of what was said last are here

    def hear(self, words: str, known: bool = True) -> None:
        """What the user said, or a sound with no words."""
        if self.ended and words.strip():
            if self.acted or not self.open:
                self.said = self.left + "\n"  # without what a yes finished
            if not self.open:
                self.left = ""
            self.acted = self.ended = False
        self.said += words
        self.left += words
        self.known = known

    def told(self, words: str) -> None:
        """What the model said to the user."""
        self.open = bool(QUESTION.search(words))

    def line(self, ran: bool, committed: bool) -> None:
        """A line `ran`. `committed`: the user said yes to it, and it is a key that commits."""
        if not ran:
            self.left = self.said  # refused or failed: the next request may still be about it
            return
        self.acted, self.open = True, False  # what the model asked before is answered
        if committed and self.known:
            self.left = ""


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
