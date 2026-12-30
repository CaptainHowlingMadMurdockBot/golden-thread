#!/usr/bin/env python3
"""gt_sandbox_copy.py -- copy the code under test into a scratch sandbox, run a command there, and carry a patch back
only when the caller says the candidate passed.

    gt_sandbox_copy.py create SRC [--sandbox-root DIR] [--exclude GLOB ...]
    gt_sandbox_copy.py run SANDBOX [--timeout S] -- CMD ARGS...
    gt_sandbox_copy.py diff SANDBOX --base-sha SHA
    gt_sandbox_copy.py compare SANDBOX PATH --base-sha SHA   (PATH against the base; patch file in run/, its sha256
                                                              in the output as patch_sha)
    gt_sandbox_copy.py carry-back SANDBOX TARGET --base-sha SHA [--candidate-sha SHA] [--dry-run]
    gt_sandbox_copy.py destroy SANDBOX

Every command prints ONE JSON object. Exit codes: 0 ok | 1 refused or failed (the JSON says why) | 2 usage |
3 carry-back refused because TARGET no longer matches the base | `run` exits with the command's own code (124 on a
timeout).

LAYOUT. A sandbox is a folder gt-sandbox-XXXX (mode 700) under the temp folder or --sandbox-root:
    work/          the copy; a command runs here, and carry-back reads from here
    run/home, run/tmp   HOME and TMPDIR for a command
    .gt-sandbox/   marker.json and base/ (the pristine copy the diff is taken against)

WHAT THIS IS NOT. It is not isolation: a command runs as you, can read and write anything you can, and can reach
the network. The marker and the pristine copy sit beside the work tree, and a hostile command can rewrite both;
that is why diff, compare and carry-back all demand the base_sha the CALLER kept from `create` (the sha also covers
the exclude list), and refuse when the pristine copy or the target no longer hash to it. compare's patch file can be
rewritten until it is read, so compare prints its sha256 (patch_sha) for the reader to check. carry-back can also be
bound to the candidate that was reviewed (--candidate-sha, the work tree's sha from `work_sha`, or from
`compared_candidate`, which gives it only when the work tree holds exactly what one compare showed). Stronger
isolation is a container or a VM.

PORTABILITY. POSIX: files are opened with O_NOFOLLOW, carry-back walks the target with directory descriptors
(no path component can be swapped for a link between the check and the write), and a command runs in its own
session whose whole process group is killed on a timeout AND after it exits (stray background children; a child
that calls setsid itself leaves the group and is not reached, and the post-exit kill has a theoretical race with
pid reuse, as macOS has no waitid to hold the leader unreaped). Windows:
there is no O_NOFOLLOW and no dir_fd, so links are refused by lstat checks just before each use (a narrow race
remains); the command runs in a new process group and a timeout runs `taskkill /T /F`, which reaches only the
children still attached to the tree; mode 700 is not applied (the user's temp folder ACL is what protects it).

Standard library only; Python 3.9 or later.
"""
import argparse
import difflib
import errno
import fnmatch
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

FORMAT = "gt-sandbox-2"
META = ".gt-sandbox"
WORK = "work"
PREFIX = "gt-sandbox-"
# Never copied, whatever the caller says; matched case-insensitively against every path component (a .GIT folder on
# a case-insensitive disk is .git) and against the whole relative path.
BUILTIN = (".git", ".env", ".env.*", ".envrc", "*.key", "*.pem", "*.p12", "*.pfx", "*.jks", "*.keystore", "*.ppk",
           "id_rsa*", "id_ed25519*", "id_ecdsa*", "id_dsa*", "secrets*", ".ssh", ".gnupg", ".netrc", ".npmrc", ".pypirc",
           ".git-credentials", "credentials.json", "service-account*.json", ".aws", ".kube", ".docker/config.json", "*/.docker/config.json",
           ".pgpass", "terraform.tfstate", "terraform.tfstate.*", ".config/gcloud", "*/.config/gcloud",
           "application_default_credentials.json", ".azure", ".vault-token", "auth.json", "htpasswd", ".htpasswd",
           "node_modules", "__pycache__", META)
OUTPUT_LIMIT = 200 * 1024          # bytes of each stream kept (the tail)
MAX_FILES = 20000
MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_TOTAL_BYTES = 256 * 1024 * 1024
MAX_PATCH_BYTES = 20 * 1024 * 1024
MAX_TIMEOUT = 24 * 3600
MARKER_MAX = 64 * 1024
SHA_RE = re.compile(r"[0-9a-f]{64}")
BAD_NAME_RE = re.compile(r"[\x00-\x1f\x7f\\]")      # control characters (a newline forges patch headers), backslash
IS_WINDOWS = os.name == "nt"
O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
O_BINARY = getattr(os, "O_BINARY", 0)
O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
DIRFD = (not IS_WINDOWS and bool(O_NOFOLLOW) and bool(O_DIRECTORY)
         and all(f in os.supports_dir_fd for f in (os.open, os.mkdir, os.rename, os.unlink, os.rmdir, os.stat)))


class Refused(ValueError):
    """A refusal; its message is safe to print (paths, never file contents)."""


class TargetChanged(Exception):
    pass


# ---------------------------------------------------------------------------------------------------------------
# reading a tree
# ---------------------------------------------------------------------------------------------------------------

def _match(rel, patterns):
    """A pattern matches the whole path, any one component, or any leading part of the path (".config/gcloud" also
    covers ".config/gcloud/credentials.db")."""
    low = rel.lower()
    parts = low.split("/")
    heads = ["/".join(parts[:i + 1]) for i in range(len(parts))]
    for p in patterns:
        lp = p.lower()
        if any(fnmatch.fnmatchcase(h, lp) for h in heads) or any(fnmatch.fnmatchcase(part, lp) for part in parts):
            return True
    return False


def excluded(rel, patterns=(), builtin=True):
    return _match(rel, (BUILTIN if builtin else ()) + tuple(patterns))


def _read_regular(path, cap=None, dir_fd=None):
    """-> bytes of a regular file, opened without following a final link. Raises _Skip for a link or a special
    file (a FIFO is opened non-blocking and refused before any read), Refused over the cap."""
    cap = MAX_FILE_BYTES if cap is None else cap
    if not O_NOFOLLOW:
        st0 = os.lstat(path)
        if not stat.S_ISREG(st0.st_mode):
            raise _Skip("link" if stat.S_ISLNK(st0.st_mode) else "special")
    try:
        fd = os.open(path, os.O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_BINARY,
                     **({"dir_fd": dir_fd} if dir_fd is not None else {}))
    except OSError as e:
        if O_NOFOLLOW and e.errno in (errno.ELOOP, errno.EMLINK):
            raise _Skip("link")
        raise
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise _Skip("special")
        if not O_NOFOLLOW and (st.st_dev, st.st_ino) != (st0.st_dev, st0.st_ino):
            raise _Skip("link")                            # swapped between the lstat and the open
        if st.st_size > cap:
            raise Refused("a file is over the %d-byte cap" % cap)
        chunks, n = [], 0
        while True:
            b = os.read(fd, 1 << 20)
            if not b:
                break
            n += len(b)
            if n > cap:
                raise Refused("a file is over the %d-byte cap" % cap)
            chunks.append(b)
        return b"".join(chunks), st.st_mode
    finally:
        os.close(fd)


class _Skip(Exception):
    pass


def collect(root, patterns=(), single_name=None, builtin=True):
    """-> (files, skipped). files: {relative POSIX path: (bytes, executable)}; skipped: [{path, why}] for links
    (`link-outside` when it leaves the root), special files and names that cannot be carried safely. Excluded
    paths are left out silently (builtin=False: only `patterns` -- a watch that must see .git/hooks and .env).
    Never follows a link. Caps: MAX_FILES files, MAX_FILE_BYTES each, MAX_TOTAL_BYTES in all (Refused beyond)."""
    root = Path(root)
    files, skipped, total = {}, [], 0
    if os.path.islink(root):
        raise Refused("the path is a link; give the real path")
    if root.is_file():
        name = single_name or root.name
        if excluded(name, patterns, builtin):
            return files, skipped
        try:
            data, mode = _read_regular(str(root))
        except _Skip as s:
            raise Refused("the file is a %s" % s)
        files[name] = (data, bool(mode & 0o111))
        return files, skipped
    if not root.is_dir():
        raise Refused("not a regular file or folder")
    real_root = os.path.realpath(root)
    for current, dirs, names in os.walk(root, followlinks=False):
        rel_dir = os.path.relpath(current, root)
        rel_dir = "" if rel_dir == "." else Path(rel_dir).as_posix()
        for name in sorted(dirs):
            rel = (rel_dir + "/" + name) if rel_dir else name
            full = os.path.join(current, name)
            if excluded(rel, patterns, builtin):
                dirs.remove(name)
            elif os.path.islink(full):
                dirs.remove(name)
                skipped.append({"path": rel, "why": _link_why(full, real_root)})
            elif BAD_NAME_RE.search(name):
                dirs.remove(name)
                skipped.append({"path": rel.encode("unicode_escape").decode("ascii"), "why": "bad-name"})
        for name in sorted(names):
            rel = (rel_dir + "/" + name) if rel_dir else name
            full = os.path.join(current, name)
            if excluded(rel, patterns, builtin):
                continue
            if BAD_NAME_RE.search(name):
                skipped.append({"path": rel.encode("unicode_escape").decode("ascii"), "why": "bad-name"})
                continue
            if os.path.islink(full):
                skipped.append({"path": rel, "why": _link_why(full, real_root)})
                continue
            try:
                data, mode = _read_regular(full)
            except _Skip as s:
                skipped.append({"path": rel, "why": "link" if str(s) == "link" else "special"})
                continue
            total += len(data)
            if len(files) >= MAX_FILES:
                raise Refused("more than %d files" % MAX_FILES)
            if total > MAX_TOTAL_BYTES:
                raise Refused("more than %d bytes in all" % MAX_TOTAL_BYTES)
            files[rel] = (data, bool(mode & 0o111))
    return files, skipped


def _link_why(full, real_root):
    try:
        dest = os.path.realpath(full)
    except OSError:
        return "link-outside"
    inside = dest == real_root or dest.startswith(real_root.rstrip(os.sep) + os.sep)
    return "link" if inside else "link-outside"


def digest(files, exclude=(), source_file=False):
    """The base_sha: the exclude list and the kind of source, then every path and its bytes (lengths prefixed, so
    no two trees hash alike by concatenation)."""
    h = hashlib.sha256()
    head = json.dumps({"format": FORMAT, "exclude": sorted(exclude), "source_file": bool(source_file)},
                      sort_keys=True).encode("utf-8")
    h.update(len(head).to_bytes(8, "big") + head)
    for name in sorted(files):
        data = files[name][0]
        enc = name.encode("utf-8")
        h.update(len(enc).to_bytes(8, "big") + enc + len(data).to_bytes(8, "big") + data)
    return h.hexdigest()


def _refuse_dangerous_root(path):
    """Refuse a filesystem root, the home folder, or any folder that holds the home folder."""
    home = Path.home().resolve()
    if path == Path(path.anchor) or path == home:
        raise Refused("refusing a filesystem root or the home folder")
    try:
        home.relative_to(path)
        raise Refused("refusing a folder that holds the home folder")
    except ValueError:
        pass


def _within(child, parent):
    try:
        Path(child).relative_to(parent)
        return True
    except ValueError:
        return False


# ---------------------------------------------------------------------------------------------------------------
# create / metadata
# ---------------------------------------------------------------------------------------------------------------

def _write_new(path, data, executable=False):
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL | O_NOFOLLOW | O_BINARY,
                 0o700 if executable else 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)


def _put_tree(root, files):
    for name, (data, ex) in files.items():
        p = root.joinpath(*name.split("/"))
        p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        _write_new(p, data, ex)


def create(src, sandbox_root=None, exclude=()):
    exclude = [str(x) for x in exclude]
    if any(not x or "\x00" in x for x in exclude):
        raise Refused("an --exclude pattern is empty")
    if os.path.islink(src):
        raise Refused("SRC is a link; give the real path")
    srcp = Path(src).resolve(strict=True)
    _refuse_dangerous_root(srcp)
    is_file = srcp.is_file()
    files, skipped = collect(srcp, exclude)
    parent = None
    if sandbox_root:
        if os.path.islink(sandbox_root):
            raise Refused("--sandbox-root is a link; give the real path")
        parent = Path(sandbox_root).resolve()
        if _within(parent, srcp) and not is_file:
            raise Refused("--sandbox-root is inside SRC")
        parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    root = Path(tempfile.mkdtemp(prefix=PREFIX, dir=str(parent) if parent else None)).resolve()
    try:
        if not IS_WINDOWS:
            os.chmod(root, 0o700)
        meta = root / META
        meta.mkdir(mode=0o700)
        (root / WORK).mkdir(mode=0o700)
        (root / "run" / "home").mkdir(parents=True, mode=0o700)
        (root / "run" / "tmp").mkdir(mode=0o700)
        _put_tree(root / WORK, files)
        (meta / "base").mkdir(mode=0o700)
        _put_tree(meta / "base", files)
        sha = digest(files, exclude, is_file)
        info = {"format": FORMAT, "path": str(root), "base_sha": sha, "exclude": sorted(exclude),
                "source_file": is_file, "source_name": srcp.name if is_file else None,
                "token": secrets.token_hex(16), "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        _write_new(meta / "marker.json", json.dumps(info, sort_keys=True).encode("utf-8"))
        return {"sandbox": str(root), "work": str(root / WORK), "base_sha": sha, "files": len(files),
                "skipped": skipped}
    except BaseException:
        _rmtree(root)
        raise


def metadata(sandbox):
    """-> (root, marker). Refuses anything this program did not create: a link, a folder not named gt-sandbox-*,
    one whose marker is missing, a link, malformed, or records another path, and (POSIX) one not owned by this user
    or open to others."""
    if not isinstance(sandbox, (str, os.PathLike)) or os.path.islink(sandbox):
        raise Refused("not a sandbox (a link)")
    p = Path(sandbox)
    if not p.is_dir():
        raise Refused("not a sandbox (no such folder)")
    root = p.resolve(strict=True)
    if not root.name.startswith(PREFIX):
        raise Refused("not a sandbox (the folder is not named %s*)" % PREFIX)
    if not IS_WINDOWS:
        st = os.lstat(root)
        if st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise Refused("not a sandbox (not owned by you, or open to others)")
    meta = root / META
    if os.path.islink(meta) or not meta.is_dir():
        raise Refused("not a sandbox (no marker)")
    try:
        raw, _m = _read_regular(str(meta / "marker.json"), MARKER_MAX)
        info = json.loads(raw.decode("utf-8"))
    except (_Skip, OSError, ValueError, UnicodeError):
        raise Refused("not a sandbox (the marker is missing or malformed)")
    if not (isinstance(info, dict) and info.get("format") == FORMAT and info.get("path") == str(root)
            and isinstance(info.get("base_sha"), str) and SHA_RE.fullmatch(info["base_sha"])
            and isinstance(info.get("exclude"), list) and all(isinstance(x, str) for x in info["exclude"])
            and isinstance(info.get("source_file"), bool)):
        raise Refused("not a sandbox (the marker is not one this program wrote here)")
    for sub in (WORK, os.path.join(META, "base")):
        if os.path.islink(root / sub) or not (root / sub).is_dir():
            raise Refused("the sandbox is damaged (%s is missing or a link)" % sub)
    return root, info


def _check_base(root, info, base_sha):
    """The caller's base_sha is REQUIRED: the marker and base/ sit in the sandbox, where a command can rewrite both."""
    if base_sha is None:
        raise Refused("--base-sha is required: the sha `create` printed, kept by the caller")
    if not (isinstance(base_sha, str) and SHA_RE.fullmatch(base_sha)):
        raise Refused("--base-sha must be 64 lower-case hex digits")
    if base_sha != info["base_sha"]:
        raise Refused("--base-sha does not match this sandbox (its marker was changed, or it is another one)")
    base, bskip = collect(root / META / "base", info["exclude"], single_name=None)
    if bskip or digest(base, info["exclude"], info["source_file"]) != info["base_sha"]:
        raise Refused("the pristine copy changed since the sandbox was made")
    return base


# ---------------------------------------------------------------------------------------------------------------
# run
# ---------------------------------------------------------------------------------------------------------------

class _Tail(object):
    def __init__(self, stream, limit=OUTPUT_LIMIT):
        self.buf, self.total, self.limit = bytearray(), 0, limit
        self.t = threading.Thread(target=self._pump, args=(stream,), daemon=True)
        self.t.start()

    def _pump(self, stream):
        try:
            while True:
                b = stream.read(65536)
                if not b:
                    break
                self.total += len(b)
                self.buf += b
                if len(self.buf) > self.limit:
                    del self.buf[:len(self.buf) - self.limit]
        except (OSError, ValueError):
            pass

    def text(self):
        return bytes(self.buf).decode("utf-8", errors="replace")


WINDOWS_ENV_KEYS = ("SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "PATHEXT", "COMSPEC")    # needed to start; none is a secret


def minimal_env(home, tmp):
    """The whole environment a command gets: PATH, HOME, TMPDIR, LANG, and on Windows the few names a program needs
    to start (WINDOWS_ENV_KEYS) plus TEMP, TMP and USERPROFILE pointed into the sandbox. Nothing else is inherited."""
    env = {"PATH": os.environ.get("PATH") or os.defpath, "HOME": str(home), "TMPDIR": str(tmp), "LANG": "C.UTF-8"}
    if IS_WINDOWS:
        for k in WINDOWS_ENV_KEYS:
            if os.environ.get(k):
                env[k] = os.environ[k]
        env.update({"TEMP": str(tmp), "TMP": str(tmp), "USERPROFILE": str(home)})
    return env


def _kill_tree(proc):
    if IS_WINDOWS:
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=30, check=False)
        except (OSError, subprocess.SubprocessError):
            pass
        if proc.poll() is None:
            proc.kill()
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


def run_command(command, cwd, env, timeout):
    """-> the run result; the shared runner of `run` (and of gt_validate_step's test kind, which copies it)."""
    if not (isinstance(command, list) and command and all(isinstance(c, str) and "\x00" not in c for c in command)):
        raise Refused("a command (one or more words) is required")
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) \
            or not 0 < timeout <= MAX_TIMEOUT:
        raise Refused("--timeout must be a number of seconds above 0 and at most %d" % MAX_TIMEOUT)
    kw = {"cwd": str(cwd), "env": env, "stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE,
          "stderr": subprocess.PIPE}
    if IS_WINDOWS:
        kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    start = time.monotonic()
    try:
        proc = subprocess.Popen(command, **kw)
    except OSError as e:
        return {"exit": 127, "seconds": 0.0, "stdout_tail": "", "stderr_tail": "could not start it: %s" % type(e).__name__,
                "timed_out": False, "stdout_bytes": 0, "stderr_bytes": 0, "truncated": False}
    out, err = _Tail(proc.stdout), _Tail(proc.stderr)
    timed_out = False
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
    _kill_tree(proc)                    # on a timeout, and after a normal exit: no stray child keeps writing
    try:
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        pass
    out.t.join(10)
    err.t.join(10)
    incomplete = out.t.is_alive() or err.t.is_alive()     # a child outside the group still holds a pipe (Windows)
    for s in (proc.stdout, proc.stderr):
        try:
            s.close()
        except OSError:
            pass
    res = {"exit": 124 if timed_out else proc.returncode, "seconds": round(time.monotonic() - start, 3),
           "stdout_tail": out.text(), "stderr_tail": err.text(), "timed_out": timed_out,
           "stdout_bytes": out.total, "stderr_bytes": err.total,
           "truncated": out.total > OUTPUT_LIMIT or err.total > OUTPUT_LIMIT}
    if incomplete:
        res["output_incomplete"] = True
    return res


def run(sandbox, command, timeout=600):
    root, _info = metadata(sandbox)
    home, tmp = root / "run" / "home", root / "run" / "tmp"
    for d in (home, tmp):
        if os.path.islink(d):
            raise Refused("the sandbox is damaged (run/ holds a link)")
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
    return run_command(command, root / WORK, minimal_env(home, tmp), timeout)


# ---------------------------------------------------------------------------------------------------------------
# diff
# ---------------------------------------------------------------------------------------------------------------

def _is_binary(data):
    if b"\x00" in data[:8192]:
        return True
    try:
        data.decode("utf-8")
        return False
    except UnicodeDecodeError:
        return True


def _lines(data):
    """Lines split on \\n only (str.splitlines also breaks on \\f, \\v, U+2028 ... and a reader of the patch does not)."""
    text = data.decode("utf-8")
    parts = text.split("\n")
    out = [p + "\n" for p in parts[:-1]]
    if parts[-1]:
        out.append(parts[-1])
    return out


def _diff_lines(old, new, name, old_exists, new_exists):
    a, b = _lines(old), _lines(new)
    out = []
    if not a and not b:                    # an empty file added or deleted: headers only, so the patch still names it
        return ["--- %s\n" % ("a/" + name if old_exists else "/dev/null"),
                "+++ %s\n" % ("b/" + name if new_exists else "/dev/null")]
    for ln in difflib.unified_diff(a, b, fromfile="a/" + name if old_exists else "/dev/null",
                                   tofile="b/" + name if new_exists else "/dev/null"):
        if ln.startswith(("--- ", "+++ ", "@@ ")):
            out.append(ln if ln.endswith("\n") else ln + "\n")
        elif ln.endswith("\n"):
            out.append(ln)
        else:
            out.append(ln + "\n\\ No newline at end of file\n")
    return out


def changes(sandbox, base_sha):
    root, info = metadata(sandbox)
    base = _check_base(root, info, base_sha)
    current, skipped = collect(root / WORK, info["exclude"])
    return _patch(base, current, skipped, info)


def compare(sandbox, path, base_sha):
    """The real PATH (as it is now) against the sandbox's pristine base: what changed there since the copy was made.
    Reads PATH only; the patch is written to <sandbox>/run/compare.patch (a new file each time) for a validator."""
    root, info = metadata(sandbox)
    base = _check_base(root, info, base_sha)
    if os.path.islink(path):
        raise Refused("PATH is a link; give the real path")
    p = Path(path).resolve(strict=True)
    if info["source_file"] != p.is_file():
        raise Refused("PATH is not the same kind (file or folder) as the source")
    current, skipped = collect(p, info["exclude"], single_name=info.get("source_name") if info["source_file"] else None)
    res = _patch(base, current, skipped, info)
    res["work_sha"] = digest(current, info["exclude"], info["source_file"])   # PATH as compared, hashed as base_sha is
    res["sandbox"], res["path"] = str(root), str(p)          # what was compared: compared_candidate reads both back
    out_dir = root / "run"
    if os.path.islink(out_dir):
        raise Refused("the sandbox is damaged (run/ is a link)")
    out_dir.mkdir(exist_ok=True, mode=0o700)
    out = out_dir / "compare.patch"
    tmp = out_dir / (".compare-%s.tmp" % secrets.token_hex(6))
    raw = res["patch"].encode("utf-8")
    _write_new(tmp, raw)
    os.replace(str(tmp), str(out))
    res["patch_file"] = str(out)
    res["patch_sha"] = hashlib.sha256(raw).hexdigest()       # the file can be rewritten until it is read: check this
    return res


def _patch(base, current, skipped, info):
    names = sorted(set(base) | set(current))
    changed = [n for n in names if (base.get(n) or (None,))[0] != (current.get(n) or (None,))[0]]
    pieces, binary, size = [], [], 0
    for name in changed:
        old = base[name][0] if name in base else b""
        new = current[name][0] if name in current else b""
        if _is_binary(old) or _is_binary(new):
            binary.append(name)
            piece = ["Binary files %s and %s differ\n" % ("a/" + name if name in base else "/dev/null",
                                                         "b/" + name if name in current else "/dev/null")]
        else:
            piece = _diff_lines(old, new, name, name in base, name in current)
        size += sum(len(p) for p in piece)
        if size > MAX_PATCH_BYTES:
            raise Refused("the patch is over %d bytes" % MAX_PATCH_BYTES)
        pieces.extend(piece)
    return {"patch": "".join(pieces), "changed": changed,
            "added": [n for n in changed if n not in base], "deleted": [n for n in changed if n not in current],
            "binary": binary, "skipped": skipped, "base_sha": info["base_sha"]}


# ---------------------------------------------------------------------------------------------------------------
# carry-back
# ---------------------------------------------------------------------------------------------------------------

class _Dest(object):
    """Where one file goes in TARGET, opened without following any link: POSIX keeps a descriptor of the parent
    folder (dir_fd), Windows a checked path."""

    def __init__(self, target, name, create_dirs, created):
        self.name = name
        parts = name.split("/")
        self.leaf = parts[-1]
        self.fd = None
        if DIRFD:
            fd = os.open(str(target), os.O_RDONLY | O_DIRECTORY)
            try:
                for i, part in enumerate(parts[:-1]):
                    try:
                        nfd = os.open(part, os.O_RDONLY | O_DIRECTORY | O_NOFOLLOW, dir_fd=fd)
                    except FileNotFoundError:
                        if not create_dirs:
                            raise TargetChanged("a folder of %s is gone" % name)
                        os.mkdir(part, 0o755, dir_fd=fd)
                        created.append("/".join(parts[:i + 1]))
                        nfd = os.open(part, os.O_RDONLY | O_DIRECTORY | O_NOFOLLOW, dir_fd=fd)
                    except OSError:
                        raise Refused("a folder on the way to %s is a link or not a folder" % name)
                    os.close(fd)
                    fd = nfd
            except BaseException:
                os.close(fd)
                raise
            self.fd = fd
            self.parent = None
        else:
            cur = Path(target)
            for i, part in enumerate(parts[:-1]):
                cur = cur / part
                if os.path.islink(cur) or (cur.exists() and not cur.is_dir()):
                    raise Refused("a folder on the way to %s is a link or not a folder" % name)
                if not cur.exists():
                    if not create_dirs:
                        raise TargetChanged("a folder of %s is gone" % name)
                    cur.mkdir(mode=0o755)
                    created.append("/".join(parts[:i + 1]))
            self.parent = cur

    def _kw(self):
        return {"dir_fd": self.fd} if self.fd is not None else {}

    def _p(self, leaf):
        return leaf if self.fd is not None else str(self.parent / leaf)

    def read(self):
        """-> (bytes, mode) of the file there now, None when there is none; Refused for a link or special file."""
        try:
            return _read_regular(self._p(self.leaf), None, dir_fd=self.fd)
        except FileNotFoundError:
            return None
        except _Skip:
            raise TargetChanged("%s is now a link or a special file" % self.name)

    def exists(self):
        try:
            os.stat(self._p(self.leaf), follow_symlinks=False, **self._kw())
            return True
        except FileNotFoundError:
            return False

    def stage(self, data, mode):
        tmp = ".gt-carry-%s.tmp" % secrets.token_hex(8)
        fd = os.open(self._p(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL | O_NOFOLLOW | O_BINARY, 0o600, **self._kw())
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
                if hasattr(os, "fchmod"):
                    os.fchmod(fh.fileno(), mode & 0o7777)
        except BaseException:
            self.unlink(tmp)
            raise
        if not hasattr(os, "fchmod"):
            os.chmod(self._p(tmp), mode & 0o7777)
        return tmp

    def commit(self, tmp):
        if self.fd is not None:
            os.rename(tmp, self.leaf, src_dir_fd=self.fd, dst_dir_fd=self.fd)
        else:
            os.replace(self._p(tmp), self._p(self.leaf))

    def unlink(self, leaf=None):
        try:
            os.unlink(self._p(leaf or self.leaf), **self._kw())
        except FileNotFoundError:
            pass

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


def _rmdirs(target, created):
    for rel in reversed(created):
        try:
            os.rmdir(os.path.join(str(target), *rel.split("/")))
        except OSError:
            pass


def work_sha(sandbox, base_sha):
    """-> the sha of the work tree as it is now (the candidate), hashed as base_sha is. Refused when the work tree
    holds a link, a special file or an unsafe name (carry-back would refuse it too)."""
    root, info = metadata(sandbox)
    _check_base(root, info, base_sha)
    current, wskip = collect(root / WORK, info["exclude"])
    if wskip:
        raise Refused("the work tree holds links, special files or unsafe names")
    return digest(current, info["exclude"], info["source_file"])


def compared_candidate(sandbox, base_sha, cmp):
    """Fix pass 3 (NEW-7): -> the work tree's sha (the candidate, hashed as work_sha is) when the work tree of SANDBOX
    (a test copy) holds exactly what one `compare` showed, else Refused. CMP is that compare's own output: the
    sandbox it compared against, the PATH it read, its base_sha, its work_sha and its `changed` list.
      * PATH, read again now, still hashes to compare's work_sha (nothing was written after compare read it);
      * the files that differ from the test copy's start are exactly compare's `changed` (mapped under PATH): a file
        compare never showed -- a sibling of a file target, an excluded path -- is refused, not carried;
      * each of those files started, in the test copy, as compare's own snapshot had it, so the patch shown is the
        whole change, and each holds now the bytes compare read.
    Carry-back is then bound to this sha (--candidate-sha), so what it writes is what the patch showed."""
    keys = ("sandbox", "path", "base_sha", "work_sha")
    if not (isinstance(cmp, dict) and all(isinstance(cmp.get(k), str) for k in keys)
            and isinstance(cmp.get("changed"), list) and all(isinstance(c, str) for c in cmp["changed"])):
        raise Refused("the compare step's output is not one compare wrote")
    root, info = metadata(sandbox)
    tbase = _check_base(root, info, base_sha)
    sroot, sinfo = metadata(cmp["sandbox"])
    sbase = _check_base(sroot, sinfo, cmp["base_sha"])
    if os.path.islink(cmp["path"]):
        raise Refused("the compared path is a link")
    work = (root / WORK).resolve(strict=True)
    p = Path(cmp["path"]).resolve(strict=True)
    if p != work and not _within(p, work):
        raise Refused("the compared path is not inside the test copy")
    if sinfo["source_file"] != p.is_file():
        raise Refused("the compared path is not the same kind (file or folder) as compare's snapshot")
    rel = p.relative_to(work).as_posix()
    seen, _s = collect(p, sinfo["exclude"], single_name=sinfo.get("source_name") if sinfo["source_file"] else None)
    if digest(seen, sinfo["exclude"], sinfo["source_file"]) != cmp["work_sha"]:
        raise Refused("the compared path changed after compare read it")
    current, wskip = collect(work, info["exclude"])
    if wskip:
        raise Refused("the work tree holds links, special files or unsafe names")

    def tkey(name):
        return rel if sinfo["source_file"] else (name if rel == "." else rel + "/" + name)
    data = lambda files, k: (files.get(k) or (None,))[0]          # noqa: E731
    differ = sorted(n for n in set(tbase) | set(current) if data(tbase, n) != data(current, n))
    shown = sorted({tkey(c) for c in cmp["changed"]})
    if differ != shown:
        extra = [n for n in differ if n not in shown] or [n for n in shown if n not in differ]
        raise Refused("the test copy's changes are not the ones compare showed: %s" % ", ".join(extra[:10]))
    for c in cmp["changed"]:
        k = tkey(c)
        if data(tbase, k) != data(sbase, c):
            raise Refused("compare's snapshot of %s is not how the test copy started" % c)
        if data(current, k) != data(seen, c):
            raise Refused("%s changed after compare read it" % c)
    return digest(current, info["exclude"], info["source_file"])


def carry_back(sandbox, target, base_sha, dry_run=False, candidate_sha=None):
    """Apply the sandbox's changes to TARGET. -> (result, exit). Refuses (exit 3) when TARGET no longer hashes to
    base_sha, or when any file it would touch changed between that check and its own write (each file is checked
    again just before the rename; the renames are rolled back if one fails). Only paths that were in the copied
    base, or new ones in the copied area, are ever written; excluded paths, links and special files never are."""
    root, info = metadata(sandbox)
    if base_sha is None:
        raise Refused("carry-back needs --base-sha: the sha `create` printed, kept by the caller")
    base = _check_base(root, info, base_sha)
    if not isinstance(target, (str, os.PathLike)) or os.path.islink(target):
        raise Refused("TARGET is a link; give the real path")
    tgt = Path(target).resolve(strict=True)
    _refuse_dangerous_root(tgt)
    if tgt == root or _within(tgt, root) or _within(root, tgt):
        raise Refused("TARGET and the sandbox overlap")
    single = info["source_file"]
    if single != tgt.is_file() or (not single and not tgt.is_dir()):
        raise Refused("TARGET is not the same kind (file or folder) as the source")
    tfiles, _tskip = collect(tgt, info["exclude"], single_name=info.get("source_name") if single else None)
    if digest(tfiles, info["exclude"], single) != base_sha:
        return {"error": "target changed", "carried": False}, 3
    current, wskip = collect(root / WORK, info["exclude"])
    if wskip:
        raise Refused("the work tree holds links, special files or unsafe names; nothing was carried: %s"
                      % ", ".join(s["path"] for s in wskip[:10]))
    if candidate_sha is not None:
        if not (isinstance(candidate_sha, str) and SHA_RE.fullmatch(candidate_sha)):
            raise Refused("--candidate-sha must be 64 lower-case hex digits")
        if digest(current, info["exclude"], info["source_file"]) != candidate_sha:
            raise Refused("the work tree changed since the candidate was reviewed; nothing was carried")
    plan = []
    for name in sorted(set(base) | set(current)):
        old, new = base.get(name), current.get(name)
        if old is not None and new is not None and old[0] == new[0]:
            continue
        plan.append((name, old, new))
    if single and any(n not in base or new is None for n, _o, new in plan):
        raise Refused("a single-file sandbox can only change that file")
    result = {"carried": False, "dry_run": bool(dry_run), "changed": [p[0] for p in plan],
              "added": [p[0] for p in plan if p[1] is None], "deleted": [p[0] for p in plan if p[2] is None]}
    created, dests, staged, done = [], {}, {}, []
    parent = tgt.parent if single else tgt
    modes = {}
    try:
        for name, old, new in plan:
            leafname = tgt.name if single else name
            try:
                dests[name] = _Dest(parent, leafname, create_dirs=(old is None and not dry_run), created=created)
            except TargetChanged:
                if not (dry_run and old is None):
                    raise
                dests[name] = None             # a dry run: the new file's folder would be made
        if dry_run:
            for name, old, _new in plan:
                d = dests[name]
                if d is None:
                    continue
                cur = d.read()
                if (old is None and (cur is not None or d.exists())) or (old is not None and (cur is None or cur[0] != old[0])):
                    return {"error": "target changed", "carried": False, "path": name}, 3
            return result, 0
        # stage every new content beside its destination first: nothing in TARGET changes yet. The mode of every
        # file there now is kept, a deleted one's too (a rollback restores it with its own mode)
        for name, old, new in plan:
            cur = dests[name].read() if old is not None else None
            if cur is not None:
                modes[name] = cur[1] & 0o7777
            if new is not None:
                mode = modes.get(name, 0o755 if new[1] else 0o644)
                modes[name] = mode
                staged[name] = dests[name].stage(new[0], mode)
        # check every destination once more, then rename (POSIX: through the parent's descriptor)
        for name, old, _new in plan:
            cur = dests[name].read()
            if (old is None and (cur is not None or dests[name].exists())) or \
                    (old is not None and (cur is None or cur[0] != old[0])):
                raise TargetChanged(name)
        for name, old, new in plan:
            if new is None:
                dests[name].unlink()
            else:
                dests[name].commit(staged.pop(name))
            done.append((name, old, new))
    except TargetChanged as e:
        _rollback(dests, done, modes)
        _cleanup(dests, staged)
        _rmdirs(parent, created)
        return {"error": "target changed", "carried": False, "path": str(e)}, 3
    except BaseException:
        _rollback(dests, done, modes)
        _cleanup(dests, staged)
        _rmdirs(parent, created)
        raise
    finally:
        for d in dests.values():
            if d is not None:
                d.close()
    result["carried"] = True
    return result, 0


def _cleanup(dests, staged):
    for name, tmp in staged.items():
        if dests.get(name) is not None:
            try:
                dests[name].unlink(tmp)
            except OSError:
                pass


def _rollback(dests, done, modes):
    for name, old, new in reversed(done):
        d = dests.get(name)
        if d is None:
            continue
        try:
            if old is None:
                d.unlink()
            else:
                d.commit(d.stage(old[0], modes.get(name, 0o755 if old[1] else 0o644)))
        except OSError:
            pass


# ---------------------------------------------------------------------------------------------------------------
# destroy
# ---------------------------------------------------------------------------------------------------------------

def _rmtree(path):
    def onerr(func, p, _exc):
        try:
            os.chmod(p, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
            func(p)
        except OSError:
            pass
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=onerr)
    else:
        shutil.rmtree(path, onerror=onerr)


def destroy(sandbox):
    root, _info = metadata(sandbox)
    _refuse_dangerous_root(root)
    _rmtree(root)            # rmtree removes links, never what they point at (POSIX: fd-based; Windows 3.8+: junctions)
    if root.exists():
        raise Refused("the sandbox could not be removed completely")
    return {"destroyed": str(root)}


# ---------------------------------------------------------------------------------------------------------------
# command line
# ---------------------------------------------------------------------------------------------------------------

class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise _Usage(message)


class _Usage(Exception):
    pass


def build_parser():
    p = _Parser(prog="gt_sandbox_copy.py")
    sub = p.add_subparsers(dest="action", required=True, parser_class=_Parser)
    c = sub.add_parser("create")
    c.add_argument("src")
    c.add_argument("--sandbox-root")
    c.add_argument("--exclude", action="append", default=[])
    r = sub.add_parser("run")
    r.add_argument("--timeout", type=float, default=600)
    r.add_argument("sandbox")
    r.add_argument("command", nargs=argparse.REMAINDER)
    d = sub.add_parser("diff")
    d.add_argument("sandbox")
    d.add_argument("--base-sha", required=True)
    b = sub.add_parser("carry-back")
    b.add_argument("sandbox")
    b.add_argument("target")
    b.add_argument("--base-sha", required=True)
    b.add_argument("--candidate-sha")
    b.add_argument("--dry-run", action="store_true")
    m = sub.add_parser("compare")
    m.add_argument("sandbox")
    m.add_argument("path")
    m.add_argument("--base-sha", required=True)
    x = sub.add_parser("destroy")
    x.add_argument("sandbox")
    return p


def main(argv=None):
    try:
        args = build_parser().parse_args(argv)
    except _Usage as e:
        print(json.dumps({"error": "usage: %s" % e}))
        return 2
    try:
        status = 0
        if args.action == "create":
            result = create(args.src, args.sandbox_root, args.exclude)
        elif args.action == "run":
            cmd, timeout = list(args.command), args.timeout
            while cmd and cmd[0] != "--" and cmd[0].startswith("--timeout"):     # `run SANDBOX --timeout S -- CMD`
                if cmd[0] == "--timeout" and len(cmd) > 1:
                    timeout, cmd = cmd[1], cmd[2:]
                elif cmd[0].startswith("--timeout="):
                    timeout, cmd = cmd[0].split("=", 1)[1], cmd[1:]
                else:
                    raise Refused("--timeout needs a number")
                try:
                    timeout = float(timeout)
                except ValueError:
                    raise Refused("--timeout needs a number")
            if cmd and cmd[0] == "--":
                cmd = cmd[1:]
            result = run(args.sandbox, cmd, timeout)
            status = result["exit"] if 0 <= result["exit"] <= 255 else 1
        elif args.action == "diff":
            result = changes(args.sandbox, args.base_sha)
        elif args.action == "compare":
            result = compare(args.sandbox, args.path, args.base_sha)
            result.pop("patch", None)            # the patch is in the file; stdout stays one short JSON line
        elif args.action == "carry-back":
            result, status = carry_back(args.sandbox, args.target, args.base_sha, args.dry_run, args.candidate_sha)
        else:
            result = destroy(args.sandbox)
        print(json.dumps(result))
        return status
    except Refused as exc:
        print(json.dumps({"error": str(exc)}))
        return 1
    except Exception as exc:                      # noqa: BLE001 -- never a traceback, never file contents
        print(json.dumps({"error": "failed (%s)" % type(exc).__name__}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
