# Use any model

| Provider string | Uses |
|---|---|
| `openai:<model>` | OpenAI Responses API, streamed |
| `openai-realtime:<model>` | OpenAI Realtime over WebSocket |
| `anthropic:<model>` | Anthropic Messages API, streamed |
| `gemini:<model>` | Google Gemini, streamed |
| `gemini-live:<model>` | Gemini Live API (audio and frames in) |
| `gemini-computer-use:<model>` | Gemini Computer Use, actions converted to commands |
| `openrouter:<model id>` | any model on OpenRouter, e.g. `openrouter:anthropic/claude-haiku-5.5` |
| `deepseek:<model>` | DeepSeek Chat Completions, streamed with thinking off, e.g. `deepseek:deepseek-flash` (`deepseek-v4-pro` cannot read images) |
| `ollama:<model>`, `lmstudio:<model>`, `vllm:<model>`, `openai-compatible:<model>` | local or self-hosted servers |
| `chatgpt:` or `chatgpt:<model>` | your ChatGPT plan, no API key: runs the Codex CLI you installed and signed in with (`codex login`), locked down (no shell, apps, web search or MCP servers, read-only, ephemeral) to one tool that returns command lines. In the app: Settings > Models > Use my ChatGPT plan |
| `claude-code:` or `claude-code:<model>` | opt-in: your Claude plan through the Claude Code CLI you installed and signed in to yourself (`claude`, then `/login`). Runs the unmodified CLI with every tool, MCP server, hook and saved session off; Cantata never touches your Claude sign-in. In the app: Settings > Models > Claude Code |
| `auto:` | every model you connected, one picked per task (below). In the app: Settings > Models > Auto |

## Auto: several models at once

`--provider auto:` uses every model in `auto_members` that is connected here: a key for Anthropic, OpenAI or Gemini, and the Codex CLI for your ChatGPT plan. Members without one are skipped. Each task goes to the model that suits it:

| Task | Example | Tried in this order |
|---|---|---|
| Quick UI step (six words or fewer) | "open Safari", "scroll down" | Gemini, OpenAI, ChatGPT plan, Claude |
| Code, terminal, git, editors | "run the tests in the terminal" | ChatGPT plan, OpenAI, Claude, Gemini |
| Writing | "reply to Dana's email" | Claude, ChatGPT plan, OpenAI, Gemini |
| Anything else | "find a flight to Lisbon" | Claude, ChatGPT plan, OpenAI, Gemini |

If a model fails before it writes anything (an error, a rate limit, Codex signed out), the same step goes to the next model, and the failed one sits out two minutes. Change the members in `~/.config/cantata/config.toml`, for example `auto_members = ["anthropic:claude-sonnet-5-5", "chatgpt:", "gemini:gemini-3.1-flash-lite"]`, or name them in the spec: `auto:anthropic:claude-haiku-5-5,gemini:gemini-3.1-flash-lite`. Voice is its own role and is not routed: push to talk uses `--stt`, and Live mode uses `live_provider`, so you can talk through OpenAI or Gemini while Claude does the work.

Subscriptions: the ChatGPT plan works through the Codex CLI. For Claude, an API key is the default. Anthropic does not allow apps to offer Claude.ai login or route requests through plan credentials, but says this does not prevent you from signing in to the unmodified Claude Code binary with your own subscription ([legal and compliance](https://code.claude.com/docs/en/legal-and-compliance)). `claude-code:` relies on that, so it is opt-in: add it before your key, `auto_members = ["claude-code:", "anthropic:claude-haiku-5-5", "chatgpt:", "gemini:gemini-3.1-flash-lite"]`, and Auto uses your plan first and falls back to the key when Claude Code fails. Gemini needs an API key: Gemini CLI no longer serves Google AI Pro or Ultra sign-ins. Google AI Pro includes monthly Gemini API credit, so a key from AI Studio is covered by the plan.

## Decision models

Decision models (`--decider`): `openai:gpt-6-luna` (OpenAI Decisions API), `structured:<provider string>` (JSON answers from any provider above), `jev` (TypeSafe), `jev:openrouter:typesafe/jev-1.14` (Jev through OpenRouter's Decisions API, same OpenRouter key as the planner), `local` (offline heuristics, used when no key is set).

With `run --voice-file`, the decision model checks whether you were addressing Cantata. If the model gives no answer, Cantata skips that utterance and keeps listening. When the file ends without an accepted request, the command exits with code 3 if transcription or a decision failed, or code 1 for silence or background speech alone.

## Speech-to-text

Speech-to-text (`--stt`) for push to talk: `openai:gpt-4o-mini-transcribe` by default, `deepseek:asr`, `gemini:<model>`, or on this computer, with no key (table below). `cantata serve` and the app use `deepseek:asr` by themselves when DeepSeek is the model and no OpenAI key is set.

| Model | Download | Notes |
|---|---|---|
| `parakeet:v3` | 670 MB | recommended, 25 European languages |
| `canary:180m-flash` | 580 MB | English, French, German or Spanish, following your Mac's language |
| `whisper:small` | 250 MB | 99 languages, weaker on single words |
| `whisper:turbo` | 1.1 GB | 99 languages, slow on Intel Macs |

In the app, download and pick one in Settings > Voice. From the command line: `cantata speech-model install parakeet:v3`, then `cantata serve --stt parakeet:v3`. The speech engine (ONNX Runtime, about 121 MB) comes with Cantata.dmg; a source install adds it when its Python is 3.12 or 3.13 (`make app`, or `pip install -e '.[local-stt]'`). Nothing installs Python packages later: Settings > Voice only downloads the model. While a model here is in use, what you say with the talk keys stays on this Mac. Live mode still works: the first time, it asks before your voice goes to its model, then streams your voice while it is on. To rule Live out, also turn on "Voice stays on this Mac" (`cantata serve --stt parakeet:v3 --voice-local`). Files come from Hugging Face, pinned to a revision and checked by SHA-256; a copy already downloaded by Handy is reused. After that, transcription is offline. Parakeet and Canary are by NVIDIA (CC BY 4.0), Whisper by OpenAI; the ONNX files are by istupakov and onnx-community.

## Keys

Keys are read from environment variables (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `OPENROUTER_API_KEY`, `DEEPSEEK_API_KEY`, ...) at call time and never written to disk. Use another variable name with `--key-env anthropic=MY_CLAUDE_KEY`. See `.env.example`.

The app keeps them in your login Keychain and passes the ones the brain needs (your model's key, the Live model's key, and OpenAI's for voice) to the brain it starts, as environment variables of that one process. A brain you start yourself, and the command line, read your environment instead. Keys are never written to files or logs, and provider errors that echo a key back are scrubbed before they are shown or logged.

## Pointer lane

Pointer lane (optional): with `CANTATA_POINTER=dexter` and `CANTATA_DEXTER_URL=ws://host:port/ws` pointing at a running Dexter-1 server, the planner can write `point "Click the \"Apply\" button"` and a small pointer model finds the target. The clicks, scrolls and drags it returns go through the same safety gate and modes. It only sees frames of the one app the client targets. On an M1 Pro (MLX) a step takes about 0.95 s; a 4090-class GPU is built for about 0.13 s. `cantata doctor` checks the connection. The instruction text and the app's frames go to that server: for a remote one use `wss://` or an SSH tunnel and set `DEXTER_SERVER_KEY` (server) and `CANTATA_DEXTER_KEY` (Cantata); `ws://` to another host is refused unless `CANTATA_DEXTER_ALLOW_CLEARTEXT=1`.
