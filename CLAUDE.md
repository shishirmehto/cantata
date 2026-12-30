# Working in this repo

Cantata is a voice and screen agent for macOS that works with any model. The brain is Python (`src/cantata/`), the menu-bar app is Swift (`app/`), and the Windows and Linux clients are Rust (`clients/`). They talk over the protocol in `protocol/`. `docs/` is the published website, so do not put notes or plans there.

## Build and test

```sh
make venv         # .venv with the brain and the test tools
make test-brain   # Python tests, offline
make test-macos   # Swift tests; without Xcode, plain `swift test` runs none
make fmt          # format Python and Rust, and apply the safe lint fixes
make ci           # the merge gate, the same targets that CI runs
.claude/skills/verify-cantata/verify.sh build   # Cantata.app, FixtureApp.app and cantata-client
```

`make app`, `make app-debug` and `make brain-only` also record this checkout as the brain of the installed app. In a worktree, use `make venv` and `verify.sh build`, which do not.

## Before a merge

1. Run `make ci`.
2. Run verify-cantata: `.claude/skills/verify-cantata/verify.sh`. It drives the real app. Paste its summary into the pull request, and name each suite that did not pass. Exit code 2 is not a pass.
3. If the change touches a Claude plan path, also run `verify.sh claude`. The [skill](.claude/skills/verify-cantata/SKILL.md) lists the files.

A check that needs a real model uses the user's signed-in `claude` CLI, never an API key. Tests stay offline.

The brain on port 8765 and the copy in `/Applications` belong to the person who uses this Mac. Do not touch them.

## Read before you change something

- [PRODUCT.md](PRODUCT.md): what Cantata does for the user, and the defaults that a change must keep.
- [DESIGN.md](DESIGN.md): how it looks, moves and speaks.
- [SECURITY.md](SECURITY.md): the guarantees and the threat model.
- [CONTRIBUTING.md](CONTRIBUTING.md): the rules, the merge gate, and how to add a provider or a decider.
- [protocol/README.md](protocol/README.md): change the protocol there first, then the brain and the clients.
- [clients/MONOREPO.md](clients/MONOREPO.md): the Windows and Linux clients.
