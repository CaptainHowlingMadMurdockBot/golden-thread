"""
gt_ui_forms.py

Utility for opening a GT form in a console‑style UI.  It fills fields
with known values, defaults, model suggestions and finally leaves the
rest for the user.

Only the public function ``open_form`` is exported.
"""

from __future__ import annotations

import os
import sys
from typing import Any, Dict, List, Tuple

# --------------------------------------------------------------------------- #
# Ensure the directory that contains this file (and gt_form.py) is on sys.path
# --------------------------------------------------------------------------- #
_this_dir = os.path.abspath(os.path.dirname(__file__))
if _this_dir not in sys.path:
    sys.path.insert(0, _this_dir)

# The sibling module providing the GT engine helpers
import gt_form  # noqa: E402  (import after path manipulation)


# --------------------------------------------------------------------------- #
# Helper utilities
# --------------------------------------------------------------------------- #
def _field_by_id(defn: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Map field id → field definition for quick lookup."""
    out: Dict[str, Dict[str, Any]] = {}
    for f in defn.get("fields") or []:
        if isinstance(f, dict):
            fid = f.get("id")
            if isinstance(fid, str):
                out[fid] = f
    return out


def _input_fields(defn: Dict[str, Any]) -> List[Dict[str, Any]]:
    """All fields that a person can type (exclude info/secret/binding)."""
    out = []
    for f in defn.get("fields") or []:
        if not isinstance(f, dict):
            continue
        ftype = f.get("type")
        if ftype in ("info", "secret", "binding"):
            continue
        out.append(f)
    return out


def _type_matches(ftype: str, value: Any) -> bool:
    """Return True if *value* is of a Python type compatible with *ftype*."""
    if ftype in ("text", "longtext", "choice", "date"):
        return isinstance(value, str)
    if ftype == "boolean":
        return isinstance(value, bool)
    if ftype == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if ftype == "number":
        return (isinstance(value, (int, float)) and not isinstance(value, bool))
    if ftype == "multi":
        return isinstance(value, list)
    # unknown types – be permissive
    return True


def _check_candidate(
    defn: Dict[str, Any],
    fid: str,
    value: Any,
    provenance: str,
    today: Any,
) -> bool:
    """
    Run gt_form.check_answers on a single‑field answer dict.
    Accept the candidate if the engine returns the field in ``answers``
    and does **not** emit a problem whose path starts with ``answers.<fid>``.
    """
    answers = {fid: value}
    prov = {fid: provenance}
    res = gt_form.check_answers(defn, answers, provenance=prov, today=today)
    # If the engine dropped the answer or flagged a problem for this field → reject
    if fid not in res.get("answers", {}):
        return False
    for prob in res.get("problems", []):
        if prob.get("path") == f"answers.{fid}":
            return False
    return True


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #
def open_form(
    defn: Dict[str, Any],
    known: Dict[str, Any] | None = None,
    suggest: Any = None,
    today: Any = None,
) -> Dict[str, Any]:
    """
    Open a GT form, pre‑populating fields with known values, defaults,
    model suggestions and finally leaving the rest for the user.

    Returns a dict with keys:
        - "form": the sanitized definition (or None on validation failure)
        - "fields": mapping field_id → {"value": ..., "by": "gt"|"model"|"you"}
        - "counts": {"gt": int, "model": int, "you": int}
        - "problems": list of validation problems (empty if definition is valid)
        - "notes": list of informational notes (e.g. model failures)
    """
    known = known or {}
    notes: List[str] = []

    # ------------------------------------------------------------------- #
    # 1. Validate the definition
    # ------------------------------------------------------------------- #
    cleaned, problems = gt_form.validate_form(defn, origin="gt")
    if problems:
        return {
            "form": None,
            "fields": {},
            "counts": {"gt": 0, "model": 0, "you": 0},
            "problems": problems,
            "notes": [],
        }

    # ------------------------------------------------------------------- #
    # 2. Prepare the sanitized definition for the envelope
    # ------------------------------------------------------------------- #
    try:
        envelope = gt_form.show_doc(cleaned, "gt")
        form_doc = envelope.get("form")
    except Exception:  # pragma: no cover – defensive
        form_doc = None

    # ------------------------------------------------------------------- #
    # 3. Determine which fields are user‑input
    # ------------------------------------------------------------------- #
    fields_by_id = _field_by_id(cleaned)
    input_flds = _input_fields(cleaned)

    # ------------------------------------------------------------------- #
    # 4. GT fills from known values or defaults
    # ------------------------------------------------------------------- #
    filled: Dict[str, Any] = {}
    by_who: Dict[str, str] = {}

    for f in input_flds:
        fid = f["id"]
        # a) known value takes precedence
        if fid in known:
            cand = known[fid]
            if _type_matches(f.get("type", ""), cand) and _check_candidate(
                cleaned, fid, cand, "typed", today
            ):
                filled[fid] = cand
                by_who[fid] = "gt"
                continue  # accept known value, skip default

        # b) default (skip dict defaults as per spec)
        if "default" in f:
            d = f["default"]
            if not isinstance(d, dict):
                if _type_matches(f.get("type", ""), d) and _check_candidate(
                    cleaned, fid, d, "typed", today
                ):
                    filled[fid] = d
                    by_who[fid] = "gt"
                    continue

    # ------------------------------------------------------------------- #
    # 5. Ask the model for the remaining open fields
    # ------------------------------------------------------------------- #
    open_flds = [f for f in input_flds if f["id"] not in filled]

    if suggest and open_flds:
        try:
            model_reply = suggest(open_flds, dict(filled))
        except Exception:
            notes.append("no model suggestions: the engine did not answer")
            model_reply = None

        if isinstance(model_reply, dict):
            for f in open_flds:
                fid = f["id"]
                if fid not in model_reply:
                    continue
                cand = model_reply[fid]
                # type check first
                if not _type_matches(f.get("type", ""), cand):
                    continue
                if _check_candidate(cleaned, fid, cand, "suggested", today):
                    filled[fid] = cand
                    by_who[fid] = "model"
        # non‑dict replies are ignored silently

    # ------------------------------------------------------------------- #
    # 6. Assemble the final fields dict and counts
    # ------------------------------------------------------------------- #
    fields_out: Dict[str, Dict[str, Any]] = {}
    counts = {"gt": 0, "model": 0, "you": 0}

    for f in input_flds:
        fid = f["id"]
        if fid in filled:
            val = filled[fid]
            src = by_who.get(fid, "you")
        else:
            val = None
            src = "you"
        fields_out[fid] = {"value": val, "by": src}
        counts[src] += 1

    # ------------------------------------------------------------------- #
    # 7. Return the envelope
    # ------------------------------------------------------------------- #
    return {
        "form": form_doc,
        "fields": fields_out,
        "counts": counts,
        "problems": [],  # definition was valid
        "notes": notes,
    }
