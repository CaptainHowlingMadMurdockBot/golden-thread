"""Decide the next self-repair action for a failed DART build item."""

import os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import argparse
import json
import re


_ROW_KEYS = (
    "id", "cause", "signature", "remedy", "status", "commit",
    "first_seen", "last_seen", "approval",
)
_STATUS_RANK = {
    "automatic": 0,
    "candidate": 1,
    "needs-remedy": 2,
    "manual": 3,
    "blocked": 4,
    "rejected": 5,
    "resolved": 6,
}


def row_status(text):
    """Return the normalized first word of a registry status."""
    if not isinstance(text, str):
        return ""
    words = text.split()
    return words[0].lower() if words else ""


def read_rows(path):
    """Read registry rows without interpreting their free-text fields."""
    if not isinstance(path, str):
        return []
    try:
        with open(path, "rb") as stream:
            text = stream.read().decode("utf-8", errors="replace")
    except (OSError, ValueError):
        return []
    rows = []
    for line in text.split("\n")[1:]:
        if not line.strip():
            continue
        columns = line.split("\t")
        if len(columns) < 8:
            continue
        rows.append({
            key: columns[index] if index < len(columns) else ""
            for index, key in enumerate(_ROW_KEYS)
        })
    return rows


def read_findings(path):
    """Distinguish an unavailable optimizer snapshot from an empty one."""
    if not isinstance(path, str):
        return None
    try:
        with open(path, "rb") as stream:
            snapshot = json.load(stream)
    except (OSError, ValueError, UnicodeError):
        return None
    if not isinstance(snapshot, dict):
        return None
    findings = snapshot.get("findings")
    if not isinstance(findings, list):
        return None
    return [entry for entry in findings if isinstance(entry, dict)]


def _result(action, why, row=None, remedy=None, regression=False,
            need_optimizer=False, finding=None):
    return {
        "action": action,
        "why": why,
        "row": row,
        "remedy": remedy,
        "regression": regression,
        "need_optimizer": need_optimizer,
        "finding": finding,
    }


def _text(row, key):
    value = row.get(key)
    return value if isinstance(value, str) else ""


def _top_finding(findings):
    best = None
    best_rounds = None
    if isinstance(findings, list):
        for entry in findings:
            if not isinstance(entry, dict):
                continue
            rounds = entry.get("rounds")
            if not isinstance(rounds, int) or isinstance(rounds, bool):
                continue
            if best_rounds is None or rounds > best_rounds:
                best = entry
                best_rounds = rounds
    if best is not None:
        identifier = best.get("id")
        if isinstance(identifier, str) and identifier:
            return identifier
    return None


def decide(cause, level, rows, findings=None, tries=0, open_fixes=()):
    """Choose one next action without mutating inputs or running a remedy."""
    try:
        return _decide(cause, level, rows, findings, tries, open_fixes)
    except Exception:
        return _result("stop", "internal error")


def _decide(cause, level, rows, findings, tries, open_fixes):
    if not isinstance(cause, str) or not cause:
        return _result("stop", "no cause")
    if (not isinstance(level, int) or isinstance(level, bool)
            or level not in (0, 1, 2)):
        return _result("stop", "bad level")
    if (not isinstance(tries, int) or isinstance(tries, bool)
            or tries < 0):
        return _result("stop", "bad tries")

    candidates = [
        entry for entry in (rows if isinstance(rows, list) else [])
        if isinstance(entry, dict) and _text(entry, "cause") == cause
    ]
    chosen = min(
        candidates,
        key=lambda entry: _STATUS_RANK.get(
            row_status(_text(entry, "status")), 7
        ),
        default=None,
    )
    row_id = _text(chosen, "id") if chosen is not None else None
    status = row_status(_text(chosen, "status")) if chosen is not None else ""

    if status == "automatic":
        try:
            from dart_remedy import parse_remedy
        except ImportError:
            parsed = None
        else:
            parsed = parse_remedy(_text(chosen, "remedy"))
        approved = re.fullmatch(
            r"owner:[0-9]{4}-[0-9]{2}-[0-9]{2}",
            _text(chosen, "approval"),
        )
        if parsed is not None and approved is not None:
            kind, arg = parsed
            if tries >= 3:
                return _result("stop", "remedy attempts spent", row=row_id)
            return _result(
                "retry", "apply the registered remedy", row=row_id,
                remedy={"kind": kind, "arg": arg},
            )

    # Only consume the iterable in branches that actually need it.
    def fix_queued():
        try:
            iterator = iter(open_fixes)
        except TypeError:
            return False
        return any(
            isinstance(identifier, str) and identifier == row_id
            for identifier in iterator
        )

    if status == "resolved":
        if fix_queued():
            return _result(
                "stop", "fix already queued", row=row_id, regression=True
            )
        return _result(
            "build-fix", "regression: a resolved cause came back",
            row=row_id, regression=True,
        )
    if level == 0:
        return _result("retry", "first failure", row=row_id)
    if findings is None:
        return _result(
            "stop", "run the optimizer first",
            row=row_id, need_optimizer=True,
        )

    finding = _top_finding(findings)
    if chosen is None:
        return _result(
            "stop", "unknown cause: add a registry row", finding=finding
        )
    if status in ("blocked", "rejected"):
        return _result(
            "stop", "remedy blocked or rejected", row=row_id, finding=finding
        )
    if status in ("candidate", "needs-remedy", "manual", "automatic"):
        if fix_queued():
            return _result(
                "stop", "fix already queued", row=row_id, finding=finding
            )
        why = (
            "automatic row has no runnable remedy"
            if status == "automatic"
            else "build the remedy as its own item"
        )
        return _result("build-fix", why, row=row_id, finding=finding)
    return _result("stop", "unknown status", row=row_id, finding=finding)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registry", required=True)
    parser.add_argument("--cause", required=True)
    parser.add_argument("--level", required=True, type=int)
    parser.add_argument("--findings")
    parser.add_argument("--tries", type=int, default=0)
    parser.add_argument("--open-fix", action="append", default=[])
    args = parser.parse_args(argv)
    result = decide(
        cause=args.cause,
        level=args.level,
        rows=read_rows(args.registry),
        findings=(
            read_findings(args.findings)
            if args.findings is not None else None
        ),
        tries=args.tries,
        open_fixes=args.open_fix,
    )
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
