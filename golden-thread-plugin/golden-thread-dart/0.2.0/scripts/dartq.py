#!/usr/bin/env python3
"""dartq.py: a thin master for long builds. It starts, watches and reaps jobs and does nothing else.

  dartq.py submit TITLE OUT [--lock NAME] [--cwd DIR] [--plain] [--after TITLE[,TITLE]] -- COMMAND...   queue a build
  dartq.py start                                                              start the master detached (no-op if alive)
  dartq.py status                                                             master, queued, running, finished
  dartq.py master                                                             the loop (use `start`)
  dartq.py pause | resume                                                     hold new jobs / let them start again
A job submitted with --after TITLE[,TITLE] starts only after each named job has committed.
A job that printed "BUILD DID NOT COMMIT" for a transient cause (a timeout, no engine, a locked route, a review that
gave no verdict) is queued again up to twice, 15 minutes apart; any other failure leaves needs-fix/<title>.json with
the cause.

Each build runs in its OWN session (parent: launchd), through run_tracked.py (which registers the gt_job and marks
it done/failed) unless --plain. A build never depends on the master, the master never depends on a Claude session:
kill either and the builds keep running; restart the master and it re-adopts them from running/*.json.
--lock NAME: only one running job per lock (rows that edit the same file go one at a time).
"""
import json, os, subprocess, sys, time, uuid
from pathlib import Path

ROOT = Path(os.environ.get("DARTQ_ROOT") or (Path.home() / ".gt-scratch" / "dartq" if os.path.isdir(Path.home() / ".gt-scratch" / "dartq") else Path.home() / ".claude" / "golden-thread" / "state" / "dart" / "queue"))
Q, R, F = ROOT / "queue", ROOT / "running", ROOT / "finished"
HB = ROOT / "master.hb"
TRACK = str(Path(os.path.realpath(__file__)).parent / "run_tracked.py")
MAXRUN = int(os.environ.get("DARTQ_MAX", "8"))
NEEDS = ROOT / "needs-fix"
PAUSE = ROOT / "paused"        # `dartq.py pause` creates it: no new job starts; running ones finish. `resume` removes it.
RERUNS = 2                     # a failure with a transient cause is queued again at most this many times
RETRY_AFTER = 900              # seconds before such a rerun may start
FAILED = "BUILD DID NOT COMMIT"
# "review gave no verdict" (the reviewer's plan was out of tokens or did not answer) is a passing cause, not a build
# fault; it is first so it is the cause reported. "review HOLD three times" and a secrets-scan refusal are NOT transient.
TRANSIENT = ("review gave no verdict", "timed out", "no engine", "engine_config", "broker_unavailable", "lotr_locked",
             "connection", "rate limit", "usage limit", "overloaded")
for d in (Q, R, F, NEEDS):
    d.mkdir(parents=True, exist_ok=True)


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def master_pid():
    try:
        hb = json.loads(HB.read_text())
        return hb["pid"] if alive(hb["pid"]) and time.time() - hb["t"] < 30 else None
    except Exception:
        return None


def load(p):
    try:
        return json.loads(p.read_text())
    except Exception:
        return None


def out_tail(spec, size=16384):
    try:
        with open(spec["out"], "rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - size))
            return fh.read().decode("utf-8", "replace")
    except Exception:
        return ""


def diagnose(text):
    """(failed, transient, cause) from the tail of a job's output. Only a job that printed the failure marker failed."""
    if FAILED not in text:
        return False, False, ""
    low = text.lower()
    for word in TRANSIENT:
        if word in low:
            return True, True, word
    return True, False, "needs a look: " + " ".join(text.split(FAILED)[0].split()[-30:])[-200:]


def after_state(after, queue=None, running=None, finished=None):
    """Return whether all prerequisite titles are ready, waiting, or blocked."""
    if not isinstance(after, list) or not all(isinstance(title, str) for title in after):
        return "ready", ""
    queue, running, finished = queue or Q, running or R, finished or F
    for title in after:
        for directory in (queue, running):
            for path in directory.glob("*.json"):
                spec = load(path)
                if spec and spec.get("title") == title:
                    return "wait", title
        matches = []
        for path in finished.glob("*.json"):
            spec = load(path)
            if spec and spec.get("title") == title:
                matches.append((path.stat().st_mtime, spec))
        if not matches:
            return "blocked", title + " was never submitted"
        spec = max(matches, key=lambda item: item[0])[1]
        if "\tcommitted\t" not in out_tail(spec):
            return "blocked", title + " did not commit"
    return "ready", ""


def after_finish(spec, queue=None, needs=None, now=None):
    """The fixer: a finished job that failed for a transient cause is queued again (at most RERUNS times, after
    RETRY_AFTER s); any other failure, or the last one, leaves a note in needs-fix/ for whoever fixes the build code."""
    queue, needs, now = queue or Q, needs or NEEDS, time.time() if now is None else now
    failed, transient, cause = diagnose(out_tail(spec))
    if not failed:
        return "ok"
    tries = int(spec.get("attempts", 0))
    if transient and tries < RERUNS:
        again = {k: v for k, v in spec.items() if k not in ("pid", "started", "ended")}
        again.update(id=uuid.uuid4().hex[:8], attempts=tries + 1, not_before=now + RETRY_AFTER, prior=spec.get("id"))
        (queue / (again["id"] + ".json")).write_text(json.dumps(again))
        return "requeued"
    note = dict(id=spec.get("id"), title=spec.get("title"), out=spec.get("out"), cause=cause, attempts=tries,
                at=time.strftime("%Y-%m-%d %H:%M:%S"))
    (needs / (str(spec.get("title")) + ".json")).write_text(json.dumps(note))
    return "needs-fix"


def child_env(spec, environ=None):
    """The environment for a build: the master's, with DARTQ_JOB set and CLAUDE_CODE_SESSION_ID that of the session
    that queued the job (spec['session']), or absent when the spec has none. Never the master's own session."""
    env = dict(os.environ if environ is None else environ)
    env.pop("CLAUDE_CODE_SESSION_ID", None)
    session = spec.get("session")
    if isinstance(session, str) and session:
        env["CLAUDE_CODE_SESSION_ID"] = session
    env["DARTQ_JOB"] = spec["id"]
    return env


def submit(a):
    i = a.index("--")
    title, out, opts, cmd = a[0], a[1], a[2:i], a[i + 1:]
    spec = dict(id=uuid.uuid4().hex[:8], title=title, out=out, cmd=cmd, cwd=os.getcwd(), plain="--plain" in opts, lock=None,
                session=os.environ.get("CLAUDE_CODE_SESSION_ID"))
    if "--lock" in opts:
        spec["lock"] = opts[opts.index("--lock") + 1]
    if "--cwd" in opts:
        spec["cwd"] = opts[opts.index("--cwd") + 1]
    if "--after" in opts:
        spec["after"] = [title for title in opts[opts.index("--after") + 1].split(",") if title]
    (Q / (spec["id"] + ".json")).write_text(json.dumps(spec))
    print("queued %s %s" % (spec["id"], title))
    if not master_pid():
        start()


def start():
    if master_pid():
        print("master alive pid %d" % master_pid())
        return
    p = subprocess.Popen([sys.executable, "-B", os.path.abspath(__file__), "master"], start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=open(ROOT / "master.log", "ab"), stderr=subprocess.STDOUT)
    print("master started pid %d" % p.pid)


def master():
    kids = {}
    while True:
        HB.write_text(json.dumps(dict(pid=os.getpid(), t=time.time())))
        for pid, p in list(kids.items()):
            if p.poll() is not None:
                kids.pop(pid)  # reap, no zombie
        run = {}
        for f in sorted(R.glob("*.json")):
            s = load(f)
            if s and alive(s["pid"]):
                run[f] = s
            else:
                if s:
                    s["ended"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    (F / f.name).write_text(json.dumps(s))
                    try:
                        after_finish(s)
                    except Exception as exc:
                        print("fixer: %s" % exc, flush=True)
                f.unlink(missing_ok=True)
        locks = {s["lock"] for s in run.values() if s.get("lock")}
        for f in sorted(Q.glob("*.json"), key=lambda x: x.stat().st_mtime):
            s = load(f)
            if not s:
                continue
            if s.get("after"):
                state, detail = after_state(s["after"])
                if state == "wait":
                    continue
                if state == "blocked":
                    note = dict(id=s.get("id"), title=s.get("title"), out=s.get("out"),
                                cause="prerequisite: " + detail,
                                attempts=int(s.get("attempts", 0)),
                                at=time.strftime("%Y-%m-%d %H:%M:%S"))
                    (NEEDS / (str(s.get("title")) + ".json")).write_text(json.dumps(note))
                    s["ended"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    (F / f.name).write_text(json.dumps(s))
                    f.unlink()
                    continue
            if len(run) >= MAXRUN or PAUSE.exists():
                break
            if s.get("not_before", 0) > time.time():
                continue
            if s.get("lock") and s["lock"] in locks:
                continue
            cmd = list(s["cmd"]) if s["plain"] else [sys.executable, "-B", TRACK, s["title"], s["out"], "--"] + list(s["cmd"])
            log = open(s["out"] + ".sup" if not s["plain"] else s["out"], "ab")
            p = subprocess.Popen(cmd, cwd=s["cwd"], start_new_session=True, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                 env=child_env(s))
            kids[p.pid] = p
            s.update(pid=p.pid, started=time.strftime("%Y-%m-%d %H:%M:%S"))
            (R / f.name).write_text(json.dumps(s))
            f.unlink()
            run[R / f.name] = s
            if s.get("lock"):
                locks.add(s["lock"])
        time.sleep(3)


def status():
    print("master:", master_pid() or "NOT RUNNING", "(paused)" if PAUSE.exists() else "")
    for label, d in (("queued", Q), ("running", R), ("finished (last 8)", F)):
        fs = sorted(d.glob("*.json"), key=lambda x: x.stat().st_mtime)[-8:]
        print("%s: %d" % (label, len(list(d.glob("*.json")))))
        for f in fs:
            s = load(f) or {}
            print("  %s pid=%s %s%s" % (s.get("id"), s.get("pid", "-"), s.get("title"), "  lock=" + s["lock"] if s.get("lock") else ""))


def pause(on):
    if on:
        PAUSE.write_text(time.strftime("%Y-%m-%d %H:%M:%S"))
    else:
        PAUSE.unlink(missing_ok=True)
    print("paused: new jobs wait; running ones finish" if on else "resumed")


if __name__ == "__main__":
    c = sys.argv[1] if len(sys.argv) > 1 else "status"
    {"submit": lambda: submit(sys.argv[2:]), "start": start, "master": master, "status": status,
     "pause": lambda: pause(True), "resume": lambda: pause(False)}[c]()
