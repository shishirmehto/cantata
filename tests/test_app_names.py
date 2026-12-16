"""Misheard app names in a spoken request are corrected against the installed
apps, only where a name goes (audio/app_names.py)."""

import asyncio

import pytest

from cantata.audio import app_names
from cantata.audio.app_names import Apps, correct
from test_server import HEADER, ack, client, send, until

# Part of macOS's word list, fixed so the tests read the same on every OS.
ENGLISH = frozenset(
    "recast guest keynote safe door this cold could count minus trash menu cloud claw ghosty crome".split()
)


@pytest.fixture(autouse=True)
def english(monkeypatch):
    monkeypatch.setattr(app_names, "_english", lambda: ENGLISH)


APPS = Apps(
    user=[
        "Claude",
        "Claude Duet",
        "ChatGPT",
        "Cursor",
        "Xcode",
        "Ghostty",
        "Raycast",
        "Figma",
        "Slack",
        "Safari",
        "Finder",
        "Notes",
        "Visual Studio Code",
        "Google Chrome",
    ],
    system=[],
)
# Some of the apps on a real Mac, the ones that ship with macOS marked as such.
MAC = Apps(
    user=[
        "Claude",
        "Claude Duet",
        "ChatGPT",
        "Cursor",
        "Xcode",
        "Ghostty",
        "Termius",
        "Microsoft Teams",
        "Figma",
        "Slack",
        "Safari",
        "Docker",
        "Manus",
        "Pages",
        "Cantata",
        "Conductor",
        "Microsoft Excel",
    ],
    system=["Clock", "Home", "FindMy", "Preview", "Phone", "Chess", "Tips", "Siri", "Books", "News"],
)


@pytest.mark.parametrize(
    "heard, expected",
    [
        ("Open Cloud", "Open Claude"),
        ("Open Cloud Desktop", "Open Claude Desktop"),
        ("Open Claw Desktop", "Open Claude Desktop"),
        ("Switch to Cloud and start a new chat.", "Switch to Claude and start a new chat."),
        ("Ask cloud to summarize this page", "Ask Claude to summarize this page"),
        ("Open cloud desktop app.", "Open Claude desktop app."),
        ("Open the Cloud Code Next Tor application.", "Open the Claude Code Next Tor application."),
        ("Cloud Code Next Tor", "Claude Code Next Tor"),
        ("Open Ghostie", "Open Ghostty"),
        ("Open Gosti", "Open Ghostty"),
        ("Open scode", "Open Xcode"),
        ("Open X Code", "Open Xcode"),
        ("Open Ray Cast", "Open Raycast"),
        ("Open chat GPT", "Open ChatGPT"),
        ("Ask cloud a question", "Ask Claude a question"),
    ],
)
def test_a_misheard_name_becomes_the_installed_app(heard, expected):
    assert correct(heard, apps=APPS) == expected


@pytest.mark.parametrize(
    "heard",
    [
        "upload the photos to the cloud",
        "save this file to iCloud Drive",
        "it is cold outside",
        "Open Sigma",
        "Open Casa",
        "Open Claude",
        "Open Safari",
        "scroll down",
        "open the settings and turn on dark mode",
    ],
)
def test_words_that_are_no_misheard_name_stay(heard):
    assert correct(heard, apps=APPS) == heard


@pytest.mark.parametrize(
    "heard",
    [
        "click",
        "type hello world",
        "page down",
        "go to the previous tab",
        "search the web for cats",
        "find cheap flights to Lisbon",
    ],
)
def test_instant_commands_and_first_words_stay_next_to_system_apps(heard):
    system = ["Clock", "Tips", "Pages", "Preview", "Siri", "Shortcuts", "FindMy"]
    assert correct(heard, apps=Apps(APPS.user + system, [])) == heard  # even installed by the user


@pytest.mark.parametrize(
    "heard",
    [
        "click the blue button",  # Clock ships with macOS: a weak slot takes only the user's apps
        "ask him to call me",  # Home
        "tell him I am late",  # Home
        "find my phone",  # FindMy
        "save it in the cloud",  # "in" opens a slot only at the start
        "open the file in Preview",  # a name stops before "in": "file in" is no Phone
        "open teams",  # a word of Microsoft Teams, not Termius
        "Quick Claude.",  # the misheard "quit" is not swallowed into the name
        # Ordinary words after open and close are no near-miss app (review of PR 13).
        "open the door",  # not Docker
        "close this tab",  # not Tips
        "open this",
        "open the trash",  # not Termius
        "open the menu",  # not Manus
        "open the page",  # not Pages
        "close the box",  # not Books: a sound match takes only the user's apps
        "open box",
        # A sound match is only for words that are no English word (review of PR 13).
        "Open recast.",  # an English word, though Raycast sounds the same
        "Tell guest users to log in",  # not Ghostty
        "open Keynote",  # not Cantata
        "open safe area insets file",  # not Safari: a sound match is one word
        # "cloud" is Claude only where a name ends.
        "open cloud storage",
        "open the cloud console",
        "go to the cloud console",
        "Go to cloud.google.com",
        "reply to Anna and tell cloud team we are late",
        "open new tab",  # not News
        "open new window",
        "close the chat",  # not Cantata
        "close the call with Dr Patel",  # not Claude Duet, and no word lost
        "open the code editor",  # not Conductor
        "open Microsoft Outlook",  # not Microsoft Excel
        # Text to type or search is the user's, word for word.
        'type "open cloud" into the search box',
        "write open cloud in the notes",
        "search for open cloud storage",
        # The start of a request is a name only before an app word.
        "cloud storage is almost full",
        "Cloud backups failed, check them",
        "in the cloud save the file",
        "In the Cloud Text top actually.",  # lost to keep the two above: "text" is no app word
        "Open Casa",  # "ks" is too short a sound to stand for Chess
    ],
)
def test_ordinary_words_stay_next_to_the_apps_on_a_mac(heard):
    assert correct(heard, apps=MAC) == heard


@pytest.mark.parametrize(
    "heard, expected",
    [
        ("Cloud Code Next Tor", "Claude Code Next Tor"),
        ("Ask cloud to summarize this page", "Ask Claude to summarize this page"),
        ("Switch to Cloud and start a new chat.", "Switch to Claude and start a new chat."),
    ],
)
def test_a_misheard_name_on_a_mac_becomes_the_installed_app(heard, expected):
    assert correct(heard, apps=MAC) == expected


def test_cloud_stays_when_no_claude_app_is_installed():
    assert correct("Open Cloud", apps=Apps([a for a in APPS.user if "Claude" not in a], [])) == "Open Cloud"


def test_a_spoken_request_starts_with_the_corrected_name(monkeypatch, capsys):
    class Heard:
        name = "fake:heard"

        async def transcribe(self, pcm, rate):
            return "Open cloud"

    monkeypatch.setattr("cantata.server.session.make_stt", lambda *a, **kw: Heard())
    monkeypatch.setattr("cantata.audio.app_names.installed_apps", lambda: APPS)

    async def run():
        async with client() as (ws, _):
            await ws.send(HEADER.pack(2, 0, 1) + b"\x00\x10\x00\xf0" * 1200)  # a square wave, not silence
            await send(ws, "input.audio.end")
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == 'open "Claude"'
            await ack(ws, c)
            await until(ws, "task.updated", title="Open Claude", state="done")

    asyncio.run(run())
    err = capsys.readouterr().err
    assert 'speech: corrected a misheard app name to "Claude"' in err
    assert "cloud" not in err  # the heard words are the user's speech: never logged
