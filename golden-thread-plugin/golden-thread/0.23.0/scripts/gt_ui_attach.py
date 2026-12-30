#!/usr/bin/env python3
"""gt_ui_attach -- the web console's view of TERMINAL Claude sessions (0.23.0).

The console's own sessions are headless `claude -p` children (gt_ui_session.py). This module is the other
half: it lists the owner's interactive terminal sessions, follows one READ-ONLY through its transcript,
sends a typed message into one, and starts a new `--bg` terminal. The facts it relies on come from the
attach spike (claude 2.1.322, this Mac, 2026-11-12; spike/attach/attach-report.md):

  discovery   `claude agents --json` is the supported list (no TTY needed). Interactive rows carry pid,
              cwd, kind, startedAt, sessionId, name, status (idle/busy/waiting/shell); background (--bg)
              rows carry id and state instead of pid and status. ~/.claude/sessions/<pid>.json holds the
              same plus messagingSocketPath and procStart (the process start time, UTC, in `ps -o lstart`
              form), which guards against pid reuse. Neither records the model: that comes from the
              transcript tail (assistant message.model, api-request params.model). Sockets with no
              registry entry are child/SDK processes, so the list is built from the registry, never from
              the socket directory. The `<pid>.<sha>.key` files are never read.
  follow      the transcript is ~/.claude/projects/<dir>/<sessionId>.jsonl, found by glob. It is written
              one line per FINISHED block (no streaming tokens). Tail from the end on attach. api-request*
              and file-history* lines are skipped; tool results are summarised, never shown in full,
              except a failed one (its error text) and an answered question (the choices), capped at CAP_CONTENT;
              hook output (attachment) is untrusted and hidden by default (level "everything", no stdout).
              Every string is scrubbed with gt_ui_session's scrubber (gt_secret_shapes) before it leaves
              this module. Nothing read here is written anywhere.
  send        one JSON line {"type":"user","message":{"role":"user","content":...}} written to
              /tmp/cc-socks/<pid>.sock, no auth line (the receiver tags it origin.kind=peer with the
              sender's verified pid and sends no reply). An idle session takes it as a new turn, a busy
              one queues it. While a permission dialog is up (status "waiting") a message only queues and
              does NOT answer it -- and this module refuses to send at all then: a message can NEVER approve
              a terminal's permission prompt. The state is surfaced as "waiting on a prompt in the
              terminal" instead. It never types into a tty, never reads the messaging token, and never
              runs `--resume` (a resume of a live id appends a second branch to its transcript). There is
              no rate limit on sends.
  open        `claude --bg --model X -n <name>`, argv list only, never a shell; the owner attaches it
              with `claude attach <name>`.

Every child process gets an allow-listed environment (CHILD_ENV_ALLOW plus LC_*): in particular no
CLAUDE_CODE_* messaging variables, which would turn the child into a "child session" of whatever started
the console. Every external call goes through an injectable runner, and home, socket directory and clock
are injectable, so the tests run without the real CLI, sockets or registry. Stdlib only.
"""
import datetime
import glob
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

# --- limits and constants ---------------------------------------------------------------------------------
SOCKS_DIR = "/tmp/cc-socks"
MAX_SEND_CHARS = 8000                   # one typed message; the console's own prompts allow more, this is a nudge
SOCKET_TIMEOUT = 5.0                    # the spike's connect/send timeout
MAX_READ = 4 * 1024 * 1024              # transcript bytes read per follow() call
MAX_LINE = 2 * 1024 * 1024              # one transcript line; longer ones are skipped with a note
TAIL_BYTES = (256 * 1024, 4 * 1024 * 1024)   # windows tried, smallest first, for the model/mode lookup
RUN_TIMEOUT = 15
HISTORY_ENTRIES = 200                   # entries shown on attach, and per "Load earlier" page (owner, 2026-12-04)
OPEN_TIMEOUT = 30
MARKER = "From the gt Console: "        # every sent message starts with it, so the terminal shows where it came from
# what Claude Code puts around a peer message in the transcript; the console shows only the words typed into it
PEER_HEAD, PEER_TAIL = "Another Claude session sent a message:\n", "\n\nThis came from another Claude session"
TAG_BLOCK_RE = re.compile(r"\A<([A-Za-z][A-Za-z0-9_-]*)(?:\s[^<>]*)?>.*</\1(?:\s[^<>]*)?>\Z", re.S)
# a slash command row: an optional <command-message> block (skill commands) before <command-name>
CMD_TAG_RE = re.compile(r"\s*(?:<command-message>.*?</command-message>\s*)?"
                        r"<command-name>(/[^<\n]{1,80})</command-name>"
                        r"(?:\s*<command-args>(.*?)</command-args>)?", re.S)


def typed_in_console(text):
    """The owner's words from a recorded console message, or None when `text` is not one."""
    if text.startswith(PEER_HEAD):
        text = text[len(PEER_HEAD):].rsplit(PEER_TAIL, 1)[0]
    return text[len(MARKER):] if text.startswith(MARKER) else None
PASTED_RE = re.compile(r"(?:\n|\A)\[Image pasted in the gt Console, read this file: ([^\]\n]*[/\\]uploads[/\\]"
                       r"paste-\d{8}-\d{6}-[0-9a-f]{6}\.(?:png|jpg|gif|webp))\]\s*\Z")


def split_pasted(words):
    """A console line -> (the words, the pasted images named at its end). Notes quoted mid-text stay text."""
    paths, m = [], PASTED_RE.search(words)
    while m:
        paths.insert(0, m.group(1))
        words = words[:m.start()]
        m = PASTED_RE.search(words)
    return words, paths


# --- background work: commands and agents the session left running ----------------------------------------------
BG_READ_MAX = 64 * 1024 * 1024
BG_HINTS = (b"run_in_background", b"backgroundTaskId", b"async_launched", b"task-notification", b'"task_id"')
TASK_NOTE_RE = re.compile(r"<task-notification>\s*<task-id>([A-Za-z0-9_-]{1,64})</task-id>.*?"
                          r"<status>(?:completed|failed|killed|stopped)</status>", re.S)
_BG, _BG_LOCK = {}, threading.Lock()


def _bg_line(obj, state):
    """One transcript line -> a task started or finished in `state`. Only the harness's own rows end a task: the same
    words inside a tool result or a typed message are text."""
    msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
    content = msg.get("content")
    if obj.get("type") == "assistant":
        for b in content if isinstance(content, list) else []:
            if isinstance(b, dict) and b.get("type") == "tool_use" and (b.get("input") or {}).get("run_in_background"):
                state["uses"][b.get("id")] = str(b["input"].get("description") or b.get("name") or "")
        return
    note, origin = None, obj.get("origin") if isinstance(obj.get("origin"), dict) else {}
    if obj.get("type") == "user" and origin.get("kind") == "task-notification":
        note = content
    elif obj.get("type") == "attachment":
        a = obj.get("attachment") if isinstance(obj.get("attachment"), dict) else {}
        if (a.get("origin") or {}).get("kind") == "task-notification":
            note = a.get("prompt")
    if isinstance(note, str):
        m = TASK_NOTE_RE.match(note.lstrip())
        if m:
            state["open"].pop(m.group(1), None)
        return
    r = obj.get("toolUseResult")
    if obj.get("type") != "user" or not isinstance(r, dict):
        return
    if isinstance(r.get("task_id"), str) and str(r.get("message") or "").startswith("Successfully stopped"):
        state["open"].pop(r["task_id"], None)
        return
    if isinstance(r.get("backgroundTaskId"), str):
        tid, kind, what = r["backgroundTaskId"], "command", ""
        for b in content if isinstance(content, list) else []:
            if isinstance(b, dict) and b.get("type") == "tool_result":
                what = state["uses"].pop(b.get("tool_use_id"), "")
    elif r.get("status") == "async_launched" and isinstance(r.get("agentId"), str):
        tid, kind, what = r["agentId"], "agent", str(r.get("description") or "")
    else:
        return
    state["open"][tid] = {"kind": kind, "what": what, "since": str(obj.get("timestamp") or "")}


def background_tasks(path, started=None):
    """The commands and agents still running in the session whose transcript is `path`, oldest first. Read once,
    then only what is new. `started`: the terminal process's start (its registry form); older tasks died with the
    process that ran them."""
    with _BG_LOCK:
        size = os.path.getsize(path)
        state = _BG.get(path)
        if state is None or size < state["at"]:
            state = _BG[path] = {"at": max(0, size - BG_READ_MAX), "open": {}, "uses": {}}
        if size > state["at"]:
            with open(path, "rb") as f:
                f.seek(state["at"])
                for line in f:
                    if not line.endswith(b"\n"):
                        break                               # still being written
                    state["at"] += len(line)
                    if any(h in line for h in BG_HINTS):
                        try:
                            obj = json.loads(line)
                        except ValueError:
                            continue
                        if isinstance(obj, dict):
                            try:
                                _bg_line(obj, state)
                            except (TypeError, AttributeError):
                                pass                        # a row of an unexpected shape is skipped
        tasks = list(state["open"].values())
    try:
        since = datetime.datetime.strptime(" ".join(str(started).split()), "%a %b %d %H:%M:%S %Y")
        since = since.strftime("%Y-%m-%dT%H:%M:%S")
    except ValueError:
        since = ""
    return sorted((t for t in tasks if t["since"] >= since), key=lambda t: t["since"])


WAITING_NOTICE = ("waiting on a prompt in the terminal: answer it there "
                  "(a console message can never approve it)")


def _type_choice(pid, choice):
    """The one place an approval is typed (tests replace it): gt_ui_approve types it into the session's terminal."""
    import gt_ui_approve
    return gt_ui_approve.approve(pid, choice)
BLOCKED_NOTICE = "blocked: attach it with `claude attach %s` to see what it is waiting on"

CHILD_ENV_ALLOW = ("PATH", "HOME", "USER", "LANG", "TERM", "TMPDIR", "SHELL", "CLAUDE_CONFIG_DIR")
PS_BIN = "/bin/ps"

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,47}$")
# Picker models: the three aliases or a full id of the same families. fable/best (and the [1m] and opusplan
# variants) cost more and are refused unless the caller passes deliberate=True for fable/best.
MODEL_ALIASES = ("haiku", "sonnet", "opus")
MODEL_DELIBERATE = ("fable", "best")
MODEL_ID_RE = re.compile(r"^claude-(haiku|sonnet|opus|fable)-[0-9]{1,2}(-[0-9]{1,2}){0,2}$")
BYPASS_MODES = ("bypassPermissions", "bypass")
ANSI_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|.)")     # colour and cursor codes
IMAGE_NOTE_RE = re.compile(r"\s*\[Image: (?:original \d+x\d+|source: )")   # Claude Code's note on an image read
SGR_RE = re.compile(r"\x1b\[([0-9;]*)m")
SGR_BASIC = ("#6e7681", "#e5534b", "#57ab5a", "#c69026", "#539bf5", "#b083f0", "#39c5cf", "#c9d1d9")
MAX_RUNS = 3000


def _rgb(*v):
    return "#%02x%02x%02x" % tuple(min(255, max(0, x)) for x in v)


def _color256(n):
    if n < 16:
        return SGR_BASIC[n % 8]
    if n >= 232:
        return _rgb(*[8 + (n - 232) * 10] * 3)
    n -= 16
    return _rgb(*[0 if x == 0 else 55 + x * 40 for x in (n // 36, n // 6 % 6, n % 6)])


def ansi_runs(raw):
    """Terminal text -> [[text, "#rrggbb" or "", flags]] ("b" bold, "d" dim). Colour, bold and dim only: every other
    escape is dropped, and the page gets values it sets itself, never markup. -> [] when nothing is styled."""
    runs, color, flags, at = [], "", set(), 0

    def put(text):
        text = ANSI_RE.sub("", text)
        if not text:
            return
        style = [color, "".join(sorted(flags))]
        if runs and runs[-1][1:] == style:
            runs[-1][0] += text
        else:
            runs.append([text] + style)

    for m in SGR_RE.finditer(raw):
        put(raw[at:m.start()])
        at = m.end()
        parts = m.group(1).split(";", 32)[:32]
        codes = [] if any(len(x) > 3 for x in parts) else [int(x or 0) for x in parts]
        while codes:
            c = codes.pop(0)
            if c == 0:
                color, flags = "", set()
            elif c in (1, 2):
                flags.add("b" if c == 1 else "d")
            elif c == 22:
                flags.clear()
            elif c == 39:
                color = ""
            elif 30 <= c <= 37 or 90 <= c <= 97:
                color = SGR_BASIC[c % 10]
            elif c in (38, 48):                             # extended colour; a background (48) is read past
                if codes[:1] == [2] and len(codes) >= 4:
                    value, codes = _rgb(*codes[1:4]), codes[4:]
                elif codes[:1] == [5] and len(codes) >= 2:
                    value, codes = _color256(min(255, codes[1])), codes[2:]
                else:
                    break
                if c == 38:
                    color = value
    put(raw[at:])
    while runs and not runs[0][0].strip("\n "):              # trimmed as the plain text is
        runs.pop(0)
    while runs and not runs[-1][0].strip("\n "):
        runs.pop()
    if runs:
        runs[0][0] = runs[0][0].lstrip("\n ")
        runs[-1][0] = runs[-1][0].rstrip("\n ")
    return runs if len(runs) <= MAX_RUNS and any(r[1] or r[2] for r in runs) else []

SKIP_TYPES = ("api-request", "file-history")
QUIET_TYPES = ("last-prompt", "custom-title", "agent-name", "session-owner", "atis-latch", "tools-used", "mode",
               "bridge-session")


def question_text(S, raw):
    """AskUserQuestion's questions and options as the words a reader needs, scrubbed; "" when it has none."""
    out = []
    for q in S._questions(raw):
        out.append("**Waiting on your answer in the terminal:** " + q["question"])
        out += ["%d. **%s**: %s" % (i, o["label"], o["description"]) for i, o in enumerate(q["options"], 1)]
        out.append("")
    return "\n".join(out).strip()


_CMD_LOCKS = {}                 # one command at a time per session: there is one request file
_CMD_LOCKS_GUARD = threading.Lock()


def bind_of(pid, started):
    """The terminal a session runs in, as the page keeps it: "pid.hash of its start time", or None."""
    if not isinstance(pid, int) or not isinstance(started, str) or not started:
        return None
    return "%d.%s" % (pid, hashlib.sha256(started.encode("utf-8")).hexdigest()[:16])


PICKUP_MAX_AGE = 3600


# A "/" line is not sent over the socket (it would arrive as a peer's words): it is handed to gt's mod inside that
# session (hooks/guard_mod.js), which runs it as if typed. These loosen or change what a session may do: terminal only.
TERMINAL_ONLY = ("permissions", "allowed-tools", "hooks", "config", "settings", "update-config", "add-dir", "sandbox",
                 "login", "logout", "plugin", "mcp", "fewer-permission-prompts", "gt-grant", "gt-settings", "gt-setup",
                 "ship", "ship-local", "steward", "gt-allin-commit", "gt-sync", "reload-plugins")
SLASH_RE = re.compile(r"/([A-Za-z][A-Za-z0-9_:.-]{0,80})(?:[ \t]+([^\n]*))?")
CMD_ALIVE_S = 15
CMD_WAIT_S = 6.0                        # past the mod's 3 s freshness: nothing new is claimed after it


class AttachError(RuntimeError):
    """A bad id, a refused send, a missing transcript, or a check that failed closed."""


class WaitingOnPrompt(AttachError):
    """The terminal session has a permission prompt up: it is answered in the terminal, never by a message."""


# --- the scrubber: gt_ui_session's, imported read-only (R1 there). Missing -> every call fails closed. -----
_S = None


def _scrubber():
    global _S
    if _S is None:
        try:
            import gt_ui_session as mod
            mod.scrub_text("probe", 10)                     # loads gt_secret_shapes; raises when it is missing
        except Exception as exc:                            # noqa: BLE001  (any failure -> refuse, never show raw text)
            raise AttachError("the credential scrubber cannot load (%s): refusing to show or send anything"
                              % type(exc).__name__)
        _S = mod
    return _S


def _iso(t):
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).isoformat(timespec="milliseconds")


def child_env(home, base=None):
    """The environment every child gets: CHILD_ENV_ALLOW + LC_*, HOME pinned, nothing named CLAUDE_CODE*."""
    base = os.environ if base is None else base
    env = {k: base[k] for k in CHILD_ENV_ALLOW if k in base}
    env.update({k: v for k, v in base.items() if k.startswith("LC_")})
    env["HOME"] = home
    return env


def default_runner(argv, env=None, timeout=RUN_TIMEOUT, cwd=None):
    """-> (returncode, stdout, stderr). argv list, never a shell, no stdin, own session (no controlling tty)."""
    if not isinstance(argv, (list, tuple)) or not argv:
        raise AttachError("argv must be a non-empty list")
    try:
        r = subprocess.run(list(argv), env=env, cwd=cwd, shell=False, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=timeout, start_new_session=True)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, "", "%s: %s" % (type(exc).__name__, exc)
    return r.returncode, r.stdout or "", r.stderr or ""


CONTEXT_GAP = 20        # legacy alert-derived yellow comes this far before red
METER_DEFAULT_POINTS = [21, 25]


def _percent(value):
    """A whole percentage from JSON, or None. bool is not an integer setting."""
    if isinstance(value, str) and value.isascii() and value.isdigit():
        value = int(value)
    return value if type(value) is int and 1 <= value <= 100 else None


def _context_meter_pair(cfg):
    """The configured context pair; None when both keys are unset, defaults when the pair is half-set or invalid."""
    yellow_raw = cfg.get("meter_context_yellow")
    red_raw = cfg.get("meter_context_red")
    if yellow_raw is None and red_raw is None:
        return None
    yellow, red = _percent(yellow_raw), _percent(red_raw)
    if yellow is not None and red is not None and yellow < red:
        return [yellow, red]
    return METER_DEFAULT_POINTS[:]


def context_points(home):
    """The context meter's [yellow, red] percentages: the gt settings meter_context_yellow and meter_context_red, or
    21/25 when they are unset, half-set or invalid. No other source (owner 2026-12-28: every surface matches)."""
    try:
        with open(Path(home) / ".claude" / "vault-config.json", encoding="utf-8") as f:
            cfg = json.load(f)
        cfg = cfg if isinstance(cfg, dict) else {}
    except (OSError, ValueError, TypeError):
        cfg = {}
    return _context_meter_pair(cfg) or METER_DEFAULT_POINTS[:]


class Attacher:
    """Terminal-session attach. Everything external is injectable: home, runner, socket dir, clock."""

    def __init__(self, home=None, runner=None, socks_dir=SOCKS_DIR, clock=time.time, claude_bin="claude",
                 exclude_pids=(), claude_dir=None, uid=None):
        self.home = home or os.path.expanduser("~")
        self.claude_dir = claude_dir or os.path.join(self.home, ".claude")
        self.runner = runner or default_runner
        self.socks_dir = socks_dir
        self.clock = clock
        self.claude_bin = claude_bin
        self.exclude_pids = {int(p) for p in exclude_pids or () if str(p).isdigit()}
        self.uid = os.getuid() if uid is None else uid
        self.state_dir = os.path.join(self.home, ".claude", "golden-thread", "state", "ui-attach")

    # --- helpers --------------------------------------------------------------------------------------------
    def _env(self):
        return child_env(self.home)

    def _run(self, argv, timeout=RUN_TIMEOUT, cwd=None, env=None):
        if any(a in ("--resume", "-r", "--continue", "-c") for a in argv[1:]):
            raise AttachError("refused: this module never resumes a session")      # never resume a live id
        return self.runner(list(argv), env=env or self._env(), timeout=timeout, cwd=cwd)

    def _registry(self):
        """{pid: entry} from <claude_dir>/sessions/<pid>.json. The .key files next to them are never opened."""
        out = {}
        for path in glob.glob(os.path.join(self.claude_dir, "sessions", "*.json")):
            base = os.path.basename(path)[:-5]
            if not base.isdigit():
                continue
            try:
                if not stat.S_ISREG(os.lstat(path).st_mode):
                    continue
                with open(path, "r", encoding="utf-8") as f:
                    entry = json.load(f)
            except (OSError, ValueError):
                continue
            if isinstance(entry, dict) and entry.get("pid") == int(base):
                out[int(base)] = entry
        return out

    def _agents(self):
        """-> (rows, ok). rows from `claude agents --json`; ok False when the CLI failed (registry fallback)."""
        rc, out, _err = self._run([self.claude_bin, "agents", "--json"])
        if rc != 0:
            return [], False
        try:
            rows = json.loads(out)
        except ValueError:
            return [], False
        if not isinstance(rows, list):
            return [], False
        return [r for r in rows if isinstance(r, dict)], True

    def _proc_starts(self, pids):
        """{pid: start time} for the live pids, read with ps in UTC (the registry's procStart form)."""
        pids = sorted({int(p) for p in pids if isinstance(p, int) and p > 0})
        if not pids:
            return {}
        env = self._env()
        env.update({"TZ": "UTC", "LC_ALL": "C"})
        rc, out, _err = self._run([PS_BIN, "-o", "pid=,lstart=", "-p", ",".join(str(p) for p in pids)], env=env)
        starts = {}
        for line in (out or "").splitlines():
            parts = line.split()
            if len(parts) >= 6 and parts[0].isdigit():
                starts[int(parts[0])] = " ".join(parts[1:])
        return starts

    @staticmethod
    def _same_start(a, b):
        return bool(a) and bool(b) and " ".join(str(a).split()) == " ".join(str(b).split())

    def transcript_path(self, session_id):
        if not isinstance(session_id, str) or not UUID_RE.fullmatch(session_id):
            raise AttachError("not a session id")
        # one search walks every project folder: a found file is kept a minute, a miss a few seconds
        seen = self.__dict__.setdefault("_paths", {})
        kept = seen.get((self.claude_dir, session_id))
        if kept and time.monotonic() - kept[0] < (60 if kept[1] else 5) and (kept[1] is None or os.path.isfile(kept[1])):
            return kept[1]
        hits = []
        for path in glob.glob(os.path.join(self.claude_dir, "projects", "*", session_id + ".jsonl")):
            try:
                st = os.lstat(path)
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                hits.append((st.st_mtime, path))
        found = sorted(hits)[-1][1] if hits else None
        if found:                                   # a miss is not kept: a new session writes its file at once
            seen[(self.claude_dir, session_id)] = (time.monotonic(), found)
        return found

    def _tail_lines(self, path, stop=None):
        """Yield parsed transcript lines from the end backwards, over growing windows.

        stop, when given, is asked before each further window is read: true means read no more."""
        try:
            size = os.path.getsize(path)
        except OSError:
            return
        boundary = size                                 # lines at or after it were already yielded
        for window in TAIL_BYTES:
            if stop is not None and stop():
                return
            start = max(0, size - window)
            if start >= boundary:
                continue
            with open(path, "rb") as f:
                f.seek(start)
                blob = f.read(boundary - start)
            lines = blob.split(b"\n")
            if start > 0:                               # the first piece is the end of a line we did not start
                new_boundary = min(boundary, start + len(lines[0]) + 1)
                lines = lines[1:]
            else:
                new_boundary = 0
            for raw in reversed(lines):
                if not raw.strip() or len(raw) > MAX_LINE:
                    continue
                try:
                    obj = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(obj, dict):
                    yield obj
            boundary = new_boundary
            if start == 0:
                return

    @staticmethod
    def _is_prompt(e):
        """True for a transcript line that is a prompt the user typed (not a tool result or system note)."""
        if e.get("type") != "user":
            return False
        if e.get("isMeta") or e.get("isSidechain") or e.get("isCompactSummary"):
            return False
        if e.get("toolUseResult") is not None:
            return False
        msg = e.get("message")
        if not isinstance(msg, dict) or msg.get("role", "user") != "user":
            return False
        content = msg.get("content")
        if isinstance(content, str):
            texts, other = [content], False
        elif isinstance(content, list):
            texts, other = [], False
            for b in content:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "tool_result":
                    return False
                if b.get("type") == "text" and isinstance(b.get("text"), str):
                    texts.append(b["text"])
                elif b.get("type") in ("image", "document"):
                    other = True
        else:
            return False
        notes = ("<system-reminder", "<local-command-", "<task-notification", "<bash-stdout", "<bash-stderr")
        real = [x for x in texts if x.strip() and not x.lstrip().startswith(notes)]
        if real:
            return True
        return other and not texts

    def tail_info(self, session_id):
        """{model, effort, permission_mode, last_prompt} from the transcript tail; unknown -> None.

        last_prompt is the timestamp of the newest real user prompt in the part of the file read for the
        other three; it never makes the read any longer."""
        info = {"model": None, "effort": None, "permission_mode": None, "last_prompt": None}
        core = ("model", "effort", "permission_mode")
        path = self.transcript_path(session_id)
        if path is None:
            return info
        for e in self._tail_lines(path, stop=lambda: all(info[k] is not None for k in core)):
            t = e.get("type")
            if info["last_prompt"] is None and t == "user" and self._is_prompt(e):
                ts = e.get("timestamp")
                if isinstance(ts, str) and ts:
                    info["last_prompt"] = ts
            if info["model"] is None and t == "assistant":
                m = (e.get("message") or {}).get("model")
                if isinstance(m, str) and m and not m.startswith("<"):
                    info["model"] = m
                    if info["effort"] is None and isinstance(e.get("effort"), str):
                        info["effort"] = e["effort"]
            elif info["model"] is None and t == "api-request":
                p = e.get("params") or {}
                if isinstance(p.get("model"), str):
                    info["model"] = p["model"]
                    eff = (p.get("output_config") or {}).get("effort")
                    if info["effort"] is None and isinstance(eff, str):
                        info["effort"] = eff
            if info["permission_mode"] is None:
                if t == "permission-mode" and isinstance(e.get("permissionMode"), str):
                    info["permission_mode"] = e["permissionMode"]
                elif t == "user" and isinstance(e.get("permissionMode"), str):
                    info["permission_mode"] = e["permissionMode"]
            if all(v is not None for v in info.values()):
                break
        return info

    def _launched(self):
        try:
            with open(os.path.join(self.state_dir, "launched.json"), "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return []
        return [d for d in data if isinstance(d, dict)] if isinstance(data, list) else []

    def _write_private(self, name, text, append=False):
        os.makedirs(self.state_dir, mode=0o700, exist_ok=True)
        os.chmod(self.state_dir, 0o700)
        path = os.path.join(self.state_dir, name)
        if append:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0), 0o600)
            with os.fdopen(fd, "a", encoding="utf-8", newline="\n") as f:
                f.write(text)
        else:
            tmp = path + ".tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600)
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
            os.replace(tmp, path)
        os.chmod(path, 0o600)

    # --- list -----------------------------------------------------------------------------------------------
    def list_sessions(self, with_model=True):
        """The owner's terminal sessions, joined from `claude agents --json` and the registry.

        Each row: id, name, pid, cwd, kind, state, notice, waiting, model, effort, permission_mode, origin
        ("console" when this console started it with open_terminal, else "mine"), proc_ok (registry
        procStart matches the live process: True/False, None when it could not be checked), sendable.
        The console's own headless children (exclude_pids, or a registry entrypoint other than "cli") and
        anything that is not interactive/background are left out."""
        S = _scrubber()
        reg = self._registry()
        rows, ok = self._agents()
        source = "agents"
        if not ok:
            source = "registry"
            rows = [dict(e) for e in reg.values()]
        by_sid = {e.get("sessionId"): e for e in reg.values() if isinstance(e.get("sessionId"), str)}
        pids = [r.get("pid") for r in rows if isinstance(r.get("pid"), int)]
        starts = self._proc_starts(pids)
        launched = {d.get("name") for d in self._launched()}
        given = {}
        try:                                                # the owner's given names; any failure is no names
            import importlib.util
            import sys as _sys
            names_mod = _sys.modules.get("gt_session_names")
            if names_mod is None:
                try:
                    import gt_session_names as names_mod
                except ImportError:
                    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gt_session_names.py")
                    spec = importlib.util.spec_from_file_location("gt_session_names", path)
                    names_mod = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(names_mod)
            loaded = names_mod.load(self.home)
            if isinstance(loaded, dict):
                given = loaded
        except Exception:
            given = {}
        out = []
        for r in rows:
            kind = r.get("kind")
            if kind not in ("interactive", "background"):
                continue
            pid = r.get("pid") if isinstance(r.get("pid"), int) else None
            if pid is not None and pid in self.exclude_pids:
                continue
            entry = reg.get(pid) if pid is not None else by_sid.get(r.get("sessionId"))
            if pid is not None and entry is None:
                continue                                # an unreadable or missing registry entry is not shown
            sid = r.get("sessionId") if isinstance(r.get("sessionId"), str) else None
            name = r.get("name") or (entry or {}).get("name")
            entrypoint = str((entry or {}).get("entrypoint") or "cli")
            # A session given its own name is a main session; unnamed sdk-cli rows are helpers.
            # Main sessions started without the interactive CLI are headless and view-only.
            headless = bool(name) and not entrypoint.startswith("cli")
            if entrypoint != "cli" and not entrypoint.startswith("cli") and not name:
                if kind != "background":
                    continue
            status = r.get("status") or r.get("state") or (entry or {}).get("status")
            if entry is not None and entry.get("status") == "waiting":
                status = "waiting"                          # the registry's live status wins on a dialog
            waiting = status == "waiting"
            proc_ok = None
            if pid is not None and entry is not None and entry.get("procStart"):
                proc_ok = self._same_start(entry.get("procStart"), starts.get(pid))
            row = {"id": sid, "name": S.scrub_text(name, 80) if isinstance(name, str) else None, "pid": pid,
                   "cwd": S.scrub_text(r.get("cwd") or (entry or {}).get("cwd") or "", 400) or None,
                   "kind": kind, "headless": headless,
                   "state": "waiting_on_terminal_prompt" if waiting else status,
                   "waiting": waiting, "notice": None,
                   "model": None, "effort": None, "permission_mode": None,
                   "origin": "console" if name and name in launched else "mine",
                   "proc_ok": proc_ok, "source": source,
                   "bind": bind_of(pid, (entry or {}).get("procStart")) if proc_ok else None}
            if waiting:
                row["notice"] = WAITING_NOTICE
            elif kind == "background" and status == "blocked" and name:
                row["notice"] = BLOCKED_NOTICE % name
            if with_model and sid and UUID_RE.fullmatch(sid):
                row.update(self.tail_info(sid))
            label = given.get(sid) if sid else None
            if isinstance(label, str) and label:
                row["label"] = label
            row["sendable"] = bool(pid and entry and not headless and entry.get("messagingSocketPath") and proc_ok
                                   and str(entry.get("entrypoint") or "cli").startswith("cli")
                                   and not waiting and row["permission_mode"] not in BYPASS_MODES)
            out.append(row)
        return out

    # --- follow ---------------------------------------------------------------------------------------------
    def follow(self, session_id, offset=None, view=None, bind=None, before=None):
        """Read-only tail of a session's transcript.

        offset None (or negative) = attach: jump to the end and return no events. Otherwise read the
        complete lines after byte `offset` (at most MAX_READ bytes) and map them to the console's event
        shape {seq, ts, session, kind, min_level, cat, data}. view = {"level", "hide"} filters as
        gt_ui_session does (approval/error kinds never filtered). Returns
        {"events", "offset", "more", "state", "notice", "waiting", "unanswered_tools", "untrusted": True}."""
        S = _scrubber()
        path = self.transcript_path(session_id)
        if path is None:
            raise AttachError("no transcript for that session")
        size = os.path.getsize(path)
        reg_status = self._status_for(session_id)
        ctx_pct, ctx_tok = self._context_usage(session_id)
        result = {"events": [], "offset": size, "more": False, "state": reg_status,
                  "waiting": reg_status == "waiting", "notice": WAITING_NOTICE if reg_status == "waiting" else None,
                  "unanswered_tools": [], "untrusted": True, "context_pct": ctx_pct,
                  "context_tokens": ctx_tok,
                  "context_points": self._context_points()}
        result.update(self._moved(session_id, S, bind))
        reg_entry = next((e for e in self._registry().values() if e.get("sessionId") == session_id), None)
        started = reg_entry.get("procStart") if reg_entry else None
        reg_pid = reg_entry.get("pid") if reg_entry else None
        if started:                                         # no terminal holds it: nothing is running
            bg = [{"kind": t["kind"], "what": S.scrub_text(t["what"], 80), "since": t["since"]}
                  for t in background_tasks(path, started)]
            leftovers = self._leftover_shells(reg_pid, path, S)
            merged = sorted(bg + leftovers, key=lambda t: t["since"].rstrip("Z"))
            result["background"] = merged[-20:]
        if reg_status == "waiting":
            result["state"] = "waiting_on_terminal_prompt"
        if before is not None:
            if offset is not None:
                raise AttachError("offset and before cannot both be given")
            if not isinstance(before, int) or isinstance(before, bool) or before < 0 or before > size:
                raise AttachError("before must be a byte position in the transcript")
            if before > 0:
                with open(path, "rb") as f:
                    f.seek(before - 1)
                    if f.read(1) != b"\n":
                        raise AttachError("before is not at a line boundary")
            events, result["earlier"], uses = self._history(session_id, path, before, S)
            result["events"], result["unanswered_tools"] = self._filter(events, view, S), sorted(uses.values())
            return result
        if offset is None or (isinstance(offset, int) and offset < 0):
            end = self._line_start(path, size)
            result["offset"] = end
            events, result["earlier"], uses = self._history(session_id, path, end, S)
            result["events"], result["unanswered_tools"] = self._filter(events, view, S), sorted(uses.values())
            return result
        if not isinstance(offset, int) or isinstance(offset, bool):
            raise AttachError("offset must be an integer")
        if offset > size:
            result["events"].append(self._event(session_id, size * 16, None, "system",
                                                {"subtype": "reset", "brief": "the transcript got shorter: "
                                                 "following from its new end"}))
            return result
        with open(path, "rb") as f:
            if offset > 0:
                f.seek(offset - 1)
                if f.read(1) != b"\n":
                    raise AttachError("offset is not at a line boundary")
            f.seek(offset)
            blob = f.read(MAX_READ)
            consumed = blob.rfind(b"\n") + 1
            skipped_big = False
            if consumed == 0 and len(blob) == MAX_READ:
                pos = offset + len(blob)                    # one line longer than MAX_READ: skip to its end
                while True:
                    more = f.read(1024 * 1024)
                    if not more:
                        result["offset"] = offset           # still being written: try again later
                        return result
                    nl = more.find(b"\n")
                    if nl >= 0:
                        consumed = pos + nl + 1 - offset
                        skipped_big = True
                        break
                    pos += len(more)
        result["offset"] = offset + consumed
        result["more"] = result["offset"] < size
        events, uses = [], {}
        if skipped_big:
            events.append(self._event(session_id, offset * 16, None, "system",
                                      {"subtype": "oversized", "brief": "a transcript line over %d bytes was skipped"
                                       % MAX_READ}))
        else:
            pos = offset
            for raw in blob[:consumed].split(b"\n")[:-1]:
                start, pos = pos, pos + len(raw) + 1
                if len(raw) > MAX_LINE:
                    events.append(self._event(session_id, start * 16, None, "system",
                                              {"subtype": "oversized",
                                               "brief": "a transcript line over %d bytes was skipped" % MAX_LINE}))
                    continue
                try:
                    obj = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(obj, dict):
                    events.extend(self.map_line(session_id, start, obj, S, uses))
        result["unanswered_tools"] = sorted(uses.values())
        result["events"] = self._filter(events, view, S)
        return result

    @staticmethod
    def _line_start(path, at):
        """The start of the line holding byte position `at`-1's successor: just after the last newline before `at`
        (0 when there is none). Read backwards 1 MiB at a time."""
        with open(path, "rb") as f:
            while at > 0:
                lo = max(0, at - 1024 * 1024)
                f.seek(lo)
                chunk = f.read(at - lo)
                nl = chunk.rfind(b"\n")
                if nl >= 0:
                    return lo + nl + 1
                at = lo
        return 0

    def _history(self, session_id, path, end, S):
        """The newest HISTORY_ENTRIES entries ending at byte `end` (a line boundary). -> (events, earlier, uses)."""
        start = max(0, end - MAX_READ)
        with open(path, "rb") as f:
            f.seek(start)
            blob = f.read(end - start)
            first = 0
            if start > 0:
                f.seek(start - 1)
                if f.read(1) != b"\n":
                    nl = blob.find(b"\n")
                    first = len(blob) if nl < 0 else nl + 1
        lines, pos = [], start + first
        for raw in blob[first:].split(b"\n")[:-1]:
            lines.append((pos, raw))
            pos += len(raw) + 1
        if not lines:
            if end == 0:
                return [], None, {}
            at = self._line_start(path, start)            # one line longer than MAX_READ ends at `end`
            return [], (at if at > 0 else None), {}
        chosen, page_start = 0, lines[0][0]
        for st, raw in reversed(lines):
            if not raw.strip() or len(raw) > MAX_LINE:
                continue
            try:
                obj = json.loads(raw)
            except ValueError:
                continue
            if isinstance(obj, dict) and any(e["kind"] != "cost" for e in self.map_line(session_id, st, obj, S, {})):
                chosen += 1
                if chosen == HISTORY_ENTRIES:
                    page_start = st
                    break
        events, uses = [], {}
        for st, raw in lines:
            if st < page_start or not raw.strip() or len(raw) > MAX_LINE:
                continue
            try:
                obj = json.loads(raw)
            except ValueError:
                continue
            if isinstance(obj, dict):
                events.extend(self.map_line(session_id, st, obj, S, uses))
        return events, (page_start if page_start > 0 else None), uses

    def _context_points(self):
        return context_points(self.home)

    def _context_usage(self, session_id):
        """This session's newest context fill and token count from gt-usage's ledger (the figure gt's terminal warning
        reads), or (None, None) when there is none: never another session's row. The row's full-window share (ctx_full_pct)
        is used when it has one, else the auto-compact share (ctx_pct)."""
        path = Path(self.home) / ".claude" / "golden-thread" / "usage" / "readings.jsonl"
        try:
            with open(path, "rb") as f:
                f.seek(max(0, os.path.getsize(path) - 65536))
                lines = f.read().split(b"\n")
        except OSError:
            return None, None
        for raw in reversed(lines):
            try:
                row = json.loads(raw)
                if str(row.get("session"))[:8] != session_id[:8] or row.get("ctx_pct") is None:
                    continue
                value = row.get("ctx_full_pct")
                if value is None:
                    value = row["ctx_pct"]
                pct = max(0, min(100, round(float(value))))
                tok = row.get("ctx_tokens")
                tokens = tok if type(tok) is int and tok >= 0 else None
                return pct, tokens
            except (ValueError, TypeError, AttributeError):
                continue
        return None, None

    def _context_pct(self, session_id):
        return Attacher._context_usage(self, session_id)[0]

    def _moved(self, session_id, S, bind):
        """What became of the followed session's terminal; `bind` is that terminal as list_sessions named it.
        -> {} while it runs there; {"bind": new} when it was resumed in another process; {"moved_to": id,
        "pickup": line or None} once its terminal holds another session (/clear): same pid AND same process start
        only, so a reused pid is never followed, and a restarted server still knows; {"ended": True} when no
        terminal holds it."""
        if not bind:
            try:
                reg = self._registry()
                for pid, entry in reg.items():
                    if (entry.get("sessionId") == session_id
                            and pid not in self.exclude_pids
                            and str(entry.get("entrypoint") or "").startswith("cli")
                            and self._same_start(entry.get("procStart"),
                                                  self._proc_starts([pid]).get(pid))):
                        return {"bind": bind_of(pid, entry.get("procStart"))}
            except Exception:
                pass
            return {}
        reg = self._registry()
        mine = {k: v for k, v in reg.items() if v.get("sessionId") == session_id}
        if mine:
            starts = self._proc_starts(list(mine))
            for k, v in mine.items():
                if self._same_start(v.get("procStart"), starts.get(k)):
                    now = bind_of(k, v.get("procStart"))
                    if now == bind:
                        return {}
                    if k not in self.exclude_pids and str(v.get("entrypoint") or "cli").startswith("cli"):
                        return {"bind": now}
            return {"ended": True}
        pid, e = next(((k, v) for k, v in reg.items() if bind_of(k, v.get("procStart")) == bind), (None, {}))
        new = e.get("sessionId")
        if (pid is None or pid in self.exclude_pids or not isinstance(new, str) or not UUID_RE.fullmatch(new)
                or not str(e.get("entrypoint") or "cli").startswith("cli")
                or not self._same_start(e.get("procStart"), self._proc_starts([pid]).get(pid))):
            return {"ended": True}
        return {"moved_to": new, "pickup": self._pickup(session_id, S)}

    def _leftover_shells(self, reg_pid, path, S):
        if not isinstance(reg_pid, int) or reg_pid <= 0:
            return []
        leftovers = []
        try:
            first_ts = None
            with open(path, "rb") as f:
                for line in f:
                    if not line.strip() or len(line) > MAX_LINE:
                        continue
                    try:
                        obj = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(obj, dict):
                        ts = obj.get("timestamp")
                        if isinstance(ts, str) and ts:
                            first_ts = ts
                            break
            if not first_ts:
                return []

            dt_first = None
            s_ts = first_ts.rstrip("Z")
            for fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S"):
                try:
                    dt_first = datetime.datetime.strptime(s_ts, fmt)
                    break
                except ValueError:
                    pass
            if not dt_first:
                return []

            env = self._env()
            env.update({"TZ": "UTC", "LC_ALL": "C"})
            rc, out, _err = self._run([PS_BIN, "-A", "-o", "pid=,ppid=,lstart=,command="], env=env)
            if rc != 0 or not out:
                return []

            for line in out.splitlines():
                parts = line.split(None, 7)
                if len(parts) < 8:
                    continue
                if not parts[0].isdigit() or not parts[1].isdigit():
                    continue
                ppid_val = int(parts[1])
                if ppid_val != reg_pid:
                    continue

                lstart_str = " ".join(parts[2:7])
                try:
                    dt_lstart = datetime.datetime.strptime(lstart_str, "%a %b %d %H:%M:%S %Y")
                except ValueError:
                    continue

                if not (dt_lstart < dt_first):
                    continue

                cmd_full = parts[7]
                cmd_word0 = cmd_full.split()[0] if cmd_full.split() else ""
                base0 = os.path.basename(cmd_word0).lstrip("-")
                if base0 not in ("sh", "bash", "zsh"):
                    continue

                if "shell-snapshots/snapshot-" not in cmd_full:
                    continue

                m = re.search(r"\beval\s+'([^']*)'", cmd_full)
                raw_text = m.group(1) if m else "shell"
                text = S.scrub_text(raw_text, 80)
                since_str = dt_lstart.strftime("%Y-%m-%dT%H:%M:%SZ")
                leftovers.append({
                    "kind": "command",
                    "what": "before a clear: " + text,
                    "since": since_str
                })
        except Exception:
            return []
        return leftovers

    def _pickup(self, session_id, S):
        """The line that loads the handoff of a clear gt asked this session for (gt_compact.py's note), or None."""
        path = Path(self.home) / ".claude" / "golden-thread" / "state" / ("compact-asked-%s.json" % session_id)
        try:
            with open(path, "rb") as f:
                n = json.loads(f.read(4096))
            handoff = n["handoff"]
            if (n["kind"] != "clear" or n["session"] != session_id or not isinstance(handoff, str) or not handoff
                    or len(handoff) > 1024 or not handoff.isprintable()
                    or not -5 <= self.clock() - float(n["at"]) <= PICKUP_MAX_AGE):
                return None
        except (OSError, ValueError, TypeError, KeyError):
            return None
        return "Read the handoff at %s and pick up where we left off." % S.scrub_text(handoff, 1024)

    def _status_for(self, session_id):
        for e in self._registry().values():
            if e.get("sessionId") == session_id:
                return e.get("status")
        return None

    @staticmethod
    def _filter(events, view, S):
        if not view:
            return events
        lv = view.get("level") or "everything"
        if lv not in S.VIEW_LEVELS:
            raise AttachError("unknown view level %r" % (lv,))
        level = S.VIEW_LEVELS[lv]
        hide = {S.HIDEABLE[h] for h in (view.get("hide") or []) if h in S.HIDEABLE}
        return [e for e in events if e["kind"] in S.NEVER_FILTERED
                or (S.VIEW_LEVELS[e["min_level"]] <= level and e["cat"] not in hide)]

    def _event(self, session_id, seq, ts, kind, data, cat=None, min_level=None):
        S = _scrubber()
        dcat, dlevel = S.KINDS.get(kind, ("system", "everything"))
        return {"seq": seq, "ts": ts if isinstance(ts, str) else None, "session": session_id, "kind": kind,
                "min_level": min_level or dlevel, "cat": cat or dcat, "data": data}

    def map_line(self, session_id, start, obj, S=None, uses=None):
        """One transcript line -> 0..n console events (seq = start*16 + block index). Every string scrubbed."""
        S = S or _scrubber()
        uses = {} if uses is None else uses
        t = obj.get("type")
        ts = obj.get("timestamp")
        if not isinstance(t, str) or t.startswith(SKIP_TYPES) or t in QUIET_TYPES:
            return []
        side = bool(obj.get("isSidechain"))
        ev = []

        def add(kind, data, cat=None, min_level=None):
            if len(ev) < 16:
                if side:
                    data["sidechain"] = True
                    min_level = "everything"
                ev.append(self._event(session_id, start * 16 + len(ev), ts, kind, data, cat, min_level))

        if t == "assistant":
            msg = obj.get("message") or {}
            model = msg.get("model") if isinstance(msg.get("model"), str) else None
            mid = msg.get("id") if isinstance(msg.get("id"), str) else None
            for b in msg.get("content") or []:
                if not isinstance(b, dict):
                    continue
                bt = b.get("type")
                if bt == "text":
                    add("assistant_text", {"text": S.scrub_text(b.get("text") or "", S.CAP_TEXT), "partial": False,
                                           "message_id": mid, "model": model})
                elif bt == "thinking" and b.get("thinking") and str(model or "").startswith("claude-"):
                    # Claude Code saves its notes between tool calls this way (real Claude thinking is stored
                    # empty); the terminal prints them, so they are answers here, not hidden thinking
                    add("assistant_text", {"text": S.scrub_text(b["thinking"], S.CAP_TEXT), "partial": False,
                                           "message_id": None, "model": model, "note": True})
                elif bt == "thinking":
                    add("thinking", {"text": S.scrub_text(b.get("thinking") or "", S.CAP_THINKING),
                                     "partial": False, "message_id": mid, "model": model})
                elif bt == "tool_use":
                    tid = b.get("id") if isinstance(b.get("id"), str) else None
                    name = str(b.get("name") or "?")[:64]
                    if tid:
                        uses[tid] = name
                    add("tool_use", {"tool_use_id": tid, "name": S.scrub_text(name, 64),
                                     "input_summary": S.summarize_input(name, b.get("input")),
                                     "input": S.scrub_input(b.get("input"), S.CAP_INPUT), "model": model})
                    asked = question_text(S, b.get("input")) if name == "AskUserQuestion" else ""
                    if asked:                               # readable in every view; answered in the terminal
                        add("assistant_text", {"text": asked, "partial": False, "message_id": None, "model": model,
                                               "question": True, "tool_use_id": tid})
            return ev
        if t == "user":
            msg = obj.get("message") or {}
            content = msg.get("content")
            origin = obj.get("origin") if isinstance(obj.get("origin"), dict) else {}
            okind = origin.get("kind") or "human"
            if isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_result"
                                                 for b in content):
                decision = obj.get("permissionDecision") if isinstance(obj.get("permissionDecision"), dict) else {}
                for b in content:
                    if not (isinstance(b, dict) and b.get("type") == "tool_result"):
                        continue
                    tid = b.get("tool_use_id") if isinstance(b.get("tool_use_id"), str) else None
                    uses.pop(tid, None)
                    body = S.flatten_content(b.get("content"))
                    data = {"tool_use_id": tid, "is_error": bool(b.get("is_error")),
                            "summary": S.scrub_text(body[:S.CAP_SUMMARY], S.CAP_SUMMARY),
                            "size": len(body),
                            "decision": S.scrub_text(str(decision.get("decision")), 40)
                            if decision.get("decision") else None}
                    if data["is_error"]:                    # an error is read whole, as in the terminal
                        data["content"] = S.scrub_text(body, S.CAP_CONTENT)
                    answers = obj.get("toolUseResult")
                    answers = answers.get("answers") if isinstance(answers, dict) else None
                    if isinstance(answers, dict) and not b.get("is_error") and sum(
                            isinstance(x, dict) and x.get("type") == "tool_result" for x in content) == 1:   # chosen
                        data["answers"] = [S.scrub_text(str(v), 200) for v in list(answers.values())[:8]]
                        data["content"] = S.scrub_text(body, S.CAP_CONTENT)
                    add("tool_result", data)
                return ev
            text = S.flatten_content(content)
            ran = CMD_TAG_RE.match(text)
            if ran:                                         # a "/" command, typed there or here: show it as typed
                line = (ran.group(1) + " " + (ran.group(2) or "")).strip()
                add("user", {"text": S.scrub_text(line, S.CAP_TEXT), "origin": "human", "command": True},
                    min_level="answers")
                return ev
            words = typed_in_console(text) if okind == "peer" else None
            words, images = split_pasted(words) if words is not None and okind == "peer" else (words, [])
            data = {"text": S.scrub_text(text if words is None else words, S.CAP_TEXT), "origin": str(okind)[:32]}
            if images:
                data["images"] = images
            if origin.get("kind") is None and (obj.get("rowSource") == "hook" or obj.get("hookText") is True):
                data["origin"] = "system"
                add("user", data, cat="system", min_level="everything")
                return ev
            if origin.get("kind") is None and TAG_BLOCK_RE.match(text.strip()):
                data["origin"] = "system"
                add("user", data, cat="system", min_level="everything")
                return ev
            if okind == "human":
                if obj.get("isMeta") is True and IMAGE_NOTE_RE.match(text):
                    return ev
                add("user", data)
            elif okind == "peer":
                pid = origin.get("verifiedPeerPid")
                data["from_pid"] = pid if isinstance(pid, int) else None
                data["console_marker"] = words is not None or MARKER.strip() in text[:400]
                add("user", data, min_level="answers" if data["console_marker"] else "everything")
            else:                                           # task-notification, plugin, ...: informational
                add("user", data, cat="system", min_level="everything")
            return ev
        if t == "attachment":
            a = obj.get("attachment") if isinstance(obj.get("attachment"), dict) else {}
            if a.get("type") == "queued_command" and (a.get("origin") or {}).get("kind") == "peer":
                words = typed_in_console(str(a.get("prompt") or ""))
                if words is not None:                       # typed while the session was busy: still the owner's line
                    words, images = split_pasted(words)
                    add("user", dict({"text": S.scrub_text(words, S.CAP_TEXT), "origin": "peer", "from_pid": None,
                                      "console_marker": True}, **({"images": images} if images else {})),
                        min_level="answers")
                    return ev
            prompt = a.get("prompt")
            if (a.get("type") == "queued_command" and
                    (a.get("origin") or {}).get("kind") == "human" and
                    isinstance(prompt, str) and prompt):
                add("user", {"text": S.scrub_text(prompt, S.CAP_TEXT), "origin": "human", "queued": True})
                return ev
            # hook output is untrusted: only what ran and how it ended, never its stdout/stderr/content
            brief = "%s %s exit %s" % (a.get("hookEvent") or "", a.get("hookName") or a.get("type") or "",
                                       a.get("exitCode"))
            add("system", {"subtype": "hook", "brief": S.scrub_text(brief.strip(), S.CAP_SUMMARY)})
            return ev
        if t == "permission-mode":
            add("system", {"subtype": "permission_mode",
                           "brief": S.scrub_text(str(obj.get("permissionMode")), 40)})
            return ev
        if t == "queue-operation":
            add("system", {"subtype": "queue", "brief": S.scrub_text(str(obj.get("operation")), 40)})
            return ev
        if t == "cost-state":
            usd = obj.get("totalCostUSD")
            tok = {"in": 0, "out": 0, "cache_read": 0, "cache_create": 0}
            for mu in (obj.get("modelUsage") or {}).values():
                if isinstance(mu, dict):
                    for k, src in (("in", "inputTokens"), ("out", "outputTokens"),
                                   ("cache_read", "cacheReadInputTokens"), ("cache_create", "cacheCreationInputTokens")):
                        v = mu.get(src)
                        tok[k] += v if isinstance(v, int) else 0
            add("cost", {"usd": usd if isinstance(usd, (int, float)) else None, "tokens": tok, "total": True})
            return ev
        if t == "system" and obj.get("subtype") == "local_command":
            # a "/" command that ran in the terminal, and what it printed there (owner, 2026-12-01: /context sent
            # from the console showed nothing in it): both are rows of this kind
            text = str(obj.get("content") or "")
            ran = CMD_TAG_RE.match(text)
            if ran:
                line = (ran.group(1) + " " + (ran.group(2) or "")).strip()
                add("user", {"text": S.scrub_text(line, S.CAP_TEXT), "origin": "human", "command": True},
                    min_level="answers")
                return ev
            printed = re.findall(r"<local-command-(?:stdout|stderr)>(.*?)</local-command-(?:stdout|stderr)>", text, re.S)
            raw = "\n".join(printed)
            body = ANSI_RE.sub("", raw).strip("\n ")
            if body:                                        # fenced: shown as the terminal laid it out, never rendered
                clean = S.scrub_text(body, S.CAP_TEXT)
                data = {"text": "```\n%s\n```" % clean.replace("```", "'''"), "partial": False,
                        "message_id": None, "model": None, "command_output": True}
                runs = ansi_runs(raw)
                # colours only when the scrubber changed nothing: they never carry what the plain text would not
                if runs and clean == body and "".join(r[0] for r in runs) == body:
                    data["runs"] = runs
                add("assistant_text", data)
            return ev
        if t == "system":
            brief = json.dumps(S.drop_account({k: v for k, v in obj.items()
                                               if k in ("subtype", "level", "stopReason", "hookCount")}),
                               ensure_ascii=False)[:S.CAP_SUMMARY]
            add("system", {"subtype": S.scrub_text(str(obj.get("subtype") or "system"), 64),
                           "brief": S.scrub_text(brief, S.CAP_SUMMARY)})
            return ev
        return ev                                           # unknown line types are left out

    # --- send -----------------------------------------------------------------------------------------------
    def send(self, session_id, text):
        """Send the owner's typed `text` into a live terminal session over its messaging socket.

        Refused: empty or oversize text; an unknown/dead session or a reused pid; the console's own
        children; a session with a permission prompt up (WaitingOnPrompt); a bypass-permissions session; a
        socket that is not ours, not 0600 in a 0700 dir, or not the registry's. The text goes
        out once, prefixed with MARKER, as one JSON line with no auth line. -> {sent, pid, chars}."""
        S = _scrubber()
        if not isinstance(text, str) or not text.strip():
            raise AttachError("nothing to send")
        if len(text) > MAX_SEND_CHARS:
            raise AttachError("too long: %d characters, the limit is %d" % (len(text), MAX_SEND_CHARS))
        if any(ord(c) < 32 and c not in "\n\t" for c in text):
            raise AttachError("control characters are not sent")
        if not isinstance(session_id, str) or not UUID_RE.fullmatch(session_id):
            raise AttachError("not a session id")
        entry = next((e for e in self._registry().values() if e.get("sessionId") == session_id), None)
        if entry is None:
            raise AttachError("that session is not running in a terminal on this machine")
        pid = entry["pid"]
        if pid in self.exclude_pids:
            raise AttachError("that is one of the console's own sessions: use its prompt box")
        if entry.get("kind") != "interactive" or not str(entry.get("entrypoint") or "").startswith("cli"):
            raise AttachError("only interactive terminal sessions take messages")
        if entry.get("status") == "waiting":
            raise WaitingOnPrompt(WAITING_NOTICE)
        live = self._proc_starts([pid])
        if not self._same_start(entry.get("procStart"), live.get(pid)):
            raise AttachError("that session's process is gone or its pid was reused")
        mode = self.tail_info(session_id).get("permission_mode")
        if mode in BYPASS_MODES:
            raise AttachError("refused: that session skips permission checks (bypass mode)")
        if text.lstrip().startswith("/"):
            return self._run_command(session_id, pid, text.strip())
        sock = self._check_socket(pid, entry.get("messagingSocketPath"))
        line = json.dumps({"type": "user", "message": {"role": "user", "content": MARKER + text}},
                          ensure_ascii=False) + "\n"
        so = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            so.settimeout(SOCKET_TIMEOUT)
            deadline = time.monotonic() + SOCKET_TIMEOUT
            while True:
                try:
                    so.connect(sock)
                    break
                except BlockingIOError:                     # Linux: accept queue full fails at once, not waits
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.01)
            so.sendall(line.encode("utf-8"))
            try:
                so.shutdown(socket.SHUT_WR)
            except OSError:
                pass
        except OSError as exc:
            raise AttachError("the session did not take the message (%s)" % type(exc).__name__)
        finally:
            so.close()
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
        self._write_private("sends.jsonl", json.dumps({"ts": _iso(self.clock()), "session": session_id, "pid": pid,
                                                       "chars": len(text), "sha256_16": digest}) + "\n", append=True)
        return {"sent": True, "pid": pid, "chars": len(text),
                "note": "queued if the session is busy; its reply shows in follow()"}

    @staticmethod
    def _brief_input(value):
        """A short, one-line form of a tool call's input, for the banner that names the waiting prompt."""
        if isinstance(value, dict):
            for key in ("command", "file_path", "path", "url", "pattern", "query", "description", "prompt"):
                v = value.get(key)
                if isinstance(v, str) and v.strip():
                    return " ".join(v.split())[:120]
            try:
                value = json.dumps(value, ensure_ascii=False, sort_keys=True)
            except (TypeError, ValueError):
                value = ""
        return " ".join(str(value or "").split())[:120]

    def _unanswered_calls(self, session_id, tail=4 * 1024 * 1024):
        """The tool calls of that session's current turn that have no result yet, oldest first, read from its own
        transcript. -> [{id, name, input}], or None when no transcript can be read (callers fail closed)."""
        try:
            paths = list((Path(self.home) / ".claude" / "projects").glob("*/%s.jsonl" % session_id))
        except OSError:
            paths = []

        def mtime(p):
            try:
                return p.stat().st_mtime
            except OSError:
                return 0

        for path in sorted(paths, key=mtime, reverse=True)[:4]:
            try:
                with open(str(path), "rb") as f:
                    f.seek(0, os.SEEK_END)
                    size = f.tell()
                    f.seek(max(0, size - tail))
                    raw = f.read(tail)
            except OSError:
                continue
            lines = raw.split(b"\n")
            if size > tail:
                lines = lines[1:]
            pending = []
            for line in lines:
                if not line.strip():
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(rec, dict) or rec.get("isSidechain") is True:
                    continue
                msg = rec.get("message")
                content = msg.get("content") if isinstance(msg, dict) else None
                if rec.get("type") == "assistant" and isinstance(content, list):
                    for b in content:
                        if isinstance(b, dict) and b.get("type") == "tool_use" and isinstance(b.get("id"), str) \
                                and b["id"]:
                            pending.append({"id": b["id"][:128], "name": str(b.get("name") or "")[:64],
                                            "input": self._brief_input(b.get("input"))})
                elif rec.get("type") == "user":
                    done = set()
                    if isinstance(content, list):
                        done = {b.get("tool_use_id") for b in content
                                if isinstance(b, dict) and b.get("type") == "tool_result"}
                    if done:
                        pending = [t for t in pending if t["id"] not in done]
                    elif not rec.get("isMeta"):
                        pending = []                    # a new turn: older unanswered calls are dead
            return pending
        return None

    def waiting_tool(self, session_id):
        """The tool call whose permission prompt that session is showing now (read only). -> [{id, name, input}]
        with at most the one waiting call, or [] when none can be named."""
        if not isinstance(session_id, str) or not UUID_RE.fullmatch(session_id):
            raise AttachError("not a session id")
        pending = self._unanswered_calls(session_id) or []
        return pending[:1]

    def approve(self, session_id, choice, tool_use_id=None):
        """The owner's explicit click on a terminal session that is waiting on a permission prompt (0.23.0).

        Typed at that session's own terminal by gt_ui_approve (1 yes, 2 always, 3 no), never over the messaging
        socket: a message still can never approve. Refused: a bad choice or id; a session that is not waiting,
        not an interactive terminal one, one of the console's own children, or whose pid was reused; and (security
        review M2) a click without the tool_use id of the prompt the owner saw, or with one that is not the prompt
        waiting now. -> {ok, pid, choice, tool_use_id}."""
        if choice not in ("yes", "always", "no"):
            raise AttachError("choice is yes, always or no")
        if not isinstance(session_id, str) or not UUID_RE.fullmatch(session_id):
            raise AttachError("not a session id")
        entry = next((e for e in self._registry().values() if e.get("sessionId") == session_id), None)
        if entry is None:
            raise AttachError("that session is not running in a terminal on this machine")
        pid = entry["pid"]
        if pid in self.exclude_pids:
            raise AttachError("that is one of the console's own sessions: answer it in its own prompt")
        if entry.get("kind") != "interactive" or not str(entry.get("entrypoint") or "").startswith("cli"):
            raise AttachError("only interactive terminal sessions can be approved from here")
        if entry.get("status") != "waiting":
            raise AttachError("that session is not waiting on a prompt")
        live = self._proc_starts([pid])
        if not self._same_start(entry.get("procStart"), live.get(pid)):
            raise AttachError("that session's process is gone or its pid was reused")
        if not isinstance(tool_use_id, str) or not tool_use_id or len(tool_use_id) > 128:
            raise AttachError("the prompt changed or was not named: look at it again (nothing was typed)")
        pending = self._unanswered_calls(session_id)
        if not pending or pending[0].get("id") != tool_use_id:
            raise AttachError("the prompt changed: another one is waiting now, look at it again (nothing was typed)")
        r = _type_choice(pid, choice) or {}
        if not r.get("ok"):
            raise AttachError("the answer was not typed (%s)" % str(r.get("code") or "unknown")[:60])
        self._write_private("approvals.jsonl", json.dumps({"ts": _iso(self.clock()), "session": session_id,
                                                           "pid": pid, "choice": choice,
                                                           "tool_use_id": tool_use_id}) + "\n", append=True)
        return {"ok": True, "pid": pid, "choice": choice, "tool_use_id": tool_use_id}

    def _run_command(self, session_id, pid, text, wait=CMD_WAIT_S):
        """Hand one "/" command to gt's mod in that session and wait for its answer. -> {sent, pid, chars, command}."""
        m = SLASH_RE.fullmatch(text)
        if not m:
            raise AttachError("a \"/\" command is one line: /name and its arguments")
        name, args = m.group(1), (m.group(2) or "").strip()
        if name.split(":")[-1].lower() in TERMINAL_ONLY:
            raise AttachError("/%s is locked to the terminal: type it in that session's terminal" % name)
        base = Path(self.home) / ".claude" / "golden-thread" / "expiry-guard" / "mod"

        def read(leaf):
            try:
                with open(base / leaf, "rb") as f:
                    rec = json.loads(f.read(4096))
                return rec if isinstance(rec, dict) else {}
            except (OSError, ValueError):
                return {}

        def drop(path):
            try:
                os.unlink(str(path))
            except OSError:
                pass

        alive = read("cmdalive-%s.json" % session_id).get("at")
        if not isinstance(alive, (int, float)) or abs(self.clock() - alive) > CMD_ALIVE_S:
            raise AttachError("that terminal is not taking commands from the console yet: restart Claude Code in it "
                              "(or run /reload-plugins there)")
        rid = hashlib.sha256(os.urandom(16)).hexdigest()[:24]
        req, ackname = base / ("cmd-%s.json" % session_id), "cmdack-%s.json" % rid
        for old in base.glob("cmdack-*.json"):           # late answers nobody waited for
            try:
                if time.time() - old.stat().st_mtime > 3600:
                    old.unlink()
            except OSError:
                pass
        with _CMD_LOCKS_GUARD:
            lock = _CMD_LOCKS.setdefault(session_id, threading.Lock())
        if not lock.acquire(timeout=wait + 1):
            raise AttachError("another command is still being handed to that terminal: nothing was sent")
        try:
            tmp = base / ("cmd-%s.%s.tmp" % (session_id, rid))
            fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                json.dump({"id": rid, "session": session_id, "command": name, "args": args, "at": self.clock()}, f)
            os.replace(str(tmp), str(req))
            status, why, end = "", "", time.monotonic() + wait
            while True:
                ack = read(ackname)
                if ack.get("id") == rid:
                    status, why = ack.get("status"), str(ack.get("why") or "")
                if status in ("done", "failed") or time.monotonic() >= end:
                    break
                time.sleep(0.2)
            drop(req)                                     # ours: only one is outstanding
        finally:
            lock.release()
        if not status:
            raise AttachError("the terminal did not confirm /%s: look at the terminal before sending it again" % name)
        if status == "failed":
            raise AttachError("/%s did not run: %s" % (name, _scrubber().scrub_text(why, 200)))
        self._write_private("sends.jsonl", json.dumps({"ts": _iso(self.clock()), "session": session_id, "pid": pid,
                                                       "command": name[:80]}) + "\n", append=True)
        return {"sent": True, "pid": pid, "chars": len(text), "command": True,
                "note": "run in the terminal" if status == "done" else "queued: it runs when the session is idle"}

    def _check_socket(self, pid, registered):
        expected = os.path.join(self.socks_dir, "%d.sock" % pid)
        if not registered or os.path.realpath(registered) != os.path.realpath(expected):
            raise AttachError("the session's socket is not where the spike found it")
        d = os.path.realpath(self.socks_dir)
        try:
            dst = os.lstat(d)
            sst = os.lstat(os.path.join(d, "%d.sock" % pid))
        except OSError:
            raise AttachError("the session has no messaging socket")
        if not stat.S_ISDIR(dst.st_mode) or dst.st_uid != self.uid or stat.S_IMODE(dst.st_mode) & 0o077:
            raise AttachError("the socket directory is not private to this user")
        if not stat.S_ISSOCK(sst.st_mode) or sst.st_uid != self.uid or stat.S_IMODE(sst.st_mode) & 0o077:
            raise AttachError("the messaging socket is not a private socket of this user")
        return os.path.join(d, "%d.sock" % pid)

    # --- open -----------------------------------------------------------------------------------------------
    def open_terminal(self, model, name, cwd=None, deliberate=False):
        """Start `claude --bg --model <model> -n <name>` (argv list, allow-listed env, no shell, no tty).

        model: haiku | sonnet | opus, or a full claude-<family>-<n> id; fable/best only with deliberate=True.
        name: 1-48 of [A-Za-z0-9_.-], starting with a letter or digit, not already in use.
        -> {started, name, model, attach: "claude attach <name>", output}."""
        S = _scrubber()
        if not isinstance(model, str) or not (model in MODEL_ALIASES or MODEL_ID_RE.fullmatch(model)
                                              or (deliberate and model in MODEL_DELIBERATE)):
            raise AttachError("model must be one of %s or a full Claude model id" % ", ".join(MODEL_ALIASES))
        full = MODEL_ID_RE.fullmatch(model)
        if full and full.group(1) == "fable" and not deliberate:
            raise AttachError("fable costs more: pass deliberate=True to choose it")
        if not isinstance(name, str) or not NAME_RE.fullmatch(name):
            raise AttachError("name must be 1-48 letters, digits, '_', '.' or '-', starting with a letter or digit")
        cwd = cwd or self.home
        if not os.path.isdir(cwd):
            raise AttachError("no such folder to start in")
        if any(r.get("name") == name for r in self.list_sessions(with_model=False)):
            raise AttachError("a session called %s is already running" % name)
        argv = [self.claude_bin, "--bg", "--model", model, "-n", name]
        rc, out, err = self._run(argv, timeout=OPEN_TIMEOUT, cwd=cwd)
        brief = S.scrub_text(((out or "") + ("\n" + err if err else "")).strip(), S.CAP_SUMMARY)
        if rc == 0:
            rec = [d for d in self._launched() if d.get("name") != name][-49:]
            rec.append({"name": name, "model": model, "at": _iso(self.clock())})
            self._write_private("launched.json", json.dumps(rec, indent=1))
        return {"started": rc == 0, "name": name, "model": model, "attach": "claude attach %s" % name,
                "output": brief}


# --- module-level API -------------------------------------------------------------------------------------
def list_sessions(**kw):
    return Attacher(**kw).list_sessions()


def follow(session_id, offset=None, view=None, bind=None, before=None, **kw):
    return Attacher(**kw).follow(session_id, offset, view, bind, before)


def send(session_id, text, **kw):
    return Attacher(**kw).send(session_id, text)


def open_terminal(model, name, cwd=None, deliberate=False, **kw):
    return Attacher(**kw).open_terminal(model, name, cwd=cwd, deliberate=deliberate)
