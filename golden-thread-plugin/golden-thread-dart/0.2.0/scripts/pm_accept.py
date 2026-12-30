"""Post-mortem: number the suggestions, and turn the accepted ones into tasks and tracked fixes."""

import json
import os


def _read_json(path, default=None):
    """Return the JSON content of path, or default when the file does not exist."""
    if not os.path.exists(path):
        return default
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def _write_json(path, data):
    """Write data as JSON to path, creating the parent directory when needed."""
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)


def _load_run(run_dir):
    """Return {check: counts} for a run directory."""
    try:
        import pm_compare
    except Exception:
        pm_compare = None
    loader = getattr(pm_compare, "load_run", None)
    if loader is not None:
        return loader(run_dir)
    data = {}
    for name in sorted(os.listdir(run_dir)):
        if not name.endswith(".json"):
            continue
        with open(os.path.join(run_dir, name), "r", encoding="utf-8") as handle:
            data[name[:-5]] = json.load(handle)
    return data


def _count(run_data, path):
    """Return the count stored at a "check.key" path, or None when it is missing."""
    if not isinstance(run_data, dict) or not isinstance(path, str) or "." not in path:
        return None
    check, key = path.split(".", 1)
    counts = run_data.get(check)
    if not isinstance(counts, dict):
        return None
    value = counts.get(key)
    if value is None:
        return None
    return value


def _baseline(out_root, day, measure, out):
    """Return the measured baseline, or None (with a message) when it cannot be computed."""
    metric_path = measure.get("metric")
    per_path = measure.get("per")
    try:
        run_data = _load_run(os.path.join(out_root, day))
    except Exception as exc:
        out("missing count: cannot read run data (%s)" % exc)
        return None
    metric_count = _count(run_data, metric_path)
    if metric_count is None:
        out("missing count for %s" % metric_path)
        return None
    per_count = _count(run_data, per_path)
    if per_count is None:
        out("missing count for %s" % per_path)
        return None
    if per_count == 0:
        out("per count is zero (0) for %s" % per_path)
        return None
    return metric_count / per_count


def save(run_dir, kept):
    """Number the kept suggestions (S1, S2, ...) and store them in run_dir/suggestions.json."""
    numbered = []
    for index, suggestion in enumerate(kept, 1):
        item = dict(suggestion)
        item["id"] = "S%d" % index
        numbered.append(item)
    os.makedirs(run_dir, exist_ok=True)
    _write_json(os.path.join(run_dir, "suggestions.json"), numbered)
    return numbered


def accept(out_root, day, ids, add_task, measure=None, out=print):
    """Accept the given suggestion ids of a day, creating tasks and tracked fixes."""
    suggestions_path = os.path.join(out_root, day, "suggestions.json")
    if not os.path.exists(suggestions_path):
        out("missing suggestions file: %s" % suggestions_path)
        return 2

    suggestions = _read_json(suggestions_path, [])
    by_id = {}
    for suggestion in suggestions:
        if isinstance(suggestion, dict) and "id" in suggestion:
            by_id[suggestion["id"]] = suggestion

    for suggestion_id in ids:
        if suggestion_id not in by_id:
            out("missing id: %s" % suggestion_id)
            return 2

    if measure is not None and len(ids) != 1:
        out("measure requires exactly one id (got %d)" % len(ids))
        return 2

    accepted_path = os.path.join(out_root, "accepted.json")
    accepted = _read_json(accepted_path, [])
    if not isinstance(accepted, list):
        accepted = []

    for suggestion_id in ids:
        if any(
            isinstance(entry, dict) and entry.get("day") == day and entry.get("id") == suggestion_id
            for entry in accepted
        ):
            out("already accepted: %s %s" % (day, suggestion_id))
            continue

        suggestion = by_id[suggestion_id]
        kind = suggestion.get("kind", "")
        expect = suggestion.get("expect", "")
        text = "post-mortem %s %s: %s: %s" % (
            day,
            suggestion_id,
            kind,
            suggestion.get("suggestion", ""),
        )
        if expect:
            text += " Expect: %s" % expect

        baseline = None
        if measure is not None:
            baseline = _baseline(out_root, day, measure, out)
            if baseline is None:
                return 2

        result = add_task(text)
        if result != 0:
            out("add_task failed for %s" % suggestion_id)
            return 1

        accepted.append({"day": day, "id": suggestion_id})
        _write_json(accepted_path, accepted)

        if measure is not None:
            fix = {
                "id": "%s/%s" % (day, suggestion_id),
                "metric": measure.get("metric"),
                "per": measure.get("per"),
                "baseline": baseline,
                "target": measure.get("target"),
                "date": day,
            }
            if "min_n" in measure:
                fix["min_n"] = measure["min_n"]
            fixes_path = os.path.join(out_root, "fixes.json")
            fixes = _read_json(fixes_path, [])
            if not isinstance(fixes, list):
                fixes = []
            fixes.append(fix)
            _write_json(fixes_path, fixes)

    return 0
