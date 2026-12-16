# Built-in updates

The user clicks "Check for Updates…". Cantata downloads a signed release, refuses anything tampered with, asks twice before installing, and rolls back when the new brain fails to start.

## Sub-features

- `update-refuse` a bad signature, a wrong hash or a downgrade is refused.
- `update-install` 0.2.0 upgrades to 0.3.0 after two confirmations, and the installed app's signature verifies.
- `update-rollback` after the new brain fails twice, the previous version comes back.

## How to get to it (user POV)

- Menu bar icon > "Check for Updates…", or the daily check in Settings.

## Driving it with verify.sh

Preconditions:

- `.venv` exists. No network: the feed is a fake GitHub on 127.0.0.1.

- **Run.** `verify.sh update`. It runs `app/scripts/e2e_update.sh` with two ad-hoc signed stub apps in `.scratch/e2e-update`.
- **Proof.** `update/log.txt` ends with `PASS N checks in Ts`. On a pass the script deletes `.scratch/e2e-update`; on a failure it keeps it, and the suite copies its logs into `update/`.

## Gotchas

- It never touches `/Applications`, the real app's settings, `~/.cantata` or `brain.json`.
- It mounts disk images. If a run is killed, `hdiutil info` may list an image under `.scratch/e2e-update`. The next run detaches it.
