"""Resolve a secret *reference* to its value, without ever letting the value escape.

The registry never holds a credential, only a ref such as `keychain:gt-lotr/github` or
`file:/Users/me/.secrets/jira`. This module is the one place a ref turns into a value, so it
is also the one place that could leak one. The rule it keeps: every error, every repr and
every description names the REF, never what it resolves to. Values are returned to the
caller and nowhere else -- not printed, not logged, not put in argv.

Schemes:
  file:/abs/path            file must be mode & 0o077 == 0 (owner-only), else secret_perms
  file:/abs/path#field      the same file read as JSON; the value is that top-level field
                            (0.2.0: an MCP client's own token file, e.g. #access_token)
  store:<name>              file: under the store dir ($LOTR_STORE_DIR or ~/.secrets)
  keychain:<service>/<acct> macOS `security find-generic-password -s S -a A -w`
  env:<NAME>                only when LOTR_ALLOW_ENV_SECRETS=1 (tests); refused otherwise
  signin:chatgpt            the ChatGPT-plan access token, from gt's own `gt_chatgpt_login.py token`
                            over an inherited pipe; bound in code to api.openai.com; never cached
                            (callers at the same moment share one helper run). L1, like keychain:

Brokered schemes (0.3.0), resolved BY gt core's unlock authority, never here:
  sealed:<name>  sops:<..>  op:<..>  bw:<..>  vault:<..>  wincred:<..>
  LOTR sends {ref, subject} to the authority's `secret` method (lotrlib.unlock). The authority
  requires a grant for gt:secrets, resolves the ref through gt_unlock_brokers / the sealed store
  and audits the resolve with the grant id. INVARIANT: lotr never reads these stores itself, so
  there is no path to a brokered value that skips the grant; when gt's client cannot be loaded
  the ref is refused (unlock_unavailable), never read some other way.

Assurance levels (ADR-3 / ADR-5 as amended for 0.3.0): keychain: refs are L1 -- items created by
/usr/bin/security trust `security` itself, so any same-user process can read them -- and so are
file:/store: refs (mode-600 files any same-user process can read). describe() labels keychain:
and brokered refs; `lotr status` labels every ref (LOCAL_LEVEL for the 0.2.0 schemes).

On native Windows there are no mode bits: file:/store: refs are not checked for 600 there
(st_mode cannot express an ACL); the store directory under the user's profile is what keeps
other users out. Same-user processes can read them -- L1, as everywhere.

Host binding (gt 0.23.0, F-lotr-credential-binding): registry.json says which host a connection
talks to, and anyone who can write it could point an existing ref at a host the owner never chose.
A secret written by the person-gated `lotr secret bind REF --host H` carries its allowed hosts IN
the stored value, as an envelope `lotr-hosts-v1|h1,h2|<value>`. resolve() turns an envelope into a
BoundSecret, which is NOT a str: no consumer can put it on the wire by accident (`"Bearer " + b`
raises TypeError). The value comes out only through for_host(v, host), which refuses a host not in
the list (secret_host_not_bound), and through no other function; plain() refuses every bound value
(the OAuth paths and anything with no host to check). A `#field` pick on a bound value is refused.
A plain (unbound, legacy) value resolves as before and is labelled unbound by `lotr status`: it can
still be redirected by anyone who can write the registry.

The module is named `secrets`, shadowing the stdlib module of that name *inside the lotr
package only* (relative imports); callers wanting stdlib `secrets` import it absolutely.
"""
import os
import re
import selectors
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

from .errors import GatewayError

# The macOS keychain CLI. Module-level so tests can point it at a fake script instead of
# the real keychain; production never changes it.
SECURITY_BIN = "/usr/bin/security"
KEYCHAIN_TIMEOUT_S = 10

# Store names are a single path segment: no traversal out of the store directory.
_STORE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\Z")
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\Z")
LOCAL_SCHEMES = ("file", "store", "keychain", "env")
BROKERED = ("sealed", "sops", "op", "bw", "vault", "wincred")
SIGNIN = "signin"
SCHEMES = LOCAL_SCHEMES + (SIGNIN,) + BROKERED
LOCAL_LEVEL = {"keychain": "L1", "file": "L1", "store": "L1", "env": "test-only", SIGNIN: "L1"}

# signin: -- a person's sign-in that gt core keeps and refreshes. The name is closed, and the host the
# value may go to is HERE, never in registry.json.
SIGNIN_NAME = "chatgpt"
SIGNIN_HOSTS = ("api.openai.com",)
SIGNIN_HELPER = (".claude", "golden-thread", "hooks", "gt_chatgpt_login.py")   # under HOME; no variable moves it
SIGNIN_TIMEOUT_S = 150                    # the helper may wait for its lock (30 s) and then hold it (45 s): never kill sooner
SIGNIN_STATUS_TIMEOUT_S = 30
SIGNIN_MAX = 8192
_SIGNIN_VALUE = re.compile(rb"[!-~]{1,%d}" % SIGNIN_MAX)
_SIGNIN_ENV = re.compile(r"HOME|PATH|USER|LOGNAME|LANG|LC_[A-Z_]+|TMPDIR|TZ")


# --------------------------------------------------------------------------- host binding

HOSTS_PREFIX = "lotr-hosts-v1|"
MAX_BOUND_HOSTS = 16
_HOST_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_HOST_RX = re.compile(r"^(?:%s)(?:\.%s)*\Z|^[0-9a-f:.]+\Z" % (_HOST_LABEL, _HOST_LABEL))


def norm_host(host):
    """A bound host: a lowercase DNS name or an IP literal, no port, no wildcard. -> str or raises."""
    h = str(host or "").strip().lower().rstrip(".")
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]
    if not h or len(h) > 253 or not _HOST_RX.match(h):
        raise GatewayError("secret_host_invalid", "a bound host is a plain host name or IP address "
                           "(no scheme, port, path or wildcard)")
    return h


class BoundSecret:
    """A secret value that may go only to `hosts`. Deliberately not a str and with no __add__ /
    __str__ that yields the value: the value leaves only through for_host()."""
    __slots__ = ("hosts", "ref", "_value")

    def __init__(self, hosts, value, ref=None):
        self.hosts = tuple(hosts)
        self.ref = ref
        self._value = value

    def __repr__(self):
        return "<bound secret %s for %s>" % (self.ref or "?", ", ".join(self.hosts))

    __str__ = __repr__

    def __reduce__(self):                       # never pickled / copied out with its value
        raise TypeError("a bound secret cannot be serialised")


def wrap_hosts(hosts, value):
    """The stored form of `value` bound to `hosts` (validated, de-duplicated, order kept)."""
    if not isinstance(value, str) or not value:
        raise GatewayError("secret_missing", "nothing to bind: the secret is empty")
    if value.startswith(HOSTS_PREFIX):
        raise GatewayError("secret_bound", "the value is already a bound envelope")
    out = []
    for h in hosts or []:
        h = norm_host(h)
        if h not in out:
            out.append(h)
    if not out:
        raise GatewayError("secret_host_invalid", "bind needs at least one --host")
    if len(out) > MAX_BOUND_HOSTS:
        raise GatewayError("secret_host_invalid", f"at most {MAX_BOUND_HOSTS} hosts per secret")
    return HOSTS_PREFIX + ",".join(out) + "|" + value


def _parse_bound(ref, raw):
    """raw -> BoundSecret when it is an envelope, else raw unchanged. A malformed envelope is
    refused (never treated as a plain value, which would put the envelope on the wire)."""
    if not (isinstance(raw, str) and raw.startswith(HOSTS_PREFIX)):
        return raw
    hosts_s, sep, value = raw[len(HOSTS_PREFIX):].partition("|")
    try:
        hosts = [norm_host(h) for h in hosts_s.split(",")] if hosts_s else []
    except GatewayError:
        hosts = []
    if not sep or not value or not hosts:
        raise GatewayError("secret_unreadable", f"secret {ref}: its host binding is malformed; "
                           "it is not used", hints=["bind it again: lotr secret bind REF --host H"])
    return BoundSecret(hosts, value, ref)


def for_host(value, host, *, ref=None, conn_id=None):
    """The str to send to `host`. A plain str passes (unbound legacy). A bound value passes only
    when `host` is one of its hosts; with host None (a consumer with no host: stdio, OAuth) it is
    refused. An envelope still in str form (a resolver that did not parse) is parsed first."""
    if isinstance(value, str) and value.startswith(HOSTS_PREFIX):
        value = _parse_bound(ref, value)
    if not isinstance(value, BoundSecret):
        return value
    who = conn_id or "the connection"
    name = ref or value.ref or "the secret"
    if host is None:
        raise GatewayError("secret_host_not_bound",
                           f"{who}: {name} is bound to {', '.join(value.hosts)} and this use has no "
                           "host to check, so it is not used",
                           hints=["a bound secret is for http and MCP connections to its own hosts"])
    try:
        h = norm_host(host)
    except GatewayError:
        h = None
    if h not in value.hosts:
        raise GatewayError("secret_host_not_bound",
                           f"{who}: {name} is bound to {', '.join(value.hosts)}, not "
                           f"{str(host)[:80]}; nothing was sent",
                           hints=["if that host is really yours, a person binds it: "
                                  f"lotr secret bind {name} --host {str(host)[:80]} (plus the "
                                  "hosts it already has)"])
    return value._value


def plain(value, ref=None, conn_id=None):
    """A value for a use with no host to check: refuses every bound value."""
    return for_host(value, None, ref=ref, conn_id=conn_id)


def bound_hosts(ref, *, store_dir=None):
    """The hosts `ref` is bound to, [] when it is a plain (unbound) value, None when unknown
    (brokered refs are never resolved for a status line; unreadable refs). The value is read and
    dropped here; only the host list leaves."""
    try:
        scheme, _t = _split(ref)
    except GatewayError:
        return None
    if scheme == SIGNIN:
        return list(SIGNIN_HOSTS)             # known from the code: no token is asked for to say so
    if scheme in BROKERED:
        return None
    try:
        v = resolve(ref, store_dir=store_dir)
    except GatewayError:
        return None
    hosts = list(v.hosts) if isinstance(v, BoundSecret) else []
    v = None
    return hosts


def not_bindable(host):
    """-> None when `host` (already norm_host'ed) may carry a binding, else the reason. A binding names
    a host, not a port (gt 0.23.0 review L1), so `lotr secret bind` refuses a loopback name or an IP
    address: every service on this machine, or at that address, would share it, and a registry edit
    that changes only the port would still be inside it."""
    h = str(host or "")
    if h == "localhost" or h.endswith(".localhost"):
        return "%s is a loopback name" % h
    if ":" in h or re.fullmatch(r"(?:0x[0-9a-f]+|[0-9]+)(?:\.(?:0x[0-9a-f]+|[0-9]+))*", h):
        return "%s is an IP address" % h          # also the 127.1 / 0x7f000001 / 2130706433 spellings
    return None


# --------------------------------------------------------------------------- the ref grammar

# gt 0.23.0 review M1: a ref is shown to the person in the gate text, so it must be plain printable
# text. Every ref is FULLY matched against one grammar per scheme (registry, templates and resolve all
# use ref_problem), and anything else is refused, never escaped: no control character, no escape code,
# nothing outside printable ASCII, and a file: ref names a normalised absolute path (no `.`, `..` or
# empty segment), so a path cannot walk back out of a directory whose NAME is escape codes.
# Attack round 2 (L1, L2): every pattern is matched with fullmatch (`$` let a trailing newline through),
# no ref holds whitespace of any kind, and a keychain: service and account are plain words.
REF_MAX = 1024
_REF_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,254}")           # store:, sealed:
_REF_FIELD = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]*")
_REF_TEXT = re.compile(r"[!-~]+")                                      # printable ASCII, no whitespace
_KEYCHAIN_PART = re.compile(r"[A-Za-z0-9._@-]+")                       # keychain: service and account
_WIN_DRIVE = re.compile(r"^[A-Za-z]:[\\/]")


def file_path_ok(path):
    """Is `path` a normalised absolute path in printable ASCII (no `.`, `..` or empty segment, no `#`)?
    POSIX `/a/b` or Windows `C:\\a\\b`; whether it is absolute on THIS platform is checked at resolve."""
    p = str(path or "")
    if not _REF_TEXT.fullmatch(p) or "#" in p:
        return False
    if p.startswith("/"):
        segs = p[1:].split("/")
    elif _WIN_DRIVE.match(p):
        segs = re.split(r"[\\/]", p[3:])
    else:
        return False
    return all(s and s not in (".", "..") for s in segs)


def ref_problem(ref):
    """-> None when `ref` is a well-formed secret reference, else a reason that never quotes it (a
    non-ref may BE a pasted secret)."""
    if not isinstance(ref, str) or ":" not in ref:
        return ("secret ref must look like scheme:target "
                "(file:, store:, keychain:, env:, signin:, or a brokered scheme)")
    scheme, target = ref.split(":", 1)
    if scheme not in SCHEMES:
        return f"unknown secret scheme (expected one of {', '.join(SCHEMES)})"
    if not target:
        return f"secret ref {scheme}: has an empty target"
    if len(ref) > REF_MAX or not _REF_TEXT.fullmatch(target):
        return (f"a {scheme}: ref is printable ASCII text, at most {REF_MAX} characters, with no "
                "whitespace, control character or escape code")
    if scheme in ("store", "sealed"):
        ok = bool(_REF_NAME.fullmatch(target))
        why = f"a {scheme}: name is one plain word: letters, digits, . _ -"
    elif scheme == "env":
        ok = bool(_ENV_NAME.fullmatch(target))
        why = "an env: ref names a variable: letters, digits, _"
    elif scheme == "keychain":
        svc, slash, acct = target.partition("/")
        ok = bool(slash and _KEYCHAIN_PART.fullmatch(svc) and _KEYCHAIN_PART.fullmatch(acct))
        why = "a keychain: ref is keychain:<service>/<account>, each letters, digits, . _ @ -"
    elif scheme == SIGNIN:
        ok = target == SIGNIN_NAME
        why = f"the only signin: ref is signin:{SIGNIN_NAME}"
    elif scheme == "file":
        path, hsh, field = target.partition("#")
        ok = file_path_ok(path) and (not hsh or bool(_REF_FIELD.fullmatch(field)))
        why = ("a file: ref is a normalised absolute path (no . or .. or empty segment), optionally "
               "#field with a plain key")
    else:
        ok, why = True, ""                        # brokered: printable text; the broker parses it
    return None if ok else why


def _split(ref):
    """Return (scheme, target) or raise secret_ref_invalid. Never echoes more than the ref."""
    why = ref_problem(ref)
    if why:
        # A non-ref string might BE a pasted secret, so it is never quoted back.
        raise GatewayError("secret_ref_invalid", why)
    scheme, target = ref.split(":", 1)
    return scheme, target


def _store_dir(store_dir=None):
    if store_dir is not None:
        return Path(store_dir)
    env = os.environ.get("LOTR_STORE_DIR")
    return Path(env).expanduser() if env else Path.home() / ".secrets"


def _field(target):
    """`/path#field` -> ("/path", "field"); no `#` -> (target, None)."""
    if "#" in target:
        path, field = target.rsplit("#", 1)
        if not field or not _REF_FIELD.fullmatch(field):
            raise GatewayError("secret_ref_invalid", "file: ref field after # must be a plain key")
        return path, field
    return target, None


def _from_json(ref, text, field):
    import json
    try:
        data = json.loads(text)
    except ValueError:
        raise GatewayError("secret_unreadable", f"secret {ref} is not JSON")
    value = data.get(field) if isinstance(data, dict) else None
    if not isinstance(value, str) or not value:
        raise GatewayError("secret_missing", f"secret {ref}: the file has no string field "
                                             f"{field!r}")
    return value


def _file_path(scheme, target, store_dir):
    if scheme == "file":
        target, _f = _field(target)
        p = Path(target)
        if not p.is_absolute():
            raise GatewayError("secret_ref_invalid", f"file: ref must be an absolute path: {target}")
        return p
    if not _STORE_NAME.match(target):
        raise GatewayError("secret_ref_invalid",
                           f"store: name must be a single plain file name: store:{target}")
    return _store_dir(store_dir) / target


def _read_file(ref, path):
    """Read an owner-only secret file. The permission check happens on the open fd so a
    swap between stat and read cannot slip a world-readable file past it. Attack round 2 (L4): at each
    use the file itself must be a regular file, never a symbolic link (lstat first, then O_NOFOLLOW on
    the open, so a link swapped in between is refused too; O_NONBLOCK so a FIFO cannot hang the read).
    A link in a DIRECTORY above it is still followed (the store folder may be one)."""
    try:
        lst = os.lstat(str(path))
    except FileNotFoundError:
        raise GatewayError("secret_missing", f"secret {ref} not found",
                           hints=[f"create {path} with mode 600"])
    except OSError as e:
        raise GatewayError("secret_unreadable", f"secret {ref} cannot be opened ({e.strerror})")
    if stat.S_ISLNK(lst.st_mode):
        raise GatewayError("secret_unreadable", f"secret {ref} is a symbolic link; a reference must name "
                           "the file itself")
    if not stat.S_ISREG(lst.st_mode):
        raise GatewayError("secret_unreadable", f"secret {ref} is not a regular file")
    try:
        fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        raise GatewayError("secret_missing", f"secret {ref} not found",
                           hints=[f"create {path} with mode 600"])
    except OSError as e:
        raise GatewayError("secret_unreadable", f"secret {ref} cannot be opened ({e.strerror})")
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise GatewayError("secret_unreadable", f"secret {ref} is not a regular file")
        if os.name != "nt" and st.st_mode & 0o077:   # no mode bits on Windows (see top)
            raise GatewayError("secret_perms",
                               f"secret {ref} is readable by group or others "
                               f"(mode {stat.S_IMODE(st.st_mode):o})",
                               hints=[f"chmod 600 {path}"])
        with os.fdopen(fd, "r", encoding="utf-8") as f:
            fd = None
            value = f.read()
    except UnicodeDecodeError:
        raise GatewayError("secret_unreadable", f"secret {ref} is not UTF-8 text")
    finally:
        if fd is not None:
            os.close(fd)
    if value.endswith("\n"):
        value = value[:-1]
        if value.endswith("\r"):
            value = value[:-1]
    if not value:
        raise GatewayError("secret_missing", f"secret {ref} is empty")
    return value


def _keychain(ref, target):
    if "/" not in target:
        raise GatewayError("secret_ref_invalid",
                           f"keychain ref must be keychain:<service>/<account>: {ref}")
    service, account = target.split("/", 1)
    if not service or not account:
        raise GatewayError("secret_ref_invalid",
                           f"keychain ref must be keychain:<service>/<account>: {ref}")
    # argv only, no shell; stdout captured and never echoed; stderr captured and DISCARDED
    # (security(1) prints only status text there, but nothing it says is passed on).
    try:
        proc = subprocess.run([SECURITY_BIN, "find-generic-password", "-s", service,
                               "-a", account, "-w"],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=KEYCHAIN_TIMEOUT_S, check=False)
    except FileNotFoundError:
        raise GatewayError("secret_scheme_unavailable",
                           f"keychain: refs need macOS `security`; not found for {ref}")
    except subprocess.TimeoutExpired:
        # The exception's own repr carries the captured output; build our own message.
        raise GatewayError("secret_unreadable", f"keychain lookup timed out for {ref}",
                           hints=["is the keychain locked?"])
    if proc.returncode != 0:
        raise GatewayError("secret_missing", f"secret {ref} not found in the keychain",
                           hints=[f"security add-generic-password -s {service} -a {account} -w"])
    value = proc.stdout.decode("utf-8", errors="replace")
    if value.endswith("\n"):
        value = value[:-1]
    if not value:
        raise GatewayError("secret_missing", f"secret {ref} is empty in the keychain")
    return value


def _env(ref, target):
    if os.environ.get("LOTR_ALLOW_ENV_SECRETS") != "1":
        raise GatewayError("secret_scheme_refused",
                           f"env: secret refs are refused ({ref}); they exist for tests only",
                           hints=["use keychain:, store: or file:"])
    if not _ENV_NAME.match(target):
        raise GatewayError("secret_ref_invalid", f"env ref names an invalid variable: {ref}")
    value = os.environ.get(target)
    if not value:
        raise GatewayError("secret_missing", f"secret {ref} is not set")
    return value


def _signin_helper(ref):
    """-> (argv head, environment, home) for one run of gt's sign-in helper, or signin_failed."""
    home = Path.home()
    helper = home.joinpath(*SIGNIN_HELPER)
    try:
        regular = stat.S_ISREG(os.lstat(str(helper)).st_mode)
    except OSError:
        regular = False
    if not regular or os.name == "nt":
        raise _signin_error(ref, "signin_failed")
    env = {k: v for k, v in os.environ.items() if _SIGNIN_ENV.fullmatch(k)}
    env["HOME"] = str(home)
    return [sys.executable, "-I", "-S", str(helper)], env, str(home)


def _signin_error(ref, code):
    """Fixed text: it names the ref, never anything the helper said."""
    why, hint = {
        "signin_required": ("is not signed in, or the sign-in expired; nothing was sent",
                            "the owner runs: gt_chatgpt_login.py login"),
        "signin_unavailable": ("could not be had just now (busy or unreachable); nothing was sent",
                               "try again later"),
        "signin_failed": ("could not be had: a setup fault; nothing was sent",
                          "check: gt_chatgpt_login.py status"),
    }[code]
    return GatewayError(code, f"secret {ref} {why}", hints=[hint])


def _signin_run(ref):
    """One run of `gt_chatgpt_login.py token --fd N`; the value comes only from the pipe. stdin, stdout and
    stderr go nowhere."""
    argv, env, home = _signin_helper(ref)
    got, code = b"", None
    try:
        r, w = os.pipe()
        if w < 3:             # a process with closed standard descriptors: the helper takes 3 or more only
            import fcntl
            low, w = w, fcntl.fcntl(w, fcntl.F_DUPFD_CLOEXEC, 3)
            os.close(low)
    except OSError:
        raise _signin_error(ref, "signin_failed")
    try:
        try:
            proc = subprocess.Popen(argv + ["token", "--fd", str(w)], stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    pass_fds=(w,), cwd=home, env=env)    # pass_fds keeps the number w
        finally:
            os.close(w)
        deadline = time.monotonic() + SIGNIN_TIMEOUT_S
        try:
            with selectors.DefaultSelector() as sel:
                sel.register(r, selectors.EVENT_READ)
                while len(got) <= SIGNIN_MAX + 1:
                    left = deadline - time.monotonic()
                    if left <= 0 or not sel.select(left):
                        break
                    chunk = os.read(r, 4096)
                    if not chunk:
                        break
                    got += chunk
            try:
                code = proc.wait(max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                pass
        finally:
            if proc.poll() is None:          # past the deadline: end the one process started here
                proc.kill()
                proc.wait()
    except (OSError, ValueError):
        raise _signin_error(ref, "signin_failed")
    finally:
        os.close(r)
    if code in (3, 4):
        raise _signin_error(ref, "signin_required" if code == 3 else "signin_unavailable")
    if got.endswith(b"\n"):
        got = got[:-1]
    if code != 0 or not _SIGNIN_VALUE.fullmatch(got):
        raise _signin_error(ref, "signin_failed")
    return got.decode("ascii")


class _Flight:
    """One helper run in progress, shared by everyone who asked while it ran."""
    __slots__ = ("done", "value", "code")

    def __init__(self):
        self.done = threading.Event()
        self.value = None
        self.code = "signin_failed"


_FLIGHT_LOCK = threading.Lock()
_flight = None                            # the run in progress, or None. A finished run is never kept here


def _signin(ref):
    global _flight
    with _FLIGHT_LOCK:
        flight = _flight
        leader = flight is None
        if leader:
            flight = _flight = _Flight()
    if leader:
        try:
            flight.value = _signin_run(ref)
        except GatewayError as e:
            flight.code = e.code
        finally:
            with _FLIGHT_LOCK:
                _flight = None
            flight.done.set()
    else:
        flight.done.wait(SIGNIN_TIMEOUT_S + 10)
    if flight.value is None:
        raise _signin_error(ref, flight.code)
    return BoundSecret(SIGNIN_HOSTS, flight.value, ref)


def _signin_present(ref):
    """The helper's `status` (it prints no token; its output is discarded): exit 0 = signed in."""
    try:
        argv, env, home = _signin_helper(ref)
        return subprocess.run(argv + ["status"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, cwd=home, env=env,
                              timeout=SIGNIN_STATUS_TIMEOUT_S, check=False).returncode == 0
    except (GatewayError, OSError, subprocess.SubprocessError):
        return False


def brokered(ref):
    """True when `ref` names a scheme only gt core's unlock authority resolves."""
    return isinstance(ref, str) and ref.split(":", 1)[0] in BROKERED


def _brokered(ref, subject, job=None):
    from . import unlock
    if not unlock.enabled():
        # Review (low): with unlock OFF a brokered ref used to ask -- and so START -- the
        # authority. Off means no daemon: a brokered ref is refused, naming why.
        raise GatewayError("unlock_off", f"secret {ref}: brokered refs are resolved only by gt "
                           "unlock's authority, and gt unlock is off",
                           hints=["turn gt unlock on (gt_unlock.py policy ...), or use a "
                                  "file:/keychain:/env: ref"])
    params = {"ref": ref}
    if subject is not None:
        params["subject"] = subject
    elif job:
        params["job"] = job
    try:
        res = unlock.call("secret", params)
    except GatewayError as e:
        # The authority names the ref, never the value; keep its code (locked, mcp_only, ...).
        raise GatewayError(e.code, f"secret {ref}: {e.message}", e.hints)
    value = res.get("value") if isinstance(res, dict) else None
    if not isinstance(value, str) or not value:
        raise GatewayError("secret_missing", f"secret {ref} resolved to nothing")
    return value


def resolve(ref, *, store_dir=None, subject=None, job=None):
    """Return the secret value for `ref`. Raises GatewayError naming the ref, never the value.
    `subject` (brokered schemes only) is the kernel-identified process the value is for; `job`
    (a hub client's `lotr-hub:<id>`) is asked instead when there is no local subject.
    A host-bound value comes back as a BoundSecret (not a str; see the top of the module)."""
    scheme, target = _split(ref)
    if scheme in BROKERED:
        return _parse_bound(ref, _brokered(ref, subject, job))
    if scheme == SIGNIN:
        return _signin(ref)
    if scheme in ("file", "store"):
        value = _read_file(ref, _file_path(scheme, target, store_dir))
        field = _field(target)[1] if scheme == "file" else None
        if field:
            if value.startswith(HOSTS_PREFIX):
                # a field pick would strip the binding and hand on a plain string
                raise GatewayError("secret_bound_field", f"secret {ref}: the file holds a host-bound "
                                   "secret; a #field pick on it is refused",
                                   hints=["name the secret itself (store:NAME), without #field"])
            value = _from_json(ref, value, field)
            if value.startswith(HOSTS_PREFIX):
                raise GatewayError("secret_bound_field", f"secret {ref}: the field holds a host-bound "
                                   "secret; a #field pick on it is refused")
            return value
        return _parse_bound(ref, value)
    if scheme == "keychain":
        return _parse_bound(ref, _keychain(ref, target))
    return _parse_bound(ref, _env(ref, target))


def describe(ref, *, store_dir=None):
    """`{scheme, target, present}` for status output, reading the value only where the scheme
    offers no other way to know it exists (keychain). For file:/store: it is a stat only;
    for env: a presence check on the variable name."""
    scheme, target = _split(ref)
    if scheme == SIGNIN:
        return {"scheme": scheme, "target": target, "present": _signin_present(ref), "level": "L1",
                "note": "the ChatGPT sign-in gt keeps is readable by any process of this user (L1)"}
    if scheme in BROKERED:
        # Never resolved for a status line: the level and presence come from gt core's
        # gt_unlock_brokers.describe(ref) when it is installed.
        out = {"scheme": scheme, "target": target, "present": None, "level": None}
        from . import unlock
        b = unlock.brokers()
        if b is not None:
            try:
                d = b.describe(ref) or {}
                out.update({k: d.get(k) for k in ("present", "level", "note") if k in d})
            except Exception as e:                       # noqa: BLE001
                out["note"] = f"describe failed ({type(e).__name__})"
        else:
            out["note"] = "gt core's broker (gt_unlock_brokers) is not installed"
        return out
    if scheme in ("file", "store"):
        path = _file_path(scheme, target, store_dir)
        try:
            present = path.is_file() and path.stat().st_size > 0
        except OSError:
            present = False
        return {"scheme": scheme, "target": str(path) if scheme == "store" else target,
                "present": present}   # a #field is not looked up: a stat only, never a read
    if scheme == "env":
        return {"scheme": scheme, "target": target,
                "present": bool(_ENV_NAME.match(target) and os.environ.get(target))}
    try:
        _keychain(ref, target)   # value discarded immediately
        present = True
    except GatewayError:
        present = False
    return {"scheme": scheme, "target": target, "present": present, "level": "L1",
            "note": "a keychain item created by /usr/bin/security is readable by any process "
                    "of this user (L1)"}
