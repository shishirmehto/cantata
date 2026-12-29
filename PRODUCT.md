# Product principles

You talk, and Cantata does it on your Mac. It sees the screen, hears you, and starts to act while you are still talking. It works with the model you choose.

## Principles

1. **Act without asking, except before what you cannot undo.** Sending, deleting, paying and entering credentials ask first. Everything else runs without a prompt. You can turn the confirmations off.
2. **You can always stop it.** Esc twice within one second stops everything and releases held keys, in every mode. In Drive mode, your own mouse or keyboard takes over.
3. **Stay out of the way.** The app works in Background mode by default: it acts in one app while your pointer stays put and you keep working in others.
4. **Start before the sentence ends.** Partial transcripts are checked while you speak. Each command runs as soon as the model has written its line. Requests such as "scroll down" skip the model.
5. **Any model, your choice.** One `vendor:model` string picks the planner. Cantata uses no vendor SDK. A ChatGPT or Claude plan runs through the CLI that you installed and signed in to, and Cantata never touches that sign-in.
6. **Say what leaves the Mac, before it leaves.** One screen names what is sent and to whom, and you accept it before the first frame goes. The menu bar shows it while Cantata runs. There is no telemetry.
7. **Show it before you need a key.** The scripted Demo model plays a dry run on your real screen. It needs no key and no network, and it clicks nothing.
8. **Plain words.** `cantata doctor` and the app say what is missing and how to fix it.

## Defaults

| Setting | Default |
| --- | --- |
| Mode in the app | Background |
| Mode on the command line | Dry-run, until you pass `--live` and confirm |
| Drive mode | Off, until you allow it in Settings |
| Confirmations | On |
| What the model sees | The whole screen. Private mode sends one app. |
| Live mode | Off |
| Live model | The model you pick, when it can run Live. Otherwise `gemini-4-live`. |
| Who Live listens to | Everyone. "Only my voice" needs a voiceprint that you record first. |
| Spoken replies | Off |
| Daily update check | Off |
| Planning on a Claude plan (`claude-code:`) | Off, until you pick it |

## Not yet

- macOS 14 or later is the only supported system. Windows and Linux are in progress.
- Live mode is a preview.
- The app is not signed with an Apple Developer ID.

The [roadmap](README.md#roadmap) says what comes next. [SECURITY.md](SECURITY.md) turns principles 1, 2 and 6 into guarantees.
