#!/usr/bin/env python3
"""gt_translator_exec.py -- the gt-ai-translator daemon's supervising parent (gt 0.23.0, D4). Standard library only.

    gt_translator_exec.py daemon       the service unit's command (launchd agent, systemd --user unit, Windows logon task)
    gt_translator_exec.py lock-held    exit 1 when a daemon holds the instance lock, 0 when it is free (daemon status)

The unit runs `<python> -I -S ~/.claude/golden-thread/hooks/gt_translator_exec.py daemon`: gt's interpreter by its
absolute (stable) path, this file from gt's sealed hooks folder, no PATH lookup; -S as well as -I, so a venv's site and
its .pth lines never run (this file and what it loads are standard library only). At every start, before node runs:

  socket    systemd socket activation is taken only when LISTEN_FDS is 1 and LISTEN_PID is this process (read before
            anything else) and daemon.json says "socket": true; node then gets fd 3 (--listen-fd 3), else no fd 3.
  lock      ~/.config/gt-ai-translator/daemon.lock, flock LOCK_EX|LOCK_NB (msvcrt.locking on Windows), held by this
            process for its whole life and never inherited (Python's default), so the lock lives exactly as long as the
            daemon and a crash of either frees it. Held by another: exit 0 (a second start is not a failure to restart).
  checks    gt_translator_check.check_interpreter(sys.executable) (the realpath rules; the unit's own unresolved path
            and the links to it were checked by `daemon install`, and are again by install.sh's `--refresh`: Python
            reports a computed sys.executable for framework builds, so the unit's path cannot be re-read here) and
            verify_translator() (node and proxy.js against the module's MANIFEST, discovered under gt's plugin root): a
            refusal is logged and the exit is 2 (the unit throttles; `daemon status` prints it). An upgrade moves the
            release folder: discovery finds the new one here, so the unit needs no rewrite.
  log       ~/.config/gt-ai-translator/daemon.log (mode 600, no link), cut to its last 5 MiB at start; node's stderr.

Then node runs `proxy.js daemon --handoff-fd N --parent-fd M [--listen-fd 3]` with only the base variables (PATH, HOME,
USER, LOGNAME, LANG, LC_*, TMPDIR, TZ; on Windows also the system ones and the Program Files roots) plus
DBUS_SESSION_BUS_ADDRESS and XDG_RUNTIME_DIR for the Secret Service helper; no NODE_* ever. The handoff pipe carries
{"python": <this interpreter's realpath>}; node reads it and closes it. The parent pipe stays open in this process only:
node exits at its end of file, so a supervisor killed with SIGKILL leaves no daemon holding the port. SIGTERM, SIGHUP
and SIGINT are passed to node; the exit is node's (a signal: 128 + its number). Exit 3 (the port is held by another
process) is retried RETRIES times a second apart before it is passed on: right after a supervisor is SIGKILLed, the old
node may still hold the port for a moment.

Windows (unverified here: no Windows VM in this build): node is created suspended (CreateProcessW, CREATE_SUSPENDED),
assigned to a Job Object with JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE, then resumed, so neither node nor its gt_keystore
helper can outlive this process; node gets --job-object (the job stands in for the parent pipe; node accepts it only on
Windows) and the interpreter as --handoff-path. The task's restart policy sees node's code.

Exit: node's code | 0 another instance holds the lock | 2 a check refused or usage | 3 the port is held by another process
"""
import sys
sys.dont_write_bytecode = True
import os                                                                   # noqa: E402
ENV0 = dict(os.environ)                                                     # before anything changes it
LISTEN = ENV0.get("LISTEN_FDS") == "1" and ENV0.get("LISTEN_PID") == str(os.getpid())
import importlib.util, json, re, signal, stat, subprocess, time            # noqa: E401,E402

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.expanduser("~")
DIR = os.path.join(HOME, ".config", "gt-ai-translator")
LOG, LOCK, CONFIG = (os.path.join(DIR, n) for n in ("daemon.log", "daemon.lock", "daemon.json"))
LOG_MAX = 5 * 1024 * 1024
RETRIES = 5
NT = os.name == "nt"
BASE = re.compile(r"\A(?:PATH|HOME|USER|LOGNAME|LANG|LC_[A-Z0-9_]+|TMPDIR|TZ"
                  + (r"|SYSTEMROOT|WINDIR|APPDATA|LOCALAPPDATA|USERPROFILE|TEMP|TMP|PATHEXT|COMSPEC"
                     r"|PROGRAMFILES|PROGRAMFILES\(X86\)" if NT else "") + r")\Z", re.I if NT else 0)
HELPER = ("DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR")
NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


class Refused(Exception):
    """Why the daemon must not start: one line, paths and names only."""


def _check():
    """gt_translator_check from beside this file (gt's hooks folder): loaded by path, never from sys.path."""
    spec = importlib.util.spec_from_file_location("gt_translator_check_for_exec", os.path.join(HERE, "gt_translator_check.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _folder():
    """The config folder: made mode 700 when missing, else this user's, a real folder, mode 700."""
    if not os.path.lexists(DIR):
        os.makedirs(DIR, mode=0o700, exist_ok=True)
    st = os.lstat(DIR)
    if not stat.S_ISDIR(st.st_mode) or (not NT and (st.st_uid != os.getuid() or st.st_mode & 0o077)):
        raise Refused("%s must be a folder of this user, mode 700 (a link is never followed)" % DIR)


def _own_file(fd, path):
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or (not NT and st.st_uid != os.getuid()):
        os.close(fd)
        raise Refused("%s is not a regular file of this user with one name" % path)
    return st


def open_log():
    """daemon.log, append-only, mode 600, no link; over LOG_MAX it keeps its last LOG_MAX bytes. -> fd"""
    fd = os.open(LOG, os.O_RDWR | os.O_CREAT | os.O_APPEND | NOFOLLOW | getattr(os, "O_BINARY", 0), 0o600)
    st = _own_file(fd, LOG)
    if st.st_size > LOG_MAX:
        os.lseek(fd, st.st_size - LOG_MAX, os.SEEK_SET)
        tail = os.read(fd, LOG_MAX)
        os.ftruncate(fd, 0)
        os.write(fd, tail)
    return fd


def say(fd, msg):
    try:
        os.write(fd, ("%s gt_translator_exec: %s\n" % (time.strftime("%Y-%m-%dT%H:%M:%S"), msg)).encode("utf-8", "replace"))
    except OSError:
        pass


def take_lock():
    """-> the lock's fd (held until this process exits), or None when another process holds it."""
    fd = os.open(LOCK, os.O_RDWR | os.O_CREAT | NOFOLLOW | getattr(os, "O_BINARY", 0), 0o600)
    _own_file(fd, LOCK)
    try:
        if NT:
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    return fd


def lock_held():
    """1 when another process holds the lock, else 0 (the probe takes it for an instant and lets it go)."""
    try:
        _folder()
        fd = take_lock()
    except (OSError, Refused):
        return 0
    if fd is None:
        return 1
    os.close(fd)
    return 0


def socket_mode():
    """daemon.json's "socket" (false when the file is missing or unreadable; proxy.js checks the whole file)."""
    try:
        fd = os.open(CONFIG, os.O_RDONLY | NOFOLLOW)
        try:
            v = json.loads(os.read(fd, 1 << 16))
        finally:
            os.close(fd)
        return isinstance(v, dict) and v.get("socket") is True
    except (OSError, ValueError):
        return False


def node_env():
    return {k: v for k, v in ENV0.items() if BASE.match(k) or k in HELPER}


def spawn_posix(argv, env, log, python, listen):
    """node with the handoff pipe, the parent pipe and (socket mode) fd 3. -> (Popen, the parent pipe's write end)"""
    r_h, w_h = os.pipe()
    try:
        os.write(w_h, json.dumps({"python": python}).encode())
    finally:
        os.close(w_h)
    r_p, w_p = os.pipe()                                  # w_p: this process only (not inheritable)
    fds = (r_h, r_p) + ((3,) if listen else ())
    argv = argv + ["--handoff-fd", str(r_h), "--parent-fd", str(r_p)] + (["--listen-fd", "3"] if listen else [])
    try:
        p = subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log, pass_fds=fds,
                             cwd=HOME if os.path.isdir(HOME) else "/")
    finally:
        os.close(r_h)
        os.close(r_p)
    return p, w_p


def nt_argv(argv, python):
    """node's command line on Windows: --job-object (node runs inside this process's kill-on-close Job Object, which
    stands in for the POSIX parent pipe; node accepts the marker only on Windows) and the interpreter by path."""
    return argv + ["--job-object", "--handoff-path", python]


def spawn_nt(argv, env, log, python):  # pragma: no cover -- Windows only, unverified in this build
    """node created suspended, put in a kill-on-close Job Object, then resumed. -> (a waiter with wait(), the job)"""
    import ctypes
    import msvcrt
    from ctypes import wintypes as w
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class IO(ctypes.Structure):
        _fields_ = [(n, ctypes.c_ulonglong) for n in ("r", "w", "o", "rb", "wb", "ob")]

    class BASIC(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                    ("LimitFlags", w.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", w.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", w.DWORD), ("SchedulingClass", w.DWORD)]

    class EXT(ctypes.Structure):
        _fields_ = [("Basic", BASIC), ("Io", IO), ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    class SI(ctypes.Structure):
        _fields_ = [("cb", w.DWORD), ("lpReserved", w.LPWSTR), ("lpDesktop", w.LPWSTR), ("lpTitle", w.LPWSTR),
                    ("dwX", w.DWORD), ("dwY", w.DWORD), ("dwXSize", w.DWORD), ("dwYSize", w.DWORD),
                    ("dwXCountChars", w.DWORD), ("dwYCountChars", w.DWORD), ("dwFillAttribute", w.DWORD),
                    ("dwFlags", w.DWORD), ("wShowWindow", w.WORD), ("cbReserved2", w.WORD),
                    ("lpReserved2", ctypes.c_void_p), ("hStdInput", w.HANDLE), ("hStdOutput", w.HANDLE),
                    ("hStdError", w.HANDLE)]

    class PI(ctypes.Structure):
        _fields_ = [("hProcess", w.HANDLE), ("hThread", w.HANDLE), ("dwProcessId", w.DWORD), ("dwThreadId", w.DWORD)]

    job = k32.CreateJobObjectW(None, None)
    info = EXT()
    info.Basic.LimitFlags = 0x2000                         # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not job or not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
        raise Refused("the Job Object could not be made")
    out = msvcrt.get_osfhandle(log)
    os.set_handle_inheritable(out, True)
    si = SI()
    si.cb = ctypes.sizeof(SI)
    si.dwFlags = 0x100                                    # STARTF_USESTDHANDLES
    si.hStdOutput = si.hStdError = out
    pi = PI()
    block = "".join("%s=%s\0" % kv for kv in sorted(env.items())) + "\0"
    line = subprocess.list2cmdline(nt_argv(argv, python))
    flags = 0x4 | 0x400 | 0x08000000                       # CREATE_SUSPENDED | CREATE_UNICODE_ENVIRONMENT | CREATE_NO_WINDOW
    if not k32.CreateProcessW(None, ctypes.create_unicode_buffer(line), None, None, True, flags,
                              ctypes.create_unicode_buffer(block), HOME, ctypes.byref(si), ctypes.byref(pi)):
        raise Refused("node could not be started (%d)" % ctypes.get_last_error())
    if not k32.AssignProcessToJobObject(job, pi.hProcess):
        k32.TerminateProcess(pi.hProcess, 1)
        raise Refused("node could not be put in the Job Object")
    k32.ResumeThread(pi.hThread)
    k32.CloseHandle(pi.hThread)

    class Waiter:
        def wait(self):
            k32.WaitForSingleObject(pi.hProcess, 0xFFFFFFFF)
            code = w.DWORD()
            k32.GetExitCodeProcess(pi.hProcess, ctypes.byref(code))
            return code.value

        def send_signal(self, sig):
            pass

    return Waiter(), job


def daemon():
    try:
        _folder()
        log = open_log()
    except (OSError, Refused) as e:
        print("gt_translator_exec: %s" % (e if isinstance(e, Refused) else "the config folder or log cannot be used"),
              file=sys.stderr)
        return 2
    lock = None
    for _ in range(5):                                    # `daemon status` may probe the lock for an instant
        lock = take_lock()
        if lock is not None:
            break
        time.sleep(0.4)
    if lock is None:
        say(log, "another instance holds %s: this one exits" % LOCK)
        return 0
    started = time.time()
    tries = 0
    while True:
        try:
            tc = _check()
            python = tc.check_interpreter(sys.executable)
            checked = tc.verify_translator()
        except Exception as e:                            # noqa: BLE001 -- tc.Refused, or a check that cannot run
            say(log, "refused: %s" % (str(e)[:400] if type(e).__name__ == "Refused" else "the checks could not run"))
            return 2
        listen = LISTEN and socket_mode()
        if socket_mode() and not LISTEN:
            say(log, "daemon.json asks for socket activation but no socket was handed over: node binds the port")
        argv = [checked.node, checked.proxy_js, "daemon"]
        say(log, "starting node %s (%s)" % (checked.proxy_js, checked.status))
        if NT:  # pragma: no cover
            child, job = spawn_nt(argv, node_env(), log, python)
            rc = child.wait()
        else:
            child, keep = spawn_posix(argv, node_env(), log, python, listen)
            for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
                signal.signal(sig, lambda s, _f, c=child: c.send_signal(s))
            rc = child.wait()
            os.close(keep)
            rc = 128 - rc if rc < 0 else rc
        if rc == 3 and tries < RETRIES and time.time() - started < 60:
            tries += 1
            say(log, "the port is held (exit 3): trying again in a second (%d of %d)" % (tries, RETRIES))
            time.sleep(1)
            continue
        say(log, "node exited %d" % rc)
        return rc


def main(argv):
    if argv[:1] in (["-h"], ["--help"]):
        print(__doc__.strip())
        return 0
    if argv == ["daemon"]:
        return daemon()
    if argv == ["lock-held"]:
        return lock_held()
    print("usage: gt_translator_exec.py daemon | lock-held", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
