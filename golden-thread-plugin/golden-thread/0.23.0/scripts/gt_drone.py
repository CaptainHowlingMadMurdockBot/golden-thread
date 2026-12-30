#!/usr/bin/env python3
"""gt_drone.py - drone control for Mission Control (P2): one approved plan unit runs as one headless `claude -p` drone.

    gt_drone.py start  ROOT UNIT          # derive the launch from the signed plan, gt_mc `start`, then a supervisor runs it
    gt_drone.py result ROOT UNIT          # after the run: gt_mc `accept` once, then one envelope (status from gt_mc)
    gt_drone.py stop   ROOT (UNIT | --all)
    gt_drone.py list   ROOT
    gt_drone.py _supervise ROOT UNIT RUN_ID   # internal, started by `start`: three ids that must match the signed state

Exit codes as gt_mc: 0 done, 1 refused, 2 usage or unreadable input, 3 a stop says escalate. Every command prints human
lines, then one JSON object on the last line.

Rules (DESIGN-v3 with addendum v3.1):
- No flag, environment variable or file sets a model, tool, path, backend, budget, settings file, working folder or the
  `claude` binary. Everything a drone gets is derived from the plan whose hash the verified signed state carries.
- Nothing a drone can write is executed by P2: a plan with a `command` check, or an mc/l1.json that lists a command, is
  refused whole; a unit may have only Read, Grep, Glob, Edit and Write; a write scope may not cover a control path, this
  script's folder, the plan module, the Python tree or any import path. Control paths are compared after realpath and
  casefold (APFS is case-insensitive).
- Links (review-8): a scope may not be, or be reached through, a symlink; a write tree may hold none; a read tree may
  hold one only when it resolves into a read scope of the same unit. Until phase 0 sets CLI_READ_MATCHES_RESOLVED the
  launch is refused on anything else, and no rule is ever spelled from a name found in a tree (see link_walk for what
  that does and does not cover).
- `claude` is $HOME/.local/bin/claude and only that. The child environment is a fixed list of names plus a constant PATH.
- gt_drone writes no state. It reaches gt_mc through `start` and `accept` (one wrapper, one call site) and the functions
  drone_attach, drone_end and drone_fail; reads go through the root lock, or lock-free (read_state) in the supervisor's poll.
- The supervisor enforces a stop on itself: every 5 s it re-reads the signed state and kills its drone on any open stop,
  a lost or foreign row, a unit that is not running, a state it cannot read, or a state that differs from the head twice.
- `stop` never SIGKILLs a supervisor; reconcile kills only a recorded `claude` pid whose start time matches (LC_ALL=C TZ=UTC).
- Known limit, printed by every start (A2): any process that can write a file can write a plan with its own approval and
  sign state; the approval record is not built yet.

Every spelling that depends on the `claude` executable sits in one block below (CLI ASSUMPTIONS); phase 0 measures them.
"""
import signal
import sys

FLAG = []  # the signals a supervisor received; its handlers only append here, the loop acts on it


def _flag(signum, _frame):
    FLAG.append(signum)


SIGNALS = tuple(getattr(signal, n) for n in ("SIGTERM", "SIGINT", "SIGHUP", "SIGQUIT") if hasattr(signal, n))
if __name__ == "__main__" and sys.argv[1:2] == ["_supervise"]:
    for _sig in SIGNALS:  # the supervisor's first act, before any thread exists (the rule in gt_mc's docstring)
        signal.signal(_sig, _flag)

import argparse  # noqa: E402
import contextlib  # noqa: E402
import errno  # noqa: E402
import hashlib  # noqa: E402
import importlib.util  # noqa: E402
import io  # noqa: E402
import json  # noqa: E402
import math  # noqa: E402
import os  # noqa: E402
import queue  # noqa: E402
import re  # noqa: E402
import stat  # noqa: E402
import subprocess  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
from pathlib import Path  # noqa: E402

SELF = Path(__file__).resolve()
HERE = SELF.parent


def _load(name, filename):
    """Load a sibling by file path: `python -I` leaves this folder off the import path, on purpose."""
    spec = importlib.util.spec_from_file_location(name, str(HERE / filename))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


MC = _load("gt_mc_for_drone", "gt_mc.py")
_IPC = []


def _ipc():
    """gt_ipc (the cross-platform pid check), loaded by path."""
    if not _IPC:
        _IPC.append(_load("gt_ipc_for_drone", "gt_ipc.py"))
    return _IPC[0]


_ANCHOR = []


def anchor():
    """gt_anchor (0.23.0, D2): the run window every drone needs, loaded by path."""
    if not _ANCHOR:
        _ANCHOR.append(_load("gt_anchor_for_drone", "gt_anchor.py"))
    return _ANCHOR[0]


DRONE_TOOL_TOKENS = {"Read": "Read", "Grep": "Grep", "Glob": "Glob"}


def drone_tokens(u, writes):
    """The drone's tools as gt_anchor names them (D2 3.3): Read, Grep and Glob, plus Write on its own folder, are the
    base; Edit or Write on the plan's write scopes are the effect, which needs an approved plan grant."""
    tools = list(u.get("tools") or [])
    out = [DRONE_TOOL_TOKENS[t] for t in tools if t in DRONE_TOOL_TOKENS] + ["Write:own"]
    if writes:
        out += [t + ":plan" for t in ("Edit", "Write") if t in tools]
    return out


def write_units(plan):
    """[{unit, tools, writes}] for every unit of the plan with an effect (D2 4.2): what one grant covers."""
    out = []
    for x in plan.get("units") or []:
        writes = list((x.get("scope") or {}).get("writes") or [])
        toks = [t for t in drone_tokens(x, writes) if t.endswith(":plan")]
        if toks:
            out.append({"unit": x["id"], "tools": toks, "writes": writes})
    return out


def round_of(st, unit):
    """The unit's build round (D7 rounds state, from P10a); 0 without rounds."""
    r = (st.get("units", {}).get(unit) or {}).get("round")
    return r if isinstance(r, int) and not isinstance(r, bool) and r >= 0 else 0


def window_precheck(st, plan, unit, root):
    """`start` checks the run window first, so no attempt is spent without one; a unit with plan writes needs an
    approved plan grant with a launch left, and one is filed (pending, for the owner at the Mac) when there is none.
    -> the grant id or None. Raises Refused."""
    A = anchor()
    w = A.read_window()
    if not A.window_ok():
        raise Refused("no run window: no workers. Open one from your Claude Code session: "
                      "gt_anchor.py open --hours H")
    u = next((x for x in plan.get("units", []) if x.get("id") == unit), None)
    if u is None:
        return None
    if not [t for t in drone_tokens(u, (u.get("scope") or {}).get("writes") or []) if t.endswith(":plan")]:
        return None
    g = A.usable_grant(st.get("plan_hash"), w["window_id"], unit, root=str(root))
    if g:
        return g["id"]
    try:
        e = A.file_grant(st.get("plan_hash"), w["window_id"], write_units(plan), rounds=plan.get("rounds") is True,
                         max_rounds=plan.get("max_rounds") if isinstance(plan.get("max_rounds"), int) else None,
                         root=str(root))
    except A.Refused as ex:
        raise Refused("the plan grant could not be filed: %s" % ex)
    if e.get("state") == "approve" and A.usable_grant(st.get("plan_hash"), w["window_id"], unit, root=str(root)):
        return e["id"]
    raise Refused("plan grant pending: unit %s writes the plan's scopes. At the Mac, in a terminal: gt_anchor.py "
                  "approve %s (match number %02d)" % (unit, e["id"], int(e.get("match") or 0)),
                  1, {"grant": e["id"], "match": e.get("match")})
_SESS = []


def load_local_env(path):
    if not _SESS:
        _SESS.append(_load("gt_ui_session_for_drone", "gt_ui_session.py"))
    return _SESS[0].load_local_env(path)


# ======================================================================= CLI ASSUMPTIONS (UNVERIFIED: phase 0 measures)
# Each item names the phase-0 question that settles it. Nothing outside this block spells a claude flag, rule or field.
CLAUDE_REL = (".local", "bin", "claude")                       # m10: the only claude path, under $HOME
CLI_FIXED = ["-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
             "--setting-sources", "", "--strict-mcp-config", "--no-session-persistence",
             "--disable-slash-commands", "--permission-mode", "dontAsk"]   # Q1 (dontAsk, no prompt tool), Q4, Q13, Q14
CLI_SETTINGS_FLAG = "--settings"                               # permissions-only settings file per drone
CLI_TOOLS_FLAG = "--tools"                                     # Q1: with --tools set, nothing else is offered
CLI_TOOLS_JOIN = ","                                           # as gt_ui_session passes it (SESS:1219)
CLI_MODEL_FLAG = "--model"
CLI_BUDGET_FLAG = "--max-budget-usd"                           # Q10: overshoot, smallest value accepted
CLI_TURNS_FLAG = None                                          # Q5: "--max-turns" is not in `claude --help` 2.1.325
CLI_ENV_ADDITIONS = {"DISABLE_AUTOUPDATER": "1",
                     "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}   # RUN:688; CLAUDE_ENV_FILE is NOT passed (m10)
# S2 M1: CLAUDE_CODE_SUBPROCESS_ENV_SCRUB is NOT passed. On 2.1.330 it forces the default permission mode over the
# --permission-mode dontAsk above (a warning on stderr), and what it scrubs, the environment of processes claude starts
# (Bash, hooks, MCP servers), does not exist here: no Bash tool, no setting sources, --strict-mcp-config, and child_env
# already passes only BASE_ENV, a fixed PATH and a local unit's LOCAL_KEYS. In dontAsk a call outside the allow rules is
# denied at once. A "Permission mode forced" line on the child's stderr is recorded as meter kind "cli_mode_forced".
CLI_MODE_FORCED_MARK = b"Permission mode forced"
RULE_ABS = "/"                                                 # Q2: an absolute rule path is `//<abs>` (abs starts with /)
DENY_WRITE_GLOBS = ("/**/.git/**", "/**/.git", "/**/.claude/**", "/**/CLAUDE.md", "/**/CLAUDE.local.md",
                    "/**/.mcp.json")                           # Q3 (and its case variants), anchored at ROOT (m10)
EXIT_GRACE = 10.0                                              # Q6: closing stdin after the result ends the child
PLANTED_NAMES = {".git", ".claude", "claude.md", "claude.local.md", ".mcp.json",   # Q3/Q4 fallback: the planted walk
                 ".gitmodules", ".gitattributes", ".lfsconfig", ".githooks", ".husky", ".pre-commit-config.yaml",
                 ".envrc", ".vscode", ".devcontainer"}   # review-5: what git, its hook managers, direnv and editors load or run
CLI_READ_MATCHES_RESOLVED = None   # no phase-0 question covers it yet: add one. None is "unmeasured": link_walk refuses.
#   Set it True ONLY once phase 0 has shown that the CLI lets a Read, Grep or Glob through solely on the path with every
#   symlink resolved, so that a link leading out of the read scopes gives a drone nothing under any spelling. True (and
#   no other value) switches on link_walk's two relaxations; neither has been run against the real CLI.


def rule(tool, abs_path, tree=False):
    return "%s(%s%s%s)" % (tool, RULE_ABS, abs_path, "/**" if tree else "")


def settings_doc(allow, deny):
    """The drone's --settings file: permissions only, never an env block (2.4)."""
    return {"permissions": {"allow": list(allow), "deny": list(deny)}}


def cli_argv(claude, run, tools, model, cap_usd, cap_turns):
    argv = [str(claude)] + CLI_FIXED + [CLI_SETTINGS_FLAG, str(Path(run) / "settings.json"),
                                        CLI_TOOLS_FLAG, CLI_TOOLS_JOIN.join(tools), CLI_MODEL_FLAG, model,
                                        CLI_BUDGET_FLAG, cap_text(cap_usd)]
    if CLI_TURNS_FLAG:
        argv += [CLI_TURNS_FLAG, str(int(cap_turns))]
    return argv


def user_message(text):
    """One stream-json user message on stdin: the drone's one prompt."""
    return {"type": "user", "message": {"role": "user", "content": text}}


def _word(v):
    return re.sub(r"[^A-Za-z0-9_.:-]", "", v)[:60] if isinstance(v, str) else ""


def _cost(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return round(f, 6) if math.isfinite(f) and f >= 0 else None


def _turns(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else 0


USAGE_KEYS = ("input", "output", "cache_read", "cache_write_5m", "cache_write_1h")
TOKEN_WEIGHTS = (1.0, 5.0, 0.1, 1.25, 2.0)   # gt_savings' weights (input 1, output 5, cache read 0.1, writes 1.25 / 2)


TOKEN_COUNT_MAX = 10 ** 12   # a count above this is not a token count anyone used (and 1e308 or a 400-digit one overflows)


def _count(d, k):
    """A token count: 0 when the field is absent or not a number; None (unknown) for a number that is negative, not
    finite or over TOKEN_COUNT_MAX; else the count as an int. An int is compared as an int, so nothing overflows."""
    v = d.get(k)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return 0
    if isinstance(v, float) and not math.isfinite(v):
        return None
    return int(v) if 0 <= v <= TOKEN_COUNT_MAX else None


def usage_of(obj):
    """The result event's usage block as five token counts (D7 7.3), or None when it has none. Numbers only; a count
    that is not a finite number in range is None."""
    if not isinstance(obj, dict) or not isinstance(obj.get("usage"), dict):
        return None
    u = obj["usage"]
    c = u.get("cache_creation") if isinstance(u.get("cache_creation"), dict) else {}
    rec = {"input": _count(u, "input_tokens"), "output": _count(u, "output_tokens"),
           "cache_read": _count(u, "cache_read_input_tokens"),
           "cache_write_5m": _count(c, "ephemeral_5m_input_tokens"), "cache_write_1h": _count(c, "ephemeral_1h_input_tokens")}
    if rec["cache_write_5m"] == 0 and rec["cache_write_1h"] == 0:
        rec["cache_write_5m"] = _count(u, "cache_creation_input_tokens")
    return rec


def tokens_eq(u):
    """Token-equivalents of a usage_of() record, rounded to 0.1. None (unknown) when there is no usage block or any count
    is unknown: the charge then fails closed (gt_mc charges the rest of the unit's token cap), never as zero."""
    if not u or any(u[k] is None for k in USAGE_KEYS):
        return None
    try:
        return round(float(sum(u[k] * w for k, w in zip(USAGE_KEYS, TOKEN_WEIGHTS))), 1)
    except OverflowError:
        return None


def text_sha256(obj):
    """sha256 of the result's final text (D7 4.5 binds a review to its run by it); the text itself is never kept."""
    t = obj.get("result") if isinstance(obj, dict) else None
    return hashlib.sha256(t.encode("utf-8", "surrogatepass")).hexdigest() if isinstance(t, str) else None


def meter_events(obj):
    """Short meter lines for one stdout line: kind, tool name, is_error, and for `result` cost, num_turns, subtype (Q7-Q9),
    the usage block's token counts, their tokens_eq and the sha256 of the final text (D7 7.3). No text is ever kept.
    Partial stream events are not metered."""
    if not isinstance(obj, dict):
        return [{"kind": "unparsed"}]
    typ, sub = _word(obj.get("type")), _word(obj.get("subtype"))
    if typ == "stream_event":
        return []
    if typ == "result":
        use = usage_of(obj)
        return [{"kind": "result", "subtype": sub, "is_error": bool(obj.get("is_error")),
                 "cost": _cost(obj.get("total_cost_usd")), "num_turns": _turns(obj.get("num_turns")),
                 "usage": use, "tokens_eq": tokens_eq(use), "text_sha256": text_sha256(obj)}]
    msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
    blocks = msg.get("content") if isinstance(msg.get("content"), list) else []
    evs = []
    for b in blocks:
        if isinstance(b, dict) and b.get("type") == "tool_use":
            evs.append({"kind": "tool_use", "tool": _word(b.get("name"))})
        elif isinstance(b, dict) and b.get("type") == "tool_result":
            evs.append({"kind": "tool_result", "is_error": bool(b.get("is_error"))})
    return evs or [{"kind": typ + ("/" + sub if sub else "")}]
# ======================================================================= end of CLI ASSUMPTIONS


UNIT_RE = re.compile(r"[a-z][a-z0-9_]{0,30}\Z")
RUN_ID_RE = re.compile(r"\d{1,6}-\d{1,16}\Z")
LOCK_WAIT = 30.0          # gt_drone's own root-lock wait ("root busy" after it)
ATTACH_WAIT = 60.0
SPAWN_WAIT = 3 * LOCK_WAIT + ATTACH_WAIT + 30   # the longest a start holds the spawn lock: three root reads, the attach wait
POLL_SECONDS = 5.0
TICK = 0.5
STOP_WAIT = 10.0
KILL_GRACE = 2.0
END_RETRY_SECONDS = 60.0
OUT_CAP = 4 * 1024 * 1024
MACHINE_CAP = 7
NOTE_DEFAULT = 2048
CHANGED_MAX = 20
ALLOWED_TOOLS = ("Read", "Grep", "Glob", "Edit", "Write")
BAD_PY_ENV = ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP")
BASE_ENV = ("HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "TMPDIR", "SHELL")
LOCAL_KEYS = ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_MODEL", "ANTHROPIC_SMALL_FAST_MODEL",
              "ANTHROPIC_DEFAULT_HAIKU_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL", "ANTHROPIC_DEFAULT_OPUS_MODEL",
              "API_TIMEOUT_MS")
PS = "/bin/ps"
PID_MAX = 2 ** 31 - 1     # pid_t: a larger recorded pid names no process (os.kill would raise OverflowError)
PS_ENV = {"LC_ALL": "C", "TZ": "UTC", "PATH": "/usr/bin:/bin"}   # one spelling of a start time, whatever the caller's
SUP_RE = re.compile(r"gt_drone\.py _supervise (.+) ([a-z][a-z0-9_]{0,30}) (\d{1,6}-\d{1,16})\s*$")
GATE_RECORD_RE = re.compile(r"g\d-\d+-\d+\.md\Z")
LIMIT_A2 = ("limit (A2): any process that can write a file can write a plan with its own approval and sign the state; "
            "the approval record is not built yet")


class Refused(Exception):
    def __init__(self, reasons, code=1, extra=None):
        super().__init__("; ".join([reasons] if isinstance(reasons, str) else list(reasons)))
        self.reasons = [reasons] if isinstance(reasons, str) else list(reasons)
        self.code = code
        self.extra = dict(extra or {})


# ---------------------------------------------------------------- paths and small helpers
def mc_home():
    return Path.home() / ".claude" / "golden-thread" / "mc"


def drones_dir():
    return mc_home() / "drones"


def root_key(root):
    return hashlib.sha256(str(Path(root).resolve()).encode()).hexdigest()[:24]


def run_folder(root, unit, run_id):
    return drones_dir() / root_key(root) / unit / run_id


def claude_path():
    return Path.home().joinpath(*CLAUDE_REL)


DART_REL = (".claude", "golden-thread", "hooks", "dart.py")
DART_STEP_REL = (".claude", "golden-thread", "hooks", "dart_step.py")
DART_JOBS_REL = (".gt-scratch", "keep", "dart", "jobs")
DART_TEST_RE = re.compile(r"\Atest_[A-Za-z0-9_]{1,60}\Z")
DART_JOB_RE = re.compile(r"\Ajob ([A-Za-z0-9][A-Za-z0-9._-]{0,80})\Z")
DART_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,80}\Z")
DART_RESULT_MAX = 300
DART_REUSES = "Mission Control unit %s: the owner approved its plan; the unit's goal is the brief"


def dart_path():
    return Path.home().joinpath(*DART_REL)


def dart_step_path():
    return Path.home().joinpath(*DART_STEP_REL)


def dart_job_name(root, unit, run_id):
    return "mc-%s-%s-%s" % (root_key(root)[:8], unit.replace("_", "-"),
                            hashlib.sha256(run_id.encode()).hexdigest()[:8])


def dart_job_id(root, unit, run_id):
    name = dart_job_name(root, unit, run_id)
    path = Path.home().joinpath(*DART_JOBS_REL) / (name + ".json")
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    return "%s.%s" % (name, hashlib.sha256(raw).hexdigest()[:12])


def dart_brief(plan, u):
    return "Mission Control unit %s of plan %s.\n\nGoal:\n%s\n\nChange only the files this job lists as editable. Every test module the job names must pass.\n" % (
        u["id"], plan["plan_id"], u["goal"])


def dart_argv(root, u, run_id, run):
    r = os.path.realpath(str(root))
    return [sys.executable, "-B", str(dart_path()), "build",
            dart_job_name(root, u["id"], run_id),
            "--brief-file", str(Path(run) / "brief.txt"),
            "--tree", r, "--edit"] + [
        MC.rel_to_root(r, w).replace(os.sep, "/") for w in u["scope"]["writes"]] + [
        "--tests"] + list(u["dart"]["tests"]) + ["--reuses", DART_REUSES % u["id"]]


def dart_line(line):
    if isinstance(line, bytes):
        line = line.decode("utf-8", "replace")
    line = line.rstrip("\r\n")
    m = DART_JOB_RE.match(line)
    if m:
        return ("job", m.group(1))
    if line.startswith("result: "):
        return ("result", line[8:][:DART_RESULT_MAX])
    return None


def dart_outcome(kill_reason, code, result):
    if kill_reason:
        return "killed:" + kill_reason
    if code == 0 and result.startswith("held"):
        return "success"
    if code == 3:
        return "dart:not_run"
    return "dart:exit:%s" % code


def dart_result_md(outcome, result, max_bytes):
    lines = ["STATUS: done" if outcome == "success" else "STATUS: failed", "",
             "DART: " + (result[:DART_RESULT_MAX] or "DART gave no result line"),
             "outcome: " + outcome]
    if outcome == "success":
        lines.append("The change is held for the owner: nothing is applied until the owner runs the dart_step.py --apply command above.")
    text = "\n".join(lines) + "\n"
    return text.encode("utf-8")[:max_bytes].decode("utf-8", "ignore")


def dart_reasons(u, root_r):
    reasons = []
    if u.get("profile", {}).get("model") != "dart":
        reasons.append('a DART unit\'s profile.model is "dart": DART picks the engine, a plan never names one')
    tests = (u.get("dart") or {}).get("tests")
    ok = isinstance(u.get("dart"), dict) and isinstance(tests, list) and 1 <= len(tests) <= 10 \
        and all(isinstance(t, str) and DART_TEST_RE.match(t) for t in tests)
    if not ok:
        reasons.append("a DART unit needs dart.tests: 1 to 10 test module names (test_...)")
    if list(u.get("tools") or []) != ["Read"]:
        reasons.append('a DART unit lists tools ["Read"] only: DART writes, into its own copy, and the owner applies the change')
    if not (isinstance(u.get("scope", {}).get("writes"), list) and u["scope"]["writes"]):
        reasons.append("a DART unit needs scope.writes: the files DART may change")
    if not os.path.lexists(os.path.join(str(root_r), ".git")):
        reasons.append("a DART unit's work root must be a git work tree (DART builds from its committed HEAD)")
    tests_dir = Path(root_r) / "tests"
    plugin_dir = Path(root_r) / "golden-thread-plugin"
    if not ((tests_dir.is_dir() and not tests_dir.is_symlink()) or plugin_dir.is_dir()):
        reasons.append("a DART unit's work root needs a tests/ folder (DART runs the unit's tests from there)")
    if not dart_path().is_file():
        reasons.append("no DART at %s (the only path a DART unit is started from)" % dart_path())
    return reasons


def cancel_dart(jid):
    if not (isinstance(jid, str) and DART_ID_RE.match(jid) and dart_step_path().is_file()):
        return False
    try:
        proc = subprocess.run([sys.executable, "-B", str(dart_step_path()), "--cancel", jid],
                              cwd=str(Path.home()), env=child_env(),
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


def unit_folder(root, unit):
    return Path(root) / "mc" / "units" / unit


def cap_text(usd):
    """Whole cents, two decimals (m8)."""
    return "%.2f" % (math.floor(round(float(usd) * 100, 6)) / 100)


def floor_cents(usd):
    return math.floor(round(float(usd) * 100, 6)) / 100 if usd > 0 else 0.0


def write_private(path, text):
    path = Path(path)
    tmp = path.with_name(".%s.%d.tmp" % (path.name, os.getpid()))
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)


def read_json(path):
    try:
        v = json.loads(Path(path).read_text(encoding="utf-8"))
        return v if isinstance(v, dict) else None
    except (OSError, ValueError):
        return None


def read_meter(path):
    evs = []
    try:
        for ln in Path(path).read_text(encoding="utf-8").splitlines():
            try:
                v = json.loads(ln)
            except ValueError:
                continue
            if isinstance(v, dict):
                evs.append(v)
    except OSError:
        pass
    return evs


def make_private_dirs(path):
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    p = path
    while p != mc_home().parent and mc_home() in [p] + list(p.parents):   # drones/ and mc/ itself: 700 (D2 review M5)
        try:
            os.chmod(p, 0o700)
        except OSError:
            pass
        p = p.parent


def _cf(p):
    return os.path.realpath(str(p)).casefold()


def _within(a, b):
    """a equals b or lies inside it (both already realpath'd and casefolded)."""
    return a == b or a.startswith(b.rstrip("/") + "/")


def _ident(p):
    try:
        s = os.stat(str(p))
        return s.st_dev, s.st_ino
    except (OSError, ValueError):
        return None


def inside(a, b):
    """a equals b or lies inside it: by spelling (realpath + casefold) OR by file identity, so a firmlink spelling
    (/System/Volumes/Data/...) or another Unicode normalisation of the same folder (APFS ignores both) is caught too."""
    if _within(_cf(a), _cf(b)):
        return True
    ib = _ident(b)
    if ib is None:
        return False
    p = os.path.realpath(str(a))
    while True:
        if _ident(p) == ib:
            return True
        q = os.path.dirname(p)
        if q == p:
            return False
        p = q


def emit(ok, lines, body, code):
    for ln in lines:
        ln = str(ln).replace("\n", " ")
        print(("  " + ln) if ln.startswith(("{", "[")) else ln)
    body = dict(body)
    if ok is not None:
        body.setdefault("ok", ok)
    print(json.dumps(body, sort_keys=True))
    return code


def body_reasons(body):
    rs = [("%s: %s" % (c.get("name"), c.get("detail"))).rstrip(": ") for c in body.get("checks", []) if not c.get("ok")]
    if body.get("detail"):
        rs.append(str(body["detail"]))
    return rs or [json.dumps({k: v for k, v in body.items() if k != "checks"}, sort_keys=True)[:300]]


# ---------------------------------------------------------------- the process table (LC_ALL=C TZ=UTC)
def started(pid):
    """The start time `ps` gives for a pid: the text, '' when no such process exists, None when it cannot be told (m3)."""
    try:
        pid = int(pid)
        if pid <= 0 or pid > PID_MAX:  # review-5: a huge pid is no process, never an OverflowError
            return ""
        if not _ipc().pid_alive(pid):  # never os.kill(pid, 0): on Windows that is CTRL_C_EVENT (0.23.0)
            return ""
    except (OSError, ValueError, TypeError, OverflowError):
        return None
    try:
        r = subprocess.run([PS, "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=10, env=PS_ENV)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.stdout.strip():
        return r.stdout.strip()
    try:  # review-5: an empty answer is "gone" only when the process has gone meanwhile; otherwise it cannot be told
        if not _ipc().pid_alive(pid):
            return ""
    except OSError:
        pass
    return None


def liveness(pid, recorded):
    """'alive' (same pid, same start time), 'gone', or 'unknown': the process table could not be read, or the pid exists
    but no start time was ever recorded for it. Unknown fails closed: nothing is killed and the row is not ended."""
    now = started(pid)
    if now is None:
        return "unknown"
    if not now:
        return "gone"
    if not recorded:
        return "unknown"
    return "alive" if now == recorded else "gone"


def landed(got):
    """drone_end wrote its charge: code 0, or code 3 for a stop it raised; not 3 for a state it could not trust."""
    return got is not None and (got[0] == 0 or (got[0] == 3 and got[1].get("escalate") != "state_tampered"))


def kill_recorded(pid, recorded):
    """SIGTERM, 2 s, SIGKILL one recorded pid, and only while its start time still matches. Never a group."""
    if liveness(pid, recorded) != "alive":
        return False
    try:
        os.kill(int(pid), signal.SIGTERM)
    except OSError:
        return False
    end = time.time() + KILL_GRACE
    while time.time() < end:
        if liveness(pid, recorded) != "alive":
            return True
        time.sleep(0.1)
    if liveness(pid, recorded) == "alive":
        try:
            os.kill(int(pid), signal.SIGKILL)
        except OSError:
            pass
    return True


def machine_count():
    """Distinct drone run folders that a live process stands for, machine-wide, from `ps -axww`."""
    return len(machine_folders())


def machine_folders():
    """The run folders machine_count counts. A table that does not list this very process was not read (review-5: an
    empty `ps` answer is a refusal, never a count of zero)."""
    try:
        r = subprocess.run([PS, "-axww", "-o", "pid=,command="], capture_output=True, text=True, timeout=10, env=PS_ENV)
    except (OSError, subprocess.SubprocessError) as e:
        raise Refused("could not read the process table (%s), so the machine cap cannot be checked" % type(e).__name__)
    if r.returncode != 0:
        raise Refused("could not read the process table (ps exit %d), so the machine cap cannot be checked" % r.returncode)
    base = str(drones_dir())
    pat = re.compile(re.escape(CLI_SETTINGS_FLAG + " " + base + "/") + r"(.+?)/settings\.json(?:\s|$)")
    folders, pids = set(), set()
    for line in r.stdout.splitlines():
        head = line.split(None, 1)
        if head and head[0].isdigit():
            pids.add(int(head[0]))
        m = pat.search(line)
        if m:
            folders.add(base + "/" + m.group(1))
            continue
        m = SUP_RE.search(line)
        if m:
            folders.add(str(run_folder(m.group(1), m.group(2), m.group(3))))
    if os.getpid() not in pids:
        raise Refused("the process table came back without this process (%d lines), so the machine cap cannot be checked"
                      % len(r.stdout.splitlines()))
    return folders


def spawn_lock():
    """One machine-wide lock from the count until the supervisor exists: gt_mc's RootLock pid file, at its own path."""
    lk = MC.RootLock(mc_home(), wait=SPAWN_WAIT)
    lk.path = mc_home() / ".spawn.lock"
    lk.guard = mc_home() / "guards" / "spawn"
    return lk


# ---------------------------------------------------------------- reaching gt_mc
def locked_read(root):
    """Every command's read: the latest signed state and the installed plan, under the root lock. Never nested."""
    try:
        with MC.RootLock(root, wait=LOCK_WAIT):
            return MC.load_state(root), MC.load_plan(root)
    except TimeoutError:
        raise Refused("root busy: another gt_mc command held the lock for %d s" % LOCK_WAIT, 1, {"root_busy": True})
    except MC.StateTampered as e:
        raise Refused(str(e), 3, {"escalate": "state_tampered"})
    except MC.PlanMismatch as e:
        raise Refused(str(e), 1, {"escalate": "plan_mismatch"})
    except SystemExit as e:
        raise Refused(str(e), 2)
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise Refused("%s: %s" % (type(e).__name__, e), 2)


def mc(cmd, root, unit):
    """The one way into gt_mc's command line, and its only call site: `start` (from start) and `accept` (from result).
    gt_mc's own output is captured, so each gt_drone command prints one JSON object."""
    if cmd not in ("start", "accept"):
        raise ValueError("gt_drone reaches gt_mc's command line only through start and accept")
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = MC.main([cmd, str(root), str(unit)])
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else 2
    text = out.getvalue()
    body = {}
    for ln in reversed(text.strip().splitlines()):
        try:
            v = json.loads(ln)
        except ValueError:
            continue
        if isinstance(v, dict):
            body = v
            break
    if code == 2 and "TimeoutError" in err.getvalue():
        body = dict(body, root_busy=True)
    return code, body, [ln for ln in text.splitlines() if not ln.startswith("{")]


def plan_module():
    os.environ.pop("GT_PLAN_PY", None)
    return MC.find_plan_module()


def child_path():
    """The drone's constant PATH: the claude folder first, then the system folders."""
    return "%s/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin" % Path.home()


def code_paths(pm):
    """What P2 executes or imports, or what the CLI it starts may run: no write scope may contain or lie inside any of
    these (v3.1 M2, review-4 M1): this script's folder, the plan module, the Python tree (prefix, base prefix, the
    interpreter as named and as resolved), every import path, the claude executable as named and resolved, the folder
    of each, and every entry of the child's PATH."""
    c = claude_path()
    cps = [str(HERE), sys.prefix, sys.base_prefix, os.path.dirname(sys.executable),
           os.path.realpath(sys.executable), os.path.dirname(os.path.realpath(sys.executable)),
           str(c), os.path.realpath(str(c)), os.path.dirname(os.path.realpath(str(c)))]
    if pm is not None and getattr(pm, "__file__", None):
        cps.append(pm.__file__)
    cps += [p for p in sys.path if p]
    cps += [p for p in child_path().split(":") if p]
    return list(dict.fromkeys(cps))


GLOB_CHARS = re.compile(r"[*?\[\]{}!\\]")  # the CLI reads rule paths as patterns (gitignore syntax): none may reach it
CTRL_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\ud800-\udfff]")   # a line break or control code inside a rule
END_SPACE = re.compile(r"\s(?:/|\Z)")   # a name ending in a space: a rule reader may trim it and name another path
WALK_CAP = 100000      # entries derive's link walk reads in all, before it refuses (fail closed, never a partial pass)
LINK_REASONS_MAX = 5   # link findings named one by one; the rest are counted
SKIP_READ_DIRS = {".git", "node_modules"}   # what a read walk does not enter, and only when CLI_READ_MATCHES_RESOLVED


def rule_unsafe(path):
    """What in this path could make the CLI read a rule spelled with it as something else, or not at all; else None.
    derive asks it of ROOT, ~/.claude and every plan scope. Those are the only paths a rule is ever spelled from: the
    link walk adds no rule, so no name found inside a (hostile) tree reaches the settings file."""
    if GLOB_CHARS.search(path):
        return "a pattern character (* ? [ ] { } ! \\)"
    if "(" in path or ")" in path:
        return "a parenthesis (a rule is spelled Tool(path))"
    if CTRL_CHARS.search(path):
        return "a control character or a line break"
    if END_SPACE.search(path):
        return "a name that ends in a space"
    return None


def _plain(s):
    return s if s.isprintable() else repr(s)


def _climb(p):
    """p, then every folder above it."""
    while True:
        yield p
        q = os.path.dirname(p)
        if q == p:
            return
        p = q


def _anchor(p):
    """What p is, without trusting its spelling: the identity of the deepest folder of p that exists, and the names
    below that (none when p exists)."""
    below = []
    for a in _climb(p):
        ident = _ident(a)
        if ident is not None:
            return ident, tuple(reversed(below))
        below.append(os.path.basename(a))
    return None, tuple(reversed(below))


def _under(p, top):
    """p is top or lies inside it, by file identity (for a part not made yet, by exact name below the last folder that
    exists). inside() also accepts a case variant of the spelling, which is the safe side for a refusal and the wrong
    side here: on a case-sensitive volume ROOT/TOY is not ROOT/toy."""
    want = _anchor(top)
    return want[0] is not None and any(_anchor(a) == want for a in _climb(p))


def link_walk(trees, root_r, mcd, own, cap=None):
    """Reasons a drone could reach past its scopes through a link that already sits in the tree (review-6 M1, rebuilt
    after review-8). `trees` is [(path, write)]. Every entry is read with lstat (os.scandir, follow_symlinks=False) and
    no link is ever followed, so a link loop cannot make the walk recur. The walk only refuses: it adds no rule, so a
    name found in the tree is never spelled into the settings file and the number of rules does not grow with the tree.

    Rules, with CLI_READ_MATCHES_RESOLVED unset (the default; no refusal then depends on which spelling of a path the
    CLI matches a rule against, or on whether it matches case):
      - every tree is walked in full, .git and node_modules included, whatever the case of a name: what refuses is the
        entry on disk, not a spelling of it;
      - a scope that is, or is reached through, a symlink is refused (derive says so in the plan's words);
      - a WRITE tree (a write scope, the unit's own folder) may hold no symlink at all, wherever it points, and no
        regular file with more than one hard link (a write could land in the other name, ~/.zshrc say), except under a
        .git folder (a local clone hard-links its objects; every write into .git is denied by DENY_WRITE_GLOBS);
      - a READ tree may hold a symlink only when it resolves (every hop, by realpath) to a place inside one of the
        unit's read scopes or its own folder, that is, into a tree this same walk reads in full. So whatever such a
        link leads to has been judged too, and a chain of links never leaves what the unit may read anyway. "Inside"
        is decided by file identity (device and inode of each folder above the target), never by spelling. Refused:
        a link that resolves outside the root (dangling or not), into mc/ other than the unit's own folder, to mc/
        itself or a folder holding it, to a place in the root that no read scope covers (toy/x -> ../other), or that
        loops or cannot be resolved.
    With CLI_READ_MATCHES_RESOLVED True (phase 0 has measured that the CLI decides a read on the resolved path alone),
    and only then, two refusals are dropped. This mode has never been run against the real CLI:
      - a READ-tree link that resolves outside the root is tolerated (a venv's bin/python, an `npm link`);
      - a READ walk does not enter a folder named .git or node_modules (any case) below a scope's top, so no link
        under one is judged. A link elsewhere that resolves into such a folder is refused (found by file identity, not
        by name): the walk never read what lies behind it.

    Covered in the default mode: any path without `..` that a drone spells under a read scope ends, as the kernel
    resolves it, inside a read scope or the unit's folder; any such path under a write scope ends inside that scope.
    NOT covered, in either mode:
      - `..` after a link to a folder (toy/self -> toy, then toy/self/../mc/...): safe only if the CLI opens the same
        normalised path it checked. Refusing every read link to a folder would close it;
      - a read scope the plan itself aims at mc/ or the root: other units' folders are then kept from the drone by
        the standing deny rules alone, and whether those match a case variant is unmeasured;
      - a link made after the walk by something other than a drone (a drone has no tool that makes one), and a hard
        link in a read tree (reading it reads the file it names, wherever else that file is listed).
    Fails closed: a folder that cannot be read, or more than `cap` entries in all, is a reason. A folder that vanishes
    mid-walk (FileNotFoundError) is read once more, then skipped: what is gone holds no link."""
    cap = WALK_CAP if cap is None else cap
    relaxed = CLI_READ_MATCHES_RESOLVED is True
    read_tops = [t for t, write in trees if not write] + [own]
    found, extra, count, skipped, aliases = [], [0], [0], set(), []

    def note(text):
        if len(found) < LINK_REASONS_MAX:
            found.append(text)
        else:
            extra[0] += 1

    def rel(p):
        return _plain(os.path.relpath(p, root_r).replace(os.sep, "/"))

    def shown(p):
        return rel(p) if inside(p, root_r) else _plain(p)

    def check_link(p, write):
        if write:
            note("a symlink sits inside a write scope or the unit's folder: %s -> %s (no link may sit where a drone "
                 "writes)" % (rel(p), _plain(_readlink(p))))
            return
        try:
            tgt = _realpath_strict(p)
        except FileNotFoundError:
            tgt = os.path.realpath(p)  # dangling: where it would point once its target exists
        except OSError as e:
            note("a symlink in a read scope %s: %s" % ("loops" if e.errno == errno.ELOOP else
                                                       "cannot be resolved (%s)" % type(e).__name__, rel(p)))
            return
        if inside(mcd, tgt):
            note("a symlink in a read scope resolves to mc/ or a folder holding it: %s -> %s" % (rel(p), shown(tgt)))
        elif inside(tgt, mcd) and not inside(tgt, own):
            note("a symlink in a read scope resolves into mc/: %s -> %s" % (rel(p), rel(tgt)))
        elif not inside(tgt, root_r):
            if not relaxed:
                note("a symlink in a read scope resolves outside the work root: %s -> %s (refused until phase 0 has "
                     "measured how the CLI matches a read through a link)" % (rel(p), _plain(tgt)))
        elif not any(_under(tgt, top) for top in read_tops):
            note("a symlink in a read scope resolves to a place none of the unit's read scopes covers, so what lies "
                 "behind it is not checked: %s -> %s" % (rel(p), rel(tgt)))
        else:
            aliases.append((p, tgt))

    def skips(e):
        """Relaxed mode only: a read walk does not enter this folder. Remembered by identity, for the aliases."""
        if not relaxed or e.name.casefold() not in SKIP_READ_DIRS:
            return False
        st = e.stat(follow_symlinks=False)
        skipped.add((st.st_dev, st.st_ino))
        return True

    try:
        _walk_trees(trees, check_link, note, cap, count, rel, skips)
    except _CapHit:
        found.append("the scopes hold more than %d entries, so the links in them cannot all be checked; narrow the "
                     "unit's scopes" % cap)
    for p, tgt in aliases if skipped else ():  # the skipped folders are all known only once the walk is over
        if any(_ident(a) in skipped for a in _climb(tgt)):
            note("a symlink in a read scope resolves into a folder the read walk does not enter (.git, node_modules), "
                 "so what lies behind it is not checked: %s -> %s" % (rel(p), rel(tgt)))
    if extra[0]:
        found.append("and %d more link findings" % extra[0])
    return found


class _CapHit(Exception):
    pass


def _walk_trees(trees, check_link, note, cap, count, rel, skips):
    seen = set()
    for top, write in trees:
        if (top, write) in seen:
            continue
        seen.add((top, write))
        if os.path.realpath(top) != top:  # never listed: its entries would be judged under a spelling that is an alias
            note("the scope %s is or passes through a symlink (it resolves to %s)"
                 % (rel(top), _plain(os.path.realpath(top))))
            continue
        try:
            st = os.lstat(top)
        except FileNotFoundError:
            continue  # not made yet: nothing sits in it
        except OSError as e:
            note("could not read %s (%s), so the links under it cannot be checked" % (rel(top), type(e).__name__))
            continue
        if not stat.S_ISDIR(st.st_mode):
            if write and stat.S_ISREG(st.st_mode) and st.st_nlink > 1:
                note("a file in a write scope has %d hard links: %s" % (st.st_nlink, rel(top)))
            continue
        stack = [(top, False)]  # (folder, under .git)
        while stack:
            _scan_dir(stack, write, check_link, note, cap, count, rel, skips)


def _scan_dir(stack, write, check_link, note, cap, count, rel, skips):
    d, in_git = stack.pop()
    done = set()
    for _ in range(2):  # a folder deleted mid-walk is read once more (made again, say), then skipped
        try:
            with os.scandir(d) as it:
                for e in it:
                    if e.name in done:
                        continue  # read on the first pass, before the folder went
                    done.add(e.name)
                    count[0] += 1
                    if count[0] > cap:
                        raise _CapHit()
                    try:
                        _entry(e, stack, write, in_git, check_link, note, rel, skips)
                    except FileNotFoundError:
                        pass  # gone since the folder was listed: it holds no link
            return
        except FileNotFoundError:
            continue
        except OSError as e:
            note("could not read the folder %s (%s), so the links under it cannot be checked" % (rel(d), type(e).__name__))
            return


def _entry(e, stack, write, in_git, check_link, note, rel, skips):
    if e.is_symlink():
        check_link(e.path, write)
    elif e.is_dir(follow_symlinks=False):
        if write or not skips(e):
            stack.append((e.path, in_git or e.name.casefold() == ".git"))
    elif write and not in_git and e.is_file(follow_symlinks=False):
        n = e.stat(follow_symlinks=False).st_nlink
        if n > 1:
            note("a file in a write scope has %d hard links: %s" % (n, rel(e.path)))


def _realpath_strict(p):
    """os.path.realpath(p, strict=True) on Python 3.9 too (strict= is 3.10+): FileNotFoundError for a dangling link,
    OSError (ELOOP) for a loop, else the resolved path."""
    if sys.version_info >= (3, 10):
        return os.path.realpath(p, strict=True)
    os.stat(p)                                       # follows the links: a dangling one or a loop raises here
    return os.path.realpath(p)


def _readlink(p):
    try:
        return os.readlink(p)
    except OSError:
        return "?"


# ---------------------------------------------------------------- derive: the launch, from the approved plan only
def derive(plan, st, unit, root):
    """The whole launch of one unit, from the plan whose hash the verified state carries; raises Refused naming every reason."""
    reasons = []
    root_r = os.path.realpath(str(root))
    home = Path.home()
    pm = plan_module()
    if pm is None:
        reasons.append("the plan module (gt_plan.py) was not found, so the plan cannot be checked against the signed state")
    elif pm.plan_hash(plan) != st.get("plan_hash"):
        reasons.append("the plan does not hash to the signed state's plan_hash (edited after it was installed)")
    if not st.get("approved"):
        reasons.append("the plan is not approved by the owner: a drone runs only an approved plan")
    if rule_unsafe(root_r):
        reasons.append("ROOT has %s: the CLI would not read its rules as written" % rule_unsafe(root_r))
    if inside(home, root_r):
        reasons.append("ROOT is HOME or contains HOME")
    if inside(root_r, home / ".claude"):
        reasons.append("ROOT lies inside ~/.claude")
    claude_dirs = list(dict.fromkeys([os.path.join(os.path.realpath(str(home)), ".claude"),
                                      os.path.realpath(str(home / ".claude"))]))  # as spelled under HOME, and as resolved
    if inside(home / ".claude", root_r):  # review-5: a ~/.claude symlink into the work root
        reasons.append("~/.claude resolves inside the work root (%s): a drone could write Claude Code's own settings"
                       % claude_dirs[-1])
    if inside(home / ".claude.json", root_r):  # review-6: the same for ~/.claude.json, Claude Code's own config file
        reasons.append("~/.claude.json resolves inside the work root (%s): a drone could write Claude Code's own config"
                       % os.path.realpath(str(home / ".claude.json")))
    for cd in claude_dirs:
        if rule_unsafe(cd):
            reasons.append("~/.claude resolves to %s, which has %s: its deny rule would not be read as written"
                           % (_plain(cd), rule_unsafe(cd)))
    for c in MC.plan_commands(root, plan):
        reasons.append("nothing P2 runs may execute a file: %s" % c)
    u = next((x for x in plan.get("units", []) if x.get("id") == unit), None)
    if u is None or unit not in st.get("units", {}):
        raise Refused(reasons + ["no unit %s in the plan" % unit], 2)
    tools = [t for t in u.get("tools", [])]
    bad = [t for t in tools if t not in ALLOWED_TOOLS]
    if bad:
        reasons.append("tools a drone may not have in P2 (only %s; no Bash of any kind): %s" % (", ".join(ALLOWED_TOOLS), bad))
    scope = u.get("scope", {})
    reads_abs = []
    for p in scope.get("paths", []):  # read scopes: under ROOT, and nothing a rule could be misread on (review-4 B1)
        if rule_unsafe(p):
            reasons.append("scope path %s has %s" % (_plain(p), rule_unsafe(p)))
            continue
        try:
            ra = os.path.normpath(os.path.join(root_r, MC.rel_to_root(root_r, p)))
        except ValueError as e:
            reasons.append(str(e))
            continue
        if not inside(ra, root_r):  # review-5: through a symlink that exists now, or a ../
            reasons.append("scope path %s resolves outside the work root: %s" % (p, os.path.realpath(ra)))
            continue
        if os.path.realpath(ra) != ra:  # review-8: its rule would name the link, the drone would read another place
            reasons.append("scope path %s is or passes through a symlink (it resolves to %s): a read scope names the "
                           "folder itself" % (p, os.path.relpath(os.path.realpath(ra), root_r).replace(os.sep, "/")))
            continue
        reads_abs.append(ra)
    # write scopes: no pattern, no control path, no protected name, no code P2 runs (realpath + casefold, and file identity)
    mcd = os.path.join(root_r, "mc")
    ctl = [root_r, mcd, os.path.join(mcd, "units"), os.path.join(mcd, "gates")] + \
          [os.path.join(mcd, f) for f in ("state.json", "plan.json", "ledger.md", "l1.json", ".lock")]
    gates_cf = _cf(os.path.join(mcd, "gates"))
    cps = code_paths(pm)
    writes_abs = []
    for w in scope.get("writes", []):
        if rule_unsafe(w):
            reasons.append("write scope %s has %s" % (_plain(w), rule_unsafe(w)))
            continue
        try:
            rel = MC.rel_to_root(root_r, w)
        except ValueError as e:
            reasons.append(str(e))
            continue
        wa = os.path.normpath(os.path.join(root_r, rel))
        if not inside(wa, root_r):  # review-5: through a symlink that exists now, or a ../
            reasons.append("write scope %s resolves outside the work root: %s" % (w, os.path.realpath(wa)))
            continue
        wcf = _cf(wa)
        writes_abs.append(wa)
        if os.path.realpath(wa) != wa:  # review-6: the names below are checked as spelled, so none may be a link
            reasons.append("write scope %s is or passes through a symlink (it resolves to %s): no link may sit where "
                           "a drone writes" % (w, os.path.relpath(os.path.realpath(wa), root_r).replace(os.sep, "/")))
        hit = [os.path.relpath(c, root_r).replace(os.sep, "/") for c in ctl if inside(c, wa)]
        if hit:
            reasons.append("write scope %s contains a control path: %s" % (w, ", ".join(hit)))
        elif inside(wa, os.path.join(mcd, "units")):
            reasons.append("write scope %s lies under mc/units (another unit's folder)" % w)
        elif os.path.dirname(wcf) == gates_cf and GATE_RECORD_RE.match(os.path.basename(wcf)):
            reasons.append("write scope %s is a gate record name (mc/gates/G<n>-<i>-<r>.md)" % w)
        names = [part for part in os.path.relpath(wa, root_r).split(os.sep) if part.casefold() in PLANTED_NAMES]
        if names:
            reasons.append("write scope %s names a file git or Claude Code loads or runs: %s" % (w, ", ".join(names)))
        for p in cps:
            if inside(p, wa) or inside(wa, p):
                reasons.append("write scope %s covers code P2 runs or imports: %s" % (w, p))
                break
    prof = u.get("profile") or {}
    model = prof.get("model") if isinstance(prof.get("model"), str) else ""
    env_extra = {}
    if prof.get("backend") == "local":
        sf = prof.get("settings_file") or ""
        sfa = os.path.realpath(os.path.expanduser(sf)) if sf else ""
        if not sf or not inside(sfa, mc_home()):
            reasons.append("a local unit's profile must lie in ~/.claude/golden-thread/mc/")
        else:
            try:
                env, pmodel = load_local_env(sfa)
                off = sorted(k for k in env if k not in LOCAL_KEYS)
                if off:
                    reasons.append("the local profile sets keys a drone may not get: %s" % ", ".join(off))
                elif pmodel and pmodel != model:
                    reasons.append("the unit's model is not the local profile's ANTHROPIC_MODEL")
                else:
                    env_extra = env
            except ValueError as e:
                reasons.append(str(e))
    elif prof.get("backend") != "claude":
        reasons.append("profile.backend must be claude or local")
    if not model:
        reasons.append("the unit names no model")
    own = os.path.join(mcd, "units", unit)
    if not inside(own, root_r):  # its own folder is a read and write scope too
        reasons.append("the unit's folder mc/units/%s resolves outside the work root: %s" % (unit, os.path.realpath(own)))
    elif os.path.realpath(own) != own:
        reasons.append("the unit's folder mc/units/%s is or passes through a symlink (it resolves to %s)"
                       % (unit, os.path.relpath(os.path.realpath(own), root_r).replace(os.sep, "/")))
    # review-6 M1: a link already inside a scope (work/a/cfg -> ~/.zshrc, work/a/x -> ~/.claude) passes every check
    # above, which looks only at the scope's own path; walk each tree, never following a link
    clean_writes = [wa for wa in writes_abs if os.path.realpath(wa) == wa and inside(wa, root_r)]
    trees = [(ra, False) for ra in reads_abs] + [(wa, True) for wa in clean_writes]
    if inside(own, root_r) and os.path.realpath(own) == own:
        trees.append((own, True))
    reasons += link_walk(trees, root_r, mcd, own)  # it only refuses: no rule is ever spelled from a name in a tree
    if reasons:
        raise Refused(reasons)
    run_tools = list(dict.fromkeys(tools + ["Write"]))
    allow = [rule("Read", ra, tree=True) for ra in reads_abs]
    # S2 H1 (measured on claude 2.1.330): the CLI checks the Write tool against Edit rules and ignores Write(path) allow
    # rules, so every place a drone may write gets an Edit rule; the Write rule is kept beside it where Write is listed.
    # The Edit tool itself is offered only when the unit lists it (--tools), so an Edit rule widens no tool.
    for wa in writes_abs:
        if "Edit" in tools or "Write" in tools:
            allow += [rule("Edit", wa), rule("Edit", wa, tree=True)]
        if "Write" in tools:
            allow += [rule("Write", wa), rule("Write", wa, tree=True)]
    allow += [rule("Read", own, tree=True), rule("Edit", own, tree=True), rule("Write", own, tree=True)]
    deny = [rule(t, root_r + g) for g in DENY_WRITE_GLOBS for t in ("Edit", "Write")]
    deny += [rule(t, cd, tree=True) for cd in claude_dirs for t in ("Read", "Edit", "Write")]
    deps = set(u.get("depends_on", []))
    deny += [rule("Read", os.path.join(mcd, "units", x["id"]), tree=True) for x in plan["units"]
             if x["id"] != unit and x["id"] not in deps]
    deny = list(dict.fromkeys(deny))
    return {"unit": unit, "tools": run_tools, "allow": list(dict.fromkeys(allow)), "deny": deny, "model": model,
            "cwd": own, "env_extra": env_extra, "writes": writes_abs, "root": root_r}


def build_prompt(root, plan, u, iteration):
    """Two fixed lines, then gt_mc's own rendering of the task from the verified plan; task.md is never opened (m12)."""
    root_r = os.path.realpath(str(root))
    return ("Work root: %s\nResult file: %s\n\n" % (root_r, os.path.join(root_r, "mc", "units", u["id"], "result.md"))
            + MC.render_task(plan, u, iteration))


def child_env(extra=None):
    """The fixed names from the caller, a constant PATH, RUN's three additions, and a local unit's listed keys."""
    env = {k: os.environ[k] for k in BASE_ENV if os.environ.get(k)}
    env["HOME"] = str(Path.home())
    env["PATH"] = child_path()
    env.update(CLI_ENV_ADDITIONS)
    env.update({k: v for k, v in (extra or {}).items() if k in LOCAL_KEYS})
    return env


def projected_caps(st, unit):
    """drone_attach's reservation, read ahead: (cap_usd floored to cents, cap_turns)."""
    s = st["units"][unit]
    reserved = sum(float(v["drone"].get("cap_usd", 0)) for k, v in st["units"].items() if k != unit and MC.busy(st, k))
    left = min(float(s["max_usd"]) - float(s["usd"]), float(st["budget"]["max_usd"]) - float(st["spent_usd"]) - reserved)
    return floor_cents(left), int(s["max_turns"]) - int(s["turns"])


# ---------------------------------------------------------------- figures, outcome, planted walk (shared by supervisor and reconcile)
def figures(events, cap_usd):
    """(usd, turns, estimated): turns summed and the largest cost over result lines; no result line after the prompt was
    sent charges the reserved cap, flagged estimated; no prompt_sent line charges nothing."""
    results = [e for e in events if e.get("kind") == "result"]
    sent = any(e.get("kind") == "prompt_sent" for e in events)
    costs = [e["cost"] for e in results if _cost(e.get("cost")) is not None]
    if results and costs:
        return round(max(float(c) for c in costs), 6), sum(_turns(e.get("num_turns")) for e in results), False
    if results or sent:
        return round(float(cap_usd), 6), sum(_turns(e.get("num_turns")) for e in results), True
    return 0.0, 0, False


TOKENS_MAX = 1e12   # gt_mc refuses a larger figure


def tokens_of(events):
    """What drone_end charges in token-equivalents, failing closed as figures() does for usd: the largest tokens_eq over
    the result lines (a session's usage is cumulative, as its cost is); None (unknown: gt_mc charges the rest of the unit's
    token cap) when any result line has no finite figure in range, or when the prompt was sent and no result line came;
    0.0 when nothing was sent."""
    results = [e for e in events if e.get("kind") == "result"]
    if not results:
        return None if any(e.get("kind") == "prompt_sent" for e in events) else 0.0
    vals = []
    for e in results:
        v = e.get("tokens_eq")
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= TOKENS_MAX:  # NaN fails too
            return None
        vals.append(float(v))
    return round(max(vals), 1)


def outcome_of(kill_reason, results, exit_code):
    """`success` only when not killed, the last result line is subtype success and not an error, and the child exited 0."""
    if kill_reason:
        return "killed:" + kill_reason
    if not results:
        return "no_result" if exit_code == 0 else "crashed:%s" % exit_code
    last = results[-1]
    if last.get("subtype") != "success" or last.get("is_error"):
        return "result:" + (last.get("subtype") or "unknown")
    if exit_code != 0:
        return "exit:%s" % exit_code
    return "success"


def planted_walk(root, plan, unit, since):
    """Anything changed since the unit started, under its write scopes and its own folder (.git folders included), whose
    path has a component that casefolds to a name Claude Code or git would load or run (M3). Paths relative to ROOT."""
    root_r = os.path.realpath(str(root))
    u = next((x for x in plan["units"] if x["id"] == unit), None)
    targets = [os.path.join(root_r, "mc", "units", unit)]
    for w in (u or {}).get("scope", {}).get("writes", []):
        try:
            targets.append(os.path.normpath(os.path.join(root_r, MC.rel_to_root(root_r, w))))
        except ValueError:
            continue
    hits = set()

    def check(p):
        rel = os.path.relpath(p, root_r).replace(os.sep, "/")
        if any(part.casefold() in PLANTED_NAMES for part in rel.split("/")):
            try:
                if os.lstat(p).st_mtime >= float(since) - 1:
                    hits.add(rel)
            except OSError:
                pass
    for t in targets:
        if os.path.lexists(t) and not os.path.isdir(t):
            check(t)
            continue
        for dp, dn, fn in os.walk(t):
            for n in dn + fn:
                check(os.path.join(dp, n))
    return sorted(hits)[:50]


def end_with_retry(call, clock=time.monotonic, sleep=time.sleep, limit=END_RETRY_SECONDS, tick=TICK):
    """drone_end, retried while the root lock is busy, for at most `limit` seconds (m7); None when it never landed."""
    t0 = clock()
    while True:
        code, body = call()
        if not (code == 2 and body.get("lock_busy")):
            return code, body
        if clock() - t0 >= limit:
            return None
        sleep(tick)


# ---------------------------------------------------------------- reconcile
def reconcile(root):
    """First step of every command, holding no lock: a live row whose supervisor is gone is ended with the figures of its
    meter. Its claude is killed first, when the recorded pid is alive with its recorded start time. Returns notes."""
    notes = []
    st, plan = locked_read(root)
    for uid in MC.busy_units(st):
        row = st["units"][uid]["drone"]
        sup = liveness(row.get("pid"), row.get("pid_start"))
        if sup == "alive":
            continue
        if sup == "unknown":
            notes.append("could not read the process table: the drone of %s was left alone" % uid)
            continue
        run = run_folder(root, uid, row["run_id"])
        child = read_json(run / "child.json") or {}
        if child.get("pid"):
            cl = liveness(child["pid"], child.get("start"))
            if cl == "unknown":
                notes.append("could not read the process table: the claude of %s was left alone" % uid)
                continue
            if cl == "alive":
                kill_recorded(child["pid"], child.get("start"))
                notes.append("killed the orphaned claude of %s (pid %s)" % (uid, child["pid"]))
        evs = read_meter(run / "meter.jsonl")
        usd, turns, est = figures(evs, row.get("cap_usd", 0))
        planted = planted_walk(root, plan, uid, st["units"][uid].get("started_at", 0))
        code, body = MC.drone_end(root, uid, row["run_id"], usd, turns, "supervisor_lost", est, planted, wait=LOCK_WAIT,
                                  tokens_eq=tokens_of(evs))
        notes.append("ended the drone row of %s (its supervisor is gone): %s" % (
            uid, "charged %.4f usd, %d turns%s" % (usd, turns, ", estimated" if est else "") if landed((code, body))
            else "not ended: " + "; ".join(body_reasons(body))))
    return notes


# ---------------------------------------------------------------- start
def precheck(st, plan, root, unit):
    if unit not in st.get("units", {}):
        raise Refused("no unit %s in this run" % unit, 2)
    if st.get("stops"):
        raise Refused("a stop is open (%s); only the owner can clear it" % ", ".join(x["id"] for x in st["stops"]), 3,
                      {"escalate": "stop_open"})
    if MC.busy(st, unit):
        raise Refused("unit %s has a live drone; %s" % (unit, MC.BUSY_HINT))
    derive(plan, st, unit, root)
    c = claude_path()
    if not (c.is_file() and os.access(str(c), os.X_OK)):
        raise Refused("no claude at %s (the only path a drone is started from)" % c)
    cap_usd, cap_turns = projected_caps(st, unit)
    if cap_usd < 0.01:
        raise Refused("the reservation leaves %s usd for %s (unit and plan left, less live drones' caps); a revised plan "
                      "with a higher unit budget is the route on" % (cap_text(max(cap_usd, 0)), unit))
    if cap_turns <= 0:
        raise Refused("unit %s has no turns left; a revised plan with a higher unit budget is the route on" % unit)
    try:  # review-5: drone_attach refuses the same thing, but only after `gt_mc start` has spent an attempt
        in_use = MC.overlapping_roots_in_use(root)
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise Refused("could not read the work-root records (%s: %s)" % (type(e).__name__, e))
    if in_use:
        raise Refused("a gt_mc command runs now under an overlapping work root (its lock is held): %s; start again when it "
                      "has finished" % ", ".join(in_use[:3]))


def wait_attach(run, proc):
    end = time.time() + ATTACH_WAIT
    while time.time() < end:
        j = read_json(run / "attach.json")
        if j is not None:
            return j
        if proc.poll() is not None:
            return read_json(run / "attach.json") or {"ok": False, "reasons": [
                "the supervisor exited before it attached (exit %s)" % proc.returncode]}
        time.sleep(0.05)
    return None


def cmd_start(root, unit):
    notes = reconcile(root)
    lk = spawn_lock()
    try:
        lk.__enter__()
    except TimeoutError:
        raise Refused("another start held the machine's spawn lock for %d s" % SPAWN_WAIT)
    try:
        st, plan = locked_read(root)
        precheck(st, plan, root, unit)
        window_precheck(st, plan, unit, root)  # D2: before `gt_mc start` spends an attempt
        n = machine_count()
        if n >= MACHINE_CAP:
            raise Refused("the machine cap: %d drones run on this machine (at most %d)" % (n, MACHINE_CAP))
        code, body, lines = mc("start", root, unit)
        if code != 0:
            if body.get("root_busy"):
                raise Refused("root busy: another gt_mc command held the lock for %d s" % LOCK_WAIT, 1, {"root_busy": True})
            raise Refused(body_reasons(body), code if code in (1, 2, 3) else 1,
                          {k: body[k] for k in ("escalate", "stops") if k in body})
        run_id = None
        try:
            st, plan = locked_read(root)
            run_id = MC.run_id_of(st["units"][unit])
            run = run_folder(root, unit, run_id)
            make_private_dirs(run)
            env = {k: v for k, v in child_env().items() if k in BASE_ENV or k == "PATH"}
            for k in ("GT_UNLOCK_HOME", "GT_UNLOCK_TEST_SERVER_PID"):  # a relocated (test) unlock authority: the client
                if os.environ.get(k):                                # honours them only while the real home's unlock is
                    env[k] = os.environ[k]                           # off, and gt_anchor drops them in a real home
            proc = subprocess.Popen([sys.executable, "-I", str(SELF), "_supervise", str(root), unit, run_id],
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    start_new_session=True, cwd=str(run), env=env)
        except (Refused, OSError) as e:
            reasons = e.reasons if isinstance(e, Refused) else ["could not start the supervisor: %s" % e]
            if run_id:
                MC.drone_fail(root, unit, run_id, wait=LOCK_WAIT)
                reasons.append("unit %s was ended as failed (no drone ran)" % unit)
            else:
                reasons.append("unit %s is running with no drone: `gt_drone.py stop ROOT %s` ends it" % (unit, unit))
            raise Refused(reasons)
        att = wait_attach(run, proc)
    finally:
        lk.__exit__(None, None, None)
    if att is None:  # no answer in 60 s: end the supervisor (never with SIGKILL) and the unit
        try:
            proc.terminate()
            proc.wait(5)
        except (OSError, subprocess.TimeoutExpired):
            pass
        att = {"ok": False, "reasons": ["the supervisor did not attach within %d s" % ATTACH_WAIT]}
    if not att.get("ok"):
        fcode, fbody = MC.drone_fail(root, unit, run_id, wait=LOCK_WAIT)
        if fcode != 0 and any("live drone" in r for r in body_reasons(fbody)):  # it attached meanwhile
            att2 = read_json(run / "attach.json") or {}
            if not att2.get("ok"):
                raise Refused(list(att.get("reasons") or ["refused"]) + ["a drone row of %s is live; %s" % (unit, MC.BUSY_HINT)],
                              1, {"unit": unit, "run_id": run_id})
            att = att2
        elif fcode not in (0, 3):
            raise Refused(list(att.get("reasons") or ["refused"]) + ["the unit could not be ended: %s" % "; ".join(
                body_reasons(fbody)), "`gt_drone.py stop ROOT %s` ends it" % unit], 1, {"unit": unit, "run_id": run_id})
        else:
            reasons = list(att.get("reasons") or ["refused"])
            raise Refused(reasons + ["unit %s ended as %s; no claude ran" % (unit, fbody.get("status", "failed"))],
                          3 if fcode == 3 else 1, {"unit": unit, "run_id": run_id, "stops_raised": fbody.get("stops_raised", [])})
    lines = ["PASS  drone attached: unit %s, run %s, cap %s usd, %s turns, model %s" % (
        unit, run_id, att.get("cap_usd_text", "?"), att.get("cap_turns", "?"), att.get("model", "?")), LIMIT_A2] + \
        ["note  " + n for n in notes]
    return emit(True, lines, {"unit": unit, "run_id": run_id, "cap_usd": att.get("cap_usd_text"), "cap_turns": att.get("cap_turns"),
                              "model": att.get("model"), "supervisor_pid": proc.pid, "run_folder": str(run),
                              "limits": [LIMIT_A2], "notes": notes}, 0)


# ---------------------------------------------------------------- the supervisor
def poll_state(root, unit, run_id, mismatches):
    """(kill reason or None, consecutive head mismatches): the lock-free 5 s read."""
    try:
        st = MC.read_state(root, latest=False)
        if st is None:
            return "state_missing", mismatches
        head = (MC.read(MC.head_path(root)) or "").strip()
        if st.get("stops"):
            return "stop_open", mismatches
        s = st["units"][unit]
        row = s.get("drone")
        if not isinstance(row, dict) or row.get("ended") or row.get("run_id") != run_id:
            return "row_lost", mismatches
        if s.get("status") != "running":
            return "not_running", mismatches
        if head != st["mac"]:
            mismatches += 1
            return ("not_latest" if mismatches >= 2 else None), mismatches
        return None, 0
    except Exception:  # any read failure kills: a drone never outlives a state nobody can read
        return "state_unreadable", mismatches


class Meter:
    def __init__(self, path):
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0), 0o600)
        self.f = os.fdopen(fd, "a", encoding="utf-8", newline="\n")

    def write(self, **ev):
        ev.setdefault("t", round(time.time(), 3))
        self.f.write(json.dumps(ev, sort_keys=True) + "\n")
        self.f.flush()


def _err_reader(stream, seen):
    """Drain the child's stderr so it never blocks; keep nothing but whether CLI_MODE_FORCED_MARK appeared."""
    tail, n = b"", len(CLI_MODE_FORCED_MARK)
    mask = getattr(signal, "pthread_sigmask", None)
    if mask is not None:
        mask(signal.SIG_BLOCK, set(SIGNALS))  # as _reader: signals go to the main thread
    try:
        while True:
            chunk = stream.read1(4096) if hasattr(stream, "read1") else stream.read(4096)
            if not chunk:
                break
            if not seen and CLI_MODE_FORCED_MARK in tail + chunk:
                seen.append(True)
            tail = (tail + chunk)[-n:]
    except (OSError, ValueError):
        pass


def _reader(stream, q):
    mask = getattr(signal, "pthread_sigmask", None)
    if mask is not None:
        mask(signal.SIG_BLOCK, set(SIGNALS))  # signals go to the main thread, whose handlers only set the flag
    try:
        for chunk in iter(lambda: stream.readline(1 << 20), b""):
            q.put(chunk)
    except (OSError, ValueError):
        pass
    q.put(None)


def kill_child(proc):
    """The supervisor's own child: SIGTERM, 2 s, SIGKILL."""
    with contextlib.suppress(OSError, ValueError):
        proc.stdin.close()
    if proc.poll() is None:
        with contextlib.suppress(OSError):
            proc.terminate()
        try:
            proc.wait(KILL_GRACE)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(OSError):
                proc.kill()
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(5)


def window_kill(window, proc, cstart, run):
    """D2 (1.3, 2.3, 3.3): the ward's kill at a window close or the slot's deadline. gt_anchor.kill_tree_and_folder
    kills claude's whole tree (start times checked) and every process working in the run folder; this supervisor works
    there too and is never killed by it (gt_anchor never kills its own process). The slot is marked killed, and the
    supervisor then acts as a closer (close_if_due): an expired window or a gone anchor is marked closed and its
    record dropped. The drone row is ended by finish(), which settles the slot with what is known."""
    ANC, wid, sid = window[0], window[1], window[3]
    with contextlib.suppress(OSError, ValueError):
        proc.stdin.close()
    try:
        ANC.kill_tree_and_folder(proc.pid, cstart, str(run))
    except Exception:  # noqa: BLE001 -- the direct kill below still runs
        pass
    kill_child(proc)
    for call in (lambda: ANC.mark_killed(sid, wid), lambda: ANC.close_if_due(wid)):
        try:
            call()
        except Exception:  # noqa: BLE001 -- the next closer or sweep does it
            pass


def supervise(root, unit, run_id):
    run = run_folder(root, unit, run_id)
    att = run / "attach.json"
    if not run.is_dir() or att.exists():
        return 1, "the run folder does not exist or already has an attach record"

    def refuse(reasons):
        write_private(att, json.dumps({"ok": False, "reasons": list(reasons)[:10]}))
        return 1, "; ".join(reasons)
    try:
        st, plan = locked_read(root)
        d = derive(plan, st, unit, root)
        # review-5: the cap holds for a supervisor that no `start` launched, too. It is SOFT here: the supervisor takes no
        # spawn lock (its own `start` holds it until this supervisor attaches, so taking it would deadlock), so two
        # supervisors launched by hand at the same moment can both pass. `start` holds the lock and is the hard cap.
        n = len(machine_folders() | {str(run)})
        if n > MACHINE_CAP:
            raise Refused("the machine cap: %d drones would run on this machine with this one (at most %d)" % (n, MACHINE_CAP))
    except Refused as e:
        return refuse(e.reasons)
    if FLAG:
        return refuse(["a signal arrived before the attach"])
    me = started(os.getpid())
    if not me:
        return refuse(["could not read this process's start time"])
    # D2 (3.3): the binding check. reserve() is the hard cap for a supervisor started by hand too: the run window,
    # its confirmation by the unlock authority, the window's parallel cap and budget, and for plan writes one launch of
    # an approved grant, consumed here.
    ANC = anchor()
    u = next(x for x in plan["units"] if x["id"] == unit)
    toks = drone_tokens(u, d["writes"])
    w = ANC.read_window() or {}
    grant = None
    if [t for t in toks if t.endswith(":plan")] and ANC.window_ok():
        g = ANC.usable_grant(st.get("plan_hash"), w.get("window_id"), unit, root=str(root))
        grant = g["id"] if g else None
    proj_usd, _pt = projected_caps(st, unit)
    wall_left = float(st["started_at"]) + float(st["budget"]["max_wall_minutes"]) * 60 - time.time()
    try:
        slot = ANC.reserve("drone", "%s:%s" % (str(st.get("plan_hash"))[:12], unit), toks, max(proj_usd, 0.0),
                         max(wall_left, 1.0), grant_id=grant, plan_hash=st.get("plan_hash"), unit=unit,
                         round_=round_of(st, unit), attempt=int(st["units"][unit].get("attempts", 0)), root=str(root))
    except ANC.Refused as e:
        return refuse(["the run window refused this drone: %s" % e])
    code, body = MC.drone_attach(str(root), unit, run_id, os.getpid(), me, wait=LOCK_WAIT,
                                 window_id=slot["window_id"], slot_id=slot["slot_id"])
    if code != 0:
        ANC.release(slot["slot_id"], 0.0, window_id=slot["window_id"])
        return refuse(body_reasons(body))
    cap_usd, cap_turns = float(body["cap_usd"]), int(body["cap_turns"])
    cap_usd = min(cap_usd, floor_cents(slot["budget_usd"]))  # the CLI budget: min(unit left, b)
    s = st["units"][unit]
    meter = Meter(run / "meter.jsonl")
    write_private(run / "settings.json", json.dumps(settings_doc(d["allow"], d["deny"]), indent=1))
    write_private(att, json.dumps({"ok": True, "cap_usd": cap_usd, "cap_usd_text": cap_text(cap_usd), "cap_turns": cap_turns,
                                   "model": d["model"], "pid": os.getpid()}))
    meter.write(kind="attached", cap_usd=cap_usd, cap_turns=cap_turns)

    aud = []  # [(journal module, audit id)] once the command journal holds this drone's begin record

    def finish(outcome, usd, turns, estimated, tokens=0.0):
        try:  # D2: settle the slot with what the drone cost (b when nothing is known)
            ANC.release(slot["slot_id"], usd, window_id=slot["window_id"])
        except Exception:  # noqa: BLE001 -- the sweep charges b if this is lost
            pass
        if aud:  # the end record of the journaled launch (a lost one is never a crash: the drone row is what must end)
            try:
                aud[0][0].finish(aud[0][1], "ok" if outcome == "success" else
                                 ("cancelled" if outcome == "not started" or outcome.startswith("killed:") else "failed"),
                                 exit_code=None, detail=outcome)
            except Exception:  # noqa: BLE001
                pass
            aud.clear()
        planted = planted_walk(root, plan, unit, s.get("started_at", 0))
        got = end_with_retry(lambda: MC.drone_end(str(root), unit, run_id, usd, turns, outcome, estimated, planted, wait=1,
                                                  tokens_eq=tokens))
        charged = landed(got)
        meter.write(kind="end", outcome=outcome, usd=usd, turns=turns, estimated=estimated, planted=len(planted),
                    charged=charged, end_code=None if got is None else got[0], tokens_eq=tokens)
        meter.f.close()
        return 0 if charged else 1, outcome
    if FLAG:
        return finish("not started", 0.0, 0, False)
    if [t for t in toks if t.endswith(":plan")]:
        try:  # D2 (5): the write scopes copied before the spawn; a failed checkpoint still counts the launch
            ck = ANC.checkpoint(slot["window_id"], unit, d["writes"],   # the slot kept reserved while it copies
                                keepalive=lambda: ANC.refresh_slot(slot["slot_id"], slot["window_id"]))
            meter.write(kind="checkpoint", n=ck["n"], files=ck["files"], bytes=ck["bytes"])
        except ANC.Refused as e:
            meter.write(kind="checkpoint_refused", reason=str(e)[:200])
            return finish("not started", 0.0, 0, False)
    Path(d["cwd"]).mkdir(parents=True, exist_ok=True)
    argv = cli_argv(claude_path(), run, d["tools"], d["model"], cap_usd, cap_turns)
    try:  # owner, 2026-11-14: every command gt runs is journaled first (gt_exec_audit, surface mc), and fails closed
        A = _load("gt_exec_audit_for_drone", "gt_exec_audit.py")
        rk = root_key(root)[:12]
        aud.append((A, A.begin("mc", {"session_id": "mc-drone:%s:%s" % (rk, run_id)}, "mc drone",
                               {"method": "none", "approver": "mc plan unit %s" % unit},
                               build_prompt(root, plan, u, st.get("iteration", 0)), argv, d["cwd"],
                               ref="mc-root:%s unit %s run %s" % (rk, unit, run_id))))
    except Exception:  # noqa: BLE001 -- AuditUnavailable, AuditRefused, an import failure: no claude starts
        return finish("not started", 0.0, 0, False)
    try:
        proc = subprocess.Popen(argv, cwd=d["cwd"], env=child_env(d["env_extra"]), stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    except OSError:
        return finish("not started", 0.0, 0, False)
    proc.gt_mode_forced = []  # S2 M1: stderr is read and dropped; only the fixed mark is kept (no text)
    proc.gt_err_thread = threading.Thread(target=_err_reader, args=(proc.stderr, proc.gt_mode_forced), daemon=True)
    proc.gt_err_thread.start()
    sent = []
    try:
        ANC.attach(slot["slot_id"], os.getpid(), me, proc.pid, started(proc.pid) or "", str(run),
                 window_id=slot["window_id"])
    except Exception as e:  # noqa: BLE001 -- an unrecorded worker must not run
        kill_child(proc)
        meter.write(kind="kill", reason="attach_failed", why=("%s: %s" % (type(e).__name__, e))[:200])
        return finish("not started", 0.0, 0, False)
    try:
        return _drive(root, unit, run_id, run, st, plan, u, proc, meter, cap_usd, finish, sent,
                      window=(ANC, slot["window_id"], slot["deadline"], slot["slot_id"]))
    except Exception:  # whatever went wrong here, the child does not outlive the supervisor and the row is ended
        kill_child(proc)
        meter.write(kind="kill", reason="supervisor_error")
        return finish("killed:supervisor_error", cap_usd if sent else 0.0, 0, bool(sent), None if sent else 0.0)


def _drive(root, unit, run_id, run, st, plan, u, proc, meter, cap_usd, finish, sent, window=None):
    cstart = started(proc.pid)
    if not cstart:  # a claude nobody could match later must not run: kill it now (review-4 m1)
        kill_child(proc)
        meter.write(kind="kill", reason="no_start_time")
        return finish("not started", 0.0, 0, False)
    write_private(run / "child.json", json.dumps({"pid": proc.pid, "start": cstart}))
    if FLAG:
        kill_child(proc)
        return finish("not started", 0.0, 0, False)
    reason, _ = poll_state(root, unit, run_id, 0)  # one poll just before the prompt: a stop that is already open costs nothing
    if reason:
        kill_child(proc)
        meter.write(kind="kill", reason=reason)
        return finish("not started", 0.0, 0, False)
    meter.write(kind="prompt_sent")  # before the prompt, so a crash after it is charged (m6)
    sent.append(True)
    try:
        proc.stdin.write((json.dumps(user_message(build_prompt(root, plan, u, st.get("iteration", 0)))) + "\n").encode())
        proc.stdin.flush()
    except (OSError, ValueError):
        pass
    q = queue.Queue()
    threading.Thread(target=_reader, args=(proc.stdout, q), daemon=True).start()
    deadline = float(st["started_at"]) + float(st["budget"]["max_wall_minutes"]) * 60
    if window is not None:
        deadline = min(deadline, float(window[2]))  # D2: never past the run window's end or the slot's deadline
    buf, total, eof, results = b"", 0, False, []
    kill_reason, result_at, exited_at, mismatches = None, None, None, 0
    next_poll = time.time() + POLL_SECONDS
    while True:
        items = []
        try:
            items.append(q.get(timeout=TICK))
            while True:
                items.append(q.get_nowait())
        except queue.Empty:
            pass
        for it in items:
            if it is None:
                eof = True
                continue
            total += len(it)
            buf += it
            if buf.endswith(b"\n") or len(buf) > OUT_CAP:
                try:
                    obj = json.loads(buf.decode("utf-8", "replace"))
                except ValueError:
                    obj = None
                buf = b""
                for ev in meter_events(obj):
                    meter.write(**ev)
                    if ev["kind"] == "result":
                        results.append(ev)
                        if result_at is None:
                            result_at = time.time()
                            with contextlib.suppress(OSError, ValueError):
                                proc.stdin.close()  # Q6: one prompt, one result; the child ends when stdin closes
        now = time.time()
        if kill_reason is None:
            reason = None
            if total > OUT_CAP:
                reason = "stdout_limit"
            elif FLAG:
                reason = "signal"
            elif now >= deadline:
                reason = "deadline"
            elif result_at is not None and proc.poll() is None and now - result_at > EXIT_GRACE:
                reason = "no_exit_after_result"
            elif now >= next_poll:
                next_poll = now + POLL_SECONDS
                reason, mismatches = poll_state(root, unit, run_id, mismatches)
                if reason is None and window is not None and not window[0].window_ok(window[1]):
                    reason = "window_closed"  # D2: the run window closed (owner, end time, anchor gone)
            if reason:
                kill_reason = reason
                meter.write(kind="kill", reason=reason)
                if window is not None and reason in ("window_closed", "deadline"):
                    window_kill(window, proc, cstart, run)
                else:
                    kill_child(proc)
        if proc.poll() is not None:
            exited_at = exited_at or now
            if eof or now - exited_at > 2:
                break
    meter.write(kind="child_exit", code=proc.returncode)
    if getattr(proc, "gt_err_thread", None):
        proc.gt_err_thread.join(2)
    if getattr(proc, "gt_mode_forced", None):
        meter.write(kind="cli_mode_forced")  # S2 M1: the CLI said it ignored --permission-mode (fixed text only)
    if kill_reason is None and window is not None and proc.returncode != 0:
        try:  # re-check N6: the close's sweep killed claude before this poll saw the window close: it was the window
            if not window[0].window_ok(window[1]):
                kill_reason = "window_closed"
                meter.write(kind="kill", reason=kill_reason, by="sweep")
        except Exception:  # noqa: BLE001 -- unknown: the exit code stands
            pass
    usd, turns, est = figures([{"kind": "prompt_sent"}] + results, cap_usd)
    return finish(outcome_of(kill_reason, results, proc.returncode), usd, turns, est, tokens_of([{"kind": "prompt_sent"}] + results))


# ---------------------------------------------------------------- stop and list
def wait_row_end(root, unit, run_id, seconds):
    end = time.time() + seconds
    while time.time() < end:
        try:
            st = MC.read_state(root, latest=False)
            row = st["units"][unit].get("drone") or {}
            if row.get("run_id") != run_id or row.get("ended"):
                return True
        except Exception:
            pass
        time.sleep(0.2)
    return False


def stop_unit(root, unit, only_live=False):
    """-> (code, line, record). SIGTERM the supervisor, wait for its row to end, SIGKILL only the recorded claude; then
    reconcile and drone_fail. It runs no check and can never pass a unit. A drone that attached while stop read "running,
    no row" makes drone_fail refuse; the stop then reads again once and takes the live-drone path (review-4 m2).
    only_live (stop --all, review-5): only a live drone row is stopped and drone_fail never runs, so a unit whose drone
    finished (`result` accepts it) and a unit whose start is still in flight (no row of this run yet) are left alone."""
    got = _stop_once(root, unit, only_live)
    if got is None:
        got = _stop_once(root, unit, only_live)
    return got or (1, "FAIL  %s: a drone attached while it was being stopped; run stop again" % unit, {"unit": unit})


def _stop_once(root, unit, only_live=False):
    st, plan = locked_read(root)
    if unit not in st["units"]:
        return 2, "FAIL  no unit %s" % unit, {"unit": unit}
    s = st["units"][unit]
    row = s.get("drone") if isinstance(s.get("drone"), dict) else None
    rec = {"unit": unit, "run_id": (row or {}).get("run_id")}
    if only_live and not MC.busy(st, unit):
        return 0, "PASS  %s: no live drone, left alone (status %s)" % (unit, s["status"]), dict(rec, status=s["status"],
                                                                                                left_alone=True)
    if MC.busy(st, unit):
        sup = liveness(row.get("pid"), row.get("pid_start"))
        if sup == "unknown":
            return 1, "FAIL  %s: could not read the process table; nothing was killed" % unit, rec
        if sup == "alive":
            with contextlib.suppress(OSError):
                os.kill(int(row["pid"]), signal.SIGTERM)
        if not wait_row_end(root, unit, row["run_id"], STOP_WAIT if sup == "alive" else 0.1):
            child = read_json(run_folder(root, unit, row["run_id"]) / "child.json") or {}
            if child.get("pid") and liveness(child["pid"], child.get("start")) == "alive":
                with contextlib.suppress(OSError):
                    os.kill(int(child["pid"]), signal.SIGKILL)
                rec["claude_killed"] = child["pid"]
            if liveness(row.get("pid"), row.get("pid_start")) != "gone":
                return 1, ("FAIL  %s: the supervisor has not ended its row in %d s; it is never killed, so the state "
                           "cannot be torn. Run stop again" % (unit, STOP_WAIT)), rec
            reconcile(root)
        st, plan = locked_read(root)
        s = st["units"][unit]
        if MC.busy(st, unit):
            return 1, "FAIL  %s: the drone row is still live" % unit, rec
    status = s["status"]
    if status == "running" and only_live:  # its drone finished before the stop landed: `result` accepts it
        rec.update(status=status, left_alone=True)
        return 0, "PASS  %s: its drone finished first; left for `result` (status running)" % unit, rec
    if status == "running":
        fcode, fbody = MC.drone_fail(root, unit, MC.run_id_of(s), wait=LOCK_WAIT)
        rec.update(status=fbody.get("status", status), stops_raised=fbody.get("stops_raised", []))
        if fcode != 0 and any("live drone" in r for r in body_reasons(fbody)):
            return None  # attached meanwhile: read again
        if fcode not in (0, 3):
            return 1, "FAIL  %s: %s" % (unit, "; ".join(body_reasons(fbody))), rec
        return fcode, "PASS  %s stopped: unit failed, no check ran" % unit, rec
    rec["status"] = status
    if status == "failed":
        return 0, "PASS  %s is already failed: done" % unit, rec
    return 0, "PASS  %s: nothing to stop (status %s)" % (unit, status), rec


def cmd_stop(root, unit, all_units):
    notes = reconcile(root)
    warning = None
    if all_units:
        # review-6: a `gt_drone start` holds the spawn lock until its supervisor has answered (wait_attach), so taking it
        # here waits out a start in flight: its row is live by the read below and is stopped. The lock is a barrier,
        # released before the read: held, it would nest the root lock inside it (D71), and nothing below needs it. A start
        # that takes it after this point, or one still inside its own reconcile() (which runs before it takes the lock),
        # is not covered: it attaches after the read below, like one begun after the stop has ended. A supervisor never
        # takes the spawn lock and nothing above holds it, so this wait cannot be on itself.
        # A kill switch must not fail closed: if the lock stays held past SPAWN_WAIT, the live rows are stopped anyway
        # and the answer is non-zero with a warning, since the start holding the lock may attach after the read.
        lk = spawn_lock()
        try:
            lk.__enter__()
        except TimeoutError:
            warning = ("the machine's spawn lock stayed held for %d s, so a start in flight may attach after this stop "
                       "read the rows; the live rows were stopped, run stop --all again" % SPAWN_WAIT)
        else:
            lk.__exit__(None, None, None)
    st, _ = locked_read(root)
    if all_units:
        # every LIVE drone row of the root (2.9, review-5): a unit running with no drone row (the console's, say) and a
        # unit whose drone finished and waits for `result` are left alone; a `gt_drone start` in flight has attached by
        # now (the barrier above), and a supervisor started any other way that has not attached yet has no row (D144)
        units = MC.busy_units(st)
    else:
        units = [unit]
    code, lines, recs = 0, [], []
    for uid in units:
        c, ln, rec = stop_unit(root, uid, only_live=all_units)
        code = max(code, c)
        lines.append(ln)
        recs.append(rec)
    if not units:
        lines.append("PASS  nothing to stop")
    body = {"stopped": recs, "notes": notes}
    if warning:
        code = max(code, 1)
        lines.append("FAIL  " + warning)
        body.update(barrier_timed_out=True, warning=warning)
    return emit(code == 0, lines + ["note  " + n for n in notes], body, code)


def cmd_list(root):
    notes = reconcile(root)
    st, _ = locked_read(root)
    rows = []
    for uid in sorted(st["units"]):
        s = st["units"][uid]
        row = s.get("drone") if isinstance(s.get("drone"), dict) else None
        rows.append({"unit": uid, "status": s["status"], "drone": "none" if row is None else ("ended" if row.get("ended") else "live"),
                     "run_id": (row or {}).get("run_id"), "model": (row or {}).get("model"),
                     "spent": {"usd": s.get("usd", 0.0), "turns": s.get("turns", 0), "estimated": bool((row or {}).get("estimated"))},
                     "started": s.get("started_at")})
    lines = ["%-20s %-9s drone %-5s %s" % (r["unit"], r["status"], r["drone"], r["run_id"] or "") for r in rows]
    return emit(True, lines + ["note  " + n for n in notes], {"units": rows, "notes": notes,
                                                              "stops": [x["id"] for x in st.get("stops", [])]}, 0)


# ---------------------------------------------------------------- result
def cmd_result(root, unit):
    notes = reconcile(root)
    st, plan = locked_read(root)
    if unit not in st["units"]:
        raise Refused("no unit %s" % unit, 2)
    if MC.busy(st, unit):
        return emit(None, ["PASS  %s is running" % unit], {"unit": unit, "status": "running"}, 0)  # nothing else (2.8)
    s = st["units"][unit]
    row = s.get("drone") if isinstance(s.get("drone"), dict) else None
    code, lines = 0, []
    if row is not None and row.get("ended") and s["status"] == "running":
        acode, abody, alines = mc("accept", root, unit)
        lines += alines
        if abody.get("root_busy"):
            raise Refused("root busy: another gt_mc command held the lock for %d s" % LOCK_WAIT, 1, {"root_busy": True})
        code = 3 if acode == 3 else 0
        st, plan = locked_read(root)
        s = st["units"][unit]
    u = next(x for x in plan["units"] if x["id"] == unit)
    rp = unit_folder(root, unit) / "result.md"
    mb = int(u.get("result", {}).get("max_bytes", NOTE_DEFAULT))
    note, truncated, withheld = None, False, False
    try:
        raw = rp.read_bytes()
    except OSError:
        raw = None
    if raw is not None:
        shapes = MC.load_shapes()
        text = raw.decode("utf-8", "replace")
        if shapes is None or shapes.secret_findings(text):
            withheld = True
        else:
            truncated = len(raw) > mb
            note = raw[:mb].decode("utf-8", "ignore")
    snap = st.get("snapshots", {}).get(unit)
    changed = []
    if snap is not None:
        now = MC.snapshot(root)
        changed = [k[:200] for k in sorted(k for k in set(snap) | set(now) if snap.get(k) != now.get(k))][:CHANGED_MAX]
    trace = run_folder(root, unit, row["run_id"]) / "meter.jsonl" if row else None
    env = {"unit": unit, "status": s["status"], "evidence": {"result_file": str(rp) if raw is not None else None, "changed": changed},
           "trace_ref": str(trace) if trace is not None and trace.exists() else None,
           "model": (row or {}).get("model") or u["profile"]["model"],
           "spent": {"usd": (row or {}).get("usd", 0.0), "turns": (row or {}).get("turns", 0), "estimated": bool((row or {}).get("estimated"))},
           "note": note, "note_withheld": withheld, "truncated": truncated, "plan_hash": st.get("plan_hash"),
           "run_id": (row or {}).get("run_id")}
    lines.append("%s  %s: status %s%s" % ("PASS" if s["status"] == "passed" else "note", unit, s["status"],
                                          " (note withheld: a credential shape)" if withheld else ""))
    return emit(True, lines + ["note  " + n for n in notes], dict(env, notes=notes), code)


# ---------------------------------------------------------------- command line
class Parser(argparse.ArgumentParser):
    def error(self, message):
        print("FAIL  usage: " + message)
        print(json.dumps({"ok": False, "usage": message}))
        raise SystemExit(2)


def parse(argv):
    p = Parser(prog="gt_drone.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = p.add_subparsers(dest="cmd", required=True, parser_class=Parser)
    for name in ("start", "result"):
        s = sp.add_parser(name)
        s.add_argument("root")
        s.add_argument("unit")
    s = sp.add_parser("stop")
    s.add_argument("root")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("unit", nargs="?")
    g.add_argument("--all", action="store_true")
    s = sp.add_parser("list")
    s.add_argument("root")
    s = sp.add_parser("_supervise")
    s.add_argument("root")
    s.add_argument("unit")
    s.add_argument("run_id")
    return p.parse_args(argv)


def main(argv):
    bad = [k for k in BAD_PY_ENV if k in os.environ]
    if bad:  # Python has already imported from them: refuse before any work (M2)
        print("FAIL  %s is set; gt_drone does not run with a changed Python import path" % ", ".join(bad))
        print(json.dumps({"ok": False, "refused": "python_env", "names": bad}))
        return 2
    os.environ.pop("GT_PLAN_PY", None)
    os.environ["GT_MC_LOCK_WAIT"] = str(int(LOCK_WAIT))
    try:
        a = parse(argv)
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else 2
    if os.name == "nt":
        return emit(False, ["FAIL  drones run on macOS in this phase"], {"refused": "platform"}, 1)
    root = str(Path(a.root).resolve())
    unit = getattr(a, "unit", None)
    if unit is not None and not UNIT_RE.match(unit):
        return emit(False, ["FAIL  not a unit id: %r" % unit[:40]], {"usage": "unit"}, 2)
    if a.cmd == "_supervise":
        if not RUN_ID_RE.match(a.run_id):
            return 2
        try:
            code, why = supervise(root, unit, a.run_id)
        except Exception as e:  # the supervisor's answer is its exit code and its files; stdout is DEVNULL under start
            code, why = 1, "%s: %s" % (type(e).__name__, e)
        return emit(code == 0, [], {"supervise": why}, code)
    try:
        if a.cmd == "start":
            return cmd_start(root, unit)
        if a.cmd == "result":
            return cmd_result(root, unit)
        if a.cmd == "stop":
            return cmd_stop(root, unit, a.all)
        return cmd_list(root)
    except Refused as e:
        body = dict(e.extra, refused=e.reasons, unit=unit)
        return emit(False, ["FAIL  " + r for r in e.reasons], body, e.code)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
