# Cantata on your Claude plan

The user picks Claude Code as the model. Cantata plans, and runs Live, through the `claude` CLI that the user installed and signed in to, with no API key.

## Sub-features

- `claude-sign-in` the CLI that Cantata would run is trusted and signed in with a Claude plan.
- `claude-planner` the brain's real prompt, sent through `claude-code:`, comes back as a click on the right tab of a screenshot, and passes the safety gate.
- `claude-live` one step of `claude-code-live:` goes for the same tab.
- `claude-reset` the CLI process that Cantata keeps running forgets each call before the next one.

## How to get to it (user POV)

- Planner: Settings > Models > Claude Code.
- Live: the same, then the **Live** switch in the popover. Live runs the model picked there. Headless: `app/build/cantata-client connect --live --live-provider claude-code-live:<model>`.

## Driving it with verify.sh

Preconditions:

- `.venv` exists, this Mac is online, and `claude` is signed in with a Claude plan (`claude`, then `/login`). Nothing has to be built, and no other suite has to run first.

- **Run.** `verify.sh claude`. It runs `scripts/check_claude_code.py` with the model `haiku`. It makes five small calls on your plan and stops at the first problem.
- **Sign-in.** `claude/log.txt` starts with `sign-in: a Claude plan`. The CLI reports your email and organization too, and the script does not print them.
- **Planner.** `planner: click X Y is in the Docs tab`. That is where the dry-run input backend recorded the mouse press. `claude/screen.jpg` is the screenshot the model got.
- **Live.** The `live:` line has `"hit": true` and the tool call that Live made.
- **Reset.** One process answered calls 1 and 2 (same pid), and call 2 answered `NONE` when asked for the word from call 1.
- **No API key.** The CLI names its API key source when it starts. The script stops a CLI that reports anything but `none`, before that CLI gets a task.

## Gotchas

- UNREACHABLE means that no trusted `claude` was found, that it is not signed in with a Claude plan, or that the plan is at its usage limit. It says nothing about Cantata.
- A real model can miss. If the planner or Live line shows a sensible action in another form, read the log before you call it a bug, and run the suite once more.
- Speech is not covered. The request reaches Live as text, after the point where the speech model on the Mac would have written it.
- To test another CLI, set `CANTATA_CLAUDE_BIN` to its absolute path. Its folder must not be writable by others, so a file directly in `/tmp` counts as missing.
