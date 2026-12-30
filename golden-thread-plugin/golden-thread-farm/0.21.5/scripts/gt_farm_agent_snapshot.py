#!/usr/bin/env python3
"""gt_farm_agent_snapshot.py -- the snapshot of a hosted agent run (gt-farm 0.21.5, hosted agent runs phase H1).
Standard library only.

    gt_farm_agent_snapshot.py pack --repo DIR --name NAME     write a tar of DIR's files to ~/.gt-scratch/farm/NAME
                                                              (the session's side); one JSON line

    as a module (the broker's side; the broker calls it, nothing else does):
      pack(repo_dir, name, only=None) -> {"ref", "files", "bytes", "skipped"}
      open_snapshot(ref, *, task, test_command, allow=(), deny=(), engine_host, engine_model, limits=None)
          -> {"run_dir", "workspace", "descriptor", "canonical", "sha256"}; raises Refused
      discard(snapshot)                       remove the run's folder
      descriptor_sha256(descriptor) / canonical(descriptor)
      platform_refusal() -> "" or why a hosted agent run cannot run on this machine

WHY. The broker owns a hosted agent run over BYTES the session handed it; it never opens a path the session chose,
reads no repo, runs no git and emulates no deny list (design hosted-agent-runs section 3). So the session, inside its
own sandbox, packs the files into one tar in ~/.gt-scratch/farm/ (pack: no trust needed, the broker checks it all
again), and the broker opens that tar here.

THE TAR (open_snapshot). REF is one plain file name (gt_farm_broker.PACKET_REF) in ~/.gt-scratch/farm/, opened as
gt_farm_broker.read_packet opens a packet: the folder a real directory of yours with mode 700 (open_dir), the file
opened relative to it without following a link, a regular file of yours with ONE link, at most TAR_MAX bytes. It is
read as an uncompressed tar STREAM (never whole into memory; one file at a time, at most FILE_MAX bytes, is held to
be scanned). Every member must be a plain file or a folder: a link, a hard link, a device, a FIFO, a contiguous or
sparse member (GNU type or pax GNU.sparse headers) is refused. Every name must be relative, of plain segments: an
absolute path, a drive, an empty segment, "." or "..", a backslash or a control character, and ".git" (any case) are
refused, as is a duplicate (compared after Unicode NFC and case folding, since APFS ignores both) and a path under a
file. Total unpacked bytes (UNPACK_MAX), member count (MEMBER_MAX), one file (FILE_MAX), name length and depth are
capped. A refusal names no file content; a content hit names the member path (escaped) unless the path is itself a hit.

THE WORK FOLDER. Unpacked into a NEW folder (mode 700) under work_root(): <the macOS per-user temp folder>/
gt-agent-runs (WORK_ROOT replaces the base for a test), which must lie outside the home folder. Every folder and file
is made relative to a verified directory descriptor, O_EXCL and O_NOFOLLOW: nothing is ever followed. Any refusal
removes the run's folder.

THE DATA LEVELS (gt_farm_levels). A repo holding a path classed L4, L5 or L6 is refused (code `level`) here, before
anything is held for approval; the owner's own code (L3) does not refuse a run (owner 2026-11-29). The names unpacked are
classed by the owner's and the shipped map, and, since the owner's folder rules need the real folder, pack records it
in the tar, as it was given and with links resolved (the pax headers GIVEN_KEY and SOURCE_KEY; never unpacked, never
in the descriptor, never sent), and the same names are classed under both. pack reads no map itself (sandbox mode
keeps the vault from the session). Under a recorded folder a path is only matched by name and looked up (stat), never
opened. A tar naming no folder is refused while the owner has an L4, L5 or L6 rule with a folder in it. A level that cannot be
worked out refuses. The refusal names the path, never the rule: the map is not the session's to read. LIMITS: the
folder is the session's word, like the files it packed; a path rule does not follow a copy or another worktree of a
folder; term rules are not applied to file contents.

THE SCAN. Every file's bytes, every path, the task, the test command and every allow and deny glob go through the
secret scan (gt_farm_send.secret_scanner's detectors, loaded once, plus gt_farm_egress's bearer, credential-assignment
and private-key patterns) and the never-send list (gt_farm_send.never_send_refusal). Every file is private: the scan
has no level tiers, a hit anywhere refuses the run. A scanner that cannot load or fails, or a never-send list that
cannot be read, refuses (fail closed). Refused on any platform but macOS with the seatbelt backend, before anything
is opened (Linux's walled run mounts the whole system read-only and leaves session sockets reachable; Windows has no
wall).

THE DESCRIPTOR. What the owner approves (design section 5): every path with its size, sha256 and exec bit, the
folders, the first-turn messages AFTER the scrub (gt_farm_agent.system_text with the test command, the deny globs and
the allow globs rendered in, then the task; each through gt_farm_egress.scrub_tool_result as a hosted engine's text),
the test command and globs as given (they run here, never leave), the engine's host and model (passed in), and every
cap (the tar's and the run's limits). canonical() is its JSON with sorted keys, no spaces, UTF-8; its sha256 is what an
approval binds. A changed byte, exec bit, message, engine or cap is a new request; a new mtime is not.

Exit codes (pack): 0 written | 2 refused (the reason is printed) | 1 usage.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import gt_farm_env  # noqa: E402 -- standard library only; first, before any other farm module
gt_farm_env.enter(__name__)  # a farm program closes its environment here; imported as a library: no-op
sys.dont_write_bytecode = True

import argparse  # noqa: E402
import fnmatch  # noqa: E402
import hashlib  # noqa: E402
import json  # noqa: E402
import re  # noqa: E402
import secrets  # noqa: E402
import shutil  # noqa: E402
import stat  # noqa: E402
import subprocess  # noqa: E402
import tarfile  # noqa: E402
import tempfile  # noqa: E402
import unicodedata  # noqa: E402

GT_VERSION = "0.21.5"
SCHEMA = "gt-agent-snapshot/1"

TAR_MAX = 64 * 1024 * 1024          # the tar file's bytes
UNPACK_MAX = 48 * 1024 * 1024       # every unpacked file together
MEMBER_MAX = 5000                   # members (files and folders)
FILE_MAX = 4 * 1024 * 1024          # one file
PATH_MAX_CHARS = 512
DEPTH_MAX = 32
TASK_MAX_CHARS = 20000
COMMAND_MAX_CHARS = 2000
GLOB_MAX = 64
GLOB_MAX_CHARS = 256
CHUNK = 64 * 1024
SOURCE_KEY = "GT.source"            # the tar's global pax headers, read for the levels only: the folder pack packed,
GIVEN_KEY = "GT.source-given"       # links resolved, and as it was named to pack
SOURCE_MAX_CHARS = 4096
RUNS = "gt-agent-runs"
WORK_ROOT = None                    # None: the macOS per-user temp folder; a test patches it
_CS_DARWIN_USER_TEMP_DIR = 65537    # confstr name (Python's table does not list it)

_HOST = re.compile(r"\A[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?\Z")
_MODEL = re.compile(r"\A[\x21-\x7e]{1,200}\Z")
_CTRL = re.compile(r"[\x00-\x1f\x7f]")
_TASK_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


class Refused(Exception):
    """The snapshot may not be used. `code`: bad_request, no_packet, broker_unsafe_dir, too_large, bad_member,
    secret, never_send, no_scan, scrub, platform, level. `message` is plain and names no file content; a content hit names
    the member path (escaped) unless the path is itself a hit."""

    def __init__(self, code, message):
        super().__init__("%s: %s" % (code, message))
        self.code = code
        self.message = message


class _TooBig(Exception):
    pass


def _B():
    import gt_farm_broker as B
    return B


def _FS():
    import gt_farm_send as FS
    return FS


def _EG():
    import gt_farm_egress as EG
    return EG


def _A():
    import gt_farm_agent as A
    return A


def _R():
    import gt_farm_render as R
    return R


def _W():
    import gt_farm_workspace as W
    return W


def _inside(p, root):
    p, root = os.path.realpath(str(p)), os.path.realpath(str(root))
    return p == root or p.startswith(root.rstrip(os.sep) + os.sep)


# ---- the platform ------------------------------------------------------------------------------------------------

def _platform():
    """sys.platform (a test patches it)."""
    return sys.platform


def _backend():
    """-> the sandbox launcher's first usable backend, or "" (a test patches it)."""
    try:
        launch = _W()._launcher()
        return str(launch.available_backends()[0]) if launch is not None else ""
    except Exception:                                        # noqa: BLE001 -- no launcher: no backend
        return ""


def platform_refusal():
    """-> "" on macOS with the seatbelt backend, else why a hosted agent run is refused here (design section 8)."""
    if _platform() != "darwin":
        return "hosted agent runs need macOS with the seatbelt sandbox; this machine is %s" % _platform()
    if _backend() != "seatbelt":
        return "hosted agent runs need the seatbelt sandbox backend, which is not usable here"
    return ""


# ---- the work folder ---------------------------------------------------------------------------------------------

def _base_root():
    if WORK_ROOT:
        return str(WORK_ROOT)
    try:
        base = os.confstr(_CS_DARWIN_USER_TEMP_DIR)
    except (ValueError, OSError, AttributeError):
        base = None
    if not base:
        raise Refused("broker_unsafe_dir", "the per-user temp folder could not be found")
    return base


def work_root():
    """-> the folder every run's folder is made in: <base>/gt-agent-runs, a real directory of yours with mode 700,
    outside the home folder. Raises Refused."""
    root = os.path.join(os.path.realpath(_base_root()), RUNS)
    if _inside(root, os.path.expanduser("~")):
        raise Refused("broker_unsafe_dir", "the work folder must lie outside the home folder")
    B = _B()
    try:
        fd = B.open_dir(root, create=True)
    except B.BrokerError:
        raise Refused("broker_unsafe_dir", "the work folder must be a real directory of yours with mode 700")
    except OSError:
        raise Refused("broker_unsafe_dir", "the work folder could not be made")
    os.close(fd)
    return root


def _open_subdir(parent_fd, name, create):
    """-> an fd on folder `name` inside parent_fd: made 700 when `create` and missing, never followed, ours."""
    if create:
        try:
            os.mkdir(name, 0o700, dir_fd=parent_fd)
        except FileExistsError:
            pass
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC | getattr(os, "O_BINARY", 0),
                 dir_fd=parent_fd)
    st = os.fstat(fd)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != _B().my_uid():
        os.close(fd)
        raise Refused("broker_unsafe_dir", "a work folder is not a directory of yours")
    return fd


def discard(snapshot):
    """Remove a run's folder (nothing sandboxed has run in it in H1). Never raises."""
    d = (snapshot or {}).get("run_dir") if isinstance(snapshot, dict) else snapshot
    if d:
        shutil.rmtree(str(d), ignore_errors=True)


# ---- member names --------------------------------------------------------------------------------------------------

def _segments(name):
    """-> the plain segments of a member name, or raise Refused (bad_member)."""
    bad = Refused("bad_member", "the snapshot holds a member whose name is not a plain relative path")
    if not isinstance(name, str) or not name or len(name) > PATH_MAX_CHARS:
        raise bad
    if "\\" in name or _CTRL.search(name) or name.startswith("/") or re.match(r"\A[A-Za-z]:", name):
        raise bad
    segs = name.split("/")
    if len(segs) > DEPTH_MAX or any(s in ("", ".", "..") for s in segs):
        raise bad
    if any(unicodedata.normalize("NFC", s).casefold() == ".git" for s in segs):
        raise bad
    return segs


def _key(segs):
    return tuple(unicodedata.normalize("NFC", s).casefold() for s in segs)


# ---- the scan ------------------------------------------------------------------------------------------------------

def _vault():
    try:
        return _FS().LV.configured_vault()
    except Exception:                                        # noqa: BLE001 -- no vault configured is a state
        return None


class _Scan(object):
    """The secret scan and the never-send list, loaded once for one snapshot. Any failure refuses (fail closed)."""

    def __init__(self):
        FS, EG = _FS(), _EG()
        try:
            found, _why = FS.secret_scanner(_vault())
        except Exception:                                    # noqa: BLE001
            found = None
        if not found:
            raise Refused("no_scan", "the secret scanner could not be loaded, so nothing can be checked")
        self.gs, self.rules = found
        self.extra = tuple(rx for _n, rx in EG._EXTRA_SECRET_RES) + (EG._PEM_BEGIN,)
        self.never = FS.never_send_refusal

    def check(self, label, text):
        try:
            # a line the owner accepted in the signed record (gt_farm_levels.accepted_filter) is no hit, for the
            # extra patterns too: the owner saw and accepted that whole line. A record that does not hold raises.
            # Both passes split lines the way scan_text does (splitlines), so a CRLF file numbers alike.
            found = self.gs.scan_text(text, self.rules)
            left = _FS().LV.accepted_filter(found, text, self.gs)
            ok = {n for n, _r in found} - {n for n, _r in left}
            hit = bool(left) or any(rx.search(ln) for i, ln in enumerate(text.splitlines(), 1) if i not in ok
                                    for rx in self.extra)
        except Exception:                                    # noqa: BLE001 -- a scan that fails is no scan
            raise Refused("no_scan", "the secret scan of %s failed, so nothing can be checked" % label)
        if hit:
            raise Refused("secret", "credential-shaped text in %s: the run is refused" % label)
        try:
            why = self.never(text)
        except Exception:                                    # noqa: BLE001
            why = "the never-send list could not be checked"
        if why:
            raise Refused("never_send", "%s holds a word on the never-send list, or the list cannot be read" % label)


# ---- the data levels ---------------------------------------------------------------------------------------------

def _code_level(roots, rels, m, vault):
    """-> "L3" when a folder of `roots`, or a path under one that `rels` (relative, / separated) names or implies, is
    classed L3 (the owner's own code) by the level map `m`, else "L2": a run sends private code."""
    LV = _FS().LV
    names = {""}
    for rel in rels:
        segs = rel.split("/")
        names.update("/".join(segs[:i]) for i in range(1, len(segs) + 1))
    for root in dict.fromkeys(roots):
        for rel in sorted(names):
            if LV.level_of_path(os.path.join(root, *rel.split("/")) if rel else root, vault, m)[0] == "L3":
                return "L3"
    return "L2"


def run_level(ref):
    """-> the data level of the snapshot `ref`, read BEFORE an engine is picked: "L3" when a path of it, or one under a
    folder it says it was packed from, is the owner's own code (_code_level), else "L2"; also "L2" when it cannot be
    read (open_snapshot then says why). Names and the tar's headers only; nothing is unpacked or written. ADVISORY: DART
    picks with it. What a run may send is judged on the `level` of the snapshot open_snapshot made."""
    try:
        fd = _open_tar(ref)
        try:
            names = []
            with tarfile.open(fileobj=_Capped(fd, TAR_MAX), mode="r|") as tf:
                for member in tf:
                    if len(names) >= MEMBER_MAX:
                        break
                    names.append("/".join(_segments(member.name)))
                headers = dict(tf.pax_headers or {})
        finally:
            os.close(fd)
        sources = [headers[k] for k in (SOURCE_KEY, GIVEN_KEY)
                   if isinstance(headers.get(k), str) and len(headers[k]) <= SOURCE_MAX_CHARS and
                   os.path.isabs(headers[k]) and not _CTRL.search(headers[k])]
        LV = _FS().LV
        vault = LV.configured_vault()
        here = os.path.join(work_root(), "level-only", "work")           # where it would be unpacked; not made
        return _code_level([here] + sources, names, LV.load_map(vault, reviewed=False), vault)
    except Exception:                                        # noqa: BLE001 -- open_snapshot refuses with the reason
        return "L2"


def _levels(workspace, rels, headers):
    """Refuse (code `level`) when a path of the snapshot is L4 or higher, under the work folder or under a folder the tar says it
    was packed from, or when that cannot be worked out. -> "L3" or "L2" (_code_level). See THE DATA LEVELS."""
    try:
        sources = [headers[k] for k in (SOURCE_KEY, GIVEN_KEY) if headers.get(k) is not None]
        if not all(isinstance(x, str) and len(x) <= SOURCE_MAX_CHARS and os.path.isabs(x) and not _CTRL.search(x)
                   for x in sources):
            raise Refused("level", "refused: the snapshot's source folder is not an absolute path")
        LV, A = _FS().LV, _A()
        vault = LV.configured_vault()
        m = LV.load_map(vault, reviewed=False)               # only a raise matters: no corpus is read
        if m.get("broken"):
            raise Refused("level", "refused: a level map is missing or broken, so nothing is sent")
        if headers.get(SOURCE_KEY) is None and any(r["level"] in LV.AGENT_RUN_NEVER and "/" in r["glob"] for r in m["vault_paths"]):
            raise Refused("level", "refused: the snapshot names no source folder, so your L4, L5 and L6 folder rules cannot be "
                                   "applied; pack it with gt_farm_agent_snapshot.py pack")
        for root in dict.fromkeys([workspace] + sources):
            hit = A.repo_first_blocked(root, rels, m, vault)
            if hit:
                raise Refused("level", "refused: a path of the repo is %s (%s), which never goes to a hosted engine: %s"
                              % (LV.label(hit[1]), LV.set_by(hit[1], [hit[2]]), _R().name(hit[0])))
        return _code_level([workspace] + sources, rels, m, vault)
    except Refused:
        raise
    except Exception as e:                                   # noqa: BLE001 -- fail closed
        raise Refused("level", "the data level of the repo's paths could not be worked out (%s), so the run is "
                               "refused" % type(e).__name__)


# ---- inputs --------------------------------------------------------------------------------------------------------

def _inputs(task, test_command, allow, deny, engine_host, engine_model, limits):
    def bad(what):
        return Refused("bad_request", what)
    if not isinstance(task, str) or not task.strip() or len(task) > TASK_MAX_CHARS or _TASK_CTRL.search(task):
        raise bad("the task is 1-%d characters of text" % TASK_MAX_CHARS)
    if not isinstance(test_command, str) or not test_command.strip() or len(test_command) > COMMAND_MAX_CHARS \
            or _CTRL.search(test_command):
        raise bad("the test command is one line of 1-%d characters" % COMMAND_MAX_CHARS)
    globs = []
    for g in (allow, deny):
        if not isinstance(g, (list, tuple)) or len(g) > GLOB_MAX or not all(
                isinstance(x, str) and x.strip() and len(x) <= GLOB_MAX_CHARS and not _CTRL.search(x) for x in g):
            raise bad("allow and deny are lists of at most %d globs" % GLOB_MAX)
        globs.append([str(x) for x in g])
    if not isinstance(engine_host, str) or not _HOST.match(engine_host):
        raise bad("the engine host is a host name")
    if not isinstance(engine_model, str) or not _MODEL.match(engine_model):
        raise bad("the engine model is 1-200 printable characters")
    A = _A()
    if limits is not None and not isinstance(limits, dict):
        raise bad("limits is a mapping of the run's known caps")
    lim = {}
    for k, v in (limits or {}).items():
        number = isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) != float("inf") \
            and v >= 0
        if k not in A.DEFAULT_LIMITS or not (v is None or number):
            raise bad("limits name only the run's known caps, as numbers")
        lim[k] = v
    return globs[0], globs[1], A._limits(lim)


# ---- the client side ---------------------------------------------------------------------------------------------

def _git_listed(src):
    """-> what git would keep of folder `src`, as paths relative to it: tracked files plus new files it does not
    ignore, less every tracked file that matches git's ignore rules (one added with `git add -f`, or tracked before
    the rule was written): what git ignores stays home (finding F10). None when `src` is in no git work tree. A git
    folder git cannot list is refused, never walked: the walk would send what git ignores."""
    here = src
    while not os.path.lexists(os.path.join(here, ".git")):
        if os.path.dirname(here) == here:
            return None
        here = os.path.dirname(here)
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.path.expanduser("~"),
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
    env.update(gt_farm_env.git_ignore_env())
    base = ["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=" + os.devnull, "ls-files", "-z"]

    def listing(*flags):
        try:
            p = subprocess.run(base + list(flags) + ["--exclude-standard", "--", "."], cwd=src, env=env,
                               capture_output=True, timeout=120)
        except (OSError, subprocess.TimeoutExpired):
            p = None
        if p is None or p.returncode:
            raise Refused("bad_request", "refused: the folder is in a git work tree and git could not list its files")
        return {os.fsdecode(x) for x in p.stdout.split(b"\0") if x}

    kept = listing("--cached", "--others")
    ignored = listing("--cached", "--ignored")               # tracked, yet matched by an ignore rule
    return sorted(kept - ignored)


def _tree_files(src, skip_dirs, skip_files, skipped):
    """-> yields (full path, relative path) of every file pack takes; what it leaves out goes to `skipped`. In a git
    work tree the candidates are git's list, elsewhere a walk; the skip rules are the same."""
    def left_out(full, n):
        return os.path.islink(full) or not os.path.isfile(full) or any(fnmatch.fnmatch(n, p) for p in skip_files)

    listed = _git_listed(src)
    if listed is not None:
        for rel in listed:
            full, segs = os.path.join(src, *rel.split("/")), rel.split("/")
            parents = [os.path.join(src, *segs[:i]) for i in range(1, len(segs))]
            if any(d in skip_dirs or d.casefold() == ".git" for d in segs[:-1]) \
                    or any(os.path.islink(d) for d in parents) or left_out(full, segs[-1]):
                skipped.append(rel)
            else:
                yield full, rel
        return
    for dirpath, dirs, names in os.walk(src, followlinks=False):
        keep = []
        for d in sorted(dirs):
            full = os.path.join(dirpath, d)
            rel = os.path.relpath(full, src).replace(os.sep, "/")
            if os.path.islink(full) or d in skip_dirs or d.casefold() == ".git":
                skipped.append(rel + "/")
            else:
                keep.append(d)
        dirs[:] = keep
        for n in sorted(names):
            full = os.path.join(dirpath, n)
            rel = os.path.relpath(full, src).replace(os.sep, "/")
            if left_out(full, n):
                skipped.append(rel)
            else:
                yield full, rel


def _is_our_tar(fd, uid):
    """fd is any open read-only fd; True only if it is a regular file of ours, mode 0o600, one link, and the
    tar's first member is as _add() writes it. Closes fd."""
    st = os.fstat(fd)
    if not (stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_uid == uid
            and stat.S_IMODE(st.st_mode) == 0o600):
        os.close(fd)
        return False
    fh = os.fdopen(fd, "rb")
    try:
        with tarfile.open(fileobj=fh, mode="r|") as tf:
            for first in tf:
                return (first.isreg() and first.mtime == 0 and first.uid == 0 and first.gid == 0
                        and first.uname == "" and first.gname == ""
                        and first.mode in (0o644, 0o755))
        return False
    except (OSError, EOFError, ValueError, tarfile.TarError):
        return False
    finally:
        try:
            fh.close()
        except OSError:
            pass


def _clear_old_pack(name):
    """Remove the tar of `name` an earlier pack left in the scratch folder, but only a file pack itself would
    have written there; a refusal later in pack then leaves nothing stale to pick up."""
    B = _B()
    if not hasattr(os, "O_DIRECTORY"):
        return
    try:
        dirfd = B.open_dir(B.packet_dir(), create=False)
    except (B.BrokerError, OSError):
        return
    try:
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC |
                         getattr(os, "O_BINARY", 0), dir_fd=dirfd)
        except OSError:
            return
        ours = _is_our_tar(fd, B.my_uid())
        if not ours:
            return
        try:
            os.unlink(name, dir_fd=dirfd)
        except OSError:
            raise Refused("bad_request", "an earlier tar of that name could not be removed")
    finally:
        os.close(dirfd)


def pack(repo_dir, name, only=None):
    """The session's side: write a tar of `repo_dir`'s files (the workspace copy's rules: no links, no .git, no
    secret-shaped files, no caches; a tree that is or holds ~/.claude or the vault is refused) to
    ~/.gt-scratch/farm/<name>, mode 600, replacing one of that name; a tar of that name that an earlier run
    left there is removed first, but only a file pack itself would have written. In a git work tree only tracked
    and new unignored files go: what git ignores stays home. When `only` is given, it is a non-empty list or tuple
    of unique relative file paths (plain `/`-separated segments); only those files (still subject to every skip and
    ignore rule, matched by exact string) are packed, and any unlisted or missing/skipped path is refused.
    -> {ref, files, bytes, skipped}. Raises Refused."""
    B, W = _B(), _W()
    if not (isinstance(name, str) and B.PACKET_REF.match(name)):
        raise Refused("bad_request", "the name is one plain file name (letters, digits, . _ -)")
    _clear_old_pack(name)
    wanted = None
    if only is not None:
        if not isinstance(only, (list, tuple)) or not only or not all(isinstance(p, str) for p in only):
            raise Refused("bad_request", "only must be a non-empty list or tuple of relative file paths")
        wanted = set()
        for p in only:
            _segments(p)
            if p in wanted:
                raise Refused("bad_request", "only must not repeat a path")
            wanted.add(p)
    src = os.path.realpath(str(repo_dir))
    given = os.path.abspath(os.path.expanduser(str(repo_dir)))
    why = W._tree_refusal(src)
    if why:
        raise Refused("bad_request", "refused: %s" % why)
    skip_dirs, skip_files = W._skip_sets()
    files, skipped, total, found = [], [], 0, set()
    for full, rel in _tree_files(src, skip_dirs, skip_files, skipped):
        if wanted is not None and rel not in wanted:
            continue
        size = os.path.getsize(full)
        total += size
        if size > FILE_MAX or total > UNPACK_MAX or len(files) + 1 > MEMBER_MAX:
            raise Refused("too_large", "the tree is over the snapshot's caps (%d files, %d bytes, %d per file)"
                          % (MEMBER_MAX, UNPACK_MAX, FILE_MAX))
        files.append((full, rel))
        if wanted is not None:
            found.add(rel)
    if wanted is not None and found != wanted:
        raise Refused("bad_request", "refused: a listed file is missing, skipped, ignored, or not a plain file")
    if not files:
        raise Refused("bad_request", "refused: nothing to pack (the folder is empty, or git ignores everything in it)")
    dirfd = B.open_dir(B.packet_dir(), create=True)
    tmp = "%s%s-%s" % (B.TMP_PREFIX, name, secrets.token_hex(4))
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC |
                     getattr(os, "O_BINARY", 0), 0o600, dir_fd=dirfd)
        try:
            with os.fdopen(fd, "wb") as fh:
                with tarfile.open(fileobj=fh, mode="w|", format=tarfile.PAX_FORMAT,
                                  pax_headers={SOURCE_KEY: src, GIVEN_KEY: given}) as tf:
                    for full, rel in files:
                        _add(tf, full, rel)
            if os.stat(tmp, dir_fd=dirfd, follow_symlinks=False).st_size > TAR_MAX:
                raise Refused("too_large", "the tar is over %d bytes" % TAR_MAX)
            os.replace(tmp, name, src_dir_fd=dirfd, dst_dir_fd=dirfd)
        except BaseException:
            try:
                os.unlink(tmp, dir_fd=dirfd)
            except OSError:
                pass
            raise
    finally:
        os.close(dirfd)
    return {"ref": name, "files": len(files), "bytes": total, "skipped": skipped}


def _add(tf, full, rel):
    fd = os.open(full, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | getattr(os, "O_BINARY", 0))
    with os.fdopen(fd, "rb") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise Refused("bad_request", "a file of the tree changed while it was packed")
        ti = tarfile.TarInfo(rel)
        ti.size = st.st_size
        ti.mode = 0o755 if st.st_mode & 0o111 else 0o644
        ti.mtime, ti.uid, ti.gid, ti.uname, ti.gname = 0, 0, 0, "", ""
        tf.addfile(ti, fh)


# ---- the broker side ---------------------------------------------------------------------------------------------

class _Capped(object):
    """A read-only stream over an fd that raises _TooBig past `cap` bytes."""

    def __init__(self, fd, cap):
        self.fd, self.cap, self.n = fd, cap, 0

    def read(self, size=-1):
        if size is None or size < 0:
            size = CHUNK
        data = os.read(self.fd, max(0, min(size, self.cap + 1 - self.n)) or 1)
        self.n += len(data)
        if self.n > self.cap:
            raise _TooBig()
        return data


def _open_tar(ref):
    """-> an fd on ~/.gt-scratch/farm/<ref>, checked as gt_farm_broker.read_packet checks a packet. Raises Refused."""
    B = _B()
    if not (isinstance(ref, str) and B.PACKET_REF.match(ref)):
        raise Refused("bad_request", "ref is one plain file name in ~/.gt-scratch/farm/ (letters, digits, . _ -)")
    try:
        dirfd = B.open_dir(B.packet_dir(), create=False)
    except B.BrokerError as e:
        if e.code == "broker_unavailable":
            raise Refused("no_packet", "~/.gt-scratch/farm/ does not exist")
        raise Refused("broker_unsafe_dir", "~/.gt-scratch/farm/ must be a real directory of yours with mode 700")
    try:
        try:
            fd = os.open(ref, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | getattr(os, "O_BINARY", 0) |
                         getattr(os, "O_NONBLOCK", 0), dir_fd=dirfd)
        except FileNotFoundError:
            raise Refused("no_packet", "no snapshot of that name in ~/.gt-scratch/farm/")
        except OSError:
            raise Refused("bad_request", "the snapshot is a link or cannot be opened (links are never followed)")
    finally:
        os.close(dirfd)
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or st.st_uid != B.my_uid() or st.st_nlink != 1:
        os.close(fd)
        raise Refused("bad_request", "the snapshot must be a regular file of yours with one link")
    if st.st_size > TAR_MAX:
        os.close(fd)
        raise Refused("too_large", "the snapshot is over %d bytes" % TAR_MAX)
    return fd


def _member_kind(m):
    """-> "file" or "dir", or raise Refused for anything else (links, devices, FIFOs, contiguous, sparse)."""
    sparse = getattr(m, "sparse", None) is not None or any(
        str(k).startswith("GNU.sparse") for k in (getattr(m, "pax_headers", None) or {}))
    if sparse or m.type == tarfile.GNUTYPE_SPARSE:
        raise Refused("bad_member", "the snapshot holds a sparse member")
    if m.type in (tarfile.REGTYPE, tarfile.AREGTYPE):
        return "file"
    if m.type == tarfile.DIRTYPE:
        return "dir"
    if m.issym() or m.islnk():
        raise Refused("bad_member", "the snapshot holds a link or a hard link")
    raise Refused("bad_member", "the snapshot holds something that is not a plain file or folder")


def _unpack(fd, ws_fd, scan):
    """Stream the tar from `fd` into the folder `ws_fd`, scanning each file. -> (files, dirs, the tar's global pax
    headers)."""
    kinds = {}                       # key -> "file" | "dir" (a folder a member path implies counts too)
    named = set()                    # keys a member named itself
    spelled = {}                     # key of a folder -> the one spelling it may have, implied ones included
    files, total, count = [], 0, 0
    skip_dirs, skip_files = _W()._skip_sets()
    try:
        tf = tarfile.open(fileobj=_Capped(fd, TAR_MAX), mode="r|")
    except _TooBig:
        raise Refused("too_large", "the snapshot is over %d bytes" % TAR_MAX)
    except (tarfile.TarError, EOFError, OSError, ValueError, UnicodeError):
        raise Refused("bad_request", "the snapshot is not an uncompressed tar")
    with tf:
        while True:
            try:
                m = tf.next()
            except _TooBig:
                raise Refused("too_large", "the snapshot is over %d bytes" % TAR_MAX)
            except (tarfile.TarError, EOFError, OSError, ValueError, UnicodeError):
                raise Refused("bad_request", "the snapshot is not a readable tar")
            if m is None:
                break
            count += 1
            if count > MEMBER_MAX:
                raise Refused("too_large", "the snapshot has over %d members" % MEMBER_MAX)
            kind = _member_kind(m)
            segs = _segments(m.name)
            key = _key(segs)
            folders = segs if kind == "dir" else segs[:-1]       # what the run's copy drops, pack never sends
            if any(d in skip_dirs for d in folders) or \
                    (kind == "file" and any(fnmatch.fnmatch(segs[-1], p) for p in skip_files)):
                raise Refused("bad_member", "the snapshot holds a file or folder the run's copy leaves out")
            if key in named or kinds.get(key, kind) != kind or \
                    any(kinds.get(key[:i]) == "file" for i in range(1, len(key))):
                raise Refused("bad_member", "the snapshot holds a duplicate name or a path under a file")
            for i in range(1, len(key) + (1 if kind == "dir" else 0)):
                kinds.setdefault(key[:i], "dir")
                folder = "/".join(segs[:i])
                if spelled.setdefault(key[:i], folder) != folder:     # A/x and a/y: one folder or two, by filesystem
                    raise Refused("bad_member", "the snapshot spells one folder two ways")
            kinds[key] = kind
            named.add(key)
            path = "/".join(segs)
            if kind == "dir":
                _make_dirs(ws_fd, segs).close()
                continue
            if m.size > FILE_MAX:
                raise Refused("too_large", "a file of the snapshot is over %d bytes" % FILE_MAX)
            total += m.size
            if total > UNPACK_MAX:
                raise Refused("too_large", "the snapshot unpacks to over %d bytes" % UNPACK_MAX)
            try:
                data = _write_member(tf, m, ws_fd, segs)
            except _TooBig:
                raise Refused("too_large", "the snapshot is over %d bytes" % TAR_MAX)
            except (tarfile.TarError, EOFError):
                raise Refused("bad_request", "the snapshot is not a readable tar")
            try:
                scan.check("a file of the snapshot", data.decode("utf-8", "replace"))
            except Refused as e:
                try:
                    scan.check("a path of the snapshot", path)
                except Refused:
                    raise e
                raise Refused(e.code, "%s (the file: %s)" % (e.message, _R().name(path)))
            files.append({"path": path, "size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                          "exec": bool(m.mode & 0o111)})
    dirs = list(spelled.values())     # every folder of the workspace, as the descriptor promises
    paths = "\n".join([f["path"] for f in files] + dirs)
    if paths:
        scan.check("a path of the snapshot", paths)
    files.sort(key=lambda f: f["path"])
    return files, sorted(dirs), dict(tf.pax_headers or {})


class _Fd(object):
    def __init__(self, fd):
        self.fd = fd

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


def _make_dirs(root_fd, segs):
    """-> _Fd on the folder root/segs[0]/.../segs[-1], each made 700 when missing, none followed."""
    cur = os.dup(root_fd)
    try:
        for s in segs:
            nxt = _open_subdir(cur, s, create=True)
            os.close(cur)
            cur = nxt
    except OSError:
        os.close(cur)
        raise Refused("bad_member", "a folder of the snapshot could not be made")
    except Refused:
        os.close(cur)
        raise
    return _Fd(cur)


def _write_member(tf, m, ws_fd, segs):
    """Write one regular member as a NEW file (O_EXCL, never followed) inside its folder. -> its bytes."""
    parent = _make_dirs(ws_fd, segs[:-1])
    try:
        try:
            out = os.open(segs[-1], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC |
                          getattr(os, "O_BINARY", 0), 0o700 if m.mode & 0o111 else 0o600, dir_fd=parent.fd)
        except OSError:
            raise Refused("bad_member", "a file of the snapshot could not be made")
        if hasattr(os, "fchmod"):     # the umask must not drop what the descriptor says
            os.fchmod(out, 0o700 if m.mode & 0o111 else 0o600)
    finally:
        parent.close()
    src = tf.extractfile(m)
    buf = bytearray()
    try:
        while True:
            chunk = src.read(CHUNK)
            if not chunk:
                break
            buf += chunk
            if len(buf) > FILE_MAX:
                raise Refused("too_large", "a file of the snapshot is over %d bytes" % FILE_MAX)
            view = memoryview(chunk)
            while view:
                n = os.write(out, view)
                view = view[n:]
    finally:
        os.close(out)
    if len(buf) != m.size:
        raise Refused("bad_request", "the snapshot is truncated")
    return bytes(buf)


def _scrub(text, workspace):
    """A first-turn text as a hosted engine sees it (gt_farm_egress.scrub_tool_result). A scrub that withholds
    anything or cannot run refuses: no placeholder for a withheld line is ever shown or sent."""
    EG = _EG()
    try:
        clean, _notes = EG.scrub_tool_result(text, {"name": "hosted-agent", "local": False}, workspace)
    except Exception:                                        # noqa: BLE001
        raise Refused("scrub", "the scrub could not run")
    if EG.WITHHELD in clean or EG.WITHHELD_ALL in clean:
        raise Refused("scrub", "the scrub withheld text from the first turn")
    return clean


def canonical(descriptor):
    """-> the descriptor's canonical bytes: JSON, sorted keys, no spaces, UTF-8, no NaN."""
    return json.dumps(descriptor, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def descriptor_sha256(descriptor):
    return hashlib.sha256(canonical(descriptor)).hexdigest()


def open_snapshot(ref, *, task, test_command, allow=(), deny=(), engine_host, engine_model, limits=None):
    """The broker's side: open ~/.gt-scratch/farm/<ref>, unpack it into a new run folder outside the home folder,
    scan it and build the descriptor (see the module docstring). -> {run_dir, workspace, descriptor, canonical,
    sha256, level: "L3" for a repo holding the owner's own code, else "L2"}. Raises Refused; a refusal leaves no run folder."""
    why = platform_refusal()
    if why:
        raise Refused("platform", why)
    allow, deny, lim = _inputs(task, test_command, allow, deny, engine_host, engine_model, limits)
    scan = _Scan()
    for label, text in (("the task", task), ("the test command", test_command),
                        ("the allow globs", "\n".join(allow)), ("the deny globs", "\n".join(deny))):
        if text:
            scan.check(label, text)
    root = work_root()
    fd = _open_tar(ref)
    run_dir = None
    try:
        run_dir = tempfile.mkdtemp(prefix="run-", dir=root)
        root_fd = os.open(run_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC |
                          getattr(os, "O_BINARY", 0))
        try:
            st = os.fstat(root_fd)
            if not stat.S_ISDIR(st.st_mode) or st.st_uid != _B().my_uid() or st.st_mode & 0o077:
                raise Refused("broker_unsafe_dir", "the run folder is not a private directory of yours")
            ws = _Fd(_open_subdir(root_fd, "work", create=True))
            try:
                files, dirs, headers = _unpack(fd, ws.fd, scan)
            finally:
                ws.close()
        finally:
            os.close(root_fd)
        workspace = os.path.join(os.path.realpath(run_dir), "work")
        level = _levels(workspace, [f["path"] for f in files] + dirs, headers)
        A = _A()
        messages = [{"role": "system", "content": _scrub(A.system_text(test_command, deny, allow=allow), workspace)},
                    {"role": "user", "content": _scrub(task, workspace)}]
        descriptor = {
            "schema": SCHEMA,
            "files": files,
            "dirs": dirs,
            "totals": {"files": len(files), "bytes": sum(f["size"] for f in files)},
            "messages": messages,
            "run": {"test_command": test_command, "allow": allow, "deny": deny},
            "engine": {"host": engine_host, "model": engine_model},
            "caps": {"tar_bytes": TAR_MAX, "unpacked_bytes": UNPACK_MAX, "members": MEMBER_MAX,
                     "file_bytes": FILE_MAX, "limits": lim},
        }
        data = canonical(descriptor)
        return {"run_dir": os.path.realpath(run_dir), "workspace": workspace, "descriptor": descriptor,
                "canonical": data, "sha256": hashlib.sha256(data).hexdigest(), "level": level}
    except BaseException:
        if run_dir:
            discard(run_dir)
        raise
    finally:
        os.close(fd)


# ---- CLI -----------------------------------------------------------------------------------------------------------

def main(argv=None):
    ap = argparse.ArgumentParser(prog="gt_farm_agent_snapshot.py", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("pack", help="write a tar of a repo folder's files to ~/.gt-scratch/farm/NAME")
    p.add_argument("--repo", required=True)
    p.add_argument("--name", required=True)
    a = ap.parse_args(argv)
    if a.cmd != "pack":
        ap.print_help()
        return 1
    try:
        out = pack(a.repo, a.name)
    except Refused as e:
        print(json.dumps({"ok": False, "code": e.code, "message": e.message}))
        return 2
    out["ok"] = True
    out["skipped"] = len(out["skipped"])
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
