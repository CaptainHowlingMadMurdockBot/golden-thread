"""
gt_ui_guides.py

Utility for listing and opening “guide” workflow documents in a console‑style UI.
Only the Python standard library is used; the sibling modules ``gt_form`` and
``gt_ui_forms`` are imported after ensuring the current package directory is on
``sys.path``.
"""

from __future__ import annotations

import copy
import json
import os
import re
import sys
from typing import Any, Dict, List, Mapping, MutableMapping, Sequence

# --------------------------------------------------------------------------- #
# Ensure the directory that contains this file (and gt_form.py) is on sys.path
# --------------------------------------------------------------------------- #
_this_dir = os.path.abspath(os.path.dirname(__file__))
if _this_dir not in sys.path:
    sys.path.insert(0, _this_dir)

# Sibling modules
import gt_form  # noqa: E402  (import after path manipulation)
import gt_ui_forms  # noqa: E402


# --------------------------------------------------------------------------- #
# Helper constants / regexes
# --------------------------------------------------------------------------- #
_NAME_RE = re.compile(r"[a-z][a-z0-9-]{1,39}$")
_MAX_SIZE = 65536  # bytes


# --------------------------------------------------------------------------- #
# Public API – listing guides
# --------------------------------------------------------------------------- #

# --------------------------------------------------------------------------- #
# Offer validation
# --------------------------------------------------------------------------- #
_GUIDE_RE = _NAME_RE
_PAGE_RE = re.compile(r"[a-z][a-z0-9-]{0,39}$")
_COMMAND_RE = re.compile(r"[\x20-\x7e]{1,500}$")
_TEST_RE = re.compile(r"[a-z][a-z0-9_-]{0,39}$")
_TARGET_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.@-]{0,99}$")
_LABEL_RE = re.compile(r"[\x20-\x7e]{1,60}$")

_SHAPES = {
    "guide": {"label", "kind", "guide"},
    "page": {"label", "kind", "page"},
    "command": {"label", "kind", "command"},
    "check": {"label", "kind", "page", "test"},
}


def clean_offers(raw: Any) -> list[dict]:
    """Return a new list of at most 4 valid offers."""
    if not isinstance(raw, list):
        return []
    result: list[dict] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        kind = item.get("kind")
        if not isinstance(kind, str) or kind not in _SHAPES:
            continue
        if set(item.keys()) != _SHAPES[kind] and not (
            kind == "check" and set(item.keys()) == {"label", "kind", "page", "test", "target"}
        ):
            continue
        label = item.get("label")
        if not isinstance(label, str) or not _LABEL_RE.fullmatch(label):
            continue
        if kind == "guide":
            guide = item.get("guide")
            if not isinstance(guide, str) or not _GUIDE_RE.fullmatch(guide):
                continue
        elif kind == "page":
            page = item.get("page")
            if not isinstance(page, str) or not _PAGE_RE.fullmatch(page):
                continue
        elif kind == "command":
            command = item.get("command")
            if not isinstance(command, str) or not _COMMAND_RE.fullmatch(command):
                continue
        elif kind == "check":
            page = item.get("page")
            if not isinstance(page, str) or not _PAGE_RE.fullmatch(page):
                continue
            test = item.get("test")
            if not isinstance(test, str) or not _TEST_RE.fullmatch(test):
                continue
            if "target" in item:
                target = item.get("target")
                if not isinstance(target, str) or not _TARGET_RE.fullmatch(target):
                    continue
        result.append(item)
        if len(result) == 4:
            break
    return result

def list_guides(roots: Sequence[str], page: str | None = None) -> Dict[str, Any]:
    """
    Scan ``roots`` for guide JSON files and return a summary.

    The result is a mapping with two keys:
        * ``guides`` – a list of guide descriptors
        * ``problems`` – a list of problems encountered while scanning
    """
    guides: List[Dict[str, Any]] = []
    problems: List[Dict[str, str]] = []
    seen_names: set[str] = set()

    for root in roots:
        guide_dir = os.path.join(root, "templates", "guides")
        if not os.path.isdir(guide_dir):
            continue

        for fname in sorted(os.listdir(guide_dir)):
            if not fname.lower().endswith(".json"):
                continue
            fpath = os.path.join(guide_dir, fname)

            # ----------------------------------------------------------- #
            # 1. Skip symlinks – report as a problem
            # ----------------------------------------------------------- #
            if os.path.islink(fpath):
                problems.append({"file": fname, "why": "symlink"})
                continue

            # ----------------------------------------------------------- #
            # 2. Size limit
            # ----------------------------------------------------------- #
            try:
                size = os.path.getsize(fpath)
            except OSError:
                problems.append({"file": fname, "why": "cannot read size"})
                continue
            if size > _MAX_SIZE:
                problems.append({"file": fname, "why": "file too large"})
                continue

            # ----------------------------------------------------------- #
            # 3. Load JSON
            # ----------------------------------------------------------- #
            try:
                with open(fpath, "r", encoding="utf-8") as fh:
                    raw = json.load(fh)
            except Exception as exc:  # noqa: BLE001
                problems.append({"file": fname, "why": f"invalid JSON ({exc})"})
                continue

            # ----------------------------------------------------------- #
            # 4. Basic shape checks
            # ----------------------------------------------------------- #
            if not isinstance(raw, dict):
                problems.append({"file": fname, "why": "JSON document is not an object"})
                continue

            # ----------------------------------------------------------- #
            # 5. Validation via gt_form
            # ----------------------------------------------------------- #
            validation_problems = gt_form.validate_guide(raw, origin="gt")
            if validation_problems:
                why = (
                    validation_problems[0].get("why")
                    if isinstance(validation_problems[0], Mapping)
                    else str(validation_problems[0])
                )
                problems.append({"file": fname, "why": why})
                continue

            # ----------------------------------------------------------- #
            # 6. Name must match filename stem
            # ----------------------------------------------------------- #
            stem = os.path.splitext(fname)[0]
            guide_name = raw.get("name")
            if guide_name != stem:
                problems.append(
                    {"file": fname, "why": f"name '{guide_name}' does not match filename"}
                )
                continue

            # ----------------------------------------------------------- #
            # 7. Duplicate name across roots
            # ----------------------------------------------------------- #
            if guide_name in seen_names:
                problems.append({"file": fname, "why": f"duplicate guide name '{guide_name}'"})
                continue
            seen_names.add(guide_name)

            # ----------------------------------------------------------- #
            # 8. Optional page filter
            # ----------------------------------------------------------- #
            guide_page = raw.get("guide", {}).get("page")
            if page is not None and guide_page != page:
                continue

            # ----------------------------------------------------------- #
            # 9. Assemble descriptor
            # ----------------------------------------------------------- #
            guides.append(
                {
                    "name": guide_name,
                    "title": raw.get("title", ""),
                    "page": guide_page or "",
                    "button": raw.get("guide", {}).get("button", ""),
                    "order": raw.get("order", 100),
                    "personas": _guide_personas(raw),
                }
            )

    # Sort as required
    guides.sort(key=lambda g: (g.get("order", 100), g["name"]))
    return {"guides": guides, "problems": problems}


def _guide_personas(raw: Mapping[str, Any]) -> List[Any]:
    """Personas of a raw guide: ``guide.personas``, falling back to top level."""
    guide = raw.get("guide", {})
    if not isinstance(guide, Mapping):
        guide = {}
    personas = guide.get("personas", raw.get("personas", []))
    return personas if isinstance(personas, list) else []


def _role_label(persona: Any) -> str:
    text = str(persona)
    if text == "dba":
        return "DBA"
    text = text.replace("-", " ")
    return text[:1].upper() + text[1:]


def for_personas(guides: Sequence[Dict[str, Any]], personas: Any) -> List[Dict[str, Any]]:
    """
    Filter ``guides`` for the given persona roles.

    Guides without personas are always kept unchanged.  If any role guide
    matches ``personas``, only matching role guides are kept (unchanged).
    Otherwise every role guide is kept as a copy whose button carries the
    role of its first persona.  Order is preserved; inputs are not modified.
    """
    wanted = list(personas) if isinstance(personas, (list, tuple, set, frozenset)) else []

    def _plist(g: Mapping[str, Any]) -> List[Any]:
        p = g.get("personas", [])
        return p if isinstance(p, list) else []

    def _matches(g: Mapping[str, Any]) -> bool:
        return any(p in wanted for p in _plist(g))

    any_match = any(_plist(g) and _matches(g) for g in guides)

    result: List[Dict[str, Any]] = []
    for g in guides:
        plist = _plist(g)
        if not plist:
            result.append(g)
        elif any_match:
            if _matches(g):
                result.append(g)
        else:
            copy = dict(g)
            copy["button"] = f"{g.get('button', '')} ({_role_label(plist[0])})"
            result.append(copy)
    return result


def load_guide(roots: Sequence[str], name: str | None) -> dict | None:
    """The first valid shipped guide of this name under the roots, or None."""
    if not isinstance(name, str) or not _NAME_RE.fullmatch(name):
        return None
    for root in roots:
        fpath = os.path.join(root, "templates", "guides", f"{name}.json")
        if os.path.islink(fpath) or not os.path.isfile(fpath):
            continue
        try:
            if os.path.getsize(fpath) > _MAX_SIZE:
                continue
            with open(fpath, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
        except Exception:                       # noqa: BLE001
            continue
        if not isinstance(raw, dict) or raw.get("name") != name or gt_form.validate_guide(raw, origin="gt"):
            continue
        if any("form" in st or "form_sha" in st for st in raw["steps"] if st.get("kind") == "form"):
            continue                            # GuideRun cannot load a saved form yet
        return raw
    return None


def form_view(guide_doc, step, known_all, home=None, suggest=None, read=None) -> dict:
    """One form step as the page draws it: choices read from their sources, known values filled in."""
    if read is None:
        read = lambda n, a, h: gt_form.read_source(n, a, home=h)  # type: ignore
    sid = step.get("id")
    # ------------------- FORM STEP ------------------- #
    # Deep‑copy the fields so we can mutate safely
    original_fields = copy.deepcopy(step.get("fields", []))

    definition: dict = {
        "form": 1,
        "name": guide_doc.get("name"),
        "version": 1,
        "title": guide_doc.get("title", ""),
        "fields": list(original_fields),     # its own list: dropping a field must not drop it from the guide
    }
    if "pages" in step:
        definition["pages"] = step["pages"]

    # ----------------------------------------------------------------
    # Resolve any ``source`` entries
    # ----------------------------------------------------------------
    removed_fields: List[dict] = []          # original field dicts that disappear
    source_notes: List[str] = []            # notes about failures
    auto_known: dict[str, Any] = {}         # single‑choice auto‑filled values

    # Iterate over a *copy* of the list because we may remove items
    for fld in list(definition["fields"]):
        src = fld.get("source")
        if not isinstance(src, dict):
            continue
        src_name = src.get("name")
        src_args = src.get("args", {})
        result = read(src_name, src_args, home)
        ok = result.get("ok")
        items = result.get("items")
        if ok and isinstance(items, list) and items:
            # Successful read – replace source with choices
            fld.pop("source", None)
            fld["choices"] = [it.get("value") for it in items if "value" in it]
            if len(items) == 1 and fld["id"] not in known_all:
                auto_known[fld["id"]] = items[0].get("value")
        else:
            # Failure – drop the field from the definition
            why = result.get("why") or "it could not be read"
            source_notes.append(f"{fld['id']}: {why}")
            definition["fields"].remove(fld)
            removed_fields.append(fld)

    # Merge known values for the form engine
    merged_known = dict(known_all)
    merged_known.update(auto_known)

    # ----------------------------------------------------------------
    # Open the form via the UI helper
    # ----------------------------------------------------------------
    form_res = gt_ui_forms.open_form(
        definition, known=merged_known, suggest=suggest
    )

    # ----------------------------------------------------------------
    # Build the step result
    # ----------------------------------------------------------------
    step_out: dict = {"id": sid, "kind": "form"}

    # Re‑insert removed fields (minimal representation) preserving original order
    # The UI helper returns a sanitized ``form`` dict; we replace its ``fields``.
    sanitized_form = form_res.get("form") or {"name": definition["name"], "title": definition["title"]}
    sanitized_fields = sanitized_form.get("fields") or []
    # Build a lookup of the fields that survived the UI call
    survived_by_id = {f.get("id"): f for f in sanitized_fields if isinstance(f, dict)}
    rebuilt_fields: List[dict] = []
    for orig in original_fields:
        fid = orig.get("id")
        if any(r.get("id") == fid for r in removed_fields):
            # Minimal placeholder for a removed field
            rebuilt_fields.append(
                {
                    "id": fid,
                    "type": orig.get("type"),
                    "label": orig.get("label"),
                }
            )
        else:
            # Use the (possibly enriched) version from the UI helper
            rebuilt_fields.append(survived_by_id.get(fid) or {k: orig.get(k) for k in ("id", "type", "label", "text")
                                              if orig.get(k) is not None})

    # Assemble the final ``form`` entry
    final_form = dict(sanitized_form)  # shallow copy
    final_form["fields"] = rebuilt_fields
    step_out["form"] = final_form

    # Combine field values: UI result + placeholders for removed fields
    fields_out: dict[str, dict] = dict(form_res.get("fields", {}))
    for rem in removed_fields:
        fields_out[rem["id"]] = {"value": None, "by": "you"}
    step_out["fields"] = fields_out

    # Re‑compute counts
    counts = {"gt": 0, "model": 0, "you": 0}
    for v in fields_out.values():
        by = v.get("by")
        if by in counts:
            counts[by] += 1
    step_out["counts"] = counts

    # Notes and problems
    step_out["notes"] = source_notes + form_res.get("notes", [])
    step_out["problems"] = form_res.get("problems", [])

    return step_out


# --------------------------------------------------------------------------- #
# Public API – opening a guide
# --------------------------------------------------------------------------- #
def open_guide(
    roots: Sequence[str],
    name: str | None,
    home: str | None = None,
    known: Mapping[str, Any] | None = None,
    suggest: Any = None,
    read: Any = None,
) -> Dict[str, Any]:
    """
    Load a guide by *name* and resolve its steps.

    Returns a mapping with at least ``ok`` (bool).  When ``ok`` is True the
    mapping also contains ``name``, ``title`` and ``steps`` (a list of step
    dictionaries as described in the module docstring).
    """
    # ------------------------------------------------------------------- #
    # 1. Validate the name
    # ------------------------------------------------------------------- #
    if not isinstance(name, str) or not _NAME_RE.fullmatch(name):
        return {"ok": False, "why": "no such guide"}

    guide_doc = load_guide(roots, name)
    if guide_doc is None:
        return {"ok": False, "why": "no such guide"}

    # ------------------------------------------------------------------- #
    # 3. Prepare helpers
    # ------------------------------------------------------------------- #
    if read is None:
        read = lambda n, a, h: gt_form.read_source(n, a, home=h)  # type: ignore
    known_all: dict[str, Any] = dict(known or {})

    steps_out: List[dict] = []

    # ------------------------------------------------------------------- #
    # 4. Walk through steps
    # ------------------------------------------------------------------- #
    for step in guide_doc.get("steps", []):
        kind = step.get("kind")
        sid = step.get("id")
        if kind != "form":
            # Non‑form step – copy a few known keys
            out_step: dict = {"id": sid, "kind": kind}
            for key in ("change", "script", "page", "test", "payload"):
                if key in step:
                    out_step[key] = step[key]
            steps_out.append(out_step)
            continue

        step_out = form_view(guide_doc, step, known_all, home=home, suggest=suggest, read=read)
        steps_out.append(step_out)

        # ----------------------------------------------------------------
        # Update known values for subsequent steps
        # ----------------------------------------------------------------
        for fid, valdict in step_out["fields"].items():
            if valdict.get("value") is not None:
                known_all[fid] = valdict["value"]

    # ------------------------------------------------------------------- #
    # 5. Return the assembled guide description
    # ------------------------------------------------------------------- #
    return {
        "ok": True,
        "name": guide_doc.get("name"),
        "title": guide_doc.get("title", ""),
        "steps": steps_out,
    }
