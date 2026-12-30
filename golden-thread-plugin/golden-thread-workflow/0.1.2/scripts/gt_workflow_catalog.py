#!/usr/bin/env python3
"""gt_workflow_catalog.py -- what this machine can do, as one advisory catalog (gt 0.23.0, design 27 D8).

    gt_workflow_catalog.py refresh  [--source S] [--force] [--unattended] [--json]   exit 0 | 6 a source failed | 2 refused
    gt_workflow_catalog.py show     [CONN [OP]] [--zone Z] [--json]                   read
    gt_workflow_catalog.py search   WORDS... [--kind K] [--tier T] [--json]           read
    gt_workflow_catalog.py suggest  [GOAL] [--limit 25] [--json]                      read
    gt_workflow_catalog.py plan     FILE [--online] [--json]                          read; exit 3 on problems
    gt_workflow_catalog.py allow    CONN [--zone Z] [--revoke]                        asks a person at a terminal
    gt_workflow_catalog.py affected [--json]                                          read

WHAT IT IS. `refresh` gathers every source into one file (~/.claude/golden-thread/workflow/catalog/catalog.json):
LOTR connections and their operations in every zone (`lotr ops CONN`, read-only), gt tools (tagged read or change),
the workflow format, farm classes (stored calibration only, never probed), agents, skills, sections, triggers,
schedules and vault project names. The sources are scripts; no model is used here. `suggest` ranks the possible
workflows that gt_workflow_compose.py built from it, `search` ranks the entries, `plan` checks a draft against it
(C1-C11) BEFORE it is saved.

WHAT IT IS NOT. An authority. gt_workflow.py and the gateway never read it. It grants, approves, schedules and
runs nothing, and holds no secret. A tampered catalog that calls a consent op "read" cannot make one run: the
gateway classifies every call again (wrong_tool). A deleted catalog leaves the page on its fallback palette.

WHAT IT NEVER DOES. It calls only `lotr find`, `lotr ops`, `lotr pull --no-probe`, `lotr status` (no check),
`gt_settings.py get farm_first`, `gt_schedule.py list` and (interactive only) `gt_farm_send.py ladder-table`. It
never calls read, write, consent or describe; never probes an engine; opens no file that can hold a secret
(registry.json, ~/.claude.json, ~/.claude/settings.json, token files, key stores) and no run output; reads agent
and skill FILE NAMES, never their bodies. Every string it keeps passed the sanitiser (R1-R10, below); every
subprocess has a 4 MiB output cap and a timeout; a source that fails keeps its last good section.

OFFERING (4.4). After the first refresh, READS are offered on every unflagged connection with no question. Write
and consent ops, and every op of a flagged connection (its scan found instructions, or was not run), are held. An
interactive refresh ends with ONE question covering everything held; `allow CONN` covers one connection from the
cached ops, with no network. Both ask `present()`, imported from gt_workflow.py in this script's own folder only.
`allowed.json` is unsigned on purpose: it decides only what the picker offers.

Files (folder 0700, files 0600, written atomically, 8 MiB cap, sha checked): catalog.json, allowed.json,
history.jsonl (last 500 lines), describer-cache.json, .lock (flock; a second holder waits 60 s, then exits 2).

Exit codes: 0 ok (including `partial` and an unreachable hub) | 2 refused (tripped, a refresh is running, no terminal)
| 3 plan found problems | 6 a source failed in another way (the catalog cannot be written, LOTR answered malformed
JSON, the lock cannot be taken). Under --unattended a LOTR call that times out is an unreachable hub (exit 0, the last
good data stays); interactively it is a failed source (exit 6). The 300 s budget covers the describer too.

Stdlib only; Python 3.9 or later.
"""
import argparse
import copy
import datetime
import difflib
import hashlib
import importlib.util
import json
import math
import os
import re
import subprocess
import stat
import sys
import tempfile
import threading
import time
import unicodedata
from collections import Counter

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
VERSION = "0.1.0"
GENERATOR = "gt_workflow_catalog.py " + VERSION
SCHEMA = 1
OK, REFUSED, PROBLEMS, FAILED_SOURCE = 0, 2, 3, 6

OUT_CAP = 4 * 1024 * 1024            # a subprocess's output, bytes
CATALOG_CAP = 8 * 1024 * 1024        # the catalog file
MAX_CONNECTIONS = 100                # across zones (R6)
MAX_OPS = 200                        # per connection (R6)
BUDGET_SECONDS = 300                 # --unattended wall clock
LOCK_WAIT = 60
GONE_DAYS = 14
HISTORY_KEEP = 500
HISTORY_NAMES = 20
TTL_HOURS = {"connections": 24, "ops": 24, "farm": 6, "claude_mcp": 24, "vault": 24}
TIMEOUTS = {"find": 20, "ops": 30, "pull": 30, "schedule": 10, "ladder": 10, "settings": 10}

CAPS = {"id": 80, "op": 120, "label": 48, "summary": 120, "fix": 160, "title": 60, "why": 160}

ZONE_MODES = ("local", "client", "hub")      # what a gateway may call a zone; any other word reads as unknown
NAME_OK = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
ZONE_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
LABEL_RE = re.compile(r"^[A-Za-z0-9 ,'()-]{1,48}$")
ENUM_OK = re.compile(r"^[A-Za-z0-9 _.:/-]{1,40}$")
ARGV_FLAGS = ("--all", "--no-probe")          # the only options this script ever places after a verb
PULL_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,48}$")
CLASS_RE = re.compile(r"^[a-z][a-z-]{0,30}$")
VERBS = {"read": ("Read", "List", "Search", "Show", "Find", "Check", "Get"),
         "write": ("Create", "Add", "Change", "Update", "Move", "Set", "Assign", "Comment"),
         "consent": ("Send", "Delete", "Merge", "Remove", "Close", "Publish")}
# agents a catalog never offers: gt pipeline stages and LOTR writers (4.4 of the design)
AGENT_EXCLUDE_EXACT = ("gt:classify", "gt:draft", "gt:extract", "gt:generalize", "gt:place", "gt:reconcile",
                       "gt:verify", "gt-lotr:writer", "gt-lotr:gateway")
# a fixed effect table for gt scripts, used only while gt_workflow.py carries no `effect` of its own (W5(a));
# a script missing from both counts as `change` (fails closed)
EFFECT_FALLBACK = {
    "gt_task.py": {"add": "change", "*": "read"},
    "gt_handoff_status.py": {"mark": "change", "*": "read"},
    "gt_write_queue.py": "change",
    "gt_broker.py": {"drain": "change", "*": "read"},
    "gt_review_loop.py": "change",
    "gt_workflow_catalog.py": "local-state",
    "gt_doctor.py": "read", "gt_lint.py": "read", "gt_scan.py": "read", "gt_check.py": "read",
    "gt_allin.py": "read", "gt_handoff.py": "read", "gt_close.py": "read",
}
# the read-only allowlist P5 builds from (compose.py imports it)
P5_ALLOWLIST = (("gt_doctor.py", ()), ("gt_lint.py", ()), ("gt_lint.py", ("--runbooks",)), ("gt_scan.py", ()),
                ("gt_check.py", ("list",)), ("gt_check.py", ("run",)), ("gt_allin.py", ()),
                ("gt_handoff_status.py", ("list",)), ("gt_handoff_status.py", ("items",)),
                ("gt_close.py", ("project",)), ("gt_task.py", ("list",)), ("gt_task.py", ("count",)))


class Refused(Exception):
    """A refusal with a plain message (exit 2)."""


class SourceFailed(Exception):
    """A source failed in a way that is not 'unreachable' (exit 6)."""


# ----------------------------------------------------------------------------------------------
# The sibling modules, loaded from THIS folder only (the D7 M10 rule: nothing in the environment or a
# plugin cache can replace the code that decides "a person is here")
# ----------------------------------------------------------------------------------------------

_MODS = {}


def _own(name):
    """The module `name` from this script's own folder, or Refused when `name` resolves anywhere else."""
    mod = sys.modules.get(name)
    if mod is not None:
        if os.path.dirname(os.path.abspath(getattr(mod, "__file__", "") or "")) != HERE:
            raise Refused("%s resolves outside this script's folder (%s); refusing to use it"
                          % (name, getattr(mod, "__file__", "?")))
        return mod
    path = os.path.join(HERE, name + ".py")
    if not os.path.isfile(path):
        return None
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    try:
        spec.loader.exec_module(mod)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return mod


def gtw():
    """gt_workflow.py from this folder (its present(), validator, tables and paths)."""
    if "gtw" not in _MODS:
        mod = _own("gt_workflow")
        if mod is None:
            raise Refused("gt_workflow.py is not beside this script")
        _MODS["gtw"] = mod
    return _MODS["gtw"]


def flat_steps_of(g, doc):
    """-> the one expansion of a workflow (slice 2b-1: through expand_checked, so a workflow step's callee is read by
    the engine's own hook). Raises when it cannot be expanded; every caller falls back as it did before."""
    exp, bad = g.expand_checked(doc)
    if bad:
        raise ValueError(bad)
    return exp


def gwu():
    """gt_workflow_ui.py from this folder (its Scrub), or None."""
    if "gwu" not in _MODS:
        try:
            _MODS["gwu"] = _own("gt_workflow_ui")
        except Refused:
            raise
        except Exception:                                            # noqa: BLE001 -- no scrub means fail closed
            _MODS["gwu"] = None
    return _MODS["gwu"]


def compose():
    """gt_workflow_compose.py from this folder, or None while it is not installed."""
    if "compose" not in _MODS:
        _MODS["compose"] = _own("gt_workflow_compose")
    return _MODS["compose"]


def reset_modules():
    _MODS.clear()


# ----------------------------------------------------------------------------------------------
# Time, paths, files
# ----------------------------------------------------------------------------------------------

def now():
    """Now, UTC. GT_CATALOG_NOW (an ISO time) pins it for tests."""
    env = os.environ.get("GT_CATALOG_NOW")
    if env:
        try:
            return datetime.datetime.strptime(env, "%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            pass
    return datetime.datetime.utcnow().replace(microsecond=0)


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(text):
    try:
        return datetime.datetime.strptime(str(text), "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None


def age_hours(text, ref=None):
    t = parse_iso(text)
    if t is None:
        return 1e9
    return ((ref or now()) - t).total_seconds() / 3600.0


def catalog_dir():
    return os.path.join(gtw().home_dir(), "catalog")


def path_of(name):
    return os.path.join(catalog_dir(), name)


def canon(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha_of(obj):
    return hashlib.sha256(canon(obj).encode("utf-8")).hexdigest()


def ensure_dir():
    d = catalog_dir()
    os.makedirs(d, mode=0o700, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    return d


def write_private(path, text):
    """Atomic, 0600 (mkstemp), in the 0700 catalog folder."""
    ensure_dir()
    fd, tmp = tempfile.mkstemp(prefix=".cat-", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_json_capped(path, cap=CATALOG_CAP):
    """-> the JSON in the regular file at `path`, or None. Never blocks and never reads more than cap + 1 bytes: a
    link, a FIFO or a device, an oversized file and anything that is not UTF-8 JSON read as missing."""
    if os.path.islink(path):
        return None
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):     # before fdopen, which would fail on a folder and keep fd open
            return None
        with os.fdopen(fd, "rb", closefd=False) as fh:
            data = fh.read(cap + 1)
        return None if len(data) > cap else json.loads(data.decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError, RecursionError):
        return None
    finally:
        os.close(fd)


def load_catalog(path=None):
    """The catalog, or None when it is missing, too big, not JSON, of another schema or its sha does not match
    (a corrupt file reads as missing; the sha catches corruption, not forgery)."""
    doc = read_json_capped(path or path_of("catalog.json"))
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        return None
    want = doc.get("sha256")
    body = {k: v for k, v in doc.items() if k != "sha256"}
    if not isinstance(want, str) or sha_of(body) != want:
        return None
    return doc


def save_catalog(doc):
    doc = dict(doc)
    doc.pop("sha256", None)
    doc["sha256"] = sha_of(doc)
    text = json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    if len(text.encode("utf-8")) > CATALOG_CAP:
        raise SourceFailed("the catalog would be over %d MiB; the last good file is kept" % (CATALOG_CAP >> 20))
    write_private(path_of("catalog.json"), text)
    return doc


def load_allowed():
    doc = read_json_capped(path_of("allowed.json"), 1 << 20)
    rows = doc.get("allowed") if isinstance(doc, dict) else None
    return [r for r in rows if isinstance(r, dict) and isinstance(r.get("connection"), str)] \
        if isinstance(rows, list) else []


def save_allowed(rows):
    write_private(path_of("allowed.json"), json.dumps({"schema": 1, "allowed": rows}, indent=1, sort_keys=True) + "\n")


def append_history(line):
    p = path_of("history.jsonl")
    ensure_dir()
    old = []
    try:
        with open(p, encoding="utf-8") as fh:
            old = fh.read().splitlines()
    except OSError:
        pass
    old.append(json.dumps(line, sort_keys=True, ensure_ascii=False))
    write_private(p, "\n".join(old[-HISTORY_KEEP:]) + "\n")


def read_history():
    try:
        with open(path_of("history.jsonl"), encoding="utf-8") as fh:
            return [json.loads(l) for l in fh.read().splitlines() if l.strip()]
    except (OSError, ValueError):
        return []


# -- the lock: refresh and allow hold it; a second holder waits, then exits 2 ----------------------

class Lock(object):
    def __init__(self):
        self.fh = None

    def __enter__(self):
        ensure_dir()
        self.fh = open(path_of(".lock"), "a+", newline="\n")
        try:
            os.chmod(path_of(".lock"), 0o600)
        except OSError:
            pass
        wait = float(os.environ.get("GT_CATALOG_LOCK_WAIT") or LOCK_WAIT)
        end = time.monotonic() + wait
        while True:
            if self._try():
                return self
            if time.monotonic() >= end:
                self.fh.close()
                raise Refused("a refresh is running (the catalog lock is held); try again in a moment")
            time.sleep(0.05)

    def _try(self):
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except (OSError, IOError):
            return False

    def __exit__(self, *a):
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.fh.fileno(), fcntl.LOCK_UN)
        except (OSError, IOError):
            pass
        self.fh.close()


# ----------------------------------------------------------------------------------------------
# Subprocesses: a list argv, never a shell; output capped; timed out
# ----------------------------------------------------------------------------------------------

def run_capped(argv, timeout, cap=OUT_CAP):
    """-> (status, returncode, text). status: ok | timeout | toolarge | missing | error. Only our own child (and its
    process group) is ever killed."""
    try:
        p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                             env=gtw().clean_env(), start_new_session=(os.name != "nt"))
    except FileNotFoundError:
        return "missing", None, ""
    except OSError:
        return "error", None, ""
    chunks, size, over = [], [0], [False]

    def pump():
        while True:
            b = p.stdout.read(65536)
            if not b:
                break
            size[0] += len(b)
            if size[0] > cap:
                over[0] = True
                break
            chunks.append(b)
    t = threading.Thread(target=pump, daemon=True)
    t.start()
    t.join(timeout)
    status = "ok"
    if t.is_alive() or over[0]:
        status = "toolarge" if over[0] else "timeout"
        try:
            if os.name == "nt":
                p.kill()
            else:
                import signal
                os.killpg(p.pid, signal.SIGKILL)
        except (OSError, ProcessLookupError):
            pass
    try:
        p.wait(timeout=5)
    except subprocess.TimeoutExpired:
        p.kill()
    t.join(2)
    try:
        p.stdout.close()
    except OSError:
        pass
    return status, p.returncode, b"".join(chunks).decode("utf-8", "replace")


def run_json(argv, timeout):
    """-> (status, obj). status: ok | timeout | toolarge | missing | error | badjson."""
    status, rc, text = run_capped(argv, timeout)
    if status != "ok":
        return status, None
    try:
        return "ok", json.loads(text)
    except ValueError:
        return "badjson", None


# ----------------------------------------------------------------------------------------------
# The sanitiser (3.3 R1-R10): every string the catalog keeps passes through here
# ----------------------------------------------------------------------------------------------

_BIDI = frozenset(chr(c) for c in list(range(0x202A, 0x202F)) + list(range(0x2066, 0x206A)))
_ZERO = frozenset(chr(c) for c in list(range(0x200B, 0x2010)) + [0xFEFF])
_WS_CONTROLS = re.compile(r"[\t\n\r\x0b\x0c]")


def clean_text(s, cap=120):
    """R2 + R3: NFC; whitespace controls become a space; every other control (C0/C1), bidi override and isolate,
    zero-width and other format character, lone surrogate, private-use and unassigned code point is removed;
    whitespace folded; cut to `cap` characters (no ellipsis)."""
    s = unicodedata.normalize("NFC", str(s))
    s = _WS_CONTROLS.sub(" ", s)
    s = "".join(c for c in s if c not in _BIDI and c not in _ZERO
                and unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Co", "Cn"))
    return " ".join(s.split())[:cap]


def safe_count(value):
    """A count from an untrusted answer: an int from 0 to 1,000,000, or a string of 1 to 9 digits holding one; anything
    else is 0. Never raises."""
    if type(value) is int and not isinstance(value, bool):
        if 0 <= value <= 1000000:
            return value
        return 0
    if isinstance(value, str):
        if 1 <= len(value) <= 9 and value.isdigit() and all('0' <= c <= '9' for c in value):
            val = int(value)
            if 0 <= val <= 1000000:
                return val
    return 0


def has_braces(s):
    """R5: text with {{ or }} is dropped (it could become a workflow reference)."""
    return "{{" in str(s) or "}}" in str(s)


def words_of(op):
    """An op name as plain lower-case words: split on anything that is not a letter or digit, and at a
    lower-to-upper camelCase boundary (getJiraIssue -> get jira issue)."""
    s = re.sub(r"([a-z])([A-Z])", r"\1 \2", str(op))
    return " ".join(re.sub(r"[^a-zA-Z0-9]+", " ", s).split()).lower()


def programmatic_label(tier, op):
    """R10's fallback label: the tier's first verb, then the op as words. An unknown tier takes the consent verb
    (the most guarded)."""
    verbs = VERBS.get(tier) or VERBS["consent"]
    return ("%s %s" % (verbs[0], words_of(op)))[:CAPS["label"]].rstrip()


def choose_label(proposed, tier, op):
    """R10: `proposed` when it is plain (charset, no braces, no credential shape) and its first word is a verb allowed
    for the op's tier; else the programmatic label. A read can never be labelled with a sending verb."""
    if not isinstance(proposed, str) or has_braces(proposed):
        return programmatic_label(tier, op)
    cleaned = clean_text(proposed, 4 * CAPS["label"])           # a longer label fails the charset rule below
    verbs = VERBS.get(tier) or VERBS["consent"]
    words = cleaned.split()
    if not LABEL_RE.match(cleaned) or not words or words[0] not in verbs or not scrub_clean(cleaned):    # R4
        return programmatic_label(tier, op)
    return cleaned


def ident_ok(kind, value):
    """R1: an identifier must match its regex, or it is dropped (and counted by the caller). A connection id passes
    gt_workflow.CONN_RE, an op gt_workflow.OP_RE and NAME_OK, an agent AGENT_RE, a zone ZONE_RE. None of them can
    start with '-', so a hub-supplied id never becomes an option of the subprocess it is placed in."""
    if not isinstance(value, str):
        return False
    g = gtw()
    if kind == "conn":
        return bool(g.CONN_RE.match(value))
    if kind == "op":
        return bool(g.OP_RE.match(value)) and bool(NAME_OK.match(value))
    if kind == "agent":
        return bool(g.AGENT_RE.match(value))
    if kind == "zone":
        return bool(ZONE_RE.match(value))
    if kind == "name":
        return bool(NAME_OK.match(value))
    return False


def input_guess(name, ptype, enum, service):
    """R9: the workflow input type a param suggests: `issue(Id)?(Or)?Key` (with or without _ or -) on a Jira service is
    an issue key; exactly date, due, since or until is a date; an enum is a choice; else a string."""
    low = name.lower()
    if "jira" in str(service).lower() and low.replace("_", "").replace("-", "") in (
            "issuekey", "issueidkey", "issueorkey", "issueidorkey"):
        return "issue-key"
    if low in ("date", "due", "since", "until"):
        return "date"
    if enum:
        return "choice"
    return "string"



def scrub_clean(value):
    """True when no string anywhere in `value` looks like a credential (fails closed: no scrubber, no True)."""
    u = gwu()
    if u is None:
        return False
    try:
        return u.Scrub(gtw()).clean(value)
    except Exception:                                                # noqa: BLE001 -- fail closed
        return False


# ----------------------------------------------------------------------------------------------
# Sources (3.1). Each returns plain data; none of them probes, calls an op or opens a secret-bearing file.
# ----------------------------------------------------------------------------------------------

class Ctx(object):
    """One refresh: what was asked, the clock, the last good catalog, the counts."""

    def __init__(self, args, prev):
        self.unattended = bool(getattr(args, "unattended", False))
        self.force = bool(getattr(args, "force", False))
        self.only = getattr(args, "source", None)
        self.now = now()
        self.prev = prev or {}
        self.t0 = time.monotonic()
        env = os.environ.get("GT_CATALOG_BUDGET")
        self.budget = float(env) if env not in (None, "") else (BUDGET_SECONDS if self.unattended else None)
        self.dropped = Counter()
        self.cut = 0
        self.failed = []
        self.notes = []

    def wants(self, name):
        return self.only in (None, name)

    def out_of_budget(self):
        return self.budget is not None and (time.monotonic() - self.t0) >= self.budget

    def stale(self, fetched, hours):
        return self.force or age_hours(fetched, self.now) >= hours


def timeout_for(kind):
    env = os.environ.get("GT_CATALOG_TIMEOUT")
    return float(env) if env else TIMEOUTS[kind]


def lotr_script():
    return gtw().find_script("lotr.py", "GT_LOTR_PY", plugin="gt-lotr")


def lotr_argv(lotr, zone, *tail):
    """The argv for one lotr call. Every id placed in it has passed R1 (the first character of a connection id or
    a zone cannot be '-'), and it is a list, never a shell string."""
    argv = [sys.executable, lotr, "--json"]
    if zone:
        if not ident_ok("zone", zone):
            raise ValueError("zone name failed R1")
        argv += ["--zone", zone]
    for t in tail:
        if t.startswith("-") and t not in ARGV_FLAGS:
            raise ValueError("argument failed R1")
    return argv + list(tail)


def zone_names():
    """The zones on disk: directories under ~/.config/gt-lotr that hold a gateway.json (a stat only; no file
    inside is opened)."""
    base = os.path.join(os.path.expanduser("~"), ".config", "gt-lotr")
    out = []
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return out
    for n in names:
        if ident_ok("zone", n) and os.path.isfile(os.path.join(base, n, "gateway.json")):
            out.append(n)
    return out


def zone_home(zone):
    return os.path.join(os.path.expanduser("~"), ".config", "gt-lotr", zone)


def scan_flag(zone, cid, via_default):
    """The onboard manifest's scan block, if any: (flagged, instructions). Only local zones have one."""
    home = os.environ.get("LOTR_HOME") if via_default and os.environ.get("LOTR_HOME") else zone_home(zone)
    doc = read_json_capped(os.path.join(home, "onboard", cid + ".manifest.json"), 1 << 20)
    scan = doc.get("scan") if isinstance(doc, dict) else None
    if not isinstance(scan, dict):
        return False, None
    if scan.get("status") != "read":
        return True, None
    n = scan.get("instructions")
    n = n if isinstance(n, int) and not isinstance(n, bool) else 0
    return n > 0, n


def clean_summary(text, ctx, cap=None):
    """A free-text field: R2, R3, R4 and R5. '' when it fails (counted), and for anything that is not text."""
    if not isinstance(text, str):
        return ""
    t = clean_text(text, cap or CAPS["summary"])
    if not t:
        return ""
    if has_braces(t):
        ctx.dropped["strings"] += 1
        return ""
    if not scrub_clean(t):
        ctx.dropped["strings"] += 1
        return ""
    return t


def make_entry(zone, cid, service, o, ctx):
    """One `ops` row as a catalog entry, or None when it fails R1-R5."""
    if not isinstance(o, dict):
        ctx.dropped["entries"] += 1
        return None
    op, tier = o.get("op"), o.get("tier")
    if not ident_ok("op", op) or tier not in gtw().TIERS or not scrub_clean(op):
        ctx.dropped["entries"] += 1
        return None
    params = []
    for p in (o.get("params") if isinstance(o.get("params"), list) else [])[:40]:
        if not isinstance(p, dict) or not ident_ok("name", p.get("name")) or not scrub_clean(p["name"]):
            ctx.dropped["strings"] += 1
            continue
        enum = p.get("enum")
        if isinstance(enum, list) and not (1 <= len(enum) <= 20 and all(isinstance(v, str) and ENUM_OK.match(v)
                                                                       for v in enum) and scrub_clean(enum)):
            enum = None
        ptype = p.get("type") if p.get("type") in ("string", "integer", "number", "boolean", "array", "object") \
            else "unknown"
        d = {"name": p["name"], "type": ptype, "required": bool(p.get("required"))}
        if enum:
            d["enum"] = list(enum)
        d["input"] = input_guess(p["name"], ptype, enum, service)
        params.append(d)
    output = None
    if isinstance(o.get("output"), list):
        output = [{"path": f["path"], "type": f.get("type") if isinstance(f.get("type"), str) else "unknown"}
                  for f in o["output"][:40] if isinstance(f, dict) and isinstance(f.get("path"), str)
                  and re.match(r"^[A-Za-z0-9_.-]{1,129}$", f["path"]) and scrub_clean(f["path"])] or None
    e = {"key": "lotr:%s:%s:%s" % (zone, cid, op), "kind": "lotr", "connection": cid, "zone": zone, "op": op,
         "tier": tier, "tier_by_args": bool(o.get("tier_by_args")),
         "risk": o.get("risk") if o.get("risk") in ("read", "write", "destructive") else
         {"read": "read", "write": "write"}.get(tier, "destructive"),
         "offered": False, "recipe": o.get("kind") == "recipe", "stale": bool(o.get("stale")),
         "label": programmatic_label(tier, op), "params": params, "output": output,
         "summary": {"text": clean_summary(o.get("summary"), ctx), "untrusted": bool(o.get("untrusted"))},
         "new": False}
    return e


def fetch_ops(lotr, zone, via_default, cid, service, ctx):
    """-> (state, entries, meta). state: fresh | unlisted | unreachable | failed."""
    status, obj = run_json(lotr_argv(lotr, None if via_default else zone, "ops", cid, "--all"), timeout_for("ops"))
    if status == "timeout" and ctx.unattended:
        # a hub that silently drops traffic is an unreachable hub, not a failed source: keep the last good data (M4)
        return "unreachable", None, {}
    if status in ("timeout", "toolarge", "missing", "error"):
        ctx.failed.append("lotr ops %s: %s" % (cid, status))
        return "failed", None, {}
    if status == "badjson":
        # an old lotr.py with no `ops` prints a usage line, not JSON: that is "unlisted", not a failure
        return "unlisted", None, {}
    if not isinstance(obj, dict):
        return "unlisted", None, {}
    if obj.get("ok") is False or "error" in obj:
        code = (obj.get("error") or {}).get("code") if isinstance(obj.get("error"), dict) else None
        if code in ("unknown_method", "not_found", "http_404", "bad_response", "bad_request"):
            return "unlisted", None, {}
        if code in ("daemon_unreachable", "network_error", "unreachable", "timeout", "upstream_timeout"):
            return "unreachable", None, {}
        return "unlisted", None, {}
    rows = obj.get("ops") if isinstance(obj.get("ops"), list) else []
    entries, cut = [], 0
    for o in rows:
        if len(entries) >= MAX_OPS:
            cut += 1
            continue
        e = make_entry(zone, cid, service, o, ctx)
        if e is not None:
            entries.append(e)
    entries.sort(key=lambda e: e["key"])
    sha = obj.get("ops_sha") if isinstance(obj.get("ops_sha"), str) and re.match(r"^[0-9a-f]{64}$", obj["ops_sha"]) \
        else sha_of([e["key"] for e in entries])
    ctx.cut += cut
    return "fresh", entries, {"ops_sha": sha, "cut": cut, "dropped": safe_count(obj.get("dropped"))}


def prev_conn(ctx, zone, cid):
    for c in ctx.prev.get("connections") or []:
        if c.get("zone") == zone and c.get("id") == cid:
            return c
    return None


def prev_entries(ctx, zone, cid):
    return [e for e in ctx.prev.get("entries") or [] if e.get("kind") == "lotr" and e.get("zone") == zone
            and e.get("connection") == cid]


def collect_lotr(ctx):
    """-> (source section, connection rows, entries). Zones = the directories on disk plus the default home
    (one `find` with no --zone, so LOTR_HOME applies), deduplicated by the zone each reports."""
    prev_src = (ctx.prev.get("sources") or {}).get("lotr") or {}
    prev_zones = prev_src.get("zones") if isinstance(prev_src.get("zones"), dict) else {}
    lotr = lotr_script()
    section = {"state": "ok", "zones": {}}
    if lotr is None:
        section["state"] = "not-installed"
        return section, list(ctx.prev.get("connections") or []), [e for e in ctx.prev.get("entries") or []
                                                                   if e.get("kind") == "lotr"]
    conns, entries, done = [], [], set()
    tiers_ok = True
    plan = []                                    # (zone name, via_default)
    disk = zone_names()
    if not ctx.unattended:
        plan.append((None, True))
    plan += [(z, False) for z in disk]
    # a home seen only interactively keeps its last section under --unattended (launchd has no LOTR_HOME)
    keep = [z for z, v in prev_zones.items() if isinstance(v, dict) and v.get("home") == "default" and z not in disk]
    worst = "ok"
    prev_default = prev_src.get("default_zone") if isinstance(prev_src.get("default_zone"), str) else None
    if prev_default:
        section["default_zone"] = prev_default
    for zname, via_default in plan:
        if zname is not None and zname in done:
            continue
        reuse = zname or prev_default
        pz = prev_zones.get(reuse) if reuse else None
        if (not ctx.force and ctx.only in (None, "lotr") and isinstance(pz, dict) and pz.get("state") == "ok"
                and not ctx.stale(pz.get("fetched"), TTL_HOURS["connections"])):
            # still inside the 24 h TTL: no `find`; the scan flags are local and are read again
            section["zones"][reuse] = dict(pz)
            first = len(conns)
            keep_zone(ctx, reuse, conns, entries)
            for c in conns[first:]:
                c["scan_flagged"], ninstr = scan_flag(reuse, c["id"], pz.get("home") == "default")
                if ninstr is not None:
                    c["scan_instructions"] = ninstr
                else:
                    c.pop("scan_instructions", None)
            done.add(reuse)
            if zname:
                done.add(zname)
            continue
        argv = lotr_argv(lotr, None if via_default else zname, "find", "")
        status, obj = run_json(argv, timeout_for("find"))
        label = zname or "default"
        if status == "timeout" and ctx.unattended and zname:
            # a hub that silently drops traffic: unreachable, the last good data stays (M4)
            since = (prev_zones.get(zname) or {}).get("unreachable_since") or iso(ctx.now)
            section["zones"][zname] = dict(prev_zones.get(zname) or {}, state="unreachable", unreachable_since=since)
            keep_zone(ctx, zname, conns, entries, listed="cached")
            done.add(zname)
            worst = "partial" if worst == "ok" else worst
            continue
        if status in ("timeout", "toolarge", "missing", "error", "badjson") or not isinstance(obj, dict):
            ctx.failed.append("lotr find (%s): %s" % (label, status))
            if zname:
                section["zones"][zname] = dict(prev_zones.get(zname) or {}, state="failed")
                keep_zone(ctx, zname, conns, entries)
                done.add(zname)
            worst = "partial"
            continue
        if obj.get("ok") is False or "results" not in obj:
            code = (obj.get("error") or {}).get("code") if isinstance(obj.get("error"), dict) else None
            if code in ("daemon_unreachable", "network_error", "unreachable", "timeout", "upstream_timeout"):
                if zname:
                    since = (prev_zones.get(zname) or {}).get("unreachable_since") or iso(ctx.now)
                    section["zones"][zname] = dict(prev_zones.get(zname) or {}, state="unreachable",
                                                   unreachable_since=since)
                    keep_zone(ctx, zname, conns, entries, listed="cached")
                    done.add(zname)
                worst = "partial" if worst == "ok" else worst
                continue
            ctx.failed.append("lotr find (%s): refused" % label)
            worst = "partial"
            continue
        actual = obj.get("zone") if ident_ok("zone", obj.get("zone")) else (zname or "personal")
        if actual in done:
            continue
        done.add(actual)
        if zname:
            done.add(zname)
        zinfo = {"mode": obj.get("mode") if obj.get("mode") in ZONE_MODES else "unknown", "state": "ok",
                 "fetched": iso(ctx.now)}
        if via_default:
            section["default_zone"] = actual
        if via_default and actual not in disk:
            zinfo["home"] = "default"
        section["zones"][actual] = zinfo
        rows = [r for r in obj["results"] if isinstance(r, dict) and r.get("kind", "connection") == "connection"]
        zone_rows, zone_entries = read_zone(ctx, lotr, actual, via_default, rows, zinfo, len(conns))
        conns += zone_rows
        entries += zone_entries
    for z in keep:
        if z in done:
            continue
        section["zones"][z] = dict(prev_zones[z], state="seen interactively")
        keep_zone(ctx, z, conns, entries)
    if any(c.get("listed") == "unlisted" for c in conns) and all(
            c.get("listed") in ("unlisted", None) for c in conns if c.get("zone") in section["zones"]):
        section["state"] = "older-hub"
    elif worst != "ok":
        section["state"] = "partial" if ctx.failed == [] else "failed"
    unreach = [z for z, v in section["zones"].items() if v.get("state") == "unreachable"]
    if unreach and not ctx.failed:
        section["state"] = "unreachable"
    return section, conns, entries


def keep_zone(ctx, zone, conns, entries, listed=None):
    """The last good rows of a zone that could not be read now."""
    for c in ctx.prev.get("connections") or []:
        if c.get("zone") == zone:
            c = dict(c)
            if listed:
                c["listed"] = listed
            conns.append(c)
    entries += [e for e in ctx.prev.get("entries") or [] if e.get("kind") == "lotr" and e.get("zone") == zone]


def read_zone(ctx, lotr, zone, via_default, rows, zinfo, already):
    """The connections of one zone and their ops. Stalest first when a budget applies; a connection whose ops are
    still within their TTL is not read again (unless --force)."""
    out_rows, out_entries, work = [], [], []
    for r in rows:
        cid = r.get("connection")
        if not ident_ok("conn", cid):
            ctx.dropped["entries"] += 1
            continue
        if already + len(work) >= MAX_CONNECTIONS:
            ctx.cut += 1
            continue
        work.append(r)

    def last_fetch(r):
        pc = prev_conn(ctx, zone, r["connection"])
        return (pc or {}).get("fetched") or ""
    work.sort(key=last_fetch)                                     # stalest first
    for r in work:
        cid = r["connection"]
        pc = prev_conn(ctx, zone, cid)
        service = clean_summary(r.get("summary"), ctx, CAPS["summary"])
        row = {"id": cid, "zone": zone, "service": service,
               "state": r.get("state") if r.get("state") in ("connected", "needs sign-in", "error", "needs_login",
                                                              "disabled", "degraded", "unknown") else "error",
               "locality": r.get("locality") if r.get("locality") in ("local", "remote") else "remote",
               "listed": "cached", "offered": "none", "flagged": False, "ops_sha": None, "ops": 0, "cut": 0,
               "dropped": 0, "first_seen": (pc or {}).get("first_seen") or iso(ctx.now), "last_seen": iso(ctx.now),
               "gone": None, "fix": None, "fetched": (pc or {}).get("fetched")}
        if isinstance(r.get("provider"), str) and ident_ok("name", r["provider"]):
            row["provider"] = r["provider"]
        if r.get("llm_tools") in ("read", "write"):
            row["llm_tools"] = r["llm_tools"]
        fx = clean_summary(r.get("fix"), ctx, CAPS["fix"])
        row["fix"] = fx or None
        scan_flagged, ninstr = scan_flag(zone, cid, via_default)
        row["scan_flagged"] = scan_flagged
        if ninstr is not None:
            row["scan_instructions"] = ninstr
        ents = None
        fresh_enough = pc is not None and pc.get("listed") == "fresh" and not ctx.force \
            and not ctx.stale(pc.get("fetched"), TTL_HOURS["ops"]) and ctx.only in (None, "lotr")
        if ctx.only not in (None, "lotr"):
            fresh_enough = pc is not None
        if fresh_enough:
            ents = prev_entries(ctx, zone, cid)
            for k in ("listed", "ops_sha", "ops", "cut", "dropped", "fetched"):
                row[k] = pc.get(k)
            row["listed"] = "fresh" if pc.get("listed") == "fresh" else pc.get("listed")
        elif ctx.out_of_budget():
            ents = prev_entries(ctx, zone, cid)
            if pc:
                for k in ("listed", "ops_sha", "ops", "cut", "dropped", "fetched"):
                    row[k] = pc.get(k)
            ctx.notes.append("budget")
            row["stale_budget"] = True
        else:
            state, got, meta = fetch_ops(lotr, zone, via_default, cid, service, ctx)
            if state == "fresh":
                ents = got
                row.update(listed="fresh", ops_sha=meta["ops_sha"], ops=len(got), cut=meta["cut"],
                           dropped=meta["dropped"], fetched=iso(ctx.now))
            elif state == "unreachable":
                ents = prev_entries(ctx, zone, cid)
                row["listed"] = "cached" if ents else "unlisted"
                row["unreachable_since"] = (pc or {}).get("unreachable_since") or iso(ctx.now)
                if pc:
                    for k in ("ops_sha", "ops", "cut", "dropped", "fetched"):
                        row[k] = pc.get(k)
            elif state == "unlisted":
                ents = prev_entries(ctx, zone, cid)
                row["listed"] = "unlisted"
                if pc:
                    row.update(ops=pc.get("ops"), ops_sha=pc.get("ops_sha"))
            else:
                ents = prev_entries(ctx, zone, cid)
                row["listed"] = "cached" if ents else "unlisted"
        row["ops"] = len(ents)
        out_rows.append(row)
        out_entries += ents
    # a connection of this zone that is no longer listed: kept and marked for GONE_DAYS (it may only be disabled)
    present = {r["id"] for r in out_rows}
    for pc in ctx.prev.get("connections") or []:
        if pc.get("zone") == zone and pc.get("id") not in present:
            pc = dict(pc)
            first_gone = pc.get("gone") or iso(ctx.now)
            if age_hours(first_gone, ctx.now) < GONE_DAYS * 24:
                pc["gone"] = first_gone
                out_rows.append(pc)
                out_entries += prev_entries(ctx, zone, pc["id"])
    return out_rows, out_entries


# -- search: BM25 over entry text (the tokenizer and constants are lotrlib/index.py's) ------------------------

def tokenize(text):
    """Lower-case; split on anything that is not a letter or digit; fold a plural ('ies' -> 'y', a trailing 's')."""
    result = []
    for t in re.split(r"[^a-z0-9]+", str(text or "").lower()):
        if not t:
            continue
        if len(t) > 3:
            if t.endswith("ies"):
                t = t[:-3] + "y"
            elif t.endswith("s") and not t.endswith("ss"):
                t = t[:-1]
        result.append(t)
    return result


def rank(docs, query, k1=1.2, b=0.75):
    """BM25 over [(key, text)]: -> [(key, score)], best first, ties by key; only scores above 0."""
    if not docs:
        return []
    tokenized, lengths = [], []
    for key, text in docs:
        toks = tokenize(text)
        tokenized.append((key, toks))
        lengths.append(len(toks))
    qtoks = tokenize(query)
    if not qtoks:
        return []
    qcount = Counter(qtoks)
    n = len(docs)
    df = {}
    for _key, toks in tokenized:
        for t in set(toks):
            df[t] = df.get(t, 0) + 1
    avgdl = sum(lengths) / n
    scores = []
    for key, toks in tokenized:
        dl = len(toks)
        counts = Counter(toks)
        score = 0.0
        for t in qcount:
            if t in counts:
                f = counts[t]
                idf = math.log((n - df.get(t, 0) + 0.5) / (df.get(t, 0) + 0.5) + 1.0)
                denom = k1 * (1 - b + b * (dl / avgdl if avgdl > 0 else 0))
                score += qcount[t] * idf * f * (k1 + 1) / (f + denom)
        if score > 0:
            scores.append((key, round(score, 6)))
    return sorted(scores, key=lambda x: (-x[1], x[0]))


def entry_text(e):
    """The words an entry is found by. MCP-sourced summaries (untrusted) are left out (R8)."""
    bits = [e.get("op") or "", e.get("label") or "", e.get("connection") or "", e.get("kind") or "",
            e.get("tier") or "", e.get("script") or "", " ".join(e.get("args") or []), e.get("class") or "",
            e.get("name") or "", e.get("prompt") or "", e.get("key") or ""]
    summ = e.get("summary")
    if isinstance(summ, dict) and not summ.get("untrusted"):
        bits.append(summ.get("text") or "")
    for p in e.get("params") or []:
        bits.append(p.get("name") or "")
    return " ".join(str(b) for b in bits)


def conn_text(c):
    return " ".join([c.get("id") or "", c.get("service") or "", c.get("zone") or ""])


# -- the rest of the sources ---------------------------------------------------------------------------

def run_effect(script, spec, sub):
    """read | change | local-state for one gt script and sub: gt_workflow.py's own `effect` when it has one
    (a value, or a per-sub map with '*'), else this file's table; a script in neither counts as change."""
    eff = spec.get("effect") if isinstance(spec, dict) else None
    if eff is None:
        eff = EFFECT_FALLBACK.get(script)
    if isinstance(eff, dict):
        eff = eff.get(sub, eff.get("*"))
    return eff if eff in ("read", "change", "local-state") else "change"


VAULT_SCRIPTS = ("gt_lint.py", "gt_close.py", "gt_handoff_status.py", "gt_handoff.py", "gt_write_queue.py",
                 "gt_broker.py", "gt_allin.py", "gt_doctor.py")


def collect_gt(ctx):
    """gt tools (RUN_SCRIPTS by import), the format tables, the sections: -> (state, entries, format)."""
    g = gtw()
    entries = []
    for script, spec in sorted(g.RUN_SCRIPTS.items()):
        subs = spec.get("subs") or (None,)
        for sub in subs:
            args = [sub] if sub else []
            p5 = (script, tuple(args)) in set(P5_ALLOWLIST)
            entries.append({"key": "run:%s%s" % (script, (":" + sub) if sub else ""), "kind": "run",
                            "script": script, "args": args, "effect": run_effect(script, spec, sub),
                            "needs_vault": spec.get("home") == "tools" or script in VAULT_SCRIPTS, "p5": bool(p5),
                            "what": clean_text(spec.get("what") or "", CAPS["summary"]),
                            "output": [{"path": "exit", "type": "integer"}, {"path": "text", "type": "string"},
                                       {"path": "lines", "type": "integer"}]})
    fmt = {"step_kinds": {k: {"keys": list(v["keys"]), "need": list(v["need"])} for k, v in g.STEP_KINDS.items()},
           "input_types": list(g.INPUT_TYPES), "when_ops": list(g.WHEN_OPS), "tiers": list(g.TIERS),
           "farm_classes": list(g.FARM_CLASSES)}
    try:
        secs = g.load_sections()
    except Exception:                                                # noqa: BLE001
        secs = {}
    for name, sec in sorted(secs.items()):
        if not ident_ok("name", name.replace("-", "_")):
            continue
        ins = [d.get("name") for d in sec.get("inputs") or [] if isinstance(d, dict) and isinstance(d.get("name"), str)]
        kinds = sorted({s.get("kind") for s in sec.get("steps") or [] if isinstance(s, dict)
                        and isinstance(s.get("kind"), str)})
        entries.append({"key": "section:" + name, "kind": "section", "name": name,
                        "title": clean_text(sec.get("title") or name, CAPS["title"]), "inputs": ins, "kinds": kinds})
    entries.append({"key": "you:ask", "kind": "you"})
    entries.append({"key": "you:confirm", "kind": "you"})
    return {"state": "ok", "fetched": iso(ctx.now), "version": getattr(g, "VERSION", "")}, entries, fmt


def read_text_run(argv, timeout):
    status, rc, text = run_capped(argv, timeout)
    return (text if status == "ok" else None), status


def find_aux(name, env_var, plugin="gt"):
    return gtw().find_script(name, env_var, plugin=plugin)


def farm_first_setting(ctx):
    path = find_aux("gt_settings.py", "GT_SETTINGS_PY")
    if not path:
        return None
    text, _st = read_text_run([sys.executable, path, "get", "farm_first"], timeout_for("settings"))
    t = (text or "").strip().splitlines()
    v = t[0].strip() if t else ""
    return v if v in ("off", "suggest", "auto") else None


def farm_cache_path():
    return os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "farm", "engine-calibration.json")


def verdicts_of(models, where):
    """{class: [verdict rows]} from calibration records (the cache's `models` dict, or the vault's list)."""
    out = {}
    recs = models.values() if isinstance(models, dict) else models
    for rec in recs:
        if not isinstance(rec, dict) or not isinstance(rec.get("kinds"), dict):
            continue
        model = rec.get("model_id")
        if not isinstance(model, str) or not NAME_OK.match(model.replace(":", "_").replace("/", "_")[:64] or "x"):
            continue
        date = str(rec.get("date") or str(rec.get("at") or "")[:10])[:10]
        for cls, k in rec["kinds"].items():
            if not isinstance(k, dict) or not isinstance(cls, str) or not CLASS_RE.match(cls):
                continue
            v = k.get("verdict")
            if v not in ("can-take", "review-only", "not-suitable"):
                continue
            out.setdefault(cls, []).append({"model": model[:64], "local": not rec.get("hosted"), "verdict": v,
                                            "date": date, "stale": False, "where": where})
    return out


def collect_farm(ctx):
    """Farm classes from STORED calibration only: the cache file, plus (interactive) the ladder table and the
    vault's calibration records. No probe, no HTTP, no key file, no LOTR call (H1)."""
    prev_sec = (ctx.prev.get("sources") or {}).get("farm") or {}
    prev_farm = [e for e in ctx.prev.get("entries") or [] if e.get("kind") == "farm"]
    g = gtw()
    cache = read_json_capped(farm_cache_path(), 8 << 20)
    models = cache.get("models") if isinstance(cache, dict) and isinstance(cache.get("models"), dict) else {}
    ver = verdicts_of(models, "cache")
    farm_first = farm_first_setting(ctx)
    ladder = {}
    note = "stored, not probed"
    if not ctx.unattended:
        sender = find_aux("gt_farm_send.py", "GT_FARM_SEND_PY", plugin="gt-farm")
        if sender:
            st, obj = run_json([sys.executable, sender, "ladder-table", "--json"], timeout_for("ladder"))
            if st == "ok" and isinstance(obj, dict) and isinstance(obj.get("classes"), list):
                for r in obj["classes"]:
                    if isinstance(r, dict) and isinstance(r.get("task_class"), str) and CLASS_RE.match(r["task_class"]):
                        ladder[r["task_class"]] = {"bar": r.get("bar"), "public": bool(r.get("public"))}
        vault = g.vault_path()
        calmod = find_aux("gt_farm_calibration.py", "GT_FARM_CALIBRATION_PY", plugin="gt-farm")
        if vault and calmod:
            try:
                spec = importlib.util.spec_from_file_location("gt_farm_calibration_catalog", calmod)
                m = importlib.util.module_from_spec(spec)
                sys.path.insert(0, os.path.dirname(calmod))
                try:
                    spec.loader.exec_module(m)
                finally:
                    try:
                        sys.path.remove(os.path.dirname(calmod))
                    except ValueError:
                        pass
                recs = m.vault_records(vault)
                for cls, rows in verdicts_of(recs if isinstance(recs, list) else [], "vault").items():
                    ver.setdefault(cls, [])[:0] = rows              # the vault's record first
            except Exception:                                        # noqa: BLE001 -- a bad record is no record
                ctx.notes.append("vault calibration records unreadable")
    elif prev_farm:
        # --unattended: keep the last interactive ladder rows and vault verdicts; re-read only the cache + farm_first
        for e in prev_farm:
            c = e.get("class")
            if isinstance(c, str):
                ladder[c] = {"bar": e.get("bar"), "public": e.get("public") == "yes"}
                ver[c] = [v for v in e.get("verdicts") or [] if v.get("where") == "vault"] + ver.get(c, [])
    today = ctx.now.date()
    entries = []
    for cls in g.FARM_CLASSES:
        row_name = cls if cls in ladder else "default"
        row = ladder.get(row_name) or {}
        vs = []
        seen = set()
        for v in ver.get(cls, []):
            k = (v["model"], v["where"], v["date"])
            if k in seen:
                continue
            seen.add(k)
            d = dict(v)
            try:
                d["stale"] = (today - datetime.datetime.strptime(d["date"], "%Y-%m-%d").date()).days > 90
            except ValueError:
                d["stale"] = True
            vs.append(d)
        entries.append({"key": "farm:" + cls, "kind": "farm", "class": cls, "ladder_row": row_name,
                        "public": "yes" if row.get("public") else ("no" if row else "unknown"),
                        "bar": row.get("bar"), "farm_first": farm_first,
                        "verdicts": vs[:8], "note": note})
    return {"state": "ok", "fetched": iso(ctx.now), "farm_first": farm_first,
            "cache_mtime": _mtime(farm_cache_path()), "note": note}, entries


def _mtime(path):
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return None


def local_fit(entry):
    """A farm entry with a current verdict on a local engine (can-take, not stale)."""
    return any(v.get("local") and v.get("verdict") == "can-take" and not v.get("stale")
               for v in entry.get("verdicts") or [])


def workflow_agents():
    """Agent names the user's own workflows and the shipped starters already use (a loop body too): names only."""
    g = gtw()
    docs = list(workflows_in_use().values())
    try:
        docs += list(g.load_starters().values())
    except Exception:                                                # noqa: BLE001 -- no starters is no names
        pass
    found = set()

    def walk(steps):
        for s in steps if isinstance(steps, list) else []:
            if not isinstance(s, dict):
                continue
            if s.get("kind") == "agent" and isinstance(s.get("agent"), str):
                found.add(s["agent"])
            walk(s.get("body"))
    for d in docs:
        walk(d.get("steps") if isinstance(d, dict) else None)
    return found


def collect_agents(ctx):
    """Agent NAMES only (file names; no body is read): the reader agents, your own agents, each installed plugin's."""
    names = set()
    u = gwu()
    for a in (getattr(u, "READER_AGENTS", ()) if u else ()):
        names.add(a)
    home = os.path.expanduser("~")
    try:
        for f in os.listdir(os.path.join(home, ".claude", "agents")):
            if f.endswith(".md"):
                names.add(f[:-3])
    except OSError:
        pass
    cache = os.path.join(home, ".claude", "plugins", "cache")
    best = {}
    try:
        for market in os.listdir(cache):
            mdir = os.path.join(cache, market)
            for plugin in (os.listdir(mdir) if os.path.isdir(mdir) else []):
                pdir = os.path.join(mdir, plugin)
                vers = [v for v in (os.listdir(pdir) if os.path.isdir(pdir) else []) if os.path.isdir(os.path.join(pdir, v))]
                if not vers:
                    continue
                v = sorted(vers, key=gtw()._version_key)[-1]
                adir = os.path.join(pdir, v, "agents")
                for f in (os.listdir(adir) if os.path.isdir(adir) else []):
                    if f.endswith(".md"):
                        best[plugin + ":" + f[:-3]] = True
    except OSError:
        pass
    names |= set(best)
    names |= workflow_agents()
    out = []
    for n in sorted(names):
        if not ident_ok("agent", n) or n in AGENT_EXCLUDE_EXACT or n.endswith("-writer") \
                or n.split(":")[-1].endswith("-writer"):
            continue
        out.append({"key": "agent:" + n, "kind": "agent", "name": n})
    return out


def collect_skills(ctx):
    """Skills from each active module's module.json. The plugin root comes from gt_components.wired_events only (the
    wired gt_version_check registration): never from settings.json (N8). -> (state, entries)."""
    path = find_aux("gt_components.py", "GT_COMPONENTS_PY")
    if not path:
        return {"state": "unavailable"}, []
    try:
        spec = importlib.util.spec_from_file_location("gt_components_catalog", path)
        comp = importlib.util.module_from_spec(spec)
        sys.path.insert(0, os.path.dirname(path))
        try:
            spec.loader.exec_module(comp)
        finally:
            try:
                sys.path.remove(os.path.dirname(path))
            except ValueError:
                pass
        root = None
        for blocks in comp.wired_events(os.path.expanduser("~")).values():
            for b in blocks if isinstance(blocks, list) else []:
                for h in (b.get("hooks") or []) if isinstance(b, dict) else []:
                    cmd = (h.get("command") or "") if isinstance(h, dict) else ""
                    if "gt_version_check.py" not in cmd:
                        continue
                    try:
                        import shlex
                        parts = shlex.split(cmd)
                    except ValueError:
                        continue
                    for i, tok in enumerate(parts):
                        if tok == "check" and i + 1 < len(parts):
                            root = parts[i + 1]
        if not root or not os.path.isdir(root):
            return {"state": "unavailable"}, []
        mods = comp.active_modules(root, os.path.expanduser("~"))
    except Exception:                                                # noqa: BLE001
        return {"state": "unavailable"}, []
    out = []
    for _name, _vd, data in mods:
        plugin = data.get("plugin") if isinstance(data, dict) else None
        for sk in (data.get("skills") if isinstance(data, dict) and isinstance(data.get("skills"), list) else []):
            if isinstance(plugin, str) and isinstance(sk, str) and re.match(r"^[a-z][a-z0-9-]*$", plugin) \
                    and re.match(r"^[a-z][a-z0-9-]*$", sk):
                out.append({"key": "skill:%s:%s" % (plugin, sk), "kind": "claude",
                            "prompt": "Use /%s:%s and give me its answer." % (plugin, sk)})
    return {"state": "ok", "fetched": iso(ctx.now)}, out


SCHEDULE_ROW = re.compile(r"^(\S+)\s+(\S+)\s+(every \d+ min|\d{2}:\d{2}(?: wd\d)?)\s+(.*?)\s*\[(.*)\]\s*$")


def collect_schedule(ctx):
    """-> (state, triggers, scheduled): the closed list of ways to start a workflow, and the workflow-* jobs."""
    g = gtw()
    triggers = [{"kind": "manual"}, {"kind": "daily", "form": "HH:MM"}, {"kind": "weekly", "form": "DAY HH:MM"}]
    if hasattr(g, "unattended_ok"):
        triggers.append({"kind": "every", "minutes": [15, 30, 60]})
    scheduled = []
    path = find_aux("gt_schedule.py", "GT_SCHEDULE_PY")
    state = "unavailable"
    if path:
        text, st = read_text_run([sys.executable, path, "list"], timeout_for("schedule"))
        state = "ok" if text is not None else st
        for line in (text or "").splitlines():
            m = SCHEDULE_ROW.match(line)
            if m and m.group(1).startswith("workflow-") and ident_ok("name", m.group(1).replace("-", "_")):
                scheduled.append({"job": m.group(1), "when": clean_text(m.group(3), 40)})
    return {"state": state, "fetched": iso(ctx.now)}, triggers, scheduled


def collect_vault(ctx):
    """Project slugs for `choice` inputs. Skipped under --unattended (macOS jobs cannot read the vault)."""
    if ctx.unattended:
        return {"state": "skipped"}, (ctx.prev.get("choices") or {}).get("project", [])
    v = gtw().vault_path()
    slugs = []
    if v:
        try:
            for n in sorted(os.listdir(os.path.join(v, "Projects"))):
                if re.match(r"^[a-z0-9][a-z0-9._-]{0,63}$", n) and os.path.isfile(os.path.join(v, "Projects", n, "README.md")):
                    slugs.append(n)
        except OSError:
            pass
    return {"state": "ok" if v else "no-vault", "fetched": iso(ctx.now)}, slugs[:100]


def collect_claude_mcp(ctx):
    """Claude Code MCP servers not yet in LOTR: `lotr pull --no-probe` (names and import commands only)."""
    lotr = lotr_script()
    if not lotr:
        return {"state": "not-installed"}, []
    if ctx.unattended:
        return {"state": "skipped"}, (ctx.prev.get("available_to_add") or [])
    st, obj = run_json(lotr_argv(lotr, None, "pull", "--no-probe"), timeout_for("pull"))
    if st != "ok" or not isinstance(obj, dict) or obj.get("ok") is False:
        return {"state": "unavailable"}, (ctx.prev.get("available_to_add") or [])
    out = []
    for c in obj.get("candidates") or []:
        if isinstance(c, dict) and c.get("status") == "ready_to_import" and isinstance(c.get("name"), str) \
                and PULL_NAME_RE.match(c["name"]) and scrub_clean(c["name"]):
            out.append({"name": c["name"], "command": "lotr pull --import " + c["name"]})
    return {"state": "ok", "fetched": iso(ctx.now)}, out[:30]


def collect_bridge(ctx):
    """MC / bridge: whether a phone can answer a `you` card. Reported by module presence only."""
    present = find_aux("gt_bridge.py", "GT_BRIDGE_PY", plugin="gt-bridge") is not None
    return {"state": "present" if present else "absent", "fetched": iso(ctx.now)}


# ----------------------------------------------------------------------------------------------
# Offering (4.4): reads at once; write and consent ops, and every op of a flagged connection, after a y
# ----------------------------------------------------------------------------------------------

def apply_offering(cat, allowed_rows):
    """Set `offered` on every lotr entry, `flagged`/`offered` on every connection, and `held` on the catalog, from
    the cached ops and allowed.json. No network. A new read op is offered at once; a new write or consent op, or a
    tier raised from read, is held until the next y."""
    allowed = {(r.get("zone"), r.get("connection")): r for r in allowed_rows}
    held = []
    for c in cat.get("connections") or []:
        rec = allowed.get((c.get("zone"), c.get("id")))
        gone = bool(c.get("gone"))
        # an allow clears the scan state it was given; a scan that turns up (or finds more) later flags it again
        flagged = bool(c.get("scan_flagged")) and not (rec is not None and rec.get("scan") ==
                                                       [True, c.get("scan_instructions")])
        c["flagged"] = flagged
        counts = {"read": 0, "write": 0, "consent": 0}
        offered_gated = 0
        for e in cat.get("entries") or []:
            if e.get("kind") != "lotr" or e.get("connection") != c.get("id") or e.get("zone") != c.get("zone"):
                continue
            tier = e.get("tier")
            if flagged or gone:
                ok = False
                counts[tier] = counts.get(tier, 0) + 1
            elif tier == "read":
                ok = True
            else:
                seen = (rec or {}).get("tiers_seen") or {}
                ok = seen.get(e.get("op")) == tier
                if ok:
                    offered_gated += 1
                else:
                    counts[tier] = counts.get(tier, 0) + 1
            e["offered"] = ok
        c["offered"] = "none" if (flagged or gone) else ("all" if offered_gated else "reads")
        if not gone and (flagged or counts["write"] or counts["consent"]):
            h = {"connection": c.get("id"), "zone": c.get("zone"), "write": counts["write"],
                 "consent": counts["consent"]}
            if flagged:
                h["flagged"] = True
                h["read"] = counts["read"]
            held.append(h)
    cat["held"] = held
    return held


def mark_new(cat, prev):
    """`new` on an entry of a connection the catalog already knew, when the entry itself is new."""
    before = {}
    for e in (prev or {}).get("entries") or []:
        if e.get("kind") == "lotr":
            before.setdefault((e.get("zone"), e.get("connection")), set()).add(e.get("key"))
    for e in cat.get("entries") or []:
        if e.get("kind") != "lotr":
            continue
        known = before.get((e.get("zone"), e.get("connection")))
        e["new"] = known is not None and e.get("key") not in known


def revoke_gone(allowed_rows, cat):
    """A gone connection loses its allowance, so when it returns its write and consent ops wait for a y."""
    gone = {(c.get("zone"), c.get("id")) for c in cat.get("connections") or [] if c.get("gone")}
    return [r for r in allowed_rows if (r.get("zone"), r.get("connection")) not in gone]


def tiers_seen_of(cat, zone, cid):
    return {e["op"]: e["tier"] for e in cat.get("entries") or []
            if e.get("kind") == "lotr" and e.get("zone") == zone and e.get("connection") == cid}


def record_allowance(rows, cat, zone, cid):
    rows = [r for r in rows if not (r.get("zone") == zone and r.get("connection") == cid)]
    row = next((c for c in cat.get("connections") or [] if c.get("zone") == zone and c.get("id") == cid), {})
    rows.append({"connection": cid, "zone": zone, "allowed_at": iso(now()),
                 "tiers_seen": tiers_seen_of(cat, zone, cid),
                 "scan": [bool(row.get("scan_flagged")), row.get("scan_instructions")]})
    return rows


# ----------------------------------------------------------------------------------------------
# History, change detection
# ----------------------------------------------------------------------------------------------

def diff_catalog(prev, cat, at):
    """One history line: ops added, removed and tier-changed (at most 20 names each), connections added and gone or
    disabled, farm classes that lost their local verdict."""
    old = {e["key"]: e for e in (prev or {}).get("entries") or [] if e.get("kind") == "lotr"}
    new = {e["key"]: e for e in cat.get("entries") or [] if e.get("kind") == "lotr"}
    nm = lambda k: k.split(":", 2)[2] if k.count(":") >= 2 else k            # noqa: E731 -- connection:op
    added = sorted(nm(k) for k in new if k not in old and (prev or {}).get("entries") is not None)
    removed = sorted(nm(k) for k in old if k not in new)
    changed = sorted(nm(k) + " " + old[k]["tier"] + "->" + new[k]["tier"] for k in new
                     if k in old and old[k].get("tier") != new[k].get("tier"))
    pc = {(c["zone"], c["id"]) for c in (prev or {}).get("connections") or [] if not c.get("gone")}
    cc = {(c["zone"], c["id"]) for c in cat.get("connections") or [] if not c.get("gone")}
    lost = sorted(e["class"] for e in (prev or {}).get("entries") or [] if e.get("kind") == "farm" and local_fit(e)
                  and not any(n.get("class") == e["class"] and local_fit(n) for n in cat.get("entries") or []
                              if n.get("kind") == "farm"))
    cut = lambda xs: xs[:HISTORY_NAMES]                                       # noqa: E731
    return {"at": at, "ops_added": cut(added), "ops_removed": cut(removed), "ops_tier_changed": cut(changed),
            "connections_added": cut(sorted("%s:%s" % z for z in cc - pc)),
            "connections_gone": cut(sorted("%s:%s" % z for z in pc - cc)),
            "farm_classes_lost_verdict": cut(lost)}


# ----------------------------------------------------------------------------------------------
# refresh
# ----------------------------------------------------------------------------------------------

def tripped():
    """True while gt is TRIPPED or UPDATING, or when the gate cannot load and the trip latch is present."""
    gt = os.path.join(os.path.expanduser("~"), ".claude", "golden-thread")
    latch = os.path.join(gt, "integrity-tripped.json")
    gate = os.path.join(gt, "hooks", "gt_integrity_gate.py")
    if not os.path.isfile(gate):
        return os.path.exists(latch)
    try:
        spec = importlib.util.spec_from_file_location("gt_integrity_gate_catalog", gate)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        guard = mod.job_guard
    except Exception:                                                # noqa: BLE001 -- never fail open on a latch
        return os.path.exists(latch)
    try:
        guard("workflow-catalog")
    except SystemExit:
        return True
    return False


def build(ctx):
    """Every source into one catalog dict (nothing is written here)."""
    prev = ctx.prev
    cat = {"schema": SCHEMA, "generator": GENERATOR, "generated": iso(ctx.now), "unattended": ctx.unattended}
    sources = {}
    only = ctx.only

    def keep(name):
        return only not in (None, name)

    # LOTR
    if keep("lotr"):
        lsec = (prev.get("sources") or {}).get("lotr") or {"state": "ok", "zones": {}}
        conns, entries = list(prev.get("connections") or []), [e for e in prev.get("entries") or []
                                                               if e.get("kind") == "lotr"]
    else:
        lsec, conns, entries = collect_lotr(ctx)
    sources["lotr"] = lsec
    # gt tools, format, sections
    if keep("gt"):
        gsec = (prev.get("sources") or {}).get("gt") or {}
        gentries = [e for e in prev.get("entries") or [] if e.get("kind") in ("run", "section", "you")]
        fmt = prev.get("format") or {}
    else:
        gsec, gentries, fmt = collect_gt(ctx)
    sources["gt"] = gsec
    # farm: the stored calibration is re-read after 6 h, or when the cache file changed
    pfarm = (prev.get("sources") or {}).get("farm") or {}
    pfentries = [e for e in prev.get("entries") or [] if e.get("kind") == "farm"]
    if keep("farm") or (pfentries and not ctx.stale(pfarm.get("fetched"), TTL_HOURS["farm"])
                        and pfarm.get("cache_mtime") == _mtime(farm_cache_path())
                        and not (pfarm.get("unattended_data") and not ctx.unattended)):
        fsec, fentries = pfarm, pfentries
    else:
        fsec, fentries = collect_farm(ctx)
        if ctx.unattended:
            fsec["unattended_data"] = True        # an interactive refresh reads the ladder and the vault records again
    sources["farm"] = fsec
    # agents + skills
    if keep("agents") and keep("skills"):
        aentries = [e for e in prev.get("entries") or [] if e.get("kind") in ("agent", "claude")]
        ssec = (prev.get("sources") or {}).get("skills") or {}
    else:
        aentries = collect_agents(ctx)
        ssec, sentries = collect_skills(ctx)
        aentries += sentries
    sources["skills"] = ssec
    # schedule, vault, claude_mcp, bridge
    if keep("schedule"):
        schsec = (prev.get("sources") or {}).get("schedule") or {}
        triggers, scheduled = prev.get("triggers") or [], prev.get("scheduled") or []
    else:
        schsec, triggers, scheduled = collect_schedule(ctx)
    sources["schedule"] = schsec
    pvault = (prev.get("sources") or {}).get("vault") or {}
    if keep("vault") or (pvault.get("state") == "ok" and not ctx.stale(pvault.get("fetched"), TTL_HOURS["vault"])):
        vsec, projects = pvault, (prev.get("choices") or {}).get("project", [])
    else:
        vsec, projects = collect_vault(ctx)
    sources["vault"] = vsec
    pmcp = (prev.get("sources") or {}).get("claude_mcp") or {}
    if keep("claude_mcp") or (pmcp.get("state") == "ok" and not ctx.stale(pmcp.get("fetched"), TTL_HOURS["claude_mcp"])):
        msec, avail = pmcp, prev.get("available_to_add") or []
    else:
        msec, avail = collect_claude_mcp(ctx)
    sources["claude_mcp"] = msec
    sources["bridge"] = (prev.get("sources") or {}).get("bridge") or {} if keep("bridge") else collect_bridge(ctx)
    cat.update({"sources": sources, "connections": conns, "format": fmt,
                "entries": sorted(entries + gentries + fentries + aentries, key=lambda e: e["key"]),
                "triggers": triggers, "scheduled": scheduled, "choices": {"project": projects},
                "suggestions": [], "held": [], "available_to_add": avail,
                "counts": {"dropped": {"strings": ctx.dropped["strings"], "entries": ctx.dropped["entries"],
                                       "suggestions": 0}, "cut": ctx.cut}})
    n_unfinished = sum(1 for c in conns if c.get("stale_budget"))
    if n_unfinished:
        cat["partial"] = "partial: %d connection%s not refreshed" % (n_unfinished, "" if n_unfinished == 1 else "s")
    mark_new(cat, prev)
    return cat


def finish_suggestions(cat, describe_pass=False, unattended=False, deadline=None):
    """The describer's labels, then the possible workflows (gt_workflow_compose.patterns) and the describer's validated
    compositions, when compose is installed. Nothing here may fail a refresh, and nothing here calls Claude. `deadline`
    (a time.monotonic() value) is the end of an --unattended refresh's budget: the describer stops there."""
    cmod = compose()
    apply_labels(cat)
    if cmod is None:
        return
    try:
        if describe_pass:
            cat["sources"]["describer"] = cmod.describe(cat, unattended=unattended, deadline=deadline)
            apply_labels(cat)
        sugg, dropped = cmod.patterns(cat)
        for extra in cmod.described_compositions(cat):
            if len(sugg) < cmod.IN_ALL:
                sugg.append(extra)
        cat["suggestions"] = sugg
        cat["counts"]["dropped"]["suggestions"] = dropped
    except Exception as e:                                           # noqa: BLE001
        cat["suggestions"] = []
        cat["sources"]["compose"] = {"state": "failed", "error": type(e).__name__}


def apply_labels(cat):
    """Labels the describer cached for the CURRENT ops_sha of a connection, validated again (R10) before they replace
    the programmatic ones."""
    cache = read_json_capped(path_of("describer-cache.json"), 4 << 20)
    shas = {(c.get("zone"), c.get("id")): c.get("ops_sha") for c in cat.get("connections") or []}
    labels = {}
    if isinstance(cache, dict) and isinstance(cache.get("entries"), dict):
        for key, rec in sorted(cache["entries"].items()):
            parts = key.split("|")
            if len(parts) >= 2 and isinstance(rec, dict) and isinstance(rec.get("labels"), dict):
                labels.setdefault((parts[0], parts[1]), {}).update(rec["labels"])
    for e in cat.get("entries") or []:
        if e.get("kind") == "lotr":
            sha = shas.get((e.get("zone"), e.get("connection")))
            lab = labels.get((e.get("connection"), sha), {}).get(e.get("op"))
            if lab is not None:
                e["label"] = choose_label(lab, e.get("tier"), e.get("op"))


def holds_question(held):
    ch = sum(h.get("write", 0) for h in held)
    sd = sum(h.get("consent", 0) for h in held)
    fl = sum(h.get("read", 0) for h in held if h.get("flagged"))
    parts = []
    if ch:
        parts.append("%d change%s" % (ch, "" if ch == 1 else "s"))
    if sd:
        parts.append("%d send%s" % (sd, "" if sd == 1 else "s"))
    if fl:
        parts.append("%d action%s of flagged connections" % (fl, "" if fl == 1 else "s"))
    where = ", ".join(sorted({h["connection"] for h in held}))
    return "Offer %s on %s?" % (" and ".join(parts) if len(parts) < 3 else ", ".join(parts[:-1]) + " and " + parts[-1],
                                where)


def status_line(cat):
    conns = [c for c in cat.get("connections") or [] if not c.get("gone")]
    ops = sum(1 for e in cat.get("entries") or [] if e.get("kind") == "lotr" and e.get("offered"))
    hrs = age_hours(cat.get("generated"))
    when = "just now" if hrs < 1 else ("%d h ago" % int(hrs) if hrs < 48 else "%d days ago" % int(hrs // 24))
    return "What this Mac can do: %d system%s, %d action%s, %s" % (
        len(conns), "" if len(conns) == 1 else "s", ops, "" if ops == 1 else "s", when)


def cmd_refresh(a):
    g = gtw()
    if tripped():
        msg = "gt is in its tripped state, so the catalog was not refreshed. It shows what was known at %s." % (
            (load_catalog() or {}).get("generated", "an earlier time"))
        sys.stderr.write(msg + "\n")
        return REFUSED
    try:
        with Lock():
            prev = load_catalog()
            ctx = Ctx(a, prev)
            cat = build(ctx)
            allowed = revoke_gone(load_allowed(), cat)
            apply_offering(cat, allowed)
            if allowed != load_allowed():
                save_allowed(allowed)
            cat = save_catalog(cat)                     # what was read is kept even if the question below is abandoned
            hist = diff_catalog(prev, cat, cat["generated"])
            append_history(hist)
            held = cat.get("held") or []
            asked = None
            if held and not ctx.unattended:
                q = holds_question(held)
                yes, why = g.present(q)
                asked = yes
                if yes:
                    rows = allowed
                    for h in held:
                        rows = record_allowance(rows, cat, h["zone"], h["connection"])
                    save_allowed(rows)
                    apply_offering(cat, rows)
            # the describer and the possible workflows come last, from what is offered NOW
            finish_suggestions(cat, describe_pass=ctx.wants("describer") and ctx.only in (None, "describer"),
                               unattended=ctx.unattended,
                               deadline=None if ctx.budget is None else ctx.t0 + ctx.budget)
            cat = save_catalog(cat)
            code = FAILED_SOURCE if ctx.failed else OK
            if getattr(a, "json", False):
                sys.stdout.write(json.dumps({"ok": code == OK, "generated": cat["generated"], "failed": ctx.failed,
                                             "partial": cat.get("partial"), "held": cat.get("held"),
                                             "history": hist, "status": status_line(cat)}, sort_keys=True) + "\n")
            else:
                lines = [status_line(cat)]
                if cat.get("partial"):
                    lines.append(cat["partial"])
                unr = [z for z, v in cat["sources"]["lotr"].get("zones", {}).items() if v.get("state") == "unreachable"]
                if unr:
                    lines.append("unreachable (kept the last good data): " + ", ".join(sorted(unr)))
                if cat["sources"]["lotr"].get("state") == "older-hub":
                    lines.append("Your LOTR hub is older and cannot list actions; search by words instead.")
                for f in ctx.failed:
                    lines.append("failed: " + f)
                if cat.get("held"):
                    lines.append("%d connection%s have actions not offered yet%s" % (
                        len(cat["held"]), "" if len(cat["held"]) == 1 else "s",
                        "" if asked else ": say yes at your next refresh, or run `gt_workflow_catalog.py allow CONN`"))
                sys.stdout.write("\n".join(lines) + "\n")
            return code
    except Refused as e:
        sys.stderr.write(str(e) + "\n")
        return REFUSED
    except SourceFailed as e:
        sys.stderr.write("catalog not written: %s\n" % e)
        return FAILED_SOURCE
    except OSError as e:
        sys.stderr.write("catalog not written (%s)\n" % type(e).__name__)
        return FAILED_SOURCE
    except ValueError as e:                         # includes UnicodeError and JSONDecodeError: an answer that cannot be kept
        sys.stderr.write("catalog not written: an answer could not be kept (%s)\n" % type(e).__name__)
        return FAILED_SOURCE


# ----------------------------------------------------------------------------------------------
# Read verbs: show, search, suggest, affected. They never write.
# ----------------------------------------------------------------------------------------------

def out(text=""):
    sys.stdout.write(text + "\n")


def err(text):
    sys.stderr.write(text + "\n")


def wrap72(text, indent=0, first=None, width=72):
    """`text` in lines of at most `width` columns, later lines indented `indent` (a word longer than the line is
    cut with an ellipsis, so a plan line never wraps in a phone console)."""
    pad = " " * indent
    lead = first if first is not None else pad
    words = str(text).split()
    lines, cur = [], lead
    for w in words:
        if len(w) > width - indent:
            w = w[:width - indent - 1] + "…"
        if cur.strip() and len(cur) + 1 + len(w) > width:
            lines.append(cur.rstrip())
            cur = pad + w
        else:
            cur += ("" if cur in (lead, pad) or not cur.strip() else " ") + w
    lines.append(cur.rstrip())
    return lines


def lotr_scope_ok():
    """S16: a read verb run by a process that is not at a terminal shows LOTR entries only when the gateway lets
    that same process list its connections (`lotr find ""` as itself). The gateway decides, not this script."""
    try:
        if gtw().has_terminal(sys.stdin):
            return True
    except Exception:                                                # noqa: BLE001
        pass
    lotr = lotr_script()
    if not lotr:
        return False
    st, obj = run_json(lotr_argv(lotr, None, "find", ""), timeout_for("find"))
    return st == "ok" and isinstance(obj, dict) and obj.get("ok") is not False and "results" in obj


def view_catalog(a=None, want_lotr=True):
    """-> (catalog or None, notes). Applies the S16 scope rule: without it the LOTR entries and connections are cut."""
    cat = load_catalog()
    notes = []
    if cat is None:
        return None, ["no catalog yet: run `gt_workflow_catalog.py refresh` (or ask Claude to discover)"]
    if want_lotr and not lotr_scope_ok():
        cat = dict(cat)
        cat["connections"] = []
        cat["held"] = []
        cat["available_to_add"] = []
        cat["entries"] = [e for e in cat.get("entries") or [] if e.get("kind") != "lotr"]
        cat["suggestions"] = [s for s in cat.get("suggestions") or [] if not s.get("systems")]
        notes.append("LOTR entries hidden: the gateway did not let this process list its connections")
    hrs = age_hours(cat.get("generated"))
    if hrs >= TTL_HOURS["connections"]:
        notes.append("catalog is %d h old (past its %d h TTL); run `gt_workflow_catalog.py refresh`"
                     % (int(hrs), TTL_HOURS["connections"]))
    if (cat.get("sources") or {}).get("lotr", {}).get("state") == "older-hub":
        notes.append("Your LOTR hub is older and cannot list actions; search by words instead.")
    return cat, notes


def cmd_show(a):
    cat, notes = view_catalog(a)
    if cat is None:
        out(notes[0])
        return OK
    zone = getattr(a, "zone", None)
    conns = [c for c in cat.get("connections") or [] if zone in (None, c.get("zone"))]
    ents = [e for e in cat.get("entries") or [] if e.get("kind") == "lotr" and zone in (None, e.get("zone"))]
    if a.conn and a.op:
        e = next((e for e in ents if e.get("connection") == a.conn and e.get("op") == a.op), None)
        if e is None:
            err("no action %s on %s in the catalog" % (a.op, a.conn))
            return REFUSED
        if getattr(a, "json", False):
            out(json.dumps(e, indent=1, sort_keys=True))
            return OK
        out("%s on %s (%s): %s%s" % (e["op"], e["connection"], e["zone"], e["tier"],
                                     "" if e.get("offered") else "  [not offered yet]"))
        for p in e.get("params") or []:
            out("  %-24s %-8s %s%s" % (p["name"], p["type"], "required" if p["required"] else "optional",
                                       (" one of " + ", ".join(p["enum"])) if p.get("enum") else ""))
        if e.get("output"):
            out("  gives: " + ", ".join(f["path"] for f in e["output"]))
        s = e.get("summary") or {}
        if s.get("text"):
            out("  " + s["text"] + ("  (written by the service)" if s.get("untrusted") else ""))
        return OK
    if a.conn:
        rows = [e for e in ents if e.get("connection") == a.conn]
        if not rows:
            err("%s is not in the catalog" % a.conn)
            return REFUSED
        if getattr(a, "json", False):
            out(json.dumps(rows, indent=1, sort_keys=True))
            return OK
        for e in rows:
            out("%-28s %-8s %s%s" % (e["op"], e["tier"], e.get("label") or "", "" if e.get("offered") else "  [not offered yet]"))
        for n in notes:
            out(n)
        return OK
    if getattr(a, "json", False):
        out(json.dumps({"status": status_line(cat), "connections": conns, "held": cat.get("held"),
                        "notes": notes, "counts": Counter(e["kind"] for e in cat.get("entries") or [])},
                       indent=1, sort_keys=True))
        return OK
    out(status_line(cat))
    for c in conns:
        out("  %-22s %-9s %-12s %3s actions  %s%s" % (c["id"], c["zone"], c.get("state"), c.get("ops"), c.get("offered"),
                                                        ("  gone since " + c["gone"]) if c.get("gone") else ""))
    kinds = Counter(e["kind"] for e in cat.get("entries") or [])
    out("  other: " + ", ".join("%d %s" % (n, k) for k, n in sorted(kinds.items()) if k != "lotr"))
    for h in cat.get("held") or []:
        out("  not offered yet on %s: %d change%s, %d send%s%s" % (
            h["connection"], h["write"], "" if h["write"] == 1 else "s", h["consent"], "" if h["consent"] == 1 else "s",
            " (flagged)" if h.get("flagged") else ""))
    for n in notes:
        out(n)
    return OK


def search_entries(cat, words, kind=None, tier=None, limit=25):
    """Ranked entries. Flagged connections are cut; MCP summaries do not take part (R8)."""
    flagged = {(c["zone"], c["id"]) for c in cat.get("connections") or [] if c.get("flagged") or c.get("gone")}
    docs, by_key = [], {}
    for e in cat.get("entries") or []:
        if e.get("kind") == "lotr" and (e.get("zone"), e.get("connection")) in flagged:
            continue
        if kind and (e.get("kind") != kind and not (kind == "connection" and False)):
            continue
        if tier and e.get("tier") != tier:
            continue
        docs.append((e["key"], entry_text(e)))
        by_key[e["key"]] = e
    if kind in (None, "connection") and not tier:
        for c in cat.get("connections") or []:
            if (c.get("zone"), c.get("id")) in flagged:
                continue
            k = "connection:%s:%s" % (c["zone"], c["id"])
            docs.append((k, conn_text(c)))
            by_key[k] = {"key": k, "kind": "connection", "connection": c["id"], "zone": c["zone"],
                         "label": c.get("service") or c["id"], "offered": c.get("offered") != "none"}
    return [(by_key[k], s) for k, s in rank(docs, words)[:limit]]


def cmd_search(a):
    cat, notes = view_catalog(a)
    if cat is None:
        out(notes[0])
        return OK
    hits = search_entries(cat, " ".join(a.words), kind=a.kind, tier=a.tier)
    if getattr(a, "json", False):
        out(json.dumps([dict(e, score=s) for e, s in hits], indent=1, sort_keys=True))
        return OK
    if not hits:
        out("nothing in the catalog matches those words")
    for e, s in hits:
        where = "%s %s" % (e.get("connection") or "", e.get("op") or e.get("script") or e.get("class") or
                           e.get("name") or e["key"])
        out("%-8s %-8s %s%s" % (e["kind"], e.get("tier") or "", where.strip(),
                                 "" if e.get("offered", True) else "  [not offered yet]"))
    for n in notes:
        out(n)
    return OK


def suggestion_view(s):
    return {k: s.get(k) for k in ("id", "pattern", "origin", "title", "why", "systems", "schedulable")}


def cmd_suggest(a):
    cat, notes = view_catalog(a)
    if cat is None:
        out(notes[0])
        return OK
    sugg = list(cat.get("suggestions") or [])
    goal = " ".join(a.goal or [])
    limit = max(1, min(int(a.limit), 60))
    if goal.strip():
        docs = [(s["id"], " ".join([s.get("title") or "", s.get("why") or "", s.get("pattern") or ""] +
                                   [(x.get("op") or "") + " " + (x.get("connection") or "") for x in s.get("systems") or []]))
                for s in sugg]
        order = [k for k, _s in rank(docs, goal)]
        by = {s["id"]: s for s in sugg}
        sugg = [by[k] for k in order]
        sl = [e for e, _s in search_entries(cat, goal, limit=25) if e.get("kind") != "connection"]
    else:
        sl = []
    sugg = sugg[:limit]
    if getattr(a, "json", False):
        out(json.dumps({"suggestions": [dict(suggestion_view(s), workflow=s.get("workflow")) for s in sugg],
                        "entries": sl, "notes": notes}, indent=1, sort_keys=True))
        return OK
    if not sugg:
        out("no suggestions yet" if not goal else "nothing in the catalog suggests that; try `search`")
    for i, s in enumerate(sugg, 1):
        for line in wrap72("%s [%s%s]" % (s["title"], s.get("pattern"), ", can run on its own" if s.get("schedulable") else ""),
                           indent=4, first="%2d. " % i):
            out(line)
    for n in notes:
        out(n)
    return OK


def workflows_in_use():
    """Your own workflows as {name: doc}."""
    g = gtw()
    out_ = {}
    for n in g.user_names():
        doc, e = g.load_user(n)
        if isinstance(doc, dict) and not e:
            out_[n] = doc
    return out_


def affected_rows(cat):
    """[(workflow, step id, why)] for steps naming a removed op, a connection that is gone or disabled, a tier-changed
    op, or a farm class with no local verdict."""
    g = gtw()
    by_conn = {}
    for c in cat.get("connections") or []:
        by_conn.setdefault(c["id"], []).append(c)
    ops = {}
    for e in cat.get("entries") or []:
        if e.get("kind") == "lotr":
            ops[(e["connection"], e["op"])] = e
    farm = {e["class"]: e for e in cat.get("entries") or [] if e.get("kind") == "farm"}
    rows = []
    for name, doc in sorted(workflows_in_use().items()):
        try:
            steps = [s for s in flat_steps_of(g, doc).get("steps") or [] if isinstance(s, dict)]
        except Exception:                                            # noqa: BLE001
            steps = [s for s in doc.get("steps") or [] if isinstance(s, dict)]
        for s in steps:
            sid = s.get("id")
            if s.get("kind") == "lotr":
                cs = by_conn.get(s.get("connection"))
                if not cs or all(c.get("gone") for c in cs):
                    rows.append((name, sid, "%s is gone or disabled" % s.get("connection")))
                    continue
                c = cs[0]
                e = ops.get((s.get("connection"), s.get("op")))
                if e is None and c.get("listed") == "fresh":
                    rows.append((name, sid, "%s has no action called %s any more" % (s.get("connection"), s.get("op"))))
                elif e is not None and e.get("tier") != s.get("tier") and not e.get("tier_by_args") \
                        and c.get("listed") == "fresh":
                    rows.append((name, sid, "%s is now a %s action, but the step says %s"
                                 % (s.get("op"), e.get("tier"), s.get("tier"))))
            elif s.get("kind") == "farm":
                cls = s.get("class") or "extract"
                f = farm.get(cls)
                if f is not None and not local_fit(f):
                    rows.append((name, sid, "no local engine has a current verdict for %s" % cls))
    return rows


def cmd_affected(a):
    cat, notes = view_catalog(a, want_lotr=False)
    if cat is None:
        out(notes[0])
        return OK
    rows = affected_rows(cat)
    if getattr(a, "json", False):
        out(json.dumps([{"workflow": w, "step": s, "why": y} for w, s, y in rows], indent=1))
        return OK
    if not rows:
        out("none of your workflows is affected")
    for w, s, y in rows:
        for line in wrap72("%s step %s: %s" % (w, s, y), indent=4):
            out(line)
    return OK


# ----------------------------------------------------------------------------------------------
# plan: the catalog check (5.5), C1-C11, before a draft is saved
# ----------------------------------------------------------------------------------------------

H2_TEXT = ("A new workflow cannot carry a shell step, owner_shell, approvals, a schedule or a remote engine step. "
           "Save it without them, then set them at your terminal.")


def locked_tiles(doc):
    """The tiles a draft may not carry (S8): what gt_ui.workflow_locked names (schedule, shell anywhere including a
    loop body, owner_shell, approval, unreadable) plus `remote: true` on a farm step. Fails closed."""
    if not isinstance(doc, dict):
        return ["unreadable"]
    out_ = []
    if doc.get("schedule") is not None and doc.get("schedule") is not False:
        out_.append("schedule")
    steps = doc["steps"] if "steps" in doc else []
    bodies = []
    if not isinstance(steps, list) or not all(isinstance(s, dict) for s in steps):
        out_.append("unreadable")
        steps = []
    for s in steps:
        if s.get("kind") == "loop":
            body = s.get("body")
            if not isinstance(body, list) or not all(isinstance(b, dict) for b in body):
                if "unreadable" not in out_:
                    out_.append("unreadable")
                continue
            bodies += body
    everything = steps + bodies
    # fix pass of 2b-1: the EXPANDED document's steps too, so a chain's callee shell or remote step is seen; a
    # document that cannot be expanded keeps what the file shows (its problem is reported by check_workflow)
    try:
        flat = [s for s in flat_steps_of(gtw(), doc).get("steps") or [] if isinstance(s, dict)]
    except Exception:                                                # noqa: BLE001
        flat = []
    for s in list(flat):
        if s.get("kind") == "loop" and isinstance(s.get("body"), list):
            flat += [b for b in s["body"] if isinstance(b, dict)]
    everything = everything + flat
    if any("shell" in s for s in everything):
        out_.append("shell")
    if doc.get("owner_shell") is not None and doc.get("owner_shell") is not False:
        out_.append("owner_shell")
    if "approvals" in doc:
        out_.append("approval")
    if any(s.get("kind") == "farm" and s.get("remote") not in (None, False) for s in everything):
        out_.append("remote")
    if any(_names_farm_hosted(s) for s in everything):
        out_.append("farm-hosted")
    return out_


def _names_farm_hosted(step):
    """A step whose `engines` names farm-hosted anywhere (D8 X54: the hosted rung is a terminal-only choice)."""
    if not isinstance(step, dict) or "engines" not in step:
        return False
    todo = [step.get("engines")]
    while todo:
        v = todo.pop()
        if isinstance(v, str):
            if v == "farm-hosted":
                return True
        elif isinstance(v, dict):
            todo.extend(v.values())
        elif isinstance(v, (list, tuple)):
            todo.extend(v)
    return False


def default_zone(cat):
    """The zone a step with no `zone` runs in: the one the gateway reported for the default home, else a guess."""
    src = (cat.get("sources") or {}).get("lotr", {})
    z = src.get("zones") or {}
    if isinstance(src.get("default_zone"), str) and src["default_zone"] in z:
        return src["default_zone"]
    for name, v in sorted(z.items()):
        if v.get("home") == "default":
            return name
    return "personal" if "personal" in z else (sorted(z)[0] if z else None)


def catalog_fresh(cat):
    return age_hours(cat.get("generated")) < TTL_HOURS["connections"] and \
        (cat.get("sources") or {}).get("lotr", {}).get("state") in ("ok", "partial")


def step_system(cat, step):
    """-> (connection row or None, [entries of that connection]) for a lotr step. A step runs in its own zone, or in the
    default zone when it names none (that is what `gt_workflow.py` does): the connection must be there."""
    zone = step.get("zone") or default_zone(cat)
    rows = [c for c in cat.get("connections") or [] if c.get("id") == step.get("connection")]
    row = next((c for c in rows if c.get("zone") == zone), None)
    if row is None:
        return None, []
    return row, [e for e in cat.get("entries") or [] if e.get("kind") == "lotr" and e.get("connection") == row["id"]
                 and e.get("zone") == row["zone"]]


def refs_in(value):
    return [r for r in re.findall(r"\{\{\s*([^{}]*?)\s*\}\}", json.dumps(value))]


def check_workflow(doc, cat, online_fresh=None):
    """-> (problems, notices) as [{code, step, text}]. `cat` may be None (no catalog: only C9 and C11 apply).
    online_fresh: a set of connection ids whose ops were just listed (`plan --online`): C1-C4 are problems for them."""
    g = gtw()
    problems, notices = [], []

    def add(level, code, step, text):
        (problems if level == "problem" else notices).append({"code": code, "step": step, "text": text})
    for p in g.validate_workflow(doc):
        add("problem", "C9", None, p)
    tiles = locked_tiles(doc)
    if tiles:
        add("problem", "C9", None, "%s (found: %s)" % (H2_TEXT, ", ".join(tiles)))
    try:
        steps = [s for s in flat_steps_of(g, doc).get("steps") or [] if isinstance(s, dict)]
    except Exception:                                                # noqa: BLE001
        steps = [s for s in (doc.get("steps") if isinstance(doc, dict) else None) or [] if isinstance(s, dict)]
    scheduled_names = {j["job"] for j in (cat or {}).get("scheduled") or []}
    will_schedule = isinstance(doc, dict) and (bool(doc.get("schedule")) or ("workflow-%s" % doc.get("name")) in scheduled_names)
    inputs = {d.get("name"): d for d in (doc.get("inputs") if isinstance(doc, dict) else None) or [] if isinstance(d, dict)}
    # C11: an input with a default feeds a write or consent arg
    for s in steps:
        if s.get("kind") == "lotr" and s.get("tier") in ("write", "consent"):
            for r in refs_in(s.get("args") or {}):
                m = re.match(r"^inputs\.([a-z][a-z0-9_]*)", r)
                if m and inputs.get(m.group(1), {}).get("default") is not None:
                    add("notice", "C11", s.get("id"), "an input with a default (%s) is used by a write or send: an "
                        "approval does not cover this default until AH1 ships; remove the default or re-approve "
                        "after changing it" % m.group(1))
    if cat is None:
        add("notice", "C8", None, "there is no catalog yet, so connections and actions were not checked; run "
            "`gt_workflow_catalog.py refresh`")
        return problems, notices
    cat_fresh = catalog_fresh(cat)
    if not cat_fresh:
        add("notice", "C8", None, "the catalog is older than %d h (or its LOTR source is not ok), so the checks "
            "against it are notices; run `refresh` or `plan --online`" % TTL_HOURS["connections"])
    farm = {e["class"]: e for e in cat.get("entries") or [] if e.get("kind") == "farm"}
    agents = {e["name"] for e in cat.get("entries") or [] if e.get("kind") == "agent"}
    runs = {(e.get("script"), tuple(e.get("args") or [])): e for e in cat.get("entries") or [] if e.get("kind") == "run"}
    for s in steps:
        sid, kind = s.get("id"), s.get("kind")
        if kind == "lotr":
            row, ents = step_system(cat, s)
            fresh = (cat_fresh and row is not None and row.get("listed") == "fresh") or \
                (online_fresh is not None and s.get("connection") in online_fresh)
            lvl = "problem" if fresh else "notice"
            if row is None:
                add("problem" if cat_fresh else "notice", "C1", sid,
                    "%s is not a connection on this Mac%s" % (
                        s.get("connection"), (" (zone %s)" % s["zone"]) if s.get("zone") else
                        " in the default zone (%s); give the step a zone" % (default_zone(cat) or "none")))
                continue
            if row.get("gone"):
                add("problem" if cat_fresh else "notice", "C1", sid, "%s is gone or disabled" % s.get("connection"))
                continue
            if row.get("state") in ("needs sign-in", "error", "needs_login"):
                add("notice", "C7", sid, "%s needs attention (%s)%s" % (
                    s.get("connection"), row.get("state"), (": " + row["fix"]) if row.get("fix") else ""))
            e = next((x for x in ents if x.get("op") == s.get("op")), None)
            if e is None:
                close = difflib.get_close_matches(str(s.get("op")), [x.get("op") for x in ents], n=1, cutoff=0.5)
                if row.get("listed") in ("fresh",) or online_fresh is not None and s.get("connection") in online_fresh:
                    add(lvl, "C2", sid, "%s has no action called %s.%s" % (
                        s.get("connection"), s.get("op"), (" Did you mean %s?" % close[0]) if close else ""))
                else:
                    add("notice", "C2", sid, "%s's actions could not be listed, so %s was not checked"
                        % (s.get("connection"), s.get("op")))
                continue
            if not e.get("offered"):
                add(lvl if row.get("listed") == "fresh" else "notice", "C1", sid,
                    "%s can change things, and you have not said yes to that yet. Say yes at your next refresh, or "
                    "run `gt_workflow_catalog.py allow %s`." % (s.get("connection"), s.get("connection"))
                    if e.get("tier") != "read" else
                    "%s is held (flagged): run `gt_workflow_catalog.py allow %s`" % (s.get("connection"), s.get("connection")))
            if e.get("tier") != s.get("tier"):
                add("notice" if e.get("tier_by_args") else lvl, "C3", sid,
                    "the catalog says %s is a %s action, but the step says %s" % (s.get("op"), e.get("tier"), s.get("tier")))
            args = s.get("args") if isinstance(s.get("args"), dict) else {}
            for p in e.get("params") or []:
                if p.get("required") and p["name"] not in args:
                    add(lvl, "C4", sid, "%s needs %s, which the step does not give" % (s.get("op"), p["name"]))
            known = {p["name"] for p in e.get("params") or []}
            if known:
                for k in sorted(set(args) - known):
                    add("notice", "C4", sid, "%s takes no argument called %s" % (s.get("op"), k))
        elif kind == "farm":
            cls = s.get("class") or "extract"
            f = farm.get(cls)
            if f is None or not local_fit(f):
                add("notice", "C5", sid, "No local engine is ready for %s, so this step waits for Claude each time." % cls
                    + (" It parks every scheduled run." if will_schedule else ""))
        elif kind == "agent":
            if agents and s.get("agent") not in agents:
                add("notice", "C6", sid, "the catalog does not list an agent called %s" % s.get("agent"))
        elif kind == "run":
            sc = s.get("script")
            sub = (s.get("args") or [None])[0] if isinstance(s.get("args"), list) else None
            e = runs.get((sc, (sub,))) or runs.get((sc, ()))
            if will_schedule and ((e or {}).get("needs_vault") or "{{vault}}" in json.dumps(s.get("args") or [])):
                add("notice", "C10", sid, "macOS scheduled jobs cannot read the vault, and %s does" % sc)
    return problems, notices


STEP_WORD = {"read": "READ", "write": "CHANGE", "consent": "SEND"}


def plan_rows(doc, cat, notices_by_step):
    """[(id, what, how)] in plain words for the plan lines."""
    g = gtw()
    rows = []
    try:
        steps = [s for s in flat_steps_of(g, doc).get("steps") or [] if isinstance(s, dict)]
    except Exception:                                                # noqa: BLE001
        steps = []
    approved = {}
    for s in steps:
        kind = s.get("kind")
        if kind == "lotr":
            word = STEP_WORD.get(s.get("tier"), "CALL")
            what = "%s %s %s" % (word, s.get("connection"), s.get("op"))
            if s.get("tier") == "read":
                how = "runs on its own"
            elif s.get("tier") == "write":
                how = ("waits for you every run (its arguments come from an earlier step)"
                       if g.write_args_from_steps(s) else "needs your approval to run alone")
            else:
                how = "always waits for you"
        elif kind == "farm":
            local = not any(n["code"] == "C5" for n in notices_by_step.get(s.get("id"), []))
            what = "ASK a local engine (%s)" % (s.get("class") or "extract")
            how = "runs here" if local else "waits for Claude"
        elif kind == "run":
            what = "RUN %s %s" % (s.get("script") or "a shell command", " ".join(s.get("args") or []))
            how = "runs on its own"
        elif kind == "claude":
            what, how = "ASK Claude", "waits for Claude"
        elif kind == "agent":
            what, how = "ASK agent %s" % s.get("agent"), "waits for the agent"
        elif kind == "you":
            what, how = "ASK you", "waits for you"
        else:
            what, how = kind or "?", ""
        rows.append((s.get("id"), what.strip(), how))
    return rows


def plan_lines(doc, cat, problems, notices):
    nb = {}
    for n in notices:
        nb.setdefault(n.get("step"), []).append(n)
    lines = []
    for i, (sid, what, how) in enumerate(plan_rows(doc, cat, nb), 1):
        first = "%2d. %-12s" % (i, sid[:12] if sid else "")
        lines += wrap72(what, indent=16, first=first + " ")
        if how:
            lines += wrap72(how, indent=16)
    lines.append("")
    if problems:
        lines.append("Problems:")
        for p in problems:
            lines += wrap72("%s%s: %s" % (p["code"], (" step " + p["step"]) if p.get("step") else "", p["text"]), indent=4,
                            first="  ")
    if notices:
        lines.append("Notices:")
        for n in notices:
            lines += wrap72("%s%s: %s" % (n["code"], (" step " + n["step"]) if n.get("step") else "", n["text"]), indent=4,
                            first="  ")
    if not problems and not notices:
        lines.append("The catalog has no complaint.")
    return lines


def systems_touched(doc, cat):
    g = gtw()
    seen = {}
    try:
        steps = [s for s in flat_steps_of(g, doc).get("steps") or [] if isinstance(s, dict)]
    except Exception:                                                # noqa: BLE001
        steps = []
    runs = {(e.get("script"), tuple(e.get("args") or [])): e for e in (cat or {}).get("entries") or []
            if e.get("kind") == "run"}
    for s in steps:
        if s.get("kind") == "lotr":
            row = step_system(cat, s)[0] if cat else None
            z = (row or {}).get("zone") or s.get("zone") or (default_zone(cat or {}) if cat else "") or ""
            d = seen.setdefault(("lotr", z, s.get("connection")), {"system": s.get("connection"), "zone": z,
                                                                   "uses": set()})
            d["uses"].add({"read": "reads", "write": "changes", "consent": "sends"}.get(s.get("tier"), "calls"))
        elif s.get("kind") == "farm":
            d = seen.setdefault(("farm", "", ""), {"system": "a farm engine", "zone": "", "uses": set()})
            d["uses"].add("runs on a remote engine" if s.get("remote") else "runs locally")
        elif s.get("kind") == "run":
            sub = (s.get("args") or [None])[0] if isinstance(s.get("args"), list) else None
            e = runs.get((s.get("script"), (sub,))) or runs.get((s.get("script"), ()))
            eff = (e or {}).get("effect")
            if eff == "change" or s.get("script") not in {k[0] for k in runs}:
                d = seen.setdefault(("vault", "", ""), {"system": "your vault", "zone": "", "uses": set()})
                d["uses"].add("changes your vault")
    return [{"system": v["system"], "zone": v["zone"], "uses": sorted(v["uses"])} for v in seen.values()]


def online_refresh(doc, cat):
    """plan --online: list the ops of each connection the draft uses (`lotr ops`), and put them in a copy of the catalog.
    -> (copy, set of connection ids listed now)."""
    g = gtw()
    lotr = lotr_script()
    if not lotr:
        return cat, set()
    cat = copy.deepcopy(cat) if cat else None
    if cat is None:
        return None, set()
    ctx = Ctx(argparse.Namespace(), cat)
    listed = set()
    try:
        steps = [s for s in flat_steps_of(g, doc).get("steps") or [] if isinstance(s, dict) and s.get("kind") == "lotr"]
    except Exception:                                                # noqa: BLE001
        steps = []
    for s in steps:
        row, _ents = step_system(cat, s)
        if row is None or s["connection"] in listed:
            continue
        via_default = (cat.get("sources", {}).get("lotr", {}).get("zones", {}).get(row["zone"]) or {}).get("home") == "default"
        state, got, meta = fetch_ops(lotr, row["zone"], via_default, row["id"], row.get("service") or "", ctx)
        if state == "fresh":
            cat["entries"] = [e for e in cat["entries"] if not (e.get("kind") == "lotr" and e.get("connection") == row["id"]
                                                                and e.get("zone") == row["zone"])] + got
            row["listed"] = "fresh"
            for e in got:
                e["offered"] = True if e["tier"] == "read" else any(
                    a_.get("connection") == row["id"] and (a_.get("tiers_seen") or {}).get(e["op"]) == e["tier"]
                    for a_ in load_allowed())
            listed.add(row["id"])
    return cat, listed


def cmd_plan(a):
    g = gtw()
    try:
        with open(a.file, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError) as e:
        err("%s is not readable JSON (%s)" % (a.file, type(e).__name__))
        return REFUSED
    cat, notes = view_catalog(a)
    cat = cat if cat is not None else None
    fresh_ids = None
    if getattr(a, "online", False) and cat is not None:
        cat, fresh_ids = online_refresh(doc, cat)
    problems, notices = check_workflow(doc, cat, fresh_ids)
    for n in notes[1:] if cat is None else notes:
        if n.startswith("LOTR entries hidden"):
            notices.append({"code": "C8", "step": None, "text": n})
    if getattr(a, "json", False):
        # fix pass of 2b-1: the one expansion (a chain's callees read by the engine's hook); one that cannot be built is
        # already a C9 problem above, and is "invalid" here, never a traceback
        exp, bad = g.expand_checked(doc) if isinstance(doc, dict) else (None, "invalid")
        ok_sched, why = g.schedulable(doc, exp) if not bad and not g.validate_workflow(doc, exp) else (False, ["invalid"])
        out(json.dumps({"ok": not problems, "problems": problems, "notices": notices,
                        "systems": systems_touched(doc, cat), "schedulable": {"ok": ok_sched, "why": why}},
                       indent=1, sort_keys=True))
        return PROBLEMS if problems else OK
    for line in plan_lines(doc, cat, problems, notices):
        out(line)
    sysd = systems_touched(doc, cat)
    if sysd:
        out("Systems it touches:")
        for s in sysd:
            for line in wrap72("%s%s: %s" % (s["system"], (" (%s)" % s["zone"]) if s["zone"] else "", ", ".join(s["uses"])),
                               indent=4, first="  "):
                out(line)
    return PROBLEMS if problems else OK


# ----------------------------------------------------------------------------------------------
# allow
# ----------------------------------------------------------------------------------------------

def cmd_allow(a):
    g = gtw()
    if not ident_ok("conn", a.conn):
        err("'%s' is not a connection name" % clean_text(a.conn, 40))
        return REFUSED
    if a.zone is not None and not ident_ok("zone", a.zone):
        err("'%s' is not a zone name" % clean_text(a.zone, 40))
        return REFUSED
    try:
        with Lock():
            cat = load_catalog()
            if cat is None:
                err("there is no catalog yet; run `gt_workflow_catalog.py refresh` first")
                return REFUSED
            rows = [c for c in cat.get("connections") or [] if c.get("id") == a.conn and a.zone in (None, c.get("zone"))]
            if not rows:
                err("%s is not in the catalog%s" % (a.conn, (" (zone %s)" % a.zone) if a.zone else ""))
                return REFUSED
            if len(rows) > 1:
                err("%s is in several zones (%s); say which with --zone" % (a.conn, ", ".join(sorted(c["zone"] for c in rows))))
                return REFUSED
            c = rows[0]
            allowed = load_allowed()
            if a.revoke:                                             # only narrows: no question
                allowed = [r for r in allowed if not (r.get("zone") == c["zone"] and r.get("connection") == c["id"])]
                save_allowed(allowed)
                msg = "revoked: %s's changes and sends are not offered any more" % a.conn
            else:
                held = next((h for h in apply_offering(copy.deepcopy(cat), allowed) if h["connection"] == c["id"]
                             and h["zone"] == c["zone"]), None)
                q = holds_question([held]) if held else "Offer the actions of %s?" % c["id"]
                yes, why = g.present(q)
                if not yes:
                    err("not allowed: " + why)
                    return REFUSED
                allowed = record_allowance(allowed, cat, c["zone"], c["id"])
                save_allowed(allowed)
                msg = "allowed: %s's actions are offered" % a.conn
            apply_offering(cat, allowed)
            finish_suggestions(cat)
            save_catalog(cat)
            out(msg)
            return OK
    except Refused as e:
        err(str(e))
        return REFUSED
    except (SourceFailed, OSError) as e:
        err("not saved: %s" % (e if isinstance(e, SourceFailed) else type(e).__name__))
        return FAILED_SOURCE


# ----------------------------------------------------------------------------------------------
# command line
# ----------------------------------------------------------------------------------------------

def build_parser():
    p = argparse.ArgumentParser(prog="gt_workflow_catalog.py", description="what this Mac can do, as one advisory catalog")
    sub = p.add_subparsers(dest="cmd")
    sub.required = True
    r = sub.add_parser("refresh", help="gather every source into the catalog")
    r.add_argument("--source", choices=("lotr", "gt", "farm", "agents", "skills", "schedule", "vault", "claude_mcp", "bridge", "describer"))
    r.add_argument("--force", action="store_true", help="read every source again, whatever its age")
    r.add_argument("--unattended", action="store_true",
                   help="no prompt, no vault, no ladder-table, 300 s budget, nothing new offered (for a scheduled run)")
    r.add_argument("--json", action="store_true")
    r.set_defaults(fn=cmd_refresh)
    s = sub.add_parser("show", help="the catalog, a connection, or one action")
    s.add_argument("conn", nargs="?")
    s.add_argument("op", nargs="?")
    s.add_argument("--zone")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_show)
    q = sub.add_parser("search", help="rank the entries against some words")
    q.add_argument("words", nargs="+")
    q.add_argument("--kind")
    q.add_argument("--tier", choices=("read", "write", "consent"))
    q.add_argument("--json", action="store_true")
    q.set_defaults(fn=cmd_search)
    g_ = sub.add_parser("suggest", help="possible workflows, ranked by a goal")
    g_.add_argument("goal", nargs="*")
    g_.add_argument("--limit", type=int, default=25)
    g_.add_argument("--json", action="store_true")
    g_.set_defaults(fn=cmd_suggest)
    pl = sub.add_parser("plan", help="check a draft against the catalog before it is saved")
    pl.add_argument("file")
    pl.add_argument("--online", action="store_true", help="list each connection's actions now (lotr ops) first")
    pl.add_argument("--json", action="store_true")
    pl.set_defaults(fn=cmd_plan)
    al = sub.add_parser("allow", help="offer one connection's changes and sends (asks you at a terminal)")
    al.add_argument("conn")
    al.add_argument("--zone")
    al.add_argument("--revoke", action="store_true")
    al.set_defaults(fn=cmd_allow)
    af = sub.add_parser("affected", help="your workflows the last refresh affects")
    af.add_argument("--json", action="store_true")
    af.set_defaults(fn=cmd_affected)
    # D8 review round 2: no option is taken by a prefix (`plan FILE --on` is not --online), so the lockdown rows and
    # gt_workflow.py's closed forms match the words that run, letter for letter
    p.allow_abbrev = False
    for child in sub.choices.values():
        child.allow_abbrev = False
    return p


def main(argv=None):
    a = build_parser().parse_args(argv)
    try:
        return a.fn(a)
    except Refused as e:
        err(str(e))
        return REFUSED


if __name__ == "__main__":
    sys.exit(main())
