"""Engine access state: can a build job reach this engine right now."""

import calendar
import json
import math
import os
import re
import subprocess
import time

FRESH_S = 3600
START_SLACK_S = 60       # a note may read this much older than its writer's start (the clock was set back meanwhile)
_TAIL_BYTES = 2 * 1024 * 1024


def _read_json(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return None


def _read_routes(base):
    data = _read_json(os.path.join(base, "farm", "lotr-routes.json"))
    if not isinstance(data, dict):
        return None
    pid = data.get("pid")
    routes = data.get("routes")
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0 or not isinstance(routes, list):
        return None
    return pid, routes, data.get("at"), data.get("via")


def window_uses(base, name, mark):
    """False when the window's note says it routes engine `name` to another connection than the one `mark` stands for
    (gt_farm_lotr_serve.connection_mark, which also writes the note). A note
    without marks (an older window) says nothing either way."""
    routes = _read_routes(base)
    via = routes[3] if routes else None
    return not isinstance(via, dict) or via.get(name) == mark


def _started(pid):
    """-> when process `pid` started (epoch seconds), or None when that cannot be read."""
    try:
        done = subprocess.run(["/bin/ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=5,
                              env={"LC_ALL": "C", "TZ": "UTC", "PATH": "/usr/bin:/bin"}, stdin=subprocess.DEVNULL)
        return calendar.timegm(time.strptime(" ".join(done.stdout.split()), "%a %b %d %H:%M:%S %Y"))
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _window_open(routes):
    """True when the process that wrote the note still runs. One that started after the note was written only has the
    dead window's number; a start or a time that cannot be read confirms nothing."""
    if routes is None or not _pid_running(routes[0]):
        return False
    at, started = routes[2], _started(routes[0])
    return (isinstance(at, (int, float)) and not isinstance(at, bool) and started is not None
            and started <= at + START_SLACK_S)


def _locked(base, now, calls, routed):
    """True when the broker turned a job away as locked (it touches `lotr-waiting`; that refusal comes before the
    call log) in the last FRESH_S seconds and no routed engine has answered through LOTR since."""
    try:
        at = os.lstat(os.path.join(base, "farm", "lotr-waiting")).st_mtime
    except OSError:
        return False
    if now - at > FRESH_S:
        return False
    return not any(call[0] > at and call[1] == "ok" for call in (calls.get("farm:" + name) for name in routed) if call)


def _pid_running(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    except Exception:
        return False
    return True


def _read_gateway_state(base):
    data = _read_json(os.path.join(base, "gateway", "state.json"))
    if not isinstance(data, dict):
        return {}
    services = data.get("services")
    if not isinstance(services, dict):
        return {}
    return services


def _read_audit(base):
    path = os.path.join(base, "gateway", "audit.jsonl")
    calls = {}
    try:
        size = os.path.getsize(path)
    except OSError:
        return calls
    try:
        with open(path, "rb") as fh:
            if size > _TAIL_BYTES:
                fh.seek(size - _TAIL_BYTES)
                fh.readline()
            raw = fh.read()
    except OSError:
        return calls
    for line in raw.decode("utf-8", "replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except Exception:
            continue
        if not isinstance(obj, dict):
            continue
        service = obj.get("service")
        ts = obj.get("ts")
        if not isinstance(service, str) or not isinstance(ts, (int, float)):
            continue
        prev = calls.get(service)
        if prev is None or ts >= prev[0]:
            calls[service] = (float(ts), obj.get("outcome"))
    return calls


def _outcome_word(outcome):
    if not isinstance(outcome, str):
        outcome = "" if outcome is None else str(outcome)
    word = re.sub(r"[^A-Za-z0-9_]", "_", outcome)[:40]
    return word or "unknown"


def states(engines, base, now=None):
    if now is None:
        now = time.time()
    routes = _read_routes(base)
    if not any(isinstance(e, dict) and not e.get("local") for e in engines) or not _window_open(routes):
        routes = None                    # only a hosted engine asks for the window
    services = _read_gateway_state(base)
    calls = _read_audit(base)
    locked = routes is not None and _locked(base, now, calls, [n for n in routes[1] if isinstance(n, str)])
    result = {}
    for engine in engines:
        if not isinstance(engine, dict):
            continue
        name = engine.get("name")
        if not isinstance(name, str) or not name:
            continue
        local = bool(engine.get("local"))
        base_url = engine.get("base_url")
        account = engine.get("account")
        if not local:
            if routes is None:
                result[name] = {
                    "state": "down",
                    "words": "LOTR route window is not running",
                    "at": None,
                }
                continue
            # the route window lists what it routes by engine row name (gt_farm_lotr_serve.routes_for)
            if name not in routes[1] and base_url not in routes[1]:
                result[name] = {
                    "state": "down",
                    "words": "no LOTR route for this engine",
                    "at": None,
                }
                continue
            if locked:
                result[name] = {
                    "state": "down",
                    "words": "LOTR is locked: a job was turned away and waits for your approval",
                    "at": None,
                }
                continue
        keys = ["429:" + name]
        if isinstance(account, str) and account:
            keys.append("429:" + account)
        limited = None
        for key in keys:
            entry = services.get(key)
            if isinstance(entry, dict) and entry.get("paused"):
                limited = entry
                break
        if limited is not None:
            next_probe = limited.get("next_probe")
            if isinstance(next_probe, (int, float)):
                wait = int(math.ceil((float(next_probe) - now) / 60.0))
            else:
                wait = 1
            if wait < 1:
                wait = 1
            result[name] = {
                "state": "limited",
                "words": "rate limited, next try in %d min" % wait,
                "at": None,
            }
            continue
        # `service` is the send's own name for the engine's calls (gt_farm_send.breaker_key); the broker uses the row's
        logged = [calls[key] for key in {"farm:" + name, engine.get("service")} if key in calls]
        call = max(logged, key=lambda c: c[0]) if logged else None
        if call is None or (now - call[0]) > FRESH_S:
            result[name] = {
                "state": "unknown",
                "words": "not tried recently",
                "at": call[0] if call is not None else None,
            }
            continue
        at, outcome = call
        if outcome == "ok":
            state = "ok"
        elif isinstance(outcome, str) and (
            "auth" in outcome or "refused" in outcome or "unreachable" in outcome
        ):
            state = "down"
        else:
            state = "limited"
        result[name] = {
            "state": state,
            "words": _outcome_word(outcome),
            "at": at,
        }
    return result
