"""DART fixer scope and park decisions (design-fixer-v2.md, sections 3 and 4).

Pure decision functions plus the parking write. Reads no log, queues nothing,
sends no notice, runs no build.
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import re
import time

import dart_repair_state as S

FLOW_STAGES = ("preflight", "tests", "grader", "land", "review")
MAX_PARKED_PER_CAUSE = 5
MAX_PARKED_OVERALL = 10
OWNER_ACTION_AFTER_S = 86400

_SUFFIX_RE = re.compile(r"-(?:r|a|retry)\d+$")
_WS_RE = re.compile(r"\s+")
_DIGITS_RE = re.compile(r"\d{4,}")
_TIME_FMT = "%Y-%m-%d %H:%M:%S"


def stable_item(item_id):
    if not isinstance(item_id, str):
        return ""
    return _SUFFIX_RE.sub("", item_id, count=1)


def _norm_text(value):
    if not isinstance(value, str):
        return ""
    text = _WS_RE.sub(" ", value.strip().lower())
    return _DIGITS_RE.sub("N", text)


def normalize(failure):
    if not isinstance(failure, dict):
        return ("", "")
    return (_norm_text(failure.get("signature")), _norm_text(failure.get("stage")))


def classify(failure, seen, stage_named=None, override=None):
    try:
        if override in ("system", "item"):
            return override
        if not isinstance(failure, dict):
            return "unknown"
        sig, stage = normalize(failure)
        if not sig:
            return "unknown"
        mine = stable_item(failure.get("item"))
        if isinstance(seen, list):
            for other in seen:
                if not isinstance(other, dict):
                    continue
                osig, ostage = normalize(other)
                if osig == sig and ostage == stage and stable_item(other.get("item")) != mine:
                    return "system"
        if isinstance(stage_named, str) and _norm_text(stage_named) in FLOW_STAGES:
            return "system"
        return "item"
    except Exception:
        return "item"


def treat_as_system(scope):
    return scope in ("system", "unknown")


def suppresses(scope, remedy_auto):
    return bool(treat_as_system(scope) and remedy_auto in ("rerun", "brief-note"))


def _waiter_list(record):
    waiters = record.get("waiters") if isinstance(record, dict) else None
    if isinstance(waiters, dict):
        out = []
        for key, val in waiters.items():
            if isinstance(val, dict):
                out.append(val if "item" in val else dict(val, item=key))
        return out
    if isinstance(waiters, list):
        return [w for w in waiters if isinstance(w, dict)]
    return []


def _find_waiter(record, item):
    """The waiter for item, preferring one that is not done."""
    waiters = record.get("waiters") if isinstance(record, dict) else None
    if isinstance(waiters, dict):
        val = waiters.get(item)
        return val if isinstance(val, dict) else None
    found = None
    for w in waiters if isinstance(waiters, list) else []:
        if isinstance(w, dict) and w.get("item") == item:
            if w.get("state") != "done":
                return w
            found = w
    return found


def _now_text():
    return time.strftime(_TIME_FMT)


def _ensure(record, item, state, since, reason):
    """Make sure the live (non-done) waiter for item has the wanted state."""
    waiter = _find_waiter(record, item)
    if waiter is None:
        return None
    if waiter.get("state") != state:
        try:
            S.set_waiter(record, item, state)
        except Exception:
            pass
        waiter = _find_waiter(record, item)
        if waiter is not None and waiter.get("state") != state:
            waiter["state"] = state
    if waiter is not None and waiter.get("state") == state:
        pass
    return waiter


def park(root, row, item, scope, now_str=None, all_parked=None):
    if not treat_as_system(scope):
        return ("not-system", "")
    result = []

    def change(record):
        del result[:]
        parked = sum(1 for w in _waiter_list(record) if w.get("state") == "parked")
        existing = _find_waiter(record, item)
        if existing is not None and existing.get("state") != "done":
            result.append(("already", ""))
            return
        over_all = isinstance(all_parked, int) and not isinstance(all_parked, bool) \
            and all_parked >= MAX_PARKED_OVERALL
        capped = parked >= MAX_PARKED_PER_CAUSE or over_all
        if capped:
            code, outcome, reason, state = "cap-reached", "owner-action", "cap-reached", "owner-action"
        else:
            code, outcome, reason, state = "row", "parked", row, "parked"
        since = now_str if isinstance(now_str, str) else _now_text()
        added = S.add_waiter(record, item, reason, at=now_str)
        if not added:
            # The state layer kept the old (done) waiter: revive it.
            waiter = _find_waiter(record, item)
            if waiter is not None:
                waiter["state"] = "parked"
                waiter["since"] = since
                waiter["reason"] = reason
        if capped:
            S.set_waiter(record, item, "owner-action")
        waiter = _ensure(record, item, state, since, reason)
        if waiter is not None:
            waiter["code"] = code
        record["scope"] = scope
        S.add_event(record, "park-%s" % item, "park", at=now_str)
        result.append((outcome, reason))

    try:
        S.update(root, row, change)
    except S.RecordError as exc:
        if "lock busy" in str(exc):
            raise
        return ("not-system", "")
    return result[-1] if result else ("not-system", "")


def _parse_since(value):
    try:
        return time.mktime(time.strptime(value, _TIME_FMT))
    except Exception:
        return None


def expired(record, now, after_s=OWNER_ACTION_AFTER_S):
    try:
        if not isinstance(record, dict) or record.get("fix") is not None:
            return []
        out = []
        for w in _waiter_list(record):
            if w.get("state") != "parked":
                continue
            ts = _parse_since(w.get("since"))
            if ts is None:
                continue
            if now - ts >= after_s:
                out.append(w.get("item"))
        return out
    except Exception:
        return []


def expire(root, row, now, after_s=OWNER_ACTION_AFTER_S):
    moved = []

    def change(record):
        del moved[:]
        try:
            at = time.strftime(_TIME_FMT, time.localtime(now))
        except Exception:
            at = None
        for item in expired(record, now, after_s):
            S.set_waiter(record, item, "owner-action")
            S.add_event(record, "expire-%s" % item, "expire", at=at)
            moved.append(item)

    try:
        S.update(root, row, change)
    except S.RecordError as exc:
        if "lock busy" in str(exc):
            raise
        return []
    return list(moved)
