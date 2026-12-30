#!/usr/bin/env python3
"""lotrd: the gt-lotr daemon.

    lotrd [--home H | --zone Z] [--timeout S] [run | status | stop | restart]

run (the default) serves in the foreground. While it runs it holds an exclusive lock on
<home>/lotrd.pid (mode 0600, owned by this user), which records its pid, the kernel's start time
for that pid, and the home's real path. status, stop and restart act only on the daemon that
holds that lock. Before stop signals anything, it checks that the pid still has the recorded
start time and that it is a lotrd process. It never looks a process up by name or pattern, and
it never signals a stale or reused pid. restart starts a detached daemon with output to
<home>/lotrd.service.log. These subcommands install no launchd or systemd unit. status exits 0
when running, 3 when stopped, and 1 when the pid file cannot be verified.

Serves the unix socket (<home>/lotrd.sock, or gateway.json "socket") in modes local and hub,
and in mode hub also HTTP on gateway.json "listen" for enrolled clients. Both front doors
share one engine. SIGTERM / SIGINT stop it cleanly and remove the socket. A socket left by a
dead daemon is removed on start; a live one makes this exit 1 rather than steal it.

Mode client runs no daemon; mode hybrid is refused in 0.1.0.

0.5.0 (gt 0.21.4): in mode hub, gateway.json `listen.mcp_http: true` also serves POST /mcp on the
same HTTP port, MCP over HTTP for a plain MCP client (any MCP-over-HTTP connector); and
`listen.mcp_http_trust_loopback` is no longer read (gt-lotr 0.5.3): `?cid=` needs the Bearer
header; a leftover key prints a warning at start and keeps hub OAuth writes refused until it is
removed. mcp_http is off by default, must be a JSON true or false
(anything else stops the daemon with settings_invalid, never reads as true), and needs a restart
to change. See lotrlib/server.py.

0.3.0: on native Windows the local front door is a named pipe (gt core's gt_ipc: user-SID-only
DACL, remote clients rejected, first-instance only) instead of the unix socket; the
gateway.json "socket" setting does not apply there. Both doors identify every caller from the
kernel and, while gt unlock is on, hand that identity to the engine (lotrlib.unlock).
"""
import argparse
import json
import os
import signal
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

try:
    import fcntl
except ImportError:                        # native Windows: no pid file, no subcommands
    fcntl = None

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from lotrlib.errors import GatewayError          # noqa: E402
from lotrlib.util import lotr_home, read_json    # noqa: E402


def _fail(err):
    sys.stderr.write(json.dumps({"ok": False, "error": err}) + "\n")
    return 1


def registry_getter_for(path):
    """A getter that reloads the registry when registry.json's mtime changes."""
    state = {"mtime": None, "reg": None}
    lock = threading.Lock()

    def get():
        from lotrlib.registry import Registry
        with lock:
            m = os.stat(path).st_mtime_ns
            if state["reg"] is None or m != state["mtime"]:
                # the hub's live reload checks ownership and mode every time (review M2)
                state["reg"] = Registry.load(path, check_perms=True)
                state["mtime"] = m
            return state["reg"]
    return get


def _warn_listen(listen):
    """One stderr line per listen switch that widens access (phase 120). Silent when none is on."""
    try:
        from lotrlib import config
        for note in config.listen_notes(listen):
            sys.stderr.write("lotrd: WARNING " + note + "\n")
    except Exception:                      # noqa: BLE001 - advisory
        pass


PID_NAME = "lotrd.pid"
LOG_NAME = "lotrd.service.log"
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_SELF = os.path.abspath(__file__)


def _out(obj, rc=0):
    sys.stdout.write(json.dumps(obj) + "\n")
    return rc


def _proc_ident(pid):
    """-> (start-time string, command line) for a live pid, or (None, None) when there is none.

    The values come from the kernel (/proc) or from ps, never from a name search. The start time
    tells a reused pid apart from the process that wrote the pid file."""
    if type(pid) is not int or pid <= 0:
        return None, None
    if os.path.exists("/proc/self/stat"):
        proc = Path("/proc") / str(pid)
        try:
            stat_txt = (proc / "stat").read_text()
            raw = (proc / "cmdline").read_bytes()
        except OSError:
            return None, None
        try:
            start = stat_txt.rsplit(")", 1)[1].split()[19]     # field 22, starttime
        except IndexError:
            return None, None
        return "proc:" + start, raw.replace(b"\0", b" ").decode("utf-8", "surrogateescape").strip()
    ps = "/bin/ps" if os.path.exists("/bin/ps") else "ps"
    env = dict(os.environ, LC_ALL="C", LANG="C")
    try:
        r1 = subprocess.run([ps, "-p", str(pid), "-o", "lstart="], capture_output=True, text=True,
                            env=env, timeout=10)
        r2 = subprocess.run([ps, "-ww", "-p", str(pid), "-o", "command="], capture_output=True,
                            text=True, env=env, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None, None
    if r1.returncode != 0 or r2.returncode != 0:
        return None, None
    start = " ".join(r1.stdout.split())
    if not start:
        return None, None
    return "ps:" + start, r2.stdout.strip()


def _is_lotrd(cmd):
    """Check one known pid's command line. This only verifies a pid; it never finds a process."""
    if not cmd:
        return False
    if _SELF in cmd or os.path.realpath(_SELF) in cmd:
        return True
    return any(os.path.basename(t) == "lotrd.py" for t in cmd.split())


def _pid_acquire(home):
    """Lock and write <home>/lotrd.pid (0600). -> fd, held until _pid_release."""
    path = home / PID_NAME
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT | _NOFOLLOW | getattr(os, "O_BINARY", 0), 0o600)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
            raise GatewayError("pid_file_invalid", f"{path} is not a regular file owned by this user")
        os.fchmod(fd, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise GatewayError("already_running", f"another lotrd holds {path}")
        start, _ = _proc_ident(os.getpid())
        rec = json.dumps({"pid": os.getpid(), "start": start, "home": os.path.realpath(str(home))})
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, rec.encode("utf-8"))
        os.fsync(fd)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _pid_release(fd):
    try:
        os.ftruncate(fd, 0)
    except OSError:
        pass
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass
    os.close(fd)


def _daemon_state(home):
    """-> ("running", {pid, start}) | ("stopped", {}) | ("unverified", {reason})."""
    path = home / PID_NAME
    try:
        fd = os.open(str(path), os.O_RDONLY | _NOFOLLOW)
    except FileNotFoundError:
        return "stopped", {}
    except OSError as e:
        return "unverified", {"reason": f"{type(e).__name__} opening {path}"}
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
            return "unverified", {"reason": f"{path} is not a regular file owned by this user"}
        if st.st_mode & 0o077:
            return "unverified", {"reason": f"{path} is not mode 0600"}
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            pass                           # held: a daemon has it
        except OSError as e:
            return "unverified", {"reason": f"{type(e).__name__} locking {path}"}
        else:
            fcntl.flock(fd, fcntl.LOCK_UN)
            return "stopped", {}           # nobody holds it: any contents are stale
        data = os.read(fd, 65536)
    finally:
        os.close(fd)
    try:
        rec = json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        rec = None
    if not isinstance(rec, dict):
        return "unverified", {"reason": f"{path} is held but its record is incomplete"}
    pid, start = rec.get("pid"), rec.get("start")
    if type(pid) is not int or pid <= 1 or pid == os.getpid() or not isinstance(start, str) or not start:
        return "unverified", {"reason": f"{path} is held but its record is incomplete"}
    if rec.get("home") != os.path.realpath(str(home)):
        return "unverified", {"reason": f"{path} was written for another home"}
    now_start, cmd = _proc_ident(pid)
    if now_start != start:
        return "unverified", {"reason": f"pid {pid} is not the process that wrote {path}"}
    if not _is_lotrd(cmd):
        return "unverified", {"reason": f"pid {pid} is not a lotrd process"}
    return "running", {"pid": pid, "start": start}


def _settled_state(home):
    """_daemon_state, giving a daemon that is mid-start or mid-exit a moment to settle."""
    state, info = _daemon_state(home)
    for _ in range(10):
        if state != "unverified":
            break
        time.sleep(0.1)
        state, info = _daemon_state(home)
    return state, info


def _unverified(info):
    return {"code": "pid_unverified", "message": info.get("reason", "the pid file could not be verified"),
            "hints": ["nothing was signalled; inspect the process and the pid file by hand"]}


def _stop(home, timeout):
    """SIGTERM the verified daemon of this home and wait for it. -> (result, error dict or None)."""
    state, info = _settled_state(home)
    if state == "stopped":
        return {"stopped": False}, None
    if state != "running":
        return None, _unverified(info)
    pid, start = info["pid"], info["start"]
    if _proc_ident(pid)[0] != start:       # re-check right before signalling
        return None, _unverified({"reason": f"pid {pid} changed before it could be signalled"})
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    except OSError as e:
        return None, {"code": "stop_failed", "message": f"{type(e).__name__} signalling pid {pid}", "hints": []}
    deadline = time.monotonic() + timeout
    while True:
        if _daemon_state(home)[0] == "stopped" or _proc_ident(pid)[0] != start:
            return {"stopped": True, "pid": pid}, None
        if time.monotonic() >= deadline:
            return None, {"code": "stop_timeout",
                          "message": f"pid {pid} did not exit within {timeout:g}s of SIGTERM",
                          "hints": ["it was not killed; run status, then stop again with a longer --timeout"]}
        time.sleep(0.1)


def _cmd_status(home):
    state, info = _settled_state(home)
    if state == "running":
        return _out({"ok": True, "running": True, "pid": info["pid"], "home": str(home)})
    if state == "stopped":
        return _out({"ok": True, "running": False, "home": str(home)}, 3)
    return _fail(_unverified(info))


def _cmd_stop(home, timeout):
    res, err = _stop(home, timeout)
    if err:
        return _fail(err)
    return _out(dict({"ok": True, "running": False, "home": str(home)}, **res))


def _cmd_restart(home, timeout):
    home = Path(os.path.abspath(str(home)))
    cfg, mode, err = _load_cfg(home)       # a config that cannot start must not cost the running daemon
    if err:
        return _fail(err)
    res, err = _stop(home, timeout)
    if err:
        return _fail(err)
    log = home / LOG_NAME
    try:
        log_fd = os.open(str(log), os.O_WRONLY | os.O_CREAT | os.O_APPEND | _NOFOLLOW | getattr(os, "O_BINARY", 0), 0o600)
    except OSError as e:
        return _fail({"code": "restart_failed", "message": f"{type(e).__name__} on {log}", "hints": []})
    try:
        child = subprocess.Popen([sys.executable, _SELF, "--home", str(home)],
                                 stdin=subprocess.DEVNULL, stdout=log_fd, stderr=log_fd,
                                 start_new_session=True, close_fds=True)
    except OSError as e:
        return _fail({"code": "restart_failed", "message": f"{type(e).__name__} starting lotrd", "hints": []})
    finally:
        os.close(log_fd)
    sock = cfg.get("socket") or str(home / "lotrd.sock")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        rc = child.poll()
        if rc is not None:
            return _fail({"code": "restart_failed",
                          "message": f"the new daemon exited with status {rc}; see {log}", "hints": []})
        state, info = _daemon_state(home)
        if state == "running" and info["pid"] == child.pid and os.path.exists(sock):
            return _out({"ok": True, "running": True, "pid": info["pid"], "restarted": res["stopped"],
                         "previous_pid": res.get("pid"), "home": str(home), "log": str(log)})
        time.sleep(0.1)
    child.terminate()                      # our own child, by its Popen handle
    try:
        child.wait(10)
    except subprocess.TimeoutExpired:
        pass
    return _fail({"code": "restart_timeout",
                  "message": f"the new daemon was not serving within {timeout:g}s; see {log}", "hints": []})


def _load_cfg(home):
    """-> (cfg, mode, None), or (None, None, error dict) when this home cannot run a daemon."""
    try:
        cfg = read_json(home / "gateway.json")
    except GatewayError as e:
        return None, None, e.to_dict()
    mode = cfg.get("mode", "local")
    if mode == "hybrid":
        return None, None, GatewayError("not_implemented", "mode hybrid is not implemented in 0.1.0").to_dict()
    if mode == "client":
        return None, None, GatewayError("no_daemon_in_client_mode",
                                        "mode client talks to the hub; it runs no daemon").to_dict()
    if mode not in ("local", "hub"):
        return None, None, GatewayError("config_invalid", f"unknown mode {mode!r}").to_dict()

    from lotrlib import config

    try:
        config.check_listen(cfg.get("listen"))     # this file is read raw, not through load_settings
    except GatewayError as e:
        return None, None, e.to_dict()
    return cfg, mode, None


def main(argv=None):
    p = argparse.ArgumentParser(prog="lotrd", description="gt-lotr daemon")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--home")
    g.add_argument("--zone")
    p.add_argument("--timeout", type=float, default=15.0,
                   help="seconds stop and restart wait for the daemon (default 15)")
    p.add_argument("command", nargs="?", default="run", choices=("run", "status", "stop", "restart"),
                   help="run (default) serves in the foreground; status, stop and restart act on "
                        "the daemon this home started")
    ns = p.parse_args(argv)
    home = Path(ns.home).expanduser() if ns.home else lotr_home(ns.zone)

    if ns.command != "run":
        if fcntl is None:
            return _fail({"code": "not_supported",
                          "message": f"lotrd {ns.command} is not available on this platform", "hints": []})
        if ns.command == "status":
            return _cmd_status(home)
        if ns.command == "stop":
            return _cmd_stop(home, ns.timeout)
        return _cmd_restart(home, ns.timeout)

    cfg, mode, err = _load_cfg(home)
    if err:
        return _fail(err)

    pid_fd = None
    if fcntl is not None:
        try:
            pid_fd = _pid_acquire(home)
        except GatewayError as e:
            return _fail(e.to_dict())
        except OSError as e:
            return _fail({"code": "pid_file_failed",
                          "message": f"{type(e).__name__} on {home / PID_NAME}", "hints": []})
    try:
        return _serve(home, cfg, mode)
    finally:
        if pid_fd is not None:
            _pid_release(pid_fd)


def _serve(home, cfg, mode):
    from lotrlib import server

    def factory():
        from lotrlib.engine import Engine         # lazy: the real engine only in the real daemon
        return Engine(home)

    holder = server.EngineHolder(factory)      # one engine for both front doors
    stop = threading.Event()

    def on_signal(signum, frame):
        stop.set()
    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    # SIGHUP: re-read the registry now. The handler only sets an event; a thread does the work,
    # because the holder's lock is not reentrant and a handler runs on the thread that may hold it.
    hup = threading.Event()
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, lambda signum, frame: hup.set())

        def reload_on_hup():
            while not stop.is_set():
                if hup.wait(0.5):
                    hup.clear()
                    try:
                        holder.run(lambda e: e.reload())
                        sys.stderr.write("lotrd: reloaded on SIGHUP\n")
                    except Exception as e:             # noqa: BLE001
                        sys.stderr.write(f"lotrd: reload on SIGHUP failed: {type(e).__name__}\n")
        threading.Thread(target=reload_on_hup, name="lotrd-hup", daemon=True).start()

    sock = cfg.get("socket") or str(home / "lotrd.sock")
    http_thread = None
    http_err = {}
    if mode == "hub":
        listen = cfg.get("listen") or {}
        _warn_listen(listen)

        def run_http():
            try:
                server.serve_http(holder, listen.get("host", "127.0.0.1"), listen.get("port", 8765),
                                  registry_getter=registry_getter_for(home / "registry.json"),
                                  tls_cert=listen.get("tls_cert"), tls_key=listen.get("tls_key"),
                                  stop_event=stop,
                                  mcp_http=listen.get("mcp_http", False))
            except GatewayError as e:
                http_err["e"] = e.to_dict()
            except Exception as e:             # noqa: BLE001
                http_err["e"] = {"code": "http_failed", "message": type(e).__name__, "hints": []}
            finally:
                stop.set()                     # the HTTP door failing takes the daemon down
        http_thread = threading.Thread(target=run_http, name="lotrd-http", daemon=True)
        http_thread.start()

    try:
        if os.name == "nt":
            server.serve_pipe(holder, home, stop_event=stop)
        else:
            server.serve_unix(holder, sock, stop_event=stop)
    except GatewayError as e:
        stop.set()
        return _fail(e.to_dict())
    except OSError as e:
        stop.set()
        return _fail({"code": "socket_failed", "message": f"{type(e).__name__} on {sock}", "hints": []})
    finally:
        if http_thread is not None:
            http_thread.join(10)
    if http_err:
        return _fail(http_err["e"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
