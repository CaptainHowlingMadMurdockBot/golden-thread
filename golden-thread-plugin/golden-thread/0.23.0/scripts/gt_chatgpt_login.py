#!/usr/bin/env python3
"""gt_chatgpt_login.py -- sign in with your ChatGPT plan so gt can run GPT models on it (gt 0.23.0, PREVIEW; design 24).

    gt_chatgpt_login.py login       open the browser sign-in (OAuth, authorization code + PKCE, loopback callback), keep the tokens
    gt_chatgpt_login.py status      signed in? when does the access token end? the last logged refresh (never prints a token)
    gt_chatgpt_login.py keepalive   refresh now if the access token ends within 40 minutes, else nothing (for a scheduled job)
    gt_chatgpt_login.py models      the models your plan can use (names only)
    gt_chatgpt_login.py probe       models, then one tiny request (reply "ok"): shows whether your account works with this path
    gt_chatgpt_login.py logout      revoke the refresh token at OpenAI and remove the stored tokens
    gt_chatgpt_login.py token --fd N   for the translator (proxy.js) and LOTR only: a usable access token (refreshed through the one refresh
                                    path when it ends within 2 min) written to inherited pipe N (3 or more), never to stdout

This is OpenAI's own "Sign in with ChatGPT" path for local, open-source tools. It does NOT read the Codex CLI's ~/.codex/auth.json
(that file belongs to another registration). Requests go to api.openai.com/v1/responses with your plan's access token and count against
your ChatGPT plan, not API billing. The tokens are kept in the macOS Keychain (service gt-chatgpt), elsewhere in a mode-600 file; they
are never printed, logged or put in an error. ~/.config/gt-chatgpt must be a real folder of this user (not a link); it is kept mode 700.
Refreshes are serialized with a lock because the refresh token rotates: refresh.lock in that folder, created exclusively and deleted
when done (only while it is still ours), and unlinked when older than 60 s or not a plain file. This file is the only refresher:
the translator (proxy.js) no longer refreshes or takes the lock itself, it runs `token --fd N` here. A takeover has a small race:
two processes that both see the same stale lock can each unlink, and one can remove the fresh lock the other just made. This
process holds the lock at most HOLD_MAX (45 s, 15 s under the 60 s takeover): every Keychain call and the whole refresh request
(DNS included) run on that budget. Before any request a token-free record (PROBE) is written to the same store, then the tokens are read: when the store will not take that write nothing is sent, and the
refresh token sent is the one just read, so a pair another refresher stored is never written over. Every refresh attempt here appends one
JSON line to ~/.config/gt-chatgpt/refresh-log.jsonl (mode 600; rotated at 256 KiB, one old file kept): time, trigger (use|keepalive),
outcome (OUTCOMES), HTTP status, the error code only when it is on KNOWN_CODES ("other" when it is not), seconds since the last ok
refresh (or the sign-in), process id. Nothing else: no token, header, body or key. The translator's refreshes run here (`token`), so
they are logged too, with trigger use.
A store that cannot be read (a locked Keychain, a refused folder, a record that does not parse) is an error for every command, never
"not signed in".
Exit: 0 done | 1 refused or failed | 2 usage; `token` also 3 sign in again | 4 try again later. Standard library only.
"""
import base64
import calendar
import hashlib
import http.client
import http.server
import json
import math
import os
import re
import secrets
import signal
import socketserver
import stat
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser

ISSUER = "https://auth.openai.com"
API = "https://api.openai.com/v1"
SCOPE = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
DIRECT_SCOPE = "chatgpt.tokens.use.direct"
SERVICE, ACCOUNT, PROBE = "gt-chatgpt", "tokens", "preflight"     # PROBE: the token-free preflight record
AGENT_NAME = "Golden Thread (gt)"
CALLBACK_PORT = 1455
LOGIN_WAIT = 300
SECURITY = os.environ.get("GT_SECURITY_BIN") or "/usr/bin/security"
LOOPBACK = re.compile(r"^http://127\.0\.0\.1(:\d+)?(/|$)")
USE_LEFT, KEEPALIVE_LEFT = 120, 40 * 60                   # refresh on use within 2 min of the end; keepalive within 40 min
LOCK_STALE, LOCK_WAIT = 60, 30                            # takeover after 60 s, give up after 30 s
# The whole lock hold and one Keychain call in it. In the lock: preflight store (10) + re-read (10) + the request + POST_CALLS store
# calls after the answer (the dead-token re-read and store: 20) <= 45, so the request gets at least 5 s when every Keychain call takes
# its whole 10 s, and all that is left otherwise; 45 + 15 s of slack = the 60 s takeover.
HOLD_MAX, STORE_MAX, POST_CALLS = 45, 10, 2
OUTCOMES = ("ok", "refused", "error", "abandoned")            # the only outcomes the refresh log holds
LOG_NAME, LOG_CAP = "refresh-log.jsonl", 256 * 1024
NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
NONBLOCK = getattr(os, "O_NONBLOCK", 0)
NOT_SIGNED_IN = "not signed in: run gt_chatgpt_login.py login"
DIR_REFUSED = ("~/.config/gt-chatgpt is not a private folder of this user (a link, not a folder, or not yours): fix or remove it, "
               "then sign in again")
# Refresh-token error codes that mean the pair is dead (the tokens are cleared, sign in again).
DEAD_CODES = ("invalid_grant", "invalid_refresh_token", "token_expired", "refresh_token_expired", "refresh_token_invalidated",
              "refresh_token_reused")
# The only error codes the refresh log and the refusal sentence repeat: the dead codes, RFC 6749's token errors, OpenAI's region code
# and the plan-usage codes. Anything else the server says is recorded as "other", so no server text reaches the log.
KNOWN_CODES = frozenset(DEAD_CODES + (
    "invalid_request", "invalid_client", "unauthorized_client", "unsupported_grant_type", "invalid_scope", "access_denied",
    "server_error", "temporarily_unavailable", "unsupported_country_region_territory",
    "subscription_sharing_user_not_eligible", "subscription_sharing_usage_limit_exceeded", "subscription_sharing_usage_unavailable",
    "subscription_sharing_unsupported_capability", "subscription_sharing_route_not_supported", "subscription_sharing_invalid_user"))


def _endpoint(env, default):
    v = os.environ.get(env)
    return v.rstrip("/") if v and LOOPBACK.match(v) else default      # a test points these at a fake server on this machine only


def issuer():
    return _endpoint("GT_CHATGPT_ISSUER", ISSUER)


def api():
    return _endpoint("GT_CHATGPT_API", API)


def say(msg, err=False):
    print(msg, file=sys.stderr if err else sys.stdout)


def _home():
    return os.path.expanduser("~")


def _dir():
    return os.path.join(_home(), ".config", "gt-chatgpt")


def _uid_ok(st):
    return not hasattr(os, "geteuid") or st.st_uid == os.geteuid()


def _private_dir(create=True):
    """-> _dir() when it is a real folder (not a link) of this user, made mode 700; raises OSError otherwise (FileNotFoundError when
    it is missing and create is False). The check and the chmod go through one O_NOFOLLOW descriptor, so a link is never followed."""
    d = _dir()
    if create:
        os.makedirs(os.path.dirname(d), exist_ok=True)
        try:
            os.mkdir(d, 0o700)
        except FileExistsError:
            pass
    fd = os.open(d, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | NOFOLLOW)
    try:
        st = os.fstat(fd)
        if not stat.S_ISDIR(st.st_mode) or not _uid_ok(st):
            raise PermissionError(DIR_REFUSED)
        if stat.S_IMODE(st.st_mode) != 0o700:
            os.fchmod(fd, 0o700)
    finally:
        os.close(fd)
    return d


def _read_private(path, cap):
    """The first `cap` bytes of a regular file of this user. Never follows a link and never waits on a FIFO (O_NONBLOCK, then fstat).
    Raises FileNotFoundError when absent, OSError when it is anything else."""
    fd = os.open(path, os.O_RDONLY | NOFOLLOW | NONBLOCK)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or not _uid_ok(st):
            raise PermissionError("not a regular file of this user")
        out, n = [], 0
        while n < cap:
            b = os.read(fd, min(65536, cap - n))
            if not b:
                break
            out.append(b)
            n += len(b)
        return b"".join(out)
    finally:
        os.close(fd)


def _write_private(path, data):
    """Replace `path` whole: a new mode-600 file beside it (O_EXCL, never through a link), then os.replace. A hard link or a crash never
    leaves the old name truncated or another file rewritten. A temp file of this name pattern that a killed writer left (a regular
    file of this user, older than HOLD_MAX) is removed first."""
    d, base = os.path.dirname(path), os.path.basename(path)
    left = re.compile(r"^\.%s\.\d+\.[0-9a-f]{12}\.tmp$" % re.escape(base))
    try:
        for name in filter(left.match, os.listdir(d)):
            st = os.lstat(os.path.join(d, name))
            if stat.S_ISREG(st.st_mode) and _uid_ok(st) and time.time() - st.st_mtime > HOLD_MAX:
                os.unlink(os.path.join(d, name))
    except OSError:
        pass                                                   # a leftover that cannot go never stops the write
    tmp = os.path.join(d, ".%s.%d.%s.tmp" % (base, os.getpid(), secrets.token_hex(6)))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | NOFOLLOW | getattr(os, "O_BINARY", 0), 0o600)
    try:
        try:
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# -- token store: the Keychain (macOS) or a mode-600 file ---------------------------------------------------------
def _use_keychain():
    return sys.platform == "darwin" and os.environ.get("GT_CHATGPT_STORE") != "file"


def _quote(v):
    return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _load(timeout=60):
    """-> (record or None, readable). readable False: the store could not be read (Keychain failure or timeout, a token file that is
    not a regular file of this user, a refused folder, a record that does not parse as a JSON object, over 1 MiB included), so nobody
    may act as if nothing were stored."""
    if _use_keychain():
        try:
            r = subprocess.run([SECURITY, "find-generic-password", "-s", SERVICE, "-a", ACCOUNT, "-w"], capture_output=True,
                               timeout=max(timeout, 0.1))
        except (OSError, subprocess.SubprocessError):
            return None, False
        if r.returncode == 44:                                 # not found
            return None, True
        if r.returncode != 0:
            return None, False
        raw = r.stdout.decode("utf-8", "replace").strip()
    else:
        try:
            raw = _read_private(os.path.join(_private_dir(create=False), "tokens.json"), 1 << 20).decode("utf-8", "replace")
        except FileNotFoundError:
            return None, True
        except OSError:
            return None, False
    try:
        d = json.loads(raw)
    except ValueError:
        return None, False
    return (d, True) if isinstance(d, dict) else (None, False)


def load():
    return _load()[0]


def save(rec, timeout=60, account=ACCOUNT):
    raw = json.dumps(rec, separators=(",", ":"))
    if _use_keychain():
        cmd = "add-generic-password -U -s %s -a %s -w %s\n" % (SERVICE, account, _quote(raw))
        try:
            r = subprocess.run([SECURITY, "-i"], input=cmd.encode("utf-8"), capture_output=True, timeout=max(timeout, 0.1))
        except subprocess.TimeoutExpired:
            return "the Keychain did not answer the store within %d s" % max(timeout, 0)
        except (OSError, subprocess.SubprocessError):
            return "the Keychain tool (security) could not be run"
        return None if r.returncode == 0 else "the Keychain refused the store (exit %d)" % r.returncode
    try:
        _write_private(os.path.join(_private_dir(), account + ".json"), raw.encode("utf-8"))
    except OSError:
        return "the token file could not be written"
    return None


def _unreadable():
    """Why the store could not be read: the folder is refused, or the store itself would not answer."""
    try:
        _private_dir(create=False)
    except FileNotFoundError:
        pass
    except OSError:
        return DIR_REFUSED
    return ("the stored ChatGPT sign-in could not be read (a locked Keychain, a token file that is not a regular file of this user, or a "
            "record that does not parse; to start over, remove ~/.config/gt-chatgpt/tokens.json or the Keychain item gt-chatgpt and sign in again)")


def forget():
    for account in (ACCOUNT, PROBE):
        try:
            if _use_keychain():
                subprocess.run([SECURITY, "delete-generic-password", "-s", SERVICE, "-a", account], capture_output=True, timeout=60)
            else:
                os.remove(os.path.join(_private_dir(create=False), account + ".json"))
        except (OSError, subprocess.SubprocessError):
            pass


# -- HTTP (standard library; a plain reason on any failure, never the body of a token response) ----------------------
def post_form(url, fields, timeout=60):
    data = urllib.parse.urlencode(fields).encode("ascii")
    req = urllib.request.Request(url, data=data, method="POST", headers={"Content-Type": "application/x-www-form-urlencoded"})
    return _open(req, timeout)


def _open(req, timeout):
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read(1 << 20)
    except urllib.error.HTTPError as e:
        try:
            body = e.read(1 << 20)
        except (OSError, ValueError, http.client.HTTPException):
            body = b""
        return e.code, body
    except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException):
        return 0, b""


def _bounded(fn, secs):
    """fn() in a daemon thread, or None when it has not returned within secs: bounds what a socket timeout cannot (DNS, a server that
    trickles). A late answer is abandoned with the thread."""
    box = []
    t = threading.Thread(target=lambda: box.append(fn()), daemon=True)
    t.start()
    t.join(max(secs, 0))
    return box[0] if box else None


def _tok(v):
    """A token from an answer or the store, or None: a non-empty printable string of at most 8192 characters (proxy.js's limit)."""
    return v if isinstance(v, str) and re.match(r"^[\x21-\x7e]{1,8192}$", v) else None


def _lifetime(v):
    """expires_in from an answer, in whole seconds; 3600 when it is not a finite number (or numeric string), clamped to 0..30 days."""
    try:
        n = float(v) if not isinstance(v, bool) else float("nan")
    except (TypeError, ValueError, OverflowError):
        n = float("nan")
    return int(min(max(n, 0), 30 * 86400)) if math.isfinite(n) else 3600


def _expires(rec):
    """expires_at of a stored record; 0 (ended) when it is not a finite number."""
    v = rec.get("expires_at")
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else 0


def _json(body):
    try:
        d = json.loads(body.decode("utf-8", "replace"))
        return d if isinstance(d, dict) else {}
    except ValueError:
        return {}


def _plain(v, n=120):
    return v[:n] if isinstance(v, str) and re.match(r"^[\x20-\x7e]*$", v) else ""


def oauth_reason(status, d):
    code = _plain(d.get("error"), 60) or _plain((d.get("error") or {}).get("code") if isinstance(d.get("error"), dict) else "", 60)
    return "status %d%s" % (status, (", " + code) if code else "")


# -- sign in --------------------------------------------------------------------------------------------------------
def b64url(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


class _Callback(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        u = urllib.parse.urlsplit(self.path)
        if u.path != "/auth/callback":
            self.send_response(404)
            self.end_headers()
            return
        self.server.params = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"<html><body style='font-family:sans-serif'><h3>Signed in.</h3>You can close this tab and go back to the terminal.</body></html>")
        self.server.done.set()

    def log_message(self, *a):
        pass


class _Server(socketserver.TCPServer):
    allow_reuse_address = True


def login(open_browser=True):
    rec, readable = _load()
    if not readable:                                           # never register a new client or host id over a record we cannot see
        return _unreadable() + "; nothing was changed: fix that, then sign in again"
    rec = rec or {}
    host_id = rec.get("ext_agent_host_id") or "urn:uuid:" + str(uuid.uuid4())
    client_id = rec.get("client_id")
    try:
        srv = _Server(("127.0.0.1", CALLBACK_PORT), _Callback)
    except OSError:
        srv = _Server(("127.0.0.1", 0), _Callback)
    srv.params, srv.done = {}, threading.Event()
    port = srv.server_address[1]
    redirect = "http://127.0.0.1:%d/auth/callback" % port
    verifier = b64url(secrets.token_bytes(48))
    state, nonce = b64url(secrets.token_bytes(24)), b64url(secrets.token_bytes(24))
    q = {"client_id": client_id or "dynamic_agent_client", "ext_agent_host_id": host_id, "response_type": "code",
         "redirect_uri": redirect, "scope": SCOPE, "resource": api(), "state": state, "nonce": nonce,
         "code_challenge": b64url(hashlib.sha256(verifier.encode("ascii")).digest()), "code_challenge_method": "S256"}
    if not client_id:
        q["agent_name_hint"] = AGENT_NAME
    url = issuer() + "/api/accounts/authorize?" + urllib.parse.urlencode(q)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        say("Opening your browser to sign in with ChatGPT. If it does not open, open this address yourself:\n  " + url)
        if open_browser:
            try:
                webbrowser.open(url)
            except Exception:                          # noqa: BLE001 -- the address above is enough
                pass
        if not srv.done.wait(LOGIN_WAIT):
            return "no answer from the browser within %d seconds; run login again" % LOGIN_WAIT
    finally:
        srv.shutdown()
        srv.server_close()
    p = srv.params
    if p.get("error"):
        return "the sign-in was refused (%s)" % (_plain(p.get("error"), 60) or "no reason given")
    if not secrets.compare_digest(str(p.get("state", "")), state):
        return "the sign-in answer did not match this request (state); nothing was stored"
    if not p.get("code"):
        return "the sign-in answer had no code"
    issued = p.get("client_id") or client_id
    if not issued:
        return ("OpenAI did not issue a client id for this tool. This path may not be open to your account yet (the program is a "
                "preview); nothing was stored")
    st, body = post_form(issuer() + "/api/accounts/oauth/token",
                         {"grant_type": "authorization_code", "client_id": issued, "code": p["code"], "code_verifier": verifier,
                          "redirect_uri": redirect, "resource": api()})
    d = _json(body)
    if st != 200 or not _tok(d.get("access_token")) or not _tok(d.get("refresh_token")):
        return "OpenAI refused the code exchange (%s); nothing was stored" % oauth_reason(st, d)
    now = int(time.time())
    why = save({"client_id": issued, "ext_agent_host_id": host_id, "access_token": d["access_token"], "refresh_token": d["refresh_token"],
                "expires_at": now + _lifetime(d.get("expires_in")), "scope": str(d.get("scope") or SCOPE), "obtained_at": now})
    if why:
        return why
    granted = DIRECT_SCOPE in str(d.get("scope") or SCOPE).split()
    say("signed in. Plan usage: %s." % ("granted" if granted else "NOT granted for this account (it needs the scope %s)" % DIRECT_SCOPE))
    return None


# -- keep the access token fresh (one refresher at a time: the refresh token rotates) ---------------------------------
def _stale(st):
    return not stat.S_ISREG(st.st_mode) or time.time() - st.st_mtime > LOCK_STALE


def _take_over(path):
    """Unlink refresh.lock when it is stale (a link is removed, never followed; a folder cannot be unlinked
    and so is never taken over). Between the look and the unlink another process may have taken the stale lock over and made a fresh
    one, which this then removes: a small race. Never raises."""
    try:
        if _stale(os.lstat(path)):
            os.unlink(path)
    except OSError:
        pass


def _lock():
    """-> a release function, or None when refresh.lock could not be taken within LOCK_WAIT seconds. The protocol: create
    the file exclusively (never through a symlink), write our pid, delete it when done; a lock older than LOCK_STALE seconds, or one that is not a plain file, is unlinked (_take_over). Every pass checks the deadline and sleeps."""
    try:
        path = os.path.join(_private_dir(), "refresh.lock")
    except OSError:
        return None
    end = time.time() + LOCK_WAIT
    while True:
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | NOFOLLOW | getattr(os, "O_BINARY", 0), 0o600)
        except FileExistsError:
            _take_over(path)
        except OSError:
            return None
        else:
            pid = str(os.getpid()).encode("ascii")
            try:
                os.write(fd, pid)
                mine = os.fstat(fd)
            finally:
                os.close(fd)

            def release():
                """Delete refresh.lock only while it is still the file we made and names our pid."""
                try:
                    st = os.lstat(path)
                    if (st.st_dev, st.st_ino) == (mine.st_dev, mine.st_ino) and _read_private(path, 64) == pid:
                        os.unlink(path)
                except OSError:
                    pass
            return release
        if time.time() > end:
            return None
        time.sleep(0.1)


def _known_code(d):
    """The error code of a token-endpoint answer when it is on KNOWN_CODES, "other" for any other code, None for none."""
    e = d.get("error")
    c = e if isinstance(e, str) else (e.get("code") if isinstance(e, dict) else None)
    if c is None or c == "":
        return None
    return c if isinstance(c, str) and c in KNOWN_CODES else "other"


def _log_path():
    return os.path.join(_dir(), LOG_NAME)


def _read_log(path):
    """The parsed lines of one log file ([] when absent, a link, not a regular file of this user, or unreadable); junk lines are
    skipped. Never waits (a FIFO is refused, not read)."""
    try:
        raw = _read_private(path, LOG_CAP * 2)
    except OSError:
        return []
    out = []
    for line in raw.decode("utf-8", "replace").splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict):
            out.append(d)
    return out


def _log_lines():
    return _read_log(_log_path() + ".1") + _read_log(_log_path())


def _epoch(stamp):
    try:
        return calendar.timegm(time.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ"))
    except (TypeError, ValueError, OverflowError):
        return None


def _open_log(path):
    """An append descriptor on the log when it is a regular file of this user, else None. O_NONBLOCK: a FIFO never makes it wait."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | NOFOLLOW | NONBLOCK | getattr(os, "O_BINARY", 0), 0o600)
    st = os.fstat(fd)
    if stat.S_ISREG(st.st_mode) and _uid_ok(st):
        return fd, st
    os.close(fd)
    return None, None


def _log_refresh(rec, trigger, outcome, status, code):
    """Append one line to the refresh log. Never raises, never waits and never stops a refresh: a log that cannot be written is
    skipped. Rotation keeps one old file; when the old name cannot be replaced (e.g. a folder), the log starts over instead."""
    try:
        path = os.path.join(_private_dir(), LOG_NAME)
        now = int(time.time())
        oks = [_epoch(x.get("time")) for x in _log_lines() if x.get("outcome") == "ok"]
        signin = rec.get("obtained_at")
        last = max([t for t in oks if t is not None] + [int(signin) if isinstance(signin, int) and not isinstance(signin, bool) else 0])
        line = json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)), "trigger": trigger,
                           "outcome": outcome if outcome in OUTCOMES else "error",
                           "status": int(status), "code": code if code in KNOWN_CODES or code == "other" else None,
                           "since_last_ok": (now - last) if last else None, "pid": os.getpid()}, separators=(",", ":"))
        fd, st = _open_log(path)
        if fd is None:
            return                                             # refused: not a regular file of this user
        try:
            if st.st_size >= LOG_CAP:
                try:
                    os.replace(path, path + ".1")
                except OSError:
                    os.ftruncate(fd, 0)
                else:
                    os.close(fd)
                    fd, st = _open_log(path)
                    if fd is None:
                        return
            if hasattr(os, "fchmod"):                          # not on Windows
                os.fchmod(fd, 0o600)
            os.write(fd, (line + "\n").encode("ascii"))
        finally:
            if fd is not None:
                os.close(fd)
    except (OSError, ValueError, TypeError, OverflowError):
        pass


def _same_refresh_token(rec, token):
    cur = _tok(rec.get("refresh_token")) if isinstance(rec, dict) else None
    return cur is not None and secrets.compare_digest(cur, token)          # both printable ASCII (_tok)


def _refresh(min_left, trigger):
    """-> (access_token, why, kind). The one refresh path: refreshes when the access token ends within `min_left` seconds, under the
    lock, and logs the attempt. kind: "not needed" | "refreshed" | "unsaved" (the new access token, for this call only: the store failed
    after the answer, see why) | "not signed in" | "busy" | "unreachable" | "abandoned" | "dead" (OpenAI says the pair is dead; it is
    cleared when the store takes the write) | "changed" (a dead answer, but another refresher stored a new pair meanwhile) | "later" (429 or 5xx) | "refused" (any
    other non-200) | "error". The lock is held at most
    HOLD_MAX seconds: every store call runs on what is left of it, and the request gets all of it but POST_CALLS store calls."""
    rec, readable = _load()
    if not readable:
        return None, _unreadable() + "; nothing was refreshed", "error"
    if not rec or not _tok(rec.get("access_token")):
        return None, NOT_SIGNED_IN, "not signed in"
    if _expires(rec) - time.time() > min_left:
        return rec["access_token"], None, "not needed"
    try:
        _private_dir()
    except OSError:
        return None, DIR_REFUSED, "error"
    release = _lock()
    if release is None:
        return None, "another process held the ChatGPT refresh lock for %d seconds" % LOCK_WAIT, "busy"
    end = time.monotonic() + HOLD_MAX

    def left(reserve=0):
        return max(0.0, end - time.monotonic() - reserve)
    try:
        why = save({}, min(STORE_MAX, left()), PROBE)          # preflight: the store must take a write before the token is spent;
        if why:                                                # token-free, so it never writes over a pair another refresher stored
            return None, "the token store would not take a write to its preflight record (preflight.json or Keychain item gt-chatgpt/preflight) (%s); nothing was sent and the sign-in is unchanged" % why, "error"
        rec, readable = _load(min(STORE_MAX, left()))          # the last read before the request: another may have refreshed
        if not readable:
            return None, _unreadable() + "; nothing was refreshed", "error"
        if not rec or not _tok(rec.get("access_token")) or not _tok(rec.get("refresh_token")):
            return None, NOT_SIGNED_IN, "not signed in"
        if _expires(rec) - time.time() > min_left:
            return rec["access_token"], None, "not needed"
        sent = rec["refresh_token"]
        budget = left(POST_CALLS * STORE_MAX)                  # all that is left of the hold, but the time to store the answer
        if budget < 1:                                         # never start a request whose answer could not be waited for
            return None, "the token store was too slow to leave time for a refresh under the lock; nothing was sent", "error"
        got = _bounded(lambda: post_form(issuer() + "/api/accounts/oauth/token",
                                         {"grant_type": "refresh_token", "client_id": rec.get("client_id", ""), "refresh_token": sent,
                                          "resource": api()}, timeout=budget + 1), budget)   # the join, not the socket, cuts it off
        if got is None:
            _log_refresh(rec, trigger, "abandoned", 0, None)
            return None, ("no answer to the refresh within %d s, so it was abandoned; the refresh token may have been rotated without "
                          "the answer reaching gt: if the next refresh is refused, sign in again" % budget), "abandoned"
        st, body = got
        d = _json(body)
        code = _known_code(d)
        if st == 0:
            _log_refresh(rec, trigger, "error", 0, None)
            return None, "OpenAI could not be reached to refresh the sign-in", "unreachable"
        if st != 200:
            _log_refresh(rec, trigger, "refused", st, code)
            said = "status %d%s" % (st, (", " + code) if code else "")
            if code in DEAD_CODES:
                cur, readable = _load(min(STORE_MAX, left(STORE_MAX)))
                if not (readable and _same_refresh_token(cur, sent)):
                    return (None, "OpenAI refused the ChatGPT sign-in refresh (%s), but the stored sign-in changed meanwhile (another "
                            "refresher); it was left as it is" % said, "changed")
                rec2 = dict(cur)
                rec2.pop("access_token", None)
                rec2.pop("refresh_token", None)
                save(rec2, min(STORE_MAX, left()))             # keep the client id and host id: sign in again with them
                return None, "the sign-in expired or was revoked (%s): run gt_chatgpt_login.py login again" % said, "dead"
            return (None, "OpenAI refused the ChatGPT sign-in refresh (%s); see the refresh log (gt_chatgpt_login.py status)" % said,
                    "later" if st == 429 or st >= 500 else "refused")
        at, rt = _tok(d.get("access_token")), _tok(d.get("refresh_token"))
        if not at:
            _log_refresh(rec, trigger, "error", st, code)
            why = "OpenAI answered the refresh without a usable access token"
            if rt and rt != sent:                              # rotated: the token sent is spent, so the new one must be kept
                bad = save(dict(rec, refresh_token=rt), min(STORE_MAX, left()))
                why += ("; the new refresh token it sent was stored" if not bad else
                        "; the new refresh token it sent could not be stored (%s): sign in again" % bad)
            return None, why, "error"
        new = dict(rec, access_token=at, refresh_token=rt or sent, expires_at=int(time.time()) + _lifetime(d.get("expires_in")))
        if _plain(d.get("scope"), 1000):
            new["scope"] = _plain(d["scope"], 1000)
        why = save(new, min(STORE_MAX, left()))
        if why:                                                # it took the preflight write seconds ago: use the answer once
            _log_refresh(rec, trigger, "error", st, None)
            return at, ("the refreshed ChatGPT sign-in could not be stored (%s): the new access token serves this call only and the "
                        "stored refresh token may be spent: if the next refresh is refused, sign in again" % why), "unsaved"
        _log_refresh(rec, trigger, "ok", st, None)
        return at, None, "refreshed"
    finally:
        release()


def fresh_token():
    """-> (access_token, why): the token, or None and why. Refreshes when it ends within 120 seconds. Both are set when the refreshed
    pair could not be stored: the token serves this call, why says the rest."""
    tok, why, _ = _refresh(USE_LEFT, "use")
    return tok, why


def keepalive_refresh():
    """-> (access_token, why, kind): the same path, refreshing when the access token ends within 40 minutes."""
    return _refresh(KEEPALIVE_LEFT, "keepalive")


def keepalive():
    """One line; exit 0 unless the refresh was refused, abandoned, not stored or failed (see _refresh)."""
    tok, why, kind = keepalive_refresh()
    rec = load() or {}
    left = int(_expires(rec) - time.time()) // 60
    if kind == "refreshed":
        say("refreshed: the access token now ends in %d min" % left)
    elif kind == "not needed":
        say("not needed: the access token ends in %d min" % left)
    elif kind == "not signed in":
        say("not signed in")
    elif kind in ("refused", "dead", "changed", "later"):
        say("refused: " + why, err=True)
        return 1
    elif kind in ("unreachable", "busy"):
        say("not refreshed: %s; the next run tries again" % why)
    else:
        say("failed: " + why, err=True)
        return 1
    return 0


def _age(sec):
    sec = max(0, int(sec))
    if sec < 60:
        return "%d s" % sec
    if sec < 3600:
        return "%d min" % (sec // 60)
    return "%d h %d min" % (sec // 3600, (sec % 3600) // 60)


def last_refresh_line():
    """The status line for the last refresh this tool logged (the translator's included: it refreshes through `token`)."""
    lines = _log_lines()
    if not lines:
        return "last refresh: none logged (%s)" % _log_path()
    x = lines[-1]
    t = _epoch(x.get("time"))
    code = x.get("code") if x.get("code") in KNOWN_CODES or x.get("code") == "other" else None
    return "last refresh: %s, status %s%s, by %s, %s ago (log: %s)" % (
        x.get("outcome") if x.get("outcome") in OUTCOMES else "?",
        x.get("status") if isinstance(x.get("status"), int) else "?", (" (" + code + ")") if code else "",
        x.get("trigger") if x.get("trigger") in ("use", "keepalive") else "?",
        _age(time.time() - t) if t is not None else "?", _log_path())


def api_get(path, token):
    req = urllib.request.Request(api() + path, headers={"Authorization": "Bearer " + token})
    return _open(req, 60)


def explain(status, d):
    """A plain sentence for what the API said, from its documented codes."""
    e = d.get("error") if isinstance(d.get("error"), dict) else {}
    code = _plain(e.get("code"), 80) or _plain(d.get("code"), 80)
    table = {"subscription_sharing_user_not_eligible": "this ChatGPT account is not eligible for plan usage in other apps; stopping (not retrying)",
             "subscription_sharing_usage_limit_exceeded": "your plan's usage limit is used up (see chatgpt.com/settings/usage); try later",
             "subscription_sharing_usage_unavailable": "plan usage is unavailable right now; try again shortly",
             "subscription_sharing_unsupported_capability": "this request used a feature plan usage does not support (%s)" % (_plain(e.get("param"), 60) or "see the request"),
             "subscription_sharing_route_not_supported": "this endpoint or method is not allowed with plan usage",
             "subscription_sharing_invalid_user": "the sign-in is no longer valid: run login again"}
    if code in table:
        return table[code]
    return {401: "the sign-in was not accepted (run login again)", 403: "not allowed (policy or region)", 503: "OpenAI's plan routing is unavailable; back off and retry"}.get(status, "status %d%s" % (status, (", " + code) if code else ""))


def list_models(token):
    st, body = api_get("/models", token)
    d = _json(body)
    if st != 200:
        return None, explain(st, d)
    rows = d.get("models") if isinstance(d.get("models"), list) else (d.get("data") if isinstance(d.get("data"), list) else [])
    out = []
    for m in rows:
        if isinstance(m, dict) and m.get("visibility", "list") == "list":
            slug = m.get("slug") or m.get("id")
            if isinstance(slug, str) and re.match(r"^[\x21-\x7e]{1,128}$", slug):
                out.append((slug, _plain(m.get("display_name"), 60)))
    return sorted(out), None


def tiny_request(token, model, meta=None):
    """-> (reply, None) or (None, why). meta (a dict), when given, is filled with counts only for the account ledger:
    status (0 when unreachable), code (on KNOWN_CODES, "other" or None), input_tokens and output_tokens (the completed
    response's own usage, when it has one)."""
    meta = {} if meta is None else meta
    meta.update(status=0, code=None, input_tokens=None, output_tokens=None)
    body = json.dumps({"model": model, "input": [{"role": "user", "content": [{"type": "input_text", "text": "Reply with the single word: ok"}]}],
                       "instructions": "You are a connectivity check.", "store": False, "stream": True}).encode()
    req = urllib.request.Request(api() + "/responses", data=body, method="POST",
                                 headers={"Authorization": "Bearer " + token, "Content-Type": "application/json", "Accept": "text/event-stream"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            text, completed, failed = [], False, ""
            for raw in r:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                try:
                    ev = json.loads(line[5:].strip())
                except ValueError:
                    continue
                t = ev.get("type")
                if t == "response.output_text.delta" and isinstance(ev.get("delta"), str):
                    text.append(ev["delta"])
                elif t == "response.completed":
                    completed = True
                    u = (ev.get("response") or {}).get("usage") if isinstance(ev.get("response"), dict) else None
                    for k in ("input_tokens", "output_tokens"):
                        v = u.get(k) if isinstance(u, dict) else None
                        meta[k] = v if isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 10 ** 9 else None
                elif t == "response.failed":
                    failed = _plain(((ev.get("response") or {}).get("error") or {}).get("code"), 80) or "failed"
            meta["status"] = 200
            if failed:
                meta["code"] = failed if failed in KNOWN_CODES else "other"
                return None, explain(200, {"error": {"code": failed}})
            return ("".join(text)[:200], None) if completed else (None, "the stream ended without a completed response")
    except urllib.error.HTTPError as e:
        d = _json(e.read())
        meta.update(status=e.code, code=_known_code(d))
        return None, explain(e.code, d)
    except (urllib.error.URLError, OSError, ValueError):
        return None, "OpenAI could not be reached"


def probe():
    """`probe` as data, for `probe` here and gt_accounts.py: -> {"ok", "why", "warning", "models", "model", "reply",
    "status", "code", "input_tokens", "output_tokens"}. model is None when no request was made. Never a token."""
    out = {"ok": False, "why": None, "warning": None, "models": None, "model": None, "reply": None}
    meta = {"status": 0, "code": None, "input_tokens": None, "output_tokens": None}
    tok, why = fresh_token()
    if not tok:
        return dict(out, why=why, **meta)
    out["warning"] = why
    models, why = list_models(tok)
    if models is None:
        return dict(out, why=why, **meta)
    out["models"] = models
    if not models:
        return dict(out, why="the plan lists no model to try", **meta)
    out["model"] = models[0][0]
    reply, why = tiny_request(tok, models[0][0], meta)
    return dict(out, ok=reply is not None, reply=reply, why=None if reply is not None else why, **meta)


def status():
    rec, readable = _load()
    if not readable:                                           # never "not signed in": a login over it would register anew
        say("failed: " + _unreadable(), err=True)
        say(last_refresh_line())
        return 1
    if not rec or not rec.get("access_token"):
        say("not signed in")
        say(last_refresh_line())
        return 1
    left = int(_expires(rec) - time.time())
    say("signed in; the access token %s; plan usage scope: %s" % (
        ("ends in %d min" % (left // 60)) if left > 0 else "has ended (it refreshes on use)",
        "granted" if DIRECT_SCOPE in str(rec.get("scope", "")).split() else "NOT granted"))
    say(last_refresh_line())
    return 0


def logout():
    rec, readable = _load()
    if not readable:                                           # removing what cannot be read would leave its token live at OpenAI
        say("failed: " + _unreadable() + "; nothing was revoked or removed", err=True)
        return 1
    if rec and rec.get("refresh_token"):
        st, body = _open(urllib.request.Request(issuer() + "/.well-known/openid-configuration"), 30)
        ep = _json(body).get("revocation_endpoint") if st == 200 else None
        if isinstance(ep, str) and ep.startswith(("https://", "http://127.0.0.1")):
            st2, _ = post_form(ep, {"token": rec["refresh_token"], "token_type_hint": "refresh_token", "client_id": rec.get("client_id", "")})
            say("revoked at OpenAI" if st2 == 200 else "could not revoke at OpenAI (status %d); removing the stored tokens anyway" % st2)
        else:
            say("OpenAI's revocation address could not be read; removing the stored tokens anyway")
    forget()
    say("signed out; the stored tokens are removed")
    return 0


TOKEN_EXIT = {"not signed in": 3, "dead": 3, "busy": 4, "unreachable": 4, "abandoned": 4, "changed": 4, "later": 4}


def token_to_fd(args):
    """`token --fd N`: the access token fresh_token() would give, written to descriptor N (3 or more, a pipe or a socket this process inherited) and
    nowhere else, for the translator (proxy.js) and LOTR (`signin:chatgpt`); why goes to stderr as `failed: ...` or `warning: ...`
    (exit 0, the token still handed over). Exit of a failure: 3 = sign in again (not signed in, or OpenAI says the pair is dead); 4 =
    try again later (lock busy, OpenAI unreachable, 429 or 5xx, refresh abandoned, sign-in changed meanwhile); 1 = anything else. Never the refresh token, never stdout: a run by hand at a terminal or in a transcript shows no
    token. The descriptor is checked before any refresh (a pipe or socket, not a copy of stdout or stderr), so a bad call never
    spends the refresh token. SIGINT and SIGHUP are ignored from then on: a Ctrl-C on the terminal of the translator's session
    reaches this process too, and must not abandon a refresh the server may already have rotated."""
    if len(args) != 2 or args[0] != "--fd" or not re.match(r"\A[1-9][0-9]{0,6}\Z", args[1]) or int(args[1]) < 3:
        say("usage: gt_chatgpt_login.py token --fd N (N: 3 or more, a pipe this process inherited)", err=True)
        return 2
    fd = int(args[1])
    try:
        st = os.fstat(fd)
    except OSError:
        say("refused: descriptor %d is not open" % fd, err=True)
        return 2
    if not (stat.S_ISFIFO(st.st_mode) or stat.S_ISSOCK(st.st_mode)):
        say("refused: descriptor %d is not a pipe" % fd, err=True)
        return 2
    for std in (1, 2):                                         # N as a copy of stdout or stderr (N>&1) would print the token
        try:
            o = os.fstat(std)
        except OSError:
            continue
        if (o.st_dev, o.st_ino) == (st.st_dev, st.st_ino):
            say("refused: descriptor %d is a copy of stdout or stderr" % fd, err=True)
            return 2
    for sig in (signal.SIGINT, getattr(signal, "SIGHUP", None)):  # a Ctrl-C or hang-up on the caller's terminal must not abandon
        if sig is not None:                                    # a refresh whose rotated answer is on its way (SIGTERM still ends it)
            signal.signal(sig, signal.SIG_IGN)
    try:
        tok, why, kind = _refresh(USE_LEFT, "use")
        if not tok:
            say("failed: " + why, err=True)
            return TOKEN_EXIT.get(kind, 1)
        if why:
            say("warning: " + why, err=True)
        view = memoryview((tok + "\n").encode("ascii"))
        try:
            while view:
                view = view[os.write(fd, view):]
        except OSError:
            say("failed: the access token could not be handed over (the pipe closed)", err=True)
            return 1
        return 0
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def main(argv=None):
    a = list(sys.argv[1:] if argv is None else argv)
    if not a or a[0] in ("-h", "--help", "help"):
        say(__doc__)
        return 0 if a else 2
    cmd = a[0]
    if sys.platform == "win32":
        say("refused: ChatGPT plan sign-in is not available on Windows in this release", err=True)
        return 1
    if cmd == "login":
        why = login()
    elif cmd == "status":
        return status()
    elif cmd == "logout":
        return logout()
    elif cmd == "keepalive":
        return keepalive()
    elif cmd == "token":
        return token_to_fd(a[1:])
    elif cmd == "models":
        tok, why = fresh_token()
        if tok:
            if why:
                say("warning: " + why, err=True)
            models, why = list_models(tok)
            if models is not None:
                say("%d model(s) for your plan: %s" % (len(models), ", ".join(s + (" (" + n + ")" if n else "") for s, n in models[:60])))
    elif cmd == "probe":
        p = probe()
        if p["warning"]:
            say("warning: " + p["warning"], err=True)
        if p["models"] is not None:
            say("%d model(s) for your plan: %s" % (len(p["models"]), ", ".join(s + (" (" + n + ")" if n else "") for s, n in p["models"][:60])))
        if p["ok"]:
            say("probe OK: %s answered %r through your ChatGPT plan" % (p["model"], p["reply"].strip()))
        why = p["why"]
    else:
        say("usage: gt_chatgpt_login.py login|status|keepalive|models|probe|logout|token --fd N", err=True)
        return 2
    if why:
        say("failed: " + why, err=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
