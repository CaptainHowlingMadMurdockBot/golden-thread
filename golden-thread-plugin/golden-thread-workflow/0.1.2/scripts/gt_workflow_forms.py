"""Row builders for the workflow views, plus a helper that fits them under a cap.

Pure functions only: no file, network, process or environment access.
"""
import json
import re

# Surfaces that may show up in the history list.
SURFACES = ("wizard", "fix-button", "form", "judge", "console-page")

# A name may not be glued to one of these characters inside prompt text.
_EDGE = r"[\w-]"


def _is_good_yours(item):
    """True when the item carries every field a yours row needs."""
    if not isinstance(item, dict):
        return False
    name = item.get("name")
    machine = item.get("machine")
    if "disabled" not in item:
        return False
    disabled = item["disabled"]
    if not isinstance(name, str) or not name:
        return False
    if not isinstance(machine, str):
        return False
    if disabled is not None and not isinstance(disabled, dict):
        return False
    try:
        name.encode("utf-8")
        machine.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def is_unfinished(doc):
    """True when a workflow document still holds a todo_N step the wizard left for its owner."""
    steps = doc.get("steps") if isinstance(doc, dict) else None
    if not isinstance(steps, list):
        return False
    return any(isinstance(st, dict) and str(st.get("id", "")).startswith("todo_") for st in steps)


def yours_rows(items, here, show_all=False):
    """Build the rows of the "yours" section."""
    good = [it for it in items if _is_good_yours(it)]
    total = len(good)

    def sort_key(it):
        # Disabled first, then this machine, then machine and name.
        return (
            0 if it.get("disabled") is not None else 1,
            0 if it.get("machine") == here else 1,
            it["machine"].casefold(),
            it["name"].casefold(),
            it["name"],
        )

    ordered = sorted(good, key=sort_key)
    if not show_all:
        ordered = ordered[:60]

    rows = [
        {
            "name": it["name"],
            "machine": it["machine"],
            "here": it["machine"] == here,
            "badge": "Review" if it.get("disabled") is not None else "",
            **({"unfinished": True} if is_unfinished(it.get("doc")) else {}),
        }
        for it in ordered
    ]
    return {"rows": rows, "total": total, "more": 0 if show_all else total - len(rows)}


def _is_good_form(item):
    """True when the item carries every field a forms row needs."""
    if not isinstance(item, dict):
        return False
    name = item.get("name")
    title = item.get("title")
    origin = item.get("origin")
    enabled = item.get("enabled")
    if not isinstance(name, str) or not name:
        return False
    if not isinstance(title, str):
        return False
    if origin not in ("you", "shipped", "imported"):
        return False
    if not isinstance(enabled, bool):
        return False
    try:
        name.encode("utf-8")
        title.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def forms_rows(items, show_all=False):
    """Build the rows of the forms section."""
    good = [it for it in items if _is_good_form(it)]
    total = len(good)

    def sort_key(it):
        # Not enabled first, then the name.
        return (0 if not it["enabled"] else 1, it["name"].casefold(), it["name"])

    ordered = sorted(good, key=sort_key)
    if not show_all:
        ordered = ordered[:60]

    rows = [
        {
            "name": it["name"],
            "title": it["title"],
            "origin": it["origin"],
            "badge": "" if it["enabled"] else "Review",
        }
        for it in ordered
    ]
    return {"rows": rows, "total": total, "more": 0 if show_all else total - len(rows)}


def _valid_begin(rec):
    """True when a begin record has every field a row needs."""
    if not isinstance(rec, dict):
        return False
    if rec.get("kind") != "begin":
        return False
    if not isinstance(rec.get("audit_id"), str):
        return False
    if not isinstance(rec.get("surface"), str):
        return False
    ts = rec.get("ts")
    if not isinstance(ts, dict) or not isinstance(ts.get("local"), str):
        return False
    approval = rec.get("approval")
    if not isinstance(approval, dict) or not isinstance(approval.get("method"), str):
        return False
    prompt = rec.get("prompt")
    if prompt is not None:
        if not isinstance(prompt, dict) or not isinstance(prompt.get("text"), str):
            return False
    try:
        rec["audit_id"].encode("utf-8")
        rec["ts"]["local"].encode("utf-8")
        rec["approval"]["method"].encode("utf-8")
        if prompt is not None:
            prompt["text"].encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _valid_finish(rec):
    """True when a finish record carries an audit id and a status."""
    if not isinstance(rec, dict):
        return False
    if rec.get("kind") != "finish":
        return False
    if not isinstance(rec.get("audit_id"), str):
        return False
    if not isinstance(rec.get("status"), str):
        return False
    try:
        rec["status"].encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _name_patterns(names):
    """Compile one whole-word pattern per usable name (empty names match nothing)."""
    try:
        wanted = list(names)
    except TypeError:
        wanted = []
    out = []
    for name in wanted:
        if not isinstance(name, str) or not name:
            continue
        pattern = r"(?<!" + _EDGE + r")" + re.escape(name) + r"(?!" + _EDGE + r")"
        out.append((name, re.compile(pattern)))
    return out


def _names_a(ref, prompt_text, patterns):
    """True when the record names one of the wanted names."""
    wanted_names = {name for name, _ in patterns}
    if ref is not None and ref in wanted_names:
        return True
    if prompt_text:
        for name, pattern in patterns:
            if name in prompt_text and pattern.search(prompt_text):
                return True
    return False


def history_rows(records, names, limit=200):
    """Build the history rows, newest first."""
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        return []
    if limit <= 0:
        return []
    try:
        records = list(records)
    except TypeError:
        return []

    # First pass: remember the status of every usable finish record.
    statuses = {}
    for rec in records:
        if _valid_finish(rec):
            statuses[rec["audit_id"]] = rec["status"]

    patterns = _name_patterns(names)
    wanted_names = {name for name, _ in patterns}

    # Second pass: walk backwards so the newest records come first.
    rows = []
    for rec in reversed(records):
        if len(rows) >= limit:
            break
        if not _valid_begin(rec):
            continue
        surface = rec["surface"]
        if surface not in SURFACES:
            continue
        prompt = rec.get("prompt")
        if prompt is None:
            prompt_text = ""
            ref = rec.get("ref")
        else:
            prompt_text = prompt["text"]
            ref = prompt.get("ref")
        # Only a string ref can be in the set; other types are treated as no ref.
        ref_name = ref if isinstance(ref, str) else None
        if not _names_a(ref_name, prompt_text, patterns):
            continue
        audit_id = rec["audit_id"]
        rows.append(
            {
                "audit_id": audit_id,
                "surface": surface,
                "time": rec["ts"]["local"],
                "what": prompt_text,
                "approval": rec["approval"]["method"],
                "status": statuses.get(audit_id, "open"),
            }
        )
    return rows


def _row_bytes(row):
    """Byte length of one row as it appears in JSON."""
    return len(json.dumps(row, ensure_ascii=False).encode("utf-8"))


def _list_bytes(lengths):
    """Byte length of the JSON array that holds rows of these lengths."""
    if not lengths:
        return 0
    return sum(lengths) + 2 * (len(lengths) - 1)


def fit_slice(yours, forms, history, cap=393216):
    """Trim rows from the end until the result fits under the byte cap."""
    y = dict(yours)
    f = dict(forms)
    y_rows = list(y.get("rows") or [])
    f_rows = list(f.get("rows") or [])
    h_rows = list(history or [])
    y["rows"] = y_rows
    f["rows"] = f_rows
    y_more = y.get("more", 0)
    f_more = f.get("more", 0)
    h_more = 0

    # Byte cost of every row, so trimming never re-serialises the whole result.
    y_len = [_row_bytes(r) for r in y_rows]
    f_len = [_row_bytes(r) for r in f_rows]
    h_len = [_row_bytes(r) for r in h_rows]

    # The fixed part: the result with empty row lists and history_more = 0.
    shell = {
        "yours": dict(y, rows=[]),
        "forms": dict(f, rows=[]),
        "history": [],
        "history_more": 0,
    }
    size = len(json.dumps(shell, ensure_ascii=False).encode("utf-8"))
    size += _list_bytes(y_len) + _list_bytes(f_len) + _list_bytes(h_len)

    # Remove rows one at a time from the end: history, then yours, then forms.
    while size > cap:
        if h_len:
            last = h_len.pop()
            h_rows.pop()
            size -= last + 2 if h_len else last
            h_more += 1
            size += len(str(h_more)) - len(str(h_more - 1))
        elif y_len:
            last = y_len.pop()
            y_rows.pop()
            size -= last + 2 if y_len else last
            y_more += 1
            size += len(str(y_more)) - len(str(y_more - 1))
        elif f_len:
            last = f_len.pop()
            f_rows.pop()
            size -= last + 2 if f_len else last
            f_more += 1
            size += len(str(f_more)) - len(str(f_more - 1))
        else:
            break

    y["more"] = y_more
    f["more"] = f_more
    return {"yours": y, "forms": f, "history": h_rows, "history_more": h_more}
