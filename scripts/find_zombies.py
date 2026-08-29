#!/usr/bin/env python3
"""
Find processes worth a human's attention: true zombies, and orphaned
background processes that quietly outlived whatever started them.

Two genuinely different things get lumped together as "zombies" in casual
speech, and they need different handling:

1. TRUE zombies (ps STAT = 'Z', shown as <defunct>): a process that already
   finished, but its parent hasn't called wait() to collect its exit status
   yet, so a corpse-sized entry lingers in the process table. These use
   ~0 CPU and ~0 memory — they are not a performance problem by themselves,
   just noted for completeness. Fixing them means signaling or fixing the
   *parent*, never the zombie itself (it's already dead).

2. ORPHANED processes: still fully alive and consuming real CPU/RAM, but
   the thing that started them (a terminal, an IDE, a build tool) is gone.
   This is almost always what's actually behind "why is there a random dev
   server / build daemon still running two days later."

The correct signal for #2 is more specific than it first seems. On macOS,
any process whose parent dies gets reparented to launchd (PID 1) — but
launchd *also* directly parents plenty of legitimate long-running services
declared via LaunchAgents/LaunchDaemons (this is the normal, intended way
background services run). So PPID == 1 alone matches both "genuinely
orphaned" and "supposed to be running forever as a managed service" and
can't tell them apart on its own.

The disambiguator: `launchctl list` enumerates every job launchd actually
manages, including the PID of each one currently running. A PPID == 1
process whose PID does NOT appear there wasn't started by launchd at all —
launchd merely adopted it after its real parent exited. That's the
generic, framework-agnostic fingerprint for "orphaned," and it doesn't
require a list of known dev-tool process names to keep up to date.

In practice PPID==1-and-not-in-launchctl still isn't the whole story on
macOS: XPC services, app extensions (.appex bundles), and Chromium/Electron
crash handlers are *deliberately* built to detach and end up with PPID==1
by design (crash handlers specifically need to survive their parent dying
to be able to report the crash) without being registered as a persistent
launchctl job either. None of that is "orphaned" in any useful sense, so
those are filtered out by path/name before anything gets reported. What's
left after filtering is heavily weighted toward what actually matters:
user-launched project processes whose original parent died.

As a secondary, weaker signal, this script also flags long-running user
processes that hold an open listening socket even when their parent is
still alive — useful for cases like a supervisor/wrapper script that never
exits, which isn't a strict orphan but is worth a second look.

Usage: find_zombies.py [min_hours_for_secondary_signal]   (default: 2)
"""
import getpass
import subprocess
import sys


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True).stdout


def parse_etime(etime):
    """Parse BSD ps's elapsed-time format into seconds.

    macOS's ps (unlike Linux's) has no 'etimes' (seconds) keyword, only the
    human-readable 'etime': [[DD-]HH:]MM:SS. Handle all three shapes.
    """
    days = 0
    if "-" in etime:
        day_part, etime = etime.split("-", 1)
        days = int(day_part)
    fields = [int(f) for f in etime.split(":")]
    while len(fields) < 3:
        fields.insert(0, 0)
    hours, minutes, seconds = fields[-3], fields[-2], fields[-1]
    return days * 86400 + hours * 3600 + minutes * 60 + seconds


# Locations owned by the OS. A binary living here is a system service, so a
# PPID==1 process from one of these is expected rather than orphaned.
#
# These are matched against the START of the path, not as substrings. That
# distinction is the whole point: "/Library/Frameworks/" appears in the middle
# of plenty of user-owned paths — Xcode ships its Python at
# /Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/...,
# and python.org installs to /Library/Frameworks/Python.framework/. A
# substring match silently swallowed every process run through those
# interpreters, which is exactly the forgotten-dev-server case this script
# exists to find. (Found in the field: a `python -m http.server` orphaned for
# 15 days that this filter had been hiding.)
SYSTEM_PATH_PREFIXES = ("/System/",)

# Markers matched ANYWHERE in the path, because these components are designed
# to detach from their parent no matter which app bundle ships them — a crash
# handler in particular has to outlive the process it reports on.
DETACHED_BY_DESIGN_MARKERS = (
    ".appex/",
    "XPCServices/",
    "crashpad_handler",
)


def is_system_noise(command):
    return command.startswith(SYSTEM_PATH_PREFIXES) or any(
        m in command for m in DETACHED_BY_DESIGN_MARKERS
    )


def launchd_managed_pids():
    """PIDs launchd is directly running as declared jobs (LaunchAgents/Daemons)."""
    out = run(["launchctl", "list"])
    pids = set()
    for line in out.splitlines()[1:]:
        parts = line.split("\t")
        if parts and parts[0] not in ("-", "PID"):
            pids.add(parts[0])
    return pids


def get_cwd(pid):
    lsof_out = run(["lsof", "-nP", "-p", pid])
    for line in lsof_out.splitlines():
        fields = line.split()
        if len(fields) >= 9 and fields[3] == "cwd":
            return fields[8]
    return "?"


def get_listening_ports(pid):
    lsof_out = run(["lsof", "-nP", "-p", pid])
    ports = []
    for line in lsof_out.splitlines():
        if "(LISTEN)" in line:
            fields = line.split()
            if fields:
                ports.append(fields[-2] if len(fields) >= 2 else fields[-1])
    return ports


def main():
    min_hours = float(sys.argv[1]) if len(sys.argv) > 1 else 2.0
    min_seconds = min_hours * 3600
    me = getpass.getuser()

    ps_out = run(["ps", "-eo", "pid,ppid,etime,stat,user,comm"])
    rows = []
    for line in ps_out.splitlines()[1:]:
        parts = line.split(None, 5)
        if len(parts) < 6:
            continue
        pid, ppid, etime, stat, user, comm = parts
        rows.append((pid, ppid, etime, stat, user, comm))

    # --- 1. True zombies: informational only, never a kill target. ---
    true_zombies = [(pid, ppid, comm) for pid, ppid, etime, stat, user, comm in rows if stat.startswith("Z")]
    if true_zombies:
        print(f"=== {len(true_zombies)} true zombie process(es) (STAT=Z / <defunct>) ===")
        print("These are already dead and use no real resources — not a performance issue.")
        print("If you want them gone, the fix is their PARENT (signal it or restart it), not the zombie PID itself.\n")
        for pid, ppid, comm in true_zombies:
            print(f"  PID {pid} (parent PID {ppid}): {comm}")
        print()

    # --- 2. Orphans: PPID==1 but not a launchd-managed job. ---
    managed = launchd_managed_pids()
    orphans = []
    for pid, ppid, etime, stat, user, comm in rows:
        if user != me or ppid != "1" or stat.startswith("Z"):
            continue
        if pid in managed:
            continue  # legitimate launchd-managed service, not an orphan
        if is_system_noise(comm):
            continue  # XPC/appex/crash-handler: designed to detach, not a real orphan
        try:
            secs = parse_etime(etime)
        except ValueError:
            continue
        orphans.append((pid, secs, comm))

    if orphans:
        orphans.sort(key=lambda r: -r[1])
        print(f"=== {len(orphans)} likely orphaned process(es) (reparented to launchd, not launchd-managed) ===")
        print("Their original parent (terminal/IDE/build tool) is gone but these are still fully alive and using resources.\n")
        for pid, secs, comm in orphans:
            hours = secs / 3600.0
            cwd = get_cwd(pid)
            ports = get_listening_ports(pid)
            print(f"  PID {pid}\t{hours:.1f}h since parent exited\t{comm}")
            print(f"    cwd: {cwd}")
            if ports:
                print(f"    listening on: {', '.join(ports)}")
            print()
    else:
        print("No orphaned (PPID=1, not launchd-managed) processes found.\n")

    # --- 3. Secondary signal: long-running + listening, parent still alive. ---
    secondary = []
    for pid, ppid, etime, stat, user, comm in rows:
        if user != me or ppid == "1" or stat.startswith("Z"):
            continue
        if is_system_noise(comm):
            continue
        try:
            secs = parse_etime(etime)
        except ValueError:
            continue
        if secs < min_seconds:
            continue
        ports = get_listening_ports(pid)
        if ports:
            secondary.append((pid, secs, comm, ports))

    if secondary:
        secondary.sort(key=lambda r: -r[1])
        print(f"=== {len(secondary)} long-running process(es) (>{min_hours:.1f}h) with an open listening socket, parent still alive ===")
        print("Not orphans — something is still actively supervising these. Worth a manual look, not an automatic kill candidate.\n")
        for pid, secs, comm, ports in secondary:
            hours = secs / 3600.0
            cwd = get_cwd(pid)
            print(f"  PID {pid}\t{hours:.1f}h uptime\t{comm}")
            print(f"    cwd: {cwd}")
            print(f"    listening on: {', '.join(ports)}\n")


if __name__ == "__main__":
    main()
