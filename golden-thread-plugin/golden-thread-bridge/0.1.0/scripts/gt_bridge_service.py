#!/usr/bin/env python3
"""gt_bridge_service: generate (never load) the macOS launchd agents that start the bridge watcher at login and,
optionally, keep the Mac awake during a run window.

    gt_bridge_service.py [print] [--keep-awake]          the plist XML on stdout (the default)
    gt_bridge_service.py install --yes --launch-agents-dir DIR [--keep-awake]
                                                         writes DIR/<label>.plist (mode 644) and prints the
                                                         `launchctl bootstrap gui/<uid> <file>` command to run
    gt_bridge_service.py uninstall --launch-agents-dir DIR [--yes] [--keep-awake]
                                                         prints the `launchctl bootout` command; removes the file
                                                         only with --yes (and only if it is ours)
    gt_bridge_service.py keepawake-run --window-file F   the keep-awake wrapper the agent runs

This script never runs launchctl (or any other program, except caffeinate inside keepawake-run): the owner runs the
printed command. Global options (before the subcommand): --state-dir (default $BRIDGE_HOME or ~/.agent-bridge; logs
go to <state-dir>/logs, never /tmp), --bridge (the gt_bridge command, default ~/.local/bin/gt_bridge), --python (the
interpreter for the keep-awake wrapper, default /usr/bin/python3).

The watcher agent (com.goldenthread.bridge-watch) runs `gt_bridge watch` at load (login), and launchd starts it
again only when it exits with a failure (KeepAlive SuccessfulExit false), at most once per ThrottleInterval.

The keep-awake agent (com.goldenthread.bridge-keepawake) watches the run window file <state-dir>/run-window, which gt
core's gt_anchor.py writes when a run window opens and removes when it closes (0.23.0, D2: the `window` subcommand of
this script is gone, BREAKING; a window is opened only by gt_anchor.py open, with a fresh Touch ID). The file holds one
integer, the Unix time the window ends. While that file exists, is a regular file of this user that
nobody else can write, and its end has not passed, the wrapper keeps `caffeinate -i -w <wrapper pid>` running (idle
sleep is held off; caffeinate ends by itself if the wrapper dies). It stops at the earliest of: the file gone or
invalid, the time in it, 12 hours after the file was last written, 12 hours after the wrapper started.
Exit codes: 0 ok, 2 refused (usage, no --yes, unsafe path, a file that is not ours), 3 directory not found.
"""
import argparse, os, plistlib, shlex, stat, subprocess, sys, time

WATCH_LABEL = "com.goldenthread.bridge-watch"
AWAKE_LABEL = "com.goldenthread.bridge-keepawake"
THROTTLE = 30
CAP_HOURS = 12
CAFFEINATE = "/usr/bin/caffeinate"
TMP_ROOTS = ("/tmp", "/private/tmp", "/var/tmp", "/private/var/tmp")


class Refused(Exception):
    def __init__(self, msg, rc=2):
        super().__init__(msg)
        self.rc = rc


def default_state_dir():
    return os.environ.get("BRIDGE_HOME") or os.path.expanduser("~/.agent-bridge")


def abs_checked(path, what, no_tmp=False):
    p = os.path.expanduser(path)
    if not os.path.isabs(p):
        raise Refused(f"{what} must be an absolute path: {path}")
    p = os.path.normpath(p)
    if no_tmp:
        for root in TMP_ROOTS:
            if p == root or p.startswith(root + "/"):
                raise Refused(f"{what} must not be under {root} (anyone can write there and it is cleared)")
    return p


def window_path(state):
    return os.path.join(state, "run-window")


def watch_plist(bridge, state):
    logs = os.path.join(state, "logs")
    return {
        "Label": WATCH_LABEL,
        "ProgramArguments": [bridge, "watch"],
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ThrottleInterval": THROTTLE,
        "StandardOutPath": os.path.join(logs, "bridge-watch.log"),
        "StandardErrorPath": os.path.join(logs, "bridge-watch.err.log"),
        "EnvironmentVariables": {"BRIDGE_HOME": state},
    }


def keepawake_plist(python, state):
    logs = os.path.join(state, "logs")
    w = window_path(state)
    return {
        "Label": AWAKE_LABEL,
        "ProgramArguments": [python, "-I", "-S", os.path.abspath(__file__), "keepawake-run", "--window-file", w,
                             "--cap-hours", str(CAP_HOURS)],
        "RunAtLoad": True,
        "WatchPaths": [w],
        "KeepAlive": False,
        "ThrottleInterval": 10,
        "StandardOutPath": os.path.join(logs, "keepawake.log"),
        "StandardErrorPath": os.path.join(logs, "keepawake.err.log"),
    }


def _private_dir(path):
    os.makedirs(path, mode=0o700, exist_ok=True)
    st = os.lstat(path)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise Refused(f"{path} is not a directory of this user")
    os.chmod(path, 0o700)


def _atomic_write(path, data, mode):
    d = os.path.dirname(path)
    tmp = os.path.join(d, ".%s.%d.tmp" % (os.path.basename(path), os.getpid()))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), mode)
    try:
        os.fchmod(fd, mode)
        os.write(fd, data)
        os.fsync(fd)
    except BaseException:
        os.close(fd)
        os.unlink(tmp)
        raise
    os.close(fd)
    os.replace(tmp, path)


def _target(a, label):
    d = abs_checked(a.launch_agents_dir, "--launch-agents-dir")
    if not os.path.isdir(d):
        raise Refused(f"no such directory: {d}", 3)
    f = os.path.join(d, label + ".plist")
    if os.path.lexists(f):
        st = os.lstat(f)
        if not stat.S_ISREG(st.st_mode):
            raise Refused(f"{f} exists and is not a regular file (a symlink?): left alone")
    return f


def cmd_print(a, out, err):
    doc = keepawake_plist(a.python, a.state_dir) if a.keep_awake else watch_plist(a.bridge, a.state_dir)
    out.write(plistlib.dumps(doc).decode("utf-8"))
    return 0


def cmd_install(a, out, err):
    if not a.yes:
        raise Refused("install writes a launchd agent file: add --yes to do it (it is never loaded here)")
    label = AWAKE_LABEL if a.keep_awake else WATCH_LABEL
    f = _target(a, label)
    doc = keepawake_plist(a.python, a.state_dir) if a.keep_awake else watch_plist(a.bridge, a.state_dir)
    existed = os.path.exists(f)
    _private_dir(a.state_dir)
    _private_dir(os.path.join(a.state_dir, "logs"))
    _atomic_write(f, plistlib.dumps(doc), 0o644)
    uid = os.getuid()
    out.write(f"{'replaced' if existed else 'wrote'} {f} (not loaded).\n")
    if existed:
        out.write(f"If the old copy is loaded, unload it first:\n  launchctl bootout gui/{uid}/{label}\n")
    out.write(f"To load it, run:\n  launchctl bootstrap gui/{uid} {shlex.quote(f)}\n")
    if a.keep_awake:
        out.write("The Mac then stays awake only during a run window: gt_anchor.py open --hours H (at most "
                  f"{CAP_HOURS}), from inside a Claude Code session; gt_anchor.py close ends it.\n")
    return 0


def cmd_uninstall(a, out, err):
    label = AWAKE_LABEL if a.keep_awake else WATCH_LABEL
    f = _target(a, label)
    out.write(f"To unload it, run:\n  launchctl bootout gui/{os.getuid()}/{label}\n")
    if not os.path.exists(f):
        out.write(f"{f}: nothing to remove.\n")
        return 0
    try:
        with open(f, "rb") as fh:
            doc = plistlib.load(fh)
    except Exception:                                  # noqa: BLE001 -- unreadable: not provably ours
        doc = None
    if not isinstance(doc, dict) or doc.get("Label") != label:
        raise Refused(f"{f} is not this script's {label} agent: left alone")
    if not a.yes:
        out.write(f"would remove {f}; run again with --yes to remove it (after the bootout).\n")
        return 0
    os.unlink(f)
    out.write(f"removed {f}.\n")
    return 0


def window_deadline(path, cap_seconds):
    """The end of the run window, or None when there is no valid window."""
    try:
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) & 0o022:
            return None
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        try:
            raw = os.read(fd, 64)
        finally:
            os.close(fd)
        text = raw.decode("ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    if not text.isdigit() or len(text) > 12:
        return None
    return min(int(text), st.st_mtime + cap_seconds)


def keepawake_run(window_file, cap_hours=CAP_HOURS, poll=30, now=time.time, sleep=time.sleep, spawn=None, pid=None,
                  err=None):
    err = err or sys.stderr
    spawn = spawn or (lambda argv: subprocess.Popen(argv, stdin=subprocess.DEVNULL))
    pid = os.getpid() if pid is None else pid
    cap = min(float(cap_hours), CAP_HOURS) * 3600
    stop_by = now() + cap
    child = None
    try:
        while True:
            d = window_deadline(window_file, cap)
            t = now()
            end = None if d is None else min(d, stop_by)
            if end is None or t >= end:
                err.write("keep-awake: no run window (or it ended)\n")
                return 0
            if child is None or child.poll() is not None:
                child = spawn([CAFFEINATE, "-i", "-w", str(pid)])
            sleep(max(1.0, min(float(poll), end - t)))
    finally:
        if child is not None and child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=5)
            except Exception:                          # noqa: BLE001
                child.kill()


def parser():
    p = argparse.ArgumentParser(prog="gt_bridge_service.py",
                                description="Generate (never load) the launchd agents for the bridge watcher and the "
                                            "optional keep-awake run window. Never runs launchctl.")
    p.add_argument("--state-dir", default=default_state_dir(), help="bridge state dir (logs go to <state-dir>/logs)")
    p.add_argument("--bridge", default=os.path.expanduser("~/.local/bin/gt_bridge"), help="the gt_bridge command")
    p.add_argument("--python", default="/usr/bin/python3", help="interpreter for the keep-awake wrapper")
    s = p.add_subparsers(dest="cmd")
    x = s.add_parser("print", help="print the plist XML (default)")
    x.add_argument("--keep-awake", action="store_true", help="the keep-awake agent instead of the watcher")
    x = s.add_parser("install", help="write the plist file (needs --yes); prints the launchctl command")
    x.add_argument("--keep-awake", action="store_true")
    x.add_argument("--yes", action="store_true", help="really write the file")
    x.add_argument("--launch-agents-dir", required=True, help="e.g. ~/Library/LaunchAgents")
    x = s.add_parser("uninstall", help="print the bootout command; remove the file with --yes")
    x.add_argument("--keep-awake", action="store_true")
    x.add_argument("--yes", action="store_true", help="really remove the file")
    x.add_argument("--launch-agents-dir", required=True)
    x = s.add_parser("keepawake-run", help="the wrapper the keep-awake agent runs")
    x.add_argument("--window-file", required=True)
    x.add_argument("--cap-hours", type=float, default=CAP_HOURS)
    x.add_argument("--poll", type=float, default=30)
    return p


def main(argv=None, out=None, err=None):
    out = out or sys.stdout
    err = err or sys.stderr
    a = parser().parse_args(argv)
    try:
        a.state_dir = abs_checked(a.state_dir, "--state-dir", no_tmp=True)
        a.bridge = abs_checked(a.bridge, "--bridge")
        a.python = abs_checked(a.python, "--python")
        if a.cmd in (None, "print"):
            a.keep_awake = getattr(a, "keep_awake", False)
            return cmd_print(a, out, err)
        if a.cmd == "install":
            return cmd_install(a, out, err)
        if a.cmd == "uninstall":
            return cmd_uninstall(a, out, err)
        if a.cmd == "keepawake-run":
            w = abs_checked(a.window_file, "--window-file")
            return keepawake_run(w, a.cap_hours, a.poll, err=err)
    except Refused as e:
        err.write(f"gt_bridge_service: {e}\n")
        return e.rc
    return 2


if __name__ == "__main__":
    sys.exit(main())
