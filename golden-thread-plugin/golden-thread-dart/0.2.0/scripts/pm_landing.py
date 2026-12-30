"""pm_landing: did held or committed DART jobs reach the branch?

Read-only post-mortem helper.  For every distinct job that was held or
committed the module reports whether the job's tree contains a commit that
mentions the job on the branch.

Nothing is written and no repository is modified: only ``run.json`` files are
read and ``git log`` is asked for the branch history.
"""

import json
import os
import subprocess
from typing import Any, Dict, List, Optional, Set, Tuple, Union

__all__ = ["landing", "line"]

MARKER_PREFIX = "DART-Job: "
GIT_TIMEOUT = 60
COUNTER_KEYS = ("landed", "not_landed", "tree_gone", "no_record")

RowType = Union[Dict[str, Any], Tuple[int, Dict[str, Any]]]


def _row_payload(row: Any) -> Optional[Dict[str, Any]]:
    """Return the dict carried by a row, or None when the row is malformed.

    Rows are either plain dicts or ``(line_number, dict)`` pairs.
    """
    try:
        if isinstance(row, dict):
            return row
        if isinstance(row, (tuple, list)) and len(row) == 2:
            payload = row[1]
            if isinstance(payload, dict):
                return payload
    except Exception:
        return None
    return None


def _is_plain_folder_name(job_id: Any) -> bool:
    """True when the job id can be used as a plain folder name."""
    if not isinstance(job_id, str) or not job_id:
        return False
    if job_id in (".", ".."):
        return False
    if "/" in job_id or os.sep in job_id:
        return False
    return True


def _read_tree_value(job_dir: str) -> Optional[str]:
    """Return the ``tree`` string of ``<job_dir>/run.json`` or None.

    None means "no usable run record": the file is missing, unreadable, not a
    JSON object, or carries no ``tree`` string.
    """
    run_json_path = os.path.join(job_dir, "run.json")
    try:
        with open(run_json_path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    tree_value = data.get("tree")
    if not isinstance(tree_value, str):
        return None
    return tree_value


def _tree_candidates(run_root: str, job_dir: str, tree_value: str) -> List[str]:
    """Candidate paths for the tree string, most likely first."""
    if os.path.isabs(tree_value):
        return [tree_value]
    candidates: List[str] = []
    for base in (run_root, job_dir):
        candidate = os.path.join(base, tree_value)
        if candidate not in candidates:
            candidates.append(candidate)
    if tree_value not in candidates:
        candidates.append(tree_value)
    return candidates


def _resolve_tree(run_root: str, job_dir: str, tree_value: str) -> Optional[str]:
    """Return the tree directory, or None when it is not a directory."""
    if not tree_value:
        return None
    for candidate in _tree_candidates(run_root, job_dir, tree_value):
        try:
            if os.path.isdir(candidate):
                return candidate
        except OSError:
            continue
    return None


def _git_job_ids(tree_dir: str) -> Optional[Set[str]]:
    """Return the DART job ids mentioned in the branch history of a tree.

    ``None`` is returned when the history cannot be read (not a git checkout,
    no commits, git failed, ...).
    """
    argv = ["git", "-C", tree_dir, "log", "--format=%B", "HEAD"]
    try:
        completed = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT,
            shell=False,
        )
    except Exception:
        return None
    if getattr(completed, "returncode", 1) != 0:
        return None
    stdout = getattr(completed, "stdout", "") or ""
    job_ids: Set[str] = set()
    try:
        lines = stdout.splitlines()
    except Exception:
        return set()
    for line in lines:
        if line.startswith(MARKER_PREFIX):
            job_id = line[len(MARKER_PREFIX):]
            if job_id:
                job_ids.add(job_id)
    return job_ids


def landing(rows: Any, run_root: str) -> Dict[str, int]:
    """Report which held or committed DART jobs reached the branch.

    ``rows`` is a list of job-log rows (dicts) or of ``(line_number, dict)``
    pairs.  A row counts when its ``job_id`` is a non-empty plain folder name
    and its ``result`` starts with ``held`` or ``committed``.  Each distinct
    job id is counted once.

    Returns a dict with the keys ``landed``, ``not_landed``, ``tree_gone`` and
    ``no_record``.
    """
    counts: Dict[str, int] = {key: 0 for key in COUNTER_KEYS}
    seen_job_ids: Set[str] = set()
    tree_cache: Dict[str, Optional[Set[str]]] = {}

    try:
        iterator = iter(rows) if rows is not None else iter(())
    except TypeError:
        iterator = iter(())

    for row in iterator:
        data = _row_payload(row)
        if data is None:
            continue
        try:
            job_id = data.get("job_id")
            result = data.get("result")
        except Exception:
            continue
        if not isinstance(job_id, str) or not job_id:
            continue
        if not isinstance(result, str):
            continue
        if not (result.startswith("held") or result.startswith("committed")):
            continue
        if not _is_plain_folder_name(job_id):
            continue
        if job_id in seen_job_ids:
            continue
        seen_job_ids.add(job_id)

        job_dir = os.path.join(run_root, job_id)
        tree_value = _read_tree_value(job_dir)
        if tree_value is None:
            counts["no_record"] += 1
            continue

        tree_dir = _resolve_tree(run_root, job_dir, tree_value)
        if tree_dir is None:
            counts["tree_gone"] += 1
            continue

        cache_key = os.path.normpath(tree_dir)
        if cache_key not in tree_cache:
            tree_cache[cache_key] = _git_job_ids(tree_dir)
        job_ids = tree_cache[cache_key]
        if job_ids is None:
            counts["tree_gone"] += 1
        elif job_id in job_ids:
            counts["landed"] += 1
        else:
            counts["not_landed"] += 1

    return counts


def line(counts: Dict[str, int]) -> str:
    """Format the landing counts into the one line summary."""

    def _count(key: str) -> int:
        try:
            value = counts.get(key, 0)
        except Exception:
            return 0
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, int):
            return int(value)
        if isinstance(value, float):
            return int(value)
        return 0

    landed = _count("landed")
    not_landed = _count("not_landed")
    tree_gone = _count("tree_gone")
    no_record = _count("no_record")
    total = landed + not_landed + tree_gone + no_record
    return (
        f"Landing: {total} held or committed jobs: "
        f"{landed} on the branch, {not_landed} not, "
        f"{tree_gone} tree gone, {no_record} no run record."
    )
