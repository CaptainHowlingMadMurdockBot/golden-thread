#!/usr/bin/env python3
"""DART supervisor: one launchd job that keeps DART's loops running.

Verbs:
  plan     print the label, the plist path, the program and the loops it would keep; writes nothing
  install  write the plist and load it (bootstrap), once; a repeat install changes nothing
  status   say whether the plist is there and whether launchd has the job
  remove   unload this job's own label and delete its own plist; nothing else is touched
  proof    read only: is the watcher a child of launchd, is each listed loop alive under the pid
           the watcher recorded, how old is the last tick, how many items are retrying, blocked
           and owner-needed, and is each engine route reachable or its item marked blocked
  run      what launchd starts: keep the configured loops alive (not for a person to run)

The loops are read from ~/.claude/golden-thread/dart/supervisor.json:
  {"loops": [{"name": "watch", "argv": ["/abs/program", "arg", ...], "route": "host:port"}, ...]}
The file must belong to the user and be writable by nobody else, and every program must be
an absolute path; otherwise no loop is started and the reason is printed. "route" is optional:
the engine address the loop needs (host:port, or an http(s) address). A loop whose route cannot
be reached is not started and is marked blocked until it can.

The watcher (run) writes what it did to ~/.claude/golden-thread/dart/supervisor-state.json on
every tick: its own pid and parent pid, the time, and each loop's pid and state. proof reads it.

Standard library only, Python 3.8+.
"""
import json
import os
import plistlib
import re
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
import urllib.parse

LABEL = "com.golden-thread.dart.supervisor"
LAUNCHCTL = "launchctl"
TICK_SECONDS = 2            # how often the watcher looks at its loops and writes its record
TICK_STALE = 30             # proof calls a tick older than this stale
ROUTE_TIMEOUT = 1.0         # seconds allowed for one connection to an engine route
OWNER_AFTER = 5             # short runs in a row after which a loop needs its owner


def home():
    return os.path.expanduser("~")


def domain():
    getuid = getattr(os, "getuid", None)
    return "gui/%d" % (getuid() if getuid else 0)


def service_target():
    return domain() + "/" + LABEL


def plist_path():
    return os.path.join(home(), "Library", "LaunchAgents", LABEL + ".plist")


def state_dir():
    return os.path.join(home(), ".claude", "golden-thread", "dart")


def log_path():
    return os.path.join(state_dir(), "supervisor.log")


def config_path():
    return os.path.join(state_dir(), "supervisor.json")


def state_path():
    return os.path.join(state_dir(), "supervisor-state.json")


def route_address(route):
    """-> (host, port) for "host:port" or an http(s) address, or None when it is neither."""
    text = route.strip()
    if "://" in text:
        try:
            parts = urllib.parse.urlsplit(text)
            host, port = parts.hostname, parts.port
        except ValueError:
            return None
        if port is None:
            port = {"http": 80, "https": 443}.get(parts.scheme.lower())
    else:
        host, sep, port_text = text.rpartition(":")
        host = host.strip("[]")
        port = int(port_text) if sep and port_text.isdigit() else None
    if not host or not port or not 0 < port < 65536:
        return None
    return host, port


def route_reachable(route):
    """True when a TCP connection to the route opens within ROUTE_TIMEOUT. Sends nothing."""
    address = route_address(route)
    if address is None:
        return False
    try:
        conn = socket.create_connection(address, timeout=ROUTE_TIMEOUT)
    except (OSError, ValueError):
        return False
    try:
        conn.close()
    except OSError:
        pass
    return True


def program():
    return [os.path.abspath(sys.executable), "-B", os.path.abspath(__file__), "run"]


def plist_bytes():
    job = {
        "Label": LABEL,
        "ProgramArguments": program(),
        "RunAtLoad": True,
        "KeepAlive": True,
        "ProcessType": "Background",
        "StandardOutPath": log_path(),
        "StandardErrorPath": log_path(),
    }
    return plistlib.dumps(job)


def read_bytes(path):
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except OSError:
        return None


def load_loops():
    """-> (loops, problem). loops: list of {"name", "argv"}; problem: why none were read, or None."""
    path = config_path()
    try:
        st = os.stat(path)
    except OSError:
        return [], None
    getuid = getattr(os, "getuid", None)
    if getuid is not None:
        if st.st_uid != getuid():
            return [], "%s does not belong to this user" % path
        if st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            return [], "%s is writable by others" % path
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        return [], "%s cannot be read: %s" % (path, exc)
    rows = data.get("loops") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return [], "%s has no \"loops\" list" % path
    loops, seen = [], set()
    for row in rows:
        if not isinstance(row, dict):
            return [], "%s: a loop is not an object" % path
        name, argv = row.get("name"), row.get("argv")
        if not isinstance(name, str) or not name or name in seen:
            return [], "%s: a loop has a missing or repeated name" % path
        if (not isinstance(argv, list) or not argv
                or not all(isinstance(a, str) and a for a in argv)
                or not os.path.isabs(argv[0])):
            return [], "%s: loop %r needs an argv list whose program is an absolute path" % (path, name)
        route = row.get("route")
        if route is not None and (not isinstance(route, str) or route_address(route) is None):
            return [], ("%s: loop %r has a route that is not host:port or an http(s) address"
                        % (path, name))
        seen.add(name)
        loop = {"name": name, "argv": list(argv)}
        if route is not None:
            loop["route"] = route
        loops.append(loop)
    return loops, None


def launchctl(*args):
    """-> (returncode, output). returncode is None when launchctl cannot be run."""
    try:
        proc = subprocess.run([LAUNCHCTL] + list(args), stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, universal_newlines=True)
    except OSError as exc:
        return None, str(exc)
    return proc.returncode, (proc.stdout or "").strip()


def is_loaded():
    rc, _ = launchctl("print", service_target())
    return rc == 0


def write_atomic(path, data, mode=0o644):
    folder = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(prefix=".dart-supervisor-", dir=folder)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def cmd_plan():
    loops, problem = load_loops()
    present = os.path.isfile(plist_path())
    current = present and read_bytes(plist_path()) == plist_bytes()
    print("label:   %s" % LABEL)
    print("domain:  %s" % domain())
    print("plist:   %s (%s)" % (plist_path(),
                                "current" if current else "differs" if present else "not written"))
    print("program: %s" % " ".join(program()))
    print("log:     %s" % log_path())
    print("loaded:  %s" % ("yes" if is_loaded() else "no"))
    print("loops:   %s" % config_path())
    if problem:
        print("  none: %s" % problem)
    elif not loops:
        print("  none configured")
    for loop in loops:
        print("  %s: %s" % (loop["name"], " ".join(loop["argv"])))
    print("plan only: nothing was written or loaded")
    return 0


def cmd_install():
    path, data = plist_path(), plist_bytes()
    same = read_bytes(path) == data
    loaded = is_loaded()
    if same and loaded:
        print("already installed: %s" % LABEL)
        return 0
    if loaded:                                    # an older plist is loaded: replace it
        rc, out = launchctl("bootout", service_target())
        if rc != 0:
            print("could not unload the old %s: %s" % (LABEL, out), file=sys.stderr)
            return 1
    os.makedirs(os.path.dirname(path), exist_ok=True)
    os.makedirs(state_dir(), exist_ok=True)
    if not same:
        write_atomic(path, data)
    rc, out = launchctl("bootstrap", domain(), path)
    if rc != 0:
        print("wrote %s but launchctl bootstrap failed: %s" % (path, out), file=sys.stderr)
        return 1
    print("installed: %s (%s)" % (LABEL, path))
    return 0


def cmd_status():
    present = os.path.isfile(plist_path())
    loaded = is_loaded()
    print("label:  %s" % LABEL)
    print("plist:  %s (%s)" % (plist_path(), "present" if present else "absent"))
    print("loaded: %s" % ("yes" if loaded else "no"))
    return 0 if loaded else 3


def cmd_remove():
    path = plist_path()
    present = os.path.isfile(path)
    loaded = is_loaded()
    if not present and not loaded:
        print("not installed: %s" % LABEL)
        return 0
    rc, out = launchctl("bootout", service_target())
    if rc != 0 and loaded:
        print("could not unload %s: %s" % (LABEL, out), file=sys.stderr)
        return 1
    if present:
        try:
            os.unlink(path)
        except OSError as exc:
            print("unloaded %s but could not delete %s: %s" % (LABEL, path, exc), file=sys.stderr)
            return 1
    print("removed: %s" % LABEL)
    return 0


def _say(text):
    print("%s dart-supervisor: %s" % (time.strftime("%Y-%m-%dT%H:%M:%S"), text), flush=True)


def _config_stamp():
    try:
        st = os.stat(config_path())
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def cmd_run():
    """Keep the loops alive. Exits when the loop file changes; launchd (KeepAlive) starts it again."""
    stamp = _config_stamp()
    loops, problem = load_loops()
    if problem:
        _say("no loops started: %s" % problem)
    elif not loops:
        _say("no loops configured in %s" % config_path())
    stopping = []

    def stop(_signum, _frame):
        stopping.append(True)
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, stop)

    slots = [{"loop": loop, "proc": None, "started": 0.0, "delay": 5.0, "next": 0.0,
              "state": "starting", "rc": None, "fails": 0} for loop in loops]
    record_problem = [None]

    def record():
        err = write_state(slots)
        if err != record_problem[0]:
            record_problem[0] = err
            _say("cannot write %s: %s" % (state_path(), err) if err
                 else "writing %s again" % state_path())

    record()                                      # the watcher's pid is on record before any loop starts
    try:
        while not stopping:
            now = time.time()
            for slot in slots:
                proc = slot["proc"]
                name = slot["loop"]["name"]
                if proc is not None:
                    rc = proc.poll()
                    if rc is None:
                        continue
                    ran = now - slot["started"]
                    if ran >= 60:
                        slot["delay"], slot["fails"] = 5.0, 0
                    else:
                        slot["delay"] = min(slot["delay"] * 2, 300.0)
                        slot["fails"] += 1
                    slot["next"] = now + slot["delay"]
                    slot["proc"] = None
                    slot["rc"] = rc
                    slot["state"] = "owner-needed" if slot["fails"] >= OWNER_AFTER else "retrying"
                    _say("%s exited with %s after %ds; again in %ds%s"
                         % (name, rc, ran, slot["delay"],
                            " (owner needed: %d short runs in a row)" % slot["fails"]
                            if slot["state"] == "owner-needed" else ""))
                if now >= slot["next"]:
                    route = slot["loop"].get("route")
                    if route and not route_reachable(route):
                        slot["delay"] = min(slot["delay"] * 2, 300.0)
                        slot["next"] = now + slot["delay"]
                        slot["state"] = "blocked"
                        _say("%s is blocked: its route %s cannot be reached; again in %ds"
                             % (name, route, slot["delay"]))
                        continue
                    try:
                        slot["proc"] = subprocess.Popen(slot["loop"]["argv"], stdin=subprocess.DEVNULL)
                        slot["started"] = now
                        slot["state"] = "running"
                        slot["rc"] = None
                        _say("started %s (pid %d)" % (name, slot["proc"].pid))
                    except OSError as exc:
                        slot["delay"] = min(slot["delay"] * 2, 300.0)
                        slot["next"] = now + slot["delay"]
                        slot["state"] = "owner-needed"
                        _say("could not start %s: %s; owner needed; again in %ds"
                             % (name, exc, slot["delay"]))
            record()
            if _config_stamp() != stamp:
                _say("the loop file changed; restarting")
                break
            time.sleep(TICK_SECONDS)
    finally:
        live = [s["proc"] for s in slots if s["proc"] is not None and s["proc"].poll() is None]
        for proc in live:
            try:
                proc.terminate()
            except OSError:
                pass
        deadline = time.time() + 10
        for proc in live:
            try:
                proc.wait(timeout=max(0.1, deadline - time.time()))
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                except OSError:
                    pass
    return 0


def write_state(slots):
    """Write the watcher's record (its pid, its parent, the time, each loop). -> None, or why not."""
    rows = []
    for slot in slots:
        proc = slot["proc"]
        rows.append({"name": slot["loop"]["name"],
                     "pid": proc.pid if proc is not None else None,
                     "state": slot["state"],
                     "rc": slot["rc"],
                     "route": slot["loop"].get("route")})
    data = {"watcher_pid": os.getpid(), "watcher_ppid": os.getppid(),
            "tick": time.time(), "loops": rows}
    try:
        os.makedirs(state_dir(), exist_ok=True)
        write_atomic(state_path(), json.dumps(data, indent=1).encode("utf-8"), 0o600)
    except OSError as exc:
        return str(exc)
    return None


def read_state():
    """-> (record, problem). record: what the watcher last wrote, or None with the reason."""
    path = state_path()
    raw = read_bytes(path)
    if raw is None:
        return None, "the watcher has written no record at %s" % path
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError as exc:
        return None, "%s cannot be read: %s" % (path, exc)
    if not isinstance(data, dict) or not isinstance(data.get("loops"), list):
        return None, "%s is not a watcher record" % path
    return data, None


def _pid(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def pid_alive(pid):
    """True when a process has this pid. Signal 0 only asks; nothing is sent."""
    if os.name == "nt":                           # no launchd there, and signal 0 is not a question
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _job_pid(text):
    """The pid launchd prints for the job, or None."""
    found = re.search(r"^\s*pid = (\d+)\s*$", text or "", re.M)
    return int(found.group(1)) if found else None


def cmd_proof():
    """Read only: print what can be proved about the watcher, its loops, its tick, its items and routes."""
    proved = True
    loops, problem = load_loops()
    state, state_problem = read_state()
    now = time.time()
    rows = {}
    for row in (state or {}).get("loops", []):
        if isinstance(row, dict) and isinstance(row.get("name"), str):
            rows[row["name"]] = row
    print("label:   %s" % LABEL)

    # 1. is the watcher a child of launchd? A launchctl listing alone does not make it one.
    watcher = _pid(state.get("watcher_pid")) if state else None
    parent = _pid(state.get("watcher_ppid")) if state else None
    rc, out = launchctl("print", service_target())
    job = _job_pid(out) if rc == 0 else None
    if state is None:
        print("watcher: not proved: %s" % state_problem)
        proved = False
    elif watcher is None:
        print("watcher: not proved: the record names no watcher pid")
        proved = False
    elif not pid_alive(watcher):
        print("watcher: recorded pid %d is not running: not supervised" % watcher)
        proved = False
    elif parent != 1:
        print("watcher: pid %d is not a child of launchd (its parent is pid %s): not supervised"
              % (watcher, parent if parent is not None else "unknown"))
        proved = False
    elif job != watcher:
        print("watcher: pid %d has parent pid 1 but launchd's job %s %s: not supervised"
              % (watcher, LABEL, "runs pid %d" % job if job else "is not loaded or has no pid"))
        proved = False
    else:
        print("watcher: pid %d is a child of launchd, as job %s" % (watcher, LABEL))

    # 2. is each listed loop alive under the pid the watcher recorded?
    print("loops:   %s" % config_path())
    if problem:
        print("  none: %s: not proved" % problem)
        proved = False
    elif not loops:
        print("  none configured")
    for loop in loops:
        name = loop["name"]
        row = rows.get(name)
        pid = _pid(row.get("pid")) if row else None
        if row is None:
            print("  %s: not running: the watcher recorded no pid for it" % name)
            proved = False
        elif pid is None:
            detail = str(row.get("state") or "no state recorded")
            if row.get("rc") is not None:
                detail += ", last exit %s" % row.get("rc")
            print("  %s: not running: no pid recorded (%s)" % (name, detail))
            proved = False
        elif not pid_alive(pid):
            print("  %s: dead: nothing runs under recorded pid %d" % (name, pid))
            proved = False
        else:
            print("  %s: alive under recorded pid %d" % (name, pid))

    # 3. how old is the last tick?
    tick = state.get("tick") if state else None
    if isinstance(tick, bool) or not isinstance(tick, (int, float)):
        print("tick:    none recorded: not proved")
        proved = False
    else:
        age = now - tick
        if age > TICK_STALE:
            print("tick:    %ds old: stale (the watcher ticks every %ds; stale after %ds)"
                  % (age, TICK_SECONDS, TICK_STALE))
            proved = False
        elif age < -TICK_STALE:
            print("tick:    %ds in the future: not proved" % -age)
            proved = False
        else:
            print("tick:    %ds old: fresh" % max(age, 0))

    # 4. how many items are retrying, blocked and owner-needed?
    if state is None:
        print("items:   not proved: %s" % state_problem)
        proved = False
    else:
        states = [row.get("state") for row in rows.values()]
        print("items:   %d retrying, %d blocked, %d owner-needed (of %d recorded)"
              % (states.count("retrying"), states.count("blocked"),
                 states.count("owner-needed"), len(states)))

    # 5. is each engine route reachable, or its item marked blocked?
    print("routes:")
    routed = [loop for loop in loops if loop.get("route")]
    if not routed:
        print("  none: no loop names an engine route: not proved")
        proved = False
    reach = {}
    for loop in loops:
        name, route = loop["name"], loop.get("route")
        if not route:
            if routed:
                print("  %s: names no engine route" % name)
            continue
        if route not in reach:
            reach[route] = route_reachable(route)
        marked = (rows.get(name) or {}).get("state") == "blocked"
        if reach[route]:
            print("  %s: %s reachable%s" % (name, route,
                                            "; item still marked blocked until the watcher's next try"
                                            if marked else ""))
        elif marked:
            print("  %s: %s unreachable; item marked blocked" % (name, route))
        else:
            print("  %s: %s unreachable and the item is not marked blocked" % (name, route))
            proved = False

    print("proof:   %s" % ("all proved" if proved else "NOT proved: see the lines above"))
    return 0 if proved else 1


VERBS = {"plan": cmd_plan, "install": cmd_install, "status": cmd_status,
         "remove": cmd_remove, "proof": cmd_proof, "run": cmd_run}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if len(argv) != 1 or argv[0] not in VERBS:
        print("usage: dart_supervisor.py plan|install|status|remove|proof", file=sys.stderr)
        return 2
    return VERBS[argv[0]]()


if __name__ == "__main__":
    sys.exit(main())
