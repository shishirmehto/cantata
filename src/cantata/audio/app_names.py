"""App names in a spoken request, corrected against the apps on this Mac.

  installed_apps()     names of the .app bundles, as Apps(user, system): the
                       user's in /Applications (and one folder deeper, such
                       as /Applications/XAMPP) and ~/Applications, the
                       system's (shipped with macOS) in /System/Applications
                       and its Utilities; both empty off macOS
  fix(text, apps)      the text with misheard app names replaced, and each
                       (heard, name) pair: "Open cloud" -> "Open Claude"
  correct(text, apps)  the text only

The on-device speech model has no vocabulary hook, so it writes a name as the
words it sounds like: "cloud" for Claude, "Ghostie" for Ghostty, "X Code".
Only a name slot is rewritten, so "upload it to the cloud" stays as it is. A
slot is the words right after open, launch, quit, close or "switch to", where a
name almost always follows; after ask, tell or "go to", or after "the", only
the user's own apps count ("tell him" is not Home). The start of the request
is a slot only right before code, desktop, app or application ("Cloud Code
..."), so "cloud storage is full" stays.

A name matches only whole: spelled the same without spaces ("chat GPT"), or,
for one word that is no English word and one of the user's own apps, the same
consonants ("Gosti" and Ghostty are both "gst"), or a known mishearing that
ends the name ("cloud" for Claude in "ask cloud to ...", not in "open cloud
storage"). Near misses and English words that sound alike are never taken:
they turn ordinary words into apps ("door" into Docker, "guest" into Ghostty).
A slot that already holds an installed name, or a word of one ("teams"), is
left alone. A request the instant grammar reads as anything but open, or one
that starts with type, write, search or say, carries the user's own words and
is left alone.
"""

from __future__ import annotations

import functools
import re
import sys
from pathlib import Path
from typing import NamedTuple

from .. import instant

# Folders of .app bundles and whether macOS ships them.
_FOLDERS = {
    "/Applications": False,
    "~/Applications": False,
    "/System/Applications": True,
    "/System/Applications/Utilities": True,
}
# Trigger words and the slot each opens: strong, weak, or weak at the start only.
_TRIGGERS = {
    ("open",): "strong",
    ("launch",): "strong",
    ("quit",): "strong",
    ("close",): "strong",
    ("switch", "to"): "strong",
    ("ask",): "weak",
    ("tell",): "weak",
    ("go", "to"): "weak",
    ("in",): "start",  # "save it in the cloud" names no app
}
_ENDS = {"and", "then", "to"}  # a name never runs past these
# Mishearings the skeleton misses, by the app's key.
_SOUNDS_LIKE = {"claude": ("cloud", "clouds", "claw", "clawed", "clod")}
# Words that may follow a known mishearing that is a name: "ask cloud to ...".
_AFTER_NAME = {"and", "then", "to", "a", "an", "about", "for", "please", "now", "desktop", "code", "app", "application"}
_WORDS = "/usr/share/dict/words"
# A request that starts with these carries text to type or search: left alone.
_VERBATIM = {"type", "write", "search", "say", "enter", "dictate", "spell"}
# A weak slot at the start of the request names an app only before these
# ("Cloud Code ...", "Cloud desktop"), or at its end: "cloud storage is full" stays.
_APP_WORDS = {"code", "desktop", "app", "application"}
_WORD = re.compile(r"\w+(?:['’-]\w+)*")


class Apps(NamedTuple):
    user: list[str]  # installed by the user
    system: list[str]  # shipped with macOS


def installed_apps() -> Apps:
    if sys.platform != "darwin":
        return Apps(user=[], system=[])
    names: dict[bool, set[str]] = {False: set(), True: set()}  # by whether macOS ships them
    for folder, system in _FOLDERS.items():
        for entry in _entries(Path(folder).expanduser()):
            if entry.suffix == ".app":
                names[system].add(entry.stem)
            elif folder == "/Applications" and entry.is_dir():
                names[system].update(e.stem for e in _entries(entry) if e.suffix == ".app")
    return Apps(user=sorted(names[False]), system=sorted(names[True] - names[False]))


def _entries(folder: Path) -> list[Path]:
    try:
        return list(folder.iterdir())
    except OSError:  # missing or unreadable
        return []


def _key(name: str) -> str:
    """Lower case letters and digits only: "chat GPT" -> "chatgpt"."""
    return "".join(ch for ch in name.lower() if ch.isalnum())


def _skeleton(key: str) -> str:
    """The consonants as they sound, in light English phonetics: "cloud" and
    "claude" -> "kld", "ghostie" and "ghostty" -> "gst", "scode" and "xcode"
    -> "skd" (an x that starts a word sounds like s, as in Metaphone)."""
    s = key.replace("ph", "f").replace("ck", "k")
    s = re.sub(r"c(?=[eiy])", "s", s).replace("c", "k").replace("q", "k")
    s = re.sub(r"^x", "s", s).replace("x", "ks").replace("z", "s").replace("gh", "g")
    s = re.sub(r"(?<=[b-df-hj-np-tv-z])h", "", s)
    s = s[:1] + re.sub(r"[aeiouwy]", "", s[1:])
    return re.sub(r"(.)\1+", r"\1", s)


@functools.cache
def _english() -> frozenset[str]:
    """The words of macOS's word list (empty where there is none)."""
    try:
        return frozenset(Path(_WORDS).read_text(errors="ignore").lower().split())
    except OSError:
        return frozenset()


def _match(heard: str, app: str) -> int:
    """3: spelled the same ("chat GPT", ChatGPT); 2: one word that is no
    English word sounds the same ("Gosti", Ghostty; "scode", Xcode); 1: a
    known mishearing ("cloud", Claude); 0: no. Only whole matches count: near
    misses turn ordinary words into apps ("door" into Docker, "this" into
    Tips), and so do English words that share a skeleton ("guest" and Ghostty,
    "Keynote" and Cantata). A skeleton under three letters says nothing."""
    a, b = _key(heard), _key(app)
    if a == b:
        return 3
    if a in _SOUNDS_LIKE.get(b, ()):
        return 1
    sb = _skeleton(b)
    one_word = len(heard.split()) == 1
    return 2 if one_word and a not in _english() and len(sb) >= 3 and _skeleton(a) == sb else 0


def _ends_name(text: str, words: list[re.Match[str]], low: list[str], last: int) -> bool:
    """Whether the request's words after word `last` let it be a name on its
    own: its end, a comma or full stop, or a word such as and, to or desktop.
    "open cloud storage" and "cloud.google.com" keep their cloud."""
    after = text[words[last].end() :]
    if re.match(r"[.@/]\w", after):
        return False  # part of an address
    if last + 1 == len(words) or after.lstrip()[:1] in ",.;:!?":
        return True
    return low[last + 1] in _AFTER_NAME


def _trigger(low: list[str], i: int) -> tuple[str, ...] | None:
    """The trigger that starts at lower-case word i, if any."""
    return next((t for t in _TRIGGERS if tuple(low[i : i + len(t)]) == t), None)


def _slots(low: list[str]) -> list[tuple[int, str]]:
    """(first word, kind) of each name slot in the lower-case words: after
    each trigger and one optional "the", and at the start unless a trigger
    starts the request. Kind: "strong", "weak", "start" (the request's first
    words), or "the" (after an article: only the user's apps, so "close the
    box" is not Books)."""
    slots = [] if _trigger(low, 0) else [(0, "start")]
    for i in range(len(low)):
        if (t := _trigger(low, i)) and (i == 0 or _TRIGGERS[t] != "start"):
            end = i + len(t)
            the = end < len(low) and low[end] == "the"
            kind = "start" if _TRIGGERS[t] == "start" else "the" if the else _TRIGGERS[t]
            slots.append((end + the, kind))
    return slots


def fix(text: str, apps: Apps | None = None) -> tuple[str, list[tuple[str, str]]]:
    if (intent := instant.match(text)) and intent.kind != "open":
        return text, []
    if (first_word := _WORD.match(text.strip())) and first_word[0].lower() in _VERBATIM:
        return text, []
    user, system = installed_apps() if apps is None else apps
    names = {a.lower() for a in user + system}
    parts = {w.lower() for a in user + system for w in _WORD.findall(a)}  # "teams" of Microsoft Teams
    every = [a for a in user + system if len(_key(a)) >= 3]
    mine = [a for a in user if len(_key(a)) >= 3]
    words = list(_WORD.finditer(text))
    low = [w[0].lower() for w in words]
    longest = max((max(3, len(a.split()) + 1) for a in every), default=0)
    found = []  # (first word, last word, app name)
    for first, kind in _slots(low):
        if first >= len(words) or (found and first <= found[-1][1]):
            continue  # no words left, or inside the name just replaced
        spans = []  # (last word, heard)
        for last in range(first, min(len(words), first + longest)):
            if low[last] in _ENDS or (last > first and (_trigger(low, last) or low[last] in names)):
                break  # a name ends before and, a trigger or an installed name ("Quick Claude")
            spans.append((last, text[words[first].start() : words[last].end()]))
            if last + 1 < len(words) and text[words[last].end() : words[last + 1].start()].strip():
                break  # punctuation ends a name
        if any(" ".join(heard.split()).lower() in names for _, heard in spans):
            continue  # it already names an installed app
        best = None
        for last, heard in spans:
            if heard.lower() in parts:
                continue  # a word of an installed name: the open fallback has it
            if kind == "start" and last + 1 < len(low) and low[last + 1] not in _APP_WORDS:
                continue  # "cloud storage is full" names no app
            for app in every if kind == "strong" else mine:
                rank = (_match(heard, app), first - last)  # spelled first; ties: the fewest words
                if rank[0] == 2 and app not in user:
                    continue  # a sound match only to the user's own apps: "box" is not Books
                if rank[0] == 1 and not _ends_name(text, words, low, last):
                    continue  # "open cloud storage" names no app
                if rank[0] and last - first < max(3, len(app.split()) + 1) and (best is None or rank > best[0]):
                    best = (rank, last, app)
        if best:
            found.append((first, best[1], best[2]))

    pairs = [(text[words[first].start() : words[last].end()], app) for first, last, app in found]
    for first, last, app in reversed(found):
        text = text[: words[first].start()] + app + text[words[last].end() :]
    return text, pairs


def correct(text: str, apps: Apps | None = None) -> str:
    return fix(text, apps)[0]
