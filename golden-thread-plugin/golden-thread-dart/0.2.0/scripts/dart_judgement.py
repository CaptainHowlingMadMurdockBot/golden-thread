"""Judgement table reader: decides when a failed build needs a human-grade look."""

import json
import os
import re
import tempfile
import time


SIGNALS = ("remedy-recurs", "unknown-cause", "item-cause-churn", "tests-brief-disagree")
_INT = re.compile(r"[+-]?[0-9]+")
_NOW = re.compile(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}")


def _parse_row(line):
    if line.endswith("\r"):
        line = line[:-1]
    parts = line.split("\t")
    if len(parts) != 4:
        return None
    signal, status, seen, hits = parts
    if status not in ("active", "dropped"):
        return None
    if not _INT.fullmatch(seen) or not _INT.fullmatch(hits):
        return None
    return {
        "signal": signal,
        "status": status,
        "seen": int(seen),
        "hits": int(hits),
    }


def load_table(path):
    try:
        if not isinstance(path, str):
            return []
        with open(path, "rb") as handle:
            text = handle.read().decode("utf-8")
        rows = []
        for line in text.split("\n")[1:]:
            row = _parse_row(line)
            if row is not None:
                rows.append(row)
        return rows
    except Exception:
        return []


def needs_human_look(record, table):
    try:
        if not isinstance(record, dict):
            return {"needs": False, "reasons": []}

        if not table:
            active = set(SIGNALS)
        else:
            active = {
                row.get("signal")
                for row in table
                if isinstance(row, dict) and row.get("status") == "active"
            }

        recent = record.get("recent_causes")
        if not isinstance(recent, list):
            recent = []
        sequence = list(recent) + [record.get("cause")]
        churn = (
            len(sequence) >= 3
            and all(sequence[index] != sequence[index + 1]
                    for index in range(len(sequence) - 1))
        )
        fired = {
            "remedy-recurs": record.get("remedy_applied") is True,
            "unknown-cause": record.get("row_status") is None,
            "item-cause-churn": churn,
            "tests-brief-disagree": record.get("tests_brief_disagree") is True,
        }
        reasons = [
            signal for signal in SIGNALS
            if fired[signal] and signal in active
        ]
        return {"needs": bool(reasons), "reasons": reasons}
    except Exception:
        return {"needs": False, "reasons": []}


def _stamp(now):
    if isinstance(now, str) and _NOW.fullmatch(now):
        return now
    return time.strftime("%Y-%m-%d %H:%M")


def _append(path, text):
    fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        size = os.fstat(fd).st_size
        data = text.encode("utf-8")
        if size and os.pread(fd, 1, size - 1) != b"\n":
            data = b"\n" + data
        written = os.write(fd, data)
        if written != len(data):
            raise OSError("short write")
    finally:
        os.close(fd)


def record_outcome(ledger_path, job, reasons, decided, right, now=None):
    try:
        if not isinstance(ledger_path, str) or not ledger_path:
            return False
        if not isinstance(reasons, list):
            return False
        if not all(isinstance(reason, str) for reason in reasons):
            return False
        if not isinstance(job, str) or not isinstance(decided, str):
            return False
        if right is not True and right is not False and right is not None:
            return False

        entry = {
            "time": _stamp(now),
            "job": job,
            "why": reasons,
            "decided": decided,
            "right": right,
        }
        _append(ledger_path, json.dumps(entry) + "\n")
        return True
    except Exception:
        return False


def _read_ledger(ledger_path):
    seen = {}
    hits = {}
    drops = set()
    try:
        with open(ledger_path, "rb") as handle:
            raw = handle.read()
    except FileNotFoundError:
        return seen, hits, drops

    for line in raw.split(b"\n"):
        try:
            entry = json.loads(line.decode("utf-8"))
        except Exception:
            continue
        if not isinstance(entry, dict):
            continue

        if (
            entry.get("change") == "drop"
            and isinstance(entry.get("signal"), str)
            and isinstance(entry.get("evidence"), str)
        ):
            drops.add((entry["signal"], entry["evidence"]))

        why = entry.get("why")
        if not isinstance(why, list):
            continue

        names = {name for name in why if isinstance(name, str)}
        for name in names:
            seen[name] = seen.get(name, 0) + 1
            if entry.get("right") is True:
                hits[name] = hits.get(name, 0) + 1

    return seen, hits, drops


def prune(table_path, ledger_path, min_seen=5, now=None):
    temporary = None
    try:
        if (
            not isinstance(table_path, str)
            or not isinstance(ledger_path, str)
            or not table_path
            or not ledger_path
        ):
            return []

        if (
            isinstance(min_seen, bool)
            or not isinstance(min_seen, int)
            or min_seen < 1
        ):
            min_seen = 1

        with open(table_path, "rb") as handle:
            text = handle.read().decode("utf-8")

        seen, hits, existing_drops = _read_ledger(ledger_path)
        lines = text.split("\n")
        dropped = set()

        for index in range(1, len(lines)):
            row = _parse_row(lines[index])
            if row is None or row["status"] != "active":
                continue

            signal = row["signal"]
            signal_seen = seen.get(signal, 0)
            signal_hits = hits.get(signal, 0)
            status = "active"
            if signal_seen >= min_seen and signal_hits == 0:
                status = "dropped"
                dropped.add((signal, signal_seen))

            suffix = "\r" if lines[index].endswith("\r") else ""
            lines[index] = "\t".join((
                signal,
                status,
                str(signal_seen),
                str(signal_hits),
            )) + suffix

        new_text = "\n".join(lines)
        folder = os.path.dirname(os.path.abspath(table_path))
        fd, temporary = tempfile.mkstemp(
            dir=folder,
            prefix=".dart_judgement.",
        )
        try:
            os.fchmod(fd, 0o600)
            data = new_text.encode("utf-8")
            written = os.write(fd, data)
            if written != len(data):
                raise OSError("short write")
        finally:
            os.close(fd)

        stamp = _stamp(now)
        for signal, signal_seen in sorted(dropped):
            evidence = "seen=%d hits=0" % signal_seen
            if (signal, evidence) in existing_drops:
                continue
            entry = {
                "time": stamp,
                "change": "drop",
                "signal": signal,
                "evidence": evidence,
            }
            _append(ledger_path, json.dumps(entry) + "\n")
            existing_drops.add((signal, evidence))

        os.replace(temporary, table_path)
        temporary = None
        return sorted({signal for signal, _ in dropped})
    except Exception:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except Exception:
                pass
        return []
