#!/usr/bin/env python3
"""Refuse AskUserQuestion while an autonomous window is open."""

import json
import os
import sys

sys.dont_write_bytecode = True

REASON = (
    "An autonomous window is open and the owner is away. Do not wait on a prompt: "
    "decide, note the choice, and carry on. Only for a step that cannot be undone "
    "(a merge into main, an install over the running version, deleting, anything "
    "leaving this machine): end your turn with one written question instead."
)


def _annotated(payload, reason):
    """The repeat counter every guard keeps on its refusals (gt_refusals, 0.22.0). Never raises: the reason as it was."""
    try:
        import gt_refusals
        gt_refusals.use_session(payload)
        return gt_refusals.annotate("guard_auto_ask", reason)
    except Exception:
        return reason


def main():
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict) or payload.get("tool_name") != "AskUserQuestion":
            return 0
        here = os.path.dirname(os.path.realpath(__file__))
        sys.path.insert(0, os.path.join(here, "..", "scripts"))
        import gt_expiry_guard
        import gt_auto

        pid, start, _ = gt_expiry_guard.claude_ancestor()
        if not pid or start is None or start == "":
            return 0
        if gt_auto.window_until(pid, start) > 0:
            print(json.dumps({"hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": _annotated(payload, REASON),
            }}))
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
