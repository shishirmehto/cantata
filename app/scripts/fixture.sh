# Sourced by the FixtureApp e2e scripts (e2e_guide.sh, e2e_background.sh).
#
# One FixtureApp drive per Mac: worktrees and parallel sessions share one
# desktop, and `--target-app FixtureApp` matches any FixtureApp by name, so two
# drives at once read and click each other's window. fixture_lock takes a
# machine-wide lock (lockf), fixture_start refuses when a FixtureApp it did not start
# is running, and fixture_stop kills only the PID it started.
#
# Needs: APP (the app/ folder), CANTATA_CLIENT, PY, LOG.
# Exit codes: 3 busy (a FixtureApp this run did not start), 75 busy (lockf timed
# out waiting for another drive), 4 unreachable (the window is not on screen).

FIXTURE_LOCK=/tmp/cantata-fixture.lock

# Run the calling script again under lockf(1): a kernel lock on
# $FIXTURE_LOCK that is released when the script ends, however it ends, so
# no stale lock is left behind. Call it before anything else:
#   fixture_lock "$0" "$@"
# lockf exits 75 when another drive holds the lock longer than
# FIXTURE_LOCK_WAIT seconds (default 300).
fixture_lock() {
  if [ "${FIXTURE_LOCKED:-}" = "$FIXTURE_LOCK" ]; then return 0; fi
  FIXTURE_LOCKED="$FIXTURE_LOCK" exec /usr/bin/lockf -k -t "${FIXTURE_LOCK_WAIT:-300}" "$FIXTURE_LOCK" /bin/sh "$@"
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
  # 0: on screen. 10: off screen. Anything else: the check itself broke.
  onscreen=0
  "$PY" -c '
import sys, Quartz
ws = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionOnScreenOnly, 0) or []
sys.exit(0 if any(w.get("kCGWindowOwnerPID") == int(sys.argv[1]) for w in ws) else 10)
' "$FIXTUREPID" || onscreen=$?
  case $onscreen in
    0) ;;
    10)
      echo "UNREACHABLE: FixtureApp's window is not on screen, so it cannot be captured. Usually a full-screen app is in front: switch to a desktop Space and run again." >&2
      exit 4 ;;
    *)
      echo "the on-screen check failed to run with $PY (it needs the repo venv with pyobjc: make venv)" >&2
      exit 1 ;;
  esac
}

fixture_stop() {
  if [ -n "${FIXTUREPID:-}" ]; then kill "$FIXTUREPID" 2>/dev/null || true; fi
  FIXTUREPID=""
}
