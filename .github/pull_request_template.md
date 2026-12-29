## What and why

<!-- One or two sentences. If it finishes an issue, add "Closes #N" on its own line. -->

## Checklist

- [ ] `make ci` passes on my machine (CI runs the same checks; see CONTRIBUTING.md).
- [ ] The app was driven before merging: `.claude/skills/verify-cantata/verify.sh` (pre-merge suites) passed, or each suite
      that did not pass is named below with its reason. Paste its `summary.md` under "Verification".
- [ ] Tests cover the change, offline: fake provider, synthetic frames, no network, no real input.
- [ ] No new dependency, or it is pinned to an exact version and the reason is in the PR.
- [ ] No new network endpoint, telemetry or hosted service; anything local listens on loopback only.
- [ ] Safety rules hold: dry run by default, Esc twice stops everything, secure text fields are never read,
      sends, deletes, purchases, payments and credentials still ask first.
- [ ] Docs updated for anything a user or contributor will notice.

## Verification

<!-- Paste .scratch/verify/<run>/summary.md here. Name anything a person still has to check
     (real speech, a real model, the copy in /Applications, permission prompts). -->
