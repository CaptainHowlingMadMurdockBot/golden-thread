#!/usr/bin/env python3
"""gt_live_gate -- what stands between the phone's live collector and the relay (draft 5 §3.3).

gt_ui builds one Gate(home, token) and hands it to the phone relay (attach(..., live=gate)). The gate runs the
collector (gt_live_export) as a child, holds its answer to a strict schema and scans it. It only accepts, WITHHOLDS
one session, or refuses the whole file ("off"); it never edits a string. The relay carries the bytes and never reads
them.

A result: {"data": the bytes to seal, "rev": epoch ms, "digest": of all but rev/at/exp, "live": "ok"|"off",
"why": the off code or None, "shown": the ids whose rows or details are in the file}.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time

LIVE_MAX = 256 * 1024
LIVE_TTL = 300
LIVE_TIMEOUT = 20.0
MAX_SESSIONS, MAX_ROWS = 20, 36
CHILD_CODES = ("locks", "input")
_SLUG = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}\Z")
_CLOCK = re.compile(r"(?:[0-9]{2}:[0-9]{2})?\Z")
_STRINGS = {"name": 60, "status": 20, "how": 60, "folder": 120, "prompt": 140, "model": 40}
_OK_KEYS = set(_STRINGS) | {"id", "state", "project", "last_at", "actions", "rows", "cut"}


class Bad(Exception):
    pass


def _findings(text):
    import gt_secret_shapes                                 # not loadable: the caller turns the file off
    return gt_secret_shapes.secret_findings(text)


def _need(ok):
    if not ok:
        raise Bad()


def _str(v, cap):
    _need(type(v) is str and len(v) <= cap)


def _int(v, top):
    _need(type(v) is int and 0 <= v <= top)


def _row(r):
    _need(type(r) is list and len(r) in (3, 4))
    who, text, clock = r[0], r[1], r[2]
    _need(who in ("you", "said", "ran", "asked", "from"))
    _str(text, 6000)
    _need(type(clock) is str and _CLOCK.match(clock))
    if who == "asked":
        _need(len(r) == 4 and type(r[3]) is dict and set(r[3]) == {"options", "got"}
              and type(r[3]["options"]) is list and len(r[3]["options"]) <= 4)
        for o in r[3]["options"]:
            _str(o, 80)
        _str(r[3]["got"], 200)
    elif len(r) == 4:
        _need((who, r[3]) in (("you", "while"), ("ran", "failed")))


def _session(s, want):
    _need(type(s) is dict and type(s.get("id")) is str and s["id"] in want)
    state = s.get("state")
    if state in ("locked", "unknown"):
        _need(set(s) == {"id", "state"})
        return
    _need(state in ("ok", "omitted") and set(s) == _OK_KEYS)
    for k, cap in _STRINGS.items():
        _str(s[k], cap)
    _need(s["project"] is None or (type(s["project"]) is str and _SLUG.match(s["project"])))
    if s["last_at"] is not None:
        _int(s["last_at"], 2 ** 53 - 1)
    _int(s["actions"], 1000000)
    _int(s["cut"], 100000)
    _need(type(s["rows"]) is list and len(s["rows"]) <= (0 if state == "omitted" else MAX_ROWS))
    for r in s["rows"]:
        _row(r)


def _pairs(pairs):
    d = dict(pairs)
    _need(len(d) == len(pairs))
    return d


def _refuse_constant(_):
    raise Bad()


def _child(raw, want):
    """-> the child's sessions, or its off code. Bad when it is not exactly the child schema."""
    try:
        d = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_refuse_constant)
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise Bad()
    _need(type(d) is dict)
    if set(d) == {"off"}:
        _need(d["off"] in CHILD_CODES)
        return d["off"]
    _need(set(d) == {"sessions"} and type(d["sessions"]) is list and len(d["sessions"]) <= MAX_SESSIONS)
    for s in d["sessions"]:
        _session(s, want)
    _need(len({s["id"] for s in d["sessions"]}) == len(d["sessions"]))
    return d["sessions"]


def _strings(v):
    if type(v) is str:
        yield v
    elif type(v) is dict:
        for x in v.values():
            yield from _strings(x)
    elif type(v) is list:
        for x in v:
            yield from _strings(x)


def _hit(obj, token):
    """True when any decoded string, or the serialized block, holds a credential shape or the console token."""
    block = json.dumps(obj, ensure_ascii=False, sort_keys=True)
    for text in list(_strings(obj)) + [block]:
        if (token and token in text) or _findings(text):
            return True
    return False


def _result(wire, shown, why):
    data = json.dumps(wire, sort_keys=True, ensure_ascii=True).encode("ascii")
    rest = {k: v for k, v in wire.items() if k not in ("rev", "at", "exp")}
    return {"data": data, "rev": wire["rev"], "digest": hashlib.sha256(json.dumps(rest, sort_keys=True).encode()).hexdigest(),
            "live": wire["live"], "why": why, "shown": frozenset(shown)}


def notice(why, now):
    """The sealed form of "no live content": also what the relay writes to withdraw."""
    at = int(now)
    return _result({"v": 1, "rev": int(now * 1000), "at": at, "exp": at + LIVE_TTL, "live": "off", "why": why}, (), why)


def check(raw, want, token, clock=time.time):
    now = clock()
    try:
        got = _child(raw, want)
    except Bad:
        return notice("shape", now)
    except Exception:                                       # noqa: BLE001 -- a shape nobody foresaw
        return notice("shape", now)
    if type(got) is str:
        return notice(got, now)
    try:
        sessions = [{"id": s["id"], "state": "withheld"} if _hit(s, token) else s for s in got]
        at = int(now)
        wire = {"v": 1, "rev": int(now * 1000), "at": at, "exp": at + LIVE_TTL, "live": "ok", "sessions": sessions}
        out = _result(wire, [s["id"] for s in sessions if s["state"] in ("ok", "omitted")], None)
        text = out["data"].decode("ascii")
        if (token and token in text) or _findings(text):
            return notice("withheld", now)
    except Exception:                                       # noqa: BLE001 -- no scan, no content
        return notice("scanner", now)
    if len(out["data"]) > LIVE_MAX:
        return notice("size", now)
    return out


class Gate:
    """One build at a time. start() only starts a thread; take() never waits."""

    def __init__(self, home, token, child=None, timeout=LIVE_TIMEOUT, clock=time.time):
        self.home, self.token, self.timeout, self.clock = os.path.abspath(home), token, timeout, clock
        self.child = child or os.path.join(os.path.dirname(os.path.abspath(__file__)), "gt_live_export.py")
        self._lock = threading.Lock()
        self._busy = False
        self._out = None
        self._proc = None

    def start(self, want):
        """want: gt_phone_terminal.bindings(). -> False while a build is running."""
        with self._lock:
            if self._busy:
                return False
            self._busy, self._out = True, None
        try:
            threading.Thread(target=self._build, args=(dict(want),), name="gt-live-gate", daemon=True).start()
        except RuntimeError:
            with self._lock:
                self._busy = False
            return False
        return True

    def take(self):
        with self._lock:
            out, self._out = self._out, None
            return out

    def stop(self):
        p = self._proc
        if p is not None:
            try:
                p.kill()
            except OSError:
                pass

    def _build(self, want):
        try:
            out = self._run(want)
        except Exception:                                   # noqa: BLE001
            out = notice("failed", self.clock())
        with self._lock:
            self._busy, self._out = False, out

    def _run(self, want):
        request = json.dumps({"want": want, "literals": [self.token] if self.token else []}).encode("utf-8")
        p = subprocess.Popen([sys.executable, "-B", "-E", "-s", self.child], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=os.path.dirname(self.child),
                             env={"HOME": self.home, "PYTHONDONTWRITEBYTECODE": "1"})
        self._proc = p
        late = threading.Event()

        def expire():
            late.set()
            p.kill()

        def feed():
            try:
                p.stdin.write(request)
                p.stdin.close()
            except (OSError, ValueError):
                pass
        timer = threading.Timer(self.timeout, expire)
        timer.daemon = True
        timer.start()
        writer = threading.Thread(target=feed, daemon=True)
        writer.start()
        try:
            raw = p.stdout.read(LIVE_MAX + 1)
            over = len(raw) > LIVE_MAX
            if over:
                p.kill()
            p.wait()
        finally:
            timer.cancel()
            if p.poll() is None:
                p.kill()
                p.wait()
            writer.join(1)
            p.stdout.close()
            self._proc = None
        if over:
            return notice("overflow", self.clock())
        if p.returncode != 0:
            return notice("timeout" if late.is_set() else "failed", self.clock())
        return check(raw, set(want), self.token, clock=self.clock)
