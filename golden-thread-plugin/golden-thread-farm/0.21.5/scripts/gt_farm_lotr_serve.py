#!/usr/bin/env python3
"""gt_farm_lotr_serve: run the farm broker so sends for every engine with a LOTR connection go through the local LOTR gateway. macOS.

Run it from your own terminal and leave it open. One Touch ID, then every farm and DART job that picks an engine
with a LOTR connection is sent by LOTR: the farm holds no key and the gateway audits each call. Engines with no connection
are sent as before. This script is the parent of both the unlock and the broker, because gt unlock binds a grant to the requester's
parent. The broker gets its LOTR route on its own command line and never idles out; no setting is changed, so after Ctrl-C
(or a crash) farming is as before.

The grant keeps today's rules (it ends as the unlock policy's limits say):
while it has ended, routed jobs are refused, never sent directly. When the broker has turned a job away as locked
(it touches the `lotr-waiting` file) you are asked again, once; after a missed prompt, only when you press Enter.
With the setting claude_plan_route on (and commissioned: gt_farm_plan_route.py commission) this script also runs the
local Claude-plan proxy, tied to it by a pipe, and routes the rows at that one address; a proxy that does not start
is said, and the other engines are routed as usual.
A broker that exits is restarted, for ever. A local gateway daemon that stops answering is started, the way LOTR's MCP
shim starts it, unless gateway.json says "autostart": false. Any of your processes that can submit to the farm
broker can use it, as they can send directly today."""
import argparse
import fcntl
import functools
import hashlib
import json
import os
import re
import select
import signal
import socket
import subprocess
import sys
import termios
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import gt_farm_lotr_proof as P
import gt_farm_plan_route as PR

BROKER = P.BROKER
LOCK_HELD = 3          # `serve` exits 3 when another broker holds the lock
QUICK = 5.0            # a broker that lived longer than this puts the restart delay back to FIRST_DELAY
FIRST_DELAY, LAST_DELAY = 1, 60      # seconds between restarts: doubles from the first up to the last
POLL = 2.0
CHECK_EVERY = 15                     # polls between looks at whether our broker still owns the socket
LOST_AFTER = 2                       # looks in a row that say it does not, before it is replaced
STOP_WAIT = 600                      # seconds a replaced broker has to stop after terminate() before it is killed


CHATGPT_API = "chatgpt-plan"
CHATGPT_URL = "https://api.openai.com/v1"
CHATGPT_HOSTS = ["api.openai.com"]


def _signin(c):
    """True for a connection whose credential is a sign-in reference (auth.token_ref starts with the sign-in prefix)."""
    auth = c.get("auth")
    ref = auth.get("token_ref") if isinstance(auth, dict) else None
    return isinstance(ref, str) and ref.startswith("signin:")


def routes_for(rows, connections, plan=False, chatgpt=False):
    """-> ({row: connection}, [hosted addresses with none]). `plan`: our own Claude-plan proxy is up, so the one plain
    http address PR.PROXY_URL is routed too (exactly, in the row and the connection); otherwise nothing is ever sent
    there, so the access key cannot reach another program that took the port.
    `chatgpt`: the owner's chatgpt_plan_route opt-in. A sign-in connection is never a candidate for an ordinary row; a
    chatgpt-plan row is routed only with the opt-in on, to the one sign-in connection at exactly CHATGPT_URL whose
    network.hosts is exactly CHATGPT_HOSTS. The address is compared exactly, in the row and in the connection."""
    usable = []
    if isinstance(connections, list):
        for c in connections:
            if (isinstance(c, dict)
                    and c.get("kind") == "http"
                    and isinstance(c.get("base_url"), str)
                    and isinstance(c.get("id"), str)
                    and re.fullmatch(P.NAMES[1][1], c["id"])):
                usable.append(c)

    routes = {}
    unrouted = set()
    if isinstance(rows, list):
        for r in rows:
            if not isinstance(r, dict):
                continue
            name = r.get("name")
            base_url = r.get("base_url")
            proxy = plan and base_url == PR.PROXY_URL
            if not (isinstance(base_url, str) and (base_url.startswith("https://") or proxy)):
                continue
            if not (isinstance(name, str) and re.fullmatch(P.NAMES[0][1], name)):
                continue
            norm_url = base_url.rstrip("/")
            if r.get("api") == CHATGPT_API:
                hosts = lambda c: (c.get("network") or {}).get("hosts") if isinstance(c.get("network"), dict) else None
                matches = [c for c in usable if _signin(c) and c["base_url"] == base_url == CHATGPT_URL
                           and hosts(c) == CHATGPT_HOSTS] if chatgpt else []
                if len(matches) > 1:
                    raise ValueError("multiple LOTR connections for %s: %s" %
                                     (norm_url, ", ".join(sorted(c["id"] for c in matches))))
                if len(matches) == 1:
                    routes[name] = matches[0]["id"]
                else:
                    unrouted.add(norm_url)
                continue
            matches = [c for c in usable if not _signin(c)
                       and (c["base_url"] if proxy else c["base_url"].rstrip("/")) == norm_url]
            if r.get("api") == "openai-chat" and len(matches) > 1:
                raise ValueError("multiple LOTR connections for %s: %s" %
                                 (norm_url, ", ".join(sorted(c["id"] for c in matches))))
            if r.get("api") == "openai-chat" and len(matches) == 1:
                routes[name] = matches[0]["id"]
            else:
                unrouted.add(norm_url)

    return routes, sorted(unrouted)


def _connections():
    """-> the connections in LOTR's registry; [] when it cannot be read."""
    import gt_farm_hfscan
    path = gt_farm_hfscan.lotr_registry_path()
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("connections"), list):
            return data["connections"]
    except Exception:
        pass
    return []


def _plan_setting(name):
    """-> one of the owner's two plan settings ("route", "chatgpt_route"); anything doubtful is off."""
    try:
        import gt_farm_plan_settings
        return bool(gt_farm_plan_settings.load(os.path.join(os.path.expanduser("~"), ".claude", "vault-config.json"))[name])
    except Exception:
        return False


def _routes(plan=False):
    import gt_farm_corpus_lib as C
    connections = _connections()
    rows = C.load_current()["manifest"]["rows"]
    return routes_for(rows, connections, plan, chatgpt=_plan_setting("chatgpt_route"))


def connection_now(engine):
    """-> the connection LOTR's registry holds now for this engine's address, by routes_for's rules, when the send would
    accept it (gt_farm_lotr_wire.check_route), else None. Files only. For the Farming page: the window's note names
    the engines it routes, and the registry or the engine's row may have changed since it was written."""
    import gt_farm_lotr_wire as W
    name, api = engine.get("name"), engine.get("api") or "openai-chat"
    try:
        routes = routes_for([{"name": name, "base_url": engine.get("base_url"), "api": api}], _connections(),
                            _plan_setting("route"), chatgpt=_plan_setting("chatgpt_route"))[0]
        if name in routes:
            W.check_route(engine["base_url"], routes[name], api)
        return routes.get(name)
    except (ValueError, W.Refused):          # two connections for the address, or one the send refuses
        return None


def connection_mark(connection):
    """What the route window's note holds for the connection an engine is routed to: enough to compare, not the id."""
    return hashlib.sha256(connection.encode("utf-8")).hexdigest()[:16]


def write_routes_file(path, routes_map):
    """Write down which engine rows are routed: their names, and for each a mark of its connection (never the id).
    Never raises."""
    tmp = "%s.tmp.%d" % (path, os.getpid())
    try:
        folder = os.path.dirname(path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        payload = {"v": 1, "pid": os.getpid(), "at": time.time(), "routes": sorted(routes_map),
                   "via": {name: connection_mark(routes_map[name]) for name in sorted(routes_map)}}
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(payload, f)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def clear_routes_file(path):
    """Remove the routes file, but only when it parses and this process wrote it. Never raises."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and data.get("pid") == os.getpid():
            os.unlink(path)
    except Exception:
        pass


def _gateway_socket(lotr):
    """-> the socket of a gateway daemon that is ours to start, else None. The MCP shim's rule (lotr_mcp.py): mode
    local only, and "autostart" is a JSON true or absent; anything unreadable starts nothing."""
    try:
        with open(os.path.join(lotr, "gateway.json"), encoding="utf-8") as f:
            cfg = json.load(f)
        if cfg.get("mode", "local") != "local" or cfg.get("autostart", True) is not True:
            return None
        return str(cfg.get("socket") or os.path.join(lotr, "lotrd.sock"))
    except (OSError, ValueError, AttributeError):
        return None


def _ping(path):
    """-> True when a daemon answers ping on the socket (LOTR's server.socket_alive)."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(5.0)
    try:
        s.connect(path)
        s.sendall(b'{"id": 0, "method": "ping", "params": {}}\n')
        buf = b""
        while not buf.endswith(b"\n") and len(buf) < 65536:
            chunk = s.recv(4096)
            if not chunk:
                break
            buf += chunk
        return json.loads(buf.decode("utf-8"))["result"]["pong"] is True
    except (OSError, ValueError, KeyError, TypeError):
        return False
    finally:
        s.close()


def _lotrd_scripts(home):
    """-> the scripts folder of the INSTALLED gt-lotr, else None. The unlock authority accepts only that lotrd.py
    (gt_unlockd.installed_plugin_dirs: same record, same rule), not merely the newest one in the plugin cache."""
    try:
        with open(os.path.join(home, ".claude", "plugins", "installed_plugins.json"), encoding="utf-8") as f:
            plugins = json.load(f)["plugins"]
        for key, entries in plugins.items():
            if key.split("@", 1)[0] != "gt-lotr":
                continue
            for entry in entries if isinstance(entries, list) else [entries]:
                path = entry.get("installPath") if isinstance(entry, dict) else None
                if isinstance(path, str) and os.path.isabs(path):
                    scripts = os.path.join(os.path.realpath(path), "scripts")
                    if os.path.isfile(os.path.join(scripts, "lotrd.py")):
                        return scripts
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return None


class _Gateway:
    """Keeps the local gateway daemon running. Never stops one, and never talks to it beyond ping."""

    def __init__(self, home, clock, ping, spawn, scripts):
        self.lotr = os.path.join(home, ".config", "gt-lotr", "personal")
        self.clock, self.ping, self.spawn, self.scripts = clock, ping, spawn, scripts
        self.child, self.delay, self.after = None, FIRST_DELAY, None

    def keep(self):
        sock = _gateway_socket(self.lotr)
        if sock is None:
            return
        if self.ping(sock):
            self.delay, self.after = FIRST_DELAY, None
            return
        if self.child is not None and self.child.poll() is None:
            return                                   # the one we started is still coming up
        if self.after is not None and self.clock() < self.after:
            return
        self.after = self.clock() + self.delay
        self.delay = min(self.delay * 2, LAST_DELAY)
        scripts = self.scripts()
        if not scripts:
            print("the gateway daemon does not answer and gt-lotr is not installed", flush=True)
            return
        log_path = os.path.join(self.lotr, "lotrd.log")
        print("the gateway daemon does not answer; starting it (its messages: %s)" % log_path, flush=True)
        try:
            log = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0), 0o600)
            try:
                # detached, so Ctrl-C here leaves it running; close_fds keeps our lock and the broker's pipe from it
                self.child = self.spawn([sys.executable, "-I", os.path.join(scripts, "lotrd.py"), "--home", self.lotr],
                                        stdin=subprocess.DEVNULL, stdout=log, stderr=log, close_fds=True,
                                        start_new_session=True)
            finally:
                os.close(log)
        except OSError as e:
            print("could not start the gateway daemon (%s)" % type(e).__name__, flush=True)


def _marked(path):
    """-> when the broker last turned a job away as locked (the marker's mtime), or None."""
    try:
        return os.lstat(path).st_mtime_ns
    except OSError:
        return None


def _line_waiting(stream=None):
    """-> True when a line has arrived on stdin. Never waits; reads what is there; end of input is not a line."""
    try:
        fd = (stream or sys.stdin).fileno()
        return bool(select.select([fd], [], [], 0)[0]) and b"\n" in os.read(fd, 4096)
    except (OSError, ValueError, AttributeError):
        return False


def _discard_typed(stream=None):
    """Throw away everything typed so far, so an Enter pressed earlier is not taken for an answer to this prompt."""
    try:
        fd = (stream or sys.stdin).fileno()
        if os.isatty(fd):
            termios.tcflush(fd, termios.TCIFLUSH)      # a terminal hands over one line per read: flush them all
            return
        while select.select([fd], [], [], 0)[0] and os.read(fd, 4096):
            pass
    except (OSError, ValueError, AttributeError, termios.error):
        pass


def _only_one(home):
    """-> an open file holding the supervisor lock, or None when another supervisor runs."""
    folder = os.path.join(home, ".claude", "golden-thread", "farm")
    os.makedirs(folder, exist_ok=True)
    f = open(os.path.join(folder, "lotr-serve.lock"), "a", newline="\n")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


class _Guard:
    """Keeps the supervisor lock true at its published path for as long as the supervisor runs. The flock is on the
    file that was opened, so a path that was removed or replaced by another file leaves the path unguarded: keep()
    then opens the path and locks it, and lets go of the old file only once the new one is held. Never raises."""

    def __init__(self, home, held):
        self.path = os.path.join(home, ".claude", "golden-thread", "farm", "lotr-serve.lock")
        self.held = held
        self.contested = None                    # the file another process held when we last looked

    def keep(self):
        try:
            mine = os.fstat(self.held.fileno())
            try:
                there = os.stat(self.path)
            except OSError:
                there = None
            if there is not None and (there.st_dev, there.st_ino) == (mine.st_dev, mine.st_ino):
                return                           # unchanged: nothing is opened
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            new = open(self.path, "a", newline="\n")
        except (OSError, ValueError):
            return
        try:
            fcntl.flock(new, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            try:
                st = os.fstat(new.fileno())
                key = (st.st_dev, st.st_ino)
            except OSError:
                key = True
            new.close()
            if self.contested != key:
                self.contested = key
                print("the lock file was replaced and another process holds the new one: two supervisors are "
                      "running; this one keeps serving", flush=True)
            return
        old, self.held = self.held, new
        self.contested = None
        try:
            old.close()
        except OSError:
            pass

    def close(self):
        try:
            self.held.close()
        except OSError:
            pass


def _show(lines, connections, pids, clock_text, warn_ended=True):
    ended = False
    for x in lines:
        if x.get("pid") not in pids or x.get("connection") not in connections:
            continue
        verdict = str(x.get("verdict"))[:60]
        print("%s  sent via LOTR: %s %s" % (clock_text(), x.get("status"), verdict), flush=True)
        ended = ended or "locked" in verdict
    if ended and warn_ended:
        print("The approval has ended. You are asked again when a job is waiting.", flush=True)


def _parent_name():
    try:
        result = subprocess.run(
            ["/bin/ps", "-o", "comm=", "-p", str(os.getppid())],
            capture_output=True, text=True, timeout=5, env={}
        )
        return result.stdout.strip() if result.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _parent_is_claude(parent=_parent_name):
    try:
        return os.path.basename(parent()) == "claude"
    except Exception:
        return False


def main(argv=None, run=subprocess.run, popen=subprocess.Popen, home=None, sleep=time.sleep, clock=time.monotonic,
         routes=_routes, entered=_line_waiting, ping=None, spawn=None, scripts=None,
         discard=_discard_typed, plan=None, parent=None):
    ap = argparse.ArgumentParser(prog="gt_farm_lotr_serve.py", description="farm broker whose LOTR sends go through local gateway")
    ap.add_argument("--service", action="store_true")
    ap.add_argument("--factor", choices=["totp"], help="approve with the authenticator app's code instead of Touch ID")
    a = ap.parse_args(argv)
    if _parent_is_claude(parent or _parent_name):
        print("this server was started from a claude session; LOTR can never grant it from there; run gt_farm_lotr_serve.py from your own terminal window")
        return 6
    home = home or os.path.expanduser("~")
    lock = _only_one(home)
    if lock is None:
        print("farm sends through LOTR are already running in another terminal")
        return 5
    guard = _Guard(home, lock)
    old = {}
    if threading.current_thread() is threading.main_thread():
        old[signal.SIGINT] = signal.getsignal(signal.SIGINT)
        for sig in (signal.SIGTERM, signal.SIGHUP):
            old[sig] = signal.signal(sig, P._interrupt)
    try:
        gateway = _Gateway(home, clock, ping or _ping, spawn or subprocess.Popen, scripts or (lambda: _lotrd_scripts(home)))
        if plan is None:
            plan = PR.PlanRoute(home, clock=clock)
        if plan.start():                             # first: only a running proxy's address is routed
            routes = functools.partial(routes, plan=True)
        if a.service:
            return _service(run, popen, home, sleep, clock, routes, gateway, plan, guard=guard)
        return _serve(run, popen, home, sleep, clock, routes, entered, discard, gateway, plan, a.factor, guard=guard)
    except KeyboardInterrupt:
        print("\nstopped; farm sends are back to how they were")
        return 0
    finally:
        if plan is not None:
            plan.close()
        for sig, handler in old.items():
            signal.signal(sig, handler)
        guard.close()


def _scope_open(run, check):
    """-> True when the unlock authority already allows this scope (a grant or an open scope), asked without a prompt.
    Any failure, odd result or exception is False, so the caller asks as before."""
    try:
        done = run(check, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        return getattr(done, "returncode", 1) == 0
    except Exception:                         # noqa: BLE001 -- a failed look only means: ask
        return False


GENERIC_TERMS = "The approval ends as the unlock policy's limits say."


def _grant_terms(run, unlock):
    """The grant's real limits, from the installed gt_unlock.py's policy; any doubt is the generic sentence. It only
    reads the policy: no prompt, and no failure reaches the serve loop."""
    try:
        done = run(unlock + ["policy", "show", "--json"], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                   timeout=10)
        grant = json.loads(done.stdout)["effective"]["grant"]
        idle, ttl = grant["idle_s"], grant["ttl_s"]
        if done.returncode == 0 and type(idle) is int and type(ttl) is int and idle >= 60 and ttl >= 3600:
            return "The approval ends after %d minutes without use, or %d hours after it was given." % (
                idle // 60, ttl // 3600)
    except Exception:                         # noqa: BLE001 -- unreadable terms are only not printed
        pass
    return GENERIC_TERMS


def _is_ours(child, broker, run, quiet):
    return run(broker + ["status"], **quiet).stdout.startswith("running: pid %d," % child.pid)


def _owns_socket(child, broker, run, quiet, sleep):
    for _ in range(75):
        if _is_ours(child, broker, run, quiet):
            return True
        if child.poll() is not None:
            return False
        sleep(0.2)
    return False


def _serve(run, popen, home, sleep, clock, routes, entered, discard, gateway, plan, factor=None, guard=None):
    keep_lock = guard.keep if guard is not None else (lambda: None)
    try:
        routes_map, unrouted = routes()
    except ValueError as exc:
        print("%s; keep one connection for that address; nothing changed" % exc)
        return 4
    for addr in unrouted:
        print("no LOTR connection for %s (those engines are not routed)" % addr)
    if not routes_map:
        print("no hosted engine in the signed manifest has a LOTR connection; nothing changed")
        return 4

    lotr_route_val = ",".join("%s=%s" % (k, routes_map[k]) for k in sorted(routes_map))
    conn_ids = sorted(set(routes_map.values()))

    unlock = [sys.executable, "-B", os.path.join(home, ".claude", "golden-thread", "hooks", "gt_unlock.py")]
    broker = [sys.executable, "-I", "-B", BROKER]
    quiet = {"capture_output": True, "text": True}

    serve = broker + ["serve", "--stay", "--lotr-route", lotr_route_val]
    run(broker + ["stop", "--if-idle"])
    if run(broker + ["status"], **quiet).returncode == 0:
        print("a farm broker is busy with a job; try again when it is done. Nothing changed.")
        return 5

    audit = os.path.join(home, ".config", "gt-lotr", "personal", "state", "audit.jsonl")
    waiting = os.path.join(home, ".claude", "golden-thread", "farm", "lotr-waiting")
    ask = unlock + ["unlock", "--scope", "lotr:%s:write" % conn_ids[0], "--reason", "farm sends through LOTR"]
    if factor:
        ask += ["--factor", factor]
    check = unlock + ["check", "--scope", "lotr:%s:write" % conn_ids[0]]
    stamp = lambda: time.strftime("%H:%M:%S")
    child, asked = None, False
    seen, missed, again = None, False, False   # the mark at the last ask; a prompt was missed; Enter was pressed
    try:
        offset, pids, delay = P._size(audit), set(), FIRST_DELAY
        while True:
            keep_lock()                              # before a broker is (re)started: the path names our lock
            # stdin is a pipe only this process holds: if it dies, even by SIGKILL, the broker stops
            child = popen(serve, stdin=subprocess.PIPE)
            pids.add(child.pid)
            started = clock()
            if not asked:
                if not _owns_socket(child, broker, run, quiet, sleep):    # before the Touch ID prompt
                    print("the routed broker did not take the socket; farm sends are as before")
                    return 5
                if _scope_open(run, check):
                    print("LOTR already allows this scope; no approval needed.\n" + _grant_terms(run, unlock), flush=True)
                elif run(ask).returncode:   # keeps the terminal
                    print("unlock refused; farm sends are as before")
                    return 3
                asked, seen = True, _marked(waiting)     # a mark made before now is answered by this approval
                print("Farm sends for %d engines now go through LOTR (%s). Leave this open; Ctrl-C stops.\n"
                      "%s"
                      % (len(routes_map), ", ".join(conn_ids), _grant_terms(run, unlock)), flush=True)
            polls, lost = 0, 0
            while True:
                keep_lock()
                gateway.keep()
                plan.keep()
                code = child.poll()
                size = P._size(audit)
                if size > offset:
                    _show(P._new_lines(audit, offset), set(conn_ids), pids, stamp)
                offset = size
                if code is not None:
                    break
                polls += 1
                if polls % CHECK_EVERY == 0:             # the first look is POLL * CHECK_EVERY seconds in
                    try:
                        ours = _is_ours(child, broker, run, quiet)
                    except Exception:
                        ours = False
                    lost = 0 if ours else lost + 1
                    if lost >= LOST_AFTER:
                        print("%s  the broker lost the socket; replacing it" % stamp(), flush=True)
                        P._end(child)
                        code = child.poll()
                        break
                # Ask again only for a job turned away since the last ask, and only while our broker is the one
                # that would use the grant. The authority's `check` is never called: it refreshes the idle clock.
                mark = _marked(waiting)
                if missed:
                    if entered():
                        missed, again = False, True
                elif (again or mark not in (None, seen)) and _is_ours(child, broker, run, quiet):
                    print("%s  jobs are waiting for approval" % stamp(), flush=True)
                    refused = run(ask).returncode            # keeps the terminal
                    again, seen = False, _marked(waiting)    # marks made while the prompt was open are old
                    if refused:
                        discard()                            # lines typed before now do not count
                        print("%s  not approved. Jobs are waiting; press Enter to approve." % stamp(), flush=True)
                        missed = True
                sleep(POLL)
            if code == LOCK_HELD:
                run(broker + ["stop", "--if-idle"])
            if code != LOCK_HELD and clock() - started > QUICK:
                delay = FIRST_DELAY
            print("%s  the broker exited (code %s); restarting in %d s" % (stamp(), code, delay), flush=True)
            sleep(delay)
            delay = min(delay * 2, LAST_DELAY)
    finally:
        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                signal.signal(sig, signal.SIG_IGN)          # cleanup is not interruptible; main() restores these
        if child is not None and child.poll() is None:
            P._end(child)


def _service(run, popen, home, sleep, clock, routes, gateway, plan, guard=None):
    keep_lock = guard.keep if guard is not None else (lambda: None)
    try:
        routes_map, unrouted = routes()
    except ValueError as exc:
        print("%s; keep one connection for that address; nothing changed" % exc)
        return 4
    for addr in unrouted:
        print("no LOTR connection for %s (those engines are not routed)" % addr)

    routes_path = os.path.join(os.path.expanduser(home or "~"), ".claude", "golden-thread", "farm", "lotr-routes.json")
    write_routes_file(routes_path, routes_map)

    # always explicit: a broker started without --lotr-route would take the farm_lotr_route setting instead
    lotr_route_val = ",".join("%s=%s" % (k, routes_map[k]) for k in sorted(routes_map)) or "none"
    conn_ids = sorted(set(routes_map.values()))

    broker = [sys.executable, "-I", "-B", BROKER]
    serve = broker + ["serve", "--stay", "--service", "--lotr-route", lotr_route_val]
    quiet = {"capture_output": True, "text": True}

    audit = os.path.join(home, ".config", "gt-lotr", "personal", "state", "audit.jsonl")
    stamp = lambda: time.strftime("%H:%M:%S")
    child = None
    offset, pids, delay = P._size(audit), set(), FIRST_DELAY
    try:
        while True:
            keep_lock()                              # before a broker is (re)started: the path names our lock
            st = run(broker + ["status"], **quiet)
            if st.returncode == 0 and st.stdout.startswith("running: pid "):
                run(broker + ["stop"])
            child = popen(serve, stdin=subprocess.PIPE)
            pids.add(child.pid)
            started = clock()
            acquired = False
            polls, lost = 0, 0
            while True:
                keep_lock()
                gateway.keep()
                plan.keep()
                code = child.poll()
                size = P._size(audit)
                if size > offset:
                    _show(P._new_lines(audit, offset), set(conn_ids), pids, stamp, warn_ended=False)
                offset = size
                if code is not None:
                    break
                if acquired:
                    polls += 1
                    if polls % CHECK_EVERY == 0:
                        lost = 0 if _is_ours(child, broker, run, quiet) else lost + 1
                        if lost >= LOST_AFTER:
                            print("%s  the broker lost the socket; replacing it" % stamp(), flush=True)
                            child.terminate()
                            asked, killed = clock(), False
                            while child.poll() is None:      # a send may still be open: killed only after STOP_WAIT
                                if not killed and clock() - asked >= STOP_WAIT:
                                    print("%s  the broker would not stop; killing it" % stamp(), flush=True)
                                    child.kill()
                                    killed = True
                                keep_lock()
                                gateway.keep()
                                plan.keep()
                                sleep(POLL)
                            code = child.poll()
                            break
                else:
                    if _is_ours(child, broker, run, quiet):
                        acquired = True
                    else:
                        st = run(broker + ["status"], **quiet)
                        if st.returncode == 0 and st.stdout.startswith("running: pid "):
                            if st.stdout.startswith("running: pid %d," % child.pid):
                                acquired = True      # ours came up between the two looks: never stop it
                            else:
                                run(broker + ["stop"])
                sleep(POLL)
            if code == LOCK_HELD:
                run(broker + ["stop"])
            if code != LOCK_HELD and clock() - started > QUICK:
                delay = FIRST_DELAY
            print("%s  the broker exited (code %s); restarting in %d s" % (stamp(), code, delay), flush=True)
            sleep(delay)
            delay = min(delay * 2, LAST_DELAY)
    finally:
        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                signal.signal(sig, signal.SIG_IGN)
        if child is not None and child.poll() is None:
            child.terminate()
            while child.poll() is None:
                keep_lock()
                gateway.keep()
                sleep(POLL)
        clear_routes_file(routes_path)


if __name__ == "__main__":
    sys.exit(main())
