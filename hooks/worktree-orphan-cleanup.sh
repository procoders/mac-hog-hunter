#!/bin/bash
# PreToolUse hook on Bash: before a `git worktree remove <path>` (or a raw
# `rm -rf` on a .worktrees/*|.claude/worktrees/* directory) runs, find and
# gracefully kill any process whose cwd is still inside that path.
#
# Why this exists: `git worktree remove` only deletes the git-managed
# directory metadata — it does nothing to processes that happen to have
# that directory as their cwd (a dev server, a test watcher, etc. left
# running inside it). Those processes get orphaned (reparented to launchd)
# the moment their real parent shell/session exits, and then sit there for
# days eating CPU/RAM/swap. This was found and manually cleaned dozens of
# times in one session before this hook existed — see the mac-hog-hunter
# skill for the general-purpose version of this hunt.
#
# Performance note: querying cwd per-process via `lsof -p <pid>` in a loop
# is easily 100x slower than one batched call across every pid at once
# (each lsof invocation has real startup overhead; ~700 processes took
# under a second batched vs. multiple minutes looped). Always batch.
#
# Never blocks the actual command: this always exits 0. A failure to find
# or kill a stray process should not stop the user's git operation.
set -uo pipefail

INPUT="$(cat)"
COMMAND="$(echo "$INPUT" | jq -r '.tool_input.command // empty' 2>/dev/null)"

# Extract the worktree path from either command shape:
#   git worktree remove [--force] <path>
#   rm -rf .../.worktrees/<name>  or  .../.claude/worktrees/<name>
TARGET=""
if echo "$COMMAND" | grep -qE '\bgit[[:space:]]+worktree[[:space:]]+remove\b'; then
  TARGET="$(echo "$COMMAND" | sed -E 's/.*git[[:space:]]+worktree[[:space:]]+remove[[:space:]]+//' | sed -E 's/--force[[:space:]]*//g; s/(^|[[:space:]])-f([[:space:]]|$)/ /g' | awk '{print $1}' | tr -d "'\"")"
elif echo "$COMMAND" | grep -qE '\brm[[:space:]]+-[a-zA-Z]*r[a-zA-Z]*f[a-zA-Z]*[[:space:]]'; then
  TARGET="$(echo "$COMMAND" | grep -oE '[^ ]*\.(worktrees|claude/worktrees)/[^ ]+' | head -1 | tr -d "'\"")"
fi

[ -z "$TARGET" ] && exit 0

# Resolve to an absolute, symlink-resolved path so it matches lsof's output
# (macOS /tmp is a symlink to /private/tmp, etc. — plain `pwd` won't resolve it).
case "$TARGET" in
  /*) ABS_TARGET="$TARGET" ;;
  *)  CWD_JSON="$(echo "$INPUT" | jq -r '.cwd // empty' 2>/dev/null)"
      ABS_TARGET="${CWD_JSON:-$PWD}/$TARGET" ;;
esac
ABS_TARGET="$(cd "$ABS_TARGET" 2>/dev/null && pwd -P || echo "$ABS_TARGET")"

[ -z "$ABS_TARGET" ] && exit 0

PIDS="$(ps -eo pid= -u "$(id -u)" | tr -d ' ' | paste -sd, -)"
[ -z "$PIDS" ] && exit 0

MATCHES="$(lsof -a -d cwd -nP -p "$PIDS" 2>/dev/null | awk -v t="$ABS_TARGET" 'NR>1 && ($NF==t || index($NF, t"/")==1) {print $2}' | sort -u)"

[ -z "$MATCHES" ] && exit 0

for pid in $MATCHES; do
  kill -TERM "$pid" 2>/dev/null
done
sleep 2
for pid in $MATCHES; do
  kill -0 "$pid" 2>/dev/null && kill -KILL "$pid" 2>/dev/null
done

COUNT="$(echo "$MATCHES" | wc -l | tr -d ' ')"
echo "{\"systemMessage\": \"worktree-orphan-cleanup: killed $COUNT process(es) still running inside $ABS_TARGET before removal\"}"
exit 0
