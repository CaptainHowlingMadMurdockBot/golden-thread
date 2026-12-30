#!/usr/bin/env python3
"""gt_spawn_host.py -- the host the worker door uses to run a Claude helper (stdlib only).

Two hosts with the interface gt_spawn.py expects: start(spec), alive(row), stop(row), answer(row).
  bg        `claude --bg`
  headless  `claude -p` (keeps a transcript)
HOST names the one in use (owner decision D1: bg when the probe's table shows its flags hold, else headless).

Rules this file keeps:
  * the argument list comes from the kind's profile (gt_agent_profile.py); --tools never holds Agent, Task or Workflow;
  * --permission-mode dontAsk, the protected names as deny rules, --model and --effort from the spec;
  * the brief goes in on stdin, never on the command line;
  * the environment is an allow list, so no other secret is passed on;
  * stop ends only the pid whose start time matches the recorded one;
  * the platform's state / waitingFor become the ledger's words; an unknown word is shown as unknown.
The process runner is injected (default subprocess.Popen), so tests never start a real claude.
"""
import importlib.util
import json
import os
import signal
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))

# Owner decision D1: bg only when the probe's table shows its flags hold; until then, headless.
HOST = "headless"

# Tools a helper must never get: they would let it start further agents.
NO_SUB_AGENT_TOOLS = ("Agent", "Task", "Workflow")
# The console's protected names, passed as deny rules on every spawn.
PROTECTED_NAMES = NO_SUB_AGENT_TOOLS

ENV_ALLOW = (
    "HOME", "PATH", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "TERM", "SHELL",
    # what claude's sign-in needs
    "ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CONFIG_DIR", "XDG_CONFIG_HOME",
)

# platform state -> ledger word
STATE_WORDS = {
    "starting": "starting",
    "running": "working",
    "working": "working",
    "idle": "idle",
    "waiting": "waiting",
    "completed": "done",
    "done": "done",
    "failed": "failed",
    "error": "failed",
    "stopped": "stopped",
    "killed": "stopped",
}
# platform waitingFor -> ledger word
WAITING_WORDS = {
    "permission": "needs-permission",
    "input": "needs-answer",
    "user": "needs-answer",
}


def ledger_word(state, waiting_for=None):
    """the ledger's word for a platform state (and waitingFor, when the state is waiting); unknown -> 'unknown'."""
    if waiting_for:
        return WAITING_WORDS.get(str(waiting_for), "unknown")
    return STATE_WORDS.get(str(state), "unknown")


def _profiles_module():
    spec = importlib.util.spec_from_file_location("gt_agent_profile", os.path.join(HERE, "gt_agent_profile.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _plain_value(name, value):
    if not isinstance(value, str) or not value or value.startswith("-") or any(c.isspace() for c in value):
        raise ValueError("%s must be a plain word, got %r" % (name, value))
    return value


def build_argv(spec, data=None, host=None):
    """the `claude` argument list for spec (kind, model, effort). The brief is never part of it."""
    host = host or HOST
    if host not in ("bg", "headless"):
        raise ValueError("unknown host %r" % host)
    if data is None:
        data = _profiles_module().load()
    kind = spec.get("kind")
    profile = data["profiles"].get(kind)
    if profile is None:
        raise ValueError("unknown profile kind %r" % kind)
    model = _plain_value("model", spec.get("model"))
    effort = _plain_value("effort", spec.get("effort"))

    tools = [t for t in profile["tools"] if t not in NO_SUB_AGENT_TOOLS]
    flags = list(profile["flags"])
    if "--tools" in flags:
        i = flags.index("--tools")
        del flags[i:i + 2]
    for name in ("--permission-mode", "--model", "--effort", "--disallowedTools", "--disallowed-tools",
                 "--dangerously-skip-permissions", "--allowedTools", "--allowed-tools"):
        if name in flags:
            raise ValueError("%s: profile flags may not set %s" % (kind, name))

    argv = ["claude"]
    argv += ["--bg"] if host == "bg" else ["-p", "--output-format", "json"]
    argv += flags
    argv += ["--tools", ",".join(tools)]
    argv += ["--permission-mode", "dontAsk"]
    argv += ["--model", model]
    argv += ["--effort", effort]
    argv += ["--disallowedTools"] + list(PROTECTED_NAMES)
    if any(t in NO_SUB_AGENT_TOOLS for t in argv[argv.index("--tools") + 1].split(",")):
        raise ValueError("--tools holds a sub-agent tool")
    return argv


def build_env(environ=None):
    """an allow-listed copy of environ; nothing else is passed on."""
    environ = os.environ if environ is None else environ
    env = {k: environ[k] for k in ENV_ALLOW if k in environ and isinstance(environ[k], str)}
    env.setdefault("PATH", os.defpath)
    if "HOME" not in env:
        env["HOME"] = os.path.expanduser("~")
    return env


def _proc_start_time(pid):
    """the process's start time in epoch seconds, or None when there is no such process or it cannot be read."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return None
    if pid <= 1:
        return None
    try:
        out = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True,
                             env={"PATH": os.environ.get("PATH", os.defpath), "LC_ALL": "C", "LANG": "C"},
                             timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    text = " ".join(out.stdout.split())
    if out.returncode != 0 or not text:
        return None
    try:
        return time.mktime(time.strptime(text, "%a %b %d %H:%M:%S %Y"))
    except ValueError:
        return None


def _same_process(row):
    recorded = row.get("start_time")
    if not isinstance(recorded, (int, float)) or isinstance(recorded, bool):
        return False
    now = _proc_start_time(row.get("pid"))
    return now is not None and abs(now - float(recorded)) <= 1.0


class _Host:
    name = None

    def __init__(self, runner=None, data=None):
        self.runner = runner or subprocess.Popen
        self.data = data

    def start(self, spec):
        brief = spec.get("brief")
        if not isinstance(brief, str) or not brief:
            raise ValueError("spec needs a brief")
        argv = build_argv(spec, data=self.data, host=self.name)
        env = build_env(os.environ)
        out_dir = spec.get("out_dir") or tempfile.mkdtemp(prefix="gt-spawn-")
        out_path = os.path.join(out_dir, "answer.json")
        err_path = os.path.join(out_dir, "stderr.txt")
        with open(out_path, "wb") as out_fh, open(err_path, "wb") as err_fh:
            proc = self.runner(argv, stdin=subprocess.PIPE, stdout=out_fh, stderr=err_fh, env=env,
                               cwd=spec.get("cwd") or None, start_new_session=True, close_fds=True)
        if getattr(proc, "stdin", None) is not None:
            try:
                proc.stdin.write(brief.encode("utf-8"))
            finally:
                proc.stdin.close()
        return {
            "host": self.name,
            "kind": spec.get("kind"),
            "pid": proc.pid,
            "start_time": _proc_start_time(proc.pid),
            "started": time.time(),
            "out": out_path,
            "err": err_path,
        }

    def alive(self, row):
        return _same_process(row)

    def stop(self, row):
        """end the recorded process only when its pid still has the recorded start time; -> True when signalled."""
        if not _same_process(row):
            return False
        try:
            os.kill(int(row["pid"]), signal.SIGTERM)
        except (OSError, ValueError):
            return False
        return True

    def answer(self, row):
        """-> (ledger word, answer text or None)."""
        if self.alive(row):
            return ledger_word("running"), None
        path = row.get("out")
        try:
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
        except (OSError, TypeError):
            return ledger_word("failed"), None
        try:
            obj = json.loads(text)
        except ValueError:
            return (ledger_word("completed"), text) if text.strip() else (ledger_word("failed"), None)
        if not isinstance(obj, dict):
            return ledger_word("completed"), text
        if obj.get("is_error"):
            return ledger_word("failed"), obj.get("result")
        state = obj.get("state") or "completed"
        return ledger_word(state, obj.get("waitingFor")), obj.get("result")


class BgHost(_Host):
    name = "bg"


class HeadlessHost(_Host):
    name = "headless"


HOSTS = {"bg": BgHost, "headless": HeadlessHost}


def host(runner=None):
    """the host in use (HOST)."""
    return HOSTS[HOST](runner=runner)


if __name__ == "__main__":
    print(HOST)
    sys.exit(0)
