# Cantata brand

Cantata is a voice and screen agent, so the mark is a voice that points.

## The Cue

A rounded speech bubble whose tail is the pointer, with three voice bars inside. It is defined in a 28 x 28 box:

- The tail tip is at (3, 3). This is the point the companion puts on its target.
- The bubble runs from 6.5 to 25.5 on both axes, with a corner radius of 7, centred on (16, 16). State glyphs and the scale and tilt anchors sit there.
- SVG path: `M3 3 L13 6.5 H18.5 A7 7 0 0 1 25.5 13.5 V18.5 A7 7 0 0 1 18.5 25.5 H13.5 A7 7 0 0 1 6.5 18.5 V13 Z`

The same geometry is drawn in four places. Change all of them together:

- `CueShape` in `app/Sources/CantataClient/UI/BuddyViews.swift`: the on-screen companion and the in-app mark.
- `StatusIcon` in `app/Sources/CantataApp/main.swift`: the menu-bar outline.
- `app/scripts/make_icon.swift`: the app icon. Run `swift app/scripts/make_icon.swift` to rebuild `AppIcon.icns`.
- `brand/src/kit.js`, `docs/favicon.svg` and `clients/linux/packaging/cantata.svg`.

## Palette: Nocturne

| Role | Light | Dark |
|---|---|---|
| Accent (`Theme.Palette.accent`) | `#6A4CF5` | `#8A72FF` |
| Accent high / deep | `#9A86FF` / `#4F33D6` | `#A897FF` / `#6A52F0` |
| Night plum (`nocturne`, icon background) | `#140F2B` | |
| Paused (unchanged) | `#F2A600` | `#FFBB2E` |
| Error (unchanged) | `#E3365A` | `#FF5577` |
| Done (unchanged) | `#1FA971` | `#38C98B` |

The onboarding colours in `OnboardingStyle.swift` are chosen to pass the WCAG checks in `OnboardingAccessibilityTests`.

## Type

- Wordmark: [Fraunces](https://fonts.google.com/specimen/Fraunces), SemiBold (SIL Open Font License).
- Marketing images: [Inter](https://fonts.google.com/specimen/Inter) (SIL Open Font License).
- The app itself uses the system font.

## Rebuilding the images

`brand/render.sh` renders every marketing image from `brand/src/kit.html` with headless Google Chrome, and the GIF with ffmpeg. It writes the files to `assets/` and `docs/`. Pass page names to render only some, for example `brand/render.sh hero-dark og`. The fonts load from Google Fonts, so the script needs a network connection.

The app screenshots are rendered by the app:

- Onboarding: `CantataApp --render-onboarding DIR`. `assets/cantata-app-onboarding-light.png` is `2-model-light.png`.
- Popover: `CantataApp --shot popover --theme light|dark --frame-file F`, then `screencapture -o -l "$(cat F)"`.

`brand/directions.png` shows the three directions that were considered. Nocturne was chosen.
