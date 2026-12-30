"""DART repair: regression and rollover decision (design-fixer-v2.md, section 8).

Decides whether a later failure with the same cause is a stale base or a
regression, and performs the locked record write through dart_repair_state.
Reads no log, runs no git, starts no job, reads no clock, sends no notice.
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dart_repair_state as S

_OPEN_STATES = ("parked", "released", "owner-action")


def regression_kind(record, base_has_fix):
    try:
        if not isinstance(record, dict) or record.get("fix") is None:
            return "none"
        if base_has_fix is not True:
            return "stale-base"
        return "regression"
    except Exception:
        return "none"


def _history(record):
    h = record.get("history") if isinstance(record, dict) else None
    return [e for e in h if isinstance(e, dict)] if isinstance(h, list) else []


def _waiters(record):
    w = record.get("waiters") if isinstance(record, dict) else None
    return [e for e in w if isinstance(e, dict)] if isinstance(w, list) else []


def episodes(record):
    try:
        return sum(1 for e in _history(record) if e.get("kind") == "regression")
    except Exception:
        return 0


def _has_open(record, item):
    for w in _waiters(record):
        if w.get("item") == item and w.get("state") in _OPEN_STATES:
            return True
    return False


def handle_failure(root, row, job_id, item, base_has_fix, now_str=None):
    if not os.path.exists(S.record_path(root, row)):
        return "no-record"
    result = {"v": "none"}
    event_id = "regression-%s" % job_id

    def change(record):
        kind = regression_kind(record, base_has_fix)
        if kind == "none":
            result["v"] = "none"
            return None
        if kind == "stale-base":
            if not S.add_event(record, "stale-%s" % job_id, "stale-base", at=now_str):
                result["v"] = "duplicate"
                return None
            S.add_waiter(record, item, "base-lacks-fix", at=now_str)
            result["v"] = "parked-stale-base"
            return None
        # regression
        if any(e.get("id") == event_id for e in _history(record)):
            result["v"] = "duplicate"
            return None
        second = episodes(record) >= 1
        if not S.add_event(record, event_id, "regression", at=now_str, item=item):
            result["v"] = "duplicate"
            return None
        if second:
            if not _has_open(record, item):
                S.add_waiter(record, item, "regression", at=now_str)
            names = []
            for w in _waiters(record):
                if w.get("state") in ("parked", "released"):
                    n = w.get("item")
                    if n not in names:
                        names.append(n)
            for n in names:
                S.set_waiter(record, n, "owner-action")
            result["v"] = "owner-action"
            return None
        S.rollover(record)
        if not _has_open(record, item):
            S.add_waiter(record, item, "regression", at=now_str)
        result["v"] = "rolled-over"
        return None

    try:
        S.update(root, row, change)
    except S.RecordError as e:
        if "lock busy" in str(e):
            raise
        return "no-record"
    return result["v"]


def legacy_rows(rows):
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        c = dict(r)
        if c.get("status") == "resolved":
            c["status"] = "legacy-resolved"
        out.append(c)
    return out


def late_result(record, job_generation):
    if isinstance(job_generation, bool) or not isinstance(job_generation, int):
        return False
    gen = record.get("generation") if isinstance(record, dict) else None
    if isinstance(gen, bool) or not isinstance(gen, int):
        return False
    return job_generation < gen
