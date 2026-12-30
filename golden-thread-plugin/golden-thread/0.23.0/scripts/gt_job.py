#!/usr/bin/env python3
import argparse
import contextlib
import datetime
import fcntl
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

# ---------- Constants ----------
DEFAULT_ROOT = Path.home() / ".claude" / "golden-thread" / "orchestrator" / "jobs"
COUNTER_FILE = ".counter"
STATUS_FILE = "status.json"
BRIEF_MD = "brief.md"
RESULT_MD = "result.md"
LOG_TXT = "log.txt"
BRIEF_TXT = "brief.txt"

STATE_TRANSITIONS = {
    "queued": {"planning", "cancelled"},
    "planning": {"building", "needs-owner", "failed", "cancelled"},
    "building": {"validating", "needs-owner", "failed", "cancelled"},
    "validating": {"done", "building", "needs-owner", "failed", "cancelled"},
    "needs-owner": {"planning", "building", "validating", "failed", "cancelled"},
}
TERMINAL_STATES = {"done", "failed", "cancelled"}

PROJECT_RE = re.compile(r"^[A-Za-z0-9._-]{1,40}$")
SECRET_PATTERNS = [
    re.compile(r"\bsk-[A-Za-z0-9]{10,}\b"),
    re.compile(r"\bghp_[A-Za-z0-9]{10,}\b"),
    re.compile(r"\bxox[^\s]{5,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bBearer\s+[^\s]+\b"),
    re.compile(r"\b[A-Za-z0-9_-]{40,}\b"),
]

# ---------- Helpers ----------
def get_root() -> Path:
    root = Path(os.getenv("GT_JOB_ROOT", DEFAULT_ROOT))
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    return root

def atomic_write(path: Path, data: bytes):
    """A unique temp file in the same folder, fsynced, then replaced over the target: two writers of one file (a run
    and a cancel) never share a temp name, so neither can truncate the other's half-written copy."""
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        dfd = os.open(str(path.parent), os.O_RDONLY)      # make the rename itself durable
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise

def write_json_atomic(path: Path, obj):
    atomic_write(path, json.dumps(obj, indent=2).encode())

def read_json(path: Path):
    return json.loads(path.read_text())

def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0, tzinfo=None).isoformat() + "Z"

def log_change(job_dir: Path, old: str, new: str, why: str):
    line = f"{now_iso()} {old} -> {new} {why}\n"
    (job_dir / LOG_TXT).open("a", encoding="utf-8", newline="\n").write(line)

def acquire_new_id(root: Path) -> int:
    counter_path = root / COUNTER_FILE
    with counter_path.open("a+", encoding="utf-8", newline="\n") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.seek(0)
        txt = f.read().strip()
        cur = int(txt) if txt else 0
        new = cur + 1
        f.seek(0)
        f.truncate()
        f.write(str(new))
        f.flush()
        os.fsync(f.fileno())
        fcntl.flock(f, fcntl.LOCK_UN)
    return new

def validate_id(s: str):
    if not s.isdigit():
        print("bad id", file=sys.stderr)
        sys.exit(2)
    return int(s)

def load_status(job_dir: Path):
    """status.json, except that a job whose cancel flag exists is cancelled: the flag is the only cancel record
    (cancel writes nothing else, so it cannot lose a race with a run or an answer writing status.json)."""
    try:
        st = read_json(job_dir / STATUS_FILE)
    except Exception:
        return None
    if isinstance(st, dict) and os.path.lexists(job_dir / CANCEL_FLAG) and st.get("state") != "cancelled":
        st = dict(st, state="cancelled", why="cancelled")
    return st

def save_status(job_dir: Path, status: dict):
    write_json_atomic(job_dir / STATUS_FILE, status)

def ensure_job_exists(job_id: int, root: Path):
    job_dir = root / str(job_id)
    if not job_dir.is_dir():
        print("no such job", file=sys.stderr)
        sys.exit(1)
    return job_dir

LOCK_FILE = ".run.lock"
CANCEL_FLAG = "cancel"          # the same name as gt_worker.CANCEL_FLAG: the worker stops before its next engine call


@contextlib.contextmanager
def job_lock(job_dir: Path):
    """Hold the job's run lock for the block, or refuse at once (exit 1) when another run or answer holds it: two runs
    of one job never execute together, and an answer never lands while a run holds status.json in memory. The lock is
    the OS's (flock on an open file), so a killed run frees it."""
    fd = os.open(str(job_dir / LOCK_FILE), os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(f"job {job_dir.name} is already running (another run or answer holds it); try again when it ends",
                  file=sys.stderr)
            sys.exit(1)
        yield
    finally:
        os.close(fd)


def is_cancelled(job_dir: Path) -> bool:
    return os.path.lexists(job_dir / CANCEL_FLAG)


def check_transition(old: str, new: str):
    if new not in STATE_TRANSITIONS.get(old, set()):
        print(f"illegal state transition {old} -> {new}", file=sys.stderr)
        sys.exit(1)

def secret_in_text(text: str) -> bool:
    for pat in SECRET_PATTERNS:
        if pat.search(text):
            return True
    return False

def truncate_line(s: str, max_len: int = 120) -> str:
    return s[:max_len]

# ---------- Commands ----------
def cmd_new(args):
    if not PROJECT_RE.fullmatch(args.project):
        print("bad project name", file=sys.stderr)
        sys.exit(2)
    if not (1 <= len(args.text) <= 32000):
        print("text length out of bounds", file=sys.stderr)
        sys.exit(2)
    if secret_in_text(args.text):
        print("E_SECRET: text looks like it holds a secret; job not created", file=sys.stderr)
        sys.exit(2)

    root = get_root()
    job_id = acquire_new_id(root)
    job_dir = root / str(job_id)
    job_dir.mkdir(mode=0o700)

    # write brief.md
    (job_dir / BRIEF_MD).write_bytes(args.text.encode("utf-8"))

    now = now_iso()
    status = {
        "id": job_id,
        "project": args.project,
        "state": "queued",
        "why": "queued",
        "created": now,
        "updated": now,
        "worker": "echo",
        "question": None,
        "answer": None,
    }
    save_status(job_dir, status)
    log_change(job_dir, "none", "queued", "queued")
    print(f"job {job_id} queued")

UNIT_JSON = "unit.json"
HISTORY = "history"
OWNER_CARD = "owner-card.json"


def archive(job_dir: Path, status: dict, why: str, names=(RESULT_MD, OWNER_CARD)):
    """Move what a run left (result.md, owner-card.json) and the owner's answer into history/<n>/, never overwriting:
    a re-run or a new answer starts clean, and the old ones stay readable. Clears status["answer"]. -> the folder."""
    hist = job_dir / HISTORY
    hist.mkdir(mode=0o700, exist_ok=True)
    n = 1 + max([int(p.name) for p in hist.iterdir() if p.name.isdigit()] or [0])
    while True:
        dest = hist / str(n)
        try:
            dest.mkdir(mode=0o700)
            break
        except FileExistsError:
            n += 1
    for name in names:
        if (job_dir / name).is_file():
            os.replace(job_dir / name, dest / name)
    write_json_atomic(dest / "answer.json", {"answer": status.get("answer"), "question": status.get("question"),
                                             "state": status.get("state"), "why": why, "archived": now_iso()})
    status["answer"] = None
    log_change(job_dir, status.get("state", "?"), status.get("state", "?"), "archived to %s/%d (%s)" % (HISTORY, n, why))
    return dest


def resolve_vault():
    """The vault the farm needs: $GT_VAULT, else vault_path in ~/.claude/vault-config.json, else None. Never the home folder."""
    v = os.environ.get("GT_VAULT")
    if v and os.path.isdir(v):
        return v
    try:
        v = read_json(Path.home() / ".claude" / "vault-config.json").get("vault_path")
    except Exception:
        return None
    return v if isinstance(v, str) and os.path.isdir(v) else None


SPEND_JSON = "spend.json"       # the unit's own ledger, kept across runs, answers and reruns (never archived)
PLAN_JSON = "plan.json"         # optional: the approved plan this unit belongs to (its budget binds every unit of it)
BUDGET_ANSWER = re.compile(r"\s*more budget\s*:?\s*\$?\s*([0-9]{1,7}(?:\.[0-9]{1,6})?)\s*(?:usd)?\s*", re.I)
NEW_LEDGER = {"spent_usd": 0.0, "unknown": False, "elapsed_s": 0.0, "runs": 0, "running": False, "reserved_usd": 0.0,
              "budget_usd": None, "plan": None}


NUMBER_MAX = 1e15               # far above any real spend or time; a bound, so a huge JSON integer is refused, not a crash


def _finite(v):
    # a chained comparison, not math.isfinite: isfinite(10**400) raises OverflowError, and NaN compares false here
    return isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= NUMBER_MAX


def _had_runs(job_dir: Path) -> bool:
    """True when the job's log shows a run reached `building` (the ledger is written right after, before any engine
    call), so a missing spend.json there was removed, not never written."""
    try:
        return " -> building " in (job_dir / LOG_TXT).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False


def load_ledger(job_dir: Path) -> dict:
    """The unit's spend ledger. Missing: a fresh one. Unreadable, or any field not what it should be: the spend is
    unknown (never 0), so the unit stops; such a ledger is marked `unreadable`, is never written over by a run or a
    `more budget` answer (that would start its spend again at 0), and the doctor names it."""
    path = job_dir / SPEND_JSON
    if not path.exists():
        if _had_runs(job_dir):                              # a run began here and its ledger is gone: unknown, never 0
            return dict(NEW_LEDGER, unknown=True, missing=True)
        return dict(NEW_LEDGER)
    try:
        led = read_json(path)
        ok = (isinstance(led, dict) and _finite(led.get("spent_usd")) and _finite(led.get("elapsed_s"))
              and _finite(led.get("reserved_usd")) and isinstance(led.get("unknown"), bool)
              and isinstance(led.get("running"), bool) and (led.get("budget_usd") is None or _finite(led["budget_usd"])))
    except Exception:
        ok = False
    if not ok:
        return dict(NEW_LEDGER, unknown=True, unreadable=True)
    return dict(NEW_LEDGER, **{k: led[k] for k in NEW_LEDGER if k in led})


def save_ledger(job_dir: Path, led: dict):
    write_json_atomic(job_dir / SPEND_JSON, led)


def _canon(o):
    """A whole-number float is the integer (1.0 is 1); keys are sorted by the dump. NaN and infinity stay floats, so
    the dump refuses them (ValueError)."""
    if isinstance(o, dict):
        return {k: _canon(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_canon(v) for v in o]
    if isinstance(o, float) and o == o and o not in (float("inf"), float("-inf")) and o == int(o):
        return int(o)
    return o


def plan_id(plan) -> str:
    """L1: the plan's id is the hash of its canonical JSON, so a re-indented or re-ordered copy is the same plan, and
    1 and 1.0 are one number. The plan is hashed as read: validate never changes its input."""
    return hashlib.sha256(json.dumps(_canon(plan), sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                                     allow_nan=False).encode()).hexdigest()


@contextlib.contextmanager
def plan_lock(root: Path, plan_hash):
    """A short exclusive lock while one unit of a plan reads its siblings' ledgers and writes its own; no plan, no lock."""
    if plan_hash is None:
        yield
        return
    fd = os.open(str(root / (".plan-%s.lock" % plan_hash[:32])), os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def plan_used(root: Path, job_dir: Path, plan_key: str):
    """-> (what the OTHER units of this plan spent plus what a running one has reserved, None) or (None, why) naming
    the job that stops the plan: its plan.json cannot be read (it may be this plan), its spend.json cannot be read, or
    its spend is unknown. A ledger that says running counts at spent + reserved, whether its run is live or died:
    that is the most the run could have spent. Call under plan_lock."""
    total = 0.0
    for d in sorted(root.iterdir(), key=lambda p: p.name):
        if not d.name.isdigit() or d == job_dir or not (d / PLAN_JSON).is_file():
            continue
        try:
            other = json.loads((d / PLAN_JSON).read_bytes())
        except Exception:                                    # noqa: BLE001 -- unreadable: it may be this plan
            return None, "job %s's plan.json cannot be read, so it may be a unit of this plan" % d.name
        try:
            if plan_id(other) != plan_key:
                continue
        except ValueError:                                   # NaN or infinity: never this (validated) plan
            continue
        led = load_ledger(d)
        if led.get("unreadable"):
            return None, ("job %s (a unit of this plan) stops the plan: spend.json cannot be read: the owner must "
                          "repair or remove the job (gt_job.py doctor names it)" % d.name)
        if led["unknown"]:
            return None, ("job %s (a unit of this plan) stops the plan: its spend is unknown, so the plan's "
                          "budget.max_usd cannot be held. The owner settles it with: gt_job.py answer %s \"more "
                          "budget <usd>\" (on a cancelled job, the figure is what the plan counts it as having "
                          "spent)" % (d.name, d.name))
        # a run that is running, or died mid-run, counts at spent + what it reserved: the most it could have spent
        total += led["spent_usd"] + (led["reserved_usd"] if led["running"] else 0.0)
    return total, None


class _Meter:
    """The worker as the chain sees it, with every engine-calling method (run, accept, viability) metered here: what
    each call cost is added up from its own reply (or the error's `spent`), and a call whose cost is not a finite
    number of 0 or more makes the run's spend unknown. Before each call the unit's wall clock is checked."""

    def __init__(self, worker, time_left=None, clock=None):
        self._w, self._left, self._clock = worker, time_left, clock or (lambda: time.monotonic())
        self._t0 = self._clock()
        self.spent, self.unknown = 0.0, False

    def __getattr__(self, name):                             # reserve, owner_card, log: passed through
        return getattr(self._w, name)

    def elapsed(self):
        return max(0.0, self._clock() - self._t0)

    def _add(self, v):
        if _finite(v):
            self.spent += float(v)
        else:
            self.unknown = True

    def _call(self, name, *a):
        import gt_chain
        if self._left is not None and self.elapsed() >= self._left:
            raise gt_chain.Stop("the unit has used its plan's max_minutes of wall-clock time across its runs; no "
                                "more engine calls were made")
        try:
            r = getattr(self._w, name)(*a)
        except gt_chain.Stop:
            raise                                            # raised before any engine call (cancel, no sandbox)
        except Exception as e:                               # noqa: BLE001
            self._add(getattr(e, "spent", None))
            raise
        self._add(r.get("spent") if isinstance(r, dict) else None)
        return r

    def run(self, *a):
        return self._call("run", *a)

    def accept(self, *a):
        return self._call("accept", *a)

    def viability(self, *a):
        return self._call("viability", *a)


def _budget_card(spent, cap):
    return ("the unit has spent %.4f of its %.4f cap across all its runs, answers and reruns; to go on, answer "
            "`more budget <usd>` with the new total cap" % (spent, cap))


def run_unit(job_dir: Path, status: dict, job_id: int, worker=None):
    """A job with a unit.json runs its chain through the real worker (engines through the farm). The envelope decides
    the state: pass -> done with the evidence as result.md; anything else -> needs-owner (the worker wrote the card).
    `unconfirmed` (a weaker check passed it, DART F1) is never done: needs-owner with why `unconfirmed`, and the draft
    kept as result.md under a first line that says so."""
    import gt_chain
    unit = read_json(job_dir / UNIT_JSON)
    brief = (job_dir / BRIEF_MD).read_text(encoding="utf-8")
    import gt_plan
    if isinstance(unit, dict):
        unit.setdefault("id", "job-%d" % job_id)
    # M2: with plan.json the unit that runs is the plan's own entry for unit.json's id. Nothing else of unit.json is
    # read (budget_usd, allow_remote, ladder, accept_cmd): one source, the approved plan.
    plan, plan_key, plan_why = None, None, None
    if (job_dir / PLAN_JSON).exists():
        try:
            plan = json.loads((job_dir / PLAN_JSON).read_bytes())
        except Exception:                                    # noqa: BLE001
            plan_why = "plan.json cannot be read"
        else:
            bad = gt_plan.validate(plan)
            uid = unit.get("id") if isinstance(unit, dict) else None
            entry = next((u for u in plan["units"] if u.get("id") == uid), None) if not bad else None
            if bad:
                plan_why = "plan.json breaks the plan rules: " + "; ".join(m for _c, m in bad[:3])
            elif entry is None:
                plan_why = "unit.json's id is not a unit of plan.json"
            else:
                unit, plan_key = json.loads(json.dumps(entry)), plan_id(plan)
    if isinstance(unit, dict):
        unit.setdefault("brief", brief)
    # the plan's spend field is budget_usd (gt_plan.py); any other name would leave the cap off, so it is refused
    problems = gt_plan.validate_unit(unit, "unit.json", run=True) if not plan_why else []
    if plan_why or not isinstance(unit, dict) or "max_spend" in unit or "budget_usd" not in unit or problems:
        if plan_why:
            why = plan_why
            unit = unit if isinstance(unit, dict) else {"id": "job-%d" % job_id}
        elif not isinstance(unit, dict):
            why, unit = "unit.json is not an object", {"id": "job-%d" % job_id}
        elif "max_spend" in unit or "budget_usd" not in unit:
            why = ("unit.json names max_spend: the spend field is budget_usd" if "max_spend" in unit else
                   "unit.json has no budget_usd (the unit's spend cap)")
        else:                                              # the plan's unit rules (unknown keys, accept.check, ...)
            why = "unit.json breaks the plan's unit rules: " + "; ".join(m for _c, m in problems[:3])
        envelope = gt_chain.envelope(str(unit.get("id"))[:60], "owner", "", note=why)
        import gt_worker
        (worker or gt_worker.Worker(None, job_dir=str(job_dir))).owner_card(envelope, [])
        return _finish_unit(job_dir, status, envelope)
    if status.get("answer") is not None:
        # an answered job runs again with the owner's answer; the card it answered and the answer go to history/,
        # so a run that needs the owner again waits for a new answer
        unit["brief"] = "%s\nOWNER ANSWER: %s" % (unit["brief"], status["answer"])
        archive(job_dir, status, "answered; running again")
        save_status(job_dir, status)
    if worker is None:
        import gt_roles
        import gt_worker
        env, why = gt_roles.load_env()
        if why:
            envelope = gt_chain.envelope(unit["id"], "owner", "", note=why)
            worker = gt_worker.Worker(lambda *a: (_ for _ in ()).throw(RuntimeError(why)), job_dir=str(job_dir))
            worker.owner_card(envelope, [])
            return _finish_unit(job_dir, status, envelope)
        vault = resolve_vault()
        if not vault:
            envelope = gt_chain.envelope(unit["id"], "owner", "", note="no vault configured (set GT_VAULT or vault_path in ~/.claude/vault-config.json)")
            gt_worker.Worker(None, job_dir=str(job_dir)).owner_card(envelope, [])
            return _finish_unit(job_dir, status, envelope)
        worker = gt_worker.build_worker(env, vault, str(job_dir), routing_log=unit.get("routing_log"))
    # the unit's budget holds across every run of it (L10): its ledger in the job folder, written under the job lock
    # that run/rerun/answer hold, and under the plan lock while siblings' ledgers are read
    def stop(note):
        envelope = gt_chain.envelope(unit["id"], "owner", "", note=note)
        worker.owner_card(envelope, [])
        return _finish_unit(job_dir, status, envelope)

    time_left, plan_cap = None, None
    if plan_key is not None:                               # checked above: plan.json is valid and holds this unit
        plan_cap = float(plan["budget"]["max_usd"])
        time_left = 60.0 * plan["budget"]["max_minutes"]
    root = job_dir.parent
    led = load_ledger(job_dir)
    if led["running"] and not led["unknown"]:              # a run that held this lock died mid-run (we hold it now)
        # L7: settled at spent + reserved, the most that run could have spent, so no figure can undercount it
        led.update(spent_usd=led["spent_usd"] + led["reserved_usd"], running=False, reserved_usd=0.0)
        save_ledger(job_dir, led)
        log_change(job_dir, status["state"], status["state"],
                   "an earlier run died mid-run; its spend is settled at %.4f (spent plus reserved)" % led["spent_usd"])
    if led["unknown"]:
        return stop("the unit's spend is unknown (an engine did not report its cost, or spend.json cannot be read "
                    "or is missing), so it stops; answer `more budget <usd>` with a new total cap to accept that "
                    "and go on" + (" (spend.json cannot be read: restore it first; gt_job.py doctor names it)"
                                   if led.get("unreadable") else ""))
    if time_left is not None:
        time_left -= led["elapsed_s"]                      # what earlier runs used; the meter stops the next call
    cap = led["budget_usd"] if led["budget_usd"] is not None else float(unit["budget_usd"])
    # L4: the state changes come before the reservation, so a refused change (exit 1) leaves nothing reserved
    flow = ["planning", "building"]
    if status["state"] in flow:                            # an answered job is already in planning
        flow = flow[flow.index(status["state"]) + 1:]
    for target in flow:
        old = status["state"]
        check_transition(old, target)
        status.update({"state": target, "why": target, "updated": now_iso()})
        save_status(job_dir, status)
        log_change(job_dir, old, target, target)
    blocker = None
    with plan_lock(root, plan_key):
        grant = cap - led["spent_usd"]
        if plan_key is not None:
            others, blocker = plan_used(root, job_dir, plan_key)
            if others is not None:
                grant = min(grant, plan_cap - others - led["spent_usd"])
        if blocker is None and grant >= 0:
            led.update(running=True, reserved_usd=grant, plan=plan_key)
            save_ledger(job_dir, led)
    if blocker is not None or grant < 0:
        save_ledger(job_dir, led)                          # no engine call was made: the ledger exists, at what it was
    if blocker is not None:
        return stop(blocker)
    if grant < 0:
        return stop(_budget_card(led["spent_usd"], cap) if cap - led["spent_usd"] < 0 else
                    "the plan's budget.max_usd %.4f is spent across its units" % plan_cap)
    meter = _Meter(worker, time_left)
    write_failed = False
    try:
        envelope, _trace = gt_chain.run_chain(unit, meter, max_spend=led["spent_usd"] + grant, spent_before=led["spent_usd"])
    finally:
        # L8: the ledger in memory is the truth: the job lock is ours, so nobody else wrote it during the run, and a
        # read that fails now (a transient error) must not drop what this run metered. It is written as it is; if the
        # write fails too, the old file still says running with its reservation, which any later run or sibling counts
        # as spent in full, and this run's unit ends on a card.
        with plan_lock(root, plan_key):
            led.update(spent_usd=led["spent_usd"] + meter.spent, unknown=led["unknown"] or meter.unknown,
                       elapsed_s=led["elapsed_s"] + meter.elapsed(), runs=led.get("runs", 0) + 1,
                       running=False, reserved_usd=0.0)
            try:
                save_ledger(job_dir, led)
            except OSError:
                write_failed = True
    if write_failed:
        return stop("the unit's spend could not be written to spend.json; its reservation stays counted as spent in "
                    "full until the owner repairs the folder")
    return _finish_unit(job_dir, status, envelope)


UNCONFIRMED_HEAD = ("UNCONFIRMED (weaker_check): no qualified reviewer was available; an unqualified one passed this "
                    "draft. It has not passed.\n\n")


def _finish_unit(job_dir: Path, status: dict, envelope: dict):
    status = load_status(job_dir) or status
    old = status["state"]
    if is_cancelled(job_dir):                              # a cancel during the run wins over what the run ended on
        status.update({"state": "cancelled", "why": "cancelled", "updated": now_iso()})
        save_status(job_dir, status)
        line = "Job %s cancelled during its run" % status["id"]
    elif envelope["status"] == "pass":
        for target in ("validating", "done"):
            check_transition(status["state"], target) if status["state"] != target else None
            status.update({"state": target, "why": target, "updated": now_iso()})
            save_status(job_dir, status)
        if (job_dir / RESULT_MD).exists():                 # never overwrite an earlier result silently
            archive(job_dir, dict(status), "a new result")
        (job_dir / RESULT_MD).write_bytes(envelope.get("evidence", "").encode("utf-8"))
        line = "Job %s done: %s" % (status["id"], " ".join(envelope.get("evidence", "").split())[:60])
    elif envelope["status"] == "unconfirmed":
        status.update({"state": "needs-owner", "why": "unconfirmed", "updated": now_iso()})
        save_status(job_dir, status)
        if (job_dir / RESULT_MD).exists():                 # the result only: this run's owner card stays
            archive(job_dir, dict(status), "a new result", names=(RESULT_MD,))
        (job_dir / RESULT_MD).write_bytes((UNCONFIRMED_HEAD + envelope.get("evidence", "")).encode("utf-8"))
        line = "Job %s unconfirmed (weaker check), needs you: not passed" % status["id"]
    else:
        status.update({"state": "needs-owner", "why": "needs-owner", "updated": now_iso()})
        save_status(job_dir, status)
        mark = " (weaker check)" if envelope.get("weaker_check") is True else ""
        line = "Job %s needs you%s: %s" % (status["id"], mark, envelope.get("note", "")[:80])
    log_change(job_dir, old, status["state"], status["state"])
    (job_dir / BRIEF_TXT).write_bytes(truncate_line(line).encode("utf-8"))
    return envelope


def cmd_run(args):
    root = get_root()
    job_id = validate_id(args.id)
    job_dir = ensure_job_exists(job_id, root)
    with job_lock(job_dir):
        _run(job_id, job_dir)


def _run(job_id: int, job_dir: Path):
    status = load_status(job_dir)
    if status is None:
        print("no such job", file=sys.stderr)
        sys.exit(1)

    if status["state"] in TERMINAL_STATES:
        print("cannot run terminal job", file=sys.stderr)
        sys.exit(1)

    if status["state"] == "needs-owner" and status.get("answer") is None:
        print(f"job {job_id} is waiting for an answer: answer {job_id} TEXT", file=sys.stderr)
        sys.exit(1)
    brief = (job_dir / BRIEF_MD).read_text(encoding="utf-8")
    # If brief starts with "?" -> needs-owner
    if brief.lstrip().startswith("?") and status.get("answer") is None:
        question = brief.lstrip()[1:].lstrip()
        old = status["state"]
        status.update({
            "state": "needs-owner",
            "why": "needs-owner",
            "question": question,
            "updated": now_iso(),
        })
        save_status(job_dir, status)
        log_change(job_dir, old, "needs-owner", "needs-owner")
        line = f"Job {job_id} needs you: {question[:80]}"
        (job_dir / BRIEF_TXT).write_bytes(truncate_line(line).encode("utf-8"))
        return

    if (job_dir / UNIT_JSON).is_file():
        run_unit(job_dir, status, job_id)
        return

    # Normal flow: queued -> planning -> building -> validating -> done
    flow = ["planning", "building", "validating", "done"]
    if status["state"] in flow:                      # continue from where the job is (an answered job is already in planning)
        flow = flow[flow.index(status["state"]) + 1:]
    for target in flow:
        old = status["state"]
        check_transition(old, target)
        status.update({
            "state": target,
            "why": target,
            "updated": now_iso(),
        })
        save_status(job_dir, status)
        log_change(job_dir, old, target, target)

    # write result.md and brief.txt
    result = f"echo: {brief}" + (f" | answer: {status['answer']}" if status.get("answer") is not None else "")
    (job_dir / RESULT_MD).write_bytes(result.encode("utf-8"))
    first60 = " ".join(brief.splitlines())
    first60 = first60[:60]
    line = f"Job {job_id} done: echoed {first60}"
    (job_dir / BRIEF_TXT).write_bytes(truncate_line(line).encode("utf-8"))

def cmd_rerun(args):
    """Run a finished (done or failed) job again: its result, card and answer move to history/<n>/ first."""
    root = get_root()
    job_id = validate_id(args.id)
    job_dir = ensure_job_exists(job_id, root)
    status = load_status(job_dir)
    if status is None:
        print("no such job", file=sys.stderr)
        sys.exit(1)
    if status["state"] not in ("done", "failed"):
        print("rerun is for a done or failed job (this one is %s)" % status["state"], file=sys.stderr)
        sys.exit(1)
    with job_lock(job_dir):
        status = load_status(job_dir) or status
        if status["state"] not in ("done", "failed"):
            print("rerun is for a done or failed job (this one is %s)" % status["state"], file=sys.stderr)
            sys.exit(1)
        old = status["state"]
        dest = archive(job_dir, status, "rerun")
        status.update({"state": "queued", "why": "rerun", "question": None, "updated": now_iso()})
        save_status(job_dir, status)
        log_change(job_dir, old, "queued", "rerun")
        print(f"job {job_id}: earlier result kept in {dest}")
        _run(job_id, job_dir)


def cmd_answer(args):
    root = get_root()
    job_id = validate_id(args.id)
    job_dir = ensure_job_exists(job_id, root)
    status = load_status(job_dir)
    if status is None:
        print("no such job", file=sys.stderr)
        sys.exit(1)
    with job_lock(job_dir):
        _answer(job_id, job_dir, args.text)


def _answer(job_id: int, job_dir: Path, text: str):
    status = load_status(job_dir)                          # read again under the lock
    m = BUDGET_ANSWER.fullmatch(text)
    is_unit = (job_dir / UNIT_JSON).is_file()
    led = load_ledger(job_dir) if m and is_unit else None
    if led is not None and led.get("unreadable"):
        # L5: never start an unreadable ledger again at 0; it stays a stop until spend.json is restored
        print("job %d: spend.json cannot be read, so what the unit spent is unknown; `more budget` would start it "
              "again at 0, so nothing was changed. Restore spend.json (gt_job.py doctor names it)" % job_id,
              file=sys.stderr)
        sys.exit(1)
    if status is not None and status["state"] == "cancelled":
        # L2: a cancelled unit never runs again, so an unknown spend (or a reservation its dead run left: the job
        # lock is ours, so no run holds it) would stop its plan for good. `more budget <usd>` settles it: the
        # figure is what its plan counts it as having spent, never less than what the ledger knows. Nothing else.
        if led is None or not (led["unknown"] or led["running"]):
            print("job %d is cancelled; it takes only `more budget <usd>`, and only while its spend is unknown"
                  % job_id, file=sys.stderr)
            sys.exit(1)
        fig = float(m.group(1))
        # never less than the ledger knows: spent, and what a dead run had reserved (the most it could have spent)
        floor = led["spent_usd"] + (led["reserved_usd"] if led["running"] else 0.0)
        led.update(spent_usd=max(floor, fig), unknown=False, running=False, reserved_usd=0.0)
        save_ledger(job_dir, led)
        log_change(job_dir, "cancelled", "cancelled", "owner settled the unit's spend at %.4f" % led["spent_usd"])
        print("job %d: spend settled at %.4f (it stays cancelled)" % (job_id, led["spent_usd"]))
        return
    if status is None or status["state"] != "needs-owner":
        print("cannot answer unless needs-owner", file=sys.stderr)
        sys.exit(1)

    # `more budget <usd>` (the card's option, with the new total cap named) is the one way to raise a unit's cap;
    # the console asks the owner before every answer, and no workflow step can answer (M5 round 3), so the figure
    # is the owner's. Written under the job lock, so a `running` flag left in the ledger is a dead run's: it and its
    # reservation stay in the ledger, and the next run settles it at spent + reserved.
    if led is not None:
        led.update(budget_usd=float(m.group(1)), unknown=False)
        save_ledger(job_dir, led)
        log_change(job_dir, status["state"], status["state"], "owner set the unit's cap to %s" % m.group(1))
    # store answer, move to planning (an earlier answer is archived, never overwritten)
    if status.get("answer") is not None:
        archive(job_dir, status, "replaced by a new answer")
    old = status["state"]
    status.update({
        "answer": text,
        "state": "planning",
        "why": "answered",
        "updated": now_iso(),
    })
    save_status(job_dir, status)
    log_change(job_dir, old, "planning", "answered")
    print(f"job {job_id} answered")

def cmd_status(args):
    root = get_root()
    job_id = validate_id(args.id)
    job_dir = ensure_job_exists(job_id, root)
    status = load_status(job_dir)
    if status is None:
        print("no such job", file=sys.stderr)
        sys.exit(1)
    line = f"job {job_id}: {status['state']} - {status['why']}"
    if args.brief:
        brief_path = job_dir / BRIEF_TXT
        if brief_path.is_file():
            print(brief_path.read_text(encoding="utf-8").strip())
            return
    print(line)

def cmd_result(args):
    root = get_root()
    job_id = validate_id(args.id)
    job_dir = ensure_job_exists(job_id, root)
    result_path = job_dir / RESULT_MD
    if not result_path.is_file():
        print("no result yet", file=sys.stderr)
        sys.exit(1)
    content = result_path.read_text(encoding="utf-8")
    chunk = args.chunk or 1
    size = 600
    total = (len(content) + size - 1) // size
    if not (1 <= chunk <= total):
        print("no such chunk", file=sys.stderr)
        sys.exit(1)
    start = (chunk - 1) * size
    end = start + size
    print(content[start:end])
    if chunk < total:
        print(f"more: result {job_id} --chunk {chunk + 1}")

def cmd_cancel(args):
    root = get_root()
    job_id = validate_id(args.id)
    job_dir = ensure_job_exists(job_id, root)
    status = load_status(job_dir)
    if status is None:
        print("no such job", file=sys.stderr)
        sys.exit(1)
    if status["state"] in TERMINAL_STATES:
        print("cannot cancel terminal job", file=sys.stderr)
        sys.exit(1)
    old = status["state"]
    check_transition(old, "cancelled")
    # no job lock (a cancel must reach a running job, so it never refuses on one) and no status.json write: the flag
    # is the only cancel record, and load_status reports a job as cancelled whenever it exists, so an answer or a
    # run's end writing status.json at the same moment cannot undo it. The flag stops the chain before the next
    # engine call.
    fd = os.open(str(job_dir / CANCEL_FLAG), os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
    os.close(fd)
    log_change(job_dir, old, "cancelled", "cancelled")
    print(f"job {job_id} cancelled")

def cmd_list(args):
    root = get_root()
    jobs = []
    for entry in root.iterdir():
        if not entry.is_dir():
            continue
        if not entry.name.isdigit():
            continue
        status = load_status(entry)
        if not status:
            continue
        if args.state and status["state"] != args.state:
            continue
        try:
            brief = (entry / BRIEF_MD).read_text(encoding="utf-8")
        except OSError:
            brief = "(brief missing)"
        preview = brief.replace("\n", " ")[:40]
        jobs.append((int(entry.name), status["state"], status["project"], preview))
    jobs.sort(key=lambda x: -x[0])
    limit = args.limit or 20
    for job in jobs[:limit]:
        print(f"{job[0]} {job[1]} {job[2]} {job[3]}")

def cmd_doctor(args):
    root = get_root()
    problems = []
    for left in sorted(root.glob(".*.tmp")):
        problems.append(f"leftover temp file {left.name} (a write was interrupted; safe to delete)")
    seen_ids = set()
    for entry in root.iterdir():
        if not entry.is_dir():
            continue
        if not entry.name.isdigit():
            problems.append(f"job {entry.name}: orphan folder")
            continue
        job_id = int(entry.name)
        seen_ids.add(job_id)
        for left in sorted(entry.glob(".*.tmp")):          # a write that died between mkstemp and replace
            problems.append(f"job {job_id}: leftover temp file {left.name} (a write was interrupted; safe to delete)")
        status_path = entry / STATUS_FILE
        if not status_path.is_file():
            problems.append(f"job {job_id}: missing status.json")
            continue
        status = load_status(entry)
        if status is None:
            problems.append(f"job {job_id}: corrupt status.json")
            continue
        required_keys = {"id","project","state","why","created","updated","worker","question","answer"}
        if not required_keys.issubset(status.keys()):
            problems.append(f"job {job_id}: status.json missing keys")
            continue
        if status["state"] not in STATE_TRANSITIONS and status["state"] not in TERMINAL_STATES:
            problems.append(f"job {job_id}: illegal state {status['state']}")
        brief_path = entry / BRIEF_MD
        if not brief_path.is_file():
            problems.append(f"job {job_id}: missing brief.md")
        if (entry / SPEND_JSON).exists() and load_ledger(entry).get("unreadable"):
            # L5: the unit stops (its spend is unknown) and `more budget` will not start it again at 0
            problems.append(f"job {job_id}: spend.json cannot be read (the unit stops until it is restored)")
        if status["state"] not in TERMINAL_STATES:
            try:
                upd = datetime.datetime.fromisoformat(status["updated"].replace("Z",""))
                age = (datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) - upd).total_seconds() / 60
                if age > (args.stuck_min or 15):
                    problems.append(f"job {job_id}: stuck")
            except Exception:
                problems.append(f"job {job_id}: bad updated timestamp")
    if problems:
        for p in problems:
            print(p)
        print(f"doctor: {len(problems)} problems")
        sys.exit(1)
    else:
        total = len(seen_ids)
        print(f"doctor: ok ({total} jobs)")
        sys.exit(0)

# ---------- Main ----------
def cmd_handoff(args):
    root = get_root()
    handoff_path = root / "HANDOFF.md"

    open_jobs = []
    questions = []
    recent_finished = []
    skipped = 0
    last_project = "none"
    max_id = -1

    for entry in root.iterdir():
        if not entry.is_dir() or not entry.name.isdigit():
            continue
        try:
            status = load_status(entry)
        except Exception:
            status = None
        if status is None:
            skipped += 1
            continue

        job_id = int(entry.name)
        if job_id > max_id:
            max_id = job_id
            last_project = status.get("project", "none")

        state = status.get("state", "")
        project = status.get("project", "")
        # read brief (may be missing)
        try:
            brief = (entry / BRIEF_MD).read_text(encoding="utf-8")
        except OSError:
            brief = ""

        if state not in ("done", "failed", "cancelled"):
            # open job line
            brief_snip = brief[:50].replace("\n", " ")
            why = status.get("why", "")
            line = f"{job_id} {state} {project} {brief_snip} - {why}"
            open_jobs.append(line)

        if state == "needs-owner":
            question = status.get("question", "")
            q_snip = question[:120].replace("\n", " ")
            questions.append(f"{job_id}: {q_snip}")

        if state == "done":
            brief_snip = brief[:100].replace("\n", " ")
            recent_finished.append((job_id, project, brief_snip))

    # sort sections as required (newest first)
    open_jobs.sort(key=lambda x: int(x.split()[0]), reverse=True)
    questions.sort(key=lambda x: int(x.split(":")[0]), reverse=True)
    recent_finished.sort(key=lambda x: x[0], reverse=True)

    # Keep true totals for reporting
    total_open = len(open_jobs)
    total_questions = len(questions)

    recent_finished_lines = [
        f"{jid} {proj} {brief}" for jid, proj, brief in recent_finished[:3]
    ]

    header = now_iso()

    # Helper to compute current length
    def current_len(txt):
        return len(txt.encode("utf-8"))

    # Helper to build the full content string, inserting the omitted‑jobs line when needed
    def build_content(open_list, recent_list, omitted):
        lines = [header, f"Last project: {last_project}", "Open jobs:"]
        lines.extend(open_list)
        if omitted:
            lines.append(
                f"... and {omitted} more open jobs (use: list --state queued)"
            )
        lines.append("Questions for the owner:")
        lines.extend(questions)
        lines.append("Recently finished:")
        lines.extend(recent_list)
        if skipped:
            lines.append(f"skipped: {skipped}")
        return "\n".join(lines) + "\n"

    # Initial content (no omitted jobs yet)
    omitted_jobs = 0
    content = build_content(open_jobs, recent_finished_lines, omitted_jobs)

    # Enforce max characters – first trim Recently finished
    max_chars = getattr(args, "max_chars", 2400)

    while current_len(content) > max_chars and recent_finished_lines:
        recent_finished_lines.pop()  # drop oldest finished line
        content = build_content(open_jobs, recent_finished_lines, omitted_jobs)

    # Then trim Open jobs, reserving space for the omitted‑jobs line
    while current_len(content) > max_chars and open_jobs:
        open_jobs.pop()  # drop oldest open job line
        omitted_jobs = total_open - len(open_jobs)
        content = build_content(open_jobs, recent_finished_lines, omitted_jobs)

    # Write atomically
    atomic_write(handoff_path, content.encode("utf-8"))

    print(
        f"handoff written: {total_open} jobs open, {total_questions} questions"
    )

# No new constants needed; file names are used directly.


def cmd_resume(_args):
    root = get_root()
    handoff_path = root / "HANDOFF.md"
    log_path = root / "handoff.log"

    if not handoff_path.is_file():
        # generate handoff with default max_chars
        class DummyArgs:
            max_chars = 2400
        cmd_handoff(DummyArgs())

    # read handoff content
    try:
        content = handoff_path.read_text(encoding="utf-8")
    except OSError:
        content = ""

    max_chars = 2400
    if len(content) > max_chars:
        cut_pos = content.rfind("\n", 0, max_chars)
        if cut_pos == -1:
            # no newline before limit; cut hard
            cut_content = content[:max_chars] + "\n..."
        else:
            cut_content = content[: cut_pos + 1] + "...\n"
    else:
        cut_content = content

    print(cut_content, end="")

    # append resume line to log
    timestamp = now_iso()
    with open(log_path, "a", encoding="utf-8", newline="\n") as f:
        f.write(f"{timestamp} resume\n")


def main():
    parser = argparse.ArgumentParser(prog="gt_job")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_new = sub.add_parser("new")
    p_new.add_argument("--project", required=True)
    p_new.add_argument("--text", required=True)
    p_new.set_defaults(func=cmd_new)

    p_run = sub.add_parser("run")
    p_run.add_argument("id")
    p_run.set_defaults(func=cmd_run)

    p_rerun = sub.add_parser("rerun")
    p_rerun.add_argument("id")
    p_rerun.set_defaults(func=cmd_rerun)

    p_answer = sub.add_parser("answer")
    p_answer.add_argument("id")
    p_answer.add_argument("text")
    p_answer.set_defaults(func=cmd_answer)

    p_status = sub.add_parser("status")
    p_status.add_argument("id")
    p_status.add_argument("--brief", action="store_true")
    p_status.set_defaults(func=cmd_status)

    p_result = sub.add_parser("result")
    p_result.add_argument("id")
    p_result.add_argument("--chunk", type=int, default=1)
    p_result.set_defaults(func=cmd_result)

    p_cancel = sub.add_parser("cancel")
    p_cancel.add_argument("id")
    p_cancel.set_defaults(func=cmd_cancel)

    p_list = sub.add_parser("list")
    p_list.add_argument("--state")
    p_list.add_argument("--limit", type=int)
    p_list.set_defaults(func=cmd_list)

    p_doctor = sub.add_parser("doctor")
    p_doctor.add_argument("--stuck-min", type=int, default=15)
    p_doctor.set_defaults(func=cmd_doctor)

    p_handoff = sub.add_parser("handoff")
    p_handoff.add_argument("--max-chars", type=int, default=2400)
    p_handoff.set_defaults(func=cmd_handoff)

    p_resume = sub.add_parser("resume")
    p_resume.set_defaults(func=cmd_resume)

    args = parser.parse_args()
    args.func(args)

if __name__ == "__main__":
    main()
