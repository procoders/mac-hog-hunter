#!/usr/bin/env python3
"""
Sum RSS memory across ALL processes, grouped by app, in one live snapshot.

Why this exists separately from aggregate.py: monitor.sh only records the
top ~12 processes per sample, which is enough to catch the single heaviest
helper of an app but understates apps that spread their footprint across
many small-to-medium processes (this is normal for Electron/Chromium apps
with many renderer/GPU/utility helpers). Summing every matching PID's RSS
in one live pass gives the true total.

Usage: mem_by_app.py
"""
import re
import subprocess
from collections import defaultdict

APP_BUNDLE_RE = re.compile(r"/([^/]+)\.app/")


def normalize_app(command):
    m = APP_BUNDLE_RE.search(command)
    if m:
        return m.group(1)
    if command.startswith(("/System/", "/usr/", "/sbin/", "/Library/")):
        return "macOS system"
    return command.split()[0].split("/")[-1] if command else "unknown"


def main():
    out = subprocess.run(["ps", "aux"], capture_output=True, text=True, check=True).stdout
    lines = out.splitlines()[1:]

    totals = defaultdict(float)
    counts = defaultdict(int)
    for line in lines:
        parts = line.split(None, 10)
        if len(parts) < 11:
            continue
        rss_kb = parts[5]
        command = parts[10]
        try:
            rss_mb = float(rss_kb) / 1024.0
        except ValueError:
            continue
        app = normalize_app(command)
        totals[app] += rss_mb
        counts[app] += 1

    rows = sorted(totals.items(), key=lambda kv: kv[1], reverse=True)
    print(f"{'app':<28} {'total RSS (MB)':<16} {'# processes':<12}")
    for app, mb in rows[:25]:
        print(f"{app:<28} {mb:<16.1f} {counts[app]:<12}")


if __name__ == "__main__":
    main()
