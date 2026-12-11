#!/usr/bin/env bash
# Run the whole app locally on dummy data with one command: the analysis
# service's mock broker, this repo's sqlite dev worker and a Vite dev server
# pointed at them. Nothing here touches a real consdb, a developer's own broker
# or the end-to-end stack; each has its own ports.
#
# The data is a sqlite file of synthetic exposures, built on the first run and
# reused after that. Saved workspaces sit beside it. Delete .dev-local/ to
# start afresh.
#
#   npm run dev:local
#   DDV_LOCAL_ROWS=20000 npm run dev:local
#
# Requires the analysis service checked out beside this repo and a Python that
# can import it: the active one, or the one named by DDV_PYTHON.
#
#   DDV_PYTHON        python to run the broker and worker with (default: python)
#   DDV_SERVICE       analysis service checkout (default: ../rubintv_analysis_service)
#   DDV_LOCAL_WS_PORT broker port (default 9928)
#   DDV_LOCAL_APP_PORT Vite port (default 5175)
#   DDV_LOCAL_ROWS    synthetic exposures (default 100000)
#   DDV_LOCAL_DIR     where the database, workspaces and log live (default .dev-local)
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
PY="${DDV_PYTHON:-python}"
SERVICE="${DDV_SERVICE:-$HERE/../rubintv_analysis_service}"
PORT="${DDV_LOCAL_WS_PORT:-9928}"
APP_PORT="${DDV_LOCAL_APP_PORT:-5175}"
ROWS="${DDV_LOCAL_ROWS:-100000}"
DIR="${DDV_LOCAL_DIR:-$HERE/.dev-local}"
LOG="$DIR/backend.log"

die() {
  echo "dev:local: $*" >&2
  exit 1
}

[ -f "$SERVICE/scripts/mock_server.py" ] ||
  die "no analysis service checkout at $SERVICE; set DDV_SERVICE"
"$PY" -c 'import lsst.rubintv.analysis.service, sqlalchemy, yaml' 2>/dev/null ||
  die "'$PY' cannot import the analysis service. Activate its conda environment, or set DDV_PYTHON to that environment's python."
port_open() {
  nc -z localhost "$1" >/dev/null 2>&1
}
for p in "$PORT" "$APP_PORT"; do
  if port_open "$p"; then
    die "port $p is already in use; is dev:local running already? (DDV_LOCAL_WS_PORT and DDV_LOCAL_APP_PORT change the ports)"
  fi
done

mkdir -p "$DIR/workspaces"
: >"$LOG"
PIDS=()
cleanup() {
  trap - EXIT INT TERM
  [ ${#PIDS[@]} -eq 0 ] || kill "${PIDS[@]}" 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 130' INT TERM

# Waits until the port answers, giving up if the process behind it has died.
wait_for() {
  local pid=$1 what=$2
  shift 2
  until "$@"; do
    if ! kill -0 "$pid" 2>/dev/null; then
      tail -n 20 "$LOG" >&2
      die "$what stopped while starting; the lines above are the end of $LOG"
    fi
    sleep 0.3
  done
}

echo "dev:local: starting the broker and worker (log: $LOG)"
"$PY" "$SERVICE/scripts/mock_server.py" -p "$PORT" -a localhost >>"$LOG" 2>&1 &
PIDS+=($!)
wait_for $! "the broker" port_open "$PORT"

"$PY" "$HERE/scripts/dev_worker.py" -p "$PORT" --rows "$ROWS" --service "$SERVICE" \
  --db "$DIR/testdb.sqlite" --user-path "$DIR/workspaces" >>"$LOG" 2>&1 &
PIDS+=($!)
# The first run builds the database, which takes a few seconds.
wait_for $! "the worker" grep -q 'testdb ready at' "$LOG"

echo "dev:local: data in $DIR/testdb.sqlite ($ROWS exposures); choose the 'testdb' instrument"
cd "$HERE"
# In the background and waited for, not in the foreground: bash runs the traps
# above only between commands, so a foreground Vite would outlive a `kill` of
# this script and leave the broker and worker behind too. Vite is run directly
# so the signal reaches it and not a wrapper. It keeps the terminal for its
# keyboard shortcuts.
VITE_DDV_WS_PATH=ws VITE_DDV_WS_PORT="$PORT" \
  "$HERE/node_modules/.bin/vite" --host 127.0.0.1 --port "$APP_PORT" --strictPort <&0 &
PIDS+=($!)
wait $!
