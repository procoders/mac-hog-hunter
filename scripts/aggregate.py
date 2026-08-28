#!/usr/bin/env python3
"""
Aggregate a monitor.sh log into per-app stats, so a process that spawns many
helper PIDs (any Electron/Chromium app, browsers, etc.) is judged as one
entity instead of N unrelated rows.

The point of aggregating across samples rather than reading one snapshot is
to separate two very different situations that look identical in a single
`top`: a process that is consistently heavy (shows up near the top in most
samples) versus one that had a single burst (shows up once, e.g. because it
was compiling something or handling one big request) and is otherwise idle.
Only the first kind is worth doing something about.

Usage: aggregate.py <monitor_log_path>
"""
import re
import sys
from collections import defaultdict

APP_BUNDLE_RE = re.compile(r"/([^/]+)\.app/")


def normalize_app(command):
    """Collapse a full command path down to a stable app identity.

    Any path containing '/Something.app/' is that app, regardless of which
    helper/renderer/GPU-process binary inside it actually ran. Everything
    else falls back to a system/user bucket by top-level path, then to the
    bare command name.
    """
    m = APP_BUNDLE_RE.search(command)
    if m:
        return m.group(1)
    if command.startswith("/System/") or command.startswith("/usr/") or command.startswith("/sbin/") or command.startswith("/Library/"):
        return "macOS system"
    return command.split("/")[-1].split()[0] if command else "unknown"


def parse_log(path):
    samples = []
    current = None
    section = None
    with open(path) as f:
        for line in f:
            line = line.rstrip("\n")
            if line.startswith("===== SAMPLE"):
                if current:
                    samples.append(current)
                current = {"cpu_rows": [], "mem_rows": [], "summary": None}
                section = None
                continue
            if current is None:
                continue
            if line.startswith("CPU ") and "Memory" in line:
                current["summary"] = line
                continue
            if line.startswith("--- top CPU"):
                section = "cpu"
                continue
            if line.startswith("--- top RSS"):
                section = "mem"
                continue
            if not line.strip() or line == "DONE":
                continue
            parts = line.split("\t")
            if len(parts) != 4:
                continue
            pid, val, pctmem, command = parts
            row = (pid, val, pctmem, command)
            if section == "cpu":
                current["cpu_rows"].append(row)
            elif section == "mem":
                current["mem_rows"].append(row)
    if current:
        samples.append(current)
    return samples


def main():
    if len(sys.argv) != 2:
        print("Usage: aggregate.py <monitor_log_path>", file=sys.stderr)
        sys.exit(1)

    samples = parse_log(sys.argv[1])
    n = len(samples)
    if n == 0:
        print("No samples found in log.")
        return

    # Per-app CPU load is tracked per-SAMPLE (one number per sample: the
    # app's heaviest helper process in that sample), not per-row, because an
    # Electron-style app can contribute several rows to a single sample's
    # top-12 (multiple helpers at once) and that must not inflate its
    # "how many samples was this heavy in" count beyond the actual N.
    cpu_per_sample = defaultdict(list)   # app -> [max cpu% in each sample it appeared]
    mem_hits = defaultdict(list)

    for s in samples:
        sample_max = defaultdict(float)
        for pid, cpu, mem, command in s["cpu_rows"]:
            if pid == "PID":  # stray `ps aux` header row, not a real process
                continue
            try:
                cpu_val = float(cpu)
            except ValueError:
                continue
            app = normalize_app(command)
            sample_max[app] = max(sample_max[app], cpu_val)
        for app, val in sample_max.items():
            cpu_per_sample[app].append(val)

        for pid, rss, mem, command in s["mem_rows"]:
            if pid == "PID":
                continue
            try:
                rss_val = float(rss) / 1024.0  # KB -> MB
            except ValueError:
                continue
            app = normalize_app(command)
            mem_hits[app].append(rss_val)

    print(f"Parsed {n} samples.\n")

    print("=== CPU: how many samples each app showed up heavy in, and how heavy ===")
    print(f"(High 'in N/{n}' + high avg = sustained hog. Low count + high max = one-off spike.)\n")
    rows = []
    for app, vals in cpu_per_sample.items():
        rows.append((app, len(vals), sum(vals) / len(vals), max(vals)))
    rows.sort(key=lambda r: (r[1], r[2]), reverse=True)
    print(f"{'app':<28} {'in N/'+str(n):<10} {'avg cpu%':<10} {'max cpu%':<10}")
    for app, count, avg, mx in rows[:20]:
        print(f"{app:<28} {count:<10} {avg:<10.1f} {mx:<10.1f}")

    print("\n=== Memory: total RSS per app, summed across its helper processes (per-sample snapshot, not cumulative) ===\n")
    # Use the last sample's mem rows summed by app as the headline number,
    # but also report how many samples each app showed up with non-trivial RSS.
    last_mem = defaultdict(float)
    for pid, rss, mem, command in samples[-1]["mem_rows"]:
        if pid == "PID":
            continue
        try:
            rss_val = float(rss) / 1024.0
        except ValueError:
            continue
        app = normalize_app(command)
        last_mem[app] += rss_val
    mem_rows = sorted(last_mem.items(), key=lambda kv: kv[1], reverse=True)
    print(f"{'app':<28} {'RSS in last sample (MB)':<26}")
    for app, mb in mem_rows[:15]:
        print(f"{app:<28} {mb:<26.1f}")


if __name__ == "__main__":
    main()
