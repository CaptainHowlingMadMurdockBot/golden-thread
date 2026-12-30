#!/usr/bin/env python3
"""gt_confined.py -- the door for code the owner did not type (D7, 0.23.0): confined runs on the OS sandbox, no Docker.

    select(purpose=None)                       -> {"backend", "ready", "why", "pause"}
    run(cwd_tree, command, *, shell=True, timeout, writable_tree=True, reads=(), env=None, max_out=...) -> Result
    run_test_file(tree, rel, *, timeout)       -> Result + {"tests": {test_id: outcome}, "count", "failed"}
    run_named_test(tree, rel, name, *, timeout) -> Result + {"verdict"}
    strays()                                   -> [{"pid", "box", "age_s", "comm"}]   (read-only; macOS; [] elsewhere)
    Result = {"status": "ran"|"fail"|"infra", "backend", "rc", "out", "err", "timed_out", "truncated", "why", "where",
              "strays", "box", "protocol", "pause"}

`ran` means the command ran to an end gt can vouch for (its rc is the command's); `fail` is an outcome attributable to
the code under test (it killed or outran its supervisor, left processes, broke the protocol, filled the disk); `infra`
is a cause the host can name (no backend, nested sandbox, a fence that did not hold, a pause) and is never a strike.

THIS IS NOT THE ONLY DOOR. It is the door for code the owner did not type. gt_sandbox_launch also has direct callers
(gt_island_scan, gt_worker's sandbox probe, gt_disposable, gt_review_loop's remove_walled, the doctor's probes,
review_gates._walled, the farm workspace until build 1b): they get the plain launcher profile ((target self) signals, no
box label, no stray scan). tests/test_gt_confined_callers.py pins each of them to that profile.

HOW A macOS RUN WORKS (design v5 + the 1a changes C1-C8):
  * A box: a fresh folder under a temp root that is never under a home (box/home is the run's HOME). The box's TAG is a
    real empty file the host creates in a host-only folder, TAGDIR = ~/.claude/golden-thread/state/confined/tags/,
    beside TAGDIR/ctl. The profile denies TAGDIR to every box (read and write) and then allows exactly one file, the
    box's own tag. `sandbox_check(pid, "file-read-data", tag)` == 0 with ctl denied is the box's label. Box ids are
    never reused; a tag lives until its box is swept; a known box whose tag is missing is recreated and reported as
    UNKNOWN (a pause, never "no strays").
  * An absolute RLIMIT_NPROC (soft = hard), nproc_cap(), set by the launcher's preexec on sandbox-exec; a limit that
    cannot be set fails the launch.
  * The supervisor (gt_confined_runner.py, passed with -c) proves it is in its own box (the fence: ppid, host EPERM,
    sandboxed, own tag allowed, ctl denied, the NPROC cap), writes START, runs the child, writes END, then -- fenced
    again -- loops __kill(-1, SIGKILL, 0) until ESRCH (CLEAN) or 2 s (DIRTY). Lines go on a pipe only it holds.
  * The host classifies the lines (table in classify()), then scans: the user's live processes listed with sysctl
    KERN_PROC_RUID and KERN_PROC_UID, newest first, each checked at once, 20 passes over 1 s; a pid labelled in ANY pass
    is a stray. The scan is the backstop; CLEAN is the proof.
  * MEASURED 2026-11-22 (build 1a): a same-user ZOMBIE anywhere (XNU counts zombies as found and skips the MAC check for
    them) keeps __kill(-1) from ever returning ESRCH. A box can always SIGKILL its own (same-sandbox) children, so a
    DIRTY cleanup whose backstop scan finds no live box process means the obstruction is a same-user process or zombie
    OUTSIDE the box, which the box cannot have made. Such a run is INFRA ("reap unconfirmed"), not ran and not fail: the
    box cannot use it to dodge a fail (a live box stray is caught by the scan -> fail), and a legitimate item is never
    struck for someone else's zombie. The verdict uses only this run's own evidence (DIRTY + an empty scan); it never
    takes a second, later look at the zombie, so it cannot flip to fail because an unrelated zombie was reaped mid-check
    (build 1b F2 fix).
  * gt kills nothing it found by scanning. The owner ends strays (`gt_confined.py strays` lists them), logs out or
    reboots. Above STRAY_CEILING live strays, below the disk floor, or with an unknown tag, select() says
    pause=True: the loop stops taking items and resumes by itself.
Linux (bwrap, pid-namespace teardown) is written to the design and UNVERIFIED (no Linux VM ran build 1a). Docker is
build 2. Windows: no backend (select() says how to proceed).
"""
import ctypes
import errno
import fnmatch
import importlib.util
import json
import os
import socket
import re
import secrets
import stat
import struct
import sys
import tempfile
import time
import unicodedata

HERE =os.path.dirname(os.path.realpath(__file__))
DARWIN = sys.platform == "darwin"
LINUX = sys.platform.startswith("linux")

STRAY_CEILING = 64             # live labelled processes across ended boxes; above it the loop pauses
DISK_CAP = 4 << 30             # one run may lower free space by this much before the watchdog trips
DISK_MIN_FREE = 2 << 30        # ... or free space may not fall below this during a run
COOLDOWN = 600                 # seconds a box is kept after a run that ended without CLEAN, a kept-box trip or a stray
MAX_TIMEOUT = 3600             # the longest run; a box is swept only when older than this + 60 s
SCAN_PASSES, SCAN_SPAN = 20, 1.0
SWEEP_GAP = 2.0                # the two sweep scans are at least this far apart
STOP_GRACE = 2.0               # SIGCONT + SIGTERM to the runner, then this long before the group is killed
EXIT_DRAIN = 1.0               # the host stops reading this long after the runner exits
REAP_SECS = 2.0                # the runner's __kill(-1) loop bound
FILE_CAP = 1 << 30             # copier: a bigger file is skipped and named
TREE_CAP, ENTRY_CAP = 2 << 30, 200000
COPY_RETRIES = 3               # copier: a file whose size or mtime changed during its copy is copied again this often
CHANGED = "changed while copying"
SKIP_DIRS = (".git", ".claude", ".ssh", ".aws", ".gnupg", "__pycache__")
SKIP_FILES = (".env", ".env.*", "id_rsa*", "id_ed25519*", "id_ecdsa*", "id_dsa*", "*.pem", "*.key",
              "*.p12", "*.pfx", "credentials*", ".netrc", ".npmrc", ".pypirc", "*.kdbx")
WINDOWS_WHY = ("Confined runs need macOS, or Linux with working bubblewrap. On Windows run this step yourself at the "
               "terminal (Docker as a backend comes in a later build).")
HOME_INTERPRETER_HINT = ("the interpreter was killed at start-up inside the box (a python under the home folder cannot "
                         "be read there): point gt at Homebrew's or the system python3, or a venv made with symlinks")

# ---------------------------------------------------------------------------------------------- launcher + paths


def launcher():
    """gt_sandbox_launch from THIS folder (the installed core), never one found elsewhere on sys.path."""
    mod = sys.modules.get("gt_sandbox_launch")
    path = os.path.join(HERE, "gt_sandbox_launch.py")
    if mod is not None and os.path.realpath(getattr(mod, "__file__", "") or "") == path:
        return mod
    spec = importlib.util.spec_from_file_location("gt_sandbox_launch", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    sys.modules.setdefault("gt_sandbox_launch", mod)
    return mod


RUNNER_PATH = os.path.join(HERE, "gt_confined_runner.py")


def runner_source():
    with open(RUNNER_PATH, encoding="utf-8") as f:
        return f.read()


def state_dir():
    return os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "state", "confined")


def tag_dir():
    return os.path.join(state_dir(), "tags")


def meta_dir():
    return os.path.join(state_dir(), "boxes")


class StateError(Exception):
    pass


def _real_dir(path):
    """Make `path` (mode 0700) if missing; it must be a real folder (not a link) owned by this user."""
    os.makedirs(path, mode=0o700, exist_ok=True)
    st = os.lstat(path)
    if not stat.S_ISDIR(st.st_mode) or (hasattr(os, "getuid") and st.st_uid != os.getuid()):
        raise StateError("%s is not a folder of this user" % path)
    os.chmod(path, 0o700)


def _make_empty(path):
    """Create an empty 0600 file that did not exist (O_EXCL, never through a link). -> True when created."""
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
    except FileExistsError:
        return False
    os.close(fd)
    return True


def _is_plain_file(path):
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def ensure_state():
    """-> the realpath of TAGDIR, with TAGDIR/ctl present. Raises StateError when the folder cannot be made safe."""
    try:
        for d in (state_dir(), tag_dir(), meta_dir()):
            _real_dir(d)
        ctl = os.path.join(tag_dir(), "ctl")
        if not _make_empty(ctl) and not _is_plain_file(ctl):
            raise StateError("TAGDIR/ctl is not a plain file")
        return os.path.realpath(tag_dir())
    except OSError as exc:
        raise StateError("the confined state folder cannot be written (%s)" % exc.__class__.__name__)


def box_root():
    """The temp folder the boxes go in, never under a home folder (the box must be readable by the run it holds)."""
    homes = [os.path.realpath(h) for h in launcher()._homes()]
    cands = [tempfile.gettempdir()]
    if DARWIN:
        try:
            import subprocess
            cands.append(subprocess.run(["/usr/bin/getconf", "DARWIN_USER_TEMP_DIR"], capture_output=True, text=True,
                                        timeout=10, stdin=subprocess.DEVNULL).stdout.strip())
        except (OSError, ValueError):
            pass
    for c in cands + ["/var/tmp", "/tmp"]:
        r = os.path.realpath(c) if c else ""
        if r and os.path.isdir(r) and not any(r == h or r.startswith(h.rstrip(os.sep) + os.sep) for h in homes):
            return r
    return None


# ---------------------------------------------------------------------------------------------- macOS native calls
_LIBC = {}
KP_SIZE, KP_STAT, KP_PID, KP_COMM, KP_PPID = 648, 36, 40, 243, 560
KERN_PROC, KERN_PROC_UID, KERN_PROC_RUID, KERN_PROC_PID, SZOMB = 14, 5, 6, 1, 5


def _libc():
    if "c" not in _LIBC:
        lib = ctypes.CDLL(None, use_errno=True)
        try:
            sc = lib.sandbox_check
            sc.restype, sc.argtypes = ctypes.c_int, [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
        except AttributeError:
            sc = None
        _LIBC.update(c=lib, sc=sc, kill=getattr(lib, "__kill", None))
    return _LIBC


def symbols_ok():
    """macOS: both private calls the runner needs resolve. No POSIX kill(-1) fallback exists."""
    lib = _libc()
    return lib["sc"] is not None and lib["kill"] is not None


def sbcheck(pid, path=None):
    """sandbox_check by pid: -> 0 allowed, non-zero denied (a gone or zombie pid also returns 1, errno 0: measured)."""
    sc = _libc()["sc"]
    if path is None:
        return sc(pid, None, 0)
    return sc(pid, b"file-read-data", 1, ctypes.c_char_p(path.encode()))


def _kprocs(which, arg):
    """sysctl kern.proc.<which>.<arg> -> {pid: (start_seconds, p_stat, ppid, comm)}."""
    lib = _libc()["c"]
    mib = (ctypes.c_int * 4)(1, KERN_PROC, which, arg)
    for _ in range(5):
        sz = ctypes.c_size_t(0)
        if lib.sysctl(mib, 4, None, ctypes.byref(sz), None, 0) != 0:
            return {}
        sz = ctypes.c_size_t(sz.value + 64 * KP_SIZE)
        buf = ctypes.create_string_buffer(sz.value)
        if lib.sysctl(mib, 4, buf, ctypes.byref(sz), None, 0) == 0:
            break
        if ctypes.get_errno() != errno.ENOMEM:
            return {}
    else:
        return {}
    raw, out = buf.raw[:sz.value], {}
    for i in range(0, len(raw) - KP_SIZE + 1, KP_SIZE):
        sec, usec = struct.unpack_from("<qi", raw, i)
        pid = struct.unpack_from("<i", raw, i + KP_PID)[0]
        ppid = struct.unpack_from("<i", raw, i + KP_PPID)[0]
        comm = raw[i + KP_COMM:i + KP_COMM + 17].split(b"\0")[0].decode("utf-8", "replace")
        out[pid] = (sec + usec / 1e6, raw[i + KP_STAT], ppid, comm)
    return out


PROC_ROOT = "/proc"


def _proc_procs(uid, root=None):
    """Linux: this user's processes read from /proc (macOS has sysctl, Linux has no such libc symbol) ->
    {pid: (start_seconds, p_stat, ppid, comm)} in the shape _kprocs gives; a zombie ('Z') is SZOMB. A process that
    vanishes mid-read, or one whose files cannot be read, is left out."""
    root = root or PROC_ROOT
    out = {}
    try:
        with open(os.path.join(root, "stat"), "rb") as fh:
            btime = next((float(ln.split()[1]) for ln in fh.read().decode("ascii", "replace").splitlines()
                          if ln.startswith("btime ")), 0.0)
        tick = float(os.sysconf("SC_CLK_TCK"))
        names = os.listdir(root)
    except (OSError, ValueError):
        return {}
    for name in names:
        if not name.isdigit():
            continue
        try:
            with open(os.path.join(root, name, "stat"), "rb") as fh:
                raw = fh.read().decode("utf-8", "replace")
            with open(os.path.join(root, name, "status"), "rb") as fh:
                status = fh.read().decode("utf-8", "replace")
        except OSError:
            continue
        lp, rp = raw.find("("), raw.rfind(")")                       # comm may hold spaces and parentheses
        rest = raw[rp + 2:].split()
        uids = next((ln.split()[1:3] for ln in status.splitlines() if ln.startswith("Uid:")), [])
        if lp < 0 or rp < lp or len(rest) < 20 or len(uids) < 2 or str(uid) not in uids:
            continue                                                 # by real uid AND effective uid, as on macOS
        try:
            out[int(name)] = (btime + int(rest[19]) / tick, SZOMB if rest[0] == "Z" else 2, int(rest[1]),
                              raw[lp + 1:rp][:16])
        except ValueError:
            continue
    return out


def uid_procs():
    """This user's processes by real uid AND effective uid (a stray that execs a setuid binary keeps its real uid)."""
    uid = os.getuid()
    if not DARWIN:
        return _proc_procs(uid)
    d = _kprocs(KERN_PROC_RUID, uid)
    d.update(_kprocs(KERN_PROC_UID, uid))
    return d


def kinfo_ok():
    """The kinfo_proc layout is the one these offsets read (checked on this process: pid and ppid)."""
    me = _kprocs(KERN_PROC_PID, os.getpid()).get(os.getpid())
    return bool(me) and me[2] == os.getppid()


def _sysctl_int(name):
    v = ctypes.c_int(0)
    sz = ctypes.c_size_t(ctypes.sizeof(v))
    if _libc()["c"].sysctlbyname(name.encode(), ctypes.byref(v), ctypes.byref(sz), None, 0) != 0:
        return None
    return v.value


def nproc_cap(live, maxprocperuid):
    """The absolute RLIMIT_NPROC for one box (D7 C2): min(live + 512, maxprocperuid - max(256, maxprocperuid // 4)).
    -> (cap, why); `why` non-empty (infra) when cap < live + 128: the user is too near its process limit to box a run.
    Pure: default Macs have maxprocperuid 2666 to 5333 (cap at most 2000 to 4000 there), this Mac 16000."""
    cap = min(int(live) + 512, int(maxprocperuid) - max(256, int(maxprocperuid) // 4))
    if cap < int(live) + 128:
        return cap, ("the user is near its process limit (%d running, kern.maxprocperuid %d): a confined run needs "
                     "128 free" % (live, maxprocperuid))
    return cap, ""


def _launch_cap():
    """-> (cap, why) for a launch now: live = this user's processes by real uid (zombies count, as the kernel counts
    them); also never above the current hard RLIMIT_NPROC (a non-root process cannot raise it)."""
    import resource
    maxp = _sysctl_int("kern.maxprocperuid")
    if not maxp:
        return 0, "kern.maxprocperuid cannot be read"
    live = len(_kprocs(KERN_PROC_RUID, os.getuid()))
    if not live:
        return 0, "the process list cannot be read"
    cap, why = nproc_cap(live, maxp)
    hard = resource.getrlimit(resource.RLIMIT_NPROC)[1]
    if hard != resource.RLIM_INFINITY and cap > hard:
        cap = hard
        if cap < live + 128:
            why = why or "the process hard limit (%d) leaves no room for a confined run" % hard
    return cap, why


# ---------------------------------------------------------------------------------------------- tags, boxes, scan


def _tag(td, box_id):
    return os.path.join(td, box_id)


def _read_meta(box_id):
    try:
        with open(os.path.join(meta_dir(), box_id + ".json"), encoding="utf-8") as f:
            m = json.load(f)
        return m if isinstance(m, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_meta(box_id, meta):
    path = os.path.join(meta_dir(), box_id + ".json")
    fd, tmp = tempfile.mkstemp(dir=meta_dir())
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        json.dump(meta, f)
    os.replace(tmp, path)


def known_boxes():
    """Box ids: every tag file in TAGDIR but ctl, plus every box meta (a meta without its tag is a MISSING tag)."""
    ids = set()
    for d, suffix in ((tag_dir(), ""), (meta_dir(), ".json")):
        try:
            for n in os.listdir(d):
                if n.endswith(suffix) and n != "ctl":
                    b = n[:-len(suffix)] if suffix else n
                    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", b):
                        ids.add(b)
        except OSError:
            pass
    return sorted(ids)


def _new_box_id(td):
    """A fresh id whose tag is created here (O_EXCL): an id is never reused while its tag or meta exists, and the time
    prefix with 48 random bits makes a later collision with a swept id negligible."""
    for _ in range(20):
        box_id = "%x-%s" % (time.time_ns() // 1000, secrets.token_hex(6))
        if not os.path.lexists(os.path.join(meta_dir(), box_id + ".json")) and _make_empty(_tag(td, box_id)):
            return box_id
    raise StateError("no fresh box id")


def _check_tags(td, box_ids):
    """Recreate a missing tag (empty, 0600) and report its box UNKNOWN for this scan (a recreated tag matches its box
    again: measured). -> set of unknown box ids. A missing ctl makes every box unknown."""
    unknown = set()
    ctl = _tag(td, "ctl")
    if not _is_plain_file(ctl):
        if not os.path.lexists(ctl):
            _make_empty(ctl)
        unknown.update(box_ids)
    for b in box_ids:
        t = _tag(td, b)
        if not _is_plain_file(t):
            if not os.path.lexists(t):
                _make_empty(t)
            unknown.add(b)
    return unknown


def scan(box_ids, passes=SCAN_PASSES, span=SCAN_SPAN):
    """The backstop scan (macOS, host side, read-only; it signals nothing). -> ({box_id: set of pids}, unknown ids).
    Each pass lists the user's live non-zombie processes (RUID and UID), orders them newest first (ordering only: a
    wall-clock step must not hide a stray, so nothing is excluded by start time) and checks each at once. A pid seen
    labelled with a box's tag in ANY pass is that box's stray."""
    hits = {b: set() for b in box_ids}
    if not DARWIN or not box_ids:
        return hits, set()
    td = os.path.realpath(tag_dir())
    unknown = _check_tags(td, box_ids)
    tags = [(b, _tag(td, b)) for b in box_ids]
    ctl, me = _tag(td, "ctl"), os.getpid()
    for i in range(max(1, passes)):
        t0 = time.monotonic()
        procs = uid_procs()
        for _start, pid in sorted(((v[0], p) for p, v in procs.items() if v[1] != SZOMB and p != me), reverse=True):
            if sbcheck(pid) == 0 or sbcheck(pid, ctl) == 0:
                continue                             # not sandboxed, or a sandbox that reads ctl: not a gt box
            for b, t in tags:
                if sbcheck(pid, t) == 0:
                    hits[b].add(pid)
        left = span / max(1, passes) - (time.monotonic() - t0)
        if left > 0 and i + 1 < passes:
            time.sleep(left)
    return hits, unknown


def _ended(box_id, meta, now):
    """A box counts for the ceiling once its run has ended (or its host died: older than MAX_TIMEOUT + 60)."""
    return meta.get("state") != "running" or now - float(meta.get("created", 0)) > MAX_TIMEOUT + 60


def strays():
    """Read-only list of live labelled processes in every known box: [{"pid", "box", "age_s", "comm"}]."""
    if not DARWIN:
        return []
    try:
        ensure_state()
    except StateError:
        return []
    boxes = known_boxes()
    hits, _unknown = scan(boxes, passes=3, span=0.2)
    procs, now, out = uid_procs(), time.time(), []
    for b in boxes:
        for pid in sorted(hits[b]):
            p = procs.get(pid)
            out.append({"pid": pid, "box": b, "age_s": round(now - p[0], 1) if p else None, "comm": p[3] if p else ""})
    return out


def _free_bytes(path):
    st = os.statvfs(path)
    return st.f_bavail * st.f_frsize


def select(purpose=None):
    """-> {"backend": "seatbelt"|"bwrap"|None, "ready": bool, "why": str, "pause": bool}. pause=True (stray ceiling,
    disk floor, unknown tag) means: stop taking items, keep them queued, re-check later; it lifts by itself."""
    res = {"backend": None, "ready": False, "why": "", "pause": False}
    L = launcher()
    if DARWIN:
        if "seatbelt" not in L.available_backends():
            res["why"] = "no sandbox-exec on this Mac"
            return res
        res["backend"] = "seatbelt"
        if not symbols_ok():
            res["why"] = "this macOS lacks the calls the confined runner needs (sandbox_check, __kill)"
            return res
        if not kinfo_ok():
            res["why"] = "this macOS's process records are not laid out as gt reads them"
            return res
        try:
            ensure_state()
        except StateError as exc:
            res["why"] = str(exc)
            return res
        root = box_root()
        if root is None:
            res["why"] = "no temp folder outside the home folder for the boxes"
            return res
        now = time.time()
        boxes = known_boxes()
        metas = {b: _read_meta(b) for b in boxes}
        ended = [b for b in boxes if _ended(b, metas[b], now)]
        hits, unknown = scan(ended, passes=3, span=0.2)
        live = sum(len(v) for v in hits.values())
        why = []
        if unknown:
            why.append("box tag missing for %s (recreated; the box's processes could not be counted)"
                       % ", ".join(sorted(unknown)))
        if live > STRAY_CEILING:
            why.append("%d processes left by earlier confined runs are still running (boxes %s): log out, reboot, or "
                       "end them (`gt_confined.py strays` lists them)"
                       % (live, ", ".join(sorted(b for b in hits if hits[b]))))
        floor = max(2 << 30, 2 * DISK_CAP)
        if _free_bytes(root) < floor:
            why.append("free disk below %d GB" % (floor >> 30))
        if why:
            res.update(why="confined runs paused: " + "; ".join(why), pause=True)
            return res
        res["ready"] = True
        return res
    if LINUX:
        if "bwrap" in L.available_backends():
            res.update(backend="bwrap", ready=True, why="bwrap (UNVERIFIED in build 1a: no Linux run yet)")
        else:
            res["why"] = "bubblewrap is missing or this kernel refuses its namespaces"
        return res
    res["why"] = WINDOWS_WHY
    return res


# ---------------------------------------------------------------------------------------------- the copier


_STREAM = re.compile(r"(::\$data|:\$data)$", re.I)


def _fold_name(name):
    """One name as the file systems compare it: an import-free copy of gt_sandbox.fold_component, the hostgate's fold (a
    test pins the two equal). NFKC, format (Cf) characters dropped, casefold: `.ENV`, `SERVER.PEM`, `.SSH` and `id_rſa`
    (U+017F) are skipped like `.env`, `server.pem`, `.ssh` and `id_rsa` (APFS opens the first three as the others)."""
    s = unicodedata.normalize("NFKC", name)
    s = "".join(c for c in s if unicodedata.category(c) != "Cf")
    s = _STREAM.sub("", s.casefold().strip())
    return s.rstrip(". ").strip()


_SKIP_DIRS_FOLDED = frozenset(_fold_name(d) for d in SKIP_DIRS)
_SKIP_FILES_FOLDED = tuple(_fold_name(p) for p in SKIP_FILES)


def _skipped_name(name, is_dir):
    """A secret-shaped name (SKIP_DIRS, SKIP_FILES), compared folded, never literally."""
    f = _fold_name(name)
    if is_dir:
        return f in _SKIP_DIRS_FOLDED
    return any(fnmatch.fnmatchcase(f, p) for p in _SKIP_FILES_FOLDED)


def _copy_bytes(fd, dst, size):
    """Write at most `size` bytes of the open file `fd`, from its start, into the NEW file `dst`; never read to EOF.
    -> the bytes written (fewer when the file shrank)."""
    n = 0
    with os.fdopen(os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600), "wb") as w:
        while n < size:
            b = os.pread(fd, min(1 << 20, size - n), n)
            if not b:
                break
            w.write(b)
            n += len(b)
    return n


def _copy_file(name, dst, dir_fd, room):
    """Copy the regular file `name`, opened O_NOFOLLOW relative to the open folder `dir_fd` (a link swapped in is
    refused, never followed), into the NEW path `dst`. Its size is judged on the OPEN file (fstat), not on the earlier listing:
    over FILE_CAP or over `room` (what is left of TREE_CAP) it is skipped, and no more than that size is ever read. When
    its size or mtime changed during the copy it is copied again, at most COPY_RETRIES more times.
    -> ("", bytes copied), or (skip reason, 0); the reason is CHANGED when the file never held still."""
    for _attempt in range(1 + COPY_RETRIES):
        try:
            fd = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0), dir_fd=dir_fd)
        except OSError:
            return "not a regular file now", 0
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                return "not a regular file now", 0
            if st.st_size > min(FILE_CAP, room):
                return "over the cap when opened", 0
            n = _copy_bytes(fd, dst, st.st_size)
            end = os.fstat(fd)
            if n == st.st_size and (end.st_size, end.st_mtime_ns) == (st.st_size, st.st_mtime_ns):
                return "", n
            os.unlink(dst)
        finally:
            os.close(fd)
    return CHANGED, 0


class TooBig(Exception):
    pass


class TreeChanged(Exception):
    """A file kept changing while the tree was copied: the run ends as infra with this reason."""


def copy_tree(src, dst):
    """Copy `src` into the NEW folder `dst`. Links are recreated as links (text unchanged, never followed or
    descended); FIFOs, sockets and devices are skipped; secret-shaped names and SKIP_DIRS are skipped; a file over
    FILE_CAP is skipped. Over TREE_CAP bytes or ENTRY_CAP entries raises TooBig. -> list of skipped relative names.
    Secret names are compared folded (_fold_name: case, compatibility forms, format characters).

    Every directory is descended only through an O_NOFOLLOW directory file descriptor opened by name from its parent's
    descriptor, and every file is opened the same way; no path is ever re-resolved after it is scanned. A folder (or
    file) swapped for a symlink mid-copy is therefore refused (skipped), never followed off the tree -- so a process
    that can write the tree during the copy cannot steer it into reading a folder outside the tree (D7 build 1b F1).
    The listing's size only skips early; a file is judged again on its OPEN descriptor and never read past that size,
    so one swapped or grown after the listing is skipped, not copied past FILE_CAP or TREE_CAP. A file that kept
    changing through COPY_RETRIES more copies is skipped and, once the walk ends, raises TreeChanged (infra)."""
    O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
    skipped, changed, acc = [], [], {"total": 0, "entries": 0}
    os.mkdir(dst, 0o700)

    def walk(dfd, d, rel):
        with os.scandir(dfd) as it:
            items = list(it)
        for e in items:
            acc["entries"] += 1
            if acc["entries"] > ENTRY_CAP:
                raise TooBig("more than %d entries" % ENTRY_CAP)
            r = (rel + "/" + e.name) if rel else e.name
            st = e.stat(follow_symlinks=False)
            target = os.path.join(d, e.name)
            if stat.S_ISLNK(st.st_mode):
                os.symlink(os.readlink(e.name, dir_fd=dfd), target)
            elif stat.S_ISDIR(st.st_mode):
                if _skipped_name(e.name, True):
                    skipped.append(r + "/")
                    continue
                try:
                    cfd = os.open(e.name, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0), dir_fd=dfd)
                except OSError:
                    skipped.append(r + "/ (not a directory now)")       # swapped for a link/file mid-copy: not followed
                    continue
                try:
                    os.mkdir(target, 0o700)
                    walk(cfd, target, r)
                finally:
                    os.close(cfd)
            elif stat.S_ISREG(st.st_mode):
                if _skipped_name(e.name, False):
                    skipped.append(r)
                elif st.st_size > FILE_CAP:
                    skipped.append(r + " (over the per-file cap)")       # early, on the listing's size
                elif acc["total"] + st.st_size > TREE_CAP:
                    raise TooBig("more than %d bytes" % TREE_CAP)
                else:
                    why, n = _copy_file(e.name, target, dfd, TREE_CAP - acc["total"])
                    if why:
                        skipped.append("%s (%s)" % (r, why))             # a link swapped in, over a cap, never still
                        if why == CHANGED:
                            changed.append(r)
                        continue
                    acc["total"] += n
                    os.chmod(target, stat.S_IMODE(st.st_mode) & 0o755 | 0o600)
            else:
                skipped.append(r + " (special file)")

    root_fd = os.open(src, os.O_RDONLY | os.O_DIRECTORY | O_NOFOLLOW)
    try:
        walk(root_fd, dst, "")
    finally:
        os.close(root_fd)
    if changed:
        raise TreeChanged("%s: %s" % (CHANGED, ", ".join(changed[:5])))
    return skipped


# ---------------------------------------------------------------------------------------------- one confined run
LINE_RE = re.compile(r"^(START|CLEAN)$|^END rc=(-?\d{1,6}) timed_out=([01])$|^DIRTY passes=(\d{1,7})$"
                     r"|^NOFENCE why=([a-z0-9-]{1,48})$|^NOSPAWN why=([a-z0-9-]{1,32})$")
_NEXT = {None: ("START", "NOFENCE"), "START": ("END", "NOSPAWN"), "END": ("CLEAN", "DIRTY", "NOFENCE"),
         "NOSPAWN": ("CLEAN", "DIRTY", "NOFENCE")}


def parse_lines(raw):
    """The runner's channel bytes -> (lines [(kind, value)], protocol error or ""). Each kind at most once, in the
    order _NEXT allows, each line whole; anything else is a protocol error (fail on the tree, infra on B0)."""
    text = raw.decode("ascii", "replace")
    parts = text.split("\n")
    if parts and parts[-1] == "":
        parts.pop()
    elif parts:
        return [], "an unterminated line"
    lines, seen, last = [], set(), None
    for p in parts:
        m = LINE_RE.match(p)
        if not m:
            return lines, "an unparseable line"
        kind = p.split(" ", 1)[0]
        if kind in seen:
            return lines, "a duplicate %s line" % kind
        if kind not in _NEXT.get(last, ()):
            return lines, "%s out of order" % kind
        if kind == "NOFENCE" and last is not None and not m.group(5).startswith("second-"):
            return lines, "a first-fence NOFENCE after START"
        if kind == "NOFENCE" and last is None and m.group(5).startswith("second-"):
            return lines, "a second-fence NOFENCE before START"
        value = {"END": (int(m.group(2) or 0), m.group(3) == "1") if kind == "END" else None,
                 "DIRTY": m.group(4), "NOFENCE": m.group(5), "NOSPAWN": m.group(6)}.get(kind)
        lines.append((kind, value))
        seen.add(kind)
        last = kind
    return lines, ""


def _result(status, backend, why="", **kw):
    r = {"status": status, "backend": backend, "rc": None, "out": b"", "err": b"", "timed_out": False,
         "truncated": False, "why": why, "where": "box", "strays": 0, "box": None, "protocol": False, "pause": False}
    r.update(kw)
    return r


def _inner(timeout):
    return max(timeout * 0.5, timeout - max(5.0, timeout * 0.1))


def _walled_du(box):
    """KB in the box, measured by `du` INSIDE the plain read-only wall (the host never opens what the run wrote)."""
    r = launcher().run(["/usr/bin/du", "-sk", box], read_paths=(box,), timeout=30.0)
    m = re.match(rb"\s*(\d+)\s", r.get("out") or b"")
    if not r.get("isolated") or r.get("timed_out") or r.get("rc") != 0 or not m:
        return None
    return int(m.group(1))


def _box_dir_ok(box_id, box):
    """A box folder named in a meta file is removed only when it is where gt makes boxes and carries the box's id: a
    meta file is host state, but this check keeps a forged one from steering the walled delete anywhere else."""
    root = box_root()
    return bool(box and root and os.path.dirname(box) == root
                and os.path.basename(box).startswith("gtc-%s-" % box_id))


def _remove_box(box_id, box, keep_tag=False):
    """Remove a box folder INSIDE the wall, then its meta, then -- last -- its tag (a box is never forgotten while it
    may still hold processes). -> True when all of it is gone."""
    if box and not _box_dir_ok(box_id, box):
        return False
    if box and os.path.lexists(box):
        if not launcher().remove_walled(box, timeout=600):
            return False
    if keep_tag:
        return True
    for p in (os.path.join(meta_dir(), box_id + ".json"), _tag(os.path.realpath(tag_dir()), box_id)):
        try:
            os.unlink(p)
        except FileNotFoundError:
            pass
        except OSError:
            return False
    return True


def sweep(now=None):
    """Remove boxes that are older than MAX_TIMEOUT + 60 s, past their cool-down, and whose two scans SWEEP_GAP apart
    both find nothing (and no unknown tag). The folder goes first, the tag last. -> list of removed box ids."""
    if not DARWIN:
        return []
    now = time.time() if now is None else now
    cands = []
    for b in known_boxes():
        m = _read_meta(b)
        created = float(m.get("created") or 0)
        if not created:
            try:
                created = os.lstat(_tag(tag_dir(), b)).st_mtime
            except OSError:
                created = 0
        if now - created > MAX_TIMEOUT + 60 and now >= float(m.get("cooldown_until") or 0):
            cands.append((b, m.get("dir")))
    if not cands:
        return []
    ids = [b for b, _d in cands]
    first, unk1 = scan(ids)
    time.sleep(SWEEP_GAP)
    second, unk2 = scan(ids)
    removed = []
    for b, d in cands:
        if first[b] or second[b] or b in unk1 or b in unk2:
            continue
        if _remove_box(b, d):
            removed.append(b)
    return removed


def _run_box(op, *, timeout, write_extra=(), reads=(), env=None, cwd_for_child=None, setup=None, max_out=1048576,
             test_net=False):
    """One confined run. `op` is the runner's op dict (op, command/argv/file, shell, names); `setup(box)` fills the box
    before the launch and may return (False, why) for infra; `cwd_for_child` may be a callable of the box."""
    timeout = max(1.0, min(float(timeout), float(MAX_TIMEOUT)))
    sel = select()
    if not sel["ready"]:
        return _result("infra", sel["backend"], sel["why"] or "no confined backend", pause=sel["pause"])
    backend = sel["backend"]
    L = launcher()
    try:
        sweep()
    except Exception:                                # noqa: BLE001  a failed sweep never blocks a run
        pass
    try:
        td = ensure_state()
        box_id = _new_box_id(td)
    except (StateError, OSError) as exc:
        return _result("infra", backend, "confined state: %s" % exc)
    created = time.time()
    try:
        box = os.path.realpath(tempfile.mkdtemp(prefix="gtc-%s-" % box_id, dir=box_root()))
    except OSError as exc:
        _remove_box(box_id, None)
        return _result("infra", backend, "no box folder: %s" % exc.__class__.__name__)
    meta = {"box_id": box_id, "dir": box, "created": created, "state": "running", "cooldown_until": 0,
            "host_pid": os.getpid()}
    _write_meta(box_id, meta)
    home = os.path.join(box, "home")
    os.mkdir(home, 0o700)
    os.mkdir(os.path.join(home, "tmp"), 0o700)
    if setup is not None:
        ok, why = setup(box)
        if not ok:
            _remove_box(box_id, box)
            return _result("infra", backend, why, box=box_id)
    cap = None
    if DARWIN:
        cap, why = _launch_cap()
        if why:
            _remove_box(box_id, box)
            return _result("infra", backend, why, box=box_id)
    child_cwd = cwd_for_child(box) if callable(cwd_for_child) else (cwd_for_child or box)
    run_env = {"HOME": home, "TMPDIR": os.path.join(home, "tmp"), "PYTHONDONTWRITEBYTECODE": "1"}
    run_env.update({str(k): str(v) for k, v in (env or {}).items()})
    if test_net:
        run_env["GT_TEST_PORTS"] = "%d-%d" % (L.TEST_PORTS[0], L.TEST_PORTS[-1])
    r_fd, w_fd = os.pipe()
    args = dict(op, host_pid=os.getpid(), box_id=box_id, tagdir=td, nproc=cap, inner=_inner(timeout),
                cwd=child_cwd, chan_fd=w_fd, reap_secs=REAP_SECS)
    free0 = _free_bytes(box)

    def watch():
        free = _free_bytes(box)
        if free0 - free > DISK_CAP:
            return "disk cap"
        if free < DISK_MIN_FREE:
            return "disk floor"
        return None

    kw = dict(pass_fds=(w_fd,), stop_grace=STOP_GRACE, exit_drain=EXIT_DRAIN, watch=watch, shm="narrow")
    if DARWIN:
        kw.update(signals="same-sandbox", box_tag=(td, box_id), nproc=cap)
        if test_net:
            kw["test_net"] = True
    try:
        r = L.run([os.path.realpath(sys.executable), "-I", "-S", "-B", "-c", runner_source(), json.dumps(args)],
                  timeout=timeout, read_paths=tuple(reads), write_paths=(box,) + tuple(write_extra), env=run_env,
                  cwd=box, max_out=max_out, **kw)
    finally:
        os.close(w_fd)
    raw = b""
    try:
        os.set_blocking(r_fd, False)
        while len(raw) < 4096:
            try:
                b = os.read(r_fd, 4096)
            except BlockingIOError:
                break
            if not b:
                break
            raw += b
    finally:
        os.close(r_fd)
    res = classify(r, raw, box_id, backend)
    res["box"] = box_id
    keep = res.pop("_keep", False)
    meta.update(state="ended", ended=time.time(), status=res["status"],
                cooldown_until=(time.time() + COOLDOWN) if keep else 0)
    _write_meta(box_id, meta)
    if not keep:
        _remove_box(box_id, box)
    return res


def classify(r, raw, box_id, backend):
    """The host's verdict from the launcher result `r` and the runner's channel bytes `raw` (design v5 2.1 + C3/C4):

        no START (no lines, or NOFENCE)                -> infra (the launcher's reason is believed only here)
        START, NOSPAWN, then CLEAN|DIRTY|NOFENCE       -> infra (the child never started; strays -> fail)
        START, then EOF without END                    -> fail: the tree killed or outran its supervisor   (box kept)
        START, END, then EOF without a last line       -> fail: END without CLEAN                          (box kept)
        START, END, NOFENCE second-*                   -> fail                                              (box kept)
        a duplicate, unparseable or out-of-order line  -> fail, protocol=True (the caller makes it infra on B0)
        START, END, DIRTY                              -> strays: fail; an empty scan: infra ("reap unconfirmed")
        START, END, CLEAN                              -> the backstop scan: strays -> fail (box kept); none -> ran
        a watchdog trip                                -> walled du: over DISK_CAP/2 or du failing -> fail, else infra
    """
    lines, perr = parse_lines(raw)
    kinds = [k for k, _v in lines]
    base = dict(out=r.get("out", b""), err=r.get("err", b""), truncated=bool(r.get("truncated")),
                timed_out=bool(r.get("timed_out")))
    started = "START" in kinds
    if not started and not perr:
        why = dict(lines).get("NOFENCE")
        if why:
            why = "the runner could not prove it is inside its box (%s)" % why
        elif r.get("tripped"):
            why = "the watchdog tripped (%s) before the run started" % r["tripped"]
        elif r.get("nested_hint"):
            why = ("nested: confined runs cannot start inside another sandbox (Claude's); run serve from a Terminal "
                   "or a scheduled job (gt_schedule.py install workflow-<slug>)")
        elif r.get("reason"):
            why = r["reason"]
        elif r.get("rc") == -9:
            why = HOME_INTERPRETER_HINT
        else:
            why = "the confined runner did not start (rc %s): %s" % (
                r.get("rc"), (r.get("err") or b"").decode("utf-8", "replace")[-300:])
        return _result("infra", backend, why, **base)
    hits = {}
    if DARWIN and started:
        hits, unknown = scan([box_id])
        if box_id in unknown:
            return _result("infra", backend, "unknown-label: the box tag was missing (recreated); its processes "
                           "could not be counted", _keep=True, **base)
    n = len(hits.get(box_id, ()))
    if perr:
        return _result("fail", backend, "protocol: %s" % perr, protocol=True, strays=n, _keep=True, **base)
    end = dict(lines).get("END")
    rc, inner_to = (end if end else (None, False))
    base.update(rc=rc, timed_out=base["timed_out"] or inner_to)
    if r.get("tripped"):
        kb = _walled_du_box(box_id)
        if kb is None:
            return _result("fail", backend, "watchdog (%s): the box could not be measured" % r["tripped"], strays=n,
                           _keep=True, **base)
        if kb * 1024 > DISK_CAP // 2:
            return _result("fail", backend, "disk cap: the run wrote %d MB" % (kb >> 10), strays=n, _keep=True, **base)
        if n:
            return _result("fail", backend, "watchdog (%s) and %d processes left" % (r["tripped"], n), strays=n,
                           _keep=True, **base)
        return _result("infra", backend, "the volume lost space during the run but the box holds %d MB; probably "
                       "another program" % (kb >> 10), **base)
    if "NOSPAWN" in kinds:
        if n:
            return _result("fail", backend, "left %d processes" % n, strays=n, _keep=True, **base)
        return _result("infra", backend, "the command could not be started in the box (%s)" % dict(lines)["NOSPAWN"],
                       **base)
    if "END" not in kinds:
        return _result("fail", backend, "the code under test killed or outran its supervisor (no END)", strays=n,
                       _keep=True, **base)
    last = kinds[-1]
    if last == "END":
        return _result("fail", backend, "END without CLEAN: the supervisor was killed or stopped during its cleanup",
                       strays=n, _keep=True, **base)
    if last == "NOFENCE":
        return _result("fail", backend, "the second fence failed (%s)" % dict(lines)["NOFENCE"], strays=n,
                       _keep=True, **base)
    if n:
        return _result("fail", backend, "left %d processes" % n, strays=n, _keep=True, **base)
    if last == "DIRTY":
        # We are here only with n == 0: the backstop scan (20 passes) found no live process labelled with this box.
        # A box can always SIGKILL its own (same-sandbox) children, so anything that keeps __kill(-1) from ESRCH is a
        # same-user process or zombie OUTSIDE the box, which the box cannot have made and cannot be struck for. The
        # verdict rests only on this run's own evidence (DIRTY + an empty scan), never on a second, later look at a
        # transient zombie -- so a legitimate run is never struck because someone else's zombie was reaped mid-check
        # (D7 build 1b F2). Infra, never a strike.
        return _result("infra", backend, "reap unconfirmed: the box left no live process (backstop scan clean) but a "
                       "same-user process or zombie outside the box kept the kernel from confirming the cleanup", **base)
    return _result("ran", backend, "", **base)


def _walled_du_box(box_id):
    d = _read_meta(box_id).get("dir")
    return _walled_du(d) if d and os.path.isdir(d) else None


# ---------------------------------------------------------------------------------------------- the operations


def _busy_test_port(ports):
    """-> the first reserved port not PROVEN free, else None: a test must never reach a host service. Only a refused
    connection proves it; a connection, a timeout or any other answer counts as in use (security review 2026-12-02)."""
    for port in ports:
        for family, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
            try:
                s = socket.socket(family, socket.SOCK_STREAM)
            except OSError:
                continue                                      # no such address family here: nothing can listen on it
            try:
                with s:
                    s.settimeout(1.0)
                    if s.connect_ex((host, port)) != errno.ECONNREFUSED:
                        return port
            except OSError:
                return port
    return None


TEST_DISK_SIZE = "256m"


def _hdiutil(*args):
    import subprocess
    try:
        return subprocess.run(["/usr/bin/hdiutil"] + list(args), capture_output=True, timeout=120,
                              stdin=subprocess.DEVNULL).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _disk_open(disk, folder):
    """Make the sparse disk image `disk` and mount it on `folder`, this user's alone."""
    if not (_hdiutil("create", "-quiet", "-size", TEST_DISK_SIZE, "-type", "SPARSE", "-fs", "HFS+", "-volname", "gtn",
                     disk) and
            _hdiutil("attach", "-quiet", "-nobrowse", "-owners", "on", "-mountpoint", folder, disk)):
        return False
    os.chmod(folder, 0o700)
    return True


def _disk_close(disk, folder):
    """Unmount and delete: whatever is on the disk goes with it. -> True when nothing is left."""
    if os.path.ismount(folder) and not _hdiutil("detach", "-quiet", folder):
        _hdiutil("detach", "-quiet", "-force", folder)
    if os.path.ismount(folder):
        return False
    try:
        if os.path.lexists(disk):
            os.unlink(disk)
        os.rmdir(folder)
    except OSError:
        return False
    return True


def _take_turn(port, wait):
    """-> a socket listening on `port` (this process's turn; closing it or dying gives it up), or None after `wait` s."""
    end = time.time() + max(0.0, float(wait))
    while True:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("127.0.0.1", port))
            s.listen(1)
            return s
        except OSError:
            s.close()
            if time.time() >= end:
                return None
            time.sleep(0.5)


def run(cwd_tree, command, *, shell=True, timeout, writable_tree=True, reads=(), env=None, max_out=1048576,
        test_net=False):
    """Run `command` (a shell line with shell=True, else an argv list) with `cwd_tree` as its working folder. With
    writable_tree=True it runs IN PLACE: cwd_tree is a write path of the box (nothing is copied, so a farm builder's
    edits land there); otherwise cwd_tree is read-only."""
    tree = os.path.realpath(cwd_tree)
    if not os.path.isdir(tree):
        return _result("infra", None, "no such folder")
    state = os.path.realpath(state_dir())
    if writable_tree and (state == tree or state.startswith(tree.rstrip(os.sep) + os.sep)
                          or tree.startswith(state + os.sep)):
        return _result("infra", None, "the writable tree holds gt's confined state folder")
    if shell and not isinstance(command, str) or (not shell and (not isinstance(command, (list, tuple)) or not command)):
        return _result("infra", None, "command must be a string with shell=True, else an argv list")
    op = {"op": "cmd", "shell": bool(shell)}
    op["command" if shell else "argv"] = command if shell else [str(a) for a in command]
    kw = dict(timeout=timeout, write_extra=(tree,) if writable_tree else (),
              reads=tuple(reads) + (() if writable_tree else (tree,)), env=env, cwd_for_child=tree, max_out=max_out)
    if not test_net:
        return _run_box(op, **kw)
    if not DARWIN:
        return _result("infra", None, "test_net is built for macOS only")
    if writable_tree:          # sockets are opened under every write path: never under a tree that exists on the host
        return _result("infra", None, "test_net needs a read-only tree (writable_tree=False)")
    # KNOWN LIMIT (security review 2026-12-02): the ports are checked before the run, not held for it. A host program
    # that starts listening on one of them DURING a run can be reached by the code in the box.
    turn = _take_turn(launcher().TEST_TURN_PORT, timeout)    # two boxes on the same ports could reach each other
    if turn is None:
        return _result("infra", None, "another test run still holds the test ports")
    with turn:
        busy = _busy_test_port(launcher().TEST_PORTS)
        if busy:
            return _result("infra", None, "a test port is in use by another program (%d)" % busy)
        # a second, SHORT temp folder: the tests this is for make Unix sockets, whose path holds about 100 bytes, and
        # the box folder's own name is too long for that. It is a small disk of its own, thrown away after the run
        # (owner 2026-12-02): nothing the box locks or fills there can stay behind or grow past its size.
        short = os.path.realpath(tempfile.mkdtemp(prefix="gtn-", dir="/private/tmp"))
        disk = short + ".sparseimage"                         # beside the folder: the box can neither read nor write it
        result = None
        try:
            if not _disk_open(disk, short):
                return _result("infra", None, "the small test disk could not be made")
            kw["write_extra"] = tuple(kw["write_extra"]) + (short,)
            kw["env"] = dict(env or {}, TMPDIR=short)
            result = _run_box(op, test_net=True, **kw)
        finally:
            gone = _disk_close(disk, short)
        if not gone:                                          # never silent
            result.update(status="infra", why="the small test disk could not be thrown away: %s" % disk)
        return result


TEST_LINE = re.compile(r"^(\w+) \(([\w.]+)\)(?:\n.*?)? \.\.\. (ok|FAIL|ERROR|skipped.*|expected failure|unexpected success)$",
                       re.M)


def parse_tests(text):
    """unittest -v output -> ({test id: pass|fail|error|skipped}, tests run, [failed names])."""
    tests = {}
    for m in TEST_LINE.finditer(text):
        word = m.group(3)
        tests[m.group(2)] = {"ok": "pass", "FAIL": "fail", "ERROR": "error", "expected failure": "pass",
                             "unexpected success": "fail"}.get(word, "skipped")
    m = re.search(r"^Ran (\d+) tests? in", text, re.M)
    failed = re.findall(r"^(?:FAIL|ERROR): (\S+) \(", text, re.M)
    return tests, (int(m.group(1)) if m else 0), failed[:50]


def _test_op(tree, rel, names, timeout):
    tree = os.path.realpath(tree)
    rel = str(rel).replace("\\", "/")
    if rel.startswith("/") or ".." in rel.split("/") or not rel.endswith(".py"):
        return None, _result("infra", None, "the test file must be a relative .py path inside the tree")
    src = os.path.join(tree, rel)
    if not os.path.isfile(src) or os.path.islink(src):
        return None, _result("infra", None, "not an existing regular file")

    op = {"op": "test", "file": os.path.join("<box>", "tree", rel), "names": list(names)}

    def setup(box):
        op["file"] = os.path.join(box, "tree", rel)          # read by _run_box after setup, when it builds the args
        try:
            copy_tree(tree, os.path.join(box, "tree"))
        except TooBig as exc:
            return False, "tree too large to confine (%s)" % exc
        except TreeChanged as exc:
            return False, "the tree could not be copied into the box (%s)" % exc
        except OSError as exc:
            return False, "the tree could not be copied into the box (%s)" % exc.__class__.__name__
        return True, ""

    def cwd(box):
        return os.path.dirname(os.path.dirname(os.path.join(box, "tree", rel)))

    return (op, setup, cwd), None


def run_test_file(tree, rel, *, timeout):
    """Run one unittest file, copied into the box with its tree. -> Result + tests {id: outcome}, count, failed."""
    spec, err = _test_op(tree, rel, (), timeout)
    if err:
        return dict(err, tests={}, count=0, failed=[])
    op, setup, cwd = spec
    res = _run_box(op, timeout=timeout, setup=setup, cwd_for_child=cwd)
    tests, count, failed = parse_tests((res.get("out") or b"").decode("utf-8", "replace"))
    res.update(tests=tests, count=count, failed=failed)
    return res


def run_named_test(tree, rel, name, *, timeout):
    """Run one test (Class.test_name) of a unittest file in the box. -> Result + verdict (pass|fail|error|skipped|absent)."""
    if not re.fullmatch(r"[A-Za-z_][\w.]{0,200}", str(name)):
        return _result("infra", None, "not a test name", verdict="absent")
    spec, err = _test_op(tree, rel, (name,), timeout)
    if err:
        return dict(err, verdict="absent")
    op, setup, cwd = spec
    res = _run_box(op, timeout=timeout, setup=setup, cwd_for_child=cwd)
    tests, _count, _failed = parse_tests((res.get("out") or b"").decode("utf-8", "replace"))
    hit = [v for k, v in tests.items() if k == name or k.endswith("." + name)]
    res["verdict"] = hit[0] if hit else "absent"
    return res


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(prog="gt_confined", description="confined runs: read-only status commands")
    ap.add_argument("what", choices=("strays", "select"))
    a = ap.parse_args(argv)
    if a.what == "strays":
        rows = strays()
        for s in rows:
            print("pid %(pid)s  box %(box)s  age %(age_s)ss  %(comm)s" % s)
        print("%d live process(es) in confined boxes%s" % (len(rows), ": end them yourself (kill -9 <pids>), log out "
                                                          "or reboot; gt kills none" if rows else ""))
        return 0
    print(json.dumps(select(), sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
