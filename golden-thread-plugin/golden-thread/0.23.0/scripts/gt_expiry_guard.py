#!/usr/bin/env python3
"""gt_expiry_guard.py -- cut an idle session while its prompt cache is still warm (0.21.0).

    gt_expiry_guard.py arm --hook        Stop and Notification idle_prompt: arm one one-shot job
    gt_expiry_guard.py fire <session>    the job: re-check, then compact / fork / notify
    gt_expiry_guard.py backstop --hook   UserPromptSubmit: cancel the job; note a cold resume's cost
    gt_expiry_guard.py status [--json]   settings, armed jobs, the last actions
    gt_expiry_guard.py cancel [<session> | --all]

Request 2026-10-08-cache-expiry-guard-cut-before-reread. A session idle past its cache lifetime
(5 minutes, or 1 hour on a subscription) pays a full rebuild of its context on the next prompt;
measured on the owner's machine, expiry was 70.7% of all cache writes in a week. Cutting with
`/compact` BEFORE the lapse reads the context at cache price (about 0.1x) instead of writing it
again (1.25x or 2.0x). Verified live on 2026-10-08: `claude -p --resume <id> "/compact ..."` compacts
headlessly and its prefix is read from the cache (a 154K-token context: $0.058 warm, $0.355 cold).

HOW IT RUNS.
  arm       Runs on Stop (the end of every reply, since 0.21.2) and again on the idle_prompt hook
            (about 60 s after Claude finishes with no typing). Stop is the one that matters:
            Claude Code's idle notifier is a single 60 s timer that gives up for the whole idle
            period when the terminal was touched, a dialog is up, a loop wakeup is pending or
            background agents run, so arming from idle_prompt alone left such sessions unarmed
            for hours with nothing logged (2026-10-12). Whichever comes first arms; the other finds
            the same transcript already armed and only completes the pairing with the mod
            (below). Every decline is logged as `arm-skipped` with the reason. It measures
            the transcript (context from the last usage row, model, effort, the TTL from which of
            ephemeral_1h / ephemeral_5m the cache was written with), records a state file under
            ~/.claude/golden-thread/expiry-guard/ and schedules ONE job for last activity + TTL -
            margin. One job per idle period: the same transcript does not arm twice.
  fire      The job. Does nothing if the session changed since arming, is below
            expiry_guard.min_tokens, the master is off, or the cache already lapsed. Otherwise,
            by `expiry_guard` and the session being open or closed:
              auto      closed -> headless /compact (same model, effort, cwd)
                        open   -> the SAME compaction on a --fork-session copy + a notification with
                                  the resume command; the live session is never written to. Since
                                  0.21.2 the copy's summary is saved as a handoff (below).
              warn-only a notification only, never a model call   (the shipped default)
              off       nothing at all
  backstop  UserPromptSubmit. ANY prompt cancels an armed job (bar one held while a fire runs). If the session is large and its
            cache has lapsed and the guard did not cut, the first prompt is blocked once (a blocked
            prompt never reaches the model, so it costs nothing) with the size, the estimated
            rebuild cost and its choices; sending again within 2 minutes goes through.

IN PLACE (0.21.2). A separate process cannot compact an open session: the running Claude Code keeps
the conversation in its own memory. hooks/guard_mod.js, a Claude Code mod (gt's floor 2.1.292; session id from 2.1.296), runs
INSIDE the session and can. It cannot learn its session id, so the two halves pair up through
expiry-guard/mod/: the mod drops turn-<turn>.json when a turn ends; arm, which knows the session,
finds exactly one marker in the same folder within MOD_LINK_WINDOW of the last activity and writes
plan-<turn>.json (act MOD_EARLY before this job, and how); the mod then compacts in place
(open_sessions compact) or shows a notice with /compact in the prompt box (ask), and writes
done-<turn>.json. This job reads that first and stands down after an in-place compact. No pairing,
an older Claude Code, or a failure in the mod: the job forks as before.

HANDOFF AND PICKUP (0.21.2). After a fork the copy's compact summary is saved, owner-only, as
expiry-guard/handoff-<session>.md. When the person comes back after the cache lapsed and nothing
happened since, the backstop offers "/clear -- continue from the handoff" first and arms a one-shot
pickup for that Claude Code process (pid + start time); the SessionStart that /clear causes loads
the handoff into the fresh session (gt_surface -> take_pickup). Another terminal never gets it.

LAST RESORT, NO HOOK (0.21.2). If neither hook ever paired the mod with a plan, the mod plans for
itself at its last poll from vault-config.json, the context size Claude Code reports and the cache
TTL, and compacts at the same time the plan would have. See guard_mod.js.

COLD RESUME, START SMALL (0.21.2). A compaction after the cache lapsed pays a full cold write at the
price of the model that does it. So a cold compaction (the job waking late, after a sleep) and the
backstop's offer for an open session use a ladder: the cheapest model whose context window holds the
session with headroom (gt_model_prices.json `ladder`, then the session's main model), moving up one
step when a step fails. A warm compaction stays on the model whose cache is warm: it reads at 0.1x,
already cheap, and another model would miss that cache.

PRICES. A session can run its last turn on a small model (a skill with model_intent fast) while the
rest of it runs on the main one. `measure` returns both: `model` (the last reply's, whose cache is
warm) and `main_model` (the most frequent of the last MAIN_WINDOW replies). A cost describing what the
NEXT turn pays uses main_model; the warm compaction uses model.

SAFETY. A session whose transcript changed since arming is never touched. The model and effort are
always the session's own (a different model misses the cache and costs more). Nothing is deleted.
Every automatic action is a line in guard.log. The headless run starts with every hook disabled and
GT_EXPIRY_GUARD_RUNNING=1, so it cannot arm, cancel or block itself.

WHY THE JSON `usage` CANNOT PROVE THE CACHE READ. A /compact call's `usage` reads 0 and the
transcript keeps no usage row for it. The proof is `modelUsage`: cumulative per session, so this
call's cache read is the result's figure minus the last `cost-state` row of the transcript.

SCHEDULING. macOS: ONE shared launchd agent (io.goldenthread.gt-expiry) for every session, written once
and never rewritten: every 60 s it runs `tick`, which for each arm that is due takes a marker file,
<session>.<arm>.run (O_EXCL), and starts `fire <session> --arm <arm>`. The fire writes its own pid into the
marker and leaves at once if the record is no longer that arm. A fire that fails or crashes is not
retried. No process is signalled: while a fire runs (180 s at most, from its claim) the prompt hook blocks
that session's prompts. Every read-modify-write of a record holds <session>.rlock. A per-session agent of
an older release is left to fire once and remove itself. Only gt_schedule's sandbox-safe runner and its
recorded interpreter (the one macOS lets read ~/.claude) are reused: it is built for daily/weekly jobs.
Linux: `systemd-run --user --on-active`, else `at`. Windows: a ONCE task in Task Scheduler.

"OPEN". A live Claude Code process holds the session if the process that ran the arming hook is
still alive with the same start time, or any claude command line names the session id. When the
process table cannot be read the session counts as open: the safe side is a fork, never a write.

Exit codes: always 0 for the hooks (they fail open and silent); status/cancel 0.
"""
import argparse
import collections
import contextlib
import datetime
import hashlib
import json
import os
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
import time

try:
    import fcntl
except ImportError:                                            # Windows
    fcntl = None
    import msvcrt

HERE = os.path.dirname(os.path.abspath(__file__))
GT_VERSION = "0.22.1"

# Defaults, in step with gt_settings.SETTINGS (a test pins that they agree). They are repeated here
# because a hook must not import gt_settings: it caches CONFIG at import and costs time.
DEFAULTS = {"mode": "warn-only", "closed": "compact", "open": "compact", "backstop": "on",
            "min_tokens": 150000, "margin_min": "auto", "notify": "desktop", "pickup": "on",
            "pickup_hold": "first_prompt"}
CHOICES = {"mode": ("auto", "warn-only", "off"), "closed": ("compact", "notify", "off"),
           "open": ("compact", "ask", "clear", "fork", "notify", "off"), "backstop": ("on", "off"),
           "notify": ("desktop", "none"), "pickup": ("on", "off"),
           "pickup_hold": ("first_prompt", "off")}
KEYS = {"mode": "expiry_guard", "closed": "expiry_guard.closed_sessions",
        "open": "expiry_guard.open_sessions", "backstop": "expiry_guard.resume_backstop",
        "min_tokens": "expiry_guard.min_tokens", "margin_min": "expiry_guard.margin_min",
        "notify": "expiry_guard.notify", "pickup": "expiry_guard.handoff_pickup",
        "pickup_hold": "expiry_guard.pickup_hold"}

TTL_5M, TTL_1H = 300, 3600
DEFAULT_TTL = TTL_1H                       # a subscription's default, used only when nothing recorded
MARGIN_AUTO_MIN = {TTL_5M: 5, TTL_1H: 10}
MIN_AFTER_IDLE = 150                       # never fire sooner than this after the last reply
LOCK_STALE = 900
RUN_BLOCK_S = 180                          # macOS: how long a running fire holds the session's prompts
CLAIM_GRACE_S = 15                         # a claim with no pid yet counts as running this long
RECORD_WAIT = 2.0                          # a hook waits this long for a record (the prompt hook has 5 s)
FIRE_WAIT = 30.0                           # a fire is nobody's hook: it can wait out a slow arm
HELD_REASON = ("gt: a gt-expiry cut is running for this session; it resumes shortly. "
               "Send your prompt again in a minute.")
WRITE_MULT = {TTL_5M: 1.25, TTL_1H: 2.0}   # cache write price / input price, by TTL
READ_MULT = 0.1
EFFORTS = ("low", "medium", "high", "xhigh", "max")
LABEL_PREFIX = "io.goldenthread.gt-expiry-"
SHARED_LABEL = "io.goldenthread.gt-expiry"   # macOS: the one job every session shares
INSTALL_LOCK = "shared-job.install"          # record_lock's name for installing that job
KEEP_DAYS = 7
CUT_COMMANDS = ("/compact", "/clear", "/gt:gt-minimize", "/gt-minimize")
# The in-session half (hooks/guard_mod.js; gt supports Claude Code 2.1.292+) and how the two pair up (0.21.2).
MOD_LINK_WINDOW = 30                       # a turn marker this close to the last activity is the turn
MOD_EARLY = 120                            # the mod acts this long before the background job would
MOD_DONE_FRESH = 900                       # a claim or result the mod wrote this recently stands
MAIN_WINDOW = 50                           # replies looked at to find the session's main model
LOG_MAX_BYTES = 256 * 1024                 # guard.log is cut to its newest half past this
COLD_FIT = 0.8                             # a cold compaction needs the context under this share of the window
COLD_BACKGROUND_MAX_USD = 0.25             # the late job pays a cold compaction only up to this estimate
PICKUP_TTL = 6 * 3600                      # a handoff offered for /clear stays on offer this long
PICKUP_MAX_CHARS = 40000                   # what SessionStart injects; the full text stays on disk
AUTONOMOUS_RULES = ("Autonomous until %s: carry the goal through without stopping to ask between steps; fix failures "
                    "and move to the next step; when context fills, clear it with gt minimize and carry on from your "
                    "own handoff; stop to ask only for a step that cannot be undone (a merge into main, an install "
                    "over the running version, deleting things, anything that leaves this machine); when done or "
                    "truly blocked, write one short summary of where it stands and what needs a decision.")
COMPACT_INSTRUCTIONS = ("Summarise in at most 6,000 tokens. Keep: the task in progress and its next step, "
                        "decisions made and why, file paths and names touched, commands and settings that "
                        "worked, open items and questions, and where the handoff is saved. "
                        "Drop: tool output already acted on, repeated file dumps, dead ends.")


# ---- clock, paths -----------------------------------------------------------------------------

def clock():
    """GT_EXPIRY_GUARD_NOW (tests) or the wall clock."""
    v = os.environ.get("GT_EXPIRY_GUARD_NOW")
    try:
        return float(v) if v else time.time()
    except ValueError:
        return time.time()


def home():
    return os.path.expanduser("~")


def base_dir():
    return os.path.join(home(), ".claude", "golden-thread", "expiry-guard")


def state_path(sid):
    return os.path.join(base_dir(), "%s.json" % safe_id(sid))


def log_path():
    return os.path.join(base_dir(), "guard.log")


def mod_dir():
    return os.path.join(base_dir(), "mod")


def handoff_path(sid):
    return os.path.join(base_dir(), "handoff-%s.md" % safe_id(sid))


def pickup_path(pid, start):
    key = hashlib.sha256(("%s|%s" % (pid, start)).encode("utf-8")).hexdigest()[:16]
    return os.path.join(base_dir(), "pickup-%s.json" % key)


def private_dirs():
    """The guard's folders owner-only, like Claude Code's own projects folder: a handoff and the
    mod's files hold what the transcript held, and a mod cannot set a file's mode itself."""
    for d in (base_dir(), mod_dir()):
        try:
            os.makedirs(d, exist_ok=True)
            os.chmod(d, 0o700)
        except OSError:
            pass


def write_private(path, text):
    """atomic_write, then owner-only: a handoff holds what the transcript held."""
    private_dirs()
    atomic_write(path, text)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def safe_id(sid):
    return re.sub(r"[^A-Za-z0-9._-]", "_", str(sid))[:80]


def short(sid):
    return str(sid)[:8]


def label_for(sid):
    return LABEL_PREFIX + safe_id(sid)[:12]


def atomic_write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = "%s.%d.tmp" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    os.replace(tmp, path)


def read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def log(event, sid="", **kw):
    """One JSON line per automatic action. Ids are shortened; no prompt text, no file content."""
    try:
        row = dict({"ts": datetime.datetime.fromtimestamp(clock(), datetime.timezone.utc)
                    .strftime("%Y-%m-%dT%H:%M:%SZ"), "event": event, "session": short(sid)}, **kw)
        os.makedirs(base_dir(), exist_ok=True)
        _trim_log()
        with open(log_path(), "a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(row, sort_keys=True) + "\n")
    except OSError:
        pass


def _trim_log():
    """Keep guard.log small: past LOG_MAX_BYTES, drop the oldest half (whole lines)."""
    try:
        if os.path.getsize(log_path()) <= LOG_MAX_BYTES:
            return
        with open(log_path(), "rb") as fh:
            fh.seek(-LOG_MAX_BYTES // 2, os.SEEK_END)
            tail = fh.read().split(b"\n", 1)[-1]
        atomic_write(log_path(), tail.decode("utf-8", "replace"))
    except OSError:
        pass


def _last_log_for(sid, tail_bytes=16384):
    """-> the newest guard.log row for this session in the file's tail, or None."""
    try:
        with open(log_path(), "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - tail_bytes))
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("session") == short(sid):
            return row
    return None


# ---- settings ---------------------------------------------------------------------------------

def settings():
    """-> the nine settings, from vault-config.json (read directly: it is a hook). Anything
    unreadable or invalid falls back to the registered default."""
    cfg = read_json(os.path.join(home(), ".claude", "vault-config.json")) or {}
    out = dict(DEFAULTS)
    for k, name in KEYS.items():
        v = cfg.get(name)
        if not isinstance(v, str):
            continue
        v = v.strip().lower()
        if k in CHOICES:
            if v in CHOICES[k]:
                out[k] = v
        elif k == "min_tokens":
            if v.isdigit() and int(v) >= 1:
                out[k] = int(v)
        elif k == "margin_min":
            if v == "auto" or (v.isdigit() and int(v) >= 0):
                out[k] = v
    return out


def ledger_on():
    cfg = read_json(os.path.join(home(), ".claude", "vault-config.json")) or {}
    return str(cfg.get("savings_ledger") or "on").strip().lower() != "off"


# ---- running things (every outside effect goes through one of these, so tests can stub it) ----

def sandboxed():
    return bool(os.environ.get("GT_TEST_SANDBOX"))


class _Refused:
    returncode, stdout = 126, ""

    def __init__(self, what):
        self.stderr = "refused: %s from a test/sandbox (GT_TEST_SANDBOX set)" % what


def run_cmd(args, cwd=None, env=None, timeout=600):
    """Run claude or a notifier. A sandbox/test never starts either."""
    if sandboxed():
        return _Refused(" ".join(str(a) for a in args[:2]))
    return subprocess.run([str(a) for a in args], capture_output=True, text=True, cwd=cwd, env=env,
                          timeout=timeout)


def _schedule_module():
    for p in (HERE, os.path.join(home(), ".claude", "golden-thread", "hooks")):
        if os.path.isfile(os.path.join(p, "gt_schedule.py")):
            if p not in sys.path:
                sys.path.insert(0, p)
            try:
                import gt_schedule
                return gt_schedule
            except Exception:                                   # noqa: BLE001
                return None
    return None


def sched_run(args, timeout=60, input=None, **_kw):
    """The scheduler runner. gt_schedule's refuses every state-changing scheduler verb under
    GT_TEST_SANDBOX; mine says the same for the verbs it adds (systemd-run, at, atrm)."""
    if sandboxed():
        return _Refused(" ".join(str(a) for a in args[:3]))
    gs = _schedule_module()
    if gs is not None:
        return gs.run(args, timeout=timeout, input=input)
    try:
        return subprocess.run([str(a) for a in args], capture_output=True, text=True, timeout=timeout,
                              input=input)
    except (OSError, subprocess.SubprocessError) as exc:
        return _Refused(str(exc))


def have(tool):
    return shutil.which(tool) is not None


def platform_kind():
    forced = os.environ.get("GT_EXPIRY_GUARD_PLATFORM")
    if forced in ("macos", "linux", "windows"):
        return forced
    if os.name == "nt":
        return "windows"
    return "macos" if sys.platform == "darwin" else "linux"


def interpreter():
    gs = _schedule_module()
    try:
        return gs.interpreter() if gs else (sys.executable or "python3")
    except Exception:                                           # noqa: BLE001
        return sys.executable or "python3"


def find_claude():
    p = shutil.which("claude")
    if p:
        return p
    for c in (os.path.join(home(), ".local", "bin", "claude"), "/usr/local/bin/claude",
              "/opt/homebrew/bin/claude"):
        if os.path.isfile(c):
            return c
    return "claude"


def trusted_claude(rec):
    """rec["claude_bin"] when it may be run or put on PATH: an absolute path to a file named claude.
    A record is a file anything running as the user can write. Anything else reads as absent ("")."""
    p = str(rec.get("claude_bin") or "")
    name = os.path.basename(p)
    ok = name.lower() in ("claude", "claude.exe", "claude.cmd") if platform_kind() == "windows" \
        else name == "claude"
    return p if ok and os.path.isabs(p) else ""


def notify(title, body, **_kw):
    """A desktop notification, best effort. macOS osascript; Linux notify-send; Windows a balloon."""
    kind = platform_kind()
    try:
        if kind == "macos":
            script = 'display notification %s with title %s' % (_osa(body), _osa(title))
            run_cmd(["/usr/bin/osascript", "-e", script], timeout=15)
        elif kind == "linux":
            if have("notify-send"):
                run_cmd(["notify-send", title, body], timeout=15)
        else:
            ps = ("Add-Type -AssemblyName System.Windows.Forms; $n = New-Object "
                  "System.Windows.Forms.NotifyIcon; $n.Icon = [System.Drawing.SystemIcons]::Information; "
                  "$n.Visible = $true; $n.ShowBalloonTip(15000, '%s', '%s', 'Info'); Start-Sleep 16"
                  % (title.replace("'", "''"), body.replace("'", "''")))
            run_cmd(["powershell", "-NoProfile", "-Command", ps], timeout=30)
    except Exception:                                           # noqa: BLE001
        pass


def _osa(s):
    return '"%s"' % str(s).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def say(title, body, cfg):
    if cfg.get("notify") == "desktop":
        notify(title, body)


# ---- processes: is the session open? -----------------------------------------------------------

def _ps():
    """macOS by absolute path: a fire's PATH starts with a folder named in a record."""
    return "/bin/ps" if platform_kind() == "macos" else "ps"


def ps_table():
    """-> [{pid, ppid, cmd}] or None when the process table cannot be read (Windows, no ps)."""
    if os.name == "nt" or not shutil.which(_ps()):
        return None
    try:
        r = subprocess.run([_ps(), "-axo", "pid=,ppid=,command="], capture_output=True, text=True,
                           timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    out = []
    for line in r.stdout.splitlines():
        m = re.match(r"\s*(\d+)\s+(\d+)\s+(.*)$", line)
        if m:
            out.append({"pid": int(m.group(1)), "ppid": int(m.group(2)), "cmd": m.group(3)})
    return out


def pid_start(pid):
    """The start time string of a pid (identifies it across pid reuse), or None."""
    if os.name == "nt":
        return None
    try:
        r = subprocess.run([_ps(), "-o", "lstart=", "-p", str(int(pid))], capture_output=True,
                           text=True, timeout=10)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    s = r.stdout.strip()
    return s if r.returncode == 0 and s else None


def is_claude(cmd):
    toks = str(cmd).split()
    if not toks:
        return False
    exe = os.path.basename(toks[0]).lower()
    if exe in ("claude", "claude.exe"):
        return True
    return exe.startswith("node") and any("claude-code" in t for t in toks[1:3])


def claude_ancestor(table=None):
    """-> (pid, start, binary) of the Claude Code process above this hook, or (None, None, None)."""
    table = ps_table() if table is None else table
    if not table:
        return None, None, None
    by = {p["pid"]: p for p in table}
    pid, seen = os.getpid(), set()
    while pid in by and pid not in seen:
        seen.add(pid)
        p = by[pid]
        if is_claude(p["cmd"]):
            exe = p["cmd"].split()[0]
            return p["pid"], pid_start(p["pid"]), exe if os.path.isabs(exe) else None
        pid = p["ppid"]
    return None, None, None


def session_open(rec):
    """-> ("open" | "closed", why). Unknown counts as open: the safe side is a fork."""
    table = ps_table()
    if table is None:
        return "open", "process table unreadable"
    pid = rec.get("claude_pid")
    if pid:
        for p in table:
            if p["pid"] == pid and is_claude(p["cmd"]):
                start = rec.get("claude_start")
                if not start or pid_start(pid) == start:
                    return "open", "pid %s is alive" % pid
    sid = rec.get("session_id") or ""
    for p in table:
        if sid and sid in p["cmd"] and is_claude(p["cmd"]):
            return "open", "a claude command line names the session"
    return "closed", "no live claude process holds it"


# ---- session hold (0.22.1, usage_plan) ---------------------------------------------------------
# "No automatic cut for THIS session": <dir of ~/.claude/vault-config.json>/golden-thread/state/hold-cuts.json
# = {"session_id": id, "set_at": unix seconds} (plus, when known, the Claude Code process that set it). It holds
# only the session it names: /clear goes on in the same process under a NEW id, which is not held. Read here by
# the guard (arm, fire), by hooks/guard_mod.js (the same path) and by gt_auto_clear.py (its API and CLI wrap
# these functions). GT_HOLD_CUTS=1 starts a hold at the first prompt: the first hook that sees a session id with no
# marker writes one. A marker for another session is never removed by a hook (several sessions run at once);
# it is replaced from GT_HOLD_CUTS only when the Claude Code process recorded in it is gone (a new launch),
# never while that process lives (a /clear in it must stay unheld).
HOLD_ENV = "GT_HOLD_CUTS"


def hold_path(h=None):
    return os.path.join(h or home(), ".claude", "golden-thread", "state", "hold-cuts.json")


def hold_read(h=None):
    d = read_json(hold_path(h))
    return d if d and isinstance(d.get("session_id"), str) and d["session_id"] else None


def hold_active(sid, h=None):
    """True only when a marker names exactly this session: the owner's hold-cuts.json, or the pickup hold."""
    d = hold_read(h)
    if bool(sid) and d is not None and d["session_id"] == str(sid):
        return True
    return pickup_hold_active(sid, h)


# ---- the pickup hold (0.22.1) --------------------------------------------------------------------
# Owner, 2026-11-02: a session that has just been cleared and given its handoff takes no automatic cut until it has
# gone past reading it; its first prompt turns automatic cuts back on (expiry_guard.pickup_hold = first_prompt, the
# default; off = no hold). One marker per session, state/pickup-hold-<session>.json = {"session_id", "set_at"}: the
# owner's own hold (hold-cuts.json) names a single session and a hook never replaces it. guard_mod.js (heldHere)
# reads the same file. A marker older than PICKUP_HOLD_TTL is ignored and removed (a session nobody ever prompted).
PICKUP_HOLD_TTL = 6 * 3600


def pickup_hold_path(sid, h=None):
    return os.path.join(os.path.dirname(hold_path(h)), "pickup-hold-%s.json" % safe_id(sid))


def pickup_hold_set(sid, h=None):
    if not sid:
        return None
    rec = {"session_id": str(sid), "set_at": time.time()}
    atomic_write(pickup_hold_path(sid, h), json.dumps(rec) + "\n")
    return rec


def pickup_hold_release(sid, h=None):
    """The session's first prompt: automatic cuts are on again. -> True when a hold was removed."""
    if not sid:
        return False
    path = pickup_hold_path(sid, h)
    if not os.path.exists(path):
        return False
    _rm(path)
    log("pickup-hold-released", str(sid))
    return True


def pickup_hold_active(sid, h=None):
    if not sid:
        return False
    path = pickup_hold_path(sid, h)
    d = read_json(path)
    if not d or d.get("session_id") != str(sid):
        return False
    try:
        age = time.time() - float(d.get("set_at") or 0)
    except (TypeError, ValueError):
        age = PICKUP_HOLD_TTL + 1
    if age > PICKUP_HOLD_TTL:
        _rm(path)
        return False
    return True


def hold_set(sid, h=None, via="command"):
    pid, start, _ = claude_ancestor()
    rec = {"session_id": str(sid), "set_at": int(time.time()), "via": via}
    if pid:
        rec.update({"claude_pid": pid, "claude_start": start})
    atomic_write(hold_path(h), json.dumps(rec) + "\n")
    return rec


def hold_clear(h=None):
    _rm(hold_path(h))


def _hold_owner_gone(d):
    """True only when the process recorded in the marker is known to be gone; unknown is not gone."""
    pid = d.get("claude_pid")
    if not pid:
        return False
    table = ps_table()
    if table is None:
        return False
    for p in table:
        if p["pid"] == pid and is_claude(p["cmd"]):
            start = d.get("claude_start")
            if not start or pid_start(pid) == start:
                return False
    return True


def hold_adopt(sid, h=None):
    """GT_HOLD_CUTS=1: the first hook run that sees a session id holds it. Never raises."""
    try:
        if os.environ.get(HOLD_ENV, "").strip() != "1" or not sid or os.environ.get("GT_EXPIRY_GUARD_RUNNING"):
            return
        d = hold_read(h)
        if d is not None and (d["session_id"] == str(sid) or not _hold_owner_gone(d)):
            return
        hold_set(sid, h, via="env")
    except Exception:                                           # noqa: BLE001 -- a hook never fails over this
        pass


def hold_check(sid, h=None):
    """The hooks' question: adopt from GT_HOLD_CUTS when it applies, then is THIS session held?"""
    hold_adopt(sid, h)
    try:
        return hold_active(sid, h)
    except Exception:                                           # noqa: BLE001
        return False


# ---- the transcript ----------------------------------------------------------------------------

def _ts(raw):
    try:
        return datetime.datetime.fromisoformat(str(raw).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def _n(d, k):
    try:
        return max(0, int(d.get(k) or 0))
    except (TypeError, ValueError, AttributeError):
        return 0


def _main_model(recent, last):
    """The model most of the session runs on: the most frequent of `recent`, a tie going to the
    pricier one (the safe side for a cost estimate). `last` when nothing was recorded."""
    counts = collections.Counter(recent)
    if not counts:
        return last
    top = max(counts.values())
    return max((m for m, c in counts.items() if c == top), key=lambda m: (price_for(m), m == last))


def measure(path):
    """-> {context, model, main_model, effort, ttl, last_activity, sig, compacted_after, cost_state} or None.

    context = input + cache read + cache write of the LAST main-chain usage row. `model` is the last
    reply's; `main_model` is what the session mostly runs on (a one-off turn on a small model, such
    as a `model_intent fast` skill, must not price the next turn). ttl is read from
    the newest row that records which cache the write went to (1h or 5m). The signature covers
    message rows only -- Claude Code appends title/mode/last-prompt rows while idle, and those must
    not count as the session changing."""
    try:
        fh = open(path, encoding="utf-8", errors="replace")
    except (OSError, TypeError):
        return None
    last_a = None                                        # (ts, context, model, effort, uuid)
    recent = collections.deque(maxlen=MAIN_WINDOW)       # models of the newest main-chain replies
    ttl = None
    n_msg, last_msg, last_msg_ts, compact_ts, cost = 0, "", None, None, None
    with fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue                                   # a half-written last line
            if not isinstance(row, dict):
                continue
            t = row.get("type")
            ts = _ts(row.get("timestamp"))
            if t == "cost-state":
                cost = row
                continue
            if t == "system" and (row.get("subtype") == "compact_boundary" or row.get("compactMetadata")):
                compact_ts = ts
                continue
            if t in ("user", "assistant") and not row.get("isSidechain"):
                if not row.get("isCompactSummary"):
                    n_msg += 1
                    last_msg = str(row.get("uuid") or "")
                    last_msg_ts = ts or last_msg_ts
            if t != "assistant" or row.get("isSidechain"):
                continue
            msg = row.get("message") if isinstance(row.get("message"), dict) else {}
            usage = msg.get("usage") if isinstance(msg.get("usage"), dict) else None
            model = str(msg.get("model") or "")
            if not usage or model.startswith("<"):
                continue
            ctx = _n(usage, "input_tokens") + _n(usage, "cache_read_input_tokens") \
                + _n(usage, "cache_creation_input_tokens")
            cc = usage.get("cache_creation") if isinstance(usage.get("cache_creation"), dict) else {}
            if _n(cc, "ephemeral_1h_input_tokens"):
                ttl = TTL_1H
            elif _n(cc, "ephemeral_5m_input_tokens"):
                ttl = TTL_5M
            last_a = (ts, ctx, model, str(row.get("effort") or ""), str(row.get("uuid") or ""))
            recent.append(model)
    if last_a is None:
        return None
    if ttl is None:
        v = (os.environ.get("CLAUDE_CODE_PROMPT_CACHE_TTL") or "").strip().lower()
        ttl = TTL_5M if v in ("5m", "300", "5") else DEFAULT_TTL
    ts, ctx, model, effort, uuid = last_a
    last = ts
    if last is None:
        try:
            last = os.path.getmtime(path)
        except OSError:
            last = None
    compacted = bool(compact_ts and (ts is None or compact_ts >= ts))
    if compacted:
        ctx, last = 0, max(compact_ts, last or 0)
    return {"context": ctx, "model": model, "main_model": _main_model(recent, model), "effort": effort,
            "ttl": ttl, "last_activity": last,
            "compacted_after": compacted,
            "sig": "%d:%s:%s" % (n_msg, last_msg, int(last_msg_ts or 0)), "cost_state": cost}


# ---- pricing, ledger ---------------------------------------------------------------------------

def _price_dirs():
    dirs = [HERE, os.path.join(home(), ".claude", "golden-thread", "hooks")]
    cache = os.path.join(home(), ".claude", "plugins", "cache", "golden-thread-plugin", "gt")
    try:
        dirs += [os.path.join(cache, v, "scripts") for v in sorted(os.listdir(cache), reverse=True)]
    except OSError:
        pass
    return dirs


def _price_doc():
    for d in _price_dirs():
        doc = read_json(os.path.join(d, "gt_model_prices.json"))
        if doc and isinstance(doc.get("prices"), list):
            return doc
    return {}


def _prices():
    doc = _price_doc()
    try:
        return [(str(n), float(p)) for n, p in doc["prices"]], float(doc.get("default", 3.0))
    except (KeyError, TypeError, ValueError):
        return [("opus", 5.0), ("haiku", 1.0), ("sonnet", 3.0)], 3.0


def window_for(model):
    """-> (context window in tokens, verified) for a model id, from gt_model_prices.json `windows`
    (first substring match wins). An unknown model gets the conservative default, unverified."""
    doc, m = _price_doc(), (model or "").lower()
    for row in doc.get("windows") or []:
        try:
            if str(row[0]).lower() in m:
                return int(row[1]), bool(row[2]) if len(row) > 2 else False
        except (TypeError, ValueError, IndexError):
            continue
    try:
        return int(doc.get("default_window") or 200000), False
    except (TypeError, ValueError):
        return 200000, False


def fits_window(model, ctx):
    """Can a cold /compact of `ctx` tokens run on this model? The request carries the context plus
    the compaction prompt and its summary, so it must sit well inside the window."""
    return ctx <= window_for(model)[0] * COLD_FIT


def model_ladder(main_model, ctx):
    """-> the models a cold compaction tries, cheapest first, ending with the session's main model.
    Only models that are cheaper than the main one and whose window holds the context take a place:
    start small, move up a step on failure, and the main model is always the last resort."""
    doc, steps = _price_doc(), []
    for name in doc.get("ladder") or []:
        name = str(name)
        if name in steps or name == main_model:
            continue
        if price_for(name) < price_for(main_model) and fits_window(name, ctx):
            steps.append(name)
    steps.sort(key=price_for)
    return steps + [main_model]


def price_for(model):
    """USD per million input tokens, list price; an unknown model gets the table's default."""
    table, default = _prices()
    m = (model or "").lower()
    for needle, price in table:
        if needle in m:
            return price
    return default


def rebuild_usd(ctx, ttl, model):
    """What the cold rebuild of `ctx` tokens costs at list price (cache write at 1.25x / 2.0x)."""
    return ctx / 1e6 * price_for(model) * WRITE_MULT.get(ttl, 2.0)


def opaque(s):
    return hashlib.sha256(str(s).encode("utf-8", "replace")).hexdigest()[:8]


def record_event(rec, action, now, warm=True, extra=None):
    """Append an `expiry-guard` event to the usage ledger gt_savings reads. Estimated: a cut saves
    (cold rebuild - warm compaction); a warning, a notification or a backstop claims nothing."""
    if not ledger_on():
        return
    ctx, ttl = int(rec.get("context") or 0), int(rec.get("ttl") or DEFAULT_TTL)
    cold = ctx * WRITE_MULT.get(ttl, 2.0)
    cut = action in ("compact", "fork", "inplace") and warm
    ev = {"v": 1, "gt": GT_VERSION, "mechanism": "expiry-guard", "state": "estimated", "action": action,
          "key": "expiry-guard:%s:%d:%s" % (short(rec.get("session_id")), int(now), action),
          "session": short(rec.get("session_id")),
          "project": opaque(os.path.basename(os.path.dirname(rec.get("transcript_path") or ""))),
          "model": rec.get("model"), "main_model": rec.get("main_model") or rec.get("model"),
          "context": ctx, "ttl": ttl,
          "actual_eq": round(ctx * READ_MULT) if cut else round(cold), "counterfactual_eq": round(cold),
          "ts": datetime.datetime.fromtimestamp(now, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    ev.update(extra or {})
    try:
        d = os.path.join(home(), ".claude", "golden-thread", "usage")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "savings.jsonl"), "a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(ev, sort_keys=True, separators=(",", ":")) + "\n")
    except OSError:
        pass


# ---- scheduling --------------------------------------------------------------------------------

def fire_command(sid):
    return [interpreter(), os.path.abspath(__file__), "fire", sid]


def plist_path(sid):
    return os.path.join(home(), "Library", "LaunchAgents", label_for(sid) + ".plist")


def _uid_domain():
    return "gui/%d" % os.getuid() if hasattr(os, "getuid") else "gui/0"


def shared_plist_path():
    return os.path.join(home(), "Library", "LaunchAgents", SHARED_LABEL + ".plist")


def _shared_job_bytes():
    """The shared job's plist: the same bytes for every session on this machine."""
    script = os.path.join(home(), ".claude", "golden-thread", "hooks", "gt_expiry_guard.py")
    if not os.path.isfile(script):
        script = os.path.abspath(__file__)
    return plistlib.dumps({
        "Label": SHARED_LABEL, "ProgramArguments": [interpreter(), script, "tick"],
        "StartInterval": 60, "RunAtLoad": False,
        "AbandonProcessGroup": True,          # the fire a tick starts outlives it
        "StandardOutPath": os.path.join(base_dir(), "job.out"),
        "StandardErrorPath": os.path.join(base_dir(), "job.err"),
        "EnvironmentVariables": {"PATH": "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"}})


def ensure_job():
    """_install_job under one machine-wide lock: the plist, launchctl and the stamp change together."""
    with record_lock(INSTALL_LOCK) as held:
        if not held:
            return False, "another session is installing the job"
        return _install_job()


def _install_job():
    """macOS: the shared job is on disk and loaded from those bytes. -> (ok, why). A plist that already
    has them is never rewritten, and the plist is never removed here: other sessions rely on it.
    job.stamp is the hash of the bytes last loaded; a loaded label without it is loaded again."""
    path, data = shared_plist_path(), _shared_job_bytes()
    stamp, want = os.path.join(base_dir(), "job.stamp"), hashlib.sha256(data).hexdigest()
    target = "%s/%s" % (_uid_domain(), SHARED_LABEL)
    try:
        os.makedirs(base_dir(), exist_ok=True)
        try:
            with open(path, "rb") as fh:
                old = fh.read()
        except FileNotFoundError:
            old = None
        if old != data:
            atomic_write(path, data.decode("utf-8"))
    except OSError as exc:
        return False, "could not write the launchd job (%s)" % exc
    try:
        with open(stamp, encoding="utf-8") as fh:
            have_stamp = fh.read()
    except (OSError, ValueError):
        have_stamp = ""
    loaded = sched_run(["launchctl", "print", target]).returncode == 0
    if not (loaded and have_stamp == want):
        # Accepted: a reload boots the old definition out first, so when it then fails NOTHING is loaded
        # (armed sessions wait) until the next arm tries again.
        _rm(stamp)                      # nothing is known to be loaded until a bootstrap succeeds
        if loaded:
            sched_run(["launchctl", "bootout", target])
        load = ["launchctl", "bootstrap", _uid_domain(), path]
        r = sched_run(load)
        if r.returncode != 0 and loaded:
            time.sleep(0.5)             # a bootout can still be finishing
            r = sched_run(load)
        # A first load refused for a label that now IS loaded (launchd or an unlocked installer got there):
        # success, but with no stamp the next call loads these bytes again.
        if r.returncode != 0 and (loaded or sched_run(["launchctl", "print", target]).returncode != 0):
            return False, "launchctl refused it: %s" % _why(r)
        if r.returncode == 0:
            try:
                atomic_write(stamp, want)
            except OSError:
                pass                    # the next call loads it again
    return True, ""


def spawn_fire(rec):
    """Start `fire <session>` as its own process group and do not wait. -> its pid, or None: a
    sandbox/test starts nothing."""
    if sandboxed():
        return None
    env = dict(os.environ)
    bin_dir = os.path.dirname(trusted_claude(rec))
    if bin_dir:                         # an empty PATH entry would mean the current folder
        env["PATH"] = bin_dir + os.pathsep + env.get("PATH", "")
    os.makedirs(base_dir(), exist_ok=True)
    with open(os.path.join(base_dir(), "job.out"), "ab") as out, \
            open(os.path.join(base_dir(), "job.err"), "ab") as err:
        return subprocess.Popen(fire_command(rec["session_id"]) + ["--arm", _arm_id(rec)],
                                stdin=subprocess.DEVNULL, stdout=out, stderr=err, env=env,
                                start_new_session=True).pid


# ---- one start per arm, and what is running ----------------------------------------------------

MARK_RE = re.compile(r"^(.+)\.[0-9a-f]{16}\.run$")


def _arm_id(rec):
    """Names ONE arm of a session: a re-arm has another."""
    return hashlib.sha256(("%r|%s" % (rec.get("armed_at"), rec.get("sig"))).encode("utf-8")).hexdigest()[:16]


def run_path(rec):
    """The claim on one arm: {at} from tick, then {at, pid, pid_start} from the fire itself."""
    return os.path.join(base_dir(), "%s.%s.run" % (safe_id(rec["session_id"]), _arm_id(rec)))


def _markers(sid):
    try:
        names = os.listdir(base_dir())
    except OSError:
        return []
    return [os.path.join(base_dir(), n) for n in names
            if MARK_RE.match(n) and MARK_RE.match(n).group(1) == safe_id(sid)]


def fire_start(pid):
    """pid_start in a fixed locale and zone: tick (launchd) records it, a hook (a terminal) compares it."""
    saved = {k: os.environ.get(k) for k in ("LC_ALL", "TZ")}
    os.environ.update(LC_ALL="C", TZ="UTC")
    try:
        return pid_start(pid)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _live_claim(path, now):
    """The claim's time while its fire runs: under RUN_BLOCK_S old, and its pid is alive with the
    recorded start time; with no pid written yet, under CLAIM_GRACE_S old. Else None."""
    m = read_json(path) or {}
    at, pid, start = m.get("at"), m.get("pid"), m.get("pid_start")
    if not isinstance(at, (int, float)) or not 0 <= now - at < RUN_BLOCK_S:    # a future claim holds nothing
        return None
    if pid is None:
        return at if now - at < CLAIM_GRACE_S else None
    return at if isinstance(pid, int) and start and fire_start(pid) == start else None


def running(session_id, now=None):
    """-> when the running fire of this session was claimed (epoch), or None. Never raises."""
    try:
        now = clock() if now is None else now
        found = [_live_claim(p, now) for p in _markers(session_id)] if session_id else []
        return max([at for at in found if at is not None], default=None)
    except Exception:                                           # noqa: BLE001
        return None


def held_prompt(payload, now=None):
    """The prompt hook's block while this session's fire runs, else None. The fire's own headless run
    is never held. Fails open."""
    try:
        sid = str((payload or {}).get("session_id") or "")
        if not os.environ.get("GT_EXPIRY_GUARD_RUNNING") and running(sid, now) is not None:
            return {"decision": "block", "reason": HELD_REASON}
    except Exception:                                           # noqa: BLE001
        pass
    return None


def _drop_markers(sid, now):
    """Forget the session's earlier claims, bar one whose fire still runs: it holds prompts."""
    for path in _markers(sid):
        if _live_claim(path, now) is None:
            _rm(path)


def _try_lock(fd):
    try:
        if fcntl:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        return True
    except OSError:
        return False


@contextlib.contextmanager
def record_lock(sid, wait=None):
    """Hold one session's record for a read-modify-write (NOT the fire lock). Yields False when it
    could not be had within `wait` seconds: the caller writes nothing. The lock is the kernel's, on
    <session>.rlock: a holder that dies, however it dies, frees it, so there is no stale lock to
    take over, and the file itself is never removed. Not re-entrant."""
    fd, held = None, False
    try:
        os.makedirs(base_dir(), exist_ok=True)
        fd = os.open(os.path.join(base_dir(), "%s.rlock" % safe_id(sid)), os.O_CREAT | os.O_RDWR | getattr(os, "O_BINARY", 0), 0o600)
        end = time.monotonic() + (RECORD_WAIT if wait is None else wait)
        held = _try_lock(fd)
        while not held and time.monotonic() < end:
            time.sleep(0.02)
            held = _try_lock(fd)
    except OSError:
        pass
    try:
        yield held
    finally:
        if fd is not None:
            os.close(fd)                # closing releases it


def _take_claim(sid, arm, now):
    """A started fire's first act, under the record lock: write this process into its arm's marker.
    -> the record to act on, or None when that arm is gone."""
    with record_lock(sid, FIRE_WAIT) as held:
        rec = load_state(sid) if held else None
        if not rec or rec.get("status") != "armed" or _arm_id(rec) != arm:
            return None
        at, me = (read_json(run_path(rec)) or {}).get("at", now), os.getpid()
        atomic_write(run_path(rec), json.dumps({"at": at, "pid": me, "pid_start": fire_start(me)}))
        return rec


def _log_broken(name, why):
    """One line per broken record, not one a minute: <name>.broken remembers the file it was logged for."""
    path = os.path.join(base_dir(), name)
    mark = path + ".broken"
    try:
        stamp = str(os.stat(path).st_mtime_ns)
        try:
            with open(mark, encoding="utf-8") as fh:
                if fh.read() == stamp:
                    return
        except FileNotFoundError:
            pass
        atomic_write(mark, stamp)
    except (OSError, ValueError):
        return
    log("tick-error", name[:-len(".json")], error=why)


def _claim(rec, now):
    """Take this arm's one start. False when it is taken already."""
    try:
        fd = os.open(run_path(rec), os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o600)
    except FileExistsError:
        return False
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
        json.dump({"at": now}, fh)
    return True


def tick(now=None):
    """The shared job: start `fire` once for every due arm. -> the session ids started. Never raises.
    The marker is taken BEFORE the start, so a fire that fails or crashes is not retried. The session
    record is only read: a cancel or a re-arm can never be overwritten from here."""
    given, now = now, clock() if now is None else now
    started = []
    try:
        names = sorted(os.listdir(base_dir()))
    except OSError:
        return started
    for n in names:
        if not n.endswith(".json"):
            continue
        try:
            rec = read_json(os.path.join(base_dir(), n))
            if rec is None:
                _log_broken(n, "unreadable record")
                continue
            if rec.get("status") != "armed" or (rec.get("job") or {}).get("kind") != "launchd-tick" \
                    or float(rec["fire_at"]) > now:
                continue
            sid = rec["session_id"]
            if n != safe_id(sid) + ".json":     # a copy of another session's record
                _log_broken(n, "record names another session")
                continue
            if _locked(sid):                    # a fire would answer "busy" and the one start be lost
                continue
            with record_lock(sid) as held:      # a prompt or a re-arm comes first, or sees the claim
                cur = load_state(sid) if held else None
                if not cur or cur.get("status") != "armed" or _arm_id(cur) != _arm_id(rec) \
                        or not _claim(rec, clock() if given is None else given):   # the time of THIS claim
                    continue
            spawn_fire(rec)
            started.append(sid)
        except Exception as exc:                                # noqa: BLE001 -- the rest still start
            _log_broken(n, type(exc).__name__)
    return started


def schedule_once(rec, fire_at):
    """Register a one-shot job for `fire_at`. -> (ok, why). Records scheduler handles in rec."""
    sid, kind = rec["session_id"], platform_kind()
    cmd = fire_command(sid)
    lt = time.localtime(fire_at)
    if kind == "macos":
        ok, why = ensure_job()
        if ok:
            rec["job"] = {"kind": "launchd-tick", "label": SHARED_LABEL}
        return ok, why
    if kind == "windows":
        name = label_for(sid)
        tr = " ".join('"%s"' % c for c in cmd)
        r = sched_run(["schtasks", "/Create", "/TN", name, "/SC", "ONCE",
                       "/ST", time.strftime("%H:%M", lt), "/SD", time.strftime("%m/%d/%Y", lt),
                       "/TR", tr, "/F"])
        if r.returncode != 0:
            return False, "schtasks refused it: %s" % _why(r)
        rec["job"] = {"kind": "schtasks", "label": name}
        return True, ""
    delay = max(1, int(fire_at - clock()))
    if have("systemd-run") and have("systemctl"):
        unit = "gt-expiry-" + safe_id(sid)[:12]
        r = sched_run(["systemd-run", "--user", "--unit", unit, "--on-active=%ds" % delay,
                       "--timer-property=AccuracySec=1s", "--"] + cmd)
        if r.returncode == 0:
            rec["job"] = {"kind": "systemd", "unit": unit}
            return True, ""
        why = "systemd-run refused it: %s" % _why(r)
    else:
        why = "no systemd-run"
    if have("at"):
        stamp = time.strftime("%Y%m%d%H%M", lt)
        # `at` reads the job from stdin and answers "job N at ..." on stderr
        r = sched_run(["at", "-t", stamp], input=" ".join(shlex.quote(c) for c in cmd) + "\n")
        m = re.search(r"job\s+(\d+)", (r.stderr or "") + (r.stdout or ""))
        if r.returncode == 0 and m:
            rec["job"] = {"kind": "at"}
            rec["at_job"] = m.group(1)
            return True, ""
        why += "; at refused it: %s" % _why(r)
    return False, why


def unschedule(rec):
    """Remove a session's one-shot job. Never raises. The plist goes first: a launchd job that
    boots itself out ends its own process; if the bootout fails and the label is still loaded, the
    plist is put back. "launchd-tick" has nothing to remove: the job is shared."""
    job = rec.get("job") or {}
    sid, kind = rec.get("session_id") or "", job.get("kind")
    try:
        if kind == "launchd":
            path = job.get("plist") or plist_path(sid)
            target = "%s/%s" % (_uid_domain(), job.get("label") or label_for(sid))
            try:
                with open(path, "rb") as fh:
                    saved = fh.read()
            except OSError:
                saved = None
            _rm(path)
            if sched_run(["launchctl", "bootout", target]).returncode != 0 and saved is not None \
                    and sched_run(["launchctl", "print", target]).returncode == 0:
                with open(path, "wb") as fh:
                    fh.write(saved)
        elif kind == "schtasks":
            sched_run(["schtasks", "/Delete", "/TN", job.get("label") or label_for(sid), "/F"])
        elif kind == "systemd":
            for suffix in (".timer", ".service"):
                sched_run(["systemctl", "--user", "stop", job["unit"] + suffix])
        elif kind == "at" and rec.get("at_job"):
            sched_run(["atrm", str(rec["at_job"])])
    except Exception:                                           # noqa: BLE001
        pass


def _rm(path):
    try:
        os.remove(path)
    except OSError:
        pass


def _why(r):
    return ((getattr(r, "stderr", "") or "").strip() or (getattr(r, "stdout", "") or "").strip()
            or "exit %s" % getattr(r, "returncode", "?"))[:200]


# ---- state records -----------------------------------------------------------------------------

def load_state(sid):
    return read_json(state_path(sid))


def save_state(rec):
    atomic_write(state_path(rec["session_id"]), json.dumps(rec, indent=1, sort_keys=True))


def _finished_long_ago(rec, now):
    return bool(rec) and rec.get("status") != "armed" and now - float(rec.get("armed_at") or 0) > KEEP_DAYS * 86400


def prune(now):
    """Forget finished records older than a week and unload jobs nothing is armed for."""
    try:
        names = os.listdir(base_dir())
    except OSError:
        return
    for n in names:
        if not n.endswith(".json"):
            continue
        path = os.path.join(base_dir(), n)
        if not _finished_long_ago(read_json(path), now):
            continue
        with record_lock(n[:-5], 0) as held:
            rec = read_json(path) if held else None
            if _finished_long_ago(rec, now):
                _rm(path)
                _rm(os.path.join(base_dir(), n[:-5] + ".blocked"))
                _rm(handoff_path(rec.get("session_id") or n[:-5]))
    # A marker, or the note of a broken record, whose record is gone.
    for n in os.listdir(base_dir()):
        m = MARK_RE.match(n)
        owner = m.group(1) + ".json" if m else n[:-len(".broken")] if n.endswith(".json.broken") else None
        if owner and not os.path.exists(os.path.join(base_dir(), owner)):
            _rm(os.path.join(base_dir(), n))
    # The mod's pairing files after a day, a pickup after PICKUP_TTL: by the time written inside
    # each file (the guard's clock), else by the file's age on the wall clock.
    for d, prefix, keep in ((mod_dir(), "", 86400), (base_dir(), "pickup-", PICKUP_TTL)):
        try:
            names = [n for n in os.listdir(d) if n.startswith(prefix) and n.endswith(".json")]
        except OSError:
            continue
        for n in names:
            f = os.path.join(d, n)
            j = read_json(f) or {}
            try:
                age = now - float(j.get("written_at") or j.get("at"))
            except (TypeError, ValueError):
                try:
                    age = time.time() - os.path.getmtime(f)
                except OSError:
                    continue
            if age > keep:
                _rm(f)


# ---- arm ---------------------------------------------------------------------------------------

def margin_seconds(cfg, ttl):
    m = cfg.get("margin_min")
    mins = MARGIN_AUTO_MIN.get(ttl, 10) if m == "auto" else int(m)
    # A margin as long as a 5 minute TTL would fire at the last reply, before the idle hook has even
    # run. Cap it so the job fires at least MIN_AFTER_IDLE seconds after the last reply.
    return max(0, min(mins * 60, ttl - MIN_AFTER_IDLE))


# Outcomes that are not worth a log line: the guard's own run, and the second arm of one idle period.
QUIET_WHY = ("the guard's own run", "already armed for this idle period")


def trigger_of(p):
    """-> "idle" for the idle_prompt notification, "stop" for the Stop hook (or a payload that says
    neither: the Stop route is the general one), "other" for any other notification type."""
    nt = p.get("notification_type")
    if nt == "idle_prompt":
        return "idle"
    if nt:
        return "other"
    return "stop"


BUSY_KEEP_S = 86400                         # bg-<session>.json older than this is removed


def mark_busy(p, now):
    """The Stop hook's word on background work, for guard_mod.js's auto_compact (0.21.4).

    Claude Code's Stop payload carries `background_tasks`: the in-flight background work of THIS
    session (running/pending agents, shells, monitors), an empty list when there is none. It is the
    one verifiable source -- the mod's own guesses at task fields were never seen live -- so the
    mod cuts only on a marker written this turn that says known: true, running: 0. A payload with
    no such field (a Claude Code that does not send it) writes known: false, which the mod treats
    as "cannot tell" and never cuts on. One file per session id, never per folder: several sessions
    run in one folder. Runs whatever expiry_guard is set to; never raises."""
    if trigger_of(p) != "stop" or p.get("notification_type"):
        return None
    sid = str(p.get("session_id") or "")
    if not sid:
        return None
    tasks = p.get("background_tasks")
    known = isinstance(tasks, list)
    running = [t for t in tasks if isinstance(t, dict)] if known else []
    rec = {"v": 1, "session": sid, "cwd": p.get("cwd") or "", "at": now, "known": known,
           "running": len(running) if known else None,
           "kinds": sorted({str(t.get("type") or "?")[:20] for t in running})[:6],
           # AU1: what a /clear would cut off. Shells and monitors outlive a clear; agents and other types may not.
           "own": sum(1 for t in running if str(t.get("type")) not in ("shell", "monitor")) if known else None}
    try:
        private_dirs()
        atomic_write(os.path.join(mod_dir(), "bg-%s.json" % safe_id(sid)), json.dumps(rec))
        for n in os.listdir(mod_dir()):
            if n.startswith("bg-") and n.endswith(".json"):
                f = os.path.join(mod_dir(), n)
                try:
                    if now - os.path.getmtime(f) > BUSY_KEEP_S:
                        os.unlink(f)
                except OSError:
                    pass
    except OSError:
        return None
    return rec


def arm(payload, now=None):
    """The Stop and idle_prompt hooks. -> {armed, why, ...}. Never raises. Every outcome that did
    not arm is one `arm-skipped` line in guard.log (the reason and which hook), bar the two quiet
    ones, so a session that never armed can be explained afterwards. Stop also writes the busy
    marker first (mark_busy), whatever the guard's mode."""
    now = clock() if now is None else now
    p = payload or {}
    if not os.environ.get("GT_EXPIRY_GUARD_RUNNING"):
        try:
            mark_busy(p, now)
        except Exception:                                       # noqa: BLE001
            pass
    try:
        r = _arm(p, now)
    except Exception as exc:                                    # noqa: BLE001
        log("arm-error", p.get("session_id", ""), error=type(exc).__name__)
        return {"armed": False, "why": "error: %s" % type(exc).__name__}
    if not r.get("armed") and r.get("why") not in QUIET_WHY and not str(r.get("why", "")).startswith(
            "could not schedule"):                              # schedule-failed already says why
        _log_skip(p, r)
    return r


def _log_skip(p, r):
    sid, why, trig = str(p.get("session_id") or ""), r.get("why", ""), trigger_of(p)
    prev = _last_log_for(sid) if sid else None
    if prev and prev.get("event") == "arm-skipped" and prev.get("why") == why:
        return                              # the same decline again (every small-session turn): once
    extra = {k: r[k] for k in ("context", "min_tokens") if k in r}
    log("arm-skipped", sid, why=why, trigger=trig, **extra)


def _arm(p, now):
    if os.environ.get("GT_EXPIRY_GUARD_RUNNING"):
        return {"armed": False, "why": "the guard's own run"}
    nt = p.get("notification_type")
    if nt and nt != "idle_prompt":
        return {"armed": False, "why": "not an idle_prompt"}
    sid, path = str(p.get("session_id") or ""), p.get("transcript_path")
    cfg = settings()
    if cfg["mode"] == "off":
        return {"armed": False, "why": "off"}
    if not sid or not path:
        return {"armed": False, "why": "no session or transcript"}
    if cfg["mode"] != "warn-only" and hold_check(sid):
        return {"armed": False, "why": "held: no automatic cut this session"}
    m = measure(path)
    if not m or m["last_activity"] is None:
        return {"armed": False, "why": "no transcript"}
    if m["compacted_after"]:
        return {"armed": False, "why": "compacted-after", "context": m["context"]}
    if m["context"] < cfg["min_tokens"]:
        return {"armed": False, "why": "below-threshold", "context": m["context"],
                "min_tokens": cfg["min_tokens"]}
    with record_lock(sid) as held:             # from reading the old record to writing the new one
        if not held:
            return {"armed": False, "why": "the session record is busy"}
        r = _arm_record(p, now, cfg, m, sid, path)
    if r["armed"]:
        prune(now)                             # outside: it takes other records' locks
    return r


def _arm_record(p, now, cfg, m, sid, path):
    """The caller holds the session's record lock."""
    last, ttl = m["last_activity"], m["ttl"]
    old = load_state(sid)
    if old and old.get("status") == "armed" and old.get("sig") == m["sig"]:
        # The other hook armed this idle period already. What it may have missed is the pairing with
        # the in-session mod: at Stop the mod's turn marker may not be written yet, so the first
        # arm cannot pair; this one (about 60 s later, when the marker exists) can.
        if not old.get("mod_turn") and not os.path.exists(run_path(old)) and cfg["mode"] == "auto" and cfg["open"] in ("compact", "ask", "clear") \
                and old.get("claude_pid") and link_mod(old, cfg, m, now):
            save_state(old)
            log("mod-linked", sid, mod=short(old["mod_turn"]), late=True)
        return {"armed": False, "why": "already armed for this idle period"}
    if old and old.get("status") == "armed":
        unschedule(old)                                          # the session moved on since
    if now >= last + ttl:
        return {"armed": False, "why": "the cache has already lapsed"}
    fire_at = max(last + ttl - margin_seconds(cfg, ttl), now + 20)
    if fire_at >= last + ttl:
        return {"armed": False, "why": "too late to cut"}
    pid, start, binary = claude_ancestor()
    rec = {"session_id": sid, "transcript_path": path, "cwd": p.get("cwd") or "", "model": m["model"],
           "main_model": m["main_model"], "effort": m["effort"], "ttl": ttl, "context": m["context"], "sig": m["sig"],
           "last_activity": last, "armed_at": now, "fire_at": fire_at, "status": "armed",
           "claude_pid": pid, "claude_start": start,
           "claude_bin": binary or find_claude(),
           "ttl_env": os.environ.get("CLAUDE_CODE_PROMPT_CACHE_TTL") or ""}
    ok, why = schedule_once(rec, fire_at)
    if not ok:
        log("schedule-failed", sid, why=why)
        return {"armed": False, "why": "could not schedule: " + why}
    if cfg["mode"] == "auto" and cfg["open"] in ("compact", "ask", "clear") and pid:
        link_mod(rec, cfg, m, now)
        if not rec.get("mod_turn") and trigger_of(p) == "stop" and _id_mods_running():
            _await_own_marker(rec, cfg, m, now)
    save_state(rec)
    _drop_markers(sid, now)     # the new arm is not due yet: these are all earlier ones
    log("armed", sid, fire_at=int(fire_at), context=m["context"], ttl=ttl, mode=cfg["mode"],
        trigger=trigger_of(p), mod=short(rec.get("mod_turn") or ""))
    return {"armed": True, "fire_at": fire_at, "why": ""}


STOP_LINK_WAIT = 3.0                        # seconds the Stop arm waits for the mod's turn marker


def _id_mods_running():
    """True when some turn marker carries a session id: mods that can be paired exactly run here."""
    try:
        names = [n for n in os.listdir(mod_dir()) if n.startswith("turn-") and n.endswith(".json")]
    except OSError:
        return False
    return any((read_json(os.path.join(mod_dir(), n)) or {}).get("session") for n in names[-50:])


def _await_own_marker(rec, cfg, m, now):
    """The Stop hook runs about a second before the mod's turn.complete writes its marker
    (seen live 2026-10-13: armed 17:25:13, marker 17:25:14). Wait briefly and pair, so pairing
    never depends on Claude Code's one-shot idle notification."""
    import time
    end = time.monotonic() + STOP_LINK_WAIT
    while not rec.get("mod_turn") and time.monotonic() < end:
        time.sleep(0.25)
        link_mod(rec, cfg, m, now)


def _same_dir(a, b):
    try:
        return bool(a) and bool(b) and os.path.realpath(a) == os.path.realpath(b)
    except (OSError, ValueError):
        return False


def link_mod(rec, cfg, m, now):
    """Pair this idle period with the in-session mod's turn marker and write it a plan (0.21.2).

    Claude Code 2.1.296 gives a mod its session id, and its marker carries it: then only a marker
    with THIS session's id pairs (the newest one within MOD_LINK_WINDOW of the last activity).
    A marker without an id (an older Claude Code) pairs the old way, by folder and time, and only
    when no marker in the window carries an id: that rule once paired a session with another
    session's turn in the same folder (2026-10-13), so it is the fallback, never the first try.
    Exactly one candidate, or nothing is linked and the background job acts alone."""
    try:
        names = os.listdir(mod_dir())
    except OSError:
        return None
    private_dirs()
    hits, own, with_id = [], [], 0
    for n in names:
        if not (n.startswith("turn-") and n.endswith(".json")):
            continue
        t = read_json(os.path.join(mod_dir(), n))
        if not t or not t.get("turn"):
            continue
        try:
            at = float(t.get("at") or 0)
        except (TypeError, ValueError):
            continue
        if t.get("session"):
            if str(t["session"]) == rec["session_id"]:
                own.append((at, str(t["turn"])))
            if abs(at - m["last_activity"]) <= MOD_LINK_WINDOW:
                with_id += 1
            continue
        if abs(at - m["last_activity"]) <= MOD_LINK_WINDOW and _same_dir(t.get("cwd"), rec.get("cwd")):
            hits.append(str(t["turn"]))
    if own:
        at, turn = max(own)
        hits = [turn] if abs(at - m["last_activity"]) <= MOD_LINK_WINDOW else []
    elif with_id:
        hits = []                                # id-carrying mods are running: never guess by folder
    if len(hits) != 1:
        if hits:
            log("mod-ambiguous", rec["session_id"], candidates=len(hits))
        return None
    turn = hits[0]
    expires = m["last_activity"] + rec["ttl"]
    plan = {"turn": turn, "action": "compact" if cfg["open"] == "clear" else cfg["open"], "written_at": now,
            "fire_at": max(now + 5, rec["fire_at"] - MOD_EARLY), "expires_at": expires,
            "context": m["context"], "name": _name(rec), "handoff": handoff_path(rec["session_id"]),
            "instructions": COMPACT_INSTRUCTIONS}
    if cfg["open"] == "clear":
        # open_sessions clear (0.22.0): the mod captures a handoff, arms the pickup named here just before it runs
        # /clear, and the SessionStart that /clear causes loads the handoff (take_pickup). A clear is never plain:
        # strict means no handoff, no clear.
        plan.update(kind="clear", handoffMode="facts", strict=True)
        pid, start, _ = claude_ancestor()
        if pid and cfg["pickup"] != "off":
            plan["pickup_file"] = pickup_path(pid, start)
    atomic_write(os.path.join(mod_dir(), "plan-%s.json" % safe_id(turn)), json.dumps(plan))
    rec["mod_turn"] = turn
    return turn


def mod_result(rec):
    """-> the mod's done record for this idle period, if it wrote one after arming, else None."""
    turn = rec.get("mod_turn")
    if not turn:
        return None
    d = read_json(os.path.join(mod_dir(), "done-%s.json" % safe_id(turn)))
    try:
        if d and float(d.get("at") or 0) >= float(rec.get("armed_at") or 0):
            return d
    except (TypeError, ValueError):
        pass
    return None


def withdraw_plan(rec):
    if rec and rec.get("mod_turn"):
        _rm(os.path.join(mod_dir(), "plan-%s.json" % safe_id(rec["mod_turn"])))


# ---- fire --------------------------------------------------------------------------------------

def _cost_baseline(m, model):
    cs = (m or {}).get("cost_state") or {}
    use = (cs.get("modelUsage") or {}).get(model) or {}
    return {"read": _n(use, "cacheReadInputTokens"), "write": _n(use, "cacheCreationInputTokens"),
            "cost": cs.get("totalCostUSD") if isinstance(cs.get("totalCostUSD"), (int, float)) else None,
            "known": bool(use)}


def _parse_result(out):
    for text in (out, (out or "").strip().splitlines()[-1] if (out or "").strip() else ""):
        try:
            d = json.loads(text)
            if isinstance(d, dict):
                return d
        except ValueError:
            continue
    return None


def headless_compact(rec, m, fork, model=None):
    """Run `claude -p --resume <id> [--fork-session] "/compact ..."` in the session's cwd.
    -> dict(ok, session_id, cache_read, warm, cost_usd, why).

    The model is `rec["model"]` unless a cold ladder step names another. Why the WARM compaction
    uses rec["model"], the LAST reply's model, and not the main model that prices the next turn:
    a prompt cache belongs to one model, and the last reply is what warmed it. Compacting on that
    model reads the context at 0.1x; any other model would miss the cache and pay a full write.
    Effort is passed only on the session's own model (a ladder step may not support it)."""
    model = model or rec["model"]
    binary = trusted_claude(rec)
    args = [binary or find_claude(), "-p", "--model", model,
            "--output-format", "json", "--settings", '{"disableAllHooks": true}', "--resume",
            rec["session_id"]]
    if fork:
        args.append("--fork-session")
    if rec.get("effort") in EFFORTS and model == rec["model"]:
        args += ["--effort", rec["effort"]]
    args.append("/compact " + COMPACT_INSTRUCTIONS)
    env = dict(os.environ, GT_EXPIRY_GUARD_RUNNING="1")
    if rec.get("ttl_env"):
        env["CLAUDE_CODE_PROMPT_CACHE_TTL"] = rec["ttl_env"]
    if binary:
        env["PATH"] = os.path.dirname(binary) + os.pathsep + env.get("PATH", "")
    try:
        r = run_cmd(args, cwd=rec.get("cwd") or None, env=env, timeout=900)
    except Exception as exc:                                    # noqa: BLE001
        return {"ok": False, "why": "could not start claude (%s)" % type(exc).__name__}
    doc = _parse_result(r.stdout)
    if r.returncode != 0 or not doc or doc.get("is_error") or doc.get("local_command") != "compact":
        return {"ok": False, "why": "claude did not run /compact headless: %s"
                % (_why(r) if r.returncode != 0 else "unexpected result")}
    new = str(doc.get("session_id") or "")
    if fork and (not new or new == rec["session_id"]):
        return {"ok": False, "why": "the fork did not get a new session id"}
    after = (doc.get("modelUsage") or {}).get(model) or {}
    base = _cost_baseline(m, model)
    out = {"ok": True, "session_id": new, "cache_read": None, "warm": None, "cost_usd": None, "why": ""}
    if base["known"] and after:
        # modelUsage is cumulative per session; a fork starts from its own total
        read, cost_before = _n(after, "cacheReadInputTokens"), base["cost"]
        out["cache_read"] = read - base["read"] if read >= base["read"] else read
        out["warm"] = out["cache_read"] > 0
        if isinstance(doc.get("total_cost_usd"), (int, float)) and cost_before is not None:
            out["cost_usd"] = round(doc["total_cost_usd"] - cost_before, 6) \
                if doc["total_cost_usd"] >= cost_before else doc["total_cost_usd"]
    return out


def cold_compact(rec, m, fork, steps):
    """Compact a session whose cache has lapsed, trying `steps` (model ids, cheapest first) and
    moving up one on a failure: an error, a context the model refused, or no summary written.
    -> the last headless_compact result plus `model` (the step that worked, or the last tried) and
    `tried` (every step run, in order)."""
    tried, res = [], {"ok": False, "why": "no model to try"}
    for model in steps:
        tried.append(model)
        res = headless_compact(rec, m, fork, model=model)
        if res.get("ok") and not _summary_written(rec, res, fork):
            res = {"ok": False, "why": "%s wrote no summary" % model}
        if res.get("ok"):
            break
        log("cold-step-failed", rec["session_id"], model=model, why=str(res.get("why"))[:120])
    return dict(res, model=tried[-1] if tried else "", tried=tried)


def _summary_written(rec, res, fork):
    """Did the compaction leave a summary? A fork keeps it in its own transcript; an in-place run
    shows as a compaction after the last reply in the session's."""
    if fork:
        path = os.path.join(os.path.dirname(rec.get("transcript_path") or ""),
                            "%s.jsonl" % res.get("session_id"))
        return bool(compact_summary(path))
    again = measure(rec["transcript_path"])
    return bool(again and again["compacted_after"])


def _lock_path(sid):
    return os.path.join(base_dir(), "%s.lock" % safe_id(sid))


def _locked(sid):
    """A fire (or the migration) holds this session now. Takes nothing."""
    try:
        return time.time() - os.path.getmtime(_lock_path(sid)) <= LOCK_STALE
    except OSError:
        return False


def _lock(sid):
    p = _lock_path(sid)
    os.makedirs(base_dir(), exist_ok=True)
    try:
        fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0))
        os.close(fd)
        return p
    except FileExistsError:
        try:
            if time.time() - os.path.getmtime(p) > LOCK_STALE:
                os.utime(p)
                return p
        except OSError:
            pass
        return None


def fire(sid, now=None, arm=None, command_line=False):
    """The one-shot job. -> {action, why, ...}. Never raises. `arm` (the shared job's start) is
    claimed before anything else; the record read then is the one acted on. A `fire` command with no
    arm is a per-session job of an older release (or a person): never for the shared job's records."""
    now = clock() if now is None else now
    claimed = None
    if arm is not None:
        try:
            claimed = _take_claim(sid, arm, now)
        except Exception as exc:                                # noqa: BLE001
            log("fire-error", sid, error=type(exc).__name__)
        if claimed is None:
            return {"action": "skip", "why": "not-this-arm"}
    lock = _lock(sid)
    if lock is None:
        return {"action": "skip", "why": "busy"}
    try:
        if command_line and arm is None:
            claimed = load_state(sid)       # checked and acted on: the same record
            if not claimed:                 # _fire would read again, and could find a newer one
                return {"action": "skip", "why": "not-armed"}
            if (claimed.get("job") or {}).get("kind") == "launchd-tick":
                return {"action": "skip", "why": "armed for the shared job"}
        return _fire(sid, now, claimed)
    except Exception as exc:                                    # noqa: BLE001
        log("fire-error", sid, error=type(exc).__name__)
        return {"action": "skip", "why": "error: %s" % type(exc).__name__}
    finally:
        _rm(lock)


def _finish(rec, status, action, why, **extra):
    rec["status"] = status
    rec["finished_at"] = clock()
    rec.update({k: v for k, v in extra.items() if k in ("fork_id", "cache_read")})
    withdraw_plan(rec)
    with record_lock(rec["session_id"], FIRE_WAIT) as held:
        cur = load_state(rec["session_id"]) if held else None
        mine = held and (not cur or _arm_id(cur) == _arm_id(rec))    # a re-arm made meanwhile stands
        if mine:
            save_state(rec)
    if mine:
        unschedule(rec)                  # outside the lock, and last: a launchd job ends itself here
    return dict({"action": action, "why": why}, **extra)


def _skip(rec, status, why):
    log("skip", rec["session_id"], why=why)
    return _finish(rec, status, "skip", why)


def _name(rec):
    return os.path.basename((rec.get("cwd") or "").rstrip("/\\")) or "session"


def _k(n):
    return "%dK" % round(n / 1000)


def _fire(sid, now, rec=None):
    rec = rec or load_state(sid)
    if not rec or rec.get("status") != "armed":
        return {"action": "skip", "why": "not-armed"}
    cfg = settings()
    if cfg["mode"] == "off":
        return _skip(rec, "off", "off")
    if cfg["mode"] != "warn-only" and hold_active(sid):         # held after arming: no cut, open or closed
        return _skip(rec, "held", "held: no automatic cut this session")
    done = mod_result(rec)
    if done and done.get("status") == "compacted":
        try:
            os.chmod(handoff_path(sid), 0o600)
        except OSError:
            pass
        log("inplace", sid, before=done.get("before"), after=done.get("after"))
        record_event(rec, "inplace", now)
        return _finish(rec, "inplace", "inplace", "the session compacted itself")
    if done and done.get("status") == "compacting" and now - float(done.get("at") or 0) < MOD_DONE_FRESH:
        return _skip(rec, "inplace", "the session is compacting itself")
    m = measure(rec["transcript_path"])
    if not m:
        return _skip(rec, "gone", "no-transcript")
    if m["sig"] != rec.get("sig"):
        return _skip(rec, "changed", "changed")
    if m["last_activity"] is None or now >= m["last_activity"] + rec["ttl"]:
        return _cold_fire(rec, m, cfg, now)
    if m["compacted_after"] or m["context"] < cfg["min_tokens"]:
        return _skip(rec, "below", "below-threshold")
    rec["context"] = m["context"]
    left = max(0, int((m["last_activity"] + rec["ttl"] - now) // 60))
    usd = rebuild_usd(m["context"], rec["ttl"], m["main_model"])        # what the NEXT turn would pay
    name = _name(rec)

    if cfg["mode"] == "warn-only":
        say("Prompt cache about to expire",
            "%s: %s tokens, the cache lapses in about %d min. Run /compact now to avoid a rebuild "
            "of roughly $%.2f." % (name, _k(m["context"]), left, usd), cfg)
        record_event(rec, "warn", now)
        log("warn", sid, context=m["context"], minutes_left=left)
        return _finish(rec, "warned", "warn", "warn-only")

    state, why_open = session_open(rec)
    policy = cfg["open"] if state == "open" else cfg["closed"]
    if state == "open" and policy in ("compact", "ask", "clear"):
        policy = "fork"            # in place is the mod's job; this is the copy for /clear to pick up
    log("decide", sid, state=state, why=why_open, policy=policy)
    if policy == "off":
        return _finish(rec, "none", "none", "policy-off")
    if policy == "notify":
        say("Prompt cache about to expire",
            "%s: %s tokens, the cache lapses in about %d min. Run /compact now to avoid a rebuild "
            "of roughly $%.2f." % (name, _k(m["context"]), left, usd), cfg)
        record_event(rec, "notify", now)
        return _finish(rec, "notified", "notify", "policy-notify")

    fork = policy == "fork"
    again = measure(rec["transcript_path"])
    if not again or again["sig"] != rec["sig"]:                   # last look before touching it
        return _skip(rec, "changed", "changed")
    res = headless_compact(rec, m, fork)
    if not res["ok"]:
        say("Cache guard could not compact", "%s: %s. Nothing was changed; run /compact yourself."
            % (name, res["why"]), cfg)
        record_event(rec, "notify", now, extra={"failed": True})
        log("compact-failed", sid, why=res["why"])
        return _finish(rec, "failed", "notify", "compact-failed")
    warm = res["warm"] is not False
    extra = {"cache_read": res["cache_read"]}
    if fork:
        say("Compacted copy ready",
            "A compacted copy of %s is ready: claude -r %s. The open session was not touched."
            % (name, res["session_id"]), cfg)
    else:
        say("Session compacted while the cache was warm",
            "%s (%s tokens) was compacted. Resume as usual: claude -r %s"
            % (name, _k(m["context"]), sid), cfg)
    record_event(rec, "fork" if fork else "compact", now, warm=warm,
                 extra={"cache_read": res["cache_read"], "cost_usd": res["cost_usd"]})
    log("fork" if fork else "compact", sid, cache_read=res["cache_read"], warm=res["warm"],
        cost_usd=res["cost_usd"], new_session=short(res["session_id"]) if fork else "")
    if fork:
        extra["fork_id"] = res["session_id"]
        h = write_fork_handoff(rec, res["session_id"], now)
        if h:
            rec["handoff_path"], rec["handoff_at"] = h, now
    return _finish(rec, "forked" if fork else "cut", "fork" if fork else "compact", "",
                   warm=res["warm"], cost_usd=res["cost_usd"], **extra)


def _cold_fire(rec, m, cfg, now):
    """The job woke after the cache had lapsed (a laptop that slept through its fire time). A warm
    cut is gone; the choice left is a cold compaction, paid for at the price of the model that does
    it. Only for a closed session under `auto` with closed_sessions compact, only when the cheapest
    step on the ladder is estimated under COLD_BACKGROUND_MAX_USD (nobody is waiting for this
    session, so it is not worth a large bill); everything else stays the old "expired" skip."""
    if m["last_activity"] is None or cfg["mode"] != "auto" or cfg["closed"] != "compact" \
            or m["compacted_after"] or m["context"] < cfg["min_tokens"]:
        return _skip(rec, "expired", "expired")
    state, _why = session_open(rec)
    steps = model_ladder(m["main_model"], m["context"])
    est = rebuild_usd(m["context"], rec["ttl"], steps[0])
    if state != "closed" or est > COLD_BACKGROUND_MAX_USD:
        return _skip(rec, "expired", "expired")
    again = measure(rec["transcript_path"])
    if not again or again["sig"] != rec["sig"]:
        return _skip(rec, "changed", "changed")
    res = cold_compact(rec, m, False, steps)
    name = _name(rec)
    if not res["ok"]:
        log("compact-failed", rec["session_id"], why=res["why"], tried=res["tried"], cold=True)
        return _finish(rec, "failed", "skip", "expired")
    record_event(rec, "compact", now, warm=False,
                 extra={"cold": True, "ladder": res["tried"], "compact_model": res["model"],
                        "cost_usd": res["cost_usd"], "est_usd": round(rebuild_usd(
                            m["context"], rec["ttl"], res["model"]), 4)})
    log("compact", rec["session_id"], cold=True, model=res["model"], tried=res["tried"],
        cost_usd=res["cost_usd"])
    say("Session compacted after its cache lapsed",
        "%s (%s tokens) was compacted on %s. Resume as usual: claude -r %s"
        % (name, _k(m["context"]), res["model"], rec["session_id"]), cfg)
    return _finish(rec, "cut", "compact", "cold", warm=False, cost_usd=res["cost_usd"])


# ---- handoff and pickup (0.21.2) ----------------------------------------------------------------

def compact_summary(path):
    """-> the text of the LAST compact summary in a transcript, or ''."""
    out = ""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not (isinstance(row, dict) and row.get("isCompactSummary")):
                    continue
                c = (row.get("message") or {}).get("content")
                if isinstance(c, str):
                    out = c
                elif isinstance(c, list):
                    out = "\n".join(x.get("text") or "" for x in c if isinstance(x, dict))
    except (OSError, TypeError):
        return ""
    return out.strip()


def write_fork_handoff(rec, fork_id, now):
    """Save the fork's compact summary as this session's handoff. -> its path, or None."""
    path = os.path.join(os.path.dirname(rec.get("transcript_path") or ""), "%s.jsonl" % fork_id)
    text = compact_summary(path)
    if not text:
        log("handoff-missing", rec["session_id"], fork=short(fork_id))
        return None
    when = datetime.datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M")
    head = ("# Handoff: %s\n\nWritten %s by the gt expiry guard from a compacted copy of the session, "
            "while its prompt cache was warm.\nThe whole copy can be resumed with: claude -r %s\n\n"
            % (_name(rec), when, fork_id))
    out = handoff_path(rec["session_id"])
    write_private(out, head + text + "\n")
    log("handoff", rec["session_id"], chars=len(text))
    return out


def handoff_on_offer(rec, m):
    """The handoff a returning person can /clear into, or None: it exists, and the session did
    nothing after it was written (otherwise it is behind)."""
    if not rec or not rec.get("handoff_path") or not os.path.isfile(rec["handoff_path"]):
        return None
    try:
        at = float(rec.get("handoff_at") or 0)
    except (TypeError, ValueError):
        return None
    if m.get("last_activity") is not None and m["last_activity"] > at + 5:
        return None
    return rec["handoff_path"]


PICKUP_HINT_REFRESH = 60                    # the hint is re-checked (one ps call) at most this often


def pickup_hint_path(sid):
    return os.path.join(mod_dir(), "pickup-hint-%s.json" % safe_id(sid))


def pickup_hint(sid, cfg, now):
    """auto_compact clear (0.22.1): the mod cannot learn its Claude Code process, so it cannot name the pickup file
    the SessionStart after /clear reads (take_pickup). This hook can: at each prompt it leaves
    mod/pickup-hint-<session>.json = {pickup_file, session_id, at}, and the mod's clear arms that file. Removed when
    handoff_pickup is off or the session is held; not written when the process is unknown. -> the hint or None."""
    path = pickup_hint_path(sid)
    if cfg["pickup"] == "off" or hold_active(sid):
        _rm(path)
        return None
    old = read_json(path)
    if old and old.get("session_id") == sid and 0 <= now - float(old.get("at") or 0) < PICKUP_HINT_REFRESH:
        return old
    pid, start, _ = claude_ancestor()
    if not pid:
        _rm(path)
        return None
    hint = {"pickup_file": pickup_path(pid, start), "session_id": sid, "at": now}
    write_private(path, json.dumps(hint))
    return hint


def offer_pickup(sid, handoff, now, origin=None):
    """Arm a one-shot pickup for THIS Claude Code process: after /clear, SessionStart loads it."""
    pid, start, _ = claude_ancestor()
    if not pid:
        return False
    rec = {"handoff": handoff, "session_id": sid, "at": now}
    if origin:
        rec["origin"] = origin
    atomic_write(pickup_path(pid, start), json.dumps(rec))
    return True


def _decline_pickup(f, why):
    """0.22.1: a pickup this process cannot load (past its limit, handoff unreadable) is NOT removed. It is
    left marked {declined, at 0}, so the mod, which reads a vanished file as "the fresh session was given the
    handoff", finds it still there and puts the pickup line in the prompt box with "did not load by itself"."""
    try:
        atomic_write(f, json.dumps({"declined": why, "at": 0}))
    except OSError:
        _rm(f)


def _autonomous_until(pid, start):
    """The end of the open autonomous window (gt_auto.py) for this process, else 0. Any failure is no window."""
    try:
        import gt_auto
        until = gt_auto.window_until(pid, start)
        return until if until > clock() else 0
    except Exception:                                           # noqa: BLE001
        return 0


def take_pickup(source, session=None):
    """SessionStart: -> (context text, terminal line) when this process has a pickup armed and the
    session was just cleared, else (None, None). One use: the pickup is removed. Never raises."""
    try:
        if source != "clear" or settings()["pickup"] == "off":
            return None, None
        pid, start, _ = claude_ancestor()
        if not pid:
            return None, None
        f = pickup_path(pid, start)
        d = read_json(f)
        if not d:
            return None, None
        if d.get("withdrawn") or d.get("declined"):
            _rm(f)                                              # the mod already fell back to the prompt box
            return None, None
        if clock() - float(d.get("at") or 0) > PICKUP_TTL:
            _decline_pickup(f, "expired")
            return None, None
        path = d.get("handoff") or ""
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError:
            _decline_pickup(f, "unreadable")
            return None, None
        _rm(f)                                                  # one use: gone only once the handoff is in hand
        log("pickup", d.get("session_id") or "", chars=len(text))
        if session and settings()["pickup_hold"] == "first_prompt":
            try:
                pickup_hold_set(session)                    # no automatic cut until this session's first prompt
            except Exception:                               # noqa: BLE001 -- the hold is a safety, never a failure
                pass
        cut = text[:PICKUP_MAX_CHARS]
        more = "" if len(text) <= PICKUP_MAX_CHARS else "\n\n[cut here; the whole handoff is %s]" % path
        until = _autonomous_until(pid, start)
        rules = "" if not until else (AUTONOMOUS_RULES % time.strftime("%Y-%m-%d %H:%M", time.localtime(until))
                                      + "\n\n")
        if d.get("origin") == "handoff":                        # written by gt_handoff, not by a cut
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(float(d.get("at") or 0)))
            wait = "" if until else "Do not start work until the person asks. "
            ctx = ("This session follows a /clear. Below is the handoff written at %s; work done after that "
                   "time is not in it. %sFull text: %s\n\n%s%s" % (when, wait, path, cut, more))
            return rules + ctx, "gt: loaded the handoff written before the clear (%s)" % path
        if d.get("origin") == "continue":                       # 0.23.0: gt_compact request --continue
            ctx = ("Read the handoff below and continue from its next step now: treat the decisions in it "
                   "as made and do not re-ask them. Full text: %s\n\n%s%s%s" % (path, rules, cut, more))
            return ctx, "gt: continuing from the handoff written before the clear (%s)" % path
        ctx = ("This session continues one that was compacted while its prompt cache was warm. The "
               "handoff below is its record: treat the decisions in it as made and do not re-ask "
               "them; carry on from its next step. Full text: %s\n\n%s%s" % (path, cut, more))
        return rules + ctx, "gt: continuing from the handoff saved before the cache lapsed (%s)" % path
    except Exception:                                           # noqa: BLE001
        return None, None


# ---- backstop ----------------------------------------------------------------------------------

def _cancel_record(name):
    """Cancel the armed job of one record file. The caller holds its record lock. -> 0 or 1."""
    rec = read_json(os.path.join(base_dir(), name))
    if not rec or rec.get("status") != "armed":
        return 0
    unschedule(rec)
    withdraw_plan(rec)
    rec["status"] = "cancelled"
    save_state(rec)
    log("cancelled", rec.get("session_id", ""))
    return 1


def cancel(session=None):
    """Cancel an armed job (one session, or every one). -> how many were cancelled."""
    n = 0
    try:
        names = [safe_id(session) + ".json"] if session else sorted(os.listdir(base_dir()))
    except OSError:
        return 0
    for name in names:
        if not name.endswith(".json") or (read_json(os.path.join(base_dir(), name)) or {}).get("status") != "armed":
            continue
        with record_lock(name[:-5]) as held:
            if held:
                n += _cancel_record(name)
    return n


def backstop(payload, now=None):
    """The UserPromptSubmit hook. Cancels an armed job; on a cold resume it lets the prompt through with a
    note of the cost (owner 2026-12-28: a blocked message looks like a frozen app). The only block left is
    held_prompt's, while a cut is running. -> None, {"systemMessage": ...} or held_prompt's block. Never raises."""
    try:
        return _backstop(payload or {}, now)
    except Exception as exc:                                    # noqa: BLE001
        log("backstop-error", (payload or {}).get("session_id", ""), error=type(exc).__name__)
        return None


def _backstop(p, now):
    if os.environ.get("GT_EXPIRY_GUARD_RUNNING"):
        return None
    sid = str(p.get("session_id") or "")
    if sid:
        with record_lock(sid) as mine:               # tick claims under it: it sees the cancel, or we see it
            held = held_prompt(p, now)               # now None: read HERE, after any wait for the lock
            if held:
                return held                          # nothing else: no cancel, the record untouched
            if mine:
                _cancel_record(safe_id(sid) + ".json")   # any new prompt: the idle period is over
        hold_adopt(sid)                              # GT_HOLD_CUTS=1: the first prompt holds the session
        try:
            pickup_hold_release(sid)                 # a fresh session given its handoff: the first prompt ends the hold
        except Exception:                            # noqa: BLE001
            pass
    now = clock() if now is None else now
    cfg = settings()
    if sid:
        try:
            pickup_hint(sid, cfg, now)               # before the turn: the mod may clear at its end
        except Exception:                            # noqa: BLE001 -- the hint is a courtesy
            pass
    if cfg["mode"] == "off" or cfg["backstop"] == "off" or not sid:
        return None
    text = str(p.get("prompt") or "").strip().lower()
    if any(text == c or text.startswith(c + " ") for c in CUT_COMMANDS):
        return None
    m = measure(p.get("transcript_path"))
    if not m or m["last_activity"] is None or m["compacted_after"]:
        return None
    gap = now - m["last_activity"]
    if gap <= m["ttl"] or m["context"] < cfg["min_tokens"]:
        return None
    # The next prompt runs on the session's main model, not necessarily the last reply's (a skill on a
    # small model can end a long opus session): price the rebuild at the main one.
    main = m["main_model"]
    usd = rebuild_usd(m["context"], m["ttl"], main)
    handoff = handoff_on_offer(load_state(sid), m) if cfg["pickup"] == "on" else None
    if handoff and not offer_pickup(sid, handoff, now):
        handoff = None
    rec = {"session_id": sid, "transcript_path": p.get("transcript_path"), "model": m["model"],
           "main_model": main, "context": m["context"], "ttl": m["ttl"]}
    # The lapse cost this session a cold rebuild, and a warm handoff + compact would have cost the
    # cache-read price instead. Added fields only (actual_eq/counterfactual_eq keep claiming no
    # saving, so every existing reader is unchanged); gt_savings can sum `missed_eq` / `missed_usd`.
    warm_usd = m["context"] / 1e6 * price_for(m["model"]) * READ_MULT
    cold_eq = m["context"] * WRITE_MULT.get(m["ttl"], 2.0)
    record_event(rec, "backstop", now, extra={
        "missed": True, "lost_usd": round(usd, 4), "lost_eq": round(cold_eq),
        "warm_usd": round(warm_usd, 4), "missed_usd": round(max(0.0, usd - warm_usd), 4),
        "missed_eq": round(max(0.0, cold_eq - m["context"] * READ_MULT))})
    log("backstop-noted", sid, context=m["context"], gap=int(gap))
    ttl_text = "1 hour" if m["ttl"] == TTL_1H else "5 minutes"
    clear = ""
    if handoff:
        try:
            size = _k(os.path.getsize(handoff) / 4)
        except OSError:
            size = "a few K"
        clear = (" Or /clear to continue from the handoff gt saved before the cache lapsed (about %s tokens, "
                 "estimated)." % size)
    note = (
        "gt: your message was sent. This session holds %s tokens and its prompt cache lapsed %d min ago "
        "(cache lifetime %s), so this turn reloads it all, about $%.2f at list price (estimated). /compact "
        "after this reply makes later turns smaller.%s"
        % (_k(m["context"]), max(1, round((gap - m["ttl"]) / 60)), ttl_text, usd, clear))
    return {"systemMessage": note}


# ---- status, cli -------------------------------------------------------------------------------

def status(as_json=False):
    cfg = settings()
    recs = []
    try:
        for n in sorted(os.listdir(base_dir())):
            if n.endswith(".json"):
                r = read_json(os.path.join(base_dir(), n))
                if r:
                    recs.append(r)
    except OSError:
        pass
    tail = []
    try:
        with open(log_path(), encoding="utf-8") as fh:
            tail = [x.rstrip() for x in fh.readlines()[-5:]]
    except OSError:
        pass
    if as_json:
        recs = [dict(r, running=running(r.get("session_id"))) for r in recs]
        return json.dumps({"settings": cfg, "sessions": recs, "log": tail}, indent=1)
    lines = ["expiry guard: %s (closed sessions: %s, open: %s, backstop: %s, min tokens %d, margin %s, notify %s)"
             % (cfg["mode"], cfg["closed"], cfg["open"], cfg["backstop"], cfg["min_tokens"],
                cfg["margin_min"], cfg["notify"])]
    armed = [r for r in recs if r.get("status") == "armed"]
    lines.append("armed jobs: %d" % len(armed))
    for r in armed:
        went = (read_json(run_path(r)) or {}).get("at")    # started, still armed: running, or it failed
        lines.append("  %s  %s  %s %s  %sK tokens  ttl %ds" % (
            short(r["session_id"]), _name(r), "started" if went else "fires",
            datetime.datetime.fromtimestamp(went or r["fire_at"]).strftime("%H:%M:%S"),
            round(r["context"] / 1000), r["ttl"]))
    done = [r for r in recs if r.get("status") != "armed"]
    if done:
        lines.append("finished: " + ", ".join("%s=%s" % (short(r["session_id"]), r.get("status")) for r in done[-5:]))
    if tail:
        lines.append("last actions:")
        lines += ["  " + t for t in tail]
    return "\n".join(lines)


def read_payload():
    try:
        raw = sys.stdin.read()
        d = json.loads(raw) if raw.strip() else {}
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _not_claude():
    try:
        import gt_route_kind
        return gt_route_kind.not_claude()
    except Exception:                                           # noqa: BLE001 -- behave as before
        return False


KEEP_GOING_MAX = 20          # blocks given in one gt-auto window, per session, before the session may stop

KEEP_GOING_REASON = (
    "gt-auto is on: do not stop here. Do the work that is left now, without asking for a go-ahead. "
    "If only the owner can unblock it, end your message with a line `Waiting on you: <what>`."
)


def keep_going_path(session):
    key = hashlib.sha256(("%s" % (session,)).encode("utf-8")).hexdigest()[:16]
    return os.path.join(base_dir(), "keepgoing-%s.json" % key)


def keep_going(payload):
    """Stop hook: -> None, or {"decision": "block", "reason": text} while this process's gt-auto
    window is open and the session stopped with work left. Never raises: any error gives None."""
    try:
        if not isinstance(payload, dict):
            return None
        if os.environ.get("GT_EXPIRY_GUARD_RUNNING"):
            return None
        tasks = payload.get("background_tasks")
        if tasks is None or tasks:                   # missing, or that work wakes the session when it ends
            return None
        if payload.get("permission_mode") == "plan":
            return None
        msg = payload.get("last_assistant_message")
        if not isinstance(msg, str) or not msg.strip():
            return None
        if msg.rstrip().endswith("?"):
            return None
        for line in msg.splitlines():
            if line.lstrip(" \t*_>`-").startswith("Waiting on you:"):
                return None
        import gt_auto                               # here, not at the top: gt_auto imports this module
        pid, start, _ = claude_ancestor()
        until = gt_auto.window_until(pid, start)
        if not until:
            return None
        until = json.loads(json.dumps(until, default=str))
        path = keep_going_path(payload.get("session_id") or "")
        count = 0
        try:
            with open(path, "r", encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict) and d.get("until") == until:
                count = int(d.get("count") or 0)
        except (OSError, ValueError, TypeError):
            count = 0
        if count >= KEEP_GOING_MAX:
            return None
        try:
            private_dirs()
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = "%s.%d.tmp" % (path, os.getpid())
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600)
            try:
                os.write(fd, json.dumps({"until": until, "count": count + 1}).encode("utf-8"))
            finally:
                os.close(fd)
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
        except (OSError, ValueError, TypeError):
            return None                              # a count that cannot be kept must not block for ever
        return {"decision": "block", "reason": KEEP_GOING_REASON}
    except Exception:
        return None


def main(argv=None):
    ap = argparse.ArgumentParser(prog="gt_expiry_guard.py", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd")
    for name in ("arm", "backstop"):
        sp = sub.add_parser(name)
        sp.add_argument("--hook", action="store_true")
    sp = sub.add_parser("fire")
    sp.add_argument("session")
    sp.add_argument("--arm")
    sub.add_parser("tick")
    sp = sub.add_parser("status")
    sp.add_argument("--json", action="store_true")
    sp = sub.add_parser("cancel")
    sp.add_argument("session", nargs="?")
    sp.add_argument("--all", action="store_true")
    try:
        a = ap.parse_args(argv)
    except SystemExit:
        return 0 if (argv and ("--hook" in argv)) else 2
    if a.cmd in ("arm", "backstop") and _not_claude():
        held = held_prompt(read_payload()) if a.cmd == "backstop" else None
        if held:                                     # a running fire is waited for on any provider
            sys.stdout.write(json.dumps(held))
        return 0            # 0.23.0: there is no Anthropic prompt cache to keep warm, and no Claude price to give
    if a.cmd == "arm":
        payload = read_payload()
        going = keep_going(payload)
        if going:                                    # gt-auto window open: carry on instead of stopping
            sys.stdout.write(json.dumps(going))
            return 0
        arm(payload)
    elif a.cmd == "backstop":
        out = backstop(read_payload())
        if out:
            sys.stdout.write(json.dumps(out))
    elif a.cmd == "fire":
        r = fire(a.session, arm=a.arm, command_line=True)
        print("expiry guard: %s%s" % (r["action"], (" (%s)" % r["why"]) if r.get("why") else ""))
    elif a.cmd == "tick":
        tick()
    elif a.cmd == "status":
        print(status(a.json))
    elif a.cmd == "cancel":
        n = cancel(None if a.all or not a.session else a.session)
        print("expiry guard: cancelled %d armed job(s)" % n)
    else:
        ap.print_help()
        return 2
    return 0


if __name__ == "__main__":
    # paranoid.signed_manifest (0.21.0): when gt's code is sealed, a hook checks its own files
    # first (gt_integrity_gate: one stat() when the group is off). Only as a hook -- the CLI
    # forms of this script stay usable, and are the repair route.
    try:
        import gt_integrity_gate as _gig
    except ImportError:
        _gig = None
    if _gig is not None:
        _gig.check(__file__, "reporter", when="--hook" in sys.argv)
    sys.exit(main())
