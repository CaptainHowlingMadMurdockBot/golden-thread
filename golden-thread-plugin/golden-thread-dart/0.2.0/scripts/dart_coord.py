#!/usr/bin/env python3
"""DART coordinator commands: manage the active job list and its lifecycle state."""
import argparse
import fcntl
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.realpath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import dart_jobs as J

K = os.path.join(os.path.expanduser("~"), ".gt-scratch/keep/dart/coord")
PRIOR = os.path.join(HERE, "prior_work.py")
STEP = os.path.join(HERE, "dart_step.py")

LIST_KEYS = {"name", "tree", "branch", "jobs"}
JOB_KEYS = {
    "name", "brief_file", "edit", "read", "tests", "hidden",
    "test_net", "changes_behavior", "terms", "files", "reuses",
}
JOB_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,60}\Z")
MAX_JOBS = 50
MAX_EVENTS = 20


def control():
    os.makedirs(K, exist_ok=True)
    fh = open(os.path.join(K, "control.lock"), "a")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX)
    except BaseException:
        fh.close()
        raise
    return fh


def runner():
    os.makedirs(K, exist_ok=True)
    fh = open(os.path.join(K, "runner.lock"), "a")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    return fh


def settle():
    active_path = os.path.join(K, "active.json")
    rec = J.load(active_path)
    if rec is None:
        return None
    if rec.get("state") == "closed":
        list_dir = rec["list"]
        os.makedirs(list_dir, exist_ok=True)
        os.replace(active_path, os.path.join(list_dir, "closed.json"))
        J.sync_dir(list_dir)
        J.sync_dir(K)
        return None
    return rec


def refuse(msg):
    sys.stderr.write("refused: %s\n" % msg)
    return 1


def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def add_event(rec, event, text, at=None):
    events = list(rec.get("events") or [])
    events.append({"at": at or now_iso(), "event": event, "text": text})
    rec["events"] = events[-MAX_EVENTS:]


def git_common_dir(tree_path):
    r = subprocess.run(
        ["git", "-C", tree_path, "rev-parse", "--git-common-dir"],
        capture_output=True, text=True,
    )
    if r.returncode != 0:
        return None, (r.stderr.strip() or r.stdout.strip() or "git rev-parse --git-common-dir failed")
    raw = r.stdout.strip()
    if not raw:
        return None, "empty git-common-dir"
    return os.path.realpath(os.path.join(tree_path, raw)), ""


def resolve_path(p, tree_realpath, list_base):
    p = os.path.expanduser(p)
    if os.path.isabs(p):
        return p
    cand1 = os.path.join(tree_realpath, p)
    if os.path.exists(cand1):
        return cand1
    cand2 = os.path.join(list_base, p)
    if os.path.exists(cand2):
        return cand2
    return None


def cmd_add(list_path):
    if settle() is not None:
        return refuse("another list is active")

    try:
        with open(list_path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as e:
        return refuse("cannot read list %s: %s" % (list_path, e))

    if not isinstance(data, dict):
        return refuse("list must be a JSON object")

    unknown = sorted(set(data.keys()) - LIST_KEYS)
    if unknown:
        return refuse("unknown list key: %s" % ", ".join(unknown))

    for req in ("name", "tree", "branch", "jobs"):
        if req not in data:
            return refuse("missing list key: %s" % req)

    if not isinstance(data["name"], str) or not data["name"].strip():
        return refuse("list name must be a non-empty string")
    if not isinstance(data["tree"], str) or not data["tree"].strip():
        return refuse("list tree must be a non-empty string")
    if not isinstance(data["branch"], str) or not data["branch"].strip():
        return refuse("list branch must be a non-empty string")

    jobs = data["jobs"]
    if not isinstance(jobs, list) or len(jobs) == 0:
        return refuse("list has no jobs")
    if len(jobs) > MAX_JOBS:
        return refuse("at most 50 jobs")

    seen_names = set()
    for idx, job in enumerate(jobs):
        if not isinstance(job, dict):
            return refuse("job %d must be an object" % idx)
        j_unknown = sorted(set(job.keys()) - JOB_KEYS)
        if j_unknown:
            return refuse("unknown job key: %s" % ", ".join(j_unknown))
        jname = job.get("name")
        if not isinstance(jname, str) or not JOB_NAME_RE.match(jname):
            return refuse("invalid job name: %r" % (jname,))
        if jname in seen_names:
            return refuse("duplicate job name: %s" % jname)
        seen_names.add(jname)

    branch = data["branch"]
    if not branch.startswith("build/"):
        return refuse("branch %r must start with build/" % branch)

    tree_realpath = os.path.realpath(os.path.expanduser(data["tree"]))
    if not os.path.isdir(tree_realpath):
        return refuse("tree does not exist: %s" % data["tree"])

    r_br = subprocess.run(
        ["git", "-C", tree_realpath, "branch", "--show-current"],
        capture_output=True, text=True,
    )
    if r_br.returncode != 0:
        return refuse("cannot check branch %s in %s: %s" % (branch, tree_realpath, r_br.stderr.strip()))
    cur_branch = r_br.stdout.strip()
    if cur_branch != branch:
        return refuse("current branch is %r, expected %r" % (cur_branch, branch))

    common_dir, err = git_common_dir(tree_realpath)
    if common_dir is None:
        return refuse("cannot get git common dir for %s: %s" % (tree_realpath, err))

    r_tip = subprocess.run(
        ["git", "-C", tree_realpath, "rev-parse", "HEAD"],
        capture_output=True, text=True,
    )
    if r_tip.returncode != 0 or not r_tip.stdout.strip():
        return refuse("cannot resolve HEAD in %s: %s" % (tree_realpath, r_tip.stderr.strip()))
    tip = r_tip.stdout.strip()

    if os.path.isdir(J.ROOT):
        for jid in sorted(os.listdir(J.ROOT)):
            jdir = os.path.join(J.ROOT, jid)
            run_path = os.path.join(jdir, "run.json")
            done_path = os.path.join(jdir, "done.json")
            if os.path.isfile(run_path) and not os.path.exists(done_path):
                run_info = J.load(run_path)
                if not isinstance(run_info, dict):
                    continue
                other_cdir = run_info.get("common_dir")
                if other_cdir:
                    other_cdir = os.path.realpath(other_cdir)
                else:
                    other_tree = run_info.get("tree")
                    if not other_tree:
                        job_info = J.load(os.path.join(jdir, "job.json"))
                        if isinstance(job_info, dict):
                            other_tree = job_info.get("tree")
                    if other_tree and os.path.isdir(os.path.realpath(other_tree)):
                        other_cdir, _ = git_common_dir(os.path.realpath(other_tree))
                if other_cdir and other_cdir == common_dir:
                    return refuse("active job %s shares common dir %s" % (jid, common_dir))

    try:
        with open(STEP, encoding="utf-8") as fh:
            step_text = fh.read()
    except OSError as e:
        return refuse("cannot read %s for reservation check: %s" % (STEP, e))
    if not re.search(r"^RESERVATION = 1$", step_text, re.MULTILINE):
        return refuse("dart_step.py has no reservation (missing RESERVATION = 1)")

    activation = secrets.token_hex(8)
    lists_dir = os.path.join(K, "lists")
    tmp_dir = os.path.join(lists_dir, ".tmp-%s" % activation)
    prior_dir = os.path.join(tmp_dir, "prior")
    J.makedirs(prior_dir)
    list_base = os.path.dirname(os.path.abspath(list_path))

    try:
        for i, job in enumerate(jobs):
            terms = job.get("terms") or []
            files = job.get("files") or []
            out_path = os.path.join(prior_dir, "%d-0.md" % i)
            cmd = [sys.executable, "-B", PRIOR, "--terms", *terms]
            if files:
                cmd += ["--files", *files]
            cmd += ["--out", out_path]
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode not in (0, 3):
                lines = res.stderr.strip().splitlines()
                last = lines[-1] if lines else ("exit %d" % res.returncode)
                shutil.rmtree(tmp_dir, ignore_errors=True)
                return refuse("the prior-work search failed for %s: %s" % (job["name"], last))
            if res.returncode == 3:
                reuses = job.get("reuses")
                if not isinstance(reuses, str) or not reuses.strip():
                    shutil.rmtree(tmp_dir, ignore_errors=True)
                    return refuse("prior work found for %s: reuses must not be blank" % job["name"])

        for i, job in enumerate(jobs):
            bf = job.get("brief_file")
            if bf:
                src = resolve_path(bf, tree_realpath, list_base)
                if not src or not os.path.isfile(src):
                    shutil.rmtree(tmp_dir, ignore_errors=True)
                    return refuse("brief_file not found for %s: %s" % (job["name"], bf))
                dst = os.path.join(tmp_dir, "briefs", "%d.txt" % i)
                J.makedirs(os.path.dirname(dst))
                shutil.copyfile(src, dst)

            hd = job.get("hidden")
            if hd:
                src = resolve_path(hd, tree_realpath, list_base)
                if not src or not os.path.isdir(src):
                    shutil.rmtree(tmp_dir, ignore_errors=True)
                    return refuse("hidden dir not found for %s: %s" % (job["name"], hd))
                dst = os.path.join(tmp_dir, "hidden", str(i))
                J.makedirs(os.path.dirname(dst))
                shutil.copytree(src, dst)

        J.write(os.path.join(tmp_dir, "list.json"), data)
        final_dir = os.path.join(lists_dir, activation)
        os.replace(tmp_dir, final_dir)
        J.sync_dir(lists_dir)
    except BaseException:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise

    now = now_iso()
    rec = {
        "activation": activation,
        "name": data["name"],
        "state": "active",
        "list": final_dir,
        "common_dir": common_dir,
        "tree": tree_realpath,
        "branch": branch,
        "tip": tip,
        "cursor": 0,
        "stage": "refresh",
        "attempt": 0,
        "refresh": None,
        "job": None,
        "at": now,
        "stop": None,
        "answers": [],
        "landed": [],
        "events": [],
    }
    add_event(rec, "added", data["name"], at=now)
    J.write(os.path.join(K, "active.json"), rec)
    return 0


def cmd_answer(reuses_text):
    rec = settle()
    if rec is None:
        return refuse("no active list")

    stop = rec.get("stop")
    if not isinstance(stop, dict) or stop.get("kind") != "findings":
        return refuse("stop is not findings")

    if not isinstance(reuses_text, str) or not reuses_text.strip():
        return refuse("reuses cannot be blank")

    answers = list(rec.get("answers") or [])
    answers.append({
        "cursor": rec["cursor"],
        "digest": stop.get("digest"),
        "reuses": reuses_text,
    })
    rec["answers"] = answers
    rec["stop"] = None
    rec["stage"] = "refresh"
    rec["refresh"] = None
    add_event(rec, "answered", reuses_text)

    J.write(os.path.join(K, "active.json"), rec)
    return 0


def cmd_resume():
    rec = settle()
    if rec is None:
        return refuse("no active list")

    stop = rec.get("stop")
    if not isinstance(stop, dict):
        return refuse("no stop to resume")

    kind = stop.get("kind")
    if kind == "search_failed":
        rec["stage"] = "refresh"
    elif kind == "no_start":
        job = rec.get("job")
        jid = job.get("id") if isinstance(job, dict) else None
        run_json = os.path.join(J.ROOT, jid, "run.json") if jid else None
        if run_json and os.path.exists(run_json):
            rec["stage"] = "running"
        else:
            rec["attempt"] = int(rec.get("attempt") or 0) + 1
            rec["job"] = None
            rec["stage"] = "refresh"
    elif kind == "run_gone":
        rec["stage"] = "running"
    elif kind == "moved":
        rec["stage"] = "held"
    else:
        return refuse("cannot resume from stop kind %r" % (kind,))

    rec["stop"] = None
    add_event(rec, "resumed", kind)
    J.write(os.path.join(K, "active.json"), rec)
    return 0


def cmd_close():
    rec = settle()
    if rec is None:
        return refuse("no active list")

    job = rec.get("job")
    if isinstance(job, dict) and job.get("id"):
        jid = job["id"]
        run_json = os.path.join(J.ROOT, jid, "run.json")
        done_json = os.path.join(J.ROOT, jid, "done.json")
        if os.path.exists(run_json) and not os.path.exists(done_json):
            return refuse("job %s is still running; run dart_step.py --cancel %s" % (jid, jid))

    rec["state"] = "closed"
    add_event(rec, "closed", rec.get("name", ""))
    J.write(os.path.join(K, "active.json"), rec)
    settle()
    return 0


def cmd_status():
    rec = settle()
    if rec is None:
        print("no active list")
        return 0
    print(json.dumps(rec))
    stop = rec.get("stop")
    if isinstance(stop, dict) and stop.get("next"):
        print("next: %s" % stop["next"])
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="dart_coord.py")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_add = sub.add_parser("add")
    p_add.add_argument("list")

    p_ans = sub.add_parser("answer")
    p_ans.add_argument("--reuses", required=True)

    sub.add_parser("resume")
    sub.add_parser("close")
    sub.add_parser("status")

    args = ap.parse_args(argv)
    ctrl = control()
    try:
        if args.cmd == "add":
            return cmd_add(args.list)
        if args.cmd == "answer":
            return cmd_answer(args.reuses)
        if args.cmd == "resume":
            return cmd_resume()
        if args.cmd == "close":
            return cmd_close()
        if args.cmd == "status":
            return cmd_status()
    finally:
        ctrl.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
