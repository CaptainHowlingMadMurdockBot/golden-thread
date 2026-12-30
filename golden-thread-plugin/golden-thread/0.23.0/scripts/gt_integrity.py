#!/usr/bin/env python3
"""gt_integrity -- keep gt's INSTALLED CODE from being changed behind your back (0.21.0, the
`paranoid` settings group; request 2026-10-08-installed-code-integrity).

    gt_integrity.py status [--json]                 what is locked, what is sealed, which factor
    gt_integrity.py verify [--json]                 re-hash everything against the record
    gt_integrity.py upgrade <tree> [install.sh args]   THE install route with 0.23+ installed: the installed
                                                    holder verifies the tree, asks you once, runs install.sh
    gt_integrity.py hold <tree> -- [install.sh args]   the tree's own holder (first install, from 0.22.1)
    gt_integrity.py unlock --for-upgrade [--emit-token]   the older-installer route: release ALL protection
    gt_integrity.py lock [--from-install]           (re)seal and lock (under the install holder only)
    gt_integrity.py clear                           clear a trip: the tree must verify clean, then presence
    gt_integrity.py restore [--json]                put back the SEALED bytes (no person, no seal; T10)
    gt_integrity.py alert TRIP_ID | --report TEXT   (detached, started by a detector) journal + notify
    gt_integrity.py relock                          the same, after a presence check
    gt_integrity.py apply                           make the machine match the `paranoid` settings
    gt_integrity.py bash-guard --hook               PreToolUse(Bash): ask about writes to that code
    gt_integrity.py locked                          exit 0 when anything is locked or sealed

WHAT IT LOCKS. Code only -- never gt's working data. The roots are ~/.claude/golden-thread/hooks,
~/.claude/golden-thread/packs, ~/.claude/golden-thread/templates (0.22.0: the vault-tool hash list
and gt's own vault tools, which decide what the broker runs), the plugin cache and the marketplace
copies of golden-thread-plugin (and the integrity record itself). State, metrics, usage, lockdown, unlock, the io audit, the
expiry guard, model calibration and everything else under ~/.claude/golden-thread stay writable.

THE PARTS (gt_paranoid.py; every one is off unless `paranoid` is on or the part is set on):
  os_lock          macOS `chflags uchg` (user-immutable: nothing may change or remove the file until
                   the flag is cleared), Windows the read-only attribute plus a deny-write ACE for
                   the user, Linux `chmod a-w` (and `chattr +i` where it exists and the user is
                   root). Applied to every file AND every directory, after the Python bytecode is
                   compiled -- a locked directory silently refuses to store it, and every hook
                   would then recompile on each run.
  code_write_gate  the unlock step needs a person: with gt unlock set up, the gate `gt-code-write`
                   (a fresh Touch ID / Windows Hello / authenticator check); without it a typed
                   confirmation on a real terminal, whose caveat is printed every time. An
                   agent's shell has no terminal, so it cannot answer.
  bash_guard       a PreToolUse(Bash) hook that asks (with unlock on, needs presence) when a command
                   names that code together with a writing verb or a redirection, or runs
                   chflags/chmod/chattr/attrib/icacls on it. Best effort; the OS lock is the barrier.
  signed_manifest  integrity.json records every installed code file's SHA-256, signed by the unlock
                   key when unlock is enrolled, PINNED (hashed and stored) when it is not -- weaker,
                   and `status` says so. integrity-stamps.json holds each hook-dir file's
                   [sha, inode, size, mtime, ctime] taken AFTER the lock, so a hook's own check
                   (gt_integrity_gate.py) is a few stat() calls.
  plugin_dirs      guard_protected_paths.py asks about Write/Edit to the plugin cache and marketplace.

THE UPGRADE FLOW (0.23.0, design 27 3a: the install holder replaced the token). `gt_integrity.py upgrade
<tree>` verifies the tree's signed release index (install.sh's bytes included), asks a person once (the prompt
names version, label, serial and SIGNED / UNSIGNED / ROLLBACK), unlocks, holds integrity/txn.json (with its pid)
and the txn lock for its whole life, and runs install.sh as its child with a request channel (pipe fds; a
request file on Windows, C3). At the lock block the NEW code asks `seal` and the holder answers `ok` once; a
refusal or a broken pipe is exit 11 and the child's snapshot rollback, after a `rollback` request unlocks the
tree. The holder then verifies and acts on the exit code (the exit table). The very first seal is free (T1).
`lock`/`relock` refuse code that differs from the release manifest (core's, and every module's hook-folder
script against its own manifest).

TRIPPED (0.23.0, design 27 P2). A trip-class problem (a sealed file changed, missing or added, the record
edited or its signature failing, a pinned record on a machine with Touch ID / Hello enrolled, release-key.json
not the fingerprint sealed in the record, an unnamed symlink) LATCHES: the first detector writes
integrity-tripped.json (gt_integrity_gate.trip) and alerts. Until the files are the sealed bytes again AND the
owner approves (`clear` at the Mac, a reinstall, one signed phone restore) the guards deny, the other hooks do
not run, and settings that change the protection are refused (T12). Report-class problems (an entry unlocked
but matching, a part turned off by hand, paranoid on with no record, a cut command journal, an unsigned
release, no pinned release key) are said every session and alerted once, without a latch. The meta files live
in one subdirectory, ~/.claude/golden-thread/integrity/ (moved there from golden-thread/ at the next seal).

THE LOCK IS FRICTION FOR AN ASSISTANT, NOT A BARRIER AGAINST YOU: the owner of a file can always
clear uchg or chmod it back. Nothing here protects against an attacker with your full shell AND your
presence factors (no local scheme can); it protects against an assistant, or something it ran,
editing the files that constrain it.

Standard library only. Library functions take `home` explicitly so tests act on a throwaway home;
the CLI uses ~ . This module never touches a dev tree: it only ever acts on the INSTALLED copies
under <home>/.claude.
"""
import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import gt_tty                                                  # noqa: E402
import gt_paranoid as GP                                       # noqa: E402

IS_WINDOWS = os.name == "nt"
IS_MAC = sys.platform == "darwin"
SCHEMA = 1
NAME, STAMPS, TOKEN, LOG, SEALED = ("integrity.json", "integrity-stamps.json",
                                    "upgrade-token.json", "paranoid-log.jsonl", GP.SEALED)
META, LATCH, TXN, PINFILE = "integrity", "integrity-tripped.json", "txn.json", "release-key.json"
TXN_LOCK, SPARE, QUARANTINE = "txn.lock", "spare", "integrity-quarantine"
# files a remote (phone) restore never touches: the relay's own and the core integrity files (design 27 T11)
REMOTE_REFUSED = re.compile(r"(^|/)(gt_phone_relay[^/]*\.py|gt_integrity\.py|gt_integrity_gate\.py|gt_exec_audit\.py|"
                            r"gt_paranoid\.py|gt_unlock_crypto\.py|gt_release_sig\.py)(:|$)")
ALERTS, ALERTS_SEEN = "integrity-alerts.jsonl", "integrity-alerts-seen.json"
CONFIRM = "I APPROVE CODE CHANGE"
GATE = "gt-code-write"
SCOPE = "gt:code:write"
ROUTE_UNLOCK = "python3 ~/.claude/golden-thread/hooks/gt_integrity.py upgrade <tree>"
ROUTE_INSTALL = "re-run install.sh (it unlocks, writes, seals and relocks in one step)"
ROUTE_TRIPPED = ("python3 ~/.claude/golden-thread/hooks/gt_integrity.py restore   (puts the sealed bytes back), "
                 "then `gt_integrity.py clear` at the Mac, or Restore from the paired phone, or re-run install.sh")
ROUTE_REINSTALL = "re-run install.sh, then `gt_integrity.py clear` at the Mac"
JUNK = (".DS_Store", "Thumbs.db")
SKIP_DIRS = (".git", ".in_use")          # walk(): see _skipped() for exactly where each is skipped
TRIP, REPORT = "trip", "report"


class IntegrityError(Exception):
    pass


# ----------------------------------------------------------------------------------- paths
def home_dir(home=None):
    return os.path.abspath(str(home) if home else os.path.expanduser("~"))


def P(home=None):
    """The paths. The meta files (record, stamps, sealed marker; later the txn and the spare) are in one
    subdirectory, golden-thread/integrity/ (0.23.0); old_* are where 0.22.x kept them, read for one release
    and moved at the next seal (migrate_meta). The latch sits beside the meta dir and is never locked."""
    h = home_dir(home)
    claude = os.path.join(h, ".claude")
    gt = os.path.join(claude, "golden-thread")
    meta = os.path.join(gt, META)
    return {"home": h, "claude": claude, "gt": gt,
            "hooks": os.path.join(gt, "hooks"), "packs": os.path.join(gt, "packs"),
            "templates": os.path.join(gt, "templates"),
            "cache": os.path.join(claude, "plugins", "cache", "golden-thread-plugin"),
            "market": os.path.join(claude, "plugins", "marketplaces", "golden-thread-plugin"),
            "meta": meta,
            "integrity": os.path.join(meta, NAME), "stamps": os.path.join(meta, STAMPS),
            "sealed": os.path.join(meta, SEALED), "txn": os.path.join(meta, TXN),
            "txn_lock": os.path.join(meta, TXN_LOCK), "spare": os.path.join(meta, SPARE),
            "quarantine": os.path.join(gt, QUARANTINE),
            "old_integrity": os.path.join(gt, NAME), "old_stamps": os.path.join(gt, STAMPS),
            "old_sealed": os.path.join(gt, SEALED),
            "latch": os.path.join(gt, LATCH), "pin": os.path.join(gt, PINFILE),
            "alerts": os.path.join(gt, ALERTS), "alerts_seen": os.path.join(gt, ALERTS_SEEN),
            "token": os.path.join(gt, TOKEN), "log": os.path.join(gt, LOG),
            "config": os.path.join(claude, "vault-config.json"),
            "manifest": os.path.join(gt, "MANIFEST.json")}


def meta_path(home=None, key="integrity"):
    """The meta file at its 0.23.0 place, or at the old place when only that exists (one release)."""
    p = P(home)
    if os.path.lexists(p[key]) or not os.path.lexists(p["old_" + key]):
        return p[key]
    return p["old_" + key]


def read_record(home=None):
    return read_json(meta_path(home, "integrity"))


SEAL_ALL_DIRS = ("wired", "help", "bin")
SEAL_ALL_FILES = ("python", "interpreter.json", "MANIFEST.json", "wired-manifest.json", PINFILE)


def seal_all_on(home=None):
    try:
        return GP.enforced("paranoid.seal_all", config(home), home_dir(home))
    except Exception:                                       # noqa: BLE001
        return False


def code_roots(home=None):
    """The code roots that EXIST, in a fixed order. Never working data. With paranoid.seal_all (the 0.23.0 trial)
    also wired/, help/ and bin/ under ~/.claude/golden-thread."""
    p = P(home)
    out = [p[k] for k in ("hooks", "packs", "templates", "cache", "market") if os.path.isdir(p[k])]
    if seal_all_on(home):
        out += [os.path.join(p["gt"], d) for d in SEAL_ALL_DIRS if os.path.isdir(os.path.join(p["gt"], d))]
    return out


def seal_files(home=None):
    """With paranoid.seal_all: the top-level files gt reads as code, sealed and locked one by one (they sit in
    ~/.claude/golden-thread, which stays writable for gt's working data)."""
    if not seal_all_on(home):
        return []
    p = P(home)
    return [os.path.join(p["gt"], n) for n in SEAL_ALL_FILES if os.path.isfile(os.path.join(p["gt"], n))]


def meta_files(home=None):
    p = P(home)
    return [x for x in (p["integrity"], p["stamps"], p["sealed"], p["txn_lock"], p["old_integrity"],
                        p["old_stamps"], p["old_sealed"]) if os.path.lexists(x)]


def migrate_meta(home=None):
    """Move 0.22.x meta files into golden-thread/integrity/ (called by converge, after the unlock). A file at
    both places keeps the new one. -> the names moved."""
    p = P(home)
    moved = []
    for key in ("integrity", "stamps", "sealed"):
        old, new = p["old_" + key], p[key]
        if not os.path.lexists(old):
            continue
        _entry_lock(old, "file", False)
        try:
            if os.path.lexists(new):
                os.unlink(old)
            else:
                os.makedirs(p["meta"], exist_ok=True)
                os.replace(old, new)
                moved.append(os.path.basename(new))
        except OSError:
            pass
    return moved


def protected_roots(home=None, plugin_dirs=True):
    """Paths the Bash guard treats as protected (they need not exist yet)."""
    p = P(home)
    out = [p["hooks"], p["packs"], p["templates"], p["meta"], p["old_integrity"], p["old_stamps"], p["latch"]]
    if plugin_dirs:
        out += [p["cache"], p["market"]]
    if seal_all_on(home):                                   # review S1: the trial set, named whether or not it exists
        out += [os.path.join(p["gt"], d) for d in SEAL_ALL_DIRS]
        out += [os.path.join(p["gt"], n) for n in SEAL_ALL_FILES]
    return out


_FLOOR = {}                                                 # home -> sealed parts, set only by _sealed_floor()


def config(home=None):
    cfg = GP.read_config(P(home)["config"])
    floor = _FLOOR.get(home_dir(home))
    if floor is None:
        return cfg
    # under the install holder: every paranoid key is the live value OR the sealed one, written out explicitly so
    # nothing that "follows" can come out lower (or higher) than that union
    out = dict(cfg)
    for k in GP.KEYS:
        out[k] = "on" if (bool(floor.get(k)) or GP.effective(k, cfg)) else "off"
    return out


class _sealed_floor:
    """Review H1: while the install holder's seal runs, the parts are the live config's OR the sealed record's (and
    the sealed marker's): a hand edit of vault-config.json never drops or narrows the record at an install."""

    def __init__(self, home=None):
        self.key = home_dir(home)
        parts = {}
        for src in ((read_record(home) or {}).get("parts"), GP.sealed_parts(self.key)):
            if isinstance(src, dict):
                for k, val in src.items():
                    parts[k] = bool(parts.get(k)) or bool(val)
        self.parts = parts

    def __enter__(self):
        _FLOOR[self.key] = self.parts
        return self

    def __exit__(self, *_a):
        _FLOOR.pop(self.key, None)


# ------------------------------------------------------------------------- the walk and the lock
def walk(root):
    """Yield (path, kind) for root and everything under it; kind is dir | file | link. Symlinks
    are never followed. Deterministic order (sorted), directories before their contents."""
    st = os.lstat(root)
    kind = "link" if stat.S_ISLNK(st.st_mode) else ("dir" if stat.S_ISDIR(st.st_mode) else "file")
    yield root, kind
    if kind != "dir":
        return
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return
    for n in names:
        if n in SKIP_DIRS and _skipped(root, n):
            # .git: Claude Code's clone of a GitHub marketplace (the prompt install, 0.21.3) keeps a .git
            # whose pack files git makes read-only. They are not gt's code; walked, they read as
            # "locked" on Windows and Linux and an install with paranoid off stopped to ask for a
            # typed confirmation the prompt cannot give (a Windows test machine, 2026-10-13).
            # .in_use: Claude Code's bookkeeping beside a plugin it has loaded (0.23.0): not gt's code, and
            # written while a session runs, so walked it read as an added file and tripped.
            continue
        yield from walk(os.path.join(root, n))


def _skipped(parent, name):
    """Only two places are skipped (design 27 review F8d), never a name at any depth: `.git` directly in the
    marketplace clone (plugins/marketplaces/golden-thread-plugin/.git) and `.in_use` directly in a plugin version
    dir of the cache (plugins/cache/golden-thread-plugin/<plugin>/<version>/.in_use). A `.in_use` or `.git`
    anywhere else is walked like any other file, so it cannot hide an added one."""
    a = os.path.normpath(parent).split(os.sep)
    if name == ".git":
        return a[-3:] == ["plugins", "marketplaces", "golden-thread-plugin"]
    if name == ".in_use":
        return len(a) >= 5 and a[-5:-2] == ["plugins", "cache", "golden-thread-plugin"]
    return False


def chattr_applicable(euid=None, which=None):
    """chattr +i only works as root, and only where chattr exists (Linux)."""
    import shutil
    if euid is None:
        euid = os.geteuid() if hasattr(os, "geteuid") else -1
    which = which or shutil.which
    return euid == 0 and bool(which("chattr"))


def windows_commands(path, user, lock=True):
    """The commands that lock/unlock `path` on Windows: the read-only attribute and a deny-write
    ACE for `user` (write, delete, write-data, append-data), inherited by children. Built here and
    run by the Windows validation box (Phase 5): no Windows host exists in the unit tests."""
    if lock:
        return [["attrib", "+R", path + "\\*", "/S", "/D"], ["attrib", "+R", path],
                ["icacls", path, "/deny", "%s:(OI)(CI)(W,D,WD,AD)" % user, "/T", "/C"]]
    return [["icacls", path, "/remove:d", user, "/T", "/C"],
            ["attrib", "-R", path + "\\*", "/S", "/D"], ["attrib", "-R", path]]


def _entry_lock(path, kind, lock):
    """Set or clear the OS lock on ONE entry (macOS/Linux). -> None, or an error string."""
    try:
        if IS_MAC:
            fl = os.lstat(path).st_flags
            new = (fl | stat.UF_IMMUTABLE) if lock else (fl & ~stat.UF_IMMUTABLE)
            if new != fl:
                (os.lchflags if kind == "link" else os.chflags)(path, new)
        else:
            if kind == "link":
                return None
            mode = stat.S_IMODE(os.lstat(path).st_mode)
            new = (mode & ~0o222) if lock else (mode | 0o200)
            if new != mode:
                os.chmod(path, new)
    except OSError as e:
        return "%s: %s" % (path, e.strerror or e)
    return None


def _chattr(path, lock):
    if chattr_applicable():
        subprocess.run(["chattr", "-R", "+i" if lock else "-i", path], capture_output=True)


def _windows_run(root, lock):
    import getpass
    for c in windows_commands(root, getpass.getuser(), lock):
        subprocess.run(c, capture_output=True, shell=False)


def lock_tree(root):
    """Lock one root: files and links first, then directories deepest first. -> (n, errors)."""
    if IS_WINDOWS:
        _windows_run(root, True)
        return sum(1 for _ in walk(root)), []
    entries = list(walk(root))
    errs, n = [], 0
    for path, kind in entries:
        if kind != "dir":
            e = _entry_lock(path, kind, True)
            errs += [e] if e else []
            n += 1
    for path, kind in reversed(entries):
        if kind == "dir":
            e = _entry_lock(path, kind, True)
            errs += [e] if e else []
            n += 1
    if not IS_MAC:
        _chattr(root, True)
    return n, errs


def unlock_tree(root):
    """Unlock one root: directories first (top down) so their contents can be changed, then files."""
    if IS_WINDOWS:
        _windows_run(root, False)
        return sum(1 for _ in walk(root)), []
    if not IS_MAC:
        _chattr(root, False)
    entries = list(walk(root))
    errs, n = [], 0
    for path, kind in entries:
        if kind == "dir":
            e = _entry_lock(path, kind, False)
            errs += [e] if e else []
            n += 1
    for path, kind in entries:
        if kind != "dir":
            e = _entry_lock(path, kind, False)
            errs += [e] if e else []
            n += 1
    return n, errs


def is_locked(path):
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if IS_WINDOWS:
        return not os.access(path, os.W_OK)
    if IS_MAC:
        return bool(st.st_flags & stat.UF_IMMUTABLE)
    if stat.S_ISLNK(st.st_mode):
        return True                                   # a link has no mode of its own on Linux
    return not (stat.S_IMODE(st.st_mode) & 0o222)


def lock_meta(home=None):
    """Lock the meta files and then the meta dir itself (so nothing in it can be renamed, removed or added)."""
    p = P(home)
    if os.path.isdir(p["spare"]) and not os.path.islink(p["spare"]):
        lock_tree(p["spare"])
    for f in meta_files(home):
        _entry_lock(f, "file", True)
    if os.path.isdir(p["meta"]) and not os.path.islink(p["meta"]):
        _entry_lock(p["meta"], "dir", True)


def unlock_meta(home=None):
    p = P(home)
    if os.path.isdir(p["meta"]) and not os.path.islink(p["meta"]):
        _entry_lock(p["meta"], "dir", False)
    for f in meta_files(home):
        _entry_lock(f, "file", False)
    if os.path.isdir(p["spare"]) and not os.path.islink(p["spare"]):
        unlock_tree(p["spare"])


def lock_all(home=None):
    """OS-lock every code root and the integrity record. Returns the number of entries. No
    presence, no sealing: the primitive. Used by the engine, and by tests that need the state."""
    n = 0
    for r in code_roots(home):
        c, _e = lock_tree(r)
        n += c
    for f in seal_files(home):
        _entry_lock(f, "file", True)
    lock_meta(home)
    return n


def unlock_all(home=None):
    """The primitive inverse, with NO presence check -- the engine and tests only; the CLI's
    `unlock` is the gated route."""
    n = 0
    unlock_meta(home)
    for f in [os.path.join(P(home)["gt"], x) for x in SEAL_ALL_FILES]:
        if os.path.isfile(f) and is_locked(f):
            _entry_lock(f, "file", False)
    for r in code_roots(home):
        c, _e = unlock_tree(r)
        n += c
    return n


def active(home=None):
    """Is anything locked, sealed or remembered as sealed here? (What `unlock` would act on.)"""
    p = P(home)
    return (os.path.exists(meta_path(home, "integrity")) or os.path.exists(meta_path(home, "sealed"))
            or count_locked(home)[0] > 0)


def count_locked(home=None):
    """-> (files, dirs, total entries) currently locked, over the code roots."""
    files = dirs = total = 0
    for r in code_roots(home):
        for path, kind in walk(r):
            total += 1
            if is_locked(path):
                if kind == "dir":
                    dirs += 1
                else:
                    files += 1
    return files, dirs, total


# -------------------------------------------------------------------------------- hashing / record
def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _rel_claude(path, home):
    return os.path.relpath(path, P(home)["claude"]).replace(os.sep, "/")


def file_map(home=None, include_pyc=True):
    """{path relative to ~/.claude: sha256 | 'link:<target>'} over every code root."""
    out = {}
    for r in code_roots(home):
        for path, kind in walk(r):
            if kind == "dir" or os.path.basename(path) in JUNK:
                continue
            if not include_pyc and path.endswith(".pyc"):
                continue
            out[_rel_claude(path, home)] = (("link:" + os.readlink(path)) if kind == "link"
                                            else sha256_file(path))
    for f in seal_files(home):
        out[_rel_claude(f, home)] = sha256_file(f)
    return out


RELEASE_KEYS = ("release_key_fp", "release", "release_serial", "label")


def release_of(rec):
    """The release fields of a record (0.23.0), or None for a record made before them."""
    if not isinstance(rec, dict) or not any(k in rec for k in RELEASE_KEYS):
        return None
    out = {k: rec.get(k) for k in RELEASE_KEYS}
    if "release_reason" in rec:                             # review H2: why an UNSIGNED release is unsigned
        out["release_reason"] = rec.get("release_reason")
    return out


def digest_of(version, files, parts=None, journal=None, release=None):
    """The digest the record is signed (or pinned) over: release, every file's hash and -- so a
    config edit cannot quietly relax what was sealed -- which paranoid parts were on. Since 0.23.0 also the
    release fields (the release key's fingerprint, signed or unsigned, the serial floor, the label)."""
    body = {"schema": SCHEMA, "version": version, "files": files}
    if parts is not None:
        body["parts"] = parts
    if journal is not None:
        body["exec_journal"] = journal
    if release is not None:
        body["release"] = release
    blob = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def _audit(home=None):
    """gt_exec_audit, loaded by path from this folder; None when the file is not here."""
    path = os.path.join(HERE, "gt_exec_audit.py")
    if not os.path.isfile(path):
        return None
    import importlib.util
    spec = importlib.util.spec_from_file_location("gt_exec_audit_" + str(abs(hash(path))), path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def journal_floor(home=None, previous=None):
    """-> {"count", "hash"} to seal into the record (ADR-51: the execution audit journal's head), or None when the
    audit module is not here. gt writes this, so it may adopt an unanchored journal; it never launders a cut: when
    the journal fails its anchor the earlier floor (or the live anchor) is kept and verify() goes on reporting."""
    try:
        A = _audit(home)
        if A is None:
            return None
        folder = os.path.join(P(home)["gt"], "audit")
        prev = (previous or {}).get("exec_journal") if isinstance(previous, dict) else None
        old = (prev["count"], prev["hash"]) if isinstance(prev, dict) and "count" in prev else None
        d = A._Dir(folder, create=False)
        try:
            have = A.read_anchor(d)
            records = bool(d.names())
        finally:
            d.close()
        if have is None and records:
            A._anchor_head(folder)                          # gt adopts a journal written before anchoring
        ok, _why = A.check_anchor(old, folder=folder)
        if ok:
            d = A._Dir(folder, create=False)
            try:
                a = A.read_anchor(d)
            finally:
                d.close()
            n, h = a if a else (0, A.GENESIS)
            return {"count": n, "hash": h}
        return {"count": old[0], "hash": old[1]} if old else None
    except Exception:                                       # noqa: BLE001 -- a seal is never blocked by the journal
        return None


def journal_problems(home=None, floor=None):
    """ADR-51: the execution audit journal must still hold its anchor (and the sealed floor). -> [str]."""
    folder = os.path.join(P(home)["gt"], "audit")
    A = None
    try:
        A = _audit(home)
    except Exception:                                       # noqa: BLE001
        pass
    if A is None:
        try:
            has = os.path.isdir(folder) and any(n.startswith("exec-") for n in os.listdir(folder))
        except OSError:
            has = True
        return ["audit/: the execution journal is there but gt_exec_audit.py is not, so it cannot be checked"] \
            if has else []
    fl = (floor["count"], floor["hash"]) if isinstance(floor, dict) and "count" in floor and "hash" in floor else None
    ok, why = A.check_anchor(fl, folder=folder)
    return [] if ok else ["audit/: the execution journal failed its anchor: %s" % why]


def read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def write_json(path, data):
    """Atomic, LF, 0644. The directory is the golden-thread home or the meta dir (unlocked by the caller)."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = "%s.tmp%d" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(data, fh, indent=1, sort_keys=True)
        fh.write("\n")
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def _installed_version(home=None):
    m = read_json(P(home)["manifest"]) or {}
    return str(m.get("version") or "")


def release_cross_check(home=None):
    """-> [problem] for every manifest-listed file whose installed copy differs from the release MANIFEST installed
    beside it: the hooks folder, the plugin cache (review H5b; minus the copies install.sh rewrites on purpose) and
    the packs/templates copies. A pin must record what the release shipped, not whatever is on disk."""
    p = P(home)
    man = read_json(p["manifest"])
    if not man or not isinstance(man.get("files"), dict):
        return ["no release manifest is installed (golden-thread/MANIFEST.json); cannot check "
                "what is being sealed against the release manifest"]
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("gt_components_for_integrity",
                                                      os.path.join(HERE, "gt_components.py"))
        gc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gc)
        hookdir = set(gc.HOOK_DIR_SCRIPTS)
    except Exception as e:                                  # noqa: BLE001
        return ["gt_components.py could not be loaded (%s); cannot map the release manifest"
                % type(e).__name__]
    problems = []
    version = str(man.get("version") or "")
    vdir = os.path.join(p["cache"], "gt", version) if _VER.match(version) else None
    if vdir is not None and not os.path.isdir(vdir):
        vdir = None                                         # no cache copy of this version (a hooks-only fixture)
    for rel, rec in sorted(man["files"].items()):
        bits = rel.split("/")
        if not isinstance(rec, dict) or not isinstance(rel, str) or rel.startswith("/") or "\\" in rel \
                or ":" in rel or any(x in ("", ".", "..") for x in bits):
            problems.append("%r: the release manifest names a path outside the release" % (rel,))
            continue
        if len(bits) == 2 and (bits[0] == "hooks" or (bits[0] == "scripts" and bits[1] in hookdir)):
            dst = os.path.join(p["hooks"], bits[1])
            try:
                got = sha256_file(dst)
            except OSError:
                problems.append("%s: missing (the release manifest lists it)" % bits[1])
                continue
            if got != rec.get("sha256"):
                problems.append("%s: differs from the release manifest" % bits[1])
        if bits[0] in ("packs", "templates"):
            dst = os.path.join(p["gt"], *bits)
            if os.path.isfile(dst) and sha256_file(dst) != rec.get("sha256"):
                problems.append("%s: the installed copy differs from the release manifest" % rel)
    if vdir is not None:
        problems += _cache_copy_problems(vdir, man["files"], "the release manifest")
    return problems + module_hookdir_problems(home) + module_cache_problems(home) \
        + market_copy_problems(man["files"], home)


POLICY_KEYS = ("model", "effort", "writes_model")       # gt_model_policy.FIELDS + LEGACY_KEYS
# Exactly what gt_model_policy.rewrite writes, at column 0, one space, one strict token, and nothing after it
# (review P1): a model alias or id, an effort word, the legacy writes_model flag.
_POLICY_LINE = re.compile(r"^(?:model: [A-Za-z0-9][A-Za-z0-9._\[\]-]{0,63}|effort: (?:low|medium|high|xhigh|max)"
                          r"|writes_model: [A-Za-z0-9][A-Za-z0-9._-]{0,31})$")


def _policy_sha(path):
    """sha256 of an agent or skill definition with the lines gt_model_policy writes taken out: only the LAST lines
    of the frontmatter (the policy appends them there), only when each is exactly `model: <token>`, `effort:
    <word>` or `writes_model: <token>` at column 0; everything else stays in the hash byte for byte (line endings
    kept). No shipped definition carries those keys (tests pin that), so this is what the release shipped."""
    with open(path, "rb") as fh:
        data = fh.read()
    try:
        text = data.decode("utf-8")
    except UnicodeError:
        return hashlib.sha256(data).hexdigest()
    crlf = "\r\n" in text
    lines = text.replace("\r\n", "\n").split("\n")
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None) \
        if lines and lines[0].strip() == "---" else None
    if end is None:
        return hashlib.sha256(data).hexdigest()
    head = lines[1:end]
    while head and _POLICY_LINE.match(head[-1]):
        head = head[:-1]
    new = "\n".join([lines[0]] + head + lines[end:])
    if crlf:
        new = new.replace("\n", "\r\n")
    return hashlib.sha256(new.encode("utf-8")).hexdigest()


def _cache_copy_problems(vdir, files, whose, where="plugin cache"):
    """Review H5b: every file `files` (a MANIFEST.json files map) lists, at its copy under `vdir`. An agents/ or
    skills/ markdown file is compared without the model:/effort: lines the model policy writes into it; on Windows
    .claude-plugin/plugin.json is skipped (install.sh points its MCP command at the checked interpreter). Stated in
    SECURITY.md 10.1. -> [str]"""
    out = []
    for rel, rec in sorted(files.items()):
        bits = rel.split("/") if isinstance(rel, str) else []
        if not isinstance(rec, dict) or not bits or rel.startswith("/") or "\\" in rel or ":" in rel \
                or any(x in ("", ".", "..") for x in bits):
            out.append("%r: %s names a path outside the release" % (rel, whose))
            continue
        if IS_WINDOWS and rel == ".claude-plugin/plugin.json":
            continue
        dst = os.path.join(vdir, *bits)
        try:
            got = sha256_file(dst)
            if got != rec.get("sha256") and bits[0] in ("agents", "skills") and rel.endswith(".md"):
                got = _policy_sha(dst)
        except OSError:
            out.append("%s: missing from the %s (%s lists it)" % (rel, where, whose))
            continue
        if got != rec.get("sha256"):
            out.append("%s: the %s copy differs from %s" % (rel, where, whose))
    return out


def module_cache_problems(home=None):
    """Review H5b residual: every module's plugin-cache copy (its newest version dir) against THAT module's
    MANIFEST.json there, file by file, the same way as core's. A module version dir with no MANIFEST.json is a
    problem: every plugin ships one (release-check). -> [str]"""
    p = P(home)
    out = []
    try:
        plugins = sorted(os.listdir(p["cache"]))
    except OSError:
        return out
    for plugin in plugins:
        if plugin == "gt":
            continue
        pdir = os.path.join(p["cache"], plugin)
        try:
            vers = [v for v in os.listdir(pdir) if _VER.match(v)]
        except OSError:
            continue
        if not vers:
            continue
        vd = os.path.join(pdir, max(vers, key=_vkey))
        files = (read_json(os.path.join(vd, "MANIFEST.json")) or {}).get("files")
        if not isinstance(files, dict):
            out.append("%s: its plugin-cache copy has no usable MANIFEST.json" % plugin)
            continue
        out += ["%s/%s" % (plugin, x) for x in _cache_copy_problems(vd, files, "the %s release manifest" % plugin)]
    return out


def market_copy_problems(core_files, home=None):
    """Claude Code runs a folder marketplace's plugins from <market>/plugins/<name>, and the unlock authority trusts
    that folder, so it is compared before a seal like the cache: core against the release MANIFEST, a module against
    the MANIFEST of its newest plugin-cache copy (checked by module_cache_problems). -> [str]"""
    p = P(home)
    top = os.path.join(p["market"], "plugins")
    out = []
    try:
        plugins = sorted(os.listdir(top))
    except OSError:
        return out
    for plugin in plugins:
        folder = os.path.join(top, plugin)
        if not os.path.isdir(folder):
            continue
        files = core_files
        if plugin != "gt":
            pdir = os.path.join(p["cache"], plugin)
            try:
                vers = [v for v in os.listdir(pdir) if _VER.match(v)]
            except OSError:
                vers = []
            files = (read_json(os.path.join(pdir, max(vers, key=_vkey), "MANIFEST.json")) or {}).get("files") \
                if vers else None
        if not isinstance(files, dict):
            out.append("%s: the marketplace copy has no release manifest to compare it with" % plugin)
            continue
        out += ["%s/%s" % (plugin, x) for x in _cache_copy_problems(folder, files, "the %s release manifest" % plugin,
                                                                    "marketplace")]
    return out


def module_hookdir_problems(home=None):
    """Every module's hook-folder scripts (module.json `hookdir_scripts`, copied into the core hooks folder) against
    THAT module's MANIFEST.json in the plugin cache, the copy the signed release index pins (D7 review V5). A
    script the module lists that is in the hooks folder must be listed in its manifest with the same sha. -> [str]"""
    p = P(home)
    out = []
    try:
        plugins = sorted(os.listdir(p["cache"]))
    except OSError:
        return out
    for plugin in plugins:
        if plugin == "gt":
            continue                                        # core: release_cross_check above
        pdir = os.path.join(p["cache"], plugin)
        try:
            vers = [v for v in os.listdir(pdir) if re.match(r"^\d+\.\d+\.\d+$", v)]
        except OSError:
            continue
        if not vers:
            continue
        vd = os.path.join(pdir, max(vers, key=lambda v: tuple(int(x) for x in v.split("."))))
        names = (read_json(os.path.join(vd, "module.json")) or {}).get("hookdir_scripts") or []
        if not names:
            continue
        files = (read_json(os.path.join(vd, "MANIFEST.json")) or {}).get("files")
        files = files if isinstance(files, dict) else {}
        for name in names:
            if not isinstance(name, str) or "/" in name or "\\" in name or name.startswith("."):
                continue
            dst = os.path.join(p["hooks"], name)
            if not os.path.lexists(dst):
                continue
            rec = files.get("scripts/" + name) or files.get(name)
            if not isinstance(rec, dict):
                out.append("%s: a hook-folder script of %s that its MANIFEST.json does not list" % (name, plugin))
                continue
            try:
                same = sha256_file(dst) == rec.get("sha256")
            except OSError:
                same = False
            if not same:
                out.append("%s: differs from the %s release manifest" % (name, plugin))
    return out


# --------------------------------------------------------------------- dependency list for the hooks
_IMPORT = re.compile(r"^\s*(?:from|import)\s+([A-Za-z_][A-Za-z0-9_]*)", re.M)
_SH_REF = re.compile(r"[A-Za-z0-9_.-]+\.(?:py|sh)")


def _scan_hooks(hooks_dir):
    """-> (names, direct, pycs): the .py / .sh files in the hooks dir, the files each one imports or
    mentions DIRECTLY, and each module's bytecode files. Static: `import X` / `from X import` where X
    is a file beside it, and for shell wrappers every *.py / *.sh name they mention."""
    names = {n for n in os.listdir(hooks_dir) if n.endswith((".py", ".sh"))}
    direct = {}
    for n in names:
        try:
            with open(os.path.join(hooks_dir, n), encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError:
            continue
        if n.endswith(".py"):
            found = {m + ".py" for m in _IMPORT.findall(text) if m + ".py" in names}
        else:
            found = {m for m in _SH_REF.findall(text) if m in names}
        found.discard(n)
        direct[n] = found
    pyc_dir = os.path.join(hooks_dir, "__pycache__")
    pycs = {}
    if os.path.isdir(pyc_dir):
        for f in os.listdir(pyc_dir):
            if f.endswith(".pyc") and "." in f:
                pycs.setdefault(f.split(".")[0] + ".py", []).append("hooks/__pycache__/" + f)
    return names, direct, pycs


def hook_deps(hooks_dir):
    """{hooks/<file>: [files it imports or sources, transitively, plus their bytecode]} for every
    .py / .sh in the hooks dir (see _scan_hooks). The stamps file stores hook_graph instead, because
    this transitive form grows with the square of the module count (0.22.0: 332 KB parsed by every
    hook); gt_integrity_gate walks the graph and gets the same list."""
    names, direct, pycs = _scan_hooks(hooks_dir)
    out = {}
    for n in names:
        seen, todo = set(), [n]
        while todo:
            cur = todo.pop()
            if cur in seen:
                continue
            seen.add(cur)
            todo.extend(direct.get(cur, ()))
        deps = sorted("hooks/" + d for d in seen if d != n)
        deps += sorted(x for d in seen for x in pycs.get(d, []))
        out["hooks/" + n] = deps
    return out


def hook_graph(hooks_dir):
    """{"edges": {hooks/<file>: [files it imports or sources DIRECTLY]}, "pycs": {hooks/<file>: [its
    bytecode files]}}, empty lists left out. One entry per file however many modules it reaches, so the
    sealed record grows linearly; the gate takes the transitive closure of the entry it is checking."""
    names, direct, pycs = _scan_hooks(hooks_dir)
    edges = {"hooks/" + n: sorted("hooks/" + d for d in direct[n]) for n in sorted(direct) if direct[n]}
    return {"edges": edges, "pycs": {"hooks/" + n: sorted(v) for n, v in sorted(pycs.items()) if n in names}}


def write_stamps(home, record):
    """integrity-stamps.json: [sha, inode, size, mtime_ns, ctime_ns] of every hooks-dir file,
    taken NOW (after the OS lock moved every ctime), plus the import graph the hooks use."""
    p = P(home)
    files = {}
    for rel, sha in record["files"].items():
        if not rel.startswith("golden-thread/hooks/"):
            continue
        st = os.lstat(os.path.join(p["claude"], rel))
        files[rel[len("golden-thread/"):]] = [sha, st.st_ino, st.st_size, st.st_mtime_ns,
                                              st.st_ctime_ns]
    write_json(p["stamps"], {"schema": SCHEMA, "digest": record["digest"], "files": files,
                             "graph": hook_graph(p["hooks"])})


# ------------------------------------------------------------------------------------ presence
def unlock_enabled(home=None):
    try:
        import gt_unlock_policy
        return bool(gt_unlock_policy.enabled_at(gt_unlock_policy.unlock_home(home_dir(home))))
    except Exception:                                       # noqa: BLE001
        return False


def typed_confirmation(reason):
    """The fallback when gt unlock is not set up: type a phrase at a real terminal. -> (ok, message).

    CAVEAT, printed every time: this proves a terminal is open and someone is typing; it does not
    prove the someone is you. An agent's shell has no controlling terminal and cannot answer;
    a process that can open one could. GT_INTEGRITY_NO_TTY=1 (the test harness) refuses to open it."""
    if os.environ.get("GT_INTEGRITY_NO_TTY") == "1":
        return False, "no terminal is available to this process (GT_INTEGRITY_NO_TTY is set)"
    text = ("\ngt paranoid: %s\n"
            "This changes the protection of gt's installed code (hooks, packs, templates, plugin\n"
            "cache, marketplace).\n"
            "Caveat: gt unlock is not set up, so this is a typed confirmation, not Touch ID. It\n"
            "proves a terminal is open and someone is typing; it does not prove the someone is\n"
            "you. Set up gt unlock (gt_unlock.py) for a fingerprint check instead.\n"
            "Type %s to continue (anything else cancels): " % (reason, CONFIRM))
    try:
        if IS_WINDOWS:
            if not gt_tty.has_terminal(sys.stdin):
                return False, "this needs a terminal; this process has none"
            sys.stderr.write(text)
            sys.stderr.flush()
            answer = sys.stdin.readline()
        else:
            import select
            fd = os.open("/dev/tty", os.O_RDWR | getattr(os, "O_BINARY", 0))
            try:
                os.write(fd, text.encode("utf-8"))
                buf, deadline = b"", time.monotonic() + 180
                while b"\n" not in buf and time.monotonic() < deadline:
                    r, _w, _x = select.select([fd], [], [], 1.0)
                    if r:
                        chunk = os.read(fd, 256)
                        if not chunk:
                            break
                        buf += chunk
                answer = buf.decode("utf-8", "replace")
            finally:
                os.close(fd)
    except OSError:
        return False, "this needs a terminal; this process has none"
    if answer.strip() == CONFIRM:
        return True, ""
    return False, "the confirmation was not given"


def require_presence(reason, home=None, cfg=None, force=False, context=None):
    """A person must be there. -> (ok, how, message).

    paranoid.code_write_gate off -> no check (the owner turned that part off; it is logged and
    shown as partial) -- except `force`, which a change to a paranoid SETTING always passes. Unlock on -> the gate scope `gt:code:write` through the authority (Touch ID,
    Windows Hello, authenticator app; a fresh confirmation, FAIL CLOSED if the authority cannot be
    asked). Unlock off -> a typed confirmation at a real terminal, with its caveat."""
    cfg = config(home) if cfg is None else cfg
    # the live config can ADD to what the sealed record demands but never take it away: the record
    # remembers which parts were on, so editing vault-config.json by hand does not turn this off
    if not force and not GP.enforced("paranoid.code_write_gate", cfg, home_dir(home)):
        return True, "none (paranoid.code_write_gate is off)", ""
    if unlock_enabled(home):
        try:
            import gt_unlock_client
            ans = gt_unlock_client.tty_answer if gt_tty.has_terminal(sys.stdin) else None
            kw = {"context": context} if context else {}
            v = gt_unlock_client.check(SCOPE, request=True, reason=reason, answer=ans, **kw)
        except Exception as e:                              # noqa: BLE001
            return False, "unlock", ("gt unlock is on and the authority could not be asked (%s)"
                                     % type(e).__name__)
        if v.get("allowed"):
            return True, "gt unlock", ""
        return False, "gt unlock", "%s (%s)" % (v.get("message"), v.get("code"))
    ok, msg = typed_confirmation(reason)
    return ok, "typed confirmation (weaker than Touch ID: gt unlock is not set up)", msg


def refusal(msg):
    return ("refused: %s\n  Route: %s   (from a terminal; an assistant's shell has none)\n"
            "  or %s." % (msg, ROUTE_UNLOCK, ROUTE_INSTALL))


# ------------------------------------------------------------------------------- signing (mode)
def unlock_record(home=None):
    """The enrolled platform factor's public record, if any: (name, record)."""
    import gt_unlock_policy
    d = read_json(os.path.join(gt_unlock_policy.unlock_home(home_dir(home)), "enrolment.json")) or {}
    for name in ("touchid", "hello"):
        rec = (d.get("factors") or {}).get(name)
        if isinstance(rec, dict):
            return name, rec
    return None, None


def challenge(nonce, requester, factor, digest, purpose="code-sign", prefix="code:"):
    """What the authority asks the factor to sign for a code manifest -- the same derivation as
    gt_unlockd.Authority._challenge, with purpose `code-sign` and scope `code:<digest>`. The farm
    corpus (sign_farm_corpus) uses its own purpose and scope prefix, so neither signature verifies
    as the other even over the same digest."""
    blob = json.dumps({"v": 1, "purpose": purpose, "scope": prefix + digest,
                       "requester": requester, "factor": factor}, sort_keys=True).encode("utf-8")
    return hashlib.sha256(b"gt-unlock-challenge\0" + nonce + b"\0" + blob).digest()


SIGN_EXPLAINER = (
    "gt integrity: this install is about to ask for your Touch ID / Windows Hello to SIGN the list of gt's installed\n"
    "  code. The fingerprint of that list is %s. The prompt will show the same fingerprint. Approve only if it\n"
    "  matches; if a signing prompt appears that you did not start, or shows a different fingerprint, decline it.\n")


def totp_can_sign(home=None):
    """Is an authenticator code with a signing key enrolled, and does the policy let a code sign? Never raises."""
    try:
        import gt_unlock_policy
        d = read_json(os.path.join(gt_unlock_policy.unlock_home(home_dir(home)), "enrolment.json")) or {}
        rec = (d.get("factors") or {}).get("totp")
        if not (isinstance(rec, dict) and rec.get("sign_pub") and rec.get("sign_gen")):
            return False
        eff = gt_unlock_policy.load(home_dir(home))
        return (not eff.problems
                and (eff.policy.get("step_up") or {}).get("totp_with_platform", True) is not False
                and "totp" in ((eff.policy.get("factors") or {}).get("allowed") or []))
    except Exception:                                       # noqa: BLE001
        return False


def ask_to_sign(client, method, params, **kw):
    """One signing request. From a terminal, the authority may ask for the code there (a machine with no display)."""
    import gt_tty
    if gt_tty.has_terminal(sys.stdin):
        params, kw["answer"] = dict(params, tty=True), client.tty_answer
    return client.call(method, params, **kw)


def sign_digest(digest, home=None):
    """Ask the unlock authority for a platform-factor signature over this manifest digest.
    -> a signature record, or None when signing is not possible here (unlock off, no Touch ID /
    Hello enrolled): the caller then PINS instead. Raises IntegrityError when signing was possible
    but refused (a refused signature is not a reason to quietly weaken the record)."""
    if not unlock_enabled(home):
        return None
    name, _rec = unlock_record(home)
    if name is None and not totp_can_sign(home):
        return None
    try:
        import gt_ipc
        import gt_unlock_client
        res = ask_to_sign(gt_unlock_client, "sign_code", {"digest": digest})
    except gt_ipc.IpcError as e:
        raise IntegrityError("gt unlock did not sign the manifest: %s" % e.message)
    except Exception as e:                                  # noqa: BLE001
        raise IntegrityError("could not ask gt unlock to sign the manifest (%s)" % type(e).__name__)
    if not isinstance(res, dict) or "sig" not in res:
        raise IntegrityError("gt unlock did not sign the manifest: no signature came back")
    return {"factor": res["factor"], "nonce": res["nonce"], "sig": res["sig"],
            "requester": res["requester"]}


def verify_signature(record, home=None):
    """-> (ok, message) for a signed record, under the CURRENTLY ENROLLED platform key."""
    sig = record.get("signature")
    if not isinstance(sig, dict):
        return False, "the record says signed but carries no signature"
    return _verify_platform_sig(sig, record.get("digest"), "code-sign", "code:", home)


def _verify_totp_sig(sig, digest, purpose, prefix, home=None):
    """-> (ok, message): `sig` ({factor "totp", nonce, sig, requester}) is verified with the Ed25519 signing key
    (`sign_pub`) enrolled with the TOTP factor. Each enrolment makes a new key, so an older signature fails on the
    key itself. Refused when the unlock policy says `step_up.totp_with_platform: false`. Never raises."""
    setup_message = "TOTP signing is not set up here: re-enrol TOTP (gt_unlock.py enroll totp)"
    try:
        import gt_unlock_policy
        d = read_json(os.path.join(gt_unlock_policy.unlock_home(home_dir(home)), "enrolment.json")) or {}
        rec = (d.get("factors") or {}).get("totp")
        sign_pub = rec.get("sign_pub") if isinstance(rec, dict) else None
        sign_gen = rec.get("sign_gen") if isinstance(rec, dict) else None
        if (not isinstance(sign_pub, str) or len(sign_pub) != 64
                or any(c not in "0123456789abcdef" for c in sign_pub)
                or not isinstance(sign_gen, str) or not sign_gen):
            return False, setup_message
    except Exception:                                       # noqa: BLE001
        return False, setup_message
    try:
        eff = gt_unlock_policy.load(home_dir(home))
        allowed = (not eff.problems
                   and (eff.policy.get("step_up") or {}).get("totp_with_platform", True) is not False
                   and "totp" in ((eff.policy.get("factors") or {}).get("allowed") or []))
    except Exception:                                       # noqa: BLE001 -- fail closed
        allowed = False
    if not allowed:
        return False, ("the unlock policy does not allow an authenticator-code signature (step_up."
                       "totp_with_platform is false, totp is not in factors.allowed, or the policy cannot be read): sign with "
                       "Touch ID or Windows Hello")
    if not isinstance(sig, dict):
        return False, "the signature does not verify under the enrolled TOTP signing key"
    try:
        import base64
        import gt_unlock_ed25519
        nonce = base64.b64decode(sig["nonce"], validate=True)
        raw = base64.b64decode(sig["sig"], validate=True)
        ch = challenge(nonce, str(sig.get("requester") or ""), "totp", digest, purpose, prefix)
        ok = gt_unlock_ed25519.verify(bytes.fromhex(sign_pub), ch, raw)
    except Exception as e:                                  # noqa: BLE001
        return False, "the signature could not be checked (%s)" % type(e).__name__
    return (True, "") if ok else (False, "the signature does not verify under the enrolled TOTP signing key")


def _verify_platform_sig(sig, digest, purpose, prefix, home=None):
    """-> (ok, message): `sig` ({factor, nonce, sig, requester}) is the enrolled platform factor's signature over
    the authority's challenge for (purpose, prefix + digest)."""
    if isinstance(sig, dict) and sig.get("factor") == "totp":
        return _verify_totp_sig(sig, digest, purpose, prefix, home)
    import base64
    if not isinstance(sig, dict) or not isinstance(digest, str):
        return False, "no signature, or no digest"
    name, rec = unlock_record(home)
    if name is None or name != sig.get("factor"):
        return False, ("the record was signed with %s, which is not enrolled now (unlock was "
                       "reset?): re-run install.sh, which re-seals under the factor enrolled now" % sig.get("factor"))
    try:
        nonce = base64.b64decode(sig["nonce"], validate=True)
        raw = base64.b64decode(sig["sig"], validate=True)
        ch = challenge(nonce, str(sig.get("requester") or ""), name, digest, purpose, prefix)
        if name == "touchid":
            import gt_unlock_touchid as T
            ok = T.TouchIdFactor().verify(rec, ch, raw)
        else:
            import gt_unlock_hello as H
            ok = H.HelloFactor().verify(rec, ch, raw)
    except Exception as e:                                  # noqa: BLE001
        return False, "the signature could not be checked (%s)" % type(e).__name__
    return (True, "") if ok else (False, "the signature does not verify under the enrolled key")


# ------------------------------------------------------------------- farm corpus (0.23.0, hosted vault answers U1)
# The owner-signed manifest of the hosted farm (design rev 4, K1/K2/K5). The authority method `sign_farm_corpus`
# RECEIVES this manifest, checks it with farm_corpus_check, computes farm_corpus_digest itself and signs a challenge
# bound to that digest (purpose FARM_CORPUS_PURPOSE); the broker re-computes the digest from the manifest it holds
# and checks the signature with verify_farm_corpus. The schema, exactly (anything else is refused):
#
#   {"v": 1,
#    "rows":  [ {"name": ROW, "base_url": "https://<lowercase host>[:port]/<path>", "model": MODEL,
#                "key_ref": FILE NAME in ~/.claude/golden-thread/farm/keys/, "extras": {...},
#                "origin": ORIGIN or "", "hf_repo": REPO or "", "api": API, "provider": PROVIDER or ""} ], 1..128
#    "files": [ {"path": vault-relative "a/b.md", "sha256": 64 lowercase hex[, "provenance": "owner"|"session"]} ],
#               0..5000, strictly increasing by path (str order: no duplicates)
#    "unattended": {"U": 1..1000, "expires_at": epoch seconds, now < it <= now + 30 days, "engine": ROW},  optional
#    "classes": {CLASS: ROW, ...}                                                                    optional, <= 32
#    "source_root": "/absolute/posix/path"                                                           optional,
#    "marks": [ MARK ], 1..256, strictly increasing by name                                          optional}
#
# MARK's name = [A-Za-z0-9[][A-Za-z0-9._:[]-]{0,127}: a table row's name, or a one-off engine's host:port; never a
# space, comma, parenthesis, quote or `=`, so a name cannot read as part of its line and `settings` can name it.
# MARK (owner 2026-11-30: where a machine can sign, every engine's trust and clearance, local engines too, is read from
# this manifest and no table) = {"name", "base_url", "model", "connection", "op", "transport": the engine, as its
# service-table row names it (printable ASCII; all but name may be ""), "local": yes|no (how the farm judged it when it
# was signed), "trusted": yes|no, "cleared": L0..L3 (L0 when not trusted), "flagged": yes|no (it may take a packet only
# a vague secrets-scan match flagged; only with trusted yes)}. rows may be empty only when marks are not.
#
# ROW = [a-z0-9][a-z0-9._-]{0,31}; CLASS = [a-z][a-z0-9-]{0,31}; MODEL = 1..128 printable ASCII, no space. extras:
# str (printable ASCII, <= 200) / int / bool / list (<= 32) / dict (<= 16 keys, key [A-Za-z_][A-Za-z0-9_.-]{0,39}),
# depth <= 3, <= 512 canonical bytes -- never a float or null, so the canonical form is unique. A key reference is
# a bare file name: no keychain: reference and no other path can be signed (K1).
# origin, hf_repo, api (gt 0.23.0, owner-approved fix 2026-11-26): what the send-time checks judge a hosted row by is
# signed WITH the row, so it never comes from the session-editable services table. ORIGIN = the model's maker as one
# lower-case word ([a-z0-9][a-z0-9._-]{0,39}, gt_farm_hfscan.ORIGIN_RE) or "" (ADR-49: a first-party maker on its own
# listed host is exempt from the Hugging Face file scan; the host list itself stays the shipped/configured one).
# REPO = a Hugging Face repo id OWNER/NAME (each [A-Za-z0-9][A-Za-z0-9._-]{0,95}) or "" (the scan rules for every row
# that is not first-party). API = one of FARM_CORPUS_APIS, the adapters the broker serves; `chatgpt-plan` is the
# ChatGPT-plan sign-in's Responses API and goes with key_ref `chatgpt-plan` and nothing else (and that key_ref with no
# other api). PROVIDER = who runs the model, as the services table's `provider` column names it (one lower-case word,
# the same shape as ORIGIN) or "": the price table is found by it (spend cap, Quick Ask's per-call cap, DART's
# allowance weights). A manifest signed before these fields existed fails closed with FarmCorpusResign: re-sign it.
# base_url is https, with one exception: the local plan proxy's row (_fc_plan_proxy).
# source_root (design 46 part 2, section F): the folder whose PUBLISHED gt files (gt_published.is_published) the farm's
# level code counts as L0 public, by their real path under it. An absolute POSIX path of 2 to 512 printable ASCII
# characters, no backslash, no empty, . or .. segment (so no trailing /), no leading or trailing space. The schema
# judges the spelling only; the level code checks at every use that the folder exists and is its own real path.
FARM_CORPUS_DOMAIN = b"gt-farm-corpus-v1\0"
FARM_CORPUS_PURPOSE = "farm-corpus-sign"
FARM_CORPUS_SCOPE = "farm-corpus:"
FARM_CORPUS_SCRIPT = "gt_farm_corpus.py"
FARM_CORPUS_MAX_ROWS = 128         # owner 2026-11-27: 33 engines did not fit 32
FARM_CORPUS_MAX_FILES = 5000
FARM_CORPUS_MAX_DAYS = 30
FARM_CORPUS_MAX_ROOT = 512
FARM_CORPUS_MAX_U = 1000
FARM_CORPUS_MAX_CLASSES = 32
FARM_EXTRAS_MAX = 512
FARM_MARKS_MAX = 256
FARM_CLEARANCES = ("L0", "L1", "L2", "L3")             # gt_farm_levels.CLEARANCES: no mark opens L4 to L6
FARM_MARK_IDENTITY = ("base_url", "model", "connection", "op", "transport")        # gt_farm_hostgate._IDENTITY
_FC_MARK_KEYS = ("name",) + FARM_MARK_IDENTITY + ("local", "trusted", "cleared", "flagged")
_FC_MARK_TEXT = re.compile(r"\A[\x20-\x7e]{0,512}\Z")
_FC_MARK_NAME = re.compile(r"\A[A-Za-z0-9\[][A-Za-z0-9._:\[\]-]{0,127}\Z")
_FC_ROW = re.compile(r"\A[a-z0-9][a-z0-9._-]{0,31}\Z")
_FC_CLASS = re.compile(r"\A[a-z][a-z0-9-]{0,31}\Z")
_FC_MODEL = re.compile(r"\A[\x21-\x7e]{1,128}\Z")
_FC_KEY = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_FC_SHA = re.compile(r"\A[0-9a-f]{64}\Z")
# host: dot-separated labels, each 1-63 of [a-z0-9-] not starting or ending with '-' (no empty label: `a..b` is
# refused), at most 253 characters; port 1-65535 with no leading zero (checked as a number in _fc_url_ok)
_FC_URL = re.compile(r"\Ahttps://(?P<host>[a-z0-9.-]{1,253})(?::(?P<port>[1-9][0-9]{0,4}))?(/[\x21-\x7e]{0,190})?\Z")
_FC_LABEL = re.compile(r"\A[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
_FC_XKEY = re.compile(r"\A[A-Za-z_][A-Za-z0-9_.-]{0,39}\Z")
_FC_XSTR = re.compile(r"\A[\x20-\x7e]{0,200}\Z")
_FC_SIGNER = re.compile(r"\A" + re.escape(FARM_CORPUS_SCRIPT) + r" \(pid [0-9]{1,10}\)\Z")
_FC_ORIGIN = re.compile(r"\A[a-z0-9][a-z0-9._-]{0,39}\Z")                  # gt_farm_hfscan.ORIGIN_RE
_FC_REPO = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,95}/[A-Za-z0-9][A-Za-z0-9._-]{0,95}\Z")
FARM_CORPUS_APIS = ("openai-chat", "chatgpt-plan", "gemini-image", "gemini-audio",
                    "gemini-video")     # the adapters gt_farm_broker may serve for a hosted row (its HOSTED_APIS)
# THE ONE plain-http row (thin Claude-plan proxy): gt-farm's proxy on this machine's loopback, answering on the owner's
# own Claude plan. Core imports no farm code, so it holds its own copy of gt_farm_egress.PROXY_URL and of
# gt_farm_proxy_wire.MODELS (a test pins both). See _fc_plan_proxy.
FARM_PLAN_PROXY_URL = "http://127.0.0.1:8791/v1"
FARM_PLAN_PROXY_MODELS = ("claude-fable-5-2", "claude-opus-5-5", "claude-opus-5-6", "claude-sonnet-5-5", "claude-sonnet-5-6", "claude-haiku-5-5")
FARM_CORPUS_PLAN = "chatgpt-plan"                      # the api AND the key_ref of the ChatGPT-plan sign-in
_FC_ROW_KEYS = ("name", "base_url", "model", "key_ref", "extras", "origin", "hf_repo", "api", "provider")
_FC_ROW_KEYS_V0 = ("name", "base_url", "model", "key_ref", "extras")      # rows signed before 2026-11-26
FARM_CORPUS_RESIGN = ("re-sign the farm manifest (gt_farm_corpus.py review): its rows predate origin, hf_repo, api "
                      "and provider")


class FarmCorpusError(ValueError):
    """The manifest is not the strict farm-corpus schema; the message names the first problem."""


class FarmCorpusResign(FarmCorpusError):
    """The manifest is an older signed format (rows without origin, hf_repo, api and provider): fail closed."""


def _fc_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _fc_keys(obj, where, need, optional=()):
    if not isinstance(obj, dict):
        raise FarmCorpusError("%s must be an object" % where)
    keys = set(obj)
    if not set(need) <= keys or not keys <= set(need) | set(optional):
        raise FarmCorpusError("%s takes exactly %s%s" % (where, ", ".join(sorted(need)),
                                                         (" (optional: %s)" % ", ".join(sorted(optional)))
                                                         if optional else ""))


def _fc_url_ok(u):
    m = _FC_URL.match(u) if isinstance(u, str) else None
    if not m:
        return False
    if not all(_FC_LABEL.match(label) for label in m.group("host").split(".")):
        return False
    return m.group("port") is None or 1 <= int(m.group("port")) <= 65535


def _fc_plan_proxy(r):
    """True only for the plan proxy's row: that address spelled exactly, api openai-chat, origin anthropic, no Hugging
    Face repo, and one of its models. A row has no `local` key (the exact keys are checked first): it is hosted."""
    return (r["base_url"] == FARM_PLAN_PROXY_URL and r["api"] == "openai-chat" and r["origin"] == "anthropic"
            and r["hf_repo"] == "" and r["model"] in FARM_PLAN_PROXY_MODELS)


def _fc_extras(v, depth=0):
    if depth > 3:
        raise FarmCorpusError("extras nest more than 3 deep")
    if isinstance(v, bool) or _fc_int(v):
        return
    if isinstance(v, str):
        if not _FC_XSTR.match(v):
            raise FarmCorpusError("an extras string is not printable ASCII of at most 200 characters")
        return
    if isinstance(v, list):
        if len(v) > 32:
            raise FarmCorpusError("an extras list is longer than 32")
        for x in v:
            _fc_extras(x, depth + 1)
        return
    if isinstance(v, dict):
        if len(v) > 16 or not all(isinstance(k, str) and _FC_XKEY.match(k) for k in v):
            raise FarmCorpusError("an extras object has more than 16 keys or a bad key")
        for x in v.values():
            _fc_extras(x, depth + 1)
        return
    raise FarmCorpusError("extras hold only strings, integers, booleans, lists and objects (no float, no null)")


def _fc_path(p):
    if not isinstance(p, str) or not 1 <= len(p) <= 1024:
        raise FarmCorpusError("a file path must be a string of 1 to 1024 characters")
    try:
        p.encode("utf-8")
    except UnicodeEncodeError:
        raise FarmCorpusError("a file path is not valid UTF-8")
    if "\x00" in p or "\\" in p or p.startswith("/") or (len(p) > 1 and p[1] == ":"):
        raise FarmCorpusError("a file path must be vault-relative with / separators")
    if any(seg in ("", ".", "..") for seg in p.split("/")):
        raise FarmCorpusError("a file path has an empty, . or .. segment")


def _fc_root(p):
    """design 46 part 2: the signed source root's spelling (see the schema above)."""
    if not isinstance(p, str) or not 2 <= len(p) <= FARM_CORPUS_MAX_ROOT or not p.startswith("/"):
        raise FarmCorpusError("source_root must be an absolute POSIX path of 2 to %d characters" % FARM_CORPUS_MAX_ROOT)
    if not all(0x20 <= ord(c) <= 0x7E for c in p) or p != p.strip():
        raise FarmCorpusError("source_root must be printable ASCII with no leading or trailing space")
    if "\\" in p or any(seg in ("", ".", "..") for seg in p[1:].split("/")):
        raise FarmCorpusError("source_root has a backslash, or an empty, . or .. segment (no trailing /)")


def _fc_key_ref(ref):
    """A file name in the farm keys folder, `farm:NAME` (a file directly in the farm folder) or
    `keychain:SERVICE/ACCOUNT` (owner 2026-11-26: every hosted engine can be signed)."""
    if ref.startswith("keychain:"):
        parts = ref[len("keychain:"):].split("/")
        return len(parts) == 2 and all(_FC_KEY.match(p) for p in parts)
    return bool(_FC_KEY.match(ref[len("farm:"):] if ref.startswith("farm:") else ref))


def farm_mark_name_problem(name):
    """-> "" when a trust mark may carry the engine name `name`, else words naming the engine and what to rename."""
    if isinstance(name, str) and _FC_MARK_NAME.match(name):
        return ""
    return ('engine "%s": rename it in the service table, its name cannot be signed. A name is letters, digits and '
            '. _ - : [ ] with no spaces, starts with a letter, digit or [, and has at most 128 characters'
            % farm_escape(name).replace('"', '\\"'))


def _fc_marks(marks):
    if not isinstance(marks, list) or not 1 <= len(marks) <= FARM_MARKS_MAX:
        raise FarmCorpusError("marks must be a list of 1 to %d trust marks" % FARM_MARKS_MAX)
    names = []
    for x in marks:
        _fc_keys(x, "a trust mark", _FC_MARK_KEYS)
        bad = farm_mark_name_problem(x["name"])
        if bad:
            raise FarmCorpusError(bad)
        if not all(isinstance(x[k], str) and _FC_MARK_TEXT.match(x[k]) for k in FARM_MARK_IDENTITY):
            raise FarmCorpusError("mark %s: its address, model, connection, op and transport are printable ASCII of at "
                                  "most 512 characters" % x["name"])
        if not all(x[k] in ("yes", "no") for k in ("local", "trusted", "flagged")):
            raise FarmCorpusError("mark %s: local, trusted and flagged are yes or no" % x["name"])
        if x["cleared"] not in FARM_CLEARANCES:
            raise FarmCorpusError("mark %s: cleared is one of %s" % (x["name"], ", ".join(FARM_CLEARANCES)))
        if x["trusted"] == "no" and (x["cleared"] != "L0" or x["flagged"] != "no"):
            raise FarmCorpusError("mark %s: an engine that is not trusted is cleared L0 and takes no flagged packet"
                                  % x["name"])
        names.append(x["name"])
    if names != sorted(set(names)):
        raise FarmCorpusError("marks must be sorted by name, each name once")


def farm_mark_line(x):
    """One CHECKED trust mark as the owner reads it before signing (the Touch ID sheet, the details window and the
    sealed review's terminal): which engine, where its requests go, and what the mark opens. Every value is escaped."""
    E = farm_escape
    where = ["local" if x["local"] == "yes" else "hosted"]
    if x["base_url"]:
        where.append(E(x["base_url"]))
    if x["connection"]:
        where.append("LOTR " + E(x["connection"]) + (" " + E(x["op"]) if x["op"] else ""))
    elif x["op"]:
        where.append("op " + E(x["op"]))
    if x["transport"] not in ("", "chat-completions"):
        where.append("transport " + E(x["transport"]))
    if x["model"]:
        where.append("model " + E(x["model"]))
    if x["trusted"] != "yes":
        said = "NOT trusted"
    else:
        level = x["cleared"]
        said = "trusted up to %s (%s)" % (level, ("public", "internal", "private", "your own code")[int(level[1])])
        if x["local"] == "yes" and level == FARM_CLEARANCES[-1]:
            said += " and L4 to L6, being local"
        if x["flagged"] == "yes":       # a flagged packet is L4: only a local engine cleared L3 is ever sent one
            never = ("hosted" if x["local"] != "yes" else
                     "cleared below " + FARM_CLEARANCES[-1] if level != FARM_CLEARANCES[-1] else "")
            said += (", secret scan flagged mark (%s: never sent one)" % never if never else
                     ", takes secret scan flagged packets")
    return '"%s" (%s): %s' % (E(x["name"]), ", ".join(where), said)   # a checked name holds no quote


def farm_corpus_check(m, now=None):
    """Raise FarmCorpusError unless `m` is exactly the farm-corpus schema (see above); -> m. With `now` (epoch
    seconds) the unattended expiry must also lie in (now, now + 30 days]; without it, time is not judged (the
    broker judges expiry itself)."""
    _fc_keys(m, "the manifest", ("v", "rows", "files"),
             ("unattended", "classes", "source_root", "standing", "marks"))
    if not _fc_int(m["v"]) or m["v"] != 1:
        raise FarmCorpusError("the manifest version must be 1")
    rows = m["rows"]
    if "marks" in m:
        _fc_marks(m["marks"])
    least = 0 if "marks" in m else 1            # a machine with local engines only signs marks and no hosted row
    if not isinstance(rows, list) or not least <= len(rows) <= FARM_CORPUS_MAX_ROWS:
        raise FarmCorpusError("rows must be a list of 1 to %d hosted rows (none only with trust marks)"
                              % FARM_CORPUS_MAX_ROWS)
    names = []
    for r in rows:
        if isinstance(r, dict) and set(_FC_ROW_KEYS_V0) <= set(r) < set(_FC_ROW_KEYS):
            raise FarmCorpusResign(FARM_CORPUS_RESIGN)
        _fc_keys(r, "a row", _FC_ROW_KEYS)
        if not isinstance(r["name"], str) or not _FC_ROW.match(r["name"]):
            raise FarmCorpusError("a row name must match [a-z0-9][a-z0-9._-]{0,31}")
        if not (_fc_url_ok(r["base_url"]) or _fc_plan_proxy(r)):
            raise FarmCorpusError("row %s: base_url must be https://<lowercase host>[:port][/path], printable, "
                                  "no user, query or fragment" % r["name"])
        if any(c in r["base_url"] for c in "@?#\\"):
            raise FarmCorpusError("row %s: base_url carries a user, query, fragment or backslash" % r["name"])
        if not isinstance(r["model"], str) or not _FC_MODEL.match(r["model"]):
            raise FarmCorpusError("row %s: model must be 1 to 128 printable characters, no space" % r["name"])
        if not isinstance(r["key_ref"], str) or not _fc_key_ref(r["key_ref"]):
            raise FarmCorpusError("row %s: key_ref must be a file name in the farm keys folder (no keychain:, "
                                  "no path)" % r["name"])
        if not isinstance(r["extras"], dict):
            raise FarmCorpusError("row %s: extras must be an object" % r["name"])
        _fc_extras(r["extras"])
        if len(_fc_canon(r["extras"])) > FARM_EXTRAS_MAX:
            raise FarmCorpusError("row %s: extras are over %d bytes" % (r["name"], FARM_EXTRAS_MAX))
        if not isinstance(r["origin"], str) or (r["origin"] and not _FC_ORIGIN.match(r["origin"])):
            raise FarmCorpusError("row %s: origin is the model's maker as one lower-case word "
                                  "([a-z0-9][a-z0-9._-]{0,39}), or empty" % r["name"])
        if not isinstance(r["hf_repo"], str) or (r["hf_repo"] and not _FC_REPO.match(r["hf_repo"])):
            raise FarmCorpusError("row %s: hf_repo is a Hugging Face repo id OWNER/NAME, or empty" % r["name"])
        if not isinstance(r["provider"], str) or (r["provider"] and not _FC_ORIGIN.match(r["provider"])):
            raise FarmCorpusError("row %s: provider is one lower-case word ([a-z0-9][a-z0-9._-]{0,39}), or empty"
                                  % r["name"])
        if r["api"] not in FARM_CORPUS_APIS:
            raise FarmCorpusError("row %s: api must be one of %s" % (r["name"], ", ".join(FARM_CORPUS_APIS)))
        if (r["api"] == FARM_CORPUS_PLAN) != (r["key_ref"] == FARM_CORPUS_PLAN):
            raise FarmCorpusError("row %s: api %s and key_ref %s go together (the ChatGPT-plan sign-in speaks only "
                                  "its own api)" % (r["name"], FARM_CORPUS_PLAN, FARM_CORPUS_PLAN))
        names.append(r["name"])
    if names != sorted(set(names)):
        raise FarmCorpusError("rows must be sorted by name, each name once")
    files = m["files"]
    if not isinstance(files, list) or len(files) > FARM_CORPUS_MAX_FILES:
        raise FarmCorpusError("files must be a list of at most %d entries" % FARM_CORPUS_MAX_FILES)
    prev = None
    for e in files:
        _fc_keys(e, "a file entry", ("path", "sha256"), ("provenance",))
        _fc_path(e["path"])
        if not isinstance(e["sha256"], str) or not _FC_SHA.match(e["sha256"]):
            raise FarmCorpusError("a file sha256 must be 64 lowercase hex")
        if "provenance" in e and e["provenance"] not in ("owner", "session"):
            raise FarmCorpusError("provenance is owner or session")
        if prev is not None and not prev < e["path"]:
            raise FarmCorpusError("files must be sorted by path, each path once")
        prev = e["path"]
    if "unattended" in m:
        u = m["unattended"]
        _fc_keys(u, "the unattended block", ("U", "expires_at", "engine"))
        if not _fc_int(u["U"]) or not 1 <= u["U"] <= FARM_CORPUS_MAX_U:
            raise FarmCorpusError("U must be an integer from 1 to %d" % FARM_CORPUS_MAX_U)
        if not _fc_int(u["expires_at"]) or u["expires_at"] <= 0:
            raise FarmCorpusError("expires_at must be epoch seconds")
        if now is not None and not now < u["expires_at"] <= now + FARM_CORPUS_MAX_DAYS * 86400:
            raise FarmCorpusError("the unattended expiry must be in the future and at most %d days away"
                                  % FARM_CORPUS_MAX_DAYS)
        if u["engine"] not in names:
            raise FarmCorpusError("the unattended engine must name a row")
    if "classes" in m:
        c = m["classes"]
        if not isinstance(c, dict) or len(c) > FARM_CORPUS_MAX_CLASSES:
            raise FarmCorpusError("classes must be an object of at most %d entries" % FARM_CORPUS_MAX_CLASSES)
        for k, v in c.items():
            if not isinstance(k, str) or not _FC_CLASS.match(k) or v not in names:
                raise FarmCorpusError("each class must match [a-z][a-z0-9-]{0,31} and name a row")
    if "source_root" in m:
        _fc_root(m["source_root"])
    if "standing" in m:                             # owner 2026-11-26: engines farm packets reach without a hold
        s = m["standing"]
        _fc_keys(s, "the standing block", ("engines",))
        e = s["engines"]
        if not isinstance(e, list) or not e or not all(isinstance(x, str) and x in names for x in e) \
                or e != sorted(set(e)):
            raise FarmCorpusError("standing engines must be signed rows, sorted, each once")
    return m


def _fc_canon(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def farm_corpus_canonical(m):
    """The canonical bytes of a CHECKED manifest: sorted keys, no spaces, ASCII escapes (never a float)."""
    return _fc_canon(m)


def farm_corpus_digest(m):
    """sha256(FARM_CORPUS_DOMAIN + canonical JSON), hex. The authority computes this itself; no caller digest."""
    return hashlib.sha256(FARM_CORPUS_DOMAIN + farm_corpus_canonical(m)).hexdigest()


_FC_NAMED = {0x00: "<NUL>", 0x09: "<TAB>", 0x0A: "<LF>", 0x0D: "<CR>", 0x1B: "<ESC>", 0x7F: "<DEL>"}


def farm_escape(s):
    """The shared renderer rule for one string shown to the owner (signing prompt, review and approval windows):
    every code point outside printable ASCII 0x20-0x7E is shown as \\u{HEX}; CR, ESC, LF, TAB, NUL, DEL are named,
    other C0 as <C0 hh> and C1 as <C1 hh>; trailing spaces as <SP>. `\\` and `<` are escaped too, so a name can
    never imitate an escape. The result is printable ASCII only."""
    s = str(s)
    out = []
    for ch in s:
        o = ord(ch)
        if o in _FC_NAMED:
            out.append(_FC_NAMED[o])
        elif o < 0x20:
            out.append("<C0 %02X>" % o)
        elif 0x80 <= o <= 0x9F:
            out.append("<C1 %02X>" % o)
        elif ch == "\\":
            out.append("\\\\")
        elif ch == "<":
            out.append("\\u{3C}")
        elif o <= 0x7E:
            out.append(ch)
        else:
            out.append("\\u{%X}" % o)
    n = len(s) - len(s.rstrip(" "))
    if n:
        out[len(out) - n:] = ["<SP>"] * n
    return "".join(out)


def farm_escape_needed(s):
    """True when farm_escape changes `s` (a hidden, control or non-ASCII character, or trailing space)."""
    return farm_escape(s) != s


# How long a farm signing request waits for the authority (2026-11-28): its details window may stay open for
# gt_unlockd_methods.FARM_DETAILS_TIMEOUT_S (600 s), then Touch ID; the default reply wait (300 s) was shorter.
FARM_SIGN_WAIT_S = 900.0


def sign_farm_corpus(manifest, home=None):
    """For the sealed gt_farm_corpus.py: ask the authority to sign this manifest. -> {factor, nonce, sig, requester,
    digest, shown}. Raises IntegrityError when unlock is off, no platform factor is enrolled, or the authority
    refused. The digest returned is the authority's own; the caller sends none."""
    if not unlock_enabled(home):
        raise IntegrityError("signing the farm corpus needs gt unlock on, with Touch ID or Windows Hello")
    try:
        import gt_ipc
        import gt_unlock_client
        res = ask_to_sign(gt_unlock_client, "sign_farm_corpus", {"manifest": manifest}, timeout=FARM_SIGN_WAIT_S)
    except gt_ipc.IpcError as e:
        raise IntegrityError("gt unlock did not sign the farm corpus: %s" % e.message)
    except Exception as e:                                  # noqa: BLE001
        raise IntegrityError("could not ask gt unlock to sign the farm corpus (%s)" % type(e).__name__)
    if not isinstance(res, dict) or "sig" not in res:
        raise IntegrityError("gt unlock did not sign the farm corpus: no signature came back")
    return {k: res.get(k) for k in ("factor", "nonce", "sig", "requester", "digest", "shown")}


def verify_farm_corpus(manifest, signature, home=None):
    """-> (ok, message): the manifest has the strict schema, its digest is re-computed HERE, the signer named in the
    signature is the sealed gt_farm_corpus.py, and the enrolled platform key signed the farm-corpus challenge for
    that digest. Expiry is not judged here (see farm_corpus_check(m, now))."""
    try:
        farm_corpus_check(manifest)
    except FarmCorpusError as e:
        return False, "the manifest is not a farm corpus: %s" % e
    if not isinstance(signature, dict) or not _FC_SIGNER.match(str(signature.get("requester") or "")):
        return False, "the corpus was not signed through the sealed %s" % FARM_CORPUS_SCRIPT
    return _verify_platform_sig(signature, farm_corpus_digest(manifest), FARM_CORPUS_PURPOSE, FARM_CORPUS_SCOPE,
                                home)


# ------------------------------------------------------- the owner's accepted secret-scan lines (0.23.0, farm)
# The farm honours a secret-scan finding only when THIS record accepts it (owner 2026-11-28: "any line I have
# accepted"). A baseline file in a tree is not it: a session can write that. The record is signed the way the farm
# corpus is: the sealed gt_farm_secrets.py (a person's terminal, `python3 -I`, no Claude Code above it) shows each
# flagged line, builds the entries and sends the MANIFEST; the authority method `sign_farm_secrets` checks it with
# farm_secrets_check, computes farm_secrets_digest itself and signs a challenge for purpose FARM_SECRETS_PURPOSE.
# The schema, exactly (anything else is refused):
#   {"v": 1, "entries": [{"rule": RULE, "path": ABSOLUTE REAL PATH, "hash": gt_baseline.slow_hash, "count": N}]}
# entries 1..FARM_SECRETS_MAX_ENTRIES, sorted by (rule, path, hash), each key once. The hash is gt_baseline's
# (PBKDF2 of the normalised line, salted with the rule and the path with <ver> segments): no line or value is kept.
FARM_SECRETS_DOMAIN = b"gt-farm-secrets-v1\0"
FARM_SECRETS_PURPOSE = "farm-secrets-sign"
FARM_SECRETS_SCOPE = "farm-secrets:"
FARM_SECRETS_SCRIPT = "gt_farm_secrets.py"
FARM_SECRETS_MAX_ENTRIES = 1000
FARM_SECRETS_MAX_COUNT = 1000
FARM_SECRETS_MAX_PATH = 1024
_FS_SIGNER = re.compile(r"\A" + re.escape(FARM_SECRETS_SCRIPT) + r" \(pid [0-9]{1,10}\)\Z")
_FS_RULE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_FS_HASH = re.compile(r"\Apbkdf2-sha256-[0-9]{1,7}:[0-9a-f]{64}\Z")


class FarmSecretsError(ValueError):
    pass


def farm_secrets_check(m):
    """-> m when it is exactly the accepted-lines schema; FarmSecretsError naming what is wrong otherwise."""
    if not isinstance(m, dict) or set(m) != {"v", "entries"}:
        raise FarmSecretsError("the record must hold exactly v and entries")
    if type(m["v"]) is not int or m["v"] != 1:
        raise FarmSecretsError("v must be 1")
    es = m["entries"]
    if not isinstance(es, list) or not 1 <= len(es) <= FARM_SECRETS_MAX_ENTRIES:
        raise FarmSecretsError("entries must be a list of 1 to %d" % FARM_SECRETS_MAX_ENTRIES)
    keys = []
    for e in es:
        if not isinstance(e, dict) or set(e) != {"rule", "path", "hash", "count"}:
            raise FarmSecretsError("an entry must hold exactly rule, path, hash and count")
        r, p, h, n = e["rule"], e["path"], e["hash"], e["count"]
        if not isinstance(r, str) or not _FS_RULE.match(r):
            raise FarmSecretsError("a rule id is 1 to 64 letters, digits, dots, dashes or underscores")
        if not isinstance(p, str) or not 1 < len(p) <= FARM_SECRETS_MAX_PATH or not os.path.isabs(p) \
                or any(ord(c) < 0x20 or ord(c) == 0x7F for c in p):
            raise FarmSecretsError("a path must be absolute, at most %d characters, with no control character"
                                   % FARM_SECRETS_MAX_PATH)
        if not isinstance(h, str) or not _FS_HASH.match(h):
            raise FarmSecretsError("a hash must be gt_baseline's slow hash")
        if type(n) is not int or not 1 <= n <= FARM_SECRETS_MAX_COUNT:
            raise FarmSecretsError("a count is an integer from 1 to %d" % FARM_SECRETS_MAX_COUNT)
        keys.append((r, p, h))
    if keys != sorted(set(keys)):
        raise FarmSecretsError("entries must be sorted by rule, path and hash, each once")
    return m


def farm_secrets_digest(m):
    """sha256(FARM_SECRETS_DOMAIN + canonical JSON), hex. The authority computes this itself; no caller digest."""
    return hashlib.sha256(FARM_SECRETS_DOMAIN + _fc_canon(m)).hexdigest()


def sign_farm_secrets(manifest, home=None, lines=None):
    """For the sealed gt_farm_secrets.py: ask the authority to sign the accepted lines. `lines`: one line per entry,
    in entry order, for the authority's details window (it checks each against its entry's hash). -> {factor, nonce,
    sig, requester, digest, shown}. Raises IntegrityError when unlock is off, no platform factor is enrolled, or the
    authority refused."""
    if not unlock_enabled(home):
        raise IntegrityError("signing accepted lines needs gt unlock on, with Touch ID or Windows Hello")
    params = {"manifest": manifest}
    if lines is not None:
        params["lines"] = lines
    try:
        import gt_ipc
        import gt_unlock_client
        res = ask_to_sign(gt_unlock_client, "sign_farm_secrets", params, timeout=FARM_SIGN_WAIT_S)
    except gt_ipc.IpcError as e:
        raise IntegrityError("gt unlock did not sign the accepted lines: %s" % e.message)
    except Exception as e:                                  # noqa: BLE001
        raise IntegrityError("could not ask gt unlock to sign the accepted lines (%s)" % type(e).__name__)
    if not isinstance(res, dict) or "sig" not in res:
        raise IntegrityError("gt unlock did not sign the accepted lines: no signature came back")
    return {k: res.get(k) for k in ("factor", "nonce", "sig", "requester", "digest", "shown")}


def verify_farm_secrets(manifest, signature, home=None):
    """-> (ok, message): the record has the strict schema, its digest is re-computed HERE, the signer named is the
    sealed gt_farm_secrets.py, and the enrolled platform key signed the farm-secrets challenge for that digest."""
    try:
        farm_secrets_check(manifest)
    except FarmSecretsError as e:
        return False, "the record is not an accepted-lines record: %s" % e
    if not isinstance(signature, dict) or not _FS_SIGNER.match(str(signature.get("requester") or "")):
        return False, "the accepted lines were not signed through the sealed %s" % FARM_SECRETS_SCRIPT
    return _verify_platform_sig(signature, farm_secrets_digest(manifest), FARM_SECRETS_PURPOSE, FARM_SECRETS_SCOPE,
                                home)


# ------------------------------------------------------------------------ the farm-sending period (0.23.0, farm)
# The owner opens a period in which farm jobs may be sent: the sealed gt_farm_open.py asks the authority method
# `sign_farm_period`, which makes the id and the end itself and signs a challenge for purpose FARM_PERIOD_PURPOSE,
# scope FARM_PERIOD_SCOPE + "<id>:<ends_at>:<lock>". `lock` is the id of the lockdown the owner was shown, or "-".
FARM_PERIOD_PURPOSE = "farm-period"
FARM_PERIOD_SCOPE = "farm-period:"
FARM_PERIOD_SCRIPT = "gt_farm_open.py"
_FP_SIGNER = re.compile(r"\A" + re.escape(FARM_PERIOD_SCRIPT) + r" \(pid [0-9]{1,10}\)\Z")
_FP_ID = re.compile(r"\A[0-9a-f]{8,64}\Z")


def verify_farm_period(record, home=None):
    """-> (ok, message): `record` is exactly {id, ends_at, lock, proof}, the signer named is the sealed
    gt_farm_open.py, and the enrolled platform key signed the farm-period challenge for these three values. No
    authority is asked, nothing is prompted or written, and it never raises.

    Expiry is NOT judged here: a past `ends_at` still verifies. The broker checks `now < ends_at` itself."""
    try:
        if not isinstance(record, dict) or set(record) != {"id", "ends_at", "lock", "proof"}:
            return False, "the record must hold exactly id, ends_at, lock and proof"
        ident, ends_at, lock, proof = record["id"], record["ends_at"], record["lock"], record["proof"]
        if not isinstance(ident, str) or not _FP_ID.match(ident):
            return False, "the period id is not 8 to 64 lowercase hex characters"
        if type(ends_at) is not int or ends_at <= 0:
            return False, "ends_at is not a positive whole number of epoch seconds"
        if not isinstance(lock, str) or not (lock == "-" or _FP_ID.match(lock)):
            return False, "lock is neither - nor a lockdown id"
        if not isinstance(proof, dict) or not _FP_SIGNER.match(str(proof.get("requester") or "")):
            return False, "the period was not signed through the sealed %s" % FARM_PERIOD_SCRIPT
        return _verify_platform_sig(proof, "%s:%d:%s" % (ident, ends_at, lock), FARM_PERIOD_PURPOSE,
                                    FARM_PERIOD_SCOPE, home)
    except Exception as e:                                  # noqa: BLE001 - a damaged enrolment.json raises
        return False, "the period could not be checked (%s)" % type(e).__name__


# --------------------------------------------------------------------------------- seal and engine
def precompile(home=None):
    """Compile every .py under the code roots with the interpreter running this AND the one the
    hooks use (the recorded interpreter, when different), BEFORE the lock. -> (n_interpreters, notes)."""
    p = P(home)
    interps = [sys.executable]
    try:
        with open(os.path.join(p["gt"], "python"), encoding="utf-8") as fh:
            rec = fh.readline().strip()
        if rec and os.path.isabs(rec) and os.access(rec, os.X_OK) and \
                os.path.realpath(rec) != os.path.realpath(sys.executable):
            interps.append(rec)
    except OSError:
        pass
    notes = []
    env = {k: v for k, v in os.environ.items() if k != "PYTHONDONTWRITEBYTECODE"}
    for py in interps:
        for r in code_roots(home):
            c = subprocess.run([py, "-m", "compileall", "-q", r], capture_output=True, text=True,
                               env=env)
            if c.returncode != 0:
                first = (c.stdout + c.stderr).strip().splitlines()[:1]
                notes.append("%s: some files did not compile (%s)" % (os.path.basename(r), first))
    return len(interps), notes


def remove_bytecode(home=None):
    import shutil
    n = 0
    for r in code_roots(home):
        for dirpath, dirs, _files in os.walk(r):
            for d in list(dirs):
                if d == "__pycache__":
                    shutil.rmtree(os.path.join(dirpath, d), ignore_errors=True)
                    dirs.remove(d)
                    n += 1
    return n


def pin_fp(home=None):
    """The fingerprint of the pinned release key (release-key.json), computed from its public key line, or
    None when nothing is pinned, or "invalid" when the file is there but unreadable."""
    import base64
    path = P(home)["pin"]
    if not os.path.lexists(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            line = json.load(fh)["public"]
        blob = base64.b64decode(line.split()[1], validate=True)
        return "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
        return "invalid"


def pin_how(home=None):
    try:
        with open(P(home)["pin"], encoding="utf-8") as fh:
            return json.load(fh).get("how")
    except (OSError, ValueError, AttributeError):
        return None


def pin_label(home=None):
    try:
        with open(P(home)["pin"], encoding="utf-8") as fh:
            return json.load(fh).get("label")
    except (OSError, ValueError, AttributeError):
        return None


def release_fields(home=None, previous=None, release=None):
    """The release fields a seal records. `release` is what the install holder verified ({verdict, serial,
    label}); without it the release is `unsigned`. The serial floor never drops: an unsigned install keeps the
    sealed serial (design 27 L1); only a verdict of ROLLBACK may lower it. With no `release` (a settings change,
    a re-seal) the previous record's release fields are kept, so a signed install stays signed (review F13)."""
    if release is None and isinstance(previous, dict) and previous.get("release"):
        release = {"verdict": previous.get("release"), "serial": previous.get("release_serial"),
                   "label": previous.get("label")}
        if previous.get("release_reason"):
            release["reason"] = previous.get("release_reason")
    release = release or {}
    verdict = str(release.get("verdict") or "unsigned").lower()
    prev = (previous or {}).get("release_serial") if isinstance(previous, dict) else None
    serial = release.get("serial")
    if verdict == "signed" and isinstance(serial, int):
        serial = max(serial, prev) if isinstance(prev, int) else serial
    elif verdict == "rollback" and isinstance(serial, int):
        pass
    else:
        serial = prev if isinstance(prev, int) else None
    fp = pin_fp(home)
    out = {"release_key_fp": fp if fp != "invalid" else None,
           "release": "signed" if verdict in ("signed", "rollback") else "unsigned",
           "release_serial": serial, "label": release.get("label") or pin_label(home)}
    if out["release"] == "unsigned" and isinstance(release.get("reason"), str) and release["reason"]:
        out["release_reason"] = release["reason"][:300]
    return out


def seal(home=None, signer=None, cross_check=True, release=None):
    """Write integrity.json for what is on disk NOW. Refuses code that differs from the release
    manifest. -> the record. Signed when `signer(digest)` returns a signature record, else pinned;
    signer=False never signs. `release` is the install holder's verdict (release_fields)."""
    p = P(home)
    if cross_check:
        bad = release_cross_check(home)
        if bad:
            raise IntegrityError("refusing to seal: installed code differs from the release "
                                 "manifest:\n  " + "\n  ".join(bad[:8]))
    cfg = config(home)
    files = file_map(home, include_pyc=GP.effective("paranoid.os_lock", cfg))
    version = _installed_version(home)
    sealed_parts = {k: GP.effective(k, cfg) for k in GP.KEYS}
    previous = read_record(home)
    floor = journal_floor(home, previous)
    rel = release_fields(home, previous, release)
    digest = digest_of(version, files, sealed_parts, floor, rel)
    rec = {"schema": SCHEMA, "version": version, "created": int(time.time()), "digest": digest,
           "files": files, "parts": sealed_parts}
    rec.update(rel)
    if floor is not None:
        rec["exec_journal"] = floor
    if signer is False:
        sig = None
    else:
        if not signer and unlock_enabled(home) and (unlock_record(home)[0] is not None
                                                        or totp_can_sign(home)):
            # G5: say what is about to happen BEFORE the prompt, and name the fingerprint, so the person can compare it
            # with the one the prompt shows. A signing prompt that does not match what an install printed is not this
            # install's.
            sys.stderr.write(SIGN_EXPLAINER % digest[:16])
        sig = signer(digest) if signer else sign_digest(digest, home)
    if isinstance(sig, dict) and sig.get("factor") == "totp":
        ok, why = _verify_totp_sig(sig, digest, "code-sign", "code:", home)
        if not ok:
            raise IntegrityError("refusing to seal: the code signature gt unlock returned does not verify (%s)" % why)
    if sig:
        rec["mode"], rec["signature"] = "signed", sig
    else:
        rec["mode"], rec["signature"] = "pinned", None
        rec["pin"] = {"manifest_sha256": sha256_file(p["manifest"]) if os.path.isfile(p["manifest"])
                      else None, "digest": digest}
    write_json(p["integrity"], rec)
    write_spare(home, rec)
    if not os.path.lexists(p["txn_lock"]):
        with open(p["txn_lock"], "w", encoding="utf-8", newline="\n"):
            pass
    return rec


def write_spare(home=None, rec=None):
    """integrity/spare/: a copy of every sealed file that has no sealed twin (no other file in the record with
    the same sha) -- the generated files restore cannot find anywhere else. Rewritten at every seal; locked with
    the meta dir. -> the number of files copied."""
    import shutil
    p = P(home)
    rec = rec or read_record(home) or {}
    files = rec.get("files") or {}
    count = {}
    for sha in files.values():
        count[sha] = count.get(sha, 0) + 1
    if os.path.isdir(p["spare"]):
        unlock_tree(p["spare"])
        shutil.rmtree(p["spare"], ignore_errors=True)
    n = 0
    for rel, sha in sorted(files.items()):
        if count[sha] > 1 or str(sha).startswith("link:"):
            continue
        src = os.path.join(p["claude"], rel)
        dst = os.path.join(p["spare"], *rel.split("/"))
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copyfile(src, dst)
            if sha256_file(dst) == sha:
                n += 1
            else:
                os.unlink(dst)
        except OSError:
            continue
    return n


def _drop(*paths):
    for f in paths:
        try:
            os.unlink(f)
        except OSError:
            pass


def begin_txn(home=None, why="change"):
    """T2: take the txn lock (non-blocking) and write integrity/txn.json, so hooks say "gt is being updated"
    instead of tripping on a half-written tree, detectors do not latch, and T5/T13/restore leave the tree alone.
    -> the lock to pass to end_txn, or None when someone else holds it."""
    p = P(home)
    if not os.path.lexists(p["txn_lock"]):
        os.makedirs(p["meta"], exist_ok=True)
        was = is_locked(p["meta"])
        if was:
            _entry_lock(p["meta"], "dir", False)
        try:
            with open(p["txn_lock"], "a", encoding="utf-8", newline="\n"):
                pass
        except OSError:
            pass
        finally:
            if was:
                _entry_lock(p["meta"], "dir", True)
    lk = take_txn(home)
    if lk is None:
        return None
    was = is_locked(p["meta"])
    if was:
        _entry_lock(p["meta"], "dir", False)
    try:
        if os.path.lexists(p["txn"]):
            _entry_lock(p["txn"], "file", False)
        fd = os.open(p["txn"], os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o644)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps({"schema": SCHEMA, "by": str(why)[:120], "pid": os.getpid()}) + "\n")
    except OSError:
        lk.release()
        return None
    finally:
        if was:
            _entry_lock(p["meta"], "dir", True)
    return lk


def end_txn(home=None, lk=None):
    p = P(home)
    if os.path.isdir(p["meta"]):
        was = is_locked(p["meta"])
        if was:
            _entry_lock(p["meta"], "dir", False)
        _drop(p["txn"])
        if was:
            _entry_lock(p["meta"], "dir", True)
        elif not os.path.lexists(p["integrity"]) and not os.path.lexists(p["sealed"]):
            try:
                os.rmdir(p["meta"])
            except OSError:
                pass
    if lk is not None:
        lk.release()


def converge(home=None, signer=None, cross_check=True, allow_tripped=False, release=None, holder=False):
    """converge() inside a txn (T2, review F5): `holder` means the caller (the install holder) already holds the
    txn lock and wrote the txn."""
    p = P(home)
    if not os.path.isdir(p["hooks"]):
        return ["nothing installed under %s: the settings take effect at the next install"
                % os.path.relpath(p["gt"], p["home"]).replace(os.sep, "/")], []
    if not allow_tripped and tripped(home):
        # checked BEFORE anything is unlocked: re-sealing now would bless the tampered bytes (T12)
        return [], [tripped_refusal(home, "the protection cannot be changed")]
    if holder:
        return _converge(home, signer, cross_check, release)
    if not allow_tripped:
        # never re-seal over a record that fails NOW (review R3): a tampered file not yet latched would otherwise be
        # sealed clean by a presence-gated settings change or relock. detect() latches it.
        v = detect(home, "converge")
        if v["trip"] and _gate().active(P(home)["gt"]):     # a 0.22 record at the old place is migrated, not judged
            return [], ["refused: the installed code does not match its sealed record (%s), so the protection is not "
                        "changed; %s" % (v["trip"][0], ROUTE_TRIPPED)]
    lk = begin_txn(home, "converge")
    if lk is None:
        return [], ["an install or another change holds gt's code (the txn lock is held); nothing was changed"]
    try:
        return _converge(home, signer, cross_check, release)
    finally:
        end_txn(home, lk)


def _converge(home=None, signer=None, cross_check=True, release=None):
    """Make the machine match the `paranoid` settings. NO presence check here: callers decide.
    -> (messages, errors). Idempotent.

      want os_lock or signed_manifest:
        unlock everything -> (compile, if os_lock) -> seal (if signed_manifest, else drop the
        record) -> lock (if os_lock) -> stamp -> lock the record
      want neither: unlock everything, drop the record, stamps, token and bytecode."""
    msgs, errs = [], []
    p = P(home)
    cfg = config(home)
    want_lock = GP.effective("paranoid.os_lock", cfg)
    want_seal = GP.effective("paranoid.signed_manifest", cfg)
    unlock_all(home)
    migrate_meta(home)
    if not want_lock and not want_seal:
        _drop(p["integrity"], p["stamps"], p["token"], p["sealed"], p["txn_lock"])
        import shutil
        shutil.rmtree(p["spare"], ignore_errors=True)
        try:
            os.rmdir(p["meta"])
        except OSError:
            pass
        n = remove_bytecode(home)
        msgs.append("unlocked; no record kept%s" % ("; compiled bytecode removed" if n else ""))
        return msgs, errs
    write_json(p["sealed"], {"schema": SCHEMA, "created": int(time.time()),
                             "parts": {k: GP.effective(k, cfg) for k in GP.KEYS}})
    if want_lock:
        _n, notes = precompile(home)
        msgs += notes
    else:
        remove_bytecode(home)
    rec = None
    if want_seal:
        try:
            rec = seal(home, signer=signer, cross_check=cross_check, release=release)
        except IntegrityError as e:
            errs.append(str(e))
            return msgs, errs
    else:
        _drop(p["integrity"], p["stamps"])
    if want_lock:
        total = 0
        for r in code_roots(home):
            c, e = lock_tree(r)
            total += c
            errs += e
        for f in seal_files(home):
            _entry_lock(f, "file", True)
            total += 1
        msgs.append("locked %d entries under %d roots" % (total, len(code_roots(home))))
    if rec:
        write_stamps(home, rec)
        msgs.append("sealed %d files (%s)" % (len(rec["files"]), rec["mode"] if rec["mode"] ==
                                              "signed" else "pinned: not signed, weaker"))
        if want_lock:
            lock_meta(home)
    elif want_lock:
        lock_meta(home)
    return msgs, errs


# ------------------------------------------------------------------------- the txn lock, T5 and T13
class _TxnLock:
    def __init__(self, fd):
        self.fd = fd

    def release(self):
        if self.fd is None:
            return
        try:
            if IS_WINDOWS:
                import msvcrt
                os.lseek(self.fd, 0, 0)
                msvcrt.locking(self.fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(self.fd)
        self.fd = None

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        self.release()


class _NoSidecar(_TxnLock):
    """A record sealed before the sidecar existed: nothing to lock, and no live install can hold one."""
    def __init__(self):
        super().__init__(None)


def txn_lock(home=None, nonblocking=True):
    """Take the install holder's sidecar lock (integrity/txn.lock) -> a lock object to release(), or None when
    it is held (a live install wins: the caller leaves). The fd is not inherited by children (design 27 L3)."""
    p = P(home)
    path = p["txn_lock"]
    if not os.path.lexists(path):
        if os.path.lexists(p["txn"]):
            return None                                     # an install is in progress and nothing proves it dead
        return _NoSidecar()
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_CLOEXEC", 0))
    except OSError:
        return None
    os.set_inheritable(fd, False)
    try:
        if IS_WINDOWS:
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_NBLCK if nonblocking else msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | (fcntl.LOCK_NB if nonblocking else 0))
    except OSError:
        os.close(fd)
        return None
    return _TxnLock(fd)


GT_PROCESS_MARKS = ("golden-thread", "gt_integrity", "gt_settings", "gt_unlock", "gt_components", "gt_doctor",
                    "install.sh")


def _txn_info(home=None):
    return read_json(P(home)["txn"]) or {}


def _is_gt_process(pid):
    """Is `pid` alive and running gt's code? This process always is (it imported this module). POSIX reads the
    command line with ps; Windows has no portable read, so a live pid counts."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if not _pid_alive(pid):                                 # never os.kill(pid, 0) on Windows (review W2)
        return False
    if IS_WINDOWS:
        return True
    try:
        out = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True,
                             timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return any(m in out for m in GT_PROCESS_MARKS)


def txn_holder_live(home=None):
    """A txn is LIVE only when its lock is held AND the pid it names is alive AND that process runs gt (review
    N3). A txn with no sidecar, a dead pid, or a holder that is not gt is stale: it is verified, then healed or
    tripped, like a crashed install."""
    p = P(home)
    if not os.path.lexists(p["txn"]):
        return False
    lk = txn_lock(home)
    if lk is not None and not isinstance(lk, _NoSidecar):
        lk.release()
        return False
    return _is_gt_process(_txn_info(home).get("pid"))


def take_txn(home=None, wait_s=2.0):
    """-> a lock to act under, or None when a LIVE gt holder has the tree (then the caller leaves).

    Lock held and NO txn.json: a gt process holds it for a moment (heal, restore, a liveness probe, an install
    between taking the lock and writing its txn), so it is retried for `wait_s` and then None (review R1). Only
    "txn.json and no sidecar, naming a dead pid or a process that is not gt" and "lock held, and txn.json names a
    live process that is not gt" are stale: the caller then acts without the lock, like a crashed install. "Lock
    held, and txn.json names a DEAD pid" is waited on (review R1): a dead pid holds no lock, so someone alive does."""
    deadline = time.monotonic() + max(0.0, wait_s)
    while True:
        lk = txn_lock(home)
        if lk is not None:
            return lk
        if os.path.lexists(P(home)["txn"]):
            pid = _txn_info(home).get("pid")
            if _is_gt_process(pid):
                return None
            if not (os.path.lexists(P(home)["txn_lock"]) and not _pid_alive(pid)):
                return _NoSidecar()                         # stale: no sidecar, or a live non-gt holder (N3)
            # review R1: the lock IS held but txn.json names a DEAD pid, which cannot be the holder (a lock dies with
            # its process): someone alive holds it for a moment (a heal, a restore). Wait for it; never lockless.
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.1)


def lock_only(home=None, lock=True):
    """T13: lock every code root and the meta dir again and restamp, with NO seal and NO presence. Only for a
    tree that verifies (the caller checks). lock=False (os_lock off) only restamps. -> errors."""
    rec = read_record(home)
    errs = []
    if lock:
        for r in code_roots(home):
            _n, e = lock_tree(r)
            errs += e
        for f in seal_files(home):
            e = _entry_lock(f, "file", True)
            errs += [e] if e else []
    if rec:
        unlock_meta(home)
        try:
            write_stamps(home, rec)
        finally:
            if lock:
                lock_meta(home)
    elif lock:
        lock_meta(home)
    return errs


def heal(home=None, detector="session-start", out=None):
    """T5 and T13, outside hooks only (session start, the doctor, console start). -> "off" | "held" | "healed"
    | "refused" | "relocked" | "clean" | "tripped". Takes the txn lock non-blocking and leaves if an install
    holds it. A crashed install (txn left) is healed only when the tree verifies against the record; an unlocked
    entry that verifies is locked again. Never re-seals, never asks anyone."""
    p = P(home)
    G = _gate()
    if not G.active(p["gt"]):
        return "off"
    lk = take_txn(home)
    if lk is None:
        return "held"
    with lk:
        if tripped(home):
            return "tripped"
        v = verify(home)
        want_lock = GP.enforced("paranoid.os_lock", config(home), p["home"])
        if os.path.lexists(p["txn"]):
            if v["trip"]:
                return "refused"
            unlock_meta(home)
            _drop(p["txn"])
            lock_only(home, lock=want_lock)
            journal_event(home, "txn")
            log_change(p["home"], event="txn-healed", by=detector)
            return "healed"
        if "unlocked" in [i["kind"] for i in v["items"]] and not v["trip"] and want_lock:
            lock_only(home)
            return "relocked"
        if out is not None:
            out["verify"] = v                               # nothing changed: detect() reuses it (review F8e)
    return "clean"


# --------------------------------------------------------------------------------- restore (T10)
def _unlocked(path):
    """Clear the lock on one entry for a moment; -> whether it was locked (to put back)."""
    was = is_locked(path)
    if was:
        _entry_lock(path, "dir" if os.path.isdir(path) and not os.path.islink(path) else "file", False)
    return was


def _relock(path, was):
    if was and os.path.lexists(path):
        _entry_lock(path, "dir" if os.path.isdir(path) and not os.path.islink(path) else "file", True)


def _unnamed_link(home, rec):
    """-> the first symlink under a code root (or on the way to one) that the record does not name, else None."""
    p = P(home)
    named = {rel for rel, sha in (rec.get("files") or {}).items() if str(sha).startswith("link:")}
    for r in code_roots(home):
        cur = p["claude"]
        for part in os.path.relpath(r, p["claude"]).split(os.sep):
            cur = os.path.join(cur, part)
            if os.path.islink(cur) and _rel_claude(cur, home) not in named:
                return _rel_claude(cur, home)
        for path, kind in walk(r):
            if kind == "link" and _rel_claude(path, home) not in named:
                return _rel_claude(path, home)
    return None


def remote_restore(home=None, trip_id=None, digest=None, approver=None):
    """T11, after the relay has checked the paired phone's signature, replay, window and rate (it carries the
    authority): the trip id must be the current one, the digest the record digest the phone was shown, and the
    problem set must not name the relay's own or a core integrity file. Then restore, a full verify clean, the
    journal (method "signed"), and the latch goes. -> (ok, message). Nothing changes on a refusal."""
    p = P(home)
    st = trip_state(home)
    if st["state"] != "TRIPPED":
        return False, "refused: gt is not tripped (%s); nothing was changed" % st["state"]
    if not trip_id or trip_id != st["trip_id"]:
        return False, "refused: a stale trip id (the phone was shown another trip); nothing was changed"
    if not digest or digest != st["digest"]:
        return False, "refused: the record digest is not the one the phone was shown; nothing was changed"
    why = remote_restore_refusal(list(st["problems"]) + verify(home)["trip"])
    if why:
        return False, why
    ok, msg, _det = restore(home, method="signed", origin="phone", all_or_nothing=True)
    if not ok:
        return False, msg if msg.startswith("refused") else "refused: %s" % msg
    if verify(home)["trip"]:
        return False, "refused: the tree does not verify after the restore"
    journal_event(home, "clear", trip_id, "signed", (str(approver)[:12] if approver else None))
    _drop(p["latch"])
    log_change(p["home"], event="clear", trip_id=trip_id, by="phone (signed)")
    heal(home, "phone restore")
    return True, "restored to the sealed record and cleared trip %s (a signed phone request)" % trip_id


def remote_restore_refusal(problems):
    """T11: a phone restore refuses when the problem set names the relay's own files or a core integrity file:
    those are restored at the Mac. -> the refusal text, or None."""
    bad = [str(x) for x in problems if REMOTE_REFUSED.search(str(x).split(":", 1)[0])]
    if bad:
        return ("refused: the problem set names the relay's own or a core integrity file (%s); restore that at "
                "the Mac (gt_integrity.py restore, then clear)" % bad[0].split(":", 1)[0])
    return None


def _sources_for(home, rec, rel, sha, extra_sources=()):
    """Local files that may hold the record's bytes for `rel`: every OTHER sealed file with the same sha, the
    spare, then any extra source tree (an install source). Each is hashed before use; a name match alone is
    nothing."""
    p = P(home)
    out = [os.path.join(p["claude"], o) for o, s in sorted((rec.get("files") or {}).items()) if s == sha and o != rel]
    out.append(os.path.join(p["spare"], *rel.split("/")))
    base = rel.split("/")[-1]
    for root in extra_sources or ():
        for dp, _dn, fns in os.walk(root):
            if base in fns:
                out.append(os.path.join(dp, base))
    return out


def _restore_source(home, rec, rel, sha, extra_sources=()):
    """-> the first local file whose bytes hash to the record's sha for `rel`, or None. (The copy made from it is
    hashed again, and the final file once more through its fd.)"""
    for cand in _sources_for(home, rec, rel, sha, extra_sources):
        try:
            if os.path.isfile(cand) and not os.path.islink(cand) and sha256_file(cand) == sha:
                return cand
        except OSError:
            continue
    return None


def _fd_stamp(path, sha):
    """Open the FINAL file, fstat it, hash through that fd: -> the stamp [sha, ino, size, mtime, ctime] or None
    when the bytes are not the record's (a swap after the temp file was hashed fails here)."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        h = hashlib.sha256()
        while True:
            b = os.read(fd, 1 << 20)
            if not b:
                break
            h.update(b)
    finally:
        os.close(fd)
    if h.hexdigest() != sha:
        return None
    return [sha, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns]


def _fresh_dir(base, name):
    """-> a NEW directory base/name (or base/name-<hex>), created here, with no symlink on the way; or None."""
    st = None
    try:
        os.makedirs(base, exist_ok=True)
        st = os.lstat(base)
    except OSError:
        return None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        return None
    for i in range(16):
        d = os.path.join(base, name if i == 0 else "%s-%s" % (name, secrets.token_hex(3)))
        try:
            os.mkdir(d, 0o700)
            return d
        except FileExistsError:
            continue
        except OSError:
            return None
    return None


def _q_path(qroot, rel):
    """The quarantine path for `rel` under a fresh qroot: each folder made here (never through a symlink), the
    target not already there. Raises OSError otherwise."""
    cur = qroot
    parts = rel.split("/")
    for x in parts[:-1]:
        cur = os.path.join(cur, x)
        try:
            os.mkdir(cur, 0o700)
        except FileExistsError:
            pass
        st = os.lstat(cur)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise OSError("not a plain folder in the quarantine: %s" % cur)
    q = os.path.join(cur, parts[-1])
    if os.path.lexists(q):
        raise OSError("already in the quarantine: %s" % q)
    return q


def _q_copy(src, q):
    """Copy `src` to a quarantine path that must not exist (O_EXCL) and is never followed (O_NOFOLLOW)."""
    fd = os.open(q, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0),
                 0o600)
    with os.fdopen(fd, "wb") as out, open(src, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            out.write(chunk)


def restore(home=None, extra_sources=(), method="none", origin="local", all_or_nothing=False):
    """T10: put the record's bytes back, per file, with no person and no seal. -> (ok, message, detail).

    Takes the txn lock non-blocking (a live install wins). Refuses when the record itself is in question
    (edited, a bad signature, pinned while enrolled, a release-key change: reinstall instead) or when a symlink
    the record does not name sits under a code root. An added file is moved to integrity-quarantine/<trip_id>/;
    a changed one is quarantined and replaced by local bytes hashing to the record sha (copy to a temp file,
    hash, per-file unlock, rename, lock), then restamped from the final file. The record never changes, so a
    digest the phone was shown stays valid. Run any time; it detects (latches) first and never clears.
    `all_or_nothing` (the phone restore, review C2): refuse with nothing changed unless every changed or missing
    file has a local source."""
    import shutil
    p = P(home)
    detail = {"restored": [], "quarantined": [], "unrestorable": [], "failed": []}
    rec = read_record(home)
    if not rec:
        return False, "nothing is sealed here: nothing to restore to", detail
    lk = take_txn(home)
    if lk is None:
        return False, "an install holds the tree (the txn lock is held): restore left it alone", detail
    with lk:
        v = detect(home, "restore")
        bad = [i for i in v["items"] if i["cls"] == TRIP and i["kind"] in
               ("record", "signature", "pinned-while-enrolled", "release-key")]
        if bad:
            return False, ("refused: the record itself is in question (%s); restore puts back what a trusted record "
                           "names, so reinstall instead (re-run install.sh)" % bad[0]["text"]), detail
        link = _unnamed_link(home, rec)
        if link:
            return False, "refused: %s is a symlink the record does not name; nothing was changed" % link, detail
        tid = str((v["state"] or {}).get("trip_id") or "")
        if not re.fullmatch(r"[0-9a-f]{16}", tid):          # the latch is attacker-writable: never a path
            tid = "restore-" + secrets.token_hex(4)
        todo = [i for i in v["items"] if i["cls"] == TRIP and i["kind"] in ("added", "changed", "missing", "symlink")]
        if any(it["kind"] in ("changed", "missing") and not safe_rel(home, it["path"]) for it in todo):
            return False, "refused: the record names a path outside gt's code roots; nothing was changed", detail
        files = rec.get("files") or {}
        # every changed or missing file's source is found BEFORE anything is touched (review C2): an all-or-nothing
        # caller (the phone restore) then refuses with nothing changed when one has no local copy
        srcs = {}
        for it in todo:
            if it["kind"] in ("changed", "missing"):
                srcs[it["path"]] = _restore_source(home, rec, it["path"], files.get(it["path"]), extra_sources)
        missing = sorted(rel for rel, s in srcs.items() if s is None)
        if missing and all_or_nothing:
            detail["unrestorable"] = missing
            return False, ("refused: NO local copy holds the sealed bytes of: %s (re-run install.sh at the Mac); "
                           "nothing was changed" % ", ".join(missing[:6])), detail
        qroot = _fresh_dir(p["quarantine"], tid)
        if qroot is None:
            return False, "refused: the quarantine folder is not a plain folder (a symlink?); nothing was changed", detail
        want_lock = GP.enforced("paranoid.os_lock", config(home), p["home"])
        stamps_new = {}
        for it in todo:
            rel = it["path"]
            dst = os.path.join(p["claude"], *rel.split("/"))
            parent = os.path.dirname(dst)
            if it["kind"] in ("added", "symlink"):
                was_p = _unlocked(parent)
                try:
                    q = _q_path(qroot, rel)
                    _unlocked(dst)
                    os.replace(dst, q)
                    detail["quarantined"].append(rel)
                except OSError:
                    detail["failed"].append(rel)
                finally:
                    _relock(parent, was_p)
                continue
            sha = files.get(rel)
            src = srcs.get(rel)
            if src is None:
                detail["unrestorable"].append(rel)
                continue
            created = []
            if not os.path.isdir(parent):
                # a removed directory (review F9): recreate it under the nearest folder that exists; the symlink
                # check above already covered every component that exists
                anc = parent
                while not os.path.lexists(anc):
                    created.append(anc)
                    anc = os.path.dirname(anc)
                if os.path.islink(anc) or not os.path.isdir(anc):
                    detail["failed"].append(rel)
                    continue
                was_a = _unlocked(anc)
                try:
                    os.makedirs(parent)
                except OSError:
                    detail["failed"].append(rel)
                    continue
                finally:
                    _relock(anc, was_a)
            was_p = _unlocked(parent)
            tmp = os.path.join(parent, ".gt-restore-%s-%s" % (os.getpid(), secrets.token_hex(4)))
            try:
                shutil.copyfile(src, tmp)
                if sha256_file(tmp) != sha:
                    raise OSError("the copy does not hash to the record")
                os.chmod(tmp, 0o755 if rel.endswith((".py", ".sh")) else 0o644)
                if os.path.lexists(dst):
                    _unlocked(dst)
                    if not os.path.islink(dst):
                        _q_copy(dst, _q_path(qroot, rel))
                    detail["quarantined"].append(rel)
                os.replace(tmp, dst)
                if want_lock:
                    _entry_lock(dst, "file", True)
                stamp = _fd_stamp(dst, sha)
                if stamp is None:
                    detail["failed"].append(rel)
                    continue
                if rel.startswith("golden-thread/hooks/"):
                    stamps_new[rel[len("golden-thread/"):]] = stamp
                detail["restored"].append(rel)
            except OSError:
                detail["failed"].append(rel)
            finally:
                _drop(tmp)
                _relock(parent, was_p)
                if want_lock:
                    for d in created:                       # deepest first, as lock_tree does
                        _entry_lock(d, "dir", True)
        if stamps_new:
            st = read_json(meta_path(home, "stamps"))
            if isinstance(st, dict) and isinstance(st.get("files"), dict):
                st["files"].update(stamps_new)
                was_meta = is_locked(p["meta"])
                unlock_meta(home)
                try:
                    write_json(p["stamps"], st)
                finally:
                    if was_meta or want_lock:               # reseal()'s rule (review F10: Windows dirs)
                        lock_meta(home)
        after = verify(home)
        ok = not after["trip"] and not detail["unrestorable"] and not detail["failed"]
        journal_event(home, "restore", tid if re.fullmatch(r"[0-9a-f]{16}", tid) else None, method)
        log_change(p["home"], event="restore", trip_id=tid, origin=origin, restored=detail["restored"],
                   quarantined=detail["quarantined"], unrestorable=detail["unrestorable"], failed=detail["failed"])
    msg = "restored %d file(s), quarantined %d" % (len(detail["restored"]), len(detail["quarantined"]))
    if detail["unrestorable"]:
        msg += "; NO local copy holds the sealed bytes of: %s (re-run install.sh)" % ", ".join(detail["unrestorable"][:6])
    if detail["failed"]:
        msg += "; FAILED (the final file did not hash to the record): %s" % ", ".join(detail["failed"][:6])
    if ok and tripped(home):
        msg += ". The files match the sealed record; the trip stays until it is cleared: gt_integrity.py clear"
    return ok, msg, detail


# --------------------------------------------------------------------------------- re-seal (T14)
RESEAL_KINDS = ("signature", "pinned-while-enrolled")


NOTHING_SEALED = "nothing-sealed"


def precheck(home=None):
    """Taken BEFORE an act that will re-seal (a factor change, a pin): -> the record's digest when the record
    verifies with no trip-class problem right now, NOTHING_SEALED when nothing is sealed, None when it is not
    clean. reseal() needs this value AND the same on-disk digest at the re-seal, so a record forged between the
    precheck and the re-seal is refused (design 27 review N2, R2)."""
    try:
        if not os.path.lexists(meta_path(home, "integrity")):
            return NOTHING_SEALED
        if tripped(home) or verify(home)["trip"]:
            return None
        return (read_record(home) or {}).get("digest") or None
    except Exception:                                       # noqa: BLE001 -- unknown is not clean
        return None


def reseal(home=None, why="unlock enrolment change", signer=None, allow=RESEAL_KINDS, pre_clean=None):
    """T14: a change to the enrolled platform factor (first enrolment, re-enrolment, unlock off or reset), and a
    presence-gated release-key pin, repin or rotation (allow=("release-key",)), re-seals INSIDE the presence the
    change already had: signed when a factor is enrolled now, pinned when not. It needs `pre_clean`: the caller's
    precheck() taken before the change found the record clean. Then only the `allow` kinds may be the problem.
    There is NO route that re-seals a tripped tree or a record that failed before the change (review N2): that is
    a reinstall. The code is not unlocked, only the meta dir, and the whole re-seal holds the txn (T2), so a
    detector running during the signing touch never latches. -> (ok, message)."""
    p = P(home)
    if not os.path.lexists(meta_path(home, "integrity")):
        return True, "nothing is sealed here: nothing to re-seal"
    if tripped(home):
        return False, tripped_refusal(home, "a re-seal is refused")
    if not isinstance(pre_clean, str) or pre_clean == NOTHING_SEALED \
            or (read_record(home) or {}).get("digest") != pre_clean:
        return False, ("not re-sealed (%s): the integrity record did not verify before this change, or changed since "
                       "it was checked, so it is not re-sealed over; %s" % (why, ROUTE_REINSTALL))
    v = verify(home)
    pin_rel = "golden-thread/" + PINFILE                     # sealed itself under paranoid.seal_all
    bad = [i for i in v["items"] if i["cls"] == TRIP and i["kind"] not in allow
           and not ("release-key" in allow and i["path"] == pin_rel)]
    if bad:
        return False, "not re-sealed (%s): %s; %s" % (why, bad[0]["text"], ROUTE_REINSTALL)
    lk = begin_txn(home, "reseal: %s" % why)
    if lk is None:
        return False, "not re-sealed (%s): an install or another change holds gt's code" % why
    was = is_locked(p["meta"])
    try:
        unlock_meta(home)
        rec = seal(home, signer=signer, cross_check=False)
        write_stamps(home, rec)
    except IntegrityError as e:
        return False, "not re-sealed (%s): %s; %s" % (why, e, ROUTE_REINSTALL)
    finally:
        end_txn(home, None)
        if was or GP.enforced("paranoid.os_lock", config(home), p["home"]):
            lock_meta(home)
        lk.release()
    log_change(p["home"], event="reseal", why=why, mode=rec["mode"])
    journal_event(home, "seal")
    return True, "re-sealed %d files (%s) after %s" % (len(rec["files"]), rec["mode"], why)


def reseal_needed(home=None):
    """-> True when the record's mode or signature disagrees with the factor enrolled now (the only thing a T14
    re-seal fixes), so a policy write that changes neither costs nothing (review N5)."""
    try:
        if not os.path.lexists(meta_path(home, "integrity")):
            return False
        return any(i["cls"] == TRIP and i["kind"] in RESEAL_KINDS for i in verify(home)["items"])
    except Exception:                                       # noqa: BLE001
        return False


def lock_trusted(home=None):
    """converge() for callers that ARE the trusted path (tests restoring a fixture; nothing in gt calls it): no
    presence, no signing (pinned), cross-check on, and no detect-first refusal -- the caller has just put the bytes
    it trusts in place (the tests' bytecode is recompiled by then)."""
    msgs, errs = converge(home, signer=False, allow_tripped=True)
    if errs:
        raise IntegrityError("; ".join(errs))
    return msgs


# ---------------------------------------------------------------------------------- log and state
def log_change(home, **row):
    row = dict(row, ts=int(time.time()))
    try:
        os.makedirs(P(home)["gt"], exist_ok=True)
        with open(P(home)["log"], "a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(row, sort_keys=True) + "\n")
    except OSError:
        pass


def gate_apply(home=None):
    """Wire (or unwire) the presence gate `gt-code-write` in the unlock policy to match the
    `code_write_gate` part. Best effort: unlock off writes the policy file directly. -> a message."""
    want = GP.effective("paranoid.code_write_gate", config(home))
    cli = os.path.join(HERE, "gt_unlock.py")
    if not os.path.isfile(cli):
        return ""
    env = dict(os.environ, HOME=home_dir(home), USERPROFILE=home_dir(home))
    r = subprocess.run([sys.executable, cli, "gate", "on" if want else "off", GATE],
                       capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        last = (r.stdout + r.stderr).strip().splitlines()[-1:]
        return "gate %s: could not %s it (%s)" % (GATE, "wire" if want else "unwire",
                                                  last[0] if last else r.returncode)
    return ""


def apply(home=None, signer=None, allow_tripped=False):
    """Bring the machine in line with the `paranoid` settings (called by gt_settings after a change
    and by the installer). The caller has already had the presence it needed. -> (ok, [lines]).
    While TRIPPED it refuses and changes nothing (T12): gt_settings then puts the setting back."""
    if not allow_tripped and tripped(home):
        return False, [tripped_refusal(home, "turning paranoid or a part on or off is refused")]
    lines = []
    g = gate_apply(home)
    if g:
        lines.append(g)
    msgs, errs = converge(home, signer=signer, allow_tripped=allow_tripped)
    lines += msgs
    lines += ["error: " + e for e in errs]
    return (not errs), lines


def state(home=None):
    """Everything `status` reports, as a dict."""
    p = P(home)
    cfg = config(home)
    st = GP.state(cfg)
    rec = read_record(home)
    files, dirs, total = count_locked(home)
    mode = rec.get("mode") if rec else None
    if mode == "signed":
        factor = "signed by the unlock key (%s)" % ((rec.get("signature") or {}).get("factor"))
    elif mode == "pinned":
        factor = ("pinned hash, no signature (gt unlock is not set up): weaker -- anything that can "
                  "unlock and rewrite integrity.json can bless a change")
    else:
        factor = "none (nothing sealed)"
    return {"label": st["label"], "master": st["master"],
            "parts": {k: {"on": GP.effective(k, cfg), "raw": GP.raw(k, cfg)} for k in GP.KEYS},
            "off": st["off"], "on": st["on"], "installed": os.path.isdir(p["hooks"]),
            "mode": mode, "weaker": mode == "pinned", "factor": factor,
            "sealed_files": len((rec or {}).get("files") or {}), "version": (rec or {}).get("version"),
            "locked": {"files": files, "dirs": dirs, "entries": total, "roots": code_roots(home)},
            "platform": ("macOS chflags uchg" if IS_MAC else "Windows read-only + deny ACE"
                         if IS_WINDOWS else "Linux chmod a-w"),
            "unlock_enrolled": unlock_enabled(home), "integrity": trip_state(home), "seal_all": seal_all_on(home),
            "release": {"verdict": (rec or {}).get("release"), "serial": (rec or {}).get("release_serial"),
                        "label": (rec or {}).get("label"), "key_fp": pin_fp(home)}}


def render_status(s):
    out = ["gt paranoid: %s" % s["label"]]
    if s["label"] == "paranoid (partial)" and s["off"]:
        out.append("  parts that are off: " + ", ".join(k.split(".", 1)[1] for k in s["off"]))
    for k, _num, _title in GP.PARTS:
        v = s["parts"][k]
        out.append("  %-26s %-3s %s" % (k, "on" if v["on"] else "off",
                                       "(set %s)" % v["raw"] if v["raw"] != "follow"
                                       else "(opt-in trial: follows nothing)" if k == "paranoid.seal_all"
                                       else "(follows paranoid)"))
    if s["master"] and not s.get("seal_all"):
        out.append("  seal_all: OFF -- wired/, help/, bin/ (gt-presence) and the top-level code files (python, "
                   "interpreter.json, MANIFEST.json, wired-manifest.json, release-key.json) are NOT sealed or locked; "
                   "the 0.23.0 trial is opt-in: gt_settings.py set paranoid.seal_all on")
    out.append("  platform lock: %s%s" % (s["platform"], "" if s["installed"] else
                                         "   (gt is not installed under this home)"))
    out.append("  locked: %d files and %d directories of %d entries, under %d roots"
               % (s["locked"]["files"], s["locked"]["dirs"], s["locked"]["entries"],
                  len(s["locked"]["roots"])))
    for r in s["locked"]["roots"]:
        out.append("    " + r)
    out.append("  manifest: %s" % (s["factor"] if s["mode"] else "none sealed"))
    if s["mode"]:
        out.append("  sealed: %d files, release %s" % (s["sealed_files"], s["version"] or "?"))
    if s["weaker"]:
        out.append("  NOTE: this is the weaker, pinned form. Set up gt unlock (Touch ID / Windows "
                   "Hello) and run `gt_integrity.py relock` to sign it.")
    t = s.get("integrity") or {}
    if t.get("state") == "TRIPPED":
        out.append("  TRIPPED: trip %s -- %s" % (t.get("trip_id") or "?", "; ".join((t.get("problems") or [])[:4])))
        out.append("  Route: " + ROUTE_TRIPPED)
    elif t.get("state") == "UPDATING":
        out.append("  UPDATING: an install holds the tree")
    return "\n".join(out)


def safe_rel(home, rel):
    """A record key that names a file INSIDE one of gt's code roots: no `..`, `.`, empty or absolute part."""
    if not isinstance(rel, str) or not rel or rel.startswith("/") or "\\" in rel or ":" in rel:
        return False
    parts = rel.split("/")
    if any(x in ("", ".", "..") for x in parts):
        return False
    p = P(home)
    full = os.path.normpath(os.path.join(p["claude"], *parts))
    for k in ("hooks", "packs", "templates", "cache", "market"):
        r = os.path.normpath(p[k])
        if full.startswith(r + os.sep):
            return True
    for d in SEAL_ALL_DIRS:
        if full.startswith(os.path.normpath(os.path.join(p["gt"], d)) + os.sep):
            return True
    return full in [os.path.normpath(os.path.join(p["gt"], n)) for n in SEAL_ALL_FILES]


def farm_signing_machine(home=None):
    """Can this machine sign the farm manifest? gt unlock on AND Touch ID or Windows Hello enrolled. Where it can, the
    signed manifest is the one record of every engine's trust and clearance (owner 2026-11-30); the service table is
    read for them only where this is False. Anything that cannot be told counts as True, so a lost or damaged
    enrolment record, a deleted policy file (gt_unlock_policy's markers stay) or a broken install never hands trust
    back to a table a program can write. Turning unlock off or removing the factor needs the owner's factor."""
    try:
        import gt_unlock_policy
        folder = gt_unlock_policy.unlock_home(home_dir(home))
        if not gt_unlock_policy.enabled_at(folder):
            return False
        with open(os.path.join(folder, "enrolment.json"), encoding="utf-8") as fh:
            factors = json.load(fh)["factors"]
        if not isinstance(factors, dict):
            return True
        totp = factors.get("totp")          # an authenticator code with a signing key signs too
        return (any(isinstance(factors.get(n), dict) for n in ("touchid", "hello"))
                or (isinstance(totp, dict) and bool(totp.get("sign_pub"))))
    except Exception:                                       # noqa: BLE001 -- cannot tell: never the table
        return True


def platform_enrolled(home=None):
    """Is a platform factor (Touch ID / Windows Hello) enrolled and unlock on -- the condition under which a
    seal is SIGNED? A pinned record then is a swapped record (design 27 N2)."""
    if not unlock_enabled(home):
        return False
    try:
        name, _rec = unlock_record(home)
    except Exception:                                       # noqa: BLE001
        return False
    return name is not None


def _item(items, cls, kind, path, text):
    items.append({"cls": cls, "kind": kind, "path": path, "text": text})


def verify(home=None, check_signature=True):
    """Re-hash everything against the record. -> {ok, problems:[str], items:[{cls, kind, path, text}],
    trip:[str], report:[str], checked, mode, digest}. `cls` is "trip" (latches) or "report" (said every
    session, no latch). No side effects: detect() is the detector that trips."""
    p = P(home)
    cfg = config(home)
    items = []
    rec = read_record(home)
    # what is enforced: the live config, plus whatever the sealed record remembers was on
    want_lock = GP.enforced("paranoid.os_lock", cfg, p["home"])
    want_seal = GP.enforced("paranoid.signed_manifest", cfg, p["home"])
    checked = 0
    if rec is None:
        if want_seal and os.path.isdir(p["hooks"]):
            if GP.sealed_parts(p["home"]).get("paranoid.signed_manifest"):
                _item(items, TRIP, "record", NAME,
                      "integrity.json: missing (paranoid.signed_manifest was sealed, so the record was "
                      "deleted, not never written)")
            else:
                _item(items, REPORT, "no-record", NAME,
                      "integrity is on but nothing is sealed (released for an older installer?)")
    else:
        files = rec.get("files") or {}
        if digest_of(rec.get("version"), files, rec.get("parts"), rec.get("exec_journal"),
                     release_of(rec)) != rec.get("digest"):
            _item(items, TRIP, "record", NAME, "integrity.json: edited (its own digest does not match its contents)")
        if rec.get("mode") == "signed" and check_signature:
            ok, why = verify_signature(rec, home)
            if not ok:
                _item(items, TRIP, "signature", NAME, "integrity.json: " + why)
        if rec.get("mode") == "pinned" and platform_enrolled(home):
            _item(items, TRIP, "pinned-while-enrolled", NAME,
                  "integrity.json: the record is PINNED while a platform factor (Touch ID / Hello) is enrolled, "
                  "so every seal here is signed: a swapped record")
        sealed_fp, now_fp = rec.get("release_key_fp"), pin_fp(home)
        if sealed_fp and now_fp != sealed_fp:
            _item(items, TRIP, "release-key", PINFILE,
                  "release-key.json: %s, not the fingerprint sealed in the record"
                  % ("missing" if now_fp is None else "unreadable" if now_fp == "invalid" else "a different key"))
        elif not sealed_fp and now_fp:
            # a presence pin, a repin and a rotation re-seal inside their own presence (review F4); a pin by
            # fingerprint has no presence, so it is reported until a presence-holding seal records it (N4)
            if pin_how(home) == "fingerprint":
                _item(items, REPORT, "release-key", PINFILE,
                      "release key pinned by fingerprint and not sealed yet (the next install or a repin seals it)")
            else:
                _item(items, TRIP, "release-key", PINFILE,
                      "release-key.json: a release key the sealed record does not name (pinned outside gt_release_sig?)")
        outside = [rel for rel in files if not safe_rel(home, rel)]
        if outside:
            _item(items, TRIP, "record", NAME, "integrity.json: names a path outside gt's code roots (%s)" % outside[0])
        seen = set()
        for rel, sha in sorted(files.items()):
            if rel in outside:
                continue
            path = os.path.join(p["claude"], rel)
            seen.add(rel)
            checked += 1
            try:
                got = ("link:" + os.readlink(path)) if os.path.islink(path) else sha256_file(path)
            except OSError:
                _item(items, TRIP, "missing", rel, "%s: missing" % rel)
                continue
            if got != sha:
                _item(items, TRIP, "changed", rel, "%s: changed since it was sealed" % rel)
        for r in code_roots(home):
            for path, kind in walk(r):
                if kind == "dir" or os.path.basename(path) in JUNK:
                    continue
                if path.endswith(".pyc") and (not want_lock or not (rec.get("parts") or {}).get("paranoid.os_lock")):
                    continue                                # bytecode is sealed only by a record made with os_lock on
                rel = _rel_claude(path, home)
                if rel not in seen:
                    if kind == "link":
                        _item(items, TRIP, "symlink", rel, "%s: a symlink the sealed manifest does not name" % rel)
                    else:
                        _item(items, TRIP, "added", rel, "%s: not in the sealed manifest (added since)" % rel)
    if rec is not None:
        for mp in module_hookdir_problems(home):
            _item(items, TRIP, "module-release", "golden-thread/hooks/" + mp.split(":", 1)[0], mp)
    for jp in journal_problems(home, (rec or {}).get("exec_journal")):
        _item(items, REPORT, "journal", "audit/", jp)
    for k, was_on in sorted(GP.sealed_parts(p["home"]).items()):
        if was_on and k in GP.KEYS and k != "paranoid.require_unlock" and not GP.effective(k, cfg):
            _item(items, REPORT, "part-off", k,
                  "%s was on when the code was last locked or sealed and is off in "
                  "vault-config.json now: changed outside `gt_settings.py set` (which "
                  "asks a person)? Put it back, or turn it off properly." % k)
    if want_lock and os.path.isdir(p["hooks"]):
        unl, example = 0, None
        for r in code_roots(home):
            for path, _kind in walk(r):
                if not is_locked(path):
                    unl += 1
                    example = example or path
        for path in seal_files(home):
            if not is_locked(path):
                unl += 1
                example = example or path
        if unl:
            _item(items, REPORT, "unlocked", _rel_claude(example, home),
                  "%d entries are not locked, e.g. %s (paranoid.os_lock is on)" % (unl, _rel_claude(example, home)))
    return {"ok": not items, "problems": [i["text"] for i in items], "items": items,
            "trip": [i["text"] for i in items if i["cls"] == TRIP],
            "report": [i["text"] for i in items if i["cls"] == REPORT],
            "checked": checked, "mode": (rec or {}).get("mode"), "digest": (rec or {}).get("digest")}


def classify(item):
    """"trip" or "report" for a verify() item (a dict) or its text."""
    if isinstance(item, dict):
        return item.get("cls")
    return TRIP


# ---------------------------------------------------------------------------- the tripped state
def _gate():
    import gt_integrity_gate                                # noqa: PLC0415 -- beside this file
    return gt_integrity_gate


def tripped(home=None):
    """TRIPPED: a sealed record (or marker) and the latch. A stray latch with nothing sealed is not a trip."""
    p = P(home)
    G = _gate()
    return G.active(p["gt"]) and os.path.exists(p["latch"])


def tripped_refusal(home=None, what="this is refused"):
    lt = _gate().read_latch(P(home)["gt"]) or {}
    return ("refused: gt is TRIPPED (trip %s), so %s until the files are the sealed bytes again and the trip "
            "is cleared. Route: %s" % (lt.get("trip_id") or "?", what, ROUTE_TRIPPED))


def trip_state(home=None):
    """-> {state: OFF|CLEAN|UPDATING|TRIPPED, trip_id, problems, mode, files, digest}. Reads no file contents
    beyond the latch and the record."""
    p = P(home)
    G = _gate()
    if not G.active(p["gt"]):
        return {"state": "OFF", "trip_id": None, "problems": [], "mode": None, "files": 0, "digest": None}
    rec = read_record(home) or {}
    h = G.held(p["gt"])
    lt = G.read_latch(p["gt"]) if h == "tripped" else None
    return {"state": {"tripped": "TRIPPED", "updating": "UPDATING"}.get(h, "CLEAN"),
            "trip_id": (lt or {}).get("trip_id"), "problems": list((lt or {}).get("problems") or []),
            "mode": rec.get("mode"), "files": len(rec.get("files") or {}), "digest": rec.get("digest")}


def feed_block(home=None):
    """What the phone feed and Mission Control show: state, record mode, file count, trip id, record digest."""
    t = trip_state(home)
    return {k: t[k] for k in ("state", "mode", "files", "trip_id", "digest")}


def trip(home=None, problems=(), detector="gt_integrity"):
    """Latch (if not latched). -> (trip_id, first)."""
    return _gate().trip(P(home)["gt"], list(problems), detector)


def txn_live(home=None):
    """A txn whose lock is HELD: a change is in progress right now (a stale txn, lock free, is not live)."""
    return txn_holder_live(home)


def detect(home=None, detector="verify", v=None):
    """A detector (session start, doctor, `verify`, the components check): verify(), TRIP on any trip-class
    problem, and with nothing sealed remove a stray latch or txn. While a change holds the txn (a live install, a
    settings apply, a re-seal) it reports but never latches (review F5). -> the verify() dict plus `state`."""
    p = P(home)
    G = _gate()
    if not G.active(p["gt"]):
        _drop(p["latch"])
        if os.path.lexists(p["txn"]) and not is_locked(p["meta"]):
            _drop(p["txn"])
        v = verify(home)
        v["state"] = trip_state(home)
        return v
    v = v if v is not None else verify(home)
    if v["trip"] and not txn_live(home):
        trip(home, v["trip"], detector)
    v["state"] = trip_state(home)
    return v


def _method(how):
    h = (how or "").lower()
    if h.startswith("gt unlock"):
        return "touch-id"
    if h.startswith("typed"):
        return "confirm"
    return "none"


def journal_event(home, kind, trip_id=None, method="none", fp12=None):
    """Write-only traceability (ADR-52): gt_exec_audit.integrity_event. Never raises; -> "" or the reason. The
    journal is the RUNNING user's (gt_exec_audit has no other); for another home nothing is written, and it says
    so (review F8g)."""
    if home is not None and home_dir(home) != home_dir(None):
        return "not journaled: the execution journal belongs to this user's home, not %s" % home_dir(home)
    try:
        A = _audit(home)
        if A is None or not hasattr(A, "integrity_event"):
            return "the execution journal is not here"
        A.integrity_event(kind, trip_id, method, fp12)
        return ""
    except Exception as e:                                  # noqa: BLE001 -- traceability never blocks
        return "not journaled (%s)" % type(e).__name__


def clear(home=None, presence=None):
    """T8: clear the latch. The tree must verify clean against the record (else "restore first"), then a person
    (presence, forced on), then the journal, then the latch goes. -> (ok, message)."""
    p = P(home)
    G = _gate()
    if not os.path.exists(p["latch"]):
        return True, "not tripped: nothing to clear"
    lt = G.read_latch(p["gt"]) or {}
    tid = lt.get("trip_id") or "?"
    v = verify(home)
    if v["trip"]:
        return False, ("restore first: %d problem(s) still differ from the sealed record, first: %s\n  %s"
                       % (len(v["trip"]), v["trip"][0], ROUTE_TRIPPED))
    ask = presence or (lambda reason: require_presence(reason, home, force=True))
    ok, how, msg = ask("clear the gt integrity trip %s (the files match the sealed record again)" % tid)
    if not ok:
        return False, "refused: clearing the trip needs a person: %s" % msg
    note = journal_event(home, "clear", tid if re.fullmatch(r"[0-9a-f]{16}", tid) else None, _method(how))
    _drop(p["latch"])
    log_change(p["home"], event="clear", trip_id=tid, by=how)
    heal(home, "clear")                                     # a stale txn would otherwise keep hooks refusing (N6)
    return True, "cleared trip %s (presence: %s)%s" % (tid, how, ("; " + note) if note else "")


def _notify(title, body):
    """A desktop notification, best effort. Never in a test run (GT_UNLOCK_NO_UI: no real UI)."""
    if os.environ.get("GT_UNLOCK_NO_UI") == "1":
        return False
    try:
        if IS_MAC:
            q = lambda t: '"%s"' % str(t).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
            subprocess.run(["osascript", "-e", "display notification %s with title %s" % (q(body), q(title))],
                           capture_output=True, timeout=15)
        elif not IS_WINDOWS:
            import shutil
            if shutil.which("notify-send"):
                subprocess.run(["notify-send", title, body], capture_output=True, timeout=15)
        return True
    except Exception:                                       # noqa: BLE001
        return False


def alert(home=None, trip_id=None, kind="trip", text=None):
    """The detached alert a detector starts: journal the trip (write-only), log it, notify. -> the log row."""
    p = P(home)
    if kind == "trip":
        lt = _gate().read_latch(p["gt"]) or {}
        tid = trip_id if trip_id and re.fullmatch(r"[0-9a-f]{16}", str(trip_id)) else None
        text = text or ("; ".join((lt.get("problems") or [])[:2]) or "a trip-class problem")
        journal_event(home, "trip", tid)
        title, body = "gt integrity: TRIPPED", "trip %s: %s" % (tid or "?", text)
    else:
        title, body = "gt integrity", str(text or "")[:300]
    row = {"kind": kind, "trip_id": trip_id, "text": body, "ts": int(time.time())}
    try:
        with open(p["alerts"], "a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(row, sort_keys=True) + "\n")
    except OSError:
        pass
    _notify(title, body)
    return row


def alert_new_reports(home=None, items=()):
    """Alert ONCE per new report-class problem (keyed by kind and text); a problem that goes away is
    forgotten, so it alerts again if it comes back. -> the texts alerted."""
    p = P(home)
    try:
        seen = set((read_json(p["alerts_seen"]) or {}).get("seen") or [])
    except Exception:                                       # noqa: BLE001
        seen = set()
    now, new = {}, []
    for it in items:
        if it.get("cls") != REPORT:
            continue
        key = hashlib.sha256(("%s\0%s" % (it.get("kind"), it.get("text"))).encode("utf-8")).hexdigest()[:16]
        now[key] = it["text"]
        if key not in seen:
            new.append(it["text"])
    if set(now) != seen:
        try:
            write_json(p["alerts_seen"], {"seen": sorted(now)})
        except OSError:
            pass
    for t in new:
        _spawn_report(t)
    return new


def _spawn_report(text):
    if os.environ.get("GT_INTEGRITY_NO_ALERT") == "1":
        return
    kw = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
          "close_fds": True}
    if IS_WINDOWS:
        kw["creationflags"] = 0x00000008 | 0x00000200
    else:
        kw["start_new_session"] = True
    try:
        subprocess.Popen([sys.executable, os.path.abspath(__file__), "alert", "--report", str(text)[:300]], **kw)
    except OSError:
        pass


def session_lines(home=None):
    """What session start says (gt_components.integrity_session_line prints it), every session, either way:
    the tripped / updating / ok line, then each report-class line. Silent only when integrity is off."""
    p = P(home)
    G = _gate()
    if not G.active(p["gt"]):
        _drop(p["latch"])
        if os.path.lexists(p["old_integrity"]) or os.path.lexists(p["old_sealed"]):
            return ["GOLDEN THREAD integrity: the sealed record is still at the 0.22 place, so the hooks do not "
                    "check it; re-run install.sh to move and re-seal it (review N6)"]
        if GP.effective("paranoid.signed_manifest", config(home)) and os.path.isdir(p["hooks"]):
            return ["GOLDEN THREAD integrity: on but nothing is sealed (released for an older installer?)"]
        return []
    got = {}
    heal(home, "session-start", out=got)
    v = detect(home, "session-start", v=got.get("verify"))
    st = v["state"]
    rec = read_record(home) or {}
    out = []
    if st["state"] == "TRIPPED":
        probs = st["problems"] or v["trip"]
        out.append("GOLDEN THREAD integrity: TRIPPED (trip %s) -- %d problem(s), first: %s\n  gt's guards deny "
                   "and its other hooks, console, MCP servers and daemons refuse until the files are the sealed "
                   "bytes again and the trip is cleared.\n  Route: %s"
                   % (st["trip_id"] or "?", len(probs), probs[0] if probs else "?", ROUTE_TRIPPED))
    elif st["state"] == "UPDATING":
        info = _txn_info(home)
        out.append("GOLDEN THREAD integrity: gt is being updated (%s, pid %s); hooks refuse until it finishes. If it "
                   "hangs, stop that process: the next session start or `gt_doctor.py` then heals the tree or trips "
                   "it" % (str(info.get("by") or "a gt process")[:80], info.get("pid")))
        v["items"].append({"cls": REPORT, "kind": "updating", "path": TXN,
                           "text": "gt is being updated by pid %s across a session start" % info.get("pid")})
    else:
        out.append("GOLDEN THREAD integrity: ok, %d files, %s%s" % (
            v["checked"], v["mode"] or "sealed", " (pinned, not signed: weaker)" if v["mode"] == "pinned" else ""))
    if rec.get("release") == "unsigned":
        out.append("  release UNSIGNED: this release's index was not verified against a release signature%s"
                   % ((" (%s)" % str(rec["release_reason"])[:300]) if rec.get("release_reason") else ""))
    if pin_fp(home) is None:
        out.append("  release key not pinned")
    for t in v["report"]:
        out.append("  report: " + t)
    alert_new_reports(home, v["items"])
    return out


# -------------------------------------------------------------------------------------- Bash guard
_WRAP = {"sudo", "env", "command", "nohup", "time", "exec", "builtin", "nice", "doas", "stdbuf"}
_ANY_ARG = {"rm", "rmdir", "unlink", "shred", "truncate", "mv", "chmod", "chown", "chgrp",
            "chflags", "chattr", "attrib", "icacls", "setfacl", "xattr", "touch", "mkdir",
            "takeown", "cacls"}
_FLAG_VERBS = {"chflags", "chmod", "chattr", "attrib", "icacls", "chown", "chgrp", "setfacl",
               "xattr", "takeown", "cacls"}
_DEST_LAST = {"cp", "install", "rsync", "ln", "scp", "ditto"}
_INLINE = {"python", "python3", "perl", "ruby", "node", "php", "osascript", "pwsh", "powershell"}
_INLINE_FLAGS = ("-c", "-e", "-E", "--eval", "--command", "-Command")
_SHELLS = {"bash", "sh", "zsh", "dash", "ksh", "fish"}
_RECURSIVE = re.compile(r"^-[A-Za-z]*[rR][A-Za-z]*$")


def _expand(word, home):
    w = word
    if w == "~" or w.startswith("~/"):
        w = home + w[1:]
    return w.replace("${HOME}", home).replace("$HOME", home)


_MSYS_DRIVE = re.compile(r"(?<![A-Za-z0-9_.~$])/([A-Za-z])(?=/|$|[\s'\"])")


def _msys_to_win(text):
    """Git Bash spells C:\\Users as /c/Users, and Claude Code runs Bash through it on Windows, so a
    command can name a protected file as /c/Users/x/.claude/.... Rewrite the drive prefix to C: so
    the guard sees one path whichever way it was spelled (0.21.4: /c/... slipped past every rule)."""
    if not IS_WINDOWS:
        return text
    return _MSYS_DRIVE.sub(lambda m: m.group(1).upper() + ":", text)


def _norm(path, cwd, home):
    w = _msys_to_win(_expand(path, home))
    if "\\" in w:
        w = w.replace("\\", "/")                  # attrib / icacls are given Windows-style paths
    if not os.path.isabs(w):
        w = os.path.join(cwd, w)
    return os.path.normpath(w)


def _cf(s):
    return s.casefold() if (IS_MAC or IS_WINDOWS) else s


def _inside(path, root):
    a, b = _cf(path), _cf(os.path.normpath(root))
    return a == b or a.startswith(b.rstrip(os.sep) + os.sep)


def _hits(path, roots):
    """-> (root, is_ancestor): the root `path` is inside (False), or that it is an ancestor of."""
    try:
        rp = os.path.realpath(path)
    except OSError:
        rp = path
    for r in roots:
        for cand in (path, rp):
            if _inside(cand, r):
                return r, False
    for r in roots:
        a, b = _cf(path), _cf(os.path.normpath(r))
        if b.startswith(a.rstrip(os.sep) + os.sep):
            return r, True
    return None, False


def _lex(cmd):
    """Split a command line into simple commands [(words, redirect targets)] plus the bodies of any
    command substitution (analysed on their own). Quotes are removed from words; operators are
    recognised outside quotes only."""
    cmds, subs = [], []
    words, redirs, cur, has = [], [], [], False
    state_ = {"redir": False}
    i, n = 0, len(cmd)

    def end_word():
        nonlocal cur, has
        if has:
            w = "".join(cur)
            if state_["redir"]:
                redirs.append(w)
                state_["redir"] = False
            else:
                words.append(w)
        cur, has = [], False

    def end_cmd():
        nonlocal words, redirs
        end_word()
        if words or redirs:
            cmds.append((words, redirs))
        words, redirs = [], []

    while i < n:
        c = cmd[i]
        if c == "\\" and i + 1 < n:
            # bash drops the backslash; keeping it before an ordinary character errs toward
            # detection, and is what an attrib / icacls path (hooks\gt_paths.py) needs
            cur.append(cmd[i + 1] if cmd[i + 1] in " \t\n'\"\\$`;&|<>()" else "\\" + cmd[i + 1])
            has = True; i += 2; continue
        if c == "'":
            j = cmd.find("'", i + 1)
            j = n if j < 0 else j
            cur.append(cmd[i + 1:j]); has = True; i = j + 1; continue
        if c == '"':
            j, buf = i + 1, []
            while j < n and cmd[j] != '"':
                if cmd[j] == "\\" and j + 1 < n:
                    buf.append(cmd[j + 1] if cmd[j + 1] in '"\\$`\n' else "\\" + cmd[j + 1])
                    j += 2; continue
                if cmd[j:j + 2] == "$(":
                    depth, k = 1, j + 2
                    while k < n and depth:
                        depth += (cmd[k] == "(") - (cmd[k] == ")")
                        k += 1
                    subs.append(cmd[j + 2:k - 1])
                buf.append(cmd[j]); j += 1
            cur.append("".join(buf)); has = True; i = j + 1; continue
        if c == "$" and cmd[i:i + 2] == "${":
            j = cmd.find("}", i + 2)
            j = n - 1 if j < 0 else j
            cur.append(cmd[i:j + 1]); has = True; i = j + 1; continue
        if c == "$" and cmd[i:i + 2] == "$(":
            depth, j = 1, i + 2
            while j < n and depth:
                depth += (cmd[j] == "(") - (cmd[j] == ")")
                j += 1
            subs.append(cmd[i + 2:j - 1])
            cur.append(cmd[i:j]); has = True; i = j; continue
        if c == "`":
            j = cmd.find("`", i + 1)
            j = n if j < 0 else j
            subs.append(cmd[i + 1:j])
            cur.append(cmd[i:j + 1]); has = True; i = j + 1; continue
        if c in "\n;(){}":
            end_cmd(); i += 1; continue
        if c in "&|":
            if cmd[i:i + 2] == "&>":
                end_word(); state_["redir"] = True
                i += 3 if cmd[i:i + 3] == "&>>" else 2
                continue
            end_cmd(); i += 2 if cmd[i:i + 2] in ("&&", "||") else 1; continue
        if c == ">":
            if has and "".join(cur).isdigit():          # an fd prefix (2>, 1>>) is part of the operator
                cur, has = [], False
            else:
                end_word()
            j = i + 1
            if cmd[j:j + 1] == ">":
                j += 1
            elif cmd[j:j + 1] == "|":
                j += 1
            if cmd[j:j + 1] == "&":                      # >&2 / >&- : a duplication, no file
                k = j + 1
                while k < n and (cmd[k].isdigit() or cmd[k] == "-"):
                    k += 1
                i = k; continue
            state_["redir"] = True
            i = j; continue
        if c == "<":
            end_word()
            j = i + 1
            while j < n and cmd[j] in "<-":
                j += 1
            while j < n and cmd[j] == " ":
                j += 1
            k = j
            while k < n and cmd[k] not in " \t\n;&|)":
                k += 1
            i = k; continue
        if c in " \t":
            end_word(); i += 1; continue
        cur.append(c); has = True; i += 1
    end_cmd()
    return cmds, subs


def _show(path, home):
    return "~" + path[len(home):] if path.startswith(home + os.sep) else path


def bash_write_reason(command, cwd, home, roots, _depth=0):
    """-> a one-line reason if `command` writes to, or changes the flags of, one of `roots`
    (None when it does not). Best effort and conservative toward 'not a write': reading, listing,
    running a script, copying FROM a protected path, and a path inside a quoted string are all
    fine. The OS lock is the barrier; this makes the attempt visible.

    0.23.0 (review M1): a "runs inline code that names X" reason is weaker than the others -- a caller
    may read inline code that only names a path as a read -- so it is kept aside and the scan goes on:
    the first OTHER reason in the whole command wins, and the inline one is returned only when there is
    nothing else. Before, `python3 -c "print(open(X).read())"; echo x > X` returned the inline reason
    alone and the plain write after it was never seen."""
    if not isinstance(command, str) or not command.strip() or _depth > 3:
        return None
    try:
        cmds, subs = _lex(command)
    except Exception:                                        # noqa: BLE001
        return None
    inline = []                                              # inline-code reasons, kept aside

    def strong(why):
        """A reason to return now (not inline-only), else None; an inline one is kept aside."""
        if why and INLINE_MARK in why:
            inline.append(why)
            return None
        return why

    for body in subs:
        why = strong(bash_write_reason(body, cwd, home, roots, _depth + 1))
        if why:
            return why
    cwd = os.path.normpath(cwd or "/")

    def prot(word, where):
        """-> the normalised path if `word` is a path inside a protected root, else None."""
        if not word or "://" in word or (word.startswith("-") and "=" not in word):
            return None
        w = word.split("=", 1)[1] if word.startswith("-") and "=" in word else word
        path = _norm(w, where, home)
        r, anc = _hits(path, roots)
        return path if (r and not anc) else None

    def into_dir(plain, tdir):
        """0.23.0 (review M2): `cp SRC... DIR` lands each SRC at DIR/<its name>. -> that path when it is
        protected (a FILE root such as <vault>/farm-ladder.tsv), else None. DIR is the -t folder, or the
        last word when it is an existing folder or ends in /."""
        if tdir is not None:
            dirw, srcs = tdir, plain
        elif len(plain) >= 2:
            dirw, srcs = plain[-1], plain[:-1]
        else:
            return None
        if "://" in dirw or "$" in dirw:
            return None
        d = _norm(dirw, cwd, home)
        if not (dirw.endswith(("/", "/.")) or dirw in (".", "..") or os.path.isdir(d)):
            return None
        for src in srcs:
            name = os.path.basename(src.rstrip("/"))
            if name and "$" not in name:
                path = prot(os.path.join(d, name), cwd)
                if path:
                    return path
        return None

    def reaches(word, where, recursive):
        """Protected, or (for a recursive verb) an ancestor of a protected root."""
        if not word or "://" in word or word.startswith("-"):
            return None
        path = _norm(word, where, home)
        r, anc = _hits(path, roots)
        return path if r and (not anc or recursive) else None

    for words, redirs in cmds:
        for t in redirs:
            path = prot(t, cwd)
            if path:
                return "redirects output into %s" % _show(path, home)
        w = list(words)
        while w and (re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", w[0]) or os.path.basename(w[0]) in _WRAP):
            wrapped = os.path.basename(w[0]) in _WRAP
            w.pop(0)
            while wrapped and w and w[0].startswith("-"):
                w.pop(0)
        if not w:
            continue
        verb, args = os.path.basename(w[0]), w[1:]
        recursive = any(_RECURSIVE.match(a) or a == "--recursive" or a.lower() in ("/s", "/t")
                        for a in args)
        if verb == "cd":
            if args:
                cwd = _norm(args[-1], cwd, home)
            continue
        if verb in _SHELLS and "-c" in args:
            k = args.index("-c")
            if k + 1 < len(args):
                why = strong(bash_write_reason(args[k + 1], cwd, home, roots, _depth + 1))
                if why:
                    return why
            continue
        if verb == "eval" and args:
            why = strong(bash_write_reason(" ".join(args), cwd, home, roots, _depth + 1))
            if why:
                return why
            continue
        if re.sub(r"[0-9.]+$", "", verb) in _INLINE and any(a in _INLINE_FLAGS for a in args):
            if verb in ("perl", "ruby") and _in_place(args):           # perl -pi -e ... FILE: an edit
                for a in args:
                    path = prot(a, cwd)
                    if path:
                        return "%s -i edits %s in place" % (verb, _show(path, home))
            blob = _cf(_msys_to_win(_expand(" ".join(args), home)).replace("~/", home + "/").replace("\\", "/"))
            for r in roots:
                if _cf(os.path.normpath(r).replace("\\", "/")) in blob:
                    inline.append("%s %s %s" % (verb, INLINE_MARK, _show(r, home)))
                    break
            continue
        if verb == "tee":
            for a in args:
                path = prot(a, cwd)
                if path:
                    return "tee writes to %s" % _show(path, home)
        elif verb in ("sed", "gsed", "perl", "ruby") and _in_place(args):
            for a in args:
                path = prot(a, cwd)
                if path:
                    return "%s -i edits %s in place" % (verb, _show(path, home))
        elif verb in _ANY_ARG:
            for a in args:
                path = reaches(a, cwd, recursive)
                if path:
                    what = ("changes the flags or permissions of" if verb in _FLAG_VERBS
                            else "removes, moves or changes")
                    return "%s %s %s" % (verb, what, _show(path, home))
            if verb == "mv":
                path = into_dir([a for a in args if not a.startswith("-")], None)
                if path:
                    return "mv writes into %s" % _show(path, home)
        elif verb in _DEST_LAST:
            plain = [a for a in args if not a.startswith("-")]
            tdir = None
            for k, a in enumerate(args):
                if a in ("-t", "--target-directory") and k + 1 < len(args):
                    tdir = args[k + 1]
                elif a.startswith("--target-directory="):
                    tdir = a.split("=", 1)[1]
            dest = tdir if tdir else (plain[-1] if plain else None)
            path = prot(dest, cwd) if dest is not None else None
            if not path and verb != "scp":
                path = into_dir(plain, tdir)
            if path:
                return "%s writes into %s" % (verb, _show(path, home))
        elif verb == "dd":
            for a in args:
                path = prot(a[3:], cwd) if a.startswith("of=") else None
                if path:
                    return "dd writes to %s" % _show(path, home)
        elif verb in ("curl", "wget", "tar", "unzip"):
            flags = ("-o", "-O", "--output", "-P", "--directory-prefix", "-C", "-d", "--directory")
            for k, a in enumerate(args):
                if a in flags and k + 1 < len(args):
                    path = prot(args[k + 1], cwd)
                    if path:
                        return "%s writes into %s" % (verb, _show(path, home))
    return inline[0] if inline else None


INLINE_MARK = "runs inline code that names"      # the reason text callers read as "maybe only a read"


def _in_place(args):
    """sed/perl/ruby with an in-place flag (-i, -pi, --in-place[=SUF]); a flag word holding `e` first is not one."""
    return any(a == "--in-place" or a.startswith("--in-place=")
               or (a.startswith("-") and not a.startswith("--") and "i" in a[1:]
                   and not re.match(r"^-[A-Za-z]*e", a)) for a in args)


def bash_guard_main(stdin=None):
    """PreToolUse(Bash). Silent unless paranoid.bash_guard is on AND the command writes to the
    protected code. Then: `ask` -- or, with gt unlock on, a fresh confirmation (deny if it is
    not given). Never `allow`: no output is no decision."""
    try:
        data = json.loads((stdin or sys.stdin).read())
    except ValueError:
        return 0
    if not isinstance(data, dict) or data.get("tool_name") != "Bash":
        return 0
    if not GP.enforced("paranoid.bash_guard"):
        return 0
    cmd = (data.get("tool_input") or {}).get("command")
    if not isinstance(cmd, str):
        return 0
    home = home_dir()
    cwd = data.get("cwd") if isinstance(data.get("cwd"), str) and os.path.isabs(data["cwd"]) \
        else os.getcwd()
    why = bash_write_reason(cmd, cwd, home, protected_roots(home, plugin_dirs=True))
    if not why:
        return 0
    base = ("Protected gt code (gt paranoid.bash_guard): this command %s.\n\n"
            "gt's installed code is locked so an assistant cannot rewrite the files that guard it. "
            "If this change is intended -- an upgrade, a repair -- the way is:\n  %s\n(or %s). "
            "Turn the guard off with `gt_settings.py set paranoid.bash_guard off`."
            % (why, ROUTE_UNLOCK, ROUTE_INSTALL))
    decision, reason = "ask", base
    if unlock_enabled(home):
        decision = "deny"
        try:
            import gt_unlock_client
            v = gt_unlock_client.check("gt:settings:hooks", request=True,
                                       reason="Bash command writes to gt's installed code")
            if v.get("allowed"):
                return 0                                     # a fresh confirmation was given
            reason = "BLOCKED (gt unlock): %s\n\n%s (%s)" % (base, v.get("message"), v.get("code"))
        except Exception as e:                               # noqa: BLE001 - fail closed
            reason = "BLOCKED (gt unlock could not be asked: %s)\n\n%s" % (type(e).__name__, base)
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                             "permissionDecision": decision,
                                             "permissionDecisionReason": reason}}))
    return 0


# --------------------------------------------------------------------------------- the install holder (P4)
HOLD_ENV = "GT_INTEGRITY_HOLD"            # pipe:<request write fd>,<answer read fd>   or   file:   (a MARKER only)
HOLD_NONCE_ENV = "GT_INTEGRITY_HOLD_NONCE"  # the holder's secret nonce; txn.json holds only its sha256 (review H5a)
VERDICT_ENV = "GT_INTEGRITY_VERDICT"      # informational for install.sh; the seal reads the verdict from txn.json
UNDER_HOLDER_ENV = "GT_INTEGRITY_UNDER_HOLDER"
HOLD_FILE_ENV = "GT_INTEGRITY_HOLD_FILE"  # 1 = use the request-file fallback (C3); always on Windows
HOLDER_PROTOCOL = 2
EXIT_PRESENCE, EXIT_SEAL, EXIT_REFUSED = 10, 11, 12
_VER = re.compile(r"^\d+\.\d+\.\d+$")
_NONCE = re.compile(r"^[0-9a-f]{32}$")


def _nonce_sha(nonce):
    return hashlib.sha256(str(nonce).encode("utf-8")).hexdigest()


def _nonce_ok(nonce, info):
    """The nonce (from this process's environment) hashes to the one the holder put in txn.json."""
    import hmac
    want = info.get("nonce_sha") if isinstance(info, dict) else None
    return bool(isinstance(nonce, str) and _NONCE.match(nonce) and isinstance(want, str)
                and hmac.compare_digest(_nonce_sha(nonce), want))


def _pid_alive(pid):
    """Is `pid` a live process of this user? POSIX: signal 0. Windows: OpenProcess + GetExitCodeProcess ==
    STILL_ACTIVE (259), never os.kill(pid, 0), which there is CTRL_C_EVENT (review W2)."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    if IS_WINDOWS:
        return _win_alive(pid)
    try:
        os.kill(pid, 0)
    except PermissionError:
        return False                                        # another user's process is never this user's holder
    except OSError:
        return False
    return True


def _win_alive(pid):
    """Windows: a process this user can open for query whose exit code is still STILL_ACTIVE. -> bool."""
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        h = k32.OpenProcess(0x1000, False, int(pid))              # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            code = wintypes.DWORD(0)
            return bool(k32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259
        finally:
            k32.CloseHandle(h)
    except (OSError, AttributeError, ValueError):
        return False


def _posix_proc_table():
    """-> ({pid: (ppid, start or None)}, tolerance) from one `ps` call. The start is `lstart`, fixed per process and
    read from the kernel, so it is compared EXACTLY and no decision reads the clock (review T1). Only a `ps` without
    lstart falls back to now minus the elapsed time, with a 2 s tolerance."""
    env = dict(os.environ, LC_ALL="C", LANG="C")
    try:
        out = subprocess.run(["ps", "-A", "-o", "pid=", "-o", "ppid=", "-o", "lstart="], capture_output=True,
                             text=True, timeout=10, env=env).stdout
    except (OSError, subprocess.SubprocessError):
        out = ""
    table = {}
    for ln in out.splitlines():
        bits = ln.split()
        if len(bits) < 7 or not bits[0].isdigit() or not bits[1].isdigit():
            continue
        try:
            start = float(time.mktime(time.strptime(" ".join(bits[2:7]), "%a %b %d %H:%M:%S %Y")))
        except (ValueError, OverflowError):
            start = None
        table[int(bits[0])] = (int(bits[1]), start)
    if table and any(v[1] is not None for v in table.values()):
        return table, 0.0
    out = subprocess.run(["ps", "-A", "-o", "pid=", "-o", "ppid=", "-o", "etime="], capture_output=True, text=True,
                         timeout=10, env=env).stdout
    now = time.time()
    table = {}
    for ln in out.splitlines():
        bits = ln.split()
        if len(bits) < 2 or not bits[0].isdigit() or not bits[1].isdigit():
            continue
        start = None
        if len(bits) >= 3:
            m = re.fullmatch(r"(?:(\d+)-)?(?:(\d+):)?(\d+):(\d+)", bits[2])
            if m:
                d, h, mi, s = (int(x or 0) for x in m.groups())
                start = now - (((d * 24 + h) * 60 + mi) * 60 + s)
        table[int(bits[0])] = (int(bits[1]), start)
    return table, 2.0


def _win_proc_table():
    """-> {pid: (ppid, creation time or None)} on Windows: a Toolhelp32 snapshot of every process with its parent
    (stdlib ctypes only), and each one's creation time from GetProcessTimes where it can be opened. Unproven on a
    real Windows VM until the P7 matrix on a Windows test host (stated in SECURITY.md)."""
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_void_p),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                    ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]

    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    snap = k32.CreateToolhelp32Snapshot(0x00000002, 0)            # TH32CS_SNAPPROCESS
    if not snap or snap == wintypes.HANDLE(-1).value:
        return {}
    pairs = {}
    try:
        e = PROCESSENTRY32W()
        e.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = k32.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            pairs[int(e.th32ProcessID)] = int(e.th32ParentProcessID)
            ok = k32.Process32NextW(snap, ctypes.byref(e))
    finally:
        k32.CloseHandle(snap)
    table = {}
    for pid, ppid in pairs.items():
        start = None
        h = k32.OpenProcess(0x1000, False, pid)                     # PROCESS_QUERY_LIMITED_INFORMATION
        if h:
            try:
                c, x, kt, ut = (wintypes.FILETIME() for _ in range(4))
                if k32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(x), ctypes.byref(kt), ctypes.byref(ut)):
                    start = ((c.dwHighDateTime << 32) | c.dwLowDateTime) / 1e7 - 11644473600.0
            finally:
                k32.CloseHandle(h)
        table[pid] = (ppid, start)
    return table


def _proc_table():
    """-> ({pid: (ppid, start)}, tolerance for comparing starts). Windows creation times are exact."""
    try:
        return (_win_proc_table(), 0.0) if IS_WINDOWS else _posix_proc_table()
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
        return {}, 0.0


def _proc_start(pid):
    """This process table's start time for `pid`, or None."""
    return (_proc_table()[0].get(pid) or (None, None))[1]


def _ancestor_in(table, me, pid, start=None, tol=2.0):
    """Walk `table` ({pid: (ppid, start)}) up from `me`: is `pid` a strict ancestor? A parent that started AFTER its
    child is a reused pid, and the chain stops there (review W1). `start`, when given, must match `pid`'s start."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1 or me not in table:
        return False
    cur = me
    for _ in range(256):
        par, cur_start = table.get(cur, (None, None))
        if par is None or par <= 0 or par == cur or par not in table:
            return False
        par_start = table[par][1]
        if cur_start is not None and par_start is not None and par_start > cur_start + tol:
            return False                                            # the parent pid was reused after `cur` started
        if par == pid:
            return start is None or par_start is None or abs(par_start - start) <= tol
        cur = par
    return False


def _is_ancestor(pid, start=None):
    """Is `pid` a (strict) ancestor of this process? One process table (POSIX `ps`; Windows Toolhelp32), followed by
    pid AND start time so a reused pid breaks the chain. The same rule on both systems (review W1)."""
    table, tol = _proc_table()
    return _ancestor_in(table, os.getpid(), pid, start, tol=tol)


def _txn_lock_held(home=None):
    """Is the install holder's sidecar lock (integrity/txn.lock) HELD by another open file right now? A missing
    sidecar is not held."""
    path = P(home)["txn_lock"]
    if not os.path.isfile(path) or os.path.islink(path):
        return False
    lk = txn_lock(home)
    if lk is None:
        return True
    lk.release()
    return False


def live_holder(home=None):
    """Review round 4 (H1): does THIS process run under a live install holder? GT_INTEGRITY_HOLD is only a marker;
    the proof is that the nonce in this process's environment hashes to txn.json's `nonce_sha`, the txn lock is
    held, and the pid txn.json names is alive and an ancestor of this process. -> (ok, txn info or the reason)."""
    info = _txn_info(home)
    if not info:
        return False, "no txn.json"
    if not _nonce_ok(os.environ.get(HOLD_NONCE_ENV) or "", info):
        return False, "the holder nonce is absent or does not match txn.json"
    if not _txn_lock_held(home):
        return False, "nobody holds the txn lock"
    pid = info.get("pid")
    if not _pid_alive(pid):
        return False, "the pid txn.json names is not alive"
    if not _is_ancestor(pid, info.get("pid_start") if isinstance(info.get("pid_start"), (int, float)) else None):
        return False, "the pid txn.json names is not an ancestor of this process"
    return True, info


def _vkey(v):
    return tuple(int(x) for x in v.split("."))


def _plugin_root(tree):
    """The plugin root (the folder holding install.sh and golden-thread/) of a tree given as itself, as the repo
    root above it, or as a version dir."""
    t = os.path.abspath(tree)
    for cand in (t, os.path.join(t, "golden-thread-plugin"), os.path.dirname(os.path.dirname(t))):
        if os.path.isfile(os.path.join(cand, "install.sh")) and os.path.isdir(os.path.join(cand, "golden-thread")):
            return cand
    return None


def _target_version(root, args):
    """The version install.sh will install: a positional x.y.z argument, else the newest version dir."""
    for a in args:
        if _VER.match(a):
            return a, True
    vs = [v for v in os.listdir(os.path.join(root, "golden-thread")) if _VER.match(v)]
    return (max(vs, key=_vkey) if vs else ""), False


def _release_sig():
    import gt_release_sig                                     # noqa: PLC0415 -- beside this file (HOOK_DIR_SCRIPTS)
    return gt_release_sig


def hold_verdict(home, root, args):
    """Step 1-2 of the holder (design 27 3a): verify the tree. -> (verdict dict, exit code or 0)."""
    RS = _release_sig()
    allow_unsigned = "--allow-unsigned" in args
    version, explicit = _target_version(root, args)
    rec = read_record(home) or {}
    installed = str(rec.get("version") or _installed_version(home) or "")
    rollback = bool(explicit and installed and _VER.match(installed) and _vkey(version) < _vkey(installed))
    pin = RS.pinned(home)
    pub, label = (pin["public"], pin.get("label")) if pin else (None, None)
    if pub is None and os.path.isfile(os.path.join(root, RS.PUBFILE)):
        with open(os.path.join(root, RS.PUBFILE), encoding="utf-8") as fh:
            pub = fh.read()                                  # first pin: the tree's own key, the person compares fp
    floor = rec.get("release_serial") if pin else None
    v = RS.tree_verdict(root, pub, installed_serial=floor, label=label, rollback=rollback,
                        allow_unsigned=allow_unsigned or pin is None)
    v.update(version=version, rollback=rollback, pinned=bool(pin))
    if v["verdict"] in ("REFUSED", "UNSIGNED") and (allow_unsigned or pin is None):
        hard, reason = _unsigned_judgement(root, pub, floor, label, rollback, RS)
        if hard:
            # review H2: --allow-unsigned never turns these into UNSIGNED
            v["verdict"] = "REFUSED"
            v["problems"].insert(0, "refused even with --allow-unsigned: " + hard)
        elif v["verdict"] == "REFUSED" and allow_unsigned:
            v["verdict"] = "UNSIGNED"                        # --allow-unsigned: installed as UNSIGNED, said why
        if v["verdict"] == "UNSIGNED":
            v["reason"] = reason
    if v["verdict"] == "SIGNED" and rollback:
        v["verdict"] = "ROLLBACK"
    if v["verdict"] == "REFUSED":
        return v, EXIT_REFUSED
    if v["verdict"] == "UNSIGNED" and pin is not None and not allow_unsigned:
        v["problems"].append("an unsigned tree over a pinned release key needs --allow-unsigned")
        return v, EXIT_REFUSED
    if v["verdict"] == "UNSIGNED" and pin is None and os.path.isfile(os.path.join(root, RS.SIG)) and not allow_unsigned:
        pass                                                 # no pin: nothing to check against (stated, 3e)
    return v, 0


def _unsigned_judgement(root, pub, floor, label, rollback, RS):
    """Review H2: may a tree that failed the signed check be installed as UNSIGNED? -> (hard refusal or "", the
    specific reason it is unsigned). Hard: a signature that is there but fails (or a signed index the files do not
    match), a serial below the sealed floor without an explicit rollback, the other tree's label. Only a tree with
    no signature at all (or no index), and the index mismatch of such a tree, may become UNSIGNED."""
    ip, sp = os.path.join(root, RS.INDEX), os.path.join(root, RS.SIG)
    try:
        with open(ip, "rb") as fh:
            data = fh.read()
        index = RS.parse_index(data)
    except (OSError, RS.SigError):
        data, index = None, None
    signed = os.path.isfile(sp) and pub is not None and data is not None
    if signed:
        with open(sp, encoding="ascii", errors="replace") as fh:
            ok, why = RS.verify_index(data, fh.read(), pub)
        if not ok:
            return "the release signature is there but does not verify under the %s key (%s)" % (
                "pinned" if floor is not None or label is not None else "tree's", why), ""
    if index is None:
        return "", "no release index (%s)" % RS.INDEX
    serial = index.get("serial")
    if floor is not None and isinstance(serial, int) and not isinstance(serial, bool) and serial < int(floor) \
            and not rollback:
        return "serial %d is below the sealed serial %d (pass an explicit rollback version)" % (serial, int(floor)), ""
    if label is not None and index.get("label") != label:
        return "the index is labelled %r, this machine is pinned to %r" % (index.get("label"), label), ""
    if signed:
        return "the files differ from a SIGNED index", ""
    if not os.path.isfile(sp):
        reason = "no release signature (%s missing)" % RS.SIG
    else:
        reason = "the release key is not pinned, so the signature could not be checked"
    probs = RS.check_tree(root, index, installed_serial=None, label=None, rollback=True)
    if probs:
        reason += "; its files differ from its index (%d: %s)" % (len(probs), probs[0])
    return "", reason[:300]


def _hold_prompt(v):
    head = "INSTALL gt %s" % (v.get("version") or "?")
    if v["verdict"] == "SIGNED":
        what = "SIGNED %s" % v.get("fp")
    elif v["verdict"] == "ROLLBACK":
        what = "ROLLBACK (an older release) %s" % (v.get("fp") or "")
    else:
        what = "UNSIGNED" + (" (%s)" % v["reason"] if v.get("reason") else "")
    return "%s (%s, serial %s): %s" % (head, v.get("label") or "?", v.get("serial"), what)


def _hold_presence(home, v, presence=None):
    """Step 3: presence, naming version, label, serial and verdict (C2: the authority words gt:code:write prompts
    from these fields). A machine with nothing sealed (the first install) needs none: the first seal is free (T1)."""
    if not _gate().active(P(home)["gt"]) and not os.path.lexists(P(home)["old_integrity"]) \
            and not os.path.lexists(P(home)["old_sealed"]):
        return True, "none (nothing sealed yet: the first seal is free)", ""
    ctx = {"verdict": v["verdict"], "version": v.get("version"), "label": v.get("label"), "serial": v.get("serial"),
           "fp": v.get("fp")}
    if presence is not None:
        return presence(_hold_prompt(v))
    return require_presence(_hold_prompt(v), home, force=True, context=ctx)


class _PipeChannel:
    """The holder's side: requests in from the child, answers back. One line each way."""

    def __init__(self, rfd, wfd):
        self.r = os.fdopen(rfd, "r", encoding="utf-8", newline="\n")
        self.wfd = wfd

    def requests(self):
        for line in self.r:
            yield line.strip()

    def answer(self, text):
        try:
            os.write(self.wfd, (text + "\n").encode("utf-8"))
        except OSError:
            pass

    def close(self):
        for c in (lambda: self.r.close(), lambda: os.close(self.wfd)):
            try:
                c()
            except OSError:
                pass


def hold_request(op, arg=""):
    """The child's side (install.sh, through `gt_integrity.py hold-request`, and `lock --from-install`): send one
    request to the holder named by GT_INTEGRITY_HOLD and wait for its one-line answer. -> the answer, or "" when
    there is no holder or it is gone (a broken pipe is a refusal: exit 11 and rollback)."""
    spec = os.environ.get(HOLD_ENV) or ""
    line = ("%s %s" % (op, arg)).strip()
    if spec.startswith("pipe:"):
        try:
            w, r = (int(x) for x in spec[5:].split(","))
            os.write(w, (line + "\n").encode("utf-8"))
            buf = b""
            while not buf.endswith(b"\n"):
                b = os.read(r, 256)
                if not b:
                    break
                buf += b
            return buf.decode("utf-8", "replace").strip()
        except (OSError, ValueError):
            return ""
    if spec.startswith("file:"):
        return _file_request(os.environ.get(HOLD_NONCE_ENV) or "", op, arg)
    return ""


def _req_dir(home=None):
    return os.path.join(P(home)["gt"], "integrity-requests")


def _file_request(nonce, op, arg, home=None, timeout=900.0):
    """C3: the Windows request-file fallback. integrity-requests/req-<random>.json (mode 0600, in the holder's 0700
    folder) carrying the holder's nonce, which only the install's own environment holds (txn.json holds its hash,
    review H5a); then wait for res-<random>.json."""
    if not _NONCE.match(nonce or ""):
        return ""
    d = _req_dir(home)
    n = secrets.token_hex(8)
    req = os.path.join(d, "req-%s.json" % n)
    res = os.path.join(d, "res-%s.json" % n)
    try:
        fd = os.open(req + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump({"op": op, "arg": arg, "pid": os.getpid(), "nonce": nonce}, fh)
        os.replace(req + ".tmp", req)
    except OSError:
        return ""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        d2 = read_json(res)
        if d2 is not None:
            _drop(res)
            return str(d2.get("answer") or "")
        time.sleep(0.2)
    return ""


class _FileChannel:
    """The holder's side of C3: poll for request files with this nonce while the child runs."""

    def __init__(self, home, nonce, proc):
        self.home, self.nonce, self.proc = home, nonce, proc
        os.makedirs(_req_dir(home), mode=0o700, exist_ok=True)

    def requests(self):
        import hmac
        d = _req_dir(self.home)
        while True:
            names = sorted(n for n in os.listdir(d) if re.fullmatch(r"req-[0-9a-f]{16}\.json", n))
            for n in names:
                rec = read_json(os.path.join(d, n)) or {}
                _drop(os.path.join(d, n))
                got = rec.get("nonce") if isinstance(rec, dict) else None
                if not isinstance(got, str) or not hmac.compare_digest(got.encode("utf-8"), self.nonce.encode("utf-8")):
                    continue                                # not the install's own request: dropped, never answered
                self._cur = os.path.join(d, "res-" + n[len("req-"):])
                yield ("%s %s" % (rec.get("op") or "", rec.get("arg") or "")).strip()
            junk = [n for n in os.listdir(d) if n.startswith("req-") and n.endswith(".json")
                    and not re.fullmatch(r"req-[0-9a-f]{16}\.json", n)]
            for n in junk:
                _drop(os.path.join(d, n))                   # a request name the child never writes: dropped
            if self.proc.poll() is not None and not names:
                return
            time.sleep(0.2)

    def answer(self, text):
        try:
            write_json(self._cur, {"answer": text})
        except (OSError, AttributeError):
            pass

    def close(self):
        import shutil
        shutil.rmtree(_req_dir(self.home), ignore_errors=True)


def _alert_updating(home, why):
    try:
        _spawn_report("gt is left UPDATING after an install: %s; re-run install.sh at the Mac" % why)
    except Exception:                                       # noqa: BLE001
        pass


def run_holder(tree, args, home=None, presence=None, file_mode=None, bash="bash", env=None, _refuse_seal=False):
    """The install holder (design 27 3a): verify the tree, ask a person, unlock, hold the txn (with this pid) and
    its lock for its lifetime, run install.sh as a child with the request channel, answer `seal` once and
    `rollback` once, then act on the child's exit (the exit table). -> the exit code."""
    home = home_dir(home)
    p = P(home)
    root = _plugin_root(tree)
    if root is None:
        print("refused: %s is not a gt release tree (no install.sh beside golden-thread/)" % tree)
        return EXIT_REFUSED
    args = list(args)
    if "--force-manifest-mismatch" in args:
        print("refused: --force-manifest-mismatch is a fixture-only route and is refused while integrity is active")
        return EXIT_REFUSED
    fp_arg = _opt(args, "--release-key-fp")
    child_args = [a for i, a in enumerate(args) if a not in ("--allow-unsigned", "--release-key-fp")
                  and not (i > 0 and args[i - 1] == "--release-key-fp")]
    v, rc = hold_verdict(home, root, args)
    print("release signature: %s%s, serial %s, label %s" % (v["verdict"], (" " + v["fp"]) if v.get("fp") else "",
                                                             v.get("serial"), v.get("label")))
    if v.get("reason"):
        print("  UNSIGNED because: %s" % v["reason"])
    for pr in v["problems"][:20]:
        print("  " + pr)
    if rc:
        print("refused: nothing was written (exit %d)" % rc)
        return rc
    target = v.get("version") or ""
    if target and _vkey(target) < (0, 23, 0):
        return _older_release(home, root, child_args, v, presence, bash, env)
    ok, how, msg = _hold_presence(home, v, presence)
    if not ok:
        print(refusal(msg))
        print("refused: nothing was written (exit %d)" % EXIT_PRESENCE)
        return EXIT_PRESENCE
    RS = _release_sig()
    if not RS.pinned(home) and os.path.isfile(os.path.join(root, RS.PUBFILE)):
        with open(os.path.join(root, RS.PUBFILE), encoding="utf-8") as fh:
            tpub = fh.read()
        if fp_arg:
            st, m = RS.pin(home, tpub, v.get("label") or "home", fp_confirmed=fp_arg, terminal=False)
        elif how.startswith("none"):
            st, m = RS.pin(home, tpub, v.get("label") or "home")              # presence at a terminal, or deferred
        else:
            RS._write_pin(home, {"schema": RS.SCHEMA, "public": RS.public_line(RS.parse_public(tpub)),
                                 "fp": RS.fingerprint(tpub), "label": v.get("label") or "home",
                                 "how": "install presence (%s)" % how})
            st, m = "pinned", "pinned release key %s with this install's presence" % RS.fingerprint(tpub)
        print(m)
    lk = begin_txn(home, "install holder: %s" % target)
    if lk is None:
        print("refused: another install or change holds gt's code; nothing was written (exit %d)" % EXIT_REFUSED)
        return EXIT_REFUSED
    use_file = IS_WINDOWS or (file_mode if file_mode is not None else os.environ.get(HOLD_FILE_ENV) == "1")
    nonce = secrets.token_hex(16)
    verdict = {"verdict": v["verdict"].lower(), "serial": v.get("serial"), "label": v.get("label")}
    if v["verdict"] == "UNSIGNED" and v.get("reason"):
        verdict["reason"] = v["reason"]
    # txn.json (world-readable) holds the nonce's HASH only (review H5a); the nonce itself goes to the child's
    # environment. The verdict is read by the seal from here, never from the environment (review H1).
    info = dict(_txn_info(home), nonce_sha=_nonce_sha(nonce), holder=HOLDER_PROTOCOL, verdict=verdict,
                pid_start=_proc_start(os.getpid()))
    unlock_meta(home)
    write_json(p["txn"], info)
    unlock_all(home)
    log_change(home, event="hold", by=how, version=target, verdict=v["verdict"])
    env = dict(os.environ if env is None else env)
    env[VERDICT_ENV] = json.dumps(verdict)
    env[HOLD_NONCE_ENV] = nonce
    cmd = [bash, os.path.join(root, "install.sh")] + child_args
    state = {"sealed": False, "rolled": False, "done": None}
    old_sig = _ignore_interrupts()
    try:
        if use_file:
            env[HOLD_ENV] = "file:"
            proc = subprocess.Popen(cmd, env=env, cwd=root)
            chan = _FileChannel(home, nonce, proc)
        else:
            r_req, w_req = os.pipe()
            r_ans, w_ans = os.pipe()
            env[HOLD_ENV] = "pipe:%d,%d" % (w_req, r_ans)
            proc = subprocess.Popen(cmd, env=env, cwd=root, pass_fds=(w_req, r_ans))
            os.close(w_req)
            os.close(r_ans)
            chan = _PipeChannel(r_req, w_ans)
        try:
            for line in chan.requests():
                op, _, arg = line.partition(" ")
                if op == "seal":
                    if state["sealed"]:
                        chan.answer("no: seal was answered once already")
                        continue
                    if _refuse_seal:                          # tests: a refused seal at the callback (N3)
                        chan.answer("no: refused")
                        continue
                    state["sealed"] = True
                    if use_file:
                        chan.answer(_seal_as_child(home, nonce, verdict, env))
                    else:
                        chan.answer("ok")
                elif op == "rollback":
                    if state["rolled"]:
                        chan.answer("no: rollback was answered once already")
                        continue
                    state["rolled"] = True
                    unlock_all(home)
                    chan.answer("ok")
                elif op == "done":
                    state["done"] = arg
                    chan.answer("ok")
                else:
                    chan.answer("no: unknown request")
        finally:
            chan.close()
        rc = proc.wait()
    except BaseException:
        lk.release()
        raise
    finally:
        _restore_interrupts(old_sig)
    return _after_child(home, rc, state, lk, how)


def _ignore_interrupts():
    """Review H3: Ctrl-C reaches the holder and the child together. While the child runs the holder takes no notice
    of SIGINT or SIGTERM, so the child's EXIT trap still gets its `rollback` answer. A Python-level no-op handler,
    not SIG_IGN: the child's exec resets it to the default (an ignored disposition would be inherited)."""
    import signal
    old = {}
    for name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            old[sig] = signal.signal(sig, lambda *_a: None)
        except (ValueError, OSError):                       # not the main thread: nothing to change
            pass
    return old


def _restore_interrupts(old):
    import signal
    for sig, h in (old or {}).items():
        try:
            signal.signal(sig, h)
        except (ValueError, OSError, TypeError):
            pass


def _seal_as_child(home, nonce, verdict, base_env=None):
    """C3: the holder runs the NEWLY installed gt_integrity.py `lock --from-install --under-holder` as its own
    child. -> "ok" or "no: <why>"."""
    tool = os.path.join(P(home)["hooks"], "gt_integrity.py")
    # review U2: the sealing child gets a ONE-TIME secret of its own (txn.json holds its hash, consumed on use), not
    # the install nonce every descendant of the install already has
    secret = secrets.token_hex(16)
    _txn_update(home, seal_sha=_nonce_sha(secret))
    env = dict(os.environ if base_env is None else base_env, **{UNDER_HOLDER_ENV: secret,
                                                                VERDICT_ENV: json.dumps(verdict)})
    env.pop(HOLD_ENV, None)
    env.pop(HOLD_NONCE_ENV, None)
    r = subprocess.run([sys.executable, tool, "lock", "--from-install", "--under-holder"], env=env,
                       capture_output=True, text=True, stdin=subprocess.DEVNULL)
    sys.stdout.write(r.stdout)
    return "ok" if r.returncode == 0 else "no: the seal refused (%s)" % ((r.stdout + r.stderr).strip()[-200:])


def _after_child(home, rc, state, lk, how):
    """The exit table (design 27 3a)."""
    p = P(home)
    try:
        if rc < 0:                                           # SIGKILLed: no rollback ran
            print("the install was killed (signal %d): gt is left UPDATING; re-run install.sh at the Mac" % -rc)
            _alert_updating(home, "the install child was killed")
            return 128 - rc
        v = verify(home)
        want_lock = GP.enforced("paranoid.os_lock", config(home), p["home"])
        if rc in (0, 4) and state["sealed"]:
            if v["trip"]:
                trip(home, v["trip"], "install holder")      # T7
                return EXIT_SEAL
            if want_lock and "unlocked" in [i["kind"] for i in v["items"]]:
                lock_only(home)
            if tripped(home):                                # T9: a reinstall under the holder clears the latch
                tid = (_gate().read_latch(p["gt"]) or {}).get("trip_id") or "?"
                journal_event(home, "clear", tid if re.fullmatch(r"[0-9a-f]{16}", tid) else None, _method(how))
                _drop(p["latch"])
                print("cleared trip %s (a reinstall under the holder)" % tid)
            end_txn(home, None)
            return rc
        # rolled back (or never sealed): the child put the old tree back; restamp, verify, relock (T4)
        if read_record(home) and not v["trip"]:
            unlock_meta(home)
            _drop(p["txn"])
            lock_only(home, lock=want_lock)
            print("the install exited %d and was rolled back; gt's code is sealed and locked as before" % rc)
            return rc
        if not read_record(home) and not v["trip"]:
            end_txn(home, None)
            return rc
        print("the install exited %d and the restored tree does not verify: gt is left UPDATING" % rc)
        _alert_updating(home, "the restored tree does not verify")
        return rc
    finally:
        lk.release()


def _older_release(home, root, child_args, v, presence, bash, env=None):
    """3d through the new installer: a target below 0.23 releases ALL protection first (presence, refused while
    tripped), because the older release's own tools seal at their own paths with their own first seal."""
    if tripped(home):
        print(tripped_refusal(home, "installing an older release is refused"))
        return EXIT_REFUSED
    ask = presence or (lambda r: require_presence(r, home, force=True))
    ok, how, msg = ask("RELEASE ALL PROTECTION for an older installer (gt %s)" % v.get("version"))
    if not ok:
        print(refusal(msg))
        return EXIT_PRESENCE
    release_all(home, how)
    env = {k: val for k, val in (os.environ if env is None else env).items()
           if k not in (HOLD_ENV, VERDICT_ENV, HOLD_NONCE_ENV)}
    return subprocess.call([bash, os.path.join(root, "install.sh")] + child_args, env=env, cwd=root)


def release_all(home=None, how="presence"):
    """Unlock everything and drop the record, the stamps, the sealed marker, the spare and the meta dir: what an
    older installer finds is an unsealed machine it seals with its own first seal (3d)."""
    import shutil
    p = P(home)
    unlock_all(home)
    _drop(p["integrity"], p["stamps"], p["sealed"], p["txn"], p["txn_lock"], p["old_integrity"], p["old_stamps"],
          p["old_sealed"], p["token"])
    shutil.rmtree(p["spare"], ignore_errors=True)
    try:
        os.rmdir(p["meta"])
    except OSError:
        pass
    log_change(p["home"], event="release-all", by=how)


# ----------------------------------------------------------------------------------------- CLI
def _opt(a, flag):
    if flag in a:
        k = a.index(flag)
        return a[k + 1] if k + 1 < len(a) else None
    return None


def cmd_status(a):
    s = state()
    if "--json" in a:
        print(json.dumps(s, indent=1, sort_keys=True))
    else:
        print(render_status(s))
    return 0


def cmd_verify(a):
    v = detect(detector="verify")
    if "--json" in a:
        print(json.dumps(v, indent=1))
    elif v["ok"] and v["state"]["state"] != "TRIPPED":
        print("integrity: ok (%d files checked%s)" % (v["checked"], ", " + v["mode"] if v["mode"]
                                                      else ""))
    else:
        st = v["state"]
        print("integrity: FAILED -- %d problem(s)%s" % (len(v["problems"]), (" -- TRIPPED (trip %s)"
                                                                             % (st["trip_id"] or "?"))
                                                         if st["state"] == "TRIPPED" else ""))
        for it in v["items"][:40]:
            print("  %s%s" % (it["text"], "" if it["cls"] == TRIP else "   [report]"))
        print("  Route: %s." % ROUTE_TRIPPED if v["trip"] or st["state"] == "TRIPPED"
              else "  (report only: no trip)")
    return 0 if v["ok"] and v["state"]["state"] != "TRIPPED" else 1


def cmd_restore(a):
    ok, msg, detail = restore()
    if "--json" in a:
        print(json.dumps({"ok": ok, "message": msg, "detail": detail}, indent=1, sort_keys=True))
    else:
        print(msg)
    return 0 if ok else 1


def cmd_clear(a):
    ok, msg = clear()
    print(msg)
    return 0 if ok else 1


def cmd_alert(a):
    if a[:1] == ["--report"]:
        alert(kind="report", text=" ".join(a[1:]))
    else:
        alert(trip_id=a[0] if a else None)
    return 0


OLDER_INSTALLER_TOKEN = "released-for-an-older-installer"


def cmd_unlock(a):
    """The OLDER-INSTALLER route (design 27 3d). A 0.22.x install.sh calls `unlock --for-upgrade --emit-token`
    with these tools still installed. Refused while tripped (T12); otherwise presence with the prompt "RELEASE ALL
    PROTECTION for an older installer", a full unlock, the record dropped, and a placeholder token printed (0.22.1
    exits 10 on an empty one). The older tools then seal with their own first seal at their own paths. No token
    authorises anything here any more: the install holder replaced it."""
    if "--for-upgrade" not in a:
        print("usage: gt_integrity.py unlock --for-upgrade [--emit-token]   (the older-installer route only)",
              file=sys.stderr)
        return 2
    say = (lambda m: print(m, file=sys.stderr)) if "--emit-token" in a else print
    home = home_dir()
    if not code_roots():
        say("nothing is installed to unlock")
        if "--emit-token" in a:
            print(OLDER_INSTALLER_TOKEN)
        return 0
    if tripped(home):
        say(tripped_refusal(home, "releasing the protection for an older installer is refused"))
        return 1
    ok, how, msg = require_presence("RELEASE ALL PROTECTION for an older installer", home, force=True)
    if not ok:
        say(refusal(msg))
        return 1
    release_all(home, how)
    say("released all protection for an older installer (presence: %s); it seals with its own first seal" % how)
    if "--emit-token" in a:
        print(OLDER_INSTALLER_TOKEN)
    return 0


def cmd_lock(a, force_presence=False):
    """(Re)seal and lock. `--from-install` is authorised ONLY by the install holder (design 27 3a): under a holder
    it asks for `seal` on the holder's channel and seals after one `ok`; with no holder it is the first seal of a
    machine where nothing is sealed (T1, free) and refused otherwise. `--under-holder` is the C3 request-file
    route: the holder runs it as its own child. `relock`/`lock` by hand need a person (and are refused while
    tripped, T12). No token authorises anything (the token file is gone, 0.23.0)."""
    home = home_dir()
    p = P(home)
    if not os.path.isdir(p["hooks"]):
        print("nothing installed under this home: nothing to lock")
        return 0
    cfg = config(home)
    locked = count_locked(home)[0] > 0
    sealed = os.path.exists(meta_path(home, "integrity")) or os.path.exists(meta_path(home, "sealed"))
    wanted = GP.effective("paranoid.os_lock", cfg) or GP.effective("paranoid.signed_manifest", cfg)
    if "--under-holder" in a:
        return _lock_under_holder(home)
    if not wanted and not (locked or sealed or os.path.exists(meta_path(home, "stamps"))):
        return 0                                        # the default: nothing to do, say nothing
    if "--from-install" in a:
        spec = os.environ.get(HOLD_ENV) or ""
        live, info = live_holder(home) if spec else (False, "")
        if spec and not live:
            # review H1: the variable is a marker, never an authority; without a provable live holder this is the
            # ordinary no-holder case below (refused on a sealed machine, the free first seal otherwise)
            print("note: GT_INTEGRITY_HOLD is set but there is no live install holder for this process (%s)" % info)
        if live:
            ans = hold_request("seal", _installed_version(home))
            if ans != "ok":
                print("refused: the install holder did not authorise the seal (%s); the install is rolled back"
                      % (ans or "no answer: the holder is gone"))
                return 1
            if spec.startswith("file:"):
                return 0                                # C3: the holder ran the seal itself, as its own child
            return _seal_from_install(home, info)
        if locked or sealed or tripped(home):
            print("refused: gt's installed code is sealed, so an install runs under the installed holder:\n"
                  "  python3 ~/.claude/golden-thread/hooks/gt_integrity.py upgrade <tree> [install.sh arguments]")
            return 1
        ok, lines = apply(home)                         # T1: nothing is sealed yet, the first seal is free
        for ln in lines:
            print(ln)
        return 0 if ok else 1
    if tripped(home):
        print(tripped_refusal(home, "re-sealing or releasing the lock is refused"))
        return 1
    if sealed or locked or force_presence:
        ok, _how, msg = require_presence("re-seal and lock gt's installed code" if wanted
                                         else "release the lock on gt's installed code",
                                         force=not wanted)
        if not ok:
            print(refusal(msg))
            return 1
    ok, lines = apply(home)
    for ln in lines:
        print(ln)
    return 0 if ok else 1


def _seal_from_install(home, info):
    """The newly installed code seals after the holder's `ok`: converge as the holder's child (holder=True: the
    holder holds the txn), over a trip (the reinstall, T9), with the holder's verdict (from txn.json, which the
    proven holder wrote; never from the environment) as the release fields. The parts are the live config's OR the
    sealed ones: an install never turns a sealed part off (review H1: only gt_settings, with presence, does)."""
    verdict = info.get("verdict") if isinstance(info, dict) else None
    verdict = verdict if isinstance(verdict, dict) else {}
    g = gate_apply(home)
    with _sealed_floor(home):
        msgs, errs = converge(home, holder=True, allow_tripped=True, release=verdict or None)
    for ln in ([g] if g else []) + msgs + ["error: " + e for e in errs]:
        print(ln)
    return 0 if not errs else 1


def _lock_under_holder(home):
    """C3: run only under the holder (its own child; a Windows python launcher may sit between): the nonce must hash
    to the live txn's, the txn lock held, and the holder (by pid and start time) one of this process's ancestors."""
    info = _txn_info(home)
    secret = os.environ.get(UNDER_HOLDER_ENV) or ""
    start = info.get("pid_start") if isinstance(info.get("pid_start"), (int, float)) else None
    if not _nonce_ok(secret, {"nonce_sha": info.get("seal_sha")}) or not _is_ancestor(info.get("pid"), start) \
            or not _txn_lock_held(home):
        print("refused: --under-holder is run only by a live install holder as its own child")
        return 1
    _txn_update(home, seal_sha=None)                        # review U2: the one-time secret is consumed
    if _txn_info(home).get("seal_sha"):
        print("refused: the one-time seal secret could not be consumed")
        return 1
    return _seal_from_install(home, info)


def _txn_update(home, **fields):
    """Set (value) or remove (None) fields of txn.json, unlocking its folder for the moment if it is locked."""
    p = P(home)
    info = _txn_info(home)
    for k, val in fields.items():
        if val is None:
            info.pop(k, None)
        else:
            info[k] = val
    was = _unlocked(p["meta"]) if os.path.isdir(p["meta"]) else False
    was_f = _unlocked(p["txn"]) if os.path.lexists(p["txn"]) else False
    try:
        write_json(p["txn"], info)
    finally:
        _relock(p["txn"], was_f)
        _relock(p["meta"], was)


def cmd_holder_live(a):
    """install.sh's question (review H1): does this process run under a live install holder? exit 0 yes, 1 no."""
    ok, why = live_holder(home_dir())
    if "--why" in a and not ok:
        print(why)
    return 0 if ok else 1


def cmd_hold_request(a):
    """install.sh's side of the channel (its EXIT trap): `hold-request rollback` | `hold-request done RC`."""
    if not a:
        return 2
    ans = hold_request(a[0], " ".join(a[1:]))
    print(ans)
    return 0 if ans == "ok" else 1


def cmd_upgrade(a):
    """`gt_integrity.py upgrade <tree> [install.sh arguments]`: the one route with 0.23+ installed (C2). The
    INSTALLED holder verifies the new tree, install.sh bytes included, before running any of it."""
    if not a:
        print("usage: gt_integrity.py upgrade <tree> [install.sh arguments] [--allow-unsigned] [--release-key-fp FP]",
              file=sys.stderr)
        return 2
    return run_holder(a[0], a[1:])


def cmd_hold(a):
    """`gt_integrity.py hold <tree> -- <install.sh arguments>`: the TREE's own holder, for a first install and the
    upgrade from 0.22.1 (design 27 3e: the only anchor is the release-key fingerprint)."""
    if not a:
        return 2
    rest = a[1:]
    if rest[:1] == ["--"]:
        rest = rest[1:]
    return run_holder(a[0], rest)


def cmd_lock_only(a):
    """After a rollback restored the old tree (install.sh's trap): relock and restamp, only if it verifies."""
    home = home_dir()
    v = verify(home)
    if v["trip"]:
        print("not locked: the tree does not verify (%s)" % v["trip"][0])
        return 1
    lock_only(home, lock=GP.enforced("paranoid.os_lock", config(home), P(home)["home"]))
    return 0


def cmd_locked(a):
    return 0 if active() else 1


def main(argv=None):
    a = list(sys.argv[1:] if argv is None else argv)
    if not a:
        print(__doc__.strip().splitlines()[0])
        print("usage: gt_integrity.py status|verify|unlock --for-upgrade|lock|relock|apply|locked|clear"
              "|bash-guard --hook")
        return 2
    cmd, rest = a[0], a[1:]
    table = {"status": cmd_status, "verify": cmd_verify, "unlock": cmd_unlock, "lock": cmd_lock,
             "apply": cmd_lock, "locked": cmd_locked, "clear": cmd_clear,
             "alert": cmd_alert, "restore": cmd_restore, "upgrade": cmd_upgrade, "hold": cmd_hold,
             "hold-request": cmd_hold_request, "lock-only": cmd_lock_only, "holder-live": cmd_holder_live,
             "holder-version": lambda _a: (print(HOLDER_PROTOCOL), 0)[1]}
    if cmd == "bash-guard":
        return bash_guard_main()
    if cmd == "relock":
        return cmd_lock(rest, force_presence=True)
    if cmd in table:
        return table[cmd](rest)
    print("unknown command %r" % cmd, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
