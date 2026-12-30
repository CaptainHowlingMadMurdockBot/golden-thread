"""Notice when a model provider starts offering a model we have not seen.

Comparing and remembering only: no network code, no schedule. The caller
supplies a ``fetch`` function that returns the provider's model list document.

Python standard library only; runs on Python 3.9.
"""

import json
import os
import tempfile


def model_ids(doc):
    """Sorted unique non-empty text ids from {'data': [{'id': ...}, ...]}.

    Anything of another shape gives [].
    """
    if not isinstance(doc, dict):
        return []
    data = doc.get("data")
    if not isinstance(data, list):
        return []
    found = set()
    for item in data:
        if not isinstance(item, dict):
            continue
        ident = item.get("id")
        if isinstance(ident, str) and ident:
            found.add(ident)
    return sorted(found)


def compare(seen, ids):
    """Compare remembered ids with current ids.

    ``seen`` None means a first look: nothing is reported as new or gone.
    """
    if seen is None:
        return {"first": True, "new": [], "gone": []}
    before = set(seen)
    after = set(ids)
    return {
        "first": False,
        "new": sorted(after - before),
        "gone": sorted(before - after),
    }


def load(path):
    """The remembered lists: provider -> {'ids': [...], 'at': text}.

    A missing file gives {}. A file that cannot be read as such a dict raises
    ValueError naming the path; it is never treated as empty.
    """
    try:
        with open(path, "rb") as handle:
            raw = handle.read()
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise ValueError(
            "cannot read seen-models file %s: %s" % (path, type(exc).__name__)
        )
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError as exc:
        # UnicodeDecodeError and json.JSONDecodeError are both ValueError.
        raise ValueError(
            "seen-models file %s is not valid JSON: %s" % (path, exc)
        )
    if not isinstance(data, dict):
        raise ValueError(
            "seen-models file %s does not hold a provider dict" % path
        )
    for provider, entry in data.items():
        ok = (
            isinstance(entry, dict)
            and isinstance(entry.get("ids"), list)
            and all(isinstance(i, str) for i in entry["ids"])
        )
        if not ok:
            raise ValueError(
                "seen-models file %s has a bad entry for provider %r"
                % (path, provider)
            )
    return data


def _save(path, data):
    """Write through a temporary file in the same folder, mode 600."""
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    text = json.dumps(data, indent=2, sort_keys=True) + "\n"
    fd, tmp_path = tempfile.mkstemp(prefix=".seen_models-", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _not_checked(provider, why):
    return {"provider": provider, "ok": False, "why": why, "new": [], "gone": []}


def check(path, provider, fetch, now):
    """Look at one provider's list, report changes, remember the new list.

    A fetch that raises or yields no ids leaves the file as it was, so one
    bad answer cannot make every model new next time.
    """
    remembered = load(path)
    try:
        doc = fetch()
    except Exception as exc:
        return _not_checked(provider, type(exc).__name__)
    ids = model_ids(doc)
    if not ids:
        return _not_checked(provider, "empty list")
    entry = remembered.get(provider)
    seen = entry["ids"] if entry is not None else None
    diff = compare(seen, ids)
    remembered[provider] = {"ids": ids, "at": now}
    _save(path, remembered)
    return {
        "provider": provider,
        "ok": True,
        "first": diff["first"],
        "new": diff["new"],
        "gone": diff["gone"],
    }


def lines(result):
    """Readable text lines for one check result; [] when nothing changed."""
    provider = result.get("provider")
    if not result.get("ok"):
        return ["%s: not checked (%s)" % (provider, result.get("why", "unknown"))]
    if result.get("first"):
        return ["%s: first look, nothing to compare yet" % provider]
    out = []
    for ident in result.get("new", []):
        out.append("new model at %s: %s" % (provider, ident))
    for ident in result.get("gone", []):
        out.append("no longer listed at %s: %s" % (provider, ident))
    return out
