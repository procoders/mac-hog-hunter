---
name: mac-hog-hunter
description: Diagnose why a Mac is slow, hot, fan-loud, or memory-starved by sampling system + process metrics over time and telling apart sustained resource hogs from one-off spikes, plus hunting for long-forgotten background processes (dev servers, watchers, orphaned automation) that quietly keep eating CPU/RAM. Use this whenever the user says their Mac is slow, laggy, overheating, hot, the fan is loud/spinning, the battery drains fast, or asks "what's eating my CPU/memory", "who's using all my RAM", "why is my laptop so hot", or wants to find and clean up zombie/orphaned/forgotten processes. A single `top`/Activity Monitor glance is not enough here — this skill's value is specifically in distinguishing a process that is CONSISTENTLY heavy from one that merely spiked once, which requires sampling over several minutes, not one snapshot.
---

# Mac Hog Hunter

## Why a single snapshot isn't enough

`top` or Activity Monitor shows a slice of one instant. A process compiling
something for 3 seconds and a process silently burning a full core for the
last two days look identical in that instant — but only one of them is
actually the problem. The core idea of this skill is: sample repeatedly over
a real time window, then look at *how often* something shows up as heavy,
not just whether it did once.

This skill assumes the `mac-system-stat` skill is installed alongside it
(sibling directory `../mac-system-stat/scripts/`) and reuses its `hoststat`
script for CPU/memory/temperature/power/fan readings rather than
reimplementing metric collection. If it's missing, tell the user and stop —
don't try to hand-roll equivalents with raw `top`/`vm_stat` parsing.

## Workflow

### 1. Quick triage first

Before setting up any sampling, run one snapshot:

```bash
../mac-system-stat/scripts/hoststat --text
```

If this alone already shows something obviously wrong — thermal state
critical, one process pinned at 300%+ CPU with a name that's clearly the
culprit, swap completely full — you may not need the full sampling loop.
Say so, and consider going straight to step 4 (zombie hunt) and step 5
(memory-by-app), since those are cheap and often explain an acute problem
immediately. Use judgment: if the picture is ambiguous or the user describes
an ongoing/intermittent problem ("it gets hot sometimes", "it's been
sluggish today"), sampling is the right next step.

### 2. Sample in the background

Run `scripts/monitor.sh` in the background so the conversation isn't
blocked for the sampling duration:

```bash
nohup scripts/monitor.sh <log_path> <num_samples> <interval_seconds> ../mac-system-stat/scripts/hoststat > /dev/null 2>&1 &
disown
```

Defaults that worked well in practice: 20 samples, 30s apart (~10 minutes
total). Adjust based on what the user describes — a problem that "happens
within a minute of opening the laptop" needs a shorter/tighter loop; a
problem that "creeps up over the course of the day" needs a longer one, or
several short runs at different times rather than one long one.

Since this runs in the background, don't poll for it — schedule a wakeup
(or otherwise defer) for roughly the total sampling duration plus a small
buffer, then come back to it. Tell the user it's running and roughly how
long it'll take before you have something to report.

### 3. Aggregate by app, not by PID

Once the log is complete (check for the `DONE` marker at the end of the
file), run:

```bash
python3 scripts/aggregate.py <log_path>
```

This groups every helper/renderer/GPU-process PID belonging to the same
`.app` bundle together — essential for anything Electron/Chromium-based,
which routinely spawns a dozen-plus processes for one logical app. It
reports, per app: how many of the N samples it appeared in the CPU top
list, its average CPU% across those appearances, and its peak. Read this
as:

- **High appearance count + high average** → sustained hog. This is the
  headline finding.
- **Low appearance count (1-2) + high peak, otherwise absent** → one-off
  spike. Worth a one-line mention, not an action item — spikes are normal
  (compiling, a burst of activity, a page load) and killing things over
  them is the wrong reflex.

### 4. Hunt for zombies — and know what that word actually means here

"Zombie" gets used loosely for two different things, and it matters which
one you're looking at:

- A **true zombie** (`ps` STAT column shows `Z`, listed as `<defunct>`) is
  already-dead — its parent just hasn't collected its exit status yet. It
  uses no real CPU/RAM. Not a performance problem; if it bothers the user,
  the fix is the *parent* process, never the zombie PID itself.
- An **orphaned process** is still fully alive and burning real resources,
  but whatever launched it (a terminal, an IDE, a build tool) is gone.
  This is almost always what's actually behind "there's a random dev
  server/build daemon still running two days later" — it's the one worth
  hunting for.

Independently of the sampling loop (this can run any time, doesn't need to
wait):

```bash
python3 scripts/find_zombies.py <min_hours_for_secondary_signal>
```

The primary signal it uses for orphans is **PPID == 1 and not present in
`launchctl list`**: any process whose parent dies gets reparented to
launchd (PID 1) on macOS, but launchd *also* directly parents plenty of
legitimate background services on purpose — so PPID==1 alone can't tell
"orphaned" from "supposed to run forever." Cross-checking against
`launchctl list` (which enumerates every job launchd actually manages)
resolves that ambiguity. The script further filters out OS-bundled
binaries, app extensions, and crash handlers, because those are *designed*
to detach from their parent (a crash handler specifically needs to survive
its parent dying to report the crash) — without this filter the PPID==1
signal is almost entirely false positives on a normal Mac. What's left
after filtering is heavily weighted toward real, actionable findings, and
each one is reported with its working directory (via `lsof`) — usually the
project it belongs to, and exactly what a human needs to recognize "oh
right, I forgot about that."

A secondary, weaker signal covers processes whose parent is still alive
but that are long-running and hold an open listening socket anyway
(e.g. a supervisor script that never exits) — these aren't strict orphans,
so treat them as "worth a manual look," not a kill candidate on the same
footing as a confirmed orphan.

If the sampling in step 3 showed a bursty (not steady) CPU pattern
correlating with file-system activity (e.g. `fsevents`/`fseventsd` also
showing up as a heavy/spiking process in the same samples), that's a strong
sign an orphan candidate is a file watcher reacting to something — worth
calling out explicitly, since it explains *why* the load is spiky rather
than constant.

### 5. Cross-check memory by app

A single `top` reading of memory suffers the same problem CPU does — one
big process is obvious, but an app spread across many small helpers isn't.
Run:

```bash
python3 scripts/mem_by_app.py
```

This sums RSS across every process for each app in one live pass (not
sampled — a live total is what matters for "how much RAM is this app
holding right now"). Cross-reference with what showed up in steps 3-4: an
app that's both a memory hog here and a sustained CPU hog in step 3 is a
stronger candidate for closing than one that's just heavy on one axis.

### 6. Report findings, categorized

Present results grouped into exactly these buckets, in the user's language,
distinguishing:

- **Consistently heavy** — appeared in most/all CPU samples with a high
  average. These are the real, ongoing load.
- **One-off spikes** — appeared once or twice with a high peak. Mention for
  completeness, but frame as "not the problem" so the user doesn't
  over-react to normal bursts.
- **True zombies (STAT=Z)** — if any showed up, mention them separately and
  briefly: harmless, not a resource problem, and not something to act on
  directly (their parent is the lever, not them).
- **Orphaned / forgotten processes** — the PPID==1 findings, tied to a
  specific working directory. Give the working directory and how long it's
  been running — that's what lets the user recognize "oh right, I forgot
  about that." Note the weaker "long-running with a listener, parent alive"
  findings separately as lower-confidence.
- **Memory hogs by app** — the aggregated RSS ranking, called out
  separately since an app can be a memory hog without being a CPU hog (or
  vice versa).

### 7. Propose action, never auto-kill

For each finding worth acting on, propose killing or restarting it and
explain *why* (which bucket it's in, what evidence supports it) — but do
not kill anything without explicit confirmation. This mirrors the general
rule around irreversible/impactful actions: quitting an app is usually
low-risk and recoverable, but it's still the user's call which of their
running programs and unsaved work gets interrupted.

**Before killing, re-verify the process is still the same one you
diagnosed** — re-check its start time (or elapsed time) and working
directory match what you found earlier. PIDs get reused by the OS, and time
has passed between diagnosis and action; killing a PID that now belongs to
something unrelated is exactly the kind of mistake this double-check
exists to prevent.

Once confirmed, kill with:

```bash
scripts/kill_gracefully.sh <pid> [pid...]
```

rather than `kill -9` directly. It sends SIGTERM first and only escalates
to SIGKILL after a couple seconds if the process is still alive — giving it
a chance to flush files or close connections cleanly, the same pattern
used by tools purpose-built for this (e.g.
[devclean](https://github.com/ImL1s/devclean)'s SIGTERM → wait → SIGKILL
sequencing).

After killing, take one more `hoststat --text` snapshot and show the
before/after delta (CPU load, memory %, temperature) so the user gets
concrete confirmation that it actually helped — not just a claim that it
should have.
