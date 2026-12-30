"""Find, stop, start and restart the local gateway daemon (lotrd.py).

lotrd is started on demand by the MCP shim and then outlives every session, so after an install it
keeps running the old code. This module is the one place that may signal it. The rules are narrow
on purpose: the daemon is identified only by asking the kernel who serves the gateway socket, never
by name; it gets one SIGTERM and never a SIGKILL; and the socket file is never deleted here.

Error text names the home path and nothing else from gateway.json.
"""
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

from .errors import GatewayError
from .util import read_json

SCRIPTS = Path(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # holds lotrd.py and lotrlib/
CONNECT_TIMEOUT_S = 2
POLL_S = 0.05


def _require_posix():
    if os.name == "nt" or not hasattr(socket, "AF_UNIX"):
        raise GatewayError("not_supported", "daemon control is not supported on this platform",
                           ["Stop the lotrd process by hand; the next session starts a new one."])


def _socket_path(home):
    """The socket of the local gateway at `home`; raises unless gateway.json says mode local."""
    home = Path(home)
    try:
        cfg = read_json(home / "gateway.json")
    except GatewayError as e:
        if e.code == "missing_file":
            raise GatewayError("missing_file", f"{home / 'gateway.json'} does not exist") from None
        raise GatewayError("bad_json", f"{home / 'gateway.json'} is not valid JSON") from None
    if not isinstance(cfg, dict):
        raise GatewayError("bad_json", f"{home / 'gateway.json'} is not a JSON object")
    if cfg.get("mode", "local") != "local":
        raise GatewayError("daemon_mode",
                           f"the gateway at {home} is not in local mode; its daemon is not ours to control",
                           ["Only a mode local gateway runs a daemon on this machine."])
    sock = cfg.get("socket")
    if isinstance(sock, str) and sock:
        return Path(sock)
    return home / "lotrd.sock"


def _ipc(ipc):
    if ipc is not None:
        return ipc
    from .unlock import ipc as load         # lazy: gt core is only needed when a daemon is looked for
    return load()


def _peer_fields(peer):
    """(pid, uid, start) from whatever shape unix_peer gives: a mapping, a sequence or an object."""
    if peer is None:
        return None, None, None
    if isinstance(peer, dict):
        return peer.get("pid"), peer.get("uid"), peer.get("start")
    if isinstance(peer, (tuple, list)):
        return tuple(peer[:3]) if len(peer) >= 3 else (None, None, None)
    return getattr(peer, "pid", None), getattr(peer, "uid", None), getattr(peer, "start", None)


def _code_files():
    yield from SCRIPTS.glob("*.py")
    yield from (SCRIPTS / "lotrlib").rglob("*.py")


def _stale(since):
    for f in _code_files():
        try:
            if f.stat().st_mtime > since:
                return True
        except OSError:
            continue
    return False


def _probe(home, ipc):
    """None when nothing answers on the socket, else pid, uid, start, since and stale."""
    path = _socket_path(home)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.settimeout(CONNECT_TIMEOUT_S)
        try:
            s.connect(str(path))
        except (OSError, ValueError):
            return None
        try:
            pid, uid, start = _peer_fields(ipc.unix_peer(s))
        except Exception:                   # noqa: BLE001 - it answers, but who it is stays unknown
            pid, uid, start = None, None, None
    finally:
        s.close()
    try:
        since = os.stat(str(path)).st_mtime
    except OSError:
        since = None
    return {"pid": pid, "uid": uid, "start": start, "since": since,
            "stale": _stale(since) if since is not None else False}


def find(home, ipc=None):
    """The daemon serving `home`: {"pid", "start", "since", "stale"}, or None when none answers.
    `since` is the socket file's mtime (seconds since the epoch); `stale` means its code changed since."""
    _require_posix()
    p = _probe(home, _ipc(ipc))
    if p is None:
        return None
    return {"pid": p["pid"], "start": p["start"], "since": p["since"], "stale": p["stale"]}


def _unverified(home, why):
    return GatewayError("daemon_unverified",
                        f"the process serving the gateway at {home} was not signalled: {why}",
                        ["Nothing was stopped. Check which process holds the gateway socket."])


def stop(home, wait_s=10, ipc=None, kill=os.kill):
    """Send the daemon one SIGTERM and wait for it to exit. False when none runs, True when stopped."""
    _require_posix()
    ipc = _ipc(ipc)
    p = _probe(home, ipc)
    if p is None:
        return False
    pid, uid, start = p["pid"], p["uid"], p["start"]
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1 or pid == os.getpid():
        raise _unverified(home, "its pid could not be determined")
    if start is None:
        raise _unverified(home, "its start time could not be determined")
    if isinstance(uid, bool) or not isinstance(uid, int) or uid != os.getuid():
        raise _unverified(home, "it does not belong to this user")
    try:
        script = ipc.main_script(pid)
        name = os.path.basename(os.fspath(script)) if script else ""
    except Exception:                       # noqa: BLE001 - unknown means not verified
        name = ""
    if name != "lotrd.py":
        raise _unverified(home, f"pid {pid} is not running lotrd.py")
    if not ipc.alive(pid, start):
        raise _unverified(home, f"pid {pid} is no longer the process that answered")
    try:
        kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        pass                                # it went away by itself; the wait below confirms
    except PermissionError:
        raise _unverified(home, f"signalling pid {pid} was not permitted") from None
    deadline = time.monotonic() + max(0, wait_s)
    while ipc.alive(pid, start):
        left = deadline - time.monotonic()
        if left <= 0:
            raise GatewayError("daemon_busy",
                               f"the daemon for {home} (pid {pid}) did not exit within {wait_s} seconds of SIGTERM",
                               ["It may be finishing a request; try again shortly.",
                                f"See {Path(home) / 'lotrd.log'}."])
        time.sleep(min(POLL_S, left))
    return True


def start(home, wait_s=8, popen=subprocess.Popen, ipc=None):
    """Start lotrd detached, as the MCP shim does, and wait until it answers. When one already
    answers, return that one and start nothing."""
    _require_posix()
    ipc = _ipc(ipc)
    found = find(home, ipc)
    if found is not None:
        return found
    log_path = Path(home) / "lotrd.log"
    hint = f"See {log_path} for the daemon's own account."
    try:
        log = os.open(str(log_path), os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0), 0o600)
    except OSError:
        raise GatewayError("daemon_unreachable", f"cannot open the daemon log under {home}", [hint]) from None
    try:
        popen([sys.executable, "-I", str(SCRIPTS / "lotrd.py"), "--home", str(home)],
              stdin=subprocess.DEVNULL, stdout=log, stderr=log, close_fds=True, start_new_session=True)
    except OSError:
        raise GatewayError("daemon_unreachable", f"the daemon for {home} could not be started", [hint]) from None
    finally:
        os.close(log)
    deadline = time.monotonic() + max(0, wait_s)
    while True:
        found = find(home, ipc)
        if found is not None:
            return found
        left = deadline - time.monotonic()
        if left <= 0:
            raise GatewayError("daemon_unreachable",
                               f"the daemon for {home} did not answer within {wait_s} seconds of starting",
                               [hint])
        time.sleep(min(POLL_S, left))


def restart(home, wait_s=10, start_wait_s=8, ipc=None, kill=os.kill, popen=subprocess.Popen):
    """Stop, then start. The MCP shim may start one in between; then `start` returns that one."""
    _require_posix()
    ipc = _ipc(ipc)
    stop(home, wait_s=wait_s, ipc=ipc, kill=kill)
    return start(home, wait_s=start_wait_s, popen=popen, ipc=ipc)
