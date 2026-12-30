"""Accessibility element tables from the client (`ax.elements`, PROTOCOL.md).

The client reads the target app's accessibility tree into a numbered table
(id, role, name, value, enabled, rect in the frame's pixels) and pushes it
when it changes. The planner gets it next to the screenshot and may act on an
element by id (`press #12`, `type #7 "Jev"`, `focus #3`) instead of guessing
pixels. The client re-reads the element before acting and refuses with
`stale_target` when its role, name or frame changed since the table.

Privacy: tables are accepted only from a client that limits capture and input
to one target app; the client reads only that app's process. Elements whose
centre is outside the frame are dropped here as well, so nothing the
screenshot does not show reaches a model through the table.
"""

from __future__ import annotations

import asyncio
import re
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from .commands import element_name, element_role, quote

MAX_ELEMENTS = 150  # what the prompt may carry; the client sends at most this many
MAX_WIRE_ELEMENTS = 300  # a table longer than this is refused outright
MAX_TEXT = 200
PROMPT_VALUE_CHARS = 60
# help: the AX help text (tooltip); ancestor: the nearest named ancestor of an
# element without a name of its own; dialog: the title and text of the dialog,
# sheet or alert around it. The safety gate reads all three.
TEXT_KEYS = ("title", "label", "placeholder", "id", "value", "help", "ancestor", "dialog")
ACTIONABLE = {
    "AXButton",
    "AXCheckBox",
    "AXRadioButton",
    "AXMenuItem",
    "AXMenuButton",
    "AXPopUpButton",
    "AXLink",
    "AXDisclosureTriangle",
    "AXTab",
    "AXTextField",
    "AXTextArea",
    "AXSearchField",
    "AXComboBox",
    "AXCell",
    "AXRow",
    "AXSlider",
    "AXIncrementor",
    "AXColorWell",
}

_TIME = r"\d+(?::\d\d){1,2}"
CLOCK = re.compile(rf"{_TIME}(?:\s*/\s*{_TIME})?")  # a time that runs, such as 0:41 / 3:20 beside a video's buttons
CONTENT = {"AXStaticText", "AXRow", "AXCell"}  # the text to read on a screen
# Their value is only what they show. The value of any other role is input or a state: typing or a choice changes it.
SHOWN = CONTENT | {"AXButton", "AXLink", "AXMenuItem"}
# What a press on goes to the thing itself, whatever text is shown there.
SURFACES = {"AXCell", "AXRow", "AXTextField", "AXTextArea", "AXSearchField", "AXComboBox"}


def _clean_text(v: Any) -> str | None:
    """One line of printable text, capped; None when empty or not a string.
    Format characters (zero-width space and joiners, soft hyphen, direction
    marks) are dropped rather than spaced, so "Se\u200bnd" reads as Send for
    the safety gate instead of "Se nd"."""
    if not isinstance(v, str):
        return None
    kept = (ch for ch in v if unicodedata.category(ch) != "Cf")
    s = " ".join("".join(ch if ch.isprintable() else " " for ch in kept).split())
    return s[:MAX_TEXT] or None


def _int(v: Any) -> int | None:
    return v if type(v) is int and -(2**31) <= v < 2**31 else None


@dataclass
class ElementTable:
    table: str  # the client's id for this table; element commands carry it back
    frame_seq: int
    width: int  # the frame size the rects are in
    height: int
    elements: dict[int, dict]
    truncated: bool = False
    t: float = field(default_factory=time.monotonic)

    def get(self, n: int) -> dict | None:
        return self.elements.get(n)

    def shown(self, n: int) -> dict | None:
        """What `lines` gave the model as #n."""
        return self.elements.get(n) if n in list(self.elements)[:MAX_ELEMENTS] else None

    def __len__(self) -> int:
        return len(self.elements)

    def fits(self, width: int, height: int) -> bool:
        return (self.width, self.height) == (width, height)

    def lines(self, space: str = "pixels", limit: int = MAX_ELEMENTS) -> list[str]:
        """Compact prompt lines: `#2 button "Search" @734,144`.

        The point is the element's centre in the coordinate space the model
        writes (pixels or the 0-1000 grid), so it can match ids to the image.
        """
        out = []
        for n, el in list(self.elements.items())[:limit]:
            cx, cy = el["x"] + el["w"] // 2, el["y"] + el["h"] // 2
            if space == "norm1000":
                cx, cy = round(cx * 1000 / max(1, self.width)), round(cy * 1000 / max(1, self.height))
            name = element_name(el)
            line = f"#{n} {element_role(el)}"
            if name:
                line += " " + quote(name[:PROMPT_VALUE_CHARS])
            value = el.get("value")
            if value and value != name:
                line += " = " + quote(value[:PROMPT_VALUE_CHARS])
            if el.get("enabled") is False:
                line += " (disabled)"
            out.append(f"{line} @{cx},{cy}")
        return out

    def state_text(self, limit: int = 40) -> str:
        """Names and values for a decision question ("App state ...")."""
        parts = []
        for el in list(self.elements.values())[:limit]:
            name, value = element_name(el), el.get("value")
            if not (name or value):
                continue
            s = f"{element_role(el)} {quote(name[:40])}" if name else element_role(el)
            if value and value != name:
                s += f" = {quote(value[:PROMPT_VALUE_CHARS])}"
            parts.append(s)
        return "; ".join(parts)


def parse_element(e: Any, width: int, height: int) -> dict | None:
    """One element a client listed, or None when it is not on the frame: the model cannot see it, so
    it does not get it. Raises ValueError when malformed."""
    if not isinstance(e, dict):
        raise ValueError("invalid element")
    role = _clean_text(e.get("role"))
    box = [_int(e.get(k)) for k in ("x", "y", "w", "h")]
    if role is None or None in box:
        raise ValueError("invalid element")
    x, y, w, h = box
    if w <= 0 or h <= 0 or not (0 <= x + w // 2 < width and 0 <= y + h // 2 < height):
        return None
    el: dict[str, Any] = {"role": role[:64], "x": x, "y": y, "w": w, "h": h}
    for k in TEXT_KEYS:
        v = _clean_text(e.get(k))
        if v:
            el[k] = v
    if e.get("enabled") is False:
        el["enabled"] = False
    return el


def names_at(x: int, y: int, e: dict) -> dict:
    """The element a line at x y lands on, for the safety gate: its role and every text it goes by. A piece of
    text goes by what it says. Only the point counts, so an element with a malformed box keeps its name."""
    el = {k: v for k in ("role", *TEXT_KEYS) if (v := _clean_text(e.get(k)))}
    if el.get("role") == "AXStaticText" and "value" in el:
        el.setdefault("title", el["value"])
    return {"role": "", **el, "x": x, "y": y, "w": 1, "h": 1}


def covers(e: dict, x: int, y: int) -> bool:
    return e["x"] <= x < e["x"] + e["w"] and e["y"] <= y < e["y"] + e["h"]


def centre(e: dict) -> tuple[int, int]:
    return e["x"] + e["w"] // 2, e["y"] + e["h"] // 2


def parts_at(el: dict, listed: Iterable[dict], x: int, y: int) -> list[dict]:
    """What a press at x y on `el` lands on besides it, smallest first: each control under the point, whatever was
    picked, and the text shown there. The text of a row or a field does not count: a mail about sending is not a
    Send button. Another field under a field counts: one of them takes the typing. An `el` without a role is only
    a description: the row or field there counts too."""
    under = sorted((e for e in listed if e != el and covers(e, x, y)), key=lambda e: e["w"] * e["h"])
    controls = [e for e in under if e["role"] in ACTIONABLE - SURFACES]
    surfaces = [e for e in under if e["role"] in SURFACES]
    on_control = controls or el.get("role") in ACTIONABLE - SURFACES
    if on_control or not (surfaces or el.get("role") in SURFACES):
        controls += [e for e in under if e["role"] in ("AXStaticText", "AXImage")]
    if el.get("role") in SURFACES - CONTENT:
        surfaces = [e for e in surfaces if e["role"] not in CONTENT]
    elif el.get("role"):
        surfaces = []
    return controls + surfaces


def pressed(el: dict, listed: Iterable[dict], x: int, y: int) -> list[dict]:
    """What a press at x y on `el` lands on, for the safety gate: `el` and what else is there, each a target of
    its own, by its own name and dialog."""
    return [names_at(x, y, e) for e in (el, *parts_at(el, listed, x, y))]


def found_again(el: dict, then: Iterable[dict], now: Iterable[dict], mine: Sequence[dict] = ()) -> dict | None:
    """`el`, listed among `then`, as it is listed `now`: with the same role, names and frame (within a pixel, as in
    the client's ElementCheck), and nothing new where a press on it lands. Else None. None too when it may belong to
    something else now, as in a list that a new row pushed on:
    - It has a twin, of the same role and visible names: its value and all text on the screen, also in text fields,
      must be the same, in the same place.
    - It is the only one of its kind: the words on its line must be the same.
    Input that Live pressed itself since (`mine`, of `then`) may have another value: Live typed or ticked it."""
    mine = [e for e in mine if e["role"] not in SHOWN]

    def named(e: dict) -> dict:
        """The names of `e`. When nothing else names it, its value does: what it shows, or input with words."""
        names = names_at(0, 0, e)
        says = e["role"] in SHOWN or any(c.isalpha() for c in names.get("value", ""))
        by_value = says and not element_name({**names, "id": ""})
        return names if e["role"] in CONTENT or by_value else {**names, "value": ""}

    def same(a: dict, b: dict, value: bool = False) -> bool:
        """Whether `b` now is `a` of `then`, by its names, or by its `value` whatever names it."""
        a_names, b_names = (names_at(0, 0, e) if value else named(e) for e in (a, b))
        return {**a_names, "value": ""} == {**b_names, "value": ""} and (
            a in mine or a_names.get("value", "") == b_names.get("value", "")
        )

    def near(a: dict, b: dict) -> bool:
        return all(abs(a[k] - b[k]) <= 1 for k in ("x", "y", "w", "h"))

    def on_line(e: dict) -> bool:
        y, reach = centre(el)[1], min(el["h"] // 2, 20)
        clock = e["role"] == "AXStaticText" and CLOCK.fullmatch(element_name(named(e)))
        return not clock and e["y"] < y + reach and y - reach < e["y"] + e["h"]

    then, now = list(then), list(now)
    again = next((e for e in now if near(el, e) and same(el, e)), None)
    if again is None:
        return None
    kind = {**named(el), "id": ""}
    twin = any(sum({**named(e), "id": ""} == kind for e in es) > 1 for es in (then, now))
    was, are = ([e for e in es if e["role"] in CONTENT | SURFACES and (twin or on_line(e))] for es in (then, now))
    pairs = [(el, again), *zip(was, are)]
    if len(was) != len(are) or not all(same(a, b, twin) and (near(a, b) or not twin) for a, b in pairs):
        return None
    parts = parts_at(el, then, *centre(el))
    return again if all(any(same(a, b) for a in parts) for b in parts_at(again, now, *centre(again))) else None


def parse_table(data: dict) -> ElementTable:
    """Validate an `ax.elements` payload. Raises ValueError when malformed.

    Keeps elements whose centre lies inside the frame and caps the table at
    MAX_ELEMENTS in the client's order (actionable and enabled first).
    """
    table, seq, frame, els = data.get("table"), data.get("frame_seq"), data.get("frame"), data.get("elements")
    if not (isinstance(table, str) and 0 < len(table) <= 64 and table.isprintable()):
        raise ValueError("invalid element table id")
    if _int(seq) is None or seq < 0:
        raise ValueError("invalid element table frame_seq")
    if not (isinstance(frame, list) and len(frame) == 2 and all(_int(v) is not None and v > 0 for v in frame)):
        raise ValueError("invalid element table frame size")
    if not isinstance(els, list) or len(els) > MAX_WIRE_ELEMENTS:
        raise ValueError("invalid or oversized element list")
    w, h = frame
    out: dict[int, dict] = {}
    for e in els:
        el = parse_element(e, w, h)
        n = _int(e.get("n"))
        if n is None or n < 1 or n in out:
            raise ValueError("invalid element")
        if el is None:
            continue
        out[n] = el
        if len(out) >= MAX_ELEMENTS:
            break
    capped = len(out) >= MAX_ELEMENTS and len(els) > len(out)
    return ElementTable(table, seq, w, h, out, truncated=data.get("truncated") is True or capped)


class ElementStore:
    """The newest table from the client, and a way to wait for one that
    matches a frame (the client reads AX right after it sends the frame)."""

    def __init__(self) -> None:
        self.latest: ElementTable | None = None
        self._changed = asyncio.Event()  # frame updates, including unchanged tables
        self._replaced = asyncio.Event()  # Live lookups wait for new contents only
        self.received = 0

    def put(self, table: ElementTable) -> None:
        self.latest = table
        self.received += 1
        self._changed.set()
        self._replaced.set()

    def receive(self, data: dict) -> None:
        """An `ax.elements` payload: a full table, or `unchanged: true` saying
        the table it names still holds for a newer frame."""
        if data.get("unchanged") is True:
            t, seq, frame = self.latest, data.get("frame_seq"), data.get("frame")
            if (
                t is not None
                and data.get("table") == t.table
                and _int(seq) is not None
                and frame == [t.width, t.height]
            ):
                t.frame_seq = max(t.frame_seq, seq)
                self.received += 1
                self._changed.set()
            return
        self.put(parse_table(data))

    def clear(self) -> None:
        self.latest = None

    def for_frame(self, width: int, height: int) -> ElementTable | None:
        t = self.latest
        return t if t is not None and t.fits(width, height) else None

    async def next_table(self, previous: ElementTable | None) -> ElementTable:
        """Wait for new contents. An `unchanged` update only advances frame_seq."""
        while self.latest is None or self.latest is previous:
            self._replaced.clear()
            await self._replaced.wait()
        return self.latest

    async def wait_for(self, seq: int, width: int, height: int, timeout: float = 0.3) -> ElementTable | None:
        """The newest table for this frame size, waiting (bounded) for one
        read at or after frame `seq` when the newest is older."""
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while True:
            t = self.latest
            if t is not None and t.frame_seq >= seq:
                break
            left = end - loop.time()
            if left <= 0 or self.received == 0:
                break
            self._changed.clear()
            try:
                await asyncio.wait_for(self._changed.wait(), left)
            except TimeoutError:
                break
        return self.for_frame(width, height)
