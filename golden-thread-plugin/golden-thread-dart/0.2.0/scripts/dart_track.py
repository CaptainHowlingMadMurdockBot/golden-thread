#!/usr/bin/env python3
"""Track a DART build as a gt console job.

usage: dart_track.py [--project P] TITLE OUTFILE -- COMMAND...
"""
import argparse
import contextlib
import glob
import io
import os
import re
import subprocess
import sys
from pathlib import Path


def _version_key(path):
    name = os.path.basename(os.path.dirname(path))
    parts = []
    for field in name.split("."):
        m = re.match(r"\d+", field)
        parts.append(int(m.group(0)) if m else 0)
    return parts


def core_scripts(here=None):
    """Return the folder holding gt_job.py, or None."""
    if here is None:
        here = os.path.dirname(os.path.abspath(__file__))
    env = os.environ.get("GT_CORE_SCRIPTS")
    if env and os.path.isfile(os.path.join(env, "gt_job.py")):
        return os.path.realpath(env)
    base = os.path.join(here, "..", "..", "..")
    for name in ("golden-thread", "gt"):
        pattern = os.path.join(base, name, "*", "scripts")
        found = [p for p in glob.glob(pattern)
                 if os.path.isfile(os.path.join(p, "gt_job.py"))]
        if found:
            found.sort(key=_version_key)
            return os.path.realpath(found[-1])
    return None


def _load_gt_job():
    folder = core_scripts()
    if folder is None:
        raise RuntimeError("core scripts not found")
    if folder not in sys.path:
        sys.path.insert(0, folder)
    import gt_job
    return gt_job


def _move(gt_job, job_dir, status, new, why):
    old = status.get("state", "none")
    why = str(why)[:200]
    status["state"] = new
    status["why"] = why
    status["updated"] = gt_job.now_iso()
    gt_job.save_status(job_dir, status)
    gt_job.log_change(job_dir, old, new, why)


def register(project, title, out):
    gt_job = _load_gt_job()
    ns = argparse.Namespace(
        project=project,
        text="DART build: %s (run output %s)" % (title, out))
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        gt_job.cmd_new(ns)
    m = re.search(r"job (\d+)", buf.getvalue())
    if not m:
        raise RuntimeError("no job number")
    job_dir = Path(gt_job.get_root()) / str(int(m.group(1)))
    path = job_dir / "status.json"
    status = {}
    loader = getattr(gt_job, "load_status", None)
    if loader is not None:
        try:
            status = loader(job_dir) or {}
        except Exception:
            status = {}
    if not isinstance(status, dict):
        status = {}
    if not path.exists() and not status:
        status = {"id": int(m.group(1)), "project": project, "state": "queued"}
    status["worker"] = "dart"
    _move(gt_job, job_dir, status, "planning", "DART build planned")
    _move(gt_job, job_dir, status, "building", "DART build running")
    return job_dir, status


def finish(job_dir, status, text):
    gt_job = _load_gt_job()
    _move(gt_job, job_dir, status, "validating", "build finished, checking result")
    line = None
    for ln in text.splitlines():
        if "\t" in ln:
            line = ln
    if line is not None and "\tcommitted\t" in line:
        final = "done"
    else:
        final = "failed"
    why = line.replace("\t", " ") if line is not None else "no result line"
    job_dir = Path(job_dir)
    job_dir.mkdir(parents=True, exist_ok=True)
    (job_dir / "result.md").write_text(text[-4000:], encoding="utf-8")
    _move(gt_job, job_dir, status, final, why)
    return final


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--" not in argv:
        print("usage: dart_track.py [--project P] TITLE OUTFILE -- COMMAND...",
              file=sys.stderr)
        return 2
    i = argv.index("--")
    head, cmd = argv[:i], argv[i + 1:]
    project = "golden-thread"
    rest = []
    k = 0
    while k < len(head):
        if head[k] == "--project" and k + 1 < len(head):
            project = head[k + 1]
            k += 2
        else:
            rest.append(head[k])
            k += 1
    if len(rest) < 2 or not cmd:
        print("usage: dart_track.py [--project P] TITLE OUTFILE -- COMMAND...",
              file=sys.stderr)
        return 2
    title, out = rest[0], rest[1]
    job = None
    try:
        job = register(project, title, out)
    except BaseException:
        print("dart_track: job not shown in the console", file=sys.stderr)
        job = None
    code = 1
    started = True
    with open(out, "wb") as fh:
        try:
            code = subprocess.call(cmd, stdout=fh, stderr=subprocess.STDOUT)
        except OSError as exc:
            started = False
            fh.write(("command could not be started: %s\n" % exc).encode("utf-8"))
            code = 1
    if job is not None:
        try:
            with open(out, "r", encoding="utf-8", errors="replace") as fh:
                text = fh.read()
            if not started:
                text = text + "\n"
            finish(job[0], job[1], text)
        except BaseException:
            print("dart_track: could not finish the console job", file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
