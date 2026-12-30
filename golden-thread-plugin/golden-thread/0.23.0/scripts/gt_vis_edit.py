import json
import os
import tempfile
import time

_MAX_HTML_BYTES = 20 * 1024 * 1024
_DIR = (".claude", "golden-thread")


def _paths(home):
    base = os.path.join(home, *_DIR)
    return base, os.path.join(base, "visualizations.jsonl"), os.path.join(base, "visualizations-hidden.json")


def _help_dir():
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "help")


def _write_atomic(path, data):
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _read_lines(path):
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except FileNotFoundError:
        return []
    lines = data.splitlines(keepends=True)
    if lines and not lines[-1].endswith(b"\n"):
        lines[-1] += b"\n"
    return lines


def _line_path(line):
    try:
        item = json.loads(line)
    except (ValueError, UnicodeDecodeError):
        return None
    if isinstance(item, dict) and isinstance(item.get("path"), str):
        return item["path"]
    return None


def _bundled_slug(path, help_dir):
    """-> slug of the bundled visualization that `path` names, else None."""
    try:
        with open(os.path.join(help_dir, "vis-catalog.json"), "r", encoding="utf-8") as fh:
            items = json.load(fh).get("rows")
        for item in items if isinstance(items, list) else []:
            slug = item.get("slug") if isinstance(item, dict) else None
            if not isinstance(slug, str) or not slug.startswith("vis-"):
                continue
            if not os.path.isfile(os.path.join(help_dir, slug + ".html")):
                continue
            candidates = {slug, "/help/" + slug + ".html", os.path.join(help_dir, slug + ".html"),
                          os.path.abspath(os.path.join(help_dir, slug + ".html"))}
            if path in candidates:
                return slug
    except Exception:
        return None
    return None


def add(home, path, title, kind="walkthrough"):
    try:
        if kind is None:
            kind = "walkthrough"
        if not isinstance(path, str) or not path or not os.path.isabs(path):
            return {"ok": False, "error": "path must be absolute"}
        if not path.lower().endswith(".html"):
            return {"ok": False, "error": "path must be an .html file"}
        if not os.path.isfile(path):
            return {"ok": False, "error": "file does not exist"}
        if os.path.getsize(path) > _MAX_HTML_BYTES:
            return {"ok": False, "error": "file is larger than 20 MB"}
        if not isinstance(title, str) or not 1 <= len(title) <= 120:
            return {"ok": False, "error": "title must be 1-120 characters"}
        if not isinstance(kind, str) or not 1 <= len(kind) <= 40:
            return {"ok": False, "error": "kind must be 1-40 characters"}
        _, record, _ = _paths(home)
        lines = _read_lines(record)
        if any(_line_path(line) == path for line in lines):
            return {"ok": False, "error": "path is already listed"}
        row = {"created": int(time.time()), "kind": kind, "title": title, "project": None, "path": path}
        lines.append((json.dumps(row) + "\n").encode("utf-8"))
        _write_atomic(record, b"".join(lines))
        return {"ok": True, "error": None}
    except Exception as exc:
        return {"ok": False, "error": str(exc) or exc.__class__.__name__}


def remove(home, path):
    try:
        if not isinstance(path, str) or not path:
            return {"ok": False, "error": "path must be text"}
        _, record, hidden_file = _paths(home)
        lines = _read_lines(record)
        kept = [line for line in lines if _line_path(line) != path]
        if len(kept) != len(lines):
            _write_atomic(record, b"".join(kept))
            return {"ok": True, "error": None}
        slug = _bundled_slug(path, _help_dir())
        if slug is None:
            return {"ok": False, "error": "no such visualization"}
        names = []
        try:
            with open(hidden_file, "r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, list):
                names = [name for name in loaded if isinstance(name, str)]
        except Exception:
            names = []
        if slug not in names:
            names.append(slug)
        _write_atomic(hidden_file, json.dumps(names).encode("utf-8"))
        return {"ok": True, "error": None}
    except Exception as exc:
        return {"ok": False, "error": str(exc) or exc.__class__.__name__}
