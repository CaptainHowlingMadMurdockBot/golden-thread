"""DART event logging and health summaries."""

import json
import os
import re
import time


EVENTS = (
    "received", "routed", "no_route", "sent", "returned", "refused",
    "held", "graded_pass", "graded_fail", "error",
)
REASONS = (
    "ok", "gate", "level", "never_send", "bugcheck", "context",
    "no_engine", "unreachable", "timeout", "bad_reply", "tests_failed",
    "other",
)


def _clean(value):
    return re.sub(r"[^A-Za-z0-9._-]", "-", value)[:80]


def record(path, event, job, engine="", reason="ok", now=None):
    """Append one event, returning whether it was written successfully."""
    if event not in EVENTS:
        raise ValueError("unknown event: %s" % event)
    if reason not in REASONS:
        reason = "other"
    entry = {
        "t": time.time() if now is None else now,
        "event": event,
        "job": _clean(job) or "unknown",
        "engine": _clean(engine),
        "reason": reason,
    }
    try:
        parent = os.path.dirname(os.path.abspath(path))
        os.makedirs(parent, mode=0o700, exist_ok=True)
        with open(path, "a", encoding="utf-8", newline="\n") as stream:
            os.chmod(path, 0o600)
            stream.write(json.dumps(entry, separators=(",", ":")) + "\n")
        return True
    except OSError:
        return False


def read(path, since=0):
    """Read valid events at or after the given timestamp."""
    events = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as stream:
            for line in stream:
                try:
                    entry = json.loads(line)
                except (ValueError, TypeError):
                    continue
                if not isinstance(entry, dict):
                    continue
                event = entry.get("event")
                timestamp = entry.get("t")
                if (not isinstance(event, str) or event not in EVENTS
                        or isinstance(timestamp, bool)
                        or not isinstance(timestamp, (int, float))
                        or not isinstance(entry.get("job"), str)):
                    continue
                if timestamp >= since:
                    events.append(entry)
    except OSError:
        return []
    return events


def health(events, now, stuck_after=1800):
    """Summarize event counts, outcomes, and outstanding jobs."""
    summary = {
        "state": "idle",
        "sent": 0,
        "returned": 0,
        "refused": 0,
        "errors": 0,
        "no_route": 0,
        "stuck": [],
        "by_reason": {},
        "by_engine": {},
        "last_t": None,
    }
    last_by_job = {}
    returns = []
    error_count = 0

    for entry in events:
        event = entry["event"]
        job = entry["job"]
        timestamp = entry["t"]
        last_by_job[job] = entry
        if summary["last_t"] is None or timestamp > summary["last_t"]:
            summary["last_t"] = timestamp

        if event in ("sent", "returned", "refused", "no_route"):
            summary[event] += 1
        if event in ("error", "graded_fail"):
            summary["errors"] += 1
        if event == "error":
            error_count += 1

        reason = entry.get("reason", "ok")
        if reason != "ok":
            reasons = summary["by_reason"]
            reasons[reason] = reasons.get(reason, 0) + 1

        engine = entry.get("engine", "")
        if engine:
            engines = summary["by_engine"]
            counts = engines.setdefault(engine, {"sent": 0, "ok": 0, "fail": 0})
            if event == "sent":
                counts["sent"] += 1
            elif event in ("error", "graded_fail"):
                counts["fail"] += 1

        if event == "returned":
            returns.append([job, engine, True])
        elif event == "graded_fail":
            for outcome in returns:
                if outcome[0] == job:
                    outcome[2] = False

    for _, engine, good in returns:
        if engine and good:
            summary["by_engine"][engine]["ok"] += 1

    summary["stuck"] = sorted(
        job for job, entry in last_by_job.items()
        if entry["event"] == "sent" and now - entry["t"] > stuck_after
    )
    if last_by_job:
        if summary["stuck"] or any(
            entry["event"] == "no_route" for entry in last_by_job.values()
        ):
            summary["state"] = "red"
        elif (summary["errors"] > 0
              and summary["errors"] >= 0.5 * max(1, summary["returned"] + error_count)):
            summary["state"] = "amber"
        else:
            summary["state"] = "green"
    return summary
