#!/usr/bin/env python3
"""gt_ui_session -- the session runner behind the web console's session mode (0.23.0).

It drives one headless `claude -p` over stream-json and turns every line it prints into an EVENT in
one append-only log, ~/.claude/golden-thread/state/ui-sessions/<session_id>.jsonl (dir 700, file 600).
The log is the single source of truth: the page polls it, and a past session is re-rendered from it.
Nothing else survives a crash: there is no resumable state, the child runs with
--no-session-persistence, and a session not in this process's memory is "ended".

Rules this module keeps (the contract is the spike's session-interface.md):
  R1  every value is scrubbed with gt core's credential shapes (gt_secret_shapes) BEFORE it is
      written: a line that looks like a credential is replaced by a note. Inputs are capped first,
      and long lines are checked in overlapping windows, because the shapes are slow on long runs of
      word characters (8 KB of one word takes ~2 s whole; windowed it is milliseconds). If the
      shapes cannot load, start() refuses (fail closed).
  R2  every tool the CLI wants to run arrives as control_request/can_use_tool and waits for a
      person. An approval is single-use, bound to its request_id and action_hash (a hash of the
      exact tool + input shown). It has no timer: unanswered, it waits (no preset sets one, and a
      preset's per-turn clock stands still meanwhile); a replayed or unknown decision raises. Allowing
      sends back the input that was hashed, never one
      from the page. stop() denies every pending request, then kills the child's process group
      (SIGTERM, then SIGKILL) and reaps it.
  R3  the child gets an allow-listed environment (ENV_ALLOW): no gt tokens, no API keys. Login
      comes from the user's own Claude login (macOS Keychain, or the credentials file). Measured on
      claude 2.1.322: PATH + HOME + USER is enough, and without USER (or with a wrong one) it says
      "Not logged in". LOGNAME, TMPDIR, LANG, SHELL, TERM change nothing for login (re-measured).
  R4  argv lists only, never a shell. Limits: max_sessions live sessions, prompts_per_hour,
      MAX_PROMPT_CHARS per prompt, output_cap bytes of log per session (one warning at 75%; at the cap
      the oldest segments are dropped and a new one started, so the session keeps running),
      idle_seconds without activity (then a stop).
  R5  the view (level + hidden categories) is applied at READ time over the same log, so raising
      the level later shows the work that happened earlier. approval_request and error events are
      never filtered out. The lowest level, "simple" (owner, 2026-11-12: for a non-technical user), has
      the rank of "answers" and keeps less of it: the prompts, the FINAL answer of each turn (an
      assistant_text followed by a tool_use in the same turn is narration and is left out), the asked
      approvals and their decisions (not the rule-allowed ones), errors and the never-filtered kinds.

Partial answers (pieces): with --include-partial-messages the CLI streams deltas. They are coalesced into
`assistant_text`/`thinking` events with partial=true, a message_id, and an `index` (0, 1, 2 ... per kind and
message_id). Each piece is a DELTA: the page concatenates the pieces of a message_id in index order. While
the turn is in progress events() returns every piece, in seq order. Once the final event (partial=false) of
that kind and message_id is logged, it supersedes them and events() leaves them out, at every level and for
since=0 (the /log re-render) as well as for polling.

Modes (owner ruling 2026-11-12, see MODE_RULES): Ask, Accept edits, Auto and Plan, as in Claude Code. Accept
edits and Auto have no timer: after gt_ui has confirmed presence, set_mode() lets requests that match
WINDOW_RULES (the mode's flavour) through without a card until the user switches down, the console locks or the
session ends (Auto until alone has a fixed end). Anything off the rules still asks. The rules engine is the
permission window (open_window(), kept as the manager's primitive: 30 min, 2 hours, the session, or "forever",
a reminder every 8 hours); gt_ui no longer opens bare windows, only modes. The gt guard hooks are not touched:
PreToolUse runs before the CLI raises a request (measured: a protected-path Write was blocked with no request
at all), so no mode can allow what a guard blocks. Auto until (overnight, see UNTIL_HOURS) is Auto to a fixed end with
presence once; inside it whatever is off the rules is refused at once instead of asking.

Stdlib only.
"""
import collections
import contextlib
import math
import datetime
import hashlib
import json
import os
import re
import fnmatch
import glob
import secrets
import shlex
import shutil
import signal
import subprocess
import stat
import sys
import threading
import time
import unicodedata
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import gt_slash_table  # noqa: E402 -- the one slash command table (same folder)

# Invisible characters Python's strip() keeps but a reader of the line may drop (U+FEFF, U+200B, U+2060, U+180E ...):
# a leading run of them must not hide a slash command from the leading-slash test.
_INVISIBLE_CATS = {"Cc", "Cf", "Zs", "Zl", "Zp", "Mn", "Me"}
_INVISIBLE_EXTRA = {"ᅟ", "ᅠ", "ㅤ", "ﾠ", "⠀"}  # Hangul fillers and the blank braille cell


def strip_invisible_lead(text):
    """`text` without its leading run of whitespace and invisible characters (Unicode Cc, Cf, Zs, Zl, Zp, Mn, Me, the
    Hangul fillers and U+2800). Everything after the first visible character is untouched."""
    i = 0
    while i < len(text) and (text[i].isspace() or text[i] in _INVISIBLE_EXTRA
                             or unicodedata.category(text[i]) in _INVISIBLE_CATS):
        i += 1
    return text[i:]

# --- the preset table: the ONE place the flags live ------------------------------------------------------
# STRICT, common to every preset (measured live on claude 2.1.322, spike feasibility report sections 5-6):
_PARITY_PRESETS = ("read", "full")

# stream-json both ways; every tool call asked on stdio (without --permission-prompt-tool stdio the CLI never
# asks, it silently denies); no user/project settings (their allow rules and defaultMode would approve a
# tool with no request, and user sources bring the claude.ai MCP connectors even under --tools ""); nothing
# persisted; and a hard spend cap per process (--max-budget-usd, added in _argv).
# MCP servers: presets with guards (read, full) load them; presets without guards (command, ask) keep
# --strict-mcp-config so no MCP servers are loaded. Presets without guards (command, ask) keep manual permission
# mode with the stdio prompt. The read and full presets load the owner's settings and take the permission mode from
# them. The orchestrator does not: a settings allow rule would run a command before its gt-job check sees it.
COMMON_ARGS = ["-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
               "--include-partial-messages",
               "--permission-mode", "manual", "--permission-prompt-tool", "stdio",
               "--setting-sources", "", "--strict-mcp-config", "--no-session-persistence"]
_PERMISSION_MODE_CACHE = {}


def permission_mode_for(claude_argv):
    """-> the --permission-mode value the installed Claude accepts for "ask me about each tool". Claude Code builds
    differ: most (2.1.292 and 2.1.353 among them) list `manual`; some list `default` and no `manual` (a work Mac's
    2.1.350). The value comes from that Claude's own `--help` choices, once per binary; `manual` stays the answer
    whenever it is offered or the help cannot be read."""
    key = tuple(claude_argv)
    if key in _PERMISSION_MODE_CACHE:
        return _PERMISSION_MODE_CACHE[key]
    mode = "manual"
    try:
        import subprocess
        env = {k: os.environ[k] for k in ENV_ALLOW if k in os.environ}
        out = subprocess.run(list(claude_argv) + ["--help"], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                             timeout=20, env=env).stdout
        m = re.search(r"--permission-mode\s+<mode>.*?choices:\s*([^)]*)\)", out, re.S)
        if m:
            choices = re.findall(r'"([A-Za-z]+)"', m.group(1))
            if "manual" not in choices and "default" in choices:
                mode = "default"
    except Exception:                                   # noqa: BLE001 -- unreadable help keeps manual
        pass
    _PERMISSION_MODE_CACHE[key] = mode
    return mode


SHORT_PROMPT = "Reply briefly."
CLOCK_HOOK_SETTINGS = {"hooks": {"UserPromptSubmit": [{"hooks": [{"type": "command", "command":
    "printf '{\"hookSpecificOutput\":{\"hookEventName\":\"UserPromptSubmit\",\"additionalContext\":"
    "\"Current date and time: %s\"}}' \"$(date '+%Y-%m-%d %H:%M %Z')\""}]}]}}
# STRICT alone still runs these with NO request (measured): Read and read-only Bash inside cwd,
# ToolSearch, Skill, EnterPlanMode, CronCreate, PushNotification, and the plan-file Write in plan mode.
# So a tool preset names its tools explicitly AND gives every one an ask rule (--settings, which works under
# --setting-sources ""). Skill and ToolSearch do ask once they carry an ask rule (measured 2026-12-17 with a
# console-style launch: COMMON_ARGS flags, --tools naming them, an ask rule per tool); Monitor and TaskStop are
# deferred tools reached only through ToolSearch, which asks. Tools that still run unasked under these flags are
# left out: CronCreate, PushNotification, EnterPlanMode/ExitPlanMode (plan mode writes its plan file unasked),
# Workflow, RemoteTrigger, SendToProject*. AskUserQuestion always asks (requires_user_interaction).
# `guards`: the preset can act, so the gt plugin's hooks must load (--plugin-dir); with
# --setting-sources "" they otherwise do not, and start() refuses rather than run unguarded.
PRESETS = {
    "command": {"tools": [], "args": ["--system-prompt", SHORT_PROMPT], "tokens_est": 0, "guards": False,
                "note": "built-in slash commands (/context, /cost, /clear ...): no tools; a local command costs nothing"},
    "ask": {"tools": [], "args": ["--system-prompt", SHORT_PROMPT, "--disable-slash-commands"], "tokens_est": 650,
            "guards": False, "note": "chat only, no tools, no skills: about 0.6k tokens to start"},
    "read": {"tools": ["Read", "Grep", "Glob"], "args": ["--system-prompt", SHORT_PROMPT], "tokens_est": 4500,
             "guards": True, "note": "read and search only, never write; permissions follow your Claude Code settings: about 4.5k tokens"},
    "full": {"tools": ["Bash", "Read", "Edit", "Write", "Glob", "Grep", "WebFetch", "AskUserQuestion", "Agent",
                       "Skill", "ToolSearch", "Monitor", "TaskStop"],
             "args": [], "tokens_est": 21000, "guards": True,
             "note": "shell, files and web; permissions follow your Claude Code settings: about 21k tokens to start"},
}
# The same two presets under security_mode gt, where the console adds its own ask rules (ask_rules below)
GT_NOTES = {"read": "read and search only, never write; protected names ask (GT security): about 4.5k tokens",
            "full": "shell, files and web; every change and command is asked, reads ask on protected names (GT security): "
                    "about 21k tokens to start"}


def preset_note(preset, security_mode):
    """The preset's description for this security mode: what the session will really do."""
    return GT_NOTES.get(preset, PRESETS[preset]["note"]) if security_mode == "gt" else PRESETS[preset]["note"]


# Claude's own default (owner, 2026-12-09: "it should follow Claude's default"): Read, Grep and Glob inside the project
# run without a request, and the CLI itself asks for a path outside it. So these three carry no blanket ask rule; only the
# protected names (credential files, key folders, settings) ask, as Read rules (they cover Grep and Glob too).
READ_FREE = ("Read", "Grep", "Glob")
_PROTECTED_DIRS = (".claude", ".ssh", ".aws", ".gnupg", ".docker", ".kube", ".git")


def ask_rules(tools):
    """The permissions.ask list for a preset: every tool asks, except the read-only ones, which ask only on protected names."""
    out = [t for t in tools if t not in READ_FREE]
    if any(t in READ_FREE for t in tools):
        for n in WINDOW_RULES["always_ask_names"]:
            out.append("Read(**/%s)" % n)
            if n in _PROTECTED_DIRS:
                out.append("Read(**/%s/**)" % n)
        out.append("Read(**/.git/**)")
    return out


def mode_note(mode):
    """One line for the model after the console changed this session's permission mode, so it retries what an earlier
    mode refused instead of repeating the old answer (owner, 2026-12-16)."""
    return "[console: this session's permission mode is now %s; anything refused earlier may now be allowed or asked, so try it again]" % \
        {"ask": "Ask (every call asks)", "auto": "Auto", "acceptEdits": "Accept edits", "plan": "Plan"}.get(mode, mode)


def _turn_clock_resume(s):
    """A card was answered: give the turn back the time it stood waiting for a person (nothing while another
    card still waits). The preset's per-turn seconds never run against an unanswered approval."""
    since = getattr(s, "waiting_since", None)
    if since is not None and not s.pending:
        s.turn_waited = getattr(s, "turn_waited", 0.0) + max(0.0, s.mgr.clock() - since)
        s.waiting_since = None


LEVELS = ("ask",)                       # only L1 in 0.23.0

# --- limits -----------------------------------------------------------------------------------------------
APPROVAL_SECONDS = None
IDLE_SECONDS = 20 * 60
MAX_SESSIONS = 1
PROMPTS_PER_HOUR = 500
# The cap is a ceiling over a log kept in segments; free disk space is the real limit.
OUTPUT_CAP = 64 * 1024 * 1024 * 1024
SEGMENT_BYTES = 5 * 1024 * 1024
WARN_FREE_BYTES = 5 * 1024 * 1024 * 1024
MIN_FREE_BYTES = 2 * 1024 * 1024 * 1024
MAX_PROMPT_CHARS = 32000
MAX_LINE = 2 * 1024 * 1024              # one stream-json line from the child
CAP_TEXT, CAP_THINKING, CAP_INPUT, CAP_CONTENT, CAP_SUMMARY = 32000, 16000, 4096, 8192, 300
# The approval dialog shows EXACTLY what runs or the console cannot allow it (owner, 2026-11-25). exact_rows() writes
# the input as rows the page only prints; SHOW_CHARS is the most they hold (gt_ui's SESSION_RECORD_CAP).
SHOW_CHARS = 65536
NOT_WHOLE = "this request was not shown exactly in the dialog: it cannot be allowed from the console"
# No dialog is ever raised without an Allow (owner, 2026-12-24): a tool request that cannot be shown exactly is
# refused at once, and Claude is told why.
NOT_SHOWN = ("the console cannot show this request to the person exactly (%s), so it was refused without asking: "
             "send it in smaller parts, or another way")
KILL_GRACE = 2.0
RESTART_WAIT = 10                        # seconds restart() waits on the old process's own handle after the stop
SERVERS_WAIT = 60                        # seconds from the first mcp_status ask before "checking" becomes "failed"
MAX_BUDGET_USD = 100.00                  # per session: --max-budget-usd for the process AND our own running total
# Auto until's limits (owner, 2026-11-12): an unattended run outgrows the attended defaults, so while an Auto until
# window is open our own running total may reach UNTIL_BUDGET_USD and the log UNTIL_OUTPUT_CAP; when the window ends
# the defaults apply again (a session already past one then stops). The CLI's own --max-budget-usd is fixed when the
# process starts, so a session started while Auto until can be switched on (the manager's until_allowed) is launched
# with the higher figure, and this runner holds MAX_BUDGET_USD itself outside the window (at every turn's end). A
# session launched with the default keeps it inside the window too (the CLI would stop there anyway). The page never
# shows these figures.
UNTIL_BUDGET_USD = 10.00
UNTIL_OUTPUT_CAP = OUTPUT_CAP
# Keeping the Mac awake (owner, 2026-11-12): macOS only, for an Auto until window only, when the caller asks
# (gt_ui passes ui_auto_until_keep_awake). /usr/bin/caffeinate -i -s -t <seconds to the end> -w <this pid>: it ends
# at the window's end by itself, and with this process if the server dies; the runner also kills it (and reaps it)
# at the end, at Stop and on a switch down, so no stray caffeinate is left behind.
CAFFEINATE = "/usr/bin/caffeinate"

# --- slash commands (measured headless on 2.1.322, feasibility report section 4) ---------------------------
SLASH_LOCAL = ("context", "cost", "usage", "config", "model", "effort", "clear")     # run locally, $0
SLASH_REFUSED = ("help", "status", "permissions")      # "/help isn't available in this environment."
SLASH_MODEL_TURN = ("skills", "doctor", "init")         # run as a model turn (tokens); skills too
SLASH_BILLS_NO_TURN = ("compact",)                      # 0 turns but it costs money
SLASH_WARN = ["/model", "/effort"]                      # $0 now, but every later turn bills differently
SLASH_QUEUE_MAX = 3                                     # slash commands typed mid-turn that wait for the turn end (J18)
SLASH_TERMINAL_DEFAULT = ("doctor", "send-to-project", "color", "focus", "reload-plugins")   # init's list, measured
ACCOUNT_OUTPUT = ("cost", "usage")                      # plan use and account: a note unless show_usage_commands
USAGE_OUTPUT = ("context", "cost", "usage")             # always recorded with the account masked when shown
_SLASH_NAME = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")

# R3: what the child may see. POSIX: what claude needs to run and log in. Windows names are listed too
# (absent on POSIX): without them a Windows child cannot find its profile or a shell.
ENV_ALLOW = ("PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "TMPDIR", "SHELL",
             "CLAUDE_CONFIG_DIR",
             # a corporate HTTP proxy: the child must route through it like everything else on this machine
             "HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy", "NO_PROXY", "no_proxy",
             "USERPROFILE", "APPDATA", "LOCALAPPDATA", "SYSTEMROOT", "COMSPEC", "PATHEXT", "TEMP", "TMP")

# A console session that runs on a LOCAL model (owner 2026-11-13). The environment comes from the `env` block of a
# Claude Code settings file; only these keys, short string values, and a base URL on this machine.
LOCAL_ENV_KEY = re.compile(r"(ANTHROPIC_[A-Z0-9_]{1,60}|API_TIMEOUT_MS|CLAUDE_CODE_[A-Z0-9_]{1,60})\Z")
LOCAL_URL = re.compile(r"https?://(127\.0\.0\.1|localhost|\[::1\])(:\d{1,5})?(/[A-Za-z0-9._~/-]*)?\Z")

ORCHESTRATOR_PROMPT = """You are the orchestrator. You do almost no thinking. Other models do the work; you pass messages.

Rules:
1. For every message from the owner, run ONE command: `gt-job new --project <name> --text "<the owner's words, exactly>"`. Do not rewrite, plan, explain or answer it yourself. If no project is named, use the last one from `gt-job list`.
2. Say the one line `gt-job` prints back. Nothing more.
3. If the owner asks about progress, run `gt-job status <id> --brief` and say that line.
4. If the owner says "show <id>", run `gt-job result <id> --chunk 1`; say "more" for the next chunk.
5. If a line says `needs-owner`, put its question to the owner using AskUserQuestion, then run `gt-job answer <id> "<their answer>"`. The owner approves every answer before it runs.
6. "apply <id>", "cancel <id>", "stuck?" are `gt-job apply|cancel|doctor`. Apply and cancel always ask the owner first.
7. Never read project files, never run any other command, never write code. If asked for something that is not a job, make it a job.
8. Keep every reply under 3 short lines. The owner may be on a phone.

Commands: `gt-job new|status|answer|result|apply|cancel|list|doctor`."""

# Add the orchestrator preset after the existing PRESETS definition
PRESETS["orchestrator"] = {
    "tools": ["Bash", "AskUserQuestion"],
    "args": ["--system-prompt", ORCHESTRATOR_PROMPT],
    "tokens_est": 4000,
    "guards": True,
    "note": "orchestrator: runs only gt-job; short replies",
    "extra_plugins": False,
    "turn_seconds": 120,
    "turn_tools": 4,
    "deny_limit": 2,
    "context_pct": 40,
    "auto_gt_job": True,        # a validated gt-job command is approved without a window (owner decision pending; False = every request asks)
}


# agent_spawn "sessions" (job E3): sub-work runs as console sessions, so the full preset does not offer the tools
# that spawn agents inside the CLI. "agents", "observe" and an unreadable setting leave the preset's list as it is.
SPAWN_TOOLS = ("Agent", "Task", "Workflow")


def _agent_spawn():
    """The agent_spawn setting, or None when it cannot be read (the caller then keeps the full tool list)."""
    try:
        import gt_settings
        value = gt_settings.get("agent_spawn")
    except Exception:                                   # noqa: BLE001 -- unreadable: the list stays as it is
        return None
    return value if isinstance(value, str) else None


def preset_tools(preset):
    """The tool names a preset passes to --tools: the full preset without the spawners under agent_spawn "sessions"."""
    tools = list(PRESETS[preset]["tools"])
    if preset == "full" and _agent_spawn() == "sessions":
        tools = [t for t in tools if t not in SPAWN_TOOLS]
    return tools


def load_local_env(path):
    """-> (env dict, model name or None) from a local-model settings file, or raises ValueError (never with a
    value in the message). The file must be a regular, owner-only (no group or other bits) file of this user; the
    keys are limited to ANTHROPIC_*, API_TIMEOUT_MS and CLAUDE_CODE_*; ANTHROPIC_BASE_URL must be loopback, so
    a prompt run this way never leaves this machine except through that local server."""
    import stat as _stat
    try:
        st = os.lstat(path)
    except OSError as exc:
        raise ValueError("cannot read the local-model settings file (%s)" % type(exc).__name__)
    if not _stat.S_ISREG(st.st_mode):
        raise ValueError("the local-model settings file is not a regular file")
    if hasattr(os, "getuid") and (st.st_uid != os.getuid() or st.st_mode & 0o077):
        raise ValueError("the local-model settings file must be owned by you and mode 600")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        raise ValueError("the local-model settings file is not valid JSON")
    env = data.get("env") if isinstance(data, dict) else None
    if not isinstance(env, dict) or not env:
        raise ValueError("the local-model settings file has no env block")
    out = _check_local_env(env)
    return out, out.get("ANTHROPIC_MODEL")


def _check_local_env(env):
    """The allow-list every local-model environment passes (a settings file's env block and a per-session one):
    allowed key names only, short string values, a base URL on this machine. -> {key: str} or raises ValueError."""
    out = {}
    for k, v in env.items():
        if not isinstance(k, str) or not LOCAL_ENV_KEY.match(k):
            raise ValueError("the local-model settings file sets %s, which is not allowed" % str(k)[:40])
        if not isinstance(v, (str, int)) or isinstance(v, bool) or len(str(v)) > 500:
            raise ValueError("the local-model setting %s is not a short string" % k)
        out[k] = str(v)
    if not LOCAL_URL.match(out.get("ANTHROPIC_BASE_URL", "")):
        raise ValueError("ANTHROPIC_BASE_URL must be on this machine (127.0.0.1, localhost or [::1])")
    return out


# --- the model a console session starts on (owner 2026-11-17) -------------------------------------------------
# Claude: haiku, sonnet, opus or fable, always direct (no ANTHROPIC_* is ever passed on). Local: "local:<alias>", the one
# model the owner's launcher says is loaded; the list comes from a file that is UNTRUSTED DATA, checked strictly
# here, and nothing in it is ever run. One provider per session, fixed at start.
CLAUDE_TIER_MODELS = ("haiku", "sonnet", "opus")                   # what Quick Ask offers, and what may be a saved default
# what a console session may start on (owner, 2026-11-29: every model is offered as the main model, fable included;
# `best` is not a model name and stays refused). Fable is per session only: it is never a saved default.
CLAUDE_START_MODELS = CLAUDE_TIER_MODELS + ("fable",)
LOCAL_ALIAS = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
LOCAL_MODELS_MAX_BYTES = 64 * 1024
LOCAL_MODELS_MAX = 64
LOCAL_FRESH_SECONDS = 24 * 3600            # "running" counts only when the launcher wrote the file within a day
LOCAL_CLOCK_SKEW = 300
LOCAL_AUTO_COMPACT_MIN = 100000            # Claude Code rejects CLAUDE_CODE_AUTO_COMPACT_WINDOW below this
LOCAL_PROBE_TIMEOUT = 2.0
LOCAL_PROBE_MAX_BYTES = 256 * 1024


def _plain_number(x, lo, hi):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and lo <= x <= hi


def read_local_models(path, now=None):
    """The launcher's model list -> {"updated", "fresh", "base_url", "running_alias", "context", "models": [{alias,
    size_gb, running}]} or None. None for anything unusual (missing, unreadable, not a regular file of this user
    with mode 600, over LOCAL_MODELS_MAX_BYTES, not JSON, a base URL off this machine, a bad alias, more than
    LOCAL_MODELS_MAX models): the file is data, so one wrong field makes it all ignored. A model is "running" only
    when the file is fresh (written within LOCAL_FRESH_SECONDS), the engine names it and its own flag is not false;
    that the engine really answers is probe_local_engine's question."""
    import stat as _stat
    try:
        fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not _stat.S_ISREG(st.st_mode) or st.st_size > LOCAL_MODELS_MAX_BYTES:
            return None
        if hasattr(os, "getuid") and (st.st_uid != os.getuid() or st.st_mode & 0o077):
            return None
        with os.fdopen(fd, "rb", closefd=False) as fh:
            raw = fh.read(LOCAL_MODELS_MAX_BYTES + 1)
    except OSError:
        return None
    finally:
        os.close(fd)
    if len(raw) > LOCAL_MODELS_MAX_BYTES:
        return None
    try:
        d = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        return None
    if not isinstance(d, dict) or not _plain_number(d.get("updated"), 0, 1e12):
        return None
    now = time.time() if now is None else now
    fresh = -LOCAL_CLOCK_SKEW <= now - d["updated"] <= LOCAL_FRESH_SECONDS
    eng = d.get("engine")
    base_url = running_alias = context = None
    if eng is not None:
        if not isinstance(eng, dict) or not isinstance(eng.get("base_url"), str) or len(eng["base_url"]) > 200 \
                or not LOCAL_URL.match(eng["base_url"]):
            return None
        base_url = eng["base_url"]
        ra = eng.get("running_alias")
        if ra not in (None, ""):
            if not isinstance(ra, str) or not LOCAL_ALIAS.match(ra):
                return None
            running_alias = ra
        ctx = eng.get("context")
        if ctx is not None:
            if not _plain_number(ctx, 1, 10 ** 8) or int(ctx) != ctx:
                return None
            context = int(ctx)
    rows = d.get("models")
    if not isinstance(rows, list) or len(rows) > LOCAL_MODELS_MAX:
        return None
    models, seen = [], set()
    for m in rows:
        if not isinstance(m, dict) or not isinstance(m.get("alias"), str) or not LOCAL_ALIAS.match(m["alias"]) \
                or m["alias"] in seen or not _plain_number(m.get("size_gb"), 0, 100000) \
                or not isinstance(m.get("running", True), bool):
            return None
        seen.add(m["alias"])
        up = fresh and base_url is not None and m["alias"] == running_alias and m.get("running", True) is True
        models.append({"alias": m["alias"], "size_gb": float(m["size_gb"]), "running": up})
    return {"updated": d["updated"], "fresh": fresh, "base_url": base_url,
            "running_alias": running_alias if fresh else None, "context": context, "models": models}


def probe_local_engine(base_url, alias, timeout=LOCAL_PROBE_TIMEOUT):
    """Does the engine at this loopback base URL answer GET /v1/models and serve `alias`? -> (ok, why). No proxy, no
    redirect, a short time limit and a size cap; nothing of the answer is returned but the verdict."""
    import http.client
    import urllib.request
    if not isinstance(base_url, str) or not LOCAL_URL.match(base_url) or not isinstance(alias, str) \
            or not LOCAL_ALIAS.match(alias):
        return False, "the engine address or the model name is not valid"

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
    req = urllib.request.Request(base_url.rstrip("/") + "/v1/models", headers={"Accept": "application/json"},
                                 method="GET")
    try:
        with opener.open(req, timeout=timeout) as r:
            if r.status != 200:
                return False, "the engine answered with an error"
            raw = r.read(LOCAL_PROBE_MAX_BYTES + 1)
    except (OSError, ValueError, http.client.HTTPException):
        return False, "the engine did not answer"
    if len(raw) > LOCAL_PROBE_MAX_BYTES:
        return False, "the engine's answer was too large"
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        return False, "the engine's answer was not JSON"
    rows = data.get("data") if isinstance(data, dict) else None
    if isinstance(rows, list) and any(isinstance(x, dict) and x.get("id") == alias for x in rows[:200]):
        return True, ""
    return False, "the engine is running but does not serve %s" % alias


def probe_openai_engine(base_url, timeout=LOCAL_PROBE_TIMEOUT):
    """Does the OpenAI-style engine at this loopback base URL (a farm row's base_url, which carries its own /v1) answer
    GET <base_url>/models? -> (ok, why). The same guards as probe_local_engine: an address on this machine only, no
    proxy, no redirect, a short time limit, a size cap. Only the status is read: the model ids are not compared (a
    llama.cpp server answers under whatever name the request gives)."""
    import http.client
    import urllib.request
    if not isinstance(base_url, str) or not LOCAL_URL.match(base_url):
        return False, "the engine's address is not on this machine"

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
    req = urllib.request.Request(base_url.rstrip("/") + "/models", headers={"Accept": "application/json"}, method="GET")
    try:
        with opener.open(req, timeout=timeout) as r:
            if r.status != 200:
                return False, "the engine answered with an error"
            r.read(LOCAL_PROBE_MAX_BYTES + 1)
    except urllib.error.HTTPError:
        return False, "the engine answered with an error"
    except (OSError, ValueError, http.client.HTTPException):
        return False, "the engine did not answer"
    return True, ""


def local_session_env(base_url, alias, context=None):
    """The environment of a session on a local model: the base URL on this machine, a dummy token, the alias for
    every model slot and subagents, no traffic but the model's. The auto-compact window is set only when the
    engine's context is Claude Code's minimum (100k) or more; below it Claude Code refuses the value."""
    if not isinstance(alias, str) or not LOCAL_ALIAS.match(alias):
        raise ValueError("the local model's name is not valid")
    env = {"ANTHROPIC_BASE_URL": base_url, "ANTHROPIC_AUTH_TOKEN": "local", "ANTHROPIC_MODEL": alias,
           "ANTHROPIC_DEFAULT_OPUS_MODEL": alias, "ANTHROPIC_DEFAULT_SONNET_MODEL": alias,
           "ANTHROPIC_DEFAULT_HAIKU_MODEL": alias, "CLAUDE_CODE_SUBAGENT_MODEL": alias,
           "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
    if isinstance(context, int) and not isinstance(context, bool) and context >= LOCAL_AUTO_COMPACT_MIN:
        env["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] = str(context)
    return _check_local_env(env)

def _console_hint(state):
    """-> {"id", "text", "level"} or None: the one hint the title bar shows, from gt_console_hints (its rules), with the
    owner's settings: console_hints (the master switch), the three thresholds and console_clear_hint. A threshold the
    file holds outside its range is ignored (the picker's default stands). Never raises: a missing module or setting is
    no hint."""
    try:
        import gt_console_hints
        cfg = {}
        try:
            import gt_settings
            v = gt_settings.get("console_clear_hint")
            if v is not None:
                cfg["console_clear_hint"] = v
            on = gt_settings.get("console_hints")
            if on in ("on", "off"):
                cfg["console_hints"] = on == "on"
            for name, key, mult in (("console_hint_context_percent", "hint_context_warn_pct", 1),
                                    ("console_hint_idle_minutes", "hint_idle_s", 60),
                                    ("console_hint_cost_percent", "hint_cost_pct", 1)):
                v = gt_settings.get(name)
                if isinstance(v, str) and gt_settings._freeform_ok(name, v):
                    cfg[key] = int(v) * mult
        except Exception:                                   # noqa: BLE001 -- the picker's default then
            pass
        return gt_console_hints.pick_hint(state, settings=cfg)
    except Exception:                                       # noqa: BLE001
        return None


# --- the event table (kind -> category, minimum view level) ------------------------------------------------
KINDS = {
    "user": ("prompt", "answers"),
    "assistant_text": ("answer", "answers"),
    "thinking": ("thinking", "everything"),
    "tool_use": ("step", "steps"),
    "tool_result": ("step", "steps"),
    "approval_request": ("approval", "answers"),
    "approval_decision": ("approval", "answers"),
    "system": ("system", "everything"),
    "cost": ("cost", "steps"),
    "error": ("error", "answers"),
    "end": ("lifecycle", "answers"),
    "window_open": ("approval", "answers"),
    "window_close": ("approval", "answers"),
    "window_reminder": ("approval", "answers"),
    "mode_change": ("approval", "answers"),
    "context_cap": ("lifecycle", "answers"),          # the context passed the preset's cap: handoff written, session cleared
    "turn_limit": ("lifecycle", "answers"),          # a orchestrator turn was cut: tool calls, time or repeated denials
    "slash_queue": ("lifecycle", "answers"),         # a slash command typed mid-turn: waits, runs, or the queue is dropped
}
# "simple" ranks with "answers" (an event's min_level is unchanged); simple_view() then keeps only part of it.
# "minimal" (0.23.0, owner batch 3) is served exactly as "simple": the page filters it further at read time
VIEW_LEVELS = {"minimal": 0, "simple": 0, "answers": 0, "steps": 1, "typical": 1, "full": 2, "everything": 2}
HIDEABLE = {"thinking": "thinking", "steps": "step", "step": "step", "system": "system", "cost": "cost"}
NEVER_FILTERED = ("approval_request", "error", "window_open", "window_close", "window_reminder", "mode_change", "turn_limit",
                  "context_cap", "slash_queue")
SESSION_ID = re.compile(r"^[0-9a-f]{8,64}$")
SEGMENT_NAME = re.compile(r"^([0-9a-f]{8,64})\.s([0-9]{10})\.jsonl$")
LOAD_BYTES = 4 * 1024 * 1024


def log_segments(folder, sid):
    if not isinstance(sid, str) or not SESSION_ID.fullmatch(sid):
        return []
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    out = []
    base = os.path.join(folder, sid + ".jsonl")
    if os.path.isfile(base):
        out.append((0, base))
    numbered = []
    for name in names:
        m = SEGMENT_NAME.fullmatch(name)
        if m and m.group(1) == sid:
            path = os.path.join(folder, name)
            if os.path.isfile(path):
                numbered.append((int(m.group(2)), path))
    numbered.sort(key=lambda item: item[0])
    return out + numbered


def simple_keep(evs):
    """The "simple" view (R5) over a whole log, in seq order -> the seqs it keeps (the never-filtered kinds are
    kept by the caller). A turn runs from one user event to the next; an assistant_text with a tool_use after it
    in the same turn is narration. A rule-allowed decision (data.auto) is not shown: nothing was asked."""
    keep, turn = set(), []

    def close(turn):
        tool_seen = False
        for e in reversed(turn):
            if e["kind"] == "tool_use":
                tool_seen = True
            elif e["kind"] == "assistant_text" and not tool_seen:
                keep.add(e["seq"])
    for e in evs:
        k = e.get("kind")
        if k == "user":
            close(turn)
            turn = []
            keep.add(e["seq"])
            continue
        turn.append(e)
        if k in ("approval_request", "error") or (k == "approval_decision" and not (e.get("data") or {}).get("auto")):
            keep.add(e["seq"])
    close(turn)
    return keep


class SessionError(RuntimeError):
    """No such session, a bad id, or the session has ended."""


class ApprovalError(RuntimeError):
    """An unknown, already-decided, expired or mismatched approval."""


class LimitError(RuntimeError):
    """A cap was reached: sessions, prompts per hour, prompt size."""


class LiveError(SessionError):
    """The session to resume is still, or may still be, running somewhere else."""


class GuardError(SessionError):
    """A preset that can act was asked for, but the gt plugin (its guard hooks) cannot be loaded."""


def _valid_plugin(path):
    return bool(path) and os.path.isfile(os.path.join(path, ".claude-plugin", "plugin.json")) \
        and os.path.isdir(os.path.join(path, "hooks"))


def find_gt_plugin(home):
    """-> the installed gt plugin's directory (from ~/.claude/plugins/installed_plugins.json), or None."""
    reg = os.path.join(home, ".claude", "plugins", "installed_plugins.json")
    try:
        with open(reg, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    plugins = data.get("plugins") if isinstance(data, dict) else None
    for key, entries in (plugins or {}).items():
        if not str(key).startswith("gt@"):
            continue
        for e in entries if isinstance(entries, list) else [entries]:
            path = e.get("installPath") if isinstance(e, dict) else None
            if isinstance(path, str) and _valid_plugin(path):
                return path
    return None


def find_gt_extra_plugins(home):
    """-> the other installed gt-* plugins that bring slash commands (a skills directory), from
    installed_plugins.json. The console session loads them beside gt, or /gt-usage:..., /gt-farm:... and the rest
    would reach the model as plain text (the session starts with no setting sources, so nothing else loads)."""
    reg = os.path.join(home, ".claude", "plugins", "installed_plugins.json")
    try:
        with open(reg, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []
    out = []
    plugins = data.get("plugins") if isinstance(data, dict) else None
    for key, entries in sorted((plugins or {}).items()):
        if not str(key).startswith("gt-"):
            continue
        for e in entries if isinstance(entries, list) else [entries]:
            path = e.get("installPath") if isinstance(e, dict) else None
            if isinstance(path, str) and os.path.isfile(os.path.join(path, ".claude-plugin", "plugin.json")) \
                    and os.path.isdir(os.path.join(path, "skills")):
                out.append(os.path.abspath(path))
                break
    return out


# Account details: plan utilisation, account and organisation, credential expiry. They never reach the log.
_ACCOUNT_KEY = re.compile(r"(?i)e-?mail|account|organi[sz]ation|credential|rate_?limit|api_?key_?source|oauth|"
                          r"subscription|billing|plan_?type|utili[sz]ation|resets_?at|user_?id")
# One match per run of address characters, group 1 set only when the run is the local part of an address. A run is
# a local part from wherever the scan enters it or from nowhere in it (the `@` must follow the whole run), so what
# is hidden is what `[L]+@domain` hid; that pattern rescanned a long run without an `@` from every character
# (40 KB took two seconds).
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+(@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)?")


def _hide_emails(text, mark="[e-mail hidden]"):
    if "@" not in text:
        return text
    return _EMAIL.sub(lambda m: mark if m.group(1) else m.group(0), text)


_ACCOUNT_LINE = re.compile(r"(?im)^(\s*(?:account|organi[sz]ation|org(?:anization)?[ _-]?id|user[ _-]?id|e-?mail|"
                           r"login|signed in as|logged in as)\b[^:\n]{0,40}:\s*).+$")
_UUID = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")


def mask_account_text(text):
    """Usage text with the account taken out: e-mail addresses, ids (UUIDs) and account/organisation lines."""
    text = _hide_emails(text)
    text = _UUID.sub("[id hidden]", text)
    return _ACCOUNT_LINE.sub(lambda m: m.group(1) + "[hidden]", text)


def drop_account(obj, depth=0):
    """`obj` without account-detail keys, e-mail addresses masked."""
    if depth > 8:
        return None
    if isinstance(obj, dict):
        return {k: drop_account(v, depth + 1) for k, v in obj.items() if not _ACCOUNT_KEY.search(str(k))}
    if isinstance(obj, list):
        return [drop_account(v, depth + 1) for v in obj]
    if isinstance(obj, str):
        return _hide_emails(obj)
    return obj


_RATE_WINDOWS = ("five_hour", "seven_day")


def _rate_number(value):
    """True when `value` is a real number (a bool is not)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _rate_window(utilization, resets_at):
    """`{"used_percentage", "resets_at"}` for one window, or None when the utilization is unusable."""
    if not _rate_number(utilization):
        return None
    try:
        if not (0 <= utilization <= 10) or not math.isfinite(utilization):
            return None
        used = round(float(utilization) * 100, 1)
    except (OverflowError, ValueError, TypeError):
        return None
    reset = None
    if _rate_number(resets_at):
        try:
            if math.isfinite(resets_at):
                reset = resets_at
        except (OverflowError, ValueError, TypeError):
            reset = None
    return {"used_percentage": used, "resets_at": reset}


def rate_limit_blob(obj):
    """The stdin shape `gt_usage.py` reads, built from a `rate_limit_event`; None when nothing is usable."""
    try:
        if not isinstance(obj, dict):
            return None
        info = obj.get("rate_limit_info")
        if not isinstance(info, dict):
            return None
        limits = {}
        windows = info.get("unifiedWindows")
        if windows is not None:
            if not isinstance(windows, dict):
                return None
            for name in _RATE_WINDOWS:
                window = windows.get(name)
                if not isinstance(window, dict):
                    continue
                entry = _rate_window(window.get("utilization"), window.get("resetsAt"))
                if entry is not None:
                    limits[name] = entry
        else:
            kind = info.get("rateLimitType")
            if isinstance(kind, str) and kind in _RATE_WINDOWS:
                entry = _rate_window(info.get("utilization"), info.get("resetsAt"))
                if entry is not None:
                    limits[kind] = entry
        if not limits:
            return None
        return {"session_id": obj.get("session_id"), "rate_limits": limits}
    except Exception:
        return None


def save_rate_limits(home, blob, run=subprocess.run):
    """Feed `blob` to the installed `gt_usage.py` hook under `home`; nothing when it is absent. Never raises."""
    try:
        script = os.path.join(home, ".claude", "golden-thread", "hooks", "gt_usage.py")
        if not os.path.isfile(script):
            return None
        env = dict(os.environ)
        env["HOME"] = home
        env["USERPROFILE"] = home
        run([sys.executable, script], input=json.dumps(blob), capture_output=True, text=True,
            timeout=10, env=env, check=False)
    except Exception:
        pass
    return None


# --- R1: scrubbing --------------------------------------------------------------------------------------
HIDDEN_LINE = "[hidden: this line looked like a credential]"
_WIN, _OVERLAP = 512, 160
_PAST = 256                     # checked beyond a cut, so a token the cut would split is still seen whole
# a key or flag that names a secret: its value is hidden whatever its type, length or content
_SECRET_NAME = re.compile(r"(?i)(?<!no)(?<!no[_-])(?:pass(?:word|wd)?|pwd|secret|token|credential|"
                          r"(?:api|access|private|auth|signing|encryption|client|secret)[_-]?key)$")


def _shapes():
    import gt_secret_shapes                                  # raises when missing: callers fail closed
    return gt_secret_shapes.secret_findings


def test_mask_only_suspect_span():
    """Only the credential text is masked: a command on the same line stays visible. Fails with whole-line masking."""
    tok = "gh" + "p_" + "".join("aB3dE5fG7hJ9kL2mN4pQ6rS8tU0vW1xY3zA5"[i] for i in range(36))
    command = "curl -H " + tok + " https://example.invalid && rm -rf /tmp/x"
    rows, why = exact_rows("Bash", {"command": command})
    assert why is None, why
    shown = dict(rows)["command"]
    assert tok not in shown and _MASKED in shown
    assert "&& rm -rf /tmp/x" in shown and shown.startswith("curl -H ")
    assert rows[-1] == [_MASKED_ROW, "command line 1"], rows[-1]
    spaced = "x " + tok + " y"
    assert _mask_line(spaced, [(re.compile(r"x .* y"), 0)], _shapes()) is None     # a span with spaces is refused


def _has_shape(line):
    find = _shapes()
    if len(line) <= _WIN:
        return bool(find(line))
    step = _WIN - _OVERLAP
    return any(find(line[i:i + _WIN]) for i in range(0, len(line), step))


# a private-key block, armour line to armour line; one with no end line runs to the end of the text
_KEY_WORDS = "PRIVATE" + " " + "KEY"
_KEY_BLOCK = re.compile("-----" + "BEGIN" + r"[^-\n]*" + _KEY_WORDS + "-----" + r".*?"
                        r"(?:-----" + "END" + r"[^-\n]*" + _KEY_WORDS + r"-----|\Z)", re.S)


def _hidden_lines(lines):
    """One flag per line: True when the line is, or is part of, a credential shape in the whole text."""
    import bisect
    find = _shapes()
    hide = [_has_shape(line) for line in lines]
    # a private-key block is hidden entirely, body lines included
    starts, pos = [], 0
    for line in lines:
        starts.append(pos)
        pos += len(line) + 1
    for m in _KEY_BLOCK.finditer("\n".join(lines)):
        first = bisect.bisect_right(starts, m.start()) - 1
        last = bisect.bisect_right(starts, max(m.start(), m.end() - 1)) - 1
        for i in range(first, last + 1):
            hide[i] = True
    # a keyword or bearer word whose value is on the next line (blank lines between are skipped)
    prev = None
    for i, line in enumerate(lines):
        if hide[i]:
            prev = None
            continue
        if not line.strip():
            continue
        if prev is not None and find(lines[prev][-_WIN:] + "\n" + line[:_WIN]):
            for j in range(prev, i + 1):
                hide[j] = True
        prev = i
    # fail closed: a shape that still spans what is left hides every remaining line
    if len(lines) > 1 and find("\n".join("" if h else line for h, line in zip(hide, lines))):
        hide = [h or bool(line.strip()) for h, line in zip(hide, lines)]
    return hide


def scrub_text(value, cap):
    """`value` as text, cut to `cap` characters, every line holding a credential shape replaced.

    The whole text is scanned as well as each line, so a value on the line after its keyword and the body
    of a private-key block are hidden too."""
    s = value if isinstance(value, str) else str(value)
    s = s.encode("utf-8", "replace").decode("utf-8")        # half a character pair would stop the log's write
    cut = len(s) > cap
    lines = s[:cap + _PAST].split("\n")
    hide = _hidden_lines(lines)
    out, start = [], 0
    for i, line in enumerate(lines):
        if start > cap:
            break
        out.append(HIDDEN_LINE if hide[i] else line[:cap - start])
        start += len(line) + 1
    s = "\n".join(out)
    return s + " [cut]" if cut else s


def _secret_named(key, value):
    return value is not None and not isinstance(value, bool) and value != "" and bool(_SECRET_NAME.search(str(key)))


def scrub_tree(obj, cap=CAP_INPUT, depth=0):
    if depth > 10:
        return "[too deep]"
    if isinstance(obj, dict):
        out = {}
        for k, v in list(obj.items())[:200]:
            out[scrub_text(k, 64)] = HIDDEN_LINE if _secret_named(k, v) else scrub_tree(v, cap, depth + 1)
        return out
    if isinstance(obj, (list, tuple)):
        out, flagged = [], False                              # ["--password", value]
        for v in list(obj)[:200]:
            out.append(HIDDEN_LINE if flagged else scrub_tree(v, cap, depth + 1))
            flagged = isinstance(v, str) and v.startswith("-") and bool(_SECRET_NAME.search(v))
        return out
    if obj is None or isinstance(obj, (bool, int, float)):
        return obj
    return scrub_text(obj, cap)


def scrub_input(raw, cap=CAP_INPUT):
    """A tool input for the log: the scrubbed tree when it fits `cap` bytes, else its scrubbed JSON cut."""
    try:
        text = json.dumps(raw, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        text = str(raw)
    if len(text) <= cap:
        return scrub_tree(raw, cap)
    # scrub the values first: in the JSON text a line break is the two characters \n, so a key after it has no word edge
    return {"_truncated": scrub_text(json.dumps(scrub_tree(raw, len(text)), ensure_ascii=False, sort_keys=True,
                                                default=str), cap)}


# --- the exact card: one rule. The rows say the tool and every name and value of the input, in the input's own order,
# and read back as exactly that; none of it is anything a scrubber would hide. Else there are no rows and no Allow.
_BLANK = ((0x034F, 0x034F), (0x115F, 0x1160), (0x17B4, 0x17B5), (0x180B, 0x180F), (0x200B, 0x200F), (0x202A, 0x202E),
          (0x2060, 0x206F), (0x2800, 0x2800), (0x3164, 0x3164), (0xFE00, 0xFE0F), (0xFEFF, 0xFEFF), (0xFFA0, 0xFFA0),
          (0xFFF0, 0xFFF8), (0x1BCA0, 0x1BCA3), (0x1D173, 0x1D17A), (0xE0000, 0xE0FFF))     # drawn as nothing
_SPELLED = re.compile("⟨U\\+([0-9A-F]{4,6})⟩")
_AS_JSON = " (JSON)"                                # a row whose value is not text: its name says so


def _spell(s, name=False):
    """`s` with every character that cannot be seen written as its code: controls, blank and invisible ones, direction
    marks, every tab, and in a value the blanks that nothing follows on their line and a last line break. In a name,
    every space and line break too."""
    ends, at = set(), 0                                    # blanks with nothing after them on their line
    for line in s.split("\n"):
        ends.update(range(at + len(line.rstrip(" \t")), at + len(line)))
        at += len(line) + 1
    if s.endswith("\n"):
        ends.add(len(s) - 1)

    def seen(i, c):
        if i in ends or c == "\t":
            return False
        if c in " \n":
            return not name
        return unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Co", "Cn", "Zs", "Zl", "Zp") \
            and not any(a <= ord(c) <= b for a, b in _BLANK)
    return "".join(c if seen(i, c) else "⟨U+%04X⟩" % ord(c) for i, c in enumerate(s))


def _read(s):
    return _SPELLED.sub(lambda m: chr(int(m.group(1), 16)) if int(m.group(1), 16) <= 0x10FFFF else m.group(0), s)


def _read_rows(rows):
    """[tool, input] as the rows say them: the other direction of exact_rows."""
    inp = {}
    for label, value in rows[1:]:
        if label.endswith(_AS_JSON):
            inp[_read(label[:-len(_AS_JSON)])] = json.loads(_read(value))
        else:
            inp[_read(label)] = _read(value)
    return [_read(rows[0][1]), inp]


def _count(found):
    if isinstance(found, (list, tuple, set, frozenset, dict)):
        return len(found)
    return int(bool(found))


def _shape_patterns():
    """[(compiled pattern, group to mask)] from gt_secret_shapes; raises when a family is missing (callers fail closed)."""
    import gt_secret_shapes

    def each(obj):
        if obj is None:
            return []
        if hasattr(obj, "finditer"):
            return [obj]
        items = obj.values() if isinstance(obj, dict) else obj
        found = []
        for item in items:
            if hasattr(item, "finditer"):
                found.append(item)
            elif isinstance(item, (tuple, list)):
                found.extend(x for x in item if hasattr(x, "finditer"))
        return found

    out = []
    for family, group in (("HIGH_CONFIDENCE", 0), ("KEYWORD_LITERAL", 3), ("BASIC_AUTH", "value"),
                          ("URL_CREDENTIALS", "value"), ("BEARER", "value")):
        pats = each(getattr(gt_secret_shapes, family, None))
        if not pats:
            raise RuntimeError("gt_secret_shapes has no %s" % family)
        out.extend((p, group) for p in pats)
    return out




def exact_rows(tool, raw):
    """-> (rows [[name, text], ...] the dialog prints, None), or (None, why the request cannot be shown exactly).
    The rows say the whole request: text that looks like a credential is written as it is (owner, 2026-12-24).
    secret_in() says which requests hold such text; their rows are handed out only by reveal_card()."""
    too_long = "it is longer than the %s characters the dialog shows" % format(SHOW_CHARS, ",")
    try:
        if not isinstance(raw, dict):
            return None, "its input is not a set of named values"
        said = json.dumps([tool, raw], ensure_ascii=False)
        if len(said) > 2 * SHOW_CHARS:
            return None, too_long
        said.encode("utf-8")                                # half a character pair raises: it cannot be shown or typed
        rows = [["Tool", _spell(tool)]]
        for k, v in raw.items():
            if isinstance(v, str):
                rows.append([_spell(k, True), _spell(v)])
            else:
                rows.append([_spell(k, True) + _AS_JSON, _spell(json.dumps(v, ensure_ascii=False, indent=2))])
        if sum(len(a) + len(b) for a, b in rows) > SHOW_CHARS:
            return None, too_long
        if json.dumps(_read_rows(rows)) != json.dumps([tool, raw]):
            return None, "part of it cannot be written out so that it reads back as itself"
    except Exception:                                       # noqa: BLE001 -- anything unforeseen: not exact
        return None, "it could not be written out"
    return rows, None


def secret_in(tool, raw, rows=None):
    """True when the request's own JSON or any of its rows looks like a credential, and True as well when that
    could not be checked. `rows` are exact_rows()'s, when the caller already has them."""
    try:
        shapes = _shapes()
        if rows is None:
            rows = exact_rows(tool, raw)[0] or []
        # the input's own JSON too: a name and its value can be a credential only when read together
        texts = [json.dumps([tool, raw], ensure_ascii=False)] + [part for row in rows for part in row]
        return any(bool(shapes(text)) for text in texts)
    except Exception:                                       # noqa: BLE001 -- unchecked counts as a credential
        return True


SECRET_WHY_MAX = 5


def secret_where(tool, raw, rows=None):
    """Why secret_in() flags the request: [{"row": name, "line": 1-based line, "why": label}], labels only, never
    the text. At most SECRET_WHY_MAX entries, [] when nothing is flagged. It never raises."""
    try:
        find = _shapes()
        if rows is None:
            rows = exact_rows(tool, raw)[0] or []

        def label(*texts):
            for text in texts:
                found = find(text)
                if found:
                    return found[0] if isinstance(found[0], str) else str(found[0][0])
            return "looks like a credential"

        out = []
        entries = [None] + list(raw.items()) if rows else []      # the Tool row has no entry in the input
        for (name, text), entry in zip(rows, entries):
            bad_name = bool(find(name))
            shown = "a name" if bad_name else name                # a flagged name is never repeated
            mine = [{"row": "a name", "line": 1, "why": label(name)}] if bad_name else []
            lines = text.split("\n")
            mine += [{"row": shown, "line": i + 1, "why": label(line, text)}
                     for i, (line, hidden) in enumerate(zip(lines, _hidden_lines(lines))) if hidden]
            if not mine and entry is not None:
                both = json.dumps({entry[0]: entry[1]})           # a credential only when read together
                if find(both):
                    mine = [{"row": shown, "line": 1, "why": label(both)}]
            out += mine
        if not out and secret_in(tool, raw, rows):
            out = [{"row": "", "line": 0, "why": "the request as a whole looks like a credential"}]
        return out[:SECRET_WHY_MAX]
    except Exception:                                       # noqa: BLE001 -- unchecked is said, not raised
        return [{"row": "", "line": 0, "why": "it could not be checked for credentials"}]


def rows_sha(rows):
    """The checksum of the rows, as the page computes it of what it received to draw (JSON as JavaScript writes it)."""
    text = json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def _questions(raw):
    """AskUserQuestion's questions for the card: question, header, multiSelect, options (label, description)."""
    out = []
    for q in (raw.get("questions") if isinstance(raw, dict) else None) or []:
        if not isinstance(q, dict):
            continue
        out.append({"question": scrub_text(q.get("question") or "", 1000),
                    "header": scrub_text(q.get("header") or "", 100),
                    "multiSelect": bool(q.get("multiSelect")),
                    "options": [{"label": scrub_text(o.get("label") or "", 200),
                                 "description": scrub_text(o.get("description") or "", 500)}
                                for o in (q.get("options") or [])[:20] if isinstance(o, dict)]})
        if len(out) >= 10:
            break
    return out


def _answers(raw, answers):
    """-> the answers dict to send, checked against the question's own options; raises ApprovalError."""
    if not isinstance(answers, dict) or not answers:
        raise ApprovalError("a question needs answers: {question text: option label}")
    qs = {q.get("question"): q for q in (raw.get("questions") or []) if isinstance(q, dict)}
    # The card shows each question cleaned (scrub_text), and the page answers with what it showed.
    shown_qs = {}
    for real_q in qs:
        shown_qs.setdefault(scrub_text(real_q or "", 1000), []).append(real_q)

    def real_question(text):
        found = [text] if text in qs else []
        found += [r for r in shown_qs.get(text, ()) if r not in found]
        if not found:
            raise ApprovalError("not one of the questions asked")
        if len(found) > 1:
            raise ApprovalError("two questions look the same on the card: answer this one in the terminal")
        return found[0]

    def shown_labels(q):
        shown = {}
        for o in (q.get("options") or [])[:20]:
            if not isinstance(o, dict) or not isinstance(o.get("label"), str) or not o.get("label"):
                continue
            reals = shown.setdefault(scrub_text(o["label"], 200), [])
            if o["label"] not in reals:
                reals.append(o["label"])
        return shown

    def real_label(shown, value):
        reals = shown.get(value)
        if not reals:
            return value
        if len(reals) > 1:
            raise ApprovalError("two choices look the same on the card: answer this one in the terminal")
        return reals[0]

    def real_joined(shown, value):
        """A ", "-joined multiSelect answer: each run of pieces that is a shown choice becomes the real one."""
        pieces = value.split(", ")
        done, i = [], 0
        while i < len(pieces):
            for j in range(len(pieces), i, -1):
                run = ", ".join(pieces[i:j])
                if run in shown:
                    done.append(real_label(shown, run))
                    i = j
                    break
            else:
                done.append(pieces[i])
                i += 1
        return ", ".join(done)

    out = {}
    for text, value in answers.items():
        real_q = real_question(text)
        if real_q in out:
            raise ApprovalError("a question was answered twice")
        q = qs[real_q]
        values = value if isinstance(value, list) and q.get("multiSelect") else [value]
        if not values or any(not isinstance(v, str) for v in values):
            raise ApprovalError("not one of the options offered")
        shown = shown_labels(q)
        if q.get("multiSelect") and not isinstance(value, list):
            out[real_q] = real_joined(shown, value)
        else:
            out[real_q] = ", ".join(real_label(shown, v) for v in values)
    if set(out) != set(qs):
        raise ApprovalError("every question needs an answer")
    return out


def hash_action(request_id, tool, raw_input):
    blob = json.dumps({"request_id": request_id, "tool": tool, "input": raw_input},
                      sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode("utf-8", "surrogatepass")).hexdigest()


def summarize_input(tool, raw):
    if isinstance(raw, dict):
        for key in ("command", "file_path", "path", "pattern", "url", "query", "prompt"):
            if isinstance(raw.get(key), str):
                return scrub_text("%s: %s" % (tool, raw[key]), CAP_SUMMARY)
    try:
        text = json.dumps(raw, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        text = str(raw)
    return scrub_text("%s %s" % (tool, text), CAP_SUMMARY)


def flatten_content(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for b in content:
            if isinstance(b, dict):
                if b.get("type") == "text":
                    parts.append(str(b.get("text", "")))
                else:
                    parts.append("[%s]" % b.get("type", "block"))
            else:
                parts.append(str(b))
        return "\n".join(parts)
    return "" if content is None else str(content)


def _iso(t):
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).isoformat(timespec="milliseconds")


def _int(v):
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


# --- permission windows: the rules, as data -------------------------------------------------------------
WINDOW_DURATIONS = (1800, 7200, "session", "forever")
WINDOW_MODES = {1800: "30m", 7200: "2h", "session": "session", "forever": "forever"}
WINDOW_POLICY = {"local": (1800, 7200, "session", "forever"),   # the Mac's own page
                 "app": (1800, 7200, "session"),                 # + "forever" only with phone_forever=True
                 "phone-web": ()}                                # a phone browser: L1 only, no windows
WINDOW_REMINDER_SECONDS = 8 * 3600
WINDOW_FLAVOURS = {"project": ("Read", "Glob", "Grep", "Edit", "Write", "Bash"),   # the Auto mode's rules
                   "edits": ("Edit", "Write")}                                     # the Accept edits mode's rules

# --- session modes (set_permission_mode, measured live on 2.1.322 under the full preset's flags) ---------------
# The CLI accepts control_request {"subtype": "set_permission_mode", "mode": M} for M in acceptEdits, auto,
# bypassPermissions, default, dontAsk, plan; it replies control_response success {"mode": M}, or error
# invalid_mode / bypass_not_launched, and the next init reports the mode.
#
# Owner ruling 2026-11-12: the console's modes are Claude Code's own, Ask (default), Accept edits, Auto and Plan,
# with Shift+Tab cycling them in that order. Bypass and dontAsk are never offered.
# Measured live on 2.1.322 (haiku, the full preset's real flags, spike/modes2/real.txt): the CLI accepts
# acceptEdits and auto, and its next init reports them; but because every tool of a preset carries an ask rule
# (--settings, which the console needs: without it the CLI runs in-folder reads and read-only Bash unasked), the
# CLI itself still raises a request for EVERY call in acceptEdits and in auto (9 of 9 each: in-project Write and
# Read, ls, touch, .env, .git/, ~/.claude/, outside the project, rm -rf). So the CLI's mode alone lets nothing
# through here: what runs without asking in Accept edits and Auto is decided by THIS runner, with the rules of
# WINDOW_RULES (the flavour below), for as long as the mode is on: Accept edits and Auto have no timer (owner,
# 2026-12-15). A presence check opens one; it stays on until the user switches down, a console lock or a
# settings-off guard ends it, or the session ends or stops (the idle stop applies as to any session). Switching
# down (to Ask or Plan) never needs presence, and it closes the spell before the CLI replies.
# The earlier note that acceptEdits "skipped a request" was a gt guard hook timing out (onFailure block) on a
# Write under ~/.claude: the hook blocked it before any request, which is the guards working, not the mode.
MODE_REPLY_SECONDS = 30
# Auto until (owner ruling 2026-11-12 14:33, overnight runs): Auto's rules to a fixed end (epoch seconds), presence
# once at the start, never renewed, capped at max_hours (gt_ui passes ui_auto_until_max_hours; UNTIL_HOURS bounds it:
# never permanent). Inside it every tool request off Auto's rules is DENIED at once and logged (approval_decision by
# "auto-until", auto) instead of waiting for a card; the reason names the protected place when there is one
# (_protected: outside the project, ~/.claude, the vault, .git, credential names, the CLI's safety check). Questions
# and plans still show a card (and time out unanswered). The budget and log limits are raised for the window only
# (UNTIL_BUDGET_USD), and with keep_awake caffeinate holds the Mac awake to the end (CAFFEINATE). The idle stop
# waits for the end; a console lock ends it with every other mode (lock_all); the end, Stop or a switch down logs mode_change
# with until and summary {ran, refused, unanswered}, and the session is in Ask.
UNTIL_HOURS = (1, 24)
# What the session is told on a refusal (owner, 2026-12-13): it must say so to the person, not hunt for another way.
UNTIL_REFUSAL = ("Denied: Auto until does not allow this (%s). Nobody was asked, and folder access added elsewhere "
                 "does not change it. Do not work around it. Tell the person plainly that Auto until does not allow "
                 "this, and that they can switch this session to Auto or Ask to be asked instead.")
UNTIL_MIN_SECONDS = 60
MODE_CYCLE = ("ask", "acceptEdits", "auto", "plan")       # Shift+Tab, as in Claude Code
MODE_RULES = {
    "exposed": {
        "ask": {"cli": "default", "loosens": False, "flavour": None,
                "note": "every call asks; the CLI's default mode, the one each session starts in"},
        "acceptEdits": {"cli": "acceptEdits", "loosens": True, "flavour": "edits",
                        "note": "file edits (Edit, Write) inside the project run without asking, for a timed "
                                "spell; reads, shell commands and the rest still ask"},
        "auto": {"cli": "auto", "loosens": True, "flavour": "project",
                 "note": "reads, searches, file edits and the listed read-only commands inside the project run "
                         "without asking, for a timed spell; everything else still asks"},
        "plan": {"cli": "plan", "loosens": False, "flavour": None,
                 "note": "read-only planning: a tightening, so no presence check (measured: no tool calls ran)"},
    },
    "never": {
        "bypassPermissions": "skips every permission check; the CLI refuses it unless launched with "
                             "--dangerously-skip-permissions (measured: bypass_not_launched)",
        "dontAsk": "denies every call silently, with no request the page could show (measured); the person never "
                   "sees what was refused",
    },
    "always_ask": "in every mode: the gt guard hooks (PreToolUse, before any request), questions and plans, "
                  "anything outside the project, ~/.claude, the vault, .git, credential-named files, a path the "
                  "CLI flagged (blocked_path) and a request the CLI marked as a safety check (decision_reason_type "
                  "safetyCheck: measured on .git/ and ~/.claude/ writes)",
}

WINDOW_RULES = {
    "auto_tools": ["Read", "Glob", "Grep", "Edit", "Write", "Bash"],   # and only if the preset offers the tool
    "always_ask_tools": ["WebFetch", "Agent", "AskUserQuestion", "ExitPlanMode", "EnterPlanMode", "NotebookEdit",
                         "any MCP tool", "any tool not in auto_tools"],
    "always_ask_cards": ["question", "plan"],
    "always_ask_places": ["outside the project (symlinks followed, '..' resolved)", "~/.claude (every home)",
                          "the vault", "anything inside a .git directory (hooks, config)",
                          "a path the CLI itself flagged (blocked_path)"],
    "always_ask_names": [".env", ".env.*", "*.env", ".envrc", ".npmrc", ".netrc", ".pypirc", ".pgpass",
                         ".git-credentials", "id_*", "*.pem", "*.key", "*.p12", "*.pfx", "*credential*",
                         "*secret*", "*.keychain*", ".claude", ".ssh", ".aws", ".gnupg", ".docker", ".kube",
                         "settings.json", "settings.local.json", "vault-config.json"],
    "bash_commands": {
        "ls": "list; paths checked", "pwd": "no arguments", "cat": "paths checked", "head": "paths checked",
        "tail": "paths checked", "wc": "paths checked", "sort": "paths checked; never -o/--output",
        "uniq": "one input file at most (a second one is an output)",
        # Claude's own Bash wraps grep in ugrep --hidden: a search reaches hidden files. So grep and rg run only
        # over named, existing, non-hidden, non-credential FILES; a directory or no path at all asks.
        "grep": "pattern then named files only; never recursive, never -e/-f",
        "rg": "pattern then named files only; never --pre, --hidden, -u, --no-ignore, -z",
        "find": "paths checked; never -exec/-execdir/-ok/-okdir/-delete/-fprint*/-fls",
        "git": "see git_forms; and only when git's effective config holds none of git_hostile_config",
        "echo": "text only (no redirect is possible)",
        "python3": "only -m unittest / -m pytest with -v -q -x -s -b -f --failfast --lf --ff -k EXPR",
        "pytest": "same options as python3 -m pytest",
    },
    # These run the project's OWN code (tests can do anything the user can). Allowed in a window only while
    # the manager's window_allow_test_runners is True (the default), so the page can offer them separately.
    "runs_user_code": ["python3 -m unittest", "python3 -m pytest", "pytest"],
    # git reads repo, global and system config, which can run programs: diff.external, diff.<x>.textconv and
    # .command, core.fsmonitor, core.pager / pager.*, filter.* (clean runs on status), include / includeIf
    # (cannot be followed safely), aliases named like a subcommand, signature checks (gpg). So only these
    # forms, and only when `git config --list` (run with the child's env, from the project) shows none of
    # git_hostile_config; a .git file (worktree, submodule) or no repository at all asks.
    "git_forms": {"status": "git --no-optional-locks status [options] [paths]",
                  "branch": "git branch with list options only (-a -r -v -vv -l --list --all --remotes --show-current)",
                  "diff": "must carry --no-ext-diff and --no-textconv", "show": "must carry --no-ext-diff and --no-textconv",
                  "log": "must carry --no-ext-diff and --no-textconv; never --show-signature"},
    "git_hostile_config": [r"^diff\.external$", r"^diff\..+\.(textconv|command)$", r"^core\.(fsmonitor|hookspath|pager)$",
                           r"^pager\.", r"^filter\.", r"^include\.", r"^includeif\.",
                           r"^alias\.(status|diff|log|show|branch)$", r"^log\.showsignature$", r"^gpg\."],
    # Measured live (2.1.322): the Grep tool reads hidden files (.env, .npmrc, .hidden/*) and Glob lists them,
    # .git included; only gitignored files are skipped. So a search asks unless it names one non-hidden,
    # non-credential file, or uses a glob "*.<ext>" (optionally under literal, non-hidden directories or **)
    # with ext in search_safe_exts AND no hidden or credential-named file under the search root matches it
    # (checked by walking the tree at decision time, 20000 entries at most). Grep's `type` always asks.
    "search_safe_exts": ["py", "js", "mjs", "cjs", "ts", "tsx", "jsx", "md", "txt", "rst", "go", "rs", "java", "kt",
                         "c", "h", "cc", "cpp", "hpp", "rb", "swift", "m", "css", "scss", "html", "htm", "sql",
                         "vue", "svelte", "php", "cs", "lua", "pl", "r", "jl", "scala", "dart", "ex", "exs",
                         "hs", "ml", "clj", "tex", "csv"],
    "shell_metachars": [";", "&", "|", ">", "<", "`", "$", "(", ")", "\\", "\n", "\r"],
    "glob_chars": ["*", "?", "[", "]", "{", "}"],
    "note": "Bash runs one bare command name (no path, no VAR=x prefix), parsed with shlex; a command the parser "
            "cannot split, an option off the list, or any argument that is a path outside the rules asks. "
            "The test runners run the project's own code: the one entry that is not read-only, by the owner's "
            "choice. The gt guard hooks run before any request, so a window cannot override them.",
}
_GIT_SUB = ("status", "diff", "log", "show", "branch")
_GIT_BAD = ("--output", "--ext-diff", "--textconv", "--exec", "--show-signature")
_GIT_BRANCH_OK = ("-a", "-r", "-v", "-vv", "-l", "--list", "--all", "--remotes", "--show-current", "--verbose",
                  "--no-color", "--color")
_GIT_HOSTILE = [re.compile(x) for x in WINDOW_RULES["git_hostile_config"]]
_SAFE_GLOB_LAST = re.compile(r"^\*\.([A-Za-z0-9]+)$")
_WILD = "*?[]{}"
WALK_LIMIT = 20000
_FIND_BAD = ("-exec", "-execdir", "-ok", "-okdir", "-delete", "-fprint", "-fprint0", "-fprintf", "-fls")
_FIND_VALUE = ("-name", "-iname", "-path", "-ipath", "-wholename", "-iwholename", "-regex", "-iregex", "-type",
               "-maxdepth", "-mindepth", "-size", "-mtime", "-mmin", "-atime", "-ctime", "-perm", "-user", "-group")
_TEST_OPTS = ("-v", "-vv", "-q", "-x", "-s", "-b", "-f", "--failfast", "--lf", "--ff")


# The options a read command may carry: (short letters that take no value, long options that take no value,
# {option: kind of value it takes}). Any other option asks: an option that takes a value would otherwise
# swallow `--` or the next word, and the options after it would go unchecked.
_OPTS = {
    "ls": ("1@ACFGHLORSacdefghiklmnopqrstux", ("--all", "--almost-all", "--classify", "--color", "--directory",
                                               "--human-readable", "--recursive", "--reverse"), {}),
    "cat": ("AETbenstuv", ("--number", "--number-nonblank", "--show-all", "--squeeze-blank"), {}),
    "head": ("qv", ("--quiet", "--verbose"), {"-n": "num", "-c": "num"}),
    "tail": ("Ffqrv", ("--follow", "--quiet", "--verbose"), {"-n": "num", "-c": "num"}),
    "wc": ("Lclmw", ("--bytes", "--chars", "--lines", "--words"), {}),
    "sort": ("MVbdfghinrsuz", ("--human-numeric-sort", "--ignore-case", "--numeric-sort", "--reverse",
                              "--unique", "--version-sort"), {"-k": "any", "-t": "any"}),
    "uniq": ("cdiuz", ("--count", "--ignore-case", "--repeated", "--unique"), {"-f": "num", "-s": "num", "-w": "num"}),
    "grep": ("EFGHIPabchilnoqsvwx", ("--color", "--colour", "--count", "--extended-regexp", "--files-with-matches",
                                     "--fixed-strings", "--ignore-case", "--invert-match", "--line-number",
                                     "--no-filename", "--only-matching", "--quiet", "--with-filename",
                                     "--word-regexp"), {"-A": "num", "-B": "num", "-C": "num", "-m": "num"}),
    "rg": ("FHINPSUchilnoqsvwx", ("--case-sensitive", "--color", "--count", "--files-with-matches",
                                  "--fixed-strings", "--heading", "--ignore-case", "--invert-match",
                                  "--line-number", "--no-filename", "--no-heading", "--no-line-number",
                                  "--only-matching", "--smart-case", "--with-filename", "--word-regexp"),
           {"-A": "num", "-B": "num", "-C": "num", "-m": "num"}),
}
_OPT_COLOR = re.compile(r"--colou?r=(always|never|auto)")
_OPT_NUM = re.compile(r"[+-]?[0-9]+[bkKmMgG]?")
_FIND_PLAIN = ("-H", "-L", "-P", "-a", "-and", "-depth", "-empty", "-ls", "-not", "-o", "-or", "-print", "-print0",
               "-prune", "-xdev")


def _plain_option(name, word):
    """-> (True, kind of the value the NEXT word carries, or None) when `word` is an option `name` may carry,
    else (False, None). grep's and rg's -e / -f are handled by the caller."""
    short, long_, valued = _OPTS.get(name, ("", (), {}))
    if word in long_ or (_OPT_COLOR.fullmatch(word) and "--color" in long_):
        return True, None
    if word.startswith("--") or len(word) < 2:
        return False, None
    if name in ("head", "tail", "grep") and word[1:].isdigit():
        return True, None
    for n, letter in enumerate(word[1:], 1):
        kind = valued.get("-" + letter)
        if kind:
            value = word[n + 1:]
            if not value:
                return True, kind
            return (kind != "num" or bool(_OPT_NUM.fullmatch(value))), None
        if letter not in short:
            return False, None
    return True, None


def _name_hit(part):
    low = part.casefold()
    return any(fnmatch.fnmatchcase(low, pat) for pat in WINDOW_RULES["always_ask_names"])


# --- the console footer: process counts (never command lines, never tokens or money) -----------------------
PS_CMD = ["ps", "-A", "-o", "pid=,ppid=,comm="]
PS_USER_CMD = ["ps", "-A", "-o", "pid=,ppid=,uid=,comm="]
SHELL_NAMES = ("sh", "bash", "zsh", "dash", "fish", "ksh", "tcsh", "csh")
AGENT_TOOLS = ("Agent", "Task")
TASK_DONE = ("completed", "failed", "killed", "stopped", "error", "cancelled", "canceled")


def _ps(cmd, fields):
    """-> [(pid, ppid, [uid,] name)] from one ps call, or None. Only the executable's base name is kept."""
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=3, env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                                                                    "LANG": "C"})
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if r.returncode != 0:
        return None
    rows = []
    for line in r.stdout.decode("utf-8", "replace").splitlines():
        parts = line.split(None, fields - 1)
        if len(parts) < fields:
            continue
        try:
            nums = [int(x) for x in parts[:fields - 1]]
        except ValueError:
            continue
        name = os.path.basename(parts[-1].strip()).lstrip("-")
        rows.append(tuple(nums) + (name,))
    return rows


def _descendants(rows, roots):
    kids = collections.defaultdict(list)
    for row in rows:
        kids[row[1]].append(row)
    out, todo, seen = [], list(roots), set(roots)
    while todo:
        for row in kids.get(todo.pop(), []):
            if row[0] not in seen:
                seen.add(row[0])
                out.append(row)
                todo.append(row[0])
    return out


def process_summary():
    """Across this machine, for the current user: running `claude` processes and the processes that descend
    from them. Counts only, from one ps call; {"claude": None, "background": None} when ps cannot run."""
    rows = _ps(PS_USER_CMD, 4)
    if rows is None:
        return {"claude": None, "background": None}
    uid = os.getuid() if hasattr(os, "getuid") else None
    mine = [(pid, ppid, name) for pid, ppid, u, name in rows if uid is None or u == uid]
    claude = {pid for pid, _, name in mine if name == "claude"}
    background = [r for r in _descendants(mine, claude) if r[0] not in claude]
    return {"claude": len(claude), "background": len(background)}


# --- one session ----------------------------------------------------------------------------------------
# a gt_provider.py entry a console session can start under: every one runs through the translator. A route is one whose
# model the session names (PROVIDER_VARS: the entry, and the picker's variable the name travels in)
PROVIDER_VARS = {"translator-openrouter": "GT_AI_OPENROUTER_MODEL", "translator-localengine": "GT_AI_LOCAL_ENGINE"}
PROVIDER_ENGINES = ("translator-localengine",)  # of those, the routes whose pick is an ENGINE's name (a farm row), not a model id
PROVIDER_NAME = re.compile(r"\Atranslator-[a-z0-9]{1,24}\Z")
PROVIDER_MODEL = re.compile(r"\A[\x21-\x7e]{1,128}\Z")
CLAUDE_NAMED = re.compile(r"claude|anthropic", re.I)                       # never through the translator
PROVIDER_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gt_provider.py")
RESUME_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def transcript_for(home, cli_id):
    """The CLI's saved transcript for `cli_id` under <home>/.claude/projects/*/, or None. Only the id is matched."""
    if not (isinstance(cli_id, str) and RESUME_ID.match(cli_id)):
        return None
    try:
        for d in os.scandir(os.path.join(home, ".claude", "projects")):
            f = os.path.join(d.path, cli_id + ".jsonl")
            if d.is_dir(follow_symlinks=False) and os.path.isfile(f):
                return f
    except OSError:
        return None
    return None


# -- resuming a session that was started outside this console (owner, 2026-12-05) -------------------------------
# Two processes never share one conversation, so every check here fails closed: what cannot be read is "live".
def outside_holder(home, cli_id, run=subprocess.run):
    """-> why `cli_id` may still be running outside this process, or None when it has ended. Looks at (1) every
    process command line (claude --resume ID, --session-id ID) and (2) Claude Code's own record of running sessions,
    <home>/.claude/sessions/<pid>.json (its sessionId and procStart; the .key files beside it are never opened)."""
    if os.name == "nt":
        return "this system cannot check whether the terminal session has ended"
    try:
        r = run(["/bin/ps", "-axww", "-o", "pid=,lstart=,command="], capture_output=True, text=True, timeout=15,
                errors="replace", env={"TZ": "UTC", "LC_ALL": "C", "PATH": "/bin:/usr/bin"})
        if r.returncode != 0:
            raise OSError("ps failed")
    except (OSError, subprocess.SubprocessError):
        return "the running processes could not be listed"
    named = re.compile(r"(?:--resume|--session-id|(?<!\S)-r)[ =]+['\"]?%s(?![0-9A-Za-z-])" % re.escape(cli_id))
    procs = {}
    for line in r.stdout.splitlines():
        parts = line.split(None, 6)                         # pid, five words of start time, the command
        if len(parts) >= 6 and parts[0].isdigit():
            pid = int(parts[0])
            procs[pid] = " ".join(parts[1:6])
            if len(parts) > 6 and pid != os.getpid() and named.search(parts[6]):
                return "process %d is still running it" % pid
    folder = os.path.join(home, ".claude", "sessions")
    try:
        names = os.listdir(folder)
    except FileNotFoundError:
        names = []
    except OSError:
        return "Claude Code's list of running sessions could not be read"
    for name in names:
        m = re.fullmatch(r"([0-9]{1,10})\.json", name)
        if not m or int(m.group(1)) not in procs:
            continue
        pid = int(m.group(1))
        try:
            with open(os.path.join(folder, name), encoding="utf-8") as fh:
                entry = json.loads(fh.read(65536))
            sid = entry.get("sessionId")
        except FileNotFoundError:
            continue                                        # it ended between the listing and the read
        except (OSError, ValueError, AttributeError):
            return "Claude Code's record for the running process %d could not be read" % pid
        if sid != cli_id:
            continue
        began = entry.get("procStart")
        if isinstance(began, str) and began.strip() and " ".join(began.split()) != procs[pid]:
            continue                                        # the pid now belongs to another process
        return "it is still open in a terminal (process %d)" % pid
    return None


def transcript_folder(path):
    """-> the folder the transcript's session ran in (claude --resume finds a conversation only from there), or None."""
    holds, first, read = os.path.basename(os.path.dirname(path)), None, 0
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            while read < 2000000:
                line = fh.readline(500000)
                if not line:
                    break
                read += len(line)
                try:
                    cwd = json.loads(line).get("cwd")
                except (ValueError, AttributeError, RecursionError):
                    continue
                if isinstance(cwd, str) and cwd:
                    if re.sub(r"[^A-Za-z0-9]", "-", cwd) == holds:
                        return cwd
                    first = first or cwd
    except OSError:
        return None
    return first


def session_folder(folder, homes=()):
    """-> the real folder a session may run in: an absolute, existing directory, symlinks resolved, never the filesystem
    root or a home folder (`homes`, plus this process's own)."""
    if not isinstance(folder, str) or not folder or "\x00" in folder or not os.path.isabs(folder):
        raise ValueError("a session folder is an absolute path")
    real = os.path.realpath(folder)
    if not os.path.isdir(real):
        raise ValueError("the session folder is not an existing directory")
    mine = {os.path.realpath(h) for h in tuple(homes) + (os.environ.get("HOME"), os.path.expanduser("~")) if h}
    if real == os.path.dirname(real) or real in mine:
        raise GuardError("a session folder cannot be the filesystem root or a home folder")
    return real


def resume_folder(path, homes=()):
    """-> the folder to carry the transcript's conversation on in. SessionError when the console could never run it."""
    folder = transcript_folder(path)
    if not folder:
        raise SessionError("that conversation does not say which folder it ran in, so it cannot be resumed")
    try:
        session_folder(folder, homes)
    except (GuardError, ValueError) as exc:
        raise SessionError("it ran in a folder the console cannot use (%s): carry it on at the terminal" % exc)
    return folder


def transcript_models(path):
    """-> the set of models that answered in the transcript, or None when that cannot be told: unreadable, an answer
    line that does not parse or names no model. "<synthetic>" is Claude Code's own line, not a model."""
    found = set()
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if '"assistant"' not in line:
                    continue
                try:
                    o = json.loads(line)
                    if o.get("type") != "assistant":
                        continue
                    model = o["message"]["model"]
                except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
                    return None
                if not isinstance(model, str) or not model:
                    return None
                if model != "<synthetic>":
                    found.add(model)
    except OSError:
        return None
    return found or None


def resume_family(path):
    """-> haiku, sonnet, opus or fable: the family of the model on the LAST assistant line of the transcript, or None"""
    last = None
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if '"assistant"' not in line:
                    continue
                try:
                    o = json.loads(line)
                    if o.get("type") != "assistant":
                        continue
                    name = o["message"]["model"]
                except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
                    return None
                if not isinstance(name, str) or not name:
                    return None
                if name != "<synthetic>":
                    last = name
    except OSError:
        return None
    parts = (last or "").split("-")
    if len(parts) >= 2 and parts[0] == "claude" and parts[1] in ("haiku", "sonnet", "opus", "fable"):
        return parts[1]
    return None


def provider_setting(provider, model):
    """-> {GT_AI_<P>_MODEL: model}: the translator's own model setting for the provider's `translator-<p>` entry. For a
    route (PROVIDER_VARS): {its variable: model}, the name gt_provider.py reads, after the rule every hosted
    main model passes (gt_main_models.model_problem: never Claude, a router or a preset)."""
    if not (isinstance(provider, str) and PROVIDER_NAME.match(provider)):
        raise ValueError("the provider is not one this console can start")
    if provider in PROVIDER_VARS:
        import gt_main_models
        if provider in PROVIDER_ENGINES:             # a farm row's name: gt_provider.py reads its address and model itself
            if not (isinstance(model, str) and gt_main_models.NAME.match(model)):
                raise ValueError("the engine name is not valid (a row name of your farm services table)")
            return {PROVIDER_VARS[provider]: model}
        why = gt_main_models.model_problem(model)
        if why:
            raise ValueError("the model name is not valid: %s" % why)
        return {PROVIDER_VARS[provider]: model}
    if not (isinstance(model, str) and PROVIDER_MODEL.match(model)) or CLAUDE_NAMED.search(model):
        raise ValueError("the model name is not valid (one word of at most 128 plain characters; Claude models never "
                         "run through the translator)")
    return {"GT_AI_%s_MODEL" % provider.split("-", 1)[1].upper(): model}


def resume_command(info):
    """-> the shell line that carries the session on: KEY=value ... claude --resume ID [--model M]. Every value is
    quoted; the environment passed _check_local_env."""
    parts = ["%s=%s" % (k, shlex.quote(v)) for k, v in sorted((info.get("env") or {}).items())]
    if info.get("provider"):
        parts += ["%s=%s" % (k, shlex.quote(v)) for k, v in sorted(provider_setting(info["provider"], info["provider_model"]).items())]
        parts += ["python3", shlex.quote(PROVIDER_SCRIPT), "run", info["provider"], "--"]
    parts += ["claude", "--resume", info["cli_id"]]
    if info.get("model"):
        parts += ["--model", info["model"]]
    return " ".join(parts)


# --- subscription plan or billed (owner decision 2026-12-25, plancaprr) ----------------------------------------
# A session on a Claude subscription plan costs nothing per token: it gets no --max-budget-usd and is never stopped
# for budget. It counts as a plan session only when that is positively known: the environment it is launched with
# names no API key, auth token, base URL, Bedrock, Vertex or Foundry, and no settings file Claude Code reads (the
# user's, the folder's, the managed one) sets an apiKeyHelper or such a variable, and ~/.claude.json holds no API
# key. A file that exists and cannot be read or parsed means billing cannot be told: billed (the cap stays).
BILLING_ENV_KEYS = frozenset(("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
                              "ANTHROPIC_BEDROCK_BASE_URL", "ANTHROPIC_VERTEX_BASE_URL", "ANTHROPIC_VERTEX_PROJECT_ID",
                              "ANTHROPIC_FOUNDRY_API_KEY", "ANTHROPIC_FOUNDRY_RESOURCE", "ANTHROPIC_FOUNDRY_BASE_URL",
                              "AWS_BEARER_TOKEN_BEDROCK"))
BILLING_SETTING_KEYS = ("apiKeyHelper", "awsAuthRefresh", "awsCredentialExport", "primaryApiKey")
BILLING_JSON_MAX = 64 * 1024 * 1024
MANAGED_SETTINGS = {
    "darwin": ("/Library/Application Support/ClaudeCode",),
    "win32": (r"C:\Program Files\ClaudeCode", r"C:\ProgramData\ClaudeCode"),
}
MANAGED_SETTINGS_OTHER = ("/etc/claude-code",)

# --- the per-session spend limit the owner chose (owner decision 2026-12-25, spendlimitrr) ----------------------
# ui_session_spend_limit, read once when a session starts: auto (plan: no limit; billed or unknown: the 100 dollar
# cap, the plancaprr rules above), none (never stopped for budget, no --max-budget-usd), ask (no flag; at each
# SPEND_ASK_STEP dollars, at turn end, a card asks Continue or Stop and the session waits), or a dollar figure (the
# flag and the running-total stop, in Auto until as well). Outside auto the session is marked `plan`, which here
# means only "the built-in 100 dollar budget logic leaves it alone": the rule below is its one budget rule.
SPEND_SETTING = "ui_session_spend_limit"
SPEND_ASK_STEP = 100.0
SPEND_MAX = 10000.0
SPEND_TOOL = "SpendLimit"
BUDGET_FLAG = "--max-budget-usd"


def spend_limit_setting():
    """-> (mode, figure): ("auto" | "none" | "ask", None) or ("number", dollars). Unreadable or not one of these:
    auto, which caps every session that is not positively on a plan (fail closed)."""
    try:
        import gt_settings
        v = gt_settings.get(SPEND_SETTING)
    except Exception:                                   # noqa: BLE001 -- unreadable: auto
        return "auto", None
    if v in ("none", "ask"):
        return v, None
    if isinstance(v, str) and re.fullmatch(r"[0-9]{1,5}(\.[0-9]{1,2})?", v.strip()):
        n = float(v.strip())
        if 0 < n <= SPEND_MAX:
            return "number", n
    return "auto", None


def _spend_words(figure):
    return ("%.2f" % figure).rstrip("0").rstrip(".")


def spend_argv(argv, figure):
    """argv with its --max-budget-usd taken out, and `figure` (when there is one) put in as the only one."""
    out, skip = [], False
    for a in argv:
        if skip:
            skip = False
            continue
        if a == BUDGET_FLAG:
            skip = True
            continue
        if isinstance(a, str) and a.startswith(BUDGET_FLAG + "="):
            continue
        out.append(a)
    if figure is not None:
        out += [BUDGET_FLAG, _spend_words(figure)]
    return out


class _SpendCard(dict):
    """The pending record of a spend card. A key an approval's record has and this one lacks reads as None."""

    def __missing__(self, key):
        return None


def _billing_env_key(k):
    return isinstance(k, str) and (k in BILLING_ENV_KEYS or k.startswith("CLAUDE_CODE_USE_"))


def _billing_json(path):
    """-> {} when the file is absent, its object when it is a readable JSON object, None when it exists and cannot be
    read as one (billing cannot be told)."""
    try:
        st = os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return {}
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode) or st.st_size > BILLING_JSON_MAX:
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _billed_by(data):
    """True when a settings object sets something that bills per token, or holds an env block that cannot be read."""
    for k in BILLING_SETTING_KEYS:
        if data.get(k) not in (None, "", False):
            return True
    env = data.get("env")
    if env is None:
        return False
    if not isinstance(env, dict):
        return True
    return any(_billing_env_key(k) for k in env)


def _managed_settings_files(platform=None):
    plat = platform or sys.platform
    dirs = MANAGED_SETTINGS.get(plat, MANAGED_SETTINGS_OTHER)
    out = []
    for d in dirs:
        out.append(os.path.join(d, "managed-settings.json"))
        drop = os.path.join(d, "managed-settings.d")
        if os.path.isdir(drop):
            out += sorted(glob.glob(os.path.join(drop, "*.json")))
        elif os.path.exists(drop):
            out.append(drop)                         # not a folder: _billing_json says it cannot be read
    return out


def plan_billing(env, folder=None, platform=None):
    """True only when the session launched with `env` in `folder` is positively known to run on a subscription plan
    (see BILLING_ENV_KEYS above). Anything unusual, or any error: False (billed, the cap stays). Never raises."""
    try:
        if not isinstance(env, dict) or any(_billing_env_key(k) for k in env):
            return False
        home = env.get("HOME")
        if not isinstance(home, str) or not os.path.isabs(home):
            return False
        paths = [os.path.join(home, ".claude", "settings.json"), os.path.join(home, ".claude", "settings.local.json"),
                 os.path.join(home, ".claude.json")]
        cfg = env.get("CLAUDE_CONFIG_DIR")
        if cfg is not None:
            if not isinstance(cfg, str) or not os.path.isabs(cfg):
                return False
            paths += [os.path.join(cfg, "settings.json"), os.path.join(cfg, "settings.local.json"),
                      os.path.join(cfg, ".claude.json")]
        if folder:
            paths += [os.path.join(folder, ".claude", "settings.json"),
                      os.path.join(folder, ".claude", "settings.local.json")]
        paths += _managed_settings_files(platform)
        for p in paths:
            data = _billing_json(p)
            if data is None or _billed_by(data):
                return False
        return True
    except Exception:                                   # noqa: BLE001 -- cannot be told: billed
        return False


class _Session:
    def __init__(self, mgr, sid, preset, path):
        self.mgr, self.id, self.preset, self.path = mgr, sid, preset, path
        self.seg_path = path
        self.seg_size = 0
        self.project_dir = mgr.project_dir      # the folder this session runs in and is judged against (design 21)
        self.lock = threading.RLock()
        self.seq = 0
        self.size = 0
        self.proc = None
        self.started = mgr.clock()
        self.last_activity = self.started
        self.ended = False
        self.closing = False
        self.cap_hit = False
        self.warned = set()
        self.turn_active = False
        self.turn_answered = False
        self.last_text = None           # this turn's last answer text: an error that only repeats it is not said twice
        self.pending = {}           # request_id -> {"tool","raw","hash","expires"}
        self.decided = set()
        self.slash_queue = []       # slash command lines typed while a turn ran, oldest first (at most SLASH_QUEUE_MAX)
        self.stderr = collections.deque(maxlen=20)
        self.buf = {"assistant_text": "", "thinking": ""}
        self.buf_at = time.monotonic()
        self.msg_id = None
        self.n_partial = 0
        self.think_tokens = 0
        self.pieces = {}                # (kind, message_id) -> next piece index
        self.window = None              # the open permission window, or None
        self.mode = "ask"               # the console mode (MODE_RULES["exposed"])
        self.mode_req = None            # a set_permission_mode waiting for the CLI's reply
        self.mode_note = None           # one line for the model, put before the next prompt after a mode change
        self.cli_mode = None            # permissionMode as the CLI's last init reported it
        self.interrupting = False
        self.reset_seen = False
        self.hide_output = None         # a /cost or /usage turn: its output is not recorded
        self.mask_output = False        # a /context, /cost or /usage turn: account details masked
        self.cli_last = 0.0             # the CLI's cumulative total at the last result
        self.session_total = 0.0        # ours: survives /clear, counts /compact
        self.cli_budget = mgr.max_budget_usd    # the --max-budget-usd this process was launched with
        self.plan = False               # positively on a subscription plan (plan_billing): no budget flag, no budget stop
        self.awake = None               # the caffeinate process holding the Mac awake for Auto until, or None
        self.remote_ok = False          # a paired phone may drive this session (ui_session_remote = per-session); set at the Mac
        self.model = None
        self.provider = None            # (provider, model) when this session runs on another provider's model
        self.local_alias = None         # set when this session was started on a local model (one provider per session)
        self.context_window = None      # from result.modelUsage[model].contextWindow; never guessed
        self.last_usage = None          # (input, cache_read, cache_creation) of the last main-agent call
        self.tasks = {}                 # task_id -> agent/task record, while running
        self.agent_uses = {}            # Agent/Task tool_use_id -> record, until its result or a task_started
        self.terminal_cmds = list(SLASH_TERMINAL_DEFAULT)
        self.slash_cmds = []
        self.skills = []
        self.restarting = False         # restart() has taken this session: nothing is sent into it
        self.mcp_req = None             # the last mcp_status request: {"request_id", "at", "answered"}
        self.mcp_rows = None            # the last mcp_status answer: [{"name", "status", "pluginDir"}], or None
        self.mcp_first = None           # time.monotonic() of the first mcp_status ask
        self.plugin_dirs = []           # realpaths of the --plugin-dir folders this process was launched with
        self.reader = self.err_reader = None

    # -- the log ------------------------------------------------------------------------------------
    def emit(self, kind, data, force=False, cat=None, level=None, cap=CAP_CONTENT):
        cat, level = cat or KINDS[kind][0], level or KINDS[kind][1]
        with self.lock:
            if (self.cap_hit or self.ended) and not force:
                return None
            clean = scrub_tree(data, cap)
            old_seq, old_seg_path, old_seg_size, old_size = self.seq, self.seg_path, self.seg_size, self.size
            self.seq += 1
            ev = {"seq": self.seq, "ts": _iso(self.mgr.clock()), "session": self.id, "kind": kind,
                  "min_level": level, "cat": cat, "data": clean}
            line = (json.dumps(ev, ensure_ascii=False, sort_keys=False) + "\n").encode("utf-8")
            cap = self.mgr._output_cap(self)
            fd = None
            target_path = None
            target_existed = True
            write_start = None
            roll_free = None
            try:
                if not force and self.seg_size > 0 and self.seg_size + len(line) > self.mgr.segment_bytes:
                    folder = os.path.dirname(self.path)
                    try:
                        roll_free = shutil.disk_usage(folder).free
                    except OSError:
                        roll_free = None
                    if roll_free is not None and roll_free < MIN_FREE_BYTES:
                        self.seq -= 1
                        self.cap_hit = True
                        message = "the disk is nearly full (%d bytes free): the session was stopped" % roll_free
                        for _ in range(3):
                            if self.emit("error", {"text": message}, force=True) is not None:
                                break
                        threading.Thread(target=self.mgr.stop, args=(self.id, "disk nearly full"),
                                         daemon=True).start()
                        return None
                    self.seg_path = os.path.join(folder, "%s.s%010d.jsonl" % (self.id, ev["seq"]))
                    self.seg_size = 0
                if cap > 0 and self.size + len(line) > cap:
                    # the cap rolls the log: the oldest part goes, the session keeps running
                    self._roll_log(cap - len(line), ev["seq"])
                    old_seg_path, old_seg_size, old_size = self.seg_path, self.seg_size, self.size
                target_path = self.seg_path
                target_existed = os.path.exists(target_path)
                fd = os.open(target_path, os.O_WRONLY | os.O_APPEND | os.O_CREAT |
                             getattr(os, "O_BINARY", 0), 0o600)
                write_start = os.fstat(fd).st_size
                if os.write(fd, line) != len(line):
                    raise OSError("short write")
            except OSError:
                if fd is not None and write_start is not None:
                    try:
                        os.ftruncate(fd, write_start)
                    except OSError:
                        pass
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                    fd = None
                if target_path is not None and not target_existed:
                    try:
                        if os.path.getsize(target_path) == 0:
                            os.remove(target_path)
                    except OSError:
                        pass
                self.seq, self.seg_path, self.seg_size, self.size = (
                    old_seq, old_seg_path, old_seg_size, old_size)
                return None
            finally:
                if fd is not None:
                    os.close(fd)
            self.size += len(line)
            self.seg_size += len(line)
            if (roll_free is not None and roll_free < WARN_FREE_BYTES and
                    "disk_free" not in self.warned):
                if self.emit("error", {"text": "the disk has only %d bytes free; the session stops below 2 GiB"
                                       % roll_free}, force=True):
                    self.warned.add("disk_free")
            if not force and cap > 0:
                if 75 not in self.warned and self.size * 4 >= cap * 3:
                    self.warned.add(75)
                    if not self.emit("error", {"text": "the session log is 75%% full (%d of %d bytes); at the limit "
                                               "its oldest part is dropped and the session keeps running"
                                               % (self.size, cap)}, force=True):
                        self.warned.discard(75)
            return ev

    def _roll_log(self, target, seq):
        """The log reached its cap: drop the oldest segments until it holds at most `target` bytes. The segment being
        written is dropped only when the older ones are not enough; a new segment (named by `seq`) then starts."""
        folder = os.path.dirname(self.path)
        current = os.path.abspath(self.seg_path)

        def prune(skip):
            for _, p in log_segments(folder, self.id):
                if self.size <= target:
                    return
                if skip is not None and os.path.abspath(p) == skip:
                    continue
                try:
                    n = os.path.getsize(p)
                    os.remove(p)
                except OSError:
                    continue
                self.size = max(0, self.size - n)

        prune(current)
        if self.size > target and self.seg_size > 0:
            self.seg_path = os.path.join(folder, "%s.s%010d.jsonl" % (self.id, seq))
            self.seg_size = 0
            prune(os.path.abspath(self.seg_path))

    # -- writing to the child -----------------------------------------------------------------------
    def write(self, obj):
        # half a character pair goes back as the \udxxx escape it came as; every other byte is as it always was
        data = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8", "backslashreplace")
        with self.lock:
            if self.proc is None or self.proc.stdin is None or self.proc.poll() is not None:
                raise SessionError("the session's process is not running")
            try:
                self.proc.stdin.write(data)
                self.proc.stdin.flush()
            except (BrokenPipeError, OSError, ValueError) as exc:
                raise SessionError("could not write to the session: %s" % type(exc).__name__)

    def answer(self, request_id, allow, raw=None, message=""):
        # --- denial bookkeeping and turn‑limit checks ---
        if not allow:
            tool = (getattr(self, "turn_rid_tool", None) or {}).pop(request_id, None)
            if tool is None:
                pending_entry = getattr(self, "pending", {}).get(request_id)
                if pending_entry:
                    tool = pending_entry.get("tool")
            if tool:
                denials = getattr(self, "turn_denials", {})
                denials[tool] = denials.get(tool, 0) + 1
                self.turn_denials = denials
                deny_limit = _preset_limit(self.preset, "deny_limit")
                if deny_limit is not None and denials[tool] >= deny_limit and not getattr(self, "turn_cut", False):
                    self.turn_cut = True
                    # interrupt the turn without counting this interrupt as another denial
                    self.mgr.interrupt(self.id)
                    self.emit("turn_limit", {"reason": "denied", "tool": tool, "limit": deny_limit})
        # -------------------------------------------------
        if allow:
            resp = {"behavior": "allow", "updatedInput": raw if raw is not None else {}}
        else:
            resp = {"behavior": "deny", "message": message or "Denied"}
        self.write({"type": "control_response",
                    "response": {"subtype": "success", "request_id": request_id, "response": resp}})

    def deny_all(self, by, reason, send=True):
        """Deny every pending request (best effort to the child) and log each decision."""
        with self.lock:
            for rid in list(self.pending):
                self.pending.pop(rid)
                self.decided.add(rid)
                if send:
                    try:
                        self.answer(rid, False, message="Denied: %s" % reason)
                    except SessionError:
                        pass
                self.emit("approval_decision", {"request_id": rid, "decision": "deny", "by": by,
                                                "reason": reason}, force=True)

    # -- slash commands waiting for the turn end (J18) ------------------------------------------------
    def drop_queue(self, why):
        """Drop every waiting slash command and say so in the log. -> how many were dropped."""
        with self.lock:
            n = len(self.slash_queue)
            if not n:
                return 0
            self.slash_queue = []
            self.emit("slash_queue", {"stage": "dropped", "count": n, "waiting": 0,
                                      "why": scrub_text(str(why), CAP_SUMMARY),
                                      "text": "%d waiting command%s dropped: %s" % (n, "" if n == 1 else "s", why)},
                      force=True)
            return n

    def run_queued(self):
        """A turn ended: send the oldest waiting slash command (in its own thread, as a fresh send)."""
        with self.lock:
            if not self.slash_queue or self.closing or self.ended:
                return
            text = self.slash_queue.pop(0)
        threading.Thread(target=self._send_queued, args=(text,), daemon=True).start()

    def _send_queued(self, text):
        why = None
        try:
            got = self.mgr.send(self.id, text, queued=True)
            if isinstance(got, dict) and not got.get("queued"):
                why = str(got.get("reason") or "it could not run here")
        except Exception as exc:                            # noqa: BLE001 -- said in the log, the next one still runs
            why = str(exc) or type(exc).__name__
        if why is not None:
            self.emit("slash_queue", {"stage": "failed", "command": scrub_text(text, CAP_SUMMARY),
                                      "why": scrub_text(why, CAP_SUMMARY), "waiting": len(self.slash_queue)})
            self.run_queued()

    # -- reading from the child ---------------------------------------------------------------------
    def emit_piece(self, kind, data):
        key = (kind, data["message_id"])
        data["index"] = self.pieces.get(key, 0)
        if self.emit(kind, data) is not None:
            self.pieces[key] = data["index"] + 1

    def flush_partials(self):
        with self.lock:
            for kind in ("thinking", "assistant_text"):
                text = self.buf[kind]
                if text:
                    self.buf[kind] = ""
                    self.n_partial += 1
                    data = {"text": scrub_text(text, CAP_TEXT), "partial": True,
                            "message_id": self.msg_id or "partial-%d" % self.n_partial}
                    if kind == "thinking":
                        data["tokens"] = self.think_tokens
                    self.emit_piece(kind, data)
            self.buf_at = time.monotonic()

    def on_line(self, raw):
        try:
            obj = json.loads(raw)
        except ValueError:
            self.emit("system", {"subtype": "raw", "brief": scrub_text(raw.strip(), CAP_SUMMARY)})
            return
        if not isinstance(obj, dict):
            return
        with self.lock:
            if self.closing or self.ended:              # a stopping session takes nothing new (no fresh approvals)
                return
            self.last_activity = self.mgr.clock()
            if obj.get("type") == "system" and obj.get("subtype") == "init" and self.plan \
                    and getattr(self, "spend_mode", "auto") == "auto":
                # plancaprr: an init that reports a key source (or none at all) is billed: our running total caps it
                if obj.get("apiKeySource") != "none":
                    self.plan = False
            handler = getattr(self, "_on_" + str(obj.get("type", "")), None)
            if handler is None:
                self.emit("system", {"subtype": str(obj.get("type", "unknown"))[:64],
                                     "brief": scrub_text(json.dumps(drop_account(obj))[:CAP_SUMMARY], CAP_SUMMARY)})
            else:
                handler(obj)
        if obj.get("type") == "result":
            self._spend_check(obj)                      # spendlimitrr: the owner's own limit, at the turn's end

    def _spend_total(self, obj):
        """The session's dollars so far: the CLI's running total (kept across a restarted child, whose own count
        starts again at zero), or the session's own total when that is higher."""
        cost = obj.get("total_cost_usd")
        if isinstance(cost, (int, float)) and not isinstance(cost, bool) and math.isfinite(cost) and cost >= 0:
            last = getattr(self, "spend_last", 0.0)
            if cost < last:
                self.spend_base = getattr(self, "spend_base", 0.0) + last
            self.spend_last = float(cost)
        total = getattr(self, "spend_base", 0.0) + getattr(self, "spend_last", 0.0)
        own = getattr(self, "session_total", None)
        if isinstance(own, (int, float)) and not isinstance(own, bool) and math.isfinite(own) and own > total:
            total = float(own)
        self.spend_seen = total
        return total

    def _spend_check(self, obj):
        """Turn end under ui_session_spend_limit: a number stops the session once its total reaches the figure
        (inside Auto until too); ask puts up the Continue or Stop card at each SPEND_ASK_STEP dollars and waits."""
        mode = getattr(self, "spend_mode", "auto")
        if mode not in ("number", "ask"):
            return
        stop = False
        with self.lock:
            if self.closing or self.ended:
                return
            total = self._spend_total(obj)
            if mode == "number":
                if total >= self.spend_limit:
                    stop = True
                    self.emit("error", {"text": "this session reached its spend limit of %s dollars (the gt setting "
                                                "%s): it is stopped" % (_spend_words(self.spend_limit), SPEND_SETTING)},
                              force=True)
            elif total >= getattr(self, "spend_next", SPEND_ASK_STEP) and not getattr(self, "spend_card", None):
                self._spend_ask(total)
        if stop:
            threading.Thread(target=self.mgr.stop, args=(self.spend_sid, "spend limit"), daemon=True).start()

    def _spend_ask(self, total):
        """The Continue or Stop card: a pending request with no timer, answered through the ordinary decision
        route (Allow = Continue, Deny = Stop). Until it is answered the session takes no prompt."""
        rid = "spend-" + secrets.token_hex(8)
        text = ("Spend check: this session has used about %s dollars. Continue or Stop? Allow = Continue (it runs "
                "on and asks again after the next %d dollars). Deny = Stop (the session ends). With no answer it "
                "stays paused; it never continues by itself."
                % (_spend_words(total), int(SPEND_ASK_STEP)))
        raw = {"question": text, "options": ["Continue", "Stop"]}
        digest = hash_action(rid, SPEND_TOOL, raw)
        self.pending[rid] = _SpendCard(tool=SPEND_TOOL, raw=raw, kind="spend", hash=digest, expires=math.inf,
                                       sha=None, spend=True)
        self.spend_card = rid
        self.emit("approval_request", {"request_id": rid, "tool": SPEND_TOOL, "name": SPEND_TOOL, "kind": "spend",
                                       "input_summary": text, "summary": text, "text": text, "input": raw,
                                       "action_hash": digest}, force=True)

    def _on_stream_event(self, obj):
        ev = obj.get("event") or {}
        t = ev.get("type")
        if t == "message_start":
            self.flush_partials()
            self.msg_id = str((ev.get("message") or {}).get("id") or "")[:128] or None
        elif t == "content_block_delta":
            d = ev.get("delta") or {}
            if d.get("type") == "text_delta":
                self.buf["assistant_text"] += str(d.get("text", ""))
            elif d.get("type") == "thinking_delta":
                self.buf["thinking"] += str(d.get("thinking") or "")
                if isinstance(d.get("estimated_tokens"), int):
                    self.think_tokens = d["estimated_tokens"]
            if (sum(len(v) for v in self.buf.values()) >= 200 or time.monotonic() - self.buf_at > 0.3):
                self.flush_partials()
        elif t in ("content_block_stop", "message_stop"):
            self.flush_partials()

    def _on_assistant(self, obj):
        self.flush_partials()
        msg = obj.get("message") or {}
        u = msg.get("usage")
        if isinstance(u, dict) and not obj.get("parent_tool_use_id"):
            self.last_usage = (_int(u.get("input_tokens")), _int(u.get("cache_read_input_tokens")),
                               _int(u.get("cache_creation_input_tokens")))
        mid = str(msg.get("id") or "")[:128] or self.msg_id or "msg-%d" % (self.seq + 1)
        for b in msg.get("content") or []:
            if not isinstance(b, dict):
                continue
            t = b.get("type")
            if t == "text":
                self.turn_answered = True
                self.last_text = self.shown(b.get("text", ""))
                self.emit("assistant_text", {"text": self.last_text, "partial": False, "message_id": mid})
            elif t == "thinking":
                # the CLI sends no thinking text (an empty block), only token estimates: show the count
                self.emit("thinking", {"text": scrub_text(b.get("thinking") or "", CAP_THINKING), "partial": False,
                                       "tokens": self.think_tokens, "message_id": mid})
                self.think_tokens = 0
            elif t == "tool_use":
                name = str(b.get("name", ""))[:128]
                if name in AGENT_TOOLS:
                    inp = b.get("input") if isinstance(b.get("input"), dict) else {}
                    self.agent_uses[str(b.get("id", ""))[:128]] = {
                        "id": str(b.get("id", ""))[:128], "kind": "agent",
                        "label": scrub_text(str(inp.get("description") or name), 80)[:80],
                        "started_at": self.mgr.clock(), "running": True}
                self.emit("tool_use", {"tool_use_id": str(b.get("id", ""))[:128], "name": name,
                                       "input_summary": summarize_input(name, b.get("input")),
                                       "input": scrub_input(b.get("input"))})

    def _on_user(self, obj):
        content = (obj.get("message") or {}).get("content")
        if isinstance(content, str):
            m = re.search(r"<local-command-stdout>(.*?)</local-command-stdout>", content, re.S)
            if m:
                self.turn_answered = True
                self.emit("assistant_text", {"text": self.shown(m.group(1)), "partial": False,
                                             "message_id": "local-%d" % (self.seq + 1)})
            return
        for b in content or []:
            if isinstance(b, dict) and b.get("type") == "tool_result":
                self.agent_uses.pop(str(b.get("tool_use_id", ""))[:128], None)
                text = flatten_content(b.get("content"))
                body = scrub_text(text, CAP_CONTENT)
                self.emit("tool_result", {"tool_use_id": str(b.get("tool_use_id", ""))[:128],
                                          "is_error": bool(b.get("is_error")), "summary": body[:CAP_SUMMARY],
                                          "size": len(text), "content": body})

    def shown(self, text):
        """Answer text as recorded: scrubbed, or a note when the turn is /cost or /usage (account details)."""
        if self.hide_output and not self.mgr.show_usage_commands:
            return ("[/%s output is not recorded: it shows account and plan details. "
                    "Run it in a terminal session to see it.]" % self.hide_output)
        if self.mask_output:
            return scrub_text(mask_account_text(str(text)), CAP_TEXT)
        return scrub_text(text, CAP_TEXT)

    def _on_system(self, obj):
        sub = str(obj.get("subtype", ""))[:64]
        if sub == "thinking_tokens":                       # folded into the thinking event, not logged on its own
            est = obj.get("estimated_tokens")
            if isinstance(est, int):
                self.think_tokens = est
                self.emit_piece("thinking", {"text": "", "partial": True, "tokens": est,
                                             "message_id": self.msg_id or "partial-%d" % self.n_partial})
            return
        if sub == "conversation_reset":
            self.reset_seen = True
        if sub.startswith("task_"):
            self._on_task(sub, obj)
        if sub == "init":
            if isinstance(obj.get("session_id"), str):
                self.cli_session_id = obj["session_id"][:128]          # a /clear gives a new one
                known = [i for i in getattr(self, "cli_ids", []) if i != self.cli_session_id]
                self.cli_ids = (known + [self.cli_session_id])[-50:]   # every one so far: a job keeps the id it was queued by
                self.mgr._carry_label(self)
            for key, attr in (("terminal_slash_commands", "terminal_cmds"), ("slash_commands", "slash_cmds")):
                names = obj.get(key)
                if isinstance(names, list):
                    setattr(self, attr, [str(n) for n in names[:200] if _SLASH_NAME.match(str(n))])
            skills = obj.get("skills")
            if isinstance(skills, list):
                names = [k.get("name") if isinstance(k, dict) else k for k in skills[:200]]
                self.skills = [str(n) for n in names if n and _SLASH_NAME.match(str(n))]
            if isinstance(obj.get("permissionMode"), str):
                self.cli_mode = obj["permissionMode"][:32]
            if isinstance(obj.get("model"), str):
                if obj["model"] != self.model:
                    self.context_window = None          # a new model: its window is learnt from its result
                self.model = obj["model"]
            brief = "model %s, %d tools, permission mode %s" % (
                obj.get("model", "?"), len(obj.get("tools") or []), obj.get("permissionMode", "?"))
        else:
            rest = {k: v for k, v in obj.items() if k not in ("type", "subtype", "session_id", "uuid")}
            brief = json.dumps(drop_account(rest), ensure_ascii=False)[:CAP_SUMMARY]
        self.emit("system", {"subtype": sub, "brief": scrub_text(drop_account(brief), CAP_SUMMARY)})

    def _on_task(self, sub, obj):
        tid = str(obj.get("task_id", ""))[:128]
        if not tid:
            return
        if sub == "task_started":
            self.agent_uses.pop(str(obj.get("tool_use_id", ""))[:128], None)
            self.tasks[tid] = {"id": tid, "kind": str(obj.get("task_type") or obj.get("subagent_type") or "task")[:40],
                               "label": scrub_text(str(obj.get("description") or "task"), 80)[:80],
                               "started_at": self.mgr.clock(), "running": True}
        elif sub == "task_updated":
            status = str((obj.get("patch") or {}).get("status") or "")
            if status in TASK_DONE:
                self.tasks.pop(tid, None)
        elif sub == "task_notification":
            if str(obj.get("status") or "") in TASK_DONE:
                self.tasks.pop(tid, None)

    def _on_rate_limit_event(self, obj):
        # plan utilisation: handed to gt_usage.py only, never emitted or logged
        try:
            blob = rate_limit_blob(obj)
            if blob is None:
                return None
            mgr = self.mgr
            now = mgr.clock()
            last = getattr(mgr, "_rate_limits_saved_at", None)
            if last is not None and now - last < 60:
                return None
            mgr._rate_limits_saved_at = now
            threading.Thread(target=save_rate_limits, args=(mgr.home, blob), daemon=True).start()
        except Exception:
            pass
        return None

    def _on_result(self, obj):
        self.flush_partials()
        armed, self.cut_armed = getattr(self, "cut_armed", None), None
        was_interrupted = self.interrupting
        text = obj.get("result")
        reply = text if isinstance(text, str) and text.strip() else self.last_text
        if isinstance(text, str) and text.strip() and not self.turn_answered and not obj.get("is_error"):
            self.emit("assistant_text", {"text": self.shown(text), "partial": False,
                                         "message_id": "result-%d" % (self.seq + 1)})
        # Our own running total. The CLI's total_cost_usd is cumulative per process, but /clear resets it to 0
        # and an interrupted turn reports 0 without resetting anything: only a reset we saw may lower it.
        try:
            cli = max(0.0, float(obj.get("total_cost_usd") or 0.0))
        except (TypeError, ValueError):
            cli = self.cli_last
        if cli >= self.cli_last:
            delta, self.cli_last = cli - self.cli_last, cli
        elif self.reset_seen:
            delta, self.cli_last = cli, cli
        else:
            delta = 0.0
        self.reset_seen = False
        self.session_total += delta
        mu = obj.get("modelUsage")
        if isinstance(mu, dict) and self.model in mu and isinstance(mu[self.model], dict):
            w = mu[self.model].get("contextWindow")
            self.context_window = w if isinstance(w, int) and w > 0 else None
        u = obj.get("usage") or {}
        self.emit("cost", {"tokens_in": _int(u.get("input_tokens")), "tokens_out": _int(u.get("output_tokens")),
                           "cache_read": _int(u.get("cache_read_input_tokens")),
                           "cache_write": _int(u.get("cache_creation_input_tokens")),
                           "usd": round(delta, 6), "session_total": round(self.session_total, 6),
                           "turns": _int(obj.get("num_turns"))})
        if self.interrupting:
            self.cut_carry = False                       # an interrupted turn carries nothing on
            self.emit("system", {"subtype": "interrupted", "brief": "the turn was interrupted"})
        elif obj.get("is_error"):
            said = self.shown(text) if isinstance(text, str) else ""
            if said == self.last_text and "not logged in" not in said.lower():     # the page knows that one by its words
                said = ""
            sub = obj.get("subtype", "?")
            self.emit("error", {"text": scrub_text("the turn ended in an error%s%s" % (
                "" if sub == "success" else " (%s)" % sub, ": " + said if said else ""), CAP_SUMMARY * 2)})
        self.interrupting = False
        self.hide_output = None
        self.mask_output = False
        self.turn_active = False
        self.turn_answered = False
        self.last_text = None
        budget = self.mgr._budget(self)
        if budget and self.session_total >= budget:
            self.emit("error", {"text": "budget reached ($%.4f of $%.2f): the session was stopped"
                                % (self.session_total, budget) if budget == self.mgr.max_budget_usd else
                                "budget reached (Auto until's raised spending limit): the session was stopped"})
            threading.Thread(target=self.mgr.stop, args=(self.id, "budget"), daemon=True).start()
        # /gt:gt-minimize asked for a cut (gt_compact.py request): in a terminal an in-session mod makes it; here the
        # console does, once the turn has ended cleanly
        # a cut that asked to carry on (`continue`, or a request's "resume": "send") sends the carry-on line itself
        carry = bool(getattr(self, "cut_carry", False))
        self.cut_carry = False
        drop_why = "the turn was interrupted" if was_interrupted else None
        if armed is not None:
            drop_why = drop_why or "the context is being cut"
            if obj.get("is_error") or was_interrupted:
                self.emit("context_cap", {"stage": "failed", "why": "the handoff turn did not finish: nothing was cut"})
            else:
                threading.Thread(target=_console_capture_cut, args=(self, armed, reply),
                                 kwargs={"carry": carry}, daemon=True).start()
        elif not obj.get("is_error"):
            cut = _take_cut_request(self)
            if cut:
                drop_why = drop_why or "the context is being cut"
                self.drop_queue(drop_why)                   # before the cut's own send can take the lock
                threading.Thread(target=_console_cut, args=(self, cut[0], cut[1]),
                                 kwargs={"carry": carry or (len(cut) > 2 and cut[2] == "send")}, daemon=True).start()
            elif carry:
                # `compact continue` with cut_handoff none: the bare /compact turn has just ended, there is no handoff
                # to attach, and the carry-on line is still owed
                threading.Thread(target=_carry_on, args=(self,), kwargs={"force": True}, daemon=True).start()
        # --- clear per‑turn state for time‑limit handling ---
        self.turn_started = None

        # ----- new context‑cap handling -----
        if _over_context_cap(self) and not getattr(self, "needs_clear", False):
            self.needs_clear = True
            state = _context_state(self) or (None, None)
            tokens, window = state
            pct = _preset_limit(getattr(self, "preset", None), "context_pct")
            self.emit("context_cap", {"stage": "over", "tokens": tokens, "window": window, "pct": pct})
            drop_why = drop_why or "the context passed its cap and is being cleared"
            self.drop_queue(drop_why)
            threading.Thread(target=_auto_clear, args=(self,), daemon=True).start()
        if drop_why:
            self.drop_queue(drop_why)
        else:
            self.run_queued()

    def _on_control_request(self, obj):
        rid = str(obj.get("request_id", ""))[:128]
        req = obj.get("request") or {}
        if req.get("subtype") != "can_use_tool" or not rid:
            self.emit("system", {"subtype": "control_request_refused",
                                 "brief": "unsupported control request %s" % str(req.get("subtype"))[:64]})
            try:
                self.write({"type": "control_response", "response": {
                    "subtype": "error", "request_id": rid, "error": "not supported by the gt console"}})
            except SessionError:
                pass
            return
        tool = str(req.get("tool_name", ""))[:128]
        raw = req.get("input") if req.get("input") is not None else {}
        h = hash_action(rid, tool, raw)
        wait = self.mgr.approval_seconds                 # None: no timer (no preset sets one)
        expires = math.inf if wait is None else self.mgr.clock() + wait
        kind = {"AskUserQuestion": "question", "ExitPlanMode": "plan"}.get(tool, "tool")
        # --- early cut handling for already‑cut turns ---
        if getattr(self, "turn_cut", False) and kind == "tool":
            self.answer(rid, False, raw=raw, message="turn limit: too many tool calls")
            return
        # -----------------------------------------------------------------
        card = {"request_id": rid, "kind": kind, "tool": tool, "summary": summarize_input(tool, raw),
                "input": scrub_input(raw, CAP_CONTENT), "action_hash": h,
                "expires_at": None if math.isinf(expires) else expires,
                "preset_cost": self.mgr.cost_preview(self.preset)}
        for key in ("description", "blocked_path", "decision_reason", "agent_id", "tool_use_id"):
            if req.get(key):
                card[key] = scrub_text(req[key], CAP_SUMMARY)
        if req.get("requires_user_interaction"):
            card["requires_user_interaction"] = True
        if kind == "question":
            card["questions"] = _questions(raw)
        elif kind == "plan" and isinstance(raw, dict):
            card["plan"] = scrub_text(raw.get("plan") or "", CAP_THINKING)
            if raw.get("planFilePath"):
                card["plan_file"] = scrub_text(raw["planFilePath"], CAP_SUMMARY)
        card = scrub_tree(card, CAP_CONTENT)
        self.pending[rid] = {"tool": tool, "raw": raw, "hash": h, "expires": expires, "kind": kind, "card": card,
                             "blocked_path": req.get("blocked_path"), "flagged": req.get("decision_reason_type")}
        # --- per‑turn tool‑count and limit enforcement ---
        if kind == "tool":
            self.turn_tool_count = getattr(self, "turn_tool_count", 0) + 1
            rid_tool = getattr(self, "turn_rid_tool", None)          # remember which tool each request was for:
            if rid_tool is None:                                      # decide() drops the pending entry before answer()
                rid_tool = self.turn_rid_tool = {}
            rid_tool[rid] = tool
            turn_limit = _preset_limit(self.preset, "turn_tools")
            if turn_limit is not None and self.turn_tool_count > turn_limit and not getattr(self, "turn_cut", False):
                self.answer(rid, False, raw=raw, message="turn limit: too many tool calls")
                self.turn_cut = True
                self.mgr.interrupt(self.id)
                self.emit("turn_limit", {"reason": "tool calls", "limit": turn_limit})
                return
        # -----------------------------------------------------------------
        ok, why = self.mgr._rules_for(self, tool, raw, kind=kind, blocked_path=req.get("blocked_path"),
                                      agent=req.get("agent_id"), flagged=req.get("decision_reason_type"))
        w = self.window
        hit = None
        if not ok and w is not None and w.get("until") and kind == "tool":
            # Auto until refuses every tool request off its rules at once (owner, 2026-11-12): nobody is there to
            # answer a card, so waiting APPROVAL_SECONDS only stalls the run. The reason names the protected place
            # when there is one, else the rule's own answer. Questions and plans still show a card.
            hit = self.mgr._protected(tool, raw, req.get("blocked_path"), req.get("decision_reason_type"), s=self) or \
                scrub_text(why or "not on Auto's rules", CAP_SUMMARY)
        if ok or hit:
            self.pending.pop(rid)
            self.decided.add(rid)
            if w is not None and w.get("until"):
                w["counts"]["ran" if ok else "refused"] += 1
            try:
                self.answer(rid, bool(ok), raw=raw, message=UNTIL_REFUSAL % hit)
            finally:
                # shown at the Steps level, not as a card: nothing for the person to answer
                self.emit("approval_decision", {"request_id": rid, "decision": "allow" if ok else "deny",
                                                "by": ("window:%s" % w["id"] if w is not None else "rule:gt-job") if ok else "auto-until",
                                                "reason": why if ok else hit, "tool": tool, "summary": card["summary"],
                                                "input": card["input"], "action_hash": h, "auto": True},
                          force=True, cat="step", level="steps")
            return
        if self.window is not None:
            card["window_why"] = scrub_text(why, CAP_SUMMARY)
        # the dialog's rows and their checksum stay in memory, beside the request: never in the log or the card the
        # phone reads, which keep the 4 KiB `input`
        rows, why_not = exact_rows(tool, raw)
        if rows is None:
            # no dialog without an Allow (owner, 2026-12-24): what cannot be shown exactly is refused at once,
            # whether a tool, a plan or a question, and Claude is told why so it can send the request smaller
            # or another way
            reason = scrub_text(why_not or "it could not be written out", CAP_SUMMARY)
            self.pending.pop(rid, None)
            self.decided.add(rid)
            try:
                self.answer(rid, False, raw=raw, message=NOT_SHOWN % reason)
            finally:
                self.emit("approval_decision", {"request_id": rid, "decision": "deny", "by": "console",
                                                "reason": reason, "tool": tool, "summary": card["summary"],
                                                "input": card["input"], "action_hash": h, "auto": True},
                          force=True, cat="step", level="steps")
            return
        # a request that looks like it holds a credential keeps its Allow: its rows are handed out only when the
        # person opens it (reveal_card), never with the card
        secret = rows is not None and secret_in(tool, raw, rows)
        self.pending[rid].update(rows=rows, sha=rows_sha(rows) if rows else None, open_first=secret)
        card["whole"] = rows is not None
        if secret:
            card["open_first"] = True
            card["secret_why"] = scrub_tree(secret_where(tool, raw, rows), CAP_SUMMARY)
        if why_not:
            card["not_exact"] = why_not
        if getattr(self, "waiting_since", None) is None:     # the turn's clock stands still from here
            self.waiting_since = self.mgr.clock()
        self.emit("approval_request", card)

    def _on_control_cancel_request(self, obj):
        rid = str(obj.get("request_id", ""))[:128]
        if self.pending.pop(rid, None) is not None:
            _turn_clock_resume(self)
            self.decided.add(rid)
            self.emit("approval_decision", {"request_id": rid, "decision": "deny", "by": "cli",
                                            "reason": "cancelled by the CLI"})

    def _on_control_response(self, obj):
        resp = obj.get("response") or {}
        mreq = self.mcp_req
        if mreq is not None and resp.get("request_id") == mreq["request_id"]:
            # only name, status and pluginDir are kept: the reply's config can hold secrets. Nothing is logged.
            rows = []
            try:
                inner = resp.get("response") if resp.get("subtype") == "success" else None
                lst = inner.get("mcpServers") if isinstance(inner, dict) else None
                if isinstance(lst, list):
                    for r in lst[:50]:
                        if not isinstance(r, dict):
                            rows = []
                            break
                        pd = r.get("pluginDir")
                        rows.append({"name": scrub_text(str(r.get("name")), 80),
                                     "status": scrub_text(str(r.get("status")), 80),
                                     "pluginDir": pd if isinstance(pd, str) else None})
            except Exception:                       # noqa: BLE001 -- malformed: an empty list
                rows = []
            with self.lock:
                mreq["answered"] = True
                self.mcp_rows = rows
            return
        req = self.mode_req
        if req is None or resp.get("request_id") != req["request_id"]:
            return
        self.mode_req = None
        if resp.get("subtype") == "success":
            if req.get("quiet"):                    # the CLI told of a return to Ask that was already logged
                return
            self.mode = req["to"]
            self.mode_note = mode_note(self.mode)
            if req.get("cancelled"):                # the console locked before the CLI confirmed: back to Ask
                self.mgr._mode_back(self, req["cancelled"], by="console", status="ended")
                return
            data = {"from": req["from"], "to": req["to"], "by": req["by"], "status": "applied"}
            if req.get("until"):
                w = self.mgr._open_mode_window(self, req["to"], req["by"], until=req["until"], awake=req.get("awake"))
                data.update(expires_at=req["until"], until=True, awake=w["awake_pid"] is not None,
                            budget_raised=self.cli_budget > self.mgr.max_budget_usd)
                if w.get("awake_note"):
                    data["awake_note"] = w["awake_note"]
            elif MODE_RULES["exposed"].get(req["to"], {}).get("loosens"):
                self.mgr._open_mode_window(self, req["to"], req["by"])
            self.emit("mode_change", data, force=True)
        else:
            self.mgr._mode_refused(self, req, scrub_text(str(resp.get("error") or "the CLI refused it"), CAP_SUMMARY))

    def read_stdout(self):
        out = self.proc.stdout
        while True:
            line = out.readline(MAX_LINE)
            if not line:
                break
            if not line.endswith(b"\n") and len(line) >= MAX_LINE:
                while line and not line.endswith(b"\n"):
                    line = out.readline(MAX_LINE)
                self.emit("system", {"subtype": "oversized", "brief": "a line over %d bytes was skipped" % MAX_LINE})
                continue
            self.on_line(line.decode("utf-8", errors="replace"))
        self.mgr._child_exited(self)

    def read_stderr(self):
        for line in self.proc.stderr:
            self.stderr.append(line.decode("utf-8", errors="replace").rstrip()[:CAP_SUMMARY])

    def state(self):
        with self.lock:
            if self.ended or self.closing:
                return "ended"
            now = self.mgr.clock()
            if any(p["expires"] > now for p in self.pending.values()):
                return "waiting_approval"
            return "running" if self.turn_active else "idle"


# --- the manager ----------------------------------------------------------------------------------------
def find_claude(home=None):
    """The claude program a session runs. The app that starts this server gives it a bare PATH (/usr/bin:/bin ...),
    so a bare "claude" is not found; look on PATH first, then where Claude Code installs itself. Falls back to the
    bare name (the start then fails with the usual message)."""
    hit = shutil.which("claude")
    if hit:
        return hit
    base = str(home) if home else os.path.expanduser("~")
    for d in (os.path.join(base, ".local", "bin"), "/opt/homebrew/bin", "/usr/local/bin",
              os.path.join(base, ".claude", "local"), os.path.join(base, ".npm-global", "bin")):
        cand = os.path.join(d, "claude")
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return "claude"


def _dart_jobs_for(session_id, root=None):
    """The detached DART jobs this session queued (read-only): [{"id","title","state","started"}], running first,
    then queued, then the 5 newest finished; at most 20. session_id: one id, or a tuple of every id the session has had."""
    import json
    if not session_id:
        return []
    ids = (session_id,) if isinstance(session_id, str) else session_id
    if root is None:
        root = os.path.join(os.path.expanduser("~"), ".gt-scratch", "dartq")
    out = []
    for folder, state in (("running", "running"), ("queue", "queued"), ("finished", "finished")):
        d = os.path.join(root, folder)
        try:
            names = sorted(n for n in os.listdir(d) if n.endswith(".json"))
        except (OSError, ValueError):
            continue
        found = []
        for n in names:
            p = os.path.join(d, n)
            try:
                with open(p, "r", encoding="utf-8") as fh:
                    job = json.load(fh)
                mtime = os.path.getmtime(p)
            except (UnicodeDecodeError, ValueError, OSError):
                continue
            if not isinstance(job, dict):
                continue
            sess = job.get("session")
            if not isinstance(sess, str) or sess not in ids:
                continue
            jid, title = job.get("id"), job.get("title")
            found.append((mtime, n, {"id": "" if jid is None else jid,
                                     "title": "" if title is None else title,
                                     "state": state, "started": job.get("started")}))
        if state == "finished":
            found.sort(key=lambda t: (t[0], t[1]), reverse=True)
            found = found[:5]
        out.extend(t[2] for t in found)
    return out[:20]


def _job_ids(s, session_id):
    """What a DART job of this console session may be recorded under: the console's id and Claude Code's own (a job record
    holds the latter), each one it has had. One id alone is returned as it is."""
    ids = [session_id]
    for i in list(getattr(s, "cli_ids", [])) + [getattr(s, "cli_session_id", None), getattr(s, "keep_id", None)]:
        if isinstance(i, str) and i and i not in ids:
            ids.append(i)
    return tuple(ids) if len(ids) > 1 else session_id


# -- a log that is behind the CLI's saved transcript (0.23.0, report only) ------------------------------------------
# The console's log can miss replies that the CLI did save. The events reply (and state(), where there is one) says
# so in "log_behind": the newest assistant message in the transcript of the CURRENT cli id (a /clear gives a new one)
# is more than LOG_BEHIND_GRACE seconds after the newest log event (the log is append-only, so that is the time its
# current file was last written). Only the transcript's tail is read, and at most once in LOG_BEHIND_EVERY seconds per
# session and cli id. Nothing is changed or repaired.
LOG_BEHIND_GRACE = 30
LOG_BEHIND_EVERY = 10
LOG_BEHIND_TAIL = 262144


def _transcript_time(value):
    """An ISO timestamp of a transcript line -> seconds since the epoch, or None."""
    import datetime as _dt
    if not isinstance(value, str) or not value or len(value) > 64:
        return None
    try:
        d = _dt.datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith(("Z", "z")) else value)
    except ValueError:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=_dt.timezone.utc)
    try:
        return d.timestamp()
    except (OverflowError, OSError, ValueError):
        return None


def transcript_newest_reply(path, tail=LOG_BEHIND_TAIL):
    """-> the time of the newest assistant message in the last `tail` bytes of the transcript, or None."""
    try:
        with open(path, "rb") as fh:
            start = max(0, os.fstat(fh.fileno()).st_size - tail)
            fh.seek(start)
            data = fh.read(tail)
    except OSError:
        return None
    lines = data.split(b"\n")
    if start:
        lines = lines[1:]                                   # the first one is cut
    newest = None
    for raw in lines:
        if b'"assistant"' not in raw:
            continue
        try:
            obj = json.loads(raw)
        except (ValueError, RecursionError):
            continue
        if not isinstance(obj, dict) or obj.get("type") != "assistant":
            continue
        t = _transcript_time(obj.get("timestamp"))
        if t is not None and (newest is None or t > newest):
            newest = t
    return newest


def log_behind(s, homes):
    """-> True when the CLI's saved transcript of session `s` holds a reply newer than the session's log (by more
    than the grace). The answer is kept for LOG_BEHIND_EVERY seconds; what cannot be read is "not behind"."""
    cli_id = getattr(s, "cli_session_id", None)
    if not cli_id:
        return False
    now = time.monotonic()
    with s.lock:
        kept = getattr(s, "_log_behind", None)
        if kept and kept[1] == cli_id and 0 <= now - kept[0] < LOG_BEHIND_EVERY:
            return kept[2]
        s._log_behind = (now, cli_id, kept[2] if kept and kept[1] == cli_id else False)   # one reader at a time
    behind = False
    try:
        path = None
        for home in homes:
            path = transcript_for(home, cli_id) if home else None
            if path:
                break
        newest = transcript_newest_reply(path) if path else None
        if newest is not None:
            try:
                logged = os.path.getmtime(s.seg_path)
            except OSError:
                logged = s.started
            behind = newest - logged > LOG_BEHIND_GRACE
    except Exception:
        behind = False
    with s.lock:
        s._log_behind = (now, cli_id, behind)
    return behind


def _reports_log_behind(cls):
    """events() of a session this process holds adds "log_behind": true when its log is behind; state(), where the
    class has one, always says "log_behind": bool. Both are wrapped, nothing else in the reply changes."""
    def wrap(name, always):
        inner = getattr(cls, name, None)
        if inner is None:
            return

        def method(self, session_id, *args, **kwargs):
            out = inner(self, session_id, *args, **kwargs)
            if isinstance(out, dict):
                try:
                    s = self.sessions.get(session_id)
                except (AttributeError, TypeError):
                    s = None
                if s is not None:
                    try:
                        behind = bool(log_behind(s, (self.home, getattr(self, "child_home", None))))
                        if behind or always:
                            out["log_behind"] = behind
                    except Exception:
                        pass
            return out

        method.__doc__ = inner.__doc__
        method.__name__ = getattr(inner, "__name__", name)
        setattr(cls, name, method)

    wrap("state", True)
    wrap("events", False)
    return cls


@_reports_log_behind
class SessionManager:
    _tl = threading.local()     # the session whose folder the guards are judging right now (per thread)

    def __init__(self, home, project_dir, claude_bin="claude", clock=time.time, *, max_sessions=MAX_SESSIONS,
                 approval_seconds=APPROVAL_SECONDS, idle_seconds=IDLE_SECONDS, prompts_per_hour=PROMPTS_PER_HOUR,
                 output_cap=OUTPUT_CAP, model=None, tick_interval=1.0, max_budget_usd=MAX_BUDGET_USD,
                 plugin_dir=None, child_home=None, vault_path=None, phone_forever=False,
                 window_allow_test_runners=True, show_usage_commands=False, ps_cache_seconds=2.0,
                 until_budget_usd=UNTIL_BUDGET_USD, until_output_cap=UNTIL_OUTPUT_CAP, until_allowed=None,
                 caffeinate_bin=None, platform=None, extra_env=None, local_refused=None, proxy_url=None,
                 segment_bytes=SEGMENT_BYTES, security_mode=None, test_runs=None):
        self.provider_script = PROVIDER_SCRIPT         # gt_provider.py; a test points it at a stand-in
        self.extra_env = dict(extra_env or {})         # a local model's environment (load_local_env); never logged
        self.proxy_url = proxy_url or ""               # model_proxy_url: the one address every session's model calls go to
        self.local_refused = local_refused             # why the local-model settings were refused: sessions then refuse to start
        self.home = os.path.abspath(home)
        self.project_dir = os.path.abspath(project_dir)
        self._phone_lock = threading.Lock()
        self._phone_started = []                        # (session id, start time) of sessions a phone started
        self.claude_bin = [claude_bin] if isinstance(claude_bin, str) else list(claude_bin)
        if self.claude_bin == ["claude"]:
            self.claude_bin = [find_claude(home)]
        self.clock = clock
        self.max_sessions, self.approval_seconds, self.idle_seconds = max_sessions, approval_seconds, idle_seconds
        self.prompts_per_hour, self.output_cap, self.model = prompts_per_hour, output_cap, model
        self.segment_bytes = max(1, int(segment_bytes))
        # security_mode: "match-claude" (read and full follow the owner's Claude Code settings) or "gt" (they are
        # treated like any other preset). Given, or read from the settings; unreadable or unknown: "gt", the stricter
        if security_mode is None:
            try:
                import gt_settings
                security_mode = gt_settings.get("security_mode")
            except Exception:
                security_mode = "gt"
        self.security_mode = security_mode if security_mode in ("match-claude", "gt") else "gt"
        # test_runs: "ask" (a parity session's test-runner Bash commands ask first) or "claude" (nothing added: the
        # owner's Claude Code settings decide). Given, or read from the settings; unreadable or unknown: "ask", the stricter
        if test_runs is None:
            try:
                import gt_settings
                test_runs = gt_settings.get("console_test_runs")
            except Exception:
                test_runs = "ask"
        self.test_runs = test_runs if test_runs in ("ask", "claude") else "ask"
        self.max_budget_usd = float(max_budget_usd)
        # Auto until's raised limits (never below the defaults), and whether a new process may be launched with
        # the raised budget (a callable: gt_ui passes "Auto until can be switched on here"); see UNTIL_BUDGET_USD
        self.until_budget_usd = max(self.max_budget_usd, float(until_budget_usd))
        self.until_output_cap = max(int(output_cap), int(until_output_cap))
        self.until_allowed = until_allowed
        # caffeinate for Auto until: macOS only (elsewhere skipped); a test passes its own argv list
        self.caffeinate = None
        if (sys.platform if platform is None else platform) == "darwin":
            if caffeinate_bin is not None:
                self.caffeinate = [caffeinate_bin] if isinstance(caffeinate_bin, str) else list(caffeinate_bin)
            elif os.path.isfile(CAFFEINATE):
                self.caffeinate = [CAFFEINATE]
        # the gt plugin whose hooks guard a tool preset: given, or found from the installed plugins
        self._plugin_given = bool(plugin_dir)
        self.plugin_dir = os.path.abspath(plugin_dir) if plugin_dir else find_gt_plugin(self.home)
        self.extra_plugin_dirs = find_gt_extra_plugins(self.home)
        # the child's HOME (its Claude login lives there); the log and the server stay under `home`
        self.child_home = os.path.abspath(child_home) if child_home else None
        self.vault_path = os.path.abspath(vault_path) if vault_path else self._find_vault()
        self.phone_forever = bool(phone_forever)
        self.window_allow_test_runners = bool(window_allow_test_runners)
        # True (the local loopback page): /context, /cost, /usage output is recorded with its figures, the
        # account masked. False (the default, any future phone client): /cost and /usage become a note.
        self.show_usage_commands = bool(show_usage_commands)
        self.ps_cache_seconds = float(ps_cache_seconds)
        self._ps_cache = (None, None)       # (monotonic time, rows or None)
        self.dir = os.path.join(self.home, ".claude", "golden-thread", "state", "ui-sessions")
        self.lock = threading.RLock()
        self.sessions = {}
        self.sends = collections.deque()
        self._stop_ticker = threading.Event()
        if tick_interval:
            threading.Thread(target=self._ticker, args=(tick_interval,), daemon=True).start()

    # -- helpers ------------------------------------------------------------------------------------
    def _ensure_dir(self):
        os.makedirs(self.dir, mode=0o700, exist_ok=True)
        os.chmod(self.dir, 0o700)

    def _path(self, sid):
        if not isinstance(sid, str) or not SESSION_ID.match(sid):
            raise SessionError("not a session id")
        return os.path.join(self.dir, sid + ".jsonl")

    def _live(self, sid):
        self._path(sid)
        with self.lock:
            s = self.sessions.get(sid)
        if s is None or s.ended:
            raise SessionError("no live session %s" % sid)
        return s

    def _env(self, extra=None):
        env = {k: os.environ[k] for k in ENV_ALLOW if k in os.environ}
        # a server started by the app has a bare PATH: add the folder claude was found in (and Homebrew's), after the rest
        if "PATH" in env and os.path.isabs(self.claude_bin[0]):
            have = env["PATH"].split(os.pathsep)
            for d in (os.path.dirname(self.claude_bin[0]), "/opt/homebrew/bin"):
                if d and os.path.isdir(d) and d not in have:
                    have.append(d)
            env["PATH"] = os.pathsep.join(have)
        if self.child_home:
            env["HOME"] = self.child_home
        if self.proxy_url:                              # the proxy address replaces Anthropic's address, and the proxy's own login value and model names, read by name from the owner's settings.json, go with it, only for a loopback proxy
            env["ANTHROPIC_BASE_URL"] = self.proxy_url
            import gt_proxy_env
            env.update(gt_proxy_env.proxy_env(self.home, self.proxy_url))
        env.update(self.extra_env if extra is None else extra)
        return env

    def _child_home_dir(self):
        return self.child_home or os.environ.get("HOME") or self.home

    def _find_vault(self):
        for h in (self.home, os.environ.get("HOME")):
            try:
                with open(os.path.join(h or "", ".claude", "vault-config.json"), "r", encoding="utf-8") as f:
                    v = json.load(f).get("vault_path")
                if isinstance(v, str) and v:
                    return os.path.abspath(os.path.expanduser(v))
            except (OSError, ValueError, AttributeError):
                continue
        return None

    def _launch_budget(self):
        """The --max-budget-usd a new process gets: the raised Auto until figure only while until_allowed() says
        Auto until can be switched on here (fails closed to the default)."""
        try:
            raised = bool(self.until_allowed()) if callable(self.until_allowed) else False
        except Exception:                                   # noqa: BLE001 -- unknown: the default
            raised = False
        return self.until_budget_usd if raised else self.max_budget_usd

    def _until_open(self, s):
        """True while the session's Auto until window is open (no expiry check: emit() calls this under the lock)."""
        w = s.window
        return bool(w is not None and w.get("until") and (w["expires_at"] is None or self.clock() < w["expires_at"]))

    def _budget(self, s):
        """The spending limit that applies now: Auto until's raised one inside its window (never above what the
        process was launched with), else the default."""
        if getattr(s, "local_alias", None) or self.extra_env.get("ANTHROPIC_BASE_URL"):
            return 0                                        # a local model has no price: nothing to cap
        if getattr(s, "plan", False):
            return 0                                        # a subscription plan has no per-token price (plancaprr)
        if self._until_open(s):
            return min(self.until_budget_usd, getattr(s, "cli_budget", self.max_budget_usd))
        return self.max_budget_usd

    def _output_cap(self, s):
        return self.until_output_cap if self._until_open(s) else self.output_cap

    def _argv(self, preset, budget=None, model=None, env=None, keep_id=None, wrap=None, resume=False, mode=None,
              plan=False):
        """`model` and `env`: this session's own (a model chosen at start); None: the manager's. `keep_id`: a uuid, and
        this session keeps its transcript under that id so the owner can `claude --resume` it at the terminal.
        `mode`: the Claude Code permission mode a parity preset starts in (acceptEdits, auto or plan: the console's
        start mode); None or anything else: ask. --permission-mode is always passed, so the CLI never starts in the
        owner's permissions.defaultMode on its own (security review H3)."""
        p = PRESETS[preset]
        model = self.model if model is None else model
        env = self.extra_env if env is None else env
        budget = self.max_budget_usd if budget is None else budget
        # a local model has no price: no --max-budget-usd for it (the dollar figure the CLI adds up is invented)
        # a session positively on a subscription plan (plan=True, from plan_billing) gets none either (plancaprr)
        spend = [] if env.get("ANTHROPIC_BASE_URL") or wrap or plan else ["--max-budget-usd", "%.2f" % budget]
        common = COMMON_ARGS
        if p["guards"]:
            common = [a for a in COMMON_ARGS if a != "--strict-mcp-config"]
        if keep_id:
            common = [a for a in common if a != "--no-session-persistence"] + ["--resume" if resume else "--session-id", keep_id]
        common = list(common)
        # the ask value; a claude that cannot be found is not probed (its launch fails anyway), so the default stays
        if self.claude_bin and shutil.which(str(self.claude_bin[0])):
            perm = permission_mode_for(self.claude_bin)
        else:
            perm = common[common.index("--permission-mode") + 1] if "--permission-mode" in common else "manual"
        if self._parity(preset):
            if "--setting-sources" in common:
                flag_index = common.index("--setting-sources")
                del common[flag_index:flag_index + 2]
            # never the owner's defaultMode by omission: the start mode's value when one is set, else ask.
            # bypassPermissions and dontAsk are not in this list, so they are never passed
            if mode in ("acceptEdits", "auto", "plan"):
                perm = mode
        if "--permission-mode" in common:
            common[common.index("--permission-mode") + 1] = perm
        else:
            common += ["--permission-mode", perm]
        tools = preset_tools(preset)                    # full without the spawners under agent_spawn "sessions"
        if preset == "full" and self._parity(preset):
            # a full session under Claude's settings: no --tools at all, so Claude Code offers its usual tools
            tools_opt = []
        else:
            tools_opt = ["--tools", ",".join(tools)]
        argv = self.claude_bin + common + spend + tools_opt
        if tools and not self._parity(preset):
            argv += ["--settings", json.dumps({"permissions": {"ask": ask_rules(tools)}}, separators=(",", ":"))]
        # a manager without the setting (an older or bare one) keeps the stricter "ask"
        if self._parity(preset) and "Bash" in p["tools"] and getattr(self, "test_runs", "ask") == "ask":
            # console_test_runs "ask": a parity session asks before a test run, whatever the owner's settings allow
            argv += ["--settings", json.dumps({"permissions": {"ask": [
                "Bash(pytest:*)", "Bash(python3 -m pytest:*)", "Bash(python3 -m unittest:*)"]}}, separators=(",", ":"))]
        argv += p["args"]
        if preset == "ask":
            # the chat-only preset loads no gt hooks (--setting-sources ""), so it has no clock from them: one small
            # settings hook adds the current time to each prompt's context (owner, 2026-11-19); the prompt text is untouched
            argv += ["--settings", json.dumps(CLOCK_HOOK_SETTINGS, separators=(",", ":"))]
        if p["guards"]:
            argv += ["--plugin-dir", self.plugin_dir]
            # Only add extra plugin directories if the preset allows it (default True)
            if p.get("extra_plugins", True):
                for d in self.extra_plugin_dirs:
                    argv += ["--plugin-dir", d]
        if model:
            argv += ["--model", str(model)]
        if env.get("ANTHROPIC_BASE_URL"):
            argv += ["--append-system-prompt", self._local_identity(model, env)]
        if wrap:
            # a session on another provider's model: claude runs under `gt_provider.py run <provider> --`, which starts
            # the checked translator for it and sets the base URL and token; the model comes from GT_AI_<P>_MODEL
            argv += ["--append-system-prompt", "You are the model named in your environment variable ANTHROPIC_MODEL, "
                     "served through gt's translator. You are not a Claude model, whatever any list or example in your "
                     "instructions says. If asked which model you are, say that."]
            return list(wrap) + argv
        return argv

    def _parity(self, preset):
        """True when this preset follows the owner's Claude Code settings: a parity preset (read, full), and only
        while security_mode is match-claude. Under gt it is treated like any other preset."""
        return self.security_mode == "match-claude" and preset in _PARITY_PRESETS

    def _local_identity(self, model=None, env=None):
        """What a local model is told about itself (a local model otherwise repeats the generic 'Opus 5.5' it has
        seen in Claude Code's prompts). Built from the validated settings: the model name and the local address,
        never the token."""
        from urllib.parse import urlparse
        env = self.extra_env if env is None else env
        host = urlparse(env.get("ANTHROPIC_BASE_URL", "")).netloc or "this machine"
        name = str(model or self.model or env.get("ANTHROPIC_MODEL") or "a local model")[:80]
        return ("You are %s, a model running locally on this Mac (reached through a local gt translator at %s). "
                "You are not a Claude model, whatever any list or example in your instructions says. If asked which "
                "model you are, say that. Your environment variables ANTHROPIC_BASE_URL and ANTHROPIC_MODEL name "
                "your backend." % (name, host))

    def _count_prompt(self):
        now = self.clock()
        with self.lock:
            while self.sends and self.sends[0] <= now - 3600:
                self.sends.popleft()
            if len(self.sends) >= self.prompts_per_hour:
                raise LimitError("prompt cap reached: %d an hour" % self.prompts_per_hour)
            self.sends.append(now)

    # -- the API ------------------------------------------------------------------------------------
    def cost_preview(self, preset):
        if preset not in PRESETS:
            raise ValueError("unknown preset %r" % (preset,))
        p = PRESETS[preset]
        return {"tokens_est": int(p["tokens_est"]), "note": preset_note(preset, self.security_mode)}

    def resume_check(self, cli_id):
        """-> {"id", "folder", "live": why it cannot be taken over yet, or None}. SessionError when it can never be
        taken over: no saved conversation, a folder the console cannot use, or a conversation whose content would go
        to another engine (one that another model answered, unless this console is fixed to that very model)."""
        path = transcript_for(self.home, cli_id)
        if not path:
            raise SessionError("there is no saved conversation with that session id")
        folder = resume_folder(path, (self.home, self.child_home))
        models = transcript_models(path)
        if models is None:
            raise SessionError("which model answered in that conversation cannot be told: carry it on at the terminal")
        fixed = self.extra_env.get("ANTHROPIC_MODEL") if self.extra_env.get("ANTHROPIC_BASE_URL") else None
        if not all(m.startswith("claude-") for m in models) and models != {fixed}:
            raise SessionError("a model that is not Claude answered in that conversation, and this console would send "
                               "it to another engine: carry it on at the terminal")
        with self.lock:
            here = self._holds(cli_id)
        why = "a session of this console already has it" if here else outside_holder(self.home, cli_id)
        return {"id": cli_id, "folder": folder, "live": why}

    def _holds(self, cli_id):
        return any(not s.ended and cli_id in (getattr(s, "keep_id", None), s.cli_session_id) for s in self.sessions.values())

    def start(self, preset, prompt=None, level="ask", model=None, local=None, folder=None, keep=True,
              provider=None, provider_model=None, resume=None, mode=None, images=None):
        """`model`: haiku, sonnet, opus or fable, run direct. `local`: {"alias", "base_url", "context"} for a session on a
        local model (the caller has checked the engine); its environment is built here and applies to this session
        alone. Neither: the manager's own model and environment, as before. Not both. `keep` (default True): the
        session keeps its transcript so it can be continued at the terminal (`go_live`). A session on a local model or
        a translator route (Codex, Gemini) keeps too: the resume command carries its non-secret environment, so the
        terminal reaches the same engine, which must be running then.

        `resume`: the id of a session that ran in a terminal; this one carries it on (same id, same memory) in the
        folder it ran in. Refused (LiveError) while that session is, or may be, still running.

        `mode`: "ask" starts the CLI in ask whatever the start mode setting says (a phone start). None: a parity
        preset starts in the console's start mode (gt_ui.start_mode: set only when the owner's settings say to follow
        Claude Code, and never bypassPermissions or dontAsk), and in ask when there is none or it cannot be read.
        Every other preset starts in ask. The value is in the launch argv, so it holds before the first prompt."""
        if mode not in (None, "ask"):
            raise ValueError("mode is 'ask' or not given")
        if images is not None:
            # the same rule send() uses, checked before any process starts
            if not (isinstance(images, list) and 0 < len(images) <= 5 and all(
                    isinstance(b, dict) and b.get("type") == "image" for b in images)):
                raise SessionError("images must be one to five image content blocks")
            if not (isinstance(prompt, str) and prompt.strip()):
                raise SessionError("images go with a message: give the first message some text")
        if resume is not None:
            if folder is not None or not keep:
                raise ValueError("a resumed session runs in its own folder and keeps its conversation")
            if local is not None or provider is not None:        # its content never moves to another engine
                raise ValueError("a resumed session keeps its engine: no local model or provider can be chosen")
            found = self.resume_check(resume)
            if found["live"]:
                raise LiveError("not resumed: %s. End it there first (/exit)." % found["live"])
            folder = found["folder"]
            if model is None and not self.extra_env.get("ANTHROPIC_BASE_URL"):
                model = resume_family(transcript_for(self.home, resume))
        if level not in LEVELS:
            raise ValueError("level %r is not available in this release (only 'ask')" % (level,))
        if preset not in PRESETS:
            raise ValueError("unknown preset %r" % (preset,))
        if self.local_refused:
            raise GuardError("the model settings were refused (%s); nothing was started, and no session "
                             "falls back to a cloud model" % self.local_refused)
        s_model = s_env = s_alias = None
        wrap = s_provider = None
        if provider is not None:
            # another provider's model through the translator: claude runs under gt_provider.py run
            if model is not None or local is not None:
                raise ValueError("a session starts on one model")
            if self.extra_env.get("ANTHROPIC_BASE_URL"):
                raise GuardError("this console is fixed to the local model it was started with (GT_UI_LOCAL_SETTINGS); "
                                 "a provider cannot be chosen per session")
            s_env = provider_setting(provider, provider_model)        # ValueError on a bad name
            wrap = [sys.executable, self.provider_script, "run", provider, "--"]
            s_provider = (provider, provider_model)
            try:
                import gt_provider as GP
                ent = GP.entries().get(provider)
                runs = bool(ent) and bool(ent.get("translator"))
                if not (runs and (not ent.get("needs") or GP.module_on(ent["needs"]))):
                    raise GuardError("the %s provider is not available here (the %s module is not installed "
                                     "or is switched off); nothing was started"
                                     % (provider, (ent or {}).get("needs") or "gt-ai-translator"))
            except ImportError:
                raise GuardError("this build does not include provider sessions")
            s_alias = None
        elif model is not None or local is not None:
            if model is not None and local is not None:
                raise ValueError("a session starts on one model")
            if self.extra_env.get("ANTHROPIC_BASE_URL"):
                raise GuardError("this console is fixed to the local model it was started with (GT_UI_LOCAL_SETTINGS); "
                                 "a model cannot be chosen per session")
            if model is not None:
                if model not in CLAUDE_START_MODELS:
                    raise ValueError("model is one of: %s" % ", ".join(CLAUDE_START_MODELS))
                s_model = model
            else:
                if not isinstance(local, dict):
                    raise ValueError("a local model is {alias, base_url, context}")
                s_env = local_session_env(local.get("base_url"), local.get("alias"), local.get("context"))
                s_model = s_alias = local["alias"]
        s_dir = self._session_folder(folder)
        _shapes()                                            # R1: fail closed before anything runs
        if PRESETS[preset]["guards"] and not _valid_plugin(self.plugin_dir):
            raise GuardError("the %s preset can act, and the gt plugin (its guard hooks) was not found: "
                             "refusing to run it unguarded" % preset)
        if prompt is not None and len(prompt) > MAX_PROMPT_CHARS:
            raise LimitError("prompt over %d characters" % MAX_PROMPT_CHARS)
        with self.lock:
            if resume is not None and self._holds(resume):       # a second start that passed the check above too
                raise LiveError("not resumed: a session of this console already has it")
            live = [s for s in self.sessions.values() if not s.ended and not s.closing]
            self._ensure_dir()
            sid = secrets.token_hex(8)
            s = _Session(self, sid, preset, self._path(sid))
            s.local_alias = s_alias
            s.provider = s_provider
            s.project_dir = s_dir
            s.local_context = (local or {}).get("context") if isinstance(local, dict) else None   # the engine's real per-slot window (v23 M4)
            s.keep_id = resume
            self.sessions[sid] = s
        kw = {}
        if os.name == "nt":
            kw["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            kw["start_new_session"] = True
        s.cli_budget = self._launch_budget()
        cli_mode = None                                          # None: ask
        if mode != "ask" and preset in PRESETS and self._parity(preset):
            try:
                ui = sys.modules.get("gt_ui")
                if ui is None or not hasattr(ui, "start_mode"):
                    main_mod = sys.modules.get("__main__")       # the console run as a script
                    ui = main_mod if hasattr(main_mod, "start_mode") else None
                if ui is None:
                    import gt_ui as ui                           # noqa: PLC0415
                want = ui.start_mode(self.home)
            except Exception:                                    # noqa: BLE001 -- unreadable: ask
                want = None
            if want in ("acceptEdits", "auto", "plan"):
                cli_mode = want
        keep_id = resume or (str(uuid.uuid4()) if keep else None)
        s.keep_id = keep_id
        try:
            launch_env = self._env(s_env)
            # spendlimitrr: the owner's ui_session_spend_limit, fixed for this session at its start
            s.spend_mode, s.spend_limit = spend_limit_setting()
            s.spend_sid, s.spend_card, s.spend_next = sid, None, SPEND_ASK_STEP
            s.spend_base = s.spend_last = s.spend_seen = 0.0
            if s.spend_mode == "auto":
                s.plan = (not wrap) and plan_billing(launch_env, s.project_dir)
            else:
                s.plan = True                                    # the built-in 100 dollar logic leaves it alone
                if s.spend_mode == "number":
                    s.cli_budget = s.spend_limit
            argv = self._argv(preset, s.cli_budget, s_model, s_env, keep_id=keep_id, wrap=wrap, resume=bool(resume),
                              mode=cli_mode, plan=s.plan)
            if s.spend_mode != "auto":                           # none, ask: no flag; a number: that figure
                argv = spend_argv(argv, s.spend_limit if s.spend_mode == "number" else None)
            s.plugin_dirs = [os.path.realpath(argv[i + 1]) for i, a in enumerate(argv[:-1])
                             if a == "--plugin-dir"] if PRESETS[preset]["guards"] else []
            s.proc = subprocess.Popen(argv, cwd=s.project_dir,
                                      env=launch_env,
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kw)
        except OSError as exc:
            s.ended = True
            s.emit("error", {"text": "could not start claude: %s" % type(exc).__name__}, force=True)
            s.emit("end", {"reason": "start failed"}, force=True)
            raise SessionError("could not start claude: %s" % type(exc).__name__)
        s.emit("system", {"subtype": "start", "brief": "preset %s, level %s; %s%s" % (
            preset, level, preset_note(preset, self.security_mode), "; kept for the terminal" if keep_id else "")})
        if resume:
            s.emit("system", {"subtype": "resume", "brief": "carrying on terminal session %s: Claude remembers it; "
                              "its earlier messages are not shown here" % resume[:8]})
        if keep_id:
            eff_env = s_env if s_env is not None else self.extra_env
            self._write_resume(sid, keep_id, s.project_dir, preset, env=eff_env if eff_env.get("ANTHROPIC_BASE_URL") else None,
                               model=s_model if s_model in CLAUDE_START_MODELS else None, provider=s_provider)
        s.reader = threading.Thread(target=s.read_stdout, daemon=True)
        s.err_reader = threading.Thread(target=s.read_stderr, daemon=True)
        s.reader.start()
        s.err_reader.start()
        if prompt:
            if images:
                self.send(sid, prompt, images=images)
            else:
                self.send(sid, prompt)
        return sid

    # -- continue a session at the terminal ("go live", owner request 2026-11-21) -----------------------------------
    def _resume_path(self, sid):
        self._path(sid)
        return os.path.join(self.dir, sid + ".resume.json")

    def _write_resume(self, sid, keep_id, folder, preset, env=None, model=None, provider=None):
        """What the terminal needs to pick the session up: the CLI's own id, the folder, the preset, and for a session
        on a local model or a translator route its environment (loopback URL, dummy token, model names) or for a
        Claude session its model. Mode 600."""
        try:
            self._ensure_dir()
            fd = os.open(self._resume_path(sid), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600)
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                json.dump({"cli_id": keep_id, "dir": folder, "preset": preset, "session_id": sid, "env": env or {},
                           "model": model, "provider": provider[0] if provider else None,
                           "provider_model": provider[1] if provider else None}, fh)
        except OSError:
            pass                                            # not kept = the button says so; nothing else depends on it

    def resume_info(self, sid):
        """-> {cli_id, dir, preset} for a session that kept its transcript, else None."""
        try:
            with open(self._resume_path(sid), encoding="utf-8") as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            return None
        if not (isinstance(d, dict) and isinstance(d.get("cli_id"), str) and RESUME_ID.match(d["cli_id"])
                and isinstance(d.get("dir"), str) and os.path.isdir(d["dir"])):
            return None
        env = {}
        if d.get("env"):
            try:
                env = _check_local_env(d["env"])           # the record is untrusted: same allow-list as a start
            except (ValueError, AttributeError):
                return None
        model = d.get("model") if d.get("model") in CLAUDE_START_MODELS else None
        prov = pmodel = None
        if d.get("provider"):
            try:
                provider_setting(d["provider"], d.get("provider_model"))     # the same checks as a start
            except ValueError:
                return None
            prov, pmodel = d["provider"], d["provider_model"]
        return {"cli_id": d["cli_id"], "dir": d["dir"], "preset": d.get("preset"), "env": env, "model": model,
                "provider": prov, "provider_model": pmodel}

    def go_live(self, sid):
        """Hand a kept session to the terminal: stop the headless process first (two processes never share one
        conversation), then say what to run. -> {command, dir, cli_id}. Raises SessionError when the session did not
        keep its transcript (it started with the option off, or on a local model) or the transcript is not on disk."""
        info = self.resume_info(sid)
        if info is None:
            raise SessionError("this session did not keep its conversation, so the terminal cannot resume it "
                               "(start it with 'Keep it so I can continue it in the terminal' on)")
        self.stop(sid, reason="continued in the terminal")
        with self.lock:
            s = self.sessions.get(sid)
        p = getattr(s, "proc", None)
        if p is not None:
            try:
                p.wait(timeout=10)
            except Exception:                               # noqa: BLE001
                raise SessionError("the headless session did not stop; nothing was handed over")
        if not transcript_for(self.home, info["cli_id"]):
            raise SessionError("the conversation has no saved transcript yet (it needs at least one turn); nothing "
                               "was handed over")
        return {"command": resume_command(info), "dir": info["dir"], "cli_id": info["cli_id"],
                "needs_engine": bool(info["env"] or info["provider"])}

    # -- a paired phone starts a session (design 21, stage 2) ------------------------------------------------------
    PHONE_START_LIVE_MAX = 4
    PHONE_START_PER_HOUR = 6
    PHONE_START_PRESET = "full"

    def _phone_start_on(self):
        try:
            with open(os.path.join(self.home, ".claude", "vault-config.json"), encoding="utf-8") as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            return False                                    # unreadable = off
        return isinstance(d, dict) and d.get("ui_phone_start") == "on"

    def _phone_session_folder(self):
        """A new empty folder, mode 700, in a normal working place: never under ~/.claude (the path guard blocks a
        session's own writes under ~/.claude/golden-thread/). The phone relay's phone_start_folder makes it when
        the relay handed it over (self.phone_new_folder); else, or when what it gave is not a real folder outside
        ~/.claude, one is made here under ~/gt-phone-sessions/."""
        guarded = os.path.realpath(os.path.join(self.home, ".claude"))

        def usable(p):
            if not isinstance(p, str) or not os.path.isabs(p) or os.path.islink(p) or not os.path.isdir(p):
                return False
            real = os.path.realpath(p)
            return real != guarded and not real.startswith(guarded + os.sep)

        make = getattr(self, "phone_new_folder", None)
        if callable(make):
            try:
                path = make()
            except Exception:                               # noqa: BLE001 -- the relay could not: made here instead
                path = None
            if usable(path):
                return os.path.realpath(path)
        d = os.path.join(self.home, "gt-phone-sessions")
        if os.path.islink(d):
            raise GuardError("gt-phone-sessions is a link: no folder was made for the phone's session")
        if os.path.exists(d) and not os.path.isdir(d):
            raise GuardError("gt-phone-sessions is a file, not a folder: the file is in the way, so no folder was "
                             "made for the phone's session")
        if not os.path.isdir(d):
            os.mkdir(d, 0o700)
        os.chmod(d, 0o700)
        path = os.path.join(d, secrets.token_hex(8))
        os.mkdir(path, 0o700)
        if not usable(path):
            try:
                os.rmdir(path)
            except OSError:
                pass
            raise GuardError("the folder for the phone's session would be under ~/.claude: none was made")
        return os.path.realpath(path)

    def _phone_table(self):
        """-> (the gt_engines module, the owner's engine table). Refusals are GuardError."""
        try:
            import gt_engines
        except ImportError:
            raise GuardError("this build does not include phone-started sessions")
        try:
            return gt_engines, gt_engines.load_table(os.path.join(self.home, ".config", "llm-engine", "engines.json"))
        except gt_engines.EngineError as exc:
            raise GuardError("the engine table is not usable: %s" % exc)

    def _live_by_engine(self):
        """{local alias: live sessions that run on it}: what stopping an engine would cut off."""
        with self.lock:
            rows = list(self.sessions.values())
        out = {}
        for s in rows:
            if s.local_alias and not s.ended and not s.closing:
                out[s.local_alias] = out.get(s.local_alias, 0) + 1
        return out

    def phone_engine(self, text=None, request=None, confirmed=False):
        """A paired phone's engine request, as free text (read by the front-door model) or as a structured request ->
        gt_engines' result {ok, text, needs_confirm?, plan?, engines?}. Same switch as phone starts; every action is a
        fixed script in gt_engines, checked against the owner's table."""
        if not self._phone_start_on():
            raise GuardError("engine requests from the phone are off; turn them on at the Mac: gt_settings.py set ui_phone_start on")
        gt_engines, table = self._phone_table()
        eng = gt_engines.Engines(table, live=self._live_by_engine,
                                 log_path=os.path.join(self.home, ".config", "llm-engine", "engines-log.jsonl"))
        try:
            req = eng.parse_text(text) if request is None else eng.check_request(request)
            return eng.perform(req, source="phone", confirmed=bool(confirmed))
        except gt_engines.EngineError as exc:
            raise GuardError(str(exc))

    def phone_start_options(self):
        """What the phone's New session sheet may offer: {"on": False}, or the owner's lists with each local model's
        engine up/down, the verbs the phone may use on each engine, and what is left of the limits. Never raises."""
        try:
            if not self._phone_start_on():
                return {"on": False}
            gt_engines, table = self._phone_table()
            eng = gt_engines.Engines(table, log_path=os.devnull)
            ps = table["phone_start"]
            models = [{"id": m, "label": m[6:] + " (local)" if m.startswith("local:") else m,
                       "up": bool(eng.health(table["engines"][m[6:]]["port"])) if m.startswith("local:") else None}
                      for m in ps["models"]]
            now = self.clock()
            with self._phone_lock:
                recent = [sid for sid, t in self._phone_started if now - t < 3600]
                live = sum(1 for sid, _ in self._phone_started if self._is_live(sid))
            engines = [{"engine": a, "up": bool(eng.health(e["port"])),
                        "verbs": [v for v in e["phone"] if v in ("boot", "stop", "swap")]}
                       for a, e in sorted(table["engines"].items())]
            return {"on": True, "models": models,
                    "folders": [{"path": f, "name": os.path.basename(f) or f} for f in ps["folders"]],
                    "engines": engines,
                    "left": {"live": max(0, self.PHONE_START_LIVE_MAX - live),
                             "hour": max(0, self.PHONE_START_PER_HOUR - len(recent))}}
        except Exception:                                   # noqa: BLE001 -- an unusable setup shows as off
            return {"on": False}

    def phone_start(self, model, folder, text):
        """Start a session for a paired phone -> its id. The relay has checked the request's shape and scope; every
        POLICY check is here: the ui_phone_start switch, the owner's lists (engines.json phone_start), the folder, the
        limits, Ask mode, and the session open to the phone from its start. Refusals are GuardError or LimitError."""
        if not self._phone_start_on():
            raise GuardError("starting a session from the phone is off; turn it on at the Mac: gt_settings.py set ui_phone_start on")
        gt_engines, table = self._phone_table()
        ps = table["phone_start"]
        if not isinstance(model, str) or model not in ps["models"]:
            raise GuardError("that model is not on the phone's list")
        if not isinstance(text, str) or not text.strip() or len(text) > 8000 or \
                any((ord(c) < 32 and c not in "\n\t") or c == "\x7f" for c in text):
            raise GuardError("a first prompt is 1 to 8000 characters, with no control characters")
        if folder != "new":
            real = os.path.realpath(folder) if isinstance(folder, str) and os.path.isabs(folder) else None
            if real is None or real not in ps["folders"] or not os.path.isdir(real):
                raise GuardError("that folder is not on the phone's list")
        with self._phone_lock:
            now = self.clock()
            self._phone_started = [(sid, t) for sid, t in self._phone_started if now - t < 3600 or self._is_live(sid)]
            if sum(1 for _, t in self._phone_started if now - t < 3600) >= self.PHONE_START_PER_HOUR:
                raise LimitError("at most %d phone starts an hour" % self.PHONE_START_PER_HOUR)
            if sum(1 for sid, _ in self._phone_started if self._is_live(sid)) >= self.PHONE_START_LIVE_MAX:
                raise LimitError("at most %d phone-started sessions at once" % self.PHONE_START_LIVE_MAX)
            kw = {}
            if model.startswith("local:"):
                alias = model[6:]
                port = table["engines"][alias]["port"]
                eng = gt_engines.Engines(table, log_path=os.path.join(self.home, ".config", "llm-engine", "engines-log.jsonl"))
                if not eng.health(port):
                    res = eng.perform({"verb": "boot", "engine": alias}, source="phone")
                    if not res.get("ok"):
                        raise GuardError("the model %s is not running and could not be started: %s" % (alias, res.get("text")))
                kw["local"] = {"alias": alias, "base_url": "http://127.0.0.1:%d" % port, "context": None}
            else:
                kw["model"] = model
            own = folder == "new"
            run_dir = self._phone_session_folder() if own else os.path.realpath(folder)
            try:
                sid = self.start(self.PHONE_START_PRESET, level="ask", folder=run_dir, mode="ask", **kw)
            except BaseException:
                if own:
                    try:
                        os.rmdir(run_dir)
                    except OSError:
                        pass
                raise
            self._phone_started.append((sid, now))
        self.set_remote(sid, True, "phone-start")
        self.send(sid, text, source="phone")
        return sid

    # -- one-button restart, and "are the MCP servers ready" (owner, 2026-12-24) ------------------------------------
    def _fresh_plugins(self):
        """Use the plugins installed now (unless a plugin folder was given to the manager). -> False when no gt
        plugin is found: both are then left as they were."""
        if self._plugin_given:
            return True
        found = find_gt_plugin(self.home)
        if not found:
            return False
        self.plugin_dir = found
        self.extra_plugin_dirs = find_gt_extra_plugins(self.home)
        return True

    def _installed_dirs(self):
        if self._plugin_given:
            dirs = [self.plugin_dir] + list(self.extra_plugin_dirs or [])
        else:
            dirs = [find_gt_plugin(self.home)] + list(find_gt_extra_plugins(self.home))
        return {os.path.realpath(d) for d in dirs if d}

    def restart_check(self, sid):
        """-> (session, the CLI session id a restart would resume). SessionError, and nothing changed, when the
        session cannot be restarted now."""
        s = self._live(sid)
        with s.lock:
            if s.restarting:
                raise SessionError("the session is already restarting")
            if s.turn_active or s.pending:
                raise SessionError("a turn is running or a request waits: wait for it to end, or interrupt it, "
                                   "then restart")
            if s.tasks or s.agent_uses:
                raise SessionError("background work is running: wait for it to end, then restart")
            if s.provider or s.local_alias or getattr(s, "local_context", None):
                raise SessionError("this session runs on another engine: restart it at the terminal")
            now_id = getattr(s, "cli_session_id", None)
            keep_id = getattr(s, "keep_id", None)
        if self.resume_info(sid) is None:
            raise SessionError("this session did not keep its conversation, so it cannot be resumed")
        cli_id = now_id if isinstance(now_id, str) and RESUME_ID.match(now_id) else keep_id
        if not transcript_for(self.home, cli_id):
            raise SessionError("the conversation has no saved transcript yet (it needs at least one turn): "
                               "nothing was stopped")
        self.resume_check(cli_id)                           # its "live" is this very session: ignored
        if PRESETS[s.preset]["guards"]:
            plugin = self.plugin_dir if self._plugin_given else find_gt_plugin(self.home)
            if not _valid_plugin(plugin):
                raise SessionError("the gt plugin was not found among the installed plugins, and this session's "
                                   "preset needs its guard hooks: nothing was stopped")
        return s, cli_id

    def _save_restart_handoff(self, s, cli_id):
        """Write the restart handoff (no model call) -> its path. OSError when it cannot be saved."""
        msgs = self.last_messages(s.id, 12)
        lines = ["# Handoff: gt-console session %s, before a restart" % s.id, "",
                 "Written %s by gt-console (restart) from the session's log, with no model call." % _iso(time.time()),
                 "",
                 "Folder: %s" % s.project_dir,
                 "Preset: %s" % s.preset,
                 "Carry it on at the terminal: claude --resume %s" % cli_id,
                 "", "## Last messages", ""]
        for m in msgs:
            lines.append(scrub_text("%s: %s" % (m["role"], m["text"]), CAP_TEXT))
            lines.append("")
        d = os.path.join(self.home, ".claude", "golden-thread", "expiry-guard")
        path = os.path.join(d, "handoff-console-%s-%d-%s.md" % (s.id, int(time.time()), secrets.token_hex(3)))
        os.makedirs(d, mode=0o700, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(lines) + "\n")
        return path

    def restart(self, sid, timed_ok=False):
        """Save a handoff, end the session's own process, and resume the same Claude session on the plugins
        installed now. -> {"session_id": the new session, "cli_id", "handoff": path}. Everything that can be
        refused is refused before anything is stopped."""
        s, cli_id = self.restart_check(sid)
        with s.lock:
            if s.restarting:
                raise SessionError("the session is already restarting")
            if s.ended or s.closing:
                raise SessionError("no live session %s" % sid)
            if s.turn_active or s.pending:
                raise SessionError("a turn is running or a request waits: wait for it to end, or interrupt it, "
                                   "then restart")
            s.restarting = True
        try:
            try:
                handoff = self._save_restart_handoff(s, cli_id)
            except OSError as e:
                raise SessionError("the handoff could not be saved (%s): nothing was stopped" % type(e).__name__)
            self._fresh_plugins()
            mode = s.mode
            was_until = self._until_open(s)
        except BaseException:
            s.restarting = False
            raise
        self.stop(sid, "restarted")
        p = s.proc                                          # the session's OWN handle: never a lookup by name or pid
        if p is not None:
            try:
                p.wait(timeout=RESTART_WAIT)
            except subprocess.TimeoutExpired:
                pass
            if p.poll() is None:
                raise SessionError("the old process did not stop; nothing was resumed")
        try:
            new = self.start(s.preset, resume=cli_id, mode="ask")
        except Exception as e:                              # noqa: BLE001
            raise SessionError("the session was stopped and not resumed (%s). Carry it on at the terminal: "
                               "claude --resume %s. Handoff: %s" % (e, cli_id, handoff))
        try:
            pr = getattr(s, "pending_resume", None)
            if pr:
                with self.lock:
                    ns = self.sessions.get(new)
                if ns is not None:
                    ns.pending_resume = pr
        except Exception:                                   # noqa: BLE001
            pass
        try:                                                # never looser than before; a failure leaves it in Ask
            if mode == "plan":
                self.set_mode(new, "plan", "restart")
            elif mode in ("acceptEdits", "auto") and timed_ok is True and not was_until:
                self.set_mode(new, mode, "restart", presence_ok=True)
        except Exception:                                   # noqa: BLE001
            pass
        return {"session_id": new, "cli_id": cli_id, "handoff": handoff}

    def servers_state(self, sid):
        """-> {"state": "none"|"checking"|"ready"|"failed", "servers": [{"name", "status"}], "why"}, judged only
        from the CLI's own mcp_status reply."""
        s = self._live(sid)
        if not PRESETS[s.preset]["guards"]:
            return {"state": "none", "servers": [], "why": "this session's preset loads no MCP servers"}
        now = time.monotonic()
        with s.lock:
            if s.mcp_first is None:
                s.mcp_first = now
            req = s.mcp_req
            if req is None or req.get("answered") or now - req["at"] > 5:
                rid = "mcp-" + secrets.token_hex(6)
                s.mcp_req = {"request_id": rid, "at": now, "answered": False}
                try:
                    s.write({"type": "control_request", "request_id": rid, "request": {"subtype": "mcp_status"}})
                except Exception:                           # noqa: BLE001 -- not asked: no answer, so never ready
                    pass
            rows = s.mcp_rows
            first = s.mcp_first
            started_with = set(s.plugin_dirs or [])
        late = now - first >= SERVERS_WAIT
        if rows is None:
            if late:
                return {"state": "failed", "servers": [], "why": "the session did not answer the server check"}
            return {"state": "checking", "servers": [], "why": ""}
        rows = rows[:50]
        servers = [{"name": r["name"], "status": r["status"]} for r in rows]
        gt, other_bad = [], []
        for r in rows:
            if r["name"].startswith(("plugin:gt:", "plugin:gt-")):
                gt.append(r)
            elif r["status"] != "connected":
                other_bad.append(r)
        note = ""
        if other_bad:
            note = "not gt's, and not holding it back: " + ", ".join(
                "%s is %s" % (r["name"], r["status"]) for r in other_bad)

        def failed(why):
            return {"state": "failed", "servers": servers, "why": why + ("; " + note if note else "")}

        bad = [r for r in gt if r["status"] not in ("connected", "pending")]
        if bad:
            return failed(", ".join("%s is %s" % (r["name"], r["status"]) for r in bad))
        if not any(r["name"] == "plugin:gt:gt-vault" for r in gt):
            return failed("plugin:gt:gt-vault is not among the session's servers")
        waiting = [r for r in gt if r["status"] == "pending"]
        if waiting:
            if late:
                return failed(", ".join("%s is still pending" % r["name"] for r in waiting))
            return {"state": "checking", "servers": servers, "why": note}
        installed = self._installed_dirs()
        stray = []
        for r in gt:
            pd = r.get("pluginDir")
            real = os.path.realpath(pd) if isinstance(pd, str) and pd else None
            if real is None or real not in started_with or real not in installed:
                stray.append(r["name"])
        if stray:
            return failed("%s does not run from the installed folder, so its writes are refused: restart the session"
                          % ", ".join(stray))
        return {"state": "ready", "servers": servers, "why": note}

    def _is_live(self, sid):
        with self.lock:
            s = self.sessions.get(sid)
        return bool(s is not None and not s.ended and not s.closing)

    def send(self, session_id, text, source=None, images=None, queued=False):
        """Send a prompt, or a slash command line verbatim. -> None, or for a command that cannot run headless
        {"use_terminal": True, "command": "/x", "reason": ...} and nothing is sent or counted. source "phone" (the
        phone relay) tags the prompt's event, so the console shows it came from the phone. `images` (0.23.0): image
        content blocks gt_ui_assets built from a pasted image; they go after the text, and the event notes the count."""
        if source not in (None, "phone"):
            raise SessionError("unknown prompt source")
        if images is not None and not (isinstance(images, list) and 0 < len(images) <= 5 and all(
                isinstance(b, dict) and b.get("type") == "image" for b in images)):
            raise SessionError("images must be one to five image content blocks")
        s = self._live(session_id)
        if getattr(s, "restarting", False):
            raise SessionError("the session is restarting; send it again in a moment")
        text = str(text)
        if strip_invisible_lead(text).startswith("/"):  # a slash command behind invisible characters is judged and sent bare
            text = strip_invisible_lead(text)
        original_text = text
        if len(original_text) > MAX_PROMPT_CHARS:
            raise LimitError("prompt over %d characters" % MAX_PROMPT_CHARS)

        with s.lock:
            mid = bool(s.turn_active)
        wait_turn = False
        if mid and original_text.strip().startswith("/"):
            if source == "phone" or images:
                raise SessionError("a command cannot be sent while a turn is running: wait for the turn to end or "
                                   "interrupt it")
            wait_turn = True                                # judged below, then kept for the turn end (J18)

        if getattr(s, "spend_card", None):                  # spendlimitrr, ask: paused until the card is answered
            raise LimitError("this session is paused at its spend check: choose Continue or Stop on the card first")

        # handle pending resume from a previous automatic clear
        if getattr(s, "pending_resume", None) and not original_text.lstrip().startswith("/"):
            write_text = "[handoff after a clear]\n" + s.pending_resume + "\n\n" + original_text
            emit_text = original_text + " [resume attached]"
            s.pending_resume = None
        else:
            write_text = original_text
            emit_text = original_text

        # an alias is judged, cut and masked as its command (/cost and /stats as /usage); the line is sent as typed
        canon = gt_slash_table.canonical(original_text) if original_text.lstrip().startswith("/") else original_text
        name = canon.strip()[1:].split(None, 1)[0].lower() if canon.strip().startswith("/") and canon.strip()[1:] else ""
        if s.mode_note and not write_text.lstrip().startswith("/"):
            write_text = s.mode_note + "\n\n" + write_text       # the model learns the mode changed; the shown prompt stays as typed
            s.mode_note = None
        cut = _minimize_command(canon)
        if cut is not None:
            kind, mode = cut[0], _cut_settings(self.home)[1]
            if kind == "clear" and mode == "none":
                raise SessionError("refused: a clear with cut_handoff none would end this session and carry nothing "
                                   "over; set cut_handoff to handoff or facts, or use /gt:gt-minimize compact")
            if mode == "none":
                write_text, name = "/compact", "compact"
            else:
                write_text, name = _capture_prompt(kind, mode), ""
        if name == "model" and s.local_alias:
            raise SessionError("/model is not available here: this session runs on the local model %s, and the provider "
                               "is fixed when a session starts (start a new session to use another model)" % s.local_alias)
        if name:
            route = gt_slash_table.decide(canon, "console", listed=self._listed(s), refused=s.terminal_cmds)
            if route["route"] == "terminal":
                return {"use_terminal": True, "command": "/" + route["name"],
                        "reason": "/%s does not run in a page session; open a terminal session for it" % route["name"]}
            if route["route"] == "unknown":                 # nothing is written and nothing is counted
                return {"unknown": True, "command": "/" + route["name"], "reason": route["why"]}
        if wait_turn:
            with s.lock:
                if s.turn_active and not (s.closing or s.ended):
                    if queued:
                        s.slash_queue.insert(0, original_text)      # its turn has not come yet: first again
                    elif len(s.slash_queue) >= SLASH_QUEUE_MAX:
                        raise LimitError("%d commands already wait for this turn to end (the most that can wait): "
                                         "this one was not kept; send it again once one has run, or interrupt the "
                                         "turn" % SLASH_QUEUE_MAX)
                    else:
                        s.slash_queue.append(original_text)
                    n = len(s.slash_queue)
                    shown = scrub_text(original_text.strip(), CAP_SUMMARY)
                    if not queued:
                        s.emit("slash_queue", {"stage": "queued", "command": shown, "waiting": n,
                                               "text": "%s waits for the turn to end (%d waiting)" % (shown, n)})
                    return {"queued": True, "command": shown, "waiting": n,
                            "reason": "%s runs when the turn ends (%d waiting)" % (shown, n)}
        self._count_prompt()
        pictures = []                  # the upload files holding the pictures, for the event's thumbnails
        if images:
            import gt_ui_assets
            pictures = gt_ui_assets.keep_pictures(images, self.home)
        with s.lock:
            content = write_text if not images else [{"type": "text", "text": write_text}] + list(images)
            s.write({"type": "user", "message": {"role": "user", "content": content}})
            mid_now = bool(s.turn_active)
            if not mid_now:
                s.turn_active = True
                s.turn_answered = False
                s.hide_output = name if name in ACCOUNT_OUTPUT else None
                s.mask_output = name in USAGE_OUTPUT
                if name == "clear":
                    s.reset_seen = True
                # the title-bar hint "N messages since the last clear" counts the owner's own messages, not slash commands
                s.msgs_since_clear = 0 if name == "clear" else getattr(s, "msgs_since_clear", 0) + (0 if name else 1)
                s.last_activity = self.clock()
                # --- per‑turn state initialisation ---
                s.turn_started = self.clock()
                s.turn_waited, s.waiting_since = 0.0, None
                s.turn_tool_count = 0
                s.turn_denials = {}
                s.turn_rid_tool = {}
                s.turn_cut = False
                s.cut_armed = cut[0] if cut is not None and name != "compact" else None
                s.cut_carry = bool(cut is not None and len(cut) > 1)     # `continue`: carry on after the cut
                # ------------------------------------------------
                data = {"text": scrub_text(emit_text, CAP_TEXT)}
                if images:
                    data["text"] += "\n[%d image%s attached]" % (len(images), "" if len(images) == 1 else "s")
                if pictures:
                    data["images"] = pictures
                if source:
                    data["source"] = source
                s.emit("user", data)
                if cut is not None and name == "compact":
                    s.emit("context_cap", {"stage": "cut", "kind": "compact", "handoff": False})
            else:
                s.msgs_since_clear = getattr(s, "msgs_since_clear", 0) + 1
                s.last_activity = self.clock()
                data = {"text": scrub_text(emit_text, CAP_TEXT)}
                if images:
                    data["text"] += "\n[%d image%s attached]" % (len(images), "" if len(images) == 1 else "s")
                if pictures:
                    data["images"] = pictures
                if source:
                    data["source"] = source
                data["mid_turn"] = True
                s.emit("user", data)
        return None

    def picture_thumb(self, path):
        """The phone's small copy of a picture an event names (gt_ui_assets.phone_thumb); None when there is none."""
        try:
            import gt_ui_assets
            return gt_ui_assets.phone_thumb(path, self.home)
        except Exception:                                   # noqa: BLE001 -- the feed goes without the picture
            return None

    @staticmethod
    def _listed(s):
        """The names the live session lists (its slash commands and its skills)."""
        return list(s.slash_cmds) + list(s.skills)

    @staticmethod
    def _routes(s):
        """name -> gt_slash_table's route for every name the table or the session knows, judged as send() judges."""
        listed, refused = SessionManager._listed(s), list(s.terminal_cmds)
        names = set(gt_slash_table.TABLE) | set(gt_slash_table.ALIASES) | set(refused) | set(listed)
        out = {}
        for n in names:
            if isinstance(n, str) and n:
                out[n] = gt_slash_table.decide("/" + n, "console", listed=listed, refused=refused)["route"]
        return out

    @staticmethod
    def _terminal(s):
        """Exactly the names send() answers with use_terminal: gt_slash_table routes them to a terminal."""
        return {n for n, r in SessionManager._routes(s).items() if r == "terminal"}

    def slash_info(self, session_id):
        """How each slash command behaves in this session, from gt_slash_table and the session's init lists."""
        self._path(session_id)
        with self.lock:
            s = self.sessions.get(session_id)
        if s is None:
            raise SessionError("no live session %s" % session_id)
        routes = self._routes(s)
        terminal = {n for n, r in routes.items() if r == "terminal"}
        local = [c for c in SLASH_LOCAL if c not in terminal]
        known = terminal | set(local) | set(SLASH_BILLS_NO_TURN)
        model = {n for n in set(SLASH_MODEL_TURN) | set(s.skills) if routes.get(n, "session") == "session"} - known
        other = set(s.slash_cmds) - known - model          # listed by the CLI, behaviour not measured
        return {"local": local, "terminal": sorted(terminal), "model_turn": sorted(model), "other": sorted(other),
                "console": sorted(n for n, r in routes.items() if r == "console"),
                "gone": sorted(n for n, r in routes.items() if r == "gone"),
                "bills_without_turn": list(SLASH_BILLS_NO_TURN), "warn": list(SLASH_WARN)}

    def interrupt(self, session_id):
        """End the running turn with the CLI's control interrupt (never SIGINT: that wedges the session).
        Pending approvals are denied. The session stays up; stop() is the kill switch. -> True if sent."""
        s = self._live(session_id)
        with s.lock:
            if not s.turn_active:
                return False
            s.interrupting = True
            s.write({"type": "control_request", "request_id": "int-" + secrets.token_hex(6),
                     "request": {"subtype": "interrupt"}})
            s.last_activity = self.clock()
            s.deny_all("interrupt", "the turn was interrupted")
            s.drop_queue("the turn was interrupted")
        return True

    # -- session modes ------------------------------------------------------------------------------
    def set_mode(self, session_id, mode, by, presence_ok=False, until=None, max_hours=None, keep_awake=False):
        """Ask the CLI to switch the session's permission mode. Only MODE_RULES["exposed"] modes. A loosening one
        (acceptEdits, auto) needs presence_ok=True (gt_ui's presence check): once the CLI accepts, its rules let
        matching calls through until the user switches down, a lock or the session's end. There is no timer. Auto
        alone may instead take `until` (epoch seconds) and `max_hours` (UNTIL_HOURS): Auto until, ending at
        min(until, now + max_hours). Any change ends the current spell at once, before the CLI replies (a
        switch only tightens until then). Asynchronous: the CLI's reply logs mode_change applied or refused; no
        reply in MODE_REPLY_SECONDS is a refusal. keep_awake=True (Auto until only) keeps the Mac awake with
        caffeinate from the CLI's acceptance to the end (macOS only; skipped elsewhere).
        -> {"status": "requested", ...}."""
        if keep_awake is not False and (keep_awake is not True or until is None):
            raise ApprovalError("keep_awake is True or False, and goes with Auto until only")
        spec = MODE_RULES["exposed"].get(mode) if isinstance(mode, str) else None
        if spec is None:
            why = MODE_RULES["never"].get(mode) if isinstance(mode, str) else None
            raise ApprovalError(("%s is never offered: %s" % (mode, why)) if why else "unknown mode %r" % (mode,))
        end = clamped = None
        if until is not None or max_hours is not None:
            if mode != "auto" or presence_ok is not True:
                raise ApprovalError("Auto until is Auto alone, with presence confirmed by the caller")
            if isinstance(max_hours, bool) or not isinstance(max_hours, int) or \
                    not UNTIL_HOURS[0] <= max_hours <= UNTIL_HOURS[1]:
                raise ApprovalError("Auto until lasts at most a whole number of hours, %d to %d" % UNTIL_HOURS)
            now = self.clock()
            if isinstance(until, bool) or not isinstance(until, (int, float)) or not (0 < until < 1e18) \
                    or until - now < UNTIL_MIN_SECONDS:
                raise ApprovalError("Auto until needs an end at least a minute from now")
            end = min(float(until), now + max_hours * 3600)
            clamped = end < until
        elif spec["loosens"]:
            if presence_ok is not True:
                raise ApprovalError("%s loosens the session: it needs presence, confirmed by the caller" % mode)
        s = self._live(session_id)
        with s.lock:
            if s.mode_req is not None:
                raise ApprovalError("a mode change is already waiting for the CLI")
            by = scrub_text(str(by or "?"), 64)
            frm = s.mode
            self._end_mode_window(s, "switched to %s" % mode, mode)   # tighten first: until the CLI replies, all ask
            rid = "mode-" + secrets.token_hex(6)
            s.write({"type": "control_request", "request_id": rid,
                     "request": {"subtype": "set_permission_mode", "mode": spec["cli"]}})
            s.mode_req = {"request_id": rid, "from": frm, "to": mode, "by": by, "at": self.clock(),
                          "until": end, "awake": bool(end and keep_awake)}
            data = {"from": frm, "to": mode, "by": by, "status": "requested"}
            if end:
                data.update(until=True, expires_at=end, clamped=clamped)
            s.emit("mode_change", data, force=True)
        return {"status": "requested", "mode": mode, "request_id": rid}

    def set_model(self, session_id, model, by):
        """Ask the CLI to change the model of a running session. `model` passes the check a new session's model
        passes (CLAUDE_START_MODELS); anything else is refused and nothing is written. An unknown or ended session
        is refused as in set_mode. Permission mode and approvals are untouched.
        -> {"status": "requested", ...}."""
        if not isinstance(model, str) or model not in CLAUDE_START_MODELS:
            raise ApprovalError("model is one of: %s" % ", ".join(CLAUDE_START_MODELS))
        s = self._live(session_id)
        with s.lock:
            by = scrub_text(str(by or "?"), 64)
            rid = "model-" + secrets.token_hex(6)
            s.write({"type": "control_request", "request_id": rid,
                     "request": {"subtype": "set_model", "model": model}})
            s.emit("system", {"subtype": "model_change", "model": model, "by": by, "status": "requested",
                              "text": "model set to %s by %s" % (model, by)}, force=True)
        return {"status": "requested", "model": model, "request_id": rid}

    def _open_mode_window(self, s, mode, by, until=None, awake=False):
        """The CLI accepted Accept edits or Auto: its rules apply from now until the mode is switched down or ends (no
        expiry), or to `until` for Auto until (no window_open event: the mode_change says it). Auto until with
        `awake` also starts caffeinate."""
        now = self.clock()
        with s.lock:
            w = {"id": secrets.token_hex(4), "mode": "until" if until else "window", "opened_at": now,
                 "expires_at": until or None, "client": "local", "opened_by": by,
                 "flavour": MODE_RULES["exposed"][mode]["flavour"], "next_reminder": None, "for_mode": mode,
                 "awake_pid": None}
            if until:
                w.update(until=True, counts={"ran": 0, "refused": 0, "unanswered": 0})
            s.window = w
            if until and awake:
                self._awake_start(s, w, until - now)
        return w

    def _awake_start(self, s, w, seconds):
        """caffeinate for an Auto until window: -i -s (no idle or system sleep), -t to the end, -w this process (it
        goes with the server). Not on a Mac: skipped, quietly. A start that fails is noted, never fatal."""
        self._awake_stop(s)
        if not self.caffeinate:
            return
        argv = self.caffeinate + ["-i", "-s", "-t", str(max(1, int(seconds) + 5)), "-w", str(os.getpid())]
        try:
            s.awake = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, close_fds=True,
                                       env={"PATH": "/usr/bin:/bin", "LANG": "C"})
            w["awake_pid"] = s.awake.pid
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            s.awake = None
            w["awake_note"] = "could not keep the Mac awake (%s)" % type(exc).__name__

    @staticmethod
    def _awake_stop(s):
        """End the session's caffeinate, if any, and reap it: no stray process is left."""
        p, s.awake = s.awake, None
        if p is None:
            return
        try:
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    p.kill()
            p.wait(timeout=2)
        except (OSError, subprocess.SubprocessError):
            pass

    def _until_end(self, s, w, data):
        """Auto until ended: the summary goes on its mode_change, caffeinate ends, the idle stop counts from now,
        and the default limits apply again: a session already past one stops (after this mode_change is logged)."""
        self._awake_stop(s)
        w["awake_pid"] = None
        c = dict(w["counts"])
        data.update(until=True, summary=c)
        data["reason"] = "%s; %d ran without asking, %d refused, %d unanswered" % (
            data.get("reason") or "ended", c["ran"], c["refused"], c["unanswered"])
        s.last_activity = self.clock()
        over = not getattr(s, "plan", False) and s.session_total >= self.max_budget_usd > 0
        if over and not s.ended and not s.closing:
            data["reason"] += "; the session is past the default limits, so it stops"
            threading.Thread(target=self.stop, args=(s.id, "limits restored after Auto until"), daemon=True).start()

    def _end_mode_window(self, s, reason="the mode changed", to="ask"):
        """Drop the timed spell's rules quietly (a mode change says why); Auto until logs its summary first."""
        with s.lock:
            w = s.window
            if w is not None and w.get("until"):
                data = {"from": s.mode, "to": to, "by": "console", "status": "ended", "reason": reason}
                self._until_end(s, w, data)
                s.emit("mode_change", data, force=True)
            if w is not None and w.get("for_mode"):
                s.window = None
            elif w is not None:
                self._close(s, reason)

    def _mode_back(self, s, reason, by="timer", status="expired"):
        """A timed mode ended (its time ran out, the console locked, the session ended): log it, the session is
        in Ask, and the CLI is told (quietly: its reply logs nothing more)."""
        with s.lock:
            frm, w = s.mode, s.window
            s.window = None
            s.mode = "ask"
            s.mode_note = mode_note("ask")
            data = {"from": frm, "to": "ask", "by": by, "status": status, "reason": scrub_text(reason, CAP_SUMMARY)}
            if w is not None and w.get("until"):
                self._until_end(s, w, data)
            s.emit("mode_change", data, force=True)
            if s.mode_req is None and not s.ended and not s.closing:
                rid = "mode-" + secrets.token_hex(6)
                try:
                    s.write({"type": "control_request", "request_id": rid,
                             "request": {"subtype": "set_permission_mode", "mode": "default"}})
                    s.mode_req = {"request_id": rid, "from": frm, "to": "ask", "by": by, "at": self.clock(),
                                  "quiet": True}
                except SessionError:
                    pass

    def _mode_refused(self, s, req, reason):
        with s.lock:
            data = {"from": req["from"], "to": req["to"], "by": req["by"], "status": "refused", "reason": reason}
            if req.get("quiet"):
                data["reason"] = "the CLI did not confirm the return to its default mode (%s); every call asks " \
                                 "here regardless" % reason
            elif MODE_RULES["exposed"].get(req["from"], {}).get("loosens"):
                s.mode = "ask"                      # its spell was ended when the change was asked for
                data["reason"] = reason + "; the session is in Ask"
            elif MODE_RULES["exposed"].get(req["to"], {}).get("loosens"):
                data["reason"] = reason + "; the session stays in %s" % s.mode
            s.emit("mode_change", data, force=True)

    def mode_state(self, session_id):
        """-> {"mode", "pending", "cli_mode", "expires_at", "until", "awake_until"}: expires_at (epoch seconds) is
        set only for Auto until; Accept edits and Auto without an end have none."""
        self._path(session_id)
        with self.lock:
            s = self.sessions.get(session_id)
        if s is None:
            return {"mode": None, "pending": None, "cli_mode": None, "expires_at": None,
                    "until": False, "awake_until": None}
        with s.lock:
            w = self._window(s)
            timed = w is not None and w.get("for_mode")
            awake = bool(timed and w.get("awake_pid") and s.awake is not None and s.awake.poll() is None)
            return {"mode": s.mode, "pending": s.mode_req["to"] if s.mode_req and not s.mode_req.get("quiet") else None,
                    "cli_mode": s.cli_mode, "expires_at": w["expires_at"] if timed else None,
                    "until": bool(timed and w.get("until")),
                    "awake_until": w["expires_at"] if awake else None}

    def holds_until(self):
        """True while some live session is in Auto until (gt_ui's own idle stop waits for its end)."""
        with self.lock:
            live = [s for s in self.sessions.values() if not s.ended and not s.closing]
        return any((self._window(s) or {}).get("until") for s in live)

    # -- permission windows -------------------------------------------------------------------------
    def open_window(self, session_id, duration, client, by, presence_ok=False, flavour="project"):
        """Open a permission window. gt_ui confirms presence first and passes presence_ok=True; the manager
        checks nothing else about presence. Raises ApprovalError for a duration or client the policy refuses."""
        if presence_ok is not True:
            raise ApprovalError("a window needs presence, confirmed by the caller")
        s = self._live(session_id)
        if isinstance(duration, bool) or duration not in WINDOW_DURATIONS:
            raise ApprovalError("a window is 1800 s, 7200 s, 'session' or 'forever'")
        allowed = WINDOW_POLICY.get(client) if isinstance(client, str) else None
        if allowed is None:
            raise ApprovalError("unknown client kind")
        if client == "app" and self.phone_forever:
            allowed = allowed + ("forever",)
        if duration not in allowed:
            raise ApprovalError("a %s client cannot open a %s window" % (client, WINDOW_MODES[duration]))
        if flavour not in WINDOW_FLAVOURS:
            raise ApprovalError("a window is 'project' or 'edits'")
        now = self.clock()
        with s.lock:
            if s.window is not None:
                self._close(s, "replaced")
            w = {"id": secrets.token_hex(4), "mode": WINDOW_MODES[duration], "opened_at": now,
                 "expires_at": now + duration if isinstance(duration, int) else None,
                 "client": client, "opened_by": scrub_text(str(by or "?"), 64), "flavour": flavour,
                 "next_reminder": now + WINDOW_REMINDER_SECONDS if duration == "forever" else None}
            s.window = w
            s.emit("window_open", {"window_id": w["id"], "mode": w["mode"], "expires_at": w["expires_at"],
                                   "client": client, "opened_by": w["opened_by"], "flavour": flavour}, force=True)
        return self.window_state(session_id)

    def _close(self, s, reason):
        with s.lock:
            w = s.window
            if w is None:
                return False
            if w.get("for_mode"):                   # a timed mode's spell: the session returns to Ask
                self._mode_back(s, reason, by="console", status="ended")
                return True
            s.window = None
            s.emit("window_close", {"window_id": w["id"], "mode": w["mode"], "reason": reason}, force=True)
            return True

    def _window(self, s):
        """The session's open window, closing it first if it has expired (never extended)."""
        with s.lock:
            w = s.window
            if w is not None and w["expires_at"] is not None and self.clock() >= w["expires_at"]:
                if w.get("until"):
                    self._mode_back(s, "Auto until reached its end")
                else:
                    self._close(s, "expired")
                return None
            return w

    def close_window(self, session_id, reason="closed"):
        self._path(session_id)
        with self.lock:
            s = self.sessions.get(session_id)
        return self._close(s, scrub_text(str(reason), CAP_SUMMARY)) if s is not None else False

    def lock_all(self, reason="locked"):
        """The console locked: every window and timed mode ends, Auto until included (owner 2026-12-16; the sessions
        keep running and keep asking). A timed mode the CLI has not confirmed yet is cancelled: its reply then
        returns the session to Ask."""
        why = "locked: %s" % scrub_text(str(reason), CAP_SUMMARY)
        with self.lock:
            live = list(self.sessions.values())
        for s in live:
            with s.lock:
                if s.mode_req is not None and (s.mode_req.get("until") or
                                               MODE_RULES["exposed"].get(s.mode_req.get("to"), {}).get("loosens")):
                    s.mode_req["cancelled"] = why
            self._close(s, why)

    def window_state(self, session_id):
        self._path(session_id)
        with self.lock:
            s = self.sessions.get(session_id)
        w = self._window(s) if s is not None else None
        if w is None:
            return {"open": False, "expires_at": None, "mode": None, "client": None, "opened_by": None,
                    "window_id": None, "banner": False, "flavour": None}
        return {"open": True, "expires_at": w["expires_at"], "mode": w["mode"], "client": w["client"],
                "opened_by": w["opened_by"], "window_id": w["id"], "banner": w["mode"] == "forever",
                "flavour": w["flavour"]}

    def would_auto_allow(self, session_id, tool, tool_input):
        """-> (allowed, why). The same check the runner makes on every request; the page's tooltip uses it."""
        self._path(session_id)
        with self.lock:
            s = self.sessions.get(session_id)
        if s is None:
            return False, "no live session"
        kind = {"AskUserQuestion": "question", "ExitPlanMode": "plan"}.get(tool, "tool")
        return self._rules_for(s, tool, tool_input, kind=kind)

    def _rules_for(self, s, tool, inp, kind="tool", blocked_path=None, agent=None, flagged=None):
        with self._rooted(s):
            return self._rules_for_in(s, tool, inp, kind, blocked_path, agent, flagged)

    def _rules_for_in(self, s, tool, inp, kind="tool", blocked_path=None, agent=None, flagged=None):
        if s.ended or s.closing:
            return False, "the session is ending"
        if tool == "Bash" and kind == "tool" and PRESETS.get(s.preset, {}).get("auto_gt_job"):
            # the orchestrator runs only gt-job: its Bash is judged by the strict gt-job grammar, never by the generic
            # list, and needs no window; anything the CLI flagged, and any other kind of card, still asks
            if blocked_path or flagged == "safetyCheck":
                return False, "the CLI flagged this request; that always asks"
            if not isinstance(inp, dict) or not set(inp) <= {"command", "description", "timeout"}:
                return False, "the request carries fields beyond a plain command (sandbox or background options always ask)"
            return self._gt_job_ok(inp.get("command"))
        w = self._window(s)
        if w is None:
            return False, ("the session is in %s: every request asks" % s.mode if s.mode in ("ask", "plan")
                           else "no permission window is open: every request asks")
        if self._parity(s.preset) and not w.get("until"):
            return False, "the owner's settings decide what runs here; a request the CLI raises is asked"
        if kind in WINDOW_RULES["always_ask_cards"]:
            return False, "a %s always asks" % kind
        if flagged == "safetyCheck":
            return False, "Claude Code flagged it as a sensitive file (its own safety check); that always asks"
        if tool not in WINDOW_RULES["auto_tools"]:
            return False, "%s always asks" % (tool or "this tool")
        if tool not in PRESETS[s.preset]["tools"]:
            return False, "%s is not in the %s preset" % (tool, s.preset)
        if tool not in WINDOW_FLAVOURS[w["flavour"]]:
            if w.get("for_mode"):
                return False, "%s lets only %s through" % ({"acceptEdits": "Accept edits", "auto": "Auto"}.get(
                    w["for_mode"], w["for_mode"]), " and ".join(WINDOW_FLAVOURS[w["flavour"]]))
            return False, "an %s window lets only %s through" % (w["flavour"], " and ".join(WINDOW_FLAVOURS[w["flavour"]]))
        if blocked_path:
            # A flagged path always asks. Outside the project, say so; inside it (a redirect target, say), the
            # tool's own rule gives the accurate reason, and a request the rule would pass still asks.
            if not self._inside_project(blocked_path):
                return False, "the CLI flagged a path outside its allowed directories"
            ok, why = self._tool_rule(tool, inp)
            if not ok:
                return ok, why
            return False, "the CLI flagged this request (%s); a window does not override that" % \
                os.path.basename(str(blocked_path))[:60]
        return self._tool_rule(tool, inp)

    def _session_folder(self, folder):
        """-> the real folder a session runs in: the manager's own when none is named, else `session_folder`."""
        if folder is None:
            return self.project_dir
        return session_folder(folder, (self.home, self.child_home))

    def _root(self):
        """The folder the guards judge against: the session being judged, else the manager's own."""
        s = getattr(self._tl, "s", None)
        return s.project_dir if s is not None else self.project_dir

    @contextlib.contextmanager
    def _rooted(self, s):
        prev = getattr(self._tl, "s", None)
        self._tl.s = s if s is not None else prev
        try:
            yield
        finally:
            self._tl.s = prev

    def _inside_project(self, path):
        if not isinstance(path, str) or not path:
            return False
        root = os.path.realpath(self._root())
        real = os.path.realpath(path if os.path.isabs(path) else os.path.join(root, path))
        return real == root or real.startswith(root + os.sep)

    def _protected(self, tool, inp, blocked_path=None, flagged=None, s=None):
        with self._rooted(s):
            return self._protected_in(tool, inp, blocked_path, flagged)

    def _protected_in(self, tool, inp, blocked_path=None, flagged=None):
        """Auto until: the protected place a request touches (outside the project, ~/.claude, the vault, .git, a
        credential name, a path the CLI flagged or its safety check) -> the reason, else None. Checks the paths
        a tool names and, for Bash, every word that looks like a path (split at shell punctuation and '=')."""
        if flagged == "safetyCheck":
            return "Claude Code flagged it as a sensitive file"
        inp = inp if isinstance(inp, dict) else {}
        paths = [blocked_path] + [inp.get(k) for k in ("file_path", "path", "notebook_path")]
        if tool == "Glob":
            ok, why = self._pattern_ok(inp.get("pattern"))
            if not ok and why != "no usable pattern":
                return why
        if tool == "Bash" and isinstance(inp.get("command"), str):
            try:
                words = shlex.split(inp["command"])
            except ValueError:
                words = inp["command"].split()
            for w in words:
                paths += [p for p in re.split(r"[;&|<>()`=\s]+", w)
                          if p and ("/" in p or p[0] in "~." or _name_hit(os.path.basename(p)))]
        for p in paths:
            if isinstance(p, str) and p:
                ok, why = self._path_ok(p)
                if not ok and why != "no usable path":
                    return why
        return None

    def _tool_rule(self, tool, inp):
        if not isinstance(inp, dict):
            return False, "the input is not an object"
        if tool == "Bash":
            return False, "Claude Code's own rules decide which commands run; the console asks for what they raise"
        if tool in ("Read", "Write", "Edit"):
            return self._path_ok(inp.get("file_path"))
        return self._search_ok(tool, inp)

    @staticmethod
    def _hidden_part(rel):
        return next((x for x in rel.split("/") if x.startswith(".") and x not in (".", "..")), None)

    def _plain_file_ok(self, path):
        """A named file: exists, a regular file, inside the project, not hidden, not a credential name."""
        ok, why = self._path_ok(path)
        if not ok:
            return ok, why
        root = os.path.realpath(self._root())
        full = path if os.path.isabs(path) else os.path.join(root, path)
        real = os.path.realpath(full)
        if not os.path.isfile(real):
            return False, "not an existing file: a search over a folder reaches hidden files"
        hid = self._hidden_part(os.path.relpath(real, root).replace(os.sep, "/")) or self._hidden_part(os.path.relpath(os.path.normpath(full), root).replace(os.sep, "/"))
        if hid:
            return False, "a hidden file or folder (%s) always asks" % hid
        return True, "one named file inside the project"

    def _search_ok(self, tool, inp):
        if tool == "Grep" and inp.get("type"):
            return False, "Grep by type can reach hidden or credential files"
        base = inp.get("path") or "."
        ok, why = self._path_ok(base)
        if not ok:
            return ok, why
        root = os.path.realpath(self._root())
        real = os.path.realpath(base if os.path.isabs(base) else os.path.join(root, base))
        if real != root:
            hid = self._hidden_part(os.path.relpath(real, root).replace(os.sep, "/"))
            if hid:
                return False, "a hidden file or folder (%s) always asks" % hid
        pat = inp.get("pattern") if tool == "Glob" else inp.get("glob")
        if tool == "Grep" and os.path.isfile(real):
            return self._plain_file_ok(base)
        if not isinstance(pat, str) or not pat:
            return False, "a search over a whole folder reaches hidden and credential files"
        ok, why = self._pattern_ok(pat)
        if not ok:
            return ok, why
        parts = pat.replace("\\", "/").split("/")
        last, lead = parts[-1], parts[:-1]
        for x in lead:
            if x != "**" and (any(c in x for c in _WILD) or x.startswith(".") or _name_hit(x) or x == ".."):
                return False, "the pattern's folders must be plain, visible names or **"
        if not any(c in last for c in _WILD):
            return self._plain_file_ok(os.path.join(real, *[x for x in parts if x != "**"])) if "**" not in lead \
                else (False, "a ** search for one name always asks")
        m = _SAFE_GLOB_LAST.match(last)
        if not m or m.group(1).lower() not in WINDOW_RULES["search_safe_exts"]:
            return False, "only *.<ext> globs with a code or text extension are allowed: %s" % pat[:40]
        start = os.path.join(real, *[x for x in lead if x != "**"])
        return self._walk_ok(start, "." + m.group(1).lower(), root)

    def _walk_ok(self, start, ext, root):
        if not os.path.isdir(start):
            return True, "nothing to search"
        n = 0
        for d, dirs, files in os.walk(start):
            n += len(dirs) + len(files)
            if n > WALK_LIMIT:
                return False, "too many files to check: asks"
            for f in files:
                if not f.lower().endswith(ext):
                    continue
                full = os.path.join(d, f)
                rel = os.path.relpath(full, root).replace(os.sep, "/")
                real = os.path.realpath(full)
                if real != root and not real.startswith(root + os.sep):
                    return False, "a matching file links outside the project (%s)" % rel[:60]
                hid = self._hidden_part(rel)
                hit = next((x for x in rel.split("/") if _name_hit(x)), None)
                if hid or hit:
                    return False, "a hidden or credential file matches (%s)" % rel[:60]
        return True, "no hidden or credential file matches the glob"

    def _git_config_ok(self):
        """-> (ok, why): git's effective config (repo, global, system, includes resolved) runs no programs."""
        d = os.path.realpath(self._root())
        while True:
            g = os.path.join(d, ".git")
            if os.path.isdir(g):
                break
            if os.path.exists(g):
                return False, "a .git file (worktree or submodule): git config cannot be checked, asks"
            parent = os.path.dirname(d)
            if parent == d:
                return False, "not inside a git repository"
            d = parent
        env = self._env()
        git = shutil.which("git", path=env.get("PATH"))
        if not git:
            return False, "git not found"
        try:
            r = subprocess.run([git, "config", "--list", "-z"], cwd=self._root(), env=env, capture_output=True,
                               timeout=5)
        except (OSError, subprocess.SubprocessError):
            return False, "git config could not be read"
        if r.returncode != 0:
            return False, "git config could not be read"
        for entry in r.stdout.decode("utf-8", "replace").split("\0"):
            key, _, val = entry.partition("\n")
            key = key.strip().lower()
            if key and any(rx.search(key) for rx in _GIT_HOSTILE):
                if self._stock_system_textconv(git, env, key, val.strip()):
                    continue
                return False, "git config sets %s, which can run a program" % key[:60]
        return True, "git config runs no programs"

    # What Git for Windows' own system config sets, exactly (git-lfs ships with it): let through only at that level.
    _STOCK_SYSTEM = {"diff.astextplain.textconv": "astextplain",
                     "filter.lfs.clean": "git-lfs clean -- %f", "filter.lfs.smudge": "git-lfs smudge -- %f",
                     "filter.lfs.process": "git-lfs filter-process", "filter.lfs.required": "true"}

    def _stock_system_textconv(self, git, env, key, val):
        """True for an entry Git for Windows ships in its own system config, byte for byte, when no repo, user or
        worktree level sets that key: every Windows git would otherwise be refused."""
        if self._STOCK_SYSTEM.get(key) != val:
            return False
        for level in ("--local", "--global", "--worktree"):
            try:
                r = subprocess.run([git, "config", level, "--get-all", key], cwd=self._root(), env=env,
                                   capture_output=True, timeout=5)
            except (OSError, subprocess.SubprocessError):
                return False
            if r.stdout.strip():
                return False
        return True

    def _roots(self):
        homes = {h for h in (self.home, self.child_home, os.environ.get("HOME")) if h}
        roots = [(os.path.realpath(os.path.join(h, ".claude")), "~/.claude") for h in homes]
        if self.vault_path:
            roots.append((os.path.realpath(self.vault_path), "the vault"))
        return roots

    def _path_ok(self, path):
        if not isinstance(path, str) or not path or "\x00" in path:
            return False, "no usable path"
        if path == "~" or path.startswith("~/"):
            path = self._child_home_dir() + path[1:]
        elif path.startswith("~"):
            return False, "another user's home"
        root = os.path.realpath(self._root())
        full = path if os.path.isabs(path) else os.path.join(root, path)
        real = os.path.realpath(full)
        if real != root and not real.startswith(root + os.sep):
            return False, "outside the project (after following symlinks and '..')"
        real_cf = real.casefold()
        for place, label in self._roots():
            place_cf = place.casefold()
            if real_cf == place_cf or real_cf.startswith(place_cf + os.sep):
                return False, "%s always asks" % label
        for p in (real, os.path.normpath(full)):
            parts = os.path.relpath(p, root).split(os.sep)
            if ".git" in [x.casefold() for x in parts]:
                return False, "inside .git always asks"
            hit = next((x for x in parts if x not in (".", "") and
                        (_name_hit(x) or _name_hit(x.casefold()))), None)
            if hit:
                return False, "a credential or settings file (%s) always asks" % hit
        return True, "inside the project, and no rule asks"

    def _pattern_ok(self, pat):
        if not isinstance(pat, str) or not pat:
            return False, "no usable pattern"
        if pat.startswith(("/", "~")) or ".." in pat.replace("\\", "/").split("/"):
            return False, "the pattern reaches outside the project"
        hit = next((x for x in pat.split("/") if x and not any(c in x for c in "*?[{") and _name_hit(x)), None)
        if hit:
            return False, "a credential or settings file (%s) always asks" % hit
        return True, "a pattern inside the project"

    _GT_JOB_ID = re.compile(r"^[0-9]{1,9}$")                       # gt_job ids are digits only
    _GT_PROJECT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$")
    _GT_JOB_UNQUOTED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_./:,@+-")        # no = (zsh expands =word) and no %

    @classmethod
    def _gt_job_safe_text(cls, cmd):
        """True only if the command is plain words and quoted strings that bash and shlex read the same way:
        outside quotes only _GT_JOB_UNQUOTED and spaces; inside '...' anything but a quote, newline, NUL;
        inside "..." also no $, backtick or backslash. Quotes must close."""
        q = None
        for ch in cmd:
            if ch in "\n\r\0":
                return False
            if q is None:
                if ch in "'\"":
                    q = ch
                elif ch != " " and ch not in cls._GT_JOB_UNQUOTED:
                    return False
            elif ch == q:
                q = None
            elif q == '"' and ch in "$`\\":
                return False
        return q is None

    def _gt_job_ok(self, cmd):
        """The orchestrator's one allowed command shape: `gt-job <verb> ...` with exactly the verbs and options the
        orchestrator prompt names. The verbs approved without a prompt are exactly: doctor, list, new, result, status.
        `apply`, `run`, `rerun`, `answer`, `cancel`, `handoff` and `resume` are not here: each starts, steers or stops
        engine work, `answer` writes the OWNER ANSWER a unit acts on, and `cancel` ends a unit the owner may not want
        ended (a cancelled job never runs again), text the orchestrator could take from engine output (card question,
        result), so each always asks the owner. The first word is the bare name `gt-job`: no installer provides it,
        so what it runs is whatever `gt-job` resolves to on the PATH of the session (none is installed by gt)."""
        if not isinstance(cmd, str) or not cmd.strip() or len(cmd) > 6000:
            return False, "no command"
        if not self._gt_job_safe_text(cmd):
            return False, "only plain words and quoted text: no chaining, redirects, substitution or escapes"
        try:
            toks = shlex.split(cmd, posix=True)
        except ValueError:
            return False, "the command cannot be parsed"
        if len(toks) < 2 or toks[0] != "gt-job":
            return False, "the orchestrator runs only gt-job"
        verb, a = toks[1], toks[2:]
        ident = self._GT_JOB_ID.match
        if verb == "new":
            ok = len(a) == 4 and a[0] == "--project" and a[2] == "--text" and self._GT_PROJECT.match(a[1]) and 0 < len(a[3]) <= 4000 and a[3][0] != "-"
        elif verb == "status":
            ok = len(a) in (1, 2) and ident(a[0]) and (len(a) == 1 or a[1] == "--brief")
        elif verb == "result":
            ok = len(a) in (1, 3) and ident(a[0]) and (len(a) == 1 or (a[1] == "--chunk" and re.match(r"^[0-9]{1,4}$", a[2])))
        elif verb == "list":
            ok = a == [] or (len(a) == 2 and a[0] == "--limit" and re.match(r"^[0-9]{1,3}$", a[1])) or \
                (len(a) == 2 and a[0] == "--state" and re.match(r"^[a-z][a-z-]{0,19}$", a[1]))
        elif verb == "doctor":
            ok = a == [] or (len(a) == 2 and a[0] == "--stuck-min" and re.match(r"^[0-9]{1,4}$", a[1]))
        else:
            return False, "gt-job %s always asks" % verb[:20]
        return (True, "gt-job %s" % verb) if ok else (False, "gt-job %s with these arguments always asks" % verb)





    def events(self, session_id, since=0, view=None):
        level, hide = self._view(view)
        # The state first, then the log. The reader writes a turn's events and only then marks it over, all under
        # the session lock, and state() takes that lock: read first, the state is never newer than the events.
        # Read after, a turn that ended between the two came back "idle" without its last lines.
        if isinstance(session_id, str):
            with self.lock:
                s = self.sessions.get(session_id)
        else:
            s = None
        state = s.state() if s is not None else "ended"
        segments = log_segments(self.dir, session_id)
        if not segments:
            raise SessionError("no session %s" % (session_id,))
        chosen = [segments[-1]]
        for i in range(len(segments) - 2, -1, -1):
            if segments[i + 1][0] - 1 > since:
                chosen.append(segments[i])
        chosen.reverse()
        dropped = False
        paged = False
        if since > 0:
            kept = [chosen[0]]
            try:
                total = os.path.getsize(chosen[0][1])
            except OSError:
                total = 0
            for segment in chosen[1:]:
                try:
                    size = os.path.getsize(segment[1])
                except OSError:
                    size = 0
                if total + size > LOAD_BYTES:
                    paged = True
                    break
                kept.append(segment)
                total += size
            chosen = kept
            if paged:
                state = "running"
        else:
            sizes = []
            total = 0
            for _, path in chosen:
                try:
                    size = os.path.getsize(path)
                except OSError:
                    size = 0
                sizes.append(size)
                total += size
            while len(chosen) > 1 and total > LOAD_BYTES:
                total -= sizes.pop(0)
                chosen.pop(0)
                dropped = True
        evs = []
        try:
            for _, path in chosen:
                with open(path, "r", encoding="utf-8") as f:
                    evs.extend(json.loads(l) for l in f if l.strip())
        except (OSError, ValueError, UnicodeError):
            raise SessionError("the session log is damaged")
        superseded, finals = set(), set()
        for e in reversed(evs):
            if e["kind"] in ("assistant_text", "thinking"):
                key = (e["kind"], e["data"].get("message_id"))
                if not e["data"].get("partial"):
                    finals.add(key)
                elif key in finals:
                    superseded.add(e["seq"])
        out = []
        simple = bool(view) and view.get("level") in ("simple", "minimal")
        keep = simple_keep([e for e in evs if e["seq"] not in superseded]) if simple else None
        for e in evs:
            if e["seq"] <= since or e["seq"] in superseded:
                continue
            if e["kind"] not in NEVER_FILTERED:
                if VIEW_LEVELS[e["min_level"]] > level or e["cat"] in hide:
                    continue
                if simple and e["seq"] not in keep:
                    continue
            out.append(e)
        last = evs[-1]["seq"] if evs else 0
        # "latest": how far the log goes, so the page can tell that it is behind (owner, 2026-12-24)
        return {"events": out, "last": last, "state": state, "latest": s.seq if s is not None else last,
                "earlier": dropped, "first": evs[0]["seq"] if evs else 0}

    @staticmethod
    def _view(view):
        if not view:
            return VIEW_LEVELS["everything"], set()
        lv = view.get("level") or "everything"
        if lv not in VIEW_LEVELS:
            raise ValueError("unknown view level %r" % (lv,))
        hide = {HIDEABLE[h] for h in (view.get("hide") or []) if h in HIDEABLE}
        return VIEW_LEVELS[lv], hide

    def waiting(self):
        """True while any live session has a request waiting for a person (the server must not stop for idleness)."""
        with self.lock:
            live = list(self.sessions.values())
        return any(s.pending and not (s.closing or s.ended) for s in live)

    def pending(self, session_id):
        self._path(session_id)
        with self.lock:
            s = self.sessions.get(session_id)
        if s is None or s.closing or s.ended:
            return []
        now = self.clock()
        out = []
        with s.lock:
            for rid, p in s.pending.items():
                if p["expires"] > now:
                    out.append(json.loads(json.dumps(p["card"])))
        return out

    def _waiting(self, session_id, request_id):
        with self.lock:
            s = self.sessions.get(session_id)
        if s is None or s.closing or s.ended or not isinstance(request_id, str):
            return None
        with s.lock:
            p = s.pending.get(request_id)
            return p if p is not None and p["expires"] > self.clock() else None

    def exact_card(self, session_id, request_id):
        """-> the rows of a waiting request that can be shown exactly (a copy), else None. None as well for a
        request that looks like it holds a credential: those rows are only handed out by reveal_card()."""
        p = self._waiting(session_id, request_id)
        rows = p.get("rows") if p and p.get("sha") and not p.get("open_first") else None
        return [list(r) for r in rows] if rows else None

    def _protected_reason(self, session_id, request_id):
        """-> a reason string when the waiting request is open_first (suspected credential), else None.
        A phone never shows the real text, so approving such a request from it is refused; denying stays
        possible."""
        p = self._waiting(session_id, request_id)
        if p and p.get("open_first"):
            return "protected: this request may hold a credential, so approve it at the Mac"
        return None

    class _GuardRequestFacts:
        """Runs once the class exists (wherever request_facts is defined in the body) and wraps
        request_facts so an open_first request always carries a "protected" reason."""

        def __set_name__(self, owner, name):
            orig = owner.request_facts

            def request_facts(self, session_id, request_id, *args, **kwargs):
                facts = orig(self, session_id, request_id, *args, **kwargs)
                if isinstance(facts, dict) and not facts.get("protected"):
                    reason = self._protected_reason(session_id, request_id)
                    if reason:
                        facts["protected"] = reason
                return facts

            request_facts.__name__ = orig.__name__
            request_facts.__qualname__ = orig.__qualname__
            request_facts.__doc__ = orig.__doc__
            request_facts.__wrapped__ = orig
            owner.request_facts = request_facts
            delattr(owner, name)

    _guard_request_facts = _GuardRequestFacts()

    def reveal_card(self, session_id, request_id):
        """-> the rows of any waiting exact request (a copy), a suspected credential included, else None: what
        the person reads when they open the request. Allow still needs the checksum of the rows received."""
        p = self._waiting(session_id, request_id)
        rows = p.get("rows") if p and p.get("sha") else None
        return [list(r) for r in rows] if rows else None

    def rows_intact(self, session_id, request_id, rows):
        """The last check before a reply leaves: True when `rows` are the ones written for this waiting request.
        Anything else withdraws its Allow for good."""
        p = self._waiting(session_id, request_id)
        if p is None or not p.get("sha"):
            return False
        if rows is None or rows_sha(rows) != p["sha"]:
            p["sha"] = None
            return False
        return True

    def request_facts(self, session_id, request_id):
        """-> {"kind", "tool", "protected": reason or None} for one pending request: the phone relay's approve
        gate (a phone may allow only a plain tool request that touches no protected place). Fails closed: a
        request the CLI flagged (blocked_path, decision_reason, a safety check) or marked for interaction, or one
        that is gone, counts as protected."""
        self._path(session_id)
        with self.lock:
            s = self.sessions.get(session_id)
        if s is None or s.closing or s.ended:
            return {"kind": None, "tool": None, "protected": "no live session"}
        with s.lock:
            p = s.pending.get(request_id)
            if p is None or p["expires"] <= self.clock():
                return {"kind": None, "tool": None, "protected": "no such request"}
            card = p["card"]
            if card.get("requires_user_interaction"):
                return {"kind": p["kind"], "tool": p["tool"], "protected": "the CLI needs you at the Mac for this"}
            tool, raw, flagged = p["tool"], p["raw"], p.get("flagged")
        try:
            why = self.phone_blocked(tool, raw, flagged, s=s)
        except Exception:                                   # noqa: BLE001 -- unreadable is protected
            why = "the request could not be checked"
        return {"kind": p["kind"], "tool": tool, "protected": why}

    # -- the phone's approve gate (owner ruling 2026-11-13: "full access to work on a project"; the phone only
    #    answers, the Mac executes; what a phone may NOT approve is anything that gives out a secret or destroys).
    _PHONE_SECRET_CMDS = frozenset({"printenv", "env", "security", "sops", "age", "age-keygen", "gpg", "gpg2", "op",
                                    "ssh-add", "ssh-keygen", "keyctl", "pass", "secret-tool"})
    _PHONE_DESTROY_CMDS = frozenset({"rm", "rmdir", "unlink", "shred", "srm", "trash", "dd", "mkfs", "truncate",
                                     "diskutil", "sudo", "su", "eval", "exec", "doas"})
    _PHONE_GIT_DESTROY = frozenset({"reset", "clean", "restore", "rebase", "filter-branch", "filter-repo", "prune",
                                    "gc", "checkout", "stash", "reflog", "update-ref"})
    _PHONE_WRAPPERS = frozenset({"xargs", "time", "nohup", "command", "nice", "timeout", "stdbuf", "caffeinate",
                                 "builtin"})
    _PHONE_CODE_BAD = re.compile(r"\b(rmtree|os\.remove|os\.unlink|os\.rmdir|unlink|rmdir|os\.system|subprocess|"
                                 r"shutil\.move|truncate|rmSync|unlinkSync|rmdirSync|child_process|execSync|"
                                 r"spawnSync|execFileSync)\b|\brm\s+-|\bfs\.(?:promises\.)?rm\b")
    _PHONE_SHELLS = ("sh", "bash", "zsh", "dash", "ksh", "fish", "csh", "tcsh")
    _PHONE_INTERPRETERS = ("python", "node", "perl", "ruby", "php", "osascript", "deno", "bun")

    _PHONE_READ_CMDS = frozenset({"cat", "head", "tail", "wc", "grep", "rg", "jq", "ls", "stat", "sort", "uniq", "less",
                                  "more", "file", "nl", "cut", "tr", "basename", "dirname"})

    def _phone_head(self, toks):
        """The command word of one simple command (after VAR=x and wrappers like xargs, time, nohup)."""
        i = 0
        while i < len(toks):
            if re.match(r"[A-Za-z_][A-Za-z0-9_]*=", toks[i]):
                i += 1
            elif os.path.basename(toks[i]) in self._PHONE_WRAPPERS:
                i += 1
                while i < len(toks) and toks[i].startswith("-"):
                    i += 1
            else:
                break
        return os.path.basename(toks[i]) if i < len(toks) else ""

    _PHONE_WRITE_CMDS = frozenset({"cp", "mv", "sed", "perl", "tee", "install", "ln", "chmod", "chown", "touch",
                                   "patch", "ed", "ex", "vi", "vim", "nano", "ditto", "rsync", "curl", "wget"})
    # gt's own installed code and state: readable and runnable from the phone (owner 2026-11-13), except the
    # folders that hold keys, sealed material or service credentials. Settings, history, transcripts, shell
    # snapshots and credential-named files are not in these folders at all.
    _PHONE_OPEN_DIRS = ("plugins", "sessions", "golden-thread")
    _PHONE_GT_SECRET_DIRS = frozenset({"phone-relay", "unlock", "lockdown", "gateway", "farm", "backups", "bkup",
                                       "io", "commit-sign.json"})
    # MEDIUM-3 (S1 review): more places under a home that hold credentials without a credential-looking name
    _PHONE_HOME_SECRETS = (".config/gh", ".claude.json", ".ssh", ".aws", ".gnupg", ".netrc", ".docker", ".kube")
    # commands that read a whole folder tree: refused over a folder that holds a secret place (home, ~/.config, ...)
    _PHONE_TREE_READERS = frozenset({"grep", "egrep", "fgrep", "rg", "ag", "ack", "ugrep", "find", "tar", "zip", "cp",
                                     "rsync", "ditto", "scp", "du", "tree"})
    _PHONE_GLOB_MAX = 2000

    def _phone_secret_anchors(self):
        """The secret places under every home this manager knows (a folder above one of them holds secrets)."""
        homes = {os.path.realpath(h) for h in (self.home, self.child_home, os.environ.get("HOME")) if h}
        out = []
        for h in homes:
            out += [os.path.join(h, x) for x in self._PHONE_HOME_SECRETS]
            out += [os.path.join(h, ".claude", "golden-thread", x) for x in self._PHONE_GT_SECRET_DIRS]
        return out

    @staticmethod
    def _phone_braces(p, depth=0):
        """A path with {a,b} written out as the shell does (one level at a time; at most 64 results)."""
        m = re.search(r"\{([^{}]*,[^{}]*)\}", p)
        if not m or depth > 4:
            return [p]
        out = []
        for alt in m.group(1).split(","):
            out += SessionManager._phone_braces(p[:m.start()] + alt + p[m.end():], depth + 1)
        return out[:64]

    def _phone_glob_reaches(self, p, tree=False):
        """A wildcard path that could name a secret place even when nothing matches yet (`.../g*way/*`,
        `.../phone-rela[y]/x`): its parts matched one by one against each secret place's parts (fnmatch's * also
        takes a dot file: stricter than the shell). -> a reason, or None."""
        full = p if os.path.isabs(p) else os.path.join(self._root(), p)
        parts = os.path.normpath(full).split(os.sep)
        k = next((i for i, x in enumerate(parts) if any(c in x for c in "*?[")), None)
        if k is None:
            return None
        pat = os.path.realpath(os.sep.join(parts[:k]) or os.sep).rstrip(os.sep).split(os.sep) + parts[k:]
        for a in self._phone_secret_anchors():
            ap = a.split(os.sep)
            n = min(len(ap), len(pat))
            if (len(pat) >= len(ap) or tree) and all(fnmatch.fnmatchcase(ap[i], pat[i]) for i in range(n)):
                return "a wildcard that reaches a secret place (%s)" % os.path.basename(a)
        return None

    def _phone_secret_path(self, p, read_only=False, code_ok=False, tree=False, _glob=True):
        """-> a reason when this path is a secret place (a credential or settings name, ~/.claude), else None.
        read_only: ~/.claude/vault-config.json may be READ (every gt skill reads it for the vault path; it holds
        settings, no secrets: owner 2026-11-13). code_ok: gt's own installed code (~/.claude/plugins and
        ~/.claude/golden-thread/hooks) may be read or run, never written; a credential-looking name below those
        folders is still refused. Writing either, or touching any other ~/.claude file, stays refused.
        A wildcard (* ? [ or {a,b}) is expanded as the shell would and every match judged; tree: the path is read as a
        whole folder tree (Grep, Glob, grep, find, tar, ...), refused when a secret place lies below it."""
        if not isinstance(p, str) or not p or "\x00" in p:
            return None
        if p == "~" or p.startswith("~/"):
            p = self._child_home_dir() + p[1:]
        if _glob and (any(c in p for c in "*?[") or re.search(r"\{[^{}]*,[^{}]*\}", p)):
            n = 0
            for alt in self._phone_braces(p):
                full = alt if os.path.isabs(alt) else os.path.join(self._root(), alt)
                for hit in glob.iglob(full):
                    n += 1
                    if n > self._PHONE_GLOB_MAX:
                        return "a wildcard too wide to check"
                    why = self._phone_secret_path(hit, read_only, code_ok, tree, _glob=False)
                    if why:
                        return why
                why = self._phone_glob_reaches(alt, tree) or (
                    self._phone_secret_path(alt, read_only, code_ok, tree, _glob=False) if alt != p else None)
                if why:
                    return why
        real = os.path.realpath(p if os.path.isabs(p) else os.path.join(self._root(), p))
        if os.path.basename(real) == "environ" and real.startswith("/proc/"):
            return "a process environment (/proc/.../environ)"
        for a in self._phone_secret_anchors():
            if real == a or real.startswith(a + os.sep):
                return "a credential place (%s)" % os.path.basename(a)
            if tree and a.startswith(real.rstrip(os.sep) + os.sep):
                return "a folder that holds a secret place below it (%s)" % os.path.basename(a)
        if read_only and os.path.basename(real) == "vault-config.json" and \
                os.path.basename(os.path.dirname(real)) == ".claude":
            return None
        if code_ok:
            for root, label in self._roots():
                if label != "~/.claude":
                    continue
                for sub in self._PHONE_OPEN_DIRS:
                    base = os.path.join(root, sub)
                    if real == base or real.startswith(base + os.sep):
                        rel = [x for x in os.path.relpath(real, base).split(os.sep) if x not in (".", "")]
                        if sub == "golden-thread" and rel and (rel[0] in self._PHONE_GT_SECRET_DIRS
                                                               or rel[0].startswith(".unlock")):
                            return "a secret place (golden-thread/%s)" % rel[0]
                        hit = next((x for x in rel if _name_hit(x)), None)
                        return "a credential or settings place (%s)" % hit if hit else None
        parts = [x for x in os.path.normpath(p).split(os.sep) if x not in ("", ".", "..")]
        hit = next((x for x in parts if _name_hit(x)), None)
        if hit:
            return "a credential or settings place (%s)" % hit
        for place, label in self._roots():
            if label != "the vault" and (real == place or real.startswith(place + os.sep)):
                return "%s holds secrets" % label
        return None

    @staticmethod
    def _phone_split(cmd, piped=False):
        """A shell line cut into simple commands at ; | & && || and newlines OUTSIDE quotes (a `|` inside "gt|golden"
        is text). -> the list, or None when a quote never closes. piped: [(segment, True when a single | feeds it)]."""
        segs, cur, q, i, sep, seps = [], [], None, 0, "", []
        while i < len(cmd):
            c = cmd[i]
            if q:
                cur.append(c)
                if c == "\\" and q == '"' and i + 1 < len(cmd):
                    cur.append(cmd[i + 1])
                    i += 1
                elif c == q:
                    q = None
            elif c == "\\" and i + 1 < len(cmd):
                cur.append(c)
                cur.append(cmd[i + 1])
                i += 1
            elif c in "'\"":
                q = c
                cur.append(c)
            elif c in ";|\n" or (c == "&" and not (cur and cur[-1] == ">") and cmd[i + 1:i + 2] != ">"):
                segs.append("".join(cur))
                seps.append(sep)
                # "|" alone (not "||", not "|&" after "|") pipes into the next piece
                sep = ("|" if cmd[i - 1:i] == "|" and sep == "|" else c) if c != "|" else \
                    "|" if cmd[i + 1:i + 2] != "|" and cmd[i - 1:i] != "|" else "||"
                cur = []
            else:
                cur.append(c)
            i += 1
        if q:
            return None
        segs.append("".join(cur))
        seps.append(sep)
        if piped:
            return [(s.strip(), p == "|") for s, p in zip(segs, seps) if s.strip()]
        return [s.strip() for s in segs if s.strip()]

    @staticmethod
    def _phone_writes_file(seg):
        """True when a simple command redirects into a file (2>&1 and >/dev/null are not that)."""
        return ">" in re.sub(r"\d*>>?\s*/dev/null|&>\s*/dev/null|\d*>&\d+|\d*>&-", "", seg)

    _HEREDOC = re.compile(r"(?<!<)<<(-?)\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2")

    def _phone_strip_heredocs(self, cmd):
        """-> (the command without its heredoc bodies, [(the words before each <<, the body)]), or None when a
        heredoc never ends. A body is data for cat or git commit, but code for an interpreter (see below)."""
        lines, out, bodies, i = cmd.split("\n"), [], [], 0
        while i < len(lines):
            line = lines[i]
            out.append(self._HEREDOC.sub(r" < \3", line))      # the body is judged apart; the marker is now a plain redirect
            i += 1
            for m in self._HEREDOC.finditer(line):
                delim, dash, body = m.group(3), m.group(1), []
                while i < len(lines) and (lines[i].strip() if dash else lines[i]) != delim:
                    body.append(lines[i])
                    i += 1
                if i >= len(lines):
                    return None
                i += 1
                bodies.append((re.split(r"[;&|(`]|\$\(", line[:m.start()])[-1], "\n".join(body)))
        return "\n".join(out), bodies

    def _phone_body_blocked(self, before, body, depth):
        """A heredoc body fed to an interpreter is code: a shell body is judged as a command, other code by the
        delete/run-programs words and by any secret place it names. Anything else (cat, tee, git commit) is data."""
        try:
            head = self._phone_head(shlex.split(before))
        except ValueError:
            return "the command cannot be parsed"
        if head.startswith(("bash", "sh", "zsh", "dash", "ksh")):
            return self._phone_bash_blocked(body, depth + 1)
        if head.startswith(("python", "node", "perl", "ruby")):
            if self._PHONE_CODE_BAD.search(body):
                return "inline code that deletes or runs other programs"
            for piece in re.findall(r"[~/][A-Za-z0-9_./~-]+", body):
                why = self._phone_secret_path(piece)
                if why:
                    return why
        return None

    def _phone_bash_blocked(self, cmd, depth=0):
        if depth > 3:
            return "a command nested too deeply to check"
        stripped = self._phone_strip_heredocs(cmd)
        if stripped is None:
            return "the command cannot be parsed"
        cmd, bodies = stripped
        for before, body in bodies:
            why = self._phone_body_blocked(before, body, depth)
            if why:
                return why
        subs = [a or b for a, b in re.findall(r"\$\(([^()]*)\)|`([^`]*)`", cmd)]
        for s in subs:
            why = self._phone_bash_blocked(s, depth + 1)
            if why:
                return why
        segs = self._phone_split(cmd, piped=True)
        if segs is None:
            return "the command cannot be parsed"
        for seg, piped in segs:
            try:
                toks = shlex.split(seg, posix=True)
            except ValueError:
                return "the command cannot be parsed"
            why = self._phone_tokens_blocked(toks, depth)
            if why:
                return why
            head = self._phone_head(toks)
            if piped and self._phone_reads_program(toks):
                return "a shell or interpreter that runs what a pipe feeds it cannot be checked"
            wr = self._phone_writes_file(seg)
            bare = not toks or head in (":", "true", "false") or re.match(r"\d*[<>&]", toks[0])
            if wr and bare and re.search(r"(?<![>&\d])\d?>(?!>)", seg):
                return "a redirection that empties a file"
            ro = head in self._PHONE_READ_CMDS and not wr
            code = head not in self._PHONE_WRITE_CMDS and head not in self._PHONE_DESTROY_CMDS and not wr
            tree = head in self._PHONE_TREE_READERS
            # `ssh -i ~/.ssh/key host` uses a key without showing it; any other use of ~/.ssh is refused
            ssh_args = {toks[k + 1] for k, t in enumerate(toks[:-1]) if t in ("-i", "-F")} if head == "ssh" else set()
            for w in toks:
                if w in ssh_args:
                    continue
                for piece in re.split(r"[;&|<>()`=\s]+", w):
                    if piece and ("/" in piece or piece[0] in "~." or _name_hit(os.path.basename(piece))
                                  or any(c in piece for c in "*?[")):
                        why = self._phone_secret_path(piece, read_only=ro, code_ok=code, tree=tree)
                        if why:
                            return why
        return None

    def _phone_reads_program(self, toks):
        """True when this command (after VAR=x and wrappers) is a shell or interpreter given no program of its own:
        it runs whatever reaches its standard input (`... | base64 -d | sh`), which the phone cannot be shown."""
        i = 0
        while i < len(toks):
            if re.match(r"[A-Za-z_][A-Za-z0-9_]*=", toks[i]):
                i += 1
            elif os.path.basename(toks[i]) in self._PHONE_WRAPPERS:
                i += 1
                while i < len(toks) and toks[i].startswith("-"):
                    i += 1
            else:
                break
        if i >= len(toks):
            return False
        name, args = os.path.basename(toks[i]), toks[i + 1:]
        if name in ("source", "."):
            return True
        if name not in self._PHONE_SHELLS and not name.startswith(self._PHONE_INTERPRETERS):
            return False
        if any(a in ("-c", "-e", "--eval", "-m") for a in args):
            return False                                  # its program is on the line, judged elsewhere
        return not [a for a in args if a != "-" and not a.startswith("-")]

    def _phone_tokens_blocked(self, toks, depth):
        i = 0
        while i < len(toks):
            t = toks[i]
            if re.match(r"[A-Za-z_][A-Za-z0-9_]*=", t):
                i += 1
            elif os.path.basename(t) in self._PHONE_WRAPPERS:
                i += 1
                while i < len(toks) and toks[i].startswith("-"):
                    i += 1
            else:
                break
        if i >= len(toks):
            return None
        name, args = os.path.basename(toks[i]), toks[i + 1:]
        if "$" in toks[i] or "`" in toks[i]:
            return "the command word is computed ($x, $(...)): what runs cannot be checked"
        if name in self._PHONE_DESTROY_CMDS:
            return "%s deletes or wipes" % name
        if name in self._PHONE_SECRET_CMDS:
            return "%s reads secrets or keys" % name
        # environment dumps beyond env/printenv: set, export -p, declare -x/-p, typeset, ps with the e option
        if (name == "set" and not args) or (name in ("export", "declare", "typeset", "readonly", "local") and
                                            (not args or any(re.match(r"-[a-zA-Z]*[px]", a) for a in args))):
            return "%s prints the environment" % name
        if name == "ps" and any((re.fullmatch(r"[a-zA-Z]*e[a-zA-Z]*", a) and not re.fullmatch(r"-[a-zA-Z]*[oOpUuGgt]", p))
                                or re.match(r"-[a-zA-Z]*E", a) for p, a in zip([""] + args, args)):
            return "ps with the environment of processes"
        if name == "gh" and [a for a in args if not a.startswith("-")][:1] == ["auth"]:
            return "gh auth gives out the GitHub token"
        if name == "crontab" and any(re.match(r"-[a-zA-Z]*r", a) for a in args):
            return "crontab -r removes every scheduled job"
        if name in ("mv", "cp") and "/dev/null" in args:
            return "%s into /dev/null destroys" % name
        if name == "git":
            # git's own options before the subcommand: -C DIR and -c KEY=VALUE take a value, which is not the subcommand
            k = 0
            while k < len(args) and args[k].startswith("-"):
                k += 2 if args[k] in ("-C", "-c", "--git-dir", "--work-tree", "--namespace") else 1
            args = args[k:]
            words = [a for a in args if not a.startswith("-")]
            sub = words[0] if words else ""
            if sub in self._PHONE_GIT_DESTROY or sub == "rm":
                return "git %s can destroy work" % sub
            if sub == "switch" and any(a in ("-f", "--force", "--discard-changes", "-C", "--force-create")
                                       for a in args):
                return "a forced git switch drops work"
            if sub == "worktree" and any(a in ("remove", "prune") for a in words[1:]):
                return "git worktree remove can destroy work"
            if sub == "push" and (any(a in ("--force", "-f", "--delete", "--mirror", "--force-with-lease") for a in args)
                                  or any(a.startswith(("+", ":")) for a in words[1:])):
                return "a forced or deleting git push"
            if sub in ("branch", "tag") and any(a in ("-D", "-d", "--delete") for a in args):
                return "git %s deletes" % sub
            if sub == "remote" and any(a in ("remove", "rm") for a in words[1:]):
                return "git remote remove"
        if name == "find":
            if any(a == "-delete" or a.startswith("-fprint") for a in args):
                return "find -delete deletes"
            for k, a in enumerate(args):
                if a in ("-exec", "-execdir", "-ok", "-okdir"):
                    inner = []
                    for x in args[k + 1:]:
                        if x in (";", "+"):
                            break
                        inner.append(x)
                    why = self._phone_tokens_blocked(inner, depth + 1) if inner else None
                    if why:
                        return why
        if name in self._PHONE_SHELLS and "-c" in args and args.index("-c") + 1 < len(args):
            return self._phone_bash_blocked(args[args.index("-c") + 1], depth + 1)
        if name.startswith(self._PHONE_INTERPRETERS) and any(a in ("-c", "-e", "-p", "--eval", "--print") for a in args):
            code = " ".join(args)
            if self._PHONE_CODE_BAD.search(code):
                return "inline code that deletes or runs other programs"
        return None

    def phone_blocked(self, tool, inp, flagged=None, s=None):
        with self._rooted(s):
            return self._phone_blocked_in(tool, inp, flagged)

    def _phone_blocked_in(self, tool, inp, flagged=None):
        """-> the reason a PHONE may not approve this request, else None. Everything a person does to work on a
        project is allowed (read, search, edit, write, run commands, git); what is refused is a request that gives
        out a secret (credential-named files, ~/.claude, keys, the environment) or destroys (rm and its kin, a
        forced or wiping git command, find -delete), and one Claude Code itself marked as a sensitive-file check."""
        if flagged == "safetyCheck":
            return "Claude Code flagged it as a sensitive file"
        inp = inp if isinstance(inp, dict) else {}
        for p in (inp.get("file_path"), inp.get("path"), inp.get("notebook_path")):
            why = self._phone_secret_path(p, read_only=tool in ("Read", "Glob", "Grep"),
                                          code_ok=tool in ("Read", "Glob", "Grep"), tree=tool in ("Glob", "Grep"))
            if why:
                return why
        if tool in ("Glob", "Grep"):
            ok, why = self._pattern_ok(inp.get("pattern") if tool == "Glob" else inp.get("glob"))
            if not ok and why != "no usable pattern":
                return why
        if tool == "Bash" and isinstance(inp.get("command"), str):
            return self._phone_bash_blocked(inp["command"])
        return None

    def decide(self, session_id, request_id, allow, by, reason="", action_hash=None, answers=None, require_whole=False,
               seen=None):
        """Single use. Raises ApprovalError for an unknown, decided, expired or mismatched request.
        A question (AskUserQuestion) is allowed only with `answers` {question text: option label(s)}, which
        are checked against the options offered and sent with the input; `answers` on anything else raises.
        require_whole (the console's route): an allow raises unless the request is exact and `seen` is the checksum of
        its rows, as the page computed it of what it drew."""
        self._path(session_id)
        with self.lock:
            s = self.sessions.get(session_id)
        if s is None:
            raise ApprovalError("no live session")
        by = scrub_text(str(by or "?"), 64)
        reason = scrub_text(str(reason or ""), CAP_SUMMARY)
        with s.lock:
            p = s.pending.get(request_id)
            if p is None:
                raise ApprovalError("already decided" if request_id in s.decided else "unknown request")
            if p["expires"] <= self.clock():
                self._expire(s)
                raise ApprovalError("expired")
            if action_hash is not None and action_hash != p["hash"]:
                raise ApprovalError("the action changed: hash mismatch")
            # bound to request_id + action_hash: what is sent back is the input that was hashed and shown
            if hash_action(request_id, p["tool"], p["raw"]) != p["hash"]:
                raise ApprovalError("the action changed: hash mismatch")
            if allow and require_whole and not p.get("spend") and (not p.get("sha") or seen != p["sha"]):
                raise ApprovalError(NOT_WHOLE)
            send_input, given = p["raw"], None
            if answers is not None and p["kind"] != "question":
                raise ApprovalError("answers are only for a question")
            if p["kind"] == "question" and allow:
                given = _answers(p["raw"], answers)
                send_input = dict(p["raw"], answers=given)
            s.pending.pop(request_id)
            if not p.get("spend"):
                _turn_clock_resume(s)
            s.decided.add(request_id)
            s.last_activity = self.clock()
            message = "Denied by %s%s" % (by, (": " + reason) if reason else "")
            try:
                if p.get("spend"):
                    # the spend card (spendlimitrr): nothing goes to the CLI. Continue runs on to the next step,
                    # Stop ends the session
                    s.spend_card = None
                    if allow:
                        seen_total = getattr(s, "spend_seen", 0.0)
                        s.spend_next = (math.floor(seen_total / SPEND_ASK_STEP) + 1) * SPEND_ASK_STEP
                    else:
                        threading.Thread(target=self.stop, args=(s.spend_sid, "stopped at the spend check"),
                                         daemon=True).start()
                else:
                    s.answer(request_id, bool(allow), raw=send_input, message=message)
            finally:
                dec = {"request_id": request_id, "decision": "allow" if allow else "deny", "by": by, "reason": reason}
                if given:
                    dec["answers"] = given
                s.emit("approval_decision", dec, force=True)

    def _expire(self, s):
        now = self.clock()
        with s.lock:
            for rid in [r for r, p in s.pending.items() if p["expires"] <= now]:
                s.pending.pop(rid)
                _turn_clock_resume(s)
                s.decided.add(rid)
                if (s.window or {}).get("until"):
                    s.window["counts"]["unanswered"] += 1
                try:
                    s.answer(rid, False, message="Denied: the approval expired after %d s" % self.approval_seconds)
                except SessionError:
                    pass
                s.emit("approval_decision", {"request_id": rid, "decision": "deny", "by": "timeout",
                                             "reason": "expired after %d s" % self.approval_seconds}, force=True)

    def stop(self, session_id, reason="stopped"):
        self._path(session_id)
        with self.lock:
            s = self.sessions.get(session_id)
        if s is None:
            return
        with s.lock:
            if s.ended or s.closing:
                return
            s.closing = True
            s.flush_partials()
            card = getattr(s, "spend_card", None)           # the spend card is ours, not the CLI's: closed here
            if card and s.pending.pop(card, None) is not None:
                s.spend_card = None
                s.decided.add(card)
                s.emit("approval_decision", {"request_id": card, "decision": "deny", "by": "stop",
                                             "reason": "the session was stopped (%s)" % reason}, force=True)
            s.deny_all("stop", "the session was stopped (%s)" % reason)
            s.drop_queue("the session was stopped (%s)" % reason)
            self._close(s, "stopped (%s)" % reason)
            self._awake_stop(s)                             # never left behind, whatever state the window was in
        self._kill(s)
        with s.lock:
            s.ended = True
            s.emit("end", {"reason": reason}, force=True)

    def _kill(self, s):
        p = s.proc
        if p is None:
            return
        try:
            if p.stdin:
                p.stdin.close()
        except OSError:
            pass
        for sig, wait in ((getattr(signal, "SIGTERM", None), KILL_GRACE), (getattr(signal, "SIGKILL", None), 5.0)):
            if p.poll() is not None:
                break
            try:
                if os.name != "nt" and sig is not None:
                    os.killpg(p.pid, sig)
                elif sig == getattr(signal, "SIGTERM", None):
                    p.terminate()
                else:
                    p.kill()
            except (ProcessLookupError, PermissionError, OSError):
                pass
            try:
                p.wait(timeout=wait)
            except subprocess.TimeoutExpired:
                continue
        try:
            p.wait(timeout=1)                               # reap: no zombie
        except subprocess.TimeoutExpired:
            pass
        if os.name != "nt":
            try:
                os.killpg(p.pid, signal.SIGKILL)             # anything the child left in its group
            except (ProcessLookupError, PermissionError, OSError):
                pass

    def _child_exited(self, s):
        """The reader saw EOF: reap the child; if nobody stopped it, record why it went away."""
        try:
            rc = s.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self._kill(s)
            rc = s.proc.poll()
        if s.err_reader is not None:
            s.err_reader.join(timeout=2)
        for pipe in (s.proc.stdout, s.proc.stderr):
            try:
                pipe.close()
            except (OSError, AttributeError):
                pass
        with s.lock:
            if s.ended or s.closing:
                return
            s.closing = True
            s.flush_partials()
            s.deny_all("exit", "the session's process exited", send=False)
            s.drop_queue("the session's process exited")
            self._close(s, "session ended")
            self._awake_stop(s)
            if rc:
                tail = "\n".join(list(s.stderr)[-5:])
                s.emit("error", {"text": scrub_text("claude exited with code %s%s" % (
                    rc, (": " + tail) if tail else ""), CAP_SUMMARY * 4)}, force=True)
            s.ended = True
            s.emit("end", {"reason": "exited (code %s)" % rc}, force=True)
        if os.name != "nt":
            try:
                os.killpg(s.proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                pass

    def stop_all(self):
        with self.lock:
            ids = list(self.sessions)
        for sid in ids:
            self.stop(sid, "stop all")

    def _ps_rows(self):
        at, rows = self._ps_cache
        now = time.monotonic()
        if at is not None and now - at < self.ps_cache_seconds:
            return rows
        rows = _ps(PS_CMD, 3)
        self._ps_cache = (now, rows)
        return rows

    def stats(self, session_id):
        """The console footer: context saturation and cache hit rate (percent), running agents/tasks, background
        shells and all descendant processes. Context size is the one token count it carries; no other tokens or money."""
        path = self._path(session_id)
        with self.lock:
            s = self.sessions.get(session_id)
        if s is None:
            if not os.path.exists(path):
                raise SessionError("no session %s" % session_id)
            return {"context_pct": None, "cache_pct": None, "context_tokens": None, "agents": [], "shells": 0, "children_total": 0,
                    "state": "ended", "auto_until": 0, "dart_jobs": [], "queued": 0}
        with s.lock:
            ctx = cache = ctx_tokens = None
            if s.last_usage:
                total = sum(s.last_usage)
                if total > 0:
                    ctx_tokens = total
                    cache = int(round(100.0 * s.last_usage[1] / total))
                    if s.context_window:
                        ctx = min(100, int(round(100.0 * total / s.context_window)))
            agents = [dict(a) for a in list(s.tasks.values()) + list(s.agent_uses.values())]
            state = s.state()
            hint_state = {"approvals_waiting": len(s.pending), "tokens": sum(s.last_usage) if s.last_usage else None,
                          "window": s.context_window, "msgs_since_clear": getattr(s, "msgs_since_clear", 0),
                          "engine_local": bool(getattr(s, "local_alias", None) or getattr(s, "provider", None)
                                               or self.extra_env.get("ANTHROPIC_BASE_URL")),
                          "idle_s": (self.clock() - s.last_activity) if state == "idle" else None,
                          "turn_s": (self.clock() - s.turn_started) if (state == "running" and s.turn_started) else None}
            queued = len(s.slash_queue)
            pid = s.proc.pid if (s.proc is not None and not s.ended and s.proc.poll() is None) else None
        if pid is None:
            shells = children = 0
        else:
            rows = self._ps_rows()
            if rows is None:
                shells = children = None
            else:
                desc = _descendants(rows, [pid])
                children = len(desc)
                shells = sum(1 for r in desc if r[2] in SHELL_NAMES)
        return {"context_pct": ctx, "cache_pct": cache, "context_tokens": ctx_tokens, "agents": agents, "shells": shells,
                "children_total": children, "state": state, "model": self._model_label(s), "remote": bool(s.remote_ok),
                "hint": _console_hint(hint_state), "auto_until": _autonomous_until(s),
                "dart_jobs": _dart_jobs_for(_job_ids(s, session_id)), "queued": queued}

    def _model_label(self, s):
        """The model as the page and the phone show it. A session on a local model says so, from this console's own
        validated configuration (a base URL on this machine), never from what the model says about itself."""
        m = s.model if isinstance(s.model, str) else None
        prov = getattr(s, "provider", None)
        if prov:
            return "%s · %s" % (prov[0], prov[1])
        alias = getattr(s, "local_alias", None)
        if alias:
            return "local · %s" % (m or alias)
        if self.extra_env.get("ANTHROPIC_BASE_URL"):
            return "local · %s" % (m or self.extra_env.get("ANTHROPIC_MODEL") or "model")
        return m

    def session_folder(self, sid):
        """The folder a session runs in, or None when there is no such session (for the console's `@` file picker)."""
        self._path(sid)
        with self.lock:
            s = self.sessions.get(sid)
        return s.project_dir if s is not None else None

    def set_remote(self, session_id, on, by):
        """Open or close one session to a paired phone (owner, 2026-11-19). Only a bool; the phone relay never calls this
        (it has no route to it): the change is made at the Mac. -> the new value."""
        if not isinstance(on, bool):
            raise ApprovalError("remote control is switched on or off: true or false")
        s = self._live(session_id)
        with s.lock:
            s.remote_ok = on
            s.last_activity = self.clock()
        return on

    def remote_ok(self, session_id):
        """True when the session is open to a paired phone. Unknown session: False."""
        with self.lock:
            s = self.sessions.get(session_id)
        return bool(s is not None and s.remote_ok)

    def _labels(self):
        """The stored session names, {id: name}; empty when the store cannot be read. Never raises."""
        try:
            import gt_session_names
            d = gt_session_names.load(self.home)
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}

    def set_label(self, session_id, label, fresh=False):
        """Name a session (label None clears the name). `session_id` is a console session id, live or ended, or
        Claude Code's own session id with a saved transcript. -> the name kept, or None when cleared."""
        if label is not None and not isinstance(label, str):
            raise SessionError("a session name is text, or nothing to clear it")
        ids = []
        if isinstance(session_id, str):
            try:
                path = self._path(session_id)
            except SessionError:
                path = None
            if path is not None:
                with self.lock:
                    s = self.sessions.get(session_id)
                if s is not None or os.path.isfile(path):
                    ids.append(session_id)
                    if s is not None:
                        ids.extend([getattr(s, "cli_session_id", None), getattr(s, "keep_id", None)])
                    info = self.resume_info(session_id)
                    if info:
                        ids.append(info.get("cli_id"))
            if not ids and RESUME_ID.match(session_id) and transcript_for(self.home, session_id) is not None:
                ids.append(session_id)
        if not ids:
            raise SessionError("no session with that id")
        seen = []
        for i in ids:
            if isinstance(i, str) and i and i not in seen:
                seen.append(i)
        try:
            import gt_session_names
            gt_session_names.save(seen, label, self.home, fresh=fresh)
            stored = gt_session_names.load(self.home)
        except OSError:
            raise SessionError("the session name could not be saved")
        kept = stored.get(session_id) if isinstance(stored, dict) else None
        return kept if isinstance(kept, str) and kept else None

    def _carry_label(self, s):
        """A session's Claude Code id changed (/clear) or was first learnt: the console id's name goes on a Claude
        Code id that has none; a name only the Claude Code id has goes on the console id. Never raises."""
        try:
            sid, cid = getattr(s, "id", None), getattr(s, "cli_session_id", None)
            if not (isinstance(sid, str) and sid and isinstance(cid, str) and cid):
                return
            labels = self._labels()
            if not labels:
                return
            have_s, have_c = labels.get(sid), labels.get(cid)
            import gt_session_names
            if have_s and not have_c:
                gt_session_names.save([cid], have_s, self.home, fresh=True)
            elif have_c and not have_s:
                gt_session_names.save([sid], have_c, self.home, fresh=True)
        except Exception:
            pass

    def _put_claude_id(self, row, sid, s=None):
        """Add "claude_id" (the id `claude --resume` takes) to a list or history row when it is known: a live
        session's cli_session_id, else its keep_id; an ended one's cli_id from resume_info(). Left out when unknown;
        a failure to read it leaves the row as it was. Never raises."""
        try:
            if s is not None and not getattr(s, "ended", True):
                cid = getattr(s, "cli_session_id", None) or getattr(s, "keep_id", None)
            else:
                info = self.resume_info(sid)
                cid = info.get("cli_id") if isinstance(info, dict) else None
            if isinstance(cid, str) and cid:
                row["claude_id"] = cid
        except Exception:                                   # noqa: BLE001 -- the row stays, without the id
            pass

    def list_sessions(self):
        with self.lock:
            live = dict(self.sessions)
        out = [{"session_id": sid, "preset": s.preset, "state": s.state(), "started": _iso(s.started),
                "pid": s.proc.pid if s.proc else None, "session_total": round(s.session_total, 6),
                "model": self._model_label(s), "remote": bool(s.remote_ok),
                "queued": len(getattr(s, "slash_queue", []))}
               for sid, s in live.items()]
        try:
            names = sorted(os.listdir(self.dir))
        except OSError:
            names = []
        for n in names:
            sid = n[:-6] if n.endswith(".jsonl") else None
            if sid and SESSION_ID.match(sid) and sid not in live:
                out.append({"session_id": sid, "preset": None, "state": "ended", "started": None, "pid": None,
                            "model": None})
        labels = self._labels()                     # read once per call
        for row in out:
            if labels.get(row["session_id"]):
                row["name"] = labels[row["session_id"]]
            self._put_claude_id(row, row["session_id"], live.get(row["session_id"]))
        return out

    # -- the session history (0.23.0, owner request "session list + continue"): read from the logs on disk, which
    # hold scrubbed rows only (R1: every value is scrubbed before it is written); nothing raw is ever read back.
    HISTORY_HEAD = 256 * 1024           # where the start, the init (model) and the first prompt are
    HISTORY_TAIL = 64 * 1024            # where the end is

    @staticmethod
    def _rows(path, start=0, size=None):
        """The log's rows in [start, start+size) (whole lines only; a cut first or last line is left out)."""
        try:
            with open(path, "rb") as f:
                f.seek(start)
                raw = f.read(size) if size else f.read()
        except OSError:
            return []
        lines = raw.split(b"\n")
        if start > 0:
            lines = lines[1:]                       # the line the window cut into
        out = []
        for l in lines:
            try:
                e = json.loads(l.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                continue                            # the cut last line, or a damaged one
            if isinstance(e, dict) and isinstance(e.get("data"), dict) and isinstance(e.get("kind"), str):
                out.append(e)
        return out

    def history(self, limit=30):
        """The console sessions this manager's log folder holds, newest first, at most `limit`: [{session_id,
        preset, model, started, ended, state, first_prompt, last_prompt}]. From the scrubbed logs (and this
        process's memory for a live one); no figure, no pid. `last_prompt` is the time of the newest "user"
        event in the log (None when no prompt was ever sent)."""
        try:
            names = [n for n in os.listdir(self.dir) if n.endswith(".jsonl") and SESSION_ID.match(n[:-6])]
        except OSError:
            names = []
        dated = []
        for n in names:
            try:
                dated.append((os.path.getmtime(os.path.join(self.dir, n)), n[:-6]))
            except OSError:
                continue
        dated.sort(reverse=True)
        with self.lock:
            live = dict(self.sessions)
        out = []
        labels = self._labels()                     # read once per call
        for _, sid in dated[:max(0, int(limit))]:
            path = os.path.join(self.dir, sid + ".jsonl")
            head = self._rows(path, 0, self.HISTORY_HEAD)
            segments = log_segments(self.dir, sid)
            newest = segments[-1][1] if segments else path
            try:
                size = os.path.getsize(newest)
            except OSError:
                size = 0
            tail = head if newest == path and size <= self.HISTORY_HEAD else \
                self._rows(newest, max(0, size - self.HISTORY_TAIL))
            row = {"session_id": sid, "preset": None, "model": None, "started": None, "ended": None,
                   "state": "ended", "first_prompt": "", "last_prompt": self._last_prompt(sid, segments, path)}
            for e in head:
                d = e["data"]
                if row["started"] is None and isinstance(e.get("ts"), str):
                    row["started"] = e["ts"]
                if e["kind"] == "system" and d.get("subtype") == "start" and row["preset"] is None:
                    m = re.match(r"preset ([a-z]+),", str(d.get("brief") or ""))
                    row["preset"] = m.group(1) if m and m.group(1) in PRESETS else None
                elif e["kind"] == "system" and d.get("subtype") == "init" and row["model"] is None:
                    m = re.match(r"model ([A-Za-z0-9._:\[\]-]{1,80}),", str(d.get("brief") or ""))
                    row["model"] = m.group(1) if m else None
                elif e["kind"] == "user" and not row["first_prompt"] and isinstance(d.get("text"), str):
                    row["first_prompt"] = d["text"][:500]
            for e in tail:
                if e["kind"] == "end" and isinstance(e.get("ts"), str):
                    row["ended"] = e["ts"]
            s = live.get(sid)
            if s is not None and not s.ended:
                row.update(state=s.state(), preset=s.preset, started=_iso(s.started), ended=None,
                           model=self._model_label(s) or row["model"])
            elif row["ended"] is None and tail and isinstance(tail[-1].get("ts"), str):
                row["ended"] = tail[-1]["ts"]           # no end row (the server stopped): its last line
            if labels.get(sid):
                row["name"] = labels[sid]
            self._put_claude_id(row, sid, s)
            out.append(row)
        return out

    @staticmethod
    def _scan_prompts(path, off):
        """Read `path` from byte `off` to its end: (the offset after the last whole line read, the ts of the
        last "user" event seen or None). A missing or unreadable file gives (off, None)."""
        ts = None
        try:
            with open(path, "rb") as f:
                f.seek(off)
                for line in f:
                    if b'"user"' in line:
                        try:
                            e = json.loads(line.decode("utf-8"))
                        except (ValueError, UnicodeDecodeError):
                            e = None
                        if isinstance(e, dict) and e.get("kind") == "user" and \
                                isinstance(e.get("data"), dict) and isinstance(e.get("ts"), str):
                            ts = e["ts"]
                    if line.endswith(b"\n"):
                        off += len(line)            # a line still being written is read again next time
        except OSError:
            pass
        return off, ts

    def _last_prompt(self, sid, segments, path):
        """The ts of the newest "user" event in a session's log, or None. Always from the disk: the first call
        for a session in this process reads back from its newest segment until one holds a prompt; later calls
        read only what its newest segment has gained since (a rotation or a truncation starts over)."""
        paths = [p for _, p in segments] or [path]
        newest = paths[-1]
        try:
            st = os.stat(newest)
            ident, size = (tuple(paths), st.st_ino), st.st_size
        except OSError:
            ident, size = (tuple(paths), None), 0
        cache = self.__dict__.setdefault("_prompt_seen", {})
        seen = cache.get(sid)                       # (ident, offset in the newest segment, ts)
        if seen is not None and seen[0] == ident and seen[1] <= size:
            off, ts = self._scan_prompts(newest, seen[1])
            ts = ts or seen[2]
        else:
            off, ts = self._scan_prompts(newest, 0)
            for p in reversed(paths[:-1]):
                if ts is not None:
                    break
                ts = self._scan_prompts(p, 0)[1]
        cache[sid] = (ident, off, ts)
        return ts

    def last_messages(self, session_id, n=6):
        """The last `n` messages of a session: the person's prompts and Claude's final answers (the simple view's
        rule), oldest first, as [{"role": "user"|"assistant", "text"}]. From the scrubbed log."""
        segments = log_segments(self.dir, session_id)
        if not segments:
            raise SessionError("no session %s" % (session_id,))
        n = max(0, int(n))
        if not n:
            return []
        evs = []
        for _, path in reversed(segments):
            evs = [e for e in self._rows(path) if isinstance(e.get("seq"), int)] + evs
            finals = {(e["kind"], e["data"].get("message_id")) for e in evs
                      if e["kind"] == "assistant_text" and not e["data"].get("partial")}
            filtered = [e for e in evs if not (e["kind"] == "assistant_text" and e["data"].get("partial") and
                                               (e["kind"], e["data"].get("message_id")) in finals)]
            keep = simple_keep(filtered)
            count = sum(1 for e in filtered
                        if e["seq"] in keep and e["kind"] in ("user", "assistant_text") and
                        isinstance(e["data"].get("text"), str) and e["data"]["text"].strip() and
                        not e["data"].get("partial"))
            if count >= n:
                break
        finals = {(e["kind"], e["data"].get("message_id")) for e in evs
                  if e["kind"] == "assistant_text" and not e["data"].get("partial")}
        evs = [e for e in evs if not (e["kind"] == "assistant_text" and e["data"].get("partial") and
                                      (e["kind"], e["data"].get("message_id")) in finals)]
        keep = simple_keep(evs)
        out = []
        for e in evs:
            if e["seq"] in keep and e["kind"] in ("user", "assistant_text") and isinstance(e["data"].get("text"), str) \
                    and e["data"]["text"].strip() and not e["data"].get("partial"):
                out.append({"role": "user" if e["kind"] == "user" else "assistant", "text": e["data"]["text"]})
        return out[-n:]

    def tick(self):
        """Housekeeping: expire approvals (auto-deny), flush partial text, stop idle sessions."""
        with self.lock:
            live = [s for s in self.sessions.values() if not s.ended and not s.closing]
        now = self.clock()
        for s in live:
            self._expire(s)
            with s.lock:
                req = s.mode_req
                if req is not None and now - req["at"] >= MODE_REPLY_SECONDS:
                    s.mode_req = None
                    self._mode_refused(s, req, "no reply from the CLI in %d s" % MODE_REPLY_SECONDS)
            w = self._window(s)
            if w is not None and w["next_reminder"] is not None and now >= w["next_reminder"]:
                w["next_reminder"] += WINDOW_REMINDER_SECONDS
                s.emit("window_reminder", {"window_id": w["id"], "mode": w["mode"], "opened_by": w["opened_by"],
                                           "hours_open": int((now - w["opened_at"]) // 3600)}, force=True)
            with s.lock:
                if time.monotonic() - s.buf_at > 0.3:
                    s.flush_partials()
                # Auto until: unattended by design, so the idle stop waits for its end (which restarts the clock)
                idle = not s.pending and now - s.last_activity >= self.idle_seconds and not (w or {}).get("until")
            # --- per‑turn time limit enforcement ---
            # An interrupt denies what is pending, so nothing is cut while a card waits for a person, and the time a
            # card waited is not the turn's. Under the session's lock: no card arrives between the look and the cut.
            with s.lock:
                turn_started = getattr(s, "turn_started", None)
                if turn_started is not None and not s.pending and not getattr(s, "turn_cut", False):
                    time_limit = _preset_limit(s.preset, "turn_seconds")
                    if time_limit is not None:
                        elapsed = now - turn_started - getattr(s, "turn_waited", 0.0)
                        if elapsed > time_limit:
                            s.turn_cut = True
                            self.interrupt(s.id)
                            s.emit("turn_limit", {"reason": "time", "limit": time_limit, "seconds": elapsed})
            # -------------------------------------------------
            if idle:
                self.stop(s.id, "idle for %d s" % self.idle_seconds)

    def _ticker(self, interval):
        while not self._stop_ticker.wait(interval):
            try:
                self.tick()
            except Exception:                               # noqa: BLE001 -- housekeeping never kills the server
                pass

    def close(self):
        self._stop_ticker.set()
        self.stop_all()


def _preset_limit(preset, key):
    """
    Return a positive, finite numeric limit from a preset, or None if the value is
    missing, malformed, zero/negative, a bool, NaN, or absurdly large (>100 000).
    """
    if isinstance(preset, str):                 # callers pass the preset's name
        preset = PRESETS.get(preset)
    if not isinstance(preset, dict):
        return None
    val = preset.get(key)
    # reject bools explicitly (bool is subclass of int)
    if isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        # reject NaN, infinities, non‑positive, or too large values
        if not math.isfinite(val) or val <= 0 or val >= 100_000:
            return None
        return val
    return None


def _context_state(s):
    """
    Return a tuple (tokens, window) describing the current context usage,
    or None if the required information is missing.
    tokens = sum of the three numbers in s.last_usage (input, cache_read, cache_creation).
    window = s.local_context if it is a positive int,
             else s.context_window if it is a positive int and the session is not a local session,
             else None.
    """
    last = getattr(s, "last_usage", None)
    if not last or not isinstance(last, (list, tuple)) or len(last) != 3:
        return None
    # sum treating None as 0
    tokens = sum(v or 0 for v in last)

    # determine window size
    local_ctx = getattr(s, "local_context", None)
    if isinstance(local_ctx, int) and local_ctx > 0:
        window = local_ctx
    else:
        ctx_win = getattr(s, "context_window", None)
        if isinstance(ctx_win, int) and ctx_win > 0 and not getattr(s, "local_alias", False):
            window = ctx_win
        else:
            window = None

    if window is None:
        return None
    return tokens, window


def _over_context_cap(s):
    """
    Return True if the current usage exceeds the preset's context percentage cap.
    """
    pct = _preset_limit(getattr(s, "preset", None), "context_pct")
    if pct is None:
        return False
    state = _context_state(s)
    if state is None:
        return False
    tokens, window = state
    # compute budget
    if window >= 20000:
        budget = window - 15000
    else:
        budget = window * 0.5
    return tokens > (pct / 100.0) * budget


CUT_REQUEST_MAX, CUT_REQUEST_SECONDS = 8192, 600


def _take_cut_request(s):
    """-> (kind, handoff path or "") from this session's request file (gt_compact.py writes it), which is removed;
    None when there is none. Only a fresh, small, regular file that names this session and a known kind counts."""
    sid = getattr(s, "cli_session_id", None) or getattr(s, "keep_id", None)
    if not sid:
        return None
    try:
        home = s.mgr._child_home_dir()
        name = "request-%s.json" % re.sub(r"[^A-Za-z0-9._-]", "_", sid)[:80]
        for path in (os.path.join(home, ".claude", "golden-thread", "expiry-guard", "mod", name),
                     os.path.join(home, ".gt-scratch", "compact", name)):
            try:
                st_ = os.lstat(path)
            except OSError:
                continue
            if not stat.S_ISREG(st_.st_mode) or st_.st_size > CUT_REQUEST_MAX:
                continue
            with open(path, "r", encoding="utf-8") as f:
                rec = json.load(f)
            os.remove(path)
            kind, handoff = rec.get("kind"), rec.get("handoff") or ""
            if rec.get("session") != sid or kind not in ("compact", "clear") \
                    or not 0 <= time.time() - float(rec.get("at") or 0) <= CUT_REQUEST_SECONDS:
                return None
            if not isinstance(handoff, str) or len(handoff) > 1024 or not handoff.isprintable() \
                    or (handoff and not os.path.isabs(handoff)) or (kind == "clear" and not handoff):
                return None
            if rec.get("resume") == "send":                 # the cut carries on by itself; any other value waits
                return kind, handoff, "send"
            return kind, handoff
    except Exception:                                       # noqa: BLE001 -- a bad request cuts nothing
        return None
    return None


MINIMIZE_NAMES = ("gt:gt-minimize", "gt-minimize")
PICKUP_MAX = 16000
HANDOFF_ITEMS = ("each thread of the session in its own short section (what it is trying to show, what is done and the "
                 "evidence, what is left and the next step; cover every open thread, not only the last topic), decisions "
                 "made and why, files touched, commands that worked, open questions, and the owner's last three messages "
                 "quoted verbatim")
PROJECT_POINTER = ("the open project's slug with the paths of its memory/MEMORY.md and source.md, to be read only when the "
                   "work needs them (do not read them now)")


def _minimize_command(text):
    t = str(text or "").strip()
    if not t.startswith("/"):
        return None
    parts = t[1:].split(None, 1)
    if not parts or parts[0].lower() not in MINIMIZE_NAMES:
        return None
    arg = " ".join(parts[1].lower().split()) if len(parts) > 1 else ""
    if arg in ("", "compact"):
        return ("compact",)
    if arg == "clear":
        return ("clear",)
    if arg in ("continue", "clear continue"):
        return ("clear", "continue")
    if arg == "compact continue":
        return ("compact", "continue")
    return None


def _cut_settings(home):
    try:
        with open(os.path.join(home, ".claude", "vault-config.json"), "r", encoding="utf-8") as f:
            cfg = json.load(f)
        cfg = cfg if isinstance(cfg, dict) else {}
    except (OSError, ValueError):
        cfg = {}
    kind = str(cfg.get("cut_kind") or "").strip().lower()
    mode = str(cfg.get("cut_handoff") or "").strip().lower()
    return ("clear" if kind in ("clear", "continue") else "compact", mode if mode in ("none", "handoff", "facts") else "facts")


def _capture_prompt(kind, mode):
    done = "cleared" if kind == "clear" else "compacted"
    head = ("gt-console: the owner typed /gt:gt-minimize %s. The console saves your next reply as the handoff and the "
            "session is %s when that reply ends. " % (kind, done))
    end = " Start no other work."
    if mode == "handoff":
        return head + ("Save nothing to the vault this time (cut_handoff is handoff). Reply with a handoff of at most "
                       "40 lines: " + HANDOFF_ITEMS + ", and " + PROJECT_POINTER + "." + end)
    return head + ("(1) If this session produced findings, decisions or facts that are not yet in the vault, queue them "
                   "to the open project's research.md (decisions to decisions.md) through gt_write_queue.py and apply "
                   "them with gt_broker.py drain, naming --vault, as the core rules say; skip this if nothing is new, "
                   "and if a step is refused, say so in the handoff and go on. (2) Then reply with a handoff of at most "
                   "40 lines: " + HANDOFF_ITEMS + ", the key facts the next session needs (figures, names, settings, "
                   "findings), what step 1 saved, and " + PROJECT_POINTER + "." + end)


def _console_capture_cut(s, kind, reply, carry=False):
    try:
        body = scrub_text(str(reply or ""), CAP_TEXT).strip()
        if not body:
            s.emit("context_cap", {"stage": "failed", "why": "the handoff turn gave no text: nothing was cut"})
            return
        d = os.path.join(s.mgr.home, ".claude", "golden-thread", "expiry-guard")
        path = os.path.join(d, "handoff-console-%s-%d-%s.md" % (s.id, int(time.time()), secrets.token_hex(3)))
        try:
            os.makedirs(d, mode=0o700, exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                f.write("# Handoff: gt-console session %s, before a %s\n\nWritten %s by gt-console (/gt:gt-minimize %s) "
                        "from the session's last reply.\n\n%s\n" % (s.id, kind, _iso(time.time()), kind, body))
        except OSError as e:
            s.emit("context_cap", {"stage": "failed", "why": "the handoff could not be saved (%s): nothing was cut"
                                   % type(e).__name__})
            return
        _console_cut(s, kind, path, text=body, carry=carry)
    except Exception as e:                                  # noqa: BLE001
        s.emit("context_cap", {"stage": "failed", "why": type(e).__name__})


def _autonomous_until(s):
    """The end of the session's open gt-auto window, or zero. Never raises."""
    try:
        proc = s.proc
        if proc is None or not proc.pid or proc.poll() is not None:
            return 0
        here = os.path.dirname(os.path.abspath(__file__))
        hooks = os.path.join(os.path.dirname(here), "hooks")
        if hooks not in sys.path:
            sys.path.append(hooks)
        import gt_auto
        import gt_expiry_guard
        end = float(gt_auto.window_until(proc.pid, gt_expiry_guard.pid_start(proc.pid)))
        return end if end > time.time() else 0
    except Exception:                                       # noqa: BLE001
        return 0


def _autonomous_open(s):
    """True only while the session's process runs and its gt-auto window is open. Never raises."""
    return _autonomous_until(s) > 0


def _carry_on(s, force=False):
    """In an open gt-auto window, send the message that takes the pickup along. With force (the cut asked to carry
    on) it is sent whatever the window, and also when there is no pickup to attach (a compact without a handoff).
    Never raises; a failed send keeps the pickup."""
    pending = getattr(s, "pending_resume", None)
    if not force and (not pending or not _autonomous_open(s)):
        return
    try:
        s.mgr.send(s.id, "Carry on from the handoff.")
    except Exception:                                       # noqa: BLE001
        s.pending_resume = pending


def _console_cut(s, kind, handoff, text=None, carry=False):
    """Send the cut, then hold the pickup line for the owner's next message (as the terminal mod puts it in the
    prompt box). With carry, the carry-on line is sent at once, whatever the gt-auto window. Never raises."""
    try:
        s.mgr.send(s.id, "/" + kind)
        if kind == "clear":
            s.msgs_since_clear = 0
            s.last_usage = None
        if text:
            s.pending_resume = ("The handoff below was written before the %s (also saved at %s). Pick up where we left "
                                "off.\n\n%s" % (kind, handoff, text[:PICKUP_MAX]))
        else:
            s.pending_resume = "Read the handoff at %s and pick up where we left off." % handoff if handoff else None
        # the cut is said before the carry-on send: that send loads the gt-auto window, slow enough that the cut's own
        # turn could end first and the cut would be logged after it
        s.emit("context_cap", {"stage": "cut", "kind": kind, "handoff": bool(handoff)})
        _carry_on(s, force=carry)
    except Exception as e:                                  # noqa: BLE001
        s.emit("context_cap", {"stage": "failed", "why": type(e).__name__})


def _auto_clear(s):
    """
    Perform the automatic handoff‑and‑clear sequence in a background thread.
    Never raises; all errors are reported via a `context_cap` event.
    """
    try:
        dir_path = os.path.dirname(__file__)
        handoff_cmd = [sys.executable, os.path.join(dir_path, "gt_job.py"), "handoff"]
        resume_cmd = [sys.executable, os.path.join(dir_path, "gt_job.py"), "resume"]

        handoff_res = subprocess.run(handoff_cmd, capture_output=True, text=True, timeout=20)
        resume_res = subprocess.run(resume_cmd, capture_output=True, text=True, timeout=20)

        ok = handoff_res.returncode == 0 and resume_res.returncode == 0
        pickup = resume_res.stdout[:2400] if ok else None
        if pickup is not None and not pickup.strip():
            pickup = None

        s.pending_resume = None                 # the /clear itself never takes the pickup along
        s.msgs_since_clear = 0
        # a cleared conversation has no usage yet: without this the /clear's own result re-trips the cap in a loop
        s.last_usage = None
        s.mgr.send(s.id, "/clear")
        # kept for the owner's next message unless a gt-auto window is open once the clear has finished
        s.pending_resume = pickup

        # the clear is its own turn: wait for it to end, so the pickup goes as its own message after it and never
        # into the turn that is being cleared (needs_clear stays set meanwhile, so the cap cannot trip twice)
        deadline = time.monotonic() + 120
        while getattr(s, "turn_active", False) and not getattr(s, "ended", False) and time.monotonic() < deadline:
            time.sleep(0.05)
        finished = not getattr(s, "turn_active", False) and not getattr(s, "ended", False)

        s.needs_clear = False
        s.emit("context_cap", {"stage": "cleared", "handoff": ok})
        # in an open gt-auto window nobody is there to type: the pickup line is sent by itself, exactly once.
        # Outside one it stays in pending_resume for the owner's next message, as before.
        if pickup and finished and _autonomous_open(s):
            s.pending_resume = None             # taken first: the send below is the one and only delivery
            try:
                refused = s.mgr.send(s.id, pickup)
            except Exception:                   # noqa: BLE001 -- a failed send keeps the pickup
                refused = True
            if refused:
                s.pending_resume = pickup
    except Exception as e:
        s.needs_clear = False
        s.emit("context_cap", {"stage": "failed", "why": type(e).__name__})
