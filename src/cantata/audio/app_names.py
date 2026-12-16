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
name almost always follows. Words after ask, tell, "go to", an "in" that starts
the request, and the start of the request itself are weak slots: ordinary words
follow them as often, so they take only a perfect match and only the user's own
apps ("click" is not Clock, "him" is not Home). A name never runs into the next
trigger word ("the file in Preview" holds no Phone). A slot that already holds
an installed name is left alone, and so is a lone word of one: "teams" is
Microsoft Teams, not Termius. A request the instant grammar reads as anything
but open (a click, typing, a scroll, a key press) names no app and is left
alone.
"""

from __future__ import annotations

import re
import sys
from difflib import SequenceMatcher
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
_WORD = re.compile(r"\w+(?:['’-]\w+)*")
ACCEPT = 0.8  # least score a strong slot takes; a weak slot takes only 1.0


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


def _score(heard: str, app: str) -> float:
    """0 to 1: the better of how alike the spellings and the skeletons are.
    Each counts only when both start with the same letter (Sigma is not
    Figma), the skeleton only when the app's has three letters or more
    (two-letter skeletons such as Chess "ks" match too much)."""
    a, b = _key(heard), _key(app)
    sa, sb = _skeleton(a), _skeleton(b)
    spelled = SequenceMatcher(None, a, b).ratio() if a[:1] == b[:1] else 0.0
    sounded = SequenceMatcher(None, sa, sb).ratio() if sa[:1] == sb[:1] and len(sb) >= 3 else 0.0
    return max(spelled, sounded)


def _trigger(low: list[str], i: int) -> tuple[str, ...] | None:
    """The trigger that starts at lower-case word i, if any."""
    return next((t for t in _TRIGGERS if tuple(low[i : i + len(t)]) == t), None)


def _slots(low: list[str]) -> list[tuple[int, bool]]:
    """(first word, strong) of each name slot in the lower-case words: after
    each trigger and one optional "the", and at the start unless a trigger
    starts the request."""
    slots = [] if _trigger(low, 0) else [(0, False)]
    for i in range(len(low)):
        if (t := _trigger(low, i)) and (i == 0 or _TRIGGERS[t] != "start"):
            end = i + len(t)
            slots.append((end + (end < len(low) and low[end] == "the"), _TRIGGERS[t] == "strong"))
    return slots


def fix(text: str, apps: Apps | None = None) -> tuple[str, list[tuple[str, str]]]:
    if (intent := instant.match(text)) and intent.kind != "open":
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
    for first, strong in _slots(low):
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
            for app in every if strong else mine:
                score = _score(heard, app)
                rank = (_key(heard) == _key(app), score, first - last)  # exact first; ties: the fewest words
                if (
                    last - first < max(3, len(app.split()) + 1)
                    and score >= (ACCEPT if strong else 1.0)
                    and (best is None or rank > best[0])
                ):
                    best = (rank, last, app)
        if best:
            found.append((first, best[1], best[2]))

    pairs = [(text[words[first].start() : words[last].end()], app) for first, last, app in found]
    for first, last, app in reversed(found):
        text = text[: words[first].start()] + app + text[words[last].end() :]
    return text, pairs


def correct(text: str, apps: Apps | None = None) -> str:
    return fix(text, apps)[0]
