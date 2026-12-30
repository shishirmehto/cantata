---
name: verify-cantata
description: "Drive the real Cantata macOS app (menu-bar app, brain, cantata-client, FixtureApp) the way a user does and keep the proof. Use before merging any PR, after a major change, when asked to verify, prove or smoke-test Cantata, or when tests pass but you have not seen the app work."
---

# Verify Cantata

Unit tests and CI prove the parts. This skill proves the running app: it launches the built Cantata.app and its brain, walks onboarding, drives Guide and Background mode against FixtureApp, runs the updater end to end, and keeps screenshots and logs as evidence. Run it before you mark a PR ready, and put its summary in the PR.

Everything runs through one helper:

```sh
.claude/skills/verify-cantata/verify.sh            # pre-merge: build doctor selftest render guide background update
.claude/skills/verify-cantata/verify.sh doctor     # read-only health check, run it first when anything looks off
.claude/skills/verify-cantata/verify.sh all        # pre-merge plus ui-shots (every window and overlay state)
.claude/skills/verify-cantata/verify.sh selftest guide   # any list of suites
.claude/skills/verify-cantata/verify.sh claude     # the Claude plan paths with a real model, asked for by name
```

Each suite prints one line: `PASS`, `FAIL`, `BUSY` (another session is driving FixtureApp), `UNREACHABLE` (a precondition this Mac does not meet right now) or `SKIPPED`. The exit code is 0 when all passed, 1 when any failed, and 2 when nothing failed but something was not covered. Exit 2 is not a pass: say which suites were not covered and why.

## Launch

- `verify.sh build` builds this checkout: `CANTATA_CONFIG=debug app/scripts/bundle.sh` (Cantata.app and FixtureApp.app into `app/build/`), then `swift build` for `cantata-client` and `CantataApp`. Run it after every change to Swift code. The other suites use whatever is in `app/build/` and `app/.build/debug/`, so a stale build verifies old code.
- The brain needs this checkout's venv (`.venv`, from `make venv`). The self-test runs the brain of the checkout the app was built in (or the bundled one in a DMG build), never the one `brain.json` recorded for another install; `result.json` names the Python it used.
- No suite needs an API key. The self-test uses the Demo model; the e2e scripts use the scripted fake planner (`fake:scripted`) and the local safety checker. A check that needs a real model goes through the user's signed-in `claude` CLI, as the `claude` suite does, never through an API key.
- Ready means usable: the self-test waits for the Demo dry run to finish, and the e2e scripts wait for FixtureApp's search field over AX, not for a process to exist.

## Doctor

`verify.sh doctor` is read-only. It checks:

- The builds and the venv exist.
- `cantata-client doctor`: Screen Recording and Accessibility. macOS gives these to the app that runs the shell (Terminal, iTerm, or Claude), not to the binary. If a line is not `ok`, the doctor says to grant it in System Settings > Privacy & Security and to restart that app. You cannot grant it yourself: tell the user.
- Port 8765: a brain there belongs to the user's running Cantata. No suite starts a brain on it or sends it anything; `make doctor` only checks whether it is open.
- Another drive: `/tmp/cantata-fixture.lock` held, or a FixtureApp already running.
- The Space: when a full-screen app is in front, FixtureApp's window is not on screen and cannot be captured.

## Isolate

- **One FixtureApp drive per Mac.** All worktrees and sessions share one desktop, and `--target-app FixtureApp` matches any FixtureApp by name. `app/scripts/fixture.sh` holds an `flock` on `/tmp/cantata-fixture.lock` on a file descriptor that the script and everything it starts keep open (the kernel drops the lock when the last of them exits, so it is never stale), waits up to 5 minutes for another drive (`FIXTURE_LOCK_WAIT`), refuses (BUSY) when a FixtureApp it did not start is running, and kills only the PID it started. Never `pkill FixtureApp` by name: it is probably another session's.
- **Ports.** The self-test picks a free port. Guide uses 8799 and Background 8798 (`E2E_PORT` overrides). Never 8765.
- **Settings.** The self-test uses a throwaway defaults suite and turns history off. It reads no Keychain item. It never touches the user's settings or `/Applications`. Its brain, like every brain, opens a control socket `~/.cantata/control-<port>.sock` on its own free port; `verify.sh` removes it afterwards. The updater e2e works in `.scratch/e2e-update` with stub apps and a fake GitHub on loopback.
- **Input.** Guide never acts. Background injects input only into FixtureApp and never moves the real pointer. The self-test sends plain gray frames and records nothing from the screen.
- **The `claude` suite.** It sends a synthetic screenshot to the model. It captures no screen, posts no input and starts no brain server, so it is safe to run while someone uses the Mac.
- **What it cannot cover.** Real speech, a real model other than Claude on your plan, the copy installed in `/Applications` and the first-launch permission prompts need a person. Say so in the PR rather than claim them.

## Drive

Read [features/README.md](features/README.md), then the file for each feature your change touches. Each file names the suite, the user path it stands for and the observable end state that proves it. A change to shared code (the brain's command path, the safety gate, capture, the overlay) runs the full pre-merge set.

Also run `verify.sh claude` when a change touches `src/cantata/providers/claude_code.py`, `src/cantata/live/claude_code.py`, `src/cantata/live/transcript.py`, the planner prompt (`src/cantata/brain/prompt.py`) or the Live prompt (`src/cantata/live/agent.py`), and after an update of the `claude` CLI. It is not in `pre-merge` or `all`, because it spends the user's plan (five haiku calls), needs a network and a signed-in CLI, and a contributor without a Claude plan could then never get exit 0.

## Evidence

- Every run writes `.scratch/verify/<UTC time>-<commit>/`: `summary.md`, `summary.tsv`, and one folder per suite with `log.txt` and its artifacts (`result.json`, `brain.log` and three PNGs for the self-test, 28 onboarding PNGs, the client and brain logs for the e2e scripts, update logs, the screenshot the model saw for `claude`).
- Look at the PNGs. A blank, clipped or wrong-theme window is a failure that no script catches.
- Proof standards: the user path, not internal setters. The action and the resulting state (AX read-back of FixtureApp's field and result label, the frontmost app before and after). Side effects too: the updater's installed app version and signature, and the brain's command log.
- In the PR, paste `summary.md` under "Verification" and name every suite that was not PASS, with its reason.

## Cleanup

Suites clean up after themselves: the e2e scripts kill the brain, client and FixtureApp PIDs they started, and remove the test brain's control socket; Ctrl-C stops the drive and the whole `verify.sh` run (INTERRUPTED in the summary); the self-test stops its brain and removes its defaults suite; the updater script detaches its disk images. Evidence in `.scratch/verify/` stays (`.scratch/` is ignored by git). Delete old runs by hand when you no longer need them.

## Helpers

- `.claude/skills/verify-cantata/verify.sh`: the runner above.
- `scripts/check_claude_code.py`: the `claude` suite. `tests/test_check_claude_code.py` proves with a fake CLI that it passes, fails and reports UNREACHABLE when it should.
- `app/scripts/fixture.sh`: sourced by `e2e_guide.sh` and `e2e_background.sh` for the lock, the launch by PID and the on-screen check.
- `app/scripts/ui-shots.sh [overlay|windows|all]`: screenshots of each overlay state and window, cropped to Cantata's own windows. It needs the screen.
- `app/scripts/draw-shots.sh`: every drawing over FixtureApp, offscreen.
