"""The phone relay's servers: a home server (Gitea) beside GitHub. Loaded by gt_phone_relay.py; imports nothing of it."""

import base64
import binascii
import errno
import http.client
import json
import math
import os
import re
import stat
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

MAX_BODY = 8 * 1024 * 1024              # an answer larger than this is an error
USER_AGENT = "golden-thread-bridge-phone-relay/0.1.0"

SKIP_S = 30                             # a server whose read failed is left alone this long
RATE_FIRST = 60                         # the first rest after a rate limit; doubles at each further one
RATE_MAX = 900                          # ... up to this
OTHER_S = 5                             # the server that is not the current one is read this often

_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?"
_API_RE = re.compile(r"https://" + _LABEL + r"(?:\." + _LABEL + r")+((?:/[A-Za-z0-9._~-]+)*)/api/v1")
_REPO_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/([A-Za-z0-9._-]{1,100})")
_BRANCH_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,62}")
_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{16,255}")
_TOKEN_READ = 4096


class TransportError(Exception):
    def __init__(self, msg, rate=False):
        super().__init__(msg)
        self.rate = bool(rate)          # the server asked us to slow down


# ---------------------------------------------------------------- checks

def _read_token(path):
    """-> (token, None), or (None, one sentence naming the path and never the content).
    The file is opened with O_NOFOLLOW and the open file is what gets checked, not the path."""
    try:
        path = os.fspath(path)
    except TypeError:
        return None, "the home server's token file must be given as an absolute path"
    if isinstance(path, bytes):
        path = os.fsdecode(path)
    if not os.path.isabs(path):
        return None, "the home server's token file must be given as an absolute path, not %r" % (path,)
    flags = os.O_RDONLY
    for name in ("O_NOFOLLOW", "O_NONBLOCK", "O_CLOEXEC"):
        flags |= getattr(os, name, 0)
    fd = None
    symlink = False
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        symlink = exc.errno in (errno.ELOOP, getattr(errno, "EMLINK", errno.ELOOP))
    except ValueError:
        pass
    if fd is None:
        if symlink:
            return None, "the home server's token file %r must not be a symlink" % (path,)
        return None, "the home server's token file %r cannot be opened" % (path,)
    raw = None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None, "the home server's token file %r is not a regular file" % (path,)
        if hasattr(os, "geteuid") and st.st_uid != os.geteuid():
            return None, "the home server's token file %r is not owned by this user" % (path,)
        if stat.S_IMODE(st.st_mode) & 0o077:
            return None, "the home server's token file %r must have no group or other permissions (chmod 600)" % (path,)
        if st.st_size <= _TOKEN_READ:
            try:
                raw = os.read(fd, _TOKEN_READ + 1)
            except OSError:
                raw = None
    finally:
        os.close(fd)
    token = None
    if raw is not None and len(raw) <= _TOKEN_READ:
        try:
            token = raw.decode("ascii").strip()
        except UnicodeDecodeError:
            token = None
    if token is None or not _TOKEN_RE.fullmatch(token):
        return None, ("the home server's token file %r does not hold a token "
                      "(16 to 255 letters, digits, - or _)" % (path,))
    return token, None


def gitea_problem(api, repo, branch, token_file=None):
    """None when the home server's settings can be used, else one sentence that says what is wrong."""
    m = _API_RE.fullmatch(api) if isinstance(api, str) else None
    if m is None or any(part in (".", "..") for part in m.group(1).split("/")):
        return ("the home server's api must look like https://host.name/api/v1: https, a host with a dot, "
                "ending in /api/v1, with no port, user, query, fragment or trailing slash")
    m = _REPO_RE.fullmatch(repo) if isinstance(repo, str) else None
    if m is None or m.group(1) in (".", ".."):
        return "the home server's repo must look like owner/name"
    if not isinstance(branch, str) or not _BRANCH_RE.fullmatch(branch):
        return ("the home server's branch must start with a letter or digit and hold only letters, digits, "
                "'.', '_', '/' or '-' (63 at most)")
    if branch == "main":
        return "the home server's branch must not be main"
    if token_file is not None:
        return _read_token(token_file)[1]
    return None


# ---------------------------------------------------------------- the default opener

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuses every redirect: the 3xx answer comes back as it is, nothing is followed."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _director():
    """An OpenerDirector that follows no redirect and uses no proxy, whatever the environment says
    (no ProxyHandler is installed at all, and no file or ftp handler either)."""
    director = urllib.request.OpenerDirector()
    for handler in (urllib.request.UnknownHandler(), urllib.request.HTTPHandler(),
                    urllib.request.HTTPSHandler(), urllib.request.HTTPDefaultErrorHandler(),
                    _NoRedirect(), urllib.request.HTTPErrorProcessor()):
        director.add_handler(handler)
    return director


def https_open(method, url, headers, data, timeout):
    """One call. -> (status, headers, body_bytes); an HTTP error status is returned, not raised.
    OSError when there is no answer. At most MAX_BODY + 1 bytes are read."""
    req = urllib.request.Request(url, data=data, headers=dict(headers or {}), method=method)
    resp = None
    broken = None
    try:
        resp = _director().open(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        resp = exc
    except http.client.HTTPException as exc:
        broken = type(exc).__name__
    if resp is None:
        raise ConnectionError("no usable answer (%s)" % broken) from None
    body = None
    try:
        status = getattr(resp, "status", None)
        if status is None:
            status = resp.code
        answer_headers = resp.headers
        body = resp.read(MAX_BODY + 1)
    except http.client.HTTPException as exc:
        broken = type(exc).__name__
    finally:
        try:
            resp.close()
        except Exception:
            pass
    if body is None:
        raise ConnectionError("the answer broke off (%s)" % broken) from None
    return int(status), answer_headers, body


# ---------------------------------------------------------------- the home server (Gitea)

class GiteaTransport:
    """One branch of one repository on a home server (Gitea), through its contents API.
    The same surface as the relay's other transports. Every error raised is the class passed as error."""

    def __init__(self, api, repo, branch, token_file, opener=None, timeout=5, error=TransportError):
        problem = gitea_problem(api, repo, branch)
        if problem:
            raise ValueError(problem)
        self._api = api
        self._repo = repo
        self._branch = branch
        self._token_file = token_file   # not looked at here: read at the first call
        self._opener = opener           # None: https_open, looked up at call time
        self._timeout = timeout
        self._error = error
        self._token = None

    def __repr__(self):
        return "GiteaTransport(%r, %r)" % (self._repo, self._branch)

    # ---- one call

    def _send(self, method, url, payload):
        """-> (status, body, None) or (None, b"", problem). Never raises for what the opener or the token
        file does, so the frame that holds the header is gone before any error is made."""
        if not url.startswith(self._api + "/"):
            return None, b"", "the call is not one for the home server (%s)" % method
        if self._token is None:
            token, problem = _read_token(self._token_file)
            if problem:
                return None, b"", "the home server's token file cannot be used"
            self._token = token
        headers = {"Authorization": "Bearer " + self._token, "User-Agent": USER_AGENT}
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        opener = self._opener or https_open
        try:
            answer = opener(method, url, headers, data, self._timeout)
        except OSError as exc:
            return None, b"", "could not reach the home server (%s)" % type(exc).__name__
        unreadable = "the home server's answer could not be read (%s)" % method
        try:
            status, _headers, body = answer
        except (TypeError, ValueError):
            return None, b"", unreadable
        if not isinstance(status, int) or isinstance(status, bool):
            return None, b"", unreadable
        if body is None:
            body = b""
        if not isinstance(body, (bytes, bytearray)):
            return None, b"", unreadable
        return status, bytes(body), None

    def _call(self, method, url, payload=None):
        """Exactly one call. -> (status, body) once redirect, refusal, rate limit and size are ruled out."""
        status, body, problem = self._send(method, url, payload)
        if problem:
            raise self._error(problem) from None
        if 300 <= status < 400:
            raise self._error("the home server answered with a redirect, which is not followed (HTTP %d, %s)"
                              % (status, method)) from None
        if status in (401, 403):
            self._token = None          # read again from the file at the next call
            raise self._error("the home server refused the token (HTTP %d, %s)" % (status, method)) from None
        if status == 429:
            raise self._error("the home server asked us to slow down (HTTP 429, %s)" % method, rate=True) from None
        if len(body) > MAX_BODY:
            raise self._error("the home server's answer was too large (HTTP %d, %s)" % (status, method)) from None
        return status, body

    def _status(self, method, status):
        return self._error("the home server answered HTTP %d (%s)" % (status, method))

    def _unexpected(self, method, status):
        return self._error("the home server's answer was not what was expected (HTTP %d, %s)" % (status, method))

    def _json(self, method, status, body):
        doc = None
        ok = True
        try:
            doc = json.loads(body.decode("utf-8"))
        except (ValueError, RecursionError):
            ok = False
        if not ok:
            raise self._error("the home server's answer was not JSON (HTTP %d, %s)" % (status, method)) from None
        return doc

    # ---- urls

    def _contents(self, path):
        if (not isinstance(path, str) or not path or path.startswith("/")
                or any(part in ("", ".", "..") for part in path.split("/"))):
            raise self._error("bad path for the home server")
        return "%s/repos/%s/contents/%s" % (self._api, self._repo, urllib.parse.quote(path, safe="/"))

    def _ref(self):
        return "?ref=" + urllib.parse.quote(self._branch)

    # ---- the transport

    def list_dir(self, path):
        url = self._contents(path) + self._ref()
        status, body = self._call("GET", url)
        if status == 404:
            return []
        if not 200 <= status < 300:
            raise self._status("GET", status) from None
        doc = self._json("GET", status, body)
        if isinstance(doc, dict):
            return []                   # a file, not a directory
        if not isinstance(doc, list):
            raise self._unexpected("GET", status) from None
        out = []
        for entry in doc:
            if not isinstance(entry, dict):
                raise self._unexpected("GET", status) from None
            if entry.get("type") != "file":
                continue
            name, sha, size = entry.get("name"), entry.get("sha"), entry.get("size")
            if (not isinstance(name, str) or not isinstance(sha, str)
                    or not isinstance(size, int) or isinstance(size, bool)):
                raise self._unexpected("GET", status) from None
            out.append((name, sha, size))
        out.sort(key=lambda item: item[0])
        return out

    def get(self, path):
        url = self._contents(path) + self._ref()
        status, body = self._call("GET", url)
        if status == 404:
            return None
        if not 200 <= status < 300:
            raise self._status("GET", status) from None
        doc = self._json("GET", status, body)
        if not isinstance(doc, dict):
            raise self._unexpected("GET", status) from None
        content, sha = doc.get("content"), doc.get("sha")
        if (not isinstance(content, str) or not isinstance(sha, str)
                or doc.get("encoding", "base64") != "base64"):
            raise self._unexpected("GET", status) from None
        data = None
        try:
            data = base64.b64decode("".join(content.split()).encode("ascii"), validate=True)
        except (ValueError, binascii.Error):
            data = None
        if data is None:
            raise self._unexpected("GET", status) from None
        return data, sha

    def put(self, path, data, sha=None, message=""):
        url = self._contents(path)
        payload = {"content": base64.b64encode(bytes(data)).decode("ascii"),
                   "message": message, "branch": self._branch}
        method = "POST"                 # Gitea: POST makes a file, PUT changes one (GitHub: PUT for both)
        if sha is not None:
            method = "PUT"
            payload["sha"] = sha
        status, body = self._call(method, url, payload)
        if status in (404, 409, 422):
            raise self._error("conflict: the file changed") from None
        if not 200 <= status < 300:
            raise self._status(method, status) from None
        doc = self._json(method, status, body)
        content = doc.get("content") if isinstance(doc, dict) else None
        new_sha = content.get("sha") if isinstance(content, dict) else None
        if not isinstance(new_sha, str):
            raise self._unexpected(method, status) from None
        return new_sha

    def delete(self, path, sha, message=""):
        url = self._contents(path)
        status, _body = self._call("DELETE", url, {"sha": sha, "message": message, "branch": self._branch})
        if status == 404:
            return None                 # already gone
        if status in (409, 422):
            raise self._error("conflict: the file changed") from None
        if not 200 <= status < 300:
            raise self._status("DELETE", status) from None
        return None

    def create_branch(self):
        """True when the branch was made (from main), False when it was already there."""
        base = "%s/repos/%s/branches" % (self._api, self._repo)
        status, _body = self._call("GET", base + "/" + urllib.parse.quote(self._branch, safe=""))
        if status == 200:
            return False
        if status != 404:
            raise self._status("GET", status) from None
        status, _body = self._call("POST", base, {"new_branch_name": self._branch, "old_ref_name": "main"})
        if status == 201:
            return True
        if status == 409:
            return False
        raise self._status("POST", status) from None

    def compact(self, message=""):
        return False                    # not built yet: no call is made


# ---------------------------------------------------------------- home and away behind one transport

_PID_RE = re.compile(r"[0-9a-f]{16}")
_NAMES = ("home", "away")
_MISSING = object()


def _other(name):
    return "away" if name == "home" else "home"


def _is_in(path):
    return path == "phone/in" or path.startswith("phone/in/")


class _Part:
    """One server of a HomeAwayTransport: the same five calls, that server only, with its back-off."""

    def __init__(self, owner, name):
        self._owner = owner
        self._name = name

    def __repr__(self):
        return "HomeAwayTransport.on(%r)" % (self._name,)

    def list_dir(self, path):
        return self._owner._list_one(self._name, path)

    def get(self, path):
        return self._owner._get_one(self._name, path)

    def put(self, path, data, sha=None, message=""):
        return self._owner._call(self._name, "put", path, data, sha, message)

    def delete(self, path, sha, message=""):
        self._owner._call(self._name, "delete", path, sha, message)
        self._owner._forget(self._name, path)
        return None

    def compact(self, message=""):
        return self._owner._compact_on(self._name, message)


class HomeAwayTransport:
    """Two transports behind one: requests (phone/in) are read from both, each phone's feed (phone/out/PID)
    goes to that phone's server only, everything else is on away. Each server has its own back-off."""

    SKIP_S = SKIP_S
    RATE_FIRST = RATE_FIRST
    RATE_MAX = RATE_MAX
    OTHER_S = OTHER_S

    def __init__(self, home, away, clock=time.monotonic, feeds=None, error=TransportError):
        self._servers = {"home": home, "away": away}
        self._clock = clock
        self._error = error
        self._lock = threading.RLock()  # guards the tables below; never held during a server's call
        self._feeds = {}
        self._state = {name: {"ok": None, "why": "", "until": None, "rate_n": 0, "rate": False}
                       for name in _NAMES}
        self._listed = {name: {} for name in _NAMES}    # name -> {folder: {file: sha}}, the last listing
        self._got = {name: {} for name in _NAMES}       # name -> {path: sha or None}, from a get since
        self._read_at = {}                              # (name, folder) -> when it was last listed
        self._from = {}                                 # path -> the names that listed or gave it
        self.restore(feeds)

    def __repr__(self):
        return "HomeAwayTransport(%r, %r)" % (self._servers["home"], self._servers["away"])

    # ---- where each phone's feed goes

    def server_of(self, pid):
        with self._lock:
            return self._feeds.get(pid, "away")

    def move(self, pid, name):
        if name not in _NAMES:
            raise ValueError("the server must be 'home' or 'away', not %r" % (name,))
        with self._lock:
            changed = self._feeds.get(pid, "away") != name
            self._feeds[pid] = name
        return changed

    def feeds(self):
        with self._lock:
            return dict(self._feeds)

    def restore(self, feeds):
        kept = {}
        if isinstance(feeds, dict):
            for pid, name in feeds.items():
                if (isinstance(pid, str) and _PID_RE.fullmatch(pid)
                        and isinstance(name, str) and name in _NAMES):
                    kept[pid] = name
        with self._lock:
            self._feeds = kept

    def came_from(self, path):
        with self._lock:
            names = self._from.get(path)
            if not names:
                return None
            if len(names) == 1:
                return names[0]
            return _other(self._current(path.rpartition("/")[0]))

    def on(self, name):
        if name not in _NAMES:
            raise ValueError("the server must be 'home' or 'away', not %r" % (name,))
        return _Part(self, name)

    def parts(self):
        return [(name, self.on(name)) for name in _NAMES]

    def status(self):
        now = self._clock()
        out = {}
        with self._lock:
            for name in _NAMES:
                st = self._state[name]
                out[name] = {"ok": st["ok"], "why": st["why"], "wait_s": self._wait(st, now)}
        return out

    # ---- the back-off

    @staticmethod
    def _wait(st, now):
        """Whole seconds this server still rests; 0 when it may be called."""
        until = st["until"]
        if until is None:
            return 0
        left = until - now
        if left <= 0:
            return 0
        return max(1, int(math.ceil(left)))

    def _call(self, name, op, *args):
        """One call to one server, with its back-off. An error never has rate True."""
        now = self._clock()
        with self._lock:
            wait = self._wait(self._state[name], now)
        if wait:
            exc = self._error("the %s server is not answering: trying again in %d s" % (name, wait))
            exc._gt_resting = True
            raise exc
        read = op in ("list_dir", "get")
        fn = getattr(self._servers[name], op)
        failed = None
        result = None
        try:
            result = fn(*args)
        except self._error as exc:
            failed = exc
        now = self._clock()
        if failed is None:
            with self._lock:
                st = self._state[name]
                st["ok"], st["why"] = True, ""
                if read:
                    st["until"], st["rate_n"], st["rate"] = None, 0, False
            return result
        limited = bool(getattr(failed, "rate", False))
        with self._lock:
            st = self._state[name]
            if limited:
                st["rate_n"] += 1
                rest = min(self.RATE_FIRST * (2 ** min(st["rate_n"] - 1, 30)), self.RATE_MAX)
                st["until"], st["rate"] = now + rest, True
                st["ok"], st["why"] = False, str(failed)
            elif read:
                st["until"], st["rate"] = now + self.SKIP_S, False
                st["ok"], st["why"] = False, str(failed)
        if limited:
            raise self._error(str(failed)) from None    # one server limited does not stop the relay
        raise failed

    # ---- paths

    def _current(self, folder):
        """The current server for a folder under phone/in. The lock may be held."""
        parts = folder.split("/")
        with self._lock:
            if len(parts) >= 3:
                return self._feeds.get(parts[2], "away")
            return "home" if "home" in self._feeds.values() else "away"

    def _route(self, path, is_dir):
        """-> ("in", the current server) or ("one", the only server for that path)."""
        if isinstance(path, str):
            if _is_in(path):
                return "in", self._current(path if is_dir else path.rpartition("/")[0])
            parts = path.split("/")
            if parts[:2] == ["phone", "out"] and len(parts) >= 3:
                return "one", self.server_of(parts[2])
        return "one", "away"

    # ---- the tables

    def _add_from(self, path, name):
        names = self._from.get(path, ())
        if name not in names:
            self._from[path] = names + (name,)

    def _forget(self, name, path):
        """That server no longer holds that file (came_from still answers)."""
        if not isinstance(path, str):
            return
        folder, _, fname = path.rpartition("/")
        with self._lock:
            held = self._listed[name].get(folder)
            if held is not None:
                held.pop(fname, None)
            self._got[name].pop(path, None)

    def _note_list(self, name, path, entries):
        if not isinstance(path, str):
            return
        now = self._clock()
        prefix = path + "/"
        with self._lock:
            for key in [k for k in self._from if k.rpartition("/")[0] == path]:
                del self._from[key]
            if not _is_in(path):
                for entry in entries:
                    self._from[prefix + entry[0]] = (name,)
                return
            self._listed[name][path] = {entry[0]: entry[1] for entry in entries}
            self._read_at[(name, path)] = now
            got = self._got[name]
            for key in [k for k in got if k.rpartition("/")[0] == path]:
                del got[key]
            for each in _NAMES:
                for fname in self._listed[each].get(path, {}):
                    self._add_from(prefix + fname, each)

    def _list_one(self, name, path):
        entries = list(self._call(name, "list_dir", path))
        self._note_list(name, path, entries)
        return entries

    def _get_one(self, name, path):
        got = self._call(name, "get", path)
        if not isinstance(path, str):
            return got
        with self._lock:
            if _is_in(path):
                folder, _, fname = path.rpartition("/")
                held = self._listed[name].get(folder)
                if got is None:
                    self._got[name][path] = None
                    if held is not None:
                        held.pop(fname, None)
                else:
                    self._got[name][path] = got[1]
                    if held is not None and fname in held:
                        held[fname] = got[1]
                    self._add_from(path, name)
            elif got is not None:
                self._from[path] = (name,)
        return got

    # ---- the transport

    def list_dir(self, path):
        kind, cur = self._route(path, True)
        if kind != "in":
            return self._list_one(cur, path)
        oth = _other(cur)
        found, first = {}, None
        for name in (cur, oth):
            if name == oth and cur in found:
                now = self._clock()
                with self._lock:
                    last = self._read_at.get((oth, path))
                if last is not None and now - last < self.OTHER_S:
                    continue
            try:
                found[name] = self._list_one(name, path)
            except self._error as exc:
                if first is None:
                    first = exc
        if not found:
            now = self._clock()
            with self._lock:
                limited = all(self._state[name]["rate"] and self._wait(self._state[name], now)
                              for name in _NAMES)
            if limited:
                raise self._error(str(first), rate=True) from None
            raise first
        merged = {}
        for name in (oth, cur):                         # the current server's entry wins
            for entry in found.get(name, ()):
                merged[entry[0]] = entry
        return [merged[key] for key in sorted(merged)]

    def get(self, path):
        kind, cur = self._route(path, False)
        if kind != "in":
            return self._get_one(cur, path)
        oth = _other(cur)
        folder, _, fname = path.rpartition("/")
        with self._lock:
            order = [name for name in (cur, oth) if fname in self._listed[name].get(folder, {})]
        if not order:
            order = [cur, oth]
        first, absent = None, False
        for name in order:
            try:
                got = self._get_one(name, path)
            except self._error as exc:
                if first is None:
                    first = exc
                continue
            if got is None:
                absent = True
                continue
            return got
        if absent or first is None:
            return None
        raise first

    def put(self, path, data, sha=None, message=""):
        _kind, cur = self._route(path, False)
        return self._call(cur, "put", path, data, sha, message)

    def delete(self, path, sha, message=""):
        kind, cur = self._route(path, False)
        if kind != "in":
            self._call(cur, "delete", path, sha, message)
            return None
        oth = _other(cur)
        folder, _, fname = path.rpartition("/")
        with self._lock:
            listed = {name: self._listed[name].get(folder, {}).get(fname) for name in _NAMES}
            memo = {name: self._got[name].get(path, _MISSING) for name in _NAMES}
        any_listed = any(value is not None for value in listed.values())
        failed, resting, worked = None, None, False
        for name in (cur, oth):
            try:
                if any_listed:
                    held = listed[name]
                elif memo[name] is not _MISSING:
                    held = memo[name]
                else:
                    got = self._get_one(name, path)
                    held = got[1] if got is not None else None
                if held is not None and held == sha:
                    self._call(name, "delete", path, sha, message)
                    self._forget(name, path)
            except self._error as exc:
                if getattr(exc, "_gt_resting", False):
                    if resting is None:
                        resting = exc
                elif failed is None:
                    failed = exc
                continue
            worked = True
        if failed is not None:
            raise failed
        if resting is not None and not worked:
            raise resting
        return None

    def _compact_on(self, name, message):
        if getattr(self._servers[name], "compact", None) is None:
            return False
        return self._call(name, "compact", message)

    def compact(self, message=""):
        return self._compact_on("away", message)        # never home's
