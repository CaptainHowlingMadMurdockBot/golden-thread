"""The farm's environment closure (gt-farm 0.21.5).

Every gt-farm program calls `enter(__name__)` before it imports anything outside the standard library. When the file
runs as a program, that one call deletes from the process environment every variable whose name is not in KEEP, so
no farm module, no module the farm imports (gt core, gt-usage, gt-lotr, the standard library's proxy and certificate
lookups) and no child process the farm starts, with or without an explicit environment, can see a variable outside
the list. Settings come from ~/.claude/vault-config.json, locations from HOME or the module's own folder, and test
hooks from patches in a test's own process. Nothing is refused: a variable outside the list is simply not there.

The three paths that reach an engine refuse a process that never closed (a program that imported a farm file as a
library): gt_farm_egress.open_url, gt_farm_send.lotr_client and child_env() here (the environment of every child the
farm starts for an engine session or a grader). They raise NotClosed, and nothing is sent.

What is fixed before the first line still decides which installation and which programs run: HOME, PATH, the temp
folder, and the interpreter's and loader's own variables. Standard library only: os, sys and time.
"""
import os
import sys
import time

# The kept names. A name is here only with a reader and a reason (none of them can switch a check off):
#   HOME                       which installation (vault-config, caches, records, the plugin list)
#   PATH                       which programs run (git, llama-server, the claude CLI, a task's test command)
#   SHELL                      the claude CLI's shell
#   TMPDIR, TEMP, TMP          where workspaces and scratch files are made
#   LANG, LC_ALL, LC_CTYPE     the locale of the process and its children
#   TERM, NO_COLOR, FORCE_COLOR  colour in the gateway's output
#   GT_TEST_SANDBOX            the test marker that stops engine control touching the real machine (only tightens)
#   USER                       the account name: on macOS the claude CLI needs it to find its stored sign-in, and without it `claude auth status` reports "not signed in"; it cannot switch a check off
KEEP = ("HOME", "PATH", "SHELL", "TMPDIR", "TEMP", "TMP", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "NO_COLOR",
        "FORCE_COLOR", "GT_TEST_SANDBOX", "USER")
# Windows only: where Python finds the home folder and the system, and the user name where there is no passwd file.
KEEP_WINDOWS = ("USERPROFILE", "APPDATA", "LOCALAPPDATA", "PATHEXT", "COMSPEC", "SYSTEMROOT", "WINDIR", "USERNAME")

NOT_CLOSED = "not sent: this process did not start through a farm entry point"

_closed = False             # the closed mark: set by enter("__main__") only
# The workflow step that started this program (gt_workflow's Runner.step_env), taken by enter() before the closure deletes
# the variables, kept here and never put back into the environment: labels for the per-account ledger line (gt_accounts),
# nothing else reads them. A value that is not [A-Za-z0-9._-]{1,64} is not taken.
LABEL_VARS = ("GT_WORKFLOW", "GT_RUN", "GT_STEP")
_LABEL_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-")
_labels = {}
# Read only by the snapshot's git ls-files, so it ignores what the user's git ignores.
GIT_IGNORE_VARS = ("XDG_CONFIG_HOME", "GIT_CONFIG_GLOBAL")
_git_ignore = {}


class NotClosed(RuntimeError):
    """A path that reaches an engine was used by a process that never closed its environment."""


def kept_names():
    """-> the names this platform keeps."""
    return KEEP + (KEEP_WINDOWS if os.name == "nt" else ())


def enter(name):
    """Close the environment when `name` is "__main__" (the farm file runs as a program): delete every variable whose
    name is not kept, reset the time zone from what is left, and mark the process closed. Imported as a library (any
    other name): do nothing. -> True when it closed the process."""
    global _closed, _labels, _git_ignore
    if name != "__main__":
        return False
    _labels = {k: os.environ[k] for k in LABEL_VARS
               if 1 <= len(os.environ.get(k) or "") <= 64 and set(os.environ[k]) <= _LABEL_CHARS}
    _git_ignore = {k: os.environ[k] for k in GIT_IGNORE_VARS if os.environ.get(k)}
    keep = set(kept_names())
    for k in list(os.environ):
        if (k.upper() if os.name == "nt" else k) not in keep:
            del os.environ[k]                # also removes it from the C environment that children inherit
    if sys.flags.dont_write_bytecode:        # the interpreter's own flag (-B, or set before the first line), passed on
        os.environ["PYTHONDONTWRITEBYTECODE"] = "1"   # so a Python child writes no bytecode either; it only tightens
    tzset = getattr(time, "tzset", None)
    if tzset:
        tzset()                              # TZ is gone: the process does not keep half of the zone it started with
    _closed = True
    return True


def step_labels():
    """-> {GT_WORKFLOW|GT_RUN|GT_STEP: value} enter() took from the environment it closed ({} when none, or imported)."""
    return dict(_labels)


def git_ignore_env():
    """-> {XDG_CONFIG_HOME|GIT_CONFIG_GLOBAL: value} enter() took from the environment it closed, or the current
    environment if this process was imported as a library."""
    if _closed:
        return dict(_git_ignore)
    return {k: os.environ[k] for k in GIT_IGNORE_VARS if os.environ.get(k)}


def closed():
    """-> True when this process closed its environment through enter("__main__")."""
    return _closed


def require_closed():
    """Raise NotClosed unless this process is closed. The engine paths call it before anything leaves."""
    if not _closed:
        raise NotClosed(NOT_CLOSED)


def kept(name, default=None):
    """-> the value of the kept variable `name` (default when it is not set). A name that is not kept is a programming
    error, never a setting: it raises ValueError."""
    if name not in kept_names():
        raise ValueError("%s is not a kept environment name (gt_farm_env.KEEP)" % name)
    return os.environ.get(name, default)


def child_env(extra=None):
    """-> the environment for a child the farm starts: a copy of this closed process's environment plus `extra` (what
    the site adds on purpose: GIT_DIR, ANTHROPIC_BASE_URL for an engine session, ...). Raises NotClosed in a process
    that never closed, so an unclosed environment is never copied into a child."""
    require_closed()
    env = dict(os.environ)
    env.update(extra or {})
    return env
