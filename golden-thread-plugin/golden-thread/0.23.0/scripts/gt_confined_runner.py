# gt_confined_runner.py -- the supervisor that runs INSIDE a gt_confined box (D7, 0.23.0). Never imported: gt_confined
# reads this file from the installed core and passes its text with `python -I -B -c <source> <json args>`, so the box
# never reads gt code from disk (the core sits under the home folder, which the box cannot read).
#
# Protocol: lines on the channel fd (the write end of a pipe only this process holds; every child is started with
# close_fds=True). Each kind at most once, in this order:
#   START                       written before any tree code runs
#   NOSPAWN why=<w>             the child could not be started (no tree code ran)
#   END rc=<n> timed_out=<0|1>  the child has exited (or was killed at the inner deadline)
#   CLEAN                       macOS: the fenced __kill(-1, SIGKILL, 0) loop reached ESRCH (nothing of this box is left)
#   DIRTY passes=<n>            macOS: it did not reach ESRCH within REAP_SECS
#   NOFENCE why=<w>             the fence failed (before START: nothing ran; after END: "second-<w>")
# On Linux there is no fence and no kill(-1) (the kernel tears the pid namespace down when this process exits): START,
# END, CLEAN at once. UNVERIFIED on Linux in build 1a.
#
# __kill(-1, ...) is reachable ONLY through cleanup(), and cleanup() runs the whole fence first. A missing __kill or
# sandbox_check symbol is NOFENCE (infra): there is no POSIX kill(-1) fallback.
import ctypes
import errno
import json
import os
import signal
import sys
import time

A = json.loads(sys.argv[1])
CHAN = int(A["chan_fd"])
DARWIN = sys.platform == "darwin"
REAP_SECS = float(A.get("reap_secs", 2.0))
state = {"sent": set(), "child": None, "cleaning": False}


def masked():
    """Block SIGTERM; -> the mask to restore. The handler must never run between "kind recorded" and "line written"."""
    return signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})


def unmask(old):
    signal.pthread_sigmask(signal.SIG_SETMASK, old)


def out(kind, rest=""):
    """One protocol line; a kind is never written twice (the host fails a duplicate)."""
    old = masked()
    try:
        if kind in state["sent"]:
            return
        state["sent"].add(kind)
        try:
            os.write(CHAN, ((kind + " " + rest).rstrip() + "\n").encode())
        except OSError:
            pass
    finally:
        unmask(old)


def finish():
    try:
        os.close(CHAN)
    except OSError:
        pass
    os._exit(0)


if DARWIN:
    _libc = ctypes.CDLL(None, use_errno=True)
    try:
        _sc = _libc.sandbox_check
        _sc.restype, _sc.argtypes = ctypes.c_int, [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
        _kill = _libc.__kill
        _kill.restype, _kill.argtypes = ctypes.c_int, [ctypes.c_int, ctypes.c_int, ctypes.c_int]
    except AttributeError:
        _sc = _kill = None
    TAG = os.path.join(A["tagdir"], A["box_id"])
    CTL = os.path.join(A["tagdir"], "ctl")


def _eperm(pid):
    try:
        os.kill(pid, 0)                              # signal 0: a probe, sends nothing
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def fence():
    """-> "" when this process is provably inside its own gt box, else the reason. Every check must hold."""
    if _sc is None or _kill is None:
        return "missing-symbol"
    if os.getppid() != int(A["host_pid"]):
        return "ppid"
    if not _eperm(int(A["host_pid"])):
        return "host-signalable"
    if _sc(os.getpid(), None, 0) == 0:
        return "not-sandboxed"
    if _sc(os.getpid(), b"file-read-data", 1, ctypes.c_char_p(TAG.encode())) != 0:
        return "own-tag-denied"
    if _sc(os.getpid(), b"file-read-data", 1, ctypes.c_char_p(CTL.encode())) == 0:
        return "ctl-allowed"
    import resource
    want = int(A["nproc"])
    if resource.getrlimit(resource.RLIMIT_NPROC) != (want, want):
        return "nproc"
    return ""


def cleanup():
    """macOS: fence again, then __kill(-1, SIGKILL, 0) until it returns ESRCH, bounded at REAP_SECS. Linux: nothing."""
    if not DARWIN:
        out("CLEAN")
        return
    why = fence()
    if why:
        out("NOFENCE", "why=second-" + why)
        return
    t0, n = time.monotonic(), 0
    while True:
        ctypes.set_errno(0)
        r = _kill(-1, signal.SIGKILL, 0)
        e = ctypes.get_errno()
        n += 1
        if r == -1 and e == errno.ESRCH:
            out("CLEAN")
            return
        if time.monotonic() - t0 >= REAP_SECS:
            out("DIRTY", "passes=%d" % n)
            return
        time.sleep(0.002)


def reap_child():
    c = state["child"]
    if c is None:
        return None
    try:
        os.killpg(c.pid, signal.SIGKILL)             # the child's own group (its own session); the runner's child
    except OSError:
        pass
    try:
        return c.wait(timeout=1.0)
    except Exception:                                # noqa: BLE001
        return None


def on_term(signum, frame):
    """The host's stop (SIGCONT, then SIGTERM): kill the child's group, END if not out, then the cleanup, CLEAN."""
    if state["cleaning"]:
        return                                       # the main flow is in the cleanup already; it writes the last line
    if "START" not in state["sent"]:
        finish()                                     # no tree code ran: no line at all is infra on the host
    reap_child()
    out("END", "rc=-15 timed_out=1")
    state["cleaning"] = True
    cleanup()
    finish()


signal.signal(signal.SIGTERM, on_term)
if DARWIN:
    why = fence()
    if why:
        out("NOFENCE", "why=" + why)
        finish()
else:
    try:                                             # Linux: the child cannot open /proc/<runner>/fd (unverified here)
        ctypes.CDLL(None).prctl(4, 0, 0, 0, 0)       # PR_SET_DUMPABLE = 4
    except Exception:                                # noqa: BLE001
        pass

import subprocess  # noqa: E402

if A.get("op") == "test":
    argv = [sys.executable, "-B", A["file"], "-v"] + [str(n) for n in A.get("names") or ()]
    child_err = subprocess.STDOUT                    # unittest reports on stderr; one stream keeps its order and its end
elif A.get("shell"):
    argv = ["/bin/sh", "-c", A["command"]]
    child_err = None
else:
    argv = list(A["argv"])
    child_err = None
out("START")
try:
    state["child"] = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stderr=child_err, cwd=A.get("cwd") or None,
                                      close_fds=True, start_new_session=True)
except OSError as exc:
    _old = masked()
    out("NOSPAWN", "why=" + (errno.errorcode.get(exc.errno, "oserror").lower() if exc.errno else "oserror"))
    state["cleaning"] = True
    unmask(_old)
    cleanup()
    finish()
try:
    rc, timed_out = state["child"].wait(timeout=float(A["inner"])), 0
except subprocess.TimeoutExpired:
    rc, timed_out = reap_child(), 1
    rc = -9 if rc is None else rc
_old = masked()
out("END", "rc=%d timed_out=%d" % (rc, timed_out))
state["cleaning"] = True                             # from here a SIGTERM leaves the last line to this flow
unmask(_old)
# <after-end>
cleanup()
finish()
