"""DART repair proof: runner-owned events file and proof counting."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import json
import tempfile

import dart_repair_state as S

PROOF_NEED_DEFAULT = 1
PROOF_NEED_INTERMITTENT = 3

_ID_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-")


def events_path(events_dir, job_id):
    if (not isinstance(job_id, str) or not job_id
            or any(c not in _ID_CHARS for c in job_id)):
        raise ValueError("bad job id")
    return os.path.join(events_dir, job_id + ".jsonl")


def write_events(events_dir, job_id, events):
    path = events_path(events_dir, job_id)
    kept = []
    for ev in events or []:
        if not isinstance(ev, dict):
            continue
        check = ev.get("check")
        outcome = ev.get("outcome")
        scenario = ev.get("scenario", "")
        if not isinstance(check, str) or not check:
            continue
        if not isinstance(outcome, str) or not outcome:
            continue
        if not isinstance(scenario, str):
            continue
        kept.append({"check": check, "scenario": scenario,
                     "outcome": outcome})
    os.makedirs(events_dir, exist_ok=True)
    if os.path.exists(path):
        return False
    fd, tmp = tempfile.mkstemp(dir=events_dir, prefix=".tmp-", suffix=".part")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            for ev in kept:
                fh.write(json.dumps(ev, sort_keys=True) + "\n")
        try:
            os.link(tmp, path)
        except FileExistsError:
            return False
        return True
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def read_events(events_dir, job_id):
    path = events_path(events_dir, job_id)
    if not os.path.exists(path):
        return False, []
    out = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return False, []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if (isinstance(obj, dict) and isinstance(obj.get("check"), str)
                and isinstance(obj.get("outcome"), str)):
            out.append(obj)
    return True, out


def valid_exposure(exposure, known_checks):
    try:
        if not isinstance(exposure, dict):
            return False, "malformed exposure"
        check = exposure.get("check")
        if not isinstance(check, str) or not check:
            return False, "malformed exposure"
        if "scenario" in exposure and not isinstance(
                exposure["scenario"], str):
            return False, "malformed exposure"
        if check not in known_checks:
            return False, "unknown check: %s" % check
        return True, ""
    except Exception:
        return False, "malformed exposure"


def job_counts(finalized, events, exposure, base_has_fix, signature_present):
    try:
        if finalized is not True or base_has_fix is not True:
            return False
        if signature_present is not False:
            return False
        check = exposure["check"]
        scn = exposure.get("scenario", "")
        if not isinstance(scn, str):
            return False
        for ev in events:
            if not isinstance(ev, dict):
                continue
            if ev.get("check") != check or ev.get("outcome") != "pass":
                continue
            if scn and ev.get("scenario", "") != scn:
                continue
            return True
        return False
    except Exception:
        return False


def record_proof(root, row, job_id, exposure, events_dir, base_has_fix,
                 signature_present, known_checks,
                 proof_need=PROOF_NEED_DEFAULT, at=None):
    res = {"counted": False, "proven": False, "need": proof_need,
           "have": 0, "why": ""}
    finalized, events = read_events(events_dir, job_id)
    ok, why = valid_exposure(exposure, known_checks)
    if not ok:
        res["why"] = why
        return res
    if not os.path.exists(S.record_path(root, row)):
        res["why"] = "no record"
        return res
    try:
        pre = S.load(root, row)
    except S.RecordError:
        res["why"] = "record unreadable"
        return res
    try:
        nofix = pre.get("fix") is None
    except Exception:
        nofix = True
    if nofix:
        res["why"] = "no landed fix"
        return res
    counts = job_counts(finalized, events, exposure, base_has_fix,
                        signature_present)
    state = {"have": 0, "counted": False}

    def change(record):
        jobs = record["proof"]["jobs"]
        if counts and job_id not in jobs:
            jobs.append(job_id)
            S.add_event(record, "proof-%s" % job_id, "proof", at=at)
            state["counted"] = True
        state["have"] = len(jobs)
        return record

    try:
        S.update(root, row, change)
    except S.RecordError:
        res["why"] = "record unreadable"
        return res
    res["counted"] = state["counted"]
    res["have"] = state["have"]
    res["proven"] = state["have"] >= proof_need
    return res


def status_of(record, proof_need=PROOF_NEED_DEFAULT):
    try:
        if record.get("fix") is None:
            return "unfixed"
        if len(record["proof"]["jobs"]) >= proof_need:
            return "proven"
        return "fixed-unproven"
    except Exception:
        return "unfixed"
