---
name: code-statechart
description: "Chart how Cantata's code moves between states (what the UI shows versus what is true) as a checked Mermaid stateDiagram, and find the paths where they disagree. Use for /code-statechart, \"chart the states\", \"state chart\", or a label or indicator that seems stuck or wrong."
---

# Code statechart

Model the code as TLA+, check it with pstack's **statechart** skill, and draw it as Mermaid. Everything stays in the repo: specs and charts in `docs/statecharts/<name>/`, tools in the git-ignored `.tools/`.

Read `~/.claude/plugins/cache/cursor-plugins/pstack/<version>/skills/statechart/SKILL.md` before you write a spec. It owns the spec, view, chart-size and hand-off rules. This skill adds only the code-to-model steps.

## Steps

1. **Find the state.** List each value a screen reads and every place that writes it, with `file:line`. In Cantata, start here:
   - Brain: `Session.label()` and its callers in `src/cantata/server/session.py`, `dispatch.py`.
   - Client: `ClientSession.handle` (`computer.label.updated`, `live.state`, `task.updated`, `error`).
   - Cue: `BuddyModel.setLabel`, `set(state:)`, `cueShown`; `OverlayRootView`.
   - App: `AppState.startListening`, `stopListening`, `setLive`, `endLive`, `MenuBarActivity`.
2. **Write the model** in `docs/statecharts/<name>/<Name>.tla`. One variable per real value. One action per thing that happens, named for who does it (`YouPressTalk`, `BrainActs`). Put the `file:line` the action models in a comment above it. Write order-dependent events as one action when the client sees them together (the task ends: `task.updated`, then the label).
3. **Write the rules** as `INVARIANT`s in the user's words: what the screen claims must be true. Example: `cue = "listening" => mic # "closed"`.
4. **Model before and after.** Add `CONSTANT Fixed`. `main.cfg` sets `Fixed = FALSE` (the code on main), `fixed.cfg` sets `Fixed = TRUE` (your branch). Both list the same invariants.
5. **Write `view.ts`** per the statechart skill. Label states with what the user sees.
6. **Run** `.claude/skills/code-statechart/scripts/chart docs/statecharts/<name>`. It installs TLC and Pele into `.tools/` on first run, checks every `*.cfg`, writes `<cfg>/chart.mmd`, `chart.svg` and `report.md`, and prints each broken rule.
7. **Prove each bug path in code.** Replay it as a test, one step per action. A path that does not reproduce means the model is wrong: fix the model first.
8. **Commit** the spec, configs, view and generated `main/` and `fixed/` folders with the fix, so a reviewer can rerun step 6 and diff.

## Hand off

Show `fixed/chart.mmd` as a Mermaid block and link both SVGs. Then one line per broken rule from each `report.md`: the rule, its sentence, and whether the fix closes it. Name every rule still broken on `fixed` and what it would take.

Existing chart: `docs/statecharts/cue/` (the Cue next to the pointer).
