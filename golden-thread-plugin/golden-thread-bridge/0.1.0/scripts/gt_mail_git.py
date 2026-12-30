"""gt_mail_git: a MailSync transport that keeps the sealed mail files on one branch of a git remote.

Plain `git` only. The branch is always a single commit without a parent, replaced by compare-and-swap.
"""
import functools
import os
import random
import re
import signal
import subprocess
import sys
import time

try:
    import gt_bridge
except ImportError:
    _here = os.path.dirname(os.path.abspath(__file__))
    if _here not in sys.path:
        sys.path.insert(0, _here)
    import gt_bridge

BRANCH = "gt-session-mail"
MAX_ENTRIES = 5000
MAX_BLOB = 1024 * 1024
TRIES = 6

_REF = "refs/heads/" + BRANCH
_TIP = "refs/gt/tip"
_DIR = r"mail/[a-z0-9][a-z0-9-]{0,31}"
_DIR_RE = re.compile(_DIR, re.ASCII)
_FILE_RE = re.compile(_DIR + r"/\d{8}T\d{6}Z-[0-9a-f]{8}\.enc", re.ASCII)
_SHA_RE = re.compile(r"[0-9a-f]{40,64}")
_KEEP_ENV = ("GIT_SSH", "GIT_SSH_COMMAND", "GIT_CONFIG_NOSYSTEM")
_OTHER = "the branch holds other files; it is not touched"
_IDENT = "[user]\n\tname = gt-session-mail\n\temail = gt-session-mail@localhost\n"


class GitError(Exception):
    rate = False

    def __init__(self, text="", conflict=False):
        super().__init__(text)
        self.conflict = conflict


def _noted(method):
    """A public method: keeps the text of its GitError (not a conflict) in self.trouble."""
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        try:
            value = method(self, *args, **kwargs)
        except GitError as exc:
            if not exc.conflict:
                self.trouble = str(exc)
            raise
        self.trouble = None
        return value
    return wrapper


class GitTransport:
    def __init__(self, url, workdir, timeout=20):
        if not isinstance(url, str) or not gt_bridge.good_url(url):
            raise ValueError("bad git url")
        self._url = url
        self.workdir = os.path.abspath(workdir)
        self.timeout = timeout
        self._down = False
        self.trouble = None  # the text of the latest GitError (not a conflict) of a public method
        self._tip = None
        self._files = None  # None: no view yet; else {path: (sha, size)}

    def __repr__(self):
        return "<GitTransport branch=%s>" % BRANCH

    # ------------------------------------------------------------ running git

    def _gate(self, step):
        if self._down:
            raise GitError("%s: the remote failed earlier and is not tried again" % step)
        if not gt_bridge.remote_local(self._url) and not gt_bridge.mc_remote_ok()[0]:
            raise GitError("%s: %s" % (step, gt_bridge.MC_REMOTE_LINE))

    def _run(self, step, args, data=b"", remote=False, where=None):
        if remote:
            self._gate(step)
        env = {k: v for k, v in os.environ.items()
               if not k.startswith("GIT_") or k in _KEEP_ENV}
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["LC_ALL"] = "C"
        try:
            argv = gt_bridge.git_cmd(list(args), where or self.workdir)
            p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, env=env, start_new_session=True)
        except (OSError, ValueError):
            if remote:
                self._down = True
            raise GitError("%s: git could not be started" % step) from None
        try:
            out, _err = p.communicate(data, timeout=self.timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                pass
            try:
                p.communicate()
            except Exception:
                pass
            if remote:
                self._down = True
            raise GitError("%s: timed out" % step) from None
        return p.returncode, out or b""

    def _local(self, step, args, data=b"", where=None):
        rc, out = self._run(step, args, data, where=where)
        if rc != 0:
            raise GitError("%s failed" % step)
        return out

    def _remote(self, step, args):
        rc, out = self._run(step, args, remote=True)
        if rc != 0:
            self._down = True
            raise GitError("%s failed" % step)
        return out

    def _sha(self, step, args, data=b""):
        sha = self._local(step, args, data).decode("ascii", "replace").strip()
        if _SHA_RE.fullmatch(sha) is None:
            raise GitError("%s gave no object name" % step)
        return sha

    @staticmethod
    def _path(path, pattern):
        if not isinstance(path, str) or pattern.fullmatch(path) is None:
            raise GitError("bad mail path")
        return path

    # ------------------------------------------------------------ the view

    def _init(self):
        try:
            os.makedirs(self.workdir, mode=0o700, exist_ok=True)
        except OSError:
            raise GitError("init: no work folder") from None
        try:
            os.chmod(self.workdir, 0o700)
        except OSError:
            pass
        if os.path.exists(os.path.join(self.workdir, "HEAD")):
            return
        self._local("init", ["init", "-q", "--bare", "--", self.workdir],
                    where=os.path.dirname(self.workdir))
        try:
            with open(os.path.join(self.workdir, "config"), "a", newline="\n") as f:
                f.write(_IDENT)
        except OSError:
            pass

    def _read_tree(self, tip):
        out = self._local("ls-tree", ["ls-tree", "-r", "-l", "-z", tip])
        files = {}
        entries = [e for e in out.split(b"\0") if e]
        if len(entries) > MAX_ENTRIES:
            raise GitError(_OTHER)
        for entry in entries:
            try:
                meta, raw = entry.split(b"\t", 1)
                mode, kind, sha, size = meta.decode("ascii").split()
                path = raw.decode("ascii")
                size = int(size)
            except ValueError:
                raise GitError(_OTHER) from None
            if (mode != "100644" or kind != "blob" or _SHA_RE.fullmatch(sha) is None
                    or _FILE_RE.fullmatch(path) is None):
                raise GitError(_OTHER)
            files[path] = (sha, size)
        return files

    def _refresh(self):
        self._gate("ls-remote")
        self._init()
        out = self._remote("ls-remote", ["ls-remote", "--", self._url, _REF])
        sha = None
        for line in out.decode("ascii", "replace").splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[1] == _REF and _SHA_RE.fullmatch(parts[0]):
                sha = parts[0]
                break
        if sha is None:
            self._tip, self._files = None, {}
            return
        if self._files is not None and sha == self._tip:
            return
        self._tip, self._files = None, None
        self._remote("fetch", ["fetch", "-q", "--no-tags", "--depth", "1", "--", self._url,
                               "+%s:%s" % (_REF, _TIP)])
        tip = self._sha("rev-parse", ["rev-parse", _TIP])
        files = self._read_tree(tip)
        self._tip, self._files = tip, files

    # ------------------------------------------------------------ reading

    @_noted
    def list_dir(self, path):
        prefix = self._path(path, _DIR_RE) + "/"
        self._refresh()
        return sorted((p[len(prefix):], sha, size) for p, (sha, size) in self._files.items()
                      if p.startswith(prefix))

    @_noted
    def get(self, path):
        self._path(path, _FILE_RE)
        if self._files is None:
            self._refresh()
        entry = self._files.get(path)
        if entry is None:
            return None
        sha, size = entry
        if size > MAX_BLOB:
            raise GitError("the file is too large")
        data = self._local("cat-file", ["cat-file", "blob", sha])
        if len(data) > MAX_BLOB:
            raise GitError("the file is too large")
        return data, sha

    # ------------------------------------------------------------ writing

    def _tree(self, files):
        if not files:
            return self._sha("mktree", ["mktree"], b"")
        folders = {}
        for path, (sha, _size) in files.items():
            _mail, endpoint, name = path.split("/")
            folders.setdefault(endpoint, []).append((name, sha))
        lines = []
        for endpoint in sorted(folders):
            body = "".join("100644 blob %s\t%s\0" % (sha, name)
                           for name, sha in sorted(folders[endpoint]))
            sub = self._sha("mktree", ["mktree", "-z"], body.encode("ascii"))
            lines.append("040000 tree %s\t%s\0" % (sub, endpoint))
        mail = self._sha("mktree", ["mktree", "-z"], "".join(lines).encode("ascii"))
        return self._sha("mktree", ["mktree", "-z"], ("040000 tree %s\tmail\0" % mail).encode("ascii"))

    def _write(self, path, change, message):
        """change(files) edits the copy and returns (push?, value); it raises on a conflict."""
        self._path(path, _FILE_RE)
        self._gate("push")
        if self._files is None:
            self._refresh()
        message = message if isinstance(message, str) and message else "mail"
        for attempt in range(TRIES):
            if attempt:
                time.sleep(random.uniform(0, 0.3))
            files = dict(self._files)
            old = self._tip
            push, value = change(files)
            if not push:
                return value
            tree = self._tree(files)
            commit = self._sha("commit-tree", ["commit-tree", tree, "-m", message])
            rc, _out = self._run("push", ["push", "-q",
                                          "--force-with-lease=%s:%s" % (_REF, old or ""),
                                          "--", self._url, "%s:%s" % (commit, _REF)],
                                 remote=True)
            if rc == 0:
                self._tip, self._files = commit, files
                return value
            self._refresh()
            if self._tip == old:
                self._down = True
                raise GitError("push failed")
        raise GitError("push: the branch kept changing; given up")

    @_noted
    def put(self, path, data, sha=None, message=""):
        if isinstance(data, str):
            data = data.encode("utf-8")
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise GitError("bad data")
        data = bytes(data)

        def change(files):
            cur = files.get(path)
            if cur is not None and (sha is None or cur[0] != sha):
                raise GitError("conflict: the file is there with another sha", conflict=True)
            blob = self._sha("hash-object", ["hash-object", "-w", "--stdin"], data)
            files[path] = (blob, len(data))
            return True, blob

        return self._write(path, change, message)

    @_noted
    def delete(self, path, sha, message=""):
        def change(files):
            cur = files.get(path)
            if cur is None:
                return False, None
            if cur[0] != sha:
                raise GitError("conflict: the file is there with another sha", conflict=True)
            del files[path]
            return True, None

        return self._write(path, change, message)
