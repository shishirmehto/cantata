# Windows and the Cue

What the user looks at: the menu-bar popover, onboarding, settings, history, the disclosure, and the Cue overlay in each state (listening, thinking, working, waiting, paused, error, done), in light and dark.

## Sub-features

- `win-popover` the popover, also with the Demo and a long answer.
- `win-settings`, `win-history`, `win-disclosure` each window with sample data.
- `cue-states` every overlay state, and the confirm pill while waiting.

## How to get to it (user POV)

- Click the menu-bar icon; open Settings and History from the popover; start a task and watch the Cue.

## Driving it with verify.sh

Preconditions:

- A desktop Space in front: `ui-shots.sh` captures real windows with `screencapture`.

- **Run.** `verify.sh shots` (also part of `verify.sh all`). It runs `app/scripts/ui-shots.sh all`, which renders each window with `CantataApp --shot NAME --theme light|dark` and each overlay state with `cantata-client overlay-demo`.
- **Proof.** `shots/ui/` holds one PNG per window and state. Look at every one: text not clipped, the right theme, no empty window.
- **Compare with the design.** `app/scripts/compare_ui.py MOCK_DIR .scratch/ui OUT_DIR` puts each shot beside the design mock.

## Gotchas

- It takes about two minutes and shows windows briefly on screen. Run it when the change touches UI, not on every PR.
- A window can render blank when the Mac's display is asleep. Rerun with the display on before calling it a bug.
