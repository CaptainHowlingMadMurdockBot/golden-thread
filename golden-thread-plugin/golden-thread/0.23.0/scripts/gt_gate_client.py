"""The terminal client of the gt page server's approval gate (gt_ui.py).

Library only: no command line.  The gate stays the only authority: this module
prepares, shows and applies; it never writes or runs a change itself, and it
never calls /api/unlock, /api/lock, /api/continue or /api/activity.
"""
import http.client
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

LOOPBACK = "127.0.0.1"
TOKEN_HEADER = "X-GT-UI-Token"
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")
_TOKEN = re.compile(r"[A-Za-z0-9_-]{32,128}\Z")
_GUIDE_VERBS = ("start", "next", "back", "cancel")


class GateError(Exception):
    def __init__(self, message, status=None, answer=None):
        super().__init__(message)
        self.status = status
        self.answer = answer if isinstance(answer, dict) else {}


def _clean(line):
    return "".join(ch for ch in line if ch.isprintable())


def _list(value):
    """The server's list, or [] for anything else (a string must not print one character per line)."""
    return list(value) if isinstance(value, list) else []


def _request(state, method, path, timeout, body=None):
    """One http.client connection per request, then closed.  No urllib: a
    proxy would receive the token."""
    host = "%s:%d" % (LOOPBACK, state["port"])
    headers = {"Host": host, TOKEN_HEADER: state["token"]}
    payload = None
    if body is not None:
        headers["Origin"] = "http://" + host
        headers["Content-Type"] = "application/json"
        payload = json.dumps(body).encode()
    try:
        conn = http.client.HTTPConnection(LOOPBACK, state["port"], timeout=timeout)
        try:
            conn.request(method, path, payload, headers)
            resp = conn.getresponse()
            raw = resp.read()
            status = resp.status
        finally:
            conn.close()
    except (OSError, http.client.HTTPException) as exc:
        raise GateError("cannot reach the gate: %s" % type(exc).__name__, None, {}) from None
    try:
        answer = json.loads(raw.decode())
    except Exception:                                            # noqa: BLE001 -- any junk
        raise GateError("the gate answered something that is not JSON", status, {}) from None
    if not isinstance(answer, dict):
        raise GateError("the gate's answer is not a JSON object", status, {})
    if status != 200:
        message = answer.get("error") or answer.get("message") or ("HTTP %s" % status)
        if status == 423:
            message = "%s -- unlock the console and try again" % message
        raise GateError(_clean(str(message)), status, answer)
    return answer


def server_state(home=None):
    if home is None:
        home = os.path.expanduser("~")
    path = Path(home) / ".claude" / "golden-thread" / "ui" / "server.json"
    try:
        if os.name != "nt":
            st = os.lstat(str(path))
            if stat.S_ISLNK(st.st_mode) or st.st_mode & 0o077:
                raise GateError("server.json is a symlink or too open; it must be private to you")
        text = path.read_text(encoding="utf-8")
    except GateError:
        raise
    except OSError:
        return None
    try:
        d = json.loads(text)
    except Exception:                                            # noqa: BLE001 -- any junk
        return None
    if not isinstance(d, dict):
        return None
    pid, port, token = d.get("pid"), d.get("port"), d.get("token")
    if not isinstance(pid, int) or isinstance(pid, bool):
        return None
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        return None
    if not isinstance(token, str) or not _TOKEN.fullmatch(token):
        return None
    return d


def healthy(state, timeout=2.0):
    try:
        answer = _request(state, "GET", "/api/health", timeout)
    except GateError:
        return False
    return answer.get("pid") == state["pid"]


def open_gate(home=None, ui_script=None, wait_s=20.0):
    state = server_state(home)
    if state is not None and healthy(state):
        return GateClient(state)
    script = ui_script if ui_script is not None else Path(__file__).with_name("gt_ui.py")
    script = Path(script)
    if not script.is_file():
        raise GateError("no gate server is running and %s is missing; run: gt_ui.py open --no-browser" % script)
    env = dict(os.environ)
    env["HOME"] = str(home if home is not None else os.path.expanduser("~"))
    if os.name == "nt":
        env["USERPROFILE"] = env["HOME"]
    env["GT_UI_NO_OPEN"] = "1"
    try:
        proc = subprocess.run([sys.executable, "-B", str(script), "open", "--no-browser"],
                              timeout=wait_s, shell=False,
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, env=env)
        code = proc.returncode
    except (OSError, subprocess.SubprocessError) as exc:
        raise GateError("cannot start gt_ui.py (%s); run: gt_ui.py open --no-browser"
                        % type(exc).__name__) from None
    state = server_state(home)
    if code != 0:
        raise GateError("gt_ui.py open --no-browser failed with exit %d" % code)
    if state is None or not healthy(state):
        raise GateError("gt_ui.py open --no-browser did not bring up a healthy server (exit %d)" % code)
    return GateClient(state)


class GateClient:
    def __init__(self, state):
        self._state = state

    def __repr__(self):
        return "GateClient(port=%r)" % self._state.get("port")

    __str__ = __repr__

    def _post(self, path, body, timeout):
        return _request(self._state, "POST", path, timeout, body)

    def prepare(self, kind, payload):
        answer = self._post("/api/change/prepare", {"kind": kind, "payload": payload}, 90)
        sha = answer.get("sha256")
        if not answer.get("ok") is True or not isinstance(sha, str) or not _HEX64.fullmatch(sha):
            raise GateError("the gate did not prepare a change", 200, answer)
        return answer

    def apply(self, sha256):
        if not isinstance(sha256, str) or not _HEX64.fullmatch(sha256):
            raise GateError("apply takes a 64 lower-case hex sha256")
        return self._post("/api/change/apply", {"sha256": sha256}, 300)

    def check(self, page, test, ident=None):
        body = {"page": page, "test": test}
        if ident is not None:
            body["id"] = ident
        return self._post("/api/wizard/test", body, 90)

    def guide(self, verb, body):
        if verb not in _GUIDE_VERBS:
            raise GateError("unknown guide verb %r" % (verb,))
        return self._post("/api/guide/" + verb, body, 90)

    def change(self, kind, payload, say=None):
        if say is None:
            say = print
        p = self.prepare(kind, payload)
        for line in [p.get("summary")] + _list(p.get("changes")) + _list(p.get("diff")) \
                + ([p["copy_note"]] if p.get("copy_note") else []):
            if line is not None:
                say(_clean(str(line)))
        if p.get("route") == "command":
            commands = _list(p.get("commands"))
            for c in commands:
                say(_clean(str(c)))
            return {"applied": False, "route": "command", "sha256": p["sha256"],
                    "summary": p.get("summary"), "commands": commands}
        label = "applies with no dialog, hash: " if p.get("presence") is False else "presence dialog hash: "
        say(_clean(label + str(p["sha256"])[:12]))
        out = self.apply(p["sha256"])
        if out.get("message") is not None:
            say(_clean(str(out["message"])))
        if out.get("applied") is not True:
            for c in _list(out.get("commands")):
                say(_clean(str(c)))
        return out
