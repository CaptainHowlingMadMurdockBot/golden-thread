"""gt_workflow_mirrors: read-only copies of workflows installed on another machine (design D8 11.15, W17).

Stores and compares only: it sends nothing and runs nothing. `root` is the workflow folder; a mirror is
root/mirrors/<machine>/<name>.json (folders 0700, files 0400). A mirror is pinned by gtw's run_sha, checked when it is
stored. Its text is untrusted: `load` cleans it (rules R2-R5) for display; a text that is dropped reads as ""."""
import importlib.util
import json
import os
import re
import stat
import tempfile
import time
import unicodedata

MAX_BYTES = 256 * 1024
READ_MAX = 8 * MAX_BYTES          # the stored record escapes non-ASCII text, so it can outgrow the export
MACHINE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
NAME_RE = re.compile(r"(?=.{2,103}\Z)[a-z][a-z0-9]*(?:-[a-z0-9]+)*")     # gtw's NAME_RE and MAX_USER_NAME
SHA_RE = re.compile(r"sha256:[0-9a-f]{64}")
BANNED = {"approvals", "approval", "schedule"}
# A fenced json block of an export note. No line inside starts with ```, so an unclosed fence in the description
# cannot swallow the real block.
NOTE_RE = re.compile(r"^```json\n((?:(?!```).*\n)*)```[ \t]*$", re.M)
# C0 and C1 controls, bidirectional and zero-width characters, lone surrogates (R2; whitespace is folded first)
UNSAFE_RE = re.compile("[\x00-\x1f\x7f-\x9f\u00ad\u061c\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff\ud800-\udfff"
                       "\U000e0000-\U000e007f]")
CAPS = {"id": 80, "op": 120, "label": 48, "summary": 120, "fix": 160, "title": 60, "why": 160}       # R3, by key
_LOADED = {}


def _module(path):
    if path not in _LOADED:
        spec = importlib.util.spec_from_file_location("gt_mirrors_" + os.path.basename(path)[:-3], path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _LOADED[path] = mod
    return _LOADED[path]


def _gtw():
    return _module(os.path.join(os.path.dirname(os.path.abspath(__file__)), "gt_workflow.py"))


def _scrubber():
    """R4: gt_workflow_ui's credential check, or None when it cannot be built (then every text is dropped)."""
    try:
        wf = _gtw()
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gt_workflow_ui.py")
        if not os.path.isfile(path):
            path = wf.find_script("gt_workflow_ui.py", plugin="gt-workflow")
        return _module(path).Scrub(wf)
    except Exception:                              # noqa: BLE001 - fail closed
        return None


def run_sha_of(doc):
    """-> "sha256:..." as gtw pins this workflow, or None: a chain (its pinned copies do not travel) or a document
    that cannot be expanded."""
    try:
        wf = _gtw()
        if wf._any_tile(doc.get("steps")):
            return None
        exp, bad = wf.expand_checked(doc)
        return None if bad else "sha256:" + wf.run_sha(doc, exp)
    except Exception:                              # noqa: BLE001
        return None


def _parts_ok(machine, name):
    return (isinstance(machine, str) and MACHINE_RE.fullmatch(machine) is not None and ".." not in machine
            and isinstance(name, str) and NAME_RE.fullmatch(name) is not None)


def _path(root, machine, name):
    return os.path.join(root, "mirrors", machine, name + ".json")


def _linked(path):
    """Is the mirrors folder, the machine folder or the file itself a symlink?"""
    folder = os.path.dirname(path)
    return any(os.path.islink(p) for p in (os.path.dirname(folder), folder, path))


def _banned(doc):
    """An approval or a schedule at the top level or in any step, nested steps included."""
    todo = [doc]
    while todo:
        d = todo.pop()
        if isinstance(d, list):
            todo.extend(d)
        elif isinstance(d, dict):
            if BANNED.intersection(d):
                return True
            todo.extend(d[k] for k in ("steps", "body", "then", "else", "redesign") if k in d)
    return False


def _text(s, cap, scrub, dropped):
    """One string through R2 (NFC, fold, strip), R4 (credential shape) and R5 (a reference), then R3 (the cap)."""
    s = UNSAFE_RE.sub("", " ".join(unicodedata.normalize("NFC", s).split()))
    if not s:
        return ""
    try:
        hit = "{{" in s or "}}" in s or scrub is None or not scrub.clean(s)
    except Exception:                              # noqa: BLE001 - fail closed
        hit = True
    if hit:
        dropped[0] += 1
        return ""
    return s[:cap] if cap else s


def _clean(v, scrub, dropped, cap=None):
    if isinstance(v, str):
        return _text(v, cap, scrub, dropped)
    if isinstance(v, list):
        return [_clean(x, scrub, dropped, cap) for x in v]
    if isinstance(v, dict):
        out = {}
        for k, x in v.items():
            key = _text(k, CAPS["id"], scrub, dropped)
            if key:                                # a dropped key takes its value with it
                out[key] = _clean(x, scrub, dropped, CAPS.get(key))
        return out
    return v


def check(name, export_text, run_sha):
    """-> (definition, "") when `export_text` (gtw's export note or the workflow as JSON) is the workflow `name` and
    gtw's run_sha for it is `run_sha`; else (None, why)."""
    try:
        if not (isinstance(run_sha, str) and SHA_RE.fullmatch(run_sha)):
            return None, "bad run_sha"
        if len(export_text.encode("utf-8")) > MAX_BYTES:
            return None, "the export is over %d bytes" % MAX_BYTES
        if export_text.lstrip().startswith("{"):
            body = export_text
        else:                                      # the LAST block: gtw's export writes the description before it
            blocks = NOTE_RE.findall(export_text)
            body = blocks[-1] if blocks else export_text
        doc = json.loads(body)
        if not (isinstance(doc, dict) and doc.get("name") == name and isinstance(doc.get("steps"), list)):
            return None, "the export is not a workflow called '%s'" % name
        if _banned(doc):
            return None, "the export holds an approval or a schedule"
        computed = run_sha_of(doc)
        if computed is None:
            return None, "its run_sha cannot be checked here (a chain, or it does not expand)"
        if computed != run_sha:
            return None, "run_sha does not match the export"
        return doc, ""
    except Exception as exc:                       # noqa: BLE001 - hostile input never raises
        return None, "the export cannot be read (%s)" % type(exc).__name__


def store(root, machine, name, export_text, run_sha, source_status="", refresh=False, now=None):
    """-> {"ok": True, "path": p} or {"ok": False, "why": text}. `export_text` is gtw's export note or the workflow
    as JSON; `run_sha` must be the one gtw computes for it."""
    def no(why):
        return {"ok": False, "why": why}
    try:
        if not _parts_ok(machine, name):
            return no("bad machine or workflow name")
        if not isinstance(source_status, str):
            return no("source_status must be text")
        doc, why = check(name, export_text, run_sha)
        if why:
            return no(why)
        path = _path(root, machine, name)
        if _linked(path):
            return no("a mirror path is a symlink")
        if os.path.lexists(path) and not refresh:
            return no("already mirrored; refresh it to replace it")
        folder = os.path.dirname(path)
        for d in (os.path.dirname(folder), folder):
            os.makedirs(d, mode=0o700, exist_ok=True)
            os.chmod(d, 0o700)
        record = {"source_machine": machine, "name": name, "run_sha": run_sha,
                  "pulled_at": int(time.time()) if now is None else now,
                  "source_status": source_status[:200], "definition": doc}
        fd, tmp = tempfile.mkstemp(dir=folder, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                json.dump(record, fh)
            os.chmod(tmp, 0o400)
            if os.name == "nt" and os.path.exists(path):
                os.chmod(path, 0o600)              # Windows will not replace a read-only file
            os.replace(tmp, path)
        finally:
            if os.path.lexists(tmp):
                os.remove(tmp)
        return {"ok": True, "path": path}
    except Exception as exc:                       # noqa: BLE001 - hostile input never raises
        return no("not stored (%s)" % type(exc).__name__)


def record(root, machine, name):
    """-> the mirror record exactly as stored (NOT cleaned: for comparing, never for showing), or None."""
    try:
        if not _parts_ok(machine, name):
            return None
        path = _path(root, machine, name)
        if _linked(path):
            return None
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode) or st.st_size > READ_MAX:
            return None
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        if not (d["source_machine"] == machine and d["name"] == name and SHA_RE.fullmatch(d["run_sha"])
                and isinstance(d["pulled_at"], (int, float)) and isinstance(d["source_status"], str)
                and isinstance(d["definition"], dict)):
            return None
        return {k: d[k] for k in ("source_machine", "name", "run_sha", "pulled_at", "source_status", "definition")}
    except Exception:                              # noqa: BLE001
        return None


def _shown(d, scrub, definition):
    try:
        dropped = [0]
        d["source_status"] = _text(d["source_status"], CAPS["summary"], scrub, dropped)
        if definition:
            d["definition"] = _clean(d["definition"], scrub, dropped)
        else:
            del d["definition"]
        d["dropped"] = dropped[0]
        return d
    except Exception:                              # noqa: BLE001 - e.g. nested too deeply
        return None


def load(root, machine, name):
    """-> the mirror record with its text cleaned and "dropped" (how many texts were removed), or None."""
    d = record(root, machine, name)
    return None if d is None else _shown(d, _scrubber(), True)


def listing(root):
    """-> every readable mirror without its definition, sorted by (machine, name)."""
    found = []
    try:
        scrub = _scrubber()
        base = os.path.join(root, "mirrors")
        for machine in os.listdir(base):
            folder = os.path.join(base, machine)
            for f in os.listdir(folder) if os.path.isdir(folder) else ():
                d = record(root, machine, f[:-5]) if f.endswith(".json") else None
                d = d and _shown(d, scrub, False)
                if d:
                    found.append(d)
    except Exception:                              # noqa: BLE001
        pass
    return sorted(found, key=lambda d: (d["source_machine"], d["name"]))


def drift(root, machine, name, remote_run_sha):
    d = record(root, machine, name)
    if d is None:
        return "missing"
    return "same" if d["run_sha"] == remote_run_sha else "changed"


def _by_id(definition):
    steps = definition.get("steps") if isinstance(definition, dict) else None
    if not isinstance(steps, list):
        return {}
    return {s["id"]: s for s in steps if isinstance(s, dict) and isinstance(s.get("id"), str)}


def step_diff(old_definition, new_definition):
    """-> {"added", "removed", "changed"}: step ids. A change inside a loop or an `if` shows as its top step."""
    old, new = _by_id(old_definition), _by_id(new_definition)
    return {"added": [i for i in new if i not in old], "removed": [i for i in old if i not in new],
            "changed": [i for i in old if i in new and old[i] != new[i]]}


def is_mirror_path(root, path):
    """Does `path`, links resolved, lie under root/mirrors? Letter case is ignored, as gtw does for its own folders."""
    try:
        base = os.path.realpath(os.path.join(root, "mirrors")).lower()
        return os.path.realpath(path).lower().startswith(base + os.sep)
    except Exception:                              # noqa: BLE001
        return False
