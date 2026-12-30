"""DART repair release: decide and record the release of parked items."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import re
import time

import dart_repair_state as S

_FIXES_RE = re.compile(r"^\s*Fixes:\s+([A-Za-z0-9_-]+)\s+g([0-9]+)\s*$")
_FMT = "%Y-%m-%d %H:%M:%S"
_DAY_S = 24 * 3600


def parse_fixes(brief_text):
    if not isinstance(brief_text, str):
        return (None, None)
    for line in brief_text.splitlines():
        m = _FIXES_RE.match(line)
        if m:
            return (m.group(1), int(m.group(2)))
    return (None, None)


def _has_event(record, event_id):
    for ev in record.get("history") or []:
        if isinstance(ev, dict) and ev.get("id") == event_id:
            return True
    return False


def _add_event(record, event_id, kind, at=None, **fields):
    if _has_event(record, event_id):
        return
    S.add_event(record, event_id, kind, at=at, **fields)


def _stamp(now):
    return time.strftime(_FMT, time.localtime(now))


def record_landing(root, row, generation, sha, job_id, at=None):
    if not os.path.exists(S.record_path(root, row)):
        return "no-record"
    result = []
    landed_at = at or time.strftime(_FMT)

    def change(record):
        cur = record.get("generation")
        ev_id = "landing-%s" % sha
        if isinstance(cur, int) and isinstance(generation, int) and cur > generation:
            _add_event(record, ev_id, "landing-stale", at=landed_at)
            result.append("stale-generation")
            return
        fix = record.get("fix")
        if isinstance(fix, dict) and fix.get("landed_sha") == sha:
            result.append("duplicate")
            return
        record["fix"] = {
            "landed_sha": sha,
            "landed_at": landed_at,
            "job_id": job_id,
        }
        _add_event(record, ev_id, "landing", at=landed_at)
        result.append("recorded")

    try:
        S.update(root, row, change)
    except S.RecordError:
        return "no-record"
    return result[0] if result else "no-record"


def _set_state(record, waiter, state):
    S.set_waiter(record, waiter.get("item"), state)
    waiter["state"] = state


def _age_s(waiter, now):
    since = waiter.get("since")
    try:
        return now - time.mktime(time.strptime(since, _FMT))
    except Exception:
        return None


def release_plan(record, now, is_ancestor, head=None, stale_s=1800, max_attempts=3):
    out = []
    fix = record.get("fix")
    if not isinstance(fix, dict) or not fix.get("landed_sha"):
        return out
    sha = fix["landed_sha"]
    at = _stamp(now)
    for waiter in list(record.get("waiters") or []):
        try:
            if not isinstance(waiter, dict):
                continue
            item = waiter.get("item")
            state = waiter.get("state")
            if state == "parked":
                if waiter.get("reason") == "base-lacks-fix":
                    age = _age_s(waiter, now)
                    if age is not None and age >= _DAY_S:
                        _set_state(record, waiter, "owner-action")
                        waiter["reason"] = "landed-fix-unusable"
                        continue
                    if head == waiter.get("head"):
                        continue
                if is_ancestor(sha) is not True:
                    if waiter.get("reason") != "base-lacks-fix":
                        waiter["reason"] = "base-lacks-fix"
                        waiter["since"] = at
                    waiter["head"] = head
                    _add_event(record, "hold-%s-%s" % (item, sha),
                               "base-lacks-fix", at=at)
                    continue
                action, attempt_id = S.next_attempt(record, item, now, stale_s, max_attempts)
                if action == "issue":
                    _set_state(record, waiter, "released")
                    _add_event(record, attempt_id, "release", at=at)
                    out.append((item, attempt_id))
            elif state == "released":
                action, attempt_id = S.next_attempt(record, item, now, stale_s, max_attempts)
                if action == "issue":
                    _add_event(record, attempt_id, "release", at=at)
                    out.append((item, attempt_id))
        except Exception:
            continue
    return out


def _find_attempt(record, attempt_id):
    attempts = record.get("attempts")
    if isinstance(attempts, dict):
        a = attempts.get(attempt_id)
        return a if isinstance(a, dict) else None
    for a in attempts or []:
        if isinstance(a, dict) and (a.get("id") == attempt_id or a.get("attempt_id") == attempt_id):
            return a
    return None


def attempt_admitted(record, attempt_id):
    a = _find_attempt(record, attempt_id)
    return bool(a) and a.get("state") == "issued"


def mark_started(root, row, attempt_id, now):
    if not os.path.exists(S.record_path(root, row)):
        return False
    result = []

    def change(record):
        if not attempt_admitted(record, attempt_id):
            result.append(False)
            return
        S.touch_attempt(record, attempt_id, "started", now)
        result.append(True)

    try:
        S.update(root, row, change)
    except S.RecordError:
        return False
    return bool(result and result[0])


def mark_ended(root, row, attempt_id, item, now, committed):
    if not os.path.exists(S.record_path(root, row)):
        return False
    result = []

    def change(record):
        found = _find_attempt(record, attempt_id) is not None
        if found:
            S.touch_attempt(record, attempt_id, "ended", now)
        if committed is True:
            for waiter in reversed(record.get("waiters") or []):
                if (isinstance(waiter, dict) and waiter.get("item") == item
                        and waiter.get("state") != "done"):
                    _set_state(record, waiter, "done")
                    break
        result.append(found)

    try:
        S.update(root, row, change)
    except S.RecordError:
        return False
    return bool(result and result[0])


def reconcile(root, row, now, is_ancestor, head=None):
    if not os.path.exists(S.record_path(root, row)):
        return []
    result = []

    def change(record):
        result.extend(release_plan(record, now, is_ancestor, head=head))

    try:
        S.update(root, row, change)
    except S.RecordError:
        return []
    return list(result)
