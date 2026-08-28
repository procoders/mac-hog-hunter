#!/bin/bash
# Terminate one or more PIDs gracefully: SIGTERM first, give each process a
# couple seconds to shut down cleanly (flush files, close connections),
# then SIGKILL only whatever is still alive.
#
# This script does not decide WHAT to kill or ask for confirmation — that
# judgment call and the user's explicit go-ahead both have to happen before
# this is invoked. This only handles doing the kill itself safely once
# someone has already decided to.
#
# Usage: kill_gracefully.sh <pid> [pid...]
# Env:   WAIT_SECONDS=2 (default) — grace period between SIGTERM and SIGKILL
set -euo pipefail

WAIT_SECONDS="${WAIT_SECONDS:-2}"

if [ "$#" -eq 0 ]; then
  echo "Usage: kill_gracefully.sh <pid> [pid...]" >&2
  exit 1
fi

for pid in "$@"; do
  if ! kill -0 "$pid" 2>/dev/null; then
    echo "PID $pid: already gone, skipping"
    continue
  fi
  echo "PID $pid: sending SIGTERM"
  kill -TERM "$pid" 2>/dev/null || true
done

sleep "$WAIT_SECONDS"

for pid in "$@"; do
  if kill -0 "$pid" 2>/dev/null; then
    echo "PID $pid: still alive after ${WAIT_SECONDS}s, sending SIGKILL"
    kill -KILL "$pid" 2>/dev/null || true
  else
    echo "PID $pid: terminated cleanly"
  fi
done
