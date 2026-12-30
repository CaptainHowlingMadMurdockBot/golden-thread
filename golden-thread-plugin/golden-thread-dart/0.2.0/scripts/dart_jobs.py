#!/usr/bin/env python3
"""One DART job's identity and state on disk, so a job killed by a session end or a reboot can be taken up again.

~/.gt-scratch/keep/dart/run/<id>.lock    one run at a time (flock; the kernel drops it when the process dies)
~/.gt-scratch/keep/dart/run/<id>/        job.json (the job file's bytes), run.json (what a restart needs), heartbeat,
                                         replies/<n> and <n>.verdict, pass/ (a passing change not yet landed or held),
                                         done.json (the job ended: it is never restarted)
Every write is a new file synced, renamed into place and its folder synced; new folders are synced into their parents."""
import fcntl
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time

def state_path():
    return os.environ.get("DART_STATE") or os.path.join(os.path.expanduser("~"), ".gt-scratch/keep/dart")


# The job log, named once. Readers read OLD_LOG first, then LOG.
LOG = os.path.join(state_path(), "jobs.jsonl")
OLD_LOG = os.path.join(os.path.expanduser("~"), "gt-worktrees/tools/jobs.jsonl")


def state_dir():
    d = state_path()
    os.makedirs(d, mode=0o700, exist_ok=True)
    return d


ROOT = os.path.join(os.path.expanduser("~"), ".gt-scratch/keep/dart/run")
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}\Z")      # the ticket module's own rule
BEAT_S = 30.0
MAX_GRADES = 3          # gradings of one saved reply that end with no verdict before it is given up
MAX_CRASHES = 3         # runs that died of an exception before the job is closed
STALE_S = 3 * BEAT_S
SILENT_S = 600.0
MAX_RESUMES = 3
RESUME_GAP_S = 30.0


def job_id(name, raw, tree=""):
    """`<name>.<12 hex of the job file's bytes>`. `tree` is mixed in only for a job file that does not name its own."""
    jid = "%s.%s" % (name, hashlib.sha256(raw + (b"\0" + tree.encode() if tree else b"")).hexdigest()[:12])
    if not ID.match(jid):
        raise ValueError("a job name is letters, digits, dots and hyphens, at most 60 of them")
    return jid


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def makedirs(path):
    """mkdir -p, 0700, every new folder synced into its parent."""
    if os.path.isdir(path):
        return
    parent = os.path.dirname(path)
    makedirs(parent)
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        return
    sync_dir(parent)


def write(path, data):
    makedirs(os.path.dirname(path))
    tmp = "%s.tmp%d" % (path, os.getpid())
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as fh:
        fh.write(data if isinstance(data, bytes) else json.dumps(data).encode("utf-8"))
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    sync_dir(os.path.dirname(path))


def publish(path, data):
    """Write `data` (bytes, or a dict as JSON) at `path` only when nothing is there: a temp file synced, linked to the
    name (the link fails when it exists), the temp removed, the folder synced. -> True when this call wrote it."""
    dirname = os.path.dirname(path)
    makedirs(dirname)
    tmp = "%s.tmp%d-%s" % (path, os.getpid(), secrets.token_hex(4))
    raw = data if isinstance(data, bytes) else json.dumps(data).encode("utf-8")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with open(fd, "wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.link(tmp, path)
        except FileExistsError:
            return False
        sync_dir(dirname)
        return True
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass


def load(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def lock(jid, root=None):
    """-> the held lock file (close it to release), or None when another run holds it."""
    root = root or ROOT
    makedirs(root)
    fh = open(os.path.join(root, jid + ".lock"), "a")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    return fh


class Job:
    def __init__(self, jid, root=None):
        if not ID.match(jid):
            raise ValueError("not a job id: %r" % jid)
        self.id, self.dir = jid, os.path.join(root or ROOT, jid)

    def path(self, *parts):
        return os.path.join(self.dir, *parts)

    # -- admission and end --------------------------------------------------------------------------------------
    def admit(self, raw, options):
        write(self.path("job.json"), raw)
        write(self.path("run.json"), dict(self.options(), **options))

    def options(self):
        return load(self.path("run.json")) or {}

    def update(self, **values):
        write(self.path("run.json"), dict(self.options(), **values))

    def done(self):
        return load(self.path("done.json"))

    def finish(self, result, code):
        """-> True when this call wrote done.json; False when one was there already (it is left as it was)."""
        return publish(self.path("done.json"), {"result": result, "code": code, "at": time.strftime("%Y-%m-%d %H:%M")})

    def crashed(self):
        """Count an exception crash; -> True on the MAX_CRASHES-th crash."""
        n = int(self.options().get("crashes") or 0) + 1
        self.update(crashes=n)
        return n >= MAX_CRASHES

    # -- replies ------------------------------------------------------------------------------------------------
    def replies(self):
        """-> [(n, the saved reply, its verdict or None)] in order."""
        try:
            names = os.listdir(self.path("replies"))
        except FileNotFoundError:
            return []
        out = []
        for n in sorted(int(x) for x in names if x.isdigit()):
            got = load(self.path("replies", str(n)))
            if got is not None:
                out.append((n, got, load(self.path("replies", "%d.verdict" % n))))
        return out

    def save_reply(self, record):
        """Before it is graded. -> its number."""
        n = max([x[0] for x in self.replies()] or [0]) + 1
        write(self.path("replies", str(n)), record)
        return n

    def save_verdict(self, n, verdict):
        write(self.path("replies", "%d.verdict" % n), verdict)

    def pending(self):
        """-> (n, record) of a reply with no verdict that may still be graded, else None."""
        for n, record, verdict in self.replies():
            if verdict is None and int(record.get("grades") or 0) < MAX_GRADES:
                return n, record
        return None

    def grading(self, n):
        """Count a grading before it starts: one that ends with no verdict, or kills the run, is not tried for ever."""
        record = load(self.path("replies", str(n)))
        write(self.path("replies", str(n)), dict(record, grades=int(record.get("grades") or 0) + 1))

    # -- heartbeat ------------------------------------------------------------------------------------------------
    def beat(self):
        write(self.path("heartbeat"), {"pid": os.getpid(), "at": time.time()})


def launch(jid, argv, cwd, out, root=None):
    """Start argv as its own process and return its pid."""
    job = Job(jid, root)
    makedirs(os.path.dirname(os.path.abspath(out)))
    fh = open(out, "ab")
    try:
        p = subprocess.Popen(
            argv, cwd=cwd, start_new_session=True,
            stdin=subprocess.DEVNULL, stdout=fh,
            stderr=subprocess.STDOUT, close_fds=True,
        )
        job.update(argv=list(argv), cwd=cwd, out=out, launched_at=time.time())
    finally:
        fh.close()
    return p.pid


def progress_age(jid, root=None, now=None):
    """Seconds since the newest sign of life, or None when there is none."""
    job = Job(jid, root)
    now = time.time() if now is None else now
    paths = [job.path("heartbeat")]
    out = job.options().get("out")
    if out:
        paths.append(out)
    replies = job.path("replies")
    if os.path.isdir(replies):
        for dirname, _, names in os.walk(replies):
            paths.extend(os.path.join(dirname, name) for name in names)

    newest = None
    for path in paths:
        try:
            modified = os.path.getmtime(path)
        except OSError:
            continue
        newest = modified if newest is None else max(newest, modified)
    return None if newest is None else now - newest


def state(jid, root=None, now=None):
    """One word: done, running, silent, dead, never-launched."""
    job = Job(jid, root)
    if os.path.exists(job.path("done.json")):
        return "done"
    if "argv" not in job.options():
        return "never-launched"

    held = lock(jid, root)
    if held is not None:
        try:
            # Completion may have been published just before the worker released its lock.
            return "done" if os.path.exists(job.path("done.json")) else "dead"
        finally:
            held.close()

    age = progress_age(jid, root, now)
    return "silent" if age is not None and age > SILENT_S else "running"


def resume_gate(jid, root=None, now=None):
    """The one place a dead job is started again. Returns a (word, pid_or_None) tuple."""
    now = time.time() if now is None else now
    current = state(jid, root, now)
    if current != "dead":
        return current, None

    root = root or ROOT
    makedirs(root)
    gate = open(os.path.join(root, jid + ".gate"), "a")
    try:
        try:
            fcntl.flock(gate, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return "gate-busy", None

        current = state(jid, root, now)
        if current != "dead":
            return current, None

        job = Job(jid, root)
        options = job.options()
        resumed_at = options.get("resumed_at")
        if resumed_at is not None and now - resumed_at < RESUME_GAP_S:
            return "too-soon", None

        n = int(options.get("resumes") or 0)
        if n >= MAX_RESUMES:
            job.finish("died %d times: not started again" % n, 1)
            return "closed", None

        job.update(resumes=n + 1, resumed_at=now)
        pid = launch(jid, options["argv"], options["cwd"], options["out"], root)
        return "resumed", pid
    finally:
        gate.close()


def sweep(root=None, now=None):
    """Run resume_gate on every job folder under root. Returns a dict jid -> word."""
    root = root or ROOT
    try:
        names = os.listdir(root)
    except FileNotFoundError:
        return {}

    words = {}
    for jid in names:
        if ID.match(jid) and os.path.isdir(os.path.join(root, jid)):
            words[jid] = resume_gate(jid, root, now)[0]
    return words


def watch(root=None, every_s=15.0, stop=None):
    """Loop: sweep, write the monitor file, sleep. Never signals, kills or stops a job."""
    root = root or ROOT
    while True:
        if callable(stop) and stop():
            return
        words = sweep(root)
        write(
            os.path.join(root, "monitor.json"),
            {"pid": os.getpid(), "at": time.time(), "jobs": words},
        )
        time.sleep(every_s)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "sweep":
        root = os.environ.get("DART_JOBS_ROOT") or ROOT
        print(json.dumps(sweep(root)))
    elif len(sys.argv) > 1 and sys.argv[1] == "watch":
        watch()
