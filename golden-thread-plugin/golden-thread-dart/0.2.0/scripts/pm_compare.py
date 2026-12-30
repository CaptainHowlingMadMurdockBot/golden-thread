"""Post-mortem: compare this run's counts with the last run's, and judge each accepted fix."""

import json
import os
import re
from datetime import date

VERDICTS = ("worked", "partly", "not", "too early")


def _value(run, path):
    """Return the number at a "check.key" path, or None if it is not there."""
    check, _, key = path.partition(".")
    counts = run.get(check) if isinstance(run, dict) else None
    value = counts.get(key) if isinstance(counts, dict) else None
    return value if isinstance(value, (int, float)) else None


def _delta(now, before, path):
    new, old = _value(now, path), _value(before, path)
    return None if new is None or old is None else new - old


def _judge(now, before, fix):
    def result(verdict, rate, n, reason):
        return {"id": fix["id"], "verdict": verdict, "rate": rate,
                "n": n, "reason": reason}

    if before is None:
        return result("too early", None, None, "There is no previous run.")
    n = _delta(now, before, fix["per"])
    num = _delta(now, before, fix["metric"])
    if n is None or num is None:
        return result("too early", None, n, "A count is missing from a run.")
    if n < 0 or num < 0:
        return result("too early", None, n, "A count went down.")
    if n < fix.get("min_n", 20) or n == 0:
        return result("too early", None, n, "The sample is too small.")

    rate = num / n
    baseline, target = fix["baseline"], fix["target"]
    sign = 1 if target >= baseline else -1
    gain = sign * (rate - baseline)
    want = abs(target - baseline)
    if gain >= want - 1e-9:
        return result("worked", rate, n, "The rate reached the target.")
    if gain >= 0.25 * want - 1e-9:
        return result("partly", rate, n, "The rate moved part of the way to the target.")
    return result("not", rate, n, "The rate did not move enough toward the target.")


def compare(now, before, fixes):
    return [_judge(now, before, fix) for fix in fixes]


def load_run(run_dir):
    try:
        names = os.listdir(run_dir)
    except OSError:
        return {}
    run = {}
    for name in sorted(names):
        stem, ext = os.path.splitext(name)
        if ext != ".json":
            continue
        try:
            with open(os.path.join(run_dir, name), encoding="utf-8") as handle:
                run[stem] = json.load(handle)
        except (OSError, ValueError):
            continue
    return run


def previous_run(out_root, today):
    try:
        names = os.listdir(out_root)
    except OSError:
        return None
    earlier = []
    for name in names:
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", name) or name >= str(today):
            continue
        try:
            date.fromisoformat(name)
        except ValueError:
            continue
        if os.path.isdir(os.path.join(out_root, name)):
            earlier.append(name)
    return os.path.join(out_root, max(earlier)) if earlier else None
