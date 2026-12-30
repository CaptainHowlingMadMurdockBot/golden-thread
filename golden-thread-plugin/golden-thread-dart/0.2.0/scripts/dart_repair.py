"""DART self-repair: count repeated failures from the job log and say when the repair steps are due.
Design: Projects/golden-thread/build-self-repair.md (the vault page). Built through DART, one behaviour at a time."""
import json
import os
import re
import subprocess
import sys
import tempfile
import time


def item_of(name):
    if not isinstance(name, str) or not name:
        return ""
    return re.sub(r"-\d+$", "", name)


def cause_of(rec):
    if not isinstance(rec, dict):
        return None
    result = rec.get("result")
    if not isinstance(result, str):
        return None
    if result.startswith("committed") or result.startswith("held"):
        return None
    segs = [s.strip() for s in result.split(":")]
    segs = [s for s in segs if s][:2]
    key = ": ".join(segs).lower()
    key = " ".join(t for t in key.split() if not t.startswith(("/", "~")))
    key = re.sub(r"\d+", "N", key)[:60]
    cat = rec.get("category")
    if isinstance(cat, str) and cat:
        key += "|" + cat.lower()
    return key


def counts(records, rec):
    cause = cause_of(rec)
    if cause is None:
        return {"cause": None, "same_item": 0, "all": 0, "chain": None}
    item = item_of(rec.get("name"))
    seen_all = set()
    seen_item = set()
    n_all = 0
    n_item = 0
    for r in records:
        if not isinstance(r, dict) or cause_of(r) != cause:
            continue
        jid = r.get("job_id")
        has_id = isinstance(jid, str) and bool(jid)
        same = item_of(r.get("name")) == item
        if has_id:
            if jid not in seen_all:
                seen_all.add(jid)
                n_all += 1
            if same and jid not in seen_item:
                seen_item.add(jid)
                n_item += 1
        else:
            n_all += 1
            if same:
                n_item += 1
    chain = rec.get("chain")
    if not isinstance(chain, str) or not chain:
        chain = None
    return {"cause": cause, "same_item": n_item, "all": n_all, "chain": chain}


def level(c, same_item=2, overall=4, thresholds=None):
    if not isinstance(c, dict) or c.get("cause") is None:
        return 0
    if isinstance(thresholds, dict):
        try:
            chain = c.get("chain")
            candidate = thresholds.get(chain)
        except Exception:
            candidate = None
        if (isinstance(candidate, tuple) and len(candidate) == 2
                and all(isinstance(n, int) for n in candidate)):
            same_item, overall = candidate
    if c.get("all", 0) >= overall:
        return 2
    if c.get("same_item", 0) >= same_item:
        return 1
    return 0


def _read_log(log_path):
    records = []
    try:
        fh = open(log_path, "r", encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return records
    with fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except ValueError:
                continue
    return records


CANARY_FIXTURES = os.path.join(os.path.expanduser("~"), ".gt-scratch/keep/dart/canary/fixtures.jsonl")


def canary_observe(candidate, chain, fixtures=None, gate=None, out=print):
    if not isinstance(candidate, str) or not candidate:
        return None
    try:
        import dart_canary
        verdict = (gate or dart_canary.gate)(fixtures or CANARY_FIXTURES, candidate, chain=chain)
        if not isinstance(verdict, dict):
            return None
        out("canary gate (observe): %s checked=%s failed=%s" %
            (verdict.get("verdict"), verdict.get("checked"), verdict.get("failed")))
        return verdict
    except Exception:
        return None


def after_job(rec, log_path, out_dir, optimizer=None, spawn=subprocess.Popen, now=None, registry=None,
              repair_mode="off", repair_root=None, seen=None):
    try:
        if now is None:
            now = time.localtime()
        c = counts(_read_log(log_path), rec)
        lvl = level(c)
        if lvl == 0:
            return 0
        os.makedirs(out_dir, exist_ok=True)
        started = False
        if optimizer:
            try:
                until = time.strftime("%Y-%m-%d %H:%M", time.localtime(time.mktime(now) + 60))
                stamp = time.strftime("%Y%m%d-%H%M%S", now)
                log_fd = os.open(os.path.join(out_dir, "optimize.log"),
                                 os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
                with os.fdopen(log_fd, "ab") as out:
                    spawn([sys.executable, "-B", optimizer,
                           "--jobs", log_path,
                           "--until", until,
                           "--days", "3",
                           "--out", os.path.join(out_dir, "optimize", stamp)],
                          stdin=subprocess.DEVNULL, stdout=out,
                          stderr=subprocess.STDOUT, start_new_session=True)
                started = True
            except Exception:
                started = False
        reg_id = None
        remedy = None
        row_status = None
        if lvl == 2 and isinstance(registry, str) and registry:
            match = None
            try:
                import dart_remedy
                match = dart_remedy.lookup(registry, c["cause"])
            except Exception:
                match = None
            if isinstance(match, dict):
                row_status = "known"
                reg_id = match["id"]
                remedy = {"kind": match["kind"], "arg": match["arg"]}
                try:
                    if isinstance(repair_root, str) and repair_root:
                        canary_observe(repair_root, c.get("chain"))
                except Exception:
                    pass
            else:
                try:
                    sig = rec.get("result")
                    if isinstance(sig, str):
                        sig = sig[:200]
                    else:
                        sig = "-"
                    stamp = time.strftime("%Y-%m-%d %H:%M", now)
                    reg_id = registry_append(registry, c["cause"], sig, stamp)
                except Exception:
                    reg_id = None
        judgement = []
        if lvl == 2:
            try:
                import dart_judgement
                looked = dart_judgement.needs_human_look(
                    {"cause": c["cause"], "row_status": row_status}, [])
                reasons = looked.get("reasons") if isinstance(looked, dict) else None
                if isinstance(reasons, list):
                    judgement = [r for r in reasons if isinstance(r, str)]
            except Exception:
                judgement = []
        line = {
            "when": time.strftime("%Y-%m-%d %H:%M:%S", now),
            "name": rec.get("name"),
            "cause": c["cause"],
            "same_item": c["same_item"],
            "all": c["all"],
            "level": lvl,
            "optimizer": started,
            "registry": reg_id,
            "remedy": remedy,
            "judgement": judgement,
        }
        fd = os.open(os.path.join(out_dir, "repair.jsonl"),
                     os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(line) + "\n")
        try:
            if (repair_mode == "observe" and isinstance(repair_root, str) and repair_root
                    and lvl != 0):
                import dart_repair_observe as dart_observe
                stage = rec.get("stage")
                failure = {"signature": c["cause"],
                           "stage": stage if isinstance(stage, str) else "",
                           "item": rec.get("name")}
                row_name = re.sub(r"[^A-Za-z0-9_-]", "-", c["cause"])[:60] or "unknown"
                dart_observe.observe_failure(repair_root, row_name, failure, seen or [],
                                             time.strftime("%Y-%m-%d %H:%M:%S", now))
        except Exception:
            pass
        try:
            if (repair_mode == "on" and isinstance(repair_root, str) and repair_root
                    and lvl != 0):
                import dart_repair_scope
                stage = rec.get("stage")
                failure = {"signature": c["cause"],
                           "stage": stage if isinstance(stage, str) else "",
                           "item": rec.get("name")}
                row_name = re.sub(r"[^A-Za-z0-9_-]", "-", c["cause"])[:60] or "unknown"
                scope = dart_repair_scope.classify(failure, seen or [])
                if dart_repair_scope.treat_as_system(scope):
                    dart_repair_scope.park(repair_root, row_name, rec.get("name"), scope,
                                           time.strftime("%Y-%m-%d %H:%M:%S", now))
        except Exception:
            pass
        try:
            if (repair_mode in ("observe", "on") and isinstance(repair_root, str) and repair_root
                    and lvl != 0):
                import dart_repair_regress
                import dart_repair_state
                row_name = re.sub(r"[^A-Za-z0-9_-]", "-", c["cause"])[:60] or "unknown"
                if os.path.exists(dart_repair_state.record_path(repair_root, row_name)):
                    record = dart_repair_state.load(repair_root, row_name)
                    print("regress-observe: row=%s item=%s base-has-fix=%s base-lacks-fix=%s" % (
                        row_name, rec.get("name"),
                        dart_repair_regress.regression_kind(record, True),
                        dart_repair_regress.regression_kind(record, False)))
        except Exception:
            pass
        return lvl
    except Exception:
        return None


_REGISTRY_HEADER = "\t".join(
    ["id", "cause", "signature", "remedy", "status", "commit", "first_seen", "last_seen"])


def registry_append(path, cause, signature, now=None):
    tmp_path = None
    try:
        if not isinstance(cause, str) or not cause:
            return None
        if not isinstance(signature, str):
            signature = "" if signature is None else str(signature)
        cause = re.sub(r"[\t\r\n]+", " ", cause)
        signature = re.sub(r"[\t\r\n]+", " ", signature)
        if not isinstance(now, str):
            now = time.strftime("%Y-%m-%d %H:%M", time.localtime())
        path = os.fspath(path)
        folder = os.path.dirname(os.path.abspath(path))
        os.makedirs(folder, exist_ok=True)

        lines = []
        if os.path.exists(path):
            with open(path, "rb") as fh:
                text = fh.read().decode("utf-8", errors="surrogateescape")
            lines = [ln for ln in text.split("\n") if ln.strip()]
        if not lines:
            lines = [_REGISTRY_HEADER]

        header, rows = lines[0], lines[1:]
        max_id = 0
        found = None
        for i, row in enumerate(rows):
            cols = row.split("\t")
            m = re.fullmatch(r"R(\d+)", cols[0])
            if m:
                max_id = max(max_id, int(m.group(1)))
            if (found is None and len(cols) >= 8 and cols[1] == cause
                    and not cols[4].startswith("resolved")):
                found = i

        if found is not None:
            cols = rows[found].split("\t")
            cols[7] = now
            rows[found] = "\t".join(cols)
            row_id = cols[0]
        else:
            row_id = "R" + str(max_id + 1)
            rows.append("\t".join([row_id, cause, signature, "-", "needs-remedy",
                                   "-", now, now]))

        data = ("\n".join([header] + rows) + "\n").encode("utf-8", errors="surrogateescape")
        fd, tmp_path = tempfile.mkstemp(dir=folder, prefix=".registry-", suffix=".tmp")
        with os.fdopen(fd, "wb") as out:
            out.write(data)
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
        tmp_path = None
        return row_id
    except Exception:
        return None
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except Exception:
                pass
