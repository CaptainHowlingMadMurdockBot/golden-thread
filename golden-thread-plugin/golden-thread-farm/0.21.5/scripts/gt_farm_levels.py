#!/usr/bin/env python3
"""gt_farm_levels.py -- data levels for farming: what a packet holds, and whether a hosted engine may see it.

THE LEVELS, lowest first (owner-approved 2026-11-13; seven since 2026-11-29)

    L0 public          already public: published repos, docs, the public web          hosted: yes
    L1 internal        vault files the owner REVIEWED (the signed corpus); no secrets  hosted: yes
    L2 private         personal, family, financial, account ids, employer material,    hosted: only through the
                       production trading detail (live positions, equity, strategy       broker, in a window the
                       parameters)                                                       owner opens or on approval
    L3 own code        specialised code the owner wrote                                  hosted: not by a packet
    L4 has a password  a password-shaped finding (the vague generic detector only)       hosted: never, for now
    L5 never send      the system's: key files, real key formats, a scan or map that     hosted: never
                       cannot be trusted
    L6 owner's block   what the owner says is never sent                                 hosted: never

L3 comes only from a rule of the owner's own map or a caller's claim: the shipped map has none and no script produces
it. A hosted agent run, which the owner approves, takes it (gt_farm_agent_snapshot).
L4 is what a finding of the vague generic detector alone (VAGUE_RULES) gives a file or a packet. A later job is to
send such text with the password replaced; until then NO HOSTED ENGINE takes it, one the owner marked trusted
included, on any route (owner 2026-11-29 16:45). A LOCAL engine the owner marked trusted still takes a packet only a
vague finding flagged, on send, ladder and opinions: its scan leaves the vague findings out (specific_only).
L5 is what every other built-in producer gives: the shipped map's name rules (key files and key folders), a real key
format found by the scan, a scan that cannot run, source classing over its budget, a broken owner or shipped map, an
unknown level word.
L6 is assigned ONLY BY THE OWNER: a rule of their own map (written by hand, or by gt_farm_levelset.py with the owner
at a terminal; the vault write queue refuses to add one). The shipped map may not hold it, and a claim or a stamp
that says L6 is read as L5. It outranks L5.
No packet, vault answer, job or ask takes L3 or higher to a hosted engine (LOCAL_ONLY): refused before any window,
standing release, approval, override or class cap is looked at, never held, and no ladder `max_level` or accepted
level opens it. A hosted agent run refuses L4 and higher (BLOCKED). A local engine takes every level: levels decide
what may leave, not what may be read (release's own scan of a packet's text is a separate gate, unchanged).
A LEVEL WORD THIS BUILD DOES NOT KNOW fails closed, never dropped: in the owner's map the whole map counts as broken
(L5 everywhere); as a claim, a stamp or a level handed to decide it is L5.
A REFUSAL NAMES THE LEVEL AND WHO SET IT (the system or the owner), never the owner's rule (public_why, set_by).

BY NAME, the shipped map's L5 is password and key files only (owner 2026-11-29): secret and credential stores, key
files, .env files and the key folders. A name that only mentions secrets or security is ordinary; the secrets scan is
unchanged.

CLASSING IS BY SCRIPT, AND CAN ONLY RAISE. `level_of_path` is the one place a path becomes a level (sources,
stamps, batch items and the --items file, the agent's repo, item cites, paths named in text). A path no rule names
is the default, L2. The module map (templates/farm-levels.json) is the floor: the highest rule that matches.
L1 = REVIEWED (0.23.0, design rev 4 K2): LOCATION NEVER LOWERS A LEVEL. A file is L1 only when the installed,
owner-signed corpus manifest (gt_farm_corpus_lib.load_current: its signature holds) lists it by its vault-relative
path in the CONFIGURED vault (~/.claude/vault-config.json `vault_path`; never the caller's --vault, never $GT_VAULT),
its live bytes still match the manifest's sha256, AND the session-write note shows no session write to it since the
review (gt_farm_corpus_lib.reviewed_live; the review time is the manifest's install time). Any doubt -- no manifest,
a signature that does not hold, a damaged or missing note, gt core not found, a folder, a path that is not exactly
the listed one -- leaves it at the default, L2. A module map rule below the default is ignored. With no configured
vault, or one that is the home folder or holds it, nothing is L1. Every rule matches every spelling of the path (as
written, absolute, vault-relative, ~/..., lookalike-proof), a glob with no / on the file name, and a rule that
matches beats a review (it is at or above the default). <vault>/farm-levels.json (the configured vault's and the
caller's) can only raise: max(floor, its rule). The secrets scan (gt core's gt_secrets, the same scan `send`
runs) makes any hit L5; a scan that cannot run counts as L5. A hit is no hit only when the OWNER accepted that line in
the signed record farm/secrets-accepted.json (gt_farm_secrets.py writes it; accepted_filter checks its signature in
this process and matches the gt_baseline way); a record that exists but does not hold makes a scan with hits count as
not run. A hit of the generic detector alone (a VAGUE match, VAGUE_RULES) is L4; only the scan made for a LOCAL engine
the owner marked trusted leaves it out (specific_only; owner 2026-11-29). A specific match (a real
key format) is L5 for every engine. A baseline file in a tree is never read. A link, a Windows junction or any reparse point inside
a source folder is never entered or read: it counts as at least L2.
PUBLISHED gt FILES ARE L0 (design 46 part 2, section F). A file is L0 public when no map rule names it, the installed,
owner-signed farm manifest (signature verified) declares a `source_root`, that root is an existing folder that is its own
real path, the file is named by its real path (no link anywhere on the way, the file itself no link), lies under the
root, is a regular file with one link (no hard link), and gt core's gt_published.is_published accepts its path under the root (what publish and
install ship; tests and dev tools never). AND the owner's never-send list (vault-config.json `farm_never_send`) holds at
least one word: an empty or missing list means no published file is L0. The secrets scan still makes a hit L5 and the
never-send check still refuses at every hosted send. Any doubt (no manifest, no root, gt core not found): not L0.

A PACKET FILE MAY NAME ITS SOURCES IN A FIXED HEADER (design 46 part 2, N4): the file starts with the line SOURCES_OPEN,
then one absolute path per line (1 to MAX_HEADER_SOURCES, no ###), then SOURCES_CLOSE, and the very next text is the
packet's `### TASK` marker. The header is never sent (a packet is sent from `### TASK` on); the broker reads it
(packet_sources) and proves the packet against those files. A malformed header names no source (the packet stays
unclassed, L2). The broker's packet route reads no stamp file.

A PACKET'S LEVEL is worked out again AT EVERY RELEASE, over the whole packet; nothing stored is trusted for it.
The stamp (written by `gt_farm_send.py level PACKET --source PATH ...` or by gt_farm_batch.py, stored by the
packet's hash under ~/.claude/golden-thread/farm/levels/, mode 600, paths only) records WHICH SOURCES the packet
names; a builder script may name them directly (gt_farm_item's item file and cites, the agent's task file). At
release the sources are classed again with the map as it is now (so a rule added since raises the packet), and
EVERY non-blank line of the packet must be PROVEN, or the packet is L2:
    - a run of consecutive packet lines that are consecutive whole lines of one source file (whitespace-normalised;
      a list marker the builder added is ignored), at least MIN_RUN characters long; or
    - (exact mode only) a run of NUMBERED lines, each exactly str(N).rjust(W) + "| " + line N of one source file, N
      that line's real number there (source_lines: split on \n) and W the width of that file's line count, the
      numbers consecutive, at least MIN_RUN characters of source text; each source line proves once; or
    - a whole line of the shipped packet scaffold (templates/packet-scaffold.json: the section headings and the
      return contract), or a line the building script itself generated (gt_farm_item's contract and headers).
At least one line must be proven by a source run (scaffold lines alone vouch for nothing), and the vault-answer
scaffold lines count only for that class. On the broker's path (`exact`) the comparison is byte for byte: no list
marker is ignored and no whitespace or Unicode form is folded, so what is proven is exactly what is sent (P2 #5).
Any other line is the WRITER'S text. No script can tell what a writer typed, so writer text is never below L2:
a task sentence, a label or a contract the writer typed makes the packet L2 unless that exact line is in a classed
source. There is no section parsing: where a line sits in the packet does not matter.
The level is then the highest of: that base (no sources: L2, unclassed), the stamp's recorded level, a
script-derived material level (`claim`: the agent's repo; it can only raise), every mapped path and term the text
names, and the secrets scan. `--public` never lowers a packet: it only lets a class with no hosted level take an
L1-or-lower packet.

THE ONE CHECK (`decide`, called by gt_farm_send.release for every engine): a local engine is not checked. A hosted engine: L3, L4, L5 and L6 refused always; L2 refused unless the caller holds
an L2 window id from the unlock authority AND the class accepts L2; L0/L1 allowed when the class accepts that level. A
class's highest hosted level is the ladder table's `max_level` column; an older table without it reads `public: yes`
as L1 and `public: no` as no hosted level at all. A send with no class is capped by the level rules alone.

ONE HOSTED ROUTE (0.23.0, design rev 4 K3). Only the BROKER (gt_farm_broker) sends to a hosted engine. Its L2 window
is the one the owner opens with Touch ID or Windows Hello in gt_farm_approve.py `window`, held in the unlock
authority's memory only (a restart closes it), bound to one signed engine row, host and model, and spent by byte
budget (farm_window_take); the broker passes its id to `decide` (window_id). The in-session senders (send, ladder,
batch, item, agent) reach local engines only, and the L2 window FILE they once read (l2-window.json, opened by
`gt_farm_send.py window open`) is gone: no file opens a window.

LIMITS. Text a session saves into a vault note is no longer classed as that note: the note drops out of the
reviewed set (the session-write note, or its changed bytes) until the owner reviews it again. A session that wrote a
page the owner then reviewed can still have hidden an encoding in it (residual R7, signed by the owner). The stamp
folder, the corpus, the note and vault-config.json are the user's own files: only gt's sandbox mode
stops a session writing them.

Hosted releases (the broker's) are logged to ~/.claude/golden-thread/farm/levels-log.jsonl (mode 600): packet hash,
level, engine, window id. Never item text.
"""
import fnmatch
import hashlib
import json
import math
import os
import re
import stat
import sys
import tempfile
import time
import unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))
LEVELS = ("L0", "L1", "L2", "L3", "L4", "L5", "L6")                              # lowest first: rank() is the index
CLEARANCES = LEVELS[:LEVELS.index("L3") + 1]    # what an engine may be `cleared` for: no clearance opens L4 to L6
NAMES = {"L0": "public", "L1": "internal", "L2": "private", "L3": "own code", "L4": "has a password",
         "L5": "never send", "L6": "owner's block"}
LOCAL_ONLY = ("L3", "L4", "L5", "L6")     # no packet, vault answer, job or ask takes one hosted, whatever cap or approval
BLOCKED = ("L4", "L5", "L6")              # nothing hosted takes these, a hosted agent run included
PACKET_NEVER = ("L3", "L4", "L5", "L6")    # levels that never enter a packet to a hosted engine, whatever cap or approval (today's LOCAL_ONLY)
AGENT_RUN_NEVER = ("L4", "L5", "L6")       # levels a hosted agent run never takes without the owner's per-repo allowance (today's BLOCKED)
UNCLASSED = "L2"


def farm_dir():
    return os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "farm")


def review_dir():
    return os.path.join(farm_dir(), "review")


def stamp_dir():
    return os.path.join(farm_dir(), "levels")


def log_path():
    return os.path.join(farm_dir(), "levels-log.jsonl")


def rank(level):
    return LEVELS.index(level) if level in LEVELS else LEVELS.index("L5")      # an unknown word never ranks low


def norm(level):
    """'l1' / 'L1' -> 'L1'; anything else -> None."""
    s = str(level or "").strip().upper()
    return s if s in LEVELS else None


def claim_level(claim):
    """-> what a CALLER'S claim (or a stamp) is read as: None when none is given; a word this build does not know is
    L5; L6 is the owner's alone (a rule of their map), so a claim of it is L5."""
    if claim is None or not str(claim).strip():
        return None
    lv = norm(claim)
    return "L5" if lv is None or lv == "L6" else lv


def unknown_level(doc):
    """-> True when a rule, term or default of an owner map names a level word this build does not know. A rule with
    no level at all is no rule (ignored, as ever)."""
    words = [doc.get("default")]
    for key in ("paths", "terms"):
        rules = doc.get(key)
        if isinstance(rules, list):
            words += [r.get("level") for r in rules if isinstance(r, dict)]
    return any(w is not None and norm(w) is None for w in words)


def top(*levels):
    got = [l for l in levels if l]
    return max(got, key=rank) if got else None


def label(level):
    return "%s %s" % (level, NAMES.get(level, ""))


def sha(text):
    return hashlib.sha256((text or "").encode("utf-8", "replace")).hexdigest()


# ---- private files ----------------------------------------------------------------------

def write_private_json(path, doc):
    """Mode 600, written in one step (temp file beside it, then swapped in)."""
    d = os.path.dirname(path)
    os.makedirs(d, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(doc, fh, sort_keys=True)
            fh.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    return path


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
        return doc if isinstance(doc, dict) else None
    except (OSError, ValueError):
        return None


def append_log(rec):
    os.makedirs(farm_dir(), mode=0o700, exist_ok=True)
    fd = os.open(log_path(), os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(rec, sort_keys=True) + "\n")


# ---- the map ----------------------------------------------------------------------------

def _same(a, b):
    return os.path.normcase(a) == os.path.normcase(b)


def _under(path, root):
    """-> True when the real path `path` is `root` or lies inside it."""
    p, r = os.path.normcase(path), os.path.normcase(root).rstrip(os.sep)
    return p == r or p.startswith(r + os.sep)


def configured_vault():
    """-> the real path of the vault this machine is configured with (~/.claude/vault-config.json `vault_path`), or
    None. THE ONLY ROOT the reviewed corpus is anchored to: a caller's --vault or $GT_VAULT never is. A configured vault
    that is not a folder, is a filesystem root, or is the home folder or holds it, anchors nothing (None)."""
    doc = _read_json(os.path.join(os.path.expanduser("~"), ".claude", "vault-config.json")) or {}
    v = doc.get("vault_path")
    if not isinstance(v, str) or not v.strip():
        return None
    real = os.path.realpath(os.path.expanduser(v.strip()))
    home = os.path.realpath(os.path.expanduser("~"))
    if not os.path.isdir(real) or _same(real, os.path.dirname(real)) or _under(home, real):
        return None
    return real


def _corpus_lib():
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    import gt_farm_corpus_lib                                       # noqa: PLC0415
    return gt_farm_corpus_lib


def reviewed_corpus(cur=None):
    """-> {"vault", "manifest", "since", "paths"} of the installed, owner-signed corpus (gt_farm_corpus_lib.load_current,
    its signature verified), anchored to the configured vault; `since` is its install time (the review). None -- so
    nothing is L1 -- when there is no configured vault, no manifest, a damaged one, a signature that does not hold, or
    gt core cannot be found: any doubt fails closed."""
    cv = configured_vault()
    if not cv:
        return None
    try:
        cur = cur if cur is not None else _corpus_lib().load_current()
        since, files = cur["installed_at"], cur["manifest"]["files"]
        if isinstance(since, bool) or not isinstance(since, (int, float)) or not math.isfinite(since):
            return None
        return {"vault": cv, "manifest": cur["manifest"], "since": since,
                "paths": frozenset(e["path"] for e in files)}
    except Exception:                                    # noqa: BLE001 -- no proof of a review: nothing is L1
        return None


def never_send_listed():
    """-> True only when ~/.claude/vault-config.json reads as a JSON object whose `farm_never_send` holds at least one
    non-blank word (a list of strings, or one comma-separated string: gt_farm_send.never_send_refusal's shape).
    Missing, empty, unreadable or any other shape: False, and then no published file is L0 (design 46 part 2). A
    list that is there but malformed is refused at every hosted send by never_send_refusal itself."""
    doc = _read_json(os.path.join(os.path.expanduser("~"), ".claude", "vault-config.json"))
    words = (doc or {}).get("farm_never_send")
    if isinstance(words, str):
        words = words.split(",")
    return isinstance(words, list) and all(isinstance(w, str) for w in words) and any(w.strip() for w in words)


def _published_mod():
    return _corpus_lib()._core("gt_published")


def published_root(cur=None):
    """-> the folder the owner signed as the published source root (the installed farm manifest's `source_root`, its
    signature verified; `cur` a load_current result already in hand), or None -- then no file is L0 by being
    published. None when the never-send list is empty or missing, there is no manifest or no root, the root is not an
    existing folder, or it is not its own real path (a link anywhere on the way). Any error: None."""
    try:
        if not never_send_listed():
            return None
        cur = cur if cur is not None else _corpus_lib().load_current()
        root = cur["manifest"].get("source_root")
        if not isinstance(root, str) or not os.path.isabs(root) or os.path.normpath(root) != root:
            return None
        if not os.path.isdir(root) or is_link(root) or os.path.realpath(root) != root:
            return None
        _published_mod()                                  # gt core's rules must load, or nothing is published
        return root
    except Exception:                                    # noqa: BLE001 -- no proof of a published root: nothing is L0
        return None


PUBLISHED = "a published gt file under the signed source root (public)"


def _published(path, m):
    """-> True when `path` (absolute) names a published gt file under the signed source root: the path as named is
    its own real path (no link anywhere on the way, the file itself no link), it is a regular file with one link (no
    hard link) strictly inside the root, and gt_published.is_published accepts its path relative to the root. Anything else, or any error: False."""
    if "published" not in m:
        m["published"] = published_root()
    root = m["published"]
    if not root:
        return False
    try:
        raw = os.path.expanduser(str(path or "").strip())
        if not os.path.isabs(raw):
            return False
        named = os.path.normpath(raw)
        if is_link(named) or os.path.realpath(named) != named or not _under(named, root) or _same(named, root):
            return False
        st = os.lstat(named)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:     # a hard link may be a private file's other name
            return False
        rel = os.path.relpath(named, root).replace(os.sep, "/")
        return _published_mod().is_published(rel) is True
    except Exception:                                    # noqa: BLE001 -- any doubt: not published
        return False


BROKEN_SHIPPED = ("gt-farm's own level map is missing or broken, so everything counts as L5 until gt-farm is "
                  "reinstalled")


def shipped_ok(doc):
    """-> True when `doc` is a whole module map: a JSON object with rules, and every rule, term and the default one the
    farm honours, none of them L6 (the owner's alone). Anything else (None: missing or unreadable) is a broken map."""
    if not isinstance(doc, dict) or ("default" in doc and norm(doc["default"]) in (None, "L6")):
        return False
    paths, terms = doc.get("paths"), doc.get("terms", [])
    if not isinstance(paths, list) or not paths or not isinstance(terms, list):
        return False
    return (all(isinstance(r, dict) and isinstance(r.get("glob"), str) and r["glob"]
                and norm(r.get("level")) not in (None, "L6") for r in paths)
            and all(isinstance(r, dict) and isinstance(r.get("term"), str) and len(r["term"]) >= 3
                    and norm(r.get("level")) not in (None, "L6") for r in terms))


LEVELS_MAX_KEY = 300


def _no_dupes(pairs):
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError("a duplicate key")
    return out


def map_shape_problem(doc):
    """-> why `doc` is not a level map the vault write queue would take (gt_write_queue.parse_levels: the same rules, a
    test pins the two), or None. A map of another shape is broken: its rules would be lost one by one, silently."""
    if not isinstance(doc, dict):
        return "it is not a JSON object"
    if any(k not in ("paths", "terms", "default") and not k.startswith("_") for k in doc):
        return "it has a key that is not paths, terms, default or a _ comment"
    if "default" in doc and doc["default"] not in LEVELS:
        return "default must be one of %s" % ", ".join(LEVELS)
    for key, name in (("paths", "glob"), ("terms", "term")):
        rules = doc.get(key, [])
        if not isinstance(rules, list):
            return "%s must be a list" % key
        for r in rules:
            if not (isinstance(r, dict) and set(r) <= {name, "level", "why"} and isinstance(r.get(name), str)
                    and r.get("level") in LEVELS and isinstance(r.get("why", ""), str)):
                return "each of %s is {%s, level, why?}" % (key, name)
            v = r[name]
            if not v.strip() or len(v) > LEVELS_MAX_KEY or any(ord(c) < 32 or ord(c) == 127 for c in v) \
                    or (key == "terms" and len(v) < 3):
                return "a %s must be one line of %d to %d characters" % (name, 3 if key == "terms" else 1,
                                                                         LEVELS_MAX_KEY)
    return None


def owner_map_problem(path):
    """-> map_shape_problem of the file at `path`, a duplicate key and text that is not JSON included; None when it
    is a level map."""
    try:
        with open(path, "rb") as fh:
            doc = json.loads(fh.read().decode("utf-8"), object_pairs_hook=_no_dupes)
    except (OSError, ValueError, RecursionError) as e:
        return "it is not one JSON object (%s)" % type(e).__name__
    return map_shape_problem(doc)


OWNER_MARK = " (vault map)"               # ends a reason from the configured vault's map: the owner's
OTHER_MARK = " (other map)"               # ends a reason from another folder's map: never the owner's


def load_map(vault=None, reviewed=True):
    """-> {"default": L, "paths": [...], "terms": [...], "vault_paths": [...], "vault_default": L, "broken": why,
    "corpus": reviewed_corpus()}. The module's map is the FLOOR; a missing or broken module map (shipped_ok) is never
    sent: `broken` says so and every path and text is L5 (owner 2026-11-29), as for a broken owner map; a module rule BELOW the default is dropped (location never lowers a level: only `corpus` makes a file
    L1). A vault's farm-levels.json (the configured vault's, and the caller's when that is another folder) is kept
    apart: its rules are applied by level_of_path only as max(floor, rule), so a vault rule can raise a level and never
    lower one. A vault map that EXISTS but cannot be read as a JSON object fails closed (P2 #2, fix-pass 2): `broken`
    says why and level_of_path then puts every path at L5, since the rules it held (an L5 one included) are unknown. So
    does an owner map naming a level word this build does not know (unknown_level), and one that is not in the shape the
    vault write queue takes (owner_map_problem). ONLY THE CONFIGURED VAULT'S MAP IS THE OWNER'S: L6 and the "set by the
    owner" mark come from it alone; in any other folder's map L6 reads L5 and its reasons are marked OTHER_MARK.
    In a vault map L4 reads L5 unless `_scheme` is the integer L4_SCHEME.
    A map built by another script with no `corpus` key gets it on first use (_reviewed). `reviewed` False: the corpus
    manifest is not read and nothing is L1 or published L0, for a caller that only asks whether a path is raised."""
    out = {"default": UNCLASSED, "paths": [], "terms": [], "vault_paths": [], "vault_default": None, "broken": None,
           "vault_default_mark": OWNER_MARK}
    srcs = [os.path.join(os.path.dirname(HERE), "templates", "farm-levels.json")]
    roots = []
    cv = configured_vault()
    for v in (cv, os.path.realpath(os.path.expanduser(vault)) if vault else None):
        if v and not any(_same(v, r) for r in roots):
            roots.append(v)
    srcs += [os.path.join(r, "farm-levels.json") for r in roots]
    for i, p in enumerate(srcs):
        doc = _read_json(p)
        if i == 0 and not shipped_ok(doc):
            out["broken"] = BROKEN_SHIPPED
            continue
        if doc is None:
            if i and os.path.lexists(p):
                out["broken"] = ("the owner's level map %s exists but cannot be read as a JSON object, so every path "
                                 "counts as L5 until it is fixed (the rules it held are unknown)" % p)
            continue
        owner = bool(i) and bool(cv) and _same(roots[i - 1], cv)
        mark = OWNER_MARK if owner else OTHER_MARK

        def word(value):                                 # L6 is the configured map's alone
            lv = norm(value)
            if i and lv == "L4":
                scheme = doc.get("_scheme")
                if type(scheme) is not int or scheme != L4_SCHEME:
                    return "L5"
            return "L5" if lv == "L6" and i and not owner else lv

        if i and unknown_level(doc):
            out["broken"] = ("the owner's level map %s names a level this gt-farm does not know, so everything counts "
                             "as L5 until the word is fixed or gt-farm is updated" % p)
        elif i:
            bad = owner_map_problem(p)
            if bad:
                out["broken"] = ("the owner's level map %s is not in the shape a level map takes (%s), so everything "
                                 "counts as L5 until it is fixed" % (p, bad))
        key = "paths" if i == 0 else "vault_paths"
        dflt = word(doc.get("default"))
        if dflt:
            if i == 0:
                out["default"] = dflt
            elif rank(dflt) > rank(out["vault_default"] or "L0") or out["vault_default"] is None:
                out["vault_default"], out["vault_default_mark"] = dflt, mark
        paths, terms = doc.get("paths"), doc.get("terms")
        for r in paths if isinstance(paths, list) else []:
            if isinstance(r, dict) and isinstance(r.get("glob"), str) and word(r.get("level")):
                out[key].append({"glob": r["glob"].casefold(), "level": word(r["level"]), "why": str(r.get("why") or ""),
                                 "mark": mark if i else ""})
        for r in terms if isinstance(terms, list) else []:
            if isinstance(r, dict) and isinstance(r.get("term"), str) and len(r["term"]) >= 3 and word(r.get("level")):
                out["terms"].append({"term": r["term"].casefold(), "level": word(r["level"]),
                                     "why": str(r.get("why") or ""), "mark": mark if i else ""})
    if rank(out["default"]) < rank(UNCLASSED):       # the module default is never below L2 (nothing unnamed is L1)
        out["default"] = UNCLASSED
    out["paths"] = [r for r in out["paths"] if rank(r["level"]) >= rank(out["default"])]
    try:
        cur = _corpus_lib().load_current() if reviewed else None
    except Exception:                                    # noqa: BLE001 -- no manifest: nothing reviewed, nothing published
        cur = None
    out["corpus"] = reviewed_corpus(cur) if cur is not None else None
    out["published"] = published_root(cur) if cur is not None else None
    return out


UNMAPPED = "not in the level map (unclassed)"
CLIMBS = "the path climbs out with '..' (refused, unclassed)"


def _posix(p):
    return p.replace(os.sep, "/")


def _canon(form):
    """A lookalike-proof spelling for RAISING only: NFKC (the Kelvin sign is K), and trailing spaces and dots cut from
    every component ("trading-system /x" is "trading-system/x")."""
    f = unicodedata.normalize("NFKC", form)
    return "/".join(c.rstrip(" .") if c not in (".", "..") else c for c in f.split("/"))


def _forms(path, vault):
    """-> (reals, loose) for a path, or None when it is refused. REALS: the distinct real paths of the candidates that
    EXIST (as written when absolute; else in either vault and the current folder), uncased: _reviewed takes one only
    when there is exactly one. LOOSE: casefolded forms -- the path as written, every unresolved and resolved spelling
    (absolute, relative to either vault, ~/...) and their lookalike-proof spellings (_canon) -- matched by the rules,
    which only RAISE."""
    raw = os.path.expanduser(str(path or "").strip())
    if not raw:
        return None
    cv = configured_vault()
    vaults = []
    for v in ([os.path.expanduser(vault)] if vault else []) + ([cv] if cv else []):
        for r in (os.path.normpath(v), os.path.realpath(v)):
            if r not in vaults:
                vaults.append(r)
    loose = []
    if os.path.isabs(raw):
        abss = [raw]
    else:
        rel = _posix(os.path.normpath(raw))
        if rel == ".." or rel.startswith("../"):
            return None
        loose.append(rel)
        abss = [os.path.join(v, raw) for v in vaults] + [os.path.join(os.getcwd(), raw)]
    home = os.path.expanduser("~")
    hroots = list(dict.fromkeys([os.path.normpath(home), os.path.realpath(home)])) if len(home) > 1 else []

    def spellings(full):
        out = [_posix(full)]
        for r in vaults:
            if full == r or full.startswith(r.rstrip(os.sep) + os.sep):
                out.append(os.path.relpath(full, r).replace(os.sep, "/"))
        for h in hroots:
            if full.startswith(h.rstrip(os.sep) + os.sep):
                out.append("~/" + os.path.relpath(full, h).replace(os.sep, "/"))
        return out

    reals = []
    for a in dict.fromkeys(abss):
        loose += spellings(os.path.normpath(a))
        if os.path.exists(a):
            real = os.path.realpath(a)
            got = spellings(real)
            if os.path.isdir(real):              # a folder matches the rules for what is inside it ("Daily Notes/*")
                got += [f.rstrip("/") + "/" for f in got]
            loose += got
            reals.append(real)
    loose = [f.casefold() for f in dict.fromkeys(loose + [_canon(f) for f in loose])]
    return list(dict.fromkeys(reals)), loose


def _match(rule, forms):
    """A rule (every rule RAISES): a glob with / on the whole path, a glob with no / on the file name."""
    g = rule["glob"]
    if "/" in g:
        return any(fnmatch.fnmatchcase(f, g) for f in forms)
    return any(fnmatch.fnmatchcase(f.rstrip("/").rsplit("/", 1)[-1], g) for f in forms)


REVIEWED = "reviewed by the owner (signed corpus; bytes unchanged, no session write since)"


def _reviewed(reals, m):
    """-> True when the path's ONE real candidate is a regular file inside the configured vault whose vault-relative
    path the signed corpus lists, and gt_farm_corpus_lib.reviewed_live holds for it (live bytes match, no session
    write since the review). Anything else, or any error, is False. A map built without load_map (no `corpus` key)
    gets the corpus here, verified the same way."""
    if "corpus" not in m:
        m["corpus"] = reviewed_corpus()
    c = m["corpus"]
    if not c or len(reals) != 1:
        return False
    real, cv = reals[0], c["vault"]
    if not os.path.isfile(real) or not _under(real, cv) or _same(real, cv):
        return False
    rel = os.path.relpath(real, cv).replace(os.sep, "/")
    if rel not in c["paths"]:
        return False
    try:
        return _corpus_lib().reviewed_live(cv, rel, c["manifest"], c["since"]) is True
    except Exception:                                    # noqa: BLE001 -- no proof of a review: not L1
        return False


def _shipped(path):
    """-> True for an existing absolute path whose real path lies inside this module's shipped templates folder."""
    raw = os.path.expanduser(str(path or "").strip())
    root = os.path.realpath(os.path.join(os.path.dirname(HERE), "templates"))
    return os.path.isabs(raw) and os.path.exists(raw) and _under(os.path.realpath(raw), root)


def level_of_path(path, vault=None, m=None):
    """-> (level, why). THE one place a path becomes a level (sources, stamps, batch items and their file, agent repo
    dirs, item cites, paths named in text all come here). A path that climbs out with '..' is refused (L2). The
    highest module rule that matches (any spelling; none is below the default), else L0 for a file shipped in this
    module's templates folder (public), else L0 for a published gt file under the signed source root (_published), else
    L1 for a file the owner reviewed (_reviewed: the signed corpus, live bytes,
    the session-write note), else the default (L2: unclassed). A vault rule can only raise: max(floor, rule)."""
    m = m or load_map(vault)
    forms = _forms(path, vault)
    if forms is None:
        return m["default"], CLIMBS
    reals, loose = forms
    dflt = m["default"]
    best, why = None, []
    for r in m["paths"]:
        if rank(r["level"]) >= rank(dflt) and _match(r, loose) and (best is None or rank(r["level"]) > rank(best)):
            best, why = r["level"], [r["why"] or "matches %s" % r["glob"]]
    if best is None and _shipped(path):
        best, why = "L0", ["shipped with gt-farm (public)"]
    if best is None and _published(path, m):
        best, why = "L0", [PUBLISHED]
    if best is None and _reviewed(reals, m):
        best, why = "L1", [REVIEWED]
    if best is None:
        best, why = dflt, [UNMAPPED]
    for r in m["vault_paths"]:
        if rank(r["level"]) > rank(best) and _match(r, loose):
            best, why = r["level"], [(r["why"] or "matches %s" % r["glob"]) + r.get("mark", OWNER_MARK)]
    if m.get("vault_default") and why == [UNMAPPED] and rank(m["vault_default"]) > rank(best):
        best, why = m["vault_default"], [UNMAPPED + m.get("vault_default_mark", OWNER_MARK)]
    if m.get("broken") and rank(best) < rank("L5"):             # P2 #2 / fix-pass 2 (i): fails closed at L5
        best, why = "L5", [m["broken"]]
    return best, why[0]


PATH_RE = re.compile(
    r"(?<![\w:/.~])(?:~/|/)[^\s'\"`<>|()\[\]{},;]+"
    r"|(?<![\w/])(?:Knowledge|Projects|Sources|global-memory|Templates|core-rules|Daily Notes)/[^\s'\"`<>|()\[\]{},;]*",
    re.I)


MAX_PATH_WORDS = 8


def paths_in(text):
    """-> every path the text may name. A path can hold spaces ("Daily Notes/x.md"), so each match is also offered
    with the next words of its line added, one at a time: more candidates only ever RAISE (level_of_text).
    A match that is exactly "//" or "/." (a comment marker) is skipped, neither added nor extended."""
    out = set()
    for line in (text or "").splitlines():
        for mo in PATH_RE.finditer(line):
            p = mo.group(0)
            if p in ("//", "/."):
                continue
            if len(p) > 1:
                out.add(p.rstrip(".:"))
            rest = re.split(r"( +)", line[mo.end():])
            if rest and rest[0] == "" and len(rest) > 2:        # the match stopped at a space: the path may go on
                for k in range(2, min(len(rest), 2 * MAX_PATH_WORDS) + 1, 2):
                    out.add((p + "".join(rest[1:k + 1])).rstrip(".:"))
    return sorted(out)


def _literal(glob):
    """-> the fixed text of a raising glob that names a folder ("daily notes/", "/.ssh/"), or None."""
    g = glob.strip("*")
    return g if "/" in g and len(g) >= 5 and not any(c in g for c in "*?[") else None


SECRETS_ACCEPTED = "secrets-accepted.json"


def secrets_accepted_path():
    """The owner-signed record of accepted secret-scan lines (written by the sealed gt_farm_secrets.py only)."""
    return os.path.join(farm_dir(), SECRETS_ACCEPTED)


def accepted_entries(gt_secrets):
    """-> the entries of the owner-signed accepted-lines record, verified HERE in this process every call (the
    broker trusts no sender's word): [] when there is no record. A record that exists but cannot be read, is not
    the schema or whose signature does not hold raises ValueError (the caller's scan then counts as not run). A
    baseline file in a tree is never read: a session can write one."""
    p = secrets_accepted_path()
    if not os.path.lexists(p):
        return []
    try:
        with open(p, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError) as e:
        raise ValueError("the accepted-lines record cannot be read (%s)" % type(e).__name__)
    if not isinstance(doc, dict) or set(doc) != {"v", "manifest", "signature"} or doc["v"] != 1:
        raise ValueError("the accepted-lines record is not the signed form")
    core = os.path.dirname(os.path.abspath(gt_secrets.__file__))       # gt core: where the scanner came from
    if core not in sys.path:
        sys.path.append(core)
    import gt_integrity                                                # noqa: PLC0415
    import gt_farm_hostgate                                                # noqa: PLC0415
    if gt_farm_hostgate.code_signature_refused(doc["signature"]):
        raise ValueError("the accepted-lines record is signed with a code, which hosted_gate strict refuses")
    ok, why = gt_integrity.verify_farm_secrets(doc["manifest"], doc["signature"])
    if not ok:
        raise ValueError("the accepted-lines record does not hold: %s" % why)
    return doc["manifest"]["entries"]


_SLOW = {}


def _slow_hash(gt_baseline, rule, path, line):
    k = (rule, gt_baseline.norm_path(path), gt_baseline.norm_line(line))
    if k not in _SLOW:
        if len(_SLOW) > 4096:
            _SLOW.clear()
        _SLOW[k] = gt_baseline.slow_hash(rule, path, line)
    return _SLOW[k]


def accepted_filter(hits, text, gt_secrets, path=None):
    """-> `hits` (gt_secrets.scan_text's [(line number, rule)] over `text`) without the ones the owner-signed record
    accepts, matched the gt_baseline way (rule, the path with <ver> segments, the slow hash of the normalised line).
    A hit is accepted by any entry of its rule whose hash the line matches under that entry's own recorded path,
    with no count: the exact line content the owner accepted, never a different line. The `path` argument is kept
    for backward compatibility but no longer limits the match. Raises ValueError on a bad record
    (accepted_entries)."""
    if not hits:
        return hits
    entries = accepted_entries(gt_secrets)
    if not entries:
        return hits
    gb = gt_secrets.gt_baseline
    by_rule = {}
    for e in entries:
        by_rule.setdefault(e["rule"], set()).add(e["path"])
    by_rule_keys = set((e["rule"], gb.norm_path(e["path"]), e["hash"]) for e in entries)
    lines = (text or "").splitlines()

    def ok(rule, p, line):
        h = _slow_hash(gb, rule, p, line)
        return (rule, gb.norm_path(p), h) in by_rule_keys
    out = []
    for h in hits:
        n, rule = h[0], h[1]
        line = lines[n - 1] if 0 < n <= len(lines) else None
        cands = sorted(by_rule.get(rule, ()))
        if line is None or not any(ok(rule, p, line) for p in cands):
            out.append(h)
    return out


# VAGUE AND SPECIFIC MATCHES (owner 2026-11-29). The generic detector (gt_secrets' generic.assigned-credential: a
# credential-sounding name assigned a long, varied value) is a VAGUE match: it fires on a `token` set to the
# identifier `args.auth_token` as readily as on a real password, and nothing in a line's shape tells the two apart.
# Every other detector (a provider's token shape, a private key block, any rule of the secrets slot) is a SPECIFIC
# match: a real key format. Every scan counts both, as it always did. Only the scanner made for a LOCAL engine the owner
# marked trusted (specific_only, given by gt_farm_send.release after gt_farm_hostgate.engine_trusted) leaves the vague
# ones out, so a packet only a vague match flagged may go to that engine and to no other, never a hosted one. A specific match is refused for
# every engine, local ones included; a scan that cannot run still fails closed.
VAGUE_RULES = frozenset({"generic.assigned-credential"})
_SPECIFIC_ONLY = object()


def specific_only(scanner):
    """-> `scanner` (gt_farm_send.secret_scanner's result) as it scans for a LOCAL engine the owner marked trusted: the
    vague detectors (VAGUE_RULES) no longer count. A scanner that could not load stays one that could not."""
    if not scanner or not scanner[0]:
        return scanner
    return (scanner[0], scanner[1], _SPECIFIC_ONLY)


def rule_counts(text, scanner, path=None):
    """-> {rule: number of lines} the owner has not accepted (accepted_filter), every rule counted whatever the
    scanner, or None when the scan could not run (a bad accepted-lines record included). Rule names and counts only,
    never a line."""
    found = scanner[0] if scanner else None
    if not found:
        return None
    gt_secrets, rules = found
    try:
        hits = set(accepted_filter(gt_secrets.scan_text(text or "", rules), text or "", gt_secrets, path))
    except Exception:                                    # noqa: BLE001 -- a scan that fails is no scan
        return None
    out = {}
    for _n, rule in hits:
        out[rule] = out.get(rule, 0) + 1
    return out


def vague_counts(text, scanner, path=None):
    """-> {vague rule: number of lines} (empty: no vague match), or None when the scan could not run."""
    c = rule_counts(text, scanner, path)
    return None if c is None else {r: n for r, n in c.items() if r in VAGUE_RULES}


def scan_level(text, scanner, path=None):
    """-> (level or None, why): what the secrets scan alone makes of `text`. A scan that cannot run, or a real key
    format, is L5. A finding of the vague generic detector alone is L4, and does not count at all for the scanner of an
    local engine the owner marked trusted (specific_only). None: nothing that counts."""
    c = rule_counts(text, scanner, path)
    if c is None:
        return "L5", "the secrets scan could not run (fail closed)"
    real = sum(n for r, n in c.items() if r not in VAGUE_RULES)
    if real:
        return "L5", "%d secret-shaped line%s" % (real, "" if real == 1 else "s")
    vague = sum(c.values())
    if vague and not (len(scanner) > 2 and scanner[2] is _SPECIFIC_ONLY):
        return "L4", "%d password-shaped line%s" % (vague, "" if vague == 1 else "s")
    return None, ""


# WHO SET A LEVEL, and what a refusal may say (OWNER_MARK and OTHER_MARK, defined with the maps).


def public_why(why):
    """-> `why` as a session may read it: a reason from the owner's map says only that, never the rule's text."""
    out = []
    for w in why:
        w = "a rule of the owner's map" if OWNER_MARK in w else "a rule of another map" if OTHER_MARK in w else w
        if w not in out:
            out.append(w)
    return out


def set_by(level, why):
    """-> "set by the owner" (L6, or every reason from the owner's map), "set by the system", or both."""
    marked = [OWNER_MARK in w for w in why]
    if level == "L6" or (marked and all(marked)):
        return "set by the owner"
    return "set by the system and the owner" if any(marked) else "set by the system"


def scan_hits(text, scanner, path=None):
    """-> number of secret-shaped lines the owner has not accepted (accepted_filter), or None when the scan could not
    run (a bad accepted-lines record included). `scanner` is gt_farm_send.secret_scanner's result ((gt_secrets,
    rules), why), or specific_only's (the vague matches do not count); `path` the real path of the file the text was
    read from, when it was."""
    c = rule_counts(text, scanner, path)
    if c is None:
        return None
    if len(scanner) > 2 and scanner[2] is _SPECIFIC_ONLY:
        c = {r: n for r, n in c.items() if r not in VAGUE_RULES}
    return sum(c.values())


def level_of_text(text, vault=None, m=None, scanner=None):
    """-> (level or None, [reasons]). What the text itself shows, used only to RAISE: the secrets scan (any hit, or
    a scan that could not run, or a broken map, is L5), every path it names that a rule of the OWNER'S or another map
    covers, and every term rule it contains. The shipped map's name rules rate files, never text that only names them."""
    m = m or load_map(vault)
    level, why = None, []
    lv, w = scan_level(text, scanner)       # the owner's rules are read as well: a higher one must not read lower
    level, why = (lv, [w]) if lv else (None, [])
    if m.get("broken") and (level is None or rank(level) < rank("L5")):    # a broken map is never sent
        level, why = "L5", [m["broken"]]
    own = dict(m, paths=[])    # a shipped name rule rates the FILE; its name in text is not a secret (owner 2026-12-27)
    for p in paths_in(text):
        lv, w = level_of_path(p, vault, own)
        if w in (UNMAPPED, CLIMBS, UNMAPPED + OWNER_MARK, UNMAPPED + OTHER_MARK):    # an unnamed path, defaults too
            continue
        if level is None or rank(lv) > rank(level):
            level, why = lv, ["names a path at %s (%s)" % (lv, w)]
    low = (text or "").casefold()
    flat = _canon(low.replace("\\", "/"))
    for r, mark in [(r, r.get("mark", OWNER_MARK)) for r in m["vault_paths"]]:    # the owner's maps only
        lit = _literal(r["glob"]) if rank(r["level"]) >= rank(m["default"]) else None    # a mapped folder named anywhere
        if lit and (lit in low or lit in flat) and (level is None or rank(r["level"]) > rank(level)):
            level, why = r["level"], ["names a path at %s (%s)%s" % (r["level"], r["why"] or r["glob"], mark)]
    for r in m["terms"]:
        if r["term"] in low and (level is None or rank(r["level"]) > rank(level)):
            level, why = r["level"], ["names %r (%s)%s" % (r["term"], r["why"] or r["level"],
                                                           r.get("mark", ""))]
    return level, why


# ---- the packet file's sources header (design 46 part 2, N4) ------------------------------------------------------

SOURCES_OPEN = "<!-- gt-farm sources: not sent; the broker proves the packet against these files -->"
SOURCES_CLOSE = "<!-- end of gt-farm sources -->"
MAX_HEADER_SOURCES = 16
MAX_HEADER_PATH = 1024


def _header_path_ok(p):
    return (0 < len(p) <= MAX_HEADER_PATH and p.startswith("/") and p == p.strip() and "###" not in p
            and not any(ord(c) < 0x20 or ord(c) == 0x7F for c in p))


def sources_header(paths):
    """-> the header that names `paths` (absolute, each once, in order), to put IN FRONT OF a packet's `### TASK`.
    ValueError when a path cannot be named in it (not absolute, a control character, ###, too many)."""
    paths = list(dict.fromkeys(paths))
    if not 1 <= len(paths) <= MAX_HEADER_SOURCES or not all(isinstance(p, str) and _header_path_ok(p) for p in paths):
        raise ValueError("a packet names 1 to %d sources, each an absolute path with no control character or ###"
                         % MAX_HEADER_SOURCES)
    return "\n".join([SOURCES_OPEN] + paths + [SOURCES_CLOSE]) + "\n"


def packet_sources(text):
    """-> the source paths a packet FILE names in its header, or [] -- no header, or one that is not exactly the
    shape sources_header writes, directly followed by the packet's only first `### TASK` marker (fail closed: an
    unclassed packet is L2)."""
    text = text or ""
    if not text.startswith(SOURCES_OPEN + "\n"):
        return []
    end = text.find("\n" + SOURCES_CLOSE + "\n", len(SOURCES_OPEN))
    if end < 0:
        return []
    at = end + len(SOURCES_CLOSE) + 2
    if not text.startswith("### TASK", at) or text.find("### TASK") != at:
        return []
    paths = text[len(SOURCES_OPEN) + 1:end].split("\n")
    if not 1 <= len(paths) <= MAX_HEADER_SOURCES or len(set(paths)) != len(paths) \
            or not all(_header_path_ok(p) for p in paths):
        return []
    return paths


# ---- sources and stamps -------------------------------------------------------------------

MAX_WALK_FILES = 20000


class NoSource(ValueError):
    pass


def _regular(st):
    return stat.S_ISREG(st.st_mode)


def _read_text(p):
    """-> the text of a REGULAR file, else None. Anything else (a FIFO, a device, a socket, a folder) is never read:
    opening a FIFO waits for a writer that may never come. A link is followed to what it names, which is then judged."""
    try:
        real = os.path.realpath(p)
        if not _regular(os.lstat(real)):
            return None
        fd = os.open(real, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
        with os.fdopen(fd, encoding="utf-8", errors="replace") as fh:
            return fh.read(2_000_000) if _regular(os.fstat(fh.fileno())) else None
    except OSError:
        return None


def resolve_source(s, vault=None):
    """A source path as a real absolute path: ~ expanded; a relative path is taken in the vault when it exists there,
    else in the current folder."""
    p = os.path.expanduser(str(s))
    if not os.path.isabs(p) and vault and os.path.exists(os.path.join(os.path.expanduser(vault), p)):
        p = os.path.join(os.path.expanduser(vault), p)
    return os.path.abspath(p)


_lstat = os.lstat                 # a seam: the reparse-point test is faked through it on every platform
REPARSE = 0x400                   # FILE_ATTRIBUTE_REPARSE_POINT: a junction, a symlink, a mount point, a cloud stub


def is_link(path):
    """-> True for a symlink, a Windows junction or any other reparse point (os.path.islink is False for a
    junction), and for a path that cannot be examined (fail closed: it is not entered or read)."""
    try:
        st = _lstat(path)
    except OSError:
        return True
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & REPARSE)


# THE BUDGET of the source classing a packet route does (vouch, gt_farm_send.packet_file_level): past it the answer is
# L5, so a folder too big or too slow to class in full is refused, never classed by the part that was read.
SOURCE_BUDGET_SECONDS = 10.0
SOURCE_BUDGET_BYTES = 64 * 1024 * 1024


class _OverBudget(Exception):
    pass


class _Budget:
    def __init__(self):
        self.end, self.left = time.monotonic() + SOURCE_BUDGET_SECONDS, SOURCE_BUDGET_BYTES

    def spend(self, size=0):
        self.left -= size
        if self.left < 0 or time.monotonic() > self.end:
            raise _OverBudget()


def walk(root, budget=None):
    """-> (files, dirs, links, cut) under a folder. A link, junction or reparse point (file or folder) is listed in
    `links` and never entered, so no loop is possible; a folder that cannot be listed is a link too (unread). `cut`
    is True when the walk stopped at MAX_WALK_FILES."""
    files, dirs, links, todo = [], [], [], [root]
    while todo:
        d = todo.pop()
        try:
            names = sorted(os.listdir(d))
        except OSError:
            links.append(d)
            continue
        for n in names:
            if budget:
                budget.spend()
            p = os.path.join(d, n)
            if is_link(p):
                links.append(p)
            elif os.path.isdir(p):
                dirs.append(p)
                todo.append(p)
            else:
                files.append(p)
        if len(files) > MAX_WALK_FILES:
            return files[:MAX_WALK_FILES], dirs, links, True
    return files, dirs, links, False


def classify_sources(sources, vault=None, m=None, scanner=None, must_exist=True, budget=False):
    """-> (level, [reasons]) for source paths: each through level_of_path, each readable file through the secrets scan
    (a hit, or a scan that cannot run, is L5). A directory takes the highest level over itself, its folders and its
    files; a link, junction or reparse point inside it is not entered and counts at least L2 (a linked FILE's target
    is still scanned, to raise only); a walk cut short counts at least L2. A source that does not exist raises
    NoSource (must_exist) or counts as L2. Only a regular file is read; anything else counts at least L2. `budget` (a
    packet route): past SOURCE_BUDGET_SECONDS or SOURCE_BUDGET_BYTES, or with a walk cut short, the answer is L5."""
    try:
        return _classify(sources, vault, m, scanner, must_exist, _Budget() if budget else None)
    except _OverBudget:
        return "L5", ["the named sources are over the classing budget (%d s, %d MB, %d files): not all classed, so "
                      "refused" % (SOURCE_BUDGET_SECONDS, SOURCE_BUDGET_BYTES >> 20, MAX_WALK_FILES)]


def _classify(sources, vault, m, scanner, must_exist, budget):
    m = m or load_map(vault)
    level, why = None, []

    def take(lv, w):
        nonlocal level, why
        if level is None or rank(lv) > rank(level):
            level, why = lv, [w]
        elif lv == level and len(why) < 5:
            why.append(w)

    def scan(f, name):
        real = os.path.realpath(f)
        try:
            st = os.lstat(real)
        except OSError:
            st = None
        if st is None or not _regular(st):
            take(UNCLASSED, "%s: not a regular file, not read (at least L2)" % name)
            return
        if budget:
            budget.spend(st.st_size)
        lv, w = scan_level(_read_text(real) or "", scanner, real)
        if lv:
            take(lv, "%s: %s" % (name, w))

    for i, s in enumerate(sources, 1):
        p = resolve_source(s, vault)
        name = "source %d" % i                   # names are never printed (review N10): position and level only
        if not os.path.exists(p):
            if must_exist:
                raise NoSource("source %d does not exist" % i)
            take(UNCLASSED, "%s: does not exist (L2)" % name)
            continue
        lv, w = level_of_path(p, vault, m)       # the source itself: classed by its real path, link or not
        take(lv, "%s: %s (%s)" % (name, lv, w))
        if os.path.isfile(p):
            scan(p, name)
            continue
        files, dirs, links, cut = walk(p, budget)
        if cut and budget:
            raise _OverBudget()
        if cut:
            take(UNCLASSED, "%s: over %d files, not all read (at least L2)" % (name, MAX_WALK_FILES))
        for d in dirs:
            if budget:
                budget.spend()
            dl, dw = level_of_path(d, vault, m)
            if rank(dl) > rank(lv):
                take(dl, "%s: a folder at %s (%s)" % (name, dl, dw))
        for ln in links:
            if budget:
                budget.spend()
            ll, _lw = level_of_path(ln, vault, m)
            take(top(ll, UNCLASSED), "%s: a link, junction or unreadable folder, not followed (at least L2)" % name)
            if os.path.isfile(ln):
                scan(ln, name)
        for f in files:
            if budget:
                budget.spend()
            fl, fw = level_of_path(f, vault, m)
            take(fl, "%s: a file at %s (%s)" % (name, fl, fw))
            scan(f, name)
    return (level or UNCLASSED), why


# ---- the proof: every line of the packet ---------------------------------------------------

MIN_RUN = 8                       # characters: a shorter run of source lines proves nothing ("a", "n", "list")
MAX_STARTS = 64                   # places in the sources one line is tried from
SOURCE_TEXT_LIMIT = 20_000_000
ENUM_RE = re.compile(r"^(?:\d{1,5}[.)]|[-*>])\s+")     # a list number, a bullet or a quote mark the builder added
_SCAFFOLD = {}
_PROOF = {}


def _ws(text):
    return " ".join(unicodedata.normalize("NFKC", text or "").split())


def _lines(text, exact=False):
    """-> the packet's (or a file's) lines the proof walks. Normalised: each line whitespace-collapsed and NFKC-folded,
    blank ones dropped. `exact` (every hosted release): the raw lines, split on \\n only, blank (empty or
    whitespace-only) lines dropped -- the sender drops them too (gt_farm_send.render_blank_runs; the broker's
    render_passage keeps one where its source has a run), so a blank line carries nothing -- and every other line kept
    byte for byte (a trailing space or a \\r is text to prove)."""
    if exact:
        return [l for l in (text or "").split("\n") if l.strip()]
    return [l for l in (_ws(x) for x in (text or "").splitlines()) if l]


def scaffold_lines(qclass=None, exact=False):
    """-> the shipped packet scaffold (templates/packet-scaffold.json `lines`): the section headings and the return
    contract, public text shipped with gt-farm; plus `vault_answer_lines` ONLY for a packet of that class (P2 #5: a
    send of any other class cannot spell a code in passage markers and schema words). Normalised as the proof is,
    or raw for `exact`. A missing or broken file: no line is scaffold (fail closed)."""
    key = (qclass in QUESTION_CLASSES, bool(exact))
    if key not in _SCAFFOLD:
        doc = _read_json(os.path.join(os.path.dirname(HERE), "templates", "packet-scaffold.json")) or {}
        raw = list(doc.get("lines") or []) + (list(doc.get("vault_answer_lines") or []) if key[0] else [])
        _SCAFFOLD[key] = frozenset((l if exact else _ws(l)) for l in raw if isinstance(l, str) and l.strip())
    return _SCAFFOLD[key]


def _source_texts(srcs):
    """-> the text of each readable, non-empty source file (a folder: its files; links and junctions are not read), in
    order. Text past SOURCE_TEXT_LIMIT is not read, so it proves nothing."""
    out, size = [], 0
    for p in srcs:
        files = [p] if os.path.isfile(p) else walk(p)[0] if os.path.isdir(p) else []
        for f in files:
            if size > SOURCE_TEXT_LIMIT:
                return out
            t = _read_text(os.path.realpath(f) if f == p else f)
            if t:
                out.append(t)
                size += len(t)
    return out


def source_docs(srcs, exact=False):
    """-> [[line, ...]] per readable source file (_source_texts), each line as _lines gives it (normalised, or raw for
    `exact`)."""
    return [_lines(t, exact) for t in _source_texts(srcs)]


def source_lines(text):
    """-> a source file's lines as a numbered review shows them (design 46 part 2): split on \\n only, the empty
    piece after a final \\n dropped; line N is item N-1. dev/farm_review_leads.py numbers them the same way."""
    out = (text or "").split("\n")
    if out and out[-1] == "":
        out.pop()
    return out


def numbered(n, width, line):
    """-> the one form a numbered line may take: the number right-aligned to `width`, then '| ', then the line."""
    return str(n).rjust(width) + "| " + line


NUMBERED_RE = re.compile(r"\A *([1-9][0-9]{0,6})\| ")


ENUM_EXACT = re.compile(r"^([1-9][0-9]{0,3})\. (.+)$")   # exact mode: ONE block numbered 1, 2, 3 .. in a row
FENCE_LINE = "```"


def _marker(i):
    """-> the vault-answer passage marker for passage i (1-based): [A]..[Z], [AA].. (gt_vault_answer.passage_id)."""
    out = ""
    while i > 0:
        i, r = divmod(i - 1, 26)
        out = chr(ord("A") + r) + out
    return "[%s]" % out


def _enum_block(lines):
    """-> the lines with the builder's list numbers taken off, for the ONE block of consecutive lines numbered 1, 2,
    3 .. that starts at the first line numbered 1 (exact mode): a number is a position, never a free value, and a
    second block, a skipped or repeated number keeps its line as written."""
    bare = list(lines)
    start = next((i for i, l in enumerate(lines) if (ENUM_EXACT.match(l) or [None, None])[1] == "1"), None)
    if start is None:
        return bare
    k = 1
    for i in range(start, len(lines)):
        mo = ENUM_EXACT.match(lines[i])
        if not mo or mo.group(1) != str(k):
            break
        bare[i] = mo.group(2)
        k += 1
    return bare


def unproven(body, srcs, scaffold=None, stats=None, exact=False, qclass=None):
    """-> how many non-blank lines of the packet are PROVEN by nothing. A line is proven as part of a run of
    consecutive packet lines that are consecutive whole lines of one source file, the run at least MIN_RUN characters
    (a list marker the builder put in front of a line is ignored); or as a whole line of the shipped scaffold (of
    `qclass`) or of `scaffold`, the text the building script generated itself. Anything else is the writer's text.
    No section is parsed: the whole body is walked, top to bottom.
    `exact` (every hosted release; P2 #5 and fix-pass 2): lines are compared BYTE FOR BYTE with the raw source and
    scaffold lines, so a proven line cannot carry a number, a whitespace run or a folded letter; and nothing may
    repeat to spell a count: a source line proves at most once (a repeated run is the writer's), each shipped
    scaffold line counts once (the code fence twice), each builder line as often as the builder wrote it, the same
    run of source text proves once (not again from another file holding a copy), a list
    number only inside the one block numbered 1, 2, 3 .. (_enum_block), and the vault-answer markers only for that
    class, in order [A], [B] .., each once and each followed by a source run.
    `stats` (a dict) receives `source_lines` (lines proven by a source run) and `builder_lines`."""
    lines = _lines(body, exact)
    built = frozenset(_lines(scaffold, exact))
    shipped = scaffold_lines(qclass, exact) | built
    texts = _source_texts(srcs)
    docs = [_lines(t, exact) for t in texts]
    nums = None                                          # exact mode: (raw lines, {N: doc index}) per file, on demand
    index = {}
    for fi, d in enumerate(docs):
        for li, l in enumerate(d):
            at = index.setdefault(l, [])
            if len(at) < MAX_STARTS:
                at.append((fi, li))
    if exact:
        bare = _enum_block(lines)
        budget = {l: (2 if l == FENCE_LINE else 1) for l in scaffold_lines(qclass, True)}
        own = {}                                         # the builder's own lines, as often as it wrote them
        for l in _lines(scaffold, True):
            own[l] = own.get(l, 0) + 1
        markers = qclass in QUESTION_CLASSES
    else:
        bare = [ENUM_RE.sub("", l) for l in lines]
    used, used_text, next_marker, pending = set(), set(), 1, False
    i = bad = 0
    while i < len(lines):
        mo = NUMBERED_RE.match(lines[i]) if exact else None
        if mo:                                           # a numbered run: each number is that line's real number
            if nums is None:
                nums = []
                for t in texts:
                    raw, at_doc = source_lines(t), {}
                    for n, l in enumerate(raw, 1):
                        if l.strip():
                            at_doc[n] = len(at_doc)
                    nums.append((raw, at_doc))
            k, fi = _numbered_run(lines, i, int(mo.group(1)), nums, used)
            if k and tuple(lines[i:i + k]) not in used_text:
                n0 = int(mo.group(1))
                used.update((fi, nums[fi][1].get(n0 + j, ("n", n0 + j))) for j in range(k))
                used_text.add(tuple(lines[i:i + k]))
                if stats is not None:
                    stats["source_lines"] = stats.get("source_lines", 0) + k
                pending = False
                i += k
                continue
        best = 0
        for fi, li in index.get(lines[i], []) + (index.get(bare[i], []) if bare[i] != lines[i] else []):
            d, k, chars = docs[fi], 0, 0
            while i + k < len(lines) and li + k < len(d) and d[li + k] in (lines[i + k], bare[i + k]) \
                    and not (exact and (fi, li + k) in used):
                chars += len(d[li + k])
                k += 1
            if chars >= MIN_RUN and k > best and not (exact and tuple(d[li:li + k]) in used_text):
                best, at = k, (fi, li)
        if best:
            if exact:
                used.update((at[0], at[1] + j) for j in range(best))
                used_text.add(tuple(docs[at[0]][at[1]:at[1] + best]))
            if stats is not None:
                stats["source_lines"] = stats.get("source_lines", 0) + best
            pending = False
            i += best
            continue
        if pending:                                      # a marker not followed by a source run
            bad += 1
            pending = False
        line = lines[i]
        if exact and markers and re.match(r"^\[[A-Z]{1,2}\]$", line):
            if line == _marker(next_marker):
                next_marker += 1
                pending = True
            else:
                bad += 1
        elif exact and own.get(line, 0) > 0:
            own[line] -= 1
            if stats is not None:
                stats["builder_lines"] = stats.get("builder_lines", 0) + 1
        elif exact and budget.get(line, 0) > 0:
            budget[line] -= 1
        elif not exact and line in shipped:
            if stats is not None and line in built:
                stats["builder_lines"] = stats.get("builder_lines", 0) + 1
        else:
            bad += 1
        i += 1
    if pending:
        bad += 1
    return bad


def _numbered_run(lines, i, n, nums, used):
    """-> (k, file index): the longest run of packet lines from i that are numbered(n + j, W, line n + j) of ONE source
    file (W the width of its line count), no line of it used before, at least MIN_RUN characters of source text;
    (0, None) when there is none."""
    best, at = 0, None
    for fi, (raw, at_doc) in enumerate(nums):
        w = len(str(len(raw)))
        k = chars = 0
        while i + k < len(lines) and n + k <= len(raw) \
                and (fi, at_doc.get(n + k, ("n", n + k))) not in used \
                and lines[i + k] == numbered(n + k, w, raw[n + k - 1]):
            chars += len(raw[n + k - 1])
            k += 1
        if k > best and chars >= MIN_RUN:
            best, at = k, fi
    return best, at


def _sig(p):
    try:
        st = os.stat(p)
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def vouch(body, sources, vault=None, m=None, scanner=None, scaffold=None, exact=False, qclass=None):
    """-> (level, [reasons]): what the named sources vouch for, over the WHOLE packet, worked out now. The sources are
    classed with the map as it is now (a source that is gone is L2); then every line of the packet must be proven
    (`unproven`) AND at least one line must be proven by a source run or be a line the building script wrote (P2 #5:
    shipped scaffold lines alone, beside a named source, vouch for nothing), or the packet is at least L2."""
    m = m or load_map(vault)
    srcs = [resolve_source(s, vault) for s in list(sources)[:50]]
    lvl, why = classify_sources(srcs, vault, m, scanner, must_exist=False, budget=True)
    if rank(lvl) >= rank(UNCLASSED):
        return lvl, why
    key = (sha(body), tuple(srcs), tuple(_sig(p) for p in srcs), sha(scaffold or ""), bool(exact),
           qclass in QUESTION_CLASSES)
    if key not in _PROOF:
        if len(_PROOF) > 256:
            _PROOF.clear()
        stats = {}
        _PROOF[key] = (unproven(body, srcs, scaffold, stats, exact, qclass),
                       stats.get("source_lines", 0) + stats.get("builder_lines", 0))
    n, from_sources = _PROOF[key]
    if n:
        return UNCLASSED, ["%d line%s of the packet %s not text of its sources or of the shipped packet scaffold: "
                           "the writer's own text counts as L2" % (n, "" if n == 1 else "s", "is" if n == 1 else "are")]
    if not from_sources:
        return UNCLASSED, ["no line of the packet is text of its sources or a line its building script wrote (the "
                           "shipped scaffold alone vouches for nothing): counts as L2"]
    return lvl, why


STAMP_SCHEME = 2          # 2: the six levels. A stamp without it is from a build whose L3 meant "never send"
L4_SCHEME = 3             # 3: L4 means local environment details; any earlier L4 meant "has a password"


def stamp(body, level, sources=()):
    """Record, by the hash of the packet's body (no text), WHICH SOURCES the packet names, and the level they gave when
    it was stamped. The record lowers nothing by itself: packet_level classes the sources again and proves every line
    at each release, and the recorded level can only raise that. -> stamp path."""
    srcs = [os.path.abspath(os.path.expanduser(str(x))) for x in sources][:50]
    return write_private_json(os.path.join(stamp_dir(), sha(body) + ".json"),
                              {"level": norm(level) or claim_level(level) or UNCLASSED, "scheme": STAMP_SCHEME,
                               "sources": srcs,
                               "at": time.strftime("%Y-%m-%dT%H:%M:%S")})


def stamped(body):
    """-> (level, record) of the packet's stamp, or (None, None); the level is read as a claim (unknown or L6 is L5).
    L3 needs an int equal to STAMP_SCHEME or L4_SCHEME, and L4 needs an int equal to L4_SCHEME; otherwise each is read as L5."""
    doc = _read_json(os.path.join(stamp_dir(), sha(body) + ".json"))
    lv = claim_level(doc.get("level")) if doc else None
    if lv is None:
        return None, None
    scheme = doc.get("scheme")
    if lv == "L3" and (type(scheme) is not int or scheme not in (STAMP_SCHEME, L4_SCHEME)):
        lv = "L5"
    if lv == "L4" and (type(scheme) is not int or scheme != L4_SCHEME):
        lv = "L5"
    return lv, doc


def unstamp(body):
    try:
        os.remove(os.path.join(stamp_dir(), sha(body) + ".json"))
    except OSError:
        pass


def packet_level(body, vault=None, claim=None, scanner=None, m=None, sources=None, scaffold=None, qclass=None, exact=True,
                 stamps=True, floor=None, shown=None):
    """-> (level, [reasons]), worked out now over the whole packet. Base: what its sources vouch for (`vouch`: the
    stamp's recorded sources and any `sources` the building script names), else unclassed L2. Raised by the stamp's
    recorded level, by `claim` (a script-derived level of the material an agent will read; it never lowers) and by
    what the text shows. The caller's word (--public) is never a claim: it cannot lower a packet.
    `qclass` picks that class's scaffold lines; `exact` (the default since fix-pass 2, as every hosted release
    uses it) makes the proof byte for byte with nothing repeated (see unproven); exact=False is the old normalised
    proof, kept only for a caller that asks for it. `stamps` False (the broker's packet route, design 46 part 2 N4):
    no stamp file is read; the sources are only the ones the caller names. `claim` is read through claim_level (L6 and
    unknown words are L5); `floor` is (level, [reasons]) this code worked out itself from the maps, so it may be L6.
    `shown` keeps only L4 term rules whose terms occur in the text really sent after the caller's scrub; all checks still run on `body`."""
    m = m or load_map(vault)
    st, doc = stamped(body) if stamps else (None, None)
    srcs = [x for x in list(sources or []) + list((doc or {}).get("sources") or []) if isinstance(x, str) and x]
    if srcs:
        base, why = vouch(body, srcs, vault, m, scanner, scaffold, exact, qclass)
        if st and rank(st) > rank(base):
            base, why = st, ["stamped %s from its sources" % st]
    else:
        base, why = top(st, UNCLASSED), ["unclassed (no sources named): counts as L2"]
    cl = claim_level(claim)
    if cl and rank(cl) > rank(base):
        base, why = cl, ["the material it works on is classed %s by script" % cl]
    if floor and floor[0] and rank(floor[0]) > rank(base):
        base, why = floor[0], list(floor[1])
    if shown is not None:
        m = dict(m)
        m["terms"] = [rule for rule in m.get("terms", [])
                      if rule.get("level") != "L4" or rule["term"].lower() in shown.lower()]
    tl, tw = level_of_text(body, vault, m, scanner)
    if tl and rank(tl) > rank(base):
        return tl, tw
    return base, why


# ---- the typed question: strict is the only mode ---------------------------------------------

SCOPED, STRICT = "scoped", "strict"
QUESTION_MAX = 300
QUESTION_CLASSES = ("vault-answer",)          # the classes whose scaffold lines count (the trusted dispatch's, never the request)


def canon_question(q):
    """-> the ONE canonical form of a question, or None when it cannot be one: NFC, ASCII spaces and tabs
    collapsed to one space, stripped; any other whitespace (a line break included) or any control, format,
    private-use, surrogate or unassigned character refuses; empty or over QUESTION_MAX characters refuses."""
    if not isinstance(q, str):
        return None
    q = unicodedata.normalize("NFC", q)
    for c in q:
        if c in " \t":
            continue
        cat = unicodedata.category(c)
        if cat[0] in ("C", "Z") or c.isspace():
            return None
    q = re.sub(r"[ \t]+", " ", q).strip()
    return q if 0 < len(q) <= QUESTION_MAX else None


def question_policy(cfg=None):
    """-> "strict", always. A typed question is writer text (L2): it goes to a hosted engine only inside an L2 window
    or through the reviewed-corpus route, and no setting or file lowers that. TEMPORARY STUB (unit U8): the broker
    still asks; the broker unit removes the call, then this stub and SCOPED go too."""
    return STRICT


# ---- the one check ----------------------------------------------------------------------

def decide(level, accepts, local, window_id=None, standing=False, why=()):
    """-> (ok, why, window id or None). THE level check. `accepts`: the class's highest hosted level (None: no
    class, the level rules alone). `window_id` (0.23.0, U10): the owner's L2 window the CALLER already holds from the
    unlock authority (gt_farm_broker: farm_window_status, kept in the authority's memory only, spent with
    farm_window_take); L2 is allowed under that id and under nothing else. Only the broker passes it: no session sends
    to a hosted engine (the in-session hosted wire and the L2 window file were removed in 0.23.0)."""
    if local:
        return True, "", None
    if level not in LEVELS:             # a word this build does not know is never sent
        level = "L5"
    if level in LOCAL_ONLY:             # before accepts, the window and the standing permission
        return False, ("the packet is %s, which never goes to a hosted engine; send it to a local "
                       "engine or keep it with Claude (%s)" % (label(level), set_by(level, why))), None
    if accepts is not None and rank(level) > rank(accepts):
        return False, ("the packet is %s and this class takes up to %s on a hosted engine (ladder table "
                       "`max_level`)" % (label(level), label(accepts))), None
    if level == "L2" and window_id is not None:
        return True, "L2 private inside the owner's window %s (gt unlock)" % window_id, window_id
    if level == "L2" and standing:      # only the broker passes it, for an engine the signed manifest names
        return True, "L2 private under the owner's signed standing permission", None
    if level == "L2":
        return False, ("the packet is L2 private, which goes to a hosted engine only through the broker, inside a "
                       "window the owner opens with gt_farm_approve.py window, or with the owner's approval of its "
                       "exact bytes"), None
    return True, "", None


# ---- held results -----------------------------------------------------------------------

def _inside(path, root):
    root = os.path.realpath(root)
    p = os.path.realpath(path)
    return p.startswith(root.rstrip(os.sep) + os.sep)


def _inside_review(path):
    return _inside(path, review_dir())


def purge_held_for_packet(packet_path):
    """Delete every held result whose record names this packet file (gt_farm_batch: no stdout parsing needed)."""
    want = os.path.abspath(packet_path)
    d = review_dir()
    try:
        names = os.listdir(d)
    except OSError:
        return 0
    hit = [os.path.join(d, n) for n in names if n.endswith(".json")
           and (_read_json(os.path.join(d, n)) or {}).get("packet") == want]
    return purge_held(hit)


def purge_held(paths):
    """Delete held results (the .json, its .view.md, any .claim-*), but ONLY inside the farm review dir.
    Accepts either the .json or the .view.md path. -> number of files deleted."""
    gone = 0
    for p in paths or []:
        if not p or not _inside_review(p):
            continue
        base = p[:-len(".view.md")] if p.endswith(".view.md") else p[:-len(".json")] if p.endswith(".json") else p
        d = os.path.dirname(base)
        cands = [base + ".json", base + ".view.md"]
        try:
            stem = os.path.basename(base) + ".json.claim-"
            cands += [os.path.join(d, n) for n in os.listdir(d) if n.startswith(stem)]
        except OSError:
            pass
        for c in cands:
            if _inside_review(c) and os.path.isfile(c):
                try:
                    os.remove(c)
                    gone += 1
                except OSError:
                    pass
    return gone


# ---- the decisions made in this process (for the send count, the log and the held tag) --------------

_RELEASED = {}


def note_release(body, sent_body, engine_name, level, window_id):
    _RELEASED[(sha(body), engine_name)] = (level, window_id)
    _RELEASED[(sha(sent_body), engine_name)] = (level, window_id)
    append_log({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "event": "hosted release", "packet": sha(body)[:16],
                "level": level, "engine": engine_name, "window": window_id})


def released(body, engine_name):
    return _RELEASED.get((sha(body), engine_name), (None, None))
