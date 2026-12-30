"""Post-mortem: how far each submission got (the funnel), by the state it ended in.

One submission is one row of jobs.jsonl. `stage(row)` puts it on the first matching line of the stage table
(design section 3); `funnel(rows)` counts a window's rows by stage and by result class. Every row lands on exactly
one stage, so the stage counts add up to the rows."""

import pm_labels

CLASSES = ("held", "committed", "failed", "not run", "blocked", "cancelled", "stopped", "refused", "crashed",
           "exhausted", "passed")
# the order the report shows them in: from "nothing happened" to "kept", then what the fields could not prove
STAGES = ("no_round", "no_engine_picked", "picked_no_answer", "answered_never_graded", "graded_never_passed",
          "passed_not_kept", "kept", "unknown")
KEPT = ("held", "committed")
ENDED_BEFORE_A_ROUND = ("not run", "cancelled", "crashed", "blocked", "refused", "stopped")


def result_class(result):
    """The first class the row's `result` starts with; `other` when it starts with none (or is not text)."""
    if isinstance(result, str):
        for name in CLASSES:
            if result.startswith(name):
                return name
    return "other"


def rounds_of(row):
    """The row's rounds when `rounds` is a list of objects (an empty list is one); None when it is anything else."""
    rounds = row.get("rounds") if isinstance(row, dict) else None
    if isinstance(rounds, list) and all(isinstance(r, dict) for r in rounds):
        return rounds
    return None


def stage(row):
    rounds = rounds_of(row)
    if rounds is None:
        return "unknown"
    cls = result_class(row.get("result"))
    facts = [pm_labels.facts(r) for r in rounds]
    passed = any(f["passed"] for f in facts)
    if cls in KEPT:
        return "kept" if passed else "unknown"
    if passed:
        return "passed_not_kept"
    if any(f["graded"] for f in facts):
        return "graded_never_passed"
    if any(f["answered"] for f in facts):
        return "answered_never_graded"
    if any(f["picked"] for f in facts):
        return "picked_no_answer"
    if rounds:
        return "no_engine_picked"
    if cls in ENDED_BEFORE_A_ROUND:
        return "no_round"
    return "unknown"


def funnel(rows):
    """rows: one window's (line number, row) pairs, as pm_window.split returns them.
    -> [{"stage", "rows", "by_class": {class: count}}], one per stage in STAGES order, zeros included."""
    counts = {name: {} for name in STAGES}
    for _line, row in rows:
        by_class = counts[stage(row)]
        cls = result_class(row.get("result") if isinstance(row, dict) else None)
        by_class[cls] = by_class.get(cls, 0) + 1
    return [{"stage": name, "rows": sum(counts[name].values()), "by_class": counts[name]} for name in STAGES]
