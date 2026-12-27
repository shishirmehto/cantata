<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/cantata-logo-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/cantata-logo-light.png">
    <img src="assets/cantata-logo-light.png" alt="Cantata" width="320">
  </picture>
</h1>

<p align="center">
  <a href="https://github.com/shishirmehto/cantata/actions/workflows/ci.yml"><img src="https://github.com/shishirmehto/cantata/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/macOS-14%2B-black?logo=apple" alt="macOS 14 or later">
</p>

<p align="center"><b>The #1 open-source alternative to OpenAI Skydive. Talk, it clicks.</b></p>

<p align="center">
  <img src="assets/cantata-hook-talk-small.gif" alt="Cantata in motion: you say what you want, and the Cantata companion flies to the right spot on screen and does it." width="420">
</p>

Cantata is a free Mac app that uses your computer for you. Say "open my downloads" or "reply that I'll be there at five". It looks at your screen, then clicks, types and scrolls to get it done. You choose which AI model runs it.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/cantata-app-popover-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/cantata-app-popover-light.png">
    <img src="assets/cantata-app-popover-light.png" alt="The Cantata menu-bar popover: a field to ask Cantata to do something, a hold Control-Space to talk hint, the Live switch, the Dry-run, Background, Drive and Guide mode switch, a running task, Search for Jev, with its finished steps, a Press Search step waiting 3 seconds and a Stop button, and recent tasks." width="360">
  </picture>
  <img src="assets/cantata-app-onboarding-light.png" alt="Cantata onboarding, step 1 of 6: Pick your model, with cards for a ChatGPT plan, an OpenAI key, other providers and a fully local model, each saying who gets your data, a field to paste the key into the Keychain, and a link to use the Demo model instead." width="440">
</p>

## Install

You need a Mac with macOS 14 or later. Pick one way:

**Download the app**

<p>
  <a href="https://github.com/shishirmehto/cantata/releases/latest/download/Cantata-macOS.dmg"><img src="https://img.shields.io/badge/Download-Cantata%20for%20macOS-black?style=for-the-badge&logo=apple" alt="Download Cantata for macOS (DMG)"></a>
</p>

Drag Cantata to Applications and open it. The first time, macOS says it cannot check the app, because Cantata is not signed with an Apple Developer ID yet. Open **System Settings > Privacy & Security** and click **Open Anyway**. (On macOS 14 you can right-click the app and choose **Open** instead.) You do this once.

**Or paste one line in Terminal.** It checks the download before it installs anything, and you skip the step above:

```bash
curl -fsSL https://shishirmehto.github.io/cantata/install.sh | sh
```

**Or use Homebrew:**

```bash
brew install --cask shishirmehto/cantata/cantata
```

Want to build it yourself? See [Build from source](#build-from-source).

## Your first two minutes

1. **Open Cantata.** It sits in the menu bar and walks you through the macOS permissions it needs.
2. **Pick a model.** Use your ChatGPT plan, paste a key from OpenAI, Anthropic, Google or OpenRouter, or run a local model. Nothing to hand? Choose **Demo**: no key and no internet needed.
3. **Watch the practice run.** Cantata shows where it would click on your real screen, and clicks nothing.
4. **Hold Control + Space and talk.** Let go when you are done. You can also type in the menu-bar window. (If your Mac has more than one keyboard layout, the shortcut is Control + Shift + Space.)

Try "scroll down", "open Safari" or "find a flight to Lisbon".

**To stop at any time, press Esc twice.**

## What it can do

- **Work while you work.** In Background mode Cantata acts inside an app while your pointer stays where it is.
- **Do simple things at once.** "Scroll down", "next tab" and "open Safari" run without waiting for an AI model.
- **Show you how.** In Guide mode it points and draws on your screen to teach you, and never clicks.
- **Speak your language.** Talk in Spanish, French, Hindi, Chinese, Japanese and many more. The choice depends on your [speech model](docs/reference/models.md#speech-to-text).
- **Talk back.** Turn on spoken replies in Settings > Voice.
- **Listen all the time, if you want.** [Live mode](#live-mode-preview) hears you and watches the screen without a shortcut.
- **Help your other AI tools.** Claude Code, Codex and Cursor can use your Mac [through Cantata](docs/reference/mcp.md).

### Choose how much it does

| Mode | What happens |
|---|---|
| **Dry-run** | Shows what it would do. Clicks nothing. |
| **Background** (default) | Works inside an app. Your pointer never moves. |
| **Drive** | Uses your real mouse and keyboard. Move the mouse to take over. You turn this on in Settings first. |
| **Guide** | Explains and points. Never clicks or types. |

## How it works

<p align="center">
  <img src="assets/cantata-feature-how-it-works.png" alt="How Cantata works: the screen stream and voice feed a planner model that writes one command per line, a fast decision model answers quick questions, each line passes a safety gate and goes to the executor on your Mac, and fresh frames flow back. Esc twice stops everything; touching the mouse or keyboard pauses it.">
</p>

1. Cantata sends your request and a picture of your screen to the model you chose.
2. The model answers with small steps, such as "click here" or "type this".
3. Each step passes a safety check on your Mac, then runs right away, while the model is still writing the next one.
4. Cantata looks at the screen again and carries on until the job is done.

More detail: [How Cantata works](docs/reference/how-it-works.md).

## Benchmarks

Measured on one Mac (Apple M3 Pro, 18 GB) in December 2026. These are small tests, so read them as a guide, not a guarantee.

**Does it do the task?** Seven everyday tasks on real apps, such as searching in Chrome and pressing a Calculator button, each run twice. The steps were fixed in advance, so this tests Cantata's clicking and typing, not a model's planning.

| Version | Tasks completed |
|---|---|
| Before the December reliability fixes | 2 of 14 |
| After | **12 of 14** |

Both misses were `open "Gmail"`, which is a website, not an app. A bug in the test itself may account for up to 2 of the earlier failures.

**How fast does it understand speech on your Mac?** Six phrases in five computer-generated voices, three rounds, with nothing sent to the internet.

| Speech model | Typical wait after you stop talking | Slowest 5% took at least |
|---|---|---|
| Parakeet v3 (recommended) | **0.05 seconds** | 0.09 seconds |
| Whisper turbo | 2.9 seconds | 3.5 seconds |

Both got every word right on these short, clear recordings. On a harder test with app names, Parakeet found the right app or phrase in 150 of 168 recordings, up from 133 before Cantata learned to correct app names.

These times cover turning speech into text, not the whole job. We have not published full voice-to-click times yet, or tested other products. How we measured, and how to run it yourself: [Benchmarks](docs/reference/benchmarks.md).

## Cantata compared

| | Cantata | OpenAI Skydive | HeyClicky |
|---|---|---|---|
| Open source | Yes, MIT | No | No (an old MIT snapshot exists) |
| Models | Any: OpenAI, Anthropic, Gemini, OpenRouter, local | OpenAI only | Chosen by the vendor |
| Platforms | macOS | macOS | macOS and Windows |
| Price | Free, you pay your model usage | ChatGPT Pro, from $100 a month | Free tier, $20 and $100 plans |

Details for other products as of December 2026.

## What leaves your computer

While Cantata runs, it streams your screen to the model you pick, like other screen agents. It tells you so, and you accept it, before the first picture is sent. The menu bar shows who is getting what.

| What | When | Who gets it |
|---|---|---|
| Your screen | While Cantata runs | The model you picked |
| Text in the app being used | While it works on a task | The model you picked |
| Your voice | While you hold the talk shortcut, or always while Live is on | Your speech service (OpenAI by default) or your Live model |
| The action and a picture of the screen, for a safety check | Per click or typed text, if you saved an OpenAI key | OpenAI |

- **Share less:** Private mode shows the model one app and blacks out the rest.
- **Share nothing:** use a local model and a speech model on your Mac, leave Live off, and do not save an OpenAI key (it is used for the safety check).
- **Never read or sent as text:** what is in password fields.
- **No tracking:** Cantata has no telemetry. Your keys stay in your Mac's Keychain.

The full list, by company: [Privacy and safety](docs/reference/privacy-and-safety.md).

### Voice that stays on your Mac

In Settings > Voice, download a speech model (we recommend Parakeet) and what you say with the talk shortcut is turned into text on your Mac. The text still goes to the model you picked. Live mode is separate: it asks before it sends your voice. To block that too, turn on **Voice stays on this Mac**.

Other choices: [speech models](docs/reference/models.md#speech-to-text) or [your own Whisper server](docs/reference/voice.md).

## Safety

- **It asks before things you cannot undo:** sending a message, deleting, paying, or entering a password. You can turn this off in Settings.
- **Esc twice stops everything**, in every mode.
- **You can take over.** In Drive mode, moving the mouse or typing stops Cantata.

<p align="center">
  <img src="assets/cantata-app-confirm-light.png" alt="A confirmation pill over a Directory window: Press Search in 30 seconds, with Cancel and Now buttons, while the paused Cantata companion waits on the Search button." width="600">
</p>

Found a security problem? Please report it privately: [SECURITY.md](SECURITY.md).

## Live mode (preview)

Live mode is an open conversation: Cantata hears you all the time, watches your screen and acts while you are still talking. Turn on **Live** in the menu-bar window. While it is on, your voice and screen stream to the Live model. The same safety checks apply. It is still a preview, so expect rough edges. [More about Live mode](docs/reference/live.md).

## Questions

**Is it free?** Yes. Cantata is free and open source. You pay only for the model you use, or nothing with a local model.

**Do I need an API key?** No. You can use your ChatGPT plan (through OpenAI's Codex CLI), a local model, or the Demo. Otherwise, one OpenRouter key gives you most models.

**Will it take over my mouse?** Only in Drive mode, which you have to allow first.

**The app says it cannot find its brain.** The "brain" is the part of Cantata that talks to the model. If you built Cantata yourself, run `make app` in the Cantata folder, then click Retry. `make doctor` explains anything else that is missing.

**Windows or Linux?** Not yet. [You can help](https://github.com/shishirmehto/cantata/issues/63).

## Build from source

You need Apple's Command Line Tools (`xcode-select --install`), not Xcode, and Python 3.11 or later or [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/shishirmehto/cantata && cd cantata
make app                      # builds everything
open app/build/Cantata.app
```

No app, just a look: `make demo` runs a scripted practice run in Terminal, and `make doctor` tells you what is missing and how to fix it.

## Go deeper

| Guide | What is in it |
|---|---|
| [The macOS app](docs/reference/app.md) | Permissions, modes, shortcuts, building and signing |
| [Models](docs/reference/models.md) | Every supported model, Auto, plans, speech models, keys |
| [Command line](docs/reference/cli.md) | Using Cantata from Terminal, notes per app, all commands |
| [Use it from other agents](docs/reference/mcp.md) | MCP setup for Claude Code, Codex and Cursor |
| [Live mode](docs/reference/live.md) | How Live works and which models it supports |
| [Privacy and safety](docs/reference/privacy-and-safety.md) | Exactly what is sent, to whom and how often |
| [How it works](docs/reference/how-it-works.md) | Architecture and the full feature list |
| [Benchmarks](docs/reference/benchmarks.md) | Methods, results and limits |

## Roadmap

- Signed app downloads, so macOS opens Cantata without a warning.
- Voice-to-click speed across different models.
- More models, and more tools for other agents.

## Contributing

Pull requests are welcome. [CONTRIBUTING.md](CONTRIBUTING.md) covers setup and the rules that keep Cantata safe to run. `make test` runs the tests, with no internet and no real clicks.

## License

MIT. See [LICENSE](LICENSE).

The optional pointer lane talks to [Dexter-1 0.8B](https://huggingface.co/SteelmanLabs/Dexter-1-0.8B) by Steelman Labs, whose model and [server code](https://github.com/Steelman-Labs/dexter) are licensed under Apache 2.0. Neither is bundled; you run the server yourself.
