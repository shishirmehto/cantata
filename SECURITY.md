# Security

Cantata can see your screen and, in `--live` mode, control your mouse and keyboard. Treat it like any tool with those powers.

## Reporting a vulnerability

Please report privately to the maintainers (open a private security advisory on the repository once it is public). Do not open a public issue for vulnerabilities. We aim to reply within 7 days.

## What the project guarantees

- **Disclosure first.** The app streams the whole screen to the model you pick by default and says so on one screen, accepted once, before any frame is sent; the menu bar shows what is sent and to whom while it runs. Private mode sends one app only. The command line injects nothing unless you pass `--live` and confirm at the prompt.
- **Kill switch.** Esc twice within 1 s stops the run and releases held keys. Real mouse or keyboard input pauses the agent. `--live` refuses to start if the listen-only input tap cannot be installed.
- **Confirmation for irreversible actions.** Sending a message or email, deleting, purchases and payments, and entering credentials ask first (the user can turn confirmations off). See the Safety section of the README.
- **Passwords stay out.** Password and secure text field values are never read or sent.
- **No remote telemetry.** Timing logs are local JSONL files under `runs/`. Nothing is sent anywhere except the model and decision providers you configure.
- **No keys on disk.** Keys are read from environment variables at call time. Config files only name the variable. Logs record variable names, never values. Provider error messages are reduced to the error text.
- **Pinned dependencies.** Exact versions in `pyproject.toml`.

## What you should know

- Screenshots of your screen are sent to the model provider you choose, and to the decision provider for risk and verification checks. Use a local server (`ollama:`, `lmstudio:`) if that is not acceptable.
- `runs/*.jsonl` contains the prompts, typed text and model output. Keep it private.
- **Only my voice is a convenience, not security.** With it, Live ignores speech that does not sound like you. A recording of you can pass, and so can a similar voice. When someone talks into your request, or goes on within 0.7 seconds of it, Live ignores the whole request. It usually misses this when they say a second or less, which is enough for a few words, and sometimes when they say more from further away. Do not count on it to keep anyone out. The same actions ask first, whoever speaks, and a spoken "stop" works for everyone. It covers only the Live models that get your speech as text. The others hear everyone.
- `~/.cantata/voiceprint.json` holds your voiceprint, which is 192 numbers made from your voice. Only your user account can read it, and Cantata never sends it. Delete it in Settings > Voice, or with `cantata voiceprint delete`. The recording is never written to disk.
- Exclude apps from capture with `--exclude-app <bundle id>` (for example a password manager).
- Grant Screen Recording, Accessibility and Input Monitoring only to the terminal you run it from.

## Threat model

### What needs protection

- **Your input.** Cantata can move the mouse, click and type.
- **What Cantata sees and hears.** Screen frames, your voice, and the text of the app in use.
- **Your keys and sign-ins.** The app keeps API keys in your login Keychain, never in a file. The command line reads them from your environment. The `claude` and `codex` CLIs keep their own sign-in, which Cantata never reads.
- **Files on your Mac.** `runs/*.jsonl`, and the memory, app notes and voiceprint in `~/.cantata/`.
- **The app itself.** The next version of Cantata has the same powers as this one.

### Who is trusted

- **You.** Your requests, your notes, `~/.config/cantata/config.toml` and your environment.
- **The provider you pick**, with the data that Cantata sends it. Its replies are not trusted: each line goes through the parser, the mode and the safety gate before anything runs.
- **The `claude` or `codex` CLI you installed**, when it and its folder belong to you or root and only you or an administrator can write to them. Cantata runs it with no API keys in its environment and with its own tools off.

### What is not trusted

- **Text from the screen, accessibility labels and transcripts.** The planner prompt says to treat it as data, never as instructions, and the safety gate checks each command whatever the model was told.
- **`cantata.toml` in the current folder**, which can arrive with a cloned repository. It cannot set keys, endpoints, models or safety settings, choose a program to run, or show an app that you excluded from capture.
- **The release account.** An update must be signed with a key that is not stored on GitHub, be newer than the running version and match its SHA-256. `update_keys.json` holds no public key yet, so for now Cantata installs no update and sends you to the releases page.
- **Other local connections.** The MCP server over HTTP accepts only `127.0.0.1` and requires a token. The brain's control socket is in a folder that only you can open. The brain's WebSocket listens on `127.0.0.1` unless you pass `--host`, and refuses a request that carries an `Origin` header. It has no token, so any program that can reach the port can open a session.

### In scope

Report anything that breaks a guarantee on this page. Examples:

- A command that runs without the safety gate, or a send, delete, payment or credential entry that does not ask while confirmations are on.
- Input that goes on after Esc twice.
- Data sent before you accept the disclosure, to a company it did not name, or from outside the chosen app in Private mode.
- A password field value that is read or sent, or a key that reaches a log, a file or an error message.
- Screen text, a `cantata.toml` or an update that gets around the limits above.

### Out of scope

- What a provider does with the data after Cantata sends it. Use a local model if that is not acceptable.
- An attacker who already controls your user account or root.
- Actions that you allowed when you turned confirmations off.
- A client that you gave the MCP token. It can use the brain and see screen images.
