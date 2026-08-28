#!/bin/bash
# Samples system + process state at a fixed interval and appends to a log.
# Meant to be run in the background (nohup ... &) so the caller isn't blocked.
#
# Usage: monitor.sh <output_log> <num_samples> <interval_seconds> <hoststat_path>
set -euo pipefail

LOG="${1:?output log path required}"
SAMPLES="${2:-20}"
INTERVAL="${3:-30}"
HOSTSTAT="${4:?path to mac-system-stat scripts/hoststat required}"

: > "$LOG"
for i in $(seq 1 "$SAMPLES"); do
  echo "===== SAMPLE $i $(date '+%Y-%m-%d %H:%M:%S') =====" >> "$LOG"
  "$HOSTSTAT" --text >> "$LOG" 2>&1

  echo "--- top CPU (pid  %cpu  %mem  command) ---" >> "$LOG"
  ps aux | tail -n +2 | sort -rk3 | awk 'NR<=12{printf "%s\t%s\t%s\t%s\n",$2,$3,$4,$11}' >> "$LOG"

  echo "--- top RSS memory (pid  rss_kb  %mem  command) ---" >> "$LOG"
  ps aux | sort -rk6 | awk 'NR<=12{printf "%s\t%s\t%s\t%s\n",$2,$6,$4,$11}' >> "$LOG"

  echo >> "$LOG"
  if [ "$i" -lt "$SAMPLES" ]; then
    sleep "$INTERVAL"
  fi
done
echo "DONE" >> "$LOG"
