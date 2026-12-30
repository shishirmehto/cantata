# Cantata verification map

This folder is the maintained source for verifying what a Cantata user sees and does. Read this index before you drive the app, then use the matching feature file as the recipe. `verify.sh` in the folder above runs every recipe here.

## Baseline preconditions

- This checkout is built: `verify.sh build` (debug Cantata.app, FixtureApp.app, `cantata-client`, `CantataApp`).
- The repo venv exists: `.venv/bin/python` (`make venv`).
- `verify.sh doctor` passes: the builds exist, and Screen Recording and Accessibility are granted to the app running the shell.
- No API key or microphone is needed. Only the `claude` suite needs a network and a signed-in `claude` CLI, and it needs no build and no permissions.
- Never drive the user's running Cantata, its brain on 8765 or a FixtureApp another session started.

## Driving conventions

- Prefer the suite in `verify.sh` over running a script by hand: it holds the lock, uses free ports and keeps the evidence.
- FixtureApp handles are AX identifiers: `search-field`, `search-button`, `result-label`, `opened-label`, `send-button`.
- Read FixtureApp state back with `app/.build/debug/cantata-client read --app FixtureApp --id <id>`, never from the scripts' own log alone.

## Proof and skip reporting

- Capture the action and the resulting state: AX read-back, the frontmost app before and after, and the brain and client logs.
- UI proof is a PNG of Cantata's own window, never the desktop.
- Report BUSY and UNREACHABLE suites with their reason. Do not report a feature as verified through a different path.

## Feature entry contract

Each feature file starts with an H1 title and one paragraph about the user-visible behavior, then four H2 sections in this order: `Sub-features`, `How to get to it (user POV)`, `Driving it with verify.sh`, `Gotchas`.

## Features

- [First run and the Demo dry run](./first-run.md): onboarding, the disclosure gate, the Demo model's dry run with the app's own brain.
- [Guide mode](./guide.md): Cantata points at what to use and never acts.
- [Background mode](./background.md): Cantata works in one app through the safety gate without taking the pointer.
- [Built-in updates](./updates.md): signed updates, refusals of tampered releases, rollback.
- [Cantata on your Claude plan](./claude-plan.md): the planner and Live through the user's signed-in `claude` CLI, with a real model. Asked for by name.
- [Windows and the Cue](./windows.md): the popover, onboarding, settings, history and every overlay state, light and dark.
