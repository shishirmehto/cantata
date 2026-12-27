# How Cantata works

<p align="center">
  <img src="../../assets/cantata-feature-how-it-works.png" alt="How Cantata works: the screen stream and voice feed a planner model that writes one command per line, a fast decision model answers quick questions, each line passes a safety gate and goes to the executor on your Mac, and fresh frames flow back. Esc twice stops everything; touching the mouse or keyboard pauses it.">
</p>

```mermaid
flowchart LR
    S[Screen stream<br/>change-gated, timestamped] --> P
    V[Voice<br/>partial transcripts] --> D
    D{Decision model<br/>for me? done? risky?} --> P
    P[Planner model<br/>one command per line] -->|each line as it is written| G
    D --> G
    G[Safety gate<br/>rules, risk, confirmation] --> E[Executor<br/>mouse and keyboard]
    E --> M[Your Mac]
    M -->|fresh frames| S
    U[You: Esc twice,<br/>mouse or keyboard] -.->|stop or pause| E
```

## Features in detail

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="../../assets/cantata-readme-hero-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="../../assets/cantata-readme-hero-light.png">
    <img src="../../assets/cantata-readme-hero-light.png" alt="Talk, it clicks. A spoken request, &quot;Find Jev in Directory&quot;, and the Cantata cursor moving to the search field of a contacts app on a Mac.">
  </picture>
</p>

- **Native macOS app.** A menu-bar app with push to talk (hold the talk shortcut, ⌃Space by default), an on-screen companion that shows where it is about to act, and four input modes: Dry-run, Background (works inside another app while your pointer stays put), Drive, and Guide (explains, points and draws, never acts). See [The macOS app](app.md).
- **Spoken replies, off by default.** Answers are written on screen. Turn on Speak replies (Settings > Voice) and every reply is spoken as it arrives, on your Mac with no key and no network. An OpenAI voice is optional. The talk shortcut (⌃Space by default) or Esc stops it at once.
- **Any model.** One `vendor:model` string picks the planner: OpenAI, Anthropic, Gemini, OpenRouter, Ollama, LM Studio, vLLM or any OpenAI-compatible server. Or your ChatGPT plan, with no API key, through the Codex CLI you already signed in with. No vendor SDKs; every adapter is a thin HTTP client.
- **Continuous screen.** ScreenCaptureKit capture that only sends changed frames, downscaled and timestamped. Retina and multi-display aware. Hide any app from capture with `--exclude-app <bundle id>`.
- **Voice in.** Live microphone or a WAV file. Partial transcripts are checked while you speak, and the agent starts as soon as the request is complete.
- **Voice that stays on your Mac.** `--stt whisper-local` (Settings > Voice > "Voice stays on this Mac") turns speech into text on a local Whisper server on 127.0.0.1; other hosts, redirects and proxies are refused. See [Voice that stays on your Mac](voice.md).
- **Speak your language.** `--stt-language es` (or fr, de, pt-BR, ar, hi, zh, ja, ko, ru ...) goes to speech-to-text and tells the planner how to read you; commands stay English.
- **Instant commands, no model.** "Scroll down", "next tab", "zoom in", "press cmd+t", "click", "type hello", "open Safari", and "again" or "a little more" after a scroll run in about a millisecond with no model call and no key, through the same safety gate and mode as everything else. Anything else goes to the model. See [Command grammar](cli.md#command-grammar).
- **Commands run as they stream.** The planner writes one command per line (`click`, `type`, `press`, `drag`, `scroll`, ...) and each line runs the moment it is complete.
- **Fast decision model.** Bounded questions (is this speech for me, is the step done, is this action risky, is the plan stale) go to a typed decision backend: OpenAI Decisions, structured output from any provider, TypeSafe, or an offline heuristic.
- **Realtime and computer-use models.** OpenAI Realtime, Gemini Live and Gemini Computer Use are supported providers.
- **Live mode (preview).** An always-on voice and screen session: one realtime model hears you, watches the screen and acts through tools while you talk. See [Live mode](live.md).
- **Six clocks.** Every action logs observation, transport, inference, dispatch, app response and feedback time to local JSONL. `cantata replay` prints the table; `cantata bench` measures capture and provider latency.
- **MCP server.** `cantata mcp` lets other agents (Claude Code, Codex, Cursor) watch the screen, start tasks and send commands through the same safety gate. See [Use it from other agents](mcp.md).
- **Brain server.** `cantata serve` runs the planner, decision model, safety gate and task list behind a local WebSocket. The macOS app streams frames and audio to it.
- **Out of your way.** The app acts in Background mode by default and asks only before sending, deleting, paying or entering a password. Esc twice stops everything. The command line stays dry-run unless you pass `--live`. See [Safety](privacy-and-safety.md#safety).

## Why it feels fast

- **Continuous screen, not screenshot turns.** Frames stream in as the screen changes, so the planner always sees a recent picture without waiting for a capture step.
- **Commands dispatched line by line.** The first click runs while the model is still writing the second line.
- **Quick judgments on a decision model.** Yes/no and pick-one questions go to a model built for them instead of the planner. On one screenshot, five typed judgments took 736 ms on the OpenAI Decisions API versus 2,619 ms to first text on the Responses API (single run, not a benchmark).
- **Risk checks overlap with streaming.** Each command is assessed as soon as its line arrives, so safety does not wait for the whole reply.
