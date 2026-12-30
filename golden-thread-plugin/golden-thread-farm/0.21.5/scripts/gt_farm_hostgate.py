"""gt_farm_hostgate.py -- the per-request gate for hosted vault answers: preconditions P1 to P4 (0.23.0, unit U0).

Design rev 4 ("Preconditions"): the gate checks each precondition before EVERY hosted request; if any fails, hosted
vault answers are off. The broker (gt_farm_broker.py) calls check() first in op_hosted, before the body is built, on
every route (unattended, window, approved), and first in op_packet. The doctor reports the same conditions
(gt_doctor.py --only hosted-p4); this gate is what enforces them.

    P1  sandbox mode is on: gt's `sandbox_mode on` (vault-config.json), an OS sandbox on this platform (macOS, Linux,
        WSL2: so off on native Windows and WSL1, R9), and Claude Code's sandbox booleans as gt sets them
        (gt_sandbox.SANDBOX_BOOLS: enabled, no unsandboxed retry, fail if unavailable), managed settings winning, and
        the managed filesystem layer not disabled; and (checked after P4's keys check, reported as P1) gt's sandbox
        holds as gt_sandbox.py apply writes it: no plan entry missing from the user settings and no loosening in the
        user or managed settings (gt_sandbox.hosted_problems, the same list gt_sandbox.py check reports as drift: an
        excludedCommands entry runs outside the sandbox, so with ["docker"] a steered session could mount the keys
        folder into a container; Unix sockets, Mach lookups, Apple events, weaker modes, a ripgrep override, the
        filesystem layer off, the proxy ports, an allowWrite / allow rule / additionalDirectories entry re-opening a
        denied region, compared without case on macOS and Windows, a glob judged from its last whole folder name);
        and, last, Claude Code's own answer (`claude sandbox status`) shows its sandbox enabled, strict mode on and
        filesystem policy "strict" (Claude Code skips a whole settings file that has one value its schema rejects;
        no answer refuses). Quick Ask's check_held applies the same tests.
    P2  unlock is on with an approval factor enrolled. `strict`: a platform factor (Touch ID / Windows Hello;
        gt_integrity.platform_enrolled), never a code. `standard` (design 21 decision 2, owner 2026-11-23): any
        enrolled factor, the platform one where present, otherwise an authenticator code (TOTP); approval_factor names
        it and the approval prompt says which kind of check it is. (P3 takes a manifest signed with an
        authenticator code too, so a TOTP-only machine can have hosted rows; strict does not.)
    P3  hosted rows come only from the signed manifest: it loads and its signature holds (gt_farm_corpus_lib
        .load_current), every signed row's key is a regular FILE directly in ~/.claude/golden-thread/farm/keys/
        (gt_farm_corpus_lib.key_ref_of: a Keychain or token-store reference, a link, a missing file are refused, the
        key-source rule unchanged), and the engine asked for IS its signed row (name, base_url, model, key file).
    P4  the keys folder is read-denied for the session: under a sandbox.filesystem.denyRead entry that no allowRead
        entry re-opens (gt_sandbox._reopens), and under a Read(...) deny rule for the file tools; and no provider host
        (every signed row's host, gt_farm_egress.FAMILY_HOSTS, the shipped and the vault's first-party lists) is on
        sandbox.network.allowedDomains, a WebFetch allow rule, or gt-vault net_fetch's io_fetch_allow, and net_fetch
        is not in open mode (lockdown insecure).

ONCE PER REQUEST, FAIL CLOSED. Each settings file (vault-config.json, ~/.claude/settings.json, every managed settings
file) is read once per check and never cached between checks, so a change takes effect on the next request. The one
cached input is Claude Code's status answer, reused only while the user and managed settings files, the managed
preferences plist and the claude binary are unchanged, and for at most gt_sandbox.STATUS_TTL seconds (the
applied-sandbox test judges these same objects; gt_sandbox.plan reads the vault path and sandbox_vault_reads itself,
as apply did, and gt's sandbox state file for a withheld boolean). A missing
user settings file fails P1; an unreadable or damaged one, a damaged managed file, and ANY error while checking is a
GateError: there is no path through this module that passes on an exception.

SCOPE OF "THE SESSION'S SETTINGS". The broker serves every session of this user and does not know which folder a
session started in, so it reads the settings every session shares: the user file and the managed files. Project files
(.claude/settings*.json in a repository) are not attributed; gt sandbox mode denies the file tools and the shell
writes to them (gt_sandbox.SETTINGS_FILE_RULES, the sandbox's protected paths), so a steered session cannot add one,
and the doctor's hosted-p4 rows read them for the folder it runs in. A Read deny rule written relative to a session's
folder is not counted (it would not hold in another folder).

Never reads a key file's contents (key_ref_of only stats it); never prints. Standard library only, plus gt core's
gt_sandbox, gt_integrity, gt_io_policy and gt_unlock_policy, found the way gt_farm_corpus_lib finds gt core. The
per-engine approval settings, the owner's trusted engines and engine_policy (end of file) read the farm service table
through gt_farm_send.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import shlex
import sys
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import gt_farm_levels as LV                               # noqa: E402 -- standard library only; the one list of levels

FIRST_PARTY_FILE = "first-party-hosts.tsv"
MANAGED = None          # None: gt_sandbox.managed_paths(); a test sets a list (never the machine's own files)
_GLOB = re.compile(r"(?<!\\)[*?\[]")
_HOST = re.compile(r"\A(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
_ABSENT = object()


class GateError(Exception):
    """A hosted precondition does not hold (or could not be checked): hosted vault answers are off for this
    request. The message names the precondition (P1..P4) and never holds key bytes."""


def _cl():
    import gt_farm_corpus_lib as CL
    return CL


def _sb():
    return _cl()._core("gt_sandbox")


def _io():
    return _cl()._core("gt_io_policy")


def _read_json(path, required=False):
    """-> the JSON object in `path`; _ABSENT when the file does not exist (and is not `required`). Anything else (not
    readable, not JSON, not an object) raises GateError."""
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
    except FileNotFoundError:
        if required:
            raise GateError("P1: %s is missing, so Claude Code's sandbox is not on" % path)
        return _ABSENT
    except (OSError, ValueError) as e:
        raise GateError("%s cannot be read as JSON (%s)" % (path, type(e).__name__))
    if not isinstance(d, dict):
        raise GateError("%s is not a JSON object" % path)
    return d


def _dig(d, dotted):
    for part in dotted.split("."):
        if not isinstance(d, dict):
            return None
        d = d.get(part)
    return d


def _norm(p):
    return _sb().fold_case(os.path.realpath(p))         # gt_sandbox.FOLD: one case rule (APFS, NTFS)


def _under(path, root):
    a, b = _norm(path), _norm(root)
    return a == b or a.startswith(b.rstrip(os.sep) + os.sep)


def _host_match(entry, host):
    """True when an allow-list entry lets a request reach `host`, a subdomain of it, or a parent of it (the doctor's
    p4-net rule)."""
    e = str(entry or "").strip().lower().rstrip(".")
    if e == "*":
        return True
    if e.startswith("*."):
        e = e[2:]
    return bool(e) and (host == e or host.endswith("." + e) or e.endswith("." + host))


PROFILES = ("standard", "strict")
DEFAULT_PROFILE = "standard"


def profile(cfg):
    """The gate profile from gt's config (`hosted_gate`). `standard` (the default): P2 and P3 only, so an ordinary user
    can use a remote engine; `strict`: P1 to P4 as in design rev 4, for paranoid and for anyone who wants it. A value
    that is neither is read as `strict`: a typo fails to the stricter profile, never the looser one."""
    v = (cfg or {}).get("hosted_gate")
    if v is None:
        return DEFAULT_PROFILE
    v = str(v).strip().lower()
    return v if v in PROFILES else "strict"


def _cfg(home):
    """gt's own config (vault-config.json), read once. {} when the file does not exist."""
    cfg = _read_json(_sb().config_path(home))
    return {} if cfg is _ABSENT else cfg


def _docs(home):
    """Claude Code's settings files for this request: the user file first, the managed files after it (later entries
    win a boolean; lists merge). Only the strict profile reads them."""
    sb = _sb()
    docs = [(sb.claude_dir(home), _read_json(sb.settings_path(home), required=True))]
    for f in (MANAGED if MANAGED is not None else sb.managed_paths()):
        d = _read_json(f)
        if d is not _ABSENT:
            docs.append((os.path.dirname(f), d))
    return docs


def _load(home):
    """The ONE read of every settings file for this request. -> (cfg, [(anchor, settings dict)])."""
    return _cfg(home), _docs(home)


def _p1(cfg, docs):
    sb = _sb()
    mode = sb.platform_mode()
    if not sb.os_sandbox_supported(mode):
        raise GateError("P1: Claude Code has no OS sandbox on %s, so hosted vault answers are off here" % mode)
    v = cfg.get("sandbox_mode")
    if not (isinstance(v, str) and v.strip().lower() == "on"):
        raise GateError("P1: gt sandbox mode is off (gt_settings.py set sandbox_mode on)")
    for name, want in sb.SANDBOX_BOOLS:
        have = None
        for _a, d in docs:
            x = _dig(d, "sandbox." + name)
            if isinstance(x, bool):
                have = x
        if have is not want:
            raise GateError("P1: Claude Code's sandbox.%s is %s, not %s (gt_sandbox.py apply)"
                            % (name, json.dumps(have), json.dumps(want)))
    for _a, d in docs[1:]:
        if _dig(d, "sandbox.filesystem.disabled") is True:
            raise GateError("P1: managed settings turn the sandbox's filesystem layer off")


PLATFORM_FACTORS = ("touchid", "hello")
CHECK_NAMES = {"touchid": "Touch ID", "hello": "Windows Hello", "totp": "an authenticator code (TOTP)"}


def enrolled_factors(home=None):
    """-> the approval factors enrolled with gt unlock ON, in the authority's order of preference (Touch ID, Windows
    Hello, then an authenticator code): [] when unlock is off or nothing is enrolled. Reads gt unlock's enrolment
    record (public data only) the way gt_integrity.unlock_record does."""
    GI = _cl()._gi()
    if not GI.unlock_enabled(home):
        return []
    UP = _cl()._core("gt_unlock_policy")
    d = GI.read_json(os.path.join(UP.unlock_home(GI.home_dir(home)), "enrolment.json")) or {}
    f = d.get("factors") if isinstance(d, dict) else None
    f = f if isinstance(f, dict) else {}
    return [n for n in ("touchid", "hello", "totp") if isinstance(f.get(n), dict)]


def approval_factor(home=None, prof=None):
    """P2 (design 21 decision 2, owner 2026-11-23). -> the factor the owner approves a hosted send with: a platform
    factor (Touch ID / Windows Hello) where one is enrolled; under `standard` otherwise an authenticator code (TOTP, as
    gt unlock enrols it). `strict` accepts a platform factor only (gt_integrity.platform_enrolled, as before). Raises
    GateError("P2: ...") when the profile's factor is not enrolled with unlock on."""
    prof = profile(_cfg(home)) if prof is None else prof
    if prof != "standard":
        if not _cl()._gi().platform_enrolled(home):
            raise GateError("P2: no platform factor (Touch ID or Windows Hello) is enrolled with unlock on; hosted_gate "
                            "strict accepts no authenticator code")
        name, _rec = _cl()._gi().unlock_record(home)
        return name
    names = enrolled_factors(home)
    for n in names:
        if n in PLATFORM_FACTORS:
            return n
    if "totp" in names:
        return "totp"
    raise GateError("P2: no approval factor is enrolled with gt unlock on (Touch ID, Windows Hello, or an "
                    "authenticator code: gt_unlock.py enroll totp)")


def check_name(factor):
    """-> the words a prompt uses for the kind of check ("Touch ID", "an authenticator code (TOTP)")."""
    return CHECK_NAMES.get(factor, "gt unlock")


def _p2(home, prof="strict"):
    return approval_factor(home, prof)


def _key_gone(CL, ref, kd, home):
    """-> True only when `ref` is a bare file name, the keys folder `kd` is there and the file system says nothing at
    all is at that name in it. Anything else about a key -- another kind of reference, a path, a link, a folder, a
    name that cannot be examined -- is judged as before."""
    if not isinstance(ref, str) or ref in ("", ".", "..") or ":" in ref or ref != os.path.basename(ref) \
            or ref in CL.TOKEN_STORE_REFS or not os.path.isdir(kd):
        return False
    try:
        os.lstat(CL.key_path(ref, home))
    except FileNotFoundError:
        return True
    except OSError:                         # denied, or not examinable: that is not "missing"
        return False
    return False


def _p3(eng, home):
    CL = _cl()
    try:
        cur = CL.load_current(home)
    except CL.CorpusError as e:
        raise GateError("P3: no usable signed farm manifest (%s)" % str(e)[:120])
    m = cur["manifest"]
    kd = CL.keys_dir(home)
    asked = eng.get("name") if isinstance(eng, dict) else None
    for r in m.get("rows") or []:
        ref = r.get("key_ref")
        try:
            if r.get("name") != asked and _key_gone(CL, ref, kd, home):
                continue        # ANOTHER row's key file is simply not there: that engine's fault, not this request's
            if isinstance(ref, str) and (ref in CL.TOKEN_STORE_REFS or ref.startswith("keychain:")):
                ok = True
            else:
                ok = isinstance(ref, str) and CL.key_ref_of(CL.key_path(ref, home), home) == ref
        except CL.CorpusError as e:
            raise GateError("P3: signed row %s: %s" % (r.get("name"), str(e)[:120]))
        if not ok:
            raise GateError("P3: signed row %s does not name a key file in %s" % (r.get("name"), kd))
    if eng is not None:
        row = CL.row_by_name(m, eng.get("name")) if isinstance(eng, dict) else None
        if row is None or eng.get("manifest_row") != row:
            raise GateError("P3: the engine is not a row of the current signed farm manifest")
        if (eng.get("base_url") != row["base_url"] or eng.get("model") != row["model"]
                or not isinstance(eng.get("key_file"), str)
                or _norm(eng["key_file"]) != _norm(CL.key_path(row["key_ref"], home))):
            raise GateError("P3: the engine's address, model or key file is not its signed row's")
        if (eng.get("api") != row["api"] or eng.get("origin") != row["origin"]
                or eng.get("hf_repo") != row["hf_repo"] or eng.get("provider") != row["provider"]):
            raise GateError("P3: the engine's api, origin, Hugging Face repo or provider is not its signed row's")
    return cur


def _rule_target(sb, inner, anchor, home):
    """-> the absolute path a Read(...) rule names, or None when it is relative to a session's folder (not counted)
    or a glob the gate cannot judge."""
    for suffix in ("/**", "/*", "**"):
        if inner.endswith(suffix):
            inner = inner[:-len(suffix)]
            break
    if not inner.startswith(("/", "~")):
        return None
    p = sb._entry_path(inner, "rule", anchor, home, h=home)
    if not p or _GLOB.search(p):
        return None
    return re.sub(r"\\([\[\]*?!#])", r"\1", p)


def _p4_keys(docs, home):
    _denied(docs, home, _cl().keys_dir(home), "P4", "the farm keys folder")


def _applied(docs, home, tag):
    """gt's sandbox must hold as gt_sandbox.py apply writes it: every entry the plan wants is in the user settings
    (the keys, held-request and digest-key read-denies, and the write-denies on gt's home, settings.json and
    vault-config.json), and nothing in the user or managed settings loosens it (gt_sandbox.loosening: an
    excludedCommands entry, a Unix-socket, Mach-lookup or Apple-events allowance, a weaker mode, the filesystem layer
    off, an allowWrite, allow rule or additionalDirectories entry re-opening a denied region, ...). One list, kept in
    gt_sandbox (hosted_problems), shared with gt_sandbox.py check and the doctor's hosted-p4 rows."""
    probs = _sb().hosted_problems(docs[0][1], [(a, d) for a, d in docs[1:]], h=home)
    if probs:
        fix = "" if tag == "held" else (" (gt_sandbox.py apply restores a missing entry; remove a loosening setting "
                                        "yourself; gt_sandbox.py check lists them)")
        raise GateError("%s: gt's sandbox does not hold as applied%s: %d problem(s), first: %s"
                        % (tag, fix, len(probs), probs[0][:300]))


def _live(home, tag):
    """Claude Code's own answer (`claude sandbox status`, gt_sandbox.claude_status_cached): its sandbox enabled, strict
    mode on, filesystem policy "strict". Claude Code skips a whole settings file with one value its schema rejects,
    so every entry above can read as holding while no sandbox runs; and with sandbox.filesystem.disabled unset, a
    remote config could relax the filesystem policy. No answer (claude not found, a timeout) refuses."""
    sb = _sb()
    managed = MANAGED if MANAGED is not None else sb.managed_paths()
    why = sb.claude_status_problem(sb.claude_status_cached(h=home, managed=managed))
    if why:
        raise GateError("%s: %s" % (tag, why))


def held_paths(home=None):
    """Quick Ask: gt-farm's broker folder parts that hold a held request's bytes and the audit digest key (the same
    paths as gt_farm_broker.PENDING_DIR / DIGEST_KEY and gt core's gt_sandbox.farm_broker_private)."""
    broker = os.path.join(os.path.abspath(home or os.path.expanduser("~")), ".claude", "golden-thread", "broker")
    return os.path.join(broker, "pending"), os.path.join(broker, "digest.key")


def check_held(home=None):
    """Quick Ask: raise GateError unless the held requests folder and the digest key are read-denied exactly as the
    keys folder must be (sandbox.filesystem.denyRead, nothing re-opening them, a Read(...) deny rule). A machine
    upgraded without re-running the sandbox apply is refused, naming the fix. Any error: refused (fail closed)."""
    try:
        home = os.path.abspath(home or os.path.expanduser("~"))
        if profile(_cfg(home)) == "standard":
            return                                          # the held folder's read-deny is strict-profile hardening
        docs = _docs(home)
        pending, digest = held_paths(home)
        _denied(docs, home, pending, "held", "the farm broker's held requests folder")
        _denied(docs, home, digest, "held", "the farm broker's digest key")
        _applied(docs, home, "held")
        _live(home, "held")
    except GateError as e:
        raise GateError("%s; run python3 <gt scripts>/gt_sandbox.py apply" % e)
    except Exception as e:                                  # noqa: BLE001 -- fail closed
        raise GateError("the held-request read-deny could not be checked (%s); run python3 <gt scripts>/gt_sandbox.py "
                        "apply" % type(e).__name__)


def _denied(docs, home, kd, tag, what):
    """`kd` (a folder or a file) must be under a sandbox.filesystem.denyRead entry that no allowRead re-opens, and
    under a Read(...) deny rule for the file tools. Raises GateError("<tag>: ...")."""
    sb = _sb()
    deny, allow, rules, read_all = [], [], [], False
    for anchor, d in docs:
        for key, bucket in (("sandbox.filesystem.denyRead", deny), ("sandbox.filesystem.allowRead", allow)):
            for e in _dig(d, key) or []:
                p = sb._entry_path(e, "sandbox", anchor, home, h=home)
                if p:
                    bucket.append(p)
        for rule in _dig(d, "permissions.deny") or []:
            m = re.fullmatch(r"\s*Read(?:\((.*)\))?\s*", str(rule))
            if not m:
                continue
            inner = (m.group(1) or "").strip()
            if inner in ("", "*", "**", "//**", "/**"):
                read_all = True
                continue
            p = _rule_target(sb, inner, anchor, home)
            if p:
                rules.append(p)
    if not any(_under(kd, p) for p in deny if not _GLOB.search(p)):
        raise GateError("%s: %s %s is not under sandbox.filesystem.denyRead" % (tag, what, kd))
    for p in allow:
        lit = sb.glob_literal(p)[0]                         # cut back to a whole folder name
        if sb._reopens(p, [kd]) or (lit and _under(lit, kd)):
            raise GateError("%s: sandbox.filesystem.allowRead entry %s re-opens %s" % (tag, p, what))
    if not read_all and not any(_under(kd, p) for p in rules):
        raise GateError("%s: no Read(...) deny rule covers %s %s for the file tools" % (tag, what, kd))


def _first_party(cfg):
    """-> the hosts of the shipped first-party list and of the configured vault's (both: a vault list cannot hide a
    shipped host from this check)."""
    files = [os.path.join(os.path.dirname(HERE), "templates", FIRST_PARTY_FILE)]
    vp = cfg.get("vault_path")
    if isinstance(vp, str) and vp.strip():
        files.append(os.path.join(os.path.expanduser(vp.strip()), FIRST_PARTY_FILE))
    hosts = set()
    for p in files:
        try:
            with open(p, encoding="utf-8") as fh:
                lines = fh.read().splitlines()
        except FileNotFoundError:
            continue
        except (OSError, UnicodeDecodeError) as e:
            raise GateError("P4: the first-party list %s cannot be read (%s)" % (p, type(e).__name__))
        for line in lines:
            h = line.split("\t")[0].strip().lower()
            if h and not h.startswith("#") and _HOST.match(h):
                hosts.add(h)
    return hosts


def _p4_net(cfg, docs, cur, home):
    import gt_farm_egress as EG
    hosts = set(EG.FAMILY_HOSTS) | _first_party(cfg)
    for r in cur["manifest"].get("rows") or []:
        h = (urllib.parse.urlsplit(str(r.get("base_url") or "")).hostname or "").lower().rstrip(".")
        if h:
            hosts.add(h)
    entries = []
    for _a, d in docs:
        entries += [(str(e), "sandbox.network.allowedDomains") for e in _dig(d, "sandbox.network.allowedDomains") or []]
        for rule in _dig(d, "permissions.allow") or []:
            s = str(rule).strip()
            if s == "WebFetch":
                entries.append(("*", "a WebFetch allow rule (every domain)"))
            m = re.fullmatch(r"WebFetch\(domain:(.+)\)", s)
            if m:
                entries.append((m.group(1).strip(), "a WebFetch allow rule"))
    fa = cfg.get("io_fetch_allow")
    for e in (fa if isinstance(fa, list) else str(fa or "").split(",")):
        if isinstance(e, str) and e.strip():
            entries.append((e.strip(), "io_fetch_allow (gt-vault net_fetch)"))
    for entry, where in entries:
        hit = sorted(h for h in hosts if _host_match(entry, h))
        if hit:
            raise GateError("P4: %s %s reaches the provider host %s" % (where, entry, hit[0]))
    if _io().current_mode(home) == "open":
        raise GateError("P4: gt-vault net_fetch is in open mode (lockdown insecure) and reaches every provider host")


def code_signature_refused(signature, home=None):
    """-> True when `signature` was made with an authenticator code and hosted_gate is strict, which takes a platform
    factor only -- including for a signature made before the switch to strict."""
    return isinstance(signature, dict) and signature.get("factor") == "totp" and profile(_cfg(home)) != "standard"


def check(eng=None, home=None):
    """-> the current signed manifest (gt_farm_corpus_lib.load_current) when P1, P2, P3 and P4 all hold for a hosted
    request to `eng` (the broker's engine dict; None checks every signed row and no engine). Raises GateError naming
    the first precondition that fails, and on ANY error while checking (fail closed)."""
    try:
        home = os.path.abspath(home or os.path.expanduser("~"))
        cfg = _cfg(home)
        if profile(cfg) == "standard":
            # P1 (the OS sandbox) and P4 (the keys folder read-denied, no provider host on an allow list) are the
            # strict profile's hardening. What stays: an approval factor enrolled (P2: a platform factor where one is
            # enrolled, else an authenticator code) and the row is the signed manifest's with its key a file there
            # (P3), then the broker's own rules (data levels, the owner's approval or window, results untrusted).
            _p2(home, "standard")
            return _p3(eng, home)
        docs = _docs(home)
        _p1(cfg, docs)
        _p2(home, "strict")
        cur = _p3(eng, home)
        if code_signature_refused(cur.get("signature"), home):
            raise GateError("P2: the farm manifest is signed with an authenticator code, which hosted_gate strict does "
                            "not accept; sign it again with Touch ID or Windows Hello")
        if any(_cl().elsewhere(r.get("key_ref")) for r in cur["manifest"].get("rows") or []):
            raise GateError("P4: a signed row's key is outside the keys folder (a sign-in, the Keychain or the farm "
                            "folder), which the strict profile cannot read-deny; use the standard profile")
        _p4_keys(docs, home)
        _applied(docs, home, "P1")
        _p4_net(cfg, docs, cur, home)
        _live(home, "P1")                             # last: the one check that may start a process
        return cur
    except GateError:
        raise
    except Exception as e:                                  # noqa: BLE001 -- fail closed: no error is a pass
        raise GateError("the hosted preconditions could not be checked (%s)" % type(e).__name__)


# ---- per-engine approval settings (design 21, owner decision 2026-11-23) --------------------------------------------
# Three optional cells of a hosted row in the farm service table:
#   approval        each (the default): every held send is approved by its exact bytes; windows may still be opened.
#                   window: you approve this engine by timed windows (gt_farm_approve.py window).
#                   off: a send whose level is L1 or lower goes without asking each time (a farm packet file: only
#                   L0 public). L2 to L6 keep their rules
#                   (L3, L4, L5 and L6 never; L2 only inside a window or on approval of its exact bytes). The scrub, the
#                   credential scan, the level release, the byte budget (window_bytes, else WINDOW_DEFAULT_BYTES, per send), the
#                   rate check and the spend cap all still run, and the reply stays untrusted.
#   window_minutes  the minutes the window prompt offers for this engine (1 to WINDOW_MAX_MIN).
#   window_bytes    the byte budget the window prompt offers (1 to WINDOW_MAX_BYTES); with `off`, the per-send budget.
# ONLY THE OWNER'S WRITE PATH SETS THEM. A cell is honoured only while every table file it is read from (the table and
# this machine's override) holds exactly the bytes gt_farm_table_write.py last wrote there after a person at a
# terminal confirmed it (its owner stamp, ~/.claude/golden-thread/farm/table-stamps.json), and those are the files
# confirmed together (_set_problem: a lost or renamed override counts as a change). Edited any other way, the
# table's settings fall back to the stricter: `off` reads as `each`, and a window length or budget is honoured only
# where it is SMALLER than the authority's default. A session never sets or raises them.
# NOTE (v23): the broker has no public-material proof yet, so every packet it builds is at least L2 and `off` changes
# nothing until the v23.1 proof lands; the setting and its limits are built and tested now.
APPROVAL_MODES = ("each", "window", "off")
OFF_LEVELS = ("L0", "L1")                 # the only levels `off` carries
WINDOW_DEFAULT_MIN = 30                   # gt_unlockd_methods.FARM_WINDOW_DEFAULT_MIN (a test pins the two)
WINDOW_DEFAULT_BYTES = 262144             # gt_unlockd_methods.FARM_WINDOW_DEFAULT_BYTES
WINDOW_MAX_MIN = 240                      # gt_unlockd_methods.FARM_WINDOW_MAX_MIN
WINDOW_MAX_BYTES = 16 * 1024 * 1024       # gt_unlockd_methods.FARM_MAX_BYTES
STAMP_REL = (".claude", "golden-thread", "farm", "table-stamps.json")
_WHOLE = re.compile(r"\A[1-9][0-9]{0,8}\Z")


def stamp_path():
    return os.path.join(os.path.expanduser("~"), *STAMP_REL)


def stamp_key(path):
    return os.path.normcase(os.path.realpath(path))


def read_stamp_file():
    """-> (tables, sets) from the owner stamp: {table key: sha256 of the bytes confirmed there} and {table key: the key
    of the override confirmed with it, "" for none}. ({}, {}) when it is missing or damaged (nothing is
    owner-written)."""
    try:
        with open(stamp_path(), encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return {}, {}
    out = []
    for part in ("tables", "sets"):
        t = d.get(part) if isinstance(d, dict) else None
        out.append({k: v for k, v in t.items() if isinstance(k, str) and isinstance(v, str)}
                   if isinstance(t, dict) else {})
    return tuple(out)


def _holds(tables, path, data):
    import hashlib
    return tables.get(stamp_key(path)) == hashlib.sha256(data).hexdigest()


def file_written(path, tables=None):
    """True when this one file holds the bytes gt_farm_table_write.py last wrote there. It says nothing of the OTHER
    table files, so it never decides what a mark is worth: owner_written and read_table_set do."""
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        return False
    return _holds(read_stamp_file()[0] if tables is None else tables, path, data)


def _set_problem(files, blobs):
    """-> "" when `files` (table_files: the table, then this machine's override when it exists) are the ones the owner
    confirmed together and `blobs` {file: bytes} are what was confirmed in each; else why not. An override that was
    confirmed and is now gone, or is no longer this machine's by name, fails here: losing it must not bring back what
    the shared table says."""
    if not files:
        return "no table file was named to gt_farm_table_write.py's stamp"
    tables, sets = read_stamp_file()
    base = stamp_key(files[0])
    now = stamp_key(files[1]) if len(files) > 1 else ""
    was = sets.get(base)
    if was and was != now:
        return ("the override you confirmed with this table through gt_farm_table_write.py (%s) is not read now: it "
                "is missing, or this machine's name changed" % was)
    for p in files:
        if not _holds(tables, p, blobs[p]):
            return "%s was changed outside gt_farm_table_write.py, or never written by it" % p
    if was is None:
        return "gt_farm_table_write.py has not recorded which table files you confirmed"
    if was != now:
        return "this machine's override was never confirmed with this table through gt_farm_table_write.py"
    return ""


def _read_bytes(files):
    out = {}
    for p in files:
        with open(p, "rb") as fh:
            out[p] = fh.read()
    return out


def owner_written(paths):
    """True when `paths` (table_files) are the table files the owner confirmed together and each holds exactly the
    bytes gt_farm_table_write.py last wrote there (_set_problem)."""
    files = list(paths)
    try:
        return not _set_problem(files, _read_bytes(files))
    except OSError:
        return False


def read_table_set(services_path):
    """-> (rows, why they are not the owner's ("" when they are), {file: text}). Each table file is read ONCE: the
    bytes checked against the stamp are the very bytes parsed, so a table swapped meanwhile cannot be parsed as one and
    stamped as another. The rows are parse_services' (override merged); raises as it does, or OSError."""
    import gt_farm_send as FS
    files = table_files(services_path)
    blobs = _read_bytes(files)
    texts = {p: blobs[p].decode("utf-8") for p in files}
    parsed = [FS.parse_table_text(texts[p], p) for p in files]
    rows = FS.merge_services(services_path, parsed[0], FS.override_path(services_path),
                             parsed[1] if len(files) > 1 else None)
    return rows, _set_problem(files, blobs), texts


def _whole(v, hi, col, probs):
    s = str(v or "").strip()
    if not s:
        return None
    if not _WHOLE.match(s) or int(s) > hi:
        probs.append("%s %r is not a whole number from 1 to %d" % (col, s[:20], hi))
        return None
    return int(s)


def row_approval(row):
    """-> {"mode", "minutes", "bytes", "problems"} as one table row asks (before the owner-stamp rule). A value that is
    not one of the allowed reads as the stricter: mode `each`, the authority's default length or budget (None)."""
    probs = []
    mode = str(row.get("approval") or "").strip().lower() or "each"
    if mode not in APPROVAL_MODES:
        probs.append("approval %r is not one of %s" % (mode[:20], ", ".join(APPROVAL_MODES)))
        mode = "each"
    return {"mode": mode, "minutes": _whole(row.get("window_minutes"), WINDOW_MAX_MIN, "window_minutes", probs),
            "bytes": _whole(row.get("window_bytes"), WINDOW_MAX_BYTES, "window_bytes", probs), "problems": probs}


def settle_approval(ap, honoured):
    """-> the settings in force. Owner-written: as asked. Otherwise the stricter reading: `off` is `each`, and a window
    length or budget counts only where it is smaller than the authority's default (a session cannot raise one)."""
    out = dict(ap, honoured=bool(honoured))
    if not honoured:
        if out["mode"] == "off":
            out["mode"] = "each"
        if out["minutes"] is not None and out["minutes"] > WINDOW_DEFAULT_MIN:
            out["minutes"] = None
        if out["bytes"] is not None and out["bytes"] > WINDOW_DEFAULT_BYTES:
            out["bytes"] = None
    out["budget"] = out["bytes"] or WINDOW_DEFAULT_BYTES
    return out


def approval_label(ap):
    """The doctor's words: each | window Nmin | off."""
    if ap["mode"] == "window":
        return "window %dmin" % (ap["minutes"] or WINDOW_DEFAULT_MIN)
    return ap["mode"]


def table_files(services_path):
    """-> the table files a row is read from: the table, and this machine's override when it exists."""
    import gt_farm_send as FS
    ov = FS.override_path(services_path)
    return [services_path] + ([ov] if os.path.isfile(ov) else [])


def engine_approval(name):
    """-> the approval settings in force for engine `name` (settle_approval's dict, plus "why" when the table's own
    were not honoured). The farm service table is read as gt_farm_send reads it; no table, no row or a table that
    cannot be read gives the defaults (each, the authority's window length and budget)."""
    default = settle_approval({"mode": "each", "minutes": None, "bytes": None, "problems": []}, True)
    try:
        import gt_farm_send as FS
        path = FS.services_path(None, FS.vault_path())
        if not path:
            return dict(default, why="no farm service table")
        rows, stale, _texts = read_table_set(path)
    except (Exception, SystemExit) as e:                    # noqa: BLE001 -- unreadable: the defaults
        return dict(default, why="the farm service table could not be read (%s)" % type(e).__name__)
    row = next((r for r in rows if r.get("name") == name), None)
    if row is None:
        return dict(default, why="no row named %s in the farm service table" % name)
    asked = row_approval(row)
    ap = settle_approval(asked, not stale)
    if any(ap[k] != asked[k] for k in ("mode", "minutes", "bytes")):
        ap["why"] = ("%s, so the table's per-engine approval settings are read the stricter way "
                     "(gt_farm_table_write.py apply)" % stale)
    return ap


# ---- the owner's trusted engines (owner decision 2026-11-29) ---------------------------------------------------------
# The `secrets_trust` cell of a row of the farm service table marks an engine the owner trusts with a packet the farm's
# secrets scan flagged ONLY with a vague match (gt_farm_levels.VAGUE_RULES: the generic detector, which also matches
# real passwords), on the rotating senders only (send, ladder, opinions). IT COUNTS FOR LOCAL ENGINES ONLY: such a packet
# is L4 and is never sent to a hosted engine, whatever its row says (owner 2026-11-29 16:45). A real key format is
# refused for every engine whatever this says. The cell holds `yes:` and a short hash of the
# engine the owner marked (base_url, model, connection, op, transport: trust_mark), so a later change of the row's
# address, model or transport ends the trust until the owner marks it again. It is honoured only from the owner's
# write path, as the approval cells are: every table file it is read from holds exactly the bytes
# gt_farm_table_write.py (`set-trust`) last wrote with a person at a terminal. Edited any other way, no engine is
# trusted. Only the configured table counts (never a caller's --services), and only for the engine its row describes.
TRUST_COLUMN = "secrets_trust"
_IDENTITY = ("base_url", "model", "connection", "op", "transport")


def _identity(d):
    out = []
    for k in _IDENTITY:
        v = str(d.get(k) or "").strip()
        out.append(v.rstrip("/") if k == "base_url" else v.lower() if k == "transport" else v)
    return tuple(out)


def mark_of(row, engine, cleared, trusted, flagged):
    """-> the signed manifest's trust mark (gt_integrity's MARK) for the table `row` the farm reads as `engine`."""
    out = {"name": str(row.get("name") or "")}
    out.update(zip(_IDENTITY, _identity(row)))
    out.update(local="yes" if engine.get("local") else "no", trusted="yes" if trusted else "no", cleared=cleared,
               flagged="yes" if flagged else "no")
    return out


def mark_matches(mark, engine):
    """True when `engine` is the one the signed `mark` describes: its address, model, connection, op and transport, and
    local or hosted as the owner was told when signing."""
    return _identity(mark) == _identity(engine) and bool(engine.get("local")) == (mark.get("local") == "yes")


def trust_mark(row):
    """-> the cell value that marks this row's engine trusted: `yes:` and 12 hex of its identity's sha256."""
    import hashlib
    return "yes:" + hashlib.sha256("\0".join(_identity(row)).encode("utf-8")).hexdigest()[:12]


def row_trusted(row):
    """True when one table row carries the owner's mark for the engine it describes now (before the owner-stamp
    rule). A bare `yes`, or a mark made for another address, model or transport, is not trust."""
    return str(row.get(TRUST_COLUMN) or "").strip().lower() == trust_mark(row)


def trusted_names(rows):
    """-> the sorted names of `rows` (parsed table rows, the override already merged) that row_trusted honours."""
    return sorted(str(r.get("name")) for r in rows if row_trusted(r))


def trusted_rows():
    """-> ({name: row} of the rows marked trusted, why none) from the configured farm service table, honoured only when
    the table is owner-written; ({}, why) when there is no table, it cannot be read or a session last changed it.
    On a signing machine the mark is the signed manifest's `flagged` (_signed_flagged_rows); the cell counts for
    nothing."""
    if signing_machine():
        return _signed_flagged_rows()
    try:
        import gt_farm_send as FS
        path = FS.services_path(None, FS.vault_path())
        if not path:
            return {}, "no farm service table"
        rows, stale, _texts = read_table_set(path)
    except (Exception, SystemExit) as e:                    # noqa: BLE001 -- unreadable: nobody is trusted
        return {}, "the farm service table could not be read (%s)" % type(e).__name__
    marked = {r.get("name"): r for r in rows if row_trusted(r)}
    if not marked:
        return {}, "no engine in the farm service table carries the owner's %s mark" % TRUST_COLUMN
    if stale:
        return {}, ("%s, so no engine in the table is trusted with a flagged packet (gt_farm_table_write.py apply)"
                    % stale)
    return marked, ""


def _signed_flagged_rows():
    """-> ({name: table row} of the engines whose signed mark takes a flagged packet and still describes the row, why
    none)."""
    marks, why = signed_marks()
    flagged = {n: m for n, m in marks.items() if m["flagged"] == "yes"}
    if not flagged:
        return {}, why or "no engine's signed mark takes a flagged packet"
    try:
        import gt_farm_send as FS
        path = FS.services_path(None, FS.vault_path())
        rows = FS.parse_services(path) if path else []
    except (Exception, SystemExit) as e:                    # noqa: BLE001 -- unreadable: nobody is trusted
        return {}, "the farm service table could not be read (%s)" % type(e).__name__
    out = {}
    for r in rows:
        try:
            if r.get("name") in flagged and mark_matches(flagged[r["name"]], FS.engine_from_row(r)):
                out[r["name"]] = r
        except (Exception, SystemExit):                     # noqa: BLE001 -- a row the farm refuses
            continue
    return out, "" if out else "no row of the service table is the engine a flagged mark was signed for"


def engine_trusted(engine):
    """-> (True, "") when the owner marked this engine trusted (see TRUST_COLUMN; on a signing machine, the signed
    mark's `flagged`), else (False, why)."""
    if signing_machine():
        marks, why = signed_marks()
        mark = marks.get(engine.get("name"))
        if mark is None or mark["flagged"] != "yes":
            return False, why or "%s's signed mark does not take a flagged packet" % engine.get("name")
        if not mark_matches(mark, engine):
            return False, "%s is not the engine its signed mark describes" % engine.get("name")
        return True, ""
    marked, why = trusted_rows()
    row = marked.get(engine.get("name"))
    if row is None:
        return False, why or ("%s is not marked trusted in the farm service table" % engine.get("name"))
    if _identity(row) != _identity(engine):
        return False, ("%s is not the engine its trusted row describes (address, model, connection, op or transport "
                       "differ)" % engine.get("name"))
    return True, ""


def owner_row(engine):
    """-> the row of the configured service table that describes `engine` (its name and identity), only while the table
    is the owner-written one; else {}. For the cells DART ranks and narrows by (maker, strength). It never raises."""
    try:
        import gt_farm_send as FS
        path = FS.services_path(None, FS.vault_path())
        rows, stale, _texts = read_table_set(path) if path else ([], "no farm service table", {})
        row = next((r for r in rows if r.get("name") == engine.get("name")), None)
        return row if row is not None and not stale and _identity(row) == _identity(engine) else {}
    except (Exception, SystemExit):                         # noqa: BLE001 -- unreadable: no cells
        return {}


# ---- WHERE TRUST IS READ (owner 2026-11-30) ------------------------------------------------------------------------
# Where this machine can sign the farm manifest (gt_integrity.farm_signing_machine), every trust and clearance mark,
# local engines' too, is the SIGNED manifest's `marks` and nothing else: the service table's `trusted`, `cleared` and
# `secrets_trust` cells count for nothing there, however they were written, and a manifest that is missing, damaged or
# unsigned trusts nobody. Where nothing can sign, the table is read as below. No setting, flag, path or environment
# variable of the caller's chooses between the two.
_SEALED = "gt_farm_corpus.py"


def signing_machine():
    """True unless gt core says this machine cannot sign the farm manifest. Anything that cannot be told: True."""
    try:
        return _cl()._gi().farm_signing_machine() is not False
    except Exception:                                       # noqa: BLE001 -- cannot tell: never the table
        return True


def signed_marks():
    """-> ({name: mark} of the installed manifest whose signature holds, why none)."""
    try:
        marks = _cl().marks_of(_cl().load_current()["manifest"])
    except Exception as e:                                  # noqa: BLE001 -- no usable manifest: no mark
        return {}, "the signed farm manifest cannot be used: %s" % str(e)[:160]
    return marks, "" if marks else "the signed farm manifest holds no trust mark"


def sealed_command(sub):
    """-> the command line of the sealed review's `sub`, as the owner types it."""
    return "python3 -I %s %s %s" % (shlex.quote(os.path.join(HERE, _SEALED)), sub, secrets.token_hex(4))


def how_to_mark(name, change):
    """-> how the owner marks `name` on THIS machine, as words. `change`: ("trusted",), ("cleared", level) or
    ("flagged",)."""
    if not signing_machine():
        if change[0] == "flagged":
            return "`gt_farm_table_write.py set-trust`"
        if change[0] == "cleared":
            return ("at your own terminal run `gt_farm_table_write.py set-cells --vault VAULT --services TABLE "
                    "--engine %s --cleared %s`" % (shlex.quote(name), change[1]))
        return "`gt_farm_table_write.py set-cells --engine %s --trusted yes`, at your own terminal" % shlex.quote(name)
    if change[0] == "trusted":
        return ("`gt_farm_send.py setup`, at your own terminal; a mark already signed is changed with `%s`"
                % sealed_command("settings"))
    value = change[1] if change[0] == "cleared" else "flagged"
    return "at your own terminal run `%s` and answer %s=%s" % (sealed_command("settings"), name, value)


def _signed_policy(engine):
    name = engine.get("name")
    marks, why = signed_marks()
    mark = marks.get(name)
    if mark is None:
        return _untrusted("%s has no signed trust mark%s: to answer, at your own terminal run `gt_farm_send.py setup`"
                          % (name, " (%s)" % why if why else ""))
    if not mark_matches(mark, engine):
        return _untrusted("%s is not the engine its signed mark describes (address, model, connection, op, transport, "
                          "or local or hosted differ): use that engine, or mark this one at your own terminal with "
                          "`gt_farm_send.py setup`" % name)
    if mark["trusted"] != "yes":
        return _untrusted("%s is signed as not trusted: to change it, at your own terminal run `%s`"
                          % (name, sealed_command("settings")))
    return True, mark["cleared"], ""


# ---- what each engine is trusted and cleared for (DART B1, B4; draft 5 defaults 2 to 4) ------------------------------
# Two cells of a row of the farm service table, apart from `secrets_trust`, which they neither set nor read:
#   trusted   yes | no. Anything but `yes` is untrusted; a new row starts untrusted.
#   cleared   the highest data level the engine is cleared for, L0 to L3; empty with `trusted: yes` is L3. No cell
#             opens L4 to L6. An untrusted engine is cleared L0 whatever this holds.
# WHERE NOTHING CAN SIGN they are honoured as the trust mark above is: the configured table only, its files the ones the owner confirmed together and
# each as confirmed (read_table_set), and only for the engine its row describes (_identity). The cells are plain words, not bound to that identity as secrets_trust's
# mark is: a change of the row's address or model that the owner confirms keeps them.
# ENFORCED where anything is released, by the broker (release_policy) and by the send routes (policy_refusal), which
# both ask the one rule, clearance() below.
TRUSTED_COLUMN = "trusted"
CLEARED_COLUMN = "cleared"
CLEARANCES = LV.CLEARANCES
_APPLY = "confirm the table at your own terminal with `gt_farm_table_write.py apply`"
_SET = "at your own terminal run `gt_farm_table_write.py set-cells --vault VAULT --services TABLE --engine %s %s`"


def _untrusted(why):
    return False, CLEARANCES[0], why


def engine_policy(engine):
    """-> (trusted, cleared, why) for the broker's engine dict. A trusted engine: (True, its level, ""). Anything
    missing, invalid, not owner-written, not the engine the row describes, or ANY error: (False, "L0", why), where
    why names the fix. It never raises."""
    try:
        return _engine_policy(engine)
    except (Exception, SystemExit) as e:                    # noqa: BLE001 -- fail closed; SystemExit: a refused table
        return _untrusted("the farm service table or the engine could not be checked (%s): correct the farm service "
                          "table so it reads (each name and column once), then %s" % (type(e).__name__, _APPLY))


def _engine_policy(engine):
    import gt_farm_send as FS
    name = engine.get("name")
    if not name:
        return _untrusted("the engine has no name: use an engine from a row of the farm service table")
    if signing_machine():
        return _signed_policy(engine)
    path = FS.services_path(None, FS.vault_path())
    if not path:
        return _untrusted("no farm service table is configured: set farm_services in vault-config.json to your table, "
                          "then %s" % _APPLY)
    rows, stale, _texts = read_table_set(path)              # refuses a name or a column twice
    if stale:
        return _untrusted("%s: review the table and %s" % (stale, _APPLY))
    row = next((r for r in rows if r.get("name") == name), None)
    if row is None:
        return _untrusted("the farm service table has no row named %s: add it and %s" % (name, _APPLY))
    if _identity(row) != _identity(engine):
        return _untrusted("%s is not the engine its row describes (address, model, connection, op or transport "
                          "differ): use the row's engine, or correct the row and %s" % (name, _APPLY))
    mark = str(row.get(TRUSTED_COLUMN) or "").strip().lower()
    if mark != "yes":
        what = "is not marked trusted" if mark in ("", "no") else "has a `trusted` cell that is not yes or no"
        return _untrusted("%s %s: to trust it, %s" % (name, what, _SET % (name, "--trusted yes")))
    level = str(row.get(CLEARED_COLUMN) or "").strip().upper() or CLEARANCES[-1]
    if level not in CLEARANCES:
        return _untrusted("%s has a `cleared` cell that is not one of %s (or empty, for %s): %s"
                          % (name, ", ".join(CLEARANCES), CLEARANCES[-1], _SET % (name, "--cleared LEVEL")))
    return True, level, ""


LADDER_TABLE = "farm-ladder.tsv"


def class_untrusted(cls, vault):
    """True only when `vault` (the CONFIGURED one: never a caller's) has a farm-ladder.tsv with a row of its own for
    task class `cls` whose `untrusted` is yes. No class, the class `default`, a class only the `default` row covers, no
    vault, no table, a table that does not read or parse: False. Never the built-in table."""
    key = str(cls or "").strip().lower()
    if not (vault and key) or key == "default":
        return False
    try:
        import gt_farm_ladder as L
        with open(os.path.join(vault, LADDER_TABLE), encoding="utf-8") as fh:
            row, used_default = L.class_row(L.parse_table(fh.read()), key)
        return not used_default and row.get("untrusted") is True
    except Exception:                                       # noqa: BLE001 -- unreadable: not open
        return False


def clearance(engine, level, cls, vault, hosted=False, shipped=False):
    """THE ONE RULE for what an engine's marks allow (DART B1, B4, D6), asked by the broker (release_policy) and by
    the send routes (policy_refusal). -> (rule, cleared, why): rule "" may take data at `level` for task class `cls`
    (None: none named); else
      "hosted-blocked"  L4 to L6, which no hosted engine takes whatever its marks (`hosted`)
      "untrusted"       not marked trusted, and neither L0 of a class class_untrusted opens nor `shipped`
      "blocked"         L4 to L6 to a local engine cleared below L3
      "uncleared"       above the engine's cleared level (the broker may hold it for the owner)
    `cleared` and `why` are engine_policy's. An unknown level word is L5. A check that cannot run trusts nobody.
    `shipped` (owner decision 2026-11-30): the caller has PROVEN that what goes is one of gt-farm's shipped
    calibration tests, fixed public text. It opens an untrusted engine only, below the local-only levels; a trusted
    engine is judged by its cleared level as ever."""
    level = LV.norm(level) or "L5"
    if hosted and level in LV.BLOCKED:
        return "hosted-blocked", "", ""
    try:
        trusted, cleared, why = engine_policy(engine)
    except Exception as e:                                  # noqa: BLE001 -- fail closed
        trusted, cleared, why = False, "L0", "the trust check could not run (%s)" % type(e).__name__
    if trusted is not True:
        if (shipped and level not in LV.LOCAL_ONLY) or (level == "L0" and class_untrusted(cls, vault)):
            return "", cleared, why
        return "untrusted", cleared, why
    need = level if level in LV.CLEARANCES else LV.CLEARANCES[-1]    # L4 to L6: the full clearance
    if LV.rank(need) > LV.rank(cleared):
        return ("blocked" if level in LV.BLOCKED else "uncleared"), cleared, why
    return "", cleared, why
