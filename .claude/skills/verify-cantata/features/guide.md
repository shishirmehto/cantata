# Guide mode

The user asks where to do something. Cantata answers out loud, flies the Cue to the right control with a label, and refuses any click or typing, because Guide never acts.

## Sub-features

- `guide-point` the planner's point snaps to the control's AX element (`point #N`, `id=search-field`).
- `guide-overlay` the Cue lands on that point and shows the label "Search here".
- `guide-no-act` the `click` and `type` lines are refused before they reach the client; FixtureApp stays untouched and the frontmost app does not change.

## How to get to it (user POV)

- Pick Guide in the popover's mode switch, set a target app, and ask "where do I search".

## Driving it with verify.sh

Preconditions:

- `verify.sh doctor` passes, a desktop Space is in front, and no other FixtureApp drive is running.

- **Run.** `verify.sh guide`. It starts FixtureApp by PID, a brain on 8799 with a scripted planner (`say`, `point`, `click`, `type`), and `cantata-client connect --mode guide --overlay`.
- **Point.** `guide/cantata-client.log` has `cmd c_… ok point #N "Search here" via=overlay id=search-field`.
- **Overlay.** It has `overlay landed at X,Y labels ["Search here"]`, within 1 pt of the `guide point at` line.
- **No action.** No `cmd` line for `click` or `type`, `cantata-client read --app FixtureApp --id search-field` is empty, `result-label` reads `No search yet`, and the frontmost app is the same before and after.

## Gotchas

- With a full-screen app in front, FixtureApp's window is off screen: UNREACHABLE, not a product bug.
- Another session that runs an older e2e script kills every FixtureApp by name. A log line `capture stopped: the target app exited` mid-run means that happened: rerun when the Mac is quiet.
- Known failure, 2026-12-16 (main at 8aeabb6): the point snaps to `id=search-field`, but the overlay lands with `labels []`, not `["Search here"]`, on two runs, one with no other drive on the Mac. Until that is fixed this suite fails on purpose.
