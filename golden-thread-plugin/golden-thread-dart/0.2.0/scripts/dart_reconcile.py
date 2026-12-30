#!/usr/bin/env python3
"""Read-only reconciliation of one DART job's farm call tickets against LOTR's audit log."""
import calendar
import json
import os
import re
import subprocess
import sys
import tempfile
import time

_JOB_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}\Z")
_TICKET_RE = re.compile(r"^[1-9][0-9]{0,3}\Z")
_TS_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")
_TS_LOCAL_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\Z")
_PID_RE = re.compile(r"^[0-9]+\Z")
_CALL_TOOLS = frozenset({"call_read", "call_write", "call_consent"})


def _home():
    return os.path.expanduser("~")


def _ticket_dir(job):
    return os.path.join(_home(), ".claude", "golden-thread", "farm", "dart-jobs", job)


def _run_dir(job):
    return os.path.join(_home(), ".gt-scratch", "keep", "dart", "run", job)


def _audit_path():
    env = os.environ.get("LOTR_HOME")
    if env:
        base = os.path.expanduser(env)
    else:
        base = os.path.join(_home(), ".config", "gt-lotr", "personal")
    return os.path.join(base, "state", "audit.jsonl")


def _parse_utc(ts):
    if not isinstance(ts, str) or not _TS_UTC_RE.match(ts):
        return None
    try:
        return float(calendar.timegm(time.strptime(ts, "%Y-%m-%dT%H:%M:%SZ")))
    except (ValueError, OverflowError):
        return None


def _parse_local(ts):
    if not isinstance(ts, str) or not _TS_LOCAL_RE.match(ts):
        return None
    try:
        return float(time.mktime(time.strptime(ts, "%Y-%m-%dT%H:%M:%S")))
    except (ValueError, OverflowError):
        return None


def _parse_since(raw):
    if _TS_UTC_RE.match(raw):
        return _parse_utc(raw)
    if _TS_LOCAL_RE.match(raw):
        return _parse_local(raw)
    return None


def _is_live_pid(pid):
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except Exception:
        return False


def parse_ps(text):
    """Parse `ps -o pid=,command=` output and return sorted int PIDs running lotrd.py."""
    pids = []
    for line in (text or "").splitlines():
        parts = line.split()
        if len(parts) < 2 or not _PID_RE.match(parts[0]):
            continue
        if any(os.path.basename(word) == "lotrd.py" for word in parts[1:]):
            pids.append(int(parts[0]))
    return sorted(pids)


def lotrd_pids():
    """Return sorted int PIDs of this user's lotrd.py processes, or None if unavailable."""
    try:
        res = subprocess.run(
            ["/bin/ps", "-x", "-U", str(os.getuid()), "-o", "pid=,command="],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired, AttributeError):
        return None
    if res.returncode != 0:
        return None
    return parse_ps(res.stdout)


def _read_json_obj(path):
    try:
        with open(path, encoding="utf-8") as fh:
            obj = json.load(fh)
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    return obj if isinstance(obj, dict) else None


def _read_jsonl(path):
    out = []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if isinstance(obj, dict):
                    out.append(obj)
    except (OSError, UnicodeDecodeError):
        pass
    return out


def _load_tickets(ticket_dir):
    calls_dir = os.path.join(ticket_dir, "calls")
    try:
        names = os.listdir(calls_dir)
    except OSError:
        return []
    nums = sorted(int(name) for name in names if _TICKET_RE.match(name))
    tickets = []
    for n in nums:
        obj = _read_json_obj(os.path.join(calls_dir, str(n)))
        if obj is None:
            tickets.append({"n": n, "unreadable": True, "end": None, "live": False})
            continue
        end_obj = _read_json_obj(os.path.join(calls_dir, "%d.end" % n))
        end = None
        if (
            end_obj is not None
            and "dispatch" in end_obj
            and end_obj.get("dispatch") == obj.get("dispatch")
        ):
            end = end_obj
        rec = dict(obj)
        rec["n"] = n
        rec["unreadable"] = False
        rec["end"] = end
        rec["live"] = _is_live_pid(obj.get("pid"))
        tickets.append(rec)
    return tickets


def _is_attempt(rec, lotr_conns):
    if rec.get("tool") not in _CALL_TOOLS:
        return False
    verdict = rec.get("verdict")
    if not isinstance(verdict, str) or not (verdict == "ok" or verdict.startswith("error:")):
        return False
    if rec.get("sent") is False:
        return False
    if rec.get("op") == "POST /chat/completions":
        return True
    if "dispatch" in rec:
        return True
    conn = rec.get("connection")
    return isinstance(conn, str) and conn in lotr_conns


def _atomic_write_json(path, payload):
    folder = os.path.dirname(path)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    text = json.dumps(payload, indent=2) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=".drain.json.", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
        try:
            dfd = os.open(folder, os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        except OSError:
            pass
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _err(msg):
    sys.stderr.write(msg + "\n")
    return 3


def _parse_args(argv):
    job = None
    since_raw = None
    drained = False
    confirm = False
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--since":
            if i + 1 >= len(argv):
                return None, "--since requires a timestamp"
            since_raw = argv[i + 1]
            i += 2
        elif arg.startswith("--since="):
            since_raw = arg.split("=", 1)[1]
            i += 1
        elif arg == "--drained":
            drained = True
            i += 1
        elif arg == "--confirm-lotrd-stopped":
            confirm = True
            i += 1
        elif arg.startswith("-"):
            return None, "unknown option: %s" % arg
        else:
            if job is not None:
                return None, "unexpected argument: %s" % arg
            job = arg
            i += 1
    if job is None:
        return None, "missing JOB"
    if not _JOB_RE.match(job):
        return None, "malformed JOB: %s" % job
    if confirm and not drained:
        return None, "--confirm-lotrd-stopped requires --drained"
    since_ts = None
    if since_raw is not None:
        since_ts = _parse_since(since_raw)
        if since_ts is None:
            return None, "invalid --since timestamp: %s" % since_raw
    return (job, since_ts, drained, confirm), None


def main(argv):
    if hasattr(time, "tzset"):
        time.tzset()

    parsed, err = _parse_args(list(argv))
    if err is not None:
        return _err(err)
    job, since_ts, drained, confirm = parsed

    ticket_dir = _ticket_dir(job)
    run_dir = _run_dir(job)
    if not os.path.isdir(ticket_dir) and not os.path.isdir(run_dir):
        return _err("job %s has neither a ticket folder nor a run folder" % job)

    tickets = _load_tickets(ticket_dir)
    closed_obj = _read_json_obj(os.path.join(ticket_dir, "closed"))
    asks_lines = _read_jsonl(os.path.join(run_dir, "asks.jsonl"))
    audit_path = _audit_path()
    audit_lines = _read_jsonl(audit_path)

    window_start = since_ts
    if window_start is None:
        earliest = None
        for rec in asks_lines:
            if "at" in rec:
                sec = _parse_local(rec.get("at"))
                if sec is not None and (earliest is None or sec < earliest):
                    earliest = sec
        window_start = earliest

    readable = [t for t in tickets if not t["unreadable"]]
    lotr_tickets = [t for t in readable if t.get("via") == "lotr"]
    direct_tickets = [t for t in readable if t.get("via") == "direct"]

    lotr_conns = {
        t["conn"]
        for t in lotr_tickets
        if isinstance(t.get("conn"), str) and t["conn"] != ""
    }
    held_dispatches = {
        t["dispatch"]
        for t in lotr_tickets
        if isinstance(t.get("dispatch"), str) and t["dispatch"] != ""
    }
    attempts = [rec for rec in audit_lines if _is_attempt(rec, lotr_conns)]

    out = sys.stdout.write
    out(
        "job %s: %d tickets (%d lotr, %d direct); audit %s\n"
        % (job, len(tickets), len(lotr_tickets), len(direct_tickets), audit_path)
    )
    if closed_obj is not None and "result" in closed_obj and closed_obj["result"] is not None:
        out("closed: %s\n" % closed_obj["result"])

    # Check 1: every attempt in the window carries a held lotr dispatch.
    c1_rows = []
    if window_start is not None:
        for rec in attempts:
            ts_sec = _parse_utc(rec.get("ts"))
            if ts_sec is None or ts_sec >= window_start:
                disp = rec.get("dispatch")
                if not (isinstance(disp, str) and disp in held_dispatches):
                    ts_s = rec.get("ts") if isinstance(rec.get("ts"), str) and rec.get("ts") else "-"
                    op_s = rec.get("op") if isinstance(rec.get("op"), str) and rec.get("op") else "-"
                    conn_s = (
                        rec.get("connection")
                        if isinstance(rec.get("connection"), str) and rec.get("connection")
                        else "-"
                    )
                    disp_s = disp if isinstance(disp, str) and disp else "-"
                    c1_rows.append("  %s op=%s connection=%s dispatch=%s" % (ts_s, op_s, conn_s, disp_s))
    c1_fail = bool(c1_rows)
    out("check 1: %s (audit attempts match held dispatches)\n" % ("FAIL" if c1_fail else "pass"))
    if window_start is None:
        out("  no window: no asks log and no --since\n")
    for row in c1_rows:
        out(row + "\n")

    # Check 2: attempt count and args digest per lotr ticket across the whole log.
    c2_rows = []
    for t in lotr_tickets:
        d = t.get("dispatch") if isinstance(t.get("dispatch"), str) else ""
        d_s = d or "-"
        matching = [rec for rec in attempts if d and rec.get("dispatch") == d]
        if len(matching) > 1:
            c2_rows.append("  ticket %d dispatch %s: %d attempts" % (t["n"], d_s, len(matching)))
        elif len(matching) == 1 and matching[0].get("args_sha256") != t.get("sha"):
            c2_rows.append("  ticket %d dispatch %s: digest differs" % (t["n"], d_s))
    c2_fail = bool(c2_rows)
    out("check 2: %s (one attempt and matching digest per ticket)\n" % ("FAIL" if c2_fail else "pass"))
    for row in c2_rows:
        out(row + "\n")

    # Check 3: unreadable tickets, missing refunds, and reply ends without an audit line.
    c3_rows = []
    for t in tickets:
        if t["unreadable"]:
            c3_rows.append("  ticket %d: unreadable" % t["n"])
            continue
        if t.get("via") != "lotr":
            continue
        d = t.get("dispatch") if isinstance(t.get("dispatch"), str) else ""
        d_s = d or "-"
        matching = [rec for rec in attempts if d and rec.get("dispatch") == d]
        is_pending = (t["end"] is None) and t["live"]
        if not matching and not is_pending:
            sent_false = any(
                d and rec.get("dispatch") == d and rec.get("sent") is False for rec in audit_lines
            )
            if sent_false:
                c3_rows.append("  ticket %d dispatch %s: refund missing" % (t["n"], d_s))
            elif t["end"] is not None and t["end"].get("outcome") == "reply":
                c3_rows.append("  ticket %d dispatch %s: end reply but no audit line" % (t["n"], d_s))
    c3_fail = bool(c3_rows)
    out("check 3: %s (unattempted tickets and refunds)\n" % ("FAIL" if c3_fail else "pass"))
    for row in c3_rows:
        out(row + "\n")

    # Check 4: direct tickets listed with their last asks.jsonl outcome.
    out("check 4: listed (direct tickets)\n")
    for t in direct_tickets:
        engine_s = t.get("engine") if isinstance(t.get("engine"), str) and t.get("engine") else "-"
        ask_val = t.get("ask") if isinstance(t.get("ask"), str) else ""
        ask_s = ask_val if ask_val else "-"
        code_s = "-"
        kind_s = "-"
        if ask_val:
            matched_asks = [
                rec for rec in asks_lines if "kind" in rec and rec.get("ask") == ask_val
            ]
            if matched_asks:
                last = matched_asks[-1]
                code = last.get("code")
                if code is not None and not isinstance(code, bool) and code != "":
                    code_s = str(code)
                kind = last.get("kind")
                if kind is not None and not isinstance(kind, bool) and kind != "":
                    kind_s = str(kind)
        out(
            "  ticket %d direct %s ask %s outcome %s %s\n"
            % (t["n"], engine_s, ask_s, code_s, kind_s)
        )

    pending_tickets = [t for t in readable if t["end"] is None and t["live"]]
    out("pending: %d\n" % len(pending_tickets))
    for t in pending_tickets:
        d_s = t.get("dispatch") if isinstance(t.get("dispatch"), str) and t.get("dispatch") else "-"
        out("  ticket %d dispatch %s holder %s\n" % (t["n"], d_s, t["pid"]))

    any_fail = c1_fail or c2_fail or c3_fail
    if any_fail:
        out("result: FAIL\n")
    elif pending_tickets:
        out("result: pending (run it again)\n")
    else:
        out("result: pass\n")

    if not drained:
        if any_fail:
            return 1
        if pending_tickets:
            return 2
        return 0

    drain_pending = []
    for t in tickets:
        if t["unreadable"]:
            drain_pending.append(t)
            continue
        via = t.get("via")
        if via == "lotr":
            d = t.get("dispatch")
            has_line = isinstance(d, str) and bool(d) and any(
                rec.get("dispatch") == d for rec in audit_lines
            )
            if not has_line:
                drain_pending.append(t)
        elif via == "direct":
            if t["live"]:
                drain_pending.append(t)
        else:
            drain_pending.append(t)

    if not drain_pending:
        out("drain: quiescent\n")
        return 0

    pids = lotrd_pids()
    out("drain: not drained\n")
    for t in drain_pending:
        d_s = t.get("dispatch") if isinstance(t.get("dispatch"), str) and t.get("dispatch") else "-"
        via_s = t.get("via") if isinstance(t.get("via"), str) and t.get("via") else "-"
        pid_val = t.get("pid")
        pid_s = str(pid_val) if isinstance(pid_val, int) and not isinstance(pid_val, bool) else "-"
        out("  ticket %d dispatch %s via %s holder %s\n" % (t["n"], d_s, via_s, pid_s))
    if pids is None:
        out("lotrd.py: cannot list processes\n")
    elif not pids:
        out("lotrd.py: none\n")
    else:
        out("lotrd.py: %s\n" % " ".join(str(p) for p in pids))

    if not confirm:
        return 2

    reasons = []
    if pids is None:
        reasons.append("cannot list processes to confirm lotrd.py is stopped")
    elif pids:
        reasons.append("lotrd.py is still running (%s)" % " ".join(str(p) for p in pids))
    live_holders = [str(t["pid"]) for t in drain_pending if t["live"]]
    if live_holders:
        reasons.append("drain-pending ticket holder(s) still live (%s)" % " ".join(live_holders))
    if reasons:
        out("drain: not confirmed (%s)\n" % "; ".join(reasons))
        return 2

    drain_record = {
        "job": job,
        "at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime()),
        "lotrd_pids": [],
        "dispatches": [
            {
                "n": t["n"],
                "dispatch": t.get("dispatch") if isinstance(t.get("dispatch"), str) else "",
                "via": t.get("via") if isinstance(t.get("via"), str) else "",
                "state": "unresolved-confirmed-stopped",
            }
            for t in drain_pending
        ],
    }
    _atomic_write_json(os.path.join(run_dir, "drain.json"), drain_record)
    out(
        "drain: confirmed, %d dispatch(es) recorded unresolved-confirmed-stopped\n"
        % len(drain_pending)
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
