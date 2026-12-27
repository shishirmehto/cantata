# Benchmarks

All results come from one Mac: Apple M3 Pro, 18 GB. Samples are small, and other apps were running. We publish the misses too.

## Everyday tasks in Drive mode

Measured 17 December 2026, in [#20](https://github.com/shishirmehto/cantata/pull/20). Seven tasks on real apps, two runs each.

| Version | Passed |
|---|---|
| Before (without [#19](https://github.com/shishirmehto/cantata/pull/19), with the newline fix from #20) | 2 of 14 |
| After (#19 and #20) | 12 of 14 |

- **What it tests:** a fixed plan goes through the same safety gate and executor as a model's plan. No model runs, so this says nothing about how well a model plans.
- **How success is decided:** from outside Cantata, by reading the app in front, Chrome's address or the Calculator display.
- **The two misses:** both were `open "Gmail"`. Gmail is a website, so a plain `open` finds no app. In the app, a spoken "open Gmail" falls back to the model.
- **The "before" score may be slightly too low:** in the first runs the Calculator task failed because the test looked for the wrong button name, not because of Cantata. That affects at most 2 of the 14. The test was fixed before the "after" score.
- **Not run:** the TextEdit typing tasks, because TextEdit's Open panel blocked the check.

Run the same seven tasks yourself (without `--only`, the TextEdit typing tasks run too). It moves your real mouse and types, so keep your hands off for about a minute per run:

```bash
make app-debug
python3 app/scripts/bench_drive.py --runs 2 --only open-chrome-short-name,open-gmail-web-app,gmail-in-new-tab,gmail-url-with-newline,search-in-chrome,switch-apps,click-named-button
```

## Speech to text on this Mac

Measured 28 December 2026 with `scripts/bench_offline.py --rounds 3`, on macOS 27.3. Six phrases, five macOS voices (US, UK, Australian, Irish and Indian English), three rounds: 90 transcriptions per model. The median clip is 2.0 seconds long.

| Model | Median | 95th percentile | Every word right |
|---|---|---|---|
| `parakeet:v3` | 54 ms | 90 ms | 90 of 90 |
| `whisper:turbo` | 2,883 ms | 3,499 ms | 90 of 90 |

- **What is timed:** from complete audio to finished text, with the model already loaded. Noticing that you stopped talking, planning and clicking are not included.
- **Limit:** computer-generated voices are clean. Expect more mistakes with a real voice in a noisy room. The three rounds repeat the same 30 recordings.
- `canary:180m-flash` and `whisper:small` were not measured.

## Hearing app names

Measured 16 December 2026, in [#13](https://github.com/shishirmehto/cantata/pull/13): 21 phrases in 8 macOS voices (168 recordings), Parakeet v3, before and after Cantata learned to correct app names against the apps you have installed.

| | Before | After |
|---|---|---|
| Right app or phrase | 133 of 168 | 150 of 168 |
| "Claude" heard as Claude | 28 of 40 | 39 of 40 |
| Indian English voices | 26 of 42 | 33 of 42 |

These recordings are not in the repository, so this test cannot be rerun as is.

## Instant commands

Measured 28 December 2026 with `scripts/bench_offline.py`. Recognising a request such as "scroll down" takes a median of 0.002 ms (12,000 matches). This is only the time to recognise the text, not to hear it or to act on it.

## Run the offline benchmark

It uses no network and no key, and does not touch your mouse. Speech models that are not downloaded are skipped.

```bash
make app                                   # once, sets up .venv
.venv/bin/cantata speech-model install parakeet:v3
.venv/bin/python scripts/bench_offline.py
```

## Not measured yet

- The full time from your voice to the click, per model. `cantata bench live` measures this on a small test app; we have no results to publish yet.
- Other products. We make no speed claims against them.
