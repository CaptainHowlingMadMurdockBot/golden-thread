#!/usr/bin/env python3
"""SubagentStart hook: give every starting subagent short guidance on shell use.

Auto mode asks the owner to approve shell chaining, redirects and heredocs, and a prompt that
times out is a deny, so subagents stall. This adds one fixed paragraph to the subagent's context.

Reads the hook JSON from stdin and ignores its content. Prints nothing on any error (a malformed
or empty stdin included), always exits 0, never blocks. Needs no vault.
"""
import json
import sys

GUIDANCE = ("Use Read, Edit, Write, Grep and Glob for files. Run one simple shell command at a time: "
            "no chaining (&&, ||, ;), no redirects, no heredocs, no command substitution. "
            "Put any repeated multi-step edit in a script file and run that.")


def main():
    try:
        json.loads(sys.stdin.read())
        sys.stdout.write(json.dumps({"hookSpecificOutput": {
            "hookEventName": "SubagentStart",
            "additionalContext": GUIDANCE}}) + "\n")
        sys.stdout.flush()
    except BaseException:
        pass
    return 0


if __name__ == "__main__":
    try:
        main()
    except BaseException:
        pass
    sys.exit(0)
