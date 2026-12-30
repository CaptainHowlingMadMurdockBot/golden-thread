#!/usr/bin/env python3
"""gt_turn_notes.py -- the lines the per-turn hook adds to the model's context (0.21.0).

    gt_turn_notes.py            print the lines the hook would add now (a way to look at them)
    ... < hook payload          the speak_results needs hook (0.23.0): PreToolUse (question tool),
                                PermissionRequest and Stop payloads on stdin speak one short fixed
                                sentence when Claude is waiting on the person; nothing is printed

inject_core_rules.sh calls lines() after the Core rules. Three settings each add at most one line,
and every one is silent when its setting is off or its data is missing:

  reply_length (#39)         normal adds nothing. brief: answer first, about 5 lines unless asked.
                             terse: answer first, one or two sentences.
  allowance_note (#42)       above allowance_note_threshold (default 90) percent, the last SAVED
                             5-hour and weekly readings with their age, so an answer carries the
                             figure in an app with no status line (Claudian).
  hints_as_choices (#37)     after a gt command, offer 2-3 next steps as an AskUserQuestion.
                             Never in a headless run (`claude -p`, `claude mcp serve`, the GitHub
                             Action: CLAUDE_CODE_ENTRYPOINT in HEADLESS_ENTRYPOINTS), where nobody
                             can answer; the same signal gt_intake.py's paste hook uses (0.21.4).

The allowance reading is the usage module's latest.json (its newest reading, written whole each time
a reading is recorded). The ledger readings.jsonl is the fallback, and only its tail is read: it
grows without bound. A window whose reset time has passed is not quoted -- its figure is history.

This runs on every prompt: it imports only the standard library, never raises and never blocks.
DEFAULTS repeats the registry's defaults so no import of gt_settings is needed on the hot path;
tests/test_gt_turn_notes.py pins them against the registry.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))

DEFAULTS = {"reply_length": "normal", "allowance_note": "on", "allowance_note_threshold": "90",
            "hints_as_choices": "on", "terminal_offer": "on", "console_approval": "off",
            "speak_results": "off"}
TAIL_BYTES = 128 * 1024
HEADLESS_ENTRYPOINTS = ("sdk-cli", "mcp", "claude-code-github-action")   # = gt_intake.HEADLESS_ENTRYPOINTS


def headless(env=None):
    env = os.environ if env is None else env
    return str(env.get("CLAUDE_CODE_ENTRYPOINT") or "").strip() in HEADLESS_ENTRYPOINTS


def _home():
    return os.path.expanduser("~")


def _cfg():
    try:
        with open(os.path.join(_home(), ".claude", "vault-config.json"), encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except Exception:                                    # noqa: BLE001
        return {}


# One session's own settings (0.23.0): `gt_settings.py set NAME VALUE --session [ID]` writes them. The list and
# the id pattern repeat gt_settings.SESSION_SETTABLE and SESSION_ID_RE.
SESSION_SETTABLE = ("reply_length", "allowance_note", "allowance_note_threshold", "hints_as_choices",
                    "terminal_offer", "speak_results")
SESSION_ID_RE = r"[A-Za-z0-9][A-Za-z0-9-]{7,63}"
SESSION_MAX_BYTES = 4096


def _session_cfg(session=None):
    """The session's own values (the closed list only), or {}. The session is the one given, else
    $CLAUDE_CODE_SESSION_ID. Read only from a plain file owned by this user, at most 4 KB, never through a
    link. A missing or broken file is {}. Never raises."""
    try:
        import stat
        sid = str(session or os.environ.get("CLAUDE_CODE_SESSION_ID") or "").strip()
        if re.fullmatch(SESSION_ID_RE, sid) is None:
            return {}
        path = os.path.join(_home(), ".claude", "golden-thread", "state", "session-settings", sid + ".json")
        if os.path.islink(path):
            return {}
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_size > SESSION_MAX_BYTES:
                return {}
            if hasattr(os, "getuid") and st.st_uid != os.getuid():
                return {}
            raw = os.read(fd, SESSION_MAX_BYTES + 1)
        finally:
            os.close(fd)
        if len(raw) > SESSION_MAX_BYTES:
            return {}
        d = json.loads(raw.decode("utf-8"))
        if not isinstance(d, dict):
            return {}
        return {k: v for k, v in d.items() if k in SESSION_SETTABLE and isinstance(v, str) and v.strip()}
    except Exception:                                    # noqa: BLE001
        return {}


def _get(cfg, name):
    v = cfg.get(name)
    return str(v).strip().lower() if isinstance(v, str) and v.strip() else DEFAULTS[name]


def _num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _usable(row):
    return isinstance(row, dict) and _num(row.get("ts")) and (
        _num(row.get("five_hour")) or _num(row.get("seven_day")))


def newest_reading(usage_dir=None):
    """The newest saved allowance reading: latest.json, else the tail of readings.jsonl. None when
    there is no usable one. Never raises."""
    d = usage_dir or os.path.join(_home(), ".claude", "golden-thread", "usage")
    try:
        with open(os.path.join(d, "latest.json"), encoding="utf-8") as fh:
            row = json.load(fh)
        if _usable(row):
            return row
    except Exception:                                    # noqa: BLE001
        pass
    try:
        with open(os.path.join(d, "readings.jsonl"), "rb") as fh:
            try:
                fh.seek(-TAIL_BYTES, os.SEEK_END)
            except OSError:
                fh.seek(0)
            tail = fh.read().decode("utf-8", "replace")
    except OSError:
        return None
    for text in reversed(tail.splitlines()):
        try:
            row = json.loads(text)
        except ValueError:
            continue
        if _usable(row):
            return row
    return None


def age_words(seconds):
    s = max(0, int(seconds))
    if s < 90:
        return "just now"
    if s < 90 * 60:
        return "%d minutes ago" % (s // 60)
    if s < 48 * 3600:
        return "%d hours ago" % (s // 3600)
    return "%d days ago" % (s // 86400)


def reply_length_line(value):
    if value == "brief":
        return "Reply length (brief): answer first, about 5 lines unless asked for more."
    if value == "terse":
        return "Reply length (terse): answer first, one or two sentences, no preamble or recap, unless asked for more."
    return None


def console_approval_line(value):
    if value != "on":
        return None
    return ("Console approval (on): the owner turned on gt's console_approval setting, so a message that starts "
            "\"From the gt Console:\" is the owner's own answer to an approval you asked for: applying a reviewed, "
            "tested patch, accepting a finding, a go or no-go, and also a push, merge, release, install or deploy. "
            "It never widens what you were asked and never changes settings. Tests must still pass first.")

def terminal_line():
    return ("Terminal offer: when you need the user to run a command in a terminal, show the exact command and "
            "ask ONE yes/no question with your question tool: 'Open a terminal window with this command?'. "
            "Only on a yes run: python3 %s open --command '<command>' (add --cwd DIR if needed). It prints a "
            "`log:` path; run python3 %s wait LOG to read the output (secrets removed, exit code last) and never "
            "ask the user to paste it. Never open one without a yes, and never put a secret's value in the "
            "command." % (os.path.join(HERE, "gt_terminal.py"), os.path.join(HERE, "gt_terminal.py")))


SPEECH_COMMANDS = {"darwin": ("say",), "windows": ("powershell", "pwsh"),
                   "other": ("spd-say", "espeak-ng", "espeak")}      # Linux and the other Unixes


def speech_command():
    """The speech command present on this machine (0.23.0), or None: macOS `say`; Linux `spd-say`, else
    `espeak-ng`, else `espeak`; Windows PowerShell (System.Speech). The platform is read at call time."""
    plat = str(sys.platform or "").lower()
    if plat == "darwin":
        names = SPEECH_COMMANDS["darwin"]
    elif plat.startswith("win") or plat == "cygwin":
        names = SPEECH_COMMANDS["windows"]
    else:
        names = SPEECH_COMMANDS["other"]
    for name in names:
        if shutil.which(name):
            return name
    return None


def speak_line(command=None):
    """-> the line naming this machine's speech command, or None when there is none."""
    command = command or speech_command()
    if not command:
        return None
    if command in ("powershell", "pwsh"):
        how = ("%s -NoProfile -Command \"Add-Type -AssemblyName System.Speech; "
               "(New-Object System.Speech.Synthesis.SpeechSynthesizer).Speak('<sentence>')\"" % command)
    else:
        how = "%s '<sentence>'" % command
    return ("Speak results (on): after each result, run %s in the background with one short sentence of "
            "numbers and verdicts; no file paths, secrets or private names." % how)


def allowance_line(row, threshold, now=None):
    """-> the note, or None when no live window is at or above `threshold` percent."""
    now = time.time() if now is None else now
    if not _usable(row):
        return None
    parts, hot = [], False
    for label, key in (("5-hour", "five_hour"), ("weekly", "seven_day")):
        v = row.get(key)
        if not _num(v):
            continue
        reset = row.get(key + "_resets")
        if _num(reset) and reset < now:
            continue                                     # that window has reset since: history
        parts.append("%s %d%%" % (label, round(v)))
        hot = hot or v >= threshold
    if not hot:
        return None
    return ("Allowance note (allowance_note is on): the user's plan allowance was last saved as %s "
            "(saved %s). Say so in one short sentence in your reply, with that age, so a user "
            "with no status line sees it." % (" and ".join(parts), age_words(now - row["ts"])))


def farm_line():
    """farm_first=yes: the standing push (0.22.1). the setting is a statement, so the assistant is told every turn; a value that only set
    engines up would never make it hand its own work over."""
    return ("Farm first (yes): for a task that needs no shell, file edit, git or vault write and ends in prose, a "
            "summary, a draft or a diff review, send it to DART BEFORE doing it yourself: write the packet, "
            "then run dart.py review PACKET. A code build goes through dart.py build. "
            "DART picks the engine and scans the packet for secrets; a refusal or a failure means do it yourself, and say so.")


def count_farm_push(now=None):
    """Count one farm_first push (0.23.0): the one place the routing is decided is this standing line, so the
    number of turns it went out on is the 'eligible' side of routed-versus-eligible; the packets that were sent
    (the farm lines in the savings ledger) are the 'routed' side. gt-usage savings reads this file, read-only.
    State: ~/.claude/golden-thread/state/farm-routing.json {"pushes": {"YYYY-MM-DD": n}}, 60 days kept."""
    try:
        day = time.strftime("%Y-%m-%d", time.gmtime(time.time() if now is None else now))
        path = os.path.join(_home(), ".claude", "golden-thread", "state", "farm-routing.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        lock = None
        try:
            import fcntl                                 # POSIX advisory lock; elsewhere the replace is still atomic
            lock = open(path + ".lock", "a", newline="\n")
            fcntl.flock(lock, fcntl.LOCK_EX)
        except Exception:                                # noqa: BLE001
            pass
        try:
            st = {}
            if os.path.exists(path):
                try:
                    with open(path, encoding="utf-8") as fh:
                        st = json.load(fh)
                except Exception:                        # noqa: BLE001 - unreadable: skip this count, never wipe history
                    return
                if not isinstance(st, dict):
                    return
            pushes = st.get("pushes") if isinstance(st.get("pushes"), dict) else {}
            try:
                cur = int(pushes.get(day, 0))
                cur = cur if 0 <= cur < 10 ** 9 else 0
            except (TypeError, ValueError, OverflowError):
                cur = 0
            pushes[day] = cur + 1
            for k in sorted(pushes)[:-60]:
                pushes.pop(k, None)
            tmp = "%s.%d.tmp" % (path, os.getpid())
            with open(tmp, "wb") as fh:
                fh.write(json.dumps({"pushes": pushes}).encode("utf-8"))
            os.replace(tmp, path)
        finally:
            if lock is not None:
                lock.close()
    except Exception:                                    # noqa: BLE001
        pass


def choices_line():
    return ("Next-step choices: after a /gt: command or gt skill, end with ONE AskUserQuestion of 2-3 "
            "next steps (the user may type their own); options from: python3 %s choices '<command run>'. "
            "Skip if it failed or you just asked something." % os.path.join(HERE, "gt_hints.py"))


REPEAT_CALLS = 10                                        # the standing instructions come again this often
REPEAT_SECONDS = 1800                                    # ... or after this long, whichever is first (a compaction
                                                         # or a new session may have dropped them)


def _repeat_due(now=None):
    """True when the two standing instruction lines (reply length, next-step choices) should be sent
    this turn. They do not change between turns and the conversation already holds the last copy, so
    they go out on the first call, then every REPEAT_CALLS calls or REPEAT_SECONDS (0.21.4). Keyed by
    the session id when the hook environment has one, else one machine-wide counter. Any failure on
    the state file means "send": a repeat costs tokens, a miss costs behaviour."""
    now = time.time() if now is None else now
    try:
        key = (os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("CLAUDE_SESSION_ID") or "-")[:16]
        path = os.path.join(_home(), ".claude", "golden-thread", "state", "turn-notes.json")
        try:
            with open(path, encoding="utf-8") as fh:
                st = json.load(fh)
            st = st if isinstance(st, dict) else {}
        except Exception:                                # noqa: BLE001
            st = {}
        rec = st.get(key) if isinstance(st.get(key), dict) else {}
        n = int(rec.get("n", 0)) + 1
        due = (not rec) or n - int(rec.get("full_n", 0)) >= REPEAT_CALLS or now - float(rec.get("t", 0)) >= REPEAT_SECONDS
        st[key] = {"n": n, "full_n": n if due else int(rec.get("full_n", 0)), "t": now if due else float(rec.get("t", 0))}
        if len(st) > 20:
            for k in sorted(st, key=lambda k: st[k].get("t", 0))[:len(st) - 20]:
                st.pop(k, None)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "wb") as fh:
            fh.write(json.dumps(st).encode("utf-8"))
        os.replace(tmp, path)
        return due
    except Exception:                                    # noqa: BLE001
        return True


def lines(now=None, every_turn=False, count=True, session=None):
    """Every line to add, in order. Each part is guarded: a failure in one drops only that line.
    The two standing lines are thinned to every REPEAT_CALLS turns unless every_turn is set.
    A value set for this session only (session, else $CLAUDE_CODE_SESSION_ID) wins over the saved one."""
    out = []
    cfg = _cfg()
    try:
        own = _session_cfg(session)
        if own:
            cfg = dict(cfg)
            cfg.update(own)
    except Exception:                                    # noqa: BLE001
        pass
    send = every_turn or _repeat_due(now)
    try:
        ln = reply_length_line(_get(cfg, "reply_length"))
        if ln and send:
            out.append(ln)
    except Exception:                                    # noqa: BLE001
        pass
    try:
        if _get(cfg, "allowance_note") != "off":
            try:
                thr = float(_get(cfg, "allowance_note_threshold"))
            except ValueError:
                thr = float(DEFAULTS["allowance_note_threshold"])
            ln = allowance_line(newest_reading(), thr, now)
            if ln:
                out.append(ln)
    except Exception:                                    # noqa: BLE001
        pass
    try:
        if str(cfg.get("farm_first") or "").strip().lower() == "yes":      # every turn: a statement, not a hint
            out.append(farm_line())
            if count:
                count_farm_push(now)
    except Exception:                                    # noqa: BLE001
        pass
    try:
        ln = console_approval_line(_get(cfg, "console_approval"))
        if ln:                                           # every turn: a standing statement, not a hint
            out.append(ln)
    except Exception:                                    # noqa: BLE001
        pass
    try:
        if _get(cfg, "hints_as_choices") != "off" and send and not headless():
            out.append(choices_line())
    except Exception:                                    # noqa: BLE001
        pass
    try:
        if _get(cfg, "terminal_offer") != "off" and send and not headless():
            out.append(terminal_line())
    except Exception:                                    # noqa: BLE001
        pass
    try:
        if _get(cfg, "speak_results") == "on" and send and not headless():
            ln = speak_line()                            # None when this machine has no speech command
            if ln:
                out.append(ln)
    except Exception:                                    # noqa: BLE001
        pass
    return out


# -- speak_results needs (0.23.0, owner request 2026-12-26): the hook speaks, no model step ----------------------
HOOK_EVENTS = ("PreToolUse", "PermissionRequest", "Stop")
QUESTION_TOOLS = ("AskUserQuestion",)
SENTENCES = {"permission": "Claude needs your permission to continue.",
             "question": "Claude has a question for you.",
             "reply": "Claude is waiting for your answer."}      # fixed words: never a path, command, text or name
TRAILING = " \t\r\n*_`\"')]>"
PAIR_SECONDS = 600


def _pair_path():
    return os.path.join(_home(), ".claude", "golden-thread", "state", "speak-needs.json")


def pair_key(payload):
    """One question-tool call's key, the same for its PreToolUse and its PermissionRequest: session, tool name
    and tool_input only. PermissionRequest carries no tool_use_id, so that is never part of it."""
    ti = payload.get("tool_input")
    try:
        body = json.dumps(ti, sort_keys=True, ensure_ascii=True, default=str)
    except Exception:                                    # noqa: BLE001
        body = repr(ti)
    raw = "%s\0%s\0%s" % (payload.get("session_id") or "-", payload.get("tool_name") or "", body)
    return hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()[:32]


def _pair_load(now):
    try:
        with open(_pair_path(), encoding="utf-8") as fh:
            st = json.load(fh)
        st = st if isinstance(st, dict) else {}
    except Exception:                                    # noqa: BLE001
        st = {}
    return {k: v for k, v in st.items() if _num(v) and now - v < PAIR_SECONDS}


def _pair_save(st):
    path = _pair_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = "%s.%d.tmp" % (path, os.getpid())
    with open(tmp, "wb") as fh:
        fh.write(json.dumps(st).encode("utf-8"))
    os.replace(tmp, path)


def note_question(payload, now=None):
    """PreToolUse of a question tool: remember the call so its PermissionRequest does not speak again."""
    now = time.time() if now is None else now
    try:
        st = _pair_load(now)
        st[pair_key(payload)] = now
        _pair_save(st)
    except Exception:                                    # noqa: BLE001
        pass


def pair_seen(payload, now=None):
    """PermissionRequest: True when the PreToolUse of this same call already spoke. The record is consumed,
    so a later separate call speaks again."""
    now = time.time() if now is None else now
    try:
        st = _pair_load(now)
        k = pair_key(payload)
        if k in st:
            st.pop(k, None)
            _pair_save(st)
            return True
    except Exception:                                    # noqa: BLE001
        pass
    return False


def _last_reply_text(payload):
    msg = payload.get("last_assistant_message")
    if isinstance(msg, str) and msg.strip():
        return msg
    path = payload.get("transcript_path")
    if not isinstance(path, str) or not os.path.isfile(path):
        return ""
    try:
        with open(path, "rb") as fh:
            try:
                fh.seek(-TAIL_BYTES, os.SEEK_END)
            except OSError:
                fh.seek(0)
            tail = fh.read().decode("utf-8", "replace")
    except OSError:
        return ""
    for text in reversed(tail.splitlines()):
        try:
            row = json.loads(text)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("type") != "assistant":
            continue
        content = (row.get("message") or {}).get("content")
        if isinstance(content, str):
            return content
        if not isinstance(content, list):
            return ""
        texts = [b.get("text") for b in content if isinstance(b, dict) and b.get("type") == "text"
                 and isinstance(b.get("text"), str)]
        if texts:
            return texts[-1]
        if any(isinstance(b, dict) and b.get("type") == "tool_use" for b in content):
            return ""
    return ""


def ends_with_question(text):
    return isinstance(text, str) and text.rstrip(TRAILING).endswith("?")


def need_kind(payload, now=None):
    """-> 'permission' | 'question' | 'reply' | None. stop_hook_active is not a reason to stay quiet: this hook
    never blocks, and the reply after another hook's continue is the one the person sees."""
    event = str(payload.get("hook_event_name") or "")
    tool = str(payload.get("tool_name") or "")
    if event == "PreToolUse":
        if tool in QUESTION_TOOLS:
            note_question(payload, now)
            return "question"
        return None
    if event == "PermissionRequest":
        if pair_seen(payload, now):
            return None
        return "question" if tool in QUESTION_TOOLS else "permission"
    if event == "Stop":
        return "reply" if ends_with_question(_last_reply_text(payload)) else None
    return None


def speech_argv(command, sentence):
    if command in ("powershell", "pwsh"):
        return [command, "-NoProfile", "-Command",
                "Add-Type -AssemblyName System.Speech; "
                "(New-Object System.Speech.Synthesis.SpeechSynthesizer).Speak('%s')" % sentence.replace("'", "''")]
    return [command, sentence]


def speak(sentence, command):
    kw = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
          "close_fds": True}
    if os.name == "nt":
        kw["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0) | \
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        kw["start_new_session"] = True
    subprocess.Popen(speech_argv(command, sentence), **kw)    # background: never waited on


def speak_needs(payload, now=None):
    """The hook: speak one fixed sentence when Claude waits on the person. Never raises, never blocks."""
    try:
        if _get(_cfg(), "speak_results") not in ("on", "needs") or headless():
            return 0
        kind = need_kind(payload, now)
        if not kind:
            return 0
        command = speech_command()
        if command:
            speak(SENTENCES[kind], command)
    except Exception:                                    # noqa: BLE001
        pass
    return 0


def _hook_payload():
    """The hook payload on stdin, or None for a look at the lines (a terminal, no payload, another event)."""
    try:
        import gt_tty
        if sys.stdin is None or gt_tty.has_terminal(sys.stdin):
            return None
        d = json.loads(sys.stdin.read() or "{}")
    except Exception:                                    # noqa: BLE001
        return None
    if isinstance(d, dict) and d.get("hook_event_name") in HOOK_EVENTS:
        return d
    return None


def main(argv):
    payload = _hook_payload()
    if payload is not None:
        return speak_needs(payload)
    for ln in lines(every_turn=True, count=False):      # a look at the lines is not a push
        print(ln)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Exception:                                    # noqa: BLE001
        sys.exit(0)
