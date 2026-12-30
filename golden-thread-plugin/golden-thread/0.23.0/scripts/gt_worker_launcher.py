"""gt_worker_launcher.py -- the worker launcher's command line and environments (design 47, build item 2, slice A).

Pure functions: nothing here starts a process or reads os.environ. The launcher runs outside the OS wall and starts
a `claude` process and the trusted tool server (gt_worker_tools.py). This slice builds three things:

    tool_server_argv(python, tools_script, job_dir)  the tool server's command line: an absolute interpreter, -I -S
    claude_env(base, tmp_dir)                        the claude process's environment
    child_env(job_dir, tmp_dir)                      the environment of each walled child (PATH, HOME, TMPDIR only)

The fixed switches in claude_env turn off git context, session history, attachments, @file mentions, CLAUDE.md files and
auto memory; nothing passed in can unset them. They are only names until the ways-in check (a later slice) shows the
pinned claude honours each one.

The ready file only shows the tool server has sent its tool list; it does not show claude registered the tools, and
claude's own policy can switch hooks off. Neither is security: the translator gate refuses any request whose tool list
is not exactly the tool server's, and the launch slice refuses to start when managed settings exist.

What these functions do NOT decide: that the interpreter and the script come from a launcher-controlled install no
worker can write. The caller (the launch slice) must check that before it starts anything; a path here is only shaped.
"""
import json
import os
import re
import shlex

FIXED_SWITCHES = {"CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS": "1", "CLAUDE_CODE_SKIP_PROMPT_HISTORY": "1",
                  "CLAUDE_CODE_DISABLE_ATTACHMENTS": "1", "CLAUDE_CODE_DISABLE_FILE_MENTIONS": "1",
                  "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
CLAUDE_ENV_COPY = ("HOME", "USER", "LANG", "LC_ALL", "TERM")   # copied from the input; PATH and TMPDIR are the launcher's
CHILD_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
SPAWN_OPTIONS = {"close_fds": True, "shell": False}   # closes descriptors above 2; the launch slice wires stdin/out/err itself


def _text(value, what):
    """An exact str that can be put in an environment or command line: no NUL, no newline, encodable."""
    if type(value) is not str or not value or "\x00" in value or "\n" in value:
        raise ValueError("%s must be a non-empty plain string without NUL or newline" % what)
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("%s is not encodable" % what) from None
    return value


def _absolute(value, what):
    """An absolute, already-normal path: no '..', '.', doubled or trailing slash, and not the root."""
    _text(value, what)
    if "$" in value:                                  # claude expands ${VAR} in MCP arguments; the hook's shell would not
        raise ValueError("%s must not contain $" % what)
    if not value.startswith("/") or value.startswith("//") or value == "/" or os.path.normpath(value) != value:
        raise ValueError("%s must be an absolute, normalised path (not / or //...)" % what)
    return value


def tool_server_argv(python, tools_script, job_dir):
    return [_absolute(python, "python"), "-I", "-S", _absolute(tools_script, "tools_script"), "serve", "--job",
            _absolute(job_dir, "job_dir")]


def claude_env(base, tmp_dir):
    """PATH is fixed and TMPDIR is the launcher's private folder; HOME and USER must be given (claude signs in from them)."""
    if type(base) is not dict:
        raise ValueError("base must be a plain dict")
    given = {k: v for k, v in base.items() if type(k) is str and k in CLAUDE_ENV_COPY}   # a str subclass key is never looked up
    for k in ("HOME", "USER"):
        if k not in given:
            raise ValueError("%s is required: claude signs in from it" % k)
    for k, v in given.items():
        if type(v) is not str:
            raise ValueError("%s must be a plain string" % k)
    env = {k: _text(given[k], k) for k in CLAUDE_ENV_COPY if k in given and (k in ("HOME", "USER") or given[k] != "")}
    _absolute(env["HOME"], "HOME")
    env["PATH"] = CHILD_PATH
    env["TMPDIR"] = _absolute(tmp_dir, "tmp_dir")
    env.update(FIXED_SWITCHES)
    return env


MCP_NAME = "gtw"                                        # the tool server's name in claude's MCP config
TOOL_NAMES = ("run", "read_file", "write_file")         # gt_worker_tools.TOOLS, by name
TASK_PREFIX = "Task: "                                  # a first word that is never a subcommand (checked with the real CLI)
READY_SECONDS = 30                                      # how long the hook holds the first turn for the tool server


def _nonce(value):
    if type(value) is not str or not re.fullmatch(r"[0-9a-f]{32}", value):
        raise ValueError("nonce must be 32 lowercase hex digits (secrets.token_hex(16)), new for each launch")
    return value


def ready_hook_command(python, hook_script, ready_file, nonce, seconds=READY_SECONDS):
    """The one hook claude runs: hold the first turn until the tool server has made READY (gt_worker_ready_hook)."""
    if type(seconds) is not int or not 0 < seconds <= 120:
        raise ValueError("seconds must be a whole number from 1 to 120")
    command = shlex.join([_absolute(python, "python"), "-I", "-S", _absolute(hook_script, "hook_script"),
                          _absolute(ready_file, "ready_file"), str(seconds), _nonce(nonce)])
    return command + " || exit 2"                       # any failure, a missing interpreter (127) included, blocks the prompt


def mcp_config(python, tools_script, job_dir, home, tmp_dir, ready_file, nonce):
    """claude's MCP config: the tool server, started in a clean environment (env -i), told where to make the ready file."""
    if "=" in python:                                   # env would take it for an assignment, not for the command
        raise ValueError("python must not contain =")
    argv = tool_server_argv(python, tools_script, job_dir) + ["--ready", _absolute(ready_file, "ready_file"),
                                                                      "--nonce", _nonce(nonce)]
    env = ["HOME=" + _absolute(home, "home"), "PATH=" + CHILD_PATH, "TMPDIR=" + _absolute(tmp_dir, "tmp_dir")]
    return {"mcpServers": {MCP_NAME: {"command": "/usr/bin/env", "args": ["-i", *env, *argv], "alwaysLoad": True}}}


def claude_argv(claude, mcp_config_path, task, python, hook_script, ready_file, nonce):
    """The fixed claude command line (design 2.1b). The task is one argument after "--"; "/" and "!" start a command.
    The one hook is built here from the same ready_file and nonce the MCP config is given, never taken as text."""
    _absolute(claude, "claude")
    _absolute(mcp_config_path, "mcp_config_path")
    hook_command = ready_hook_command(python, hook_script, ready_file, nonce)
    if type(task) is not str or not task.strip() or "\x00" in task or task.lstrip()[0] in "/!":
        raise ValueError("task must be non-empty text that does not start with / or !")
    try:
        task.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("task is not encodable") from None
    task = TASK_PREFIX + task                         # claude runs a lone word such as doctor or update as a subcommand, past every hook
    settings = json.dumps({"hooks": {"UserPromptSubmit": [{"hooks": [{"type": "command", "command": hook_command}]}]}})
    allowed = ",".join("mcp__%s__%s" % (MCP_NAME, n) for n in TOOL_NAMES)
    return [claude, "--tools", "", "--strict-mcp-config", "--mcp-config", mcp_config_path, "--allowedTools", allowed,
            "--setting-sources", "", "--settings", settings, "--disable-slash-commands", "--permission-mode", "dontAsk",
            "--", task]


def child_env(job_dir, tmp_dir):
    return {"PATH": CHILD_PATH, "HOME": _absolute(job_dir, "job_dir"), "TMPDIR": _absolute(tmp_dir, "tmp_dir")}
