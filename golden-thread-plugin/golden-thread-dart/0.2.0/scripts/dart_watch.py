#!/usr/bin/env python3
"""dart_watch.py: keep the long-running build loops alive.

Standard library only.

  dart_watch.py check  --config dart-loops.json --state DIR
  dart_watch.py run    --config dart-loops.json --state DIR [--interval 60]
  dart_watch.py alerts --state DIR     (exit 3 if unread alerts, 0 if none)
  dart_watch.py ack    --state DIR

Unnamed, the loop list is ~/.claude/golden-thread/dart-loops.json and the state folder is
~/.claude/golden-thread/state/dart-watch. `run --detach` starts the watcher in the background.

The loop list is defined in dart-loops.json:
  [{"name", "argv", "cwd", "log", "quiet_minutes" or null,
    "restarts_per_hour", "ends_when_done": bool}]

The watcher never kills anything. A loop is tracked by the PID the watcher
recorded when it started it, confirmed by the process command line.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
try:
    import msvcrt
except ImportError:
    msvcrt = None

TAIL_LINES = 30
TRACEBACK_HEAD = "Traceback (most recent call last)"
DEFAULT_RESTARTS_PER_HOUR = 3
EXIT_UNREAD = 3
EXIT_REFUSED = 2


class ConfigError(Exception):
    pass


# ---- defaults ----------------------------------------------------------
def _state_dir(args):
    return args.state or os.path.expanduser("~/.claude/golden-thread/state/dart-watch")


def _loops(args):
    """A named list must exist. With none named, the owner's list; no such file means no loops."""
    if args.config:
        return load_config(args.config)
    own = os.path.expanduser("~/.claude/golden-thread/dart-loops.json")
    return load_config(own) if os.path.exists(own) else []


# ---- config ------------------------------------------------------------
def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def load_config(path):
    if not path or not os.path.isfile(path):
        raise ConfigError("loop list file not found: %s" % path)
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as exc:
        raise ConfigError("loop list file %s cannot be read as JSON: %s" % (path, exc))
    if not isinstance(data, list):
        raise ConfigError("loop list file %s must hold a JSON list of loops" % path)
    loops = []
    seen = set()
    for i, raw in enumerate(data):
        where = "%s entry %d" % (path, i)
        if not isinstance(raw, dict):
            raise ConfigError("%s is not an object" % where)
        name = raw.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ConfigError("%s has no \"name\"" % where)
        if name in seen:
            raise ConfigError("%s repeats the name %r" % (where, name))
        seen.add(name)
        argv = raw.get("argv")
        if (not isinstance(argv, list) or not argv
                or not all(isinstance(a, str) and a for a in argv)):
            raise ConfigError("%s (%s): \"argv\" must be a non-empty list of strings" % (where, name))
        cwd = raw.get("cwd")
        if cwd is not None and not isinstance(cwd, str):
            raise ConfigError("%s (%s): \"cwd\" must be a string or null" % (where, name))
        log = raw.get("log")
        if log is not None and not isinstance(log, str):
            raise ConfigError("%s (%s): \"log\" must be a string or null" % (where, name))
        quiet = raw.get("quiet_minutes")
        if quiet is not None and (not _is_number(quiet) or quiet <= 0):
            raise ConfigError("%s (%s): \"quiet_minutes\" must be a positive number or null" % (where, name))
        cap = raw.get("restarts_per_hour", DEFAULT_RESTARTS_PER_HOUR)
        if not _is_number(cap) or cap < 0:
            raise ConfigError("%s (%s): \"restarts_per_hour\" must be a number >= 0" % (where, name))
        ends = raw.get("ends_when_done", False)
        if not isinstance(ends, bool):
            raise ConfigError("%s (%s): \"ends_when_done\" must be true or false" % (where, name))
        loops.append({
            "name": name,
            "argv": list(argv),
            "cwd": cwd or None,
            "log": log or None,
            "quiet_minutes": quiet,
            "restarts_per_hour": cap,
            "ends_when_done": ends,
        })
    return loops


# ---- small helpers -----------------------------------------------------
def _stamp(now=None):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now))


def _safe(name):
    return re.sub(r"[^A-Za-z0-9_.-]", "_", name) or "loop"


def _log_path(loop):
    log = loop.get("log")
    if not log:
        return None
    if not os.path.isabs(log) and loop.get("cwd"):
        return os.path.join(loop["cwd"], log)
    return log


def _tail(path, count):
    if not path:
        return []
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - 256 * 1024))
            data = f.read()
    except OSError:
        return []
    return data.decode("utf-8", "replace").splitlines()[-count:]


def _ends_with_traceback(lines):
    """True when the log ends with a Python traceback."""
    lines = [ln for ln in lines if ln.strip()]
    head = None
    for i, line in enumerate(lines):
        if line.startswith(TRACEBACK_HEAD):
            head = i
    if head is None:
        return False
    after = lines[head + 1:]
    if not after:
        return True
    # frames are indented; only the final exception line is not
    return all(ln[:1] in (" ", "\t") for ln in after[:-1])


def _lock(path, block):
    """Take an exclusive lock on path. Returns the open file, or None."""
    f = open(path, "a+")
    try:
        if fcntl is not None:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | (0 if block else fcntl.LOCK_NB))
        elif msvcrt is not None:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_LOCK if block else msvcrt.LK_NBLCK, 1)
    except OSError:
        f.close()
        return None
    return f


def _write_atomic(path, text):
    tmp = "%s.tmp.%d" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


# ---- process tracking --------------------------------------------------
def _signature(argv):
    if len(argv) > 1:
        return " ".join(argv[1:])
    return os.path.basename(argv[0])


def _win_alive(pid):
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return False
        code = ctypes.c_ulong()
        ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel32.CloseHandle(handle)
        return bool(ok) and code.value == 259
    except Exception:
        return False


def _command_line(pid):
    """Return (known, text). known False means the command line cannot be read."""
    if os.path.exists("/proc/self/cmdline"):
        try:
            with open("/proc/%d/cmdline" % pid, "rb") as f:
                raw = f.read()
        except OSError:
            return True, None
        return True, raw.replace(b"\0", b" ").decode("utf-8", "replace").strip()
    try:
        proc = subprocess.run(
            ["ps", "-ww", "-o", "command=", "-p", str(pid)],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return False, None
    text = proc.stdout.decode("utf-8", "replace").strip()
    if proc.returncode != 0 or not text:
        return True, None
    return True, text


def is_running(pid, signature):
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        done, _status = os.waitpid(pid, os.WNOHANG)
        if done == pid:
            return False
    except (OSError, AttributeError):
        pass  # not our child (the usual case): look it up instead
    if os.name == "nt":
        return _win_alive(pid)
    known, text = _command_line(pid)
    if not known:
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return True
    if not text:
        return False
    return (signature or "") in text


def start_loop(loop):
    """Start the loop detached; its output is appended to its log."""
    log = _log_path(loop)
    out = None
    kwargs = {
        # never the caller's folder: a relative argv would run whatever sits there
        "cwd": loop.get("cwd") or os.path.expanduser("~"),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if os.name == "nt":
        kwargs["creationflags"] = 0x00000008 | 0x00000200
    else:
        kwargs["start_new_session"] = True
    try:
        if log:
            parent = os.path.dirname(log)
            if parent:
                os.makedirs(parent, exist_ok=True)
            out = open(log, "ab")
            kwargs["stdout"] = out
            kwargs["stderr"] = subprocess.STDOUT
        proc = subprocess.Popen(loop["argv"], **kwargs)
    finally:
        if out is not None:
            out.close()
    return proc.pid


# ---- alerts ------------------------------------------------------------
def write_alert(state_dir, name, reason, tail, now=None):
    now = time.time() if now is None else now
    reason = " ".join(str(reason).split())
    alert_dir = os.path.join(state_dir, "alerts")
    os.makedirs(alert_dir, exist_ok=True)
    base = "%s-%s" % (time.strftime("%Y%m%d-%H%M%S", time.localtime(now)), _safe(name))
    path = os.path.join(alert_dir, base + ".txt")
    n = 1
    while os.path.exists(path):
        n += 1
        path = os.path.join(alert_dir, "%s-%d.txt" % (base, n))
    body = [
        "time: %s" % _stamp(now),
        "loop: %s" % name,
        "reason: %s" % reason,
        "",
        "last %d log lines:" % TAIL_LINES,
    ]
    body.extend(tail[-TAIL_LINES:] if tail else ["(no log lines)"])
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(body) + "\n")
    with open(os.path.join(state_dir, "ALERTS.txt"), "a", encoding="utf-8") as f:
        f.write("%s\t%s\t%s\t%s\n" % (_stamp(now), name, reason, path))
    return path


def _alert_lines(state_dir):
    try:
        with open(os.path.join(state_dir, "ALERTS.txt"), encoding="utf-8", errors="replace") as f:
            return [ln for ln in f.read().splitlines() if ln.strip()]
    except OSError:
        return []


def _acked(state_dir):
    try:
        with open(os.path.join(state_dir, "ALERTS.ack"), encoding="utf-8") as f:
            return max(0, int(f.read().strip() or "0"))
    except (OSError, ValueError):
        return 0


def unread_alerts(state_dir):
    lines = _alert_lines(state_dir)
    acked = _acked(state_dir)
    if acked > len(lines):
        acked = 0
    return lines[acked:]


# ---- check -------------------------------------------------------------
def _load_state(state_dir):
    try:
        with open(os.path.join(state_dir, "state.json"), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_state(state_dir, state):
    _write_atomic(os.path.join(state_dir, "state.json"), json.dumps(state, indent=1, sort_keys=True))


def _try_start(loop, st, state_dir, tail, now):
    try:
        pid = start_loop(loop)
    except (OSError, ValueError) as exc:
        st["pid"] = None
        write_alert(state_dir, loop["name"], "could not start: %s" % exc, tail, now)
        return False
    st["pid"] = pid
    st["sig"] = _signature(loop["argv"])
    st["started_at"] = now
    st["silent"] = False
    return True


def _check_loop(loop, st, state_dir, now):
    name = loop["name"]
    log = _log_path(loop)

    if is_running(st.get("pid"), st.get("sig")):
        quiet = loop.get("quiet_minutes")
        if quiet is None:
            st["silent"] = False
            return
        last = st.get("started_at") or 0
        try:
            if log:
                last = max(last, os.path.getmtime(log))
        except OSError:
            pass
        if now - last > quiet * 60:
            if not st.get("silent"):
                st["silent"] = True
                write_alert(
                    state_dir, name,
                    "silent: no log output for over %s minutes (left running)" % quiet,
                    _tail(log, TAIL_LINES), now,
                )
        else:
            st["silent"] = False
        return

    # not running
    if not st.get("started"):
        st["started"] = True
        st["restarts"] = []
        _try_start(loop, st, state_dir, _tail(log, TAIL_LINES), now)
        return

    tail = _tail(log, TAIL_LINES)
    if loop.get("ends_when_done") and not _ends_with_traceback(_tail(log, 400)):
        st["done"] = True
        return
    st["done"] = False

    restarts = [t for t in st.get("restarts", []) if _is_number(t) and now - t < 3600]
    st["restarts"] = restarts
    cap = loop.get("restarts_per_hour", DEFAULT_RESTARTS_PER_HOUR)
    if len(restarts) >= cap:
        if not st.get("capped"):
            st["capped"] = True
            write_alert(
                state_dir, name,
                "not running and over restarts_per_hour (%s): not restarting" % cap,
                tail, now,
            )
        return
    st["capped"] = False
    write_alert(state_dir, name, "not running: restarting", tail, now)
    restarts.append(now)
    _try_start(loop, st, state_dir, tail, now)


def check_once(loops, state_dir):
    os.makedirs(state_dir, exist_ok=True)
    lock = _lock(os.path.join(state_dir, "check.lock"), True)
    try:
        state = _load_state(state_dir)
        for loop in loops:
            st = state.get(loop["name"])
            if not isinstance(st, dict):
                st = {}
                state[loop["name"]] = st
            try:
                _check_loop(loop, st, state_dir, time.time())
            finally:
                _save_state(state_dir, state)
    finally:
        if lock is not None:
            lock.close()


# ---- commands ----------------------------------------------------------
def _refuse(exc):
    sys.stderr.write("dart_watch: refused: %s\n" % exc)
    return EXIT_REFUSED


def cmd_check(args):
    try:
        loops = _loops(args)
    except ConfigError as exc:
        return _refuse(exc)
    check_once(loops, args.state)
    return 0


def _detach(args):
    """Start this same watcher in its own session and return; a second one finds the lock and leaves."""
    os.makedirs(args.state, exist_ok=True)
    argv = [sys.executable, "-B", os.path.abspath(__file__), "run", "--state", os.path.abspath(args.state),
            "--interval", str(args.interval)]
    if args.config:
        argv += ["--config", os.path.abspath(args.config)]
    start_loop({"argv": argv, "cwd": None, "log": os.path.join(os.path.abspath(args.state), "watch.log")})
    return 0


def cmd_run(args):
    try:
        _loops(args)
    except ConfigError as exc:
        return _refuse(exc)
    if args.detach:
        return _detach(args)
    os.makedirs(args.state, exist_ok=True)
    lock = _lock(os.path.join(args.state, "watch.lock"), False)
    if lock is None:
        print("dart_watch: a watcher is already running on %s; nothing to do" % args.state)
        return 0
    hb = os.path.join(args.state, "watch.hb")
    try:
        while True:
            try:
                check_once(_loops(args), args.state)
            except ConfigError as exc:
                sys.stderr.write("dart_watch: refused: %s\n" % exc)
            except Exception as exc:  # keep the watcher itself alive
                sys.stderr.write("dart_watch: check failed: %r\n" % (exc,))
            try:
                _write_atomic(hb, "%s %d\n" % (_stamp(), os.getpid()))
            except OSError as exc:
                sys.stderr.write("dart_watch: cannot write %s: %s\n" % (hb, exc))
            time.sleep(max(1.0, args.interval))
    except KeyboardInterrupt:
        return 0
    finally:
        lock.close()


def cmd_alerts(args):
    unread = unread_alerts(args.state)
    if not unread:
        return 0
    for line in unread:
        print(line)
    return EXIT_UNREAD


def cmd_ack(args):
    if not os.path.isdir(args.state):
        return 0
    _write_atomic(os.path.join(args.state, "ALERTS.ack"), "%d\n" % len(_alert_lines(args.state)))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="Keep the long-running build loops alive.")
    sub = parser.add_subparsers(dest="command")

    p = sub.add_parser("check", help="check every loop once")
    p.add_argument("--config")
    p.add_argument("--state")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("run", help="check every 60 s and write DIR/watch.hb")
    p.add_argument("--config")
    p.add_argument("--state")
    p.add_argument("--interval", type=float, default=60.0)
    p.add_argument("--detach", action="store_true", help="start the watcher in the background and return")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("alerts", help="print unread alerts; exit 3 if any")
    p.add_argument("--state")
    p.set_defaults(func=cmd_alerts)

    p = sub.add_parser("ack", help="mark the alerts read")
    p.add_argument("--state")
    p.set_defaults(func=cmd_ack)

    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help(sys.stderr)
        return EXIT_REFUSED
    args.state = _state_dir(args)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
