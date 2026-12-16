# Background mode

The user asks Cantata to do something in one app while they keep working. Cantata sees only that app's window, acts through the safety gate and never moves the real pointer or steals focus.

## Sub-features

- `bg-private-capture` frames show only FixtureApp (frame guard).
- `bg-act` a click, typed text and a second click go through the brain's command path and the safety gate.
- `bg-no-focus` the frontmost app is never FixtureApp afterwards.

## How to get to it (user POV)

- Pick Background in the popover, set the target app, and give a task.

## Driving it with verify.sh

Preconditions:

- `verify.sh doctor` passes, a desktop Space is in front, and no other FixtureApp drive is running.

- **Run.** `verify.sh background`. It starts a brain on 8798 with the scripted planner, FixtureApp by PID, and `cantata-client connect --mode background --target-app FixtureApp --capture app`.
- **Frame guard.** `frame_guard.py` passes: no pixel outside FixtureApp's window.
- **Act.** `app/scripts/brain_ctl.py act "click FIELD" 'type "Jev"' "click BUTTON"` goes to the test brain's control socket (`CANTATA_PORT=8798`). `act.json` shows each command accepted.
- **End state.** `cantata-client read --app FixtureApp --id result-label` reads `Results for Jev`, and the frontmost app afterwards is not FixtureApp.

## Gotchas

- Before 2026-12-16 the script used port 8765 and `~/.cantata/control-8765.sock`, which belong to the user's running Cantata. Never run an old copy of it while Cantata is open.
- Known failure, 2026-12-16 (main at 8aeabb6): the frame guard stops the run with `frame shows content outside the target app (39.8% lit)`. Until that is fixed or explained this suite fails on purpose.
- Same full-screen and concurrent-drive caveats as [Guide mode](./guide.md).
