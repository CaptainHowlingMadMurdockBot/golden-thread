#!/usr/bin/env python3
"""gt_review_loop.py -- the programmatic build, review and release loop: the scripts between the models.

    gt_review_loop.py init     ITEM --item FILE (--derived FILE | --no-derived) [--ladder TSV | --no-ladder]
                               [--calibrations DIR | --no-calibrations] [--validators TSV] [--prices JSON]
                               [--farm-services FILE | --no-farm-services] [--shadow-record JSON]
    gt_review_loop.py next     ITEM [--reach FILE] [--json]
    gt_review_loop.py snapshot ITEM --round N [--force]
    gt_review_loop.py scope    ITEM --round N
    gt_review_loop.py failing-first ITEM --round N
    gt_review_loop.py classify-packet ITEM --round N
    gt_review_loop.py decide   ITEM (--round N | --current) [--render [--vault V] [--path REL]]
    gt_review_loop.py render   ITEM [--print | --vault V [--path REL] [--dry-run]]
    gt_review_loop.py replay   (FIXTURE_DIR | ITEM)
    gt_review_loop.py status   ITEM [--json] | --hook
    gt_review_loop.py packet   ITEM --round N [--narrow | --full]
    gt_review_loop.py defer    ITEM --finding R<n>:<review>:<id> --reason TEXT
    gt_review_loop.py answer   ITEM (--continue [--budget N] | --redesign | --drop) [--answer-proof FILE]
    gt_review_loop.py shadow-check --fixture FILE [--run FILE ...] [--json]
    gt_review_loop.py shadow   ITEM --fixture FILE --run FILE --run FILE --run FILE [--engine NAME]
    gt_review_loop.py import-ledger ITEM --ledger FILE
    gt_review_loop.py start    ITEM                                    (P8; exit 3 = queued)
    gt_review_loop.py claim    --external NAME --paths PATH [PATH ...]
    gt_review_loop.py release  NAME --lead
    gt_review_loop.py gate     ITEM --round N [--wait S] [--wall S]     (exit 3 = a job still running)
    gt_review_loop.py merge    ITEM [--wait S] [--wall S]               (exit 3 = queued or running)
    gt_review_loop.py journal
    gt_review_loop.py hygiene  --tree DIR [--tree DIR ...] [--since EPOCH | --item ITEM --round N]
    gt_review_loop.py record-baseline  --tree BASE [--kit REL] [--tests LIST]
    gt_review_loop.py seatbelt-qualify --tree BASE [--kit REL] [--tests LIST]
    gt_review_loop.py work     ITEM --round N --role build|review [--wall S]   (P7)
    gt_review_loop.py tick     [--window ID]                           (P7: the launchd tick's duty; D2's pump)
    gt_review_loop.py run-item ITEM [--window ID]                      (P7; exit 3 = run.lock held)

WHAT THIS IS (design-27 D7, package S3, revision 5). A model builds, reviews and redesigns; a cheap classifier labels
findings; THIS script does the rest of one review round: it plans the round (`next`), checks the round's evidence,
resolves every finding to a problem family, counts strikes and churn, picks the next rung, and writes one
hash-chained row per round (`decide`). It never calls a model: every label it uses was written by a classifier, the
lead or a triage agent, and is checked against fixed rules before it is used. `render` turns the rows into a vault
page through gt's write queue (it never writes the vault itself).

STATE. ~/.claude/golden-thread/review/<ITEM>/ (mode 700; GT_REVIEW_ROOT moves it, for tests):
    inputs/            copied at `init` and hashed (inputs.sha256): item.json, validators.tsv, farm-ladder.tsv,
                       calibrations/*.md, gt_model_prices.json, derived.txt, farm-services.md. Never changed
                       after init: every command refuses when the hash differs, so a launchd job never reads the
                       vault and an edit is seen.
    shadow-record.json the P-shadow result (outside inputs/), hashed into every row
    plans.jsonl        hash-chained: the sha256 of each round's plan.json (at `next`) and review packet (at `packet`)
    ledger.jsonl       hash-chained rows: kind round | wait | answer (and hand rows / legacy_note from import-ledger)
    families.jsonl     hash-chained, append-only: mint | finding | conflict events
    deferred.jsonl     deferred lows (anchor + reason), sent in every reviewer packet
    rendered.jsonl     what `render` queued for each row (queued | refused)
    blobs/             content of every file under `writes` at each snapshot (content-addressed)
    rounds/<n>/        plan.json (written once by `next`), review-packet.json, snapshot.json, builder.json,
                       reviews/<name>.json + <name>.bind.json, labels.json, gates.json, gates.d/*.json,
                       classifier.json, agents.json, failing_first.json, jobs/, decide-input.json

THE ROUND (what the lead, and later the review-loop workflow, does):
    next -> build (agent) -> snapshot + scope (+ failing-first) + other gates -> packet -> review (agent, its
    first turn carrying the packet's sha256) -> labels -> decide
`decide` exits 0 when the loop stops (clean, a park, or a wait for a running job) and 1 when another round follows;
2 means it refused (the message says what is missing). `next` exits 2 when the last planned round has no row, the
item is parked or closed, or the last row's vault copy was refused.

LABELS (4.2). The classifier outputs only {"family": <listed id>|NEW, "repeat_of": <listed finding id>|null};
anything else is malformed. Its labels are used unconfirmed only when the item's shadow-record.json says the P-shadow
gate passed (every label right on three identical runs over a fixture with the three 0.23 hand families and the
four adversarial kinds) AND the last 20 live labels made beside the lead's matched; until then the lead's label is
used and each classifier label is compared with it. Rules, first match wins: repeat_of -> that finding's family; a
listed family is kept only if its anchors share a file with the finding (else triage); NEW joins a family that
blocked last round at the same (file, symbol), or in that family's file when its old symbol has vanished; else a new
family is minted. Same anchor, different families in one round: all take the lowest ordinal, logged.
No text similarity is used. A finding outside `writes` never blocks: it is filed for research.md.

DECISION (4.3). Family strike = a round with a blocking finding at an unchanged rung and mode; a gate family
(gate:<kind>:<file>) strikes once per failing round. Blocking count = blocking anchors + failing gate families.
Churn strikes when no family is at 2 and the count is not below this rung's low. 3 strikes: climb one rung (fresh
context, the whole family as the packet); at Top (fable) redesign at min(max(start+1, sonnet), fable); in redesign
k one rung up; 3 strikes on Top's redesign, or churn 3, parks for the owner; spend >= budget parks (75 % warns).
A park never closes an item: only `answer` at the owner's own terminal does.

P7 (the review-loop starter's work, the tick, run-item, parks.json, status --hook): see the section "P7" below.
P8 (clones, jobs, gates, the staging merge): see the section "P8" below. Clones, staging and gate trees live in
~/gt-worktrees/review/; locks.json, merge.lock, merge-queue.jsonl, merge-journal/, baselines/ and seatbelt/ in the
review root; an item gains clone.json, merge.json, merge/ and rounds/<n>/jobs/ (detached jobs: <name>.pending,
.spec.json, .json with pid and start time, .done, .log). P8 decisions are hash-chained `event` rows (merged, park,
merge-failed). GT_REVIEW_LOCK_WAIT (seconds, default 30) bounds the wait for merge.lock.

Exit codes: 0 ok / the loop stops | 1 another round (decide), a gate failed (scope, failing-first, gate), a refused
vault copy (render), a staging gate failed (merge) | 2 refused or unusable input | 3 queued or still running (P8).
"""
from __future__ import annotations

import argparse
import contextlib
import copy
import datetime
import difflib
import glob as _glob
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True        # the tree under review may hold this module: never leave a .pyc in it
HERE = os.path.dirname(os.path.abspath(__file__))
V = 1
GENESIS = "0" * 64
TOP = "fable"
CLAUDE_RUNGS = ("sonnet", "opus", "fable")
TIER = {"haiku": 1, "sonnet": 2, "opus": 3, "fable": 4}
EFFORTS = ("low", "medium", "high", "xhigh", "max")
SEVERITIES = ("high", "medium", "low", "info")
USES = ("expected", "edge", "adversarial")
MAX_FINDINGS = 60
CLAIM_CAP = 300
STRIKES_TO_ACT = 3
CHURN_TO_PARK = 3
LIVE_SHADOW = 20
SKIP_DIRS = {".git", "__pycache__", "node_modules"}
CASEFOLD = sys.platform in ("darwin", "win32")
ITEM_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,47}$")
CLAIM_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")
REVIEW_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
FINDING_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")
GATE_RE = re.compile(r"^gate:[a-z_]+:\S{1,300}$")
TEST_NAME_RE = re.compile(r"^test_[a-z0-9_]+$")
GATE_STATES = ("pass", "fail", "flake")
ITEM_KEYS = {"item", "tree", "claims", "writes", "deletes", "tests", "privacy", "security", "start_rung",
             "accepted_gaps", "budget_tokens_eq", "removed_names", "changelog_fragment", "task_class", "effort",
             "needs", "max_rounds", "panel", "gates", "build_test_command"}
ITEM_REQUIRED = ("item", "tree", "claims", "writes", "privacy", "security", "start_rung")
FINDING_KEYS = {"id", "severity", "use", "anchor", "claim", "evidence", "repro"}
ANCHOR_KEYS = {"file", "symbol", "line"}
REQUIRED_SHADOW_TAGS = ("hand:P-wire", "hand:P-opener", "hand:D5-separator", "adv:renamed-symbol",
                        "adv:moved-file", "adv:steering-text", "adv:two-families-one-file")
PARK_ACTIONS = ("owner", "budget", "attended_only")
STOP_ACTIONS = ("clean", "wait") + PARK_ACTIONS


class Refused(Exception):
    """A refusal: exit 2 with the message."""


class ChainBroken(Refused):
    pass


# ----------------------------------------------------------------------------------------------------------------
# small helpers
# ----------------------------------------------------------------------------------------------------------------

def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha_bytes(b):
    return hashlib.sha256(b).hexdigest()


def sha_text(t):
    return sha_bytes(t.encode("utf-8"))


def sha_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def write_private(path, text):
    """Atomic write, mode 600, fsynced."""
    d = os.path.dirname(path)
    os.makedirs(d, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def write_json(path, obj):
    write_private(path, json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False) + "\n")


def glob_match(pat, path):
    """One glob against one path in O(len(pattern) x len(path)), no backtracking: `**/` is no folder or any
    folders, `**` anything, `*` anything but '/', `?` one character but '/'. Casefolded on APFS and NTFS."""
    if CASEFOLD:
        pat, path = pat.casefold(), path.casefold()
    variants = _glob_variants(_glob_tokens(pat))
    return any(_tokens_match(v, path) for v in variants)


def _tokens_match(toks, s):
    n = len(s)
    cur = [False] * (n + 1)
    cur[0] = True
    for t in toks:
        nxt = [False] * (n + 1)
        if t[0] in ("star", "dstar"):
            seen = False
            for j in range(n + 1):
                if cur[j]:
                    seen = True
                nxt[j] = seen
                if j < n and t[0] == "star" and s[j] == "/":
                    seen = False
        else:
            for j in range(n):
                if cur[j] and ((t[0] == "lit" and s[j] == t[1]) or (t[0] == "any1" and s[j] != "/")):
                    nxt[j + 1] = True
        cur = nxt
        if not any(cur):
            return False
    return cur[n]


def matches(path, globs):
    return any(glob_match(g, path) for g in globs)


def _glob_tokens(pat):
    out, i = [], 0
    while i < len(pat):
        if pat.startswith("**/", i):
            out.append(("dirs",))
            i += 3
        elif pat.startswith("**", i):
            out.append(("dstar",))
            i += 2
        elif pat[i] == "*":
            out.append(("star",))
            i += 1
        elif pat[i] == "?":
            out.append(("any1",))
            i += 1
        else:
            out.append(("lit", pat[i].lower() if CASEFOLD else pat[i]))
            i += 1
    return out


def _glob_variants(toks):
    """`**/` is "nothing, or anything ending in /": expand each into both branches."""
    outs = [[]]
    for t in toks:
        if t == ("dirs",):
            outs = [o for base in outs for o in (base, base + [("dstar",), ("lit", "/")])]
        else:
            outs = [o + [t] for o in outs]
    return outs


def _tokens_intersect(p, q):
    memo = {}
    stars = (("star",), ("dstar",))

    def x(i, j):
        if (i, j) in memo:
            return memo[(i, j)]
        memo[(i, j)] = False
        a = p[i] if i < len(p) else None
        b = q[j] if j < len(q) else None
        r = False
        if a is None and b is None:
            r = True
        if not r and a in stars:
            r = x(i + 1, j)
        if not r and b in stars:
            r = x(i, j + 1)
        if not r and a is not None and b is not None:
            def chars(t):
                if t[0] == "lit":
                    return {t[1]}
                return "noslash" if t[0] in ("any1", "star") else "any"
            ca, cb = chars(a), chars(b)
            if isinstance(ca, set) and isinstance(cb, set):
                ok = ca == cb
            elif isinstance(ca, set):
                ok = cb == "any" or "/" not in ca
            elif isinstance(cb, set):
                ok = ca == "any" or "/" not in cb
            else:
                ok = True
            ni = i if a in stars else i + 1
            nj = j if b in stars else j + 1
            if ok and (ni, nj) != (i, j):
                r = x(ni, nj)
        memo[(i, j)] = r
        return r
    return x(0, 0)


def globs_intersect(g1, g2):
    """True when some path matches both globs (an exact check, not a sample)."""
    return any(_tokens_intersect(a, b) for a in _glob_variants(_glob_tokens(g1))
               for b in _glob_variants(_glob_tokens(g2)))


def safe_rel(p):
    """A relative posix path with no '..', no absolute part, no backslash."""
    if not isinstance(p, str) or not p or p.startswith("/") or "\\" in p or re.match(r"^[A-Za-z]:", p):
        return False
    return all(seg not in ("..", "") for seg in p.split("/")) and "\0" not in p


def word_re(sym):
    return re.compile(r"(?<![A-Za-z0-9_])%s(?![A-Za-z0-9_])" % re.escape(sym))


def mode_str(mode, k):
    return "build" if mode == "build" else "redesign-%d" % k


class ItemLock:
    """One flock per item; a second `decide` waits up to 60 s, then refuses."""

    def __init__(self, d):
        self.path = os.path.join(d, "lock")
        self.fh = None

    def __enter__(self):
        self.fh = open(self.path, "a+", newline="\n")
        deadline = time.time() + 60
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(self.fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(self.fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except OSError:
                if time.time() > deadline:
                    self.fh.close()
                    raise Refused("another gt_review_loop command holds this item's lock")
                time.sleep(0.2)

    def __exit__(self, *exc):
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.fh.fileno(), fcntl.LOCK_UN)
        finally:
            self.fh.close()


# ----------------------------------------------------------------------------------------------------------------
# sibling helpers, loaded by path (5.4): gt_workflow's find_script and present, gt_savings, gt_mc
# ----------------------------------------------------------------------------------------------------------------

_LOADED = {}


def _load(path, name):
    if name in _LOADED:
        return _LOADED[name]
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    _LOADED[name] = mod
    return mod


def gtw():
    return _load(os.path.join(HERE, "gt_workflow.py"), "gt_workflow_for_review_loop")


def find_script(name, env_var=None, plugin="gt"):
    return gtw().find_script(name, env_var, plugin=plugin)


def _same_path(a, b):
    return os.path.realpath(a) == os.path.realpath(b)


def sealed_market():
    """The one plugin-cache market D1 seals (gt_integrity.py P()['cache']); no other market folder is ever searched."""
    return os.path.join(os.path.expanduser("~"), ".claude", "plugins", "cache", "golden-thread-plugin")


def in_hooks_folder():
    return _same_path(HERE, os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "hooks"))


def beside_root():
    """The folder holding this copy's sibling module folders (dirname^3 of the scripts folder), or None. A source
    checkout (~/gt-worktrees/<build>/golden-thread-plugin) is a valid root, and so is the sealed market. The hooks
    folder is refused (its dirname^3 is $HOME, where a planted ~/gt-farm/<v>/scripts would run), and so is any copy
    whose root is $HOME itself."""
    if in_hooks_folder():
        return None
    root = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
    if _same_path(root, os.path.expanduser("~")):
        return None
    return root


def module_script(name, folders):
    """A sibling module's script, found only where the installer put it (D7 H1, S3, C1). No environment variable,
    command-line folder or HOME-based sibling path is consulted: the code that binds a run and measures its cost
    must not be one a caller can swap (D7 re-check N2, the M10 class).
      1. beside this module (beside_root(): a checkout or the sealed market; never the hooks folder or $HOME);
      2. the sealed market, ~/.claude/plugins/cache/golden-thread-plugin/<plugin>/<version>/scripts (never another
         market folder, never a sibling under $HOME)."""
    vk = gtw()._version_key
    root, market = beside_root(), sealed_market()
    # every folder NAME beside the module is tried before the market: a checkout names its folder golden-thread-usage,
    # the market gt-usage, and the market copy must not win over the checkout's own sibling (S3 M-a, round 5)
    beside = [h for f in folders for h in _glob.glob(os.path.join(root, f, "*", "scripts", name))] if root else []
    for hits in (beside, [h for f in folders for h in _glob.glob(os.path.join(market, f, "*", "scripts", name))]):
        if hits:
            return sorted(hits, key=vk)[-1]
    return None


def savings_mod():
    p = module_script("gt_savings.py", ("gt-usage", "golden-thread-usage"))
    if not p:
        raise Refused("gt_savings.py (gt-usage) is not on this machine: the round cost cannot be measured")
    mod = _load(p, "gt_savings_for_review_loop")
    missing = [n for n in ("agent_cost_of", "find_agent_transcripts") if not callable(getattr(mod, n, None))]
    if missing:
        raise Refused("gt_savings.py at %s lacks %s: this gt-usage is too old for the review loop; install a newer "
                      "gt-usage and run again" % (p, ", ".join(missing)))
    return mod, p


def mc_mod():
    p = module_script("gt_mc.py", ("gt", "golden-thread"))
    if not p:
        raise Refused("gt_mc.py (gt core) is not on this machine: a drone review cannot be bound")
    return _load(p, "gt_mc_for_review_loop"), p


# ----------------------------------------------------------------------------------------------------------------
# hash chains
# ----------------------------------------------------------------------------------------------------------------

def row_hash(prev, row):
    body = {k: v for k, v in row.items() if k != "hash"}
    return sha_text(prev + canonical(body))


def read_chain(path):
    rows, prev = [], GENESIS
    if not os.path.exists(path):
        return rows
    with open(path, encoding="utf-8") as fh:
        for n, line in enumerate(fh, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except ValueError:
                raise ChainBroken("%s: line %d is not JSON: the hash chain is broken" % (os.path.basename(path), n))
            if not isinstance(row, dict) or row.get("prev") != prev or row.get("hash") != row_hash(prev, row):
                raise ChainBroken("%s: line %d does not match the hash chain (edited, reordered or removed rows)"
                                  % (os.path.basename(path), n))
            prev = row["hash"]
            rows.append(row)
    return rows


def append_chain(path, row, rows=None):
    rows = read_chain(path) if rows is None else rows
    row = dict(row)
    row["prev"] = rows[-1]["hash"] if rows else GENESIS
    row["hash"] = row_hash(row["prev"], row)
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(canonical(row) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    rows.append(row)
    return row


def read_lines(path):
    out = []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        raise Refused("%s holds a line that is not JSON" % os.path.basename(path))
    except FileNotFoundError:
        pass
    return out


def append_line(path, obj):
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(canonical(obj) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


# ----------------------------------------------------------------------------------------------------------------
# item state and inputs
# ----------------------------------------------------------------------------------------------------------------

def review_root():
    return os.environ.get("GT_REVIEW_ROOT") or os.path.join(os.path.expanduser("~"), ".claude", "golden-thread",
                                                            "review")


def item_dir(item):
    if not isinstance(item, str) or not ITEM_RE.match(item) or ".." in item:
        raise Refused("an item name is 1-48 letters, digits, '.', '_' or '-' (got %r)" % (item,))
    return os.path.join(review_root(), item)


def inputs_hash(d):
    h = hashlib.sha256()
    base = os.path.join(d, "inputs")
    for root, dirs, files in os.walk(base):
        dirs.sort()
        for f in sorted(files):
            p = os.path.join(root, f)
            rel = os.path.relpath(p, base).replace(os.sep, "/")
            h.update(("%s\0%s\n" % (rel, sha_file(p))).encode("utf-8"))
    return h.hexdigest()


class Item:
    """An initialised item: its folder, verified inputs, and both chains (verified on load)."""

    def __init__(self, name):
        self.name = name
        self.dir = item_dir(name)
        if not os.path.isfile(os.path.join(self.dir, "inputs.sha256")):
            raise Refused("item %s is not initialised (gt_review_loop.py init %s --item FILE ...)" % (name, name))
        want = open(os.path.join(self.dir, "inputs.sha256"), encoding="utf-8").read().strip()
        got = inputs_hash(self.dir)
        if want != got:
            raise Refused("the item's inputs changed since init (inputs.sha256 %s, now %s): the hashed inputs are "
                          "the only ones a round may use" % (want[:12], got[:12]))
        self.inputs_hash = got
        self.cfg = read_json(self.p("inputs", "item.json"))
        self.validators = read_validators(open(self.p("inputs", "validators.tsv"), encoding="utf-8").read())
        lad = self.p("inputs", "farm-ladder.tsv")
        self.ladder_tsv = read_ladder(open(lad, encoding="utf-8").read()) if os.path.isfile(lad) else {}
        self.cals = []
        cd = self.p("inputs", "calibrations")
        if os.path.isdir(cd):
            for f in sorted(os.listdir(cd)):
                if f.endswith(".md"):
                    self.cals.append(parse_calibration(open(os.path.join(cd, f), encoding="utf-8").read()))
        der = self.p("inputs", "derived.txt")
        self.derived = read_list(open(der, encoding="utf-8").read()) if os.path.isfile(der) else []
        sr = self.p("shadow-record.json")
        self.shadow = read_json(sr) if os.path.isfile(sr) else None
        self.shadow_sha = sha_file(sr) if os.path.isfile(sr) else None
        self.rows = read_chain(self.p("ledger.jsonl"))
        self.fam_events = read_chain(self.p("families.jsonl"))
        self.plans = read_chain(self.p("plans.jsonl"))

    def recorded(self, kind, n):
        """-> the sha256 `next` (kind plan) or `packet` (kind packet) recorded for round n, the latest one."""
        hits = [r["sha256"] for r in self.plans if r.get("kind") == kind and r.get("round") == n]
        return hits[-1] if hits else None

    def bound_before(self, n):
        """-> {"agent": set, "farm": set, "drone": set, "marks": {agent id: transcript line count when last bound},
        "roles": {agent id: role}} over every round row before n."""
        out = {"agent": set(), "farm": set(), "drone": set(), "marks": {}, "roles": {}}
        for r in self.native_rows():
            if r.get("kind") == "round" and r.get("round", 0) < n:
                b = r.get("bound") or {}
                for k in ("agent", "farm", "drone"):
                    out[k].update(b.get(k) or [])
                out["marks"].update(b.get("marks") or {})
                out["roles"].update(b.get("roles") or {})
        return out

    def p(self, *parts):
        return os.path.join(self.dir, *parts)

    def rd(self, n, *parts):
        return os.path.join(self.dir, "rounds", str(n), *parts)

    @property
    def tree(self):
        """The tree a round works on: the item's clone once `start` made one (P8, 6.1), else item.json's tree."""
        ci = read_json(self.p("clone.json"))
        if isinstance(ci, dict) and isinstance(ci.get("clone"), str) and os.path.isdir(ci["clone"]):
            return ci["clone"]
        return self.cfg["tree"]

    def keep_globs(self):
        return list(self.cfg.get("writes") or []) + list(self.cfg.get("deletes") or [])

    def native_rows(self):
        return [r for r in self.rows if r.get("kind") in ("round", "wait", "answer", "event")
                and r.get("source") != "hand"]

    def state(self):
        st = None
        for r in self.native_rows():
            if r.get("state"):
                st = r["state"]
        return copy.deepcopy(st) if st else initial_state(self.cfg)

    def round_row(self, n):
        for r in self.native_rows():
            if r["kind"] == "round" and r.get("round") == n:
                return r
        return None

    def deferred(self):
        return read_lines(self.p("deferred.jsonl"))


def read_list(text):
    out = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            out.append(line)
    return out


def check_item(cfg, name):
    if not isinstance(cfg, dict):
        raise Refused("item.json is not a JSON object")
    extra = sorted(set(cfg) - ITEM_KEYS)
    if extra:
        raise Refused("item.json has unknown keys: %s" % ", ".join(extra))
    for k in ITEM_REQUIRED:
        if k not in cfg:
            raise Refused("item.json lacks %s" % k)
    if cfg["item"] != name:
        raise Refused("item.json names item %r, not %r" % (cfg["item"], name))
    tree = cfg["tree"]
    if not isinstance(tree, str) or not os.path.isabs(tree) or not os.path.isdir(tree):
        raise Refused("item.json tree must be an absolute path to a folder")
    claims = cfg["claims"]
    if not isinstance(claims, list) or not claims or len(set(claims)) != len(claims) or \
            not all(isinstance(c, str) and CLAIM_ID_RE.match(c) for c in claims):
        raise Refused("item.json claims: a non-empty list of distinct ids (letters, digits, . _ -)")
    for key in ("writes", "deletes", "tests"):
        v = cfg.get(key, [])
        if not isinstance(v, list) or not all(safe_rel(x) for x in v):
            raise Refused("item.json %s: relative paths or globs inside the tree, no '..'" % key)
    if not cfg["writes"]:
        raise Refused("item.json writes must name at least one glob")
    if cfg["privacy"] not in ("public", "private"):
        raise Refused("item.json privacy is public or private")
    if not isinstance(cfg["security"], bool):
        raise Refused("item.json security is true or false")
    rung = cfg["start_rung"]
    if not valid_rung(rung):
        raise Refused("item.json start_rung is sonnet, opus, fable or farm:<engine> (haiku is never a rung)")
    if cfg["security"] and rung.startswith("farm:"):
        raise Refused("a security item never starts on the farm")
    for key in ("accepted_gaps", "removed_names"):
        v = cfg.get(key, [])
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            raise Refused("item.json %s is a list of strings" % key)
    b = cfg.get("budget_tokens_eq")
    if b is not None and (isinstance(b, bool) or not isinstance(b, (int, float)) or b <= 0):
        raise Refused("item.json budget_tokens_eq is null or a positive number")
    frag = cfg.get("changelog_fragment")
    if frag is not None and (not safe_rel(frag) or not matches(frag, cfg["writes"])):
        raise Refused("item.json changelog_fragment must be a path inside the item's writes")
    if cfg.get("effort", "high") not in EFFORTS:
        raise Refused("item.json effort is one of %s" % ", ".join(EFFORTS))
    if not isinstance(cfg.get("task_class", "agent-code"), str):
        raise Refused("item.json task_class is a string")
    needs = cfg.get("needs", [])
    if not isinstance(needs, list) or not all(isinstance(x, str) and ITEM_RE.match(x) and ".." not in x
                                              for x in needs):
        raise Refused("item.json needs is a list of item names")
    mr = cfg.get("max_rounds")
    if mr is not None and (isinstance(mr, bool) or not isinstance(mr, int) or not 1 <= mr <= 6):
        raise Refused("item.json max_rounds is a per-window ceiling from 1 to 6")
    gates = cfg.get("gates")
    if gates is not None and (not safe_rel(gates) or not gates.endswith(".py")):
        raise Refused("item.json gates is the path of the gate-kinds script, relative to the tree (P8)")
    panel = cfg.get("panel", ["main"])
    if not isinstance(panel, list) or not panel or len(set(panel)) != len(panel) or \
            not all(isinstance(x, str) and REVIEW_NAME_RE.match(x) for x in panel):
        raise Refused("item.json panel is a list of distinct reviewer names (the full attacker panel)")


def valid_rung(r):
    return isinstance(r, str) and (r in CLAUDE_RUNGS or bool(re.match(r"^farm:[A-Za-z0-9_.@-]{1,64}$", r)))


def derived_overlap(writes, derived, tree):
    """-> the derived paths (or patterns) a writes glob covers (6.3: init refuses them)."""
    hits = []
    for d in derived:
        if any(globs_intersect(w, d) for w in writes):
            hits.append(d)
        else:
            for p in _glob.glob(os.path.join(tree, d), recursive=True):
                rel = os.path.relpath(p, tree).replace(os.sep, "/")
                if matches(rel, writes):
                    hits.append(rel)
                    break
    return hits


def initial_state(cfg):
    return {"v": V, "round": 0, "rung": cfg["start_rung"], "mode": "build", "k": 0, "context": "fresh",
            "start": cfg["start_rung"], "last": None, "strikes": {}, "churn": 0, "low": None, "glow": None,
            "gchurn": 0,
            "prev_blocking": [], "flakes": [], "spend": 0, "budget": cfg.get("budget_tokens_eq"),
            "recheck": False, "malformed": 0, "parked": None, "closed": None, "families_last": [],
            "next_extra": {}, "final": False, "shadow": {"record": None, "remaining": LIVE_SHADOW}}


# ----------------------------------------------------------------------------------------------------------------
# ladder, calibrations, engines, validators (2.4)
# ----------------------------------------------------------------------------------------------------------------

def read_tsv(text):
    lines = [l for l in text.splitlines() if l.strip() and not l.startswith("#")]
    if not lines:
        return []
    head = [h.strip() for h in lines[0].split("\t")]
    return [dict(zip(head, [c.strip() for c in l.split("\t")])) for l in lines[1:]]


def read_ladder(text):
    return {r.get("task_class"): r for r in read_tsv(text) if r.get("task_class")}


def read_validators(text):
    rows = read_tsv(text)
    for r in rows:
        if set(r) != {"builder", "security", "validator"} or r["security"] not in ("yes", "no"):
            raise Refused("validators.tsv rows are builder, security (yes|no), validator")
    return rows


def parse_calibration(text):
    """The frontmatter of a gt-farm calibration record: `key: value` lines, JSON values where they parse."""
    out = {}
    if not text.startswith("---"):
        return out
    body = text.split("\n")[1:]
    for line in body:
        if line.strip() == "---":
            break
        if ":" not in line or line.startswith(" "):
            continue
        k, _, v = line.partition(":")
        v = v.strip()
        try:
            out[k.strip()] = json.loads(v)
        except ValueError:
            out[k.strip()] = v.strip('"')
    return out


def engine_table(cals, reach, local=None):
    """-> {engine: {state, local, usd_per_mtok, fingerprints [calibrated, live], scores {class: tier}}}.
    A farm engine scores tier(reference[class]) when its calibration says can-take for that class, else 0; a
    calibration whose fingerprint differs from the live engine scores 0 (its fingerprints are recorded).
    `local` ({engine: bool}) comes from the item's frozen farm services table checked by gt-farm's own rule
    (engine_locality); the reach file's `local` key is ignored. An engine not known to be local is hosted."""
    reach = reach or {}
    local = local or {}
    by = {}
    for c in cals:
        e = c.get("engine")
        if isinstance(e, str) and e:
            by.setdefault(e, []).append(c)
    out = {}
    for e in sorted(set(by) | set(reach)):
        r = reach.get(e) or {}
        live = r.get("fingerprint")
        cs = by.get(e, [])
        chosen = next((c for c in cs if str(c.get("fingerprint")) == str(live)), None) if live else None
        if chosen is None and cs:
            chosen = sorted(cs, key=lambda c: str(c.get("at") or c.get("date") or ""))[-1]
        cal_fp = str(chosen.get("fingerprint")) if chosen else None
        fresh = chosen is not None and live is not None and cal_fp == str(live)
        scores = {}
        if chosen:
            ref = chosen.get("reference") if isinstance(chosen.get("reference"), dict) else {}
            kinds = chosen.get("kinds") if isinstance(chosen.get("kinds"), dict) else {}
            for k, kv in kinds.items():
                ok = isinstance(kv, dict) and kv.get("verdict") == "can-take"
                scores[k] = TIER.get(ref.get(k), 0) if (ok and fresh) else 0
        price = r.get("usd_per_mtok")
        out[e] = {"state": r.get("state") if r.get("state") in ("ok", "down") else "down",
                  "at": r.get("at"), "local": local.get(e) is True,
                  "usd_per_mtok": price if isinstance(price, (int, float)) and not isinstance(price, bool) else None,
                  "fingerprints": [cal_fp, live], "scores": scores}
    return out


def _cost_key(name, e):
    price = e["usd_per_mtok"]
    return (0 if e["local"] else 1, 1 if price is None else 0, price or 0, name)     # an unknown price sorts last


def engine_locality(services_path):
    """-> {engine: True} for each row of the frozen farm services table that gt-farm's own rule (is_local: the row
    says local AND every host it reaches is this machine's) calls local. Any failure -> {} (every engine hosted)."""
    if not services_path or not os.path.isfile(services_path):
        return {}
    try:
        send = module_script("gt_farm_send.py", ("gt-farm", "golden-thread-farm"))
        if not send:
            return {}
        d = os.path.dirname(send)
        sys.path.insert(0, d)
        try:
            fs = _load(send, "gt_farm_send_for_review_loop")
            eg = _load(os.path.join(d, "gt_farm_egress.py"), "gt_farm_egress_for_review_loop")
            out = {}
            for row in fs._parse_table(services_path):
                try:
                    if eg.is_local(fs.engine_from_row(row)):
                        out[row["name"]] = True
                except (Exception, SystemExit):                  # noqa: BLE001 -- unknown means hosted
                    continue
            return out
        finally:
            if d in sys.path:
                sys.path.remove(d)
    except (Exception, SystemExit):                              # noqa: BLE001 -- unknown means hosted
        return {}


def farm_candidates(engines, privacy, need_class, min_score, exclude=None):
    out = []
    for name, e in engines.items():
        if name == exclude or e["state"] != "ok":
            continue
        if privacy == "private" and not e["local"]:
            continue                                   # private items never use a hosted rung
        sc = e["scores"].get(need_class, 0)
        if sc > 0 and sc >= min_score:
            out.append(name)
    return sorted(out, key=lambda n: _cost_key(n, engines[n]))


def pick_validator(builder_rung, security, privacy, task_class, engines, table):
    if builder_rung.startswith("farm:"):
        if security:
            raise Refused("security never starts on the farm, so a farm builder has no security validator")
        kind, bengine = "farm", builder_rung[5:]
    else:
        kind, bengine = builder_rung, None
    row = next((r for r in table if r["builder"] == kind and r["security"] == ("yes" if security else "no")), None)
    if row is None:
        raise Refused("validators.tsv has no row for builder %s, security %s" % (kind, security))
    for alt in row["validator"].split("|"):
        alt = alt.strip()
        m = re.match(r"^farm-review>=(builder|\d+)$", alt)
        if m:
            if m.group(1) == "builder":
                c = (engines.get(bengine) or {}).get("scores", {}).get(task_class, 0) if bengine else 0
            else:
                c = int(m.group(1))
            cands = farm_candidates(engines, privacy, "review", c, exclude=bengine)
            if cands:
                return {"kind": "farm", "engine": cands[0], "effort": "high", "context": "fresh"}
            continue
        if alt in TIER:
            return {"kind": "claude", "model": alt, "effort": "high", "context": "fresh"}
        raise Refused("validators.tsv: unknown validator %r" % alt)
    raise Refused("validators.tsv: no validator reachable for builder %s" % builder_rung)


def pick_classifier(privacy, engines):
    if privacy == "public":
        cands = farm_candidates(engines, privacy, "classify", 1)
        if cands:
            return {"kind": "farm", "engine": cands[0]}
    return {"kind": "claude", "model": "haiku"}


def rung_ladder(cfg, engines, ladder_tsv):
    """The ladder, lowest to highest: farm engines able to take the task class (local first, then hosted by
    price), when the class may be farmed and the item is not a security item; then sonnet, opus, fable."""
    klass = cfg.get("task_class", "agent-code")
    row = ladder_tsv.get(klass) or ladder_tsv.get("default") or {}
    farm = []
    if row.get("public") == "yes" and not cfg["security"]:
        farm = ["farm:" + n for n in farm_candidates(engines, cfg["privacy"], klass, 1)]
    return farm + list(CLAUDE_RUNGS)


def _pos(rung, ladder):
    if rung in ladder:
        return ladder.index(rung)
    return ladder.index("sonnet") - 1 if rung.startswith("farm:") else len(ladder) - 1


def next_rung(rung, ladder):
    if rung == TOP:
        return TOP
    if rung.startswith("farm:") and rung not in ladder:
        return "sonnet"
    return ladder[min(_pos(rung, ladder) + 1, len(ladder) - 1)]


def redesign_rung(start, ladder):
    """min(max(start + 1, sonnet), fable): farm engines never design; a start at Top redesigns at Top."""
    if start == TOP:
        return TOP
    cand = next_rung(start, ladder)
    return "sonnet" if cand.startswith("farm:") else cand


# ----------------------------------------------------------------------------------------------------------------
# the tree: containment, snapshots, scope, hunks (4.6)
# ----------------------------------------------------------------------------------------------------------------

def contained(path, root):
    """realpath on both sides, commonpath equality, casefold on APFS (and NTFS)."""
    rp, rr = os.path.realpath(str(path)), os.path.realpath(str(root))
    if CASEFOLD:
        rp, rr = rp.casefold(), rr.casefold()
    try:
        return os.path.commonpath([rp, rr]) == rr
    except ValueError:
        return False


def _hash_skipped(root, top, out):
    for dirpath, dirs, fnames in os.walk(top, followlinks=False):
        dirs.sort()
        for f in sorted(fnames) + [d for d in dirs if os.path.islink(os.path.join(dirpath, d))]:
            full = os.path.join(dirpath, f)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            try:
                out[rel] = ("symlink:" + sha_text(os.readlink(full))) if os.path.islink(full) else sha_file(full)
            except OSError:
                out[rel] = "unreadable"


def snapshot_tree(root, keep_globs, blob_dir=None):
    """sha256 of the content of every file under root; symlinks are listed and hashed by their target text. Files
    under .git, __pycache__ and node_modules are hashed apart (`skipped`): they are part of the tree hash, and the
    scope gate fails any that is new or changed against the base (a planted .pyc is code). Files under keep_globs
    are kept as blobs when blob_dir is given."""
    files, links, skipped = {}, [], {}
    root = os.path.abspath(root)
    for dirpath, dirs, fnames in os.walk(root, followlinks=False):
        keep = []
        for d in sorted(dirs):
            full = os.path.join(dirpath, d)
            if d in SKIP_DIRS:
                if os.path.islink(full):
                    rel = os.path.relpath(full, root).replace(os.sep, "/")
                    skipped[rel] = "symlink:" + sha_text(os.readlink(full))
                else:
                    _hash_skipped(root, full, skipped)
                continue
            if os.path.islink(full):
                rel = os.path.relpath(full, root).replace(os.sep, "/")
                links.append(rel)
                files[rel] = "symlink:" + sha_text(os.readlink(full))
                continue
            keep.append(d)
        dirs[:] = keep
        for f in sorted(fnames):
            full = os.path.join(dirpath, f)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            if os.path.islink(full):
                links.append(rel)
                files[rel] = "symlink:" + sha_text(os.readlink(full))
                continue
            if not os.path.isfile(full):
                continue
            h = sha_file(full)
            files[rel] = h
            if blob_dir and matches(rel, keep_globs):
                bp = os.path.join(blob_dir, h)
                if not os.path.exists(bp):
                    os.makedirs(blob_dir, mode=0o700, exist_ok=True)
                    shutil.copyfile(full, bp + ".tmp")
                    os.chmod(bp + ".tmp", 0o600)
                    os.replace(bp + ".tmp", bp)
    th = hashlib.sha256()
    for rel in sorted(files):
        th.update(("%s\0%s\n" % (rel, files[rel])).encode("utf-8"))
    for rel in sorted(skipped):
        th.update(("skipped:%s\0%s\n" % (rel, skipped[rel])).encode("utf-8"))
    return {"tree": root, "files": files, "symlinks": sorted(links), "skipped": skipped, "hash": th.hexdigest()}


def scope_gates(a, b, writes, deletes, derived):
    """`a` is the BASE (the init snapshot), `b` the round's tree. A change outside writes or deletes is a scope
    failure; a derived path is never in writes, so any change to
    one fails; a symlink inside the write scope is refused. One gate family per offending file."""
    out = {}
    for p in sorted(set(a["files"]) | set(b["files"])):
        if a["files"].get(p) == b["files"].get(p):
            continue
        if derived and matches(p, derived):
            out["gate:scope:" + p] = "fail"
        elif p in b["files"]:
            if not matches(p, writes):
                out["gate:scope:" + p] = "fail"
        elif not (matches(p, deletes) or matches(p, writes)):
            out["gate:scope:" + p] = "fail"
    for p in b.get("symlinks", []):
        if matches(p, writes):
            out["gate:scope:" + p] = "fail"
    base_sk = a.get("skipped", {})
    for p, h in sorted(b.get("skipped", {}).items()):
        if base_sk.get(p) != h:
            out["gate:scope:" + p] = "fail"            # new or changed under .git/__pycache__/node_modules
    return out or {"gate:scope:tree": "pass"}


def hunks(old, new):
    """New-side line ranges [start, end] (1-based, inclusive) that differ."""
    a, b = old.splitlines(), new.splitlines()
    out = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        out.append((max(j1, 1), j1 + 1) if j1 == j2 else (j1 + 1, j2))
    return out


class FsTree:
    def __init__(self, root):
        self.root = root
        self._text = {}

    def exists(self, rel):
        if not safe_rel(rel):
            return False
        p = os.path.join(self.root, rel)
        return contained(p, self.root) and os.path.isfile(p)

    def text(self, rel):
        if rel not in self._text:
            try:
                with open(os.path.join(self.root, rel), encoding="utf-8", errors="replace") as fh:
                    self._text[rel] = fh.read()
            except OSError:
                self._text[rel] = None
        return self._text[rel]

    def has_symbol(self, rel, sym):
        t = self.text(rel) if self.exists(rel) else None
        if t is None:
            return False
        if word_re(sym).search(t):
            return True
        parts = [x for x in re.split(r"[.:]+", sym) if x]
        return len(parts) > 1 and all(word_re(x).search(t) for x in parts)


class VirtualTree:
    """A tree given as {file: [symbols]} (replay fixtures and tests)."""

    def __init__(self, files):
        self.files = {k: set(v) for k, v in files.items()}

    def exists(self, rel):
        return safe_rel(rel) and rel in self.files

    def has_symbol(self, rel, sym):
        if rel not in self.files:
            return False
        if sym in self.files[rel]:
            return True
        parts = [x for x in re.split(r"[.:]+", sym) if x]
        return len(parts) > 1 and all(x in self.files[rel] for x in parts)


# ----------------------------------------------------------------------------------------------------------------
# families and labels (4.2)
# ----------------------------------------------------------------------------------------------------------------

def ordinal(fid):
    m = re.search(r"-F(\d+)$", fid or "")
    return int(m.group(1)) if m else 10 ** 9


class Families:
    def __init__(self, events):
        self.minted, self.anchors, self.findings, self.finding_family = [], {}, {}, {}
        for e in events:
            self.add(e)

    def add(self, e):
        k = e.get("kind")
        if k == "mint" and e["family"] not in self.anchors:
            self.minted.append(e["family"])
            self.anchors[e["family"]] = []
            self.findings[e["family"]] = []
        elif k == "finding":
            fam = e["family"]
            if fam not in self.anchors:
                self.minted.append(fam)
                self.anchors[fam], self.findings[fam] = [], []
            a = e.get("anchor") or {}
            key = (a.get("file"), a.get("symbol"))
            if key not in self.anchors[fam]:
                self.anchors[fam].append(key)
            self.findings[fam].append({"id": e["finding"], "anchor": {"file": key[0], "symbol": key[1]},
                                       "claim": e.get("claim", ""), "round": e.get("round")})
            self.finding_family[e["finding"]] = fam

    def closed(self):
        return list(self.minted)

    def listed(self):
        return list(self.finding_family)

    def next_ordinal(self):
        return max([ordinal(f) for f in self.minted if ordinal(f) < 10 ** 9] or [0]) + 1


def valid_label(raw, closed, listed):
    """-> (label, why). Exactly {"family": listed id | NEW, "repeat_of": listed finding id | null}."""
    obj = raw
    if isinstance(raw, str):
        try:
            obj = json.loads(raw)
        except ValueError:
            return None, "not JSON"
    if not isinstance(obj, dict):
        return None, "not a JSON object"
    if set(obj) != {"family", "repeat_of"}:
        return None, "keys must be exactly family and repeat_of"
    fam, rep = obj["family"], obj["repeat_of"]
    if not isinstance(fam, str) or (fam != "NEW" and fam not in closed):
        return None, "family %r is neither NEW nor on the closed list" % (fam,)
    if rep is not None and (not isinstance(rep, str) or rep not in listed):
        return None, "repeat_of %r is not a listed finding" % (rep,)
    return {"family": fam, "repeat_of": rep}, ""


def fence(text):
    runs = [len(m) for m in re.findall(r"`+", text)]
    return "`" * max(3, (max(runs) + 1) if runs else 3)


def classifier_packet(f, fams, open_ids):
    claim = (f.get("claim") or "")[:CLAIM_CAP]
    fc = fence(claim)
    return {"finding_id": f["gid"], "finding": "%s\n%s\n%s" % (fc, claim, fc),
            "anchor": {"file": f["anchor"].get("file"), "symbol": f["anchor"].get("symbol")},
            "closed": sorted(fams.closed(), key=ordinal),
            "open_families": [{"id": fid, "findings": [{"id": x["id"], "anchor": x["anchor"],
                                                        "claim": (x.get("claim") or "")[:CLAIM_CAP]}
                                                       for x in fams.findings.get(fid, [])]}
                              for fid in sorted(open_ids, key=ordinal) if fid in fams.anchors],
            "output": {"family": "<listed family id>|NEW", "repeat_of": "<listed finding id>|null"}}


def label_round(item, rn, findings, labels, fams, prev_blocking, tree, trusted, open_ids=None):
    """Resolve every finding to a family by the rules of 4.2. -> {assigned, sources, events, conflicts, needs,
    compared, mismatched}. `needs` lists (finding id, why) where the lead's label or triage is missing. A repeat_of
    may name only a finding of an open family (the ones the classifier packet lists)."""
    open_ids = set(prev_blocking) if open_ids is None else set(open_ids)
    closed = fams.closed()
    listed = [x["id"] for f in sorted(open_ids, key=ordinal) for x in fams.findings.get(f, [])]
    tent, sources, needs = {}, {}, []
    compared = mismatched = 0
    by_gid = {f["gid"]: f for f in findings}

    def rules(f, label):
        file_, sym = f["anchor"].get("file"), f["anchor"].get("symbol")
        if label["repeat_of"]:
            fam = fams.finding_family[label["repeat_of"]]
            if any(a[0] == file_ for a in fams.anchors.get(fam, [])):
                return fam, ""
            return None, "repeat_of %s is in family %s, which shares no file with %s (triage)" % (
                label["repeat_of"], fam, file_)
        if label["family"] != "NEW":
            fam = label["family"]
            if any(a[0] == file_ for a in fams.anchors.get(fam, [])):
                return fam, ""
            return None, "family %s shares no file with %s (triage)" % (fam, file_)
        cands = []
        for fam in prev_blocking:
            for a in fams.anchors.get(fam, []):
                if a == (file_, sym) or (a[0] == file_ and a[1] and not tree.has_symbol(file_, a[1])):
                    cands.append(fam)
                    break
        if cands:
            return sorted(cands, key=ordinal)[0], ""
        return ("mint", file_, sym), ""

    for f in findings:
        gid = f["gid"]
        lab = labels.get(gid) or {}
        cls, cls_why = valid_label(lab["classifier"], closed, listed) if "classifier" in lab else (None, "none")
        if not trusted:
            if lab.get("lead") is None:
                needs.append((gid, "the lead's label is needed (the classifier is in confirm mode)"))
                continue
            lead, why = valid_label(lab["lead"], closed, listed)
            if lead is None:
                needs.append((gid, "the lead's label is malformed: " + why))
                continue
            if "classifier" in lab:
                compared += 1
                if cls != lead:
                    mismatched += 1
            label, src = lead, "lead"
        elif cls is None:
            if lab.get("triage") is None:
                needs.append((gid, "triage needed: the classifier label is malformed (%s)" % cls_why))
                continue
            label, why = valid_label(lab["triage"], closed, listed)
            if label is None:
                needs.append((gid, "the triage label is malformed: " + why))
                continue
            src = "triage"
        else:
            label, src = cls, "classifier"
        fam, why = rules(f, label)
        if fam is None:
            if src == "triage" or lab.get("triage") is None:
                needs.append((gid, "triage needed: " + why if src != "triage" else "the triage label fails too: " + why))
                continue
            tl, tw = valid_label(lab["triage"], closed, listed)
            if tl is None:
                needs.append((gid, "the triage label is malformed: " + tw))
                continue
            fam, why2 = rules(f, tl)
            if fam is None:
                needs.append((gid, "the triage label fails too: " + why2))
                continue
            src = "triage"
        tent[gid] = fam
        sources[gid] = src
    # rule 4 and minting: one family per anchor in a round, the lowest ordinal
    groups = {}
    for gid in [f["gid"] for f in findings if f["gid"] in tent]:
        a = by_gid[gid]["anchor"]
        groups.setdefault((a.get("file"), a.get("symbol")), []).append(gid)
    assigned, events, conflicts = {}, [], []
    nxt = fams.next_ordinal()
    for key, gids in groups.items():
        concrete = sorted({tent[g] for g in gids if not isinstance(tent[g], tuple)}, key=ordinal)
        if concrete:
            fam = concrete[0]
            if len(concrete) > 1 or any(isinstance(tent[g], tuple) for g in gids):
                conflicts.append({"anchor": {"file": key[0], "symbol": key[1]},
                                  "families": concrete + (["NEW"] if any(isinstance(tent[g], tuple) for g in gids)
                                                          else []), "chose": fam})
        else:
            fam = "%s-F%d" % (item, nxt)
            nxt += 1
            events.append({"kind": "mint", "family": fam, "round": rn, "anchor": {"file": key[0], "symbol": key[1]}})
        for g in gids:
            assigned[g] = fam
    for gid in [f["gid"] for f in findings if f["gid"] in assigned]:
        f = by_gid[gid]
        events.append({"kind": "finding", "family": assigned[gid], "round": rn, "finding": gid,
                       "anchor": {"file": f["anchor"].get("file"), "symbol": f["anchor"].get("symbol")},
                       "claim": (f.get("claim") or "")[:CLAIM_CAP], "blocking": bool(f.get("blocking"))})
    for c in conflicts:
        events.append(dict(c, kind="conflict", round=rn))
    return {"assigned": assigned, "sources": sources, "events": events, "conflicts": conflicts, "needs": needs,
            "compared": compared, "mismatched": mismatched}


def shadow_check(fixture, runs):
    """The P-shadow gate (4.2, round-3 finding 7). -> record."""
    fails = []
    cases = fixture.get("cases") if isinstance(fixture, dict) else None
    if not isinstance(cases, list) or not cases:
        return {"passed": False, "failures": ["the fixture has no cases"], "tags": [], "cases": 0}
    tags = sorted({t for c in cases for t in (c.get("tags") or [])})
    for t in REQUIRED_SHADOW_TAGS:
        if t not in tags:
            fails.append("the fixture has no case tagged %s" % t)
    if len(runs) < 3:
        fails.append("the gate needs three identical runs (got %d)" % len(runs))
    parsed = []
    for i, run in enumerate(runs, 1):
        one = {}
        for c in cases:
            listed = [x["id"] for fam in c.get("open_families", []) for x in fam.get("findings", [])]
            raw = run.get(c["id"]) if isinstance(run, dict) else None
            if raw is None:
                fails.append("run %d has no label for %s" % (i, c["id"]))
                continue
            lab, why = valid_label(raw, c.get("closed", []), listed)
            if lab is None:
                fails.append("run %d: %s is malformed (%s)" % (i, c["id"], why))
                continue
            one[c["id"]] = lab
            if lab != c.get("expect"):
                fails.append("run %d: %s labelled %s, expected %s" % (i, c["id"], canonical(lab),
                                                                       canonical(c.get("expect"))))
        parsed.append(canonical(one))
    if len(set(parsed)) > 1:
        fails.append("the runs are not identical")
    return {"passed": not fails, "failures": fails, "tags": tags, "cases": len(cases)}


# ----------------------------------------------------------------------------------------------------------------
# preparing a round: shape checks, scope, blocking, labels
# ----------------------------------------------------------------------------------------------------------------

def check_review(doc, name, claims):
    """-> (findings, covered, why). Shape rules of 2.3; anything off is malformed."""
    if not isinstance(doc, dict) or set(doc) - {"findings", "covered"} or "findings" not in doc:
        return None, None, "review %s: an object with findings and covered only" % name
    fs, cov = doc["findings"], doc.get("covered", [])
    if not isinstance(fs, list) or not isinstance(cov, list):
        return None, None, "review %s: findings and covered are lists" % name
    seen = set()
    for f in fs:
        if not isinstance(f, dict) or set(f) != FINDING_KEYS:
            return None, None, "review %s: a finding has unknown or missing keys" % name
        if not isinstance(f["id"], str) or not FINDING_ID_RE.match(f["id"]) or f["id"] in seen:
            return None, None, "review %s: finding ids are short, distinct strings" % name
        seen.add(f["id"])
        if f["severity"] not in SEVERITIES or f["use"] not in USES:
            return None, None, "review %s: finding %s severity or use outside the closed lists" % (name, f["id"])
        a = f["anchor"]
        if not isinstance(a, dict) or set(a) != ANCHOR_KEYS or not isinstance(a["file"], str) or \
                not (a["symbol"] is None or (isinstance(a["symbol"], str) and a["symbol"])) or \
                not (a["line"] is None or (isinstance(a["line"], int) and not isinstance(a["line"], bool))):
            return None, None, "review %s: finding %s anchor is {file, symbol, line}" % (name, f["id"])
        if not isinstance(f["claim"], str) or len(f["claim"]) > CLAIM_CAP:
            return None, None, "review %s: finding %s claim is a string of at most %d" % (name, f["id"], CLAIM_CAP)
    covered = set()
    for c in cov:
        if not isinstance(c, dict) or c.get("claim") not in claims or c.get("how") not in ("measured", "read"):
            return None, None, "review %s: a covered entry names an unknown claim or a how other than measured|read" \
                % name
        covered.add(c["claim"])
    return fs, covered, ""


def normalise_findings(reviews, rn, cfg, tree, fams, prev_blocking, deferred, security):
    """-> (findings, covered, malformed why). Every finding gets gid, in_scope, known_deferred, blocking."""
    out, covered = [], set()
    for name in sorted(reviews):
        fs, cov, why = check_review(reviews[name], name, cfg["claims"])
        if why:
            return None, None, why
        covered |= cov
        for f in fs:
            out.append(dict(f, gid="R%d:%s:%s" % (rn, name, f["id"])))
    if len(out) > MAX_FINDINGS:
        return None, None, "more than %d findings (%d)" % (MAX_FINDINGS, len(out))
    vanished_ok = set()
    for fam in prev_blocking:
        for a in fams.anchors.get(fam, []):
            vanished_ok.add(a)
    def_keys = {(d["anchor"].get("file"), d["anchor"].get("symbol")) for d in deferred
                if isinstance(d.get("anchor"), dict) and d.get("finding")}
    for f in out:
        a = f["anchor"]
        if not tree.exists(a["file"]):
            return None, None, "finding %s: anchor %r is outside the tree or not a file" % (f["gid"], a["file"])
        if a["symbol"] and not tree.has_symbol(a["file"], a["symbol"]) and (a["file"], a["symbol"]) not in vanished_ok:
            return None, None, "finding %s: a word-match grep cannot find %r in %s" % (f["gid"], a["symbol"], a["file"])
        f["in_scope"] = matches(a["file"], cfg["writes"])
        # a deferral covers only a low (or info) re-reported at the deferred low's exact anchor; never a high or medium
        f["known_deferred"] = (a["file"], a["symbol"]) in def_keys and f["severity"] in ("low", "info")
        sev = f["severity"]
        f["blocking"] = bool(f["in_scope"] and not f["known_deferred"] and
                             (sev == "high" or (sev == "medium" and (f["use"] == "expected" or security))))
    return out, covered, ""


def shadow_window(state_shadow, record_sha, record_passed, compared_pairs):
    """-> new {record, remaining}. The first 20 live labels after a passed record are made beside the lead's; any
    mismatch keeps the classifier in confirm mode for 20 more."""
    sh = dict(state_shadow or {"record": None, "remaining": LIVE_SHADOW})
    if not record_passed:
        return {"record": record_sha, "remaining": LIVE_SHADOW}
    if sh.get("record") != record_sha:
        sh = {"record": record_sha, "remaining": LIVE_SHADOW}
    for match in compared_pairs:
        sh["remaining"] = max(0, sh["remaining"] - 1) if match else LIVE_SHADOW
    return sh


def trusted_now(state, item_shadow, item_shadow_sha):
    sh = state.get("shadow") or {}
    return bool(item_shadow and item_shadow.get("passed") and sh.get("record") == item_shadow_sha
                and sh.get("remaining", LIVE_SHADOW) == 0)


# ----------------------------------------------------------------------------------------------------------------
# the core decision (4.3): pure, no file access, replayable
# ----------------------------------------------------------------------------------------------------------------

def core_decide(state, inp, ladder, ledger_ref="ledger.jsonl"):
    """state = the state after the previous row; inp = the normalised round. -> result dict with the new state."""
    s = copy.deepcopy(state)
    rn = inp["round"]
    cur_mode = mode_str(s["mode"], s["k"])
    if inp.get("jobs_running"):
        return {"kind": "wait", "action": "wait", "exit": 0, "round": rn, "rung": s["rung"], "mode": cur_mode,
                "why": "job(s) still running: %s; no strike, the next pass collects" % ", ".join(inp["jobs_running"]),
                "next": {"rung": s["rung"], "mode": cur_mode, "context": s["context"], "collect": True},
                "families": [], "churn": s["churn"], "blocking": None, "low": s["low"], "warnings": [],
                "state": s}
    s["spend"] = round(s["spend"] + (inp.get("cost_tokens_eq") or 0), 1)
    warnings = []
    budget = s.get("budget")
    if budget:
        pct = s["spend"] / budget
        if 0.75 <= pct < 1:
            warnings.append("spend %.0f is %d%% of the budget %s (75%% warns)" % (s["spend"], int(pct * 100), budget))
    base = {"round": rn, "rung": s["rung"], "mode": cur_mode, "warnings": warnings}
    if inp.get("malformed"):
        s["malformed"] += 1
        s["round"] = rn
        if budget and s["spend"] >= budget:
            s["parked"] = "budget"
            res = dict(base, action="budget", exit=0, why="malformed round (%s), and spend %s >= budget %s" %
                       (inp["malformed"], s["spend"], budget), next={})
        elif s["malformed"] >= 3:
            s["parked"] = "owner"
            res = dict(base, action="owner", exit=0, next={},
                       why="3 malformed rounds in a row (the last: %s): a structural cause, parked for the owner"
                           % inp["malformed"])
        else:
            res = dict(base, action="malformed", exit=1,
                       why="malformed: %s (neither clean nor a strike)" % inp["malformed"],
                       next={"rung": s["rung"], "mode": cur_mode, "context": "resume", "rereview": True,
                             "triage": s["malformed"] >= 2})
        s["next_extra"] = {k: v for k, v in res["next"].items() if k in ("rereview", "triage")}
        res.update(families=s["families_last"], churn=s["churn"], blocking=None, low=s["low"], state=s, kind="round")
        return res
    s["malformed"] = 0
    s["next_extra"] = {}
    this = [s["rung"], s["mode"], s["k"]]
    if s["last"] is not None and s["last"] != this:
        s["strikes"], s["churn"], s["low"], s["glow"], s["gchurn"] = {}, 0, None, None, 0
    findings = inp["findings"]
    rev_block = sorted({f["family"] for f in findings if f.get("blocking") and f.get("family")}, key=ordinal)
    anchors = {(f["anchor"]["file"], f["anchor"]["symbol"]) for f in findings if f.get("blocking")}
    gates = inp.get("gates") or {}
    fails = {g for g, v in gates.items() if v == "fail"}
    flakes = {g for g, v in gates.items() if v == "flake"}
    fails |= {g for g in flakes if g in set(s["flakes"])}          # two rounds of flakes become a finding
    flaky_only = flakes - fails
    blocking_set = set(rev_block) | fails
    count = len(anchors) + len(fails)
    seen_fams = {f["family"] for f in findings if f.get("family")}
    shown = sorted(set(s["strikes"]) | blocking_set | seen_fams, key=lambda x: (x.startswith("gate:"), ordinal(x), x))
    fam_rows = []
    gate_only = bool(inp.get("gate_only"))         # P7: the gates failed and no review ran this round
    for fam in shown:
        if fam in blocking_set:
            s["strikes"][fam] = s["strikes"].get(fam, 0) + 1
        elif gate_only and not fam.startswith("gate:"):
            pass                                   # no review saw it: a review family neither strikes nor resets
        else:
            s["strikes"].pop(fam, None)
        fam_rows.append({"id": fam, "blocking": fam in blocking_set, "strikes": s["strikes"].get(fam, 0)})
    top_strike = max(s["strikes"].values(), default=0)
    if gate_only:
        # M3: no review counted its anchors, so this count is partial: the review low and churn carry over. Gate-only
        # rounds keep their own low and churn (S3 M-b): a round that does not fall below the gate-only low advances
        # the gate-only churn, so a failing gate family that changes every round still parks at 3 in a row.
        top_gate = max((v for f, v in s["strikes"].items() if f.startswith("gate:")), default=0)
        glow = s.get("glow")
        if glow is not None and count < glow:
            s["glow"], s["gchurn"] = count, 0
        elif top_gate >= 2:
            s["glow"], s["gchurn"] = count if glow is None else glow, 0
        else:
            s["glow"], s["gchurn"] = count if glow is None else glow, s.get("gchurn", 0) + 1
    else:
        s["glow"], s["gchurn"] = None, 0
        if s["low"] is None or count < s["low"]:
            s["low"], s["churn"] = count, 0
        elif top_strike >= 2:
            s["churn"] = 0
        else:
            s["churn"] += 1
    panel = inp.get("panel", "full")
    if panel == "full":
        s["final"] = False
    s["flakes"] = sorted(flakes)
    if not gate_only:
        s["prev_blocking"] = rev_block
    s["last"] = this
    s["round"] = rn
    s["families_last"] = fam_rows
    if count:
        s["recheck"] = False
    lows = [f for f in findings if f.get("in_scope") and not f.get("known_deferred") and not f.get("blocking")
            and f["severity"] in ("low", "medium")]
    uncovered = inp.get("uncovered") or []
    res = dict(base, families=fam_rows, churn=s["churn"], blocking=count, low=s["low"], kind="round")
    nxt_same = {"rung": s["rung"], "mode": cur_mode, "context": "resume"}
    over = bool(budget and s["spend"] >= budget)
    if count == 0 and not flaky_only and not uncovered and panel != "full" and not (panel == "narrow" and s["recheck"]):
        if over:
            s["parked"] = "budget"
            res.update(action="budget", exit=0, next={}, why="approved on a %s round, but the final full-panel round "
                       "(L4) would spend past the budget (%s >= %s): parked for the owner" % (panel, s["spend"], budget))
        else:
            s["final"] = True
            res.update(action="final", exit=1, why="approved on a %s round: the full attacker panel reviews the final "
                       "round (L4)" % panel, next=dict(nxt_same, panel="full"))
            s["context"] = "resume"
    elif count == 0 and not flaky_only and not uncovered:
        if inp.get("security") and lows and not s["recheck"] and over:
            s["parked"] = "budget"
            res.update(action="budget", exit=0, next={}, why="approved with %d low(s) on a security item, but the "
                       "re-check would spend past the budget (%s >= %s): parked for the owner" % (len(lows), s["spend"],
                                                                                              budget))
        elif inp.get("security") and lows and not s["recheck"]:
            s["recheck"] = True
            res.update(action="recheck", exit=1, why="approved with %d low(s) on a security item: fixed plus ONE "
                       "narrow re-check (L1)" % len(lows), next=dict(nxt_same, narrow=True))
        else:
            s["closed"] = "clean"
            res.update(action="clean", exit=0, next={},
                       why="clean: no blocking finding, every claim covered, gates pass"
                           + ("; %d low(s): defer each with its reason or fix it (L1)" % len(lows) if lows else ""))
    elif budget and s["spend"] >= budget:
        s["parked"] = "budget"
        res.update(action="budget", exit=0, next={}, why="spend %s >= budget %s: parked for the owner (a park never "
                   "closes an item)" % (s["spend"], budget))
    elif top_strike >= STRIKES_TO_ACT:
        at3 = sorted([f for f, v in s["strikes"].items() if v >= STRIKES_TO_ACT], key=lambda x: (x.startswith("gate:"),
                                                                                            ordinal(x), x))
        packet = {"families": at3, "ledger": ledger_ref}
        if s["mode"] == "build" and s["rung"] != TOP:
            nr = next_rung(s["rung"], ladder)
            res.update(action="climb", exit=1, why="%s at 3 strikes on %s: climb one rung" % (", ".join(at3), s["rung"]))
            s["rung"], s["context"] = nr, "fresh"
        elif s["mode"] == "build":
            nr = redesign_rung(s["start"], ladder)
            res.update(action="redesign", exit=1, why="%s at 3 strikes at Top: redesign 1 by %s" % (", ".join(at3), nr))
            s["rung"], s["mode"], s["k"], s["context"] = nr, "redesign", 1, "fresh"
        elif s["rung"] != TOP:
            nr = next_rung(s["rung"], ladder)
            res.update(action="redesign", exit=1, why="%s at 3 strikes in redesign %d: redesign %d one rung up (%s)"
                       % (", ".join(at3), s["k"], s["k"] + 1, nr))
            s["rung"], s["k"], s["context"] = nr, s["k"] + 1, "fresh"
        else:
            s["parked"] = "owner"
            res.update(action="owner", exit=0, next={}, why="%s at 3 strikes on Top's redesign: parked for the owner "
                       "with the ledger, what each rung tried and a recommendation" % ", ".join(at3))
            return dict(res, state=s)
        res["next"] = {"rung": s["rung"], "mode": mode_str(s["mode"], s["k"]), "context": "fresh", "packet": packet}
    elif s["churn"] >= CHURN_TO_PARK or s.get("gchurn", 0) >= CHURN_TO_PARK:
        s["parked"] = "owner"
        res.update(action="owner", exit=0, next={}, why="churn at 3 (blocking counts not falling, no family at 2): "
                   "parked for the owner" if s["churn"] >= CHURN_TO_PARK else
                   "gate-only churn at 3 (3 gate-only rounds in a row, the failing gate count not falling): "
                   "parked for the owner")
    else:
        why = []
        if count:
            why.append("%d blocking (%d finding anchor(s), %d failing gate family(ies))" % (count, len(anchors),
                                                                                           len(fails)))
        if flaky_only:
            why.append("flaky gate(s), not a pass: %s" % ", ".join(sorted(flaky_only)))
        if uncovered:
            why.append("claim(s) with no covered entry: %s" % ", ".join(uncovered))
        res.update(action="next", exit=1, next=nxt_same, why="; ".join(why) or "next round")
        s["context"] = "resume"
    return dict(res, state=s)


# ----------------------------------------------------------------------------------------------------------------
# replay: the fixture scenarios, and an item's own rows
# ----------------------------------------------------------------------------------------------------------------

def replay_scenario(scn):
    cfg = dict({"deletes": [], "tests": [], "accepted_gaps": [], "removed_names": [], "changelog_fragment": None,
                "privacy": "public", "budget_tokens_eq": None, "task_class": "agent-code"}, **scn["item"])
    ladder = list(CLAUDE_RUNGS)
    state = initial_state(cfg)
    fams = Families([])
    out = []
    tree_map = scn.get("tree", {})
    deferred = [{"anchor": a} for a in scn.get("deferred", [])]
    rn = 0
    for r in scn["rounds"]:
        if state.get("closed") or state.get("parked"):
            break
        rn_this = state["round"] + 1
        tree = VirtualTree(r.get("tree", tree_map))
        review = {"findings": r.get("findings", []),
                  "covered": [{"claim": c, "how": "read", "ref": "fixture"} for c in r.get("covered", [])]}
        findings, covered, mal = normalise_findings({"main": review}, rn_this, cfg, tree, fams,
                                                    state["prev_blocking"], deferred, cfg["security"])
        inp = {"round": rn_this, "cost_tokens_eq": r.get("cost_tokens_eq", 0), "security": cfg["security"],
               "jobs_running": r.get("jobs_running") or [], "gates": r.get("gates", {}),
               "panel": r.get("panel", "full")}
        events = []
        if mal or r.get("malformed"):
            inp["malformed"] = mal or r["malformed"]
            inp["findings"] = []
        else:
            labs = {"R%d:main:%s" % (rn_this, k): {"lead": v} for k, v in r.get("labels", {}).items()}
            todo = [f for f in findings if f["in_scope"] and not f["known_deferred"]]
            lr = label_round(cfg["item"], rn_this, todo, labs, fams, state["prev_blocking"], tree, False,
                             open_families(state, fams))
            if lr["needs"]:
                raise Refused("scenario %s round %d: %s" % (scn.get("name"), rn_this, lr["needs"]))
            for f in findings:
                f["family"] = lr["assigned"].get(f["gid"])
            inp["findings"] = findings
            inp["uncovered"] = [c for c in cfg["claims"] if c not in covered]
            events = lr["events"]
        res = core_decide(state, inp, ladder)
        if res["kind"] != "wait":
            for e in events:
                fams.add(e)
        state = res["state"]
        out.append({"scenario": scn.get("name"), "round": rn_this, "rung": res["rung"], "mode": res["mode"],
                    "action": res["action"], "exit": res["exit"], "next": res["next"],
                    "families": [[x["id"], x["blocking"], x["strikes"]] for x in res["families"]],
                    "churn": res["churn"], "blocking": res["blocking"], "low": res["low"], "why": res["why"],
                    "warnings": res["warnings"], "closed": state.get("closed"), "parked": state.get("parked")})
    return out


def cmd_replay(a):
    target = a.target
    if os.path.isdir(target):
        files = sorted(f for f in os.listdir(target) if f.endswith(".json"))
        if not files:
            raise Refused("no *.json scenarios in %s" % target)
        buf = []
        for f in files:
            scn = read_json(os.path.join(target, f))
            if not isinstance(scn, dict) or "rounds" not in scn:
                raise Refused("%s is not a scenario" % f)
            for row in replay_scenario(scn):
                buf.append(canonical(row))
        sys.stdout.buffer.write(("\n".join(buf) + "\n").encode("utf-8"))
        return 0
    it = Item(target)
    state = initial_state(it.cfg)
    n = bad = 0
    for row in it.native_rows():
        if row["kind"] in ("answer", "event"):
            state = copy.deepcopy(row["state"])
            continue
        if row["kind"] == "wait":
            continue
        inp = read_json(it.rd(row["round"], "decide-input.json"))
        if not isinstance(inp, dict):
            print("round %s: decide-input.json is missing" % row["round"])
            bad += 1
            state = copy.deepcopy(row["state"])
            continue
        res = core_decide(state, inp["core"], inp["ladder"], it.p("ledger.jsonl"))
        same = (res["action"] == row["decision"]["action"] and res["state"] == row["state"]
                and res["families"] == row["families"] and sha_text(canonical(inp)) == row.get("decide_input"))
        n += 1
        if not same:
            bad += 1
            print("round %s: the row is NOT reproduced from its stored input" % row["round"])
        state = copy.deepcopy(row["state"])
    print("%d round row(s) reproduced, %d not" % (n - bad, bad) if bad else "%d round row(s) reproduced" % n)
    return 1 if bad else 0


# ----------------------------------------------------------------------------------------------------------------
# binding a review to a real run (4.5) and measuring cost
# ----------------------------------------------------------------------------------------------------------------

def model_matches(model_id, want):
    return isinstance(model_id, str) and want in re.split(r"[-_.@/]", model_id.lower())


def _efforts_in(v):
    if isinstance(v, str):
        return [v] if v else []
    if isinstance(v, dict):
        return [x for x in v.values() if isinstance(x, str) and x]
    if isinstance(v, list):
        return [x for x in v if isinstance(x, str) and x]
    return []


def _text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and isinstance(b.get("text"), str))
    return ""


def _ts(v):
    try:
        return datetime.datetime.strptime(str(v)[:19], "%Y-%m-%dT%H:%M:%S")
    except (TypeError, ValueError):
        return None


def transcript_scan(path, start=0):
    """The facts of a transcript's lines from `start` on (the segment a round binds), plus `lines` (the total, the
    next segment's start), `assistant_turns` in the segment, the timestamps around the segment boundary and
    whether 1-hour cache writes appear (the cache-warm window of 2.2)."""
    out = {"models": [], "efforts": [], "last_text": None, "writes": [], "first_user": None, "lines": 0,
           "assistant_turns": 0, "prev_last_ts": None, "first_ts": None, "has_1h": False}
    with open(path, encoding="utf-8", errors="replace") as fh:
        for i, line in enumerate(fh):
            out["lines"] = i + 1
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            msg = row.get("message") if isinstance(row.get("message"), dict) else {}
            usage = msg.get("usage") if isinstance(msg.get("usage"), dict) else {}
            cc = usage.get("cache_creation") if isinstance(usage.get("cache_creation"), dict) else {}
            if cc.get("ephemeral_1h_input_tokens"):
                out["has_1h"] = True
            if i < start:
                if _ts(row.get("timestamp")):
                    out["prev_last_ts"] = _ts(row.get("timestamp"))
                continue
            if out["first_ts"] is None and _ts(row.get("timestamp")):
                out["first_ts"] = _ts(row.get("timestamp"))
            if row.get("type") == "user" and out["first_user"] is None:
                out["first_user"] = _text_of(msg.get("content"))
            if row.get("type") != "assistant":
                continue
            out["assistant_turns"] += 1
            m = msg.get("model")
            if isinstance(m, str) and m and m != "<synthetic>":
                out["models"].append(m)
            out["efforts"] += _efforts_in(row.get("effort")) + _efforts_in(row.get("perTurnEffort"))
            for b in msg.get("content") if isinstance(msg.get("content"), list) else []:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "text" and isinstance(b.get("text"), str):
                    out["last_text"] = b["text"]
                if b.get("type") == "tool_use" and b.get("name") == "Write" and isinstance(b.get("input"), dict):
                    out["writes"].append(b["input"])
    if not out["efforts"] and not start:
        meta = read_json(path[:-len(".jsonl")] + ".meta.json") if path.endswith(".jsonl") else None
        if isinstance(meta, dict) and isinstance(meta.get("effort"), str):
            out["efforts"].append(meta["effort"])
    return out


def transcript_facts(path, start=0):
    """-> (models, efforts, last assistant text, Write inputs, first user turn's text) of the segment from `start`.
    Efforts come from the assistant rows' top-level `effort` and `perTurnEffort`, else the meta file."""
    f = transcript_scan(path, start)
    return f["models"], f["efforts"], f["last_text"], f["writes"], f["first_user"]


def cache_warm(scan):
    """2.2: a reviewer is resumed only while its cache is warm: 5 minutes, or 1 hour when its transcript shows
    1-hour writes. No timestamps on either side of the boundary means cold."""
    a, b = scan["prev_last_ts"], scan["first_ts"]
    if a is None or b is None:
        return False
    return 0 <= (b - a).total_seconds() <= (3600 if scan["has_1h"] else 300)


def check_model_effort(models, efforts, want_model, want_effort):
    if not models:
        return "the transcript records no model"
    bad = sorted({m for m in models if not model_matches(m, want_model)})
    if bad:
        return "model %s differs from the plan's %s" % (", ".join(bad), want_model)
    if not efforts:
        return "the transcript records no effort"
    bad_e = sorted({e for e in efforts if e != want_effort})
    if bad_e:
        return "effort %s differs from the plan's %s" % (", ".join(bad_e), want_effort)
    return ""


def bind_agent_review(review_bytes, transcript, review_path, want_model, want_effort, packet_sha=None, start=0):
    """The review's sha256 must equal the segment's last assistant text block, or the content of its last Write
    to the review path; every turn's model and effort must equal the plan; and (packet_sha) the segment's first
    user turn must carry the sha256 of this round's review packet, which names the tree hash and the plan. The
    segment is the transcript from `start` (a resumed reviewer's new turns only)."""
    models, efforts, last_text, writes, first_user = transcript_facts(transcript, start)
    why = check_model_effort(models, efforts, want_model, want_effort)
    if why:
        return False, why
    if packet_sha is not None and packet_sha not in (first_user or ""):
        return False, "the reviewer's first turn does not carry this round's review packet sha256 %s" % packet_sha[:16]
    want = sha_bytes(review_bytes)
    if last_text is not None and sha_text(last_text) == want:
        return True, "last text block"
    rp = os.path.realpath(review_path)
    to_path = [w for w in writes if isinstance(w.get("file_path"), str) and os.path.realpath(w["file_path"]) == rp]
    if to_path and isinstance(to_path[-1].get("content"), str) and sha_text(to_path[-1]["content"]) == want:
        return True, "last Write to the review path"
    return False, "the review's sha256 matches neither the last text block nor the last Write to %s" % review_path


def find_transcript(agent_id, projects_dir, session=None):
    sv, _ = savings_mod()
    return sv.find_agent_transcripts([agent_id], projects_dir, session).get(agent_id)


def farm_line(key):
    led = os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "usage", "savings.jsonl")
    hit = None
    for row in read_lines(led) if os.path.isfile(led) else []:
        if isinstance(row, dict) and row.get("key") == key:
            hit = row
    return hit


BIND_KEYS = {"agent": {"kind", "agent_id", "session"}, "drone": {"kind", "root", "unit", "run_id"},
             "farm": {"kind", "key"}}


def bind_farm_line(line, val, packet_sha):
    """A farm review: the ledger line is the plan's engine, not failed or rejected, and its packet's name carries
    the first 16 hex of this round's review packet sha256. -> (ok, why)."""
    if line.get("service") != val.get("engine") or line.get("status") in ("failed", "rejected"):
        return False, "the farm ledger line is for %s (%s), not the plan's %s" % (
            line.get("service"), line.get("status", "ok"), val.get("engine"))
    if packet_sha[:16] not in str(line.get("packet") or ""):
        return False, "the farm packet's name does not carry this round's review packet sha256 (first 16)"
    return True, "farm ledger key"


def drone_unit_problem(unit, val, packet_sha):
    """A drone review's unit must run the plan's validator (model and effort from its profile) and its task must
    carry this round's packet sha256. -> "" or the problem."""
    prof = unit.get("profile") if isinstance(unit.get("profile"), dict) else {}
    if val.get("kind") != "claude" or not model_matches(prof.get("model"), val.get("model")):
        return "the drone unit's model %s is not the plan's validator %s" % (prof.get("model"), val.get("model"))
    if prof.get("effort") != val.get("effort"):
        return "the drone unit's effort %s is not the plan's %s" % (prof.get("effort"), val.get("effort"))
    if packet_sha not in canonical({k: v for k, v in unit.items() if k != "profile"}):
        return "the drone unit's task does not carry this round's review packet sha256"
    return ""


def bind_review(it, rn, name, data, bind, plan, projects_dir, packet_sha, prior=None):
    """-> (ok, why, cost entry or None). A transcript is found only under the projects folder, by agent id: a
    bind file never names a path. An agent bound in an earlier round as a reviewer may be RESUMED (2.2, 11.1):
    only its turns after the last bound line count, its cache must be warm, and that segment's first user turn
    must carry this round's packet sha256. The cost entry carries (start, end) lines."""
    prior = prior or {"marks": {}, "roles": {}}
    val = plan["validator"]
    kind = bind.get("kind") if isinstance(bind, dict) else None
    if kind in BIND_KEYS and set(bind) - BIND_KEYS[kind]:
        return False, "bind file keys for %s are %s only" % (kind, ", ".join(sorted(BIND_KEYS[kind]))), None
    rpath = it.rd(rn, "reviews", name + ".json")
    if kind == "agent":
        if val["kind"] != "claude":
            return False, "the plan's validator is farm engine %s, not an agent" % val.get("engine"), None
        aid = str(bind.get("agent_id"))
        t = find_transcript(aid, None, bind.get("session"))
        if not t or not os.path.isfile(t):
            return False, "no transcript for agent %s under the projects folder" % aid, None
        start = 0
        if aid in prior["marks"]:
            if prior["roles"].get(aid) != "review":
                return False, "agent %s was bound as %s in an earlier round, not as a reviewer" % (
                    aid, prior["roles"].get(aid)), None
            start = prior["marks"][aid]
            scan = transcript_scan(t, start)
            if not scan["assistant_turns"]:
                return False, "resumed reviewer %s has no new turn since it was last bound" % aid, None
            if not cache_warm(scan):
                return False, "resumed reviewer %s: its cache is cold (2.2): a fresh reviewer gets the packet" % aid, \
                    None
        ok, why = bind_agent_review(data, t, rpath, val["model"], val["effort"], packet_sha, start)
        return ok, why, ("agent", aid, t, start, transcript_scan(t)["lines"]) if ok else None
    if kind == "drone":
        mc, _ = mc_mod()
        root, unit = bind.get("root"), bind.get("unit")
        try:
            plan_mc = mc.load_plan(root)
            st = mc.read_state(root)
            files = mc.verdict_files(root, plan_mc, unit)
            u = next(x for x in plan_mc["units"] if x.get("id") == unit)
        except Exception as e:                                   # noqa: BLE001
            return False, "gt_mc state for the drone unit is unreadable (%s)" % type(e).__name__, None
        why = drone_unit_problem(u, val, packet_sha)
        if why:
            return False, why, None
        rj = os.path.join(root, "mc", "units", str(unit), "review.json")
        if os.path.realpath(rj) not in [os.path.realpath(str(f)) for f in files]:
            return False, "gt_mc does not fingerprint mc/units/<unit>/review.json (rounds mode, P10a)", None
        s = (st or {}).get("units", {}).get(unit) or {}
        if s.get("status") != "passed" or s.get("verdict_digest") != mc.file_digest(files):
            return False, "the drone unit was not accepted, or its verdict changed since", None
        try:
            same = open(rj, "rb").read() == data
        except OSError:
            same = False
        if not same:
            return False, "the review is not byte-identical to the accepted drone verdict", None
        return True, "drone verdict fingerprint", ("drone", "%s:%s" % (unit, bind.get("run_id")), None)
    if kind == "farm":
        if val["kind"] != "farm":
            return False, "the plan's validator is %s, not a farm engine" % val.get("model"), None
        line = farm_line(bind.get("key"))
        if not line:
            return False, "no farm ledger line with key %s" % bind.get("key"), None
        ok, why = bind_farm_line(line, val, packet_sha)
        return ok, why, ("farm", bind["key"], line) if ok else None
    return False, "bind kind must be agent, drone or farm", None


def agent_cost_segment(sv, path, ident, start):
    """gt_savings' cost of the transcript lines from `start` on (a resumed agent pays only its new turns)."""
    if not start:
        return sv.agent_cost_of(path)
    work = tempfile.mkdtemp(prefix="rl-seg-")
    try:
        seg = os.path.join(work, "agent-%s.jsonl" % ident)
        with open(path, encoding="utf-8", errors="replace", newline="\n") as src, open(seg, "w", encoding="utf-8", newline="\n") as dst:
            for i, line in enumerate(src):
                if i >= start:
                    dst.write(line)
        return sv.agent_cost_of(seg)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def cost_of(entries):
    """entries: [(role, kind, ident, source[, start line])] -> {by_agent, round_tokens_eq, round_usd_estimated}."""
    by, eq, usd, unknown = {}, 0.0, 0.0, False
    sv = None
    for ent in entries:
        role, kind, ident, src = ent[:4]
        start = ent[4] if len(ent) > 4 else 0
        if kind == "agent":
            if sv is None:
                sv, _ = savings_mod()
            r = agent_cost_segment(sv, src, ident, start)
            e, u = float(r.get("tokens_eq") or 0), r.get("usd")
        elif kind == "farm":
            e, u = float(src.get("actual_eq") or 0), src.get("usd_spent")
        else:
            e, u = 0.0, None
        by["%s:%s" % (role, ident)] = round(e, 1)
        eq += e
        if u is None:
            unknown = True
        else:
            usd += float(u)
    return {"by_agent": by, "round_tokens_eq": round(eq, 1),
            "round_usd_estimated": None if unknown else round(usd, 6)}


# ----------------------------------------------------------------------------------------------------------------
# commands
# ----------------------------------------------------------------------------------------------------------------

def vault_path():
    v = os.environ.get("GT_VAULT")
    if v:
        return v
    cfg = read_json(os.path.join(os.path.expanduser("~"), ".claude", "vault-config.json"), {})
    return cfg.get("vault_path") if isinstance(cfg, dict) else None


def cmd_init(a):
    d = item_dir(a.item)
    if os.path.exists(os.path.join(d, "inputs.sha256")):
        raise Refused("item %s is already initialised" % a.item)
    if a.item in read_locks()["external"]:
        raise Refused("%s is an external claim's name (gt_review_loop.py claim): an item needs its own" % a.item)
    cfg = read_json(a.item_file)
    check_item(cfg, a.item)
    if str(cfg.get("start_rung") or "").startswith("farm:") and not cfg.get("build_test_command"):
        raise Refused("start_rung %s is a farm rung, so item.json needs build_test_command (the farm build runs it); "
                      "without it the first build would park the item" % cfg["start_rung"])
    cfg.setdefault("deletes", [])
    cfg.setdefault("tests", [])
    derived = []
    if a.derived:
        derived = read_list(open(a.derived, encoding="utf-8").read())
        hit = derived_overlap(cfg["writes"], derived, cfg["tree"])
        if hit:
            raise Refused("writes covers derived path(s) only the merge writes: %s; list narrower globs"
                          % ", ".join(hit))
    validators = a.validators or os.path.join(os.path.dirname(HERE), "templates", "review", "validators.tsv")
    read_validators(open(validators, encoding="utf-8").read())
    os.makedirs(d, mode=0o700, exist_ok=True)
    os.chmod(d, 0o700)
    inp = os.path.join(d, "inputs")
    if os.path.exists(inp):
        shutil.rmtree(inp)
    os.makedirs(inp, mode=0o700)
    write_json(os.path.join(inp, "item.json"), cfg)
    shutil.copyfile(validators, os.path.join(inp, "validators.tsv"))
    if a.derived:
        shutil.copyfile(a.derived, os.path.join(inp, "derived.txt"))
    vp = vault_path()
    ladder = a.ladder if a.ladder else (None if a.no_ladder else
                                        (os.path.join(vp, "farm-ladder.tsv") if vp else None))
    if ladder and os.path.isfile(ladder):
        shutil.copyfile(ladder, os.path.join(inp, "farm-ladder.tsv"))
    cals = a.calibrations if a.calibrations else (None if a.no_calibrations else
                                                  (os.path.join(vp, "Projects", "golden-thread", "farm",
                                                                "calibrations") if vp else None))
    if cals and os.path.isdir(cals):
        os.makedirs(os.path.join(inp, "calibrations"), mode=0o700)
        for f in sorted(os.listdir(cals)):
            if f.endswith(".md") and os.path.isfile(os.path.join(cals, f)):
                shutil.copyfile(os.path.join(cals, f), os.path.join(inp, "calibrations", f))
    prices = a.prices or find_script("gt_model_prices.json", "GT_REVIEW_PRICES")
    if prices and os.path.isfile(prices):
        shutil.copyfile(prices, os.path.join(inp, "gt_model_prices.json"))
    services = a.farm_services if a.farm_services else (None if a.no_farm_services else
                                                        (os.path.join(vp, "farm-services.md") if vp else None))
    if services and os.path.isfile(services):
        shutil.copyfile(services, os.path.join(inp, "farm-services.md"))
    if a.shadow_record:
        shutil.copyfile(a.shadow_record, os.path.join(d, "shadow-record.json"))
        os.chmod(os.path.join(d, "shadow-record.json"), 0o600)
    for root, dirs, files in os.walk(inp):
        for f in files:
            os.chmod(os.path.join(root, f), 0o600)
    h = inputs_hash(d)
    write_private(os.path.join(d, "inputs.sha256"), h + "\n")
    snap = snapshot_tree(cfg["tree"], cfg["writes"] + cfg["deletes"], os.path.join(d, "blobs"))
    write_json(os.path.join(d, "rounds", "0", "snapshot.json"), snap)
    print(canonical({"item": a.item, "inputs_hash": h, "tree_hash": snap["hash"], "files": len(snap["files"])}))
    return 0


REACH_MAX_AGE = 24 * 3600          # L13: a reachability record older than this says nothing about the engine now


def load_reach(path, max_age=None):
    """The reach file; with max_age (the item's own reach.json) an engine whose record is older than that, undated
    or dated in the future is read as down."""
    if not path:
        return {}
    r = read_json(path)
    if not isinstance(r, dict):
        raise Refused("--reach is a JSON object {engine: {state, fingerprint, local, usd_per_mtok, at}}")
    if max_age is not None:
        now = time.time()
        for e, v in list(r.items()):
            if not isinstance(v, dict):
                continue
            try:
                at = datetime.datetime.strptime(str(v.get("at")), "%Y-%m-%dT%H:%M:%SZ").replace(
                    tzinfo=datetime.timezone.utc).timestamp()
            except ValueError:
                at = None
            if at is None or now - at > max_age or at - now > 300:
                r[e] = dict(v, state="down", stale=True)
    return r


def last_render_refused(it):
    if not it.rows:
        return False
    head = it.rows[-1]["hash"]
    recs = [r for r in read_lines(it.p("rendered.jsonl")) if r.get("row") == head]
    return bool(recs) and recs[-1].get("state") == "refused"


def panel_for(it, state, rn):
    """L4: the full attacker panel (item.json `panel`, default ["main"]) on the first round of a new design and on
    the final round (after a `final` decision); the narrow re-check after `recheck`; otherwise one correctness
    reviewer ("main") plus the attackers whose families have open blocking findings."""
    full = list(it.cfg.get("panel") or ["main"])
    first_of_design = rn == 1 or (state.get("last") is not None and state["last"] != [state["rung"], state["mode"],
                                                                                        state["k"]]
                                  and state["mode"] == "redesign")
    if first_of_design or state.get("final"):
        return {"panel": "full", "attackers": [], "reviewers": full}
    if state.get("recheck"):
        return {"panel": "narrow", "attackers": [], "reviewers": ["main"]}
    fams = Families(it.fam_events)
    open_f = {f for f, v in state.get("strikes", {}).items() if v > 0 and not f.startswith("gate:")}
    names = set()
    for f in open_f:
        for x in fams.findings.get(f, []):
            parts = x["id"].split(":")
            if len(parts) == 3 and parts[1] not in ("main", "correctness"):
                names.add(parts[1])
    return {"panel": "correctness", "attackers": sorted(names), "reviewers": ["main"] + sorted(names)}


def cmd_next(a):
    with merge_reader():                 # 6.2 step 5: merge.lock shared while a base path is handed out
        return _cmd_next(a)


def _cmd_next(a):
    it = Item(a.item)
    with ItemLock(it.dir):
        st = it.state()
        if st.get("closed"):
            raise Refused("item %s is %s: no further round" % (a.item, st["closed"]))
        if st.get("parked"):
            raise Refused("item %s is parked (%s): waiting for the owner's answer (gt_review_loop.py answer %s ...)"
                          % (a.item, st["parked"], a.item))
        if last_render_refused(it):
            raise Refused("the last row's vault copy was refused by the write queue: fix it and render again")
        n = st["round"] + 1
        pp = it.rd(n, "plan.json")
        if os.path.isfile(pp):
            waits = [r for r in it.native_rows() if r["kind"] == "wait" and r.get("round") == n]
            if waits and it.round_row(n) is None:
                plan = read_json(pp)
                plan["collect"] = True
                return emit(plan, a.json, ["round %d resumes: a job was running; collect it" % n])
            raise Refused("round %d has no row: run gt_review_loop.py decide %s --round %d first" % (n, a.item, n))
        if st.get("budget") and st["spend"] >= st["budget"]:
            raise Refused("spend %s >= budget %s: parked" % (st["spend"], st["budget"]))
        cfg = it.cfg
        # P7: with no --reach, the item's own reach.json (written beside the item by the lead or a probe) is read,
        # so an unattended run plans with the same reachability a lead would pass
        reach = a.reach or (it.p("reach.json") if os.path.isfile(it.p("reach.json")) else None)
        engines = engine_table(it.cals, load_reach(reach, None if a.reach else REACH_MAX_AGE),
                               engine_locality(it.p("inputs", "farm-services.md")))
        ladder = rung_ladder(cfg, engines, it.ladder_tsv)
        rung, notes = st["rung"], []
        while rung.startswith("farm:") and rung not in ladder:
            notes.append("%s is down, stale or not able to take %s: next rung" % (rung, cfg.get("task_class",
                                                                                               "agent-code")))
            rung = next_rung(rung, ladder)
        if rung.startswith("farm:") and cfg["security"]:
            rung = "sonnet"
        builder = {"kind": "farm", "engine": rung[5:]} if rung.startswith("farm:") else \
            {"kind": "claude", "model": rung}
        builder.update(effort=cfg.get("effort", "high"), rung=rung,
                       context=st["context"] if rung == st["rung"] else "fresh")
        validator = pick_validator(rung, cfg["security"], cfg["privacy"], cfg.get("task_class", "agent-code"),
                                   engines, it.validators)
        classifier = pick_classifier(cfg["privacy"], engines)
        last = it.round_row(st["round"]) if st["round"] else None
        warnings = []
        if st.get("budget") and st["spend"] >= 0.75 * st["budget"]:
            warnings.append("spend %s is at or over 75%% of the budget %s" % (st["spend"], st["budget"]))
        plan = {"v": V, "item": a.item, "round": n, "inputs_hash": it.inputs_hash, "rung": rung,
                "mode": mode_str(st["mode"], st["k"]), "builder": builder, "validator": validator,
                "classifier": classifier, "ladder": ladder, "reachability": {e: {"state": v["state"], "at": v["at"]}
                                                                             for e, v in engines.items()},
                "fingerprints": {e: v["fingerprints"] for e, v in engines.items()},
                "local": {e: v["local"] for e, v in engines.items()},
                "review": panel_for(it, dict(st, rung=rung), n),
                "rereview": bool(st.get("next_extra", {}).get("rereview")),
                "triage": bool(st.get("next_extra", {}).get("triage")),
                "packet": (last or {}).get("decision", {}).get("next", {}).get("packet"),
                "notes": notes, "warnings": warnings, "ledger": it.p("ledger.jsonl"),
                "ledger_head": it.rows[-1]["hash"] if it.rows else GENESIS}
        write_json(pp, plan)
        append_chain(it.p("plans.jsonl"), {"v": V, "kind": "plan", "round": n, "sha256": sha_file(pp)}, it.plans)
        return emit(plan, a.json, ["round %d on %s (%s); validator %s; classifier %s" % (
            n, rung, plan["mode"], validator.get("model") or validator.get("engine"),
            classifier.get("model") or classifier.get("engine"))] + notes + warnings)


def emit(obj, as_json, lines):
    if not as_json:
        for l in lines:
            print(l)
    print(canonical(obj))
    return 0


def cmd_snapshot(a):
    it = Item(a.item)
    if a.round < 1:
        raise Refused("round 0 is the init snapshot")
    if not os.path.isfile(it.rd(a.round, "plan.json")):
        raise Refused("round %d has no plan (run next)" % a.round)
    with ItemLock(it.dir):
        p = it.rd(a.round, "snapshot.json")
        if reviews_started(it, a.round) and os.path.isfile(p):
            raise Refused("round %d already has reviews: its snapshot is what they reviewed and cannot be taken again"
                          % a.round)
        snap = snapshot_tree(it.tree, it.keep_globs(), it.p("blobs"))
        old = read_json(p)
        if old and old.get("hash") != snap["hash"] and not a.force:
            raise Refused("round %d already has a snapshot of a different tree (use --force to take it again)"
                          % a.round)
        if it.round_row(a.round):
            raise Refused("round %d already has a row: its snapshot is fixed" % a.round)
        write_json(p, snap)
    print(canonical({"round": a.round, "tree_hash": snap["hash"], "files": len(snap["files"])}))
    return 0


def reviews_started(it, n):
    d = it.rd(n, "reviews")
    return os.path.isdir(d) and any(os.scandir(d))


def check_plan(it, n):
    """-> the round's plan, refused unless its sha256 is the one `next` recorded in plans.jsonl."""
    pp = it.rd(n, "plan.json")
    plan = read_json(pp)
    if not isinstance(plan, dict):
        raise Refused("round %d has no plan.json (gt_review_loop.py next %s)" % (n, it.name))
    if it.recorded("plan", n) != sha_file(pp):
        raise Refused("round %d's plan.json is not the one `next` wrote (its sha256 differs from plans.jsonl)" % n)
    return plan


def last_decided(it, n):
    """-> the last round row before n whose round was not malformed."""
    for r in reversed(it.native_rows()):
        if r["kind"] == "round" and r["round"] < n and r["decision"]["action"] != "malformed":
            return r
    return None


def changed_since(a, b):
    return sorted(p for p in set(a["files"]) | set(b["files"]) if a["files"].get(p) != b["files"].get(p))


def narrow_eligible(it, n):
    """2.2: a narrow re-check only after a round (the last one that was not malformed) with no high, where every
    blocking medium is a single-anchor fix (its family has one anchor and nothing outside the fixed findings'
    files changed, tests aside) with a proven failing-first test. -> (ok, why)."""
    last = last_decided(it, n)
    if last is None:
        return False, "no decided round before this one"
    fl = last.get("finding_list") or []
    if last["findings"]["high"] or any(x["severity"] == "high" and x.get("blocking") for x in fl):
        return False, "round %d had a high" % last["round"]
    fams = Families([e for e in it.fam_events if e.get("round", 0) <= last["round"]])
    meds = [x for x in fl if x.get("blocking") and x["severity"] == "medium"]
    for m in meds:
        if len(fams.anchors.get(m.get("family"), [])) != 1:
            return False, "medium %s is not a single-anchor finding (family %s has %d anchors)" % (
                m["gid"], m.get("family"), len(fams.anchors.get(m.get("family"), [])))
    b = read_json(it.rd(n, "builder.json"), {}) or {}
    ff = read_json(it.rd(n, "failing_first.json"), {}) or {}
    snap = read_json(it.rd(n, "snapshot.json")) or {}
    proven = set(ff.get("proven") or []) if ff.get("snapshot") == snap.get("hash") else set()
    fixes = b.get("fixes") if isinstance(b.get("fixes"), dict) else {}
    for m in meds:
        if not (set(fixes.get(m["gid"]) or []) & proven):
            return False, "medium %s has no proven failing-first test" % m["gid"]
    fixed_files = {x["anchor"]["file"] for x in fl if x.get("in_scope") and not x.get("known_deferred")
                   and x["severity"] in ("medium", "low")}
    named = {t.rsplit("::", 1)[0] for t in (b.get("failing_first") or []) if isinstance(t, str)}
    prev = read_json(it.rd(last["round"], "snapshot.json"))
    if not prev or not snap:
        return False, "the snapshots to compare are missing"
    tests = it.cfg.get("tests") or []
    stray = [p for p in changed_since(prev, snap) if p not in fixed_files and p not in named and not matches(p, tests)]
    if stray:
        return False, "the fix touched files outside the fixed findings: %s" % ", ".join(stray[:5])
    return True, ""


def cmd_packet(a):
    """The review packet for round n, written after the snapshot (and failing-first) and before any review: it
    names the tree hash and the plan's sha256, the panel and its reviewers. Each reviewer's first turn must carry
    the packet's sha256; `decide` refuses a review that does not."""
    it = Item(a.item)
    n = a.round
    with ItemLock(it.dir):
        it = Item(a.item)
        plan = check_plan(it, n)
        snap = read_json(it.rd(n, "snapshot.json"))
        if not snap:
            raise Refused("round %d has no snapshot" % n)
        if snapshot_tree(it.tree, [])["hash"] != snap["hash"]:
            raise Refused("the tree changed since round %d's snapshot" % n)
        if reviews_started(it, n):
            raise Refused("round %d already has reviews: its packet is fixed" % n)
        want = plan["review"]["panel"]
        panel = "full" if a.full else ("narrow" if a.narrow else want)
        if want == "full" and panel != "full":
            raise Refused("the plan asks for the full panel on this round (L4)")
        if panel == "narrow":
            ok, why = narrow_eligible(it, n)
            if not ok:
                raise Refused("a narrow re-check is not allowed: %s (use --full)" % why)
        reviewers = plan["review"]["reviewers"] if panel == want else \
            (["main"] if panel == "narrow" else list(it.cfg.get("panel") or ["main"]))
        _, prev = prior_snapshot(it, n)
        cfg = it.cfg
        packet = {"v": V, "item": it.name, "round": n, "plan_sha256": sha_file(it.rd(n, "plan.json")),
                  "tree_hash": snap["hash"], "panel": panel, "reviewers": reviewers, "claims": cfg["claims"],
                  "accepted_gaps": cfg.get("accepted_gaps", []),
                  "deferred": [{"anchor": d["anchor"], "reason": d["reason"]} for d in it.deferred()],
                  "artifacts": {"tree": it.tree, "writes": cfg["writes"], "deletes": cfg.get("deletes", [])},
                  "touched": changed_since(prev, snap),
                  "rules": "design-27 D7 2.2-2.3: blocking = any high, any medium with expected use (security items: "
                           "any medium); return {findings, covered}",
                  "output": {"findings": [{"id": "", "severity": "|".join(SEVERITIES), "use": "|".join(USES),
                                           "anchor": {"file": "", "symbol": "", "line": 0}, "claim": "<=300",
                                           "evidence": "", "repro": ""}],
                             "covered": [{"claim": "<claim id>", "how": "measured|read", "ref": ""}]}}
        pp = it.rd(n, "review-packet.json")
        write_json(pp, packet)
        sha = sha_file(pp)
        append_chain(it.p("plans.jsonl"), {"v": V, "kind": "packet", "round": n, "sha256": sha, "panel": panel},
                     it.plans)
    print(canonical({"item": it.name, "round": n, "packet_sha256": sha, "panel": panel, "reviewers": reviewers}))
    return 0


def prior_snapshot(it, n):
    for k in range(n - 1, -1, -1):
        s = read_json(it.rd(k, "snapshot.json"))
        if s:
            return k, s
    raise Refused("no earlier snapshot (init takes round 0)")


def cmd_scope(a):
    it = Item(a.item)
    snap = read_json(it.rd(a.round, "snapshot.json"))
    if not snap:
        cmd_snapshot(argparse.Namespace(item=a.item, round=a.round, force=False))
        snap = read_json(it.rd(a.round, "snapshot.json"))
    base = read_json(it.rd(0, "snapshot.json"))
    g = scope_gates(base, snap, it.cfg["writes"], it.cfg.get("deletes", []), it.derived)
    write_json(it.rd(a.round, "gates.d", "scope.json"), {"gates": g})
    bad = sorted(k for k, v in g.items() if v == "fail")
    print(canonical({"round": a.round, "scope": "fail" if bad else "pass", "files": [b[len("gate:scope:"):]
                                                                                    for b in bad]}))
    return 1 if bad else 0


OUTCOME_FAIL_RE = re.compile(r"^FAILED \S+::\S+(?: - (.*))?$", re.M)    # pytest node ids; not unittest's FAILED (...)


def classify_outcome(output, rc):
    """-> assertion | error | skip | pass | none. Only an assertion failure proves a test failed first: pytest
    FAILED with AssertionError or an assert diff, unittest FAIL; ERROR, ImportError, collection errors and skips
    do not count."""
    t = output or ""
    if re.search(r"^ERROR\b", t, re.M) or "errors during collection" in t or re.search(r"\b\d+ errors? in\b", t):
        return "error"
    fails = OUTCOME_FAIL_RE.findall(t)
    if fails:
        if all(m and (m.startswith("AssertionError") or m.startswith("assert ")) for m in fails):
            return "assertion"
        return "error"
    if re.search(r"^FAIL: ", t, re.M):
        return "assertion" if "AssertionError" in t else "error"
    passed = re.search(r"\b(\d+) passed\b", t)
    skipped = re.search(r"\b(\d+) skipped\b", t)
    if passed and rc == 0:
        return "pass"
    if skipped and rc == 0:
        return "skip"
    m = re.search(r"^Ran (\d+) tests?", t, re.M)
    if m and int(m.group(1)) > 0 and re.search(r"^OK\b", t, re.M):
        return "skip" if re.search(r"^OK \(skipped=(\d+)\)", t, re.M) and \
            re.search(r"^OK \(skipped=(\d+)\)", t, re.M).group(1) == m.group(1) else "pass"
    if "no tests ran" in t or rc == 5 or (m and int(m.group(1)) == 0):
        return "none"
    return "error" if rc else "none"


def run_one_test(tree, rel_test, name, home, timeout=900):
    """Run one named test with a fresh HOME inside `home`; -> classify_outcome's verdict."""
    if not TEST_NAME_RE.match(name or "") or not safe_rel(rel_test):
        raise Refused("test names match ^test_[a-z0-9_]+$ and files are paths inside the tree")
    path = os.path.join(tree, rel_test)
    if not contained(path, tree) or not os.path.isfile(path):
        raise Refused("%s is not a file inside the tree" % rel_test)
    h = tempfile.mkdtemp(prefix="rl-home-", dir=home)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "GT_"))}
    env.update(HOME=h, USERPROFILE=h, PYTHONDONTWRITEBYTECODE="1")    # -I ignores it: -B is what counts
    try:
        col = subprocess.run([sys.executable, "-I", "-B", "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider",
                              path], cwd=os.path.dirname(path), env=env, capture_output=True, text=True,
                             timeout=timeout)
        if "No module named pytest" in col.stderr:
            p = subprocess.run([sys.executable, "-I", "-B", "-m", "unittest", "discover", "-s", os.path.dirname(path),
                                "-p", os.path.basename(path), "-k", name, "-v"], cwd=os.path.dirname(path), env=env,
                               capture_output=True, text=True, timeout=timeout)
            return classify_outcome(p.stdout + p.stderr, p.returncode)
        ids = [l.strip() for l in col.stdout.splitlines() if l.strip().endswith("::" + name)]
        if not ids:
            return "error" if re.search(r"^ERROR\b|errors? during collection", col.stdout, re.M) else "none"
        p = subprocess.run([sys.executable, "-I", "-B", "-m", "pytest", "-q", "-rA", "-p", "no:cacheprovider"] + ids,
                           cwd=os.path.dirname(path), env=env, capture_output=True, text=True, timeout=timeout)
        return classify_outcome(p.stdout + p.stderr, p.returncode)
    except subprocess.TimeoutExpired:
        return "error"
    finally:
        shutil.rmtree(h, ignore_errors=True)


def materialise(it, snap, dest, keep_now=()):
    """A copy of the tree holding `snap`'s content for every file under writes and deletes, except the item's
    `tests` globs and the files in keep_now (the named test files), which keep the round's own content: a test
    the builder just wrote must exist in the "before" tree to fail there."""
    src = it.tree
    if sys.platform == "darwin":
        r = subprocess.run(["cp", "-c", "-R", src.rstrip("/") + "/", dest], capture_output=True)
        if r.returncode != 0:
            shutil.copytree(src, dest, symlinks=True, dirs_exist_ok=True)
        for dirpath, dirs, _f in os.walk(dest):
            for d in [d for d in dirs if d == "__pycache__"]:
                shutil.rmtree(os.path.join(dirpath, d), ignore_errors=True)
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
    else:
        shutil.copytree(src, dest, symlinks=True, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns(*SKIP_DIRS))
    keep = it.keep_globs()
    now = snapshot_tree(dest, keep)
    for rel in sorted(set(now["files"]) | set(snap["files"])):
        if not matches(rel, keep):
            continue
        want = snap["files"].get(rel)
        p = os.path.join(dest, rel)
        if want is None:
            if os.path.lexists(p):
                os.unlink(p)
        elif now["files"].get(rel) != want:
            blob = it.p("blobs", want)
            if not os.path.isfile(blob):
                raise Refused("no blob for %s in the earlier snapshot" % rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            shutil.copyfile(blob, p)
    tests = it.cfg.get("tests") or []
    for rel in sorted(set(now["files"])):
        if (rel in keep_now or matches(rel, tests)) and not now["files"][rel].startswith("symlink:"):
            p = os.path.join(dest, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            shutil.copyfile(os.path.join(it.tree, rel), p)


# S2 H2 (D7 P8/S3): run_one_test is a plain host subprocess (real HOME, network, no wall). A drone-built item's test
# files and conftest.py are drone-written, and the qualified guest has no failing-first runner (it runs whole files
# against the base, never a named test on the previous snapshot), so for a drone-built item failing-first runs NOWHERE:
# it is refused before anything is copied or run, and the gate parks the item attended_only. An attended item's tests
# already run on the host in the tests gate (the attended builder is outside the 0.23 bar), so it keeps this path.
FF_GUEST_ONLY = ("attended_only: failing-first for a drone-built item runs only in the guest, which has no "
                 "failing-first runner: nothing ran on the host")


def cmd_failing_first(a):
    it = Item(a.item)
    n = a.round
    if is_drone_built(it, n):
        raise Refused(FF_GUEST_ONLY)
    b = read_json(it.rd(n, "builder.json"), {}) or {}
    claimed = b.get("failing_first") or []
    snap = read_json(it.rd(n, "snapshot.json"))
    if not snap:
        raise Refused("round %d has no snapshot" % n)
    if snapshot_tree(it.tree, [])["hash"] != snap["hash"]:
        raise Refused("the tree changed since round %d's snapshot" % n)
    _, prev = prior_snapshot(it, n)
    proven, detail, gates = [], {}, {}
    work = tempfile.mkdtemp(prefix="rl-ff-")
    try:
        old = os.path.join(work, "tree")
        named = {t.rsplit("::", 1)[0] for t in claimed if isinstance(t, str) and "::" in t}
        materialise(it, prev, old, named)
        for t in claimed:
            if not isinstance(t, str) or "::" not in t:
                raise Refused("failing_first entries are FILE::test_name")
            rel, name = t.rsplit("::", 1)
            before = run_one_test(old, rel, name, work)
            after = run_one_test(it.tree, rel, name, work) if before == "assertion" else "not run"
            detail[t] = {"before": before, "after": after}
            ok = before == "assertion" and after == "pass"
            if ok:
                proven.append(t)
            fam = "gate:failing_first:" + rel
            gates[fam] = "fail" if (not ok or gates.get(fam) == "fail") else "pass"
    finally:
        shutil.rmtree(work, ignore_errors=True)
    write_json(it.rd(n, "failing_first.json"), {"claimed": claimed, "proven": proven, "detail": detail,
                                                "snapshot": snap["hash"]})
    write_json(it.rd(n, "gates.d", "failing_first.json"), {"gates": gates})
    print(canonical({"round": n, "claimed": len(claimed), "proven": len(proven), "detail": detail}))
    return 0 if len(proven) == len(claimed) else 1


def load_reviews(it, n):
    d = it.rd(n, "reviews")
    out = {}
    if not os.path.isdir(d):
        return out
    for f in sorted(os.listdir(d)):
        if f.endswith(".json") and not f.endswith(".bind.json"):
            name = f[:-5]
            if not REVIEW_NAME_RE.match(name):
                raise Refused("review names are lowercase letters, digits, - and _ (got %s)" % name)
            with open(os.path.join(d, f), "rb") as fh:
                out[name] = fh.read()
    return out


def open_families(state, fams):
    return {f for f, v in state.get("strikes", {}).items() if v > 0 and not f.startswith("gate:")} | \
        {f["id"] for f in state.get("families_last", []) if not f["id"].startswith("gate:")}


def cmd_classify_packet(a):
    it = Item(a.item)
    st = it.state()
    fams = Families(it.fam_events)
    out = []
    tree = FsTree(it.tree)
    for name, data in load_reviews(it, a.round).items():
        try:
            doc = json.loads(data)
        except ValueError:
            raise Refused("review %s is not JSON" % name)
        fs, _, why = check_review(doc, name, it.cfg["claims"])
        if why:
            raise Refused(why)
        for f in fs:
            g = dict(f, gid="R%d:%s:%s" % (a.round, name, f["id"]))
            if matches(f["anchor"]["file"], it.cfg["writes"]) and tree.exists(f["anchor"]["file"]):
                out.append(classifier_packet(g, fams, open_families(st, fams)))
    print(json.dumps(out, indent=2, sort_keys=True))
    return 0


def merged_gates(it, n):
    gates, tests = {}, {}
    srcs = [it.rd(n, "gates.json")] + sorted(_glob.glob(it.rd(n, "gates.d", "*.json")))
    for p in srcs:
        if not os.path.isfile(p):
            continue
        d = read_json(p)
        if not isinstance(d, dict) or not isinstance(d.get("gates", {}), dict):
            raise Refused("%s is not {gates: {family: pass|fail|flake}, tests: {...}}" % os.path.basename(p))
        for g, v in d.get("gates", {}).items():
            if not GATE_RE.match(g) or v not in GATE_STATES:
                raise Refused("gate %r: families are gate:<kind>:<file>, states pass|fail|flake" % g)
            gates[g] = "fail" if "fail" in (v, gates.get(g)) else ("flake" if "flake" in (v, gates.get(g)) else v)
        if isinstance(d.get("tests"), dict):
            tests.update(d["tests"])
    return gates, tests


def jobs_running(it, n, act=True):
    """The round's jobs still running. A P8 job record (pid + process start time) is collected (5.3): running only
    while that pid is alive with that start time, killed past its wall cap, re-run once when lost (act=True). A
    record without a start time (written by hand, before P8) counts as running until its .done exists."""
    d = it.rd(n, "jobs")
    if not os.path.isdir(d):
        return []
    names = {f[:-5] for f in os.listdir(d) if f.endswith(".json") and not f.endswith(".spec.json")}
    names |= {f[:-8] for f in os.listdir(d) if f.endswith(".pending")}
    out = []
    for name in sorted(names):
        if os.path.exists(os.path.join(d, name + ".done")):
            continue
        if collect_job(d, name, act=act)["state"] in ("running", "rerun"):
            out.append(name)
    return out


def introduced_by_fix(it, n, findings):
    if n < 2:
        return 0
    cur = read_json(it.rd(n, "snapshot.json"))
    try:
        _, prev = prior_snapshot(it, n)
    except Refused:
        return 0
    count = 0
    for f in findings:
        if not f.get("blocking"):
            continue
        rel = f["anchor"]["file"]
        a, b = prev["files"].get(rel), cur["files"].get(rel)
        if a == b:
            continue
        try:
            old = open(it.p("blobs", a), encoding="utf-8", errors="replace").read() if a else ""
            new = open(it.p("blobs", b), encoding="utf-8", errors="replace").read() if b else None
        except OSError:
            new = None
        if new is None:
            count += 1
            continue
        hs = hunks(old, new)
        line, sym = f["anchor"]["line"], f["anchor"]["symbol"]
        if line:
            lines = [line]
        elif sym:
            lines = [i for i, l in enumerate(new.splitlines(), 1) if word_re(sym).search(l)]
        else:
            count += 1
            continue
        if any(s <= ln <= e for ln in lines for s, e in hs):
            count += 1
    return count


def gather_round(it, n, plan, projects_dir, st, gate_only=False):
    """Everything decide reads for round n, checked and normalised; `st` is the state BEFORE round n.
    gate_only (P7): the gates failed, so the starter skipped the review: no packet and no review are read.
    -> dict (raises Refused for missing input)."""
    cfg = it.cfg
    fams = Families([e for e in it.fam_events if e.get("round", 0) < n])
    tree = FsTree(it.tree)
    g = {"state": st, "fams": fams, "malformed": None, "cost_entries": [], "binds": {}, "missing": [],
         "bound": {"agent": [], "farm": [], "drone": [], "marks": {}, "roles": {}}, "reviewed_by": []}
    snap = read_json(it.rd(n, "snapshot.json"))
    if not snap:
        raise Refused("round %d has no snapshot (gt_review_loop.py snapshot %s --round %d)" % (n, it.name, n))
    if snapshot_tree(it.tree, [])["hash"] != snap["hash"]:
        raise Refused("the tree changed since round %d's snapshot: gate and review the tree as it is now" % n)
    pp = it.rd(n, "review-packet.json")
    packet = read_json(pp)
    if gate_only:
        packet, packet_sha = {"panel": "none", "reviewers": []}, None
    elif not isinstance(packet, dict):
        raise Refused("round %d has no review packet (gt_review_loop.py packet %s --round %d)" % (n, it.name, n))
    else:
        packet_sha = sha_file(pp)
        if it.recorded("packet", n) != packet_sha:
            raise Refused("round %d's review-packet.json is not the one `packet` wrote" % n)
        if packet.get("plan_sha256") != sha_file(it.rd(n, "plan.json")) or packet.get("tree_hash") != snap["hash"]:
            raise Refused("round %d's review packet names another plan or tree" % n)
    g["packet"] = packet
    raw = {} if gate_only else load_reviews(it, n)
    timed_out = [] if gate_only else timed_out_jobs(it, n, ("review", "classify"))   # 13 R4: malformed, no strike
    if not raw and not timed_out and not gate_only:
        raise Refused("round %d has no review in rounds/%d/reviews/" % (n, n))
    reviews, mal = {}, None
    if timed_out:
        mal = "job(s) %s hit the wall cap: a malformed round (no strike), re-run per 11.1" % ", ".join(timed_out)
    earlier = it.bound_before(n)

    def bind_id(kind, ident, role, resumable=False, mark=None):
        """One run, one round: an id twice in this round is refused; an id from an earlier round is refused unless
        the caller already checked it as a resume (agents only; a farm key or a drone run never repeats)."""
        nonlocal mal
        if ident in g["bound"][kind]:
            mal = mal or "%s: %s %s is bound twice in this round" % (role, kind, ident)
        elif ident in earlier.get(kind, set()) and not resumable:
            mal = mal or "%s: %s %s is already bound to an earlier round" % (role, kind, ident)
        g["bound"][kind].append(ident)
        if kind == "agent":
            g["bound"]["roles"][ident] = role.split(" ")[0]
            if mark is not None:
                g["bound"]["marks"][ident] = mark

    b = read_json(it.rd(n, "builder.json"))
    if not isinstance(b, dict):
        raise Refused("round %d has no builder.json" % n)
    if set(b) - {"agent_id", "session", "farm_key", "drone_run", "failing_first", "fixes", "none"}:
        mal = "builder.json keys are agent_id, session, farm_key, drone_run, failing_first, fixes and none only"
    bp = plan["builder"]
    if b.get("none") is True:
        # N3: a round with nothing to build (a final round, a re-review): the tree must be the previous round's
        _, prev = prior_snapshot(it, n)
        if set(b) & {"agent_id", "farm_key", "drone_run"}:
            mal = mal or "builder.json says none and names a run"
        elif prev.get("hash") != snap["hash"]:
            mal = mal or "builder.json says none, but the tree changed since the previous snapshot"
    elif b.get("agent_id"):
        aid, start = str(b["agent_id"]), 0
        if aid in earlier["agent"]:
            if bp.get("context") != "resume":
                mal = mal or "the plan says fresh: builder agent %s from an earlier round cannot build it" % aid
            elif earlier["roles"].get(aid) != "builder":
                mal = mal or "agent %s was bound as %s in an earlier round, not as the builder" % (
                    aid, earlier["roles"].get(aid))
            start = earlier["marks"].get(aid, 0)
        if bp["kind"] != "claude":
            bind_id("agent", aid, "builder", resumable=True)
            mal = mal or "builder.json names an agent but the plan's builder is farm engine %s" % bp.get("engine")
        else:
            t = find_transcript(aid, None, b.get("session"))
            if not t or not os.path.isfile(t):
                bind_id("agent", aid, "builder", resumable=True)
                mal = mal or "no transcript for builder agent %s under the projects folder" % aid
            else:
                scan = transcript_scan(t, start)
                bind_id("agent", aid, "builder", resumable=True, mark=scan["lines"])
                why = check_model_effort(scan["models"], scan["efforts"], bp["model"], bp["effort"])
                if start and not scan["assistant_turns"]:
                    mal = mal or "resumed builder %s has no new turn since it was last bound" % aid
                elif why:
                    mal = mal or "builder: " + why
                else:
                    g["cost_entries"].append(("build", "agent", aid, t, start))
    elif b.get("farm_key"):
        bind_id("farm", str(b["farm_key"]), "builder")
        line = farm_line(b["farm_key"])
        if not line or bp["kind"] != "farm" or line.get("service") != bp["engine"]:
            mal = mal or "builder farm key %s does not match the plan's builder" % b["farm_key"]
        else:
            g["cost_entries"].append(("build", "farm", b["farm_key"], line))
    elif b.get("drone_run"):
        mal = mal or "a drone builder is bound only by the P10b supervisor record, which does not exist yet"
    else:
        mal = mal or "builder.json names no agent_id, farm_key or drone_run (or none, when nothing was built)"
    for name in packet.get("reviewers") or []:
        if name not in raw:
            mal = mal or "the %s panel lacks reviewer %s" % (packet.get("panel"), name)
    for name, data in raw.items():
        bind = read_json(it.rd(n, "reviews", name + ".bind.json"))
        ok, why, ce = bind_review(it, n, name, data, bind or {}, plan, None, packet_sha, earlier)
        g["binds"][name] = why
        if not ok:
            mal = mal or "review %s: %s" % (name, why)
            continue
        if ce[0] == "agent":
            bind_id("agent", ce[1], "review " + name, resumable=True, mark=ce[4])
            g["cost_entries"].append(("review:" + name, "agent", ce[1], ce[2], ce[3]))
        else:
            bind_id(ce[0], ce[1], "review " + name)
            g["cost_entries"].append(("review:" + name,) + ce)
        g["reviewed_by"].append(name)
        try:
            reviews[name] = json.loads(data.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            mal = mal or "review %s is not JSON" % name
    cl = read_json(it.rd(n, "classifier.json"))
    if isinstance(cl, dict) and cl.get("agent_id"):
        t = find_transcript(str(cl["agent_id"]), None, cl.get("session"))
        bind_id("agent", str(cl["agent_id"]), "classifier", mark=transcript_scan(t)["lines"] if t else None)
        if t:
            g["cost_entries"].append(("classifier", "agent", str(cl["agent_id"]), t))
        else:
            g["missing"].append("classifier:%s" % cl["agent_id"])
    elif isinstance(cl, dict) and cl.get("farm_key"):
        keys = [k for k in (cl.get("farm_keys") if isinstance(cl.get("farm_keys"), list) else [cl["farm_key"]])
                if isinstance(k, str) and k]
        if cl["farm_key"] not in keys:
            keys.insert(0, cl["farm_key"])
        for key in dict.fromkeys(keys):              # L2: each classify job's ledger line is bound and costed
            line = farm_line(key)
            bind_id("farm", str(key), "classifier")
            if line:
                g["cost_entries"].append(("classifier", "farm", key, line))
            else:
                g["missing"].append("classifier:%s" % key)
    ag = read_json(it.rd(n, "agents.json"), {}) or {}
    for x in ag.get("extra", []) if isinstance(ag, dict) else []:
        t = find_transcript(str(x.get("agent_id")), None, x.get("session"))
        bind_id("agent", str(x.get("agent_id")), str(x.get("role", "extra")).replace(" ", "_"),
                mark=transcript_scan(t)["lines"] if t else None)
        if t:
            g["cost_entries"].append((str(x.get("role", "extra")), "agent", str(x["agent_id"]), t))
        else:
            g["missing"].append("%s:%s" % (x.get("role", "extra"), x.get("agent_id")))
    ff = read_json(it.rd(n, "failing_first.json"), {}) or {}
    claimed = [t for t in (b.get("failing_first") or []) if isinstance(t, str)]
    proven = set(ff.get("proven") or []) if ff.get("snapshot") == snap["hash"] and \
        list(ff.get("claimed") or []) == claimed else set()
    g["failing_first"] = {"claimed": len(claimed), "proven": len([t for t in claimed if t in proven])}
    if packet.get("panel") == "narrow" and not mal:
        ok, why = narrow_eligible(it, n)
        if not ok:
            mal = "a narrow re-check is not allowed: " + why
    g["reviews"] = reviews
    if not mal:
        deferred = [d for d in it.deferred() if isinstance(d.get("round"), int) and d["round"] < n]
        findings, covered, why = normalise_findings(reviews, n, cfg, tree, fams, st["prev_blocking"], deferred,
                                                    cfg["security"])
        if why:
            mal = why
        else:
            g["findings"], g["covered"] = findings, covered
    g["malformed"] = mal
    gates, tests = merged_gates(it, n)
    gates = {k: v for k, v in gates.items() if not k.startswith(("gate:scope:", "gate:failing_first:"))}
    base = read_json(it.rd(0, "snapshot.json"))
    gates.update(scope_gates(base, snap, cfg["writes"], cfg.get("deletes", []), it.derived))   # decide's own scope
    for t in claimed:
        fam = "gate:failing_first:" + t.rsplit("::", 1)[0]
        gates[fam] = "fail" if (t not in proven or gates.get(fam) == "fail") else "pass"
    g["gates"], g["tests"] = gates, tests
    return g


def build_row(it, n, plan, g, res, labels_out, inp_sha, cost, prev_state):
    findings = g.get("findings") or []
    cnt = {s: 0 for s in SEVERITIES}
    for f in findings:
        if f["in_scope"] and not f["known_deferred"]:
            cnt[f["severity"]] += 1
    cnt["known_deferred"] = sum(1 for f in findings if f["known_deferred"])
    cnt["out_of_scope"] = sum(1 for f in findings if not f["in_scope"] and not f["known_deferred"])
    scripts = {"gt_review_loop.py": sha_file(os.path.abspath(__file__))}
    for mod in ("gt_savings_for_review_loop", "gt_mc_for_review_loop"):
        if mod in _LOADED:
            scripts[os.path.basename(_LOADED[mod].__file__)] = sha_file(_LOADED[mod].__file__)
    bp = plan["builder"]
    b = read_json(it.rd(n, "builder.json"), {}) or {}
    st = res["state"]
    budget = st.get("budget")
    srcs = labels_out.get("sources", {})
    label_source = "lead" if "lead" in srcs.values() else ("triage" if "triage" in srcs.values() else "classifier")
    row = {"v": V, "kind": "round", "item": it.name, "inputs_hash": it.inputs_hash, "round": n,
           "mode": res["mode"], "plan_sha256": it.recorded("plan", n), "decide_input": inp_sha,
           "builder": dict(engine=bp.get("engine"), model=bp.get("model"), effort=bp["effort"], rung=bp["rung"],
                           context=bp["context"], agent_id=b.get("agent_id"), drone_run=b.get("drone_run"),
                           farm_key=b.get("farm_key")),
           "validators": plan["validator"],
           "classifier": {"engine": plan["classifier"].get("engine") or plan["classifier"].get("model"),
                          "label_source": label_source, "labels": srcs,
                          "shadow": {"record": it.shadow_sha, "passed": bool(it.shadow and it.shadow.get("passed")),
                                     "compared": labels_out.get("compared", 0),
                                     "mismatched": labels_out.get("mismatched", 0),
                                     "remaining": st["shadow"]["remaining"]}},
           "reachability": plan["reachability"], "fingerprints": plan["fingerprints"],
           "gates": g["gates"], "tests": g["tests"], "findings": cnt,
           "finding_list": [{"gid": f["gid"], "severity": f["severity"], "use": f["use"], "anchor": f["anchor"],
                             "family": f.get("family"), "blocking": f["blocking"], "in_scope": f["in_scope"],
                             "known_deferred": f["known_deferred"]} for f in findings],
           "families": res["families"], "churn": res["churn"],
           "covered": {"claims": len(it.cfg["claims"]), "covered": len(g.get("covered") or []),
                       "missing": [c for c in it.cfg["claims"] if c not in (g.get("covered") or set())]},
           "introduced_by_fix": g.get("introduced_by_fix", 0), "failing_first": g["failing_first"],
           "decision": {"action": res["action"], "why": res["why"], "next": res["next"],
                        "warnings": res["warnings"]},
           "cost": cost,
           "totals": {"tokens_eq": st["spend"], "budget_tokens_eq": budget,
                      "budget_pct": round(100.0 * st["spend"] / budget, 1) if budget else None},
           "filed_for_research": [f["gid"] for f in findings if not f["in_scope"] and not f["known_deferred"]],
           "conflicts": labels_out.get("conflicts", []), "binds": g["binds"], "bound": g["bound"],
           "review_panel": g["packet"].get("panel"),
           "packet_sha256": sha_file(it.rd(n, "review-packet.json")) if os.path.isfile(it.rd(n, "review-packet.json"))
           else None,
           "scripts": scripts, "state": st}
    return row


def cmd_decide(a):
    if getattr(a, "current", False):
        stop = decide_current(a)              # P7: the starter's decide names no round
        if stop is not None:
            return stop
    elif a.round is None:
        raise Refused("decide needs --round N (or --current)")
    it = Item(a.item)
    n = a.round
    with ItemLock(it.dir):
        it = Item(a.item)                     # re-read under the lock
        plan = check_plan(it, n)
        st = it.state()
        existing = it.round_row(n)
        if existing is None and n != st["round"] + 1:
            raise Refused("round %d is not the next round (the last decided round is %d)" % (n, st["round"]))
        if existing is not None:
            prev_rows = it.native_rows()[:it.native_rows().index(existing)]
            st = None
            for r in prev_rows:
                if r.get("state"):
                    st = r["state"]
            st = copy.deepcopy(st) if st else initial_state(it.cfg)
        running = jobs_running(it, n) + window_waits(it, n)        # P7: a drone round waiting for its window
        if existing is None:
            p8 = p8_decide_guard(it, n)          # P8 (13 R4): a job lost twice parks; an event park stops here
            if p8:
                return finish(a, it, n, p8[0], 0, p8[1], {})
            if not running and gate_uncollected(it, n):
                running = ["gate"]               # H2: the build or gate ended after `gate` returned 3: wait, no strike
        if running and existing is None:
            res = core_decide(st, {"round": n, "jobs_running": running}, plan["ladder"])
            last = it.rows[-1] if it.rows else None
            if not (last and last.get("kind") == "wait" and last.get("round") == n and last.get("jobs") == running):
                append_chain(it.p("ledger.jsonl"), {"v": V, "kind": "wait", "item": it.name, "round": n,
                                                     "inputs_hash": it.inputs_hash, "jobs": running,
                                                     "decision": {"action": "wait", "why": res["why"],
                                                                  "next": res["next"]},
                                                     "scripts": scripts_record(),           # V1
                                                     "state": res["state"]}, it.rows)
            return finish(a, it, n, "waiting", 0, res["why"], res["next"])
        gate_only = gate_only_round(it, n)
        g = gather_round(it, n, plan, None, st, gate_only=gate_only)
        st_for = copy.deepcopy(st)
        labels_out = {}
        full_panel = set(it.cfg.get("panel") or ["main"])
        panel = "full" if full_panel <= set(g.get("reviewed_by") or []) else g["packet"].get("panel")   # N4
        core = {"round": n, "security": it.cfg["security"], "gates": g["gates"], "panel": panel}
        if gate_only:
            core["gate_only"] = True
        if g["malformed"]:
            core["malformed"] = g["malformed"]
            core["findings"] = []
            events = []
        else:
            findings = g["findings"]
            labels = read_json(it.rd(n, "labels.json"), {}) or {}
            if not isinstance(labels, dict):
                raise Refused("labels.json is {finding id: {classifier, lead, triage}}")
            trusted = trusted_now(st_for, it.shadow, it.shadow_sha)
            todo = [f for f in findings if f["in_scope"] and not f["known_deferred"]]
            open_ids = open_families(st_for, g["fams"])
            listed = [x["id"] for f in sorted(open_ids, key=ordinal) for x in g["fams"].findings.get(f, [])]
            lr = label_round(it.name, n, todo, labels, g["fams"], st_for["prev_blocking"], FsTree(it.tree), trusted,
                             open_ids)
            if lr["needs"]:
                raise Refused("labels needed before round %d can be decided:\n  %s" % (
                    n, "\n  ".join("%s: %s" % x for x in lr["needs"])))
            for f in findings:
                f["family"] = lr["assigned"].get(f["gid"])
            pairs = []
            for f in todo:
                lab = labels.get(f["gid"]) or {}
                if lr["sources"].get(f["gid"]) == "lead" and "classifier" in lab:
                    cls, _ = valid_label(lab["classifier"], g["fams"].closed(), listed)
                    lead, _ = valid_label(lab["lead"], g["fams"].closed(), listed)
                    pairs.append(cls == lead)
            st_for["shadow"] = shadow_window(st_for.get("shadow"), it.shadow_sha,
                                             bool(it.shadow and it.shadow.get("passed")), pairs)
            labels_out = lr
            events = lr["events"]
            core["findings"] = [{k: f[k] for k in ("gid", "severity", "use", "anchor", "family", "blocking",
                                                   "in_scope", "known_deferred")} for f in findings]
            core["uncovered"] = [c for c in it.cfg["claims"] if c not in g["covered"]]
            g["introduced_by_fix"] = introduced_by_fix(it, n, findings)
        cost = cost_of(g["cost_entries"])
        cost["missing"] = g["missing"]                     # a transcript or ledger line not found is named, not dropped
        core["cost_tokens_eq"] = cost["round_tokens_eq"]
        dinp = {"core": core, "ladder": plan["ladder"], "state_before": st_for}
        res = core_decide(st_for, core, plan["ladder"], it.p("ledger.jsonl"))
        inp_sha = sha_text(canonical(dinp))
        row = build_row(it, n, plan, g, res, labels_out, inp_sha, cost, st_for)
        if existing is not None:
            body = {k: v for k, v in row.items() if k not in ("prev", "hash", "scripts")}
            old = {k: v for k, v in existing.items() if k not in ("prev", "hash", "scripts")}
            if canonical(body) != canonical(old):
                raise Refused("round %d already has a row, and its inputs changed since: the round is decided"
                              % n)
            record_closing_lows(it, existing)
            return finish(a, it, n, verdict_of(existing["decision"]["action"]),
                          0 if existing["decision"]["action"] in STOP_ACTIONS else 1, existing["decision"]["why"],
                          existing["decision"]["next"])
        write_json(it.rd(n, "decide-input.json"), dinp)
        have = [e for e in it.fam_events if e.get("round") == n]
        strip = lambda e: {k: v for k, v in e.items() if k not in ("prev", "hash")}   # noqa: E731
        if have:
            if [canonical(strip(e)) for e in have] != [canonical(dict(e, v=V)) for e in events]:
                raise Refused("families.jsonl already holds different events for round %d" % n)
        else:
            for e in events:
                append_chain(it.p("families.jsonl"), dict(e, v=V), it.fam_events)
        append_chain(it.p("ledger.jsonl"), row, it.rows)
        record_closing_lows(it, row)
    rc = finish(a, it, n, verdict_of(res["action"]), res["exit"], res["why"], res["next"])
    if a.render:
        cmd_render(argparse.Namespace(item=a.item, print_only=False, vault=a.vault, path=a.path, dry_run=False))
    return rc


def record_closing_lows(it, row):
    """L1/L5: a clean close leaves every low it did not fix on record in deferred.jsonl (idempotent)."""
    if row["decision"]["action"] != "clean":
        return
    have = {d.get("finding") for d in it.deferred()}
    for x in row.get("finding_list") or []:
        if x.get("in_scope") and not x.get("known_deferred") and not x.get("blocking") \
                and x["severity"] in ("low", "medium") and x["gid"] not in have:
            append_line(it.p("deferred.jsonl"), {"finding": x["gid"], "round": row["round"], "severity": x["severity"],
                                                 "anchor": {"file": x["anchor"]["file"],
                                                            "symbol": x["anchor"]["symbol"]},
                                                 "reason": "closed clean with this finding unfixed (L1)"})


def verdict_of(action):
    return {"wait": "waiting"}.get(action, action)


def finish(a, it, n, verdict, code, why, nxt):
    print(canonical({"item": it.name, "round": n, "verdict": verdict, "exit": code, "why": why, "next": nxt}))
    return code


def render_md(it):
    rows = it.rows
    out = ["# Review ledger: %s" % it.name, "",
           "Written by gt_review_loop.py render from ~/.claude/golden-thread/review/%s/ledger.jsonl (hash-chained; "
           "edit nothing here by hand). Head %s." % (it.name, rows[-1]["hash"][:16] if rows else "none"), "",
           "| Round | Mode | Builder | Validator | Findings h/m/l/i (+deferred, out of scope) | Families (strikes) | "
           "Failing gates | Churn | Decision | Tokens-eq (USD est.) | Row |",
           "|---|---|---|---|---|---|---|---|---|---|---|"]
    notes, filed = [], []
    for r in rows:
        k = r.get("kind")
        if k == "legacy_note":
            notes.append("- line %s: %s" % (r.get("line"), r.get("text", "").replace("|", "\\|")))
            continue
        if r.get("source") == "hand":
            cl = r.get("cells") or {}
            cells = " / ".join("%s: %s" % (h, cl.get(h, "")) for h in (r.get("columns") or sorted(cl)) if h != "Round"
                               and cl.get(h, ""))
            out.append("| %s | hand | | | %s | legacy-unknown | | | | | %s |" % (r.get("round"), cells.replace("|", "\\|"),
                                                                              r["hash"][:12]))
            continue
        if k == "wait":
            out.append("| %s | | | | | | | | wait: %s | | %s |" % (r["round"], r["decision"]["why"], r["hash"][:12]))
            continue
        if k == "answer":
            out.append("| | | | | | | | | owner answer: %s | | %s |" % (r.get("answer"), r["hash"][:12]))
            continue
        if k != "round":
            continue
        b, v, f = r["builder"], r["validators"], r["findings"]
        fams = ", ".join("%s (%d)" % (x["id"], x["strikes"]) for x in r["families"]) or "-"
        fg = ", ".join(sorted(g for g, s in r["gates"].items() if s != "pass")) or "-"
        cost = r["cost"]
        out.append("| %s | %s | %s·%s (%s) | %s·%s | %d/%d/%d/%d (+%d, %d) | %s | %s | %d | %s: %s | %s (%s) | %s |" % (
            r["round"], r["mode"], b.get("model") or b.get("engine"), b["effort"], b["context"],
            v.get("model") or v.get("engine"), v.get("effort"), f["high"], f["medium"], f["low"], f["info"],
            f["known_deferred"], f["out_of_scope"], fams, fg, r["churn"], r["decision"]["action"],
            r["decision"]["why"].replace("|", "\\|"), cost["round_tokens_eq"],
            "-" if cost["round_usd_estimated"] is None else "$%.4f" % cost["round_usd_estimated"], r["hash"][:12]))
        filed += ["- round %s: %s" % (r["round"], x) for x in r.get("filed_for_research", [])]
    if filed:
        out += ["", "## Filed for research.md (outside the item's writes; never blocking)", ""] + filed
    if notes:
        out += ["", "## Legacy notes (imported)", ""] + notes
    return "\n".join(out) + "\n"


def cmd_render(a):
    it = Item(a.item)
    md = render_md(it)
    if a.print_only:
        sys.stdout.write(md)
        return 0
    vault = a.vault or vault_path()
    if not vault:
        raise Refused("no vault: pass --vault, set GT_VAULT, or use --print")
    path = a.path or "Projects/golden-thread/review/%s.md" % it.name
    wq = find_script("gt_write_queue.py", "GT_REVIEW_WRITE_QUEUE")
    if not wq:
        raise Refused("gt_write_queue.py (gt core) is not on this machine")
    fd, tmp = tempfile.mkstemp(prefix="rl-render-", suffix=".md")
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(md)
    try:
        p = subprocess.run([sys.executable, "-I", wq, "--vault", vault, "--path", path, "--op", "replace-file",
                            "--content-file", tmp, "--hint", "review ledger of %s (gt_review_loop.py render)" % it.name,
                            "--json"] + (["--dry-run"] if getattr(a, "dry_run", False) else []),
                           capture_output=True, text=True, timeout=120)
    finally:
        os.unlink(tmp)
    if getattr(a, "dry_run", False):
        print(canonical({"item": it.name, "dry_run": True, "would": "queued" if p.returncode == 0 else "refused",
                         "path": path}))
        return 0 if p.returncode == 0 else 1
    state = "queued" if p.returncode == 0 else "refused"
    head = it.rows[-1]["hash"] if it.rows else GENESIS
    why = (p.stdout.strip().splitlines() or [""])[-1][:400] if p.returncode == 0 else \
        ((p.stderr or p.stdout).strip().splitlines() or ["refused"])[-1][:400]
    append_line(it.p("rendered.jsonl"), {"row": head, "state": state, "path": path, "why": why})
    print(canonical({"item": it.name, "state": state, "path": path, "why": why}))
    return 0 if state == "queued" else 1


def cmd_status(a):
    if getattr(a, "hook", False):
        return status_hook()              # P7: never fails, never rolls a journal (a session start must stay cheap)
    if not a.item:
        raise Refused("status needs an ITEM (or --hook)")
    try:
        roll_forward()                    # 6.2 step 4: status completes a journal too
    except Busy:
        pass
    it = Item(a.item)
    st = it.state()
    fams = [{"id": f, "strikes": v} for f, v in sorted(st["strikes"].items(), key=lambda x: (x[0].startswith("gate:"),
                                                                                             ordinal(x[0]), x[0]))]
    last = it.native_rows()[-1] if it.native_rows() else None
    rend = read_lines(it.p("rendered.jsonl"))
    out = {"item": it.name, "round": st["round"], "rung": st["rung"], "mode": mode_str(st["mode"], st["k"]),
           "last_action": last["decision"]["action"] if last and last.get("decision") else None,
           "families": fams, "churn": st["churn"], "spend_tokens_eq": st["spend"], "budget_tokens_eq": st["budget"],
           "parked": st["parked"], "closed": st["closed"], "chain": "ok", "rows": len(it.rows),
           "jobs_running": jobs_running(it, st["round"] + 1, act=False),
           "rendered": rend[-1]["state"] if rend and it.rows and rend[-1].get("row") == it.rows[-1]["hash"] else None,
           "shadow": {"record": bool(it.shadow), "passed": bool(it.shadow and it.shadow.get("passed")),
                      "live_remaining": st["shadow"]["remaining"]}}
    ci = read_json(it.p("clone.json"))
    if isinstance(ci, dict):                                    # P8
        q = [x.get("item") for x in queue_read()]
        out.update(clone=ci.get("clone"), b0=ci.get("b0"), merged=bool(st.get("merged")),
                   merge_phase=(read_json(it.p("merge.json"), {}) or {}).get("phase"),
                   queue_position=q.index(it.name) + 1 if it.name in q else None,
                   attended_only=attended_only_reasons(it, []))
    if not a.json:
        print("%s: round %d on %s (%s), last %s; churn %d; spend %s of %s%s" % (
            it.name, st["round"], st["rung"], out["mode"], out["last_action"], st["churn"], st["spend"],
            st["budget"], "; PARKED (%s)" % st["parked"] if st["parked"] else ""))
    print(canonical(out))
    return 0


def cmd_defer(a):
    """L1: defer one LOW of a decided round, by its finding id; its exact anchor is copied from the row."""
    it = Item(a.item)
    if not a.reason.strip():
        raise Refused("defer needs a --reason")
    with ItemLock(it.dir):
        it = Item(a.item)
        hit = None
        for r in it.native_rows():
            if r["kind"] == "round":
                for x in r.get("finding_list") or []:
                    if x["gid"] == a.finding:
                        hit = (r["round"], x)
        if hit is None:
            raise Refused("no decided round holds finding %s" % a.finding)
        rn, x = hit
        if x["severity"] != "low":
            raise Refused("only a low can be deferred (L1); %s is %s" % (a.finding, x["severity"]))
        if not x.get("in_scope"):
            raise Refused("%s is outside the item's writes: it is filed for research.md, not deferred" % a.finding)
        if any(d.get("finding") == a.finding for d in it.deferred()):
            raise Refused("%s is already deferred" % a.finding)
        rec = {"finding": a.finding, "round": rn, "severity": "low",
               "anchor": {"file": x["anchor"]["file"], "symbol": x["anchor"]["symbol"]},
               "reason": a.reason.strip()[:CLAIM_CAP]}
        append_line(it.p("deferred.jsonl"), rec)
    print(canonical({"item": it.name, "deferred": rec}))
    return 0


def cmd_answer(a):
    it = Item(a.item)
    st = it.state()
    if not st.get("parked"):
        raise Refused("item %s is not parked" % a.item)
    if a.budget is not None and a.budget <= 0:
        raise Refused("--budget is a positive number of token-equivalents")
    what = "continue" if a.cont else ("redesign" if a.redesign else "drop")
    if st["parked"] == "budget" and what != "drop" and (a.budget is None or a.budget <= st["spend"]):
        raise Refused("a budget park continues only with --budget above the spend so far (%s)" % st["spend"])
    head = it.rows[-1]["hash"] if it.rows else GENESIS
    proof = getattr(a, "answer_proof", None)
    if proof is not None:
        # P11 (D7 9): the phone's answer, bound to the ledger head and the choices; refused until D2's P9 exists.
        # Checked below, under the item lock and AFTER the head check, so a refused answer uses no proof up.
        orq = owner_requests()
        if orq is None:
            raise Refused("gt_owner_request.py is not beside this script, so no proof can be checked")
        if a.budget is not None:
            raise Refused("a budget is given at the Mac, not by a phone proof")
        by = "the owner, by phone proof"
    else:
        q = "Item %s is parked (%s; ledger head %s). Answer: %s%s?" % (
            a.item, hook_word(st["parked"]), head[:12], what, " with budget %s" % a.budget if a.budget else "")
        yes, why = gtw().present(q)
        if not yes:
            raise Refused("not answered: %s" % why)
        by = "the owner, at the terminal"
    with ItemLock(it.dir):
        it = Item(a.item)
        if (it.rows[-1]["hash"] if it.rows else GENESIS) != head:
            # P11: the answer is bound to the ledger head it was given for; a row written since (a tick, a decide)
            # means the owner answered something that is no longer what waits
            raise Refused("item %s changed while you answered (its ledger head moved): look again and answer again"
                          % a.item)
        if proof is not None:
            rid, card = park_request(it, it.state())
            try:
                orq.answer_with_proof(proof, rid, orq.card_hash(card["bind"], card["choices"], card["message"]),
                                      card["choices"], what)
            except orq.Refused as e:
                raise Refused("not answered: %s" % e)
        s = it.state()
        s["parked"] = None
        s["strikes"], s["churn"], s["low"], s["glow"], s["gchurn"] = {}, 0, None, None, 0
        if a.budget is not None:
            s["budget"] = a.budget
        if what == "redesign":
            s["mode"], s["k"], s["rung"], s["context"] = "redesign", s["k"] + 1, TOP, "fresh"
        elif what == "drop":
            s["closed"] = "dropped"
        s["last"] = None
        append_chain(it.p("ledger.jsonl"), {"v": V, "kind": "answer", "item": it.name, "inputs_hash": it.inputs_hash,
                                            "answer": what, "budget_tokens_eq": a.budget,
                                            "decision": {"action": "answer", "why": "%s: %s" % (by, what),
                                                         "next": {}}, "state": s}, it.rows)
    orq = owner_requests()
    if orq is not None:
        orq.withdraw(park_request_id(it.name))         # what waited was answered: the request is gone
    print(canonical({"item": it.name, "answer": what}))
    return 0


def cmd_shadow_check(a):
    fx = read_json(a.fixture)
    runs = [read_json(r) for r in (a.run or [])]
    rec = shadow_check(fx, runs) if runs else dict(shadow_check(fx, [{c["id"]: c["expect"] for c in fx["cases"]}] * 3),
                                                   runs=0)
    if not runs:
        rec = {"fixture_ok": rec["passed"], "passed": False, "tags": rec["tags"], "cases": rec["cases"],
               "failures": rec["failures"]}
    if not a.json:
        print("P-shadow: %s (%d cases)" % ("PASS" if rec.get("passed") else "not passed", rec["cases"]))
        for f in rec["failures"]:
            print("  " + f)
    print(canonical(rec))
    if not runs:
        return 0 if rec["fixture_ok"] else 1
    return 0 if rec["passed"] else 1


def cmd_shadow(a):
    it = Item(a.item)
    fx = read_json(a.fixture)
    runs = [read_json(r) for r in a.run]
    rec = shadow_check(fx, runs)
    rec.update(v=V, engine=a.engine, fixture_sha256=sha_file(a.fixture),
               runs_sha256=[sha_file(r) for r in a.run],
               contract={"family": "<listed id>|NEW", "repeat_of": "<listed finding id>|null"})
    with ItemLock(it.dir):
        write_json(it.p("shadow-record.json"), rec)            # outside inputs/, which never changes after init
    print(canonical({"item": it.name, "passed": rec["passed"], "failures": rec["failures"]}))
    return 0 if rec["passed"] else 1


# ----------------------------------------------------------------------------------------------------------------
# P6: the converter (import-ledger): the hand ledger continues in JSONL
# ----------------------------------------------------------------------------------------------------------------

def _cells(line):
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    parts, cur, i = [], "", 0
    while i < len(s):
        if s[i] == "\\" and i + 1 < len(s) and s[i + 1] == "|":
            cur += "|"
            i += 2
            continue
        if s[i] == "|":
            parts.append(cur.strip())
            cur = ""
        else:
            cur += s[i]
        i += 1
    parts.append(cur.strip())
    return parts


SEP_RE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$")


def convert_ledger(text, item):
    """-> records in file order: every table data row becomes a `round` row with source hand, legacy-unknown
    families and strikes null (never invented); every other non-blank line becomes a legacy_note with its line
    number. Non-blank lines in == rows + notes out."""
    recs, header, section, fenced = [], None, None, False
    lines = text.splitlines()
    for no, line in enumerate(lines, 1):
        if not line.strip():
            continue
        st = line.strip()
        if st.startswith("```") or st.startswith("~~~"):
            fenced = not fenced
        elif st.startswith("#") and not fenced:            # a '#' line inside a code fence is not a heading
            section = st.lstrip("#").strip()
        is_row = st.startswith("|")
        if is_row and SEP_RE.match(st):
            recs.append({"kind": "legacy_note", "line": no, "text": line, "hint": "table-separator"})
            continue
        if is_row:
            nxt = lines[no] if no < len(lines) else ""
            if SEP_RE.match(nxt.strip() or "x"):
                header = _cells(st)            # a table header: it names the cells of every row until the next one
                recs.append({"kind": "legacy_note", "line": no, "text": line, "hint": "table-header"})
                continue
            cells = _cells(st)
            hdr = header or ["col%d" % i for i in range(1, len(cells) + 1)]
            named = {}
            for i, c in enumerate(cells):
                named[hdr[i] if i < len(hdr) and hdr[i] else "col%d" % (i + 1)] = c
            recs.append({"kind": "round", "source": "hand", "item": item, "round": cells[0] if cells else "",
                         "line": no, "section": section, "cells": named, "columns": list(named),
                         "families": [{"id": "legacy-unknown", "blocking": None, "strikes": None}],
                         "strikes": None})
            continue
        recs.append({"kind": "legacy_note", "line": no, "text": line,
                     "hint": "heading" if st.startswith("#") and not fenced else "text"})
    return recs


def cmd_import_ledger(a):
    it = Item(a.item)
    with ItemLock(it.dir):
        it = Item(a.item)
        if it.rows:
            raise Refused("item %s already has ledger rows: import only into an empty ledger" % a.item)
        text = open(a.ledger, encoding="utf-8").read()
        recs = convert_ledger(text, it.name)
        src = {"file": os.path.basename(a.ledger), "sha256": sha_text(text)}
        rows = []
        for r in recs:
            append_chain(it.p("ledger.jsonl"), dict(r, v=V, imported_from=src), rows)
    nonblank = sum(1 for l in text.splitlines() if l.strip())
    hand = sum(1 for r in recs if r["kind"] == "round")
    notes = len(recs) - hand
    print(canonical({"item": it.name, "lines_in": nonblank, "hand_rows": hand, "legacy_notes": notes,
                     "balanced": nonblank == hand + notes}))
    return 0 if nonblank == hand + notes else 1


# ================================================================================================================
# P8 (design-27 D7 5.3, 6.1-6.5, 7.4, 13 R2-R6, V3): claims and clones, detached jobs, the gate kinds, the staging
# merge with its blob journal, and the readers. Generic: gt's own gate kinds (generators, docs, secrets, the test
# runner) are a script in the tree named by item.json `gates` (dev/review_gates.py for gt itself, O5), always run
# from the BASE tree for the pre-review gates in a clone and from the STAGING tree at the staging merge (N4).
#
#   start    ITEM                         claim writes/deletes under merge.lock, APFS-clone the base (exit 3: queued)
#   claim    --external NAME --paths P..  work done outside the loop holds its paths until the lead releases them
#   release  NAME                         the lead releases an external claim
#   gate     ITEM --round N [--wait S] [--wall S]   collect the build job, snapshot + scope, then the gate job
#   merge    ITEM [--wait S] [--wall S]  FIFO queue, stage, gate the staging tree, journal, copy (exit 3: waiting)
#   journal                               complete or discard a merge journal (the tick, start, status, next do too)
#   hygiene  --tree T [--tree T ...]      kill and report ppid-1 leftovers under the trees (spares live jobs)
#   record-baseline --tree BASE [--kit REL] [--tests LIST]   S4's per-test Mac baseline for this base snapshot
#   seatbelt-qualify --tree BASE [--kit REL] [--tests LIST]  plain run vs host seatbelt, file for file
# Exit 3 means queued or still running: call again (the review-loop workflow's `ok_exit [0, 1, 3]`).
# ================================================================================================================

QUEUED = 3
GATE_WALL = 4 * 3600
GATE_WAIT = 3300
PENDING_LOST_S = 60
DEFAULT_KIT = "golden-thread-plugin/dev/review_gates.py"
JOB_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
UNSAFE_ID = re.compile(r"[^A-Za-z0-9_.:/-]")
HARNESS_GLOBS = ("**/conftest.py", "**/pytest.ini", "**/pyproject.toml", "**/setup.cfg", "**/tox.ini",
                 "**/sitecustomize.py", "**/*.pth", "pytest.py", "golden-thread-plugin/pytest.py",
                 "**/tests/_harness.py")
GUEST_GLOBS = ("golden-thread-plugin/dev/guest/**", "golden-thread-plugin/dev/guest_qualify.py")




KIT_GLOBS = ("golden-thread-plugin/dev/**", "**/prun.py", "**/usercustomize.py", "**/tests/secrets-baseline.json")




KIT_ENV_KEEP = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "USER", "LOGNAME", "SHELL", "TERM", "TZ")


GUEST_STATUS = ("pass", "fail", "not_run")


class Busy(Refused):
    """Queued or still running: exit 3, call again."""


def safe_id(text, cap=200):
    """7.4 rev 11: guest-controlled text reaches a host record only in a safe charset, capped."""
    return UNSAFE_ID.sub("_", str(text))[:cap]


def clones_root():
    """~/gt-worktrees/review: clones, staging and gate trees. Never under ~/.claude (gt_drone refuses that)."""
    root = os.path.join(os.path.expanduser("~"), "gt-worktrees", "review")
    if contained(root, os.path.join(os.path.expanduser("~"), ".claude")):
        raise Refused("the clones folder may not lie under ~/.claude")
    return root


def under_clones(path):
    return contained(path, clones_root())


def lock_wait():
    try:
        return max(0.0, float(os.environ.get("GT_REVIEW_LOCK_WAIT", "30")))
    except ValueError:
        return 30.0


class MergeLock:
    """merge.lock in the review root: exclusive for claims, clones, staging and the journal; shared for readers.
    Busy (exit 3) when it cannot be taken within GT_REVIEW_LOCK_WAIT seconds (default 30)."""

    def __init__(self, shared=False):
        self.shared = shared
        self.fd = None

    def __enter__(self):
        import fcntl
        root = review_root()
        os.makedirs(root, mode=0o700, exist_ok=True)
        self.fd = os.open(os.path.join(root, "merge.lock"), os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
        deadline = time.time() + lock_wait()
        while True:
            try:
                fcntl.flock(self.fd, (fcntl.LOCK_SH if self.shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
                return self
            except OSError:
                if time.time() >= deadline:
                    os.close(self.fd)
                    raise Busy("a staging merge or a base reader holds merge.lock: try again")
                time.sleep(0.2)

    def __exit__(self, *exc):
        os.close(self.fd)


# -- processes: start time, liveness, groups ---------------------------------------------------------------------

def proc_lstart(pid):
    """The process start time from /bin/ps (LC_ALL=C TZ=UTC), so a reused pid is never taken as the same process."""
    try:
        p = subprocess.run(["/bin/ps", "-o", "lstart=", "-p", str(int(pid))], capture_output=True, text=True,
                           timeout=20, env={"LC_ALL": "C", "TZ": "UTC", "PATH": "/usr/bin:/bin"})
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    out = " ".join(p.stdout.split())
    return out if p.returncode == 0 and out else None


def proc_alive(pid, lstart):
    return isinstance(pid, int) and pid > 0 and bool(lstart) and proc_lstart(pid) == " ".join(str(lstart).split())


def kill_group(pgid):
    import signal
    try:
        os.killpg(int(pgid), signal.SIGKILL)
    except (OSError, ValueError, TypeError):
        pass


# -- the journal (6.2 steps 3-4) -------------------------------------------------------------------------------

def journal_dir():
    return os.path.join(review_root(), "merge-journal")


def fsync_dir(d):
    try:
        fd = os.open(d, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def copy_fsync(src, dst, mode=None):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = dst + ".gt-merge-tmp"
    with open(src, "rb") as fi, open(tmp, "wb") as fo:
        shutil.copyfileobj(fi, fo, 1 << 20)
        fo.flush()
        os.fsync(fo.fileno())
    if mode is not None:
        os.chmod(tmp, mode & 0o777)
    os.replace(tmp, dst)


def roll_forward():
    """6.2 step 4: a merge-journal/ without journal.json is discarded (no copy had started); one with it is
    completed from its blobs. Lock-free when there is no journal. -> {"state": none|discarded|completed|parked}."""
    if not os.path.isdir(journal_dir()):
        return {"state": "none"}
    with MergeLock():
        return apply_journal_locked()


def merge_reader_check():
    """6.2 step 5 for `start`, `gate`: roll a journal forward, and refuse while one stays (parked)."""
    try:
        res = roll_forward()
    except Busy:
        raise Refused("a staging merge is in progress: try again when it ends")
    if os.path.isdir(journal_dir()):
        raise Refused("merge-journal/ is parked for the owner (%s): the base may be half merged"
                      % res.get("why", "a blob did not match its sha256"))
    return res




@contextlib.contextmanager
def merge_reader():
    """A base reader (`next`): roll forward, then hold merge.lock SHARED while it reads, refusing a parked journal."""
    merge_reader_check()
    with MergeLock(shared=True):
        if os.path.isdir(journal_dir()):
            raise Refused("merge-journal/ appeared: a staging merge is in progress")
        yield


def journal_problem(j):
    """M7: a journal is applied only for a real item, into exactly that item's base tree. -> why not, or None."""
    if not isinstance(j, dict) or not isinstance(j.get("entries"), list):
        return "journal.json is malformed"
    item = j.get("item")
    if not isinstance(item, str) or not ITEM_RE.match(item) or ".." in item:
        return "the journal names no item"
    try:
        it = Item(item)
    except Refused as e:
        return "the journal's item %s cannot be read (%s)" % (item, str(e)[:120])
    base = j.get("base")
    if not isinstance(base, str) or not os.path.isabs(base) or \
            os.path.realpath(base) != os.path.realpath(it.cfg["tree"]):
        return "the journal's base is not item %s's tree" % item
    return None


def apply_journal_locked():
    d = journal_dir()
    if not os.path.isdir(d):
        return {"state": "none"}
    jp = os.path.join(d, "journal.json")
    if not os.path.isfile(jp):
        shutil.rmtree(d, ignore_errors=True)                       # no commit point: nothing was copied
        return {"state": "discarded"}
    j = read_json(jp)
    bad, why = [], journal_problem(j)
    item = j.get("item") if isinstance(j, dict) and not why else None
    if not why:
        base = j["base"]
        for e in j["entries"]:
            rel = e.get("path") if isinstance(e, dict) else None
            if not safe_rel(rel) or not contained(os.path.join(base, rel), base) or \
                    e.get("op") not in ("add", "modify", "delete"):
                bad.append(str(rel))
                continue
            if e["op"] != "delete":
                blob = os.path.join(d, "blobs", str(e.get("sha256")))
                if not re.match(r"^[0-9a-f]{64}$", str(e.get("sha256"))) or not os.path.isfile(blob) or \
                        sha_file(blob) != e["sha256"]:
                    bad.append(rel)
        if bad:
            why = "journal blob or entry does not match its sha256 or leaves the base: %s" % ", ".join(bad[:5])
    if why:
        if not os.path.exists(os.path.join(d, "parked.json")):
            write_json(os.path.join(d, "parked.json"), {"why": why, "at": time.time()})
            if item:
                try:
                    append_event(Item(item), "park", why + " (nothing written; the owner decides)", parked="owner")
                except Refused:
                    pass
        return {"state": "parked", "why": why, "item": item}
    parents = set()
    for e in j["entries"]:
        target = os.path.join(base, e["path"])
        parents.add(os.path.dirname(target))
        if e["op"] == "delete":
            if os.path.lexists(target):
                os.unlink(target)
        elif not (os.path.isfile(target) and not os.path.islink(target) and sha_file(target) == e["sha256"]):
            # modes from a whitelist: a modified file keeps the base file's permission bits, a new one is 0644;
            # the journal's own `mode` never adds an exec, setuid or sticky bit
            mode = (os.stat(target).st_mode & 0o755) if os.path.isfile(target) else 0o644
            copy_fsync(os.path.join(d, "blobs", e["sha256"]), target, mode)
    for p in parents:
        fsync_dir(p)
    finish_merge(item, j)                         # idempotent: claims, queue, the merged row
    for path in j.get("remove") or []:
        if isinstance(path, str) and under_clones(path) and os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
    os.unlink(jp)
    fsync_dir(d)
    shutil.rmtree(d, ignore_errors=True)
    return {"state": "completed", "item": item, "entries": len(j["entries"])}


def finish_merge(item, j):
    locks = read_locks()
    locks["items"].pop(item, None)
    write_locks(locks)
    queue_write([x for x in queue_read() if x.get("item") != item])
    try:
        it = Item(item)
    except Refused:
        return
    if not it.state().get("merged"):
        dropped = [p for p in j.get("exec_bits_dropped") or [] if isinstance(p, str)]
        append_event(it, "merged", "staging gate passed; %d path(s) copied into the base%s" % (
            len(j["entries"]), "; merged WITHOUT the exec bit (chmod if they must run): %s" % ", ".join(dropped[:10])
            if dropped else ""),
            merged={"b0": j.get("b0"), "entries": len(j["entries"]), "at": j.get("at"), "exec_bits_dropped": dropped})
    ci = read_json(it.p("clone.json"))
    if isinstance(ci, dict):
        ci["merged"] = True
        write_json(it.p("clone.json"), ci)
    write_json(it.p("merge.json"), {"phase": "merged", "b0": j.get("b0")})


# -- event rows: the P8 decisions that change an item's state (merged, parked, merge-failed) ----------------------

def append_event(it, event, why, locked=False, **changes):
    def write():
        cur = Item(it.name)
        s = cur.state()
        for k, v in changes.items():
            s[k] = v
        row = {"v": V, "kind": "event", "item": cur.name, "inputs_hash": cur.inputs_hash, "event": event,
               "decision": {"action": event, "why": why, "next": {}},
               "scripts": {"gt_review_loop.py": sha_file(os.path.abspath(__file__))}, "state": s}
        return append_chain(cur.p("ledger.jsonl"), row, cur.rows)
    if locked:
        return write()
    with ItemLock(it.dir):
        return write()


def park_item(it, why, kind="owner", locked=False):
    st = it.state()
    if st.get("parked"):
        return
    append_event(it, "park", why, locked=locked, parked=kind)


def p8_decide_guard(it, n):
    """decide's P8 stop: a build or gate job lost twice parks (13 R4); an item parked by an event stays parked."""
    st = it.state()
    lost = lost_jobs(it, n)
    if lost and not st.get("parked"):
        why = "job(s) %s lost twice (reboot or kill -9): parked for the owner (13 R4, no strike)" % ", ".join(lost)
        park_item(it, why, locked=True)
        return ("owner", why)
    last = it.native_rows()[-1] if it.native_rows() else None
    if last and last.get("kind") == "event" and (last.get("state") or {}).get("parked"):
        return (last["state"]["parked"], "parked: %s" % last["decision"]["why"])
    return None


# -- claims (6.1) ------------------------------------------------------------------------------------------------

def read_locks():
    d = read_json(os.path.join(review_root(), "locks.json"), {}) or {}
    for k in ("items", "external", "released"):
        if not isinstance(d.get(k), dict):
            d[k] = {}
    return d


def write_locks(d):
    write_json(os.path.join(review_root(), "locks.json"), d)


def item_state_of(name):
    try:
        return Item(name).state()
    except Refused:
        return None


def claim_conflicts(name, globs, derived, locks):
    """Overlap with another item's claim or an external claim, containment both ways (globs_intersect is exact
    and symmetric); derived paths never count. A dropped item's claim is released here."""
    mine = [g for g in globs if not (derived and matches(g, derived))]
    out = []
    for other, c in sorted(locks["items"].items()):
        if other == name:
            continue
        st = item_state_of(other)
        if st is not None and st.get("closed") == "dropped":
            locks["items"].pop(other, None)
            continue
        for h in list(c.get("writes") or []) + list(c.get("deletes") or []):
            if any(globs_intersect(g, h) for g in mine):
                out.append("item %s claims %s" % (other, h))
    for ext, c in sorted(locks["external"].items()):
        for h in c.get("paths") or []:
            if derived and matches(h, derived):
                continue
            if any(globs_intersect(g, h) for g in mine):
                out.append("external claim %s holds %s" % (ext, h))
    return out


def needs_waiting(it, locks):
    """V3: `start` waits until every needed item has a merged row, or its external claim was released."""
    out = []
    for n in it.cfg.get("needs") or []:
        if n in locks["external"]:
            out.append("%s: external claim still held (the lead releases it)" % n)
        elif n in locks["released"]:
            continue
        else:
            st = item_state_of(n)
            if not (st and st.get("merged")):
                out.append("%s: not merged yet" % n)
    return out


def cmd_claim(a):
    if not ITEM_RE.match(a.external or "") or ".." in a.external:
        raise Refused("an external claim name is 1-48 letters, digits, '.', '_' or '-'")
    if not a.paths or not all(safe_rel(p) for p in a.paths):
        raise Refused("--paths are relative to the tree root (golden-thread-plugin/...), no '..'")
    with MergeLock():
        locks = read_locks()
        if a.external in locks["external"] or os.path.isdir(item_dir(a.external)):
            raise Refused("%s is already a claim or an item" % a.external)
        live = []
        for other, c in sorted(locks["items"].items()):
            st = item_state_of(other)
            if st is not None and st.get("closed") == "dropped":
                continue
            for h in list(c.get("writes") or []) + list(c.get("deletes") or []):
                if any(globs_intersect(p, h) for p in a.paths):
                    live.append("item %s claims %s" % (other, h))
        if live:
            raise Refused("the paths overlap a live item claim: %s" % "; ".join(live[:5]))
        locks["external"][a.external] = {"paths": list(a.paths), "at": time.time()}
        locks["released"].pop(a.external, None)
        write_locks(locks)
    print(canonical({"claim": a.external, "paths": a.paths}))
    return 0


def cmd_release(a):
    if not a.lead:
        raise Refused("only the lead releases an external claim: pass --lead (the items that need it then start)")
    with MergeLock():
        locks = read_locks()
        if a.name not in locks["external"]:
            raise Refused("no external claim named %s" % a.name)
        locks["external"].pop(a.name)
        locks["released"][a.name] = {"at": time.time()}
        write_locks(locks)
    print(canonical({"released": a.name}))
    return 0


def clone_tree(src, dest):
    """An APFS clone (cp -c -R) where the filesystem has it, else a plain copy; symlinks stay links."""
    if os.path.lexists(dest):
        shutil.rmtree(dest)
    os.makedirs(os.path.dirname(dest), mode=0o700, exist_ok=True)
    if sys.platform == "darwin":
        r = subprocess.run(["/bin/cp", "-c", "-R", src.rstrip("/") + "/", dest], capture_output=True)
        if r.returncode == 0:
            return
        shutil.rmtree(dest, ignore_errors=True)
    shutil.copytree(src, dest, symlinks=True)


def kit_path(tree, cfg):
    rel = cfg.get("gates")
    if not rel:
        return None
    p = os.path.join(tree, rel)
    return p if contained(p, tree) and os.path.isfile(p) else None


def rm_walled(path, timeout=600):
    """Delete a folder a walled run may have written (the kit's temp root) from INSIDE the wall: the launcher's
    remove_walled, the folder its only write path. Never Python's rmtree there: a FIFO planted in it blocks the open
    and a deep chain overflows the recursion (D11 phase W review F2, F3). No wall here: the folder is left."""
    try:
        sl = _load(find_script("gt_sandbox_launch.py"), "gt_sandbox_launch_for_review_loop")
    except Exception:                                    # noqa: BLE001 -- no launcher: leave the folder
        print("gt_review_loop: no gt_sandbox_launch found; left %s" % path, file=sys.stderr)
        return False
    remove = getattr(sl, "remove_walled", None)
    if remove is None:                                   # an installed core older than 0.23.0 (find_script prefers it)
        print("gt_review_loop: the installed gt core has no gt_sandbox_launch.remove_walled (install gt core 0.23.0 "
              "before running the loop); left %s" % path, file=sys.stderr)
        return False
    try:
        return bool(remove(path, timeout))
    except Exception:                                    # noqa: BLE001 -- never raise from a clean-up
        return False


def run_kit(kit, args, timeout=7200):
    """The gate-kinds script, fixed argv: `python -I -B KIT <kind> --flag VALUE...`, with a temp HOME and a
    scrubbed environment (KIT_ENV_KEEP only: no inherited token or key). -> (rc, last JSON or None, stdout).
    Every value is a path this script chose; nothing a builder or a guest wrote goes into argv."""
    home = tempfile.mkdtemp(prefix="rl-kit-home-")
    # the kit's temp root is its OWN folder, never HOME: the sandbox launcher drops every read path under HOME, so a
    # walled run whose clone sat under HOME could not read it (D11 phase W review F1)
    ktmp = tempfile.mkdtemp(prefix="rl-kit-tmp-")
    env = {k: os.environ[k] for k in KIT_ENV_KEEP if k in os.environ}
    env.update(HOME=home, USERPROFILE=home, TMPDIR=ktmp, PYTHONDONTWRITEBYTECODE="1")
    env.setdefault("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
    try:
        p = subprocess.run([sys.executable, "-I", "-B", kit] + [str(x) for x in args], capture_output=True,
                           text=True, timeout=timeout, stdin=subprocess.DEVNULL, cwd="/", env=env)
    except subprocess.TimeoutExpired:
        return 124, None, ""
    except OSError:
        return 127, None, ""
    finally:
        shutil.rmtree(home, ignore_errors=True)
        rm_walled(ktmp)
    doc = None
    lines = [l for l in p.stdout.splitlines() if l.strip()]
    if lines:
        try:
            doc = json.loads(lines[-1])
        except ValueError:
            doc = None
    return p.returncode, doc if isinstance(doc, dict) else None, p.stdout


@contextlib.contextmanager
def item_flock(path):
    """A non-blocking flock for one item's merge or one round's gate run (M8): a second taker is Busy (exit 3)."""
    import fcntl
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Busy("%s is held by another run" % os.path.basename(path))
        yield
    finally:
        os.close(fd)




def files_list(tree, kit):
    """files.txt membership (6.2): the kit's rule when the item names one, else every file outside .git,
    __pycache__ and node_modules. Recomputed each time it is needed (13 R6)."""
    if kit:
        rc, _doc, out = run_kit(kit, ["files", "--tree", os.path.abspath(tree)], timeout=600)
        if rc != 0:
            raise Refused("the gate kit could not list files.txt (exit %s)" % rc)
        return sorted(l.strip() for l in out.splitlines() if l.strip() and safe_rel(l.strip()))
    snap = snapshot_tree(tree, [])
    return sorted(snap["files"])


def path_hash(tree, rel):
    p = os.path.join(tree, rel)
    if os.path.islink(p):
        return "symlink:" + sha_text(os.readlink(p))
    if os.path.isfile(p):
        return sha_file(p)
    return None


def files_hash(tree, fl):
    h = hashlib.sha256()
    for rel in fl:
        h.update(("%s\0%s\n" % (rel, path_hash(tree, rel))).encode("utf-8"))
    return h.hexdigest()


def write_list(path, items):
    write_private(path, "".join(x + "\n" for x in items))
    return path


# -- start (6.1, V3) ---------------------------------------------------------------------------------------------

def pid_exists(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError, TypeError):
        return False


def ps_rows():
    """-> [(pid, ppid, pgid, start epoch or None, command)] from /bin/ps with LC_ALL=C TZ=UTC."""
    import calendar
    try:
        r = subprocess.run(["/bin/ps", "-axo", "pid=,ppid=,pgid=,lstart=,command="], capture_output=True, text=True,
                           timeout=60, env={"PATH": "/usr/bin:/bin", "LC_ALL": "C", "TZ": "UTC"})
    except (OSError, subprocess.TimeoutExpired):
        return []
    out = []
    for line in r.stdout.splitlines():
        parts = line.split(None, 8)
        if len(parts) < 9 or not all(x.isdigit() for x in parts[:3]):
            continue
        try:
            start = calendar.timegm(time.strptime(" ".join(parts[3:8]), "%a %b %d %H:%M:%S %Y"))
        except ValueError:
            start = None
        out.append((int(parts[0]), int(parts[1]), int(parts[2]), start, parts[8]))
    return out


def kill_recorded_group(rec):
    """End a job's process group without hitting a reused group id: only members started at or after the job."""
    import signal
    pgid, since = rec.get("pgid"), float(rec.get("started_at") or 0)
    if not isinstance(pgid, int) or pgid <= 1:
        return
    for pid, _pp, pg, start, _c in ps_rows():
        if pg == pgid and pid != os.getpid() and start is not None and start >= since - 2:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass


def cmd_start(a):
    merge_reader_check()
    it = Item(a.item)
    st = it.state()
    if st.get("closed") or st.get("parked"):
        raise Refused("item %s is %s" % (a.item, st.get("closed") or "parked (%s)" % st["parked"]))
    ci = read_json(it.p("clone.json"))
    if isinstance(ci, dict) and os.path.isdir(str(ci.get("clone"))):
        print(canonical({"item": it.name, "clone": ci["clone"], "state": "started"}))
        return 0
    if os.path.isfile(it.rd(1, "plan.json")):
        raise Refused("round 1 was planned on item.json's tree without a clone: `start` comes before the first round")
    locks = read_locks()
    wait = needs_waiting(it, locks)
    if wait:
        print(canonical({"item": it.name, "queued": True, "why": wait}))
        return QUEUED
    with MergeLock():
        if os.path.isdir(journal_dir()):
            raise Busy("a staging merge is in progress (merge-journal/ exists): no clone is taken mid-merge")
        locks = read_locks()
        clash = claim_conflicts(it.name, it.keep_globs(), it.derived, locks)
        if clash:
            write_locks(locks)
            print(canonical({"item": it.name, "queued": True, "why": clash}))
            return QUEUED
        base = it.cfg["tree"]
        b0 = files_hash(base, files_list(base, kit_path(base, it.cfg)))
        dest = os.path.join(clones_root(), "%s-%s" % (it.name, b0[:8]))
        clone_tree(base, dest)
        locks["items"][it.name] = {"writes": list(it.cfg["writes"]), "deletes": list(it.cfg.get("deletes") or []),
                                   "at": time.time()}
        write_locks(locks)
    with ItemLock(it.dir):
        write_json(it.p("clone.json"), {"clone": dest, "base": base, "b0": b0, "at": time.time()})
        snap = snapshot_tree(dest, it.keep_globs(), it.p("blobs"))
        write_json(it.rd(0, "snapshot.json"), snap)
    print(canonical({"item": it.name, "clone": dest, "b0": b0, "state": "started"}))
    return 0


# -- jobs (5.3, N3, 13 R4, R7) ---------------------------------------------------------------------------------

def spawn_job(jd, name, argv, wall, role=None, attempt=1, losses=0):
    """A detached job in its own session: `job.pending` first (O_EXCL), then the child replaces it with job.json
    (pid, start time) as its first act; at the end it leaves a `done` record and kills its whole group."""
    if not JOB_NAME_RE.match(name):
        raise Refused("job names are a-z 0-9 _ -")
    os.makedirs(jd, mode=0o700, exist_ok=True)
    try:
        fd = os.open(os.path.join(jd, name + ".pending"), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    except FileExistsError:
        raise Busy("job %s is already starting" % name)
    os.write(fd, str(time.time()).encode())
    os.close(fd)
    write_json(os.path.join(jd, name + ".spec.json"), {"argv": [str(x) for x in argv], "wall": int(wall),
                                                        "role": role or name, "attempt": attempt, "losses": losses})
    log = open(os.path.join(jd, name + ".log"), "ab")
    try:
        subprocess.Popen([sys.executable, "-I", "-B", os.path.abspath(__file__), "job-run", "--dir", jd, "--name",
                          name], stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, cwd="/",
                         start_new_session=True, close_fds=True)
    finally:
        log.close()


def cmd_job_run(a):
    import signal
    jd, name = os.path.abspath(a.dir), a.name
    if not JOB_NAME_RE.match(name) or not contained(jd, review_root()):
        raise Refused("job-run: a job folder under the review root and a job name")
    spec = read_json(os.path.join(jd, name + ".spec.json"))
    if not isinstance(spec, dict) or not isinstance(spec.get("argv"), list):
        raise Refused("job-run: no spec")
    me = os.getpid()
    pgid = os.getpgid(0)
    write_json(os.path.join(jd, name + ".json"), {"v": V, "name": name, "pid": me, "pgid": pgid,
                                                  "lstart": proc_lstart(me), "started_at": time.time(),
                                                  "wall": spec["wall"], "role": spec.get("role"),
                                                  "attempt": spec.get("attempt", 1)})
    try:
        os.unlink(os.path.join(jd, name + ".pending"))
    except OSError:
        pass
    try:
        rc = subprocess.Popen(spec["argv"], stdin=subprocess.DEVNULL, cwd="/").wait()
    except OSError:
        rc = 127
    write_json(os.path.join(jd, name + ".done"), {"rc": rc, "ended_at": time.time(), "attempt": spec.get("attempt", 1)})
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    try:
        os.killpg(pgid, signal.SIGTERM)                # the whole group ends with the job (5.3)
        time.sleep(0.3)
    except OSError:
        pass
    kill_group(pgid)
    return 0


def collect_job(jd, name, act=True):
    """-> {"state": none|running|rerun|done|timeout|lost_twice, ...}. The done record first; with none the job is
    running only if its pid is alive with the recorded start time (or, when ps gave no start time, the pid exists
    and the wall cap from started_at still holds). Past the wall cap its group is killed and the kind it was in
    recorded; a job gone without a record re-runs once (act), after its old group is ended; a second loss is final."""
    done = read_json(os.path.join(jd, name + ".done"))
    if isinstance(done, dict):
        st = "timeout" if done.get("timeout") else ("lost_twice" if done.get("lost") else "done")
        return dict(done, state=st)
    rec = read_json(os.path.join(jd, name + ".json"))
    if isinstance(rec, dict) and "started_at" in rec:
        alive = proc_alive(rec.get("pid"), rec.get("lstart")) if rec.get("lstart") else pid_exists(rec.get("pid"))
        if alive:
            if act and time.time() - float(rec.get("started_at") or 0) > float(rec.get("wall") or GATE_WALL):
                kill_recorded_group(rec)
                kill_group(rec.get("pgid")) if rec.get("lstart") else None
                kind = None
                try:
                    kind = open(os.path.join(jd, name + ".progress"), encoding="utf-8").read().strip() or None
                except OSError:
                    pass
                d = {"rc": None, "timeout": True, "kind": kind, "ended_at": time.time()}
                write_json(os.path.join(jd, name + ".done"), d)
                return dict(d, state="timeout")
            return {"state": "running", "pid": rec.get("pid")}
        return job_lost(jd, name, act, rec)
    if isinstance(rec, dict):
        return {"state": "running", "legacy": True}          # a record written by hand, before P8: no pid check
    pend = os.path.join(jd, name + ".pending")
    if os.path.exists(pend):
        if time.time() - os.path.getmtime(pend) < PENDING_LOST_S:
            return {"state": "running", "starting": True}
        return job_lost(jd, name, act, None)
    return {"state": "none"}


def job_lost(jd, name, act, rec=None):
    if not act:
        return {"state": "lost"}
    spec = read_json(os.path.join(jd, name + ".spec.json"))
    if not isinstance(spec, dict):
        return {"state": "lost"}
    if isinstance(rec, dict):
        kill_recorded_group(rec)                    # M8: the old group ends before a re-run shares its trees
    losses = int(spec.get("losses") or 0) + 1
    if losses >= 2:
        d = {"rc": None, "lost": True, "losses": losses, "ended_at": time.time()}
        write_json(os.path.join(jd, name + ".done"), d)
        return dict(d, state="lost_twice")
    for suf in (".json", ".pending"):
        try:
            os.unlink(os.path.join(jd, name + suf))
        except OSError:
            pass
    spawn_job(jd, name, spec["argv"], spec.get("wall", GATE_WALL), spec.get("role"), int(spec.get("attempt", 1)) + 1,
              losses)
    return {"state": "rerun", "losses": losses}


def lost_jobs(it, n):
    d = it.rd(n, "jobs")
    if not os.path.isdir(d):
        return []
    return sorted(f[:-5] for f in os.listdir(d) if f.endswith(".done")
                  and (read_json(os.path.join(d, f)) or {}).get("lost"))


def timed_out_jobs(it, n, roles):
    d = it.rd(n, "jobs")
    if not os.path.isdir(d):
        return []
    out = []
    for f in sorted(os.listdir(d)):
        if f.endswith(".done") and (read_json(os.path.join(d, f)) or {}).get("timeout"):
            spec = read_json(os.path.join(d, f[:-5] + ".spec.json")) or {}
            role = str(spec.get("role") or f[:-5])
            if role.startswith(tuple(roles)):
                out.append(f[:-5])
    return out


def wait_job(jd, name, wait):
    deadline = time.time() + max(0, wait)
    while True:
        res = collect_job(jd, name)
        if res["state"] not in ("running", "rerun") or time.time() >= deadline:
            return res
        time.sleep(min(2.0, max(0.1, deadline - time.time())))


# -- hygiene (6.5, N3, 13 R2) ----------------------------------------------------------------------------------

def live_job_pids():
    """Every process recorded in a live job record (pid + start time match): the hygiene sweep spares them."""
    root = review_root()
    pats = [os.path.join(root, "*", "rounds", "*", "jobs", "*.json"), os.path.join(root, "*", "merge", "jobs",
                                                                                     "*.json"),
            os.path.join(root, "guest", "jobs", "*.json")]
    out = set()
    for pat in pats:
        for f in _glob.glob(pat):
            if f.endswith(".spec.json"):
                continue
            rec = read_json(f)
            if isinstance(rec, dict) and proc_alive(rec.get("pid"), rec.get("lstart")):
                out.add(rec["pid"])
    return out


def _cwds(pids):
    out = {}
    if not pids:
        return out
    if os.path.isdir("/proc/self"):
        for p in pids:
            try:
                out[p] = os.readlink("/proc/%d/cwd" % p)
            except OSError:
                pass
        return out
    for lsof in ("/usr/sbin/lsof", "/usr/bin/lsof"):
        if os.path.isfile(lsof):
            try:
                r = subprocess.run([lsof, "-a", "-d", "cwd", "-Fpn", "-p", ",".join(str(p) for p in pids)],
                                   capture_output=True, text=True, timeout=60, env={"PATH": "/usr/bin:/bin",
                                                                                    "LC_ALL": "C"})
            except (OSError, subprocess.TimeoutExpired):
                return out
            cur = None
            for line in r.stdout.splitlines():
                if line.startswith("p"):
                    cur = int(line[1:]) if line[1:].isdigit() else None
                elif line.startswith("n") and cur is not None:
                    out[cur] = line[1:]
            break
    return out


def sweep_orphans(trees, spare=None, since=None, kill=True):
    """Kill and report every ppid-1 process whose command line names a path inside one of the trees (whole path
    components, never a prefix of a sibling folder) or whose cwd lies inside one, started at or after `since` when
    given, except the processes of live recorded jobs and the caller's own process group. Every tree must lie under
    the clones folder (never `/`, a home or the base). -> [{pid, cmd}] (command cut to 120)."""
    import signal
    roots = set()
    for t in trees:
        if not isinstance(t, str) or not os.path.isabs(t) or not under_clones(t) or \
                os.path.realpath(t) == os.path.realpath(clones_root()):
            raise Refused("hygiene sweeps only trees inside %s (got %r)" % (clones_root(), t))
        roots.add(os.path.abspath(t).rstrip("/"))
        roots.add(os.path.realpath(t).rstrip("/"))
    spare = set(spare if spare is not None else live_job_pids())
    own = os.getpgid(0)

    def names_root(cmd):
        for tok in cmd.split():
            for part in [tok] + tok.split("=")[1:]:
                part = part.strip("'\"").rstrip("/")
                if any(part == r or part.startswith(r + "/") for r in roots):
                    return True
        return False
    cands = []
    for pid, ppid, pgid, start, cmd in ps_rows():
        if ppid != 1 or pid == os.getpid() or pgid == own or pid in spare:
            continue
        if since is not None and (start is None or start < since - 1):
            continue
        cands.append((pid, cmd))
    cwd = _cwds([p for p, _c in cands])
    killed = []
    for pid, cmd in cands:
        hit = names_root(cmd) or any(contained(cwd[pid], rt) for rt in roots if pid in cwd)
        if hit and not kill:
            killed.append({"pid": pid, "cmd": safe_id(cmd, 120)})
        elif hit:
            try:
                os.kill(pid, signal.SIGKILL)
                killed.append({"pid": pid, "cmd": safe_id(cmd, 120)})
            except OSError:
                pass
    return killed


HOME_WATCH = ("settings.json", "settings.local.json", "CLAUDE.md", "plugins/installed_plugins.json",
              "plugins/known_marketplaces.json", "vault-config.json")




HOME_WATCH_DIRS = ("agents", "skills", "commands", "golden-thread/hooks", "plugins/cache")


def home_digest():
    """The real ~/.claude a test must never touch: settings, CLAUDE.md, the plugin registry and cache, the agents,
    skills, commands and hooks folders, and gt's own config files (names, sizes and mtimes for the folders)."""
    base = os.path.join(os.path.expanduser("~"), ".claude")
    h = hashlib.sha256()
    for rel in HOME_WATCH:
        p = os.path.join(base, rel)
        h.update(("%s\0%s\n" % (rel, sha_file(p) if os.path.isfile(p) else "-")).encode())
    gd = os.path.join(base, "golden-thread")
    for f in sorted(os.listdir(gd)) if os.path.isdir(gd) else []:
        if f.endswith((".json", ".toml", ".conf")) and os.path.isfile(os.path.join(gd, f)):
            h.update(("golden-thread/%s\0%s\n" % (f, sha_file(os.path.join(gd, f)))).encode())
    for rel in HOME_WATCH_DIRS:
        top = os.path.join(base, rel)
        depth0 = top.rstrip("/").count("/")
        for dirpath, dirs, files in os.walk(top):
            dirs.sort()
            if rel == "plugins/cache" and dirpath.count("/") - depth0 >= 3:
                dirs[:] = []
            for f in sorted(files):
                try:
                    stt = os.lstat(os.path.join(dirpath, f))
                except OSError:
                    continue
                h.update(("%s\0%d\0%d\n" % (os.path.relpath(os.path.join(dirpath, f), base), stt.st_size,
                                            stt.st_mtime_ns)).encode())
    return h.hexdigest()


def pycache_dirs_of_snapshot(snap):
    """The __pycache__ folders a start snapshot already had (its `skipped` file keys)."""
    out = set()
    for k in (snap or {}).get("skipped", {}):
        parts = k.split("/")
        if "__pycache__" in parts:
            out.add("/".join(parts[:parts.index("__pycache__") + 1]))
    return out


def pycache_dirs_of_tree(t):
    out = set()
    for dirpath, dirs, _f in os.walk(t):
        if "__pycache__" in dirs:
            out.add(os.path.relpath(os.path.join(dirpath, "__pycache__"), t).replace(os.sep, "/"))
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
    return out


def hygiene_gates(trees, home_before, pycache=(), since=None):
    """-> (gates, killed, home_changed). `pycache` holds (tree, folders it already had): only a NEW __pycache__
    fails (M4a). A change to the real ~/.claude is not a gate family: the caller parks (an owner install looks the
    same as a test writing there)."""
    gates = {}
    for t, known in pycache:
        for rel in sorted(pycache_dirs_of_tree(t) - set(known)):
            gates["gate:hygiene:" + rel] = "fail"
    killed = sweep_orphans(trees, since=since)
    if killed:
        gates["gate:hygiene:orphans"] = "fail"
    home_changed = home_before is not None and home_digest() != home_before
    return gates or {"gate:hygiene:tree": "pass"}, killed, home_changed


def cmd_hygiene(a):
    """Kill only with a start-time bound (L3): --since EPOCH, or --item ITEM --round N (that round's gate job
    start). Without one it reports what it would kill and touches nothing."""
    trees = [os.path.abspath(t) for t in a.tree]
    since = a.since
    if since is None and a.item:
        if a.round is None:
            raise Refused("--item needs --round")
        since = job_started_at(Item(a.item).rd(a.round, "jobs"), "gate")
    if since is None:
        found = sweep_orphans(trees, kill=False)
        print(canonical({"killed": [], "would_kill": found, "trees": trees,
                         "why": "no --since or --item/--round: report only"}))
        return 0
    killed = sweep_orphans(trees, since=since)
    print(canonical({"killed": killed, "trees": trees, "since": since}))
    return 1 if killed else 0


def syntax_gates(tree, changed):
    gates = {}
    for rel in changed:
        p = os.path.join(tree, rel)
        if not os.path.isfile(p) or os.path.islink(p):
            continue
        try:
            if rel.endswith(".py"):
                with open(p, "rb") as fh:
                    compile(fh.read(), rel, "exec", dont_inherit=True)
            elif rel.endswith(".json"):
                with open(p, encoding="utf-8") as fh:
                    json.load(fh)
            else:
                continue
            gates["gate:syntax:" + rel] = "pass"
        except (SyntaxError, ValueError, UnicodeDecodeError):
            gates["gate:syntax:" + rel] = "fail"
    return gates or {"gate:syntax:tree": "pass"}


def names_gates(it, tree, fl):
    """Removed names (item.json, word match, in file content and in path names; the changelog may name them) and
    the blocked-terms list kept outside the public tree (<review root>/blocked-terms.txt, case-insensitive). Only
    file names are recorded. -> (gates, skipped files: over 4 MB or not UTF-8, reported, never silently passed)."""
    names = [n for n in it.cfg.get("removed_names") or [] if n.strip()]
    bt = os.path.join(review_root(), "blocked-terms.txt")
    blocked = read_list(open(bt, encoding="utf-8").read()) if os.path.isfile(bt) else []
    gates, skipped = {}, []
    if names or blocked:
        nres = [word_re(n) for n in names]
        bres = [re.compile(re.escape(b), re.I) for b in blocked]
        for rel in fl:
            log = rel == "CHANGELOG.md" or rel.startswith("changelog.d/")
            if any(r.search(rel) for r in bres) or (not log and any(r.search(rel) for r in nres)):
                gates["gate:names:" + rel] = "fail"
                continue
            p = os.path.join(tree, rel)
            if not os.path.isfile(p) or os.path.islink(p):
                continue
            if os.path.getsize(p) > 4 << 20:
                skipped.append(rel)
                continue
            try:
                text = open(p, encoding="utf-8").read()
            except (OSError, UnicodeDecodeError):
                skipped.append(rel)
                continue
            if any(r.search(text) for r in bres) or (not log and any(r.search(text) for r in nres)):
                gates["gate:names:" + rel] = "fail"
    return gates or {"gate:names:tree": "pass"}, skipped


def is_drone_built(it, upto):
    for k in range(1, upto + 1):
        b = read_json(it.rd(k, "builder.json"), {}) or {}
        p = read_json(it.rd(k, "plan.json"), {}) or {}
        if b.get("drone_run") or (p.get("builder") or {}).get("kind") == "drone":
            return True
    return False


def _scope_touches(scope, pats, tree, changed):
    """A scope entry touches a pattern set when it is a literal path the patterns match, or a glob that covers a
    file the tree holds which the patterns match; a changed path touches it when the patterns match it. (A glob
    like `m/1.0.0/*.py` could name a conftest.py, but only a real one, or a planted one, which is a changed path,
    is a touch: otherwise every *.py scope would be attended_only.)"""
    hits = sorted({c for c in changed if matches(c, pats)})
    lits = [g for g in scope if not any(ch in g for ch in "*?")]
    globs = [g for g in scope if g not in lits]
    hits += [g for g in lits if matches(g, pats)]
    if globs and os.path.isdir(tree):
        for dirpath, dirs, fnames in os.walk(tree):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for f in fnames:
                rel = os.path.relpath(os.path.join(dirpath, f), tree).replace(os.sep, "/")
                if matches(rel, pats) and matches(rel, globs):
                    hits.append(rel)
    return sorted(set(hits))


def attended_only_reasons(it, changed):
    """7.4 / 6.5 rev 11 (a P8 scope rule): an item whose scope touches a test-harness file, dev/guest/** or
    dev/guest_qualify.py, the gate kit (item.json `gates`), dev/**, a prun.py, a usercustomize.py or the secrets
    baseline is attended_only (M6: the code that judges an item never comes from a drone); a guest outcome never
    ends a security item."""
    out = []
    scope = list(it.cfg.get("writes") or []) + list(it.cfg.get("deletes") or [])
    kit = tuple(x for x in (it.cfg.get("gates"),) if x)
    for label, pats in (("a test-harness file", HARNESS_GLOBS),
                        ("the guest (dev/guest/**, dev/guest_qualify.py)", GUEST_GLOBS),
                        ("the gate kit, dev/**, prun.py, usercustomize.py or the secrets baseline", KIT_GLOBS + kit)):
        hits = _scope_touches(scope, pats, it.tree, changed)
        if hits:
            out.append("scope touches %s: %s" % (label, ", ".join(hits[:5])))
    if it.cfg.get("security"):
        out.append("a security item: a guest outcome never ends it (host gates and review only)")
    return out


def run_test_file(tree, rel, timeout=1800, runner=None):
    """One test file alone, fresh HOME, -B: pytest when this interpreter has it, else unittest (Python 3.9 floor,
    no pytest). -> True when it passed."""
    if runner is None:
        has = subprocess.run([sys.executable, "-I", "-c", "import pytest"], capture_output=True).returncode == 0
        runner = "pytest" if has else "unittest"
    path = os.path.join(tree, rel)
    home = tempfile.mkdtemp(prefix="rl-t-home-")
    try:
        env = {k: os.environ[k] for k in KIT_ENV_KEEP if k in os.environ}
        env.update(HOME=home, USERPROFILE=home, PYTHONDONTWRITEBYTECODE="1")
        argv = ([sys.executable, "-I", "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", path]
                if runner == "pytest" else
                [sys.executable, "-I", "-B", "-m", "unittest", "discover", "-s", os.path.dirname(path), "-p",
                 os.path.basename(path)])
        p = subprocess.run(argv, cwd=tree, env=env, capture_output=True, text=True, timeout=timeout)
        return p.returncode == 0
    except subprocess.TimeoutExpired:
        return False
    finally:
        shutil.rmtree(home, ignore_errors=True)




def guest_state():
    return os.path.join(review_root(), "guest")


GUEST_BOOT = ("import sys;p=sys.argv[1];d=sys.stdin.buffer.read();sys.argv=[p]+sys.argv[2:];"
              "g={'__name__':'__main__','__file__':p,'__builtins__':__builtins__};exec(compile(d,p,'exec'),g)")


def guest_tool_bytes():
    """7.4 rev 11, the ONE adapter to PG (ported from dev/guest_launch.py): only the copy of guest_qualify.py that
    the owner-attended `qualify` recorded (<guest state>/bin/guest_qualify.py, its sha256 in qualification.json
    `scripts.guest_qualify.py`) ever runs, opened O_NOFOLLOW, a private regular single-link file, read ONCE.
    Never dev/guest_qualify.py, never a clone's. -> (path, the verified bytes)."""
    import stat as _stat
    gs = guest_state()
    rec = read_json(os.path.join(gs, "qualification.json"))
    want = (rec.get("scripts") or {}).get("guest_qualify.py") if isinstance(rec, dict) else None
    if not isinstance(want, str) or not re.match(r"^[0-9a-f]{64}$", want):
        raise Refused("guest-unavailable: the qualification record holds no copy hash (dev/guest_qualify.py qualify)")
    path = os.path.join(gs, "bin", "guest_qualify.py")
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        raise Refused("guest-unavailable: the qualified copy is missing or is a symlink")
    with os.fdopen(fd, "rb") as fh:
        st = os.fstat(fh.fileno())
        if not _stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_uid != os.getuid() or st.st_mode & 0o022:
            raise Refused("guest-unavailable: the qualified copy is not a private regular single-link file")
        data = fh.read()
    if sha_bytes(data) != want:
        raise Refused("guest-unavailable: the qualified copy's bytes differ from the recorded sha256")
    return path, data


def guest_run(job, tree, base, tests_file, scope_file, baseline_file, timeout):
    """Run PG's `run` from the verified bytes (what was hashed is what runs). -> (exit code, parsed JSON or None).
    PG's exits: 0 ok, 1 a check failed, 2 usage, 3 refused, 4 attended_only (a harness file changed)."""
    if not baseline_file or not os.path.isfile(baseline_file):
        raise Refused("a guest run needs --baseline (F9): record one with gt_review_loop.py record-baseline")
    path, data = guest_tool_bytes()
    env = {"HOME": os.path.expanduser("~"), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
    if os.environ.get("GT_REVIEW_ROOT"):
        env["GT_REVIEW_ROOT"] = os.environ["GT_REVIEW_ROOT"]
    for k in ("USER", "LOGNAME"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    argv = [sys.executable, "-I", "-B", "-c", GUEST_BOOT, path, "run", "--job", job, "--tree", tree, "--base", base,
            "--tests", tests_file, "--scope", scope_file, "--baseline", baseline_file, "--timeout", str(int(timeout)),
            "--json"]
    try:
        p = subprocess.run(argv, input=data, capture_output=True, timeout=timeout + 900, env=env, cwd="/")
    except subprocess.TimeoutExpired:
        return 124, None
    try:
        doc = json.loads(p.stdout.decode("utf-8", "replace"))
    except ValueError:
        doc = None
    return p.returncode, doc if isinstance(doc, dict) else None


def baseline_path(b0):
    return os.path.join(review_root(), "baselines", "%s.json" % b0)


def seatbelt_path(b0):
    return os.path.join(review_root(), "seatbelt", "%s.json" % b0)


def selected_tests(it, tree, changed, kit, gt_tree, extra=()):
    files = []
    if kit:
        lst = write_list(os.path.join(tempfile.mkdtemp(prefix="rl-chg-"), "changed.txt"), changed)
        rc, doc, _o = run_kit(kit, ["tests-for", "--tree", gt_tree, "--changed", lst], timeout=900)
        shutil.rmtree(os.path.dirname(lst), ignore_errors=True)
        if rc == 0 and doc and isinstance(doc.get("tests"), list):
            files += [t for t in doc["tests"] if isinstance(t, str) and safe_rel(t)]
    globs = it.cfg.get("tests") or []
    for rel in snapshot_tree(gt_tree, [])["files"]:
        if globs and matches(rel, globs) and os.path.basename(rel).startswith("test_") and rel.endswith(".py"):
            files.append(rel)
    for t in (read_json(it.rd(it.state()["round"] + 1, "builder.json"), {}) or {}).get("failing_first") or []:
        if isinstance(t, str) and "::" in t and safe_rel(t.rsplit("::", 1)[0]):
            files.append(t.rsplit("::", 1)[0])
    files += [x for x in extra if safe_rel(x)]
    return sorted(f for f in set(files) if os.path.isfile(os.path.join(gt_tree, f)))


def host_tests(kit, gt_tree, tests, out_root, sandbox=False):
    if not tests:
        return {}, {}
    lst = write_list(os.path.join(out_root, "tests-%s.txt" % ("sb" if sandbox else "host")), tests)
    args = ["tests", "--tree", gt_tree, "--tests", lst, "--out-root", out_root] + (["--sandbox"] if sandbox else [])
    if kit:
        rc, doc, _o = run_kit(kit, args, timeout=GATE_WALL)
        if rc == 0 and doc and isinstance(doc.get("gates"), dict):
            want = {"gate:tests:" + t for t in tests}
            g = {k: v for k, v in doc["gates"].items() if k in want and v in GATE_STATES}
            for k in want - set(g):
                g[k] = "fail"
            return g, {k: v for k, v in (doc.get("tests") or {}).items() if k in tests}
        return {"gate:tests:" + t: "fail" for t in tests}, {}
    if sandbox:
        return {"gate:tests:" + t: "fail" for t in tests}, {}       # no kit, no seatbelt runner
    return {"gate:tests:" + t: "pass" if run_test_file(gt_tree, t) else "fail" for t in tests}, {}


def job_started_at(jd, name):
    rec = read_json(os.path.join(jd, name + ".json"))
    return float(rec["started_at"]) if isinstance(rec, dict) and rec.get("started_at") else time.time()




def b0_tree(it, dest, src=None):
    """The clone's base B0 as a tree: the clone with every path under writes and deletes put back to the start
    snapshot (non-scope paths cannot differ once scope passed). PG takes tests and harness files from it. `src` is
    the tree to copy: the gate passes its hash-checked gate copy, never the live clone (a builder could still write
    there between the snapshot check and this copy)."""
    clone_tree(src or it.tree, dest)
    s0 = read_json(it.rd(0, "snapshot.json"))
    keep = it.keep_globs()
    now = snapshot_tree(dest, keep)
    for rel in sorted(set(now["files"]) | set(s0["files"])):
        if not matches(rel, keep) or now["files"].get(rel) == s0["files"].get(rel):
            continue
        p = os.path.join(dest, rel)
        want = s0["files"].get(rel)
        if want is None:
            os.unlink(p)
        else:
            blob = it.p("blobs", want)
            if not os.path.isfile(blob):
                raise Refused("no blob for %s in the start snapshot" % rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            shutil.copyfile(blob, p)
    return dest


def guest_tests(it, b0, kit, gt_tree, base_tree, tests, out_root, job):
    """Drone-built items: the qualified guest over the whole baseline plus the selected files, counted per test
    against the Mac baseline of B0 (PG classifies); each not-run file runs under the qualified host seatbelt, else
    the item is attended_only. Guest text never reaches argv, and reaches a record only through safe_id.
    -> (gates, info, park reason)."""
    bp = baseline_path(b0)
    base = read_json(bp)
    if not isinstance(base, dict) or not isinstance(base.get("files"), dict):
        return {}, {}, "no Mac baseline for base %s (gt_review_loop.py record-baseline): no guest run" % b0[:12]
    tests = sorted(set(tests) | {t for t in base["files"] if safe_rel(t) and os.path.isfile(os.path.join(gt_tree, t))})
    if not tests:
        return {}, {}, None
    tl = write_list(os.path.join(out_root, "guest-tests.txt"), tests)
    sc = write_list(os.path.join(out_root, "guest-scope.txt"), it.keep_globs())
    try:
        rc, doc = guest_run(job, gt_tree, base_tree, tl, sc, bp, GATE_WALL)
    except Refused as e:
        return {}, {}, str(e)
    # PG's exits (round 3): 0 all passed and the baseline covered; 1 not every file passed, or the container was
    # not destroyed; 3 refused; 4 attended_only (a harness or non-test file in a test root changed; no docker
    # call); 5 every file passed but the baseline is not covered. 3, 4, 5 and a container left behind are never a
    # builder strike (13 R4): they park the item attended_only.
    if rc == 4:
        return {}, {}, "a harness or non-test file in a test root differs from base B0 (the guest refused: exit 4)"
    if rc == 3:
        return {}, {}, "guest-unavailable: the guest refused the run (exit 3)"
    if rc not in (0, 1, 5) or not doc or not isinstance(doc.get("files"), dict):
        return {}, {}, "guest-unavailable: the guest run gave no usable result (exit %s)" % rc
    if doc.get("destroyed") is False:
        return {}, {}, "the guest container was not destroyed (exit %s): its results are not used" % rc
    gates, notrun_files, info = {}, [], {"where": "guest", "not_run": []}
    missing = {t for t in (doc.get("baseline_files_not_requested") or []) if isinstance(t, str)} & set(base["files"])
    for t in tests:                                    # only OUR file names are keys; guest text is never trusted
        f = doc["files"].get(t)
        if f is None and t in base["files"]:
            status = "not_run"                         # a baseline file the guest did not report: not run (F9)
        else:
            status = f.get("status") if isinstance(f, dict) and f.get("status") in GUEST_STATUS else "fail"
        if status == "not_run":
            notrun_files.append(t)
            info["not_run"] += ["%s::%s" % (t, safe_id(x)) for x in ((f or {}).get("not_run") or [])[:200]
                                if isinstance(x, str)]
        gates["gate:tests:" + t] = "fail" if status == "fail" else "pass"
    info["baseline_files_not_requested"] = sorted(safe_id(t) for t in missing)
    if missing:
        notrun_files += sorted(t for t in missing if t not in notrun_files and os.path.isfile(os.path.join(gt_tree, t)))
    if notrun_files:
        sq = read_json(seatbelt_path(b0))
        if not (isinstance(sq, dict) and sq.get("v") == 1 and sq.get("ran")):
            return gates, info, "%d test file(s) did not run in the guest and the host seatbelt is not qualified " \
                                "for this base (gt_review_loop.py seatbelt-qualify)" % len(notrun_files)
        differ = set(sq.get("differ") or []) & set(notrun_files)
        if differ:
            return gates, info, "not-run file(s) behave differently under the seatbelt: %s" % ", ".join(
                sorted(differ)[:5])
        unproven = sorted(set(notrun_files) - set(sq.get("match") or []))
        if unproven:                              # L4: only a file the qualification proved runs under the seatbelt
            return gates, info, "not-run file(s) the seatbelt qualification never ran (new tests?): %s" % ", ".join(
                unproven[:5])
        sg, _c = host_tests(kit, gt_tree, sorted(set(notrun_files)), out_root, sandbox=True)
        gates.update(sg)
        info["seatbelt"] = sorted(set(notrun_files))
    return gates, info, None


def run_tests_kind(it, n, gt_tree, kit, changed, out_root, b0, base_tree=None, extra=(), job_tag="r"):
    tests = selected_tests(it, it.tree, changed, kit, gt_tree, extra)
    if not is_drone_built(it, n):
        g, counts = host_tests(kit, gt_tree, tests, out_root)
        return g, {"where": "host", "files": tests, "counts": counts}, None
    reasons = attended_only_reasons(it, changed)
    if reasons:
        return {}, {"where": "guest"}, "attended_only: " + "; ".join(reasons)
    job = re.sub(r"[^a-z0-9_.-]", "-", ("%s-%s" % (it.name, job_tag)).lower())[:60]
    made = None
    try:
        if base_tree is None:
            made = base_tree = b0_tree(it, os.path.join(clones_root(), "b0-%s-%s" % (it.name, job_tag)))
        g, info, why = guest_tests(it, b0, kit, gt_tree, base_tree, tests, out_root, job)
    finally:
        if made:
            shutil.rmtree(made, ignore_errors=True)
    info["files"] = tests
    return g, info, ("attended_only: " + why) if why else None


# -- the clone gate job (pre-review; 5.3, 6.3 R3, 6.5) ---------------------------------------------------------

def progress(jd, name, kind):
    try:
        write_private(os.path.join(jd, name + ".progress"), kind)
    except OSError:
        pass


def kit_docs(kit, tree, base, changed_file, sandboxed):
    """-> (gates, park reason or None). Drone-built items run `docs` under the host seatbelt (H3): when the kit
    says it is unavailable the item is attended_only."""
    args = ["docs", "--tree", tree, "--base", base, "--changed", changed_file] + (["--sandbox"] if sandboxed else [])
    rc, doc, _o = run_kit(kit, args, timeout=3600)
    if sandboxed and (doc or {}).get("unavailable"):
        return {}, "attended_only: the docs checks need the host seatbelt, which is not usable here"
    gates = {k: v for k, v in ((doc or {}).get("gates") or {"gate:docs:kit": "fail"}).items()
             if GATE_RE.match(k) and v in GATE_STATES}
    return gates or {"gate:docs:kit": "fail"}, None


def kit_secrets(kit, tree, base):
    """-> park reason or None. Secrets are scanned against the BASE's baseline (M6)."""
    rc, doc, _o = run_kit(kit, ["secrets", "--tree", tree, "--base", base], timeout=3600)
    nf = (doc or {}).get("findings")
    if not isinstance(nf, int):
        return "secrets: the scan did not run (exit %s)" % rc
    if nf:
        return "secrets: %d new finding(s) for the owner's review window" % nf
    return None


def cmd_gate_run(a):
    it = Item(a.item)
    n = a.round
    with item_flock(it.rd(n, "gate.lock")):                  # M8: one gate run per round at a time
        return _gate_run(it, n)




class _GateStop(Exception):
    """A gate run that must stop and park (never a builder strike)."""


def _gate_run(it, n):
    jd = it.rd(n, "jobs")
    try:
        os.unlink(it.rd(n, "gate-result.json"))           # a result is only ever this run's
    except OSError:
        pass
    home0 = home_digest()
    since = job_started_at(jd, "gate")
    cfg = it.cfg
    snap = read_json(it.rd(n, "snapshot.json"))
    base_snap = read_json(it.rd(0, "snapshot.json"))
    ci = read_json(it.p("clone.json"), {}) or {}
    result = {"park": None, "parked": None, "killed": []}
    if not snap or snapshot_tree(it.tree, [])["hash"] != snap.get("hash"):
        result.update(park="the clone changed since round %d's snapshot: nothing was gated" % n, parked="owner")
        write_json(it.rd(n, "gate-result.json"), result)
        return 0
    b0 = ci.get("b0")
    changed = changed_since(base_snap, snap)
    gd = it.rd(n, "gates.d")
    gt = os.path.join(clones_root(), "gate-%s-r%d" % (it.name, n))
    B = os.path.join(clones_root(), "b0-%s-r%d" % (it.name, n))
    out_root = it.rd(n, "test-runs")
    os.makedirs(out_root, mode=0o700, exist_ok=True)
    scope_failed = any(v == "fail" for v in (read_json(os.path.join(gd, "scope.json"), {}) or {}).get("gates",
                                                                                                    {}).values())
    drone = is_drone_built(it, n)
    try:
        lst = write_list(os.path.join(out_root, "changed.txt"), changed)
        progress(jd, "gate", "syntax")
        write_json(os.path.join(gd, "syntax.json"), {"gates": syntax_gates(it.tree, changed)})
        if scope_failed:
            # a builder edit outside the scope may have reached the kit or the harness: no kit, no test runs
            write_json(os.path.join(gd, "tests.json"), {"gates": {}, "why": "scope failed: nothing else ran"})
        else:
            clone_tree(it.tree, gt)
            if snapshot_tree(gt, [])["hash"] != snap["hash"]:    # L5: the copy itself is what was snapshotted
                raise _GateStop("the gate copy differs from round %d's snapshot: nothing was gated" % n)
            b0_tree(it, B, src=gt)                 # the base as it was (L9) from the CHECKED copy: kit, prun.py, baseline
            kit = kit_path(B, cfg)
            if kit:                                # 13 R3: derived files into the clone with the base tooling first
                progress(jd, "gate", "regen")
                rc, doc, _o = run_kit(kit, ["regen", "--target", gt, "--changed", lst], timeout=3600)
                write_json(os.path.join(gd, "regen.json"), {"gates": {"gate:regen:derived": "pass" if rc == 0
                                                                      else "fail"},
                                                            "regenerated": (doc or {}).get("regenerated", [])})
            # M1: the static scans run BEFORE any test can change the gate tree (a test may delete a file)
            fl = files_list(gt, kit)
            progress(jd, "gate", "names")
            ng, skipped = names_gates(it, gt, fl)
            write_json(os.path.join(gd, "names.json"), {"gates": ng, "skipped": skipped})
            if kit:
                progress(jd, "gate", "secrets")
                spark = kit_secrets(kit, gt, B)
                if spark and not result["park"]:
                    result["park"], result["parked"] = spark, "owner"
                progress(jd, "gate", "docs")
                dg, dpark = kit_docs(kit, gt, B, lst, sandboxed=drone)
                write_json(os.path.join(gd, "docs.json"), {"gates": dg})
                if dpark and not result["park"]:
                    result["park"], result["parked"] = dpark, "attended_only"
            b = read_json(it.rd(n, "builder.json"), {}) or {}
            if b.get("failing_first") and drone:     # S2 H2: never on the host for a drone-built item (FF_GUEST_ONLY)
                write_json(os.path.join(gd, "failing_first.json"), {"gates": {}, "why": FF_GUEST_ONLY})
                if not result["park"]:
                    result["park"], result["parked"] = FF_GUEST_ONLY, "attended_only"
            elif b.get("failing_first"):
                progress(jd, "gate", "failing_first")
                import io
                with contextlib.redirect_stdout(io.StringIO()):
                    try:
                        cmd_failing_first(argparse.Namespace(item=it.name, round=n))
                    except Refused as e:
                        write_json(os.path.join(gd, "failing_first.json"),
                                   {"gates": {"gate:failing_first:" + t.rsplit("::", 1)[0]: "fail"
                                              for t in b["failing_first"] if isinstance(t, str) and "::" in t},
                                    "why": str(e)[:300]})
            progress(jd, "gate", "tests")
            retest = [f for f in it.state().get("merge_retest") or [] if safe_rel(f)]
            g, info, park = run_tests_kind(it, n, gt, kit, changed, out_root, b0, base_tree=B, extra=retest,
                                           job_tag="r%d" % n)
            for f in retest:                       # a staging failure is re-checked under its own family
                if "gate:tests:" + f in g:
                    g["gate:merge:tests:" + f] = g["gate:tests:" + f]
            write_json(os.path.join(gd, "tests.json"), {"gates": g, "tests": info.get("counts", {}),
                                                        "where": info.get("where"), "not_run": info.get("not_run", [])})
            if park and not result["park"]:
                result["park"], result["parked"] = park, "attended_only"
        progress(jd, "gate", "hygiene")
        trees = [x for x in (it.tree, gt, B) if os.path.isdir(x)]
        hg, killed, home_changed = hygiene_gates(trees, home0, pycache=[(it.tree, pycache_dirs_of_snapshot(base_snap))],
                                                 since=since)
        result["killed"] = killed
        write_json(os.path.join(gd, "hygiene.json"), {"gates": hg, "killed": killed})
        if home_changed and not result["park"]:
            result["park"] = "the real ~/.claude changed while the gate ran (an install, or a test writing there): " \
                             "parked for the owner, no strike"
            result["parked"] = "owner"
    except _GateStop as e:
        result.update(park=str(e), parked="owner")
    finally:
        shutil.rmtree(gt, ignore_errors=True)
        shutil.rmtree(B, ignore_errors=True)
    write_json(it.rd(n, "gate-result.json"), result)
    return 0


def cmd_gate(a):
    merge_reader_check()
    it = Item(a.item)
    n = a.round
    ci = read_json(it.p("clone.json"))
    if not (isinstance(ci, dict) and isinstance(ci.get("clone"), str) and os.path.isdir(ci["clone"])
            and under_clones(ci["clone"])):
        raise Refused("item %s has no clone: run gt_review_loop.py start %s first (a gate never runs on the base)"
                      % (it.name, it.name))
    check_plan(it, n)
    st = it.state()
    if st.get("closed"):
        raise Refused("item %s is %s" % (it.name, st["closed"]))
    if st.get("parked"):
        print(canonical({"item": it.name, "round": n, "verdict": "parked", "parked": st["parked"]}))
        return 1
    jd = it.rd(n, "jobs")
    bj = collect_job(jd, "build")                                    # 5.3: the build job first (not waited for)
    if bj["state"] in ("running", "rerun"):
        print(canonical({"item": it.name, "round": n, "verdict": "waiting", "job": "build"}))
        return QUEUED
    if bj["state"] == "lost_twice":
        park_item(it, "the build job was lost twice (13 R4): parked for the owner, no strike")
        print(canonical({"item": it.name, "round": n, "verdict": "parked", "why": "build job lost twice"}))
        return 1
    if not os.path.isfile(it.rd(n, "snapshot.json")):
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            cmd_snapshot(argparse.Namespace(item=it.name, round=n, force=False))
    snap = read_json(it.rd(n, "snapshot.json"))
    if snapshot_tree(it.tree, [])["hash"] != snap["hash"]:
        raise Refused("the tree changed since round %d's snapshot" % n)
    sg = scope_gates(read_json(it.rd(0, "snapshot.json")), snap, it.cfg["writes"], it.cfg.get("deletes", []),
                     it.derived)
    write_json(it.rd(n, "gates.d", "scope.json"), {"gates": sg})
    if collect_job(jd, "gate")["state"] == "none":
        spawn_job(jd, "gate", [sys.executable, "-I", "-B", os.path.abspath(__file__), "gate-run", it.name, "--round",
                               str(n)], a.wall, role="gate")
    g = wait_job(jd, "gate", a.wait)
    if g["state"] in ("running", "rerun"):
        print(canonical({"item": it.name, "round": n, "verdict": "waiting", "job": "gate"}))
        return QUEUED
    if g["state"] == "lost_twice":
        park_item(it, "the gate job was lost twice (13 R4): parked for the owner, no strike")
        print(canonical({"item": it.name, "round": n, "verdict": "parked", "why": "gate job lost twice"}))
        return 1
    if g["state"] == "timeout":
        kind = g.get("kind") or "unknown"
        if kind == "tests":                                          # a hanging test is the builder's (R4)
            write_json(it.rd(n, "gates.d", "timeout.json"), {"gates": {"gate:timeout:tests": "fail"}})
        else:
            park_item(it, "the gate job hit its wall cap in %s (infrastructure, not the builder's)" % safe_id(kind))
            print(canonical({"item": it.name, "round": n, "verdict": "parked", "why": "gate timeout in %s" % kind}))
            return 1
    gr = read_json(it.rd(n, "gate-result.json"))
    if g["state"] == "done" and not isinstance(gr, dict):
        why = "the gate job ended without a result (exit %s): parked for the owner, no strike" % g.get("rc")
        park_item(it, why)
        print(canonical({"item": it.name, "round": n, "verdict": "parked", "why": why}))
        return 1
    gr = gr if isinstance(gr, dict) else {}
    if gr.get("park"):
        park_item(it, gr["park"], kind=gr.get("parked") or "owner")
        print(canonical({"item": it.name, "round": n, "verdict": "parked", "parked": gr.get("parked"),
                         "why": gr["park"]}))
        return 1
    write_json(it.rd(n, "gate-collected.json"), {"at": time.time()})          # H2: decide may now read this gate
    gates, _t = merged_gates(it, n)
    bad = sorted(k for k, v in gates.items() if v == "fail")
    if bad:
        print(canonical({"item": it.name, "round": n, "verdict": "fail", "failing": bad}))
        return 1
    if not os.path.isfile(it.rd(n, "review-packet.json")):
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            cmd_packet(argparse.Namespace(item=it.name, round=n, narrow=False, full=False))
    pp = it.rd(n, "review-packet.json")
    print(canonical({"item": it.name, "round": n, "verdict": "pass",
                     "flaky": sorted(k for k, v in gates.items() if v == "flake"),
                     "packet_sha256": sha_file(pp) if os.path.isfile(pp) else None}))      # P7: each brief carries it
    return 0


def reviewed_changes(it, snap):
    """-> (changed or new paths, deleted paths, start snapshot) between the start snapshot and the REVIEWED round
    snapshot (never the live clone, H1); derived paths left out."""
    s0 = read_json(it.rd(0, "snapshot.json"))
    add, rm = [], []
    for p in sorted(set(s0["files"]) | set(snap["files"])):
        if s0["files"].get(p) == snap["files"].get(p) or (it.derived and matches(p, it.derived)):
            continue
        (add if p in snap["files"] else rm).append(p)
    return add, rm, s0




def queue_path():
    return os.path.join(review_root(), "merge-queue.jsonl")


def queue_read():
    try:
        return [x for x in read_lines(queue_path()) if isinstance(x, dict) and ITEM_RE.match(str(x.get("item")))]
    except Refused:
        return []


def queue_write(q):
    write_private(queue_path(), "".join(canonical(x) + "\n" for x in q))


def queue_prune(q):
    """13 R6: a head that is parked, failed (reopened), attended_only or dropped leaves the queue at once."""
    out = []
    for x in q:
        st = item_state_of(x["item"])
        if st is None or st.get("parked") or st.get("closed") != "clean" or st.get("merged"):
            continue
        out.append(x)
    return out


def clean_snapshot(it):
    """-> (round, snapshot) of the round whose decision closed the item clean, or (n, None)."""
    n = it.state().get("round") or 0
    return n, (read_json(it.rd(n, "snapshot.json")) if n else None)


def stage(it, wall):
    """Step 1: the clone must still be exactly the reviewed round's snapshot (H1). Under merge.lock record B0 over
    files.txt and clone the base (twice: the staging tree and its B0 copy); then overlay the REVIEWED content from
    the item's blobs (never a derived path), apply deletes and regenerate the derived files with the STAGED
    generator; then start the staging gate job. Any old result is removed first (H2b)."""
    cfg = it.cfg
    base = cfg["tree"]
    n, snap = clean_snapshot(it)
    if not snap:
        return {"park": "no reviewed round to merge (round %d has no snapshot)" % n}
    if snapshot_tree(it.tree, [])["hash"] != snap["hash"]:
        return {"park": "the clone changed after its clean round %d: an edit nobody reviewed never merges" % n}
    for f in ("stage-result.json", "gated.json"):
        try:
            os.unlink(it.p("merge", f))
        except OSError:
            pass
    with MergeLock():
        if os.path.isdir(journal_dir()):
            raise Busy("a merge journal is open")
        S = os.path.join(clones_root(), "staging-%s" % it.name)
        B = os.path.join(clones_root(), "b0-staging-%s" % it.name)
        clone_tree(base, S)
        clone_tree(base, B)                        # base B0 as it was: the guest takes tests and harness from it
        b0 = files_hash(B, files_list(B, kit_path(B, cfg)))
    add, rm, s0 = reviewed_changes(it, snap)
    writes, deletes = list(cfg["writes"]), list(cfg.get("deletes") or [])
    conflicts = []
    for p in add + rm:
        if p in add and not matches(p, writes):
            conflicts.append("%s is outside the item's writes" % p)
        elif p in rm and not matches(p, writes + deletes):
            conflicts.append("%s was deleted outside the item's writes and deletes" % p)
        elif path_hash(S, p) != s0["files"].get(p):
            conflicts.append("%s changed in the base since the clone" % p)
        elif p in add and (snap["files"][p].startswith("symlink:") or not os.path.isfile(it.p("blobs",
                                                                                            snap["files"][p]))):
            conflicts.append("%s has no reviewed blob (or is a symlink)" % p)
    if conflicts:
        shutil.rmtree(S, ignore_errors=True)
        shutil.rmtree(B, ignore_errors=True)
        return {"park": "staging conflict: " + "; ".join(conflicts[:5])}
    exec_dropped = []
    for p in add:
        dst = os.path.join(S, p)
        mode = (os.stat(dst).st_mode & 0o755) if os.path.isfile(dst) else 0o644
        src = os.path.join(it.tree, p)
        if mode == 0o644 and os.path.isfile(src) and os.stat(src).st_mode & 0o111:
            exec_dropped.append(p)                 # a new executable merges as 0644: the owner must see it
        copy_fsync(it.p("blobs", snap["files"][p]), dst, mode)
    for p in rm:
        if os.path.lexists(os.path.join(S, p)):
            os.unlink(os.path.join(S, p))
    skit = kit_path(S, cfg)                                         # the STAGED generator (N4)
    regen = []
    if skit:
        lst = write_list(os.path.join(it.p("merge"), "changed.txt"), add + rm)
        rc, doc, _o = run_kit(skit, ["regen", "--target", S, "--changed", lst], timeout=3600)
        if rc != 0:
            regen = ["gate:merge:regen:derived"]
    ms = {"phase": "gating", "b0": b0, "staging": S, "b0_tree": B, "changed": add + rm, "regen_fail": regen,
          "round": n, "snapshot": snap["hash"], "exec_bits_dropped": exec_dropped, "at": time.time()}
    write_json(it.p("merge.json"), ms)
    jd = it.p("merge", "jobs")
    for f in _glob.glob(os.path.join(jd, "stage.*")):
        os.unlink(f)
    spawn_job(jd, "stage", [sys.executable, "-I", "-B", os.path.abspath(__file__), "stage-run", it.name], wall,
              role="gate")
    return ms


def merge_failure_families(kinds):
    """Staging gate failures that strike the builder: every kind but hygiene (orphans and the real ~/.claude are
    infrastructure, never a merge strike)."""
    out = {}
    for kind, gs in kinds.items():
        if kind == "hygiene":
            continue
        for fam, v in gs.items():
            if v == "fail" and GATE_RE.match(fam):
                out["gate:merge:%s:%s" % (kind, fam.split(":", 2)[2])] = "fail"
    return out




def cmd_stage_run(a):
    """Step 2: gate the staging tree whole, as a job, in a throwaway clone of it, recording the {path: sha256} of
    exactly what was gated (gated.json, H2): tests of the changed paths, manifests in check mode (13 R3: only
    here), names, docs, secrets against the base baseline, hygiene; drone-built items in the guest."""
    it = Item(a.item)
    with item_flock(it.p("merge", "stage.lock")):
        return _stage_run(it)


def _stage_run(it):
    ms = read_json(it.p("merge.json"))
    jd = it.p("merge", "jobs")
    for f in ("stage-result.json", "gated.json"):
        try:
            os.unlink(it.p("merge", f))
        except OSError:
            pass
    home0 = home_digest()
    since = job_started_at(jd, "stage")
    S, B, cfg = ms["staging"], ms["b0_tree"], it.cfg
    kit = kit_path(S, cfg)
    bkit = kit_path(B, cfg)
    gt = os.path.join(clones_root(), "gate-staging-%s" % it.name)
    out_root = it.p("merge", "test-runs")
    shutil.rmtree(out_root, ignore_errors=True)
    os.makedirs(out_root, mode=0o700)
    res = {"failures": {f: "fail" for f in ms.get("regen_fail") or []}, "park": None, "parked": None}
    known = pycache_dirs_of_tree(B)
    clone_tree(S, gt)
    try:
        fl = files_list(gt, bkit)
        write_json(it.p("merge", "gated.json"), {"snapshot": ms.get("snapshot"), "b0": ms["b0"],
                                                 "files": {p: path_hash(gt, p) for p in fl}})
        bfl = files_list(B, bkit)
        changed = sorted(p for p in set(fl) | set(bfl) if path_hash(gt, p) != path_hash(B, p))
        lst = write_list(os.path.join(out_root, "changed.txt"), changed)
        n = it.state()["round"]
        drone = is_drone_built(it, n)
        kinds = {}
        if kit:                                    # M1: every static scan before any test can touch the tree
            progress(jd, "stage", "manifests")
            rc, doc, _o = run_kit(kit, ["manifests", "--tree", gt, "--changed", lst], timeout=3600)
            kinds["manifests"] = (doc or {}).get("gates") or {"gate:manifests:kit": "fail"}
        progress(jd, "stage", "names")             # the clone gate's order: names, secrets, docs
        kinds["names"], res["names_skipped"] = names_gates(it, gt, fl)
        if kit:
            progress(jd, "stage", "secrets")
            spark = kit_secrets(kit, gt, B)
            if spark and not res["park"]:
                res["park"], res["parked"] = spark, "owner"
            progress(jd, "stage", "docs")
            kinds["docs"], dpark = kit_docs(kit, gt, B, lst, sandboxed=drone)
            if dpark and not res["park"]:
                res["park"], res["parked"] = dpark, "attended_only"
        progress(jd, "stage", "tests")
        kinds["tests"], _info, park = run_tests_kind(it, n, gt, kit, changed, out_root, ms["b0"], base_tree=B,
                                                     job_tag="stage")
        if park and not res["park"]:
            res["park"], res["parked"] = park, "attended_only"
        progress(jd, "stage", "hygiene")
        kinds["hygiene"], res["killed"], home_changed = hygiene_gates([S, gt, B], home0, pycache=[(S, known)],
                                                                      since=since)
        res["hygiene"] = kinds["hygiene"]
        if home_changed and not res["park"]:
            res["park"] = "the real ~/.claude changed while the staging gate ran: parked for the owner, no strike"
            res["parked"] = "owner"
        res["failures"].update(merge_failure_families(kinds))
    finally:
        shutil.rmtree(gt, ignore_errors=True)
    write_json(it.p("merge", "stage-result.json"), res)
    return 0


def merge_failed(it, failures):
    """The base is untouched; the item reopens with merge:<file> findings (gate families, one strike each). A
    family that fails the staging gate three times parks the item: a clone gate cannot always see it."""
    st = it.state()
    strikes = dict(st.get("strikes") or {})
    counts = dict(st.get("merge_fails") or {})
    for fam in failures:
        strikes[fam] = strikes.get(fam, 0) + 1
        counts[fam] = counts.get(fam, 0) + 1
    retest = sorted({f.split(":", 3)[3] for f in failures if f.startswith("gate:merge:tests:")})
    at3 = sorted(f for f, c in counts.items() if c >= STRIKES_TO_ACT)
    why = "staging gate failed: %s" % ", ".join(sorted(failures)[:8])
    if at3:
        append_event(it, "merge-failed", why + "; %s failed the staging gate 3 times: parked for the owner"
                     % ", ".join(at3), closed=None, strikes=strikes, merge_fails=counts, merge_retest=retest,
                     parked="owner")
    else:
        append_event(it, "merge-failed", why + " (the base is untouched; next round fixes it)", closed=None,
                     strikes=strikes, merge_fails=counts, merge_retest=retest, context="resume")


def leave_queue(it, ms):
    with MergeLock():
        queue_write([x for x in queue_read() if x.get("item") != it.name])
    for k in ("staging", "b0_tree"):
        if isinstance(ms, dict) and isinstance(ms.get(k), str) and under_clones(ms[k]):
            shutil.rmtree(ms[k], ignore_errors=True)
    for f in ("gated.json", "stage-result.json"):
        try:
            os.unlink(it.p("merge", f))
        except OSError:
            pass
    write_json(it.p("merge.json"), {"phase": "none"})


def commit(it, ms):
    """Step 3, under merge.lock: files.txt membership and B0 recomputed (13 R6), any change re-stages. The journal
    is built only from the gated manifest (H2): paths of the item's writes and deletes plus derived paths, each
    blob checked against the manifest; the staging tree must still be exactly what was gated, and any difference
    from the base outside the item's paths refuses (the caller parks). Then blobs, fsync, journal.json renamed in
    last (the commit point), then the copies."""
    cfg = it.cfg
    base = cfg["tree"]
    gm = read_json(it.p("merge", "gated.json"))
    if not (isinstance(gm, dict) and isinstance(gm.get("files"), dict) and gm.get("snapshot") == ms.get("snapshot")
            and gm.get("b0") == ms.get("b0")):
        return "restage"
    with MergeLock():
        if os.path.isdir(journal_dir()):
            raise Busy("a merge journal is open")
        B = ms["b0_tree"]
        bkit = kit_path(B, cfg)
        fl = files_list(base, bkit)
        if files_hash(base, fl) != ms["b0"]:
            for k in ("staging", "b0_tree"):
                if ms.get(k) and under_clones(ms[k]):
                    shutil.rmtree(ms[k], ignore_errors=True)
            write_json(it.p("merge.json"), {"phase": "none", "restaged_from": ms["b0"]})
            append_line(it.p("merge", "restages.jsonl"), {"b0": ms["b0"], "at": time.time()})
            return "restage"
        S = ms["staging"]
        gfiles = gm["files"]
        moved = sorted(p for p in set(files_list(S, bkit)) | set(gfiles) if path_hash(S, p) != gfiles.get(p))
        if moved:
            raise Refused("the staging tree changed after it was gated: %s" % ", ".join(moved[:5]))
        snap = read_json(it.rd(ms.get("round") or 0, "snapshot.json")) or {}
        if not snap or snap.get("hash") != ms.get("snapshot"):
            raise Refused("the reviewed snapshot of round %s is missing or changed" % ms.get("round"))
        add, rm, _s0 = reviewed_changes(it, snap)
        lost = [p for p in add if p not in gfiles]
        if lost:
            raise Refused("the item writes path(s) outside files.txt, which would never reach the base: %s"
                          % ", ".join(lost[:5]))
        scope = list(cfg["writes"]) + list(cfg.get("deletes") or [])
        entries = []
        for p in sorted(set(fl) | set(gfiles)):
            hb = path_hash(base, p) if p in fl else None
            hg = gfiles.get(p)
            if hb == hg:
                continue
            derived = bool(it.derived and matches(p, it.derived))
            # an add or a modify must lie in `writes`; `deletes` only ever allows a delete
            if not (derived or matches(p, cfg["writes"]) or (hg is None and matches(p, scope))):
                raise Refused("the gated tree differs from the base outside the item's paths: %s" % p)
            if not derived and not ((hg is None and p in rm) or (hg is not None and p in add
                                                                 and hg == snap["files"].get(p))):
                # M2: what merges is what was reviewed, byte for byte; only derived files are regenerated
                raise Refused("%s is not what round %s reviewed (it changed between the overlay and the gate)"
                              % (p, ms.get("round")))
            if hg is None:
                entries.append({"path": p, "op": "delete"})
            elif hg.startswith("symlink:"):
                raise Refused("the staged tree changes symlink %s: not merged" % p)
            else:
                entries.append({"path": p, "op": "modify" if hb else "add", "sha256": hg})
        d = journal_dir()
        bd = os.path.join(d, "blobs")
        os.makedirs(bd, mode=0o700)
        for e in entries:
            if e["op"] != "delete":
                dst = os.path.join(bd, e["sha256"])
                if not os.path.exists(dst):
                    copy_fsync(os.path.join(S, e["path"]), dst)
                if sha_file(dst) != e["sha256"]:
                    shutil.rmtree(d, ignore_errors=True)
                    raise Refused("%s changed while it was journalled" % e["path"])
        fsync_dir(bd)
        j = {"v": V, "item": it.name, "base": base, "b0": ms["b0"], "entries": entries, "at": time.time(),
             "exec_bits_dropped": list(ms.get("exec_bits_dropped") or []),
             "remove": [x for x in (S, ms.get("b0_tree"), (read_json(it.p("clone.json"), {}) or {}).get("clone"))
                        if x]}
        tmp = os.path.join(d, ".journal.json.tmp")
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(canonical(j))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, os.path.join(d, "journal.json"))         # the commit point (N8a), before the first copy
        fsync_dir(d)
        return apply_journal_locked()["state"]


def cmd_merge(a):
    roll_forward()
    it = Item(a.item)
    with item_flock(it.p("merge.lock")):                     # M8: one merge of an item at a time
        return _merge(a, it)




def _merge(a, it):
    st = it.state()
    if st.get("merged"):
        print(canonical({"item": it.name, "verdict": "merged"}))
        return 0
    if st.get("closed") != "clean" or st.get("parked"):
        with MergeLock():
            queue_write(queue_prune(queue_read()))
        raise Refused("item %s is not clean (%s): it does not stage" % (it.name, st.get("parked") or st.get("closed")
                                                                         or "open"))
    if not isinstance(read_json(it.p("clone.json")), dict):
        raise Refused("item %s has no clone (start): nothing to stage" % it.name)
    with MergeLock():
        q = queue_prune(queue_read())
        if it.name not in [x["item"] for x in q]:
            q.append({"item": it.name, "at": time.time()})
        queue_write(q)
    if q[0]["item"] != it.name:
        print(canonical({"item": it.name, "verdict": "queued", "head": q[0]["item"],
                         "position": [x["item"] for x in q].index(it.name) + 1}))
        return QUEUED

    def parked(why, ms, kind="owner"):
        park_item(it, why, kind=kind)
        leave_queue(it, ms)
        print(canonical({"item": it.name, "verdict": "parked", "why": why}))
        return 0
    for _attempt in range(4):
        ms = read_json(it.p("merge.json"), {}) or {}
        if ms.get("phase") in (None, "none"):
            ms = stage(it, a.wall)
            if ms.get("park"):
                return parked(ms["park"], None)
        if ms.get("phase") == "gating":
            jd = it.p("merge", "jobs")
            g = wait_job(jd, "stage", a.wait)
            if g["state"] == "none":                      # a crash between merge.json and the spawn: stage again
                write_json(it.p("merge.json"), {"phase": "none"})
                continue
            if g["state"] in ("running", "rerun"):
                print(canonical({"item": it.name, "verdict": "waiting", "job": "stage"}))
                return QUEUED
            if g["state"] == "lost_twice" or (g["state"] == "timeout" and g.get("kind") != "tests"):
                return parked("the staging gate job was %s: parked for the owner (13 R4)" % (
                    "lost twice" if g["state"] == "lost_twice" else "past its wall cap in %s" % safe_id(g.get("kind"))),
                    ms)
            res = read_json(it.p("merge", "stage-result.json"))
            if g["state"] == "timeout":
                res = {"failures": {"gate:merge:timeout:tests": "fail"}}
            elif not isinstance(res, dict) or not isinstance(res.get("failures"), dict):
                return parked("the staging gate job ended without a result (exit %s): parked for the owner"
                              % g.get("rc"), ms)
            if res.get("park"):
                return parked(res["park"], ms, kind=res.get("parked") or "owner")
            if res.get("failures"):
                merge_failed(it, res["failures"])
                leave_queue(it, ms)
                print(canonical({"item": it.name, "verdict": "merge-failed", "failing": sorted(res["failures"])}))
                return 1
            ms["phase"] = "passed"
            write_json(it.p("merge.json"), ms)
        if ms.get("phase") == "passed":
            try:
                r = commit(it, ms)
            except Busy:
                raise
            except Refused as e:                          # M5: a refusal parks and leaves the queue (R6)
                return parked("the staging merge refused: %s" % e, ms)
            if r == "restage":
                write_json(it.p("merge.json"), {"phase": "none"})
                continue                                             # scripts only: stage again, gate again
            if r == "completed":
                out = {"item": it.name, "verdict": "merged"}
                if ms.get("exec_bits_dropped"):
                    out["exec_bits_dropped"] = ms["exec_bits_dropped"]
                    out["note"] = "new file(s) merged as 0644 without their exec bit: chmod them if they must run"
                print(canonical(out))
                return 0
            return parked("the merge journal is %s" % r, ms)
    print(canonical({"item": it.name, "verdict": "waiting", "why": "re-staged"}))
    return QUEUED


def cmd_journal(a):
    res = roll_forward()
    print(canonical(res))
    return 1 if res["state"] == "parked" else 0


def base_kit(tree, rel):
    rel = rel or DEFAULT_KIT
    if not safe_rel(rel):
        raise Refused("--kit is a path relative to the tree")
    k = os.path.join(os.path.abspath(tree), rel)
    if not os.path.isfile(k):
        raise Refused("no gate kit at %s" % k)
    return k


def base_b0(tree, kit):
    """L4: B0 of the live base, read as a base reader (merge.lock shared, no journal): a merge never changes the
    files while this is measured."""
    with merge_reader():
        return files_hash(tree, files_list(tree, kit))


def cmd_record_baseline(a):
    tree = os.path.abspath(a.tree)
    kit = base_kit(tree, a.kit)
    b0 = base_b0(tree, kit)
    out = baseline_path(b0)
    os.makedirs(os.path.dirname(out), mode=0o700, exist_ok=True)
    tmp = out + ".run"
    args = ["baseline", "--tree", tree, "--out", tmp] + (["--tests", os.path.abspath(a.tests)] if a.tests else [])
    rc, doc, _o = run_kit(kit, args, timeout=6 * 3600)
    try:
        if rc != 0 or not os.path.isfile(tmp):
            raise Refused("the baseline was not recorded (exit %s)" % rc)
        if base_b0(tree, kit) != b0:                 # L4: the base moved while the kit ran: nothing is recorded
            raise Refused("the base changed while the baseline ran (a merge landed): not recorded, run it again")
        os.replace(tmp, out)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    print(canonical({"b0": b0, "baseline": out}))
    return 0


def cmd_seatbelt_qualify(a):
    tree = os.path.abspath(a.tree)
    kit = base_kit(tree, a.kit)
    b0 = base_b0(tree, kit)
    out = seatbelt_path(b0)
    os.makedirs(os.path.dirname(out), mode=0o700, exist_ok=True)
    tmp = out + ".run"
    args = ["seatbelt-qualify", "--tree", tree, "--out", tmp] + (["--tests", os.path.abspath(a.tests)]
                                                                  if a.tests else [])
    rc, doc, _o = run_kit(kit, args, timeout=12 * 3600)
    rec = read_json(tmp)
    if not isinstance(rec, dict):
        raise Refused("seatbelt qualification did not run (exit %s)" % rc)
    if base_b0(tree, kit) != b0:                     # L4: the base moved while the qualification ran
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise Refused("the base changed while the seatbelt qualification ran (a merge landed): not recorded")
    write_json(out, {"v": 1, "b0": b0, "ran": True, "match": rec.get("match", []), "differ": rec.get("differ", []),
                     "at": time.time()})
    os.unlink(tmp)
    print(canonical({"b0": b0, "match": len(rec.get("match", [])), "differ": rec.get("differ", [])}))
    return 0 if not rec.get("differ") else 1


def p8_parser(sub):
    p = sub.add_parser("start", help="P8: claim writes/deletes and clone the base (exit 3: queued)")
    p.add_argument("item")
    p = sub.add_parser("claim", help="P8: an external claim for work done outside the loop")
    p.add_argument("--external", required=True)
    p.add_argument("--paths", nargs="+", required=True)
    p = sub.add_parser("release", help="P8: release an external claim (the lead)")
    p.add_argument("name")
    p.add_argument("--lead", action="store_true", help="the lead releases the claim (required)")
    p = sub.add_parser("gate", help="P8: collect the build job, snapshot + scope, then the gate job (exit 3: running)")
    p.add_argument("item")
    p.add_argument("--round", type=int, required=True)
    p.add_argument("--wait", type=float, default=GATE_WAIT, help="seconds to wait for the job (default 3300)")
    p.add_argument("--wall", type=int, default=GATE_WALL, help="the gate job's wall cap (default 4 h)")
    p = sub.add_parser("merge", help="P8: the staging merge of a clean item (exit 3: queued or running)")
    p.add_argument("item")
    p.add_argument("--wait", type=float, default=GATE_WAIT)
    p.add_argument("--wall", type=int, default=GATE_WALL)
    sub.add_parser("journal", help="P8: complete or discard a merge journal")
    p = sub.add_parser("hygiene", help="P8: kill and report ppid-1 leftovers under the trees")
    p.add_argument("--tree", action="append", required=True)
    p.add_argument("--since", type=float, help="kill only processes started at or after this epoch time")
    p.add_argument("--item", help="with --round: since that round's gate job started")
    p.add_argument("--round", type=int)
    for name in ("record-baseline", "seatbelt-qualify"):
        p = sub.add_parser(name, help="P8: %s for an unmodified base tree" % name)
        p.add_argument("--tree", required=True)
        p.add_argument("--kit", help="the gate kit, relative to the tree (default %s)" % DEFAULT_KIT)
        p.add_argument("--tests", help="a list of test files (default: every test file)")
    p = sub.add_parser("job-run")
    p.add_argument("--dir", required=True)
    p.add_argument("--name", required=True)
    p = sub.add_parser("gate-run")
    p.add_argument("item")
    p.add_argument("--round", type=int, required=True)
    p = sub.add_parser("stage-run")
    p.add_argument("item")


# ================================================================================================================
# P7 (design-27 D7 5.3, 5.4, 13 R4, R7, V1, V5): the review-loop starter's `work`, the farm job bodies, the tick's
# review-loop duty, `run-item` and its run lock, the parks report and its SessionStart line, the drift rule, and the
# window-gated drone stub. Generic, like P8; nothing here calls a model: farm engines are reached only through gt-farm's
# own scripts (gt_farm_agent.py run/apply, gt_farm_send.py send), found beside this module (module_script).
#
#   work     ITEM --round N --role build|review [--wall S]   start or reattach the round's farm jobs (build,
#            review-<name>, classify-<k>) with spawn_job, or hand the lead a task (lead_task: brief, model, effort);
#            a drone builder waits for D2's run window (waiting-window, no strike). Exit 0; the JSON says what.
#   tick     [--window ID]   the launchd tick's duty (RG's gt_tick calls it): roll a merge journal forward, drive the
#            staging merge of clean items, restart WAITING FARM items whose jobs ended (a detached run-item), report
#            parks in review/parks.json. It never starts a drone and never restarts an attended item. With --window
#            (D2's run_pump, PATH=/usr/bin:/bin): only drone items waiting for that open window are restarted.
#   run-item ITEM [--window ID]   the detached child the tick spawns: takes the item's run.lock (flock) and holds it
#            across its own child `gt_workflow.py run review-loop ITEM` (which has no lock of its own); a held lock
#            is exit 3. It records last-run.json (run id, status, the step it waits at).
#   status   --hook   one SessionStart line naming the parked items (parks.json) and other open owner requests:
#            the Mac fallback of P11 (D7 9) while D2's P9 is not built.
# V1: tick and run-item refuse an item whose last row carries another gt_review_loop.py sha256, and park it.
# ================================================================================================================

RUN_LOCK = "run.lock"
WINDOW_RE = re.compile(r"^[0-9a-f]{16}$")
BUILD_WALL = 3600
REVIEW_WALL = 1800
CLASSIFY_WALL = 600
FARM_FOLDERS = ("gt-farm", "golden-thread-farm")
LEAD_AGENT = "general-purpose"
CONTINUE_ACTIONS = ("next", "final", "recheck", "climb", "redesign", "malformed")
DIFF_CAP = 120000
JSON_BLOCK_RE = re.compile(r"(`{3,})json[ \t]*\n(.*?)\n\1", re.S)


def own_sha():
    return sha_file(os.path.abspath(__file__))


def scripts_record():
    return {"gt_review_loop.py": own_sha()}


def anchor_window_ok(window_id=None):
    """D2 3.3's interface, core `gt_anchor.window_ok(window_id=None) -> bool` (it only reads; a failed read is
    False), loaded from the core hooks folder: a regular file whose realpath lies inside it. Until D2 lands there is
    no gt_anchor.py, so there is no window and drone work waits (waiting-window, no strike)."""
    hooks = os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "hooks")
    p = os.path.join(hooks, "gt_anchor.py")
    try:
        if os.path.islink(p) or not os.path.isfile(p) or not contained(os.path.realpath(p), os.path.realpath(hooks)):
            return False
        mod = _load(os.path.realpath(p), "gt_anchor_for_review_loop")
        return mod.window_ok(window_id) is True
    except Exception:                                            # noqa: BLE001 -- unknown means no window
        return False


def window_waits(it, n):
    """A drone round with no build recorded that `work` found waiting for a run window: a wait, never a strike."""
    if os.path.isfile(it.rd(n, "waiting-window.json")) and not os.path.isfile(it.rd(n, "builder.json")):
        return ["waiting-window"]
    return []


def gate_uncollected(it, n):
    """H2: a job-driven round (a build or gate job record exists) whose gate `gate` has not collected: no snapshot
    and no packet were made yet, and a failed gate has not been through its park and timeout handling. Rounds
    fed by hand (no job records) are not touched."""
    jd = it.rd(n, "jobs")
    if not os.path.isdir(jd) or os.path.isfile(it.rd(n, "gate-collected.json")):
        return False
    return any(os.path.exists(os.path.join(jd, j + suf)) for j in ("build", "gate")
               for suf in (".spec.json", ".json", ".pending", ".done"))


def gate_only_round(it, n):
    """The gates failed, so the starter skipped the review (5.3 steps 5-6): the gate ran (gate-result.json), no
    packet was written and no review exists, and a gate family failed."""
    if os.path.isfile(it.rd(n, "review-packet.json")) or reviews_started(it, n) or \
            not os.path.isfile(it.rd(n, "gate-result.json")):
        return False
    gates, _t = merged_gates(it, n)
    return any(v == "fail" for v in gates.values())


def decide_current(a):
    """`decide ITEM --current`: the round in progress. -> an exit code when there is nothing to decide (verdict
    queued while the item has not started; parked or closed: the loop stops), else None with a.round set."""
    it = Item(a.item)
    if not os.path.isfile(it.p("clone.json")):
        print(canonical({"item": it.name, "round": None, "verdict": "queued", "exit": 0,
                         "why": "the item has not started (start is queued): no round to decide", "next": {}}))
        return 0
    st = it.state()
    n = st["round"] + 1
    if (st.get("parked") or st.get("closed")) and not os.path.isfile(it.rd(n, "plan.json")):
        v = st.get("parked") or st.get("closed")
        print(canonical({"item": it.name, "round": st["round"], "verdict": v, "exit": 0,
                         "why": "the item is %s" % v, "next": {}}))
        return 0
    if not os.path.isfile(it.rd(n, "plan.json")):
        raise Refused("round %d has no plan (gt_review_loop.py next %s)" % (n, it.name))
    a.round = n
    return None


def item_names():
    root = review_root()
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return []
    return [x for x in names if ITEM_RE.match(x) and ".." not in x and
            os.path.isfile(os.path.join(root, x, "inputs.sha256"))]


def current_plan(it):
    st = it.state()
    for k in (st["round"] + 1, st["round"]):
        if k >= 1:
            plan = read_json(it.rd(k, "plan.json"))
            if isinstance(plan, dict):
                return k, plan
    return None, None


def item_kind(it):
    """-> drone | attended | farm, from the round in progress: a drone builder; a Claude builder or validator, or a
    round whose lead task is open (lead.json), is the lead's; else a farm item. Before any plan: start_rung."""
    k, plan = current_plan(it)
    if plan is not None:
        b = plan.get("builder") or {}
        if b.get("kind") == "drone":
            return "drone"
        if b.get("kind") != "farm" or (plan.get("validator") or {}).get("kind") != "farm" or \
                os.path.isfile(it.rd(k, "lead.json")):
            return "attended"
        return "farm"
    rung = str(it.cfg.get("start_rung") or "")
    return "farm" if rung.startswith("farm:") and not it.cfg.get("security") else "attended"


def drift_problem(it):
    """V1: the hooks copy (run by D2's pump) and the module or dev copy can drift. -> why, when the item's last row
    that records a script sha names another gt_review_loop.py than this file, else None."""
    mine = own_sha()
    for r in reversed(it.rows):
        sc = r.get("scripts")
        if isinstance(sc, dict) and isinstance(sc.get("gt_review_loop.py"), str):
            if sc["gt_review_loop.py"] != mine:
                return ("the item's last row was written by another gt_review_loop.py (sha256 %s), this one is %s: "
                        "refused and parked for the owner (V1; install one copy, then answer)"
                        % (safe_id(sc["gt_review_loop.py"], 16), mine[:16]))
            return None
    return None


# -- work (5.3) ---------------------------------------------------------------------------------------------------

def job_argv(it, n, name):
    return [sys.executable, "-I", "-B", os.path.abspath(__file__), "work-run", it.name, "--round", str(n), "--job",
            name]


def ledger_keys():
    led = os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "usage", "savings.jsonl")
    try:
        return [r for r in read_lines(led) if isinstance(r, dict)]
    except Refused:
        return []


def round_diff(it, n):
    """The unified diff of every file the round touched (the previous snapshot to this one), from the item's blobs,
    capped: the material a farm reviewer reads (it cannot open the tree)."""
    snap = read_json(it.rd(n, "snapshot.json")) or {"files": {}}
    try:
        _k, prev = prior_snapshot(it, n)
    except Refused:
        prev = {"files": {}}
    out = []
    for rel in changed_since(prev, snap):
        texts = []
        for h in (prev["files"].get(rel), snap["files"].get(rel)):
            try:
                texts.append(open(it.p("blobs", h), encoding="utf-8", errors="replace").read().splitlines(True)
                             if h and not str(h).startswith("symlink:") else [])
            except OSError:
                texts.append([])
        out.extend(difflib.unified_diff(texts[0], texts[1], "a/" + rel, "b/" + rel))
    text = "".join(out)
    return text if len(text) <= DIFF_CAP else text[:DIFF_CAP] + "\n[... the diff is cut at %d characters ...]\n" % DIFF_CAP


def build_brief(it, n, plan, for_farm=False):
    cfg, b = it.cfg, plan["builder"]
    lines = ["Build round %d of review item %s, in the clone %s (rung %s, mode %s, context %s)."
             % (n, it.name, it.tree, plan["rung"], plan["mode"], b.get("context")),
             "Claims: %s." % ", ".join(cfg["claims"]),
             "Change only these paths (relative to the clone): %s%s." % (
                 ", ".join(cfg["writes"]), ("; delete only: " + ", ".join(cfg["deletes"])) if cfg.get("deletes") else "")]
    pk = plan.get("packet")
    if isinstance(pk, dict) and pk.get("families"):
        lines.append("The problem families %s struck three times: read the whole family and the ledger at %s, keep "
                     "what the earlier rungs got right, and do only the delta." % (", ".join(pk["families"]),
                                                                                 pk.get("ledger")))
    last = it.round_row(n - 1) if n > 1 else None
    if last:
        open_f = [x for x in last.get("finding_list") or [] if x.get("blocking")]
        if open_f:
            lines.append("Blocking findings of round %d: %s." % (n - 1, "; ".join(
                "%s at %s %s" % (x["gid"], x["anchor"]["file"], x["anchor"].get("symbol") or "") for x in open_f[:20])))
        bad = sorted(g for g, s in (last.get("gates") or {}).items() if s != "pass")
        if bad:
            lines.append("Failing gates of round %d: %s." % (n - 1, ", ".join(bad[:20])))
    if not for_farm:
        lines += ["Spawn the builder with the Agent tool (model %s, effort %s, %s context); it works only inside the "
                  "clone." % (b.get("model"), b.get("effort"), b.get("context")),
                  "Then write %s as JSON: {\"agent_id\": \"<the builder's agent id>\", \"session\": \"<its session "
                  "id>\", \"failing_first\": [\"<test file>::<test>\", ...], \"fixes\": {\"<finding id>\": [\"<test "
                  "file>::<test>\"]}} -- or {\"none\": true} when nothing was built -- and complete this step with that "
                  "same file." % it.rd(n, "builder.json")]
    return "\n".join(lines)


def review_brief(it, n, plan, packet, psha, missing):
    val = plan["validator"]
    lines = ["Review round %d of item %s. Review packet: %s, sha256 %s (panel %s; reviewers %s)."
             % (n, it.name, it.rd(n, "review-packet.json"), psha, packet.get("panel"), ", ".join(packet["reviewers"]))]
    if missing:
        lines += ["For each reviewer still missing (%s): spawn a FRESH reviewer with the Agent tool (model %s, effort %s) "
                  "whose first turn carries \"review packet sha256 %s\" and the packet path; it returns exactly "
                  "{findings, covered} in the shape of the packet's output field." % (
                      ", ".join(missing), val.get("model") or "the plan's validator", val.get("effort"), psha),
                  "Write each reply to %s and its bind file to %s: {\"kind\": \"agent\", \"agent_id\": \"<id>\", "
                  "\"session\": \"<session id>\"}." % (it.rd(n, "reviews", "<NAME>.json"),
                                                      it.rd(n, "reviews", "<NAME>.bind.json"))]
    lines += ["Then label every in-scope finding (gt_review_loop.py classify-packet %s --round %d lists them): write "
              "%s as {\"<finding id>\": {\"lead\": {\"family\": \"<listed id>|NEW\", \"repeat_of\": \"<listed finding "
              "id>|null\"}}}, keeping any classifier label already there." % (it.name, n, it.rd(n, "labels.json")),
              "Complete this step with a file holding {\"done\": true}."]
    return "\n".join(lines)


def lead_task(brief, model, effort, **extra):
    t = {"brief": brief, "model": model if model in TIER else "sonnet",
         "effort": effort if effort in EFFORTS else "high"}
    t.update(extra)
    return t


def collect_or_spawn(it, n, name, wall, out):
    jd = it.rd(n, "jobs")
    res = collect_job(jd, name)
    s = res["state"]
    if s == "none":
        spawn_job(jd, name, job_argv(it, n, name), wall, role=name)
        out["started"].append(name)
    elif s in ("running", "rerun"):
        out["running"].append(name)
    return res


def work_build(it, n, plan, out, wall):
    b = plan["builder"]
    out["kind"] = {"farm": "farm", "drone": "drone"}.get(b.get("kind"), "attended")
    if os.path.isfile(it.rd(n, "builder.json")):
        out["done"] = True
        return
    if plan.get("rereview") or it.state().get("final"):
        # M1: a re-review or the final full-panel round reviews the tree as it stands: nothing is built, and a
        # second farm run (and apply) on it would change what the earlier round reviewed
        write_json(it.rd(n, "builder.json"), {"none": True})
        out["done"] = True
        out["why"] = "nothing to build: this round only re-reviews"
        return
    if b.get("kind") == "drone":
        ok = anchor_window_ok(None)
        why = ("the window is open, but the drone pump (P10b) is not built: drone work waits, no strike" if ok
               else "no open run window (D2's window_ok): drone work waits, no strike")
        write_json(it.rd(n, "waiting-window.json"), {"why": why, "window_ok": ok, "at": time.time()})
        out.update(waiting="window", why=why)
        return
    if b.get("kind") != "farm":
        out["lead_task"] = lead_task(build_brief(it, n, plan), b.get("model"), b.get("effort"),
                                     builder_json=it.rd(n, "builder.json"))
        return
    if not it.cfg.get("build_test_command"):
        park_item(it, "item.json has no build_test_command, so a farm build cannot run its tests: parked for the "
                      "owner, no strike", locked=True)
        out["why"] = "parked: no build_test_command"
        return
    res = collect_or_spawn(it, n, "build", wall or BUILD_WALL, out)
    s = res["state"]
    if s == "done" and not os.path.isfile(it.rd(n, "builder.json")):
        why = "the farm build job ended without builder.json (exit %s): parked for the owner, no strike" % res.get("rc")
        park_item(it, why, locked=True)
        out["why"] = why
    elif s == "timeout":
        why = "the farm build job hit its wall cap (the engine, not the builder's code): parked for the owner"
        park_item(it, why, locked=True)
        out["why"] = why
    elif s == "lost_twice":
        why = "the farm build job was lost twice (13 R4): parked for the owner, no strike"
        park_item(it, why, locked=True)
        out["why"] = why


def label_needs(it, n):
    """-> [(finding id, why)] that decide would refuse for (4.2), from the round's reviews and labels.json; [] when a
    review is malformed (decide makes that round malformed, no strike) or nothing needs a label."""
    reviews = {}
    for name, data in load_reviews(it, n).items():
        try:
            reviews[name] = json.loads(data.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return []
    if not reviews:
        return []
    st = it.state()
    fams = Families([e for e in it.fam_events if e.get("round", 0) < n])
    deferred = [d for d in it.deferred() if isinstance(d.get("round"), int) and d["round"] < n]
    tree = FsTree(it.tree)
    findings, _cov, why = normalise_findings(reviews, n, it.cfg, tree, fams, st["prev_blocking"], deferred,
                                             it.cfg["security"])
    if why:
        return []
    todo = [f for f in findings if f["in_scope"] and not f["known_deferred"]]
    if not todo:
        return []
    labels = read_json(it.rd(n, "labels.json"), {}) or {}
    lr = label_round(it.name, n, todo, labels if isinstance(labels, dict) else {}, fams, st["prev_blocking"], tree,
                     trusted_now(st, it.shadow, it.shadow_sha), open_families(st, fams))
    return [(gid, w) for gid, w in lr["needs"]] if lr["needs"] else []


def classify_todo(it, n):
    """-> [(k, finding id, classifier packet)] for the in-scope findings, in a fixed order (job classify-<k>)."""
    reviews = {}
    for name, data in load_reviews(it, n).items():
        reviews[name] = json.loads(data.decode("utf-8"))
    st = it.state()
    fams = Families([e for e in it.fam_events if e.get("round", 0) < n])
    deferred = [d for d in it.deferred() if isinstance(d.get("round"), int) and d["round"] < n]
    findings, _c, why = normalise_findings(reviews, n, it.cfg, FsTree(it.tree), fams, st["prev_blocking"], deferred,
                                           it.cfg["security"])
    if why:
        return []
    todo = sorted((f for f in findings if f["in_scope"] and not f["known_deferred"]), key=lambda f: f["gid"])
    return [(k, f["gid"], classifier_packet(f, fams, open_families(st, fams))) for k, f in enumerate(todo)]


def merge_classifier_labels(it, n, todo):
    labels = read_json(it.rd(n, "labels.json"), {}) or {}
    labels = labels if isinstance(labels, dict) else {}
    keys = []
    for k, gid, _pk in todo:
        rec = read_json(it.rd(n, "classify", "%d.json" % k))
        if isinstance(rec, dict) and rec.get("gid") == gid and "label" in rec:
            labels.setdefault(gid, {})["classifier"] = rec["label"]
            if rec.get("key"):
                keys.append(rec["key"])
    write_json(it.rd(n, "labels.json"), labels)
    if keys and not os.path.isfile(it.rd(n, "classifier.json")):
        write_json(it.rd(n, "classifier.json"), {"farm_key": keys[0], "farm_keys": keys})      # L2: every key


def work_review(it, n, plan, out, wall):
    pp = it.rd(n, "review-packet.json")
    if not os.path.isfile(pp):
        out["why"] = "no review packet: the gate has not passed this round"
        return
    packet, psha = read_json(pp), sha_file(pp)
    out["packet_sha256"] = psha
    val = plan["validator"]
    out["kind"] = "farm" if val.get("kind") == "farm" else "attended"
    missing = [r for r in packet.get("reviewers") or [] if not os.path.isfile(it.rd(n, "reviews", r + ".json"))]
    if missing and val.get("kind") != "farm":
        out["lead_task"] = lead_task(review_brief(it, n, plan, packet, psha, missing), val.get("model"),
                                     val.get("effort"), packet_sha256=psha, reviewers=missing)
        return
    for r in missing:
        collect_or_spawn(it, n, "review-" + r, wall or REVIEW_WALL, out)
    if missing:
        return                     # a done job without a review is a missing reviewer: decide makes it malformed
    needs = label_needs(it, n)
    if not needs:
        return
    cl = plan.get("classifier") or {}
    trusted = trusted_now(it.state(), it.shadow, it.shadow_sha)
    if cl.get("kind") == "farm" and trusted:
        todo = classify_todo(it, n)
        labels = read_json(it.rd(n, "labels.json"), {}) or {}
        for k, gid, _pk in todo:
            if "classifier" not in (labels.get(gid) or {}):
                collect_or_spawn(it, n, "classify-%d" % k, CLASSIFY_WALL, out)
        if out["started"] or out["running"]:
            return
        merge_classifier_labels(it, n, todo)
        needs = label_needs(it, n)
        if not needs:
            return
    write_json(it.rd(n, "lead.json"), {"why": "labels", "needs": [g for g, _w in needs], "at": time.time()})
    out["lead_task"] = lead_task(review_brief(it, n, plan, packet, psha, []), cl.get("model") or "haiku", "high",
                                 packet_sha256=psha, needs=[{"finding": g, "why": w} for g, w in needs])


def cmd_work(a):
    it = Item(a.item)
    n = a.round
    out = {"item": it.name, "round": n, "role": a.role, "started": [], "running": []}
    with ItemLock(it.dir):
        it = Item(a.item)
        plan = check_plan(it, n)
        st = it.state()
        out["builder"] = plan["builder"].get("kind")
        if st.get("closed") or st.get("parked"):
            out.update(kind="stopped", why="the item is %s" % (st.get("closed") or "parked (%s)" % st["parked"]))
        elif it.round_row(n):
            out.update(kind="decided", why="round %d is decided" % n)
        elif a.role == "build":
            work_build(it, n, plan, out, a.wall)
            out["gate"] = "hold" if out.get("waiting") else "go"     # the starter gates only a round not waiting
        else:
            work_review(it, n, plan, out, a.wall)
    print(canonical(out))
    return 0


# -- the farm job bodies (spawned by `work`, run detached by job-run) ---------------------------------------------

def farm_script(name):
    p = module_script(name, FARM_FOLDERS)
    if not p:
        raise Refused("%s (gt-farm) is not on this machine" % name)
    return p


def last_json(stdout):
    for line in reversed([l for l in (stdout or "").splitlines() if l.strip()]):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        return d if isinstance(d, dict) else None
    try:
        d = json.loads(stdout or "")
        return d if isinstance(d, dict) else None
    except ValueError:
        return None


def farm_send(it, n, packet_path, engine, out_path, timeout):
    """gt_farm_send.py send, fixed argv. -> (ledger key or None, the result file's text)."""
    send = farm_script("gt_farm_send.py")
    try:
        p = subprocess.run([sys.executable, "-I", "-B", send, "send", packet_path, "--service", engine, "--out",
                            out_path, "--json"], capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL, cwd="/")
    except (OSError, subprocess.TimeoutExpired):
        return None, ""
    doc = last_json(p.stdout) or {}
    key = (doc.get("ledger") or {}).get("key") if isinstance(doc.get("ledger"), dict) else None
    try:
        text = open(out_path, encoding="utf-8", errors="replace").read()
    except OSError:
        text = ""
    return key, text


def json_block(text):
    m = JSON_BLOCK_RE.search(text or "")
    return m.group(2).strip() if m else None


def job_ledger_key(res):
    """L2: the ledger key the build job's own result names ({"ledger": {"key": ...}} or "ledger_key"), else None."""
    if not isinstance(res, dict):
        return None
    k = (res.get("ledger") or {}).get("key") if isinstance(res.get("ledger"), dict) else res.get("ledger_key")
    return k if isinstance(k, str) and k else None


def farm_build(it, n, plan):
    agent = farm_script("gt_farm_agent.py")
    engine = plan["builder"]["engine"]
    jd = it.rd(n, "farm")             # never jobs/: its *.json are job records
    task, patch = os.path.join(jd, "build-task.md"), os.path.join(jd, "build.patch")
    write_private(task, build_brief(it, n, plan, for_farm=True) + "\n")
    before = {r.get("key") for r in ledger_keys()}
    snap_before = snapshot_tree(it.tree, [])["hash"]
    argv = [sys.executable, "-I", "-B", agent, "run", "--engine", engine, "--repo", it.tree, "--task-file", task,
            "--test-command", str(it.cfg["build_test_command"]), "--patch-out", patch, "--json"]
    for g in it.cfg["writes"]:
        argv += ["--allow", g]
    res = {"status": "failed"}
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=BUILD_WALL, stdin=subprocess.DEVNULL, cwd="/")
        res = last_json(p.stdout) or {"status": "failed", "rc": p.returncode}
    except (OSError, subprocess.TimeoutExpired):
        res = {"status": "failed", "why": "the farm agent did not finish"}
    if res.get("status") == "accepted" and os.path.isfile(patch):
        subprocess.run([sys.executable, "-I", "-B", agent, "apply", "--repo", it.tree, "--patch", patch, "--yes-apply"],
                       capture_output=True, text=True, timeout=600, stdin=subprocess.DEVNULL, cwd="/")
    key = job_ledger_key(res)
    if key is None:
        # no key in the job's own result: take the new ledger line only when it is the only candidate. Two items
        # on one engine write lines in the same window, and guessing would bind one item's cost to the other.
        new = [r.get("key") for r in ledger_keys() if r.get("key") not in before
               and r.get("service") == engine and r.get("mechanism") == "farm"]
        key = new[0] if len(new) == 1 else None
    if key:
        write_json(it.rd(n, "builder.json"), {"farm_key": key})
    elif snapshot_tree(it.tree, [])["hash"] == snap_before:
        write_json(it.rd(n, "builder.json"), {"none": True})
    write_json(os.path.join(jd, "build-result.json"), {"status": safe_id(res.get("status"), 40), "key": key})
    return 0


def farm_review(it, n, plan, name):
    if not REVIEW_NAME_RE.match(name):
        raise Refused("a reviewer name is lowercase letters, digits, - and _")
    pp = it.rd(n, "review-packet.json")
    psha = sha_file(pp)
    jd = it.rd(n, "farm")             # never jobs/: its *.json are job records
    pk = os.path.join(jd, "review-%s-%s.md" % (psha[:16], name))
    diff = round_diff(it, n)
    fd = fence(diff)
    ptxt = open(pp, encoding="utf-8").read().strip()
    body = ["### TASK",
            "You are reviewer %s of round %d of review item %s. Review packet sha256 %s. Review the change below "
            "against the claims, rules, accepted gaps and deferred lows in the packet; report only real problems, "
            "and cover every claim id." % (name, n, it.name, psha),
            "", "### INPUTS", "The review packet:", fence(ptxt) + "json", ptxt, fence(ptxt), "",
            "The change (unified diff, previous snapshot to this round's):", fd + "diff", diff, fd, "",
            "### RETURN CONTRACT",
            "CODE: one ```json fenced block holding exactly {\"findings\": [...], \"covered\": [...]} in the shape of "
            "the packet's \"output\" field, and nothing else."]
    write_private(pk, "\n".join(body) + "\n")
    key, text = farm_send(it, n, pk, plan["validator"]["engine"], os.path.join(jd, "review-%s.result.md" % name),
                          REVIEW_WALL)
    block = json_block(text)
    if not key or block is None:
        write_json(os.path.join(jd, "review-%s.result.json" % name), {"error": "no ledger key or no json block"})
        return 1
    rd = it.rd(n, "reviews")
    os.makedirs(rd, mode=0o700, exist_ok=True)
    write_private(os.path.join(rd, name + ".bind.json"), canonical({"kind": "farm", "key": key}) + "\n")
    write_private(os.path.join(rd, name + ".json"), block + "\n")
    return 0


def farm_classify(it, n, plan, k):
    todo = classify_todo(it, n)
    hit = next((t for t in todo if t[0] == k), None)
    if hit is None:
        raise Refused("no finding %d to classify in round %d" % (k, n))
    _k, gid, packet = hit
    jd = it.rd(n, "farm")             # never jobs/: its *.json are job records
    pk = os.path.join(jd, "classify-%d.md" % k)
    write_private(pk, "\n".join(["### TASK", "Label one review finding with a problem family. Output ONLY the label.",
                                 "", "### INPUTS", "```json", json.dumps(packet, indent=2, sort_keys=True), "```", "",
                                 "### RETURN CONTRACT",
                                 "CODE: one ```json fenced block holding exactly {\"family\": \"<listed family id>|NEW\","
                                 " \"repeat_of\": \"<listed finding id>\" or null}, and nothing else."]) + "\n")
    key, text = farm_send(it, n, pk, plan["classifier"]["engine"], os.path.join(jd, "classify-%d.result.md" % k),
                          CLASSIFY_WALL)
    block = json_block(text)
    label = block
    if block is not None:
        try:
            label = json.loads(block)
        except ValueError:
            label = block[:400]
    write_json(it.rd(n, "classify", "%d.json" % k), {"gid": gid, "label": label, "key": key})
    return 0


def cmd_work_run(a):
    it = Item(a.item)
    plan = check_plan(it, a.round)
    if a.job == "build":
        return farm_build(it, a.round, plan)
    if a.job.startswith("review-"):
        return farm_review(it, a.round, plan, a.job[len("review-"):])
    if a.job.startswith("classify-") and a.job[len("classify-"):].isdigit():
        return farm_classify(it, a.round, plan, int(a.job[len("classify-"):]))
    raise Refused("work-run: a job is build, review-<name> or classify-<k>")


# -- the tick's duty, run-item, parks (5.3, 13 R7, N1, N2) ---------------------------------------------------------

def run_lock_held(it):
    fd = os.open(it.p(RUN_LOCK), os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
    try:
        import fcntl
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def spawn_run_item(it, window=None):
    """A detached run-item in its own session; the tick returns at once (N2)."""
    if run_lock_held(it):
        return False
    log = open(it.p("run-item.log"), "ab")
    try:
        subprocess.Popen([sys.executable, "-I", "-B", os.path.abspath(__file__), "run-item", it.name]
                         + (["--window", window] if window else []), stdin=subprocess.DEVNULL, stdout=log,
                         stderr=subprocess.STDOUT, cwd="/", start_new_session=True, close_fds=True)
    finally:
        log.close()
    return True


def needs_restart(it):
    """A farm item the tick restarts: not running (run.lock free), its last run not waiting at a checkpoint or
    failed on this same ledger head, and either a wait whose jobs all ended (collected here: wall caps, one re-run of
    a lost job), a round or event the loop continues from, or an item that has not started and is not queued."""
    st = it.state()
    if st.get("parked") or st.get("closed"):
        return False
    lr = read_json(it.p("last-run.json")) or {}
    head = it.rows[-1]["hash"] if it.rows else None
    # L6: a run that ended at the loop's own exhausted card ran its eight rounds and nothing else stopped it; an
    # unattended run goes on until clean (O11). A park, a budget, a strike limit or a wait still stop it, by state.
    if lr.get("status") in ("waiting", "needs-attention", "failed", "stopped") and lr.get("head") == head \
            and lr.get("waiting_at") != "round_exhausted":
        return False
    if not os.path.isfile(it.p("clone.json")):
        locks = read_locks()
        return not needs_waiting(it, locks) and not claim_conflicts(it.name, it.keep_globs(), it.derived, locks)
    rows = it.native_rows()
    if not rows:
        return False
    last, n = rows[-1], st["round"] + 1
    if last["kind"] == "wait":
        if last.get("round") != n or it.round_row(n) or window_waits(it, n):
            return False
        with ItemLock(it.dir):
            return not jobs_running(it, n, act=True)
    if last["kind"] == "round":
        return last["decision"]["action"] in CONTINUE_ACTIONS
    if last["kind"] in ("event", "answer"):
        return not st.get("parked") and not st.get("closed")
    return False


def drive_merge(it):
    """6.2: the tick drives the staging merge of a clean item as a detached `merge ITEM --wait 0` job, collected
    and started again each tick until the item is merged, parked or reopened. P7 C2: only a lost or timed-out job or
    an exit of 2 or more counts as a failure (two park); exit 1 is a merge that failed and reopened the item, a normal
    outcome; a result is collected without spawning again in the same call (a respawn would hit the reopened item,
    exit 2, and park it the next time it is clean), except exit 3, the queued merge, which goes again."""
    jd = it.p("merge", "drive")
    res = collect_job(jd, "merge")
    if res["state"] in ("running", "rerun"):
        return True

    if res["state"] == "none":
        for f in _glob.glob(os.path.join(jd, "merge.*")):
            try:
                os.unlink(f)
            except OSError:
                pass
        spawn_job(jd, "merge", [sys.executable, "-I", "-B", os.path.abspath(__file__), "merge", it.name, "--wait", "0"],
                  GATE_WALL, role="merge")
        return True

    fp = os.path.join(jd, "failures.json")
    fails = int((read_json(fp) or {}).get("n") or 0)

    is_failure = res["state"] in ("timeout", "lost_twice") or (
        res["state"] == "done" and res.get("rc") not in (0, 1, QUEUED))

    if is_failure:
        fails += 1
        write_json(fp, {"n": fails, "last": safe_id(res.get("rc") if res["state"] == "done" else res["state"], 40)})
        if fails >= 2:
            clear_merge_drive(it)           # P7 round 3: the owner's `answer --continue` must find no exit-2 record
            park_item(it, "the staging merge job failed twice (%s): parked for the owner, no strike" % (
                "exit %s" % res.get("rc") if res["state"] == "done" else res["state"]))
            return False
    elif res["state"] == "done":
        write_json(fp, {"n": 0})

    for f in _glob.glob(os.path.join(jd, "merge.*")):
        try:
            os.unlink(f)
        except OSError:
            pass

    if res["state"] == "done" and res.get("rc") == QUEUED:
        spawn_job(jd, "merge", [sys.executable, "-I", "-B", os.path.abspath(__file__), "merge", it.name, "--wait", "0"],
                  GATE_WALL, role="merge")

    return True


def reset_merge_failures(it):
    """The staging merge's failure count starts again once the item is open: a reopened item's next merge is new."""
    fp = os.path.join(it.p("merge", "drive"), "failures.json")
    try:
        os.remove(fp)
    except OSError:
        pass


def clear_merge_drive(it):
    """Forget the driven merge job's records and its failure count (a park: the answered item's merge is new)."""
    jd = it.p("merge", "drive")
    for f in _glob.glob(os.path.join(jd, "merge.*")):
        try:
            os.unlink(f)
        except OSError:
            pass
    reset_merge_failures(it)


def rerecord_for_drone(it, out):
    """Baselines and seatbelt records are keyed by B0, so every merge invalidates them: for a drone item the tick
    records them again for the current base, as detached jobs."""
    base = it.cfg["tree"]
    kit = kit_path(base, it.cfg)
    if not kit:
        return
    try:
        b0 = files_hash(base, files_list(base, kit))
    except Refused:
        return
    jd = os.path.join(review_root(), "rerecord")
    for kind, path in (("record-baseline", baseline_path(b0)), ("seatbelt-qualify", seatbelt_path(b0))):
        if os.path.isfile(path):
            continue
        res = collect_job(jd, kind)
        if res["state"] in ("running", "rerun"):
            continue
        for f in _glob.glob(os.path.join(jd, kind + ".*")):
            try:
                os.unlink(f)
            except OSError:
                pass
        spawn_job(jd, kind, [sys.executable, "-I", "-B", os.path.abspath(__file__), kind, "--tree", base, "--kit",
                             it.cfg["gates"]], 12 * 3600, role=kind)
        out["baselines"].append("%s:%s" % (it.name, kind))


def park_record(it, st, lr, why=None):
    w = (lr or {}).get("waiting_at")
    run_state = (lr or {}).get("status")
    return {"parked": (st.get("parked") if st else None) or ("run-%s" % run_state if run_state else None),
            "waiting_at": w,
            "run": (lr or {}).get("run"), "why": safe_id(why or (it.native_rows()[-1]["decision"]["why"]
                                                                  if it and it.native_rows() and st and st.get("parked")
                                                                  else ("the run waits at %s" % w if w else "")), 200),
            "at": time.time()}


def cmd_tick(a):
    if a.window is not None:
        if not WINDOW_RE.match(a.window):
            raise Refused("--window is a 16-hex run window id")
        return tick_window(a.window)
    out = {"journal": None, "restarted": [], "merging": [], "parked": [], "attended": [], "window_waiting": [],
           "refused": [], "baselines": []}
    try:
        out["journal"] = roll_forward()["state"]
    except Busy:
        out["journal"] = "busy"
    parks = {}
    try:
        for name in item_names():
            try:
                tick_item(name, out, parks)
            except (Refused, OSError, ValueError) as e:        # M7: one item's trouble (a lock timeout, a bad file)
                parks[name] = {"parked": "unreadable", "waiting_at": None,  # never stops the others or parks.json
                               "why": safe_id("%s: %s" % (type(e).__name__, e), 200), "at": time.time()}
                out["refused"].append(name)
    finally:
        write_json(os.path.join(review_root(), "parks.json"), {"v": V, "at": time.time(), "items": parks})
    parked = []                                         # P11: the owner request of each item parked now
    for name in sorted(parks):
        try:
            it = Item(name)
            st = it.state()
        except Exception:                                        # noqa: BLE001 -- reported in parks.json already
            continue
        if st.get("parked"):
            parked.append((it, st))
    sync_park_requests(parked, out)
    print(canonical(out))
    return 0


def tick_item(name, out, parks):
    try:
        it = Item(name)
    except Refused as e:
        parks[name] = {"parked": "unreadable", "waiting_at": None, "why": safe_id(str(e), 200), "at": time.time()}
        out["refused"].append(name)
        return
    st = it.state()
    if st.get("closed") == "dropped" or st.get("merged"):
        return                                  # L1: a finished item is not checked for drift, not parked
    drift = drift_problem(it)
    if drift:
        park_item(it, drift)
        parks[name] = park_record(it, it.state(), None, drift)
        out["refused"].append(name)
        return
    st = it.state()
    lr = read_json(it.p("last-run.json")) or {}
    if st.get("parked") or lr.get("status") in ("waiting", "needs-attention", "failed", "stopped"):
        if st.get("parked") or lr.get("head") == (it.rows[-1]["hash"] if it.rows else None):
            parks[name] = park_record(it, st, lr)
    if st.get("parked"):
        out["parked"].append(name)
        return
    if st.get("closed") == "clean":
        if drive_merge(it):
            out["merging"].append(name)
        return
    reset_merge_failures(it)                                # P7 C2: a reopened item's merge failures start afresh
    kind = item_kind(it)
    if kind == "drone":                                     # N1: the launchd tick never starts a drone
        if window_waits(it, st["round"] + 1):
            out["window_waiting"].append(name)
        rerecord_for_drone(it, out)
        return
    if kind == "attended":                                  # 13 R7: attended items wait for the lead
        out["attended"].append(name)
        return
    if needs_restart(it) and spawn_run_item(it):
        out["restarted"].append(name)


TICK_WINDOW_BUDGET_S = 45       # D2 kills the pump's tick after 120 s; one more item may wait 60 s for its ItemLock


def window_item(name, window_id):
    """One drone item of tick_window: -> True when its run was started. A drifted item is parked (L1)."""
    try:
        it = Item(name)
    except Refused:
        return False
    st = it.state()
    if st.get("parked") or st.get("closed") or item_kind(it) != "drone":
        return False
    drift = drift_problem(it)
    if drift:
        park_item(it, drift)                    # L1: a drifted item is parked and reported, not skipped silently
        return False
    rows = it.native_rows()
    n = st["round"] + 1
    ww = read_json(it.rd(n, "waiting-window.json")) or {}
    if ww.get("window_ok") is True:
        return False                            # M2: `work` already found the window open and the pump (P10b) absent
    return bool(rows and rows[-1]["kind"] == "wait" and window_waits(it, n) and spawn_run_item(it, window_id))


def tick_window(window_id):
    """D2's run_pump calls this under PATH=/usr/bin:/bin with a fixed environment and kills it after 120 s: it only
    spawns detached runs (sys.executable, absolute paths) of drone items waiting for this open window. One item's
    trouble (an ItemLock timeout, a bad file) never stops the others, and the loop ends at TICK_WINDOW_BUDGET_S,
    naming the items it left for the next call."""
    if not anchor_window_ok(window_id):
        print(canonical({"window": "closed", "restarted": []}))
        return 0
    restarted, refused, deferred = [], [], []
    t0 = time.monotonic()
    names = item_names()
    for i, name in enumerate(names):
        if time.monotonic() - t0 > TICK_WINDOW_BUDGET_S:
            deferred = names[i:]
            break
        try:
            if window_item(name, window_id):
                restarted.append(name)
        except (Refused, OSError, ValueError):
            refused.append(name)
    out = {"window": "open", "restarted": restarted}
    if refused:
        out["refused"] = refused
    if deferred:
        out["deferred"] = deferred
    print(canonical(out))
    return 0


def starter_path():
    """L5: the review-loop starter file an unattended run uses, found like a sibling module: beside this copy of the
    module (a checkout or the sealed market), else in the sealed market; never in the hooks folder's templates, in
    another market, or under $HOME, and never a workflow of the owner's that happens to be called review-loop."""
    here = os.path.join(os.path.dirname(HERE), "templates", "workflows", "review-loop.json")
    if not in_hooks_folder() and os.path.isfile(here):
        return here
    cached = _glob.glob(os.path.join(sealed_market(), "gt-workflow", "*", "templates", "workflows", "review-loop.json"))
    return sorted(cached, key=gtw()._version_key)[-1] if cached else None


def cmd_run_item(a):
    if a.window is not None and not WINDOW_RE.match(a.window):
        raise Refused("--window is a 16-hex run window id")
    it = Item(a.item)
    import fcntl
    fd = os.open(it.p(RUN_LOCK), os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print(canonical({"item": it.name, "skipped": "run.lock is held by another run of this item"}))
            return QUEUED
        it = Item(a.item)
        drift = drift_problem(it)
        if drift:
            park_item(it, drift)
            print(canonical({"item": it.name, "refused": drift}))
            return 1
        st = it.state()
        if st.get("parked") or st.get("closed"):
            print(canonical({"item": it.name, "skipped": "the item is %s" % (st.get("parked") or st.get("closed"))}))
            return 0
        kind = item_kind(it)
        if kind == "drone" and not (a.window and anchor_window_ok(a.window)):
            print(canonical({"item": it.name, "skipped": "a drone item runs only inside an open run window (N1)"}))
            return 0
        if kind == "farm" and not needs_restart(it):         # L5: the tick's test, again under the run lock
            print(canonical({"item": it.name, "skipped": "nothing to restart: the item changed since it was chosen"}))
            return 0
        starter = starter_path()
        if starter is None:
            print(canonical({"item": it.name, "refused": "the review-loop starter is not where the installer put it"}))
            return 1
        gtwp = os.path.join(HERE, "gt_workflow.py")
        append_line(it.p("runs.jsonl"), {"at": time.time(), "pid": os.getpid(), "window": a.window, "kind": kind})
        try:
            env = dict(os.environ, GT_REVIEW_RUN_LOCK_HELD=it.p(RUN_LOCK))
            p = subprocess.run([sys.executable, "-I", "-B", gtwp, "run", "review-loop", it.name, "--json",
                                "--starter-file", starter],
                               capture_output=True, text=True, stdin=subprocess.DEVNULL, cwd="/", env=env)
            rc, doc = p.returncode, last_json(p.stdout) or {}
        except OSError:
            rc, doc = 127, {}
        cur = Item(a.item)
        step = str((doc.get("waiting") or {}).get("step") or "") or None
        rec = {"run": doc.get("run"), "status": doc.get("status") or "failed", "exit": rc,
               "waiting_at": safe_id(step, 60) if step else None, "window": a.window, "at": time.time(),
               "head": cur.rows[-1]["hash"] if cur.rows else None}
        write_json(it.p("last-run.json"), rec)
        print(canonical(dict(rec, item=it.name)))
        return 0
    finally:
        os.close(fd)


# -- P11 (D7 9): the owner request of a parked item -------------------------------------------------------------
# The tick raises one request per parked item (gt_owner_request.py, gate `park`), bound to the item's ledger head and
# its choices, and withdraws it once the item is no longer parked. The request is what waits, never an answer: the
# answer is `answer ITEM ...` at the owner's terminal (the Mac fallback, announced by `status --hook`), or, once D2's
# P9 exists, `answer ITEM ... --answer-proof FILE`, which recomputes the same bind from the item, not from the record.

PARK_CHOICES = {"budget": ["drop"]}        # a budget park goes on only with a new budget, given at the Mac
DEFAULT_PARK_CHOICES = ["continue", "redesign", "drop"]


def owner_requests():
    """gt_owner_request.py from beside this file only (a regular file, never a link), or None."""
    p = os.path.join(HERE, "gt_owner_request.py")
    if os.path.islink(p) or not os.path.isfile(p):
        return None
    return _load(p, "gt_owner_request_for_review_loop")


def park_request_id(name):
    return "park:%s" % name


def park_request(it, st):
    """-> (request_id, card) of a parked item, from the item's own state: card = {bind: {item, parked kind, ledger
    head}, choices, message}, all three hashed (gt_owner_request.card_hash), so the card's text is approved too."""
    kind = st.get("parked")
    choices = list(PARK_CHOICES.get(kind, DEFAULT_PARK_CHOICES))
    return park_request_id(it.name), {
        "bind": {"item": it.name, "parked": kind, "ledger_head": it.rows[-1]["hash"] if it.rows else GENESIS},
        "choices": choices,
        "message": "Review item %s is parked (%s): answer it with gt_review_loop.py answer %s" % (
            it.name, hook_word(kind), it.name)}


def sync_park_requests(parked, out):
    """The tick's P11 duty: a request for each parked item (raised or refreshed), none for any other. Never fails the
    tick: trouble is one word in its output."""
    try:
        orq = owner_requests()
        if orq is None:
            out["owner_requests"] = "unavailable"
            return
        raised = []
        for it, st in parked:
            rid, card = park_request(it, st)
            try:
                orq.ask("park", rid, card["bind"], card["choices"], card["message"])
                raised.append(rid)
            except orq.Refused:
                pass                                    # one item's bad state never stops the others
        for rec in orq.open_requests(include_stale=True):
            if rec["gate"] == "park" and rec["request_id"] not in raised:
                orq.withdraw(rec["request_id"])
        out["owner_requests"] = raised
    except Exception as e:                                       # noqa: BLE001 -- the tick never dies for a request
        out["owner_requests"] = "error: %s" % safe_id("%s: %s" % (type(e).__name__, e), 120)


def hook_word(value, limit=40):
    return re.sub(r"[^A-Za-z0-9_.:-]", "", str(value if value is not None else ""))[:limit] or "?"


def status_hook():
    """The SessionStart line (5.3; P11's Mac fallback): the items parked or waiting at a card, from parks.json, and
    the count of other open owner requests, in one line of safe words. Never fails, prints nothing when nothing waits."""
    try:
        import select
        if not sys.stdin.isatty() and select.select([sys.stdin], [], [], 0)[0]:
            sys.stdin.read()
    except Exception:                                            # noqa: BLE001
        pass
    try:
        d = read_json(os.path.join(review_root(), "parks.json"))
        items = d.get("items") if isinstance(d, dict) else None
        items = items if isinstance(items, dict) else {}
        others = []                                     # P11: owner requests of other gates (a release stage, ...)
        try:
            orq = owner_requests()
            others = [r for r in (orq.open_requests() if orq else []) if r["gate"] != "park"]
        except Exception:                                        # noqa: BLE001 -- the line still names the parks
            others = []
        if not items and not others:
            return 0
        text = ""
        if items:
            parts = []
            for name, rec in sorted(items.items())[:3]:
                rec = rec if isinstance(rec, dict) else {}
                what = hook_word(rec.get("parked") or "waiting")
                at = (" at %s" % hook_word(rec.get("waiting_at"))) if rec.get("waiting_at") else ""
                parts.append("%s %s%s" % (hook_word(name, 48), what, at))
            more = " and %d more" % (len(items) - 3) if len(items) > 3 else ""
            text = ("gt review loop: %d item%s wait%s for you -- %s%s. See: gt_review_loop.py status ITEM; answer at "
                    "your own terminal: gt_review_loop.py answer ITEM --continue|--redesign|--drop (the phone route "
                    "needs D2's P9)." % (len(items), "" if len(items) == 1 else "s", "s" if len(items) == 1 else "",
                                         "; ".join(parts), more))
        if others:
            gates = sorted({r["gate"] for r in others})          # a closed list (open_requests drops the rest)
            text += "%s%d other owner request%s wait%s (%s): gt_owner_request.py list" % (
                " " if text else "gt: ", len(others), "" if len(others) == 1 else "s",
                "s" if len(others) == 1 else "", ", ".join(gates))
        print(json.dumps({"systemMessage": text,
                          "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}))
    except Exception:                                            # noqa: BLE001 -- never break a session start
        pass
    return 0


def p7_parser(sub):
    p = sub.add_parser("work", help="P7: start or reattach the round's farm jobs, or hand the lead its task")
    p.add_argument("item")
    p.add_argument("--round", type=int, required=True)
    p.add_argument("--role", choices=("build", "review"), required=True)
    p.add_argument("--wall", type=int, help="the job's wall cap in seconds (default: build 3600, review 1800)")
    p = sub.add_parser("work-run")
    p.add_argument("item")
    p.add_argument("--round", type=int, required=True)
    p.add_argument("--job", required=True)
    p = sub.add_parser("tick", help="P7: the launchd tick's review-loop duty (--window ID: D2's pump, drone items)")
    p.add_argument("--window")
    p = sub.add_parser("run-item", help="P7: the detached run of one item under its run.lock (exit 3: held)")
    p.add_argument("item")
    p.add_argument("--window")



# ----------------------------------------------------------------------------------------------------------------
# main
# ----------------------------------------------------------------------------------------------------------------

def parser():
    ap = argparse.ArgumentParser(prog="gt_review_loop.py", description="the programmatic review loop (D7 S3)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("init", help="copy and hash an item's inputs, take the round-0 snapshot")
    p.add_argument("item")
    p.add_argument("--item", dest="item_file", required=True, help="item.json")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--derived", help="derived.txt: paths only the merge writes")
    g.add_argument("--no-derived", action="store_true", help="this tree has no derived files")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--ladder", help="farm-ladder.tsv (default: the vault's)")
    g.add_argument("--no-ladder", action="store_true")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--calibrations", help="folder of gt-farm calibration records (default: the vault's)")
    g.add_argument("--no-calibrations", action="store_true")
    p.add_argument("--validators", help="validators.tsv (default: the module's template)")
    p.add_argument("--prices", help="gt_model_prices.json (default: gt core's)")
    p.add_argument("--shadow-record", help="a P-shadow record made by `shadow`")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--farm-services", help="the gt-farm services table: which engines are local (default: the "
                                           "vault's farm-services.md)")
    g.add_argument("--no-farm-services", action="store_true", help="no table: every farm engine counts as hosted")
    p = sub.add_parser("next", help="plan the next round")
    p.add_argument("item")
    p.add_argument("--reach", help="JSON {engine: {state, fingerprint, local, usd_per_mtok, at}}")
    p.add_argument("--json", action="store_true")
    for name, h in (("snapshot", "content snapshot of the tree after the round's build"),
                    ("scope", "the scope gate: changes outside writes/deletes or to derived paths fail"),
                    ("failing-first", "run builder.json's failing_first tests on the previous snapshot and now"),
                    ("classify-packet", "the classifier's packet for each finding of the round")):
        p = sub.add_parser(name, help=h)
        p.add_argument("item")
        p.add_argument("--round", type=int, required=True)
        if name == "snapshot":
            p.add_argument("--force", action="store_true")
    p = sub.add_parser("decide", help="decide a round and write its row")
    p.add_argument("item")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--round", type=int)
    g.add_argument("--current", action="store_true",
                   help="P7: the round in progress (exit 0, verdict queued, while the item has not started)")
    p.add_argument("--render", action="store_true", help="queue the vault copy after the row")
    p.add_argument("--vault")
    p.add_argument("--path")
    p = sub.add_parser("render", help="the vault page of the item's rows, through the write queue")
    p.add_argument("item")
    p.add_argument("--print", dest="print_only", action="store_true")
    p.add_argument("--vault")
    p.add_argument("--path")
    p.add_argument("--dry-run", action="store_true", help="ask the write queue to validate only; record nothing")
    p = sub.add_parser("replay", help="replay a fixture folder, or recompute an item's rows")
    p.add_argument("target")
    p = sub.add_parser("status", help="where an item stands (--hook: the SessionStart line of parked items)")
    p.add_argument("item", nargs="?")
    p.add_argument("--json", action="store_true")
    p.add_argument("--hook", action="store_true", help="P7: one line naming the parked items, for SessionStart")
    p = sub.add_parser("defer", help="defer one low of a decided round unfixed, with its reason (L1)")
    p.add_argument("item")
    p.add_argument("--finding", required=True, help="R<n>:<review>:<id> of a low in a decided row")
    p.add_argument("--reason", required=True)
    p = sub.add_parser("packet", help="the round's review packet (after the snapshot, before any review)")
    p.add_argument("item")
    p.add_argument("--round", type=int, required=True)
    g = p.add_mutually_exclusive_group()
    g.add_argument("--narrow", action="store_true", help="a narrow re-check (2.2), when the last round allows it")
    g.add_argument("--full", action="store_true", help="the full attacker panel")
    p = sub.add_parser("answer", help="the owner's answer to a park, at the owner's own terminal")
    p.add_argument("item")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--continue", dest="cont", action="store_true")
    g.add_argument("--redesign", action="store_true")
    g.add_argument("--drop", action="store_true")
    p.add_argument("--budget", type=float)
    p.add_argument("--answer-proof", metavar="FILE", help="P11: the phone's signed answer (D2 P9) instead of "
                                                          "confirming at your terminal; refused until P9 is built")
    p = sub.add_parser("shadow-check", help="check a P-shadow fixture, and runs against it")
    p.add_argument("--fixture", required=True)
    p.add_argument("--run", action="append")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("shadow", help="record the P-shadow result in the item folder (hashed into every row)")
    p.add_argument("item")
    p.add_argument("--fixture", required=True)
    p.add_argument("--run", action="append", required=True)
    p.add_argument("--engine", default="haiku")
    p = sub.add_parser("import-ledger", help="P6: convert a hand Markdown ledger into hand rows and legacy notes")
    p.add_argument("item")
    p.add_argument("--ledger", required=True)
    p8_parser(sub)
    p7_parser(sub)
    return ap


def main(argv=None):
    a = parser().parse_args(argv)
    fn = {"init": cmd_init, "next": cmd_next, "snapshot": cmd_snapshot, "scope": cmd_scope,
          "failing-first": cmd_failing_first, "classify-packet": cmd_classify_packet, "decide": cmd_decide,
          "render": cmd_render, "replay": cmd_replay, "status": cmd_status, "defer": cmd_defer, "packet": cmd_packet,
          "answer": cmd_answer, "shadow-check": cmd_shadow_check, "shadow": cmd_shadow,
          "import-ledger": cmd_import_ledger, "start": cmd_start, "claim": cmd_claim, "release": cmd_release,
          "gate": cmd_gate, "merge": cmd_merge, "journal": cmd_journal, "hygiene": cmd_hygiene,
          "record-baseline": cmd_record_baseline, "seatbelt-qualify": cmd_seatbelt_qualify,
          "job-run": cmd_job_run, "gate-run": cmd_gate_run, "stage-run": cmd_stage_run,
          "work": cmd_work, "work-run": cmd_work_run, "tick": cmd_tick, "run-item": cmd_run_item}[a.cmd]
    try:
        return fn(a)
    except Busy as e:
        print("gt_review_loop: %s" % e, file=sys.stderr)
        return QUEUED
    except Refused as e:
        print("gt_review_loop: %s" % e, file=sys.stderr)
        return 2
    except OSError as e:
        print("gt_review_loop: %s: %s" % (type(e).__name__, e.strerror or e), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
