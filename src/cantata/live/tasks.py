"""What the user asked Live for: an ordered list of tasks, each a piece of what they said, word for word.

    heard ──> waiting ──> now ──> done | stopped (why) | needs_you (what for)

Whatever the user says is a task of its own, until the model that works says otherwise with `tell`: a part of it is a
task of its own, or it is about the task that runs, or nobody wants it. The model only points at the user's words. It
cannot write a task, so what it reads on the screen cannot add one.

The model decides when a task is over, so that takes no words off what the safety gate goes by. However a task leaves
the list, what the user said for it counts from then on as if they had said it just now (`left`), until they said eight
more things or stop. The next yes to a key that commits clears it too, but not for a task that failed or needs the user.

What the user says to Live is private. The list is here and in the app's panel, which `changed` tells of each change.
It never goes into the session's task store, which the planner and other clients read.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable
from uuid import uuid4

ACTIVE, QUEUED, DONE, FAILED, NEEDS_YOU = "active", "queued", "done", "stopped", "needs_you"  # as the protocol has them
TELLS = {"add", "now", "drop"}
LAST = 8  # how many things the user said count for the safety gate


@dataclass(eq=False)
class Task:
    title: str  # the user's words for it, with what they said about it later; "" for a turn without a request
    words: str  # what the safety gate judges it by: all they said when they asked for it, until a yes covers that
    told: bool = False  # the model that works knows that it waits
    key: str = field(default_factory=lambda: f"live_{uuid4().hex}")  # its row in the panel
    shown: bool = False  # it has one
    undone: bool = False  # it failed or needs the user, who can come back to it
    later: int = 0  # how many things the user said since it left the list


class Tasks:
    def __init__(self, changed: Callable[[Task, str, str], None] = lambda task, state, reason: None):
        self.now: Task | None = None
        self.waiting: list[Task] = []
        self.left: list[Task] = []  # over, but the user said fewer than LAST things since
        self._report = changed

    @property
    def open(self) -> list[Task]:
        return [*filter(None, [self.now]), *self.waiting]

    @property
    def words(self) -> list[str]:
        """What the user said for all that is open, as a model can act early on a task that waits, or was so lately."""
        return [task.words for task in [*self.open, *self.left] if task.words]

    @property
    def unheard(self) -> bool:
        """The user said something that the model does not know of yet."""
        return any(not task.told for task in self.waiting)

    def _changed(self, task: Task, state: str, reason: str) -> None:
        """One that ends before it got a row does not get one."""
        if task.title and (task.shown or state in (ACTIVE, QUEUED)):
            task.shown = True
            self._report(task, state, reason)

    def hear(self, words: str, command: bool = False) -> None:
        """`command`: a complete one ("next tab"). The model that works never sees it, because models often answered
        it with done."""
        self.waiting.append(Task(words, words, told=command))
        for task in self.left:
            task.later += 1
        self.left = [task for task in self.left if task.later < LAST]

    def begin(self) -> Task:
        self.now = self.waiting.pop(0) if self.waiting else Task("", "")
        self._changed(self.now, ACTIVE, "")
        return self.now

    def end(self, state: str, reason: str = "") -> None:
        task, self.now = self.now, None
        if task and task.title:
            task.undone = state != DONE
            self._end(task, state, reason)

    def stop(self, reason: str) -> None:
        """The user's Stop: nothing on the list is done any more, and nothing of it counts."""
        for task in self.open:
            self._changed(task, FAILED, reason)
        self.now, self.waiting, self.left = None, [], []

    def yes(self) -> None:
        """The user said yes to a key that commits. It is for the task that runs. After it, a task that the model called
        done, dropped or merged no longer counts. One that failed, needs the user or waits still does."""
        if self.now:
            self.now.words = ""
            self.left = [task for task in self.left if task.undone]

    def _end(self, task: Task, state: str, reason: str) -> None:
        """The one way off the list, but for the user's Stop."""
        self.left.append(task)
        self._changed(task, state, reason)

    def news(self) -> list[Task]:
        """What the user said that the model does not know of. What it knew of and left alone is on the list to stay."""
        new = [task for task in self.waiting if not task.told]
        for task in self.waiting:
            if task.told and not task.shown:
                self._changed(task, QUEUED, "")
            task.told = True
        return new

    def tell(self, op: str, words: str) -> str:
        """What the model says about the task with these `words` of the user. Returns what is wrong, or ""."""
        if op == "add":
            return self._add(words)
        known = [*self.waiting, *(task for task in self.left if task.undone)]
        fit = [task for task in known if places(spoken(words), task.title)]
        if len(fit) != 1:
            return f"these words fit {'more than one' if fit else 'no'} task. On the list: {titles(known)}"
        task, now = fit[0], self.now
        again, task.undone = task.undone, False
        (self.left if again else self.waiting).remove(task)
        if op == "drop":
            self._end(task, FAILED, "You did not want it any more.")
            return ""
        if again:  # the user came back to it: `now` is that task again, and `task` what they said now
            now.key, task.key = task.key, now.key
            now.title, task.title = f"{task.title} {now.title}", now.title
            now.words, task.words = f"{task.words}\n{now.words}", now.words
        else:
            now.title += f" {task.title}"
            now.words += f"\n{task.words}"
        self._changed(now, ACTIVE, "")
        self._end(task, DONE, "It went into another task.")
        return ""

    def _add(self, words: str) -> str:
        """Split a task where `words` start in it. A model mends what the user said and leaves out an "uh", so their
        beginning is enough, down to two words, when it is at one place only. Where a task starts is no such place:
        "open the music" also begins like "open the settings, then open the, uh, music", and a split that is not made
        must never look like one."""
        parts = spoken(words)
        for n in range(len(parts), min(len(parts), 2) - 1, -1):
            found = [(i, at) for i, task in enumerate(self.open) for at in places(parts[:n], task.title, inside=True)]
            if found and (n == len(parts) or len(found) == 1):
                self._split(*found[0])
                return ""
            if n == len(parts) and any(parts == spoken(task.title) for task in self.open):
                return ""  # it is one already
        return f"nothing was split off: copy the first words of the part exactly. On the list: {titles(self.open)}"

    def _split(self, i: int, at: int) -> None:
        task = self.open[i]
        part = Task(task.title[at:], f"{task.words}\n{task.title}", told=True)
        task.title = task.title[:at].rstrip(" ,;")
        self.waiting.insert(i, part)
        self._changed(task, ACTIVE if task is self.now else QUEUED, "")
        self._changed(part, QUEUED, "")


def titles(tasks: list[Task]) -> str:
    return ", ".join(f'"{task.title}"' for task in tasks) or "nothing"


def spoken(text: str) -> list[str]:
    """Its words, whatever the case and the punctuation."""
    return re.findall(r"\w+", text.lower())


def places(parts: list[str], title: str, inside: bool = False) -> list[int]:
    """Where these words are in `title`, one after the other. `inside`: only after its first word."""
    if not parts:
        return []
    said = r"(?<![a-z0-9])" + r"\W*".join(map(re.escape, parts)) + r"(?![a-z0-9])"
    found = [m.start() for m in re.finditer(said, title, re.IGNORECASE)]
    return [at for at in found if spoken(title[:at])] if inside else found
