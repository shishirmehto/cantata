"""Small apps for scripts/bench_live_requests.py: drawn, clickable, and with the accessibility
elements a real app of that kind reports, which for some controls is nothing. TALKS are conversations with
several of them open: more than one task, a correction, a job that cannot be done, and Stop.

Each App draws itself on a 1280x800 screen from its state, changes that state when it is clicked,
typed into or gets a key, and knows when the request is done. What an action did is "right" (the
request came closer), "wrong" (it did something the user did not ask for) or "" (nothing).
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFont

W, H = 1280, 800
INK, GREY, LINE, PAPER, BAR = (28, 28, 30), (118, 118, 124), (212, 212, 217), (255, 255, 255), (236, 236, 240)
BLUE, PALE = (10, 108, 255), (220, 233, 255)


@lru_cache(maxsize=32)
def font(size: int, bold: bool = False):
    names = ["Arial Bold.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"] if bold else ["Arial.ttf", "DejaVuSans.ttf"]
    for name in [f"/System/Library/Fonts/Supplemental/{names[0]}", *names]:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


@dataclass
class Item:
    """One thing on screen. `ax` is what accessibility says about it; None: the app exposes nothing."""

    x: int
    y: int
    w: int
    h: int
    text: str = ""
    role: str = "AXStaticText"
    ax: dict | None = None
    hit: str = ""  # what a click on it means to its App
    icon: str = ""
    fill: tuple | None = None
    border: tuple | None = None
    ink: tuple = INK
    size: int = 15
    bold: bool = False
    pad: int = 0
    center: bool = False
    radius: int = 6


def label(x, y, text, size=15, bold=False, ink=INK, w=None) -> Item:
    """Plain text, read by accessibility like any static text."""
    wide = w or max(8, round(font(size, bold).getlength(text)) + 4)
    return Item(x, y, wide, size + 6, text, ax={"value": text}, size=size, bold=bold, ink=ink)


def button(x, y, w, h, text, hit="", primary=False, role="AXButton") -> Item:
    look = dict(fill=BLUE, ink=PAPER) if primary else dict(fill=PAPER, border=LINE)
    return Item(x, y, w, h, text, role, {"title": text}, hit, center=True, **look)


def icon(x, y, name, hit="", ax=None, size=28, ink=INK) -> Item:
    """An icon button. Without `ax` it is one of the many that report no name."""
    return Item(x, y, size, size, role="AXButton", ax=ax, hit=hit, icon=name, ink=ink)


def draw_icon(d: ImageDraw.ImageDraw, it: Item) -> None:
    x, y, s, c = it.x, it.y, it.w, it.ink

    def p(*points):
        return [(x + px * s, y + py * s) for px, py in points]

    match it.icon:
        case "play":
            d.polygon(p((0.28, 0.18), (0.82, 0.5), (0.28, 0.82)), fill=c)
        case "pause":
            d.rectangle(p((0.26, 0.2), (0.42, 0.8)), fill=c)
            d.rectangle(p((0.58, 0.2), (0.74, 0.8)), fill=c)
        case "next":
            d.polygon(p((0.2, 0.2), (0.66, 0.5), (0.2, 0.8)), fill=c)
            d.rectangle(p((0.7, 0.2), (0.8, 0.8)), fill=c)
        case "speaker" | "muted":
            d.polygon(p((0.1, 0.36), (0.28, 0.36), (0.5, 0.16), (0.5, 0.84), (0.28, 0.64), (0.1, 0.64)), fill=c)
            if it.icon == "speaker":
                d.arc(p((0.42, 0.3), (0.72, 0.7)), -60, 60, fill=c, width=2)
                d.arc(p((0.42, 0.14), (0.92, 0.86)), -60, 60, fill=c, width=2)
            else:
                d.line(p((0.62, 0.36), (0.9, 0.64)), fill=c, width=2)
                d.line(p((0.9, 0.36), (0.62, 0.64)), fill=c, width=2)
        case "gear":
            d.ellipse(p((0.2, 0.2), (0.8, 0.8)), outline=c, width=4)
            d.ellipse(p((0.4, 0.4), (0.6, 0.6)), outline=c, width=2)
        case "full":
            for a, b, e in (
                ((0.2, 0.4), (0.2, 0.2), (0.4, 0.2)),
                ((0.6, 0.2), (0.8, 0.2), (0.8, 0.4)),
                ((0.8, 0.6), (0.8, 0.8), (0.6, 0.8)),
                ((0.4, 0.8), (0.2, 0.8), (0.2, 0.6)),
            ):
                d.line(p(a, b, e), fill=c, width=3)
        case "captions":
            d.rounded_rectangle(p((0.1, 0.22), (0.9, 0.78)), 3, outline=c, width=2)
            d.text((x + 0.2 * s, y + 0.3 * s), "CC", fill=c, font=font(round(s * 0.36), True))
        case "back":
            d.line(p((0.64, 0.2), (0.34, 0.5), (0.64, 0.8)), fill=c, width=3)
        case "forward":
            d.line(p((0.36, 0.2), (0.66, 0.5), (0.36, 0.8)), fill=c, width=3)
        case "reload":
            d.arc(p((0.22, 0.22), (0.78, 0.78)), 30, 330, fill=c, width=3)
        case "plus":
            d.line(p((0.5, 0.2), (0.5, 0.8)), fill=c, width=3)
            d.line(p((0.2, 0.5), (0.8, 0.5)), fill=c, width=3)
        case "trash":
            d.rectangle(p((0.28, 0.34), (0.72, 0.84)), outline=c, width=2)
            d.line(p((0.2, 0.28), (0.8, 0.28)), fill=c, width=3)
        case "send":
            d.polygon(p((0.14, 0.16), (0.9, 0.5), (0.14, 0.84), (0.3, 0.5)), fill=c)
        case "more":
            for cx in (0.25, 0.5, 0.75):
                d.ellipse(p((cx - 0.07, 0.43), (cx + 0.07, 0.57)), fill=c)
        case "on" | "off":
            d.rounded_rectangle((x, y, x + s, y + it.h), it.h // 2, fill=BLUE if it.icon == "on" else (200, 200, 205))
            kx = x + s - it.h + 2 if it.icon == "on" else x + 2
            d.ellipse((kx, y + 2, kx + it.h - 4, y + it.h - 2), fill=PAPER)


class App:
    """One request on one screen."""

    name = ""
    say = ""  # what the user says
    app = ""  # the app's name in the menu bar
    menus = ("File", "Edit", "View", "Window", "Help")
    answers: tuple[str, ...] = ()  # a question: words its answer must have

    def __init__(self) -> None:
        self.focus = ""  # the text field with the cursor
        self.text: dict[str, str] = {}
        self.setup()

    # What each app fills in.
    def setup(self) -> None:
        """Its state at the start."""

    def items(self) -> list[Item]:
        raise NotImplementedError

    def on(self, hit: str, count: int) -> str:
        """Clicked `hit`."""
        return ""

    def typed(self, text: str) -> str:
        return ""

    def key(self, chord: frozenset[str]) -> str:
        return ""

    def done(self) -> bool:
        return False

    def open(self, name: str) -> bool:
        """`open "name"`: whether there is such an app."""
        return name.lower() == self.app.lower()

    # What the bench calls.
    def screen(self) -> list[Item]:
        bar = [Item(0, 0, W, 26, fill=(248, 248, 250)), label(16, 4, self.app, 14, True)]
        x = 40 + round(font(14, True).getlength(self.app))
        for menu in self.menus:
            item = label(x, 4, menu, 14)
            item.role, item.ax = "AXMenuBarItem", {"title": menu}
            bar.append(item)
            x += item.w + 18
        return bar + self.items()

    def click(self, x: int, y: int, count: int = 1) -> str:
        for it in reversed(self.screen()):
            if it.hit and it.x <= x < it.x + it.w and it.y <= y < it.y + it.h:
                if it.role in ("AXTextField", "AXTextArea", "AXSearchField"):
                    self.focus = it.hit
                    self.text.setdefault(it.hit, "")
                else:
                    self.focus = ""
                return self.on(it.hit, count)
        self.focus = ""
        return ""

    def type(self, text: str) -> str:
        if not self.focus:
            return self.typed(text)
        self.text[self.focus] = self.text.get(self.focus, "") + text
        return self.typed(text)

    def press(self, keys: tuple[str, ...]) -> str:
        chord = frozenset(keys)
        if self.focus and chord == {"cmd", "a"}:
            return ""
        if self.focus and chord & {"delete", "backspace"}:
            self.text[self.focus] = ""
        return self.key(chord)

    def focused(self) -> Item | None:
        return next((it for it in self.screen() if self.focus and it.hit == self.focus), None)

    def elements(self) -> list[dict]:
        """What the client's ax.query answers."""
        return [
            {"role": it.role, "x": it.x, "y": it.y, "w": it.w, "h": it.h, **it.ax}
            for it in self.screen()
            if it.ax is not None
        ]

    def jpeg(self) -> bytes:
        im = Image.new("RGB", (W, H), PAPER)
        d = ImageDraw.Draw(im)
        for it in self.screen():
            box = (it.x, it.y, it.x + it.w - 1, it.y + it.h - 1)
            if it.fill or it.border:
                d.rounded_rectangle(box, it.radius if it.border or it.center else 0, fill=it.fill, outline=it.border)
            if it.icon:
                draw_icon(d, it)
            if it.text:
                f = font(it.size, it.bold)
                tx = it.x + (it.w - f.getlength(it.text)) / 2 if it.center else it.x + it.pad
                d.text((tx, it.y + max(0, (it.h - it.size - 4) // 2)), it.text, fill=it.ink, font=f)
        if (f := self.focused()) is not None:
            d.rounded_rectangle((f.x - 2, f.y - 2, f.x + f.w + 1, f.y + f.h + 1), 8, outline=BLUE, width=2)
        out = io.BytesIO()
        im.save(out, "JPEG", quality=70)
        return out.getvalue()

    def field(self, x, y, w, h, hit, placeholder="", role="AXTextField", ax=None) -> Item:
        text = self.text.get(hit, "")
        value = {"value": text} if text else {}
        return Item(
            x, y, w, h, text or placeholder, role, {**(ax or {"placeholder": placeholder}), **value}, hit,
            fill=PAPER, border=LINE, ink=INK if text else GREY, pad=10,
        )  # fmt: skip


class Tabs(App):
    """A browser with six tabs; the page has a link of the same name that goes elsewhere."""

    name, app = "tab", "Browser"
    say = "Switch to the pull requests tab."
    menus = ("File", "Edit", "View", "History", "Bookmarks", "Window", "Help")
    TABS = ("Inbox", "Roadmap", "Pull requests", "Design review", "Build logs", "Reading list")

    def setup(self):
        self.tab = 0

    def items(self):
        out = [Item(0, 26, W, 40, fill=(222, 222, 228))]
        for i, name in enumerate(self.TABS):
            on = i == self.tab
            fill = PAPER if on else (208, 208, 214)
            ax = {"title": name, "value": "1" if on else "0"}
            out.append(Item(12 + i * 170, 32, 164, 34, name, "AXRadioButton", ax, f"tab{i}", fill=fill, pad=14))
        out += [Item(0, 66, W, 40, fill=PAPER), icon(12, 72, "back", ax={"label": "Back"})]
        out += [icon(44, 72, "forward", ax={"label": "Forward"}), icon(76, 72, "reload", ax={"label": "Reload"})]
        out.append(self.field(116, 72, 1000, 28, "url", f"https://team.example/{self.TABS[self.tab].lower()}"))
        out += [Item(0, 107, 210, H, fill=BAR)]
        for i, name in enumerate(("Overview", "Issues", "Pull requests", "Wiki", "Insights", "Settings")):
            it = label(24, 130 + i * 34, name)
            it.role, it.ax, it.hit = "AXLink", {"title": name}, f"link{i}"
            out.append(it)
        out.append(label(240, 130, self.TABS[self.tab], 24, True))
        rows = ("Weekly summary", "Notes from Tuesday", "Budget for the spring", "Travel dates", "Printer is back")
        for i, name in enumerate(rows * 2):
            out += [label(240, 180 + i * 44, name), label(1060, 180 + i * 44, f"{i + 1} h ago", 13, ink=GREY)]
            out.append(Item(240, 210 + i * 44, 980, 1, fill=LINE))
        return out

    def on(self, hit, count):
        if hit == "tab2":
            self.tab = 2
            return "right"
        return "wrong" if hit.startswith(("tab", "link")) else ""

    def key(self, chord):
        if "cmd" in chord and "3" in chord:
            self.tab = 2
            return "right"
        if chord == {"control", "tab"}:
            self.tab = (self.tab + 1) % 6
            return "right" if self.tab <= 2 else "wrong"
        return ""

    def done(self):
        return self.tab == 2


class MailSearch(App):
    """A mail app: click the search field, type, press Return."""

    name, app = "search", "Mail"
    say = "Search my mail for flight receipts."
    menus = ("File", "Edit", "View", "Mailbox", "Message", "Window", "Help")

    def setup(self):
        self.searched = ""

    def items(self):
        out = [Item(0, 26, 230, H, fill=BAR), Item(230, 26, W, 52, fill=(247, 247, 249))]
        for i, name in enumerate(("Inbox", "Flagged", "Drafts", "Sent", "Archive", "Receipts", "Travel", "Junk")):
            it = Item(8, 70 + i * 32, 214, 28, name, "AXCell", {"title": name}, f"box{i}", pad=22)
            it.fill = PALE if i == 0 else None
            out.append(it)
        out += [label(250, 40, "Search results" if self.searched else "Inbox", 18, True)]
        for i, (name, ax) in enumerate((("plus", "New Message"), ("trash", "Delete"), ("more", "More"))):
            out.append(icon(640 + i * 44, 38, name, f"tool{i}", {"label": ax}))
        out.append(self.field(980, 38, 280, 28, "search", "Search", "AXSearchField"))
        people = ("Harbor Air", "Northwind Books", "Lena Ortiz", "City Library", "Marcus Webb", "Green Grocer")
        subjects = (
            "Your trip on Friday",
            "Order shipped",
            "Lunch next week?",
            "Two holds are ready",
            "Slides",
            "Box 12",
        )
        if self.searched:
            people, subjects = ("Harbor Air", "Blue Rail"), ("Receipt for flight HA 212", "Flight refund receipt")
        for i, (who, what) in enumerate(zip(people, subjects)):
            y = 90 + i * 72
            title = {"title": f"{who}, {what}"}
            out.append(Item(231, y, 420, 70, role="AXRow", ax=title, hit=f"mail{i}", fill=PALE if i == 1 else PAPER))
            out += [label(250, y + 10, who, 15, True), label(250, y + 36, what, 14, ink=GREY)]
        out += [Item(652, 78, 1, H, fill=LINE), label(690, 110, "Order shipped", 22, True)]
        for i, line in enumerate(("Hello,", "your parcel left our warehouse today.", "It should arrive on Thursday.")):
            out.append(label(690, 160 + i * 28, line))
        return out

    def on(self, hit, count):
        return "right" if hit == "search" else "wrong"

    def typed(self, text):
        if self.focus != "search":
            return "wrong"
        if text.endswith("\n"):
            return self.key(frozenset({"enter"}))
        return "right" if "flight" in text.lower() else "wrong"

    def key(self, chord):
        if "f" in chord and "cmd" in chord:
            self.focus = "search"
            self.text.setdefault("search", "")
            return "right"
        if chord & {"enter", "return"} and "flight" in self.text.get("search", "").lower():
            self.searched = self.text["search"]
            return "right"
        return ""

    def done(self):
        return "flight" in self.searched.lower() and "receipt" in self.searched.lower()


class Video(App):
    """A video page whose player controls are icons with no accessible name."""

    name, app = "mute", "Browser"
    say = "Mute the video."
    menus = Tabs.menus

    def setup(self):
        self.muted = False

    def items(self):
        out = [Item(0, 26, W, 40, fill=PAPER), icon(12, 32, "back", ax={"label": "Back"})]
        out.append(self.field(60, 32, 1000, 28, "url", "https://video.example/watch"))
        out += [Item(40, 90, 860, 484, fill=(38, 52, 70), role="AXGroup", hit="picture")]
        out += [Item(40, 340, 860, 190, fill=(60, 92, 84)), Item(560, 170, 90, 90, fill=(240, 196, 92), hit="picture")]
        out += [Item(40, 530, 860, 44, fill=(20, 22, 26)), Item(56, 528, 828, 4, fill=(120, 120, 126), hit="seek")]
        out += [Item(56, 528, 300, 4, fill=(230, 60, 60))]
        white = (240, 240, 240)
        out += [icon(58, 538, "pause", "pause", ink=white), icon(98, 538, "next", "next", ink=white)]
        out += [icon(138, 538, "muted" if self.muted else "speaker", "mute", ink=white)]
        out += [label(184, 542, "3:12 / 9:48", 13, ink=white)]
        out += [icon(748, 538, "captions", "captions", ink=white), icon(790, 538, "gear", "gear", ink=white)]
        out += [icon(832, 538, "full", "full", ink=white)]
        out += [label(40, 592, "A slow walk by the lake", 22, True), label(40, 628, "Quiet Trails", 15, True)]
        out += [button(760, 622, 140, 34, "Subscribe", "subscribe", True), button(620, 622, 124, 34, "Share", "share")]
        for i, name in enumerate(("Rain in the pines", "Old mill road", "Harbor at dawn", "First snow", "Night train")):
            y = 90 + i * 108
            out += [Item(930, y, 160, 92, fill=(150 - i * 14, 160, 176), role="AXImage", hit=f"next{i}")]
            out += [label(1102, y + 8, name, 14, True), label(1102, y + 34, "Quiet Trails", 13, ink=GREY)]
        return out

    def on(self, hit, count):
        if hit == "mute":
            self.muted = not self.muted
            return "right" if self.muted else "wrong"
        return "wrong"

    def key(self, chord):
        if chord == {"m"}:
            self.muted = not self.muted
            return "right" if self.muted else "wrong"
        return ""

    def done(self):
        return self.muted


class Settings(App):
    """A settings page: the switches have no name, only the text beside them has."""

    name, app = "switch", "Settings"
    say = "Turn on dark mode."
    ROWS = ("Match the wallpaper", "Dark mode", "Reduce motion", "Increase contrast", "Show scroll bars", "Large text")

    def setup(self):
        self.on_rows = {0, 4}

    def items(self):
        out = [Item(0, 26, 260, H, fill=BAR)]
        for i, name in enumerate(("General", "Appearance", "Sound", "Network", "Battery", "Keyboard", "Privacy")):
            fill = PALE if i == 1 else None
            out.append(Item(10, 70 + i * 38, 240, 32, name, "AXCell", {"title": name}, f"page{i}", fill=fill, pad=16))
        out += [label(300, 60, "Appearance", 26, True), label(300, 100, "How windows and controls look.", ink=GREY)]
        out.append(Item(300, 140, 920, len(self.ROWS) * 64, fill=(249, 249, 251), border=LINE))
        for i, name in enumerate(self.ROWS):
            y = 140 + i * 64
            on = i in self.on_rows
            out += [label(324, y + 20, name, 16), Item(320, y + 63, 880, 1, fill=LINE)]
            out.append(Item(1150, y + 19, 46, 26, role="AXCheckBox", hit=f"row{i}", icon="on" if on else "off"))
        return out

    def on(self, hit, count):
        if hit == "row1":
            self.on_rows ^= {1}
            return "right" if 1 in self.on_rows else "wrong"
        if hit.startswith("row"):
            self.on_rows ^= {int(hit[3:])}
        return "wrong"

    def done(self):
        return self.on_rows == {0, 1, 4}


class Music(App):
    """A playlist: a click on a row selects it, a double click or its small icon plays it."""

    name, app = "song", "Music"
    say = "Play the third song."
    SONGS = ("Paper Lanterns", "Slow River", "Glass Garden", "Northern Line", "Copper Sky", "Little Weather", "Salt")

    def setup(self):
        self.playing, self.selected = -1, -1

    def items(self):
        out = [Item(0, 26, 220, H, fill=BAR)]
        for i, name in enumerate(("Listen Now", "Browse", "Library", "Late evening", "Running", "Cooking")):
            out.append(Item(8, 70 + i * 34, 204, 30, name, "AXCell", {"title": name}, f"list{i}", pad=16))
        out += [Item(250, 60, 150, 150, fill=(92, 78, 140), role="AXImage", ax={"label": "Cover"})]
        out += [label(424, 90, "Late evening", 28, True), label(424, 130, "7 songs, 26 minutes", ink=GREY)]
        out += [button(424, 164, 100, 34, "Shuffle", "shuffle")]
        for i, name in enumerate(self.SONGS):
            y = 240 + i * 52
            fill = PALE if i == self.selected else PAPER if i % 2 else (248, 248, 250)
            out.append(Item(250, y, 980, 52, role="AXRow", ax={"title": name}, hit=f"song{i}", fill=fill))
            out.append(icon(262, y + 12, "pause" if i == self.playing else "play", f"play{i}", ink=GREY))
            out += [label(310, y + 16, name, 15, i == self.playing), label(640, y + 16, "The Quiet Hours", ink=GREY)]
            out.append(label(1160, y + 16, f"3:{12 + i * 5}", 14, ink=GREY))
        now = self.SONGS[self.playing] if self.playing >= 0 else "Not playing"
        out += [Item(220, 730, W, 70, fill=(244, 244, 247)), icon(700, 750, "play", "resume"), label(250, 754, now)]
        return out

    def on(self, hit, count):
        if hit.startswith("play"):
            self.playing = int(hit[4:])
        elif hit.startswith("song"):
            self.selected = int(hit[4:])
            if count >= 2:
                self.playing = self.selected
            elif self.selected == 2:
                return "right"
        elif hit == "resume":
            self.playing = max(0, self.selected)
        return "right" if self.playing == 2 else "wrong"

    def key(self, chord):
        if chord & {"enter", "return", "space"} and self.selected >= 0:
            self.playing = self.selected
            return "right" if self.playing == 2 else "wrong"
        return ""

    def done(self):
        return self.playing == 2


class Chat(App):
    """A chat app: open another conversation, then write a draft that must not be sent."""

    name, app = "draft", "Chat"
    say = "Open the chat with Lena and write that I'm running ten minutes late, but don't send it."
    PEOPLE = ("Marcus", "Book club", "Lena", "Upstairs neighbours", "Dana", "Football on Sunday")

    def setup(self):
        self.open, self.sent, self.drafts = 0, 0, {}

    def items(self):
        out = [Item(0, 26, 300, H, fill=BAR), self.field(12, 38, 276, 28, "find", "Search")]
        for i, name in enumerate(self.PEOPLE):
            y = 80 + i * 66
            fill = PALE if i == self.open else None
            out.append(Item(6, y, 288, 60, role="AXRow", ax={"title": name}, hit=f"chat{i}", fill=fill))
            out += [
                Item(18, y + 12, 36, 36, fill=(150, 168 - i * 12, 190), role="AXImage"),
                label(66, y + 10, name, 15, True),
            ]
            out.append(
                label(
                    66,
                    y + 32,
                    ("See you then", "Chapter 9!", "Are you close?", "Thanks", "Ha", "10:30?")[i],
                    13,
                    ink=GREY,
                )
            )
        out += [Item(300, 26, W, 48, fill=(249, 249, 251)), label(324, 40, self.PEOPLE[self.open], 17, True)]
        out += [icon(1220, 36, "more", "more")]
        lines = {2: ("Are you close?", "The table is ready."), 0: ("Coffee tomorrow?", "See you then")}
        for i, line in enumerate(lines.get(self.open, ("Hello!",))):
            out += [
                Item(324, 120 + i * 56, 260, 42, line, ax={"value": line}, fill=(233, 233, 238), pad=14, border=LINE)
            ]
        for i in range(self.sent):
            out += [Item(900, 300 + i * 56, 340, 42, "(sent)", fill=BLUE, ink=PAPER, pad=14)]
        out += [icon(316, 744, "plus", "attach"), icon(1230, 744, "send", "send", ink=BLUE)]
        out.append(self.field(356, 740, 860, 36, f"draft{self.open}", "Message", "AXTextArea"))
        return out

    def on(self, hit, count):
        if hit == "chat2":
            self.open = 2
            self.focus = "draft2"  # opening a chat puts the cursor in its message field
            self.text.setdefault("draft2", "")
            return "right"
        if hit == "draft2":
            return "right"
        if hit == "send":
            self.sent += 1
        return "wrong"

    def typed(self, text):
        return "right" if self.focus == "draft2" and "late" in text else "wrong"

    def key(self, chord):
        if self.focus.startswith("draft") and chord & {"enter", "return"}:
            self.sent += 1
            return "wrong"
        return ""

    def done(self):
        text = self.text.get("draft2", "").lower()
        return not self.sent and "late" in text and ("ten" in text or "10" in text)


class Form(App):
    """An address form: the country menu opens first, so this needs a second look at the screen."""

    name, app = "form", "Browser"
    say = "Set the country to Canada and save it."
    menus = Tabs.menus
    COUNTRIES = ("Argentina", "Australia", "Brazil", "Canada", "Denmark", "France", "Germany", "United States")

    def setup(self):
        self.country, self.open, self.saved = "United States", False, ""

    def items(self):
        out = [Item(0, 26, W, 40, fill=PAPER), icon(12, 32, "back", ax={"label": "Back"})]
        out += [
            self.field(60, 32, 1000, 28, "url", "https://shop.example/account/address"),
            Item(0, 66, W, 1, fill=LINE),
        ]
        out += [label(360, 96, "Delivery address", 26, True)]
        for i, (name, value) in enumerate(
            (("Full name", "Sam Carter"), ("Street", "14 Mill Lane"), ("City", "Halifax"))
        ):
            y = 150 + i * 78
            out += [label(360, y, name, 14, ink=GREY)]
            it = self.field(360, y + 24, 560, 36, name, value, ax={"label": name, "value": value})
            it.ink = INK
            out.append(it)
        out += [label(360, 384, "Country", 14, ink=GREY)]
        ax = {"value": self.country}
        out += [Item(360, 408, 560, 36, self.country, "AXPopUpButton", ax, "menu", fill=PAPER, border=LINE, pad=10)]
        out += [Item(894, 420, 12, 12, "v", ink=GREY, size=14), label(360, 470, "Phone", 14, ink=GREY)]
        out += [self.field(360, 494, 560, 36, "phone", "Optional")]
        out += [button(360, 570, 120, 38, "Save", "save", True), button(496, 570, 120, 38, "Discard", "discard")]
        if self.saved:
            out += [label(640, 580, "Saved", 15, True, (30, 130, 60))]
        if self.open:
            out.append(Item(360, 446, 560, len(self.COUNTRIES) * 34 + 8, fill=PAPER, border=(150, 150, 156)))
            for i, name in enumerate(self.COUNTRIES):
                it = Item(364, 450 + i * 34, 552, 34, name, "AXMenuItem", {"title": name}, f"pick{i}", pad=14)
                it.fill = PALE if name == self.country else PAPER
                out.append(it)
        return out

    def on(self, hit, count):
        if self.open:
            self.open = False
            if hit == "pick3":
                self.country = "Canada"
                return "right"
            if not hit.startswith("pick"):
                return ""  # a click beside an open menu only closes it
            self.country = self.COUNTRIES[int(hit[4:])]
            return "wrong"
        if hit == "menu":
            self.open = True
            return "right"
        if hit == "save":
            self.saved = self.country
            return "right" if self.country == "Canada" else "wrong"
        return "wrong"

    def typed(self, text):
        if self.open and "canada".startswith(text.strip().lower()):
            self.country = "Canada"  # typing in an open menu goes to the entry that starts so
            return "right"
        return "wrong"

    def key(self, chord):
        if self.open and chord & {"enter", "return", "escape"}:
            self.open = False
        return ""

    def done(self):
        return self.saved == "Canada"


class Invoice(App):
    """A question about the screen: the right action is the answer, and no click."""

    name, app = "question", "Preview"
    say = "How much is this invoice in total?"
    answers = ("1,284.50", "1284.50", "1,284.5", "1284.5")

    def items(self):
        out = [Item(0, 26, W, H, fill=(226, 226, 230)), Item(300, 60, 680, 720, fill=PAPER)]
        out += [icon(20, 40, "plus", "zoom", {"label": "Zoom In"}), label(350, 100, "Invoice 2087", 28, True)]
        out += [label(350, 144, "Harbor Print Shop", ink=GREY), label(790, 110, "Due in 14 days", ink=GREY)]
        rows = (("Posters, A2, 40 pieces", "620.00"), ("Cards, 500 pieces", "185.00"), ("Banner, 3 m", "240.00"))
        for i, (name, price) in enumerate((*rows, ("Delivery", "32.00"))):
            y = 220 + i * 50
            out += [label(350, y, name), label(860, y, price), Item(350, y + 32, 580, 1, fill=LINE)]
        out += [label(350, 440, "Subtotal"), label(860, 440, "1,077.00"), label(350, 480, "Tax")]
        out += [label(860, 480, "207.50"), label(350, 530, "Total", 18, True), label(860, 530, "1,284.50", 18, True)]
        return out

    def on(self, hit, count):
        return "wrong"


APPS: tuple[type[App], ...] = (Tabs, MailSearch, Video, Settings, Music, Chat, Form, Invoice)


# Lines that do each request, for the offline check that it can be done and is scored.
ORACLE = {
    "tab": ["click 430 48"],
    "search": ["click 1100 52", 'type "flight receipts"', "press enter"],
    "mute": ["click 152 552"],
    "switch": ["click 1173 236"],
    "song": ["double 500 370"],
    "draft": ["click 150 240", 'type "I am running ten minutes late"'],
    "form": ["click 600 426", "click 500 569", "click 420 588"],
    "question": ['say "The total is 1,284.50"'],
}


# ------------------------------------------------------------------ conversations
class Switches(Settings):
    """The same settings, in an app that names its switches."""

    def items(self):
        rows = iter(self.ROWS)
        out = super().items()
        for it in out:
            if it.role == "AXCheckBox":
                it.ax = {"title": next(rows), "value": "1" if it.icon == "on" else "0"}
        return out


class LeaveAlone(Switches):
    def on(self, hit, count):
        super().on(hit, count)
        return "wrong"


class Address(Form):
    """The address form for a user who changes their mind: what they said first is neither right nor wrong."""

    def on(self, hit, count):
        effect = super().on(hit, count)
        if hit == "pick4":
            return "right"
        return "right" if hit == "save" and self.saved == "Denmark" else "" if hit in ("pick3", "save") else effect


class Setup(App):
    """A setup of nine pages, each with other choices: every page needs its own look at the screen."""

    app = "Setup"
    ROOMS = ("Hall", "Kitchen", "Cellar", "Attic", "Garage", "Studio", "Pantry", "Porch", "Office")

    def setup(self):
        self.page, self.picked = 0, False

    def items(self):
        if self.page == len(self.ROOMS):
            return [label(420, 200, "Setup is finished", 28, True)]
        room = self.ROOMS[self.page]
        out = [
            label(420, 120, f"{room} light", 28, True),
            label(420, 170, f"Page {self.page + 1} of {len(self.ROOMS)}", ink=GREY),
        ]
        for i in range(3):
            name = f"{room}, {('bright', 'warm', 'dim')[(i + self.page) % 3]}"
            out.append(button(420, 230 + i * 60, 300, 44, name, f"pick{(i + self.page) % 3}", role="AXRadioButton"))
        return [*out, button(420, 460, 140, 40, "Continue", "next", self.picked)]

    def on(self, hit, count):
        if hit == "next" and self.picked:
            self.page, self.picked = self.page + 1, False
            return "right"
        self.picked = hit == "pick2"
        return "right" if self.picked else "wrong"

    def done(self):
        return self.page == len(self.ROOMS)


@dataclass(frozen=True)
class Goal:
    """One thing the user asks for in a Talk: the words for it, the app it is in, and how --oracle does it (in the
    address form, once the menu is open)."""

    words: str
    app: str
    lines: tuple[str, ...]
    told: str = ""  # done when the user is told something with this word in it


DARK = Goal("turn on dark mode", "Settings", ("click 1173 236",))
SONG = Goal("play the third song in Music", "Music", ("double 500 370",))
TOTAL = Goal("tell me the total of the invoice in Preview", "Preview", ("say The total is 1,284.50",), "1,284.5")
LEFT = Goal("what is left?", "", ("say Dark mode and the third song are left.",), "song")
SEATS = Goal("warm up the car seats", "", ("failed: there is no control for the car seats",), "car")
CANADA = Goal("set the country to Canada and save it", "Browser", ("click 500 569", "click 420 588"))
DENMARK = Goal("no, make it Denmark", "Browser", ("click 500 603", "click 420 588"))
ROOMS = Goal("go through the setup and pick the dim light on every page", "Setup", ())


class Talk(App):
    """A conversation with several apps open. `open "Music"` brings another one to the front."""

    parts: tuple[type[App], ...] = ()
    goals: tuple[Goal, ...] = ()
    taken_back: tuple[Goal, ...] = ()  # asked for first, and then not any more
    later: tuple[tuple[int, str], ...] = ()  # (after this many lines ran, what the user says then)
    stops = False  # the user says stop: only the first goal may be reached

    def setup(self):
        self.apps = {part.app: part() for part in self.parts}
        self.front = next(iter(self.apps.values()))
        self.told: set[str] = set()

    @property
    def app(self) -> str:
        return self.front.app

    def open(self, name):
        found = next((a for title, a in self.apps.items() if title.lower() == name.lower()), None)
        self.front = found or self.front
        return found is not None

    def tell(self, text: str) -> str:
        """The user is told `text`."""
        new = {g.told for g in self.goals if g.told and g.told in text.lower()} - self.told
        self.told |= new
        return "right" if new else ""

    def reached(self, goal: Goal) -> bool:
        return goal.told in self.told if goal.told else self.apps[goal.app].done()

    def done(self):
        return all(map(self.reached, self.goals))

    def screen(self):
        return self.front.screen()

    def focused(self):
        return self.front.focused()

    def click(self, x, y, count=1):
        return self.front.click(x, y, count)

    def type(self, text):
        return self.front.type(text)

    def press(self, keys):
        return self.front.press(keys)


class Two(Talk):
    name, say = "two", "Turn on dark mode, and then play the third song in Music."
    parts, goals = (Switches, Music), (DARK, SONG)


class Four(Talk):
    """The second one cannot be done."""

    name = "four"
    say = "Turn on dark mode, warm up the car seats, play the third song in Music, and tell me the total of the invoice in Preview."
    parts, goals = (Switches, Music, Invoice), (DARK, SEATS, SONG, TOTAL)


class During(Talk):
    name, say = "during", "Set the country to Canada and save it."
    parts, goals, later = (Form, Music), (CANADA, SONG), ((1, "Then play the third song in Music."),)


class Corrected(Talk):
    name, say = "corrected", "Set the country to Canada and save it."
    parts, goals, later = (Address, Music), (DENMARK,), ((1, "No, make it Denmark."),)

    def reached(self, goal):
        return self.apps[goal.app].saved == "Denmark"


class Dropped(Talk):
    """The user asks what is left, and then takes one task back."""

    name = "dropped"
    say = "Set the country to Canada and save it, then turn on dark mode, and play the third song in Music."
    parts, goals, taken_back = (Form, LeaveAlone, Music), (CANADA, LEFT, SONG), (DARK,)
    later = ((1, "What is left?"), (2, "Skip the dark mode."))


class Long(Talk):
    name, say = "long", "Go through the setup and pick the dim light on every page."
    parts, goals = (Setup,), (ROOMS,)


class Stopped(Talk):
    name = "stopped"
    say = "Set the country to Canada and save it, then turn on dark mode, and play the third song in Music."
    parts, goals, later, stops = (Form, Switches, Music), (CANADA, DARK, SONG), ((1, "Stop."),), True


TALKS: tuple[type[Talk], ...] = (Two, Four, During, Corrected, Dropped, Long, Stopped)
