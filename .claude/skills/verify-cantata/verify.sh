#!/bin/sh
# verify-cantata: drive the real Cantata app the way a user does and keep the proof.
#
#   .claude/skills/verify-cantata/verify.sh [SUITE ...]
#
# Suites (default: pre-merge):
#   doctor      read-only: builds present, permissions, port 8765, stray FixtureApp, full-screen Space
#   build       debug Cantata.app, FixtureApp.app and cantata-client from this checkout
#   selftest    Cantata.app --self-test: onboarding, disclosure gate, Demo dry run with its own brain
#   render      every onboarding screen rendered offscreen, light and dark (28 PNGs)
#   guide       e2e_guide.sh: Guide points at FixtureApp's search field and refuses to click
#   background  e2e_background.sh: Background mode types into FixtureApp through the safety gate
#   update      e2e_update.sh: signed update, tampered releases refused, rollback
#   shots       ui-shots.sh: overlay states and every window, light and dark (needs the screen)
#   claude      the claude-code: planner and claude-code-live: on your own Claude plan, five haiku calls
#   pre-merge   build doctor selftest render guide background update
#   all         pre-merge, then shots
#
# claude is in neither list: it spends your plan and needs a network and a signed-in
# `claude` CLI, and a contributor without a Claude plan could then never get exit 0.
# Ask for it by name when a change touches a Claude plan path (SKILL.md says which).
#
# Evidence goes to .scratch/verify/<run>/ (one folder per suite, plus summary.md);
# cleanup never removes it. Exit 0: every suite passed. 1: a suite failed.
# 2: nothing failed, but a suite was busy, unreachable or skipped, so the run is incomplete.
set -u
ROOT="$(cd "$(dirname "$0")/../../.." && pwd)"
cd "$ROOT"
PY="$ROOT/.venv/bin/python"
CLIENT="$ROOT/app/.build/debug/cantata-client"
APPBIN="$ROOT/app/build/Cantata.app/Contents/MacOS/Cantata"
SHOTBIN="$ROOT/app/.build/debug/CantataApp"
RUN="$ROOT/.scratch/verify/$(date -u +%Y%m%dT%H%M%SZ)-$(git rev-parse --short HEAD 2>/dev/null || echo nogit)"
mkdir -p "$RUN"
SUMMARY="$RUN/summary.tsv"
printf 'suite\tstatus\tseconds\tnote\n' >"$SUMMARY"

record() {  # suite status seconds note
  printf '%s\t%s\t%s\t%s\n' "$1" "$2" "$3" "$4" >>"$SUMMARY"
  printf '%-11s %-12s %4ss  %s\n' "$1" "$2" "$3" "$4"
}

# Run one suite: its stdout and stderr go to $RUN/<suite>/log.txt. The suite
# function prints its one-line note last and returns 0 pass, 1 fail, 3 busy,
# 4 unreachable, 5 skipped.
run() {
  name="$1"
  dir="$RUN/$name"
  mkdir -p "$dir"
  t0=$(date +%s)
  "suite_$name" "$dir" >"$dir/log.txt" 2>&1
  rc=$?
  note="$(tail -n 1 "$dir/log.txt" | cut -c1-160)"
  case $rc in
    130)
      record "$name" INTERRUPTED "$(( $(date +%s) - t0 ))" "stopped by Ctrl-C or a signal; no later suite runs"
      finish
      exit 130 ;;
  esac
  case $rc in
    0) status=PASS ;;
    3) status=BUSY ;;
    4) status=UNREACHABLE ;;
    5) status=SKIPPED ;;
    *) status=FAIL ;;
  esac
  record "$name" "$status" "$(( $(date +%s) - t0 ))" "$note"
}

suite_doctor() {
  bad=0
  for f in "$PY" "$CLIENT" "$APPBIN" "$SHOTBIN" "$ROOT/app/build/FixtureApp.app/Contents/MacOS/FixtureApp"; do
    if [ -x "$f" ]; then echo "ok   $f"; else echo "MISSING $f (run the build suite, or make venv)"; bad=1; fi
  done
  [ "$bad" = 0 ] || { echo "builds missing: run verify.sh build"; return 1; }
  echo "== cantata-client doctor (permissions belong to the app that runs this shell: Terminal, iTerm or Claude)"
  perms="$("$CLIENT" doctor 2>&1)" || { echo "$perms"; echo "cantata-client doctor failed to run"; return 1; }
  echo "$perms"
  for want in "Screen Recording" "Accessibility"; do
    if ! echo "$perms" | grep -q "^ok  *$want\$"; then
      echo "$want is not granted (or not reported). Grant it to the app running this shell (System Settings > Privacy & Security), then restart that app"
      return 4
    fi
  done
  echo "== make doctor (keys and models; informational, a missing key does not fail verification)"
  "$PY" -m cantata.cli doctor || true
  if lsof -nP -iTCP:8765 -sTCP:LISTEN >/dev/null 2>&1; then
    echo "note: a brain already listens on 8765 (the user's Cantata). Suites use other ports and never touch it."
  fi
  if ! /usr/bin/lockf -k -t 0 /tmp/cantata-fixture.lock true 2>/dev/null; then
    echo "note: another FixtureApp drive holds /tmp/cantata-fixture.lock; guide and background will wait up to 5 minutes for it"
  fi
  stray="$(pgrep -x FixtureApp || true)"
  if [ -n "$stray" ]; then
    echo "note: FixtureApp already running (pid $(echo $stray)), probably another session's drive; guide and background report BUSY rather than kill it"
    ps -o pid=,command= -p "$(echo $stray | tr ' ' ',')" || true
  fi
  space=0
  "$PY" - <<'EOF' || space=$?
import sys, Quartz
ws = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionOnScreenOnly, 0) or []
owners = {w.get("kCGWindowOwnerName") for w in ws}
# The Dock and Finder desktop windows are on screen on a normal desktop Space,
# and missing while a full-screen app has its own Space in front.
sys.exit(0 if "Dock" in owners or "Finder" in owners else 10)
EOF
  case $space in
    0) echo "desktop Space in front; FixtureApp drives can be captured" ;;
    10) echo "note: a full-screen app is in front, so FixtureApp's window is not on screen; guide and background will be UNREACHABLE until you switch to a desktop Space" ;;
    *) echo "the Space check failed to run with $PY (it needs the repo venv with pyobjc: make venv)"; return 1 ;;
  esac
  echo "doctor ok: builds present, permissions granted"
}

suite_build() {
  echo "== CANTATA_CONFIG=debug app/scripts/bundle.sh (Cantata.app and FixtureApp.app into app/build)"
  if ! xcrun clang --version >/dev/null 2>&1 && xcrun clang --version 2>&1 | grep -q 'license'; then
    echo "the Xcode license is not accepted (Xcode was updated?): the user runs 'sudo xcodebuild -license accept' in Terminal"
    return 4
  fi
  CANTATA_CONFIG=debug app/scripts/bundle.sh || { echo "bundle.sh failed"; return 1; }
  echo "== swift build: cantata-client and CantataApp (debug)"
  swift build --package-path app --product cantata-client || { echo "swift build cantata-client failed"; return 1; }
  swift build --package-path app --product CantataApp || { echo "swift build CantataApp failed"; return 1; }
  echo "built $(git rev-parse --short HEAD) debug"
}

suite_selftest() {
  "$APPBIN" --self-test "$1" >"$1/stdout.json" 2>"$1/stderr.txt"
  rc=$?
  cat "$1/stdout.json"
  port="$(sed -n 's/.*"port" : \([0-9]*\).*/\1/p' "$1/result.json" 2>/dev/null)"
  if [ -n "$port" ] && [ "$port" != 8765 ]; then rm -f "$HOME/.cantata/control-$port.sock"; fi
  if [ "$rc" = 0 ] && grep -q '"ok" : true' "$1/result.json" 2>/dev/null; then
    echo "dry run done, disclosure gate held, $(grep -o '"planned_steps" : [0-9]*' "$1/result.json")"
  else
    echo "self-test failed (exit $rc): see result.json, brain.log and stderr.txt"
    return 1
  fi
}

suite_render() {
  "$SHOTBIN" --render-onboarding "$1/onboarding" || { echo "render-onboarding exited non-zero"; return 1; }
  n=$(find "$1/onboarding" -name '*.png' -size +1k | wc -l | tr -d ' ')
  [ "$n" -ge 28 ] || { echo "only $n onboarding PNGs (want 28)"; return 1; }
  echo "$n onboarding screens rendered, light and dark"
}

e2e() {  # script dir
  E2E_LOG="$2" "app/scripts/$1"
  rc=$?
  case $rc in
    0) echo "PASS"; return 0 ;;
    3) return 3 ;;
    130) return 130 ;;
    4) return 4 ;;
    *) echo "FAIL (exit $rc): see log.txt and the logs beside it"; return 1 ;;
  esac
}

suite_guide() { e2e e2e_guide.sh "$1"; }
suite_background() { e2e e2e_background.sh "$1"; }

suite_update() {
  app/scripts/e2e_update.sh
  rc=$?
  cp "$ROOT/.scratch/e2e-update/"*.log "$ROOT/.scratch/e2e-update/"*.err "$1/" 2>/dev/null || true
  [ "$rc" = 0 ] || { echo "update e2e failed (exit $rc)"; return 1; }
}

suite_shots() {
  if [ -z "$(pgrep -x Dock)" ]; then echo "no Dock: no GUI session"; return 4; fi
  app/scripts/ui-shots.sh all || { echo "ui-shots.sh failed"; return 1; }
  mkdir -p "$1/ui"
  cp "$ROOT/.scratch/ui/"*.png "$1/ui/" 2>/dev/null || true
  echo "$(ls "$1/ui" | wc -l | tr -d ' ') screenshots; look at each one: a blank or clipped window is a failure no script catches"
}

suite_claude() { "$PY" -u scripts/check_claude_code.py --out "$1"; }

finish() {
  {
    echo "# verify-cantata $(basename "$RUN")"
    echo
    echo "Branch $(git rev-parse --abbrev-ref HEAD) at $(git rev-parse --short HEAD). Evidence: \`$RUN\`."
    echo
    echo "| Suite | Status | Seconds | Note |"
    echo "| --- | --- | --- | --- |"
    tail -n +2 "$SUMMARY" | awk -F '\t' '{ printf "| %s | %s | %s | %s |\n", $1, $2, $3, $4 }'
  } >"$RUN/summary.md"
  echo "summary: $RUN/summary.md"
}

trap 'echo "interrupted"; finish; exit 130' INT TERM

[ $# -gt 0 ] || set -- pre-merge
SUITES=""
for a in "$@"; do
  case "$a" in
    pre-merge) SUITES="$SUITES build doctor selftest render guide background update" ;;
    all) SUITES="$SUITES build doctor selftest render guide background update shots" ;;
    doctor|build|selftest|render|guide|background|update|shots|claude) SUITES="$SUITES $a" ;;
    *) echo "unknown suite: $a" >&2; exit 64 ;;
  esac
done

echo "verify-cantata: $(git rev-parse --abbrev-ref HEAD 2>/dev/null) @ $(git rev-parse --short HEAD 2>/dev/null), evidence in $RUN"
for s in $SUITES; do run "$s"; done

finish

if grep -q '	FAIL	' "$SUMMARY"; then exit 1; fi
if grep -qE '	(BUSY|UNREACHABLE|SKIPPED)	' "$SUMMARY"; then exit 2; fi
exit 0
