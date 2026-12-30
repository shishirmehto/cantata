# Design principles

This page says how Cantata looks, moves and speaks. [brand/README.md](brand/README.md) has the exact shape, palette and fonts.

## The Cue

- **The mark is a voice that points.** It is a speech bubble whose tail is the pointer, with three voice bars inside. The tip of the tail lands on the target.
- **It shows where Cantata is about to act.** It flies to the target, and the click comes after it lands. Only the overlay moves: in Background and Guide mode your real pointer stays put.
- **It is out of sight while Cantata rests.** It comes back when Cantata listens, works, points or asks.
- **Each state has a word and a colored dot.** Listening, Thinking and Working are violet. Waiting for you and Paused are amber. Error is red. Done is green.
- **It never takes focus.** The overlay is click-through except on its own buttons and drawings, and it never activates Cantata.

## What Cantata draws

- **A drawn word never passes for the system's or another app's.** Each label, pill and text starts with the Cantata mark, and each card is headed "Cantata".
- **Cantata never draws over a password field.**
- **A link in an answer is plain text**, so nothing on a card opens a page in one click past the safety gate.
- **Esc clears every drawing.**

## The app

- **It is a quiet utility around the Cue.** It has a menu-bar popover, onboarding, settings and history.
- **One source for the look.** Every color, font, corner radius, spring and timing in the overlay and the app comes from `Theme.swift`. Onboarding keeps its own color pairs in `OnboardingStyle.swift`, so that a test can check their contrast.
- **Light and dark both count.** Theme colors have a light and a dark value, and verification renders every window in both.
- **The app uses the system font.** Fraunces is for the wordmark and Inter is for marketing images.

## Accessibility

- Onboarding text meets WCAG AA contrast (4.5:1) in light and dark.
- A choice in onboarding never relies on color alone. The selected card has a thick border and the word "Selected", and a switch has its word next to it.
- Every onboarding control has a VoiceOver label and hint. Decorative art is hidden from VoiceOver, and every fact it shows is also in text.
- Reduce Motion, Reduce Transparency and Increase Contrast are honored.

## Words

- Name the company that gets the data, as the menu bar does: "Screen → OpenAI".
- Say what is wrong in plain words, with a way to retry or fix it.
- What Cantata says about data comes from `Disclosure.swift`, so onboarding, the popover and the menu bar agree.

## Check a change

`verify.sh render` renders every onboarding screen, and `verify.sh shots` captures each window and overlay state. Look at the images. No script catches a clipped window.
