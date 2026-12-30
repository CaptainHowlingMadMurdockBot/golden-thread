#!/usr/bin/env python3
"""gt_active_recorder.py -- the Active View's agent recorder: one hook, six events, a line per event (0.23.0, phase A).

Claude Code tells gt about an agent spawn only through hooks, and no single event carries every field
(measured on Claude Code 2.1.330, 2026-11-22, with a throwaway capture harness):

  PreToolUse  (Agent|Task)  session_id, tool_use_id, tool_input {description, prompt, subagent_type,
                            run_in_background, model?, effort?}  -- NO agent id. A sibling PreToolUse hook (the
                            model guard, gt_agent_model.py) runs in parallel and this hook sees the ORIGINAL input.
  PostToolUse (Agent|Task)  tool_use_id AND tool_response.agentId, status ("completed" for a foreground agent:
                            the exact end; "async_launched" for a background one), resolvedModel; tool_input here
                            carries the model the guard's updatedInput set.
  PostToolUseFailure        tool_use_id: the spawn failed.
  SubagentStart             agent_id, agent_type -- recorded so every in-process agent leaves a line however it
                            was started. INFORMATION ONLY: a reader never matches it to a PreToolUse line.
  SubagentStop              agent_id, agent_type -- NO tool_use_id, NO description.
  SessionEnd                session_id.

So: a start is recorded on PreToolUse; PostToolUse links tool_use_id -> agent id (and ends a foreground agent);
SubagentStop closes ONLY the start linked to that exact agent id. Nothing is ever matched by order: an end with no
link is counted "unmatched" by the reader, and a start with no end goes stale after 90 minutes.

What a line holds: the event, times, session id, tool use id, agent id, subagent_type, model and effort (named,
per the guard, final), the KIND word when the prompt's first line is `KIND: <word>` (the word only), and a short
description (80 characters, after a credential-shape scan and the display normaliser); the agent type goes through the
same scan. NEVER the prompt body,
never the agent's reply.

Where: ~/.claude/golden-thread/active/agents-YYYY-MM-DD.jsonl (UTC day), machine-local, folder 0700, files 0600,
appended with O_APPEND|O_NOFOLLOW; one file per day, kept KEEP_DAYS days (pruned when a new day's file is made;
no rename rotation). Each line is at most LINE_MAX bytes.

FAIL-OPEN, ALWAYS: this is a PreToolUse hook, and a PreToolUse hook that exits 2 blocks the tool. There is no
argparse (a usage error exits 2); every path is inside try/except BaseException; the process ends with os._exit(0);
it never writes to stdout (a stray JSON decision there could meet the model guard's allow/updatedInput); a 2-second
watchdog ends it with exit 0. Its hooks.json entry has no onFailure.
"""
import datetime
import json
import os
import re
import sys
import time
import unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))

ACTIVE_DIRNAME = "active"
FILE_PREFIX = "agents-"
FILE_SUFFIX = ".jsonl"
DAY_RE = re.compile(r"^agents-(\d{4}-\d{2}-\d{2})\.jsonl$")
KEEP_DAYS = 7
LINE_MAX = 2048
STDIN_MAX = 4 * 1024 * 1024          # a hook payload larger than this is not read at all
BUDGET_S = 2.0
DESC_MAX = 80
SID_RE = re.compile(r"^[A-Za-z0-9-]{1,64}$")
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
KIND_RE = re.compile(r"^KIND:\s*([a-z][a-z0-9-]{0,39})\s*$")
EVENTS = ("PreToolUse", "PostToolUse", "PostToolUseFailure", "SubagentStart", "SubagentStop", "SessionEnd")
AGENT_TOOLS = ("Agent", "Task")


# --- the one display normaliser (the reader applies it to every text it serves) -----------------------------------
def show(value, cap=200):
    """Any value -> a one-line string safe to show: Unicode Cf (zero-width, bidi overrides) dropped, other control
    characters escaped (\\n, \\x1b, ...), NFC, then capped with an ellipsis. Never raises."""
    try:
        if value is None:
            return ""
        s = value if isinstance(value, str) else str(value)
        if len(s) > cap * 4 + 64:
            s = s[:cap * 4 + 64]
        s = unicodedata.normalize("NFC", s)
        out = []
        for ch in s:
            cat = unicodedata.category(ch)
            if cat == "Cf":
                continue
            if cat in ("Cc", "Zl", "Zp"):
                out.append({"\n": "\\n", "\r": "\\r", "\t": " "}.get(ch, "\\x%02x" % ord(ch) if ord(ch) < 256
                                                                    else "\\u%04x" % ord(ch)))
                continue
            if cat == "Cs" or cat == "Co" or cat == "Cn":
                out.append("�")
                continue
            out.append(ch)
        s = "".join(out)
        if len(s) > cap:
            s = s[:max(0, cap - 1)] + "…"
        return s
    except Exception:                                       # noqa: BLE001 -- a display helper never raises
        return ""


def active_dir(home=None):
    return os.path.join(home or os.path.expanduser("~"), ".claude", "golden-thread", ACTIVE_DIRNAME)


def day_name(t=None):
    d = datetime.datetime.fromtimestamp(time.time() if t is None else t, tz=datetime.timezone.utc)
    return "%s%s%s" % (FILE_PREFIX, d.strftime("%Y-%m-%d"), FILE_SUFFIX)


def _ident(v, rx=ID_RE):
    return v if isinstance(v, str) and rx.match(v) else None


def _secret_free(text):
    """-> text, or "[withheld: looked like a credential]" when the shared credential scan finds a shape. A scan that
    cannot run withholds too (fail closed for the TEXT; the hook itself still fails open)."""
    try:
        sys.path.insert(0, HERE) if HERE not in sys.path else None
        import gt_secret_shapes                             # noqa: E402
        return "[withheld: looked like a credential]" if gt_secret_shapes.secret_findings(text) else text
    except Exception:                                       # noqa: BLE001
        return "[withheld: the credential scan could not run]" if text else text


def _model_word(v):
    return show(v, 64) if isinstance(v, str) and v else None


def guard_view(tool_input):
    """M3: what gt's model guard does to this spawn, from the SAME functions the guard uses (gt_agent_model.decide
    and, under explicit_model_policy downgrade, downgrade). -> (model or None, effort or None, note code).
    note: "named" (the spawn names its model), "guard" (the guard sets it), "guard-downgrade", "session" (nothing
    sets it: the session's model), "unknown" (the guard could not be asked)."""
    try:
        if tool_input.get("model"):
            m, e = tool_input.get("model"), tool_input.get("effort")
            note = "named"
            try:
                sys.path.insert(0, HERE) if HERE not in sys.path else None
                import gt_agent_model as G                  # noqa: E402
                if G._setting("explicit_model_policy", "leave") == "downgrade":
                    out = G.downgrade(tool_input)
                    new = ((out or {}).get("hookSpecificOutput") or {}).get("updatedInput") or {}
                    if new.get("model") and new.get("model") != m:
                        return new.get("model"), e, "guard-downgrade"
            except Exception:                               # noqa: BLE001
                pass
            return m, e, note
        sys.path.insert(0, HERE) if HERE not in sys.path else None
        import gt_agent_model as G                          # noqa: E402
        out = G.decide(tool_input, G._setting(G.SETTING, "task"))
        new = ((out or {}).get("hookSpecificOutput") or {}).get("updatedInput") or {}
        if new.get("model"):
            return new.get("model"), new.get("effort"), "guard"
        return None, tool_input.get("effort"), "session"
    except Exception:                                       # noqa: BLE001
        return None, None, "unknown"


def _kind_of(prompt):
    if not isinstance(prompt, str):
        return None
    first = prompt[:200].split("\n", 1)[0]
    m = KIND_RE.match(first)
    return m.group(1) if m else None


def line_for(payload, now=None):
    """A hook payload (dict) -> the record to append (dict) or None. Pure apart from guard_view and the secret scan."""
    if not isinstance(payload, dict):
        return None
    ev = payload.get("hook_event_name")
    if ev not in EVENTS:
        return None
    sid = _ident(payload.get("session_id"), SID_RE)
    if not sid:
        return None
    rec = {"v": 1, "at": round(time.time() if now is None else now, 3), "ev": ev, "sid": sid}
    if ev in ("PreToolUse", "PostToolUse", "PostToolUseFailure"):
        if payload.get("tool_name") not in AGENT_TOOLS:
            return None
        tuid = _ident(payload.get("tool_use_id"))
        if not tuid:
            return None
        rec["tuid"] = tuid
        ti = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
        if ev == "PreToolUse":
            rec["type"] = _secret_free(show(ti.get("subagent_type") or "general-purpose", 64))
            desc = show(ti.get("description"), DESC_MAX)
            rec["desc"] = _secret_free(desc)
            rec["bg"] = ti.get("run_in_background") is True
            rec["model_named"] = _model_word(ti.get("model"))
            rec["effort_named"] = _model_word(ti.get("effort"))
            gm, ge, note = guard_view(ti)
            rec["model_guard"], rec["effort_guard"], rec["model_note"] = _model_word(gm), _model_word(ge), note
            k = _kind_of(ti.get("prompt"))
            if k:
                rec["kind"] = k
        elif ev == "PostToolUse":
            tr = payload.get("tool_response") if isinstance(payload.get("tool_response"), dict) else {}
            aid = _ident(tr.get("agentId"))
            if aid:
                rec["aid"] = aid
            st = tr.get("status")
            rec["status"] = st if isinstance(st, str) and re.match(r"^[a-z_]{1,32}$", st) else "unknown"
            rec["model_final"] = _model_word(ti.get("model"))
            rec["effort_final"] = _model_word(ti.get("effort"))
            rec["resolved"] = _model_word(tr.get("resolvedModel"))
    elif ev in ("SubagentStart", "SubagentStop"):
        aid = _ident(payload.get("agent_id"))
        if not aid:
            return None
        rec["aid"] = aid
        rec["type"] = _secret_free(show(payload.get("agent_type"), 64))
    return rec


def _encode(rec):
    raw = json.dumps(rec, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    if len(raw) + 1 > LINE_MAX:                             # never: every field is capped; drop the text if it is
        rec = dict(rec, desc="[cut]")
        raw = json.dumps(rec, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
        if len(raw) + 1 > LINE_MAX:
            return None
    return (raw + "\n").encode("ascii")


def _safe_dir(path):
    """Create the Active View folder 0700 if missing; -> True only for a real directory owned by this user."""
    try:
        os.makedirs(path, mode=0o700, exist_ok=True)
        st = os.lstat(path)
        import stat as S
        if not S.S_ISDIR(st.st_mode):
            return False
        if hasattr(os, "getuid") and st.st_uid != os.getuid():
            return False
        return True
    except OSError:
        return False


def prune(folder, now=None, keep=KEEP_DAYS):
    """Remove day files older than `keep` days (by the date in the name, never by mtime). Symlinks are left alone."""
    today = datetime.datetime.fromtimestamp(time.time() if now is None else now, tz=datetime.timezone.utc).date()
    try:
        names = os.listdir(folder)
    except OSError:
        return
    for n in names[:1000]:
        m = DAY_RE.match(n)
        if not m:
            continue
        try:
            d = datetime.date.fromisoformat(m.group(1))
        except ValueError:
            continue
        if (today - d).days >= keep:
            p = os.path.join(folder, n)
            try:
                if not os.path.islink(p):
                    os.unlink(p)
            except OSError:
                pass


def append(rec, home=None, now=None):
    data = _encode(rec)
    if data is None:
        return False
    folder = active_dir(home)
    if not _safe_dir(folder):
        return False
    path = os.path.join(folder, day_name(now))
    flags = os.O_WRONLY | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0) \
        | getattr(os, "O_BINARY", 0)
    created = False
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        try:
            fd = os.open(path, flags | os.O_CREAT | os.O_EXCL, 0o600)
            created = True
        except FileExistsError:
            fd = os.open(path, flags)
    try:
        import stat as S
        st = os.fstat(fd)
        if not S.S_ISREG(st.st_mode) or (hasattr(os, "getuid") and st.st_uid != os.getuid()):
            return False
        os.write(fd, data)
    finally:
        os.close(fd)
    if created:
        prune(folder, now)
    return True


def run(argv, stdin_bytes, home=None, now=None):
    """The whole hook, minus the process exit: never raises, never prints. argv is ignored (no usage errors)."""
    try:
        if not stdin_bytes or len(stdin_bytes) > STDIN_MAX:
            return False
        payload = json.loads(stdin_bytes.decode("utf-8", errors="replace"))
        rec = line_for(payload, now)
        if rec is None:
            return False
        return append(rec, home, now)
    except BaseException:                                   # noqa: BLE001 -- fail open, always
        return False


def _main():
    try:
        import threading
        t = threading.Timer(BUDGET_S, lambda: os._exit(0))
        t.daemon = True
        t.start()
    except BaseException:                                   # noqa: BLE001
        pass
    try:
        devnull = open(os.devnull, "w", newline="\n")
        sys.stdout = devnull                                # nothing this process does may reach stdout
        sys.stderr = devnull
    except BaseException:                                   # noqa: BLE001
        pass
    try:
        data = sys.stdin.buffer.read(STDIN_MAX + 1)
        run(sys.argv[1:], data)
    except BaseException:                                   # noqa: BLE001
        pass


if __name__ == "__main__":
    try:
        _main()
    except BaseException:                                   # noqa: BLE001
        pass
    os._exit(0)
