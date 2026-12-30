#!/usr/bin/env python3
"""Show a DART build run from dart_item.py in the console jobs list.

job_track.py --title T --pid PID --out RUNFILE [--project golden-thread]
Creates a gt_job entry (queued), moves it to building, then done or failed when PID exits.
done = the run output holds a `committed` result line for the row; failed otherwise (why = last result line).
"""
import argparse, glob, os, re, subprocess, sys, time
from pathlib import Path


def job_scripts():
    """The folder holding gt_job.py: GT_HOOKS, the hooks folder, the newest installed gt release, then the source tree."""
    home = os.path.expanduser("~")
    hooks = os.path.join(home, ".claude/golden-thread/hooks")
    root = os.path.abspath(__file__)
    for _ in range(4):
        root = os.path.dirname(root)
    folders = [os.environ.get("GT_HOOKS") or "", hooks]
    for pattern in (os.path.join(glob.escape(home), ".claude/plugins/cache/*/gt/*/scripts"),
                    os.path.join(glob.escape(root), "golden-thread/*/scripts")):
        found = [(p.split(os.sep)[-2], p) for p in glob.glob(pattern)]
        found = [([int(n) for n in v.split(".")], p) for v, p in found if re.fullmatch(r"[0-9]+(\.[0-9]+)*", v)]
        folders += [p for _, p in sorted(found, reverse=True)]
    return next((f for f in folders if f and os.path.isfile(os.path.join(f, "gt_job.py"))), hooks)


SCRIPTS = job_scripts()
sys.path.insert(0, SCRIPTS)
import gt_job as J  # noqa: E402


def move(job_dir, status, new, why):
    old = status["state"]
    status.update(state=new, why=why[:200], updated=J.now_iso())
    J.save_status(job_dir, status)
    J.log_change(job_dir, old, new, why[:200])


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--title", required=True)
    ap.add_argument("--pid", type=int, required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--project", default="golden-thread")
    a = ap.parse_args()
    ns = argparse.Namespace(project=a.project, text="DART build: %s (run output %s)" % (a.title, a.out))
    from io import StringIO
    import contextlib
    buf = StringIO()
    with contextlib.redirect_stdout(buf):
        J.cmd_new(ns)
    job_id = int(re.search(r"job (\d+)", buf.getvalue()).group(1))
    job_dir = J.get_root() / str(job_id)
    status = J.json.load(open(job_dir / J.STATUS_FILE)) if hasattr(J, "json") else __import__("json").load(open(job_dir / "status.json"))
    status["worker"] = "dart"
    move(job_dir, status, "planning", "DART build started")
    move(job_dir, status, "building", "DART build running: " + a.title)
    print("job %d registered for %s" % (job_id, a.title), flush=True)
    while alive(a.pid):
        time.sleep(15)
    text = open(a.out, encoding="utf-8", errors="replace").read() if os.path.exists(a.out) else ""
    lines = [l for l in text.splitlines() if "\t" in l]
    last = lines[-1] if lines else "no result line"
    move(job_dir, status, "validating", "build ended; reading the result")
    if "\tcommitted\t" in last:
        move(job_dir, status, "done", last.replace("\t", " "))
        (job_dir / J.RESULT_MD).write_text(text[-4000:], encoding="utf-8")
    else:
        move(job_dir, status, "failed", last.replace("\t", " "))
        (job_dir / J.RESULT_MD).write_text(text[-4000:], encoding="utf-8")
    print("job %d: %s" % (job_id, status["state"]))


if __name__ == "__main__":
    main()
