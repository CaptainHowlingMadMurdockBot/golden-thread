#!/usr/bin/env python3
"""dart_check.py -- restart DART jobs whose process is gone. launchd runs it at login and every minute
(com.goldenthread.dart-check.plist); it looks once and exits. It is not a service and holds no state of its own.

A job (dart_jobs) is restarted when it has not ended and nobody holds its lock: the session ended, the Mac rebooted or
the process was killed. `dart_step.py --resume ID` then starts, detached, with its output in the job's resume.log.
A job whose lock is held but whose heartbeat has stopped is named and left alone: nothing is killed here.

Backstop for parked builds: when `dart_drive.py status` names a dart-build or dart-build-item run that waits on a
job, one `dart_drive.py tick` is started, detached, with its output in the drive log."""
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True
import dart_jobs as J  # noqa: E402

LOG = os.path.join(J.state_dir(), "jobs.jsonl")
STALE_S = 2400           # the job beats between calls; the longest single call is 1800 s
MAX_STARTS = 20          # a job that dies this often is closed, so it cannot be restarted for ever
STATUS_TIMEOUT_S = 120   # how long `dart_drive.py status` may take
BUILD_KINDS = ("dart-build", "dart-build-item")


def start(argv, log):
    with open(log, "ab") as out:
        subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=out, start_new_session=True)


def check(root=None, start=start):
    root = root or J.ROOT
    try:
        names = sorted(os.listdir(root))
    except FileNotFoundError:
        names = []
    for name in names:
        if not os.path.isfile(os.path.join(root, name, "run.json")):
            continue
        try:
            one(J.Job(name, root), root, start)
        except Exception as e:                       # noqa: BLE001 -- one bad job folder never stops the others
            print("%s: not checked (%s)" % (name, type(e).__name__))
    try:
        tick(start)
    except Exception as e:                           # noqa: BLE001 -- the backstop never changes what check does
        print("drive tick: not checked (%s: %s)" % (type(e).__name__, e))


def _is_build_run(run):
    run = os.path.normpath(str(run))
    parent = os.path.basename(os.path.dirname(run))
    base = os.path.basename(run)
    return parent in BUILD_KINDS or any(base == k or base.startswith(k + "-") for k in BUILD_KINDS)


def tick(start):
    """Start one detached `dart_drive.py tick` when a followed build run waits on a job."""
    home = os.path.abspath(os.path.expanduser(os.environ.get("HOME") or "~"))
    drive = os.path.join(HERE, "dart_drive.py")
    child = subprocess.run([sys.executable, "-B", drive, "status", "--home", home],
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           encoding="utf-8", errors="replace", timeout=STATUS_TIMEOUT_S)
    lines = [line for line in (child.stdout or "").splitlines() if line.strip()]
    if child.returncode != 0 or not lines:
        print("drive tick: status failed (exit %s)" % child.returncode)
        return
    answer = json.loads(lines[-1])
    waiting = answer.get("job") if isinstance(answer, dict) else None
    parked = [entry for entry in waiting if isinstance(entry, dict) and _is_build_run(entry.get("run", ""))] \
        if isinstance(waiting, list) else []
    if not parked:
        return
    log = os.path.join(home, ".claude", "golden-thread", "state", "dart-drive.log")
    os.makedirs(os.path.dirname(log), exist_ok=True)
    print("drive tick: %d parked build run(s), starting a tick" % len(parked))
    start([sys.executable, "-B", drive, "tick", "--home", home], log)


def one(job, root, start):
    if job.done():
        return
    held = J.lock(job.id, root)
    if held is None:
        try:
            quiet = time.time() - os.path.getmtime(job.path("heartbeat"))
        except OSError:
            return
        if quiet > STALE_S:
            print("%s: running but no heartbeat for %d s (left alone)" % (job.id, quiet))
        return
    try:
        if job.done():                               # it ended between the first look and the lock
            return
        options = job.options()
        starts = int(options.get("starts") or 0)
        if starts >= MAX_STARTS:
            result = "stopped: given up after %d restarts" % starts
            job.finish(result, 1)
            os.makedirs(os.path.dirname(LOG), exist_ok=True)
            with open(LOG, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M"), "name": options.get("name"),
                                     "job_id": job.id, "rounds": [], "result": result}) + "\n")
            print("%s: %s" % (job.id, result))
            return
        job.update(starts=starts + 1)
        python = sys.executable
    finally:
        held.close()                                 # the job takes it itself
    print("%s: restarting (%d)" % (job.id, starts + 1))
    start([python, "-B", os.path.join(HERE, "dart_step.py"), "--resume", job.id], job.path("resume.log"))


if __name__ == "__main__":
    check()
