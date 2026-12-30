#!/usr/bin/env python3
"""gt_active_data.py -- the Active View page's data (gt-console, 0.23.0 phase A): every job executing now, in one object.

Read-only, by construction: no network, no subprocess, no writes, no locks taken or probed (a run lock or job lock
is non-blocking; probing one would refuse a real run that starts at that moment), and the workflow seal is NOT
checked (that needs the machine's approval key, which this page's process never reads: rows say "seal: not
checked"). Every file is opened with O_NOFOLLOW, must be a regular file owned by this user, and is read only up to
a cap (the tail, for logs). Every text served passes through ONE display normaliser (gt_active_recorder.show).

Sources, each reported as ok / empty / absent / unknown-with-the-reason (a section is never silently empty):
  agents   ~/.claude/golden-thread/active/agents-<UTC day>.jsonl (today and yesterday): the recorder hook's lines,
           folded by exact ids only (gt_active_recorder's docstring has why). A start with no end after 90 minutes
           is "no end reported"; an end with no link is counted, never matched to a guess.
  runs     ~/.claude/golden-thread/workflow/runs/<id>/state.json: every running or waiting run, whatever its age
           (waiting runs are kept 30 days), bounded by count; "no progress for N min" from state.json's age.
  jobs     ~/.claude/golden-thread/orchestrator/jobs/<n>/status.json: every non-terminal job; "stuck" after 15
           minutes without an update (gt_job.py doctor's rule). A job whose project folder in the vault holds a
           .gt-locked stub is skipped (counted).
  review   ~/.claude/golden-thread/review/<item>/ledger.jsonl: items parked for the owner or the budget (the
           last row's state; the hash chain is not checked here).
  farm     ~/.claude/golden-thread/farm/jobs: read-only farm job rows for GT Live (active jobs first).
  repair   ~/.gt-scratch/dartq/repair.json: build self-repair's top cause, retried items and the items that need a
           person (the page's "Failures and fixes"); absent or bad is an empty section.

  active    <vault>/Projects/golden-thread/active/item-<id>.md and active-global.md (phase B): the judgement records the
           writer (gt_active.py) queued, one journal line each; folded into item cards, events, owner questions, the
           incident and the findings not to repeat (gt_active_model.py has the shape and the evidence-label rule). The
           vault is found through vault-config.json as the jobs section finds it; a folder or file that is a link, not a
           regular file of yours, over the cap or not valid shows "unknown: <reason>", never an empty card.
           An evidence line's label is checked against read_ground: the agent ids the recorder journals above show ended
           (every day file kept, 7 days) and the passing rows of gt's test-receipt ledger
           (~/.claude/golden-thread/test-runs.jsonl, read-only). Typing an id or a command earns nothing the machine did
           not record. A line the writer SIGNED (an HMAC under this machine's Active View key, see gt_active_model.py) keeps its
           label after those records expire; read_key opens the key read-only (never makes one) and only to verify, it
           is in no output.

Output: one JSON object (schema 1) on stdout, at most OUT_CAP bytes (closed items dropped first). The console runs
this with HOME set and a clean environment; it reads only HOME, never the environment's other paths.
"""
import datetime
import glob
import json
import math
import os
import re
import shlex
import stat
import sys
import time

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import gt_active_recorder as R                               # noqa: E402 -- the normaliser and the log's names
import gt_active_model as M                                  # noqa: E402 -- the judgement records and how they fold
import gt_live_jobs

SCHEMA = 1
OUT_CAP = 512 * 1024
AGENT_STALE_S = 90 * 60
RUN_QUIET_S = 30 * 60                 # a running run whose state.json has not changed for this long
JOB_STUCK_MIN = 15                    # gt_job.py doctor --stuck-min default (a test pins the two equal)
JOB_TERMINAL = ("done", "failed", "cancelled")              # gt_job.TERMINAL_STATES (a test pins it)
JOB_CANCEL_FLAG = "cancel"            # gt_job.CANCEL_FLAG
AGENT_TAIL = 512 * 1024
STATE_MAX = 1024 * 1024
STATUS_MAX = 256 * 1024
LEDGER_TAIL = 1024 * 1024
CONFIG_MAX = 64 * 1024
MAX_RUN_DIRS = 500
MAX_JOB_DIRS = 500
MAX_REVIEW_DIRS = 200
SHOW = 50                             # rows per list
REPAIR_MAX = 256 * 1024               # dartq/repair.json
REPAIR_SHOW = 200                     # one row per retried item: more of them than a list's SHOW
RUN_ID_RE = re.compile(r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{4}$")
WF_NAME_RE = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")    # gt_workflow.NAME_RE
FLOW_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")                # shell.html FLOW_RE
STEP_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
ITEM_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,47}$")      # gt_review_loop.ITEM_RE
PROJECT_RE = re.compile(r"^[A-Za-z0-9._-]{1,40}$")              # gt_job.PROJECT_RE
FARM_JOB_ID_RE = re.compile(r"^[0-9]+-[0-9a-f]+$")
CLAUDE_WAITS = ("claude", "agent", "farm")                      # a wait for a Claude session or an engine's result
MARKET = "golden-thread-plugin"


def T(v, cap=200):
    return R.show(v, cap)


# --- bounded, non-following reads ----------------------------------------------------------------------------------
class Unreadable(Exception):
    pass


def read_file(path, cap, tail=False):
    """-> bytes (at most cap; the LAST cap bytes when tail). Raises Unreadable(reason) for a symlink, a non-regular
    file, a file owned by someone else, or an OS error. FileNotFoundError passes through."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise Unreadable("cannot open (%s)" % (exc.strerror or type(exc).__name__))
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise Unreadable("not a regular file")
        if hasattr(os, "getuid") and st.st_uid != os.getuid():
            raise Unreadable("owned by another user")
        if tail and st.st_size > cap:
            os.lseek(fd, st.st_size - cap, os.SEEK_SET)
        chunks, left = [], cap
        while left > 0:
            b = os.read(fd, min(65536, left))
            if not b:
                break
            chunks.append(b)
            left -= len(b)
        return b"".join(chunks)
    finally:
        os.close(fd)


def list_dir(path, cap):
    """-> (names, total) of a real directory (not a symlink), or raises FileNotFoundError / Unreadable."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise Unreadable("cannot read the folder (%s)" % (exc.strerror or type(exc).__name__))
    if stat.S_ISLNK(st.st_mode):
        raise Unreadable("the folder is a symbolic link")
    if not stat.S_ISDIR(st.st_mode):
        raise Unreadable("not a folder")
    try:
        names = os.listdir(path)
    except OSError as exc:
        raise Unreadable("cannot list the folder (%s)" % (exc.strerror or type(exc).__name__))
    return names, len(names)


def load_json(path, cap):
    """-> (dict, mtime). Raises FileNotFoundError / Unreadable."""
    raw = read_file(path, cap + 1)
    if len(raw) > cap:
        raise Unreadable("over %d KB" % (cap // 1024))
    try:
        d = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise Unreadable("not valid JSON")
    if not isinstance(d, dict):
        raise Unreadable("not a JSON object")
    try:
        mt = os.lstat(path).st_mtime
    except OSError:
        mt = None
    return d, mt


def source(state, why=""):
    return {"state": state, "why": T(why, 200)}


def ago(now, t):
    """-> (seconds >= 0, future flag)."""
    if not isinstance(t, (int, float)):
        return None, False
    d = now - t
    return (max(0, int(d)), d < -60)


def iso_epoch(s):
    if not isinstance(s, str) or len(s) > 40:
        return None
    try:
        dt = datetime.datetime.fromisoformat(s.replace("Z", ""))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt.timestamp()


def gt_home(home):
    return os.path.join(home, ".claude", "golden-thread")


# --- plugins: where the workflow module's scripts are (for "Open flow" and copy commands) -----------------------------
def workflow_scripts(home):
    try:
        reg, _ = load_json(os.path.join(home, ".claude", "plugins", "installed_plugins.json"), 512 * 1024)
        sett, _ = load_json(os.path.join(home, ".claude", "settings.json"), 512 * 1024)
    except (FileNotFoundError, Unreadable):
        return None
    key = "gt-workflow@" + MARKET
    ent = (reg.get("plugins") or {}).get(key) if isinstance(reg.get("plugins"), dict) else None
    en = sett.get("enabledPlugins") if isinstance(sett.get("enabledPlugins"), dict) else {}
    if not (isinstance(ent, list) and ent and isinstance(ent[0], dict) and en.get(key)):
        return None
    p = ent[0].get("installPath")
    if not isinstance(p, str) or not os.path.isabs(p):
        return None
    s = os.path.join(p, "scripts")
    return s if os.path.isfile(os.path.join(s, "gt_workflow.py")) else None


def cmd(argv):
    """A complete command, every word shell-quoted. Callers pass only validated ids and known paths."""
    return " ".join(shlex.quote(str(x)) for x in argv)


# --- agents ----------------------------------------------------------------------------------------------------------
def read_agent_records(home, now):
    """-> (records, unreadable_lines, source dict)."""
    folder = R.active_dir(home)
    try:
        names, _ = list_dir(folder, 1000)
    except FileNotFoundError:
        return [], 0, source("empty", "no agent recorded yet: the recorder writes here when an agent starts")
    except Unreadable as exc:
        return [], 0, source("unknown", "the agent log folder %s" % exc)
    want = [R.day_name(now - 86400), R.day_name(now)]
    recs, bad, problems = [], 0, []
    for n in want:
        if n not in names:
            continue
        got, nbad, problem = agent_file_records(folder, n)
        recs += got
        bad += nbad
        if problem:
            problems.append(problem)
    if problems and not recs:
        return [], bad, source("unknown", "; ".join(problems))
    st = source("ok", "; ".join(problems)) if recs else source("empty", "no agent recorded today or yesterday")
    return recs, bad, st


def agent_file_records(folder, name):
    """-> (records, unreadable line count, problem or None) of one day file."""
    try:
        raw = read_file(os.path.join(folder, name), AGENT_TAIL, tail=True)
    except FileNotFoundError:
        return [], 0, None
    except Unreadable as exc:
        return [], 0, "%s: %s" % (name, exc)
    lines = raw.split(b"\n")
    if len(raw) >= AGENT_TAIL and lines:
        lines = lines[1:]                                   # the first line of a tail is partial
    recs, bad = [], 0
    for ln in lines:
        if not ln.strip():
            continue
        if len(ln) > R.LINE_MAX:
            bad += 1
            continue
        try:
            r = json.loads(ln.decode("utf-8"))
        except (ValueError, UnicodeDecodeError, RecursionError):
            bad += 1
            continue
        r = clean_record(r)
        if r is None:
            bad += 1
            continue
        recs.append(r)
    return recs, bad, None


def clean_record(r):
    """A parsed log line -> a validated record (only known fields, re-normalised) or None."""
    if not isinstance(r, dict) or r.get("v") != 1 or r.get("ev") not in R.EVENTS:
        return None
    at = r.get("at")
    if isinstance(at, bool) or not isinstance(at, (int, float)):
        return None
    sid = r.get("sid")
    if not (isinstance(sid, str) and R.SID_RE.match(sid)):
        return None
    out = {"ev": r["ev"], "at": float(at), "sid": sid}
    for k in ("tuid", "aid"):
        v = r.get(k)
        if v is not None:
            if not (isinstance(v, str) and R.ID_RE.match(v)):
                return None
            out[k] = v
    if r["ev"] in ("PreToolUse", "PostToolUse", "PostToolUseFailure") and "tuid" not in out:
        return None
    if r["ev"] == "SubagentStop" and "aid" not in out:
        return None
    for k, cap in (("type", 64), ("desc", R.DESC_MAX), ("model_named", 64), ("effort_named", 64),
                   ("model_guard", 64), ("effort_guard", 64), ("model_final", 64), ("effort_final", 64),
                   ("resolved", 64), ("status", 32), ("model_note", 24), ("kind", 40)):
        v = r.get(k)
        if isinstance(v, str):
            out[k] = T(v, cap)
    out["bg"] = r.get("bg") is True
    return out


MODEL_NOTES = ("named", "guard", "guard-downgrade", "session", "unknown")


def fold_agents(recs, now):
    """Exact-id fold. -> (rows newest first, unmatched_end_count, events newest first)."""
    starts, links, fails, stops, ended_sessions = {}, {}, {}, {}, {}
    for r in recs:
        ev = r["ev"]
        if ev == "PreToolUse":
            starts.setdefault((r["sid"], r["tuid"]), r)
        elif ev == "PostToolUse":
            links[(r["sid"], r["tuid"])] = r
        elif ev == "PostToolUseFailure":
            fails[(r["sid"], r["tuid"])] = r
        elif ev == "SubagentStop":
            stops.setdefault(r["aid"], r)
        elif ev == "SessionEnd":
            ended_sessions[r["sid"]] = max(r["at"], ended_sessions.get(r["sid"], 0))
    linked_aids = {l["aid"] for l in links.values() if l.get("aid")}
    unmatched = sum(1 for a in stops if a not in linked_aids)
    rows = []
    for key, s in starts.items():
        link, fail = links.get(key), fails.get(key)
        aid = link.get("aid") if link else None
        end_at = None
        if fail:
            state, end_at = "failed", fail["at"]
        elif link and link.get("status") not in ("async_launched", "unknown"):
            state, end_at = ("ended" if link.get("status") == "completed" else "ended-other"), link["at"]
        elif aid and aid in stops:
            state, end_at = "ended", stops[aid]["at"]
        elif s["sid"] in ended_sessions and ended_sessions[s["sid"]] >= s["at"]:
            state, end_at = "session-ended", ended_sessions[s["sid"]]
        elif now - s["at"] > AGENT_STALE_S:
            state = "stale"
        else:
            state = "running"
        named = s.get("model_named")
        final = link.get("model_final") if link else None
        if final and named and final != named:
            model, note = final, "guard-changed"
        elif final and not named:
            model, note = final, "guard" if s.get("model_note") == "guard" else "final"
        elif named:
            model, note = named, s.get("model_note") if s.get("model_note") in ("named", "guard-downgrade") else "named"
        elif s.get("model_guard"):
            model, note = s["model_guard"], "guard"
        else:
            model, note = "", s.get("model_note") if s.get("model_note") in MODEL_NOTES else "unknown"
        effort = (link.get("effort_final") if link else None) or s.get("effort_named") or s.get("effort_guard") or ""
        age, future = ago(now, s["at"])
        rows.append({"id": T(key[1][-8:], 8), "session": T(s["sid"][:8], 8), "type": s.get("type", ""),
                     "desc": s.get("desc", ""), "kind": s.get("kind", ""), "model": model, "model_note": note,
                     "resolved": (link.get("resolved") if link else "") or "", "effort": effort,
                     "bg": bool(s.get("bg")) or bool(link and link.get("status") == "async_launched"),
                     "state": state, "started": s["at"], "age_s": age, "future": future,
                     "ran_s": int(end_at - s["at"]) if end_at and end_at >= s["at"] else None})
    order = {"running": 0, "stale": 1, "session-ended": 2, "failed": 3, "ended-other": 3, "ended": 4}
    rows.sort(key=lambda x: (order.get(x["state"], 9), -x["started"]))
    events = []
    by_aid = {l["aid"]: starts.get(k) for k, l in links.items() if l.get("aid")}
    for r in recs:
        ev, s = r["ev"], None
        if ev == "PreToolUse":
            what, s = "started", r
        elif ev == "PostToolUse":
            s = starts.get((r["sid"], r["tuid"]))
            if r.get("status") == "async_launched":
                what = "background"
            elif r.get("status") == "completed":
                what = "ended"
            else:
                what = "ended-other"
        elif ev == "PostToolUseFailure":
            what, s = "failed", starts.get((r["sid"], r["tuid"]))
        elif ev == "SubagentStop":
            s = by_aid.get(r["aid"])
            if r["aid"] not in linked_aids:
                what = "end-unmatched"
            else:
                what = "subagent-stopped"
        else:
            what = "session-ended"
        events.append({"at": r["at"], "what": what, "session": r["sid"][:8],
                       "type": (s or {}).get("type") or (r.get("type", "") if ev == "SubagentStop" else ""),
                       "desc": (s or {}).get("desc", "")})
    events.sort(key=lambda e: -e["at"])
    return rows, unmatched, events


# --- workflow runs -----------------------------------------------------------------------------------------------
def current_step(st):
    w = st.get("waiting") if isinstance(st.get("waiting"), dict) else None
    steps = st.get("steps") if isinstance(st.get("steps"), dict) else {}
    if w and isinstance(w.get("step"), str):
        rec = steps.get(w["step"]) if isinstance(steps.get(w["step"]), dict) else {}
        return w["step"], w.get("kind"), w.get("message") or rec.get("note")
    best, best_at = None, ""
    for sid, rec in list(steps.items())[:600]:
        if isinstance(rec, dict) and isinstance(rec.get("at"), str) and rec["at"] >= best_at:
            best, best_at = (sid, rec), rec["at"]
    if best:
        return best[0], best[1].get("kind") or best[1].get("status"), best[1].get("note")
    return None, None, None


def read_runs(home, now, wf_scripts):
    folder = os.path.join(gt_home(home), "workflow", "runs")
    try:
        names, total = list_dir(folder, MAX_RUN_DIRS)
    except FileNotFoundError:
        why = "no workflow run on this machine" if wf_scripts else "the workflow module is not installed"
        return [], source("absent" if not wf_scripts else "empty", why), 0
    except Unreadable as exc:
        return [], source("unknown", "the runs folder %s" % exc), 0
    ids = sorted((n for n in names if RUN_ID_RE.match(n)), reverse=True)
    skipped = max(0, len(ids) - MAX_RUN_DIRS)
    rows, bad = [], 0
    for rid in ids[:MAX_RUN_DIRS]:
        try:
            st, mt = load_json(os.path.join(folder, rid, "state.json"), STATE_MAX)
        except FileNotFoundError:
            continue
        except Unreadable:
            bad += 1
            continue
        status = st.get("status")
        if status not in ("running", "waiting"):
            continue
        name = st.get("name") if isinstance(st.get("name"), str) else ""
        good_name = bool(WF_NAME_RE.match(name) and FLOW_RE.match(name))
        step, kind, note = current_step(st)
        age, future = ago(now, mt)
        quiet = status == "running" and age is not None and age > RUN_QUIET_S
        kind_s = T(kind, 24) if isinstance(kind, str) else ""
        waits_for = None
        if status == "waiting":
            waits_for = "claude" if kind_s in CLAUDE_WAITS else "owner"
        row = {"run": rid, "name": T(name, 64) if good_name else "", "name_ok": good_name,
               "flow": name if (good_name and wf_scripts) else None,
               "status": status, "step": T(step, 64) if isinstance(step, str) and STEP_RE.match(step) else "",
               "kind": kind_s, "note": T(note, 200), "started": T(st.get("started"), 24),
               "mode": "test" if st.get("mode") == "test" else "real",
               "changed_s": age, "future": future, "quiet": quiet, "waits_for": waits_for,
               "seal": "not checked"}
        if good_name and wf_scripts:
            row["copy"] = cmd(["python3", os.path.join(wf_scripts, "gt_workflow.py"), "runs", name, "--json"])
        rows.append(row)
    why = ""
    if bad:
        why = "%d run state file(s) could not be read" % bad
    if skipped:
        why = (why + "; " if why else "") + "only the newest %d run folders were read (%d more)" % (MAX_RUN_DIRS, skipped)
    if bad and not rows:
        return [], source("unknown", why), skipped
    return rows, source("ok" if rows else "empty", why or ("" if rows else "no workflow run is running or waiting")), skipped


# --- jobs ----------------------------------------------------------------------------------------------------------
def vault_root(home):
    try:
        cfg, _ = load_json(os.path.join(home, ".claude", "vault-config.json"), CONFIG_MAX)
    except (FileNotFoundError, Unreadable):
        return None
    v = cfg.get("vault_path")
    return v if isinstance(v, str) and os.path.isabs(v) else None


def project_locked(vault, project):
    if not vault or not project:
        return False
    return os.path.lexists(os.path.join(vault, "Projects", project, ".gt-locked"))


def read_jobs(home, now, gt_scripts):
    folder = os.path.join(gt_home(home), "orchestrator", "jobs")
    try:
        names, _ = list_dir(folder, MAX_JOB_DIRS)
    except FileNotFoundError:
        return [], source("empty", "no Mission Control job on this machine"), 0
    except Unreadable as exc:
        return [], source("unknown", "the jobs folder %s" % exc), 0
    ids = sorted((int(n) for n in names if n.isdigit() and len(n) < 10), reverse=True)[:MAX_JOB_DIRS]
    vault = vault_root(home)
    rows, bad, locked = [], 0, 0
    for jid in ids:
        jdir = os.path.join(folder, str(jid))
        try:
            st, _ = load_json(os.path.join(jdir, "status.json"), STATUS_MAX)
        except FileNotFoundError:
            continue
        except Unreadable:
            bad += 1
            continue
        state = st.get("state") if isinstance(st.get("state"), str) else "?"
        if os.path.lexists(os.path.join(jdir, JOB_CANCEL_FLAG)):
            state = "cancelled"
        if state in JOB_TERMINAL:
            continue
        project = st.get("project") if isinstance(st.get("project"), str) and PROJECT_RE.match(st["project"]) \
            and st["project"] not in (".", "..") else ""
        if project_locked(vault, project):
            locked += 1
            continue
        upd = iso_epoch(st.get("updated"))
        age, future = ago(now, upd)
        stuck = upd is None or (age is not None and age / 60.0 > JOB_STUCK_MIN)
        rows.append({"id": jid, "project": T(project, 40), "state": T(state, 24), "why": T(st.get("why"), 120),
                     "question": T(st.get("question"), 300) if state == "needs-owner" else "",
                     "updated_s": age, "future": future, "stuck": stuck, "bad_time": upd is None,
                     "copy": cmd(["python3", os.path.join(gt_scripts, "gt_job.py"), "status", str(jid)])})
    why = []
    if bad:
        why.append("%d job status file(s) could not be read" % bad)
    if locked:
        why.append("%d job(s) in locked project folders are not shown" % locked)
    if bad and not rows:
        return [], source("unknown", "; ".join(why)), locked
    return rows, source("ok" if rows else "empty", "; ".join(why) or ("" if rows else "no job is open")), locked


# --- review-loop parks ----------------------------------------------------------------------------------------------
def read_parks(home, wf_scripts):
    folder = os.path.join(gt_home(home), "review")
    try:
        names, _ = list_dir(folder, MAX_REVIEW_DIRS)
    except FileNotFoundError:
        return [], source("empty", "no review-loop item on this machine")
    except Unreadable as exc:
        return [], source("unknown", "the review folder %s" % exc)
    rows, bad = [], 0
    for item in sorted(n for n in names if ITEM_RE.match(n) and ".." not in n)[:MAX_REVIEW_DIRS]:
        try:
            raw = read_file(os.path.join(folder, item, "ledger.jsonl"), LEDGER_TAIL, tail=True)
        except FileNotFoundError:
            continue
        except Unreadable:
            bad += 1
            continue
        last = None
        for ln in raw.split(b"\n")[-400:]:
            if not ln.strip() or len(ln) > 512 * 1024:
                continue
            try:
                r = json.loads(ln.decode("utf-8"))
            except (ValueError, UnicodeDecodeError, RecursionError):
                continue
            if isinstance(r, dict) and r.get("kind") in ("round", "wait", "answer", "event") \
                    and r.get("source") != "hand" and isinstance(r.get("state"), dict):
                last = r["state"]
        if not last or last.get("closed") or last.get("parked") not in ("owner", "budget"):
            continue
        rnd = last.get("round") if isinstance(last.get("round"), int) and not isinstance(last.get("round"), bool) else None
        row = {"item": T(item, 48), "parked": last["parked"], "round": rnd}
        if wf_scripts and os.path.isfile(os.path.join(wf_scripts, "gt_review_loop.py")):
            row["copy"] = cmd(["python3", os.path.join(wf_scripts, "gt_review_loop.py"), "status", item, "--json"])
        rows.append(row)
    if bad and not rows:
        return [], source("unknown", "%d review ledger(s) could not be read" % bad)
    why = "%d review ledger(s) could not be read" % bad if bad else ("" if rows else "no review-loop item is parked")
    return rows, source("ok" if rows else "empty", why)


# --- the Active View's judgement records (phase B) -------------------------------------------------------------------------
ACTIVE_MAX_ITEMS = 200
ACTIVE_SHOW_ITEMS = 100
CARD_EVIDENCE = 8
CARD_FINDINGS = 20
CARD_STAGES = 20
ITEM_FILE_RE = re.compile(r"^item-([a-z0-9][a-z0-9-]{0,39})\.md$")


def active_folder(vault):
    """-> (path, None) or (None, why): the vault's Active View folder, every component below the vault a real folder."""
    cur = vault
    for part in M.ACTIVE_REL.split("/"):
        cur = os.path.join(cur, part)
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            return cur, None
        except OSError as exc:
            return None, "cannot read %s (%s)" % (part, exc.strerror or type(exc).__name__)
        if stat.S_ISLNK(st.st_mode):
            return None, "%s is a symbolic link" % part
        if not stat.S_ISDIR(st.st_mode):
            return None, "%s is not a folder" % part
    return cur, None


RECEIPT_LEDGER = ("golden-thread", "test-runs.jsonl")           # gt_test_receipt.LEDGER, under ~/.claude
RECEIPT_MAX = 1024 * 1024
RECEIPT_ROWS = 500                                              # gt_test_receipt.MAX_LINES
GROUND_DAYS = 14                                                # day files looked at (the recorder keeps 7)


def ended_agent_ids(recs):
    """The agent ids with an END recorded: a SubagentStop, or a foreground agent's completed PostToolUse. A background
    agent that was only launched, or an id with no record of ending, is not one."""
    ids = set()
    for r in recs:
        if r["ev"] == "SubagentStop" and r.get("aid"):
            ids.add(r["aid"])
        elif r["ev"] == "PostToolUse" and r.get("aid") and r.get("status") == "completed":
            ids.add(r["aid"])
    return ids


def read_receipts(home):
    """-> [(what, tests, at)] of the passing rows in gt_test_receipt.py's ledger (read-only; a ledger that cannot be
    read gives none, so nothing then counts as a receipt)."""
    path = os.path.join(home, ".claude", *RECEIPT_LEDGER)
    try:
        raw = read_file(path, RECEIPT_MAX + 1)
    except (FileNotFoundError, Unreadable):
        return []
    if len(raw) > RECEIPT_MAX:
        return []
    out = []
    for ln in raw.split(b"\n")[-RECEIPT_ROWS:]:
        try:
            r = json.loads(ln.decode("utf-8"))
        except (ValueError, UnicodeDecodeError, RecursionError):
            continue
        if not isinstance(r, dict) or r.get("ok") is not True:
            continue
        what, tests, at = r.get("what"), r.get("tests"), r.get("at")
        if isinstance(what, str) and 0 < len(what) <= 400 and isinstance(tests, int) and not isinstance(tests, bool) \
                and isinstance(at, (int, float)) and not isinstance(at, bool):
            out.append((what, tests, float(at)))
    return out


def key_path(home):
    return os.path.join(R.active_dir(home), M.KEY_NAME)


def read_key(home):
    """-> (key bytes, None) or (None, why). why is "absent" when there is no key file (the reader never makes one), else
    the reason this one is not used: a symbolic link, not a regular file, owned by another user, open to group or others
    (anything but 0600-like), or not exactly M.KEY_BYTES bytes. The key is returned to the caller and goes nowhere else:
    the reason names no byte of it. Read-only; the file is opened with O_NOFOLLOW."""
    path = key_path(home)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None, "absent"
    except OSError as exc:
        return None, "cannot open (%s)" % (exc.strerror or type(exc).__name__)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None, "not a regular file"
        if hasattr(os, "getuid") and st.st_uid != os.getuid():
            return None, "owned by another user"
        if os.name != "nt" and st.st_mode & 0o077:
            return None, "open to other users (mode %o, it must be 600)" % (st.st_mode & 0o777)
        if st.st_size != M.KEY_BYTES:
            return None, "not %d bytes" % M.KEY_BYTES
        data = os.read(fd, M.KEY_BYTES + 1)
    except OSError as exc:
        return None, "cannot read (%s)" % (exc.strerror or type(exc).__name__)
    finally:
        os.close(fd)
    if len(data) != M.KEY_BYTES:
        return None, "not %d bytes" % M.KEY_BYTES
    return data, None


WORKER_ID_RE = re.compile(r"w_[0-9a-f]{12}")


def ended_worker_ids(home):
    """-> the ids (`w_` plus 12 hex characters) of worker-ledger rows that ENDED with exit 0 (design-workers D6: a
    worker the door started counts as an independent reviewer). A worker still running, stopped (an end time, no
    exit code) or ended with an error is not in it. Read-only (gt_worker_ledger.rows makes nothing and skips a file
    it cannot read); a ledger that cannot be read at all adds nothing. Never raises."""
    ids = set()
    try:
        import gt_worker_ledger as L
        found, _skipped = L.rows(home)
        for row in found:
            wid, code = row.get("id"), row.get("exit")
            if not isinstance(wid, str) or not WORKER_ID_RE.fullmatch(wid):
                continue
            if isinstance(code, bool) or not isinstance(code, int) or code != 0:
                continue
            if not row.get("ended"):
                continue
            ids.add(wid)
    except Exception:                                       # noqa: BLE001 -- an unreadable ledger proves nothing
        return set()
    return ids


def read_ground(home):
    """-> M.Ground: the agent ids the recorder saw end (every retained day file) plus the ids of ledger workers that
    ended with exit 0 (ended_worker_ids), the passing test receipts and this machine's Active View key when it has a
    usable one (to verify a signed label; never shown). This is what an evidence line's proof is checked against, by
    the writer and by the reader alike."""
    ids = set()
    folder = R.active_dir(home)
    try:
        names, _ = list_dir(folder, 1000)
    except (FileNotFoundError, Unreadable):
        names = []
    for n in sorted(x for x in names if R.DAY_RE.match(x))[-GROUND_DAYS:]:
        recs, _bad, _problem = agent_file_records(folder, n)
        ids |= ended_agent_ids(recs)
    ids |= ended_worker_ids(home)
    return M.Ground(ids, read_receipts(home), read_key(home)[0])


def load_journal(path, ops, item_id=None, ground=None):
    """-> (records, bad_line_count, error or None, size). A line that does not check is counted, never trusted. An
    item journal's line must name the item the file is for. ground: what evidence labels are checked against."""
    try:
        raw = read_file(path, M.JOURNAL_READ_CAP + 1)
    except FileNotFoundError:
        return [], 0, "absent", 0
    except Unreadable as exc:
        return [], 0, str(exc), 0
    if len(raw) > M.JOURNAL_READ_CAP:
        return [], 0, "over %d KB" % (M.JOURNAL_READ_CAP // 1024), len(raw)
    recs, bad = [], 0
    for ln in raw.split(b"\n"):
        ln = ln.strip()
        if not ln.startswith(b"{"):
            continue
        if len(ln) > M.LINE_MAX:
            bad += 1
            continue
        try:
            r = json.loads(ln.decode("utf-8"))
        except (ValueError, UnicodeDecodeError, RecursionError):
            bad += 1
            continue
        c = M.check_record(r, strict=False, ground=ground)
        if c is None or c["op"] not in ops or (item_id is not None and c.get("item") != item_id):
            bad += 1
            continue
        recs.append(c)
    return recs, bad, None, len(raw)


def trim_card(c):
    c["evidence_total"] = len(c["evidence"])
    c["evidence"] = c["evidence"][:CARD_EVIDENCE]
    c["findings_total"] = len(c["findings"])
    c["findings"] = c["findings"][:CARD_FINDINGS]
    c["stages"] = c["stages"][:CARD_STAGES]
    return c


def read_active(home, now, vault=None):
    """-> (active dict, source dict). vault: the vault folder, else the one vault-config.json names."""
    empty = {"items": [], "events": [], "decisions": [], "incident": None, "rules": [], "facts": {},
             "counts": {"running": 0, "waiting": 0, "closed": 0, "not_started": 0, "decisions_open": 0,
                        "unknown_items": 0, "items_more": 0, "bad_lines": 0}}
    vault = vault or vault_root(home)
    if not vault:
        return empty, source("absent", "no vault is configured (vault-config.json), so there is no Active View record")
    folder, why = active_folder(vault)
    if folder is None:
        return empty, source("unknown", "the Active View folder: " + why)
    try:
        names, _ = list_dir(folder, ACTIVE_MAX_ITEMS)
    except FileNotFoundError:
        return empty, source("empty", "no judgement recorded yet: gt_active.py writes the Active View's items here")
    except Unreadable as exc:
        return empty, source("unknown", "the Active View folder %s" % exc)
    ids = sorted(m.group(1) for m in (ITEM_FILE_RE.match(n) for n in names) if m)
    skipped = max(0, len(ids) - ACTIVE_MAX_ITEMS)
    cards, bad_total, unknown, problems = [], 0, 0, []
    ground = read_ground(home)
    for iid in ids[:ACTIVE_MAX_ITEMS]:
        recs, bad, err, _size = load_journal(os.path.join(folder, "%s%s%s" % (M.ITEM_PREFIX, iid, M.ITEM_SUFFIX)),
                                             M.ITEM_OPS, iid, ground)
        bad_total += bad
        if err == "absent":
            continue
        if err:
            unknown += 1
            cards.append({"id": iid, "unknown": T("unknown: " + err, 120), "group": "unknown"})
            continue
        if not recs:
            unknown += 1
            cards.append({"id": iid, "unknown": "unknown: the journal holds no readable record", "group": "unknown"})
            continue
        card = trim_card(M.fold_item(iid, recs))
        card["copy"] = cmd(["python3", os.path.join(HERE, "gt_active.py"), "show", iid])
        cards.append(card)
    g_recs, g_bad, g_err, _ = load_journal(os.path.join(folder, M.GLOBAL_FILE), M.GLOBAL_OPS)
    bad_total += g_bad
    g = M.fold_global(g_recs)
    if g_err and g_err != "absent":
        problems.append("%s: %s" % (M.GLOBAL_FILE, g_err))
    order = {name: i for i, name in enumerate(M.GROUPS)}
    cards.sort(key=lambda c: c.get("updated", ""), reverse=True)                  # newest first, then by group
    cards.sort(key=lambda c: order.get(c.get("group"), len(order)))
    counts = {"running": 0, "waiting": 0, "closed": 0, "not_started": 0, "unknown_items": unknown}
    for c in cards:
        if c.get("unknown"):
            continue
        counts[{"Running": "running", "Waiting on a verdict": "waiting", "Closed": "closed"}.get(c["group"], "not_started")] += 1
    decisions = [d for d in g["decisions"]]
    counts["decisions_open"] = sum(1 for d in decisions if d["state"] == "open")
    counts["items_more"] = max(0, len(cards) - ACTIVE_SHOW_ITEMS) + skipped
    counts["bad_lines"] = bad_total
    active = {"items": cards[:ACTIVE_SHOW_ITEMS], "events": g["events"][:SHOW], "decisions": decisions[:SHOW],
             "incident": g["incident"], "rules": g["rules"][:30], "facts": g["facts"], "counts": counts}
    if unknown:
        problems.append("%d item journal(s) could not be read" % unknown)
    if bad_total:
        problems.append("%d journal line(s) did not check and were ignored" % bad_total)
    if skipped:
        problems.append("only %d item files were read (%d more)" % (ACTIVE_MAX_ITEMS, skipped))
    if unknown and not [c for c in cards if not c.get("unknown")] and not g_recs:
        return active, source("unknown", "; ".join(problems))
    have = bool(cards) or bool(g_recs)
    return active, source("ok" if have else "empty", "; ".join(problems) or ("" if have else "no judgement recorded yet"))


# --- the whole reply ---------------------------------------------------------------------------------------------
def read_live(home, now, runs, agents):
    """GT Live's project view (gt_live_data.py: the one part that asks the process table; this file runs nothing)."""
    try:
        import gt_live_data
        root = vault_root(home)
        vault = root if vault_view(home) else None
        live = gt_live_data.collect(home, now, str(vault) if vault else None, runs, agents,
                                    lock_vault=str(root) if root else None)
        live["view"] = session_view(home)
        wf = workflow_scripts(home)
        named = {r["run"]: r.get("name") for r in runs}
        for r in live.get("runs") or []:
            if wf and named.get(r["run"]):
                r["copy"] = cmd(["python3", os.path.join(str(wf), "gt_workflow.py"), "run", named[r["run"]],
                                 "--abandon", r["run"]])
        return live
    except Exception as exc:                                # noqa: BLE001 -- the other sections still show
        return {"state": "unknown", "why": "the project view could not be read (%s)" % type(exc).__name__}


def session_view(home):
    """The console's ui_session_view setting: how much of a session shows by default. GT Live follows it."""
    try:
        v = load_json(os.path.join(home, ".claude", "vault-config.json"), 256 * 1024)[0].get("ui_session_view")
    except (OSError, Unreadable):
        v = None
    return v if v in ("minimal", "typical", "full", "everything") else "typical"


def vault_view(home):
    """The console's ui_vault_view, read as gt_work_data reads it: off means no vault text on any page."""
    try:
        cfg = load_json(os.path.join(home, ".claude", "vault-config.json"), 256 * 1024)[0]
    except (OSError, Unreadable):
        return False
    v = cfg.get("ui_vault_view")
    return v == "on" if v is not None else "ui_vault_view" not in cfg


def read_farm_job_events(home, farm_jobs):
    out = {}
    if not isinstance(farm_jobs, list):
        return out
    for j in farm_jobs:
        if not isinstance(j, dict):
            continue
        jid = j.get("id")
        if not isinstance(jid, str) or not FARM_JOB_ID_RE.match(jid):
            continue
        events = []
        path = os.path.join(gt_home(home), "farm", "jobs", jid, "events.jsonl")
        try:
            raw = read_file(path, 16 * 1024, tail=True)
            for ln in raw.split(b"\n"):
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    r = json.loads(ln.decode("utf-8"))
                except Exception:
                    continue
                if not isinstance(r, dict):
                    continue
                t = r.get("t")
                if isinstance(t, bool) or not isinstance(t, (int, float)) or not math.isfinite(t):
                    continue
                ev = r.get("event")
                if not isinstance(ev, str):
                    continue
                events.append({"t": t, "event": T(ev, 60)})
                if len(events) >= 50:
                    break
        except Exception:
            events = []
        out[jid] = events
    return out


_TITLE_TAIL = re.compile(r"-(?:\d+|tests\d*)$")


def dart_title(name):
    """The build's title: a row name without a leading "row-" and a trailing "-<digits>", "-tests" or "-tests<digits>"."""
    name = name[4:] if name.startswith("row-") else name
    return _TITLE_TAIL.sub("", name)


def dart_queue_roots(home):
    """Folders that hold a DART queue: the developer machine's, then GT_DART_HOME or the shipped module's state folder.
    The same folder named twice is listed once; nothing checks that one exists."""
    roots = [os.path.join(home, ".gt-scratch", "dartq"),
             os.environ.get("GT_DART_HOME") or os.path.join(gt_home(home), "state", "dart", "queue")]
    seen, out = set(), []
    for r in roots:
        real = os.path.realpath(r)
        if real not in seen:
            seen.add(real)
            out.append(r)
    return out


def _job_files(folder, newest_first=False):
    try:
        names = [n for n in os.listdir(folder) if n.endswith(".json")]
    except OSError:
        return []
    found = []
    for n in names:
        path = os.path.join(folder, n)
        try:
            found.append((os.stat(path).st_mtime, path))
        except OSError:
            continue
    found.sort(reverse=True)
    return found[:200]


def _job_record(path):
    try:
        rec = json.loads(read_file(path, 65536).decode("utf-8"))
    except (OSError, Unreadable, ValueError):
        return None
    return rec if isinstance(rec, dict) and isinstance(rec.get("title"), str) and rec["title"] else None


def dart_jobs(roots):
    """-> ({title: job}, {title: finished mtime}). job = {"state": "queued"|"running", "cmd": [...], "started": str,
    "mtime": float}; a title found running anywhere counts as running."""
    jobs, finished = {}, {}
    for root in roots:
        for state in ("queue", "running"):
            for mtime, path in _job_files(os.path.join(root, state)):
                rec = _job_record(path)
                if rec is None:
                    continue
                title = rec["title"]
                if title in jobs and (jobs[title]["state"] == "running" or state == "queue"):
                    continue
                cmd = rec.get("cmd")
                started = rec.get("started")
                jobs[title] = {"state": "running" if state == "running" else "queued", "mtime": mtime,
                               "cmd": [c for c in cmd if isinstance(c, str)] if isinstance(cmd, list) else [],
                               "started": started if isinstance(started, str) else ""}
        for mtime, path in _job_files(os.path.join(root, "finished")):
            rec = _job_record(path)
            if rec is not None and mtime > finished.get(rec["title"], 0):
                finished[rec["title"]] = mtime
    return jobs, finished


def dart_desc(home, cmd):
    """The first "# " heading of the build's --design file, cut to 160 characters; "" when unreadable or outside
    <home>/.gt-scratch/ and <home>/.claude/golden-thread/."""
    try:
        path = cmd[cmd.index("--design") + 1]
        real = os.path.realpath(path)
        ok = [os.path.realpath(os.path.join(home, ".gt-scratch")), os.path.realpath(gt_home(home))]
        if not any(real.startswith(r + os.sep) for r in ok):
            return ""
        for line in read_file(real, 65536).decode("utf-8", "replace").splitlines():
            if line.startswith("# "):
                return T(line[2:].strip(), 160)
    except (ValueError, IndexError, OSError, Unreadable):
        pass
    return ""


def dart_stage(home, title):
    """Where a running build is: starting, writing tests, building, testing, reviewing or committing. Never raises."""
    try:
        if not isinstance(title, str) or not re.fullmatch(r"[A-Za-z0-9._-]+", title):
            return "starting"
        scratch = os.path.join(home, ".gt-scratch", "keep")
        runs = os.path.join(scratch, "dart", "run")
        pat = re.compile(r"row-%s-(tests\d*|\d+)\.[0-9a-f]+" % re.escape(title))
        newest, when = None, 0.0
        for n in os.listdir(runs):
            if pat.fullmatch(n):
                m = os.stat(os.path.join(runs, n)).st_mtime
                if newest is None or m > when:
                    newest, when = n, m
        if newest is None:
            return "starting"
        packet, pwhen = None, 0.0
        for f in glob.glob(os.path.join(scratch, "feed-item-%s-*" % glob.escape(title), "feed", "*", "review-*.md")):
            if f.endswith(".reply.json"):
                continue
            m = os.stat(f).st_mtime
            if packet is None or m > pwhen:
                packet, pwhen = f, m
        if packet is not None and pwhen > when:
            return "committing" if os.path.exists(packet + ".reply.json") or os.path.exists(packet[:-3] + ".reply.json") else "reviewing"
        if "-tests" in newest:
            return "writing tests"
        replies = os.path.join(runs, newest, "replies")
        return "testing" if os.path.isdir(replies) and os.listdir(replies) else "building"
    except (OSError, ValueError):
        return "starting"


_SECRET_LINE = re.compile(r"password|secret|token", re.I)
_LONG_KEY = re.compile(r"[A-Za-z0-9+/=_-]{32,}")


def _scrub_transcript(raw):
    """The last 40 lines and 4000 characters of a build's output, long keys and secret-looking lines removed."""
    text = raw.decode("utf-8", "replace")
    lines = text.splitlines()[-40:]
    lines = ["[line withheld]" if _SECRET_LINE.search(line) else _LONG_KEY.sub("...", line) for line in lines]
    return "\n".join(lines)[-4000:]


def dart_transcripts(home):
    """{job title: scrubbed transcript} from the queue records in <home>/.gt-scratch/dartq/{queue,running,finished}.
    Only an output file inside <home>/.gt-scratch/ is read; anything else gives no entry."""
    scratch = os.path.realpath(os.path.join(home, ".gt-scratch"))
    found = []
    for folder in ("queue", "running", "finished"):
        base = os.path.join(scratch, "dartq", folder)
        try:
            names = os.listdir(base)
        except OSError:
            continue
        for fname in names:
            if not fname.endswith(".json"):
                continue
            path = os.path.join(base, fname)
            try:
                found.append((os.stat(path).st_mtime, path))
            except OSError:
                continue
    out = {}
    for _, path in sorted(found, reverse=True)[:400]:           # newest record of a title wins
        try:
            with open(path, "rb") as fh:
                rec = json.loads(fh.read(65536).decode("utf-8", "replace"))
            title, target = rec.get("title"), rec.get("out")
            if not isinstance(title, str) or not isinstance(target, str) or title in out:
                continue
            real = os.path.realpath(target)
            if not real.startswith(scratch + os.sep):
                continue
            size = os.path.getsize(real)
            with open(real, "rb") as fh:
                fh.seek(max(0, size - 65536))
                out[title] = _scrub_transcript(fh.read(65536))
        except (OSError, ValueError, TypeError, AttributeError):
            continue
    return out


def read_dart(home, now):
    """Fold the newest DART record and event for each job, ordered by last activity."""
    tools = os.path.join(home, "gt-worktrees", "tools")
    record_dir = tools if os.path.isdir(tools) else os.path.join(home, ".gt-scratch", "keep", "dart")
    labels = {}
    try:
        worker_data = json.loads(read_file(os.path.join(home, ".gt-scratch", "dart-workers.json"), 262144))
        workers = worker_data.get("workers", {})
        if isinstance(workers, dict):
            entries = workers.items()
        elif isinstance(workers, list):
            entries = ((entry.get("name"), entry) for entry in workers if isinstance(entry, dict))
        else:
            entries = ()
        for name, entry in entries:
            if isinstance(name, str):
                label = entry.get("label") if isinstance(entry, dict) else None
                labels[name] = label if isinstance(label, str) else name
    except Exception:
        labels = {}
    records, events = {}, {}
    problems, skipped = [], 0
    for path, name_key, latest in (
        (os.path.join(record_dir, "jobs.jsonl"), "name", records),
        (os.path.join(gt_home(home), "farm", "dart-events.jsonl"), "job", events),
    ):
        try:
            raw = read_file(path, 262144, tail=True)
        except FileNotFoundError:
            continue
        except (Unreadable, OSError) as exc:
            problems.append("%s: %s" % (os.path.basename(path), exc))
            continue
        lines = raw.split(b"\n")
        if not lines[-1]:
            lines.pop()  # A trailing newline ends the last line; it does not add a blank line.
        for line in lines:
            try:
                row = json.loads(line.decode("utf-8"))
                name = row.get(name_key) if isinstance(row, dict) else None
                if not isinstance(name, str) or len(name) > 120:
                    raise ValueError("invalid job name")
                if name_key == "name":
                    at = time.mktime(time.strptime(row.get("at"), "%Y-%m-%d %H:%M"))
                else:
                    at = row.get("t")
                    if isinstance(at, bool) or not isinstance(at, (int, float)):
                        raise ValueError("invalid event time")
                    at = float(at)
                    if not math.isfinite(at):
                        raise ValueError("non-finite event time")
            except (ValueError, TypeError, OverflowError, OSError, RecursionError):
                skipped += 1
                continue
            if name not in latest or at >= latest[name][0]:
                latest[name] = (at, row)

    transcripts = dart_transcripts(home)
    roots = dart_queue_roots(home)
    qjobs, finished = dart_jobs(roots)
    last = {}
    for name in records.keys() | events.keys():
        stamps = [t for t in (records.get(name, (None,))[0], events.get(name, (None,))[0]) if t is not None]
        key = (max(stamps), name)
        title = dart_title(name)
        if title not in last or key > last[title]:
            last[title] = key
    found = []
    for name in records.keys() | events.keys():
        record_at, record = records.get(name, (None, {}))
        event_at, event = events.get(name, (None, {}))
        newer = event_at is not None and (record_at is None or event_at > record_at)
        activity = event_at if newer else record_at
        rounds = record.get("rounds")
        rounds = rounds if isinstance(rounds, list) else []
        result = record.get("result", "")
        result = result if isinstance(result, str) else ""
        engine = failure = route = ""
        for rnd in rounds:
            if not isinstance(rnd, dict):
                continue
            if isinstance(rnd.get("engine"), str) and rnd["engine"]:
                engine = rnd["engine"]
            if isinstance(rnd.get("route"), str) and rnd["route"]:
                route = rnd["route"]
            if isinstance(rnd.get("error"), str) and rnd["error"]:
                failure = rnd["error"]
        worker_names = record.get("workers")
        worker_names = worker_names if isinstance(worker_names, list) else []
        worker_labels = "+".join(labels.get(name, name) for name in worker_names if isinstance(name, str))
        route = "-".join(part for part in (route, worker_labels) if part)
        word = ""
        if newer:
            engine = event["engine"] if isinstance(event.get("engine"), str) else ""
            word = event["event"] if isinstance(event.get("event"), str) else ""

        title = dart_title(name)
        current = last.get(title, (0, name))[1] == name and not (
            finished.get(title, 0) > event_at and qjobs.get(title, {}).get("state") != "running") if newer else True
        if newer and word in ("waiting", "paused", "refused"):
            state = "waiting"
        elif newer and word == "held":
            state = "held"
        elif newer and abs(now - event_at) <= 1800 and current and (
                not result.startswith(("stopped", "not-built", "committed", "held"))
                or word in ("received", "sent")):
            state = "running"
        elif result.startswith("committed"):
            state = "committed"
        elif result.startswith("held"):
            state = "held"
        elif result.startswith(("stopped", "not-built")) or "rejected" in result:
            state = "failed"
        else:
            state = "done"
        found.append((activity, name, {
            "name": T(name, 80), "state": T(state), "engine": T(engine), "rounds": len(rounds),
            "result": T(result, 300), "event": T(word), "age_s": ago(now, activity)[0], "failure": T(failure),
            "route": T(route), "transcript": transcripts.get(title, ""), "item": T(title, 80), "desc": "",
            "elapsed_s": None, "server": T(worker_labels),
        }))

    found.sort(key=lambda entry: (-entry[0], entry[1]))
    recorded = [row for _, _, row in found]
    queued_rows, running_rows = [], []
    for title in sorted(qjobs):
        job = qjobs[title]
        mine = [r for r in recorded if r["name"] == "row-" + title or r["name"].startswith("row-" + title + "-")]
        if mine:
            row = mine[0]                      # newest: the list is ordered by last activity
        else:
            row = {"name": T("row-" + title, 80), "state": "", "engine": "", "rounds": 0, "result": "", "event": "",
                   "age_s": None, "failure": "", "route": "", "transcript": transcripts.get(title, ""), "server": ""}
        row["state"], row["item"], row["desc"] = job["state"], T(title, 80), dart_desc(home, job["cmd"])
        since = job["mtime"]
        if job["state"] == "running":
            try:
                since = time.mktime(time.strptime(job["started"], "%Y-%m-%d %H:%M:%S"))
            except (ValueError, OverflowError):
                since = None
        row["elapsed_s"] = max(0, int(now - since)) if isinstance(since, (int, float)) else None
        (running_rows if job["state"] == "running" else queued_rows).append(row)
    for row in running_rows + queued_rows:
        row["stage"] = dart_stage(home, row["item"]) if row["state"] == "running" else "queued"
    taken = {id(r) for r in running_rows + queued_rows}
    rest = [r for r in recorded if id(r) not in taken]
    for row in rest:
        row.setdefault("stage", row["state"])
    rows = (running_rows + queued_rows + rest)[:40]
    skipped_why = "%d line(s) skipped" % skipped if skipped else ""
    if problems:
        return rows, source("unknown", "; ".join(problems + ([skipped_why] if skipped else [])))
    if rows:
        return rows, source("ok", skipped_why)
    return [], source("empty", skipped_why or "no DART job is recorded")


def read_repair(home):
    """What build self-repair did: <home>/.gt-scratch/dartq/repair.json, every text scrubbed as a DART row's is. An
    absent, oversized or bad file is an empty section, never an error."""
    try:
        doc, _ = load_json(os.path.join(home, ".gt-scratch", "dartq", "repair.json"), REPAIR_MAX)
    except (OSError, Unreadable):
        doc = {}

    def text(v, cap=200):
        return T(v, cap) if isinstance(v, str) else ""

    def count(v):
        return v if isinstance(v, int) and not isinstance(v, bool) and 0 <= v < 1000000 else 0

    items = [x for x in doc.get("items") if isinstance(x, dict)] if isinstance(doc.get("items"), list) else []
    need = [x for x in doc.get("needs_person") if isinstance(x, str)] if isinstance(doc.get("needs_person"), list) else []
    return {"top_cause": text(doc.get("top_cause")), "top_cause_rounds": count(doc.get("top_cause_rounds")),
            "not_passed_rounds": count(doc.get("not_passed_rounds")),
            "needs_person": [text(x, 80) for x in need[:REPAIR_SHOW]],
            "needs_person_more": max(0, len(need) - REPAIR_SHOW),
            "items": [{"item": text(x.get("item"), 80), "cause": text(x.get("cause")), "tries": count(x.get("tries")),
                       "state": text(x.get("state"), 80)} for x in items[:REPAIR_SHOW]],
            "more": max(0, len(items) - REPAIR_SHOW)}


def build(home, now=None):
    now = time.time() if now is None else now
    wf = workflow_scripts(home)
    recs, bad_lines, s_agents = read_agent_records(home, now)
    agents, unmatched, events = fold_agents(recs, now)
    runs, s_runs, runs_skipped = read_runs(home, now, wf)
    jobs, s_jobs, jobs_locked = read_jobs(home, now, HERE)
    parks, s_review = read_parks(home, wf)
    active, s_active = read_active(home, now)
    rows = gt_live_jobs.jobs(root=os.path.join(gt_home(home), "farm", "jobs"))
    dart_rows, dart_source = read_dart(home, now)
    waiting = []
    for r in runs:
        if r["status"] == "waiting" and r["waits_for"] == "owner":
            waiting.append({"source": "run", "title": r["name"] or "a workflow run", "run": r["run"],
                            "step": r["step"], "kind": r["kind"], "text": r["note"], "flow": r["flow"],
                            "age_s": r["changed_s"]})
    for j in jobs:
        if j["state"] == "needs-owner":
            waiting.append({"source": "job", "title": "job %d" % j["id"], "job": j["id"], "text": j["question"],
                            "project": j["project"], "copy": j["copy"], "age_s": j["updated_s"]})
    for p in parks:
        waiting.append({"source": "review", "title": p["item"], "parked": p["parked"], "round": p["round"],
                        "copy": p.get("copy"), "age_s": None})
    live = [a for a in agents if a["state"] in ("running", "stale")]
    done = [a for a in agents if a["state"] not in ("running", "stale")]
    doc = {"schema": SCHEMA, "page": "active", "as_of": now,
           "sources": {"agents": s_agents, "runs": s_runs, "jobs": s_jobs, "review": s_review, "active": s_active},
           "active": active,
           "farm_jobs": rows[:SHOW],
           "job_items": gt_live_jobs.job_items(rows)[:SHOW],
           "dart": {"jobs": dart_rows[:SHOW], "more": max(0, len(dart_rows) - SHOW), "source": dart_source},
           "farm_job_events": read_farm_job_events(home, rows[:SHOW]),
           "repair": read_repair(home),
           "workflow_module": bool(wf),
           "now": {"agents": live[:SHOW], "ended": done[:SHOW], "runs": runs[:SHOW], "jobs": jobs[:SHOW]},
           "waiting": waiting[:SHOW], "events": events[:SHOW],
           "counts": {"agents_live": len(live), "agents_stale": sum(1 for a in live if a["state"] == "stale"),
                      "agents_ended": len(done), "unmatched_ends": unmatched, "unreadable_lines": bad_lines,
                      "runs": len(runs), "runs_more": max(0, len(runs) - SHOW) + runs_skipped,
                      "jobs": len(jobs), "jobs_more": max(0, len(jobs) - SHOW), "jobs_locked": jobs_locked,
                      "waiting": len(waiting), "waiting_more": max(0, len(waiting) - SHOW),
                      "events_more": max(0, len(events) - SHOW),
                      "farm_jobs": len(rows), "farm_jobs_more": max(0, len(rows) - SHOW)},
           "stale_after_min": AGENT_STALE_S // 60, "quiet_after_min": RUN_QUIET_S // 60, "stuck_after_min": JOB_STUCK_MIN,
           "trimmed": False}
    doc["live"] = read_live(home, now, runs, live + done)
    return fit(doc)


def _size(doc):
    return len(json.dumps(doc, ensure_ascii=False, sort_keys=True).encode("utf-8"))


def fit(doc, cap=OUT_CAP):
    """L3: keep the reply under cap, dropping closed items first: events, then ended agents, then the oldest of each
    open list. Says so (trimmed)."""
    if _size(doc) > cap and doc.get("farm_job_events"):
        doc["farm_job_events"] = {}
        doc["trimmed"] = True
    for key in ("console", "procs", "agents"):          # the project view's detail goes first, whole kinds at a time
        if _size(doc) > cap:
            for s in (doc.get("live") or {}).get("sessions") or []:
                s[key] = []
            doc["trimmed"] = True
    order = [("events",), ("farm_jobs",), ("job_items",), ("dart", "jobs"), ("active", "events"), ("now", "ended"), ("now", "jobs"), ("now", "runs"), ("waiting",),
             ("active", "items"), ("now", "agents")]
    for path in order:
        while _size(doc) > cap:
            box = doc
            for k in path[:-1]:
                box = box[k]
            lst = box[path[-1]]
            if not lst:
                break
            if len(lst) > 1:
                del lst[len(lst) // 2:]
            else:
                del lst[:]
            doc["trimmed"] = True
    return doc


def main():
    try:
        home = os.environ.get("HOME") or os.path.expanduser("~")
        out = build(home)
    except Exception as exc:                                # noqa: BLE001 -- the page shows "unknown", with why
        out = {"schema": SCHEMA, "page": "active", "error": "the Active View could not be read (%s)" % type(exc).__name__,
               "state": "unknown"}
    sys.stdout.write(json.dumps(out, ensure_ascii=False, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
