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
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Iterable

from .commands import element_dialog, element_name, element_names, element_role, quote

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


def smallest_control(x: int, y: int, listed: Iterable[dict]) -> dict | None:
    there = [e for e in listed if e["role"] in ACTIONABLE and covers(e, x, y)]
    return min(there, key=lambda e: e["w"] * e["h"], default=None)


def parts_at(el: dict, listed: Iterable[dict], x: int, y: int) -> list[dict]:
    """What a press at x y on `el` lands on besides it: each control under the point, whatever was picked, and the
    text shown there. The text of a row or a field does not count: a mail about sending is not a Send button."""
    under = [e for e in listed if e != el and covers(e, x, y)]
    controls = [e for e in under if e["role"] in ACTIONABLE - SURFACES]
    on_control = controls or el.get("role") in ACTIONABLE - SURFACES
    if on_control or not any(e.get("role") in SURFACES for e in (el, *under)):
        controls += [e for e in under if e["role"] in ("AXStaticText", "AXImage")]
    return controls


def pressed(el: dict, listed: Iterable[dict], x: int, y: int, words: str = "") -> dict:
    """What a press at x y on `el` lands on, for the safety gate: `el` under its own name. What else is there and
    the `words` a model used for it only add to its label, so they can add a reason to ask and never remove one."""
    at, parts = names_at(x, y, el), [names_at(x, y, e) for e in parts_at(el, listed, x, y)]
    more = [*(name for e in parts for name in element_names(e)), *filter(None, [words])]
    if more:
        label = " ".join(dict.fromkeys([*element_names(at), *more]))
        at = {**at, "title": element_name(at) or "unnamed", "label": label}
    if "dialog" not in at and (dialog := next(filter(None, map(element_dialog, parts)), "")):
        at["dialog"] = dialog
    return at


def unchanged(el: dict, then: Iterable[dict], now: Iterable[dict]) -> bool:
    """Is `el`, listed among `then`, still there `now`, with the same role, names and frame (within a pixel,
    as the client's ElementCheck), and nothing new where a press on it lands?"""

    def named(e: dict) -> dict:  # a value may change: typing does that
        return {k: v for k, v in names_at(0, 0, e).items() if k != "value"}

    now = list(now)
    twin = next(
        (e for e in now if named(e) == named(el) and all(abs(e[k] - el[k]) <= 1 for k in ("x", "y", "w", "h"))), None
    )
    was = [named(e) for e in parts_at(el, then, *centre(el))]
    return twin is not None and all(named(e) in was for e in parts_at(twin, now, *centre(twin)))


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
