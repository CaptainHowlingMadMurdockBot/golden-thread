#!/usr/bin/env python3
"""gt_anchor.py - anchor sessions and run windows (0.23.0, D2; design 27 anchor-sessions-and-t3).

    gt_anchor.py open --hours H [--runs N] [--usd X] [--run-usd Y] [--parallel P] [--cap-gb G]
                                [--ckpt-gb G] [--ckpt-files N]     from inside a Claude Code session (the anchor)
    gt_anchor.py close                     close the window (anywhere, no presence: it only takes away)
    gt_anchor.py status [--json]           the window, its slots and grants; grant-tamper check; 7-day checkpoint delete
    gt_anchor.py grants [--json]           drone plan grants
    gt_anchor.py approve GRANT_ID [--rounds R] [--per-unit N]    at a person's terminal: fresh factor + match number
    gt_anchor.py deny GRANT_ID
    gt_anchor.py restore WINDOW_ID/N [--yes]   a checkpoint: dry-run listing first, then a fresh factor
    gt_anchor.py pump                      core-only installs: run the review-loop tick while the window is open
    gt_anchor.py hook-line                 UserPromptSubmit: one counts-only line for the anchor session

Workers (bridge runner runs, Mission Control drones) start only through reserve(), called where `claude` is spawned.
A window is ONE per Mac and ends at its end time (12 h at most), when the anchor (the nearest `claude` ancestor of
`open`, bound by pid and start time) exits, or on close. `open` asks gt unlock's confirm_action("anchor_open") for a
fresh factor; the AUTHORITY issues the window id and end time and keeps a record bound to sha256(window id, end
time, caps, ceiling) and the anchor. reserve() asks confirmation_match() before every slot, so a window.json written
without the touch, or edited afterwards, gets no worker, and a closed window (every closer drops the record first)
cannot be reopened by editing the file. A daemon restart loses the records: open windows close (fails closed).

State: ~/.claude/golden-thread/mc/anchor/ (folder 700, files 600, atomic writes): anchor.lock (one flock for open,
close, every closing write and every slot change), window.json, slots.json, grants.json, checkpoints/, pump.lock,
alerts.jsonl. Never mc/ itself (gt_mc keeps roots/ and heads/ there).

Every open, close, grant decision and launch is a record in gt's execution journal (gt_exec_audit, ADR-52); a
launch whose record cannot be written is refused. Records never authorise anything: `status` compares each plan
grant's launch count and per-unit count with the journal and reports a mismatch as grant-tamper (the ADR-44(1)
limit: grants.json, like approvals.json, is protected by file permissions only).

Exit codes: 0 ok, 1 refused, 2 usage or unreadable input.
"""
import argparse
import datetime
import hashlib
import io
import json
import math
import os
import re
import secrets
import signal
import stat
import subprocess
import sys
import tarfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

try:
    import fcntl
except ImportError:                                         # Windows
    fcntl = None
try:
    import msvcrt
except ImportError:                                         # POSIX
    msvcrt = None

IS_WINDOWS = os.name == "nt"
VERSION = 1
MAX_HOURS = 12
MAX_PARALLEL = 7                                            # gt_drone MACHINE_CAP
MAX_ATTEMPTS = 3                                            # gt_mc MAX_ATTEMPTS
MAX_ROUNDS = 6
MAX_PER_UNIT = MAX_ATTEMPTS * MAX_ROUNDS                    # 18, the authority's bound too
ATTACH_WAIT = 60                                            # a reserved slot with no attach in this long is released
DEFAULT_CAPS = {"runs": 20, "usd": 10.0, "run_usd": 2.0, "parallel": 2, "cap_gb": 10.0, "ckpt_gb": 2.0,
                "ckpt_files": 200000}
CAP_KEYS = ("parallel", "runs", "usd", "run_usd", "cap_gb", "ckpt_gb", "ckpt_files")
CHECKPOINT_KEEP_DAYS = 7
PUMP_TIMEOUT = 120
PUMP_PACE = 60
SERVE_PACE = 60
LOCK_WAIT = 30.0
WINDOW_ID_RE = re.compile(r"\A[0-9a-f]{16}\Z")
SLOT_ID_RE = re.compile(r"\A[0-9a-f]{16}\Z")
HEX64_RE = re.compile(r"\A[0-9a-f]{64}\Z")
RUN_RE = re.compile(r"\Arun-[0-9a-f]{16}\Z")
UNIT_RE = re.compile(r"\A[a-z][a-z0-9_]{0,30}\Z")           # gt_drone's unit names
DRONE_RUN_RE = re.compile(r"\A\d{1,6}-\d{1,16}\Z")          # gt_drone's run ids
ROOT_KEY_RE = re.compile(r"\A[0-9a-f]{24}\Z")
GRANT_ID_RE = re.compile(r"\Aplan:([0-9a-f]{64}):([0-9a-f]{16}):([1-9][0-9]{0,5})\Z")
KINDS = ("runner", "drone")
# What a worker gets without asking, and what needs an approved effect (design 27 3.2, 3.3).
BASE_TOOLS = {"runner": frozenset({"Bash", "Read", "Edit", "Write"}),
              "drone": frozenset({"Read", "Grep", "Glob", "Write:own"})}
EFFECT_TOOLS = {"runner": frozenset({"net", "WebFetch", "WebSearch"}),
                "drone": frozenset({"Edit:plan", "Write:plan"})}
LIVE_STATES = ("reserved", "running")
PS = "/bin/ps"
PS_ENV = {"LC_ALL": "C", "TZ": "UTC", "PATH": "/usr/bin:/bin"}
# lsof is /usr/sbin/lsof on macOS and /usr/bin/lsof on most Linux; only these fixed system paths are tried, never PATH
LSOF = next((p for p in ("/usr/sbin/lsof", "/usr/bin/lsof") if os.path.exists(p)), "/usr/sbin/lsof")
NEVER_KILL = (0, 1)
# A throwaway test home lies strictly under one of these fixed system temp roots (never derived from TMPDIR) and is not
# the account's own home: the bridge's rule (gt_bridge.is_test_home), reused so the two never disagree (D2 review L6).
TEMP_ROOTS = ("/tmp", "/private/tmp", "/var/folders", "/private/var/folders")
UNLOCK_TEST_VARS = ("GT_UNLOCK_HOME", "GT_UNLOCK_TEST_SERVER_PID", "GT_UNLOCK_STDIN_ANSWERS")
MATCH_TRIES = 3                                             # confirmation_match: an unknown answer (a timeout) is retried
MATCH_RETRY_GAP = 1.0
CKPT_CHUNK = 1 << 20                                        # checkpoint files are streamed in 1 MB reads
CKPT_KEEPALIVE = 10.0                                       # a reserved slot is refreshed this often during a checkpoint


class Refused(Exception):
    def __init__(self, msg, code="refused"):
        super().__init__(msg)
        self.code = code


# ---------------------------------------------------------------- paths and files
def home():
    return os.path.expanduser("~")


def state_dir(h=None):
    return os.path.join(h or home(), ".claude", "golden-thread", "mc", "anchor")


def _p(name, h=None):
    return os.path.join(state_dir(h), name)


def _private_dir(path):
    """Create `path` (700) when missing; refuse a link or a folder that is not this user's private folder."""
    if not os.path.lexists(path):
        os.makedirs(path, mode=0o700, exist_ok=True)
        if not IS_WINDOWS:
            os.chmod(path, 0o700)
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise Refused("%s is not a folder (a link?)" % path, "unsafe")
    if not IS_WINDOWS:
        if st.st_uid != os.getuid():
            raise Refused("%s is not this account's" % path, "unsafe")
        if st.st_mode & 0o077:
            os.chmod(path, 0o700)
    return path


def ensure_state(h=None):
    """The anchor state folder, and mc/ above it, each created 700 (gt_drone's drones/ lives in mc/ too)."""
    sd = state_dir(h)
    if not os.path.lexists(os.path.dirname(sd)):
        _private_dir(os.path.dirname(sd))
    return _private_dir(sd)


def write_json(path, data):
    """Atomic: a private temp file beside it (never through a link), fsync, rename."""
    d = os.path.dirname(path)
    tmp = os.path.join(d, ".%s.%d.%s.tmp" % (os.path.basename(path), os.getpid(), secrets.token_hex(4)))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0),
                 0o600)
    try:
        os.write(fd, (json.dumps(data, sort_keys=True, indent=1) + "\n").encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)
    try:
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_json(path, default=None, cap=4 * 1024 * 1024):
    """-> the parsed file, or `default` when it is missing, a link, too big or does not parse."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    except OSError:
        return default
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > cap:
            return default
        raw = b""
        while True:
            chunk = os.read(fd, 1 << 20)
            if not chunk:
                break
            raw += chunk
        return json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError, RecursionError):
        return default
    finally:
        os.close(fd)


class Lock(object):
    """An exclusive flock (msvcrt on Windows) on a file in the state folder. Blocking up to `wait` s, or
    non-blocking (wait=0: Refused("busy") at once when held)."""

    def __init__(self, name="anchor.lock", h=None, wait=LOCK_WAIT):
        self.path, self.wait, self.fd = _p(name, h), wait, None
        self.h = h

    def __enter__(self):
        ensure_state(self.h)
        self.fd = os.open(self.path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
        deadline = time.monotonic() + self.wait
        while True:
            try:
                if fcntl is not None:
                    fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                else:
                    msvcrt.locking(self.fd, msvcrt.LK_NBLCK, 1)
                return self
            except OSError:
                if time.monotonic() >= deadline:
                    os.close(self.fd)
                    self.fd = None
                    raise Refused("the anchor state is busy (another gt_anchor holds %s)"
                                  % os.path.basename(self.path), "busy")
                time.sleep(0.05)

    def __exit__(self, *exc):
        try:
            if fcntl is not None:
                fcntl.flock(self.fd, fcntl.LOCK_UN)
            else:
                try:
                    os.lseek(self.fd, 0, 0)
                    msvcrt.locking(self.fd, msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
        finally:
            os.close(self.fd)
            self.fd = None


def alert(event, h=None, **fields):
    """One line in alerts.jsonl and on stderr. Never raises."""
    rec = dict(fields, event=event, at=time.time())
    try:
        ensure_state(h)
        fd = os.open(_p("alerts.jsonl", h), os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0),
                     0o600)
        with os.fdopen(fd, "a", newline="\n") as fh:
            fh.write(json.dumps(rec, sort_keys=True) + "\n")
    except Exception:                                      # noqa: BLE001
        pass
    try:
        sys.stderr.write("gt_anchor alert: %s %s\n" % (event, json.dumps(fields, sort_keys=True)[:300]))
    except Exception:                                      # noqa: BLE001
        pass


# ---------------------------------------------------------------- the journal (ADR-52)
def _audit():
    import gt_exec_audit
    return gt_exec_audit


def journal(words, status="ok", detail=None):
    """One begin record (surface "mc", argv ["gt-anchor", ...words]) and its finish. -> the audit id. Raises
    gt_exec_audit.AuditUnavailable when the journal cannot be written (the caller refuses)."""
    A = _audit()
    aid = A.begin("mc", {}, "gt-anchor", {"method": "none"}, None, ["gt-anchor"] + [str(w) for w in words], "/")
    try:
        A.finish(aid, status, detail=detail)
    except A.AuditUnavailable:
        pass
    return aid


def journal_or_refuse(words, status="ok", detail=None):
    try:
        A = _audit()
    except Exception as e:                                 # noqa: BLE001
        raise Refused("the execution journal cannot be loaded (%s): nothing starts" % type(e).__name__, "journal")
    try:
        return journal(words, status, detail)
    except A.AuditUnavailable as e:
        raise Refused("the execution journal cannot be written (%s): nothing starts" % e, "journal")


# ---------------------------------------------------------------- processes
def is_claude_info(info):
    """classify's nearest-claude rule: the process's command name (or argv[0]) is `claude`."""
    try:
        import gt_unlockd
        return gt_unlockd._is_claude(info)
    except Exception:                                      # noqa: BLE001
        comm = os.path.basename(str((info or {}).get("comm") or "")).lower()
        return comm in ("claude", "claude.exe")


# P5 M4 (0.23.0): the walk goes to the root, at most this many links -- the unlock authority's rule (gt_unlockd
# CHAIN_LIMIT, D2 review M1). The old 12-link walk let a nest of shells hide a `claude` ancestor.
CHAIN_LIMIT = 256


def ancestry_to_root(pid=None):
    """-> (chain, why_not): the kernel's ancestry of `pid` (default: this process), [self, parent, ...]. `why_not` is
    None when the walk reached the root within CHAIN_LIMIT links, else the reason it did not: the chain is cut
    (longer than the limit) or, on POSIX, a parent could not be read before the root (P5 M5: a shortened chain must not
    count as a clean one). On Windows a parent that has exited ends a chain normally, so only the cut applies there."""
    import gt_ipc
    chain = gt_ipc.ancestry(pid or os.getpid(), limit=CHAIN_LIMIT + 1)
    if not chain:
        return chain, "this process could not be read"
    if len(chain) > CHAIN_LIMIT:
        return chain[:CHAIN_LIMIT], "its chain of parents is longer than %d links and never reaches the root (cut)" \
            % CHAIN_LIMIT
    last = chain[-1]
    if os.name != "nt" and last.get("ppid") not in (0, 1) and last.get("pid") not in (0, 1):
        return chain, "parent %s of pid %s could not be read, so the chain does not reach the root" % (
            last.get("ppid"), last.get("pid"))
    return chain, None


def find_anchor(pid=None, is_claude=None):
    """-> {pid, start} of the nearest `claude` ancestor of `pid` (default: this process), or None. Its start time
    is gt_ipc's (the one the unlock authority binds). The walk goes up to CHAIN_LIMIT links (P5 M4)."""
    is_claude = is_claude or is_claude_info
    chain, _why = ancestry_to_root(pid)
    for info in chain[1:]:
        if is_claude(info):
            return {"pid": info["pid"], "start": info["start"]}
    return None


def agent_ancestor_or_refuse(is_claude=None):
    """For a decision a person makes (approve/deny a plan grant): Refused("agent") when this process has a `claude`
    ancestor, or when its chain is cut or does not reach the root (P5 M4/M5: then no ancestor test can be trusted).
    LIMIT: a process that double-forks is re-parented to the root and passes this check and the authority's alike;
    the match number typed at the controlling terminal (L4) is what such a process still lacks."""
    is_claude = is_claude or is_claude_info
    try:
        chain, why = ancestry_to_root()
    except Exception as e:                                 # noqa: BLE001 -- cannot tell: no decision
        why, chain = "its parents cannot be read (%s)" % type(e).__name__, []
    for info in chain[1:]:
        if is_claude(info):
            raise Refused("a plan grant is decided by a person at their own terminal, not from inside an agent "
                          "session (pid %s is a claude ancestor of this process); nothing changed" % info["pid"],
                          "agent")
    if why:
        raise Refused("this process's ancestry cannot be trusted: %s, so a person cannot be told from an agent; "
                      "nothing changed" % why, "agent")


def anchor_alive(anchor):
    import gt_ipc
    try:
        return bool(gt_ipc.alive(int(anchor["pid"]), anchor["start"]))
    except Exception:                                      # noqa: BLE001
        return False


def started(pid):
    """The start time `ps` gives a live pid (C locale, UTC: the spelling the runner, gt_drone and Claude Code use),
    '' when there is none."""
    try:
        pid = int(pid)
        if pid <= 0 or pid > 2 ** 31 - 1:
            return ""
        return subprocess.run([PS, "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=10,
                              env=PS_ENV).stdout.strip()
    except (OSError, subprocess.SubprocessError, ValueError, TypeError):
        return ""


def pid_alive(pid, start):
    """True while `pid` runs with that ps start time."""
    return bool(start) and started(pid) == start


def _proc_table():
    try:
        rows = subprocess.run([PS, "-axo", "pid=,ppid=,lstart="], capture_output=True, text=True, timeout=10,
                              env=PS_ENV).stdout.splitlines()
    except (OSError, subprocess.SubprocessError):
        rows = []
    procs = {}
    for row in rows:
        f = row.split(None, 2)
        if len(f) == 3 and f[0].isdigit() and f[1].isdigit():
            procs[int(f[0])] = (int(f[1]), f[2].strip())
    return procs


# ---------------------------------------------------------------- work roots and the kill
def _test_home():
    """True only for a throwaway test home: HOME, resolved, lies strictly under a fixed system temp root and is not
    this account's own home folder nor inside it (gt_bridge.is_test_home's rule). Any other HOME, a relocated real
    one included, is a real home: the test switches below never apply there."""
    try:
        import pwd
        h = os.path.realpath(home())
        real = os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir)
    except Exception:                                      # noqa: BLE001 - Windows (no pwd): never a test home
        return False
    if h == real or h.startswith(real + os.sep):
        return False
    return any(h.startswith(os.path.realpath(r) + os.sep) for r in TEMP_ROOTS)


def scrub_unlock_test_env():
    """Outside a throwaway test home, drop gt unlock's test switches from this process's environment: they could point
    a confirmation at another authority (as gt_bridge.require_presence does). -> the names dropped."""
    if _test_home():
        return []
    gone = [n for n in UNLOCK_TEST_VARS if n in os.environ]
    for n in gone:
        os.environ.pop(n, None)
    return gone


def drones_dir(h=None):
    return os.path.join(h or home(), ".claude", "golden-thread", "mc", "drones")


TMP_BASE = "/private/tmp" if sys.platform == "darwin" else "/tmp"      # as gt_bridge_runner.TMP_BASE (Linux and WSL2: /tmp)


def runner_roots():
    """The runner's fixed work root and its private gt-bridge-* siblings (gt_bridge_runner.work_root)."""
    base = TMP_BASE
    out = [os.path.join(base, "gt-bridge")]
    try:
        out += sorted(os.path.join(base, n) for n in os.listdir(base) if n.startswith("gt-bridge-"))
    except OSError:
        pass
    return out


def claude_tmp_root():
    t = os.environ.get("GT_ANCHOR_TEST_TMP") if _test_home() else None
    return t or TMP_BASE + "/claude-%d" % (os.getuid() if not IS_WINDOWS else 0)


def known_roots(h=None):
    """(runner roots, drone root of home `h`). A throwaway test home may add runner roots with GT_ANCHOR_TEST_ROOTS
    (os.pathsep-separated); the real home never reads it."""
    roots = runner_roots()
    if _test_home() and os.environ.get("GT_ANCHOR_TEST_ROOTS"):
        roots = roots + [r for r in os.environ["GT_ANCHOR_TEST_ROOTS"].split(os.pathsep) if r]
    return roots, drones_dir(h)


def _root_private(root):
    """The runner's own checks on a root (gt_bridge_runner.private_dir): owned by this user, mode 700, not a link."""
    try:
        st = os.lstat(root)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        return False
    if IS_WINDOWS:
        return True
    return st.st_uid == os.getuid() and not st.st_mode & 0o077


def folder_ok(folder, roots=None):
    """-> (resolved folder, kind) when `folder` may be swept, else (None, why). Resolved ONCE; that one value is
    used for the check and the kill. A runner folder is run-<16 hex> directly in a runner root; a drone folder is
    <drones>/<24 hex>/<unit>/<run id>. Each root must be this user's, mode 700, not a link."""
    if not isinstance(folder, str) or not folder:
        return None, "no folder recorded"
    real = os.path.realpath(folder)
    rroots, droot = roots if roots is not None else known_roots()
    if RUN_RE.match(os.path.basename(real)):
        for r in rroots:
            if os.path.islink(r) or not _root_private(r):
                continue
            if os.path.dirname(real) == os.path.realpath(r) and os.path.join(os.path.realpath(r), os.path.basename(real)) == real:
                return real, "runner"
        return None, "not a run folder in a private runner root"
    if droot and _root_private(droot):
        rd = os.path.realpath(droot)
        rel = os.path.relpath(real, rd).replace(os.sep, "/")
        parts = rel.split("/")
        if (len(parts) == 3 and ROOT_KEY_RE.match(parts[0]) and UNIT_RE.match(parts[1])
                and DRONE_RUN_RE.match(parts[2]) and os.path.join(rd, *parts) == real):
            return real, "drone"
    return None, "not a run folder in a known work root"


def temp_folder_for(real_folder):
    """Claude Code's own temp folder for a run in `real_folder` (gt_bridge_runner.own_temp): derived, never read."""
    return os.path.join(claude_tmp_root(), real_folder.replace("/", "-"))


def _lsof_sweep(dirs, never, status=None):
    """Kill every process whose working folder is inside `dirs`, 3 passes. -> pids killed. `status` (a dict) gets
    "lsof": False when lsof could not run (commands are then found by the tree only)."""
    hit_all = []
    for _ in range(3):
        try:
            out = subprocess.run([LSOF, "-nP", "-a", "-d", "cwd", "-Fpn"], capture_output=True, text=True,
                                 timeout=30).stdout
        except (OSError, subprocess.SubprocessError):
            if status is not None:
                status["lsof"] = False
            return hit_all
        cur, hit = None, False
        for line in out.splitlines():
            if line[:1] == "p" and line[1:].isdigit():
                cur = int(line[1:])
            elif line[:1] == "n" and cur is not None and cur not in never and \
                    any(line[1:] == d or line[1:].startswith(d + os.sep) for d in dirs):
                try:
                    os.kill(cur, signal.SIGKILL)
                    hit = True
                    hit_all.append(cur)
                except OSError:
                    pass
        if not hit:
            break
        time.sleep(0.2)
    return hit_all


def kill_tree_and_folder(pid, start, folder, temp_folder=None, roots=None, h=None, spare=None):
    """The runner's kill_run, in core: kill `pid` (same ps start time) and every process below it (each start time
    checked again), then every process whose working folder is inside the run folder (and Claude's own temp folder
    for it), 3 passes; never pid 0, 1 or this process. Claude Code starts each Bash command in a process group of
    its own and a dead claude's commands belong to pid 1, so a group kill would miss them. A folder that fails the
    rules (folder_ok) gets the tree kill only, and an alert. `spare` = (pid, start) of the slot's live ward: never
    killed here (a drone's supervisor works in the run folder and must live to settle; D2 review M5).
    -> {"killed": [...], "folder": bool, "why": str|None}"""
    never = set(NEVER_KILL) | {os.getpid()}
    if spare and isinstance(spare[0], int) and not isinstance(spare[0], bool) and pid_alive(spare[0], spare[1]):
        never.add(spare[0])
    procs = _proc_table()
    tree = []
    if isinstance(pid, int) and not isinstance(pid, bool) and pid not in never and start and \
            procs.get(pid, (0, ""))[1] == start:
        tree, i = [pid], 0
        while i < len(tree):
            tree += [q for q, (pp, _s) in procs.items() if pp == tree[i] and q not in tree]
            i += 1
    killed = []
    for q in tree:
        if q not in never and started(q) == procs[q][1]:
            try:
                os.kill(q, signal.SIGKILL)
                killed.append(q)
            except OSError:
                pass
    real, why = folder_ok(folder, roots if roots is not None else known_roots(h))
    if real is None:
        if folder:
            alert("sweep-folder-refused", h, folder=str(folder)[:300], why=why)
        return {"killed": killed, "folder": False, "why": why}
    dirs = [real]
    if temp_folder is not None:
        want = temp_folder_for(real)
        troot = claude_tmp_root()
        if os.path.realpath(temp_folder) == os.path.realpath(want) and _root_private(troot) \
                and not os.path.islink(want):
            dirs.append(os.path.realpath(want))
        else:
            alert("sweep-temp-refused", h, folder=str(temp_folder)[:300])
    st = {"lsof": True}
    killed += _lsof_sweep(dirs, never, st)
    return {"killed": killed, "folder": True, "why": None, "lsof": st["lsof"]}


# ---------------------------------------------------------------- the window
def _num(v, kind):
    """kind "int": an int; "num": an int or a float. Either way a bool, NaN, infinity, or an int too large for a float
    (10**400) is refused (as gt_judge.safe_number; never an OverflowError)."""
    if isinstance(v, bool) or not isinstance(v, int if kind == "int" else (int, float)):
        return False
    try:
        return math.isfinite(float(v))
    except (OverflowError, ValueError):
        return False


def window_shape_ok(w):
    if not isinstance(w, dict) or w.get("v") != VERSION:
        return False
    if not (isinstance(w.get("window_id"), str) and WINDOW_ID_RE.match(w["window_id"])):
        return False
    a = w.get("anchor")
    if not (isinstance(a, dict) and _num(a.get("pid"), "int") and isinstance(a.get("start"), str)):
        return False
    if not (_num(w.get("ends_at"), "int") and _num(w.get("opened_at"), "num")):
        return False
    caps = w.get("caps")
    if not isinstance(caps, dict) or set(caps) != set(CAP_KEYS):
        return False
    if not all(_num(caps[k], "int" if k in ("parallel", "runs", "ckpt_files") else "num") for k in CAP_KEYS):
        return False
    c = w.get("ceiling")
    if not (isinstance(c, dict) and set(c) == {"allow", "deny"} and all(isinstance(c[k], list) for k in c)):
        return False
    if w.get("closed_at") is not None and not _num(w.get("closed_at"), "num"):
        return False
    return True


def read_window(h=None):
    """-> window.json, None when there is none, or {"_damaged": True} when it is there but unreadable."""
    path = _p("window.json", h)
    w = read_json(path)
    if w is None and os.path.lexists(path):
        return {"_damaged": True}
    return w


def why_not_ok(w, now=None):
    """-> None when the window `w` is open, else the reason it is (or must be) closed."""
    if w is None:
        return "none"
    if not window_shape_ok(w):
        return "damaged"
    if w.get("closed_at") is not None:
        return "closed"
    if (now or time.time()) >= w["ends_at"]:
        return "expired"
    if not anchor_alive(w["anchor"]):
        return "anchor-gone"
    return None


def window_ok(window_id=None, h=None, now=None):
    """Only reads; a failed read means False. True while the window is open (not closed, before its end, its anchor
    alive with the same start time) and, when `window_id` is given, it is that window."""
    try:
        w = read_window(h)
        if why_not_ok(w, now) is not None:
            return False
        return window_id is None or w["window_id"] == window_id
    except Exception:                                      # noqa: BLE001
        return False


def digest_of(w):
    import gt_unlock_policy as P
    return P.window_digest(w["window_id"], w["ends_at"], w["caps"], w["ceiling"])


def _match_with_retry(cl, window_id, digest, anchor, tries=None, gap=None, sleep=time.sleep):
    """confirmation_match, an unknown answer (None: the authority unreachable, a timeout) retried up to MATCH_TRIES times
    in all (D2 review L7): one slow answer no longer closes the window and sweeps every worker. -> True, False, or None
    when it stayed unknown (the caller then closes: it fails closed). A restart of the authority loses its records, so
    a window closes at the next reserve after a restart (accepted: no worker starts meanwhile, running ones carry on
    until their ward's next check of window_ok, which reads only the file)."""
    tries = MATCH_TRIES if tries is None else tries
    gap = MATCH_RETRY_GAP if gap is None else gap
    for i in range(max(1, tries)):
        try:
            r = cl.confirmation_match(window_id, digest, anchor)
        except Exception:                                  # noqa: BLE001 - unknown
            r = None
        if r is True or r is False:
            return r
        if i + 1 < tries:
            sleep(gap)
    return None


class _Client(object):
    """The unlock authority, through gt_unlock_client from beside this file."""

    def _cl(self):
        scrub_unlock_test_env()     # core's unlock test switches never apply to a real home
        import gt_unlock_client
        return gt_unlock_client

    def confirm(self, action, fields, ceiling=None):
        cl = self._cl()
        return cl.confirm(action, fields, ceiling=ceiling, answer=cl.tty_answer)

    def confirmation_match(self, window_id, digest, anchor):
        """-> True, False, or None when the authority could not answer (unreachable, a timeout): unknown."""
        cl = self._cl()
        f = getattr(cl, "confirmation_match_state", None)
        if f is not None:
            return f(window_id, digest, anchor)
        return cl.confirmation_match(window_id, digest, anchor)

    def confirmation_drop(self, window_id):
        return self._cl().confirmation_drop(window_id)

    def confirmation_drop_all(self):
        f = getattr(self._cl(), "confirmation_drop_all", None)
        return f() if f is not None else None


def client():
    return _Client()


# ---------------------------------------------------------------- dropping the authority's record (every closer)
DROP_ALL = "*"      # a pending drop of EVERY record (a damaged window whose id is lost; one window per Mac)


def _pending_drops(h=None):
    d = read_json(_p("drop-pending.json", h))
    ids = d.get("ids") if isinstance(d, dict) else None
    return [x for x in ids if isinstance(x, str) and (WINDOW_ID_RE.match(x) or x == DROP_ALL)] \
        if isinstance(ids, list) else []


def _set_pending_drops(ids, h=None):
    ids = sorted(set(ids))
    if ids:
        write_json(_p("drop-pending.json", h), {"v": VERSION, "ids": ids})
    else:
        _rm(_p("drop-pending.json", h))


def _drop_record(window_id, cl, h=None):
    """Under anchor.lock: drop the authority's record of `window_id`. A drop that cannot reach the authority (None,
    or an error) leaves a drop-pending mark that every closer and `status` retry, and that reserve refuses (D2 review
    M3). `window_id` DROP_ALL drops every record (no presence; re-check N3). -> True when the authority answered
    (dropped, or had none)."""
    if not (isinstance(window_id, str) and (WINDOW_ID_RE.match(window_id) or window_id == DROP_ALL)):
        return False
    try:
        c = cl or client()
        if window_id == DROP_ALL:
            f = getattr(c, "confirmation_drop_all", None)
            r = f() if f is not None else None
        else:
            r = c.confirmation_drop(window_id)
    except Exception:                                      # noqa: BLE001 - closing never waits on the authority
        r = None
    pend = _pending_drops(h)
    if r is None:
        if window_id not in pend:
            _set_pending_drops(pend + [window_id], h)
        alert("confirmation-drop-failed", h, window=window_id)
        return False
    if window_id in pend:
        _set_pending_drops([x for x in pend if x != window_id], h)
    return True


def _retry_drops_locked(cl, h=None):
    """Under anchor.lock: retry every drop-pending record. -> the ids still pending."""
    for wid in _pending_drops(h):
        _drop_record(wid, cl, h)
    return _pending_drops(h)


def retry_pending_drops(cl=None, h=None, wait=2.0):
    """Retry the drop-pending records (status calls it). A busy lock is skipped: the next closer retries."""
    if not _pending_drops(h):
        return []
    try:
        with Lock(h=h, wait=wait):
            return _retry_drops_locked(cl, h)
    except Refused:
        return _pending_drops(h)


def _damaged_window_ids(raw_path, h=None):
    """The window ids a damaged window.json may still be bound to: slots.json's, and any 16-hex window_id spelled in the
    damaged bytes themselves. Each is dropped, so putting the saved file back gets no slot (D2 review M3)."""
    ids = []
    s = read_json(_p("slots.json", h))
    if isinstance(s, dict) and isinstance(s.get("window_id"), str) and WINDOW_ID_RE.match(s["window_id"]):
        ids.append(s["window_id"])
    try:
        fd = os.open(raw_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        try:
            raw = os.read(fd, 1 << 20).decode("utf-8", "replace")
        finally:
            os.close(fd)
        ids += re.findall(r'"window_id"\s*:\s*"([0-9a-f]{16})"', raw)
    except OSError:
        pass
    return list(dict.fromkeys(ids))


def bridge_home(h=None):
    return os.environ.get("BRIDGE_HOME") or os.path.join(h or home(), ".agent-bridge")


def keepawake_path(h=None):
    return os.path.join(bridge_home(h), "run-window")


def _keepawake_write(ends_at):
    d = bridge_home()
    if not os.path.isdir(d) or os.path.islink(d):
        return False
    try:
        tmp = os.path.join(d, ".run-window.%d.tmp" % os.getpid())
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "w", newline="\n") as fh:
            fh.write(str(int(ends_at)))
        os.replace(tmp, keepawake_path())
        return True
    except OSError:
        return False


def _keepawake_remove(h=None):
    try:
        os.unlink(keepawake_path(h))
    except OSError:
        pass


def runner_limits():
    """The caps runner.json allows (authority only shrinks): {key: limit} for what it names."""
    c = read_json(os.path.join(bridge_home(), "runner.json"), {}) or {}
    out = {}
    if _num(c.get("max_budget_usd"), "num") and c["max_budget_usd"] > 0:
        out["run_usd"] = float(c["max_budget_usd"])
    if _num(c.get("max_daily_usd"), "num") and c["max_daily_usd"] > 0:
        out["usd"] = float(c["max_daily_usd"])
    if _num(c.get("max_requests_per_day"), "int") and c["max_requests_per_day"] > 0:
        out["runs"] = int(c["max_requests_per_day"])
    ceil = c.get("ceiling")
    if isinstance(ceil, dict):
        out["ceiling"] = {"allow": [x for x in ceil.get("allow") or [] if isinstance(x, str)][:64],
                          "deny": [x for x in ceil.get("deny") or [] if isinstance(x, str)][:64]}
    return out


def clamp_caps(hours, caps):
    """-> (hours, caps, notes). Refuses what the design forbids; clamps to runner.json's limits (only down)."""
    try:
        hours = float(hours)
    except (TypeError, ValueError):
        raise Refused("--hours must be a number", "usage")
    if not 0 < hours <= MAX_HOURS:
        raise Refused("--hours must be more than 0 and at most %d" % MAX_HOURS, "usage")
    hours = round(hours, 2)
    c = dict(DEFAULT_CAPS)
    for k, v in (caps or {}).items():
        if v is not None:
            c[k] = v
    try:
        for k in ("parallel", "runs", "ckpt_files"):
            c[k] = int(c[k])
        for k in ("usd", "run_usd", "cap_gb", "ckpt_gb"):
            c[k] = round(float(c[k]), 2)
    except (TypeError, ValueError):
        raise Refused("the caps must be numbers", "usage")
    if not 1 <= c["parallel"] <= MAX_PARALLEL:
        raise Refused("--parallel must be from 1 to %d" % MAX_PARALLEL, "usage")
    if c["runs"] < 1:
        raise Refused("--runs must be at least 1", "usage")
    if c["usd"] <= 0 or c["run_usd"] <= 0 or c["cap_gb"] <= 0 or c["ckpt_gb"] <= 0 or c["ckpt_files"] < 1:
        raise Refused("--usd, --run-usd, --cap-gb, --ckpt-gb and --ckpt-files must be more than 0", "usage")
    notes = []
    lim = runner_limits()
    for k in ("usd", "run_usd", "runs"):
        if k in lim and c[k] > lim[k]:
            notes.append("%s lowered from %s to runner.json's %s" % (k, c[k], lim[k]))
            c[k] = int(lim[k]) if k == "runs" else round(lim[k], 2)
    if c["run_usd"] > c["usd"]:
        c["run_usd"] = c["usd"]
    if c["ckpt_gb"] > c["cap_gb"]:
        c["ckpt_gb"] = c["cap_gb"]
    return hours, c, notes


def _fields(hours, c):
    def num(v):
        return ("%.2f" % v).rstrip("0").rstrip(".") if isinstance(v, float) else str(v)
    f = {"hours": num(hours), "runs": num(c["runs"]), "usd": num(c["usd"]), "run_usd": num(c["run_usd"]),
         "parallel": num(c["parallel"]), "cap_gb": num(c["cap_gb"]), "ckpt_gb": num(c["ckpt_gb"]),
         "ckpt_files": num(c["ckpt_files"])}
    return f


def _lockdown_level():
    try:
        import gt_lockdown
        return str(gt_lockdown.current())
    except Exception:                                      # noqa: BLE001
        return "unknown"


def _new_slots(window_id):
    return {"window_id": window_id, "runs_used": 0, "usd_spent": 0.0, "usd_reserved": 0.0, "slots": {}}


def read_slots(window_id, h=None):
    s = read_json(_p("slots.json", h))
    if not (isinstance(s, dict) and s.get("window_id") == window_id and isinstance(s.get("slots"), dict)
            and _num(s.get("runs_used"), "int") and _num(s.get("usd_spent"), "num")
            and _num(s.get("usd_reserved"), "num")):
        return None
    return s


def open_window(hours, caps=None, cl=None, is_claude=None, h=None, out=None):
    """Open the run window from inside a Claude Code session. -> the new window.json. Raises Refused."""
    out = out or sys.stdout
    cl = cl or client()
    anchor = find_anchor(is_claude=is_claude)
    if anchor is None:
        raise Refused("run `gt_anchor.py open` from inside a Claude Code session: that session becomes the anchor",
                      "no-anchor")
    hours, c, notes = clamp_caps(hours, caps)
    ceiling = runner_limits().get("ceiling") or {"allow": [], "deny": []}
    with Lock(h=h):
        w = read_window(h)
        why = why_not_ok(w)
        if why is None:
            raise Refused("one window per Mac: window %s is open until %s; close it first"
                          % (w["window_id"], _clock_text(w["ends_at"])), "one-window")
        _close_locked(why if why not in ("none", "closed") else "replaced", h=h, cl=cl, do_sweep=False)
        if DROP_ALL in _pending_drops(h):                 # retried by the close above and still pending: a later
            raise Refused("an earlier damaged window's records could not be dropped by gt unlock (it did not answer); "
                          "nothing was opened. Start it (gt_unlock.py daemon start) and run gt_anchor.py status, "
                          "then open again", "drop-pending")   # retry would drop the NEW window's record (N7)
        sweep(h=h, locked=True, every=True)
        delete_old_checkpoints(h)
        aid_words = ["open-request"] + ["%s=%s" % (k, v) for k, v in sorted(_fields(hours, c).items())]
        journal_or_refuse(aid_words)
    for n in notes:
        out.write("note: %s\n" % n)
    res = cl.confirm("anchor_open", _fields(hours, c), ceiling=ceiling)
    if not isinstance(res, dict) or res.get("confirmed") is not True:
        raise Refused("the run window was not confirmed (%s); nothing was opened"
                      % ((res or {}).get("message") or (res or {}).get("code") or "no"), "not-confirmed")
    wid, ends_at, anchor_d = res.get("window_id"), res.get("ends_at"), res.get("anchor")
    if not (isinstance(wid, str) and WINDOW_ID_RE.match(wid) and _num(ends_at, "int")
            and isinstance(anchor_d, dict)):
        raise Refused("the unlock authority's answer is not a run window; nothing was opened", "bad-reply")
    if anchor_d.get("pid") != anchor["pid"] or anchor_d.get("start") != anchor["start"]:
        cl.confirmation_drop(wid)
        raise Refused("the unlock authority saw another session as the anchor; nothing was opened", "anchor-mismatch")
    with Lock(h=h):
        w = read_window(h)
        if why_not_ok(w) is None:
            cl.confirmation_drop(wid)
            raise Refused("another window opened meanwhile; nothing was opened", "one-window")
        new = {"v": VERSION, "window_id": wid, "anchor": {"pid": anchor["pid"], "start": anchor["start"]},
               "opened_at": time.time(), "ends_at": int(ends_at), "caps": dict(res.get("caps") or {}),
               "ceiling": res.get("ceiling") or ceiling, "lockdown_level": _lockdown_level(),
               "factor": ",".join(res.get("factors") or []), "closed_at": None, "close_reason": None}
        if not window_shape_ok(new) or digest_of(new) != res.get("digest"):
            cl.confirmation_drop(wid)
            raise Refused("the unlock authority's run window does not check out; nothing was opened", "bad-reply")
        write_json(_p("window.json", h), new)
        write_json(_p("slots.json", h), _new_slots(wid))
        _keepawake_write(ends_at)
        try:
            journal(["open", "window=%s" % wid, "ends_at=%d" % int(ends_at)])
        except Exception:                                  # noqa: BLE001 - the request was journaled before the touch
            alert("journal-open-failed", h, window=wid)
    return new


def _clock_text(t):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(t))


def printable_path(p):
    """A path for a person to read: every character outside printable ASCII shown as ?, at most 200 characters."""
    return re.sub(r"[^\x20-\x7e]", "?", str(p or "?"))[:200]


def _close_locked(reason, window_id=None, h=None, cl=None, do_sweep=True):
    """Under anchor.lock: close the window if it is still open and (when given) still `window_id`. Every closer
    drops the authority's record BEFORE it writes closed_at; a drop that cannot reach the authority is marked
    drop-pending and retried by every closer. A damaged window.json is moved aside and every window id it may still
    be bound to (slots.json's, and any spelled in the damaged bytes) is dropped. -> True when it closed one."""
    _retry_drops_locked(cl, h)
    w = read_window(h)
    if w is None:
        return False
    if not window_shape_ok(w):
        if os.path.lexists(_p("window.json", h)):
            for wid in _damaged_window_ids(_p("window.json", h), h):
                _drop_record(wid, cl, h)
            _drop_record(DROP_ALL, cl, h)         # and every record: the id may be lost with slots.json (N3)
            dam = _p("window.json.damaged-%d-%s" % (int(time.time()), secrets.token_hex(3)), h)
            try:
                os.replace(_p("window.json", h), dam)
            except OSError:
                pass
            alert("window-damaged", h, moved_to=os.path.basename(dam))
            _keepawake_remove(h)
            if do_sweep:
                sweep(h=h, locked=True, every=True)
            return True
        return False
    if w.get("closed_at") is not None or (window_id is not None and w["window_id"] != window_id):
        return False
    _drop_record(w["window_id"], cl, h)
    w["closed_at"] = time.time()
    w["close_reason"] = reason
    write_json(_p("window.json", h), w)
    _expire_grants_locked(w["window_id"], h)
    _keepawake_remove(h)
    try:
        journal(["close", "window=%s" % w["window_id"], "reason=%s" % reason])
    except Exception:                                      # noqa: BLE001
        alert("journal-close-failed", h, window=w["window_id"])
    if do_sweep:
        sweep(h=h, locked=True, every=True)
    return True


def close(reason="owner", window_id=None, h=None, cl=None, do_sweep=True):
    """Close the window (no presence: it only takes away). -> True when one was closed."""
    with Lock(h=h):
        return _close_locked(reason, window_id, h, cl, do_sweep)


def close_if_due(window_id=None, h=None, cl=None, do_sweep=True):
    """A closer: when the window is no longer open (end passed, anchor gone, damaged), mark it closed. Reads first
    without the lock; takes it only when there is something to write. -> the reason, or None while open."""
    w = read_window(h)
    why = why_not_ok(w)
    if why in (None, "none", "closed"):
        return why
    with Lock(h=h):
        w = read_window(h)
        why = why_not_ok(w)
        if why in (None, "none", "closed"):
            return why
        _close_locked(why, window_id, h, cl, do_sweep)
        return why


# ---------------------------------------------------------------- slots
def _slot_live(s):
    """A reserved slot counts for ATTACH_WAIT s after it was made or last refreshed (refresh_slot, during a long
    checkpoint); a running one while its ward runs with the recorded start; a killed one until it is settled, while
    its ward runs."""
    if s.get("state") == "reserved":
        return time.time() - float(s.get("alive_at") or s.get("created") or 0) < ATTACH_WAIT
    if s.get("state") == "running" or (s.get("state") == "killed" and not s.get("settled")):
        return pid_alive(s.get("ward_pid"), s.get("ward_start"))
    return False


def refresh_slot(slot_id, window_id=None, h=None):
    """Keep a reserved slot alive while its ward still works before the spawn (a long checkpoint): a reserve after
    ATTACH_WAIT s would otherwise release it and give its place away (D2 review M4). -> True while the slot is
    still reserved, False when it is not (released, or another window)."""
    with Lock(h=h):
        w = read_window(h)
        wid = window_id or (w or {}).get("window_id")
        slots = read_slots(wid, h) if wid else None
        s = (slots or {}).get("slots", {}).get(slot_id) if slots else None
        if s is None or s.get("state") != "reserved":
            return False
        s["alive_at"] = time.time()
        write_json(_p("slots.json", h), slots)
        return True


def mark_killed(slot_id, window_id=None, h=None):
    """The ward killed its worker (window closed or deadline): running -> killed (design 3.1). It is settled by the
    ward's release, or charged b by a sweep when the ward is gone. -> True when the slot moved."""
    with Lock(h=h):
        w = read_window(h)
        wid = window_id or (w or {}).get("window_id")
        slots = read_slots(wid, h) if wid else None
        s = (slots or {}).get("slots", {}).get(slot_id) if slots else None
        if s is None or s.get("state") != "running":
            return False
        s["state"], s["killed_at"] = "killed", time.time()
        write_json(_p("slots.json", h), slots)
        return True


def _charge(slots, s, cost=None, by="tick"):
    """Settle a slot once: release its reservation, charge `cost` (b when unknown)."""
    b = float(s.get("budget_usd") or 0)
    if not s.get("settled"):
        slots["usd_reserved"] = max(0.0, round(slots["usd_reserved"] - b, 6))
        good = _num(cost, "num") and cost >= 0
        slots["usd_spent"] = round(slots["usd_spent"] + (float(cost) if good else b), 6)
        s["settled"], s["charged"], s["settled_by"] = True, (float(cost) if good else b), by
    elif by == "tick" and s.get("settled_by") == "sweep" and _num(cost, "num") and cost >= 0:
        slots["usd_spent"] = round(slots["usd_spent"] - float(s.get("charged") or 0) + float(cost), 6)
        s["charged"], s["settled_by"] = float(cost), "tick"


def _reap_locked(slots, h=None):
    """Reserved slots never attached within ATTACH_WAIT are released (the run still counts); running slots whose
    ward is gone are swept (worker tree and folder killed, b charged when unsettled)."""
    changed = False
    for sid, s in slots["slots"].items():
        st = s.get("state")
        if st == "reserved" and not _slot_live(s):
            s["state"] = "released"
            slots["usd_reserved"] = max(0.0, round(slots["usd_reserved"] - float(s.get("budget_usd") or 0), 6))
            s["settled"] = True
            changed = True
        elif _sweepable(s) and not _slot_live(s):
            _sweep_slot(slots, s, h)
            changed = True
    return changed


def _sweepable(s):
    """A slot the sweep still owes something: reserved or running, or killed by its ward but never settled."""
    return isinstance(s, dict) and (s.get("state") in LIVE_STATES
                                    or (s.get("state") == "killed" and not s.get("settled")))


def _sweep_slot(slots, s, h=None):
    """Kill the slot's worker tree and run folder. Its ward, while it runs with the recorded start, is spared by the
    folder pass (a drone's supervisor works in the run folder): it must live to settle the slot and end the drone row
    (D2 review M5)."""
    spare = (s.get("ward_pid"), s.get("ward_start")) if s.get("ward_pid") else None
    kill_tree_and_folder(s.get("worker_pid"), s.get("worker_start"), s.get("run_folder"),
                         s.get("temp_folder"), h=h, spare=spare)
    s["state"] = "swept"
    s["swept_at"] = time.time()
    _charge(slots, s, None, by="sweep")


def sweep(h=None, locked=False, every=True):
    """Kill the recorded worker tree and run folder of every slot not ended (every=True: close, `serve` exit, the
    next open), or only of those whose ward is gone (every=False: reserve). Core never runs bridge code: the
    runner's next reap() does remove_run and cancel_left."""
    def work():
        w = read_window(h)
        wid = w.get("window_id") if isinstance(w, dict) else None
        s = read_json(_p("slots.json", h))
        if not isinstance(s, dict) or not isinstance(s.get("slots"), dict):
            return 0
        n = 0
        for sid, slot in s["slots"].items():
            if not _sweepable(slot):
                continue
            if every or not _slot_live(slot):
                if slot.get("state") == "reserved" and not slot.get("worker_pid"):
                    slot["state"] = "released"
                    s["usd_reserved"] = max(0.0, round(s["usd_reserved"] - float(slot.get("budget_usd") or 0), 6))
                    slot["settled"] = True
                else:
                    _sweep_slot(s, slot, h)
                n += 1
        if n:
            write_json(_p("slots.json", h), s)
        return n
    if locked:
        _clean_ckpt_temps(h)
        return work()
    with Lock(h=h):
        _clean_ckpt_temps(h)
        return work()


def _clean_ckpt_temps(h=None):
    """A checkpoint's private temp tar (.tmp-<pid>-<12 hex>.tar) whose writer is gone (a supervisor killed mid-copy)
    is removed at the next sweep, not left for the 7-day delete (re-check N6). Never a link; never a live writer's."""
    root = os.path.join(state_dir(h), "checkpoints")
    try:
        wids = [x for x in os.listdir(root) if WINDOW_ID_RE.match(x)]
    except OSError:
        return 0
    n = 0
    for wid in wids:
        d = os.path.join(root, wid)
        try:
            if stat.S_ISLNK(os.lstat(d).st_mode):
                continue
            names = os.listdir(d)
        except OSError:
            continue
        for nm in names:
            m = re.match(r"\A\.tmp-([0-9]{1,10})-[0-9a-f]{12}\.tar\Z", nm)
            if not m:
                continue
            pid = int(m.group(1))
            if pid == os.getpid() or started(pid):
                continue
            _rm(os.path.join(d, nm))
            n += 1
    return n


def reserve(kind, ref, tools, run_usd, timeout, effect=False, grant_id=None, plan_hash=None, unit=None, round_=0,
            attempt=0, root=None, cl=None, h=None):
    """The chokepoint: every `claude` spawn of a worker asks here first, under anchor.lock. -> {window_id, slot_id,
    budget_usd, deadline}. Raises Refused. Needs: window_ok and the authority's confirmation_match; `tools` within
    the kind's base, plus the effect tools only with an approved effect (runner: the caller's approvals.json
    decision; drone: an approved plan grant with launches left, consumed HERE in the same lock hold as the slot);
    live slots < min(parallel, 7); runs left; b = min(run_usd, caps.run_usd, usd left) > 0; the journal line written."""
    if kind not in KINDS:
        raise Refused("unknown worker kind", "usage")
    cl = cl or client()
    tools = list(tools or [])
    with Lock(h=h):
        w = read_window(h)
        why = why_not_ok(w)
        if why is not None:
            if why not in ("none", "closed"):
                _close_locked(why, h=h, cl=cl)
            raise Refused("no run window: no workers (%s)" % why, "no-window")
        wid = w["window_id"]
        pend = _retry_drops_locked(cl, h)
        if wid in pend or DROP_ALL in pend:
            raise Refused("the run window %s was closed and its record's drop is still pending: no workers" % wid,
                          "closed")
        if _match_with_retry(cl, wid, digest_of(w), w["anchor"]) is not True:
            _close_locked("unconfirmed", wid, h=h, cl=cl)
            raise Refused("the run window is not confirmed by the unlock authority: no workers", "unconfirmed")
        slots = read_slots(wid, h) or _new_slots(wid)
        if _reap_locked(slots, h):
            write_json(_p("slots.json", h), slots)
        base, eff = BASE_TOOLS[kind], EFFECT_TOOLS[kind]
        bad = [t for t in tools if t not in base | eff]
        if bad:
            raise Refused("tools outside the %s base and effect: %s" % (kind, ", ".join(sorted(bad))[:200]), "tools")
        wants_effect = [t for t in tools if t in eff]
        grants = None
        g = None
        if wants_effect:
            if kind == "runner":
                if effect is not True:
                    raise Refused("network for a runner run needs an approved effect", "effect")
                if not ceiling_ok(wants_effect, w["ceiling"]):
                    raise Refused("the effect is outside the window's ceiling", "ceiling")
            else:
                grants = read_grants(h)
                g = _grant_for_launch(grants, grant_id, wid, plan_hash, unit, wants_effect, root)
        caps = w["caps"]
        live = sum(1 for s in slots["slots"].values() if _slot_live(s))
        if live >= min(int(caps["parallel"]), MAX_PARALLEL):
            raise Refused("the window's parallel cap: %d at once" % min(int(caps["parallel"]), MAX_PARALLEL),
                          "parallel")
        if slots["runs_used"] >= int(caps["runs"]):
            raise Refused("the window's runs are used up (%d of %d)" % (slots["runs_used"], caps["runs"]), "spent")
        left = float(caps["usd"]) - slots["usd_spent"] - slots["usd_reserved"]
        try:
            want = float(run_usd)
        except (TypeError, ValueError):
            raise Refused("run_usd must be a number", "usage")
        if not math.isfinite(want):                       # NaN slips past min() and every later cap (review L1)
            raise Refused("run_usd must be a finite number above 0", "usage")
        b = round(min(want, float(caps["run_usd"]), left), 6)
        if b <= 0:
            raise Refused("the window's budget is used up", "spent")
        sid = secrets.token_hex(8)
        words = ["launch", "window=%s" % wid, "slot=%s" % sid, "kind=%s" % kind, "ref=%s" % str(ref)[:120],
                 "grant=%s" % (g["id"] if g else "-"), "unit=%s" % (unit or "-"), "round=%d" % int(round_ or 0),
                 "attempt=%d" % int(attempt or 0)]
        aid = journal_or_refuse(words)
        if g is not None:
            g["used"].append({"unit": unit, "round": int(round_ or 0), "attempt": int(attempt or 0), "slot_id": sid,
                              "at": time.time()})
            write_json(_p("grants.json", h), grants)
        now = time.time()
        try:
            tmo = max(1.0, float(timeout))
        except (TypeError, ValueError):
            tmo = 3600.0
        deadline = min(float(w["ends_at"]), now + tmo)
        slots["slots"][sid] = {"kind": kind, "ref": str(ref)[:200], "ward_pid": None, "ward_start": None,
                               "worker_pid": None, "worker_start": None, "run_folder": None, "temp_folder": None,
                               "budget_usd": b, "deadline": deadline, "state": "reserved", "settled": False,
                               "created": now, "audit_id": aid, "grant": g["id"] if g else None,
                               "effect": bool(wants_effect)}
        slots["runs_used"] += 1
        slots["usd_reserved"] = round(slots["usd_reserved"] + b, 6)
        write_json(_p("slots.json", h), slots)
        return {"window_id": wid, "slot_id": sid, "budget_usd": b, "deadline": deadline}


def attach(slot_id, ward_pid, ward_start, worker_pid, worker_start, run_folder, temp_folder=None, window_id=None,
           h=None):
    """Record the ward and the worker before the ward waits. Raises Refused when the slot is not reserved."""
    with Lock(h=h):
        w = read_window(h)
        wid = window_id or (w or {}).get("window_id")
        slots = read_slots(wid, h) if wid else None
        s = (slots or {}).get("slots", {}).get(slot_id) if slots else None
        if s is None or s.get("state") != "reserved":
            raise Refused("no reserved slot %s" % str(slot_id)[:20], "no-slot")
        s.update(state="running", ward_pid=int(ward_pid), ward_start=str(ward_start), worker_pid=int(worker_pid),
                 worker_start=str(worker_start), run_folder=str(run_folder) if run_folder else None,
                 temp_folder=str(temp_folder) if temp_folder else None, attached=time.time())
        write_json(_p("slots.json", h), slots)
        return dict(s)


def release(slot_id, cost=None, window_id=None, spawned=True, h=None):
    """Settle a slot: a reserved one (spawn failed) is released, the run still counted; a running/killed/swept one
    is charged `cost` (b when unknown). -> the slot, or None when it is unknown."""
    with Lock(h=h):
        w = read_window(h)
        wid = window_id or (w or {}).get("window_id")
        slots = read_slots(wid, h) if wid else None
        s = (slots or {}).get("slots", {}).get(slot_id) if slots else None
        if s is None:
            return None
        if s.get("state") == "reserved":
            s["state"] = "released"
            slots["usd_reserved"] = max(0.0, round(slots["usd_reserved"] - float(s.get("budget_usd") or 0), 6))
            s["settled"] = True
        else:
            _charge(slots, s, cost, by="tick")
            if s.get("state") == "running":
                s["state"] = "ended"
        write_json(_p("slots.json", h), slots)
        try:
            if s.get("audit_id"):
                _audit().finish(s["audit_id"], "ok" if s["state"] in ("ended", "released") else "failed",
                                detail="slot %s %s" % (slot_id, s["state"]))
        except Exception:                                  # noqa: BLE001
            pass
        return dict(s)


def slot_of(slot_id, window_id=None, h=None):
    w = read_window(h)
    wid = window_id or (w or {}).get("window_id")
    slots = read_slots(wid, h) if wid else None
    return dict(((slots or {}).get("slots") or {}).get(slot_id) or {}) or None


def ceiling_ok(tools, ceiling):
    """Every tool's name (before `(` or `:`) is not denied, and, when the allow list is not empty, is allowed."""
    allow = {re.split(r"[(:]", x, 1)[0] for x in (ceiling or {}).get("allow") or []}
    deny = {re.split(r"[(:]", x, 1)[0] for x in (ceiling or {}).get("deny") or []}
    for t in tools:
        name = re.split(r"[(:]", str(t), 1)[0]
        if name in deny or (allow and name not in allow):
            return False
    return True


# ---------------------------------------------------------------- plan grants (drones)
def read_grants(h=None):
    g = read_json(_p("grants.json", h))
    if not (isinstance(g, dict) and isinstance(g.get("grants"), dict)):
        g = {"v": VERSION, "grants": {}}
    return g


def plan_hex(v):
    """A plan hash as 64 hex: gt_plan writes "sha256:<hex>"; the bare hex is accepted too. -> hex or None."""
    if isinstance(v, str) and v.startswith("sha256:"):
        v = v[len("sha256:"):]
    return v if isinstance(v, str) and HEX64_RE.match(v) else None


def grant_match(gid, sha):
    """The 0-99 number a person types (gt_bridge_core.approval_match's rule)."""
    return int(hashlib.sha256(("%s|%s" % (gid, sha)).encode()).hexdigest()[:4], 16) % 100


def _canon_action(action):
    return json.dumps(action, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _grant_live(e, wid):
    return (isinstance(e, dict) and e.get("state") == "approve" and e.get("action", {}).get("window_id") == wid
            and time.time() < float(e.get("expires") or 0))


def _used(e, unit):
    return sum(1 for u in e.get("used") or [] if isinstance(u, dict) and u.get("unit") == unit)


def root_key_of(root):
    """The work root's key, gt_drone.root_key's rule: sha256 of the resolved path, 24 hex. None for no root."""
    if not isinstance(root, str) or not root:
        return None
    return hashlib.sha256(os.path.realpath(root).encode()).hexdigest()[:24]


def _grant_for_launch(grants, grant_id, wid, plan_hash, unit, tools, root=None):
    """-> the grant entry this launch consumes from. Raises Refused. The grant is bound to its plan hash, its window
    AND its work root (D2 review M6): the same plan.json in another folder never consumes it."""
    e = grants["grants"].get(grant_id) if isinstance(grant_id, str) else None
    if e is None:
        raise Refused("plan writes need an approved plan grant for this plan and window", "no-grant")
    a = e.get("action") or {}
    if a.get("window_id") != wid or a.get("plan_hash") != plan_hex(plan_hash):
        raise Refused("the grant is for another plan or window", "grant-mismatch")
    rk = root_key_of(root)
    if rk is None or a.get("root") != rk:
        raise Refused("the grant is for another work folder", "grant-mismatch")
    if not _grant_live(e, wid):
        raise Refused("the grant is %s" % (e.get("state") if e.get("state") != "approve" else "expired"),
                      "grant-state")
    units = {u.get("unit"): u for u in a.get("units") or [] if isinstance(u, dict)}
    if unit not in units:
        raise Refused("the grant does not cover unit %s" % str(unit)[:40], "grant-mismatch")
    have = set(units[unit].get("tools") or [])
    if not set(tools) <= have:
        raise Refused("the grant does not cover %s for %s" % (", ".join(sorted(set(tools) - have)), unit),
                      "grant-mismatch")
    n, cap = _used(e, unit), int(e.get("per_unit") or 0)
    if n >= cap:
        raise Refused("grant used up: %d of %d launches" % (n, cap), "grant-used-up")
    return e


def usable_grant(plan_hash, window_id, unit, root=None, h=None):
    """-> the approved, live grant for this plan, window and work root that still has a launch left for `unit`, or
    None."""
    rk = root_key_of(root)
    if rk is None:
        return None
    for e in read_grants(h)["grants"].values():
        if not isinstance(e, dict):
            continue
        a = e.get("action") or {}
        if a.get("plan_hash") == plan_hex(plan_hash) and a.get("root") == rk and _grant_live(e, window_id) and \
                unit in [u.get("unit") for u in a.get("units") or []] and \
                _used(e, unit) < int(e.get("per_unit") or 0):
            return dict(e)
    return None


def file_grant(plan_hash, window_id, units, rounds=False, max_rounds=None, root=None, h=None):
    """File a plan grant for the write units of a plan in this window and work root (`root`: the plan's folder; its
    key and resolved path are part of the action, so the body sha and the match number cover them), or return the one
    still usable or pending. `units` = [{unit, tools, writes}]. Refused when the window is not open or the action
    exceeds its ceiling. -> the entry. A re-file after a grant is used up gets the next serial and starts pending,
    inheriting nothing; the old entry stays as history (used-up)."""
    plan_hash = plan_hex(plan_hash)
    if plan_hash is None:
        raise Refused("the plan hash must be 64 hex (or sha256:<64 hex>)", "usage")
    rk = root_key_of(root)
    if rk is None:
        raise Refused("a plan grant names its work folder", "usage")
    root_path = os.path.realpath(root)
    clean = []
    for u in units or []:
        if not (isinstance(u, dict) and isinstance(u.get("unit"), str) and UNIT_RE.match(u["unit"])):
            raise Refused("a unit name is not valid", "usage")
        tools = sorted({str(t) for t in u.get("tools") or []})
        if not set(tools) <= EFFECT_TOOLS["drone"] | BASE_TOOLS["drone"]:
            raise Refused("a grant covers Edit:plan and Write:plan only", "usage")
        clean.append({"unit": u["unit"], "tools": tools, "writes": sorted(str(x) for x in u.get("writes") or [])})
    if not clean:
        raise Refused("no write units to grant", "usage")
    with Lock(h=h):
        w = read_window(h)
        if why_not_ok(w) is not None or w["window_id"] != window_id:
            raise Refused("no open run window %s" % str(window_id)[:16], "no-window")
        for u in clean:
            if not ceiling_ok(u["tools"], w["ceiling"]):
                raise Refused("unit %s exceeds the window's ceiling" % u["unit"], "ceiling")
        grants = read_grants(h)
        mine = [e for e in grants["grants"].values()
                if isinstance(e, dict) and (e.get("action") or {}).get("plan_hash") == plan_hash
                and (e.get("action") or {}).get("window_id") == window_id
                and (e.get("action") or {}).get("root") == rk]
        same = [e for e in grants["grants"].values()                      # the serial counts every root's entries of
                if isinstance(e, dict) and isinstance(e.get("id"), str)     # this plan and window: ids never collide
                and GRANT_ID_RE.match(e["id"]) and GRANT_ID_RE.match(e["id"]).group(1) == plan_hash
                and GRANT_ID_RE.match(e["id"]).group(2) == window_id]
        for e in mine:
            if e.get("state") == "pending":
                return dict(e)
            if _grant_live(e, window_id) and all(_used(e, u["unit"]) < int(e.get("per_unit") or 0) for u in clean):
                return dict(e)
        for e in mine:
            if e.get("state") == "approve":
                e["state"] = "used-up"
        serial = 1 + max([int(GRANT_ID_RE.match(e["id"]).group(3)) for e in same] or [0])
        gid = "plan:%s:%s:%d" % (plan_hash, window_id, serial)
        action = {"plan_hash": plan_hash, "window_id": window_id, "root": rk, "root_path": root_path,
                  "units": clean, "rounds": bool(rounds), "max_rounds": int(max_rounds) if max_rounds else None}
        sha = hashlib.sha256(_canon_action(action).encode()).hexdigest()
        e = {"id": gid, "action": action, "body_sha256": sha, "match": grant_match(gid, sha), "created": time.time(),
             "expires": float(w["ends_at"]), "state": "pending", "decision": None, "via": None, "at": None,
             "proof": None, "per_unit": None, "used": []}
        grants["grants"][gid] = e
        write_json(_p("grants.json", h), grants)
        try:
            journal(["grant-file", "grant=%s" % gid, "units=%s" % ",".join(u["unit"] for u in clean)])
        except Exception:                                  # noqa: BLE001
            pass
        alert("grant-pending", h, grant=gid, match=e["match"])
        return dict(e)


def per_unit_bound(action, rounds=None):
    """-> (bound, R or None). Without rounds: MAX_ATTEMPTS. With rounds: MAX_ATTEMPTS x R, R in 1..6 and never
    above the plan's max_rounds. Raises Refused."""
    if not action.get("rounds"):
        if rounds is not None:
            raise Refused("--rounds is for a rounds plan only", "usage")
        return MAX_ATTEMPTS, None
    r = 3 if rounds is None else rounds
    try:
        r = int(r)
    except (TypeError, ValueError):
        raise Refused("--rounds must be a whole number", "usage")
    mr = action.get("max_rounds")
    if not 1 <= r <= MAX_ROUNDS:
        raise Refused("--rounds must be from 1 to %d" % MAX_ROUNDS, "usage")
    if isinstance(mr, int) and r > mr:
        raise Refused("--rounds %d is above the plan's max_rounds %d" % (r, mr), "usage")
    return MAX_ATTEMPTS * r, r


def admission_ok(w, grants, entry):
    """cap x (units in this window's grants + 1) must fit the window total, so every unit's first copy plus one new
    copy always fit."""
    units = set(u["unit"] for u in entry["action"]["units"])
    for e in grants["grants"].values():
        if isinstance(e, dict) and e.get("state") in ("approve", "used-up") and \
                (e.get("action") or {}).get("window_id") == w["window_id"]:
            units |= {u.get("unit") for u in e["action"].get("units") or []}
    cap = float(w["caps"]["ckpt_gb"])
    return cap * (len(units) + 1) <= float(w["caps"]["cap_gb"])


MATCH_WAIT_S = 180


def terminal_or_refuse():
    """The terminal half of read_match_at_terminal, alone: stdin and stderr are terminals. decide_grant calls it BEFORE
    the Touch ID prompt (S2 LOW), so a process with no terminal never raises a real prompt it cannot finish."""
    import gt_tty
    if not (gt_tty.has_terminal(sys.stdin) and gt_tty.has_terminal(sys.stderr)):
        raise Refused("the match number is typed at your own terminal (not Claude's Bash tool, not a pipe); "
                      "nothing changed", "no-terminal")


def read_match_at_terminal(prompt):
    """P5 L4 (0.23.0): the match number is typed at the controlling terminal -- shown on and read from /dev/tty (the
    console on Windows), typeahead dropped first -- never read from stdin, and only when stdin and stderr are
    terminals. A pipe, Claude's Bash tool and a process with no controlling terminal get Refused("no-terminal").
    LIMIT: a program that drives a pseudo-terminal can still type it."""
    terminal_or_refuse()
    if os.name == "nt":
        try:
            return input(prompt)
        except EOFError:
            raise Refused("no match number typed; nothing changed", "no-match")
    import select
    try:
        tty = open("/dev/tty", "r+b", buffering=0)
    except OSError:
        raise Refused("there is no controlling terminal to type the match number at; nothing changed", "no-terminal")
    fd = tty.fileno()
    try:
        try:
            import termios
            termios.tcflush(fd, termios.TCIFLUSH)
        except Exception:                                  # noqa: BLE001 -- not a tty driver: nothing to drop
            pass
        os.write(fd, prompt.encode("utf-8", "replace"))
        buf, deadline = b"", time.monotonic() + MATCH_WAIT_S
        while b"\n" not in buf and b"\r" not in buf and len(buf) < 64 and time.monotonic() < deadline:
            r, _w, _x = select.select([fd], [], [], 1.0)
            if r:
                chunk = os.read(fd, 64)
                if not chunk:
                    break
                buf += chunk
    except OSError:
        raise Refused("the terminal could not be read; nothing changed", "no-terminal")
    finally:
        tty.close()
    if not buf.strip():
        raise Refused("no match number typed; nothing changed", "no-match")
    return buf.decode("utf-8", "replace").strip()


def decide_grant(grant_id, decision, rounds=None, per_unit=None, cl=None, h=None, typed=None, out=None,
                 is_claude=None):
    """approve/deny at a person's terminal: confirm_action("grant_decide") (a fresh factor, the authority words the
    prompt: counts and hash prefixes) and the typed match number. -> the entry. Raises Refused.
    A process below a `claude` session (find_anchor, the authority's nearest-claude rule) is refused here first, before
    any prompt: the authority refuses it too, but this check no longer rests on that alone (Opus extra, 0.23.0).
    `is_claude` is for tests; None is the real rule."""
    out = out or sys.stdout
    m = GRANT_ID_RE.match(grant_id or "")
    if not m or decision not in ("approve", "deny"):
        raise Refused("usage: approve|deny plan:<64 hex>:<window id>:<serial>", "usage")
    agent_ancestor_or_refuse(is_claude)
    cl = cl or client()
    with Lock(h=h):
        grants = read_grants(h)
        e = grants["grants"].get(grant_id)
        w = read_window(h)
        if e is None:
            raise Refused("no grant %s (see gt_anchor.py grants)" % grant_id[:40], "no-grant")
        if e.get("state") != "pending":
            if e.get("decision") == decision:
                out.write("already %s\n" % ("approved" if decision == "approve" else "denied"))
                return dict(e)
            raise Refused("the grant is %s; nothing changed" % e.get("state"), "decided")
        if why_not_ok(w) is not None or w["window_id"] != e["action"]["window_id"] or time.time() >= e["expires"]:
            raise Refused("the grant's window is not open; nothing changed", "no-window")
        sha = hashlib.sha256(_canon_action(e["action"]).encode()).hexdigest()
        if sha != e.get("body_sha256") or grant_match(grant_id, sha) != e.get("match"):
            raise Refused("the grant entry is damaged; nothing changed", "damaged")
        n = None
        if decision == "approve":
            bound, _r = per_unit_bound(e["action"], rounds)
            n = bound if per_unit is None else int(per_unit)
            if not 1 <= n <= bound:
                raise Refused("per unit must be from 1 to %d for this plan; nothing changed" % bound, "per-unit")
            if not admission_ok(w, grants, e):
                raise Refused("checkpoints would not fit: per-checkpoint cap x (units in this window's grants + 1) is "
                              "over the window total; open a window with a larger --cap-gb", "admission")
        before = json.dumps(e, sort_keys=True)
    units = e["action"]["units"]
    rk = e["action"].get("root")
    if not (isinstance(rk, str) and ROOT_KEY_RE.match(rk)):
        raise Refused("the grant names no work folder; nothing changed", "damaged")
    out.write("%s plan grant %s\n  folder %s (work root %s...)\n  window %s, %d units to write: %s\n" % (
        decision, grant_id[:30] + "...", printable_path(e["action"].get("root_path")), rk[:12],
        e["action"]["window_id"], len(units), ", ".join(u["unit"] for u in units)))
    if n:
        out.write("  up to %d launches per unit, %d in all\n" % (n, n * len(units)))
    if typed is None:
        terminal_or_refuse()  # S2 LOW: the terminal is checked before the Touch ID prompt, not after it
    res = cl.confirm("grant_decide", {"plan_hash12": e["action"]["plan_hash"][:12], "root12": rk[:12],
                                      "window_id": e["action"]["window_id"], "units": str(len(units)),
                                      "per_unit": str(n or 1), "decision": decision})
    if not isinstance(res, dict) or res.get("confirmed") is not True:
        raise Refused("not confirmed (%s); nothing changed" % ((res or {}).get("message") or "no"), "not-confirmed")
    if typed is None:
        typed = read_match_at_terminal("type the match number shown with the grant (gt_anchor.py grants): ")
    try:
        ok = int(str(typed).strip()) == e["match"]
    except ValueError:
        ok = False
    if not ok:
        raise Refused("wrong match number; nothing changed", "wrong-match")
    with Lock(h=h):
        grants = read_grants(h)
        cur = grants["grants"].get(grant_id)
        if cur is None or json.dumps(cur, sort_keys=True) != before:
            raise Refused("the grant changed while you were deciding; nothing changed", "changed")
        try:
            journal_or_refuse(["grant-%s" % decision, "grant=%s" % grant_id, "per_unit=%s" % (n or 0),
                               "units=%s" % ",".join(u["unit"] for u in units), "decision=%s" % decision])
        except Refused:
            raise
        cur.update(state=decision, decision=decision, via="mac-cli", at=time.time(), per_unit=n, used=[])
        write_json(_p("grants.json", h), grants)
        return dict(cur)


def _expire_grants_locked(window_id, h=None):
    grants = read_grants(h)
    changed = False
    for e in grants["grants"].values():
        if isinstance(e, dict) and (e.get("action") or {}).get("window_id") == window_id and \
                e.get("state") in ("pending", "approve"):
            e["state"] = "expired"
            changed = True
    if changed:
        write_json(_p("grants.json", h), grants)


# ---------------------------------------------------------------- tamper check (status)
def _journal_files(since):
    """The monthly journal files from the month of `since` (epoch) to this month, oldest first."""
    try:
        d = _audit().audit_dir()
    except Exception:                                      # noqa: BLE001
        return []
    utc = datetime.timezone.utc
    start = datetime.datetime.fromtimestamp(max(0, since or 0), utc).replace(day=1)
    end = datetime.datetime.now(utc)
    out, y, m = [], start.year, start.month
    while (y, m) <= (end.year, end.month):
        out.append(os.path.join(d, "exec-%04d-%02d.jsonl" % (y, m)))
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return out


def journal_anchor_records(since):
    """-> the argv lists of every gt-anchor begin record from the month of `since` on."""
    out = []
    for path in _journal_files(since):
        try:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        except OSError:
            continue
        with os.fdopen(fd, "rb") as fh:
            for raw in fh:
                try:
                    r = json.loads(raw.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    continue
                if isinstance(r, dict) and r.get("kind") == "begin" and isinstance(r.get("argv"), list) \
                        and r["argv"][:1] == ["gt-anchor"]:
                    out.append(r["argv"])
    return out


def _kv(argv):
    return dict(a.split("=", 1) for a in argv[2:] if isinstance(a, str) and "=" in a)


def grant_tamper(h=None):
    """Compare each decided grant with the journal: per_unit against its journaled approve, used against the
    launch lines naming it, and a grant with no journaled approve. -> [problem lines]."""
    grants = read_grants(h)
    es = [e for e in grants["grants"].values() if isinstance(e, dict) and e.get("state") in ("approve", "used-up",
                                                                                             "expired")]
    if not es:
        return []
    since = min(float(e.get("created") or time.time()) for e in es)
    recs = journal_anchor_records(since)
    approves, launches = {}, {}
    for a in recs:
        kv = _kv(a)
        if a[1:2] == ["grant-approve"] and "grant" in kv:
            approves[kv["grant"]] = kv
        elif a[1:2] == ["launch"] and kv.get("grant") not in (None, "-"):
            launches[kv["grant"]] = launches.get(kv["grant"], 0) + 1
    out = []
    for e in es:
        if e.get("decision") != "approve" and e.get("state") == "expired" and not e.get("used"):
            continue
        gid = e.get("id")
        ap = approves.get(gid)
        if ap is None:
            out.append("grant-tamper: %s has no journaled approve" % str(gid)[:90])
            continue
        if str(e.get("per_unit")) != ap.get("per_unit"):
            out.append("grant-tamper: %s per_unit %s, journaled %s" % (str(gid)[:90], e.get("per_unit"),
                                                                     ap.get("per_unit")))
        if len(e.get("used") or []) != launches.get(gid, 0):
            out.append("grant-tamper: %s used %d, journaled launches %d" % (str(gid)[:90], len(e.get("used") or []),
                                                                          launches.get(gid, 0)))
    return out


# ---------------------------------------------------------------- checkpoints (section 5)
def ckpt_dir(window_id, h=None):
    return os.path.join(state_dir(h), "checkpoints", window_id)


def _ckpt_index(window_id, h=None):
    """-> [(n, meta)] of this window's checkpoints, by n."""
    d = ckpt_dir(window_id, h)
    out = []
    try:
        names = os.listdir(d)
    except OSError:
        return out
    for nm in names:
        mm = re.match(r"\A([1-9][0-9]{0,5})\.json\Z", nm)
        if mm:
            meta = read_json(os.path.join(d, nm))
            if isinstance(meta, dict):
                out.append((int(mm.group(1)), meta))
    return sorted(out, key=lambda x: x[0])


def _ckpt_total(window_id, h=None):
    total = 0
    for n, _m in _ckpt_index(window_id, h):
        try:
            total += os.lstat(os.path.join(ckpt_dir(window_id, h), "%d.tar" % n)).st_size
        except OSError:
            pass
    return total


def _deletable_order(index):
    """Deletion order when a new copy would pass the window total: (1) middle copies, oldest first; (2) each unit's
    older "latest"; (3) each unit's last "latest". Never a unit's first copy."""
    by_unit = {}
    for n, meta in index:
        by_unit.setdefault(meta.get("unit"), []).append(n)
    middle, older_latest, last_latest = [], [], []
    for u, ns in by_unit.items():
        ns = sorted(ns)
        rest = ns[1:]
        if len(rest) > 2:
            middle += rest[:-2]
            older_latest.append(rest[-2])
            last_latest.append(rest[-1])
        elif len(rest) == 2:
            older_latest.append(rest[0])
            last_latest.append(rest[1])
        elif len(rest) == 1:
            last_latest.append(rest[0])
    return sorted(middle) + sorted(older_latest) + sorted(last_latest)


class _Cap(Exception):
    pass


def _walk_scope(scope, files, dirs, caps):
    """Collect regular files and folders under one write scope, refusing links and device files."""
    st = os.lstat(scope)
    if stat.S_ISLNK(st.st_mode):
        raise Refused("a write scope is a link: %s" % scope, "link")
    if stat.S_ISREG(st.st_mode):
        files.append(scope)
        return
    if not stat.S_ISDIR(st.st_mode):
        raise Refused("a write scope is not a file or folder: %s" % scope, "device")
    dirs.append(scope)
    for root, dnames, fnames in os.walk(scope, followlinks=False):
        for nm in sorted(dnames):
            p = os.path.join(root, nm)
            s2 = os.lstat(p)
            if stat.S_ISLNK(s2.st_mode):
                raise Refused("a link inside a write scope: %s" % p, "link")
            dirs.append(p)
        for nm in sorted(fnames):
            p = os.path.join(root, nm)
            s2 = os.lstat(p)
            if stat.S_ISLNK(s2.st_mode):
                raise Refused("a link inside a write scope: %s" % p, "link")
            if not stat.S_ISREG(s2.st_mode):
                raise Refused("a device or special file inside a write scope: %s" % p, "device")
            files.append(p)
            if len(files) > caps["files"]:
                raise _Cap("over %d files" % caps["files"])


class _HashRead(object):
    """A file read for the tar: hashed as it streams, and a keep-alive call between reads (never the whole file in
    memory: D2 review M4)."""

    def __init__(self, fh, tick):
        self.fh, self.sha, self.tick, self.n = fh, hashlib.sha256(), tick, 0

    def read(self, size=-1):
        b = self.fh.read(size if size and size > 0 else CKPT_CHUNK)
        self.sha.update(b)
        self.n += len(b)
        self.tick()
        return b


def checkpoint(window_id, unit, writes, h=None, keepalive=None):
    """Copy a drone's write scopes to checkpoints/<window>/<n>.tar plus <n>.json (each path's sha256, size and mode;
    the folder list) before the spawn. Files opened O_NOFOLLOW, links refused. Each file's size is taken from fstat
    BEFORE it is read, so a file over the per-checkpoint cap is refused unread, and files are streamed into the tar
    (D2 review M4). The tar is written to a private temp file WITHOUT anchor.lock (close and the phone's window_close
    never wait on a copy); only numbering, retention and the rename take the lock. `keepalive()` (the caller's slot
    refresh) is called at least every CKPT_KEEPALIVE s while copying and once at the end; a False answer (the slot
    is no longer reserved) refuses. Over the cap, an unreadable entry or a full disk: Refused (the caller releases the
    slot). Keeps the window total by the retention order, never deleting a unit's first copy.
    -> {"n", "files", "bytes"}."""
    w = read_window(h)
    if not window_shape_ok(w) or w["window_id"] != window_id:
        raise Refused("no such window", "no-window")
    caps = {"bytes": int(float(w["caps"]["ckpt_gb"]) * 1e9), "files": int(w["caps"]["ckpt_files"])}
    total_cap = int(float(w["caps"]["cap_gb"]) * 1e9)
    files, dirs, scopes = [], [], []
    for s in writes or []:
        if not isinstance(s, str) or not os.path.isabs(s):
            raise Refused("a write scope must be an absolute path", "usage")
        real = os.path.realpath(s)
        if real != os.path.normpath(s):
            raise Refused("a write scope is reached through a link: %s" % s, "link")
        scopes.append(real)
        if os.path.lexists(real):
            try:
                _walk_scope(real, files, dirs, caps)
            except _Cap as e:
                raise Refused("checkpoint over its cap (%s): the launch is refused" % e, "cap")
            except OSError as e:
                raise Refused("a write scope cannot be read (%s): the launch is refused" % e.strerror, "unreadable")
    last = [time.monotonic()]

    def tick(force=False):
        if keepalive is None:
            return
        if force or time.monotonic() - last[0] >= CKPT_KEEPALIVE:
            last[0] = time.monotonic()
            if keepalive() is False:
                raise Refused("the slot was released while the checkpoint was written: the launch is refused",
                              "slot-released")
    d = ckpt_dir(window_id, h)
    ensure_state(h)
    _private_dir(os.path.dirname(d))
    _private_dir(d)
    tmp_tar = os.path.join(d, ".tmp-%d-%s.tar" % (os.getpid(), secrets.token_hex(6)))
    meta = {"v": VERSION, "window_id": window_id, "unit": unit, "n": None, "at": time.time(), "scopes": scopes,
            "dirs": sorted(set(dirs)), "files": []}
    nbytes = 0
    try:
        fd = os.open(tmp_tar, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "wb") as raw, tarfile.open(fileobj=raw, mode="w") as tf:
            for p in files:
                tick()
                ffd = os.open(p, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
                with os.fdopen(ffd, "rb") as fh:
                    st = os.fstat(fh.fileno())
                    if not stat.S_ISREG(st.st_mode):
                        raise Refused("not a regular file: %s" % p, "device")
                    if nbytes + st.st_size > caps["bytes"]:          # the size first: nothing over the cap is read
                        raise _Cap("over %s GB" % w["caps"]["ckpt_gb"])
                    nbytes += st.st_size
                    ti = tarfile.TarInfo(p.lstrip("/"))
                    ti.size, ti.mode, ti.mtime = st.st_size, stat.S_IMODE(st.st_mode), int(st.st_mtime)
                    src = _HashRead(fh, tick)
                    tf.addfile(ti, src)                              # exactly st_size bytes; a file that shrank fails
                meta["files"].append({"path": p, "sha256": src.sha.hexdigest(), "size": st.st_size,
                                      "mode": stat.S_IMODE(st.st_mode)})
        tick(force=True)
    except _Cap as e:
        _rm(tmp_tar)
        raise Refused("checkpoint over its cap (%s): the launch is refused" % e, "cap")
    except Refused:
        _rm(tmp_tar)
        raise
    except OSError as e:
        _rm(tmp_tar)
        raise Refused("the checkpoint cannot be written (%s): the launch is refused" % (e.strerror or e), "disk")
    except BaseException:
        _rm(tmp_tar)
        raise
    try:
        size = os.lstat(tmp_tar).st_size
        with Lock(h=h):
            index = _ckpt_index(window_id, h)
            n = (index[-1][0] + 1) if index else 1
            meta["n"] = n
            total = _ckpt_total(window_id, h)
            order = _deletable_order(index)
            while total + size > total_cap and order:
                victim = order.pop(0)
                vt = os.path.join(d, "%d.tar" % victim)
                try:
                    vs = os.lstat(vt).st_size
                except OSError:
                    vs = 0
                _rm(vt)
                _rm(os.path.join(d, "%d.json" % victim))
                total -= vs
                try:
                    journal(["checkpoint-delete", "window=%s" % window_id, "n=%d" % victim])
                except Exception:                          # noqa: BLE001
                    pass
            if total + size > total_cap:
                raise Refused("the window's checkpoint total is full and nothing may be deleted", "total")
            os.replace(tmp_tar, os.path.join(d, "%d.tar" % n))
            write_json(os.path.join(d, "%d.json" % n), meta)
    finally:
        _rm(tmp_tar)
    tick(force=True)
    return {"n": n, "files": len(meta["files"]), "bytes": nbytes}


def _rm(path):
    try:
        os.unlink(path)
    except OSError:
        pass


def delete_old_checkpoints(h=None, now=None):
    """Checkpoints of a window closed more than 7 days ago are deleted (run at the next open or status)."""
    root = os.path.join(state_dir(h), "checkpoints")
    w = read_window(h)
    cur = w.get("window_id") if isinstance(w, dict) else None
    now = now or time.time()
    n = 0
    try:
        names = os.listdir(root)
    except OSError:
        return 0
    for wid in names:
        if not WINDOW_ID_RE.match(wid):
            continue
        d = os.path.join(root, wid)
        try:
            dst = os.lstat(d)
        except OSError:
            continue
        if stat.S_ISLNK(dst.st_mode):                     # never followed: the link itself goes (D2 review L2)
            _rm(d)
            continue
        if wid == cur and w.get("closed_at") is None:
            continue
        closed = w.get("closed_at") if wid == cur else None
        meta_t = None
        if closed is None:
            # a past window: its newest checkpoint's time stands in for its close
            idx = _ckpt_index(wid, h)
            meta_t = max([float(m.get("at") or 0) for _n, m in idx] or [0])
        when = closed if closed is not None else meta_t
        if when and now - float(when) > CHECKPOINT_KEEP_DAYS * 86400:
            for nm in os.listdir(d):
                _rm(os.path.join(d, nm))                  # unlink: a link inside is removed, never followed
            try:
                os.rmdir(d)
            except OSError:
                pass
            n += 1
    return n


def _restore_plan(window_id, n, h=None):
    d = ckpt_dir(window_id, h)
    meta = read_json(os.path.join(d, "%d.json" % n))
    if not isinstance(meta, dict) or meta.get("window_id") != window_id:
        raise Refused("no checkpoint %s/%d" % (window_id, n), "no-checkpoint")
    scopes = [s for s in meta.get("scopes") or [] if isinstance(s, str) and os.path.isabs(s)]
    recorded = {f["path"]: f for f in meta.get("files") or [] if isinstance(f, dict) and isinstance(f.get("path"), str)}

    def inside(p):
        return any(p == s or p.startswith(s.rstrip("/") + "/") for s in scopes)

    for p in recorded:
        if not inside(p) or ".." in p.split("/") or not os.path.isabs(p):
            raise Refused("the checkpoint names a path outside its scopes: refused", "traversal")
    later = []
    for s in scopes:
        if not os.path.lexists(s):
            continue
        st = os.lstat(s)
        if stat.S_ISLNK(st.st_mode):
            raise Refused("a scope is a link now: %s" % s, "link")
        if stat.S_ISDIR(st.st_mode):
            for root, dnames, fnames in os.walk(s, followlinks=False):
                for nm in fnames + [x for x in dnames if os.path.islink(os.path.join(root, x))]:
                    p = os.path.join(root, nm)
                    if p not in recorded:
                        later.append(p)
        elif s not in recorded:
            later.append(s)
    return meta, recorded, sorted(later), inside


def restore(window_id, n, yes=False, cl=None, h=None, out=None):
    """Put a checkpoint back: the recorded files restored, files made later inside the recorded scopes removed,
    nothing outside them; refuses absolute names, `..`, links and device files in the tar. Dry run without --yes;
    with --yes, a fresh factor (confirm_action "restore") first. Nothing runs git."""
    out = out or sys.stdout
    if not WINDOW_ID_RE.match(str(window_id)):
        raise Refused("usage: restore <window id>/<n>", "usage")
    meta, recorded, later, inside = _restore_plan(window_id, int(n), h)
    out.write("checkpoint %s/%d (unit %s): %d files to put back, %d later files to remove\n"
              % (window_id, int(n), meta.get("unit"), len(recorded), len(later)))
    for p in sorted(recorded)[:200]:
        out.write("  restore %s\n" % p)
    for p in later[:200]:
        out.write("  remove  %s\n" % p)
    if not yes:
        out.write("dry run: nothing changed (run again with --yes)\n")
        return {"restored": 0, "removed": 0, "dry_run": True}
    cl = cl or client()
    res = cl.confirm("restore", {"window_id": window_id, "n": str(int(n)), "files": str(len(recorded))})
    if not isinstance(res, dict) or res.get("confirmed") is not True:
        raise Refused("not confirmed (%s); nothing changed" % ((res or {}).get("message") or "no"), "not-confirmed")
    # the tree may have changed while the person read the prompt: plan again (D2 review L2)
    meta2, recorded2, later, inside = _restore_plan(window_id, int(n), h)
    if recorded2 != recorded:
        raise Refused("the checkpoint's record changed while you were confirming; nothing changed", "changed")
    scopes = [x for x in meta.get("scopes") or [] if isinstance(x, str) and os.path.isabs(x)]
    tar_path = os.path.join(ckpt_dir(window_id, h), "%d.tar" % int(n))
    fd = os.open(tar_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    members = {}
    with os.fdopen(fd, "rb") as raw, tarfile.open(fileobj=raw, mode="r") as tf:
        for ti in tf.getmembers():
            name = ti.name
            if name.startswith("/") or ".." in name.split("/") or not ti.isfile():
                raise Refused("the checkpoint holds an unsafe entry (%s): refused" % name[:80], "traversal")
            p = "/" + name
            if p not in recorded or not inside(p):
                raise Refused("the checkpoint holds a path it did not record: refused", "traversal")
            data = tf.extractfile(ti).read()
            if hashlib.sha256(data).hexdigest() != recorded[p]["sha256"]:
                raise Refused("the checkpoint's copy of %s does not match its record: refused" % p, "damaged")
            members[p] = (data, recorded[p]["mode"])
    removed = 0
    for p in later:
        if inside(p) and _remove_later(p, scopes):
            removed += 1
    restored = 0
    for p, (data, mode) in sorted(members.items()):
        parent = os.path.dirname(p)
        if not os.path.isdir(parent):
            os.makedirs(parent, exist_ok=True)
        if not _parents_real(p, scopes):
            raise Refused("the folder of %s is a link now: refused" % p, "link")
        _write_replace(p, data, int(mode) & 0o777)
        restored += 1
    try:
        journal(["restore", "window=%s" % window_id, "n=%d" % int(n), "files=%d" % restored, "removed=%d" % removed])
    except Exception:                                      # noqa: BLE001
        pass
    return {"restored": restored, "removed": removed, "dry_run": False}


def _parents_real(p, scopes):
    """Every folder from p's scope down to p's parent is a real folder (lstat: not a link) whose resolved path is
    itself, so nothing below is reached through a link swapped in after the plan (D2 review L2). A scope that is a
    single file (p == scope) needs its parent folder real (re-check N1)."""
    for sc in scopes:
        if p == sc:
            parent = os.path.dirname(sc)
            try:
                st = os.lstat(parent)
            except OSError:
                return False
            return (not stat.S_ISLNK(st.st_mode)) and stat.S_ISDIR(st.st_mode) and os.path.realpath(parent) == parent
        if not p.startswith(sc.rstrip("/") + "/"):
            continue
        cur = sc
        rest = [x for x in os.path.relpath(os.path.dirname(p), sc).split(os.sep) if x and x != "."]
        for part in [None] + rest:
            if part is not None:
                cur = os.path.join(cur, part)
            try:
                st = os.lstat(cur)
            except OSError:
                return False
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode) or os.path.realpath(cur) != cur:
                return False
        return True
    return False


def _remove_later(p, scopes):
    """Remove one file made after the checkpoint: only when each folder above it is real (_parents_real), and only
    a regular file or a link (the link itself, never what it points to). -> True when removed."""
    if not _parents_real(p, scopes):
        alert("restore-skip", path=printable_path(p), why="a folder above it is a link or gone")
        return False
    try:
        st = os.lstat(p)
    except OSError:
        return False
    if not (stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode)):
        return False
    try:
        os.unlink(p)
        return True
    except OSError:
        return False


def _write_replace(p, data, mode):
    """Write `data` to a new private temp file beside `p` and rename it over `p`: the old directory entry is replaced,
    never written through (a hard link or a link at `p` keeps its other file untouched; D2 review L2)."""
    d = os.path.dirname(p)
    tmp = os.path.join(d, ".gt-restore-%d-%s.tmp" % (os.getpid(), secrets.token_hex(4)))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, p)
    except BaseException:
        _rm(tmp)
        raise


# ---------------------------------------------------------------- the review-loop pump (P3)
def pwd_home():
    """The home folder from the password database (as gt_settings does), never from $HOME."""
    try:
        import pwd
        return pwd.getpwuid(os.getuid()).pw_dir
    except Exception:                                      # noqa: BLE001 - Windows: no pwd module
        return os.path.expanduser("~")


def default_hooks_dir():
    return os.path.join(pwd_home(), ".claude", "golden-thread", "hooks")


def _integrity_default(resolved):
    """-> None when integrity is off; True when D1's sealed record names `resolved` and its sha256 matches; else
    False (pump-unsealed)."""
    import gt_integrity
    h = pwd_home()
    if not gt_integrity.active(h):
        return None
    rec = gt_integrity.read_record(h) or {}
    files = rec.get("files") if isinstance(rec, dict) else None
    rel = os.path.relpath(resolved, os.path.join(h, ".claude")).replace(os.sep, "/")
    want = files.get(rel) if isinstance(files, dict) else None
    return bool(isinstance(want, str) and want == gt_integrity.sha256_file(resolved))


def run_pump(window_id, hooks_dir=None, timeout=PUMP_TIMEOUT, integrity=None, h=None, log=None):
    """Run D7's `gt_review_loop.py tick --window <id>` once, under fixed rules. `hooks_dir` is an in-process
    parameter only (no variable, no flag): tests pass a fixture folder. -> a status word: bad-window, absent,
    refused-link, refused-outside, pump-unsealed, busy, ok, failed, timeout."""
    log = log or (lambda event, **kw: alert(event, h, **kw))
    if not (isinstance(window_id, str) and WINDOW_ID_RE.match(window_id)):
        log("pump-bad-window")
        return "bad-window"
    hd = hooks_dir or default_hooks_dir()
    script = os.path.join(hd, "gt_review_loop.py")
    if not os.path.lexists(script):
        return "absent"
    try:
        if stat.S_ISLNK(os.lstat(script).st_mode):
            log("pump-refused", why="link")
            return "refused-link"
        resolved = os.path.realpath(script)
        root = os.path.realpath(hd)
        st = os.stat(resolved)
    except OSError:
        return "absent"
    if not stat.S_ISREG(st.st_mode) or os.path.commonpath([resolved, root]) != root or resolved == root:
        log("pump-refused", why="outside")
        return "refused-outside"
    check = integrity if integrity is not None else _integrity_default
    try:
        verdict = check(resolved)
    except Exception:                                      # noqa: BLE001 - unknown means do not run
        verdict = False
    if verdict is False:
        log("pump-unsealed", script=os.path.basename(resolved))
        return "pump-unsealed"
    try:
        lk = Lock("pump.lock", h=h, wait=0)
        lk.__enter__()
    except Refused:
        return "busy"
    try:
        ph = pwd_home()
        env = {"HOME": ph, "PATH": "/usr/bin:/bin", "LANG": os.environ.get("LANG") or "en_US.UTF-8"}
        try:
            import pwd
            user = pwd.getpwuid(os.getuid()).pw_name
        except Exception:                                  # noqa: BLE001
            user = os.environ.get("USER") or ""
        env["USER"] = env["LOGNAME"] = user
        argv = [sys.executable, "-I", resolved, "tick", "--window", window_id]
        try:
            proc = subprocess.Popen(argv, cwd="/", env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError as e:
            log("pump-failed", why=type(e).__name__)
            return "failed"
        try:
            rc = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
            proc.wait()
            log("pump-timeout", seconds=timeout)
            return "timeout"
        if rc != 0:
            log("pump-failed", rc=rc)
            return "failed"
        return "ok"
    finally:
        lk.__exit__(None, None, None)


def pump_loop(hooks_dir=None, pace=PUMP_PACE, sleep=time.sleep, h=None, integrity=None, cl=None):
    """`gt_anchor.py pump` (core-only installs): run_pump while the window is open, waiting `pace` s after each
    return; on close, exit. -> the number of pumps run."""
    n = 0
    while True:
        w = read_window(h)
        if why_not_ok(w) is not None:
            close_if_due(h=h, cl=cl)
            return n
        run_pump(w["window_id"], hooks_dir=hooks_dir, integrity=integrity, h=h)
        n += 1
        sleep(pace)


# ---------------------------------------------------------------- mc_remote (section 7)
def mc_remote_state(h=None, admin_file_paths=None):
    """-> (allowed, why). Allowed only when vault-config.json says mc_remote exactly "on" AND the unlock policy's
    `gt:mc:remote` is not deny (an unreadable policy counts as deny). Never raises."""
    try:
        cfg = read_json(os.path.join(h or home(), ".claude", "vault-config.json"), {}) or {}
        if cfg.get("mc_remote") != "on":
            return False, "remote paths off (mc_remote): turn on at a terminal with gt_settings.py set mc_remote on"
        import gt_unlock_policy as P
        if not P.mc_remote_policy_ok(h, admin_file_paths=admin_file_paths):
            return False, "remote paths off (mc_remote): the unlock policy denies gt:mc:remote on this machine"
        return True, "remote paths on (mc_remote)"
    except Exception as e:                                 # noqa: BLE001
        return False, "remote paths off (mc_remote): %s" % type(e).__name__


# ---------------------------------------------------------------- the work Mac's pin (section 7, D2 review M2)
ADMIN_PIN = {"scopes": {"gt:mc:remote": "deny"}}


def work_mac_marker(h=None):
    """Written by `install.sh --work-mac` (gt_anchor.py work-mac --mark): this install says it is a work Mac."""
    return os.path.join(h or home(), ".claude", "golden-thread", "work-mac.json")


def is_work_mac(h=None):
    return isinstance(read_json(work_mac_marker(h)), dict)


def mark_work_mac(h=None):
    d = os.path.dirname(work_mac_marker(h))
    os.makedirs(d, exist_ok=True)
    write_json(work_mac_marker(h), {"v": VERSION, "work_mac": True, "at": int(time.time())})


def admin_policy_path():
    import gt_unlock_policy as P
    return P.admin_paths()[0]


def pin_script(path=None, owner="root:wheel"):
    """The shell that writes the administrator file pinning gt:mc:remote to deny: refuses when a file is already
    there (an administrator then adds the one rule by hand, nothing of theirs is overwritten), else writes it owned
    by `owner`, mode 644, in a folder made by the same account. No secret in it."""
    import shlex
    path = path or admin_policy_path()
    body = json.dumps(ADMIN_PIN, sort_keys=True)
    return ('f=%s; if [ -e "$f" ]; then echo "$f is there already: add the scope gt:mc:remote at deny to its '
            'scopes by hand" >&2; exit 1; fi; mkdir -p "$(dirname "$f")" && printf \'%%s\\n\' %s > "$f" && '
            'chown %s "$f" && chmod 644 "$f"' % (shlex.quote(path), shlex.quote(body), owner))


def pin_command(path=None):
    """The exact command the owner or IT runs once, as root, on the work Mac (the installer never writes as root)."""
    import shlex
    return "sudo /bin/sh -c %s" % shlex.quote(pin_script(path))


def pin_state(admin_file_paths=None, trusted_uids=(0,)):
    import gt_unlock_policy as P
    return P.mc_remote_pin_state(admin_file_paths, trusted_uids)


def work_mac_report(h=None, admin_file_paths=None, trusted_uids=(0,)):
    """-> (level, line, fix): level "ok", "warn" or "none" (not a work Mac). A work Mac whose administrator file does
    not pin gt:mc:remote to deny is a warning, louder when mc_remote is also set on (only a user-writable file then
    stands between this Mac and the network paths); the fix is the pin command."""
    if not is_work_mac(h):
        return "none", "", ""
    state = pin_state(admin_file_paths, trusted_uids)
    if state == "unreadable":
        return "ok", "work Mac: the administrator file is unreadable, so remote paths stay off (fails closed)", ""
    if state == "pinned":
        return "ok", "work Mac: remote paths pinned off by the administrator file (gt:mc:remote deny)", ""
    cfg = read_json(os.path.join(h or home(), ".claude", "vault-config.json"), {}) or {}
    why = "the administrator file is absent" if state == "absent" else "the administrator file does not deny it"
    if cfg.get("mc_remote") == "on":
        return ("warn", "work Mac: mc_remote is ON and nothing pins it off (%s): only a user-writable setting holds "
                "remote paths" % why, pin_command())
    return "warn", "work Mac: remote paths are not pinned off (%s)" % why, pin_command()


# ---------------------------------------------------------------- status and the hook line
def status(h=None, cl=None):
    """-> a dict: window, slots, grants, problems (grant-tamper; a record drop still pending). Also retries pending
    record drops and deletes checkpoints of windows closed more than 7 days ago."""
    pending = retry_pending_drops(cl, h)
    delete_old_checkpoints(h)
    w = read_window(h)
    why = why_not_ok(w)
    slots = read_slots(w["window_id"], h) if window_shape_ok(w) else None
    grants = read_grants(h)
    problems = grant_tamper(h)
    for p in problems:
        alert("grant-tamper", h, problem=p)
    problems += ["drop-pending: the unlock authority still holds the record of closed window %s (retried at every "
                 "close and status)" % x for x in pending]
    return {"window": w if window_shape_ok(w) else None, "open": why is None, "why": why, "slots": slots,
            "grants": [e for e in grants["grants"].values() if isinstance(e, dict)], "problems": problems}


def _left_text(secs):
    secs = max(0, int(secs))
    return "%dh%02dm" % (secs // 3600, (secs % 3600) // 60)


def hook_line(h=None, is_claude=None):
    """The UserPromptSubmit line for the anchor session, counts only: never a subject, sender or body. Not the
    anchor, no window, or any error: ''."""
    try:
        w = read_window(h)
        if why_not_ok(w) is not None:
            return ""
        me = find_anchor(is_claude=is_claude)
        if me is None or me.get("pid") != w["anchor"]["pid"] or me.get("start") != w["anchor"]["start"]:
            return ""
        s = read_slots(w["window_id"], h) or _new_slots(w["window_id"])
        caps = w["caps"]
        unread = read_json(os.path.join(bridge_home(), "unread.json"), {})
        mail = len(unread) if isinstance(unread, (dict, list)) else 0
        appr = read_json(os.path.join(bridge_home(), "approvals.json"), {})
        pend = sum(1 for e in (appr.values() if isinstance(appr, dict) else [])
                   if isinstance(e, dict) and e.get("decision") is None)
        pend += sum(1 for e in read_grants(h)["grants"].values()
                    if isinstance(e, dict) and e.get("state") == "pending")
        return ("mc: window %s left, runs %d/%d, $%.2f/$%s, mail waiting %d, approvals pending %d"
                % (_left_text(w["ends_at"] - time.time()), int(s["runs_used"]), int(caps["runs"]),
                   float(s["usd_spent"]), ("%g" % float(caps["usd"])), int(mail), int(pend)))
    except Exception:                                      # noqa: BLE001 - fail open: no line
        return ""


# ---------------------------------------------------------------- CLI
def _print_status(st, out):
    w = st["window"]
    if not w:
        out.write("no run window: no workers\n")
    else:
        state = "open" if st["open"] else "closed (%s)" % (w.get("close_reason") or st["why"])
        out.write("window %s: %s; ends %s; anchor pid %s\n" % (w["window_id"], state, _clock_text(w["ends_at"]),
                                                               w["anchor"]["pid"]))
        c, s = w["caps"], st["slots"] or {}
        out.write("  caps: %d runs, $%s, $%s a run, %d at once; checkpoints %s GB (%s GB, %d files each)\n"
                  % (c["runs"], c["usd"], c["run_usd"], c["parallel"], c["cap_gb"], c["ckpt_gb"], c["ckpt_files"]))
        if s:
            live = [x for x in s["slots"].values() if x.get("state") in LIVE_STATES]
            out.write("  used: %d runs, $%.2f spent, $%.2f reserved; %d live slots\n"
                      % (s["runs_used"], s["usd_spent"], s["usd_reserved"], len(live)))
    for e in st["grants"]:
        out.write("grant %s: %s%s, match %02d, units %s, folder %s\n" % (
            e.get("id"), e.get("state"), (", %s per unit, %d used" % (e.get("per_unit"), len(e.get("used") or [])))
            if e.get("per_unit") else "", int(e.get("match") or 0),
            ",".join(u.get("unit", "?") for u in (e.get("action") or {}).get("units") or []),
            printable_path((e.get("action") or {}).get("root_path"))))
    for p in st["problems"]:
        out.write("%s\n" % p)


def main(argv=None, out=None, err=None):
    out, err = out or sys.stdout, err or sys.stderr
    ap = argparse.ArgumentParser(prog="gt_anchor.py", description="anchor sessions and run windows")
    sub = ap.add_subparsers(dest="cmd")
    o = sub.add_parser("open")
    o.add_argument("--hours", required=True)
    for k, t in (("runs", int), ("usd", float), ("run-usd", float), ("parallel", int), ("cap-gb", float),
                 ("ckpt-gb", float), ("ckpt-files", int)):
        o.add_argument("--" + k, type=t, default=None)
    sub.add_parser("close")
    s = sub.add_parser("status")
    s.add_argument("--json", action="store_true")
    g = sub.add_parser("grants")
    g.add_argument("--json", action="store_true")
    a = sub.add_parser("approve")
    a.add_argument("grant")
    a.add_argument("--rounds", type=int, default=None)
    a.add_argument("--per-unit", type=int, default=None)
    d = sub.add_parser("deny")
    d.add_argument("grant")
    r = sub.add_parser("restore")
    r.add_argument("target")
    r.add_argument("--yes", action="store_true")
    sub.add_parser("pump")
    sub.add_parser("hook-line")
    wm = sub.add_parser("work-mac")
    wm.add_argument("--mark", action="store_true")
    try:
        ns = ap.parse_args(argv)
    except SystemExit as e:
        return 2 if e.code else 0
    try:
        if ns.cmd == "open":
            caps = {"runs": ns.runs, "usd": ns.usd, "run_usd": ns.run_usd, "parallel": ns.parallel,
                    "cap_gb": ns.cap_gb, "ckpt_gb": ns.ckpt_gb, "ckpt_files": ns.ckpt_files}
            w = open_window(ns.hours, caps, out=out)
            c = w["caps"]
            out.write("run window %s open until %s: %d runs, $%s, %d at once. Workers start only inside it.\n"
                      % (w["window_id"], _clock_text(w["ends_at"]), c["runs"], c["usd"], c["parallel"]))
            return 0
        if ns.cmd == "close":
            closed = close("owner")
            out.write("run window closed; workers are stopped.\n" if closed else "no run window open.\n")
            return 0
        if ns.cmd in ("status", "grants"):
            st = status()
            if ns.json:
                out.write(json.dumps(st if ns.cmd == "status" else st["grants"], sort_keys=True, indent=1) + "\n")
            else:
                _print_status(st, out)
            return 0
        if ns.cmd in ("approve", "deny"):
            e = decide_grant(ns.grant, ns.cmd, rounds=getattr(ns, "rounds", None),
                             per_unit=getattr(ns, "per_unit", None), out=out)
            out.write("%s: %s (via mac-cli)\n" % (e["id"], e["state"]))
            return 0
        if ns.cmd == "restore":
            m = re.match(r"\A([0-9a-f]{16})/([1-9][0-9]{0,5})\Z", ns.target)
            if not m:
                err.write("usage: restore <window id>/<n>\n")
                return 2
            res = restore(m.group(1), int(m.group(2)), yes=ns.yes, out=out)
            if not res["dry_run"]:
                out.write("restored %d files, removed %d later files\n" % (res["restored"], res["removed"]))
            return 0
        if ns.cmd == "pump":
            n = pump_loop()
            out.write("window closed: the pump ran %d times and stopped\n" % n)
            return 0
        if ns.cmd == "work-mac":
            if ns.mark:
                mark_work_mac()
            if not is_work_mac():
                if sys.platform == "darwin":
                    out.write("On a work Mac, pin remote paths off for good: install.sh --work-mac (or gt_anchor.py "
                              "work-mac --mark) prints the one root command.\n")
                return 0
            level, line, fix = work_mac_report()
            out.write(line + "\n")
            if level == "warn":
                out.write("Run this once as root (or ask IT); it writes %s and holds no secret:\n  %s\n"
                          "Note: an administrator file also turns gt unlock's policy on for this Mac.\n"
                          % (admin_policy_path(), fix))
            return 0
        if ns.cmd == "hook-line":
            line = hook_line()
            if line:
                out.write(line + "\n")
            return 0
        ap.print_help(err)
        return 2
    except Refused as e:
        err.write("refused: %s\n" % e)
        return 2 if e.code == "usage" else 1


if __name__ == "__main__":
    sys.exit(main())
