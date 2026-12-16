#!/bin/sh
# End-to-end: real brain (fake provider) + cantata-client in background mode + FixtureApp.
# Types "Jev" into FixtureApp's search field and presses Search through the
# brain's command path, then reads the result back over AX. Injects input
# only into FixtureApp; never moves the real pointer.
#
#   app/scripts/e2e_background.sh   (PYTHON=... to use another venv; E2E_PORT=... for another port)
#
# Needs: Python with the brain's deps (websockets, pillow), a debug build
# (swift build --product cantata-client) and build/FixtureApp.app (scripts/bundle.sh).
set -eu
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
APP="$ROOT/app"
PY="${PYTHON:-$ROOT/.venv/bin/python}"
CANTATA_CLIENT="$APP/.build/debug/cantata-client"
LOG="${E2E_LOG:-$ROOT/.scratch/e2e}"
PORT="${E2E_PORT:-8798}"  # not the app's 8765: a running Cantata owns that brain and its control socket
export CANTATA_PORT="$PORT"  # brain_ctl.py and frame_guard.py talk to ~/.cantata/control-$CANTATA_PORT.sock
mkdir -p "$LOG"
. "$APP/scripts/fixture.sh"
fixture_lock
cleanup() {
  [ -n "${CLIENTPID:-}" ] && kill "$CLIENTPID" 2>/dev/null || true
  [ -n "${BRAINPID:-}" ] && kill "$BRAINPID" 2>/dev/null || true
  fixture_stop
  fixture_forget_socket "$PORT"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

echo "== brain: cantata serve --provider fake:scripted --decider local"
PYTHONPATH="$ROOT/src" "$PY" -c 'import sys; from cantata.cli import main; sys.exit(main())' \
  serve --port "$PORT" --provider fake:scripted --decider local >"$LOG/brain.log" 2>&1 &
BRAINPID=$!
sleep 2

echo "== FixtureApp (opened in the background, never activated)"
fixture_start
FIELD="$("$CANTATA_CLIENT" locate --app FixtureApp --id search-field --in-app-frame)"
BUTTON="$("$CANTATA_CLIENT" locate --app FixtureApp --id search-button --in-app-frame)"
echo "   search-field at frame px $FIELD, search-button at $BUTTON"
FRONT_BEFORE="$(osascript -e 'tell application "System Events" to get name of first process whose frontmost is true')"

echo "== cantata-client connect --mode background --target-app FixtureApp --capture app (Private mode)"
"$CANTATA_CLIENT" connect --brain "ws://127.0.0.1:$PORT" --mode background --target-app FixtureApp --capture app --confirm yes --once 40 \
  >"$LOG/cantata-client.log" 2>&1 &
CLIENTPID=$!
sleep 4

echo "== frame guard: frames must show only FixtureApp"
SEND="$("$CANTATA_CLIENT" locate --app FixtureApp --id send-button)"
PYTHONPATH="$ROOT/src" "$PY" "$APP/scripts/frame_guard.py" "$FIELD" "$BUTTON" "$SEND"

echo "== brain act (through the safety gate and computer.commands)"
"$PY" "$APP/scripts/brain_ctl.py" act "click $FIELD" 'type "Jev"' "click $BUTTON" | tee "$LOG/act.json"
sleep 1

FRONT_AFTER="$(osascript -e 'tell application "System Events" to get name of first process whose frontmost is true')"
VALUE="$("$CANTATA_CLIENT" read --app FixtureApp --id search-field)"
RESULT="$("$CANTATA_CLIENT" read --app FixtureApp --id result-label)"
echo "== client log"
grep -E "session.created|cmd |nack|error|safety" "$LOG/cantata-client.log" || true
echo "== AX read-back: field=[$VALUE] result=[$RESULT]"
echo "== frontmost before=[$FRONT_BEFORE] after=[$FRONT_AFTER]"
if [ "$RESULT" = "Results for Jev" ] && [ "$FRONT_AFTER" != "FixtureApp" ]; then
  echo "PASS"
else
  echo "FAIL"
  exit 1
fi
