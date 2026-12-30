#!/usr/bin/env python3
"""agent_spawn_guard.py: a Claude Code PreToolUse hook for the Agent tool. It makes the starting model a table
lookup, not a habit (owner rule: start at the cheapest rung that can do the work).

An Agent spawn (a fresh general-purpose agent) must carry, in the first lines of its prompt:
    KIND: <a kind from KINDS below, or from pick_model.py --kinds when that file is installed>
    REASON: <one line>            only needed when the model asked for is ABOVE the table's pick for that kind
It is DENIED, with the reason shown to the model, when
  - there is no KIND line, or the kind is unknown;
  - the model (or effort level, for opus and fable) is above what pick_model.py gives that kind and there is no REASON.
    The dart module does not ship pick_model.py: when it is absent this model-level check is skipped, the kinds come
    from KINDS below, and the build block works all the same.
Build and review work goes to DART first (owner 2026-12-01: sending to DART IS the build action):
  - build-ui, build-tool, build-logic, console-build need `DART-FAILED: <job name>`, and jobs.jsonl must show that job
    failing at least twice, or `DART-NO-ENGINE: <job id>` where that run is today's latest of its job and found no
    engine;
  - build-security, build-approvals need `SECURITY-CRITICAL: <why>` AND one of `DART-FAILED: <job name>` (as above),
    `DART-NO-ENGINE: <job id>` (as above) or `DART-REFUSED: <job id>` naming a run DART blocked;
Review, search and research kinds are allowed with no further condition (owner 2026-12-28: sub agents are blocked for
BUILDING only).
Send with: python3 dart.py build ...

Every spawn is logged to agent_spawn_guard.log beside this file. Fork, Explore, Plan and other typed agents are not
checked. ANY error here allows the spawn (fail open): this guard must never block work because it is broken.
"""
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
JOBS = os.path.join(HERE, "jobs.jsonl")
STATE_JOBS = os.path.join(os.path.expanduser("~"), ".gt-scratch/keep/dart/jobs.jsonl")
LOG = os.path.join(HERE, "agent_spawn_guard.log")
sys.path.insert(0, HERE)

MODELS = ["haiku", "sonnet", "opus", "fable"]
EFFORTS = ["low", "medium", "high", "xhigh", "max"]
KIND_RE = re.compile(r"^\s*KIND:\s*([a-z][a-z-]*)\s*$", re.M)
REASON_RE = re.compile(r"^\s*REASON:\s*(\S.*)$", re.M)
SECURITY_RE = re.compile(r"^\s*SECURITY-CRITICAL:\s*(\S.*)$", re.M)
WRAPPER_MARKERS = ("launch_item.py", "dartq.py", "dart_item.py", "dart.py build")
WRAPPER_OK_RE = re.compile(r"^\s*DART-WRAPPER-OK:\s*(\S.*)$", re.M)


DART_BUILDS = ("build-ui", "build-tool", "build-logic", "console-build")
SECURE_BUILDS = ("build-security", "build-approvals")
# The kinds this guard knows when pick_model.py is not installed (the dart module does not ship it). Same names as
# pick_model.TABLE; when pick_model.py is present its table is used instead.
KINDS = ("farm-function", "build-ui", "build-tool", "build-logic", "build-security", "build-approvals", "fix-low",
         "fix-pass", "review-small", "review-logic", "review-security", "review-security-top", "recheck-new", "recheck",
         "console-build", "console-review", "console-recheck", "console-review-deep", "docs", "lookup", "design",
         "design-cross")
FAILED_RE = re.compile(r"^\s*DART-FAILED:\s*([A-Za-z0-9._-]+)\s*$", re.M)
NO_ENGINE_RE = re.compile(r"^\s*DART-NO-ENGINE:\s*([A-Za-z0-9._-]+)\s*$", re.M)
DART_REFUSED_RE = re.compile(r"^\s*DART-REFUSED:\s*([A-Za-z0-9._-]+)\s*$", re.M)


PRIOR_KINDS = ("build-ui", "build-tool", "build-logic", "build-security", "build-approvals", "console-build",
               "design", "design-cross")
PRIOR_RE = re.compile(r"^\s*PRIOR-WORK:\s*(\S.*?)\s*$", re.M)
REUSES_RE = re.compile(r"^\s*PRIOR-WORK-REUSES:\s*(\S.*)$", re.M)


def dart_lines(name):
    """The job's finished lines in jobs.jsonl. A crash (the job is taken up again) and a duplicate-run notice are not
    results. Raises OSError."""
    opened = False
    first_error = None
    for path in (JOBS, STATE_JOBS):
        try:
            f = open(path, encoding="utf-8")
        except OSError as exc:
            if first_error is None:
                first_error = exc
            continue
        opened = True
        with f:
            for line in f:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(rec, dict) or rec.get("name") != name:
                    continue
                result = str(rec.get("result") or "")
                if not result.startswith(("crashed", "not run: already running")):
                    yield rec
    if not opened:
        raise first_error


def dart_failures(name):
    """How many rounds jobs.jsonl shows failing for the job called `name`. One job id counts once, its latest line."""
    latest, loose = {}, []
    try:
        for rec in dart_lines(name):
            if rec.get("job_id"):
                latest[rec["job_id"]] = rec
            else:
                loose.append(rec)
    except OSError:
        return 0
    return sum(1 for rec in loose + list(latest.values()) for r in rec.get("rounds") or [] if r.get("passed") is False)


def dart_had_no_engine(name):
    """True when the latest run logged for the job `name` is from today and DART offered it no engine."""
    last = None
    try:
        for last in dart_lines(name):
            pass
    except OSError:
        return False
    if not last or not str(last.get("at") or "").startswith(time.strftime("%Y-%m-%d")):
        return False
    return _no_engine(last)


def run_had_no_engine(job_id):
    """True when the run `job_id` is today's latest run of its job and DART offered it no engine."""
    name, dot, tail = job_id.rpartition(".")
    if not (dot and name and re.fullmatch(r"[0-9a-f]{6,}", tail)):
        return False
    last = None
    try:
        for last in dart_lines(name):
            pass
    except OSError:
        return False
    if not last or last.get("job_id") != job_id or not str(last.get("at") or "").startswith(time.strftime("%Y-%m-%d")):
        return False
    return _no_engine(last)


def _no_engine(rec):
    """True when the logged run `rec` shows that DART offered it no engine."""
    rounds = [r for r in rec.get("rounds") or [] if isinstance(r, dict)]
    # owner, 2026-12-05: DART's own "no engine may take it" counts; DART writes it as the no_engine field
    if rec.get("blocked"):               # a blocked run: only the field counts
        return rec.get("no_engine") is True
    return rec.get("no_engine") is True or any(r.get("error") == "no_engine" for r in rounds)


def dart_refused(job_id):
    """True when jobs.jsonl shows the run `job_id` blocked by DART (its content or level refusal)."""
    name, dot, _ = job_id.rpartition(".")
    if not dot:
        return False
    try:
        return any(rec.get("job_id") == job_id and str(rec.get("result") or "").startswith("blocked:")
                   for rec in dart_lines(name))
    except OSError:
        return False


# Owner, 2026-12-12 06:52: until 13:45 that day, builds of DART's own code in tools/ may go to Claude, to use the weekly
# allowance before its reset. Plugin code still goes to DART. It closes by itself; delete this block any time after.
BUILD_WINDOW = ((2026, 12, 12, 6, 50), (2026, 12, 12, 13, 45))
BUILD_WINDOW_RE = re.compile(r"^\s*BUILD-WINDOW:\s*dart-tools\s*$", re.M)


def build_window_open(now=None):
    t = time.localtime(now) if now is not None else time.localtime()
    return BUILD_WINDOW[0] <= tuple(t[:5]) < BUILD_WINDOW[1]


# Owner, 2026-12-21 18:54: a Claude agent may build DART's own code (DART cannot always repair itself). The prompt names
# the files on a `DART-CODE:` line and every one must be DART's own; all other code still goes to DART first.
DART_CODE_RE = re.compile(r"^\s*DART-CODE:\s*(\S.*?)\s*$", re.M)


def dart_code(head):
    """True when the head has a DART-CODE line and every path on it is DART's own code."""
    m = DART_CODE_RE.search(head)
    paths = [p for p in re.split(r"[\s,]+", m.group(1)) if p] if m else []
    return bool(paths) and all(
        ".." not in p.split("/") and ("golden-thread-dart/" in p or "gt-worktrees/tools/" in p
                                      or os.path.basename(p).startswith("dart")) for p in paths)


def dart_first(kind, head):
    """-> why this spawn must go to DART instead, or "" when it may run on Claude."""
    tool = os.path.join(HERE, "dart.py")
    if kind in DART_BUILDS:
        if dart_code(head):
            return ""
        if build_window_open() and BUILD_WINDOW_RE.search(head):
            return ""
        m = FAILED_RE.search(head)
        if m and dart_failures(m.group(1)) >= 2:
            return ""
        m = NO_ENGINE_RE.search(head)
        if m and run_had_no_engine(m.group(1)):
            return ""
        return ("A %s is a DART job, not a Claude agent: write the tests, then `python3 %s build NAME --brief-file F "
                "--edit PATH --tests test_x` (one file or behaviour per job). Claude takes it only after DART failed it "
                "twice (`DART-FAILED: <job name>`) or had no engine for it (`DART-NO-ENGINE: <job id>`, "
                "the id on DART's \"job\" line)." % (kind, tool))
    if kind in SECURE_BUILDS:
        if not SECURITY_RE.search(head):
            return ("A %s stays on Claude only as security-critical work: add `SECURITY-CRITICAL: <why>`, or send it to "
                    "DART." % kind)
        if dart_code(head):
            return ""
        m = FAILED_RE.search(head)
        if m and dart_failures(m.group(1)) >= 2:
            return ""
        m = NO_ENGINE_RE.search(head)
        if m and run_had_no_engine(m.group(1)):
            return ""
        m = DART_REFUSED_RE.search(head)
        if m and dart_refused(m.group(1)):
            return ""
        return ("A %s needs a recorded DART refusal as well as SECURITY-CRITICAL (owner 2026-12-06): add `DART-FAILED: "
                "<job name>` (two failed rounds), `DART-NO-ENGINE: ...` or `DART-REFUSED: <job id>` (a run DART blocked), "
                "after sending it with `python3 %s build ...`." % (kind, tool))
    return ""                            # owner 2026-12-28: only building is blocked; reviews and searches run


def prior_work_gate(kind, head):
    """-> why a build or design spawn is refused for want of a prior-work report, or "" when it may go on."""
    if kind not in PRIOR_KINDS:
        return ""
    try:
        import prior_work
    except Exception:                                    # noqa: BLE001 -- prior_work.py not installed: no gate
        return ""
    tool = os.path.join(HERE, "prior_work.py")
    m = PRIOR_RE.search(head)
    if not m:
        return ("Search prior work first (owner 2026-12-06): run `python3 %s --terms WORD... --files PATH... --out REPORT`, "
                "then add `PRIOR-WORK: REPORT` to the prompt. Exit 3 means something was found: read it and add "
                "`PRIOR-WORK-REUSES: <what this reuses, or why none of it applies>`." % tool)
    ok, why, hits = prior_work.check_report(m.group(1))
    if not ok:
        return "PRIOR-WORK line refused: %s." % why
    if hits and not REUSES_RE.search(head):
        return ("The prior-work report lists %d finding(s): read %s and add `PRIOR-WORK-REUSES: <what this reuses, or why "
                "none of it applies>`." % (hits, m.group(1)))
    return ""


def load_pick_model():
    """-> the pick_model module when it is installed beside this file and its TABLE is usable, else None."""
    try:
        import pick_model as pm
        table = pm.TABLE
        if isinstance(table, dict) and table and all(
                isinstance(v, (tuple, list)) and len(v) >= 2 for v in table.values()):
            return pm
    except Exception:                                    # noqa: BLE001 -- absent or broken: go on without the table
        pass
    return None


def no_kind_message(kinds, pm):
    """The denial for a spawn with no KIND line: how to label it, from what is installed."""
    msg = ("This agent spawn has no KIND line. Start the prompt with a line `KIND: <kind>` naming the work, one of: %s. "
           "Build kinds (%s) go to DART first (`python3 %s build ...`); the other kinds run as labelled."
           % (", ".join(kinds), ", ".join(DART_BUILDS + SECURE_BUILDS), os.path.join(HERE, "dart.py")))
    if pm:
        msg += (" `python3 %s <kind>` prints the model and effort to use; a model above the table also needs a "
                "`REASON: ...` line." % os.path.join(HERE, "pick_model.py"))
    return msg


def decide(tool_input):
    """-> (allow, message, record)"""
    pm = load_pick_model()
    kinds = list(pm.TABLE) if pm else list(KINDS)
    if (tool_input.get("subagent_type") or "general-purpose") not in ("general-purpose", "claude"):
        return True, "", {"skipped": "typed agent"}
    prompt = tool_input.get("prompt") or ""
    if any(m in prompt for m in WRAPPER_MARKERS) and not WRAPPER_OK_RE.search(prompt):
        return False, ("A DART build runs as its own detached process. Start it yourself with "
                       "`python3 -B ~/.gt-scratch/launch_item.py TITLE BRIEF LOCK EDIT --read ...` (write the brief in "
                       "the shared shape and lint it with lint_brief.py); a Claude subagent in front of it hides the "
                       "job's log, state and cost from the optimizer. To override once, add a line "
                       "`DART-WRAPPER-OK: <why>` to the prompt."), {"dart_wrapper": True}
    head = "\n".join(prompt.splitlines()[:12])
    k = KIND_RE.search(head)
    model = (tool_input.get("model") or "").lower() or None
    effort = (tool_input.get("effort") or "").lower() or None
    rec = {"model": model, "effort": effort, "kind": k.group(1) if k else None}
    if not k:
        return False, no_kind_message(kinds, pm), rec
    kind = k.group(1)
    until = pm.farm_only_active() if pm and hasattr(pm, "farm_only_active") else None
    if until and not SECURITY_RE.search(head) and pm.TABLE.get(kind, ("",))[0] != "farm":
        rec["farm_only"] = until
        return False, ("FARM-ONLY until %s (owner 2026-11-17: farm models only for two days). Run this on a farm engine "
                       "(gt_farm_send.py; farm-ladder.tsv classes) instead of a Claude subagent. If it is secrets, security-critical "
                       "code or a trust-boundary design, add a line `SECURITY-CRITICAL: <why>` to the prompt." % until), rec
    if kind not in kinds:
        return False, ("Unknown KIND %r. Start the prompt with `KIND: <kind>`, one of: %s"
                       % (kind, ", ".join(kinds))), rec
    why = dart_first(kind, head)
    if why:
        rec["dart_first"] = True
        return False, why, rec
    why = prior_work_gate(kind, head)
    if why:
        rec["prior_work"] = False
        return False, why, rec
    if pm is None:                       # pick_model.py is not installed: no table, so no model-level check
        rec["table"] = "absent"
        return True, "", rec
    t_model, t_effort = pm.TABLE[kind][0], pm.TABLE[kind][1]
    rec.update({"table_model": t_model, "table_effort": t_effort})
    if t_model in ("same", "farm") or model is None:
        return True, "", rec
    over_model = t_model in MODELS and model in MODELS and MODELS.index(model) > MODELS.index(t_model)
    over_effort = (t_effort in EFFORTS and effort in EFFORTS and model == t_model
                   and EFFORTS.index(effort) > EFFORTS.index(t_effort))
    if (over_model or over_effort) and not REASON_RE.search(head):
        return False, ("KIND %s starts at %s %s; this spawn asks for %s %s with no REASON line. Use the table's pick, or add "
                       "`REASON: <why a lower rung cannot do it>` (three strikes on the same problem is a reason)."
                       % (kind, t_model, t_effort, model, effort or "-")), rec
    return True, "", rec


def main():
    try:
        data = json.load(sys.stdin)
        if data.get("tool_name") != "Agent":
            return 0
        allow, msg, rec = decide(data.get("tool_input") or {})
        try:
            with open(LOG, "a") as f:
                f.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "allowed": allow, **rec}) + "\n")
        except OSError:
            pass
        if not allow:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                     "permissionDecisionReason": msg}}))
    except Exception:                                    # noqa: BLE001 -- fail open, always
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
