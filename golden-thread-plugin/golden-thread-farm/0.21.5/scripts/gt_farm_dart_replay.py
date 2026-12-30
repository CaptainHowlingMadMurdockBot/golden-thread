"""Replay recorded jobs through the pure selection function."""

import json
import os

from gt_farm_dart_select import select


def _short_reason(exc):
    """Return a short one-line reason for an exception."""
    text = str(exc).replace("\n", " ").strip()
    return text if text else exc.__class__.__name__


def replay(jobs_dir, types, component_map):
    """Replay every job file in jobs_dir and summarize selection results."""
    rows = []
    counts = {"jobs": 0, "clean": 0, "stopped": 0, "unreadable": 0}
    type_totals = {}
    unplaced = {}

    error = ""
    try:
        names = sorted(
            name for name in os.listdir(jobs_dir)
            if name.endswith(".json")
        )
    except OSError as exc:
        error = _short_reason(exc)
        names = []

    for name in names:
        path = os.path.join(jobs_dir, name)
        counts["jobs"] += 1
        reason = None
        job = None
        try:
            with open(path, "r", encoding="utf-8") as handle:
                job = json.load(handle)
        except (OSError, ValueError) as exc:
            reason = _short_reason(exc)
        else:
            if not isinstance(job, dict):
                reason = "job is not an object"
            elif not isinstance(job.get("edit"), list) or not all(
                isinstance(p, str) for p in job["edit"]
            ):
                reason = "edit is not a list of strings"

        if reason is not None:
            counts["unreadable"] += 1
            rows.append({
                "file": name,
                "name": name,
                "types": [],
                "stop": ["unreadable: " + reason],
            })
            continue

        result = select(
            types, component_map, [{"path": p} for p in job["edit"]], {}
        )
        stop = result["stop"]
        if stop:
            counts["stopped"] += 1
        else:
            counts["clean"] += 1
        for type_name in result["types"]:
            type_totals[type_name] = type_totals.get(type_name, 0) + 1
        for reason_text in stop:
            if reason_text.startswith("unplaced: "):
                unplaced_path = reason_text[len("unplaced: "):]
                unplaced[unplaced_path] = unplaced.get(unplaced_path, 0) + 1
        rows.append({
            "file": name,
            "name": job.get("name", name),
            "types": result["types"],
            "stop": stop,
        })

    return {
        "rows": rows,
        "counts": counts,
        "types": type_totals,
        "unplaced": unplaced,
        "error": error,
    }
