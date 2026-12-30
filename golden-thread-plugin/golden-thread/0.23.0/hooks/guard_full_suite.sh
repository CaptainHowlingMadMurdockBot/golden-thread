#!/usr/bin/env bash
# PreToolUse: while .gt-coding-open exists, reserve the full suite and flag
# changes for the owner. The Python file (not a heredoc) reads the hook's stdin.
# Fail open silently; never emit an explicit permission grant.
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)" || exit 0
. "$HERE/gt_python.sh" 2>/dev/null || true   # Windows: the real interpreter, not the Store stub
# paranoid.signed_manifest: exit 3 means the integrity gate printed a refusal.
if [ -f "${HOME:-${USERPROFILE:-/nonexistent}}/.claude/golden-thread/integrity/integrity.json" ] || [ -f "${HOME:-${USERPROFILE:-/nonexistent}}/.claude/golden-thread/integrity/paranoid-sealed.json" ]; then
  python3 "$HERE/gt_integrity_gate.py" check guard "$HERE/$(basename "$0")" 2>/dev/null
  [ "$?" -eq 3 ] && exit 0
fi
python3 "$HERE/guard_full_suite.py" 2>/dev/null || true
exit 0
