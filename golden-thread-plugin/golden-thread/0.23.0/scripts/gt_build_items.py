#!/usr/bin/env python3
"""gt_build_items.py -- the Build page's items: project > version > build > items (gt-console, 0.23.0).

Read only, except `init`. Standard library only.

  gt_build_items.py init --project P --version V --tree TREE --queue QUEUE --name NAME
        writes ~/.claude/golden-thread/builds/<P>/<V>/<NAME>/build.json (project, version, name, tree, queue; never a
        status) and refuses to overwrite one.
  gt_build_items.py list      the same as collect(), as text
  gt_build_items.py json      collect() as one JSON object

collect(home) -> {"schema": 1, "projects": [{"project", "versions": [{"version", "builds": [{..., "counts", "items"}]}]}]}
When any source of a build (build.json, the queue folder or a record in it, the tree, the tasks) "could not be read",
every count of that build is null (never 0) and "counts_why" says which source and why.
=======

Which record decides each status (first match wins, for each named part of an item):
  Waiting on you  an open vault task with [waiting:: user] and [item:: NAME]; the task text is the reason (hidden when
                  ui_vault_view is off or the project folder holds .gt-locked)
  Building        running/*.json titled NAME or chain-NAME
  Queued          queue/*.json titled the same
  Installed       Merged, and the proof commit is included in the installed commit
  Merged          a commit on the tree's HEAD with "DART-Job: NAME.<hex>" (never NAME-t, its tests); the hand.json commit
                  (resolved with git) is on HEAD; a merge commit on HEAD names build/lane-NAME. A lane branch merely
                  existing is no proof.
  In review       the newest held patch has no verdict ("waiting for a review"), or a PASS with no failed merge test for
                  that same patch (gated.json), or a hand.json commit not on HEAD ("waiting for the merge test")
  Stopped         REJECT, a BACKED OUT / CONFLICT line for the gated patch, or a failed / stopped / not-run job
  Not started     anything else (the backlog, backlog-later)
repair.json never decides a status.

Installed commit: the installed gt's MANIFEST.json is hashed as a git blob and the newest commit on HEAD that wrote that
exact file is the installed commit. No match is "cannot tell", never "not installed".

Tries of one item: a trailing number (or -t / -tests) is dropped only when the shorter name is also an item. A merged
part wins unless a later part is open; then the row shows that and says "an earlier part is merged".
"""
import argparse
import datetime
import json
import os
import re
import stat
import subprocess
import sys

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

try:
    import gt_active_data as A                              # the bounded reader and the display cleaner
except Exception:                                           # noqa: BLE001 -- a local copy of both below
    A = None

SCHEMA = 1
OUT_CAP = 512 * 1024
JSON_MAX = 1024 * 1024
JOBS_TAIL = 4 * 1024 * 1024
TEXT_MAX = 1024 * 1024
QUEUE_JSON_MAX = 64 * 1024
MANIFEST_MAX = 4 * 1024 * 1024
MAX_FILES = 2000
GIT_TIMEOUT = 10
PLUGIN_KEY = "golden-thread@golden-thread-plugin"

WAIT, BUILDING, QUEUED, REVIEW, STOPPED, NOT_STARTED, MERGED, INSTALLED = (
    "Waiting on you", "Building", "Queued", "In review", "Stopped", "Not started", "Merged", "Installed")
STATUSES = (WAIT, BUILDING, QUEUED, REVIEW, STOPPED, NOT_STARTED, MERGED, INSTALLED)
OPEN = (WAIT, BUILDING, QUEUED, REVIEW)
ORDER = {s: i for i, s in enumerate(STATUSES)}

SEG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
HEX_RE = re.compile(r"^[0-9a-f]{4,64}$")
DART_RE = re.compile(r"^DART-Job:\s*([A-Za-z0-9][A-Za-z0-9._-]*?)\.([0-9a-f]{4,64})\s*$")
LANE_RE = re.compile(r"build/lane-([A-Za-z0-9][A-Za-z0-9._-]*)")
TESTS_RE = re.compile(r"^(.+?)-(?:t|tests[0-9]*)$")
NUM_RE = re.compile(r"^(.*[^0-9-])-?([0-9]+)$")
MERGE_LOG_RE = re.compile(r"^(BACKED OUT|CONFLICT)\s+([A-Za-z0-9][A-Za-z0-9._-]*):\s*(.*)$")
TASK_RE = re.compile(r"^\s*[-*+]\s+\[ \]\s+(.*)$")
FIELD_RE = re.compile(r"\[([A-Za-z_][A-Za-z0-9_ -]*)::([^\]]*)\]")
FAILED_RESULTS = ("stopped", "failed", "not-run", "not run", "not-built", "error")
OWNER_TASK_RE = re.compile(r"^\s*-\s+\[ \]\s+(.*)$")
OWNER_ITEM_RE = re.compile(r"^[A-Za-z0-9._-]{1,80}$")
FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
OWNER_WORDS_MAX = 120


# --- reading -------------------------------------------------------------------------------------------------------
class Unreadable(Exception):
    pass


def _local_read_file(path, cap, tail=False):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise Unreadable("cannot open (%s)" % (exc.strerror or type(exc).__name__))
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise Unreadable("not a regular file")
        if hasattr(os, "getuid") and st.st_uid != os.getuid():
            raise Unreadable("owned by another user")
        if tail and st.st_size > cap:
            os.lseek(fd, st.st_size - cap, os.SEEK_SET)
        chunks, left = [], cap
        while left > 0:
            b = os.read(fd, min(65536, left))
            if not b:
                break
            chunks.append(b)
            left -= len(b)
        return b"".join(chunks)
    finally:
        os.close(fd)


def read_file(path, cap, tail=False):
    if A is not None:
        try:
            return A.read_file(path, cap, tail)
        except FileNotFoundError:
            raise
        except A.Unreadable as exc:
            raise Unreadable(str(exc))
        except OSError as exc:
            raise Unreadable("cannot read (%s)" % (exc.strerror or type(exc).__name__))
    return _local_read_file(path, cap, tail)


_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069]")


def T(v, cap=200):
    """The one display cleaner (gt_active_data's) for every text served."""
    if not isinstance(v, str):
        v = "" if v is None else str(v)
    if A is not None:
        try:
            return A.T(v, cap)
        except Exception:                                   # noqa: BLE001 -- fall back to the local cleaner
            pass
    v = " ".join(_CTRL.sub(" ", v).split())
    return v if len(v) <= cap else v[:max(0, cap - 3)] + "..."


def bad(why):
    return "could not be read: %s" % why


def load_json(path, cap=JSON_MAX):
    """-> (value, state): state "ok", "absent" or "could not be read: <why>"."""
    try:
        raw = read_file(path, cap + 1)
    except FileNotFoundError:
        return None, "absent"
    except Unreadable as exc:
        return None, bad(exc)
    if len(raw) > cap:
        return None, bad("over %d KB" % (cap // 1024))
    try:
        return json.loads(raw.decode("utf-8")), "ok"
    except (ValueError, UnicodeDecodeError, RecursionError):
        return None, bad("not valid JSON")


def load_text(path, cap=TEXT_MAX):
    try:
        raw = read_file(path, cap + 1)
    except FileNotFoundError:
        return None, "absent"
    except Unreadable as exc:
        return None, bad(exc)
    if len(raw) > cap:
        return None, bad("over %d KB" % (cap // 1024))
    return raw.decode("utf-8", "replace"), "ok"


def list_folder(path):
    """-> (names, state) of a real folder (not a link)."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return [], "absent"
    except OSError as exc:
        return [], bad(exc.strerror or type(exc).__name__)
    if stat.S_ISLNK(st.st_mode):
        return [], bad("the folder is a symbolic link")
    if not stat.S_ISDIR(st.st_mode):
        return [], bad("not a folder")
    try:
        return sorted(os.listdir(path))[:MAX_FILES], "ok"
    except OSError as exc:
        return [], bad(exc.strerror or type(exc).__name__)


# --- git -----------------------------------------------------------------------------------------------------------
def git(home, tree, args, data=None):
    """-> (stdout text, None) or (None, why). A fixed argument list, no optional locks, no file monitor, 10 s."""
    argv = ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false",
            "-C", tree] + list(args)
    env = {"HOME": home, "PATH": os.environ.get("PATH") or "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
           "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C", "GIT_OPTIONAL_LOCKS": "0"}
    try:
        p = subprocess.run(argv, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                           timeout=GIT_TIMEOUT)
    except subprocess.TimeoutExpired:
        return None, "git took over %d seconds" % GIT_TIMEOUT
    except OSError as exc:
        return None, "git could not run (%s)" % (exc.strerror or type(exc).__name__)
    if p.returncode != 0:
        return None, "git %s failed: %s" % (args[0], T(p.stderr.decode("utf-8", "replace"), 160))
    return p.stdout.decode("utf-8", "replace"), None


def real_tree(home, tree):
    """-> (real path, None) or (None, why): a real folder under the home folder."""
    if not isinstance(tree, str) or not os.path.isabs(tree):
        return None, "the tree is not an absolute path"
    if os.path.islink(tree):
        return None, "the tree is a symbolic link"
    real = os.path.realpath(tree)
    if not real.startswith(os.path.realpath(home) + os.sep):
        return None, "the tree is not under the home folder"
    if not os.path.isdir(real):
        return None, "the tree is not a folder"
    return real, None


def is_tests(name):
    return bool(TESTS_RE.match(name))


def read_tree(home, tree, manifest):
    """Everything the tree proves: HEAD's commits, DART-Job names, lane merges, the installed commit."""
    info = {"state": "ok", "head": set(), "dates": {}, "dart": {}, "lanes": {}, "installed": None,
            "installed_set": set(), "installed_why": "", "dart_tests": {}}
    real, why = real_tree(home, tree)
    if real is None:
        info["state"] = bad(why)
        info["installed_why"] = "cannot tell: the tree could not be read"
        return info
    info["real"] = real
    out, err = git(home, real, ["rev-list", "HEAD"])
    if out is None:
        info["state"] = bad(err)
        info["installed_why"] = "cannot tell: the tree could not be read"
        return info
    info["head"] = set(out.split())
    out, err = git(home, real, ["log", "--no-color", "--format=%H%x1f%ci%x1f%B%x1e", "HEAD"])
    if out is None:
        info["state"] = bad(err)
    else:
        for chunk in out.split("\x1e"):
            parts = chunk.strip().split("\x1f", 2)
            if len(parts) < 3:
                continue
            h, date, body = parts[0].strip(), parts[1].strip()[:10], parts[2]
            info["dates"][h] = date
            for line in body.splitlines():
                m = DART_RE.match(line.strip())
                if m:
                    # NAME-t proves only that the tests merged: kept apart, it never proves NAME
                    box = info["dart_tests"] if is_tests(m.group(1)) else info["dart"]
                    box.setdefault(m.group(1), h)
    out, err = git(home, real, ["log", "--merges", "--no-color", "--format=%H%x1f%B%x1e", "HEAD"])
    if out is None:
        info["state"] = bad(err)
    else:
        for chunk in out.split("\x1e"):
            parts = chunk.strip().split("\x1f", 1)
            if len(parts) < 2:
                continue
            for m in LANE_RE.finditer(parts[1]):
                name = m.group(1).rstrip(".")
                info["lanes"].setdefault(name, parts[0].strip())
    # the installed commit
    if isinstance(manifest, str):
        info["installed_why"] = manifest
        return info
    blob, err = git(home, real, ["hash-object", "--stdin"], data=manifest)
    blob = (blob or "").strip()
    if not blob:
        info["installed_why"] = "cannot tell: %s" % (err or "the manifest could not be hashed")
        return info
    out, err = git(home, real, ["log", "--no-color", "--raw", "--no-abbrev", "--no-renames", "--format=%x1e%H", "HEAD"])
    if out is None:
        info["installed_why"] = "cannot tell: %s" % err
        return info
    found = None
    for chunk in out.split("\x1e"):
        lines = chunk.strip().splitlines()
        if not lines:
            continue
        for ln in lines[1:]:
            if not ln.startswith(":"):
                continue
            meta, _, path = ln.partition("\t")
            f = meta.split()
            if len(f) >= 4 and f[3] == blob and path.strip().endswith("MANIFEST.json"):
                found = lines[0].strip()
                break
        if found:
            break
    if not found:
        info["installed_why"] = "cannot tell: no commit in the tree holds the installed MANIFEST.json"
        return info
    out, err = git(home, real, ["rev-list", found])
    if out is None:
        info["installed_why"] = "cannot tell: %s" % err
        return info
    info["installed"] = found
    info["installed_set"] = set(out.split())
    return info


def resolve(home, info, cid):
    """A hand.json commit id (maybe short) -> full id or None."""
    if not isinstance(cid, str) or not HEX_RE.match(cid.lower()) or "real" not in info:
        return None
    out, _err = git(home, info["real"], ["rev-parse", "--verify", "--quiet", cid.lower() + "^{commit}"])
    out = (out or "").strip()
    return out if HEX_RE.match(out) else None


# --- the installed gt and the vault ---------------------------------------------------------------------------------
def installed_manifest(home):
    """-> manifest bytes, or a "cannot tell: <why>" text."""
    reg, s1 = load_json(os.path.join(home, ".claude", "plugins", "installed_plugins.json"))
    sett, s2 = load_json(os.path.join(home, ".claude", "settings.json"))
    if not isinstance(reg, dict) or not isinstance(sett, dict):
        return "cannot tell: the plugin records are %s" % (s1 if s1 != "ok" else s2)
    plugins = reg.get("plugins") if isinstance(reg.get("plugins"), dict) else {}
    ent = plugins.get(PLUGIN_KEY)
    en = sett.get("enabledPlugins") if isinstance(sett.get("enabledPlugins"), dict) else {}
    if not (isinstance(ent, list) and ent and isinstance(ent[0], dict) and en.get(PLUGIN_KEY) is True):
        return "cannot tell: golden-thread is not installed and enabled"
    p = ent[0].get("installPath")
    if not isinstance(p, str) or not os.path.isabs(p):
        return "cannot tell: the install path is not recorded"
    try:
        raw = read_file(os.path.join(p, "MANIFEST.json"), MANIFEST_MAX + 1)
    except FileNotFoundError:
        return "cannot tell: the installed MANIFEST.json is absent"
    except Unreadable as exc:
        return "cannot tell: the installed MANIFEST.json %s" % bad(exc)
    if len(raw) > MANIFEST_MAX:
        return "cannot tell: the installed MANIFEST.json is too large"
    return raw


def vault_settings(home):
    """-> (vault path or None, show vault text?) as gt_active_data reads ui_vault_view."""
    cfg, _ = load_json(os.path.join(home, ".claude", "vault-config.json"), 256 * 1024)
    if not isinstance(cfg, dict):
        return None, False
    v = cfg.get("vault_path")
    vault = v if isinstance(v, str) and os.path.isabs(v) else None
    view = cfg.get("ui_vault_view")
    show = view == "on" if view is not None else "ui_vault_view" not in cfg
    return vault, show


def read_tasks(vault, project):
    """-> ({item: task text}, state) of the open tasks waiting on the user."""
    if not vault:
        return {}, "absent"
    text, state = load_text(os.path.join(vault, "Projects", project, "Tasks.md"))
    if text is None:
        return {}, state
    tasks = {}
    for line in text.splitlines():
        m = TASK_RE.match(line)
        if not m:
            continue
        body = m.group(1)
        fields = {}
        for k, v in FIELD_RE.findall(body):
            fields.setdefault(k.strip().lower(), v.strip())
        if fields.get("waiting", "").lower() != "user":
            continue
        item = fields.get("item", "")
        if not NAME_RE.match(item):
            continue
        tasks.setdefault(item, " ".join(FIELD_RE.sub(" ", body).split()))
    return tasks, "ok"


def owner_waits(text):
    """README text -> {item name: task words} for open "- [ ]" tasks with [waiting:: user] and [item:: NAME].

    Lines inside a fenced code block are skipped (a fence closes only on the same marker, at least as long).
    The first line wins for a repeated NAME. Pure: it reads nothing and writes nothing."""
    result = {}
    if not isinstance(text, str):
        return result
    fence = None                                            # (marker char, length) while inside a fence
    for line in text.splitlines():
        m = FENCE_RE.match(line)
        if fence is not None:
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= fence[1] and not m.group(2).strip():
                fence = None
            continue
        if m and not (m.group(1)[0] == "`" and "`" in m.group(2)):
            fence = (m.group(1)[0], len(m.group(1)))
            continue
        t = OWNER_TASK_RE.match(line)
        if not t:
            continue
        body = t.group(1)
        fields = {}
        for k, v in FIELD_RE.findall(body):
            fields.setdefault(k.strip().lower(), v.strip())
        if fields.get("waiting", "").lower() != "user":
            continue
        item = fields.get("item", "")
        if not OWNER_ITEM_RE.match(item) or item in result:
            continue
        words = " ".join(_CTRL.sub(" ", FIELD_RE.sub(" ", body)).split())
        result[item] = words[:OWNER_WORDS_MAX]
    return result


def project_locked(vault, project):
    return bool(vault) and os.path.lexists(os.path.join(vault, "Projects", project, ".gt-locked"))


# --- the queue folder ----------------------------------------------------------------------------------------------
def read_queue(q):
    src, d = {}, {}
    _names, src["queue folder"] = list_folder(q)
    for folder, key in (("backlog", "backlog"), ("backlog-later", "later")):
        names, src[folder] = list_folder(os.path.join(q, folder))
        d[key] = set(n[:-3] for n in names if n.endswith(".md") and NAME_RE.match(n[:-3]))
    for folder in ("running", "queue"):
        names, state = list_folder(os.path.join(q, folder))
        titles, problems = set(), 0
        for n in names:
            if not n.endswith(".json"):
                continue
            rec, s = load_json(os.path.join(q, folder, n), QUEUE_JSON_MAX)
            if not isinstance(rec, dict):
                problems += 1
                continue
            t = rec.get("title")
            if isinstance(t, str) and NAME_RE.match(t):
                titles.add(t)
        if state == "ok" and problems:
            state = bad("%d job file(s)" % problems)
        src[folder], d[folder] = state, titles
    # jobs.jsonl
    jobs, skipped = {}, 0
    try:
        raw = read_file(os.path.join(q, "jobs.jsonl"), JOBS_TAIL, tail=True)
        src["jobs"] = "ok"
    except FileNotFoundError:
        raw, src["jobs"] = b"", "absent"
    except Unreadable as exc:
        raw, src["jobs"] = b"", bad(exc)
    lines = raw.split(b"\n")
    if len(raw) >= JOBS_TAIL and lines:
        lines = lines[1:]
    for i, ln in enumerate(lines):
        if not ln.strip():
            continue
        try:
            row = json.loads(ln.decode("utf-8"))
        except (ValueError, UnicodeDecodeError, RecursionError):
            skipped += 1
            continue
        name = row.get("name") if isinstance(row, dict) else None
        if not isinstance(name, str):
            skipped += 1
            continue
        part = name[4:] if name.startswith("row-") else name
        if not NAME_RE.match(part):
            skipped += 1
            continue
        at = row.get("at") if isinstance(row.get("at"), str) else ""
        result = row.get("result") if isinstance(row.get("result"), str) else ""
        patch = row.get("patch") if isinstance(row.get("patch"), str) else ""
        jobs.setdefault(part, []).append((at, i, {"result": result, "patch": patch, "at": at}))
    if skipped and src["jobs"] == "ok":
        src["jobs"] = "ok (%d line(s) could not be read)" % skipped
    d["jobs"] = {p: [r for _a, _i, r in sorted(v, key=lambda x: (x[0], x[1]))] for p, v in jobs.items()}
    for fname, key in (("verdicts.json", "verdicts"), ("gated.json", "gated"), ("hand.json", "hand")):
        v, src[key] = load_json(os.path.join(q, fname))
        if v is not None and not isinstance(v, dict):
            v, src[key] = None, bad("not a JSON object")
        d[key] = v or {}
    text, src["merge log"] = load_text(os.path.join(q, "merge.log"))
    fails = {}
    for line in (text or "").splitlines():
        m = MERGE_LOG_RE.match(line.strip())
        if m:
            fails[m.group(2)] = "%s: %s" % (m.group(1).lower(), m.group(3).strip())
    d["merge_fails"] = fails
    return d, src


# --- one build -----------------------------------------------------------------------------------------------------
def part_status(p, d, info, hand, tasks, show_text, tests=False):
    """-> {"status", "why", "proof"?, "date"?} of one named part.

    tests: the part is the tests job of another item. Its own "DART-Job: NAME-t" commit then proves the part merged,
    and a merged tests part is marked "tests_only": it never makes its item merged."""
    if p in tasks:
        why = tasks[p] if show_text else "a vault task waits on you (its text is not shown)"
        return {"status": WAIT, "why": T(why, 300)}
    if p in d["running"] or "chain-" + p in d["running"]:
        return {"status": BUILDING, "why": "building now"}
    if p in d["queue"] or "chain-" + p in d["queue"]:
        return {"status": QUEUED, "why": "in the queue"}
    proof = commit = None
    if p in info["dart"]:
        commit = info["dart"][p]
        proof = "DART-Job commit %s" % commit[:8]
    elif tests and p in info.get("dart_tests", {}):
        commit = info["dart_tests"][p]
        proof = "DART-Job commit %s (tests)" % commit[:8]
    elif p in hand and hand[p]["in_tree"]:
        commit = hand[p]["full"]
        proof = "hand commit %s" % commit[:8]
    elif p in info["lanes"]:
        commit = info["lanes"][p]
        proof = "merge of build/lane-%s (%s)" % (p, commit[:8])
    if proof:
        row = {"status": MERGED, "proof": T(proof, 120), "date": info["dates"].get(commit, "")}
        if tests:
            row["tests_only"] = True
        if info["installed"] and commit in info["installed_set"]:
            row["status"] = INSTALLED
            row["proof"] = T("%s, in the installed commit %s" % (proof, info["installed"][:8]), 160)
        return row
    review = stop = None
    rows = d["jobs"].get(p, [])
    held = [r for r in rows if r["result"].lower().startswith("held") and r["patch"]]
    if held:
        patch = held[-1]["patch"]
        v = d["verdicts"].get(patch)
        verdict = str(v.get("verdict", "")).upper() if isinstance(v, dict) else ""
        vwhy = v.get("why") if isinstance(v, dict) and isinstance(v.get("why"), str) else ""
        if verdict == "REJECT":
            stop = "rejected in review: %s" % vwhy
        elif verdict == "PASS":
            fail = d["merge_fails"].get(p)
            if fail and d["gated"].get(p) == patch:
                stop = fail
            else:
                review = "passed review, waiting for the merge test"
        else:
            review = "waiting for a review"
    if review is None and stop is None and rows:
        res = rows[-1]["result"]
        if res.lower().startswith(FAILED_RESULTS):
            stop = "the job %s" % res
    if review is None and p in hand and not hand[p]["in_tree"]:
        review = "waiting for the merge test (the hand commit is not in the tree)"
    if review:
        return {"status": REVIEW, "why": T(review, 300)}
    if stop:
        return {"status": STOPPED, "why": T(stop, 300)}
    if p in d["backlog"]:
        return {"status": NOT_STARTED, "why": "in the backlog, no job recorded"}
    if p in d["later"]:
        return {"status": NOT_STARTED, "why": "in backlog-later, no job recorded"}
    return {"status": NOT_STARTED, "why": "no record decides it"}


def group_key(n, names):
    """-> (item name, order) for one part: a trailing number or test suffix joins only an existing item."""
    base, tests = n, 0
    m = TESTS_RE.match(n)
    if m:
        b = m.group(1)
        mb = NUM_RE.match(b)
        if b in names or (mb and mb.group(1) in names):
            base, tests = b, 1                              # the tests of a build, or of a numbered try of one
    m = NUM_RE.match(base)
    if m and m.group(1) in names:
        return m.group(1), (int(m.group(2)), tests)
    if tests and base in names:
        return base, (0, 1)
    return n, (0, 0)


def combine(name, parts):
    """parts: [(order, part name, status dict)] -> the item's row."""
    parts.sort(key=lambda x: (x[0], x[1]))
    sts = [s for _o, _n, s in parts]
    tries = [{"name": T(n, 80), "status": s["status"]} for _o, n, s in parts]
    merged = [i for i, s in enumerate(sts) if s["status"] in (MERGED, INSTALLED) and not s.get("tests_only")]
    if merged:
        k = merged[-1]
        later = [j for j in range(k + 1, len(sts)) if sts[j]["status"] in OPEN]
        if later:
            s = sts[later[-1]]
            return {"name": T(name, 80), "status": s["status"], "why": T(s["why"] + "; an earlier part is merged", 360),
                    "tries": tries}
        s = sts[k]
        return {"name": T(name, 80), "status": s["status"], "date": s.get("date", ""), "tries": tries,
                "proof": s.get("proof", "")}
    real = [s for s in sts if not s.get("tests_only")]      # merged tests alone never decide the item
    if not real:
        return {"name": T(name, 80), "status": NOT_STARTED, "why": "only its tests are merged", "tries": tries}
    pick = [s for s in real if s["status"] != NOT_STARTED]
    s = pick[-1] if pick else real[-1]
    return {"name": T(name, 80), "status": s["status"], "why": s.get("why", ""), "tries": tries}


def build_one(home, meta, manifest, vault, show_vault, task_cache):
    project, version, name = meta["project"], meta["version"], meta["name"]
    out = {"name": T(name, 64), "tree": T(meta.get("tree"), 300), "queue": T(meta.get("queue"), 300),
           "counts": {s: 0 for s in STATUSES}, "items": [], "items_dropped": 0}
    q = meta.get("queue")
    if not isinstance(q, str) or not os.path.isabs(q) or os.path.islink(q) or not os.path.isdir(q):
        d = {"backlog": set(), "later": set(), "running": set(), "queue": set(), "jobs": {}, "verdicts": {},
             "gated": {}, "hand": {}, "merge_fails": {}}
        src = {"queue folder": bad("not a real folder")}
    else:
        d, src = read_queue(q)
    info = read_tree(home, meta.get("tree"), manifest)
    src["tree"] = info["state"]
    if project not in task_cache:
        task_cache[project] = read_tasks(vault, project)
    tasks, src["tasks"] = task_cache[project]
    show_text = show_vault and not project_locked(vault, project)
    hand = {}
    for n, rec in d["hand"].items():
        if not (isinstance(n, str) and NAME_RE.match(n) and isinstance(rec, dict)):
            continue
        full = resolve(home, info, rec.get("commit"))
        hand[n] = {"full": full, "in_tree": bool(full) and full in info["head"]}
    names = set(d["backlog"]) | d["later"] | set(d["jobs"]) | set(hand)
    for t in d["running"] | d["queue"]:
        names.add(t[6:] if t.startswith("chain-") and NAME_RE.match(t[6:]) else t)
    groups = {}
    for p in names:
        g, order = group_key(p, names)
        tests = g != p and order[1] == 1
        groups.setdefault(g, []).append((order, p, part_status(p, d, info, hand, tasks, show_text, tests)))
    items = [combine(g, parts) for g, parts in groups.items()]
    items.sort(key=lambda r: (ORDER.get(r["status"], 99), r["name"]))
    if show_text and vault:
        # the README is read only when the vault text may be shown; nothing about it goes into "sources"
        key = ("readme", project)
        if key not in task_cache:
            readme, _state = load_text(os.path.join(vault, "Projects", project, "README.md"))
            task_cache[key] = owner_waits(readme) if readme is not None else {}
        waits = task_cache[key]
        for r in items:
            if r["name"] in waits and r["status"] not in (MERGED, INSTALLED):
                r["waiting_owner"] = waits[r["name"]]
    unread = sorted(k for k, v in src.items() if isinstance(v, str) and v.startswith("could not be read"))
    if unread:
        # a source that could not be read never gives a zero count: every count is unknown (null)
        out["counts"] = {s: None for s in STATUSES}
        out["counts_why"] = T("; ".join("%s %s" % (k, src[k]) for k in unread), 300)
    else:
        for r in items:
            out["counts"][r["status"]] = out["counts"].get(r["status"], 0) + 1
    out["items"] = items
    if info["installed"]:
        out["installed"] = {"state": "found", "commit": info["installed"][:8],
                            "date": info["dates"].get(info["installed"], "")}
    else:
        out["installed"] = {"state": "cannot tell", "why": T(info["installed_why"] or "cannot tell", 200)}
    out["sources"] = {k: T(v, 200) for k, v in sorted(src.items())}
    return out


def find_builds(home):
    """-> [(meta or None, state, project, version, name)] for every build.json under the builds folder."""
    root = os.path.join(home, ".claude", "golden-thread", "builds")
    found = []
    projects, _ = list_folder(root)
    for p in projects:
        if not SEG_RE.match(p):
            continue
        versions, _ = list_folder(os.path.join(root, p))
        for v in versions:
            if not SEG_RE.match(v):
                continue
            names, _ = list_folder(os.path.join(root, p, v))
            for n in names:
                if not SEG_RE.match(n):
                    continue
                doc, state = load_json(os.path.join(root, p, v, n, "build.json"), 64 * 1024)
                if state == "absent":
                    continue
                if isinstance(doc, dict) and doc.get("project") == p and doc.get("version") == v:
                    found.append((doc, "ok", p, v, n))
                else:
                    found.append((None, state if state != "ok" else bad("does not match its folder"), p, v, n))
    return found


def _size(doc):
    return len(json.dumps(doc, ensure_ascii=False, sort_keys=True).encode("utf-8"))


def fit(doc, cap=OUT_CAP):
    """Keep the reply under cap: drop rows from the end of the biggest build (merged rows sort last). Counts stay."""
    while _size(doc) > cap:
        builds = [b for p in doc["projects"] for v in p["versions"] for b in v["builds"] if b.get("items")]
        if not builds:
            break
        b = max(builds, key=lambda x: len(x["items"]))
        n = max(1, len(b["items"]) // 10)
        del b["items"][-n:]
        b["items_dropped"] = b.get("items_dropped", 0) + n
        doc["trimmed"] = True
    return doc


def collect(home):
    home = os.path.realpath(home)
    manifest = installed_manifest(home)
    vault, show_vault = vault_settings(home)
    tree = {}
    task_cache = {}
    for meta, state, p, v, n in find_builds(home):
        if meta is None:
            b = {"name": T(n, 64), "counts": {s: None for s in STATUSES}, "items": [], "items_dropped": 0,
                 "counts_why": T("build.json %s" % state, 300), "sources": {"build.json": T(state, 200)}}
        else:
            meta = dict(meta)
            meta["name"] = n
            b = build_one(home, meta, manifest, vault, show_vault, task_cache)
        tree.setdefault(p, {}).setdefault(v, []).append(b)
    projects = []
    for p in sorted(tree):
        versions = [{"version": v, "builds": sorted(tree[p][v], key=lambda b: b["name"])} for v in sorted(tree[p])]
        projects.append({"project": p, "versions": versions})
    return fit({"schema": SCHEMA, "page": "build", "projects": projects, "trimmed": False})


# --- the command line ----------------------------------------------------------------------------------------------
def init(home, a):
    home = os.path.realpath(home)
    for label, v in (("project", a.project), ("version", a.version), ("name", a.name)):
        if not SEG_RE.match(v or ""):
            sys.stderr.write("init: the %s %r is not a plain name\n" % (label, v))
            return 2
    tree, why = real_tree(home, a.tree)
    if tree is None:
        sys.stderr.write("init: %s\n" % why)
        return 2
    if not os.path.isabs(a.queue) or os.path.islink(a.queue) or not os.path.isdir(a.queue):
        sys.stderr.write("init: the queue folder is not a real folder\n")
        return 2
    folder = os.path.join(home, ".claude", "golden-thread", "builds", a.project, a.version, a.name)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    path = os.path.join(folder, "build.json")
    doc = {"project": a.project, "version": a.version, "name": a.name, "tree": tree,
           "queue": os.path.realpath(a.queue),
           "created": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags, 0o600)
    except FileExistsError:
        sys.stderr.write("init: %s already exists; it is not overwritten\n" % path)
        return 1
    with os.fdopen(fd, "wb") as fh:
        fh.write((json.dumps(doc, sort_keys=True, indent=2) + "\n").encode("utf-8"))
    sys.stdout.write("wrote %s\n" % path)
    return 0


def listing(doc):
    out = []
    for p in doc["projects"]:
        out.append(p["project"])
        for v in p["versions"]:
            out.append("  " + v["version"])
            for b in v["builds"]:
                out.append("    build %s  (tree %s, queue %s)" % (b["name"], b.get("tree", ""), b.get("queue", "")))
                inst = b.get("installed") or {}
                if inst:
                    out.append("      installed: %s" % (inst.get("commit") or inst.get("why", "")))
                counts = b.get("counts") or {}
                if not counts or any(v is None for v in counts.values()):
                    out.append("      counts: unknown (%s)" % (b.get("counts_why") or "could not be read"))
                else:
                    out.append("      " + ", ".join("%s %d" % (s, counts.get(s, 0)) for s in STATUSES))
                for it in b["items"]:
                    extra = it.get("why") or it.get("proof") or ""
                    out.append("      %-24s %-15s %s" % (it["name"], it["status"], extra))
                if b.get("items_dropped"):
                    out.append("      (%d more rows not shown)" % b["items_dropped"])
                for k, s in sorted((b.get("sources") or {}).items()):
                    if s not in ("ok", "absent") and not s.startswith("ok "):
                        out.append("      %s: %s" % (k, s))
    return "\n".join(out) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="The Build page's items: project > version > build > items.")
    sub = ap.add_subparsers(dest="cmd")
    pi = sub.add_parser("init", help="write a build.json (refuses to overwrite one)")
    for opt in ("--project", "--version", "--tree", "--queue", "--name"):
        pi.add_argument(opt, required=True)
    sub.add_parser("list", help="print every project, version, build and item")
    sub.add_parser("json", help="print collect() as JSON")
    a = ap.parse_args(argv)
    home = os.environ.get("HOME") or os.path.expanduser("~")
    if a.cmd == "init":
        return init(home, a)
    if a.cmd == "list":
        sys.stdout.write(listing(collect(home)))
        return 0
    if a.cmd == "json":
        sys.stdout.write(json.dumps(collect(home), ensure_ascii=False, sort_keys=True) + "\n")
        return 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
