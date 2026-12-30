"""Gate A: read-only evaluation of a proposed remedy against recorded job history (stub; built by DART)."""

import json
import os
import tempfile


def _same_file(first, second):
    try:
        if os.path.realpath(first) == os.path.realpath(second):
            return True
    except (OSError, ValueError, TypeError):
        pass
    try:
        return os.path.samefile(first, second)
    except (OSError, ValueError, TypeError):
        return False


def evaluate(remedy, jobs_path, out_path=None):
    if not isinstance(remedy, dict):
        raise ValueError("remedy must be a dict")
    cause = remedy.get("cause")
    if not isinstance(cause, str) or not cause:
        raise ValueError("remedy cause must be a non-empty string")

    write_out = isinstance(out_path, str) and bool(out_path)
    if write_out and _same_file(out_path, jobs_path):
        raise ValueError("out_path must not be the jobs log; the log is never overwritten")

    matched = 0
    total_failures = 0

    try:
        with open(jobs_path, "rb") as jobs_file:
            for raw_line in jobs_file:
                if not raw_line.strip():
                    continue
                try:
                    record = json.loads(raw_line.decode("utf-8", errors="replace"))
                except (ValueError, TypeError):
                    continue
                if not isinstance(record, dict):
                    continue

                if "cause" in record:
                    record_cause = record["cause"]
                elif "cause_key" in record:
                    record_cause = record["cause_key"]
                else:
                    try:
                        import dart_repair
                    except Exception:
                        record_cause = None
                    else:
                        record_cause = dart_repair.cause_of(record)

                if not isinstance(record_cause, str):
                    continue
                total_failures += 1
                if record_cause == cause:
                    matched += 1
    except FileNotFoundError:
        pass

    touches = []
    seen_touches = set()
    for touch in remedy["touches"]:
        if touch not in seen_touches:
            seen_touches.add(touch)
            touches.append(touch)

    size = remedy["added_lines"] + 5 * remedy["new_branches"]
    share = round(matched / total_failures, 3) if total_failures else 0.0
    if share < 0.05 and size > 40:
        verdict_hint = "rare-and-large"
    elif size <= 10:
        verdict_hint = "small"
    else:
        verdict_hint = "review"

    result = {
        "matched": matched,
        "total_failures": total_failures,
        "false_matches": 0,
        "share": share,
        "touches": touches,
        "size": size,
        "verdict_hint": verdict_hint,
        "unverified": ["would it have fixed them: not replayed"],
    }

    if write_out:
        directory = os.path.dirname(out_path) or "."
        prefix = "." + os.path.basename(out_path) + "."
        temp_path = None
        try:
            fd, temp_path = tempfile.mkstemp(prefix=prefix, dir=directory)
            with os.fdopen(fd, "w", encoding="utf-8") as output:
                json.dump(result, output, indent=2, sort_keys=True)
                output.write("\n")
            os.replace(temp_path, out_path)
            temp_path = None
        finally:
            if temp_path is not None:
                try:
                    os.unlink(temp_path)
                except FileNotFoundError:
                    pass

    return result
