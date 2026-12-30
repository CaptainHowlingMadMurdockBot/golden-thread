#!/usr/bin/env python3
"""gt_ui_look -- the one look gt-console and a paired phone share (0.23.0; design phone-look-sync, 2026-12-05).

The store is ~/.claude/golden-thread/ui/look.json, {v:1, gen, rev, krev, shared}, mode 600. The only entry points
are read() and write(); neither takes a path, reads a setting or knows the vault, so a write here can reach nothing
but look.json (and its lock and temporary file beside it).

  read(home=None)  -> {"gen": 16 hex, "rev": int, "shared": {every SHARED_KEYS key}}
  write(patch, gen, base, by, home=None)
                   -> {"applied": [key], "unchanged": [key], "stale": [key], "gen", "rev"}
       gen and base are what the writer last read. A wrong gen, or a base above rev, applies nothing: every key of the
       patch comes back stale. Then, per key: changed on the Mac after `base` -> stale (the Mac's value stays); the
       same value -> unchanged; else applied. A patch with anything wrong in it raises Refused (a ValueError) and
       nothing is written. `by` is a short label for the log line of a recovery.
  Both raise Unavailable (an OSError) when the store cannot be served.

First run only, the store is built from the console record kept in ui/prefs.json. A damaged store is rebuilt from the
defaults under a NEW gen, so a request queued before the damage is refused as stale.

NAMES is what every surface calls each view setting (owner, 2026-12-05: the console's names win).
"""
import contextlib
import json
import os
import re
import secrets
import stat
import sys

try:
    import fcntl
except ImportError:                                          # Windows
    fcntl = None
    import msvcrt

VERSION = 1
MAX_BYTES = 16 * 1024
MAX_PREFS_BYTES = 1024 * 1024
SAFE_INT = 2 ** 53 - 1
GEN = re.compile(r"[0-9a-f]{16}")
COLOUR = re.compile(r"#[0-9a-f]{6}")
WORD = re.compile(r"[A-Za-z0-9]([A-Za-z0-9' -]{0,38}[A-Za-z0-9])?")      # claude-md.js hotGroup's item
WORDS_MAX, WORDS_CHARS = 100, 600
THEMES = ("auto", "dark", "light", "soft", "contrast")
LINE_HEIGHTS = (1.2, 1.35, 1.5, 1.7)
CONSOLE_RECORD = "gt_ui_console_prefs"

# written out, one by one: no prefix match and no registry lookup decides what a phone may change
SHARED_KEYS = (
    "theme", "hl", "ts", "lh", "wrap",
    "tint_fg", "tint_bg", "tint_dim", "tint_link", "tint_user", "tint_need", "tint_panel", "tint_line", "tint_code",
    "tint_ts", "tint_add", "tint_del", "tint_sel", "tint_hit", "tint_msg",
    "tint_ans", "tint_think", "tint_tool", "tint_sys", "tint_err", "tint_note", "tint_done",
    "words_bad", "words_warn", "words_good", "words_4", "words_5", "words_6", "words_7", "words_8", "words_9",
    "words_10",
    "color_bad", "color_warn", "color_good", "color_4", "color_5", "color_6", "color_7", "color_8", "color_9",
    "color_10",
)
_BOOLS = ("hl", "ts", "wrap")


def _names():
    tints = (("fg", "Text"), ("bg", "Background"), ("dim", "Quiet text"), ("link", "Links and headings"),
             ("user", "Your messages"), ("need", "“What I need from you” box"), ("panel", "Panels"),
             ("line", "Borders"), ("code", "Commands and code"), ("ts", "Timestamps"), ("add", "Added lines"),
             ("del", "Removed lines"), ("sel", "Selection"), ("hit", "Search highlights"),
             ("msg", "Your message background"),
             ("ans", "Claude's answers"), ("think", "Thinking"), ("tool", "Tool steps"), ("sys", "System notes"),
             ("err", "Errors"), ("note", "Console notices"), ("done", "Finished lines"))
    out = {
        "theme": {"label": "Theme", "values": {"auto": "Follow the system", "dark": "Dark", "light": "Light",
                                               "soft": "Soft dark", "contrast": "High contrast"}},
        "font": {"label": "Font"},
        "size": {"label": "Text size"},
        "lh": {"label": "Line height", "values": {1.2: "Tight", 1.35: "Normal", 1.5: "Relaxed", 1.7: "Loose"}},
        "density": {"label": "Density", "values": {"compact": "Compact", "normal": "Normal", "roomy": "Roomy"}},
        "width": {"label": "Line width", "values": {"narrow": "Narrow (about 70 characters)", "wide": "Wide",
                                                    "full": "Full window"}},
        "wrap": {"label": "Wrap long lines"},
        "ts": {"label": "Timestamps"},
        "hl": {"label": "Highlight figures and cautions"},
        # the view switches (the console's View menu): not synced, but called the same on every surface
        "level": {"label": "Level", "values": {"minimal": "Minimal", "typical": "Typical", "full": "Full user",
                                               "everything": "Everything"}},
        "show": {"label": "Show", "values": {"full": "Full answers", "narration": "Notes between steps",
                                             "stamps": "Timestamp lines", "calls": "Tool calls",
                                             "progress": "Progress detail", "results": "Tool results",
                                             "decisions": "Allowed lines", "thinking": "Thinking",
                                             "system": "System"}},
    }
    for ident, label in tints:
        out["tint_" + ident] = {"label": label}
    for n, ident in enumerate(("bad", "warn", "good", "4", "5", "6", "7", "8", "9", "10")):
        out["words_" + ident] = {"label": "Highlight list %d" % (n + 1)}
        out["color_" + ident] = {"label": "Highlight list %d colour" % (n + 1)}
    return out


NAMES = _names()


class Refused(ValueError):
    """The patch is not one this store takes. Nothing was written."""


class Unavailable(OSError):
    """The store cannot be read or written."""


def defaults():
    out = {"theme": "auto", "hl": True, "ts": False, "lh": 1.35, "wrap": True}
    for key in SHARED_KEYS:
        out.setdefault(key, "")
    return out


def words_of(text):
    """-> the items of a word list as the renderer reads them: split on commas, trimmed, spaces collapsed."""
    return [w for w in (" ".join(part.split()) for part in text.split(",")) if w]


def _clean_value(key, value):
    """-> the value as stored. Raises Refused."""
    if key == "theme":
        if isinstance(value, str) and value in THEMES:
            return value
    elif key in _BOOLS:
        if isinstance(value, bool):
            return value
    elif key == "lh":
        if isinstance(value, float) and value in LINE_HEIGHTS:
            return value
    elif key.startswith("words_"):
        if isinstance(value, str) and len(value) <= WORDS_CHARS:
            # only spaces separate: str.split would also swallow a newline or a NUL-adjacent control as spacing
            if all(c == " " or c.isprintable() for c in value):
                items = words_of(value)
                joined = ", ".join(items)
                if len(items) <= WORDS_MAX and len(joined) <= WORDS_CHARS and all(WORD.fullmatch(w) for w in items):
                    return joined
    elif isinstance(value, str) and (value == "" or COLOUR.fullmatch(value)):
        return value
    raise Refused("not a value for %s" % key)


def _migrated(key, value):
    """A value from the old console record, normalized as the renderer reads it today; None: keep the default."""
    if key.startswith("words_"):
        if not isinstance(value, str) or len(value) > WORDS_CHARS:
            return None
        items = [w for w in words_of(value) if WORD.fullmatch(w)][:WORDS_MAX]
        while len(", ".join(items)) > WORDS_CHARS:
            items.pop()
        return ", ".join(items)
    try:
        return _clean_value(key, value)
    except Refused:
        return None


def _strict(raw):
    def pairs(items):
        out = dict(items)
        if len(out) != len(items):
            raise ValueError("a name is there twice")
        return out

    def constant(_):
        raise ValueError("not a JSON number")
    return json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)


def _int(value, top=SAFE_INT):
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= top


def _valid(doc):
    if not isinstance(doc, dict) or set(doc) != {"v", "gen", "rev", "krev", "shared"}:
        return False
    if not _int(doc["v"]) or doc["v"] != VERSION or not _int(doc["rev"]):
        return False
    if not isinstance(doc["gen"], str) or not GEN.fullmatch(doc["gen"]):
        return False
    krev, shared = doc["krev"], doc["shared"]
    if not isinstance(krev, dict) or not set(krev) <= set(SHARED_KEYS) or not all(_int(v, doc["rev"]) for v in krev.values()):
        return False
    if not isinstance(shared, dict) or set(shared) != set(SHARED_KEYS):
        return False
    try:
        return all(_clean_value(k, v) == v for k, v in shared.items())
    except Refused:
        return False


def _dir(home):
    return os.path.join(str(home or os.path.expanduser("~")), ".claude", "golden-thread", "ui")


def _read_bytes(path, limit):
    """-> at most limit + 1 bytes, or None when there is no such file. A link or a non-file raises Unavailable."""
    try:
        if os.path.islink(path):
            raise Unavailable("%s is a link" % os.path.basename(path))
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
                     | getattr(os, "O_BINARY", 0))
    except FileNotFoundError:
        return None
    except Unavailable:
        raise
    except OSError as exc:
        raise Unavailable("cannot open %s (%s)" % (os.path.basename(path), type(exc).__name__))
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Unavailable("%s is not a file" % os.path.basename(path))
        out = b""
        while len(out) <= limit:
            chunk = os.read(fd, limit + 1 - len(out))
            if not chunk:
                break
            out += chunk
        return out
    finally:
        os.close(fd)


def _save(folder, doc):
    path = os.path.join(folder, "look.json")
    tmp = "%s.%s.tmp" % (path, secrets.token_hex(6))
    data = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode("utf-8")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
    try:
        try:
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


@contextlib.contextmanager
def _locked(folder):
    os.makedirs(folder, mode=0o700, exist_ok=True)
    fd = os.open(os.path.join(folder, "look.lock"), os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0),
                 0o600)
    try:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX)
        else:
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
        yield
    finally:
        os.close(fd)                                        # closing releases the lock


def _first(folder):
    """The shared values of the console record this Mac already keeps (first run only)."""
    shared = defaults()
    try:
        raw = _read_bytes(os.path.join(folder, "prefs.json"), MAX_PREFS_BYTES)
        record = json.loads(json.loads(raw.decode("utf-8"))[CONSOLE_RECORD]) if raw else {}
        if isinstance(record, dict) and record.get("v") == 1:
            for key in SHARED_KEYS:
                value = _migrated(key, record[key]) if key in record else None
                if value is not None:
                    shared[key] = value
    except (OSError, ValueError, KeyError, TypeError, UnicodeDecodeError, RecursionError):
        pass                                                # no usable record: the defaults
    return shared


def _load(folder, by):
    """Under the lock: -> the valid store, building or rebuilding it when it has to."""
    raw = _read_bytes(os.path.join(folder, "look.json"), MAX_BYTES)
    if raw is not None:
        try:
            doc = _strict(raw.decode("utf-8")) if len(raw) <= MAX_BYTES else None
        except (ValueError, UnicodeDecodeError, RecursionError):
            doc = None
        if doc is not None and _valid(doc):
            return doc
        sys.stderr.write("gt_ui_look: the look store was damaged; rebuilt from the defaults (asked by %s)\n"
                         % re.sub(r"[^A-Za-z0-9:._-]", "?", str(by))[:40])
    doc = {"v": VERSION, "gen": secrets.token_hex(8), "rev": 0, "krev": {},
           "shared": _first(folder) if raw is None else defaults()}
    _save(folder, doc)
    return doc


def _snapshot(doc):
    return {"gen": doc["gen"], "rev": doc["rev"], "shared": dict(doc["shared"])}


def read(home=None):
    folder = _dir(home)
    try:
        with _locked(folder):
            return _snapshot(_load(folder, "read"))
    except Unavailable:
        raise
    except OSError as exc:
        raise Unavailable("the look store is not available (%s)" % type(exc).__name__)


def write(patch, gen, base, by, home=None):
    if not isinstance(patch, dict) or not patch or len(patch) > len(SHARED_KEYS):
        raise Refused("a change is {key: value} over the shared keys")
    if not all(isinstance(k, str) and k in SHARED_KEYS for k in patch):
        raise Refused("a key is not one of the shared look")
    if not isinstance(gen, str) or not GEN.fullmatch(gen) or not _int(base):
        raise Refused("gen is 16 hex characters and base a revision number")
    wanted = {k: _clean_value(k, v) for k, v in patch.items()}       # the whole patch first
    folder = _dir(home)
    try:
        with _locked(folder):
            doc = _load(folder, by)
            out = {"applied": [], "unchanged": [], "stale": []}
            whole = gen != doc["gen"] or base > doc["rev"]
            for key, value in wanted.items():
                if whole or doc["krev"].get(key, 0) > base:
                    out["stale"].append(key)
                elif doc["shared"][key] == value:
                    out["unchanged"].append(key)
                else:
                    out["applied"].append(key)
            if out["applied"]:
                doc["rev"] += 1
                for key in out["applied"]:
                    doc["shared"][key] = wanted[key]
                    doc["krev"][key] = doc["rev"]
                if len(json.dumps(doc)) > MAX_BYTES:
                    raise Refused("the look would be too large")
                _save(folder, doc)
            out.update(gen=doc["gen"], rev=doc["rev"])
            return out
    except Unavailable:
        raise
    except OSError as exc:
        raise Unavailable("the look store is not available (%s)" % type(exc).__name__)
