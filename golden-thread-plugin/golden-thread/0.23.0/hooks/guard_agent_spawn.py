#!/usr/bin/env python3
"""guard_agent_spawn.py -- PreToolUse on Agent|Task|Workflow (0.23.0, design-workers E2).

Reads the setting `agent_spawn` from ~/.claude/vault-config.json on every call:

  agents    allow, print nothing, record nothing
  observe   allow, and append one line {time, tool, type, verdict} to the day file; the
            verdict is "would_refuse" for a start that `sessions` would refuse  (default)
  sessions  refuse, with the door command to use instead
            (python3 .../scripts/gt_spawn.py start --kind KIND --brief-file FILE), unless the
            agent type is in templates/agent-spawn/exceptions.json. Refused whatever the list
            says: `fork`, a start with no type, a start made from inside an agent, and the
            Workflow tool. Each refusal and each pass is recorded.

The day file: ~/.claude/golden-thread/state/agent-spawn/<YYYY-MM-DD>.jsonl (folder 0700, file
0600, never written through a link). A line holds the time, the tool, the type, the verdict
and the session id: never the prompt.

IT FAILS OPEN. An unreadable setting, a value that is not one of the three, a missing or
broken exceptions list, bad input on stdin, or any exception: the start is allowed and one
line on stderr says why. The hook prints one JSON object (a refusal) or nothing.

It is separate from the DART guard (agent_spawn_guard.py) and from gt_agent_model.py, and
changes neither. Standard library only.
"""
import fnmatch
import hashlib
import json
import os
import secrets
import stat
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
RELEASE = os.path.dirname(HERE)
EXCEPTIONS_REL = os.path.join("templates", "agent-spawn", "exceptions.json")
DOOR = os.path.join(RELEASE, "scripts", "gt_spawn.py")

SETTING = "agent_spawn"
DEFAULT = "observe"
VALUES = ("agents", "observe", "sessions")
TOOLS = ("Agent", "Task", "Workflow")
MAX_BYTES = 256 * 1024
MAX_DEPTH = 6
MAX_TEXT = 120


def _one_line(value, limit=300):
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[:limit - 3] + "..."


def _note(message):
    """One line on stderr; never raises."""
    try:
        sys.stderr.write("guard_agent_spawn: %s\n" % _one_line(message))
    except Exception:  # noqa: BLE001
        pass


def read_setting(home):
    """-> (mode, None), or (None, why) when the setting cannot be read (fail open)."""
    path = os.path.join(home, ".claude", "vault-config.json")
    try:
        mode = os.stat(path).st_mode
        if not stat.S_ISREG(mode):
            return None, "the settings path is not a regular file: %s" % path
        if os.path.getsize(path) > 4 * 1024 * 1024:
            return None, "the settings file is too large: %s" % path
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return DEFAULT, None
    except (OSError, ValueError, RecursionError) as error:
        return None, "the settings file cannot be read (%s): %s" % (type(error).__name__, path)
    if not isinstance(data, dict):
        return None, "the settings file is not a JSON object: %s" % path
    value = data.get(SETTING)
    if value is None:
        return DEFAULT, None
    if isinstance(value, str) and value.strip().lower() in VALUES:
        return value.strip().lower(), None
    return None, "the %s setting is not one of %s" % (SETTING, ", ".join(VALUES))


def _exception_paths():
    paths = [os.path.join(RELEASE, EXCEPTIONS_REL)]
    plugin = os.environ.get("CLAUDE_PLUGIN_ROOT")
    if plugin:
        other = os.path.join(plugin, EXCEPTIONS_REL)
        if other not in paths:
            paths.append(other)
    return paths


def _collect(data, names):
    """Add usable type names from the top-level exceptions list to `names`."""
    if not isinstance(data, list):
        return False
    for item in data:
        name = None
        if isinstance(item, str):
            name = item
        elif isinstance(item, dict):
            name = item.get("type") or item.get("name")
        if isinstance(name, str) and name.strip():
            names.append(name.strip())
    return bool(names)


def read_exceptions():
    """-> (list of type names or patterns, None), or (None, why): a missing file, a file
    that cannot be read, or one that holds no list is NOT an empty list -- the caller fails
    open on it."""
    paths = _exception_paths()
    path = None
    for candidate in paths:
        try:
            if stat.S_ISREG(os.stat(candidate).st_mode):
                path = candidate
                break
        except OSError:
            continue
    if path is None:
        return None, "no regular exceptions list at %s" % paths[0]
    try:
        if os.path.getsize(path) > MAX_BYTES:
            return None, "the exceptions list is too large: %s" % path
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError, RecursionError) as error:
        return None, "the exceptions list cannot be read (%s): %s" % (type(error).__name__, path)
    if isinstance(data, dict):
        data = data.get("exceptions")
    names = []
    if not _collect(data, names):
        return None, "the exceptions list holds no usable type: %s" % path
    return names, None


def is_excepted(agent_type, names):
    for name in names:
        if name == agent_type:
            return True
        if set(name) & set("*?[") and fnmatch.fnmatchcase(agent_type, name):
            return True
    return False


def judge(tool, agent_type, by_agent, names):
    """-> (refuse, reason) as `sessions` decides it."""
    if tool == "Workflow":
        return True, "the Workflow tool starts agents inside this session"
    if by_agent:
        return True, "an agent may not start another agent"
    if not agent_type:
        return True, "the start names no agent type"
    if agent_type == "fork":
        return True, "a fork is a subagent of this session"
    if is_excepted(agent_type, names):
        return False, "the type %s is on the exceptions list" % agent_type
    return True, "the agent type %s is not on the exceptions list" % agent_type


def record(home, row):
    """Append one JSON line to the day file. A failure is said on stderr, never raised."""
    try:
        folder = os.path.join(home, ".claude", "golden-thread", "state", "agent-spawn")
        os.makedirs(folder, mode=0o700, exist_ok=True)
        path = os.path.join(folder, time.strftime("%Y-%m-%d") + ".jsonl")
        try:
            if not stat.S_ISREG(os.stat(path).st_mode):
                raise OSError("the day file is not regular")
        except FileNotFoundError:
            pass
        line = dict(row)
        line["time"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        data = (json.dumps(line, sort_keys=True, default=str) + "\n").encode("utf-8")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND
                     | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            os.write(fd, data)
        finally:
            os.close(fd)
    except Exception as error:  # noqa: BLE001 -- a record that fails changes no decision
        _note("the start could not be recorded (%s)" % type(error).__name__)


def _text(value):
    return value.strip()[:MAX_TEXT] if isinstance(value, str) else ""


def fail_open(home, why, mode=None, tool="", agent_type=""):
    _note("%s; the start is allowed (fail open)" % why)
    if home:
        record(home, {"tool": tool, "type": agent_type, "verdict": "failed_open",
                      "mode": mode or "", "reason": _one_line(why, 200)})
    return 0


def _consume_pass(home, prompt, agent_type):
    """Consume one matching broken-door pass, or return False."""
    if not isinstance(prompt, str) or not isinstance(agent_type, str) or not agent_type:
        return False
    digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    folder = os.path.join(home, ".claude", "golden-thread", "state", "workers")
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return False
    now = time.time()
    for name in names:
        if not name.startswith(".pass-") or not name.endswith(".json"):
            continue
        path = os.path.join(folder, name)
        try:
            info = os.lstat(path)
            if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600:
                continue
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(path, flags)
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    continue
                with os.fdopen(fd, encoding="utf-8") as handle:
                    fd = None
                    data = json.load(handle)
            finally:
                if fd is not None:
                    os.close(fd)
            if not isinstance(data, dict):
                continue
            if data.get("brief_sha256") != digest or data.get("kind") != agent_type:
                continue
            created = data.get("created")
            expires = data.get("expires")
            if (not isinstance(created, (int, float)) or isinstance(created, bool)
                    or not isinstance(expires, (int, float)) or isinstance(expires, bool)
                    or now < created or now > expires or now - created > 600):
                continue
            consumed = os.path.join(folder, ".tmp-pass-used-" + secrets.token_hex(12))
            try:
                os.replace(path, consumed)
            except OSError:
                continue
            try:
                os.unlink(consumed)
            except OSError:
                pass
            return True
        except (OSError, ValueError, TypeError, RecursionError):
            continue
    return False


def refusal_text(reason):
    return ("gt (agent_spawn sessions): refused -- %s. Parallel work runs as a separate "
            "worker session, started through the one door: write the brief to a file, then "
            "run: python3 %s start --kind KIND --brief-file FILE  (then `gt_spawn.py wait ID` "
            "and `gt_spawn.py result ID`). To allow subagents again a person sets "
            "agent_spawn to observe or agents at a terminal." % (reason, DOOR))


def run():
    raw = sys.stdin.read()
    home = os.path.expanduser("~")
    mode, why = read_setting(home)
    if mode is None:
        return fail_open(home, why)
    if mode == "agents":
        return 0

    try:
        payload = json.loads(raw)
    except (ValueError, RecursionError):
        return fail_open(home, "the hook input is not JSON", mode)
    if not isinstance(payload, dict):
        return fail_open(home, "the hook input is not a JSON object", mode)
    tool = payload.get("tool_name")
    if tool not in TOOLS:
        return 0
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return fail_open(home, "the hook input has no tool input", mode, tool)
    if (tool != "Workflow" and "subagent_type" in tool_input
            and not isinstance(tool_input.get("subagent_type"), str)):
        return fail_open(home, "the subagent type is not a string", mode, tool)
    agent_type = "" if tool == "Workflow" else _text(tool_input.get("subagent_type"))
    by_agent = isinstance(payload.get("agent_id"), str) and bool(payload.get("agent_id"))

    names, why = read_exceptions()
    if names is None:
        return fail_open(home, why, mode, tool, agent_type)

    refuse, reason = judge(tool, agent_type, by_agent, names)
    if mode == "sessions" and refuse and not by_agent:
        prompt = tool_input.get("prompt")
        if _consume_pass(home, prompt, agent_type):
            row = {"tool": tool, "type": agent_type, "mode": mode,
                   "reason": "the broken-door pass matched", "verdict": "pass_used",
                   "session_id": _text(payload.get("session_id"))}
            record(home, row)
            return 0
    row = {"tool": tool, "type": agent_type, "mode": mode, "reason": reason,
           "session_id": _text(payload.get("session_id"))}
    if by_agent:
        row["by_agent"] = _text(payload.get("agent_type")) or True

    if mode == "observe":
        row["verdict"] = "would_refuse" if refuse else "would_allow"
        record(home, row)
        return 0

    row["verdict"] = "refused" if refuse else "allowed"
    record(home, row)
    if not refuse:
        return 0
    out = {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                  "permissionDecision": "deny",
                                  "permissionDecisionReason": refusal_text(reason)}}
    sys.stdout.write(json.dumps(out))
    return 0


def main():
    try:
        return run()
    except Exception as error:  # noqa: BLE001 -- fail open, and say so
        _note("an error (%s: %s); the start is allowed (fail open)"
              % (type(error).__name__, error))
        return 0


if __name__ == "__main__":
    sys.exit(main())
