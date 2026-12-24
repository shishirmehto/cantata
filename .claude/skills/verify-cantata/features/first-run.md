# First run and the Demo dry run

A new user opens Cantata, walks the onboarding, picks the Demo model when they have no key, accepts the disclosure, and watches a dry run that plans clicks and keys but performs none.

## Sub-features

- `onboard-model` the model page offers "Use the Demo model" and selects `fake:demo`.
- `onboard-gate` asking for the dry run before the disclosure is accepted starts nothing: no brain, no session, no frame.
- `onboard-dry-run` after "I understand", the app starts its own brain on a free loopback port and the Demo plan finishes.
- `onboard-screens` every onboarding page renders in light and dark.

## How to get to it (user POV)

- First launch of Cantata.app, or Settings > reset onboarding.
- Onboarding > Model > "Use the Demo model", then Share > "I understand", then Try.

## Driving it with verify.sh

Preconditions:

- `app/build/Cantata.app` built from this checkout.

- **Dry run.** Run `verify.sh selftest`. `selftest/result.json` has `"ok": true`, `"demo": "done"`, `"disclosure_gate_held": true`, `"provider_spec": "fake:demo"` and `planned_steps` above 0.
- **Gate.** In the same `result.json`, `disclosure_accepted_at_start` is `false` and `disclosure_gate_held` is `true`.
- **Brain.** `brain_executable` is this checkout's `.venv/bin/python` (or `uv run` in this checkout, or the bundled Python in a DMG build), and `brain.log` starts with `brain python:`.
- **Screens.** Look at `onboarding-model.png`, `onboarding-disclosure.png` and `onboarding-dry-run.png`.
- **Every page.** Run `verify.sh render`. `render/onboarding/` holds 28 PNGs, light and dark, from `1-welcome` to `7-try-done`. Look at them.

## Gotchas

- The self-test runs the bundle in `app/build/`, not `.build/debug`. Run `verify.sh build` first, or it tests old code.
- It never reads the Keychain, so a key problem in the real app does not show here.
- The DMG build is checked by `make dmg-check`, not by this suite.
