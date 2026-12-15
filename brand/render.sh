#!/usr/bin/env bash
# Render Cantata's marketing images from brand/src/kit.html with headless Chrome.
# Usage: brand/render.sh [page ...]   (default: all). Needs Google Chrome and ffmpeg (for the GIF).
set -euo pipefail
cd "$(dirname "$0")/.."
CHROME="${CHROME:-/Applications/Google Chrome.app/Contents/MacOS/Google Chrome}"
KIT="file://$PWD/brand/src/kit.html"
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT

# page  css-width css-height  scale  output
PAGES="
logo-light 1836 412 1 assets/cantata-logo-light.png
logo-dark 1836 412 1 assets/cantata-logo-dark.png
og 1200 630 1 docs/og.png
hero-light 1600 800 1 assets/cantata-readme-hero-light.png
hero-dark 1600 800 1 assets/cantata-readme-hero-dark.png
compare 1600 900 1 assets/cantata-feature-compare.png
how 1600 900 1 assets/cantata-feature-how-it-works.png
modes 1600 900 1 assets/cantata-feature-modes.png
states 1154 212 2 assets/cantata-app-states-dark.png
confirm 600 361 2 assets/cantata-app-confirm-light.png
"

shot() {  # page w h scale out [query]
  local bg=--default-background-color=FFFFFFFF; case "$1" in logo-*) bg=--default-background-color=00000000 ;; esac
  for _ in 1 2 3; do  # Chrome is occasionally killed at startup; retry.
    "$CHROME" --headless=new --disable-gpu --hide-scrollbars --force-device-scale-factor="$4" \
      --virtual-time-budget=10000 --window-size="$2,$3" "$bg" \
      --screenshot="$5" "$KIT?p=$1${6:-}" >/dev/null 2>&1 && return 0
    sleep 1
  done
  return 1
}

ONLY=" $* "
want() { [ "$ONLY" = "  " ] || [[ "$ONLY" == *" $1 "* ]]; }
echo "$PAGES" | while read -r p w h s out; do
  [ -z "$p" ] && continue
  want "$p" || continue
  shot "$p" "$w" "$h" "$s" "$out" && echo "wrote $out"
done

if want talk; then
  N=48
  for i in $(seq 0 $((N - 1))); do
    shot talk 600 600 1 "$TMP/f$(printf %03d "$i").png" "&t=$(echo "scale=4; $i / $N" | bc)"
  done
  ffmpeg -loglevel error -y -framerate 12 -i "$TMP/f%03d.png" -vf "split[a][b];[a]palettegen=max_colors=128[p];[b][p]paletteuse=dither=bayer:bayer_scale=4" -loop 0 assets/cantata-hook-talk-small.gif
  echo "wrote assets/cantata-hook-talk-small.gif"
fi

# docs/ serves copies of the logos and the GIF.
cp assets/cantata-logo-light.png assets/cantata-logo-dark.png assets/cantata-hook-talk-small.gif docs/assets/
