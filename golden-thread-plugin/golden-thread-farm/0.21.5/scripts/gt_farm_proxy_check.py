"""Proxy per-launch check for the claude CLI.

Before every launch, prove that the executable, the settings files it would
load and the signed-in account are exactly the ones recorded at
commissioning.  Any difference, or anything unreadable, is a Refusal.
"""

import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile

MANAGED = (
    "/Library/Application Support/ClaudeCode"
    if sys.platform == "darwin"
    else "/etc/claude-code"
)

_MAX_SETTINGS_BYTES = 1024 * 1024
_MAX_AUTH_BYTES = 64 * 1024
_AUTH_TIMEOUT = 30


class Refusal(Exception):
    """Refusal to launch.  ``reason`` is one of the machine-readable codes."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason

    def __str__(self):
        return self.reason


def settings_paths(home, managed):
    """Sorted list of settings paths the CLI would load.  Never raises
    anything except Refusal("settings")."""
    paths = [
        os.path.join(home, ".claude", "settings.json"),
        os.path.join(home, ".claude", "settings.local.json"),
        os.path.join(home, ".claude", "remote-settings.json"),
        os.path.join(managed, "managed-settings.json"),
    ]
    drop = os.path.join(managed, "managed-settings.d")
    if os.path.exists(drop):
        try:
            names = os.listdir(drop)
        except OSError:
            raise Refusal("settings")
        for name in names:
            if name.endswith(".json"):
                paths.append(os.path.join(drop, name))
    return sorted(paths)


def _settings_digest(path):
    """sha256 hex of the settings file at ``path``, or None when absent.

    Raises Refusal("settings") for anything present that is not a small,
    readable, acceptable UTF-8 JSON object.
    """
    if not os.path.lexists(path):
        return None
    try:
        st = os.stat(path)
    except OSError:
        raise Refusal("settings")
    if not stat.S_ISREG(st.st_mode):
        raise Refusal("settings")
    if st.st_size > _MAX_SETTINGS_BYTES:
        raise Refusal("settings")
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        raise Refusal("settings")
    if len(data) > _MAX_SETTINGS_BYTES:
        raise Refusal("settings")
    digest = hashlib.sha256(data).hexdigest()
    try:
        obj = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise Refusal("settings")
    if not isinstance(obj, dict):
        raise Refusal("settings")
    if "apiKeyHelper" in obj:
        raise Refusal("settings")
    env = obj.get("env")
    if env is not None:
        if not isinstance(env, dict):
            raise Refusal("settings")
        for name in env:
            upper = name.upper()
            if upper.startswith("ANTHROPIC_"):
                raise Refusal("settings")
            if upper.startswith("CLAUDE_CODE_USE_"):
                raise Refusal("settings")
            if upper.startswith("CLAUDE_CODE_") and any(
                token in upper
                for token in ("BASE_URL", "API_KEY", "AUTH", "OAUTH", "PROVIDER")
            ):
                raise Refusal("settings")
    return digest


def run_auth(binary, env):
    """Run ``<binary> auth status`` and return its stdout bytes."""
    cwd = tempfile.mkdtemp()
    try:
        try:
            proc = subprocess.run(
                [binary, "auth", "status"],
                env=env,
                cwd=cwd,
                stdin=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                timeout=_AUTH_TIMEOUT,
            )
        except (subprocess.TimeoutExpired, OSError):
            raise Refusal("sign_in")
        if proc.returncode != 0:
            raise Refusal("sign_in")
        output = proc.stdout
    finally:
        try:
            for name in os.listdir(cwd):
                os.unlink(os.path.join(cwd, name))
            os.rmdir(cwd)
        except OSError:
            pass
    if len(output) > _MAX_AUTH_BYTES:
        raise Refusal("sign_in")
    return output


def _identity(output):
    """Identity hash of the auth status JSON, or Refusal("sign_in")."""
    try:
        obj = json.loads(output.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise Refusal("sign_in")
    if not isinstance(obj, dict):
        raise Refusal("sign_in")
    if obj.get("loggedIn") is not True:
        raise Refusal("sign_in")
    if obj.get("authMethod") != "claude.ai":
        raise Refusal("sign_in")
    if obj.get("apiProvider") != "firstParty":
        raise Refusal("sign_in")
    email = obj.get("email")
    org_id = obj.get("orgId")
    subscription = obj.get("subscriptionType")
    for value in (email, org_id, subscription):
        if not isinstance(value, str) or not value:
            raise Refusal("sign_in")
    payload = json.dumps([email, org_id, subscription], separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _read_binary(path):
    """(stat, bytes) for an existing regular executable file, else refusal."""
    try:
        st = os.stat(path)
    except OSError:
        raise Refusal("binary")
    if not stat.S_ISREG(st.st_mode):
        raise Refusal("binary")
    if not (st.st_mode & 0o111) or not os.access(path, os.X_OK):
        raise Refusal("binary")
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        raise Refusal("binary")
    return st, data


def _run(auth, binary, env):
    if auth is None:
        auth = run_auth
    try:
        output = auth(binary, env)
    except Exception:
        raise Refusal("sign_in")
    return _identity(output)


def snapshot(binary, home, env, managed=MANAGED, auth=None):
    """Record the current binary, settings digests and identity."""
    resolved = os.path.realpath(binary)
    st, data = _read_binary(resolved)
    record = {
        "v": 1,
        "binary": {
            "path": resolved,
            "size": st.st_size,
            "mtime_ns": st.st_mtime_ns,
            "sha256": hashlib.sha256(data).hexdigest(),
        },
        "settings": {},
        "identity": "",
    }
    for path in settings_paths(home, managed):
        record["settings"][path] = _settings_digest(path)
    record["identity"] = _run(auth, resolved, env)
    return record


def _valid_record(record):
    if not isinstance(record, dict):
        return False
    if set(record) != {"v", "binary", "settings", "identity"}:
        return False
    if type(record["v"]) is not int or record["v"] != 1:
        return False
    binary = record["binary"]
    if not isinstance(binary, dict):
        return False
    if set(binary) != {"path", "size", "mtime_ns", "sha256"}:
        return False
    if not isinstance(binary["path"], str):
        return False
    if type(binary["size"]) is not int or type(binary["mtime_ns"]) is not int:
        return False
    if not isinstance(binary["sha256"], str):
        return False
    settings = record["settings"]
    if not isinstance(settings, dict):
        return False
    for key, value in settings.items():
        if not isinstance(key, str):
            return False
        if value is not None and not isinstance(value, str):
            return False
    if not isinstance(record["identity"], str):
        return False
    return True


def write_record(path, record):
    """Atomically write ``record`` as JSON via a 0600 temporary file."""
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=directory)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(json.dumps(record).encode("utf-8"))
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def check(record_path, home, env, managed=MANAGED, auth=None):
    """Return the recorded binary path, or raise Refusal."""
    # 1. record
    try:
        st = os.lstat(record_path)
    except OSError:
        raise Refusal("record")
    if not stat.S_ISREG(st.st_mode):
        raise Refusal("record")
    if st.st_uid != os.getuid():
        raise Refusal("record")
    if st.st_mode & 0o077:
        raise Refusal("record")
    if st.st_size > _MAX_AUTH_BYTES:
        raise Refusal("record")
    try:
        with open(record_path, "rb") as fh:
            data = fh.read()
    except OSError:
        raise Refusal("record")
    try:
        record = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise Refusal("record")
    if not _valid_record(record):
        raise Refusal("record")

    # 2. binary
    binary = record["binary"]
    path = binary["path"]
    try:
        resolved = os.path.realpath(path)
    except OSError:
        raise Refusal("binary")
    if resolved != path:
        raise Refusal("binary")
    st, data = _read_binary(path)
    if st.st_size != binary["size"]:
        raise Refusal("binary")
    if st.st_mtime_ns != binary["mtime_ns"]:
        raise Refusal("binary")
    if hashlib.sha256(data).hexdigest() != binary["sha256"]:
        raise Refusal("binary")

    # 3. settings
    paths = settings_paths(home, managed)
    if set(paths) != set(record["settings"]):
        raise Refusal("settings")
    for each in paths:
        if _settings_digest(each) != record["settings"][each]:
            raise Refusal("settings")

    # 4. sign in
    if _run(auth, path, env) != record["identity"]:
        raise Refusal("sign_in")
    return path
