#!/bin/bash
# Lock hook for the agent bridge: one script for UserPromptSubmit and PreToolUse. It only tests files.
# Per the Claude Code documentation only exit code 2 blocks, so it never exits 1 and any internal
# error exits 2 (fail closed).
#   - LOCKED exists            -> block every session
#   - markers/<session_id>     -> block that session until the owner's restart releases this machine
#   - otherwise                -> remember the session (seen/<session_id>) so a lockdown can mark it
trap 'echo "bridge: hook error, blocking" >&2; exit 2' ERR
set -e
umask 077
H="${BRIDGE_HOME:-$HOME/.agent-bridge}"
in=$(cat 2>/dev/null || true)
sid=$(printf '%s' "$in" | sed -n 's/.*"session_id" *: *"\([^"]*\)".*/\1/p' | head -1)
case "$sid" in *[!0-9A-Za-z-]*) sid="";; esac
[ "${#sid}" -ge 8 ] && [ "${#sid}" -le 64 ] || sid=""
if [ -e "$H/LOCKED" ]; then
  reason=$(head -c 200 "$H/LOCKED" 2>/dev/null)
  how="recovery needs the owner at the first Mac (a restart, then this machine is admitted again): gt_bridge status"
  echo "bridge LOCKDOWN: all communication is stopped. $reason $how" >&2
  exit 2
fi
if [ -n "$sid" ] && [ -e "$H/markers/$sid" ]; then
  echo "bridge: this session was open during a lockdown and stays locked until the owner's restart releases this machine (gt_bridge status), or until you restart it" >&2
  exit 2
fi
if [ -n "$sid" ]; then mkdir -p "$H/seen"; : > "$H/seen/$sid"; fi
exit 0
