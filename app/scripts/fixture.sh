# Sourced by the FixtureApp e2e scripts (e2e_guide.sh, e2e_background.sh).
#
# One FixtureApp drive per Mac: worktrees and parallel sessions share one
# desktop, and `--target-app FixtureApp` matches any FixtureApp by name, so two
# drives at once read and click each other's window. fixture_lock takes a
# machine-wide lock (flock), fixture_start refuses when a FixtureApp it did not start
# is running, and fixture_stop kills only the PID it started.
#
# Needs: APP (the app/ folder), CANTATA_CLIENT, PY, LOG.
# Exit codes: 3 busy (another drive holds the lock, or a FixtureApp this run
# did not start is running), 4 unreachable (the window is not on screen).

FIXTURE_LOCK=/tmp/cantata-fixture.lock

# Hold an flock(2) on $FIXTURE_LOCK for as long as this shell lives. The
# lock sits on fd 9, which this shell (and every process it starts) keeps
# open, and the kernel drops it when the last of them exits, so a killed run
# never leaves a stale lock. Python takes the lock because macOS has no
# flock(1). Waits FIXTURE_LOCK_WAIT seconds (default 300) for another drive.
fixture_lock() {
  exec 9>>"$FIXTURE_LOCK"
  locked=0
  "$PY" -c '
import fcntl, sys, time
deadline = time.time() + float(sys.argv[1])
while True:
    try:
        fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)
        sys.exit(0)
    except BlockingIOError:
        if time.time() >= deadline:
            sys.exit(75)
        time.sleep(0.5)
' "${FIXTURE_LOCK_WAIT:-300}" || locked=$?
  case $locked in
    0) ;;
    75) echo "BUSY: another FixtureApp drive holds $FIXTURE_LOCK" >&2; exit 3 ;;
    *) echo "could not take $FIXTURE_LOCK with $PY (it needs the repo venv: make venv)" >&2; exit 1 ;;
  esac
}

fixture_start() {
  stray="$(pgrep -x FixtureApp || true)"
  if [ -n "$stray" ]; then
    echo "BUSY: a FixtureApp this run did not start is running (pid $(echo $stray)); it may be another session's drive. Not killing it." >&2
    exit 3
  fi
  # `open -g` keeps the frontmost app frontmost (a binary started from a
  # shell comes to the front). No FixtureApp ran before, and the lock keeps
  # other drives out, so the newest FixtureApp is the one this run opened.
  open -g -n -o "$LOG/fixture.log" --stderr "$LOG/fixture.log" "$APP/build/FixtureApp.app"
  tries=0
  until FIXTUREPID="$(pgrep -nx FixtureApp)"; do
    tries=$((tries + 1))
    if [ "$tries" -ge 40 ]; then echo "FixtureApp did not start (10 s)" >&2; exit 1; fi
    sleep 0.25
  done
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

# The brain does not remove its control socket when it is stopped; remove the
# test brain's, which only this run used (never 8765's).
fixture_forget_socket() {  # port
  if [ "$1" != 8765 ]; then rm -f "$HOME/.cantata/control-$1.sock"; fi
}
