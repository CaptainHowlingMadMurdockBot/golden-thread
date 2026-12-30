#!/usr/bin/env python3
"""gt_job: progress of a long job (a test suite, a build, a copy) for Mission Control's status reply. No network, no model.

  gt_job.py start  --id ID --title T --total N --unit U
  gt_job.py tick   --id ID --done K [--note S]
  gt_job.py finish --id ID [--failed]
  gt_job.py list   [--json] [--stall-seconds S]

One JSON file per job, $HOME/.claude/golden-thread/jobs/<id>.json (mode 600, written to a temp file and renamed). The
time left (eta_seconds) is the rate between the first and the latest tick; null until two ticks. `list` shows a running
job not ticked for --stall-seconds (default 600) as stalled; it never writes that. A job not updated for 7 days, in any
state, is removed by start and list (only a file named <id>.json for the id it holds is read; an `updated` in the future
reads as the file's write time, and one still over a minute ahead (the clock went back) shows as stalled, in any state,
updated "in the future", and is never removed for it; text fields are cleaned again on every read; one lock, <jobs>/.lock). The note is scrubbed of secret-shaped text and cut to 200 characters. The bridge runner reads
these files (read_jobs, read only) for the `jobs` array of its status reply.
Exit codes: 0 ok, 2 usage error or no such running job.
"""
import argparse, contextlib, json, os, re, socket, stat, sys, tempfile, time
try:
    import fcntl
except ImportError:                                        # not POSIX: no lock (gt-bridge is POSIX-only)
    fcntl = None

ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
SESSION_RE = re.compile(r"[A-Za-z0-9._-]{1,64}\Z")
STALL, KEEP, MAX_FILE = 600, 7 * 86400, 64 * 1024
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")


def jobs_dir():
    return os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "jobs")


def clean(text, n):
    """One line, secret-shaped strings removed (the bridge permission hook's scrubber), at most n characters."""
    try:
        import gt_bridge_permission_hook as hk
        text = hk.scrub(text)
    except Exception:                                      # noqa: BLE001 -- no scrubber: keep nothing rather than risk it
        return ""
    return CONTROL.sub(" ", text)[:n]


def num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and -1e308 < v < 1e308 else None   # not NaN, inf or a 309-digit int


def load(path):
    """A job file, or None: only a small regular file (never a link or a FIFO) holding the expected shape."""
    try:
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_FILE:
            return None
        with open(path) as fh:
            j = json.load(fh)
    except (OSError, ValueError, RecursionError):
        return None
    ok = isinstance(j, dict) and isinstance(j.get("id"), str) and ID_RE.match(j["id"]) \
        and os.path.basename(path) == j["id"] + ".json" \
        and j.get("state") in ("running", "done", "failed") and all(num(j.get(k)) is not None for k in ("done", "total", "updated"))
    if not ok:
        return None
    j["updated"] = min(j["updated"], st.st_mtime)          # never later than the file's own write: a future time would
    for k, n in (("title", 80), ("unit", 20), ("note", 200), ("host", 64)):   # the file may have been edited: clean again
        if k in j:
            j[k] = clean("" if j[k] is None else str(j[k]), n)
    if j.get("session") is not None and not (isinstance(j["session"], str) and SESSION_RE.match(j["session"])):
        j["session"] = None                                # an id, not text: kept only in that shape (a scrub would cut it)
    return j


def save(j):
    d = jobs_dir()
    os.makedirs(d, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-")      # mode 600
    try:
        with os.fdopen(fd, "w", newline="\n") as fh:
            json.dump(j, fh, sort_keys=True)
        os.replace(tmp, os.path.join(d, j["id"] + ".json"))
    except BaseException:
        os.unlink(tmp)
        raise


def read_jobs(stall=STALL, now=None):
    """Every job, newest update first, with age_seconds and a running job past `stall` seconds shown as stalled. Read only."""
    now, d, out = time.time() if now is None else now, jobs_dir(), []
    for n in sorted(os.listdir(d)) if os.path.isdir(d) and not os.path.islink(d) else []:
        j = load(os.path.join(d, n)) if n.endswith(".json") and not n.startswith(".") else None
        if j:
            j["age_seconds"] = max(0, int(now - j["updated"]))
            if j["updated"] > now + 60 or j["state"] == "running" and j["age_seconds"] > stall:   # ... never stall;
                j["state"] = "stalled"                     # in any state; a clock gone back is never a reason to prune it
            out.append(j)
    return sorted(out, key=lambda j: -j["updated"])


def prune(now):
    for j in read_jobs(now=now):
        if j["age_seconds"] > KEEP:                        # any state: a job quiet for 7 days is over
            try:
                os.remove(os.path.join(jobs_dir(), j["id"] + ".json"))
            except OSError:
                pass


def left(eta, since=0):
    """The time left as '~6 min', '~1.5 h' or '?': the estimate at the last tick less the seconds since that tick."""
    if num(eta) is None or num(since) is None:
        return "?"
    s = max(0, eta - since)
    return f"~{max(1, round(s / 60))} min" if s < 5400 else f"~{s / 3600:.1f} h"


def table(rows):
    """Rows of cells as fixed-width columns."""
    w = [max(len(str(r[i])) for r in rows) for i in range(len(rows[0]))]
    return "\n".join("  ".join(str(c).ljust(w[i]) for i, c in enumerate(r)).rstrip() for r in rows)


def die(msg):
    print("gt_job: " + msg, file=sys.stderr)
    sys.exit(2)


@contextlib.contextmanager
def jobs_lock():
    """An exclusive kernel lock on <jobs>/.lock (one file, never a link, never deleted) around a read-modify-write; the
    kernel drops it when the process dies. Tried for about 5 s, then an error. Without fcntl (not POSIX) no lock."""
    try:
        fd = os.open(os.path.join(jobs_dir(), ".lock"), os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
    except OSError as e:
        die(f"cannot open the jobs lock: {e.strerror}")
    try:
        end = time.time() + 5
        while fcntl:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                time.sleep(0.1) if time.time() < end else die("another gt_job has held the jobs lock for over 5 s; try again")
        yield
    finally:
        os.close(fd)                                       # closing releases the lock


def main(argv=None):
    p = argparse.ArgumentParser(prog="gt_job")
    s = p.add_subparsers(dest="cmd", required=True)
    x = s.add_parser("start"); x.add_argument("--id", required=True); x.add_argument("--title", required=True)
    x.add_argument("--total", type=int, required=True); x.add_argument("--unit", default="items")
    x = s.add_parser("tick"); x.add_argument("--id", required=True); x.add_argument("--done", type=int, required=True)
    x.add_argument("--note")
    x = s.add_parser("finish"); x.add_argument("--id", required=True); x.add_argument("--failed", action="store_true")
    x = s.add_parser("list"); x.add_argument("--json", action="store_true"); x.add_argument("--stall-seconds", type=int, default=STALL)
    a, now = p.parse_args(argv), round(time.time(), 3)
    if a.cmd != "list" and not ID_RE.match(a.id):
        die("--id: letters, digits, '.', '_' or '-', at most 64, not starting with '.', '_' or '-'")
    if a.cmd == "start":
        if a.total < 1:
            die("--total must be 1 or more")
        prune(now)
        save({"id": a.id, "title": clean(a.title, 80), "session": os.environ.get("CLAUDE_CODE_SESSION_ID") or None,
              "host": clean(socket.gethostname().split(".")[0], 64), "state": "running", "done": 0, "total": a.total,
              "unit": clean(a.unit, 20), "started": now, "updated": now, "eta_seconds": None, "note": "", "first_tick": None})
        return
    if a.cmd in ("tick", "finish"):
        path = os.path.join(jobs_dir(), a.id + ".json")
        if not load(path):                                 # an unknown id creates nothing, not even the lock
            die(f"no running job {a.id}")
        with jobs_lock():                                  # read, change and save as one step: no tick is lost
            j = load(path)
            if not j or j["state"] != "running":
                die(f"no running job {a.id}")
            if a.cmd == "tick":
                if a.done < 0:
                    die("--done must be 0 or more")
                first = j.get("first_tick") if isinstance(j.get("first_tick"), list) and len(j["first_tick"]) == 2 else None
                if first is None or not all(num(v) is not None for v in first):
                    j["first_tick"], j["eta_seconds"] = [now, a.done], None
                else:
                    rate = (a.done - first[1]) / (now - first[0]) if now > first[0] else 0
                    j["eta_seconds"] = int(max(0, j["total"] - a.done) / rate) if rate > 0 else None
                j["done"] = a.done
                if a.note is not None:
                    j["note"] = clean(a.note, 200)
            else:
                j["state"], j["eta_seconds"] = "failed" if a.failed else "done", None
            j["updated"] = now
            save(j)
            return
    prune(now)
    jobs = read_jobs(a.stall_seconds, now)
    if a.json:
        print(json.dumps(jobs, sort_keys=True))
        return
    if not jobs:
        print("no jobs")
        return
    print(table([("ID", "TITLE", "STATE", "DONE", "LEFT", "UPDATED")] + [
        (j["id"], j.get("title", ""), j["state"].upper() if j["state"] == "stalled" else j["state"],
         f"{j['done']}/{j['total']} {j.get('unit', '')}".rstrip(), left(j.get("eta_seconds"), j["age_seconds"]) if j["state"] == "running" else "-",
         "in the future" if j["updated"] > now + 60 else f"{j['age_seconds']} s ago") for j in jobs]))


if __name__ == "__main__":
    main()
