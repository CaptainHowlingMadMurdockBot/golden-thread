#!/usr/bin/env python3
"""Run ONE build stage and say how it went: `gt_build_stage.py run --stage FILE [--log EVENTS] [--shadow]`.

FILE is JSON: {"stage": preflight|tests|build|review|screen|merge, "item": ..., "command": [argv...], "evidence": path}.
The command runs once, as an argument list, never through a shell. No retry and no queue logic lives here."""
import argparse
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gt_build_events  # noqa: E402
import gt_build_rules  # noqa: E402

STAGES = ("preflight", "tests", "build", "review", "screen", "merge")
BAD_RESULT = ("result: failed", "result: stopped", "result: not run", "result: refused")
# The event log uses the words the breaker and the score read; the printed outcome keeps its own.
EVENT_WORDS = {"ok": "ok", "failed": "fail", "parked": "parked", "unknown": "unknown"}


def load(path):
    with open(path, encoding="utf-8") as fh:
        spec = json.load(fh)
    if not isinstance(spec, dict):
        raise ValueError("a stage file is a JSON object")
    command = spec.get("command")
    if spec.get("stage") not in STAGES or not spec.get("item") or not isinstance(command, list) or not command \
            or not all(isinstance(a, str) for a in command):
        raise ValueError("a stage file needs a known stage, an item and a command given as a list of strings")
    return spec


def run(spec):
    """-> (outcome, cause, output). "unknown" when the command could not be run at all."""
    try:
        done = subprocess.run(spec["command"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, errors="replace")
    except OSError as exc:
        return "unknown", "unknown", "could not run: %s\n" % type(exc).__name__
    out = done.stdout or ""
    said = [line for line in out.splitlines() if line.startswith(BAD_RESULT)]
    if done.returncode == 0 and not said:
        return "ok", "", out
    found = gt_build_rules.classify(out)
    return ("parked" if found["outcome"] == "parked" else "failed"), found["cause"], out


def main(argv=None):
    ap = argparse.ArgumentParser(prog="gt_build_stage.py", description="Run one build stage.")
    ap.add_argument("command", choices=("run",))
    ap.add_argument("--stage", required=True, help="the JSON stage file")
    ap.add_argument("--log", help="event log to append the outcome to")
    ap.add_argument("--shadow", action="store_true", help="run nothing and write nothing")
    args = ap.parse_args(argv)
    try:
        spec = load(args.stage)
    except (OSError, ValueError) as exc:
        print("gt_build_stage: %s" % exc, file=sys.stderr)
        return 2
    outcome = {"stage": spec["stage"], "item": spec["item"], "outcome": "unknown", "cause": "",
               "evidence": spec.get("evidence") or ""}
    if args.shadow:
        print(json.dumps(dict(outcome, shadow=True)))
        return 0
    if args.log and outcome["evidence"] and os.path.realpath(args.log) == os.path.realpath(outcome["evidence"]):
        print("gt_build_stage: the evidence file cannot be the event log", file=sys.stderr)
        return 2
    outcome["outcome"], outcome["cause"], out = run(spec)
    try:                                        # the stage has run: its outcome is reported whatever follows
        if outcome["evidence"]:
            os.makedirs(os.path.dirname(os.path.abspath(outcome["evidence"])), exist_ok=True)
            with open(outcome["evidence"], "w", encoding="utf-8") as fh:
                fh.write(out)
        if args.log:
            gt_build_events.append(args.log, {"item": outcome["item"], "step": outcome["stage"],
                                              "result": EVENT_WORDS.get(outcome["outcome"], "unknown"),
                                              "actor": "script",
                                              "cause": outcome["cause"], "evidence": outcome["evidence"]})
    except (OSError, ValueError) as exc:
        outcome["record_error"] = type(exc).__name__
        print("gt_build_stage: the outcome could not be recorded (%s)" % type(exc).__name__, file=sys.stderr)
    print(json.dumps(outcome))
    return 0 if outcome["outcome"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
