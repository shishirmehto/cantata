# Sourced by the FixtureApp e2e scripts (e2e_guide.sh, e2e_background.sh).
#
# One FixtureApp drive per Mac: worktrees and parallel sessions share one
# desktop, and `--target-app FixtureApp` matches any FixtureApp by name, so two
# drives at once read and click each other's window. fixture_lock takes a
# machine-wide lock, fixture_start refuses when a FixtureApp it did not start
# is running, and fixture_stop kills only the PID it started.
#
# Needs: APP (the app/ folder), CANTATA_CLIENT, PY, LOG.
# Exit codes: 3 busy (another drive or a stray FixtureApp), 4 unreachable (the
# window is not on screen, so it cannot be captured).

FIXTURE_LOCK=/tmp/cantata-fixture.lock

fixture_lock() {
  waited=0
  until mkdir "$FIXTURE_LOCK" 2>/dev/null; do
    owner="$(cat "$FIXTURE_LOCK/pid" 2>/dev/null || true)"
    if [ -n "$owner" ] && ! kill -0 "$owner" 2>/dev/null; then
      rm -rf "$FIXTURE_LOCK"  # its holder died without unlocking
      continue
    fi
    waited=$((waited + 1))
    if [ "$waited" -ge "${FIXTURE_LOCK_WAIT:-300}" ]; then
      echo "BUSY: another FixtureApp drive holds $FIXTURE_LOCK (pid ${owner:-unknown})" >&2
      exit 3
    fi
    sleep 1
  done
  echo $$ >"$FIXTURE_LOCK/pid"
}

fixture_unlock() {
  if [ "$(cat "$FIXTURE_LOCK/pid" 2>/dev/null)" = "$$" ]; then rm -rf "$FIXTURE_LOCK"; fi
}

fixture_start() {
  stray="$(pgrep -x FixtureApp || true)"
  if [ -n "$stray" ]; then
    echo "BUSY: a FixtureApp this run did not start is running (pid $(echo $stray)); it may be another session's drive. Not killing it." >&2
    exit 3
  fi
  # Started directly, not with `open`, so this run owns the PID. FixtureApp
  # never activates itself, so the frontmost app stays frontmost.
  "$APP/build/FixtureApp.app/Contents/MacOS/FixtureApp" >"$LOG/fixture.log" 2>&1 &
  FIXTUREPID=$!
  tries=0
  until "$CANTATA_CLIENT" locate --app FixtureApp --id search-field --in-app-frame >/dev/null 2>&1; do
    tries=$((tries + 1))
    if [ "$tries" -ge 40 ]; then
      echo "FixtureApp's search field never appeared over AX (10 s). Does cantata-client have Accessibility? Run: $CANTATA_CLIENT doctor" >&2
      exit 1
    fi
    sleep 0.25
  done
  if ! "$PY" -c '
import sys, Quartz
ws = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionOnScreenOnly, 0) or []
sys.exit(0 if any(w.get("kCGWindowOwnerPID") == int(sys.argv[1]) for w in ws) else 1)
' "$FIXTUREPID"; then
    echo "UNREACHABLE: FixtureApp's window is not on screen, so it cannot be captured. Usually a full-screen app is in front: switch to a desktop Space and run again." >&2
    exit 4
  fi
}

fixture_stop() {
  if [ -n "${FIXTUREPID:-}" ]; then kill "$FIXTUREPID" 2>/dev/null || true; fi
  FIXTUREPID=""
}
