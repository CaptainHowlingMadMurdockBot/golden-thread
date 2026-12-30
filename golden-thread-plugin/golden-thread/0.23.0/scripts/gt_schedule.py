#!/usr/bin/env python3
"""gt_schedule.py -- install, verify and remove gt's scheduled jobs. One script, no hand steps.

    gt_schedule.py list
    gt_schedule.py install <job> --vault V [--repo PATH ...] [--hour H] [--minute M]
    gt_schedule.py install workflow-<slug> [--hour H] [--minute M] [--weekday D] | [--every 15|30|60]
    gt_schedule.py check   <job>
    gt_schedule.py remove  <job>
    gt_schedule.py migrate-labels

Jobs: daily (--vault, --repo ... the repos that count as work), lint-weekly (reads
vault-config.json itself), sweep (--vault and exactly one --repo: the tree it sweeps),
reminder (0.18.1; --vault optional: given, the deadlines mirror is refreshed first -- the job
itself never reads the vault, see gt_reminder.py on TCC), farm-engines, farm-watch, and workflow-<slug> (a DYNAMIC family:
one job per saved gt-workflow, slug [a-z][a-z0-9-]{0,47}; it runs `gt_workflow.py run <slug>
--scheduled` from the hooks dir, takes no --vault because the workflow lives under ~/.claude,
and is daily unless --weekday D is given -- 0 or 7 Sunday, 1 Monday ... 6 Saturday; --weekday is
refused for every static job). With --every 15|30|60 (D8 W7) it runs on that period instead, with the argv
`run <slug> --scheduled --every N`, so gt_workflow.py applies its strict unattended rule on every tick.
Installing ANY job, record-interpreter, a choose-interpreter that would write or change the record and a reconcile
rewrite ask the person gate, person_confirms (this file's own code, answered only when it runs from the account's hooks
folder: gt unlock's step-up, else a code typed back at the controlling terminal; see WHAT THIS GATE IS for what that
does and does not prove); `remove` needs none.

A WORKFLOW JOB IS PROVEN BY PREFLIGHT, NOT BY A RUN. The other jobs are kickstarted once and
their own exit code read back. A saved workflow may call real services and write real things, so
installing it must never execute it. `install workflow-<slug>` therefore runs
`gt_workflow.py check <slug> --for-schedule [--every N]` BEFORE scheduling (refusing with CANNOT
INSTALL when it exits non-zero: 3 means it cannot run on its own),
registers the job, confirms the scheduler has it, and does not kickstart; the success line says
so. Only exit 0 is a normal outcome for it (0.21.4 fix): a scheduled run that parks -- a farm step
its engine could not do, handed to Claude -- exits 6 and did no work, and until this fix its old
exit 4 was counted as normal, so the job reported healthy every night while doing nothing.

WHY THIS EXISTS. The weekly lint agent was installed BY HAND in 2026-09-08 and its only record
is two lines in a runbook. That is a manual step with no --check and no rollback, on a machine
where scheduled jobs fail in ways a terminal run cannot reproduce. The owner's standing rule is
that any human step becomes a script with --check, self-proof and rollback, and this retrofits
it for both jobs.

VALIDATION GOES THROUGH launchd, NOT THROUGH A TERMINAL RUN, and on this Mac that distinction
is the whole game. A scheduled job here cannot list `~/.claude/projects/` -- it can stat it and
get True, then read nothing and report a clean empty result. So `install` does not stop at
writing a plist: it bootstraps the job, KICKSTARTS it, waits for it to finish, then reads
launchd's own `last exit code` and the job's output. A job that installs and silently never
works is the failure this is built to prevent.

ROLLBACK is `remove`: bootout, then delete the plist. Nothing is left behind, which is what
makes `install` safe to re-run.

INSTALLED MEANS REGISTERED (0.20.1). Until 0.20.1 a job was "installed" when its file was on
disk, whatever the scheduler said: a refused `launchctl bootstrap` left the plist behind and
`list` said [installed]; a failed `schtasks /Create` left the spec behind and the doctor FAILed
it on every run; the post-install gate PASSed a daily job no scheduler knew about. Now a
refused registration puts the files back as they were and the job is NOT installed, said in
words; `job_registered()` asks the scheduler itself, and `job_status` names a job whose file
is on disk while the scheduler does not have it. `remove` claims only what it removed.

LINUX (0.20.1). 0.20.1 wrote a launchd plist on Linux and called launchctl -- there is no
launchd there, so every Linux job was a file nothing ran. Linux now uses a systemd --user
timer (<label>.service + <label>.timer under ~/.config/systemd/user; enabled with
`systemctl --user enable --now`, proven with `systemctl --user start` and the unit's own
ExecMainStatus) and, where there is no user manager to talk to, a tagged crontab line
(`# gt-schedule:<label>`; only gt's lines are ever touched, the old crontab is backed up). The
job's arguments live in a spec beside the logs (<logs>/jobs/gt-<job>.json), as on Windows.
GT_SCHEDULE_BACKEND=systemd|cron forces one.

THE LABEL (0.20.1). Jobs are `io.goldenthread.gt-<job>`; until 0.20.1 they were
`com.<vendor>.gt-<job>` -- a vendor's name inside a public product. `migrate-labels` (also
run by `reconcile`, which install.sh runs) names a job still under the old label and the gated
`install` that replaces it. 0.23.0 (owner ruling 2026-11-21, after P5 N2): the job is moved ONLY through
the same gated install a typed `install <job>` uses (person_confirms, interp_problem on the recorded interpreter),
and what it runs is taken from gt's own job table for that job NAME, never from the old file: that file sits in
a folder any process of this user can write, so it tells gt only that an old label is present. With nobody at a
terminal nothing is registered and the exact command for your terminal is printed. After a successful install the
old label is removed. A job the table does not know, or an old file with odd content, is left alone and named. An
old label left beside the job installed under the new one is removed (that only takes a job away).

WINDOWS (0.20.1): the same job table on Task Scheduler, per user and without admin. Each job is
a task named like the launchd label, whose action is one wrapper, <logs>/jobs/gt-<job>.cmd,
holding the job's command line with its output appended to the same .out/.err logs launchd
uses; beside it <logs>/jobs/gt-<job>.json keeps the job's arguments and schedule, the part a
plist holds on macOS. A wrapper because a task's command line is capped at 261 characters and
cannot redirect output. The proof is the same: `install` runs the task once (`schtasks /Run`)
and reads Task Scheduler's own Last Result back. `reconcile` rewrites the wrapper only -- the
task runs the wrapper, so it never has to be registered again.

THE INTERPRETER (0.20.1). `choose-interpreter`, which install.sh runs, keeps the recorded
interpreter rather than replacing it with whichever python ran the install: 0.19.1 and 0.19.2
re-recorded Homebrew's python on every install, which macOS privacy refuses the vault under
launchd, and every install broke the jobs the user had just repaired. When a job is installed
and the vault is known it PROVES the choice -- each candidate runs a one-file write probe in
the vault as a launchd job, and the first that succeeds is recorded. Without a probe it keeps
the record; with no record it prefers /usr/bin/python3 on macOS when that is a working 3.8+
(see preferred_candidates), because a Homebrew path changes with every Python upgrade.
interpreter.json also lists, under "refused" (0.20.1), the candidates macOS refused in the
write probe, so install.sh knows a bare `python3` would be one of them.
"""
from __future__ import annotations

import argparse
import datetime
import getpass
import json
import os
import plistlib
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

OK, PROBLEM, USAGE = 0, 1, 2

HOME = Path.home()
AGENTS = HOME / "Library" / "LaunchAgents"
HOOKS = HOME / ".claude" / "golden-thread" / "hooks"
LOGS = HOME / ".claude" / "golden-thread"
# Linux (0.20.1): systemd --user unit files.
SYSTEMD_USER = Path(os.environ.get("XDG_CONFIG_HOME") or str(HOME / ".config")) / "systemd" / "user"
# 0.19.1: the ONE interpreter every job runs, recorded by install.sh. Before it, each job ran
# whichever python installed it (gt-lint-weekly /usr/bin/python3, gt-daily python3.9), so a
# macOS privacy grant given to one never covered the other.
INTERPRETER_RECORD = LOGS / "interpreter.json"
# Windows (0.20.1) and Linux (0.20.1): each job's spec (and on Windows its wrapper) live here.
TASKS = LOGS / "jobs"
# Task Scheduler's Last Result while a task has never run, and while it is running.
SCHTASKS_NEVER_RAN, SCHTASKS_RUNNING = "267011", "267009"
SCHTASKS_DAYS = ("SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")   # launchd 0..7
SYSTEMD_DAYS = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")

# The label (0.20.1): product-neutral. LEGACY_LABEL_PREFIX is what 0.20.1 and earlier used;
# migrate-labels moves a job still under it only through the gated install, from gt's own job table.
LABEL_PREFIX = "io.goldenthread.gt-"
LEGACY_LABEL_PREFIX = "com.markethaven.gt-"
CRON_TAG = "# gt-schedule:"

# A test or throwaway install says so through the environment (0.20.1). launchd's domain is
# gui/<uid> and Task Scheduler's is the user's, WHATEVER HOME says, so a sandbox that reached
# either would replace the developer's real jobs with its own. tests/_harness.py sets
# GT_TEST_SANDBOX for every test and every process a test starts.
SANDBOX_MARKERS = ("GT_TEST_SANDBOX",)
# The scheduler verbs that CHANGE something. Read-only ones (launchctl print, schtasks /Query,
# systemctl --user show / is-enabled, crontab -l) stay allowed, so a sandbox can still report
# status.
SCHEDULER_WRITES = {"launchctl": {"bootstrap", "bootout", "kickstart", "load", "unload",
                                  "enable", "disable", "remove", "submit"},
                    "schtasks": {"/create", "/run", "/delete", "/change", "/end"},
                    "systemctl": {"enable", "disable", "start", "stop", "restart",
                                  "daemon-reload", "link", "reenable", "mask", "unmask"},
                    "crontab": {"-", "-r", "-e"}}


def sandboxed():
    """True when a test/sandbox marker is set: the real scheduler is never touched then."""
    return any(os.environ.get(k) for k in SANDBOX_MARKERS)


def on_windows():
    """Read at call time, not import time, so a POSIX test can patch os.name."""
    return os.name == "nt"


def on_linux():
    """Linux (and anything else that is neither macOS nor Windows): systemd --user or cron."""
    return not on_windows() and sys.platform != "darwin"


def platform_kind():
    if on_windows():
        return "windows"
    if on_linux():
        return "linux"
    return "macos"


# label -> (script, default hour, default minute, weekday or None, what it does)
JOBS = {
    "daily": ("gt_daily.py", 22, 0, None,
              "write the day's facts into Daily Notes/<today>.md"),
    "lint-weekly": ("gt_lint_weekly.py", 7, 0, 1,
                    "vault + wiki lint, report into the vault (Mondays)"),
    # gt_sweep.py's docstring said "run it from launchd, the same way gt_lint_weekly.py is
    # wired" from the day it shipped, and there was no job to run it (audit, 2026-09-28).
    # 07:30, not 07:00: two jobs walking the same vault at the same minute is a collision
    # nobody needs, and the lint's report lands first.
    "sweep": ("gt_sweep.py", 7, 30, 1,
              "whole-tree secrets + code sweep, verdict filed in the vault (Mondays)"),
    # 0.18.1: the reminder tool. Reads ~/.claude/golden-thread/reminder/deadlines.json, the
    # mirror every session start refreshes, never the vault: a launchd job is refused
    # CloudStorage by TCC. 08:30 daily, after the 07:xx jobs.
    "reminder": ("gt_reminder.py", 8, 30, None,
                 "send overdue / due-soon deadlines through the enabled reminder channels"),
}

# Exit codes that are a NORMAL outcome for each job, not a failure. Without this the check
# reported the live weekly job as broken because it exits 1 when the lint finds something --
# which is most weeks. A check that calls a normal result a failure is the crying-wolf defect
# this file's own docstring warns about, and it appeared here within minutes of being written.
#
# CORRECTED 2026-09-28: lint-weekly listed {"0", "1"} on the belief that it "exits 1 when the
# lint finds something". It never did -- gt_lint_weekly.py returns 0 on every path it chooses,
# and its test asserts exactly that -- so the only way it exited 1 was an UNCAUGHT EXCEPTION.
# That morning the scheduled run died with PermissionError on the vault, launchd recorded
# exit 1, and this table called it normal: three Mondays of failed runs, surfaced by nothing.
# A benign code must be one the script RETURNS on purpose, never Python's crash code.
BENIGN_EXITS = {
    "daily": {"0", "1"},          # 1 = nothing recorded for the day (a crash is 3, see gt_daily)
    "lint-weekly": {"0"},         # findings are still exit 0; 3 = could not run
    "sweep": {"0"},               # findings are a report, exit 0; 3 = a member could not run
    "reminder": {"0"},            # nothing due is 0; 1 = a channel failed, 3 = no mirror
}

# The dynamic job family: one job per saved gt-workflow. The static tables above are NOT touched
# (tests assert sorted(JOBS) == sorted(BENIGN_EXITS) and dev/check_wiring_coverage.py reads
# dict(JOBS)); dynamic jobs are looked up through job_row() and benign_exits().
import re as _re
WORKFLOW_PREFIX = "workflow-"
WORKFLOW_SLUG = _re.compile(r"[a-z][a-z0-9-]{0,47}\Z")
# Only 0 (0.21.4 fix). A scheduled run cannot have a person's checkpoint (gt_workflow refuses to
# schedule one), so the only way it stops early is a farm step parked for Claude -- exit 6, and
# before the fix exit 4, which this table called normal: the job looked healthy and never worked.
WORKFLOW_BENIGN = {"0"}

# 0.22.0 (phase 76 follow-up): ONE more dynamic job, `farm-engines`, run by gt-farm's
# `gt_farm_send.py engines schedule --install`: every EVERY minutes it runs
# `gt_farm_send.py engines status --refresh` (reachability, key and model; no packet content). The
# only interval job: it has no clock time, so its document holds StartInterval (seconds) instead of
# StartCalendarInterval. It runs the script from the gt-farm folder (gt_farm_link), not the hooks dir.
FARM_JOB = "farm-engines"
FARM_SCRIPT = "gt_farm_send.py"
FARM_ARGS = ["engines", "status", "--refresh"]
FARM_EVERY_DEFAULT = 30
FARM_WATCH_JOB = "farm-watch"
FARM_WATCH_SCRIPT = "gt_farm_service.py"
FARM_WATCH_ARGS = ["check"]
FARM_WATCH_EVERY_DEFAULT = 5
FARM_EVERY_HOURS = (60, 120, 180, 240, 360, 480, 720, 1440)

INTERVAL_JOBS = {
    FARM_JOB: (FARM_SCRIPT, FARM_ARGS, FARM_EVERY_DEFAULT, "refresh the farm engines' availability status"),
    FARM_WATCH_JOB: (FARM_WATCH_SCRIPT, FARM_WATCH_ARGS, FARM_WATCH_EVERY_DEFAULT, "check the farm service and alert"),
}
# D8 W7 (design-27 3.7): a workflow job may also run on a period, every 15, 30 or 60 minutes. Its argv says so
# (`run SLUG --scheduled --every N`), and gt_workflow.py applies its strict unattended rule from that argv on
# every tick, whatever the workflow file says.
WORKFLOW_EVERY = (15, 30, 60)


# ---- the person gate (0.23.0: S2, then the P5 review's M1, L1, L2 and the core gate) --------------------------------
#
# WHAT THIS GATE IS (the limits gt-workflow's present() states, the same here). It stops a cooperative agent, Claude's
# Bash tool, `!`, a pipe, a flag and a scheduler: none of them has a terminal. With gt unlock on for the account, the
# yes is the authority's step-up for gt:settings:security (a platform factor; a step-up still inside the policy's
# freshness window, 60 s by default, is reused). With unlock off it stops only a BLIND typer: a program that drives a
# pseudo-terminal and reads the code shown there (expect, pty.fork, `script` with both ends piped) can type it back.
# Only gt unlock's enrolled factors prove a person.
#
# The gate is this file's own code (nothing is loaded from gt-workflow), and it answers only when this file runs from
# the account's hooks folder, <home>/.claude/golden-thread/hooks, the home taken from the system (never $HOME): a copy
# of gt_schedule.py anywhere else, beside any stub, gets a no (P5 M1). The unlock client it asks is that folder's.

GATE_SCOPE = "gt:settings:security"       # the scope gt_grant's `add` and gt-workflow ask: step_up, never relaxable
GATE_QUESTION_MAX = 2000                   # what the gate shows of a question; a caller refuses a longer change (P5 N8)
GATE_CODE_DIGITS = 6
GATE_CODE_WAIT_S = 180
# What the unlock client's process keeps of the environment (an allowlist); HOME is set to the account's home.
GATE_ENV_KEEP = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "TMPDIR", "USER", "LOGNAME", "SHELL",
                 "GT_UNLOCK_NO_UI", "GT_UNLOCK_NO_START",
                 "SYSTEMROOT", "SystemRoot", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "USERNAME")
_GATE_UNLOCK_CHILD = (
    "import json, sys\n"
    "sys.path.append(sys.argv[1])\n"
    "import gt_unlock_client as C\n"
    "t = getattr(C, 'gt_tty', None)\n"
    "tty = bool(t and t.has_terminal(sys.stdin))\n"
    "v = C.check(sys.argv[2], request=True, reason=sys.argv[3], answer=C.tty_answer if tty else None)\n"
    "v = v if isinstance(v, dict) else {}\n"
    "sys.stdout.write(json.dumps({'allowed': v.get('allowed') is True, 'code': str(v.get('code')),\n"
    "                             'message': str(v.get('message'))[:300]}))\n")


def _windows_profile_dir():
    """The profile folder of this process's own token (GetUserProfileDirectoryW), never USERPROFILE. None when unknown."""
    try:
        import ctypes
        from ctypes import wintypes
        adv = ctypes.WinDLL("advapi32", use_last_error=True)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        uenv = ctypes.WinDLL("userenv", use_last_error=True)
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        adv.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
        adv.OpenProcessToken.restype = wintypes.BOOL
        uenv.GetUserProfileDirectoryW.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        uenv.GetUserProfileDirectoryW.restype = wintypes.BOOL
        tok = wintypes.HANDLE()
        if not adv.OpenProcessToken(k32.GetCurrentProcess(), 0x0008, ctypes.byref(tok)):     # TOKEN_QUERY
            return None
        try:
            size = wintypes.DWORD(0)
            uenv.GetUserProfileDirectoryW(tok, None, ctypes.byref(size))
            buf = ctypes.create_unicode_buffer(max(size.value, 1) + 1)
            if not uenv.GetUserProfileDirectoryW(tok, buf, ctypes.byref(size)):
                return None
            return buf.value or None
        finally:
            k32.CloseHandle(tok)
    except Exception:                                      # noqa: BLE001 -- unknown means no home
        return None


def real_home():
    """-> the account's home as the system records it (POSIX: the password database; Windows: the token's profile
    folder), or None. Never $HOME or another variable."""
    if os.name == "nt":
        return _windows_profile_dir()
    try:
        import pwd
        d = pwd.getpwuid(os.getuid()).pw_dir
    except Exception:                                      # noqa: BLE001
        return None
    return d if isinstance(d, str) and os.path.isabs(d) else None


def gate_hooks_dir():
    """<real home>/.claude/golden-thread/hooks, or None."""
    home = real_home()
    return os.path.join(home, ".claude", "golden-thread", "hooks") if home else None


def _gate_has_terminal(stream):
    """isatty, and on Windows a real console (GetConsoleMode succeeds, so `< NUL` is not one). gt_tty's test, kept here
    so the gate loads no code to decide it."""
    if stream is None:
        return False
    try:
        if not stream.isatty():
            return False
    except (AttributeError, OSError, ValueError):
        return False
    if os.name != "nt":
        return True
    try:
        import ctypes
        import msvcrt
        from ctypes import wintypes
        handle = msvcrt.get_osfhandle(stream.fileno())
        mode = wintypes.DWORD()
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.GetConsoleMode.restype = wintypes.BOOL
        return bool(k32.GetConsoleMode(wintypes.HANDLE(handle), ctypes.byref(mode)))
    except Exception:                                      # noqa: BLE001 -- unknown means no
        return False


def _admin_registry_set():
    """Windows: HKLM\\SOFTWARE\\Policies\\gt\\UnlockPolicy exists (unreadable counts as set). False elsewhere."""
    if os.name != "nt":
        return False
    try:
        import winreg
    except ImportError:
        return True
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Policies\gt") as k:
            winreg.QueryValueEx(k, "UnlockPolicy")
            return True
    except FileNotFoundError:
        return False
    except OSError:
        return True


def gate_unlock_on(unlock_dir):
    """Is gt unlock on for this unlock home? What gt_unlock_policy.enabled_at reads (the admin floor, the two
    `unlock-on` markers, state.json's unlock_on, policy.json's enabled), read here so no code is loaded to decide it.
    A folder or file that is there but cannot be read counts as ON (fail closed); missing counts as off."""
    try:
        if os.name == "nt":
            admin = [os.path.join(os.environ.get("ProgramData") or r"C:\ProgramData", "gt", "unlock-policy.json")]
        elif sys.platform == "darwin":
            admin = ["/Library/Application Support/gt/unlock-policy.json"]
        else:
            admin = ["/etc/gt/unlock-policy.json"]
        if _admin_registry_set():
            return True
        d = os.path.abspath(unlock_dir)
        markers = [os.path.join(d, "unlock-on"),
                   os.path.join(os.path.dirname(d), "." + os.path.basename(d) + "-unlock-on")]
        for path in admin + markers:
            try:
                os.lstat(path)
                return True
            except FileNotFoundError:
                pass
        try:
            names = set(os.listdir(d))
        except FileNotFoundError:
            return False
        if "state.json" in names:
            with open(os.path.join(d, "state.json"), "r", encoding="utf-8") as fh:
                if json.load(fh).get("unlock_on"):
                    return True
        if "policy.json" not in names:
            return False
        with open(os.path.join(d, "policy.json"), "r", encoding="utf-8") as fh:
            return bool(json.load(fh).get("enabled", False))
    except Exception:                                      # noqa: BLE001 -- unreadable: on
        return True


def _gate_file_problem(path, folder=False):
    """None when `path` may be trusted as part of the unlock client: a plain file (or folder), not a link, not empty,
    owned by this account and writable by nobody else (owner and mode checks POSIX only)."""
    import stat as _stat
    try:
        st = os.lstat(path)
    except OSError:
        return "gt unlock is on but its client is not installed (%s)" % shown(path)
    if folder:
        if not _stat.S_ISDIR(st.st_mode):
            return "the unlock client's folder %s is not a plain folder" % shown(path)
    elif not _stat.S_ISREG(st.st_mode):
        return "the unlock client file %s is not a regular file" % shown(path)
    elif st.st_size == 0:
        return "the unlock client file %s is empty" % shown(path)
    if os.name != "nt":
        if st.st_uid != os.getuid():
            return "the unlock client's %s is not owned by this account" % shown(path)
        if st.st_mode & 0o022:
            return "the unlock client's %s can be written by others" % shown(path)
    return None


def _gate_client_trouble(hooks):
    """None, or why the unlock client in `hooks` is not to be run: the folder, the client, every module it imports."""
    import ast
    why = _gate_file_problem(hooks, folder=True)
    if why:
        return why
    seen, todo = set(), ["gt_unlock_client"]
    while todo:
        name = todo.pop()
        path = os.path.join(hooks, name + ".py")
        if name in seen:
            continue
        seen.add(name)
        if name == "gt_unlock_client" or os.path.lexists(path):
            why = _gate_file_problem(path)
            if why:
                return why
        else:
            continue
        try:
            with open(path, "r", encoding="utf-8") as fh:
                tree = ast.parse(fh.read())
        except (OSError, ValueError, SyntaxError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                todo += [x.name.split(".")[0] for x in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                todo.append(node.module.split(".")[0])
    return None


def _gate_step_up(question, home, hooks):
    """-> (yes, why not). gt unlock's step-up for GATE_SCOPE through the hooks folder's own client, run by an isolated
    interpreter with an allowlisted environment, HOME the account's home and cwd the hooks folder. Only the
    authority's "granted" verdict is a yes; no client, a client failing the file checks or no answer is a no."""
    why = _gate_client_trouble(hooks)
    if why:
        return False, why + "; nobody can confirm this"
    env = {k: os.environ[k] for k in GATE_ENV_KEEP if k in os.environ}
    env["HOME"] = home
    if os.name == "nt":
        env["USERPROFILE"] = home
    sys.stderr.write(question + "\nConfirm with gt unlock (Touch ID / Windows Hello)...\n")
    sys.stderr.flush()
    try:
        p = subprocess.run([sys.executable, "-I", "-c", _GATE_UNLOCK_CHILD, hooks, GATE_SCOPE,
                            "gt-schedule: " + question[:280]],
                           stdout=subprocess.PIPE, env=env, cwd=hooks, timeout=300)
        v = json.loads(p.stdout.decode("utf-8", "replace") or "{}")
    except (OSError, ValueError, subprocess.SubprocessError) as ex:
        return False, "gt unlock could not be asked (%s)" % type(ex).__name__
    if p.returncode == 0 and isinstance(v, dict) and v.get("allowed") is True and v.get("code") == "granted":
        return True, ""
    return False, "gt unlock did not confirm it (%s)" % shown(v.get("code") if isinstance(v, dict) else "no answer", 60)


def _gate_typed_code_windows(text, code):
    try:
        import msvcrt
        with open("CONOUT$", "w", encoding="utf-8", newline="\n") as cout:
            while msvcrt.kbhit():
                msvcrt.getwch()
            cout.write(text)
            cout.flush()
            buf, deadline = "", time.monotonic() + GATE_CODE_WAIT_S
            while time.monotonic() < deadline and len(buf) < 64:
                if not msvcrt.kbhit():
                    time.sleep(0.05)
                    continue
                ch = msvcrt.getwch()
                if ch in ("\r", "\n"):
                    break
                buf += ch
            cout.write("\n")
    except (ImportError, OSError, ValueError):
        return False, "this needs a console to show a code on; run it in your own terminal"
    return (buf.strip() == code), "the code did not match; nothing changed"


def _gate_typed_code(question):
    """-> (yes, why not). A random code written to the controlling terminal (/dev/tty, not stdin) must be typed back
    there within GATE_CODE_WAIT_S seconds; typeahead is dropped first. LIMIT: a pty driver can read it and answer."""
    import random
    import select
    code = "%0*d" % (GATE_CODE_DIGITS, random.SystemRandom().randrange(10 ** GATE_CODE_DIGITS))
    text = "%s\nType %s to say yes (anything else is no): " % (question, code)
    if os.name == "nt":
        return _gate_typed_code_windows(text, code)
    try:
        tty = open("/dev/tty", "r+b", buffering=0)
    except OSError:
        return False, "this needs a terminal to show a code on (/dev/tty); run it in your own terminal"
    fd = tty.fileno()
    try:
        try:
            import termios
            termios.tcflush(fd, termios.TCIFLUSH)
        except Exception:                                  # noqa: BLE001 -- not a tty driver: nothing to drop
            pass
        os.write(fd, text.encode("utf-8", "replace"))
        buf, deadline = b"", time.monotonic() + GATE_CODE_WAIT_S
        while b"\n" not in buf and b"\r" not in buf and len(buf) < 256 and time.monotonic() < deadline:
            r, _w, _x = select.select([fd], [], [], 1.0)
            if r:
                chunk = os.read(fd, 64)
                if not chunk:
                    break
                buf += chunk
    except OSError:
        return False, "the terminal could not be read; nothing changed"
    finally:
        tty.close()
    return (buf.decode("utf-8", "replace").strip() == code), "the code did not match; nothing changed"


_PERSON_SAID_YES = set()         # real paths of the interpreters the person has said yes to in THIS process (F5)


def confirm_for(question, *covers):
    """-> (yes, why not): person_confirms(question) for a question about the interpreter(s) `covers`. The yes is void
    when a path's real path is not the one it had when the question was put (a symlink moved while the question
    waited, so what runs would not be what was shown), and it is remembered only for those real paths: the command
    journal then calls a command "confirm" only when it runs one of them (F5), never any other command."""
    before = [os.path.realpath(c) for c in covers]
    yes, why = person_confirms(question)
    if not yes:
        return yes, why
    for c, was in zip(covers, before):
        if os.path.realpath(c) != was:
            return False, ("%s changed while the question was waiting (it was %s); nothing was run or changed"
                           % (shown(c, 200), shown(was, 200)))
    _PERSON_SAID_YES.update(before)
    return True, why


def person_confirms(question):
    """-> (yes, why not). The person gate (see WHAT THIS GATE IS above) for every command that changes what a job
    runs: install (any job), record-interpreter, choose-interpreter when it would write or change the record,
    reconcile's rewrite. No if this file does not run from the account's hooks folder, or there is no terminal on stdin and
    stderr; then gt unlock's step-up when unlock is on for the account, else the typed code."""
    here = os.path.realpath(os.path.dirname(os.path.abspath(__file__)))
    hooks = gate_hooks_dir()
    if not hooks or here != os.path.realpath(hooks):
        return False, ("gt_schedule.py runs from %s, not from gt's hooks folder (%s), so nobody can confirm this"
                       % (shown(here, 200), shown(hooks or "unknown", 200)))
    if not (_gate_has_terminal(sys.stdin) and _gate_has_terminal(sys.stderr)):
        return False, ("this needs you at your own terminal (not Claude's Bash tool, not `!`): run the same command "
                       "there and answer it")
    question = shown(question, GATE_QUESTION_MAX)
    home = real_home()
    try:
        if gate_unlock_on(os.path.join(home, ".claude", "golden-thread", "unlock")):
            return _gate_step_up(question, home, hooks)
        return _gate_typed_code(question)
    except Exception as e:                                 # noqa: BLE001 -- a failed gate is a no
        return False, "the confirmation failed (%s)" % type(e).__name__


def shown(text, cap=300):
    """A path or label from a job file or the record, safe inside a person-gate question: every character that is not
    printable ASCII (escapes, newlines, bidi controls, look-alike letters) is shown escaped (\\uXXXX), and it is cut
    at `cap`."""
    out = []
    for c in str(text):
        o = ord(c)
        out.append(c if 0x20 <= o < 0x7F else ("\\x%02x" % o if o < 0x100 else
                                              "\\u%04x" % o if o < 0x10000 else "\\U%08x" % o))
    s = "".join(out)
    return s if len(s) <= cap else s[:cap] + "..."


def _owner_name(uid):
    try:
        import pwd
        return pwd.getpwuid(uid).pw_name
    except Exception:                                      # noqa: BLE001
        return "uid %s" % uid


def interp_problem(p):
    """P5 L2: None when the interpreter `p` may be put into a job or the record, else why not. It must be an absolute
    path to an executable regular file. On POSIX, along the path as given AND along its real path, every folder and
    the file must be owned by this account or root, and none may be writable by everyone unless it is a sticky
    folder (like /tmp) whose next entry is this account's or root's. LIMIT: a folder writable by its group (Homebrew's
    Cellar is group admin) is accepted: members of that group could change what runs."""
    if not isinstance(p, str) or not p or not os.path.isabs(p):
        return "%s is not an absolute path" % shown(p, 200)
    real = os.path.realpath(p)
    if not (os.path.isfile(real) and os.access(real, os.X_OK)):
        return "%s is not an executable file" % shown(p, 200)
    if os.name == "nt":
        return None
    import stat as _stat
    me = os.getuid()
    for target in (os.path.abspath(p), real):
        parts = target.split("/")
        prev = None
        for i in range(1, len(parts) + 1):
            path = "/".join(parts[:i]) or "/"
            try:
                st = os.lstat(path)
            except OSError:
                return "%s cannot be read" % shown(path, 200)
            if st.st_uid not in (0, me):
                return "%s belongs to %s, not to you or root" % (shown(path, 200), shown(_owner_name(st.st_uid), 40))
            if prev is not None and prev.st_mode & 0o002 and not prev.st_mode & _stat.S_ISVTX:
                return "%s is writable by everyone" % shown(os.path.dirname(path) or "/", 200)
            prev = st
        if not _stat.S_ISLNK(prev.st_mode) and prev.st_mode & 0o002:
            return "%s is writable by everyone" % shown(target, 200)
    return None


def interp_shown(p):
    """How an interpreter is named in a person-gate question: its real path (escaped, see shown) and its owner, and
    the path as given when that differs."""
    real = os.path.realpath(p) if isinstance(p, str) and p else str(p)
    try:
        owner = _owner_name(os.stat(real).st_uid) if os.name != "nt" else None
    except OSError:
        owner = None
    out = shown(real, 300) + (" (owner %s)" % shown(owner, 40) if owner else "")
    if isinstance(p, str) and os.path.abspath(p) != real:
        out += " via " + shown(p, 300)
    return out


def valid_every(minutes):
    """A period every backend keeps exactly: 5..59 minutes dividing the hour (cron's */n restarts each
    hour), or a whole number of hours dividing the day."""
    return isinstance(minutes, int) and not isinstance(minutes, bool) and (
        (5 <= minutes < 60 and 60 % minutes == 0) or minutes in FARM_EVERY_HOURS)


def script_path(job):
    """Where the job's script runs from: the installed hooks dir, except farm-engines and farm-watch, which run from
    the gt-farm folder (the hooks dir when gt-farm put it there)."""
    script = job_row(job)[0]
    if job in INTERVAL_JOBS:
        try:
            import importlib.util
            here = Path(__file__).resolve().parent / "gt_farm_link.py"
            spec = importlib.util.spec_from_file_location("gt_farm_link_sched", str(here))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            found = mod.farm_script(script)
            if found:
                return Path(found)
        except Exception:                                  # noqa: BLE001 -- absent gt-farm is a state
            pass
    return HOOKS / script


def workflow_slug(job):
    """-> the slug of a valid `workflow-<slug>` job name, else None."""
    if isinstance(job, str) and job.startswith(WORKFLOW_PREFIX):
        slug = job[len(WORKFLOW_PREFIX):]
        if WORKFLOW_SLUG.match(slug):
            return slug
    return None


def valid_job(job):
    return job in JOBS or job in INTERVAL_JOBS or workflow_slug(job) is not None


def job_row(job):
    """The (script, hour, minute, weekday, what) row of a static job, or of a dynamic
    workflow-<slug> job. KeyError for anything else, as JOBS[job] always was."""
    if job in JOBS:
        return JOBS[job]
    if job in INTERVAL_JOBS:
        script, _, _, what = INTERVAL_JOBS[job]
        return (script, 0, 0, None, what)
    slug = workflow_slug(job)
    if slug is None:
        raise KeyError(job)
    return ("gt_workflow.py", 8, 0, None, "run the saved workflow %s" % slug)


def benign_exits(job):
    """The exit codes that are a normal outcome for `job` (static table, or the workflow set)."""
    if job in BENIGN_EXITS:
        return BENIGN_EXITS[job]
    if workflow_slug(job) is not None:
        return WORKFLOW_BENIGN
    return {"0"}   # farm-engines too: `engines status` exits 0 whatever it finds


def job_arg(text):
    """argparse type for the `job` positional: a static job or a valid workflow-<slug>."""
    if valid_job(text):
        return text
    if text.startswith(WORKFLOW_PREFIX):
        raise argparse.ArgumentTypeError(
            "%r is not a valid workflow job: the slug must match [a-z][a-z0-9-]{0,47}" % text)
    raise argparse.ArgumentTypeError("invalid job %r (choose from %s, or workflow-<slug>)"
                                     % (text, ", ".join(sorted(JOBS))))


def label_for(job: str) -> str:
    return LABEL_PREFIX + job


def legacy_label_for(job: str) -> str:
    return LEGACY_LABEL_PREFIX + job


def plist_path(job: str, label: str = None) -> Path:
    return AGENTS / ("%s.plist" % (label or label_for(job)))


def legacy_plist_path(job: str) -> Path:
    return plist_path(job, legacy_label_for(job))


def wrapper_path(job: str) -> Path:
    """Windows: the .cmd the job's task runs."""
    return TASKS / ("gt-%s.cmd" % job)


def spec_path(job: str) -> Path:
    """Windows and Linux: the job's arguments and schedule (what the plist holds on macOS)."""
    return TASKS / ("gt-%s.json" % job)


def exit_path(job: str) -> Path:
    """Linux cron route: the last exit code the cron line records."""
    return LOGS / ("%s.exit" % job)


def unit_paths(label: str):
    return SYSTEMD_USER / ("%s.service" % label), SYSTEMD_USER / ("%s.timer" % label)


def _job_files(job):
    """Where this platform keeps a job's description, primary first. A Linux machine may still
    hold the launchd plist 0.20.1 wrote there (it never ran): that counts as installed-and-broken
    until it is re-installed under the new label, so the doctor names it rather than missing it."""
    kind = platform_kind()
    if kind == "windows":
        return [spec_path(job)]
    if kind == "linux":
        return [spec_path(job), legacy_plist_path(job)]
    return [plist_path(job), legacy_plist_path(job)]


def job_file(job: str) -> Path:
    """The file whose presence means the job is on this machine (registered or not -- see
    job_registered). The primary location when there is none."""
    files = _job_files(job)
    return next((f for f in files if f.is_file()), files[0])


def _read_file_doc(path):
    try:
        if path.suffix == ".json":
            return json.loads(path.read_text(encoding="utf-8"))
        with path.open("rb") as fh:
            return plistlib.load(fh)
    except Exception:
        return None


def read_doc(job):
    """The installed job's description -- the plist, or on Windows/Linux the spec -- or None."""
    return _read_file_doc(job_file(job))


def installed_label(job: str) -> str:
    """The label this job is actually installed under: the new one, or the legacy one on a
    machine not yet migrated. The new label when the job is not installed."""
    path = job_file(job)
    if path.suffix == ".plist":
        return path.stem if path.is_file() else label_for(job)
    doc = _read_file_doc(path) if path.is_file() else None
    lab = (doc or {}).get("Label") if isinstance(doc, dict) else None
    return lab if lab in (label_for(job), legacy_label_for(job)) else label_for(job)


def atomic_write(path, data: bytes):
    """Write beside the target, then rename over it. A failed write (EPERM included) leaves
    the old file exactly as it was -- never truncated, never removed (0.20.1)."""
    path = Path(path)
    tmp = path.with_name(".%s.%d.tmp" % (path.name, os.getpid()))
    try:
        with open(str(tmp), "wb") as fh:
            fh.write(data)
        os.replace(str(tmp), str(path))
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _snapshot(paths):
    """{path: bytes or None} -- what to put back when a registration is refused."""
    out = {}
    for p in paths:
        p = Path(p)
        try:
            out[p] = p.read_bytes() if p.is_file() else None
        except OSError:
            out[p] = None
    return out


def _restore(snap):
    for p, data in snap.items():
        try:
            if data is None:
                if p.exists():
                    p.unlink()
            else:
                atomic_write(p, data)
        except OSError:
            pass


def _is_write(args):
    tool = os.path.basename(str(args[0])) if args else ""
    verbs = SCHEDULER_WRITES.get(tool)
    if not verbs:
        return False
    if tool == "launchctl" or tool == "schtasks":
        return len(args) > 1 and str(args[1]).lower() in verbs
    if tool == "crontab":
        return "-l" not in [str(a) for a in args[1:]]       # only `crontab -l` reads
    return any(str(a) in verbs for a in args[1:])          # systemctl --user <verb> ...


# ---- the command journal (F5, 0.23.0; ADR-52) -------------------------------------------------------------------------
# Every command this file launches for a person is written to gt_exec_audit's journal BEFORE it runs and finished after,
# and is refused when the journal cannot be written. The exceptions are the commands that only STOP or REMOVE a job
# (launchctl bootout, systemctl stop/disable, schtasks /delete, crontab -r) and the read-only queries: neither starts
# anything, and a removal must still work when the journal is down. A job's own scheduled firing is launched by the OS
# scheduler, not by this file: what the scheduler will run is journaled when the job is registered (journal_job_command).
class JournalDown(Exception):
    """The command journal could not be written: whatever was about to run does not."""


_AUDIT = [None]
_STOPPING = {"bootout", "unload", "disable", "remove", "stop", "/delete", "/end", "-r", "mask", "daemon-reload"}


def _load_audit():
    """gt_exec_audit by path from this folder (nothing from sys.path). Raises JournalDown."""
    if _AUDIT[0] is None:
        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location(
                "gt_exec_audit_for_schedule", str(Path(__file__).resolve().parent / "gt_exec_audit.py"))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
        except Exception as exc:                           # noqa: BLE001 -- fail closed
            raise JournalDown("the command journal could not load (%s)" % exc.__class__.__name__)
        _AUDIT[0] = mod
    return _AUDIT[0]


def journal_begin(argv, what="gt_schedule"):
    """Write the begin record for `argv` BEFORE it runs. -> (journal module, audit id). Raises JournalDown."""
    try:
        A = _load_audit()
        aid = A.begin("other", {"origin": "gt_schedule"}, "gt-schedule (%s)" % what,
                      {"method": "confirm" if argv and os.path.realpath(str(argv[0])) in _PERSON_SAID_YES
                       else "none", "approver": None},
                      None, [str(a) for a in argv], os.getcwd())
    except JournalDown:
        raise
    except Exception as exc:                               # noqa: BLE001 -- AuditUnavailable, AuditRefused, anything
        raise JournalDown("the command journal is unavailable (%s: %s)" % (exc.__class__.__name__, exc))
    return A, aid


def journal_finish(handle, status, exit_code=None, detail=None):
    """The command has already run, so a journal that fails now is said and the run goes on (as gt_exec_audit says)."""
    try:
        handle[0].finish(handle[1], status, exit_code, detail)
    except Exception as exc:                               # noqa: BLE001
        print("gt-schedule: the command journal could not record the finish of %s (%s)" % (handle[1], exc),
              file=sys.stderr)


def _journaled(args):
    """True when running `args` starts something: a scheduler START or REGISTER verb, or anything that is not a
    scheduler tool at all (an interpreter, a script, sh -c). Not a read-only query, not a stop or a removal."""
    tool = str(args[0]) if args else ""                    # the scheduler tools are named bare; never by another path's basename
    if tool in SCHEDULER_WRITES:
        if not _is_write(args):
            return False
        return not any(str(a).lower() in _STOPPING for a in args[1:])
    return bool(tool) and tool != str(XCODE_SELECT)


def journal_job_command(job, doc, sched=None):
    """Journal the command the scheduler will run for `job` (the doc's ProgramArguments), at registration: a firing is
    the OS scheduler's launch and passes through no code of ours. Raises JournalDown (nothing is registered then)."""
    handle = journal_begin(doc["ProgramArguments"], "scheduled job %s" % job)
    # Finished before the scheduler is asked, so it says only that: the scheduler command's own record (launchctl
    # bootstrap, crontab -, schtasks /Create, systemctl enable) carries whether the registration worked.
    journal_finish(handle, "launched", None, "journaled before registration%s; the scheduler command's own record "
                   "carries the outcome" % (" (to run %s)" % sched if sched else ""))


def _scrubbed_env():
    """The environment an interpreter is probed or preflighted in (5c): what the process has, less everything that
    changes which Python code it loads (PYTHON*) or which toolchain a stub resolves (DEVELOPER_DIR)."""
    return {k: v for k, v in os.environ.items() if not k.upper().startswith("PYTHON") and k != "DEVELOPER_DIR"}


def run(args, timeout=180, input=None, what=None):
    # GT_SCHTASKS_STUB (tests only): a Python script that stands in for schtasks.exe, so the
    # doctor's schedule row can be tested on Windows without touching the real Task Scheduler.
    journal = _journaled(args)
    env = None if args and str(args[0]) in SCHEDULER_WRITES else _scrubbed_env()    # a scheduler tool is not an interpreter
    if args and args[0] == "schtasks" and os.environ.get("GT_SCHTASKS_STUB"):
        args = [sys.executable, os.environ["GT_SCHTASKS_STUB"]] + list(args[1:])
    elif _is_write(args) and sandboxed():
        # The last line of defence: whichever code path got here, a sandbox never changes the
        # real launchd domain, Task Scheduler, systemd user manager or crontab.
        class Refused:
            returncode, stdout = 1, ""
            stderr = ("refused: %s %s from a test/sandbox (%s set) -- the real scheduler is "
                      "never touched from one" % (args[0], " ".join(map(str, args[1:3])),
                                                  "/".join(SANDBOX_MARKERS)))
        return Refused()
    handle = None
    if journal:
        try:
            handle = journal_begin(args, what) if what else journal_begin(args)
        except JournalDown as exc:
            class Down:
                returncode, stdout, stderr = 126, "", "refused: %s; nothing was run" % exc
            return Down()
    try:
        r = subprocess.run([str(a) for a in args], capture_output=True, text=True,
                           timeout=timeout, input=input, env=env)
    except (OSError, subprocess.SubprocessError) as exc:
        if handle:
            journal_finish(handle, "failed", None, "%s: %s" % (exc.__class__.__name__, exc))

        class R:
            returncode, stdout, stderr = 127, "", str(exc)
        return R()
    if handle:
        journal_finish(handle, "ok" if r.returncode == 0 else "failed", r.returncode)
    return r


def _why(r):
    return (getattr(r, "stderr", "") or "").strip() or (getattr(r, "stdout", "") or "").strip() \
        or "exit %s" % getattr(r, "returncode", "?")


def recorded_interpreter():
    """The interpreter install.sh recorded, or None when there is none usable."""
    try:
        p = json.loads(INTERPRETER_RECORD.read_text(encoding="utf-8"))["python"]
    except Exception:
        return None
    return p if os.path.isfile(p) and os.access(p, os.X_OK) else None


def _recorded_path():
    """The path interpreter.json names, usable or not (None when there is no record or it cannot be read)."""
    try:
        p = json.loads(INTERPRETER_RECORD.read_text(encoding="utf-8"))["python"]
    except Exception:
        return None
    return p if isinstance(p, str) and p else None


def recorded_refused():
    """The interpreters the macOS write probe refused, as interpreter.json records them."""
    try:
        r = json.loads(INTERPRETER_RECORD.read_text(encoding="utf-8")).get("refused") or []
    except Exception:
        return []
    return [str(x) for x in r] if isinstance(r, list) else []


refused_interpreters = recorded_refused       # the public name (install.sh, gt_components)


# P5 H2: what a job description names when there is no record. It never runs anything (no such file), and
# do_install refuses before writing one: with no record there is no install.
NO_INTERPRETER = "/nonexistent/gt-no-recorded-interpreter"


def interpreter():
    """The recorded interpreter, which every job runs. P5 H2: never the python running this script (that fallback put
    whatever binary ran `install` into a job); with no record, NO_INTERPRETER."""
    return recorded_interpreter() or NO_INTERPRETER


def domain() -> str:
    return "gui/%d" % os.getuid()


def build_plist(job, vault, repos, hour, minute, weekday, every_min=None, py=None):
    script, _, _, _, _ = job_row(job)
    target = script_path(job)
    args = [py or interpreter(), str(target)]
    if job == "daily":
        # gt_daily needs to be told its vault -- Core rule 2, never inferred -- and which
        # repos count as work. gt_lint_weekly reads vault-config.json itself.
        args += ["--vault", str(vault)]
        for r in repos:
            args += ["--repo", str(r)]
    elif job == "sweep":
        # Both explicit: gt_sweep refuses to guess its vault, and its --path defaults to the
        # cwd, which under launchd is `/` -- a sweep of the whole disk reported as one tree.
        args += ["--vault", str(vault), "--path", str(repos[0])]
    elif job == "reminder":
        # No --vault, deliberately: the job reads the mirror outside CloudStorage.
        args += ["run", "--scheduled"]
    elif workflow_slug(job):
        # No --vault: the saved workflow lives under ~/.claude, not in the vault.
        args += ["run", workflow_slug(job), "--scheduled"]
        if every_min:
            args += ["--every", str(int(every_min))]          # D8 W7: the interval is in the argv
    elif job in INTERVAL_JOBS:
        args += INTERVAL_JOBS[job][1]
    if job in INTERVAL_JOBS:
        when = {"StartInterval": int(every_min or INTERVAL_JOBS[job][2]) * 60}
    elif workflow_slug(job) and every_min:
        when = {"StartInterval": int(every_min) * 60}
    else:
        cal = {"Hour": int(hour), "Minute": int(minute)}
        if weekday is not None:
            cal["Weekday"] = int(weekday)
        when = {"StartCalendarInterval": cal}
    return {
        "Label": label_for(job),
        "ProgramArguments": args,
        "RunAtLoad": False,
        **when,
        "StandardOutPath": str(LOGS / ("%s.out" % job)),
        "StandardErrorPath": str(LOGS / ("%s.err" % job)),
        # PATH is deliberately explicit: a launchd job inherits almost nothing, and `git` not
        # being on PATH is the quiet way this whole thing produces an empty report.
        "EnvironmentVariables": {"PATH": "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:"
                                         "/usr/sbin:/sbin"},
    }


def _launchd_last_exit(label):
    r = run(["launchctl", "print", "%s/%s" % (domain(), label)])
    if r.returncode != 0:
        return None, "not loaded"
    code = None
    for line in r.stdout.splitlines():
        if "last exit code" in line:
            value = line.split("=", 1)[1].strip()
            code = None if value in ("(never exited)", "-") else value
    return code, None


# ---- Windows: Task Scheduler (0.20.1) ---------------------------------------------------------

def _cmd_quote(arg) -> str:
    """One argument for a .cmd line: double-quoted, with % doubled so cmd.exe does not expand
    it as a variable. (A Windows path cannot contain a double quote.)"""
    return '"%s"' % str(arg).replace("%", "%%")


def build_wrapper(doc) -> bytes:
    """The .cmd a job's task runs: the job's command line, output appended to the same .out and
    .err logs the launchd job writes, and the job's exit code as the task's Last Result.
    CRLF: cmd.exe misparses an LF batch file."""
    lines = [
        "@echo off",
        "rem %s -- written by gt_schedule.py; change it with gt_schedule.py, not by hand"
        % doc["Label"],
        # UTF-8 mode: otherwise Windows Python writes cp1252 and dies on the first "→".
        "set PYTHONUTF8=1",
        " ".join(_cmd_quote(a) for a in doc["ProgramArguments"])
        + " >> %s 2>> %s" % (_cmd_quote(doc["StandardOutPath"]),
                             _cmd_quote(doc["StandardErrorPath"])),
        "exit /b %ERRORLEVEL%",
    ]
    return ("\r\n".join(lines) + "\r\n").encode("utf-8")


def schtasks_create_args(job, doc, label=None):
    args = ["schtasks", "/Create", "/F", "/TN", label or label_for(job),
            # Quoted inside the value: a user profile path may hold a space.
            "/TR", '"%s"' % wrapper_path(job)]
    if "StartInterval" in doc:
        mins = int(doc["StartInterval"]) // 60
        if mins % 60 == 0 and mins < 1440:
            args = args + ["/SC", "HOURLY", "/MO", str(mins // 60)]
        else:
            args = args + (["/SC", "MINUTE", "/MO", str(mins)] if mins < 1440 else ["/SC", "DAILY"])
        if workflow_slug(job):
            # D8 review round 1: the first run is one period from now, not at once (the start defaults to now)
            first = datetime.datetime.now() + datetime.timedelta(minutes=mins)
            args += ["/ST", first.strftime("%H:%M")]
        return args
    when = doc["StartCalendarInterval"]
    if "Weekday" in when:
        args += ["/SC", "WEEKLY", "/D", SCHTASKS_DAYS[int(when["Weekday"]) % 8]]
    else:
        args += ["/SC", "DAILY"]
    return args + ["/ST", "%02d:%02d" % (when["Hour"], when["Minute"])]


def schtasks_query(job, label=None):
    """Task Scheduler's own record of the task as {field: value}, or None when it has none."""
    r = run(["schtasks", "/Query", "/TN", label or label_for(job), "/V", "/FO", "LIST"])
    if r.returncode != 0:
        return None
    info = {}
    for line in r.stdout.splitlines():
        key, sep, value = line.partition(":")
        if sep:
            info.setdefault(key.strip(), value.strip())
    return info


def _schtasks_last_exit(job, label=None):
    info = schtasks_query(job, label)
    if info is None:
        return None, "not registered with Task Scheduler"
    code = info.get("Last Result", "")
    if code in ("", SCHTASKS_NEVER_RAN, SCHTASKS_RUNNING) \
            or info.get("Status", "").lower() == "running":
        return None, None
    return code, None


# ---- Linux: systemd --user timer, or a tagged crontab line (0.20.1) ---------------------------

def _systemd_quote(arg) -> str:
    """One ExecStart argument: double-quoted with systemd's escapes; % and $ doubled so neither
    a specifier nor a variable is expanded."""
    s = str(arg).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$")
    return '"%s"' % s


def build_units(doc):
    """-> (service text, timer text) for one job."""
    when = doc.get("StartCalendarInterval")
    path = (doc.get("EnvironmentVariables") or {}).get("PATH", "/usr/bin:/bin")
    service = "\n".join([
        "# %s -- written by gt_schedule.py; change it with gt_schedule.py, not by hand"
        % doc["Label"],
        "[Unit]",
        "Description=Golden Thread scheduled job %s" % doc["Label"],
        "",
        "[Service]",
        "Type=oneshot",
        "Environment=%s" % _systemd_quote("PATH=%s" % path),
        "ExecStart=%s" % " ".join(_systemd_quote(a) for a in doc["ProgramArguments"]),
        "StandardOutput=append:%s" % doc["StandardOutPath"],
        "StandardError=append:%s" % doc["StandardErrorPath"],
        ""])
    if when is None and "gt-workflow-" in doc["Label"]:
        # A workflow interval job (D8 review round 1): its first run is one period after the timer starts (at
        # install, and after each boot), never at install itself -- `enable --now` with OnBootSec would fire at
        # once on a machine that booted more than five minutes ago, and the install says the workflow was not run.
        mins = int(doc["StartInterval"]) // 60
        trigger = ["OnActiveSec=%dmin" % mins, "OnUnitActiveSec=%dmin" % mins]
    elif when is None:
        # An interval job: first run five minutes after boot (or at once when that has passed), then
        # one period after each run.
        trigger = ["OnBootSec=5min", "OnUnitActiveSec=%dmin" % (int(doc["StartInterval"]) // 60)]
    else:
        day = ("%s " % SYSTEMD_DAYS[int(when["Weekday"]) % 8]) if "Weekday" in when else ""
        trigger = ["OnCalendar=%s*-*-* %02d:%02d:00" % (day, int(when["Hour"]), int(when["Minute"])),
                   "Persistent=true"]
    timer = "\n".join([
        "# %s -- written by gt_schedule.py; change it with gt_schedule.py, not by hand"
        % doc["Label"],
        "[Unit]",
        "Description=Golden Thread schedule for %s" % doc["Label"],
        "",
        "[Timer]",
        *trigger,
        "",
        "[Install]",
        "WantedBy=timers.target",
        ""])
    return service, timer


def _shell_command(job, doc):
    """The job as one sh command line: PATH set, output appended, exit code recorded."""
    path = (doc.get("EnvironmentVariables") or {}).get("PATH", "/usr/bin:/bin")
    return ("PATH=%s %s >> %s 2>> %s; echo $? > %s"
            % (shlex.quote(path), " ".join(shlex.quote(str(a)) for a in doc["ProgramArguments"]),
               shlex.quote(doc["StandardOutPath"]), shlex.quote(doc["StandardErrorPath"]),
               shlex.quote(str(exit_path(job)))))


def cron_line(job, doc):
    if "StartInterval" in doc:
        mins = int(doc["StartInterval"]) // 60
        fields = "*/%d * * * *" % mins if mins < 60 else "0 */%d * * *" % (mins // 60)
        return "%s %s %s%s" % (fields, _shell_command(job, doc).replace("%", "\\%"),
                               CRON_TAG, doc["Label"])
    when = doc["StartCalendarInterval"]
    dow = str(int(when["Weekday"]) % 7) if "Weekday" in when else "*"
    # % is a newline in a crontab command unless escaped.
    return "%d %d * * %s %s %s%s" % (int(when["Minute"]), int(when["Hour"]), dow,
                                     _shell_command(job, doc).replace("%", "\\%"),
                                     CRON_TAG, doc["Label"])


def _is_our_cron_line(line, label):
    return line.rstrip().endswith(CRON_TAG + label)


def linux_backend():
    """-> ("systemd" | "cron" | None, why none). GT_SCHEDULE_BACKEND forces one."""
    forced = os.environ.get("GT_SCHEDULE_BACKEND", "").strip()
    if forced in ("systemd", "cron"):
        return forced, None
    why = []
    if shutil.which("systemctl"):
        r = run(["systemctl", "--user", "show-environment"], timeout=30)
        if r.returncode == 0:
            return "systemd", None
        why.append("systemctl --user has no user manager to talk to (%s)"
                   % _why(r).splitlines()[0])
    else:
        why.append("no systemctl")
    if shutil.which("crontab"):
        return "cron", None
    why.append("no crontab")
    return None, "; ".join(why)


def _crontab_read():
    """-> (lines, None) or (None, why). No crontab at all is an empty one."""
    r = run(["crontab", "-l"], timeout=30)
    if r.returncode == 0:
        return r.stdout.splitlines(), None
    if "no crontab" in (r.stderr + r.stdout).lower():
        return [], None
    return None, _why(r)


def _crontab_write(lines, old_text):
    """Replace the crontab, backing the old one up first. -> None or why it was refused."""
    backups = LOGS / "backups"
    try:
        backups.mkdir(parents=True, exist_ok=True)
        (backups / ("crontab.%s.gt-schedule" % time.strftime("%Y%m%d_%H%M%S"))).write_bytes(
            old_text.encode("utf-8"))
    except OSError:
        pass
    body = "\n".join(lines) + "\n" if lines else ""
    r = run(["crontab", "-"], timeout=30, input=body)
    return None if r.returncode == 0 else _why(r)


def _cron_set(job, label, line):
    """Put `line` in as the only line tagged for `label` (None: take them all out).
    -> (changed, why refused or None)."""
    old, why = _crontab_read()
    if old is None:
        return False, "crontab -l failed: %s" % why
    keep = [l for l in old if not _is_our_cron_line(l, label)]
    new = keep + ([line] if line else [])
    if new == old:
        return False, None
    why = _crontab_write(new, "\n".join(old) + ("\n" if old else ""))
    return (why is None), (None if why is None else "crontab refused the update: %s" % why)


def _systemd_register(job, doc):
    """Write the units, reload, enable the timer. -> None, or why it was refused (the unit files
    are then put back as they were)."""
    label = doc["Label"]
    svc, tmr = unit_paths(label)
    snap = _snapshot([svc, tmr])
    service, timer = build_units(doc)
    try:
        SYSTEMD_USER.mkdir(parents=True, exist_ok=True)
        atomic_write(svc, service.encode("utf-8"))
        atomic_write(tmr, timer.encode("utf-8"))
    except OSError as exc:
        _restore(snap)
        return "could not write %s (%s)" % (SYSTEMD_USER, exc)
    r = run(["systemctl", "--user", "daemon-reload"], timeout=60)
    if r.returncode == 0:
        r = run(["systemctl", "--user", "enable", "--now", "%s.timer" % label], timeout=60)
    if r.returncode != 0:
        _restore(snap)
        run(["systemctl", "--user", "daemon-reload"], timeout=60)
        return "systemctl --user refused it: %s" % _why(r)
    return None


def _systemd_unregister(label):
    """-> (did [str], problems [str])."""
    did, problems = [], []
    svc, tmr = unit_paths(label)
    present = svc.is_file() or tmr.is_file()
    enabled = run(["systemctl", "--user", "is-enabled", "%s.timer" % label], timeout=30)
    if enabled.returncode == 0:
        r = run(["systemctl", "--user", "disable", "--now", "%s.timer" % label], timeout=60)
        if r.returncode == 0:
            did.append("disabled the systemd --user timer %s.timer" % label)
        else:
            problems.append("systemctl --user disable %s.timer failed: %s" % (label, _why(r)))
    for p in (svc, tmr):
        if p.is_file():
            try:
                p.unlink()
                did.append("deleted %s" % p)
            except OSError as exc:
                problems.append("could not delete %s (%s)" % (p, exc))
    if present:
        run(["systemctl", "--user", "daemon-reload"], timeout=60)
    return did, problems


def _systemd_last_exit(label):
    r = run(["systemctl", "--user", "show", "%s.service" % label, "-p", "ExecMainStatus",
             "-p", "ExecMainStartTimestampMonotonic", "-p", "LoadState"], timeout=30)
    if r.returncode != 0:
        return None, "systemctl --user show failed (%s)" % _why(r).splitlines()[0]
    info = dict(l.split("=", 1) for l in r.stdout.splitlines() if "=" in l)
    if info.get("LoadState") == "not-found":
        return None, "not loaded by systemd --user"
    if info.get("ExecMainStartTimestampMonotonic", "0") in ("", "0"):
        return None, None
    return info.get("ExecMainStatus") or None, None


def _cron_last_exit(job):
    try:
        v = exit_path(job).read_text(encoding="utf-8").strip()
        return (v or None), None
    except OSError:
        return None, None


def _linux_last_exit(job):
    path = job_file(job)
    if path.suffix == ".plist":
        return None, "a launchd plist an earlier gt wrote; Linux has no launchd, so it never ran"
    doc = read_doc(job) or {}
    if doc.get("Backend") == "cron":
        return _cron_last_exit(job)
    return _systemd_last_exit(installed_label(job))


def last_exit(job):
    """(last exit code or None, why it is unknown or None) from the job's scheduler."""
    kind = platform_kind()
    if kind == "windows":
        return _schtasks_last_exit(job, installed_label(job))
    if kind == "linux":
        return _linux_last_exit(job)
    return _launchd_last_exit(installed_label(job))


def job_registered(job):
    """Does the SCHEDULER itself have this job? True / False, or None when it cannot be asked
    honestly -- a test/sandbox, or a HOME that is not the account's own (launchd, the systemd
    user manager, crontab and Task Scheduler answer for the real user whatever HOME says)."""
    kind = platform_kind()
    label = installed_label(job)
    if kind == "windows":
        if sandboxed() and not os.environ.get("GT_SCHTASKS_STUB"):
            return None
        return schtasks_query(job, label) is not None
    if kind == "linux":
        path = job_file(job)
        if path.suffix == ".plist":
            return False if path.is_file() else None
        if not _is_real_home():
            return None
        doc = read_doc(job) or {}
        if not doc:
            return False
        if doc.get("Backend") == "cron":
            lines, _why_ = _crontab_read()
            return None if lines is None else any(_is_our_cron_line(l, label) for l in lines)
        if not shutil.which("systemctl"):
            return None
        r = run(["systemctl", "--user", "is-enabled", "%s.timer" % label], timeout=30)
        if r.returncode == 0:
            return True
        out = (r.stdout + r.stderr).lower()
        if "failed to connect" in out or r.returncode == 127:
            return None
        return False
    if not _is_real_home():
        return None
    return run(["launchctl", "print", "%s/%s" % (domain(), label)]).returncode == 0


def job_args(job):
    """The installed job's command line (interpreter first), or None. Platform-neutral, for
    gt_doctor: it must not open a plist on Windows."""
    doc = read_doc(job)
    try:
        return [str(a) for a in doc["ProgramArguments"]]
    except Exception:
        return None


def write_task_files(job, doc):
    """Windows: the wrapper first, then the spec -- the spec is what marks a job installed."""
    TASKS.mkdir(parents=True, exist_ok=True)
    atomic_write(wrapper_path(job), build_wrapper(doc))
    write_spec(job, doc)


def write_spec(job, doc):
    TASKS.mkdir(parents=True, exist_ok=True)
    atomic_write(spec_path(job), (json.dumps(doc, indent=1, sort_keys=True) + "\n")
                 .encode("utf-8"))


def _schedule_on_windows(job, doc, prove=True):
    """Register the task, run it once, read Task Scheduler's Last Result. -> (code, error).
    A refused /Create puts the wrapper and spec back as they were: the job is NOT installed."""
    snap = _snapshot([wrapper_path(job), spec_path(job)])
    write_task_files(job, doc)
    r = run(schtasks_create_args(job, doc))
    if r.returncode != 0:
        _restore(snap)
        return None, CREATE_REFUSED % (label_for(job), _why(r))
    print("gt-schedule: wrote %s" % wrapper_path(job))
    if not prove:
        return None, None
    before = (schtasks_query(job) or {}).get("Last Run Time")
    r = run(["schtasks", "/Run", "/TN", label_for(job)])
    if r.returncode != 0:
        return None, "schtasks /Run failed: %s" % _why(r)
    code, started = None, False
    for _ in range(PROOF_WAIT):
        time.sleep(1)
        info = schtasks_query(job) or {}
        if info.get("Last Run Time") == before:
            continue
        started = True
        code, _why_ = _schtasks_last_exit(job)
        if code is not None:
            break
    if not started:
        # The task is per user and "interactive only" -- the same terms as a launchd agent in
        # the gui domain: it runs while the user is logged on at the desktop. From an SSH or
        # service session /Run is accepted and nothing starts.
        return None, NOT_STARTED
    return code, None


NOT_STARTED = ("Task Scheduler accepted the run but did not start the task. gt's tasks run only "
               "while you are logged on at the desktop (an SSH or service session does not "
               "count), as launchd runs gt's jobs only while you are logged in. The task is "
               "registered; log on and prove it with: gt_schedule.py check %s")
CREATE_REFUSED = ("NOT INSTALLED — schtasks /Create refused %s: %s. Nothing was registered and "
                  "no job file was kept.")


PROOF_WAIT = 60      # seconds to wait for the proof run (launchd: 30)


def _report_proof(job, code, sched, how):
    if code is not None and code in benign_exits(job):
        print("gt-schedule: %s installed and PROVEN through %s — runs at %s, last exit %s"
              % (label_for(job), how, sched, code))
        return OK
    print("gt-schedule: installed but the proof run %s. Read %s and %s — a job that "
          "installs and never works is what this check exists to catch. Roll back with: "
          "gt_schedule.py remove %s"
          % ("reported no result" if code is None else "exited %s" % code,
             LOGS / ("%s.err" % job), LOGS / ("%s.out" % job), job), file=sys.stderr)
    return PROBLEM


def _report_registered(job, sched, how):
    """A workflow job's success line: registered and preflighted, NOT run (see the docstring).
    A scheduler that says it does not have the job after all rolls the install back."""
    if job_registered(job) is False:
        did, problems = _remove_job(job)
        print("gt-schedule: NOT INSTALLED — %s did not report %s as registered; it was taken "
              "out again." % (how, label_for(job)), file=sys.stderr)
        return PROBLEM
    print("gt-schedule: %s installed — runs %s%s. Proof: registered with %s and `gt_workflow.py "
          "check` passed; the workflow itself was NOT run (it may call real services). Last "
          "exit is unknown until its first scheduled run." % (
              label_for(job), sched if sched.startswith("every") else "at " + sched,
              " (the first run is within one period from now, not at install)" if sched.startswith("every") else "",
              how))
    return OK


def _install_linux(job, doc, sched, prove=True):
    be, why = linux_backend()
    if be is None:
        print("gt-schedule: NOT INSTALLED — this Linux machine has no scheduler gt can use (%s). "
              "Install cron, or run under a systemd user session, then re-run." % why,
              file=sys.stderr)
        return PROBLEM
    doc["Backend"] = be
    label = doc["Label"]
    snap = _snapshot([spec_path(job)])
    try:
        write_spec(job, doc)
    except OSError as exc:
        print("gt-schedule: NOT INSTALLED — could not write %s (%s)" % (spec_path(job), exc),
              file=sys.stderr)
        return PROBLEM
    if be == "systemd":
        err = _systemd_register(job, doc)
    else:
        changed, err = _cron_set(job, label, cron_line(job, doc))
    if err:
        _restore(snap)
        print("gt-schedule: NOT INSTALLED — %s. Nothing was registered and no job file was kept."
              % err, file=sys.stderr)
        return PROBLEM
    print("gt-schedule: registered %s (%s)" % (label, "systemd --user timer" if be == "systemd"
                                               else "crontab line"))
    _remove_legacy(job)
    if not prove:
        return _report_registered(job, sched, "systemd --user" if be == "systemd"
                                  else "the crontab line")
    # THE SELF-PROOF, through the scheduler where there is one.
    if be == "systemd":
        run(["systemctl", "--user", "start", "%s.service" % label], timeout=max(PROOF_WAIT, 60) * 5)
        code, _w = _systemd_last_exit(label)
        return _report_proof(job, code, sched, "systemd --user")
    try:
        exit_path(job).unlink()
    except OSError:
        pass
    run(["sh", "-c", _shell_command(job, doc)], timeout=max(PROOF_WAIT, 60) * 5)
    code, _w = _cron_last_exit(job)
    return _report_proof(job, code, sched, "the crontab line's own command")


def do_install(a) -> int:
    job = a.job
    if not valid_job(job):
        print("gt-schedule: %r is not a job (static jobs: %s; or workflow-<slug>, slug "
              "[a-z][a-z0-9-]{0,47})" % (job, ", ".join(sorted(JOBS))), file=sys.stderr)
        return USAGE
    slug = workflow_slug(job)
    weekday = getattr(a, "weekday", None)
    every = getattr(a, "every", None)
    if every is not None and job not in INTERVAL_JOBS and slug is None:
        print("gt-schedule: --every is only for interval jobs and workflow-<slug> jobs; %s runs at a clock "
              "time (--hour, --minute)" % job, file=sys.stderr)
        return USAGE
    if every is not None and slug is not None:
        if every not in WORKFLOW_EVERY:
            print("gt-schedule: a workflow job runs every 15, 30 or 60 minutes, not %s" % every, file=sys.stderr)
            return USAGE
        if a.hour is not None or a.minute is not None or weekday is not None:
            print("gt-schedule: --every runs %s on a period: give no --hour, --minute or --weekday" % job,
                  file=sys.stderr)
            return USAGE
    if job in INTERVAL_JOBS:
        if a.hour is not None or a.minute is not None or weekday is not None:
            print("gt-schedule: %s runs on a period, not a clock time: use --every MINUTES, not "
                  "--hour, --minute or --weekday" % job, file=sys.stderr)
            return USAGE
        every = INTERVAL_JOBS[job][2] if every is None else every
        if not valid_every(every):
            print("gt-schedule: --every %s is not a period every scheduler keeps exactly: 5, 10, "
                  "12, 15, 20, 30 minutes, or 60, 120, 180, 240, 360, 480, 720, 1440" % every,
                  file=sys.stderr)
            return USAGE
    if weekday is not None:
        if slug is None:
            print("gt-schedule: --weekday is only for workflow-<slug> jobs; %s runs on its own "
                  "fixed schedule" % job, file=sys.stderr)
            return USAGE
        if not 0 <= weekday <= 7:
            print("gt-schedule: --weekday must be 0..7 (0 or 7 = Sunday, 1 = Monday ... "
                  "6 = Saturday)", file=sys.stderr)
            return USAGE
    script, dh, dm, dw, _ = job_row(job)
    if slug is not None:
        dw = weekday            # None = a daily job
    target = script_path(job)
    if not target.is_file():
        print("gt-schedule: CANNOT INSTALL — %s is not in %s. Run install.sh first: the job "
              "must run from OUTSIDE CloudStorage, so it runs the installed copy, not the "
              "release tree." % (script, target.parent), file=sys.stderr)
        return PROBLEM

    vault = Path(a.vault).expanduser() if a.vault else None
    if job in ("daily", "sweep") and not vault:
        print("gt-schedule: --vault is required for the %s job" % job, file=sys.stderr)
        return USAGE
    if job == "sweep" and len(a.repo) != 1:
        print("gt-schedule: the sweep job takes exactly one --repo (the tree it sweeps)",
              file=sys.stderr)
        return USAGE

    # Every job outlives the session and runs on its own, so installing ANY job is the person's yes, asked here, once
    # (D8 W7 for workflow jobs; P5 H2 for the static and farm jobs, which until then had no gate and ran whatever
    # interpreter() named). The interpreter is the recorded one, never the python running this script, and it must
    # pass interp_problem. The question names the job, its schedule, the interpreter and the script. Asked BEFORE any
    # preflight, because a preflight runs that interpreter. No flag skips it; `remove` needs none (it only narrows).
    py = recorded_interpreter()
    if not py:
        print("gt-schedule: CANNOT INSTALL -- there is no recorded interpreter for the jobs. Run install.sh, or "
              "`gt_schedule.py record-interpreter /usr/bin/python3` at your own terminal", file=sys.stderr)
        return PROBLEM
    bad = interp_problem(py)
    if bad:
        print("gt-schedule: CANNOT INSTALL -- the recorded interpreter is not safe to schedule: %s" % bad,
              file=sys.stderr)
        return PROBLEM
    when_q = ("every %s minutes" % every) if every is not None else "at a set time"
    question = ("Install the job %s (%s), which runs on its own until you remove it? It runs %s with %s"
                % (shown(job, 80), when_q, interp_shown(py), shown(str(target), 300)))
    if vault is not None and job in ("daily", "sweep"):
        question += ", on the vault %s" % shown(str(vault), 300)
    if getattr(a, "replaces", None):
        # 0.23.0: a label migration asks through this same gate, and says what it replaces.
        question += ". It replaces the job still under the old label %s, which is then removed" % shown(a.replaces, 120)
    yes, why = confirm_for(question, py)
    if not yes:
        how = ("run gt_workflow.py schedule %s there" % slug) if slug is not None else \
            ("run gt_schedule.py install %s there" % job)
        print("gt-schedule: refused -- installing %s needs you at your own terminal (%s): %s"
              % (job, how, why), file=sys.stderr)
        return USAGE

    # Prove the job can actually do its work BEFORE scheduling it. Installing a job that
    # cannot run is how a scheduler becomes a thing nobody trusts.
    if job in ("daily", "sweep"):
        # gt_sweep --check matters more than it looks: its members resolve their rules from
        # packs/ beside the release, so a copy that cannot find them reports "could not run"
        # on every tree. Better refused here than proven broken after it is scheduled.
        extra = (sum((["--repo", str(r)] for r in a.repo), []) if job == "daily"
                 else ["--path", str(a.repo[0])])
        pre = run([py, str(target), "--vault", str(vault),
                   *extra, "--check"])
        if pre.returncode != 0:
            print(pre.stdout + pre.stderr, file=sys.stderr)
            print("gt-schedule: CANNOT INSTALL — the job's own --check failed, so scheduling "
                  "it would schedule a job that does nothing", file=sys.stderr)
            return PROBLEM

    if slug is not None:
        # A workflow may call real services and write real things, so installing it never
        # runs it: the proof is its own preflight (before scheduling) plus the scheduler
        # having it registered (after).
        # D8 W7: `--for-schedule` exits 3 when it cannot run on its own (with --every: when the strict
        # unattended rule refuses it), so a workflow that would refuse every tick is never installed.
        check = ["check", slug, "--for-schedule"] + (["--every", str(every)] if every is not None else [])
        pre = run([py, str(target)] + check)
        if pre.returncode != 0:
            print(pre.stdout + pre.stderr, file=sys.stderr)
            print("gt-schedule: CANNOT INSTALL — `gt_workflow.py %s` failed, so scheduling "
                  "it would schedule a workflow that cannot run on its own" % " ".join(check), file=sys.stderr)
            return PROBLEM

    if job == "reminder":
        # Refresh the mirror from THIS terminal (which can read the vault), then the job's own
        # preflight: a mirror, at least one channel on, each enabled channel configured.
        if vault:
            mir = run([py, str(target), "mirror", "--vault", str(vault)])
            print((mir.stdout + mir.stderr).strip())
        pre = run([py, str(target), "run", "--check"])
        if pre.returncode != 0:
            print(pre.stdout + pre.stderr, file=sys.stderr)
            print("gt-schedule: CANNOT INSTALL — the reminder preflight failed, so scheduling "
                  "it would schedule a job that sends nothing", file=sys.stderr)
            return PROBLEM

    LOGS.mkdir(parents=True, exist_ok=True)
    doc = build_plist(job, vault, a.repo, a.hour if a.hour is not None else dh,
                      a.minute if a.minute is not None else dm, dw, every_min=every, py=py)
    if "StartInterval" in doc:
        sched = "every %d min" % (int(doc["StartInterval"]) // 60)
    else:
        when = doc["StartCalendarInterval"]
        sched = "%02d:%02d" % (when["Hour"], when["Minute"])
        if "Weekday" in when:
            sched += " weekday %d" % when["Weekday"]

    try:
        journal_job_command(job, doc, sched)               # F5: what the scheduler will run is journaled first
    except JournalDown as exc:
        print("gt-schedule: NOT INSTALLED -- %s; nothing was registered" % exc, file=sys.stderr)
        return PROBLEM
    kind = platform_kind()
    if kind == "linux":
        return _install_linux(job, doc, sched, prove=slug is None)

    if kind == "windows":
        # The same proof through Task Scheduler (0.20.1): register, run once, read the task's
        # own Last Result. A task that never reports one within the wait is NOT proven.
        code, err = _schedule_on_windows(job, doc, prove=slug is None)
        if err == NOT_STARTED:
            _remove_legacy(job)
            print("gt-schedule: %s is installed but NOT PROVEN. %s" % (label_for(job), err % job),
                  file=sys.stderr)
            return PROBLEM
        if err:
            print("gt-schedule: %s" % err, file=sys.stderr)
            return PROBLEM
        _remove_legacy(job)
        if slug is not None:
            return _report_registered(job, sched, "Task Scheduler")
        if code is not None and code in benign_exits(job):
            print("gt-schedule: %s installed and PROVEN through Task Scheduler — runs at %s, "
                  "last result %s" % (label_for(job), sched, code))
            return OK
        print("gt-schedule: installed but the proof run %s. Read %s and %s — a job that "
              "installs and never works is what this check exists to catch. Roll back with: "
              "gt_schedule.py remove %s"
              % ("reported no result within %ds" % PROOF_WAIT if code is None
                 else "exited %s" % code,
                 LOGS / ("%s.err" % job), LOGS / ("%s.out" % job), job), file=sys.stderr)
        return PROBLEM

    AGENTS.mkdir(parents=True, exist_ok=True)
    path = plist_path(job)
    snap = _snapshot([path])
    atomic_write(path, plistlib.dumps(doc))

    run(["launchctl", "bootout", "%s/%s" % (domain(), label_for(job))])   # idempotent
    r = run(["launchctl", "bootstrap", domain(), str(path)])
    if r.returncode != 0:
        # NOT installed: the plist goes back to what it was (gone, or the previous job, which is
        # loaded again) so neither `list` nor the doctor reports a job launchd does not have.
        _restore(snap)
        again = ""
        if snap[path] is not None:
            rr = run(["launchctl", "bootstrap", domain(), str(path)])
            again = (" The previous job is back in place%s."
                     % ("" if rr.returncode == 0 else ", but launchd refused to load it again too"))
        print("gt-schedule: NOT INSTALLED — launchctl bootstrap refused %s: %s.%s"
              % (label_for(job), _why(r), again or " No plist was kept."), file=sys.stderr)
        return PROBLEM
    print("gt-schedule: wrote %s" % path)
    _remove_legacy(job)
    if slug is not None:
        return _report_registered(job, sched, "launchd")

    # THE SELF-PROOF. A terminal run proves nothing on this Mac; the job must be exercised
    # through launchd and its own exit code read back.
    run(["launchctl", "kickstart", "-k", "%s/%s" % (domain(), label_for(job))])
    for _ in range(30):
        time.sleep(1)
        code, why = last_exit(job)
        if code is not None:
            break
    else:
        code, why = last_exit(job)

    if code is None or code in benign_exits(job):
        print("gt-schedule: %s installed and PROVEN through launchd — runs at %s, last exit "
              "%s" % (label_for(job), sched, code if code is not None else "0"))
        return OK
    print("gt-schedule: installed but the proof run exited %s. Read %s and %s — a job that "
          "installs and never works is what this check exists to catch. Roll back with: "
          "gt_schedule.py remove %s"
          % (code, LOGS / ("%s.err" % job), LOGS / ("%s.out" % job), job), file=sys.stderr)
    return PROBLEM


def job_status(job):
    """-> (last exit code or None, [problem, ...]) for one job. Empty list = healthy.

    Shared by `check` and gt_doctor's `schedule` check, so the doctor judges a job with the
    same BENIGN_EXITS knowledge rather than a second copy of it that drifts (2026-09-28)."""
    problems = []
    kind = platform_kind()
    script = job_row(job)[0]
    if kind == "windows":
        if not spec_path(job).is_file():
            problems.append("no task file at %s" % spec_path(job))
        if not wrapper_path(job).is_file():
            problems.append("no wrapper at %s" % wrapper_path(job))
        code, why = last_exit(job)
        if why:
            problems.append("Task Scheduler does not have it (%s)" % why)
        elif code is not None and code not in benign_exits(job):
            problems.append("last result = %s (see %s)" % (code, LOGS / ("%s.err" % job)))
        if not script_path(job).is_file():
            problems.append("%s is missing from %s" % (script, script_path(job).parent))
        return code, problems
    if kind == "linux":
        path = job_file(job)
        if not path.is_file():
            problems.append("no job file at %s" % path)
        code, why = last_exit(job)
        if why:
            problems.append("%s — it never runs. Re-run install.sh (it converts it) or: "
                            "gt_schedule.py install %s ..." % (why, job))
        elif job_registered(job) is False:
            problems.append("%s is on disk but the scheduler does not have it registered — it "
                            "never runs. Re-install it: gt_schedule.py install %s ..."
                            % (path, job))
        elif code is not None and code not in benign_exits(job):
            problems.append("last exit code = %s (see %s)" % (code, LOGS / ("%s.err" % job)))
        if not script_path(job).is_file():
            problems.append("%s is missing from %s" % (script, script_path(job).parent))
        return code, problems
    path = job_file(job)
    if not path.is_file():
        problems.append("no plist at %s" % path)
    code, why = last_exit(job)
    if why:
        problems.append("launchd does not have it loaded (%s)" % why)
    elif job_registered(job) is False:
        problems.append("%s is on disk but launchd does not have it loaded — it never runs"
                        % path)
    elif code is not None and code not in benign_exits(job):
        # Read the error path out of the INSTALLED plist rather than guessing it: a job
        # installed by hand may log somewhere else entirely, and pointing someone at a file
        # that does not exist is worse than not pointing at all.
        err = LOGS / ("%s.err" % job)
        try:
            with path.open("rb") as fh:
                err = plistlib.load(fh).get("StandardErrorPath", str(err))
        except Exception:
            pass
        problems.append("last exit code = %s (see %s)" % (code, err))
        cause = privacy_cause(job, err)
        if cause:
            problems.append(cause)
    if not script_path(job).is_file():
        problems.append("%s is missing from %s" % (script, script_path(job).parent))
    return code, problems


_EPERM = __import__("re").compile(
    r"PermissionError: \[Errno 1\] Operation not permitted: '([^']+)'")


def privacy_cause(job, err_path):
    """A job that died with EPERM on a cloud-storage path was blocked by macOS privacy (TCC),
    not by a bug: name the interpreter that needs access and the folder (0.19.1)."""
    try:
        tail = Path(err_path).read_text(encoding="utf-8", errors="replace")[-20000:]
    except OSError:
        return None
    hits = [m.group(1) for m in _EPERM.finditer(tail) if "/Library/CloudStorage/" in m.group(1)]
    if not hits:
        return None
    head, _, rest = hits[-1].partition("/Library/CloudStorage/")
    folder = head + "/Library/CloudStorage/" + rest.split("/", 1)[0]
    args = job_args(job)
    python = args[0] if args else "the job's interpreter"
    return ("macOS privacy blocked %s from %s (EPERM): give that interpreter Full Disk "
            "Access in System Settings > Privacy & Security, or re-run install.sh so every "
            "job uses the one recorded interpreter" % (python, folder))


def installed_jobs():
    """Jobs on this machine (a plist, or a spec on Windows/Linux -- whether the scheduler has
    them is job_registered's question, and job_status names one it does not). A job never
    installed is a choice, not a fault."""
    return ([job for job in sorted(JOBS) if job_file(job).is_file()]
            + [j for j in _dynamic_job_names() if job_file(j).is_file()])


def _dynamic_job_names():
    """workflow-<slug> jobs with a file on this platform: the LaunchAgents dir on macOS, the
    jobs dir (spec) on Windows and Linux. Names that are not a valid slug are ignored."""
    kind = platform_kind()
    if kind == "macos":
        base, pattern, strip = AGENTS, "%s%s*.plist" % (LABEL_PREFIX, WORKFLOW_PREFIX), \
            (len(LABEL_PREFIX), len(".plist"))
    else:
        base, pattern, strip = TASKS, "gt-%s*.json" % WORKFLOW_PREFIX, (len("gt-"), len(".json"))
    try:
        names = [f.name[strip[0]:-strip[1]] for f in base.glob(pattern) if f.is_file()]
    except OSError:
        return []
    names = [n for n in names if workflow_slug(n) is not None]
    for ij in INTERVAL_JOBS:
        if job_file(ij).is_file():
            names.append(ij)
    return sorted(names)


def do_check(a) -> int:
    job = a.job
    code, problems = job_status(job)
    label = installed_label(job)
    for p in problems:
        print("gt-schedule: %s — %s" % (label, p), file=sys.stderr)
    if not problems:
        print("gt-schedule: %s is wired, loaded, and last exited %s"
              % (label, code if code is not None else "(not yet run)"))
    return PROBLEM if problems else OK


# ---- remove: only what really happened is claimed (0.20.1) ------------------------------------

def _unregister_macos(job, label):
    did, problems = [], []
    path = plist_path(job, label)
    if _is_real_home():
        target = "%s/%s" % (domain(), label)
        if run(["launchctl", "print", target]).returncode == 0:
            r = run(["launchctl", "bootout", target])
            if r.returncode == 0:
                did.append("booted %s out of launchd" % label)
            else:
                problems.append("launchctl bootout %s failed: %s" % (label, _why(r)))
    if path.is_file():
        try:
            path.unlink()
            did.append("deleted %s" % path)
        except OSError as exc:
            problems.append("could not delete %s (%s)" % (path, exc))
    return did, problems


def _unregister_windows(job, label, files=True):
    did, problems = [], []
    if schtasks_query(job, label) is not None:
        r = run(["schtasks", "/Delete", "/TN", label, "/F"])
        if r.returncode == 0:
            did.append("removed %s from Task Scheduler" % label)
        else:
            problems.append("schtasks /Delete %s failed: %s" % (label, _why(r)))
    for p in ((spec_path(job), wrapper_path(job)) if files else ()):
        if p.is_file():
            try:
                p.unlink()
                did.append("deleted %s" % p)
            except OSError as exc:
                problems.append("could not delete %s (%s)" % (p, exc))
    return did, problems


def _unregister_linux(job, label, doc):
    did, problems = [], []
    if (doc or {}).get("Backend") == "cron" or not shutil.which("systemctl"):
        if shutil.which("crontab"):
            changed, why = _cron_set(job, label, None)
            if changed:
                did.append("removed the crontab line tagged %s%s" % (CRON_TAG, label))
            elif why:
                problems.append(why)
    if (doc or {}).get("Backend") != "cron":
        if shutil.which("systemctl") or any(p.is_file() for p in unit_paths(label)):
            d, p = _systemd_unregister(label)
            did += d
            problems += p
    return did, problems


def _remove_files(paths):
    did, problems = [], []
    for p in paths:
        if p.is_file():
            try:
                p.unlink()
                did.append("deleted %s" % p)
            except OSError as exc:
                problems.append("could not delete %s (%s)" % (p, exc))
    return did, problems


def _remove_job(job, include_new=True):
    """Unregister and delete every copy of `job` -- under the new label and the legacy one.
    -> (did, problems)."""
    did, problems = [], []
    kind = platform_kind()
    if kind == "macos":
        for label in ([label_for(job)] if include_new else []) + [legacy_label_for(job)]:
            d, p = _unregister_macos(job, label)
            did += d
            problems += p
    elif kind == "windows":
        # Removing the job: the new label, and whatever label its spec names. After an install
        # under the new label (include_new=False): the legacy task, whose spec was just replaced.
        if include_new:
            labels = [label_for(job)]
            doc = _read_file_doc(spec_path(job)) if spec_path(job).is_file() else None
            lab = (doc or {}).get("Label") if isinstance(doc, dict) else None
            if lab in (legacy_label_for(job),):
                labels.append(lab)
        else:
            labels = [legacy_label_for(job)]
        for label in labels:
            d, p = _unregister_windows(job, label, files=False)
            did += d
            problems += p
        if include_new:
            d, p = _remove_files([spec_path(job), wrapper_path(job)])
            did += d
            problems += p
    else:
        if include_new:
            doc = _read_file_doc(spec_path(job)) if spec_path(job).is_file() else None
            d, p = _unregister_linux(job, label_for(job), doc)
            did += d
            problems += p
            d, p = _remove_files([spec_path(job)])
            did += d
            problems += p
        d, p = _remove_files([legacy_plist_path(job)])
        did += d
        problems += p
    if job in INTERVAL_JOBS and include_new:
        # The farm job's logs and exit record go with it: it is meant to be switched on and off.
        d, p = _remove_files([LOGS / ("%s.%s" % (job, ext)) for ext in ("out", "err", "exit")])
        did += d
        problems += p
    return did, problems


def _remove_legacy(job):
    """After the job is registered under the new label: the old-label copy goes (said)."""
    did, problems = _remove_job(job, include_new=False)
    for d in did:
        print("gt-schedule: %s (the old %s label)" % (d, LEGACY_LABEL_PREFIX + "*"))
    for p in problems:
        print("gt-schedule: ⚠ %s" % p, file=sys.stderr)


def do_remove(a) -> int:
    job = a.job
    did, problems = _remove_job(job)
    for d in did:
        print("gt-schedule: %s" % d)
    for p in problems:
        print("gt-schedule: could not remove %s cleanly — %s" % (label_for(job), p),
              file=sys.stderr)
    if not did and not problems:
        print("gt-schedule: nothing to remove for %s" % label_for(job))
    return PROBLEM if problems else OK


# ---- the label migration (0.20.1) -------------------------------------------------------------

def _legacy_installed(job):
    """-> the legacy job's file and doc, or (None, None). A file that is there but cannot be read as a document is
    (path, None): the caller names it and leaves it alone."""
    kind = platform_kind()
    if kind == "windows":
        p = spec_path(job)
        doc = _read_file_doc(p) if p.is_file() else None
        if isinstance(doc, dict) and doc.get("Label") == legacy_label_for(job):
            return p, doc
        return None, None
    for p in (legacy_plist_path(job),):
        if p.is_file():
            doc = _read_file_doc(p)
            if isinstance(doc, dict):
                return p, doc
            return p, None
    return None, None


def _legacy_unknown():
    """-> [(name, path)]: files under the old label for a job NAME gt's table does not have (a hand-made or planted
    file). Named, never touched."""
    out = []
    try:
        if platform_kind() == "windows":
            for p in sorted(TASKS.glob("gt-*.json")):
                name = p.name[len("gt-"):-len(".json")]
                doc = _read_file_doc(p)
                if name not in JOBS and isinstance(doc, dict) and \
                        str(doc.get("Label", "")).startswith(LEGACY_LABEL_PREFIX):
                    out.append((name, p))
        else:
            for p in sorted(AGENTS.glob(LEGACY_LABEL_PREFIX + "*.plist")):
                name = p.name[len(LEGACY_LABEL_PREFIX):-len(".plist")]
                if name not in JOBS:
                    out.append((name, p))
    except OSError:
        pass
    return out


def _quoted(text):
    return '"%s"' % text if on_windows() else shlex.quote(text)


def _install_command(job, vault):
    """The command to run at your own terminal to install `job` (what migrate-labels prints when it cannot)."""
    cmd = "gt_schedule.py install %s" % job
    if job in ("daily", "sweep"):
        cmd += " --vault %s" % (_quoted(shown(vault, 300)) if vault else "<your vault>")
    if job == "sweep":
        cmd += " --repo <the tree to sweep>"
    return cmd


def _migrate_one(job):
    """-> (line or None, ok). 0.23.0: an old-label job is moved to the new label ONLY through do_install, the same
    gated path a typed `install <job>` takes (the recorded interpreter and interp_problem, then person_confirms:
    the typed code or gt unlock's step-up, at a terminal). What the new job runs, and when, comes from gt's own job
    table for the job NAME (and, for daily and sweep, the vault named in vault-config.json); NOTHING is read from
    the old file's contents -- a launchd plist in ~/Library/LaunchAgents is a folder any process of this user can
    write, and until P5 N2 a planted one could get any ProgramArguments registered with no person. The old file only
    says that this job name exists under an old label. With nobody at a terminal (or in a sandbox) nothing is
    registered and the exact command for your terminal is printed. A successful install removes the old label (do_install
    does that); an old label left beside a job already installed under the new one is removed too: that takes a job
    away, it never adds one. A job whose arguments cannot come from the table alone (sweep needs the tree) is named
    with its command, not moved. A file with odd content is left alone."""
    old, doc = _legacy_installed(job)
    if old is None:
        return None, True
    new_label, old_label = label_for(job), legacy_label_for(job)
    if platform_kind() == "macos" and plist_path(job).is_file():
        did, problems = _unregister_macos(job, old_label)
        if problems:
            return "⚠ %s: %s" % (job, "; ".join(problems)), False
        return "%s: removed the leftover %s (already installed as %s)" % (job, old_label, new_label), True
    vault = configured_vault() if job in ("daily", "sweep") else None
    if vault is not None and not (isinstance(vault, str) and Path(vault).expanduser().is_dir()):
        vault = None
    cmd = _install_command(job, vault)
    # The two ways out that move nothing, each said in words with the command that does it at your terminal.
    if not (isinstance(doc, dict) and doc.get("Label") == old_label):
        return ("⚠ %s: the file %s under the old label %s has content gt does not recognise; it is left alone. "
                "At your own terminal: %s (it asks you, then removes the old label), or gt_schedule.py remove %s"
                % (job, shown(old, 300), old_label, cmd, job)), False
    if job == "sweep" or (job == "daily" and vault is None):
        why = ("it needs the tree to sweep, which gt does not take from the old file" if job == "sweep"
               else "no vault is set in vault-config.json, and gt does not take one from the old file")
        return ("⚠ %s: still installed under the old label %s (%s); not moved: %s. At your own terminal: %s "
                "(it asks you, then removes the old label), or gt_schedule.py remove %s"
                % (job, old_label, shown(old, 300), why, cmd, job)), False
    if not _is_real_home():
        return ("⚠ %s: still installed under the old label %s (%s); not moved from a sandbox or another home. At "
                "your own terminal: %s (it asks you, then removes the old label), or gt_schedule.py remove %s"
                % (job, old_label, shown(old, 300), cmd, job)), False
    print("gt-schedule: %s is still under the old label %s; installing it under %s from gt's own job table "
          "(you are asked, as for any install)" % (job, old_label, new_label))
    ns = argparse.Namespace(job=job, vault=vault, repo=[], hour=None, minute=None, every=None, weekday=None,
                            replaces=old_label)
    rc = do_install(ns)
    gone, _d = _legacy_installed(job)
    if rc == OK and gone is None:
        extra = ""
        if job == "daily":
            extra = ("; the repos the old job counted as work are not carried over (gt does not read them from the "
                     "old file): add them with gt_schedule.py install daily --vault %s --repo PATH ..."
                     % (_quoted(shown(vault, 300))))
        return "%s: moved from %s to %s%s" % (job, old_label, new_label, extra), True
    if gone is None:
        return ("⚠ %s: installed under %s and the old label is gone, but the install reported a problem (above)"
                % (job, new_label)), False
    return ("⚠ %s: still installed under the old label %s (%s); the install did not complete (above), nothing was "
            "moved. At your own terminal: %s (it asks you, then removes the old label), or gt_schedule.py remove %s"
            % (job, old_label, shown(old, 300), cmd, job)), False


def migrate_labels():
    """-> (rc, [line]). Idempotent: nothing installed under the old label is nothing to do."""
    lines, rc = [], OK
    for job in sorted(JOBS):
        line, ok = _migrate_one(job)
        if line:
            lines.append(line)
        if not ok:
            rc = PROBLEM
    for name, p in _legacy_unknown():
        lines.append("⚠ %s: a file under the old %s* label for a job gt does not have; it is left alone (%s). "
                     "Delete it yourself if it is not yours" % (shown(name, 60), LEGACY_LABEL_PREFIX, shown(str(p), 300)))
        rc = PROBLEM
    return rc, lines


def do_migrate_labels(_a) -> int:
    rc, lines = migrate_labels()
    for l in lines:
        print("gt-schedule: %s" % l, file=sys.stderr if l.startswith("⚠") else sys.stdout)
    if not lines:
        print("gt-schedule: no job under the old %s* label — nothing to migrate"
              % LEGACY_LABEL_PREFIX)
    return rc


def _record(p, refused=None):
    INTERPRETER_RECORD.parent.mkdir(parents=True, exist_ok=True)
    doc = {"python": p, "recorded": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    if refused:
        doc["refused"] = list(refused)
    atomic_write(INTERPRETER_RECORD, (json.dumps(doc) + "\n").encode("utf-8"))


def do_record_interpreter(a) -> int:
    """S2 (0.23.0): the recorded interpreter is what `reconcile` puts into every installed job (and install.sh into
    gt's `python`), so recording one is the person's yes (person_confirms), after interp_problem. No flag skips it."""
    p = os.path.abspath(os.path.expanduser(a.python))
    if not (os.path.isfile(p) and os.access(p, os.X_OK)):
        print("gt-schedule: %s is not an executable interpreter; nothing recorded" % shown(p, 300),
              file=sys.stderr)
        return USAGE
    bad = interp_problem(p)
    if bad:
        print("gt-schedule: refused -- %s; nothing recorded" % bad, file=sys.stderr)
        return USAGE
    yes, why = confirm_for("Record %s as the interpreter every gt scheduled job (and, after the next install, "
                           "every gt hook) runs?" % interp_shown(p), p)
    if not yes:
        print("gt-schedule: refused -- recording the interpreter needs you at your own terminal: %s; nothing "
              "recorded" % why, file=sys.stderr)
        return USAGE
    _record(p, recorded_refused())
    print("gt-schedule: every job runs %s" % p)
    return OK


# ---- choosing the interpreter (0.20.1) ---------------------------------------------------------
#
# 2026-10-03, on the publishing Mac: install.sh recorded Homebrew's python3.9 (the python it ran
# under), and under launchd that interpreter got PermissionError writing the vault -- macOS
# privacy grants are per interpreter, and the one the user had granted was /usr/bin/python3.
# The jobs had been repaired by hand the night before; the 0.19.2 install undid it.

SYSTEM_PYTHON = "/usr/bin/python3"
XCODE_SELECT = "/usr/bin/xcode-select"     # exits 0 only when the Command Line Tools are there
PROBE_LABEL = "io.goldenthread.gt-probe"
# Exit 0: wrote and removed one file in the vault. 13: PermissionError. 3: any other OSError.
PROBE_CODE = ("import os, sys\n"
              "p = os.path.join(sys.argv[1], '.gt-launchd-probe-%d' % os.getpid())\n"
              "try:\n"
              "    open(p, 'w').close()\n"
              "    os.remove(p)\n"
              "except PermissionError:\n"
              "    sys.exit(13)\n"
              "except OSError:\n"
              "    sys.exit(3)\n")


def qualifies(py):
    """A working Python 3.8+ at this path. /usr/bin/python3 counts only when the Command Line
    Tools are installed: without them it is a stub, and running it opens an install dialog."""
    if not (py and os.path.isfile(py) and os.access(py, os.X_OK)):
        return False
    if py == SYSTEM_PYTHON and sys.platform == "darwin" \
            and run([XCODE_SELECT, "-p"], timeout=15).returncode != 0:
        return False
    r = run([py, "-I", "-c", "import sys; print(sys.version_info >= (3, 8))"], timeout=30)
    return r.returncode == 0 and r.stdout.strip() == "True"


def preferred_candidates(given):
    """In order: the recorded interpreter (never replaced by whichever python ran an install),
    then on macOS /usr/bin/python3 -- a system path that survives Python upgrades, where a
    Homebrew path (/usr/local/opt/python@3.9/...) is gone after the next `brew upgrade` and
    takes every job with it -- then the candidates given (install.sh: its own python)."""
    out = []
    rec = recorded_interpreter()
    if rec:
        out.append(rec)
    if sys.platform == "darwin" and not on_windows():
        out.append(SYSTEM_PYTHON)
    out += list(given)
    return [c for i, c in enumerate(out) if c and c not in out[:i]]


def probe_under_launchd(py, vault):
    """Run the write probe as a one-off launchd job. True / False, or None when it could not
    be run at all (launchd refused the job, or it never reported an exit)."""
    import tempfile
    d = Path(tempfile.mkdtemp(prefix="gt-probe-"))
    plist = d / ("%s.plist" % PROBE_LABEL)
    target = "%s/%s" % (domain(), PROBE_LABEL)
    try:
        atomic_write(plist, plistlib.dumps({"Label": PROBE_LABEL, "RunAtLoad": False,
                                            "ProgramArguments": [py, "-I", "-c", PROBE_CODE,
                                                                 str(vault)]}))
        run(["launchctl", "bootout", target])
        # the plist is deleted afterwards, so the journal's record of these two names the interpreter that runs
        what = "launchd write probe, runs %s" % py
        if run(["launchctl", "bootstrap", domain(), str(plist)], what=what).returncode != 0:
            return None
        run(["launchctl", "kickstart", "-k", target], what=what)
        code = None
        for _ in range(40):
            time.sleep(0.5)
            code, _why_ = _launchd_last_exit(PROBE_LABEL)
            if code is not None:
                break
        return None if code is None else code == "0"
    finally:
        run(["launchctl", "bootout", target])
        shutil.rmtree(str(d), ignore_errors=True)


def configured_vault():
    try:
        cfg = json.loads((HOME / ".claude" / "vault-config.json").read_text(encoding="utf-8"))
        return cfg.get("vault_path") or None
    except Exception:
        return None


def can_probe(vault):
    """Only for the REAL user on macOS with a job installed: launchd's domain is gui/<uid>
    whatever HOME says, and with no job installed there is nothing the choice could break."""
    return (sys.platform == "darwin" and not on_windows() and bool(vault)
            and Path(vault).is_dir() and bool(installed_jobs()) and _is_real_home()
            and shutil.which("launchctl") is not None)


def writes_ok(py, vault):
    """The write probe (gt_write_probe.py), run BY `py`: create, write, os.replace, remove in
    the vault and in gt's home, and open the vault's log.md for append. -> True / False.
    macOS only (0.20.1): a file carrying com.apple.provenance refuses some interpreters --
    Homebrew's python3.9 got EPERM replacing log.md where /usr/bin/python3 did not."""
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    import gt_write_probe as wp
    spots = [(vault, os.path.join(vault, "log.md"))] if vault and os.path.isdir(vault) else []
    if LOGS.is_dir():
        spots.append((str(LOGS), None))
    handle = journal_begin([py, "gt_write_probe"] + [d for d, _f in spots], "write probe")   # F5: raises JournalDown
    ok = all(wp.probe_one(py, d, f) == "pass" for d, f in spots)
    journal_finish(handle, "ok" if ok else "failed")
    return ok


def _root_owned_chain(p):
    """True when `p`, its real path and every folder above both are owned by root (POSIX) and not writable by their
    group or by others, so no process of this account could have put or changed what runs there. Root-owned is not
    enough: /Applications and the python.org Framework are root:admin and group-writable, and every admin user
    could change them. (A symlink's own mode bits mean nothing, so they are not read; what it points at is checked
    through the real path.)"""
    if os.name == "nt" or not isinstance(p, str) or not os.path.isabs(p):
        return False
    import stat as _stat
    try:
        for target in (os.path.abspath(p), os.path.realpath(p)):
            d = target
            while True:
                st = os.lstat(d)
                if st.st_uid != 0 or (not _stat.S_ISLNK(st.st_mode) and st.st_mode & 0o022):
                    return False
                if d == "/":
                    break
                d = os.path.dirname(d)
    except OSError:
        return False
    return True


def system_python_unasked(chosen, probed):
    """P5 R1: may `chosen` become the FIRST record with no person asked? Only the macOS system python
    (SYSTEM_PYTHON), when it and every folder above it are root's, interp_problem passes, and it passed the write
    probe -- or the probe was skipped only because this is a test sandbox (the sandbox never probes: the vault it
    would name may be the real one). A user-owned path, a venv, Homebrew, PYTHONEXECUTABLE: always asked."""
    if sys.platform != "darwin" or on_windows() or chosen != SYSTEM_PYTHON:
        return False
    if interp_problem(chosen) or not _root_owned_chain(chosen):
        return False
    if probed is None:
        return sandboxed()
    return chosen in probed


def do_choose_interpreter(a) -> int:
    """Keep, prove or pick the one python every job runs (install.sh runs it).
    P5 H1 (0.23.0): it could replace a good record with any binary and ask nobody -- `--vault` named a read-only
    folder, so the recorded python and /usr/bin/python3 failed the write probe and a fake that exits 0 was recorded
    (and install.sh copies the record into gt's `python`, which every hook runs). Now:
      * the probe writes only the configured vault (vault-config.json); `--vault` is accepted and IGNORED;
      * with no record, only the macOS system python or the python running this command may be recorded;
      * every candidate must pass interp_problem;
      * when every candidate fails a probe, the record is kept (with no record: the first allowed one);
      * a choice that differs from the record is the person's yes (person_confirms), and so is a FIRST record (no
        record, or one whose python is gone: P5 H1 residual); refused, the record stays exactly as it was. The one
        exception (P5 R1): a first record of the root-owned macOS system python that passed the write probe
        (system_python_unasked) is written without asking, and said."""
    rec = recorded_interpreter()
    given = [os.path.abspath(os.path.expanduser(c)) for c in a.candidate]
    pool = preferred_candidates(given)
    if rec is None:
        allowed = {os.path.abspath(sys.executable)} | ({SYSTEM_PYTHON} if sys.platform == "darwin" else set())
        for c in pool:
            if c not in allowed:
                print("gt-schedule: %s passed over: with no recorded interpreter only the system python or the "
                      "python running this may be recorded" % shown(c, 200))
        pool = [c for c in pool if c in allowed]
        if os.path.abspath(sys.executable) not in pool:
            pool.append(os.path.abspath(sys.executable))
    passed = []
    for c in pool:
        bad = interp_problem(c)
        if bad and c != rec:
            print("gt-schedule: %s passed over: %s" % (shown(c, 200), bad))
        else:
            passed.append(c)
    vault = configured_vault()
    # P5 F4 (0.23.0): nothing from a candidate runs until the person has said yes to it. qualifies, the write probe and
    # the launchd probe all EXECUTE the candidate, and until now they ran on every candidate before person_confirms
    # was asked about the one chosen, so a planted interpreter ran with nobody present. Now only a candidate that
    # needs no yes runs freely: the recorded one (the person already said yes to it) and one whose path is root's end
    # to end (nothing of this account can have put it there). Any other candidate runs only after its own yes, asked
    # only when the free candidates leave nothing usable (install.sh names its own python on every install; with a
    # working record nobody is asked). A refused candidate is never run.
    free = [c for c in passed if c == rec or _root_owned_chain(c)]
    held = [c for c in passed if c not in free]
    approved = set()
    refusals = []
    seen = {}                                              # a candidate is run once per stage, whichever tier asks

    def once(stage, fn, c, *more):
        if (stage, c) not in seen:
            seen[(stage, c)] = fn(c, *more)
        return seen[(stage, c)]

    def question(c):
        if rec is not None:
            return "Replace the interpreter every gt scheduled job and hook runs, %s, with %s?" % (
                interp_shown(rec), interp_shown(c))
        stale = _recorded_path()
        return "Record %s as the interpreter every gt scheduled job and hook runs?%s" % (
            interp_shown(c), (" (the record names %s, which is gone)" % shown(stale, 300)) if stale else
            " (no interpreter is recorded yet)")

    def decide(tier):
        """Qualify, write-probe and launchd-probe the candidates in `tier` (every one may run) -> what to choose and
        what to say, or None when none qualifies. Says nothing itself (the caller prints the tier it keeps)."""
        said = []
        cands = [c for c in tier if once("qualifies", qualifies, c)]
        if not cands:
            return None
        rc = OK
        # 0.20.1: what the write probe refused is recorded beside the choice, so install.sh can tell
        # whether a bare `python3` would be refused (and a session then needs gt's python3 first on
        # PATH). Kept from the record when the probe did not run this time.
        refused = recorded_refused()
        fallback = rec if rec in cands else cands[0]
        clean = True
        # ONE interpreter for hooks, tools and jobs (0.20.1): on macOS it must also pass the write
        # probe in a normal process, not only under launchd. Never from a test/sandbox: the vault
        # it would name is the real one (HOME here is the module's, not the sandbox's).
        probed = None          # the candidates that passed the write probe, when it ran (P5 R1)
        if sys.platform == "darwin" and not on_windows() and not a.no_probe and not sandboxed():
            writable = [c for c in cands if once("writes_ok", writes_ok, c, vault)]
            probed = set(writable)
            # a candidate that was not run keeps the mark an earlier install gave it
            now_refused = [c for c in cands if c not in writable]
            refused = [c for c in recorded_refused() if c not in cands] + now_refused
            for c in now_refused:
                said.append(("gt-schedule: %s cannot write where gt writes (macOS refused it: a "
                             "com.apple.provenance file or privacy protection) -- passed over" % shown(c, 200),
                             False))
            if writable:
                cands = writable
            else:
                said.append(("gt-schedule: no candidate passed the write probe; keeping %s. Give it Full "
                             "Disk Access in System Settings > Privacy & Security" % shown(fallback, 200), True))
                cands = [fallback]
                rc = PROBLEM
                clean = False
        if not a.no_probe and can_probe(vault):
            chosen = None
            for c in cands:
                ok = once("launchd", probe_under_launchd, c, vault)
                if ok:
                    chosen, why = c, "it wrote the vault under launchd"
                    break
                said.append(("gt-schedule: %s %s" % (shown(c, 200), "cannot write %s under launchd (macOS privacy)"
                                                     % vault if ok is False else
                                                     "could not be probed under launchd"), False))
            if chosen is None:
                chosen, why = fallback, ("no candidate wrote the vault under launchd: give it Full "
                                         "Disk Access in System Settings > Privacy & Security")
                rc = PROBLEM
                clean = False
                probed = set()
        else:
            chosen = rec if rec in cands else cands[0]
            why = ("kept the recorded interpreter" if chosen == rec else
                   "the macOS system python, which survives Python upgrades" if chosen == SYSTEM_PYTHON
                   else "the python running the install")
        return dict(chosen=chosen, why=why, rc=rc, probed=probed, refused=refused, said=said, clean=clean)

    res = decide(free) if free else None
    if (res is None or not res["clean"]) and held:
        for c in held:
            yes, no_why = confirm_for(question(c), c)
            if not yes:
                refusals.append(no_why)                    # no terminal or a no: nobody is asked about the next one
                break
            approved.add(c)
            res2 = decide(free + [x for x in held if x in approved])
            if res2 is not None:
                res = res2
                if res2["clean"]:
                    break
    if res is None:
        if refusals:
            print("gt-schedule: refused -- %s the recorded interpreter needs you at your own terminal (run "
                  "gt_schedule.py choose-interpreter there): %s; the record is left as it is (%s)"
                  % ("changing" if rec is not None else "setting", refusals[0],
                     shown(rec or _recorded_path() or "none", 200)), file=sys.stderr)
            return USAGE
        print("gt-schedule: no working Python 3.8+ among %s; the record is left as it is"
              % (", ".join(shown(c, 200) for c in pool) or "(none)"), file=sys.stderr)
        return PROBLEM
    for text, err in res["said"]:
        print(text, file=sys.stderr if err else sys.stdout)
    chosen, why, rc, probed, refused = res["chosen"], res["why"], res["rc"], res["probed"], res["refused"]
    if refusals and not res["clean"] and not approved:
        # the record could not be proven and the candidate that might have replaced it was refused (never run): the
        # record stays exactly as it is, and it is said as a refusal
        print("gt-schedule: refused -- changing the recorded interpreter needs you at your own terminal (run "
              "gt_schedule.py choose-interpreter there): %s; the record is left as it is (%s)"
              % (refusals[0], shown(rec or _recorded_path() or "none", 200)), file=sys.stderr)
        return USAGE
    if chosen in approved:
        pass                                               # the person said yes to exactly this one, above
    elif chosen != rec and rec is None and system_python_unasked(chosen, probed):
        # P5 R1: with no usable record, the root-owned macOS system python that qualifies and passed the write probe
        # is recorded without asking: no session can plant or spoof it, and without a record install.sh writes no
        # `python` for the hooks, which then run whatever python3 is first on PATH (a GUI-launched Claude Code's
        # minimal PATH, or a Homebrew python macOS refuses vault writes). Anything a user controls still asks.
        stale = _recorded_path()
        print("gt-schedule: recorded the macOS system python %s without asking: it is root-owned and passed the "
              "write probe%s" % (chosen, (" (the record named %s, which is gone)" % shown(stale, 300)) if stale
                                 else " (no interpreter was recorded)"))
    elif chosen != rec:
        # P5 H1 residual: a FIRST record (none, or one whose python is gone) of anything else is the person's yes too:
        # with no person a spoofed sys.executable (PYTHONEXECUTABLE) was recorded, and every hook then ran it.
        yes, no_why = confirm_for(question(chosen), chosen)
        if not yes:
            print("gt-schedule: refused -- %s the recorded interpreter needs you at your own terminal (run "
                  "gt_schedule.py choose-interpreter there): %s; the record is left as it is (%s)"
                  % ("changing" if rec is not None else "setting", no_why, shown(rec or _recorded_path() or "none",
                                                                                  200)), file=sys.stderr)
            return USAGE
    refused = [c for c in refused if c != chosen]
    if chosen != rec or refused != recorded_refused():
        _record(chosen, refused)
    print("gt-schedule: every job runs %s (%s)" % (chosen, why))
    return rc


def _is_real_home():
    """True only when the scheduler files this run would write are EXACTLY the account's own
    and no sandbox marker is set: on macOS <pwd home>/Library/LaunchAgents (realpath-compared),
    elsewhere HOME itself.

    Until 0.20.1 any HOME *inside* the real home counted as the real user, so a sandbox or test
    install under it -- test_tmpdir=noindex puts every test HOME in
    ~/Library/Caches/gt-tests.noindex -- would bootout/bootstrap the developer's real jobs."""
    if sandboxed():
        return False
    try:
        import pwd
        real = os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir)
    except Exception:
        return False
    if platform_kind() == "macos":
        return (os.path.realpath(str(AGENTS))
                == os.path.realpath(os.path.join(real, "Library", "LaunchAgents")))
    return os.path.realpath(str(HOME)) == real


def job_interpreter(job):
    """The interpreter an installed job runs, or None."""
    args = job_args(job)
    return args[0] if args else None


def _cannot_rewrite(job, path, exc, have):
    """A rewrite that failed leaves the job exactly as it was. Said in words, not a traceback:
    on macOS the cause has been a plist's com.apple.provenance protection (2026-10-03)."""
    print("gt-schedule: could not rewrite %s (%s). %s is left as it was, still running %s. "
          "Re-create it from a terminal (gt_schedule.py install %s ...), or keep that "
          "interpreter for every job: gt_schedule.py record-interpreter %s"
          % (path, getattr(exc, "strerror", None) or "%s: %s" % (exc.__class__.__name__, exc),
             installed_label(job), have, job, have),
          file=sys.stderr)


def _line_change(old, new):
    """One changed line, shown as only the part that differs (the common head and tail elided), so a long line --
    a long path, or padding before an extra argument (P5 N8) -- cannot push the change out of the question."""
    n = min(len(old), len(new))
    head = 0
    while head < n and old[head] == new[head]:
        head += 1
    tail = 0
    while tail < n - head and old[-1 - tail] == new[-1 - tail]:
        tail += 1
    was, now = old[head:len(old) - tail], new[head:len(new) - tail]
    where = "after %d unchanged characters," % head if head else "at the start,"
    if not was:
        return "%s adds %s" % (where, shown(now, 10 ** 9))
    if not now:
        return "%s drops %s" % (where, shown(was, 10 ** 9))
    return "%s %s becomes %s" % (where, shown(was, 10 ** 9), shown(now, 10 ** 9))


def _rewrite_changes(job, path, doc, kind, have=None):
    """P5 L3: on Windows and Linux a rewrite rebuilds the wrapper, the units or the cron line from the WHOLE spec, not
    only its interpreter. -> what the rebuilt one changes in what is registered now BEYOND the interpreter swap
    (`have` -> the doc's interpreter), shown escaped and never cut (P5 N8: a line cut at 300 characters let padding
    hide an extra argument): a changed line as only its differing part, an added or dropped line whole. [] for a
    plist (only the interpreter changes) or when nothing else differs. The caller refuses a question the gate would
    cut (GATE_QUESTION_MAX)."""
    import difflib
    try:
        if path.suffix == ".plist":
            return []
        if kind == "windows":
            w = wrapper_path(job)
            olds = w.read_bytes().decode("utf-8", "replace").splitlines() if w.is_file() else []
            news = build_wrapper(doc).decode("utf-8", "replace").splitlines()
        elif doc.get("Backend") == "cron":
            lines, _why_ = _crontab_read()
            olds = [l for l in (lines or []) if _is_our_cron_line(l, doc["Label"])]
            news = [cron_line(job, doc)]
        else:
            svc, tmr = unit_paths(doc["Label"])
            olds = [x for f in (svc, tmr) if f.is_file() for x in f.read_text(encoding="utf-8").splitlines()]
            service, timer = build_units(doc)
            news = service.splitlines() + timer.splitlines()
    except Exception as e:                                 # noqa: BLE001 -- said, not hidden
        return ["(the rebuilt file could not be compared: %s)" % type(e).__name__]
    want = (doc.get("ProgramArguments") or [None])[0]
    if have and want:
        olds = [l.replace(have, want) for l in olds]
    out = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, olds, news, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        if op == "replace" and i2 - i1 == j2 - j1:
            out += [_line_change(o, n) for o, n in zip(olds[i1:i2], news[j1:j2])]
            continue
        out += ["drops line %s" % shown(l, 10 ** 9) for l in olds[i1:i2]]
        out += ["adds line %s" % shown(l, 10 ** 9) for l in news[j1:j2]]
    return out


def do_reconcile(a) -> int:
    """Move any job still under the old label to the new one through the gated install (migrate-labels), then rewrite any installed job whose
    interpreter is not the recorded one; reload it. A rewrite that fails (EPERM included)
    leaves that job as it was -- never removed.
    S2 (0.23.0): a rewrite changes the executable of jobs that run on their own, so it is the person's yes, asked once
    by person_confirms, naming each job, the interpreter (real path and owner) and, on Windows and Linux, every other
    line the rebuilt wrapper, unit or cron line changes (P5 L3); refused, nothing is rewritten. With nothing to
    rewrite nobody is asked."""
    rc = OK
    mrc, lines = migrate_labels()
    for l in lines:
        print("gt-schedule: %s" % l, file=sys.stderr if l.startswith("⚠") else sys.stdout)
    want = recorded_interpreter()
    if not want:
        print("gt-schedule: no recorded interpreter; jobs left as they are")
        return mrc
    kind = platform_kind()
    todo = []
    for job in installed_jobs():
        path = job_file(job)
        doc = read_doc(job)
        try:
            have = doc["ProgramArguments"][0]
        except Exception:
            print("gt-schedule: %s unreadable; left alone" % path, file=sys.stderr)
            rc = PROBLEM
            continue
        if have != want:
            todo.append((job, path, doc, have))
    if todo:
        bad = interp_problem(want)
        if bad:
            print("gt-schedule: refused -- the recorded interpreter is not safe to schedule: %s; no job was changed"
                  % bad, file=sys.stderr)
            return USAGE
        parts, extra = [], False
        for j, p_, d, h in todo:
            nd = json.loads(json.dumps(d, default=str))
            nd["ProgramArguments"][0] = want
            more = _rewrite_changes(j, p_, nd, kind, have=h)
            extra = extra or bool(more)
            parts.append("%s: interpreter %s -> %s%s" % (
                shown(installed_label(j), 120), shown(h, 300), interp_shown(want),
                ("; the rebuilt %s also changes: %s" % ("wrapper" if kind == "windows" else "unit or cron line",
                                                        " | ".join(more))) if more else ""))
        question = "Rewrite %d scheduled job%s? %s" % (len(todo), "" if len(todo) == 1 else "s", "; ".join(parts))
        if extra and len(question) > GATE_QUESTION_MAX:
            # P5 N8: the gate shows at most GATE_QUESTION_MAX characters; a change it would cut is never asked.
            print("gt-schedule: refused -- what the rewrite changes beyond the interpreter is too long to show you in "
                  "full (%d characters); no job was changed. Re-install the job at your own terminal instead: %s"
                  % (len(question), "; ".join("gt_schedule.py install %s ..." % j for j, _p, _d, _h in todo)),
                  file=sys.stderr)
            return USAGE
        yes, why = confirm_for(question, want)
        if not yes:
            print("gt-schedule: refused -- rewriting a scheduled job's interpreter needs you at your own terminal "
                  "(run gt_schedule.py reconcile there): %s; no job was changed" % why, file=sys.stderr)
            return USAGE
    for job, path, doc, have in todo:
        doc["ProgramArguments"][0] = want
        label = installed_label(job)
        try:
            journal_job_command(job, doc)                  # F5: the rewritten command is journaled before it is written
        except JournalDown as exc:
            print("gt-schedule: %s left as it was -- %s" % (label, exc), file=sys.stderr)
            rc = PROBLEM
            continue
        try:
            if path.suffix == ".plist":
                atomic_write(path, plistlib.dumps(doc))
            elif kind == "windows":
                # The task runs the wrapper, so rewriting it is the whole change.
                write_task_files(job, doc)
            else:
                write_spec(job, doc)
        except (OSError, KeyError, TypeError, ValueError) as exc:
            # A write refused (EPERM), or a job description missing a field the rewrite needs:
            # either way the job is left exactly as it was, and said so in words.
            _cannot_rewrite(job, path, exc, have)
            rc = PROBLEM
            continue
        print("gt-schedule: %s now runs %s (was %s)" % (label, want, have))
        # Reload only the REAL user's jobs: launchd's domain is gui/<uid> whatever HOME says,
        # so a sandbox HOME (a test, a throwaway install) reloading would replace the
        # developer's real job with the sandbox's plist.
        if a.no_reload or not _is_real_home():
            continue
        if kind == "macos":
            run(["launchctl", "bootout", "%s/%s" % (domain(), label)])
            r = run(["launchctl", "bootstrap", domain(), str(path)])
            if r.returncode != 0:
                print("gt-schedule: reload of %s failed: %s"
                      % (label, (r.stderr or r.stdout).strip()), file=sys.stderr)
                rc = PROBLEM
        elif kind == "linux" and path.suffix == ".json":
            if doc.get("Backend") == "cron":
                _c, err = _cron_set(job, label, cron_line(job, doc))
            else:
                err = _systemd_register(job, doc)
            if err:
                print("gt-schedule: reload of %s failed: %s" % (label, err), file=sys.stderr)
                rc = PROBLEM
    return rc if rc != OK else mrc


def do_list(_a) -> int:
    print("%-14s %-20s %-8s %s" % ("JOB", "SCRIPT", "DEFAULT", "WHAT"))
    for job, (script, h, m, w, what) in sorted(JOBS.items()):
        when = "%02d:%02d" % (h, m) + (" wd%d" % w if w else "")
        if job_file(job).is_file():
            state = "installed" if job_registered(job) is not False \
                else "on disk, NOT registered"
        else:
            state = "-"
        print("%-14s %-20s %-8s %s  [%s]" % (job, script, when, what, state))
    for job in _dynamic_job_names():
        script, h, m, w, what = job_row(job)
        doc = read_doc(job) or {}
        cal = doc.get("StartCalendarInterval") or {}
        when = "%02d:%02d" % (cal.get("Hour", h), cal.get("Minute", m))
        if cal.get("Weekday") is not None:
            when += " wd%d" % cal["Weekday"]
        if doc.get("StartInterval"):
            when = "every %d min" % (int(doc["StartInterval"]) // 60)
        state = "installed" if job_registered(job) is not False else "on disk, NOT registered"
        print("%-14s %-20s %-8s %s  [%s]" % (job, script, when, what, state))
    return OK


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="install and verify gt's scheduled jobs")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list").set_defaults(fn=do_list)
    ri = sub.add_parser("record-interpreter", help="the one python every job runs (install.sh)")
    ri.add_argument("python")
    ri.set_defaults(fn=do_record_interpreter)
    ci = sub.add_parser("choose-interpreter",
                        help="keep, prove or pick the one python every job runs (install.sh)")
    ci.add_argument("--candidate", action="append", default=[],
                    help="a python to consider after the recorded one (repeatable)")
    ci.add_argument("--vault", help="accepted and ignored (P5 H1): the probe writes only the vault in "
                    "vault-config.json")
    ci.add_argument("--no-probe", action="store_true", help="choose without a launchd probe")
    ci.set_defaults(fn=do_choose_interpreter)
    rc = sub.add_parser("reconcile", help="move old-label jobs (gated install), rewrite jobs on another "
                                          "interpreter, then reload")
    rc.add_argument("--no-reload", action="store_true", help="rewrite the job files only")
    rc.set_defaults(fn=do_reconcile)
    sub.add_parser("migrate-labels", help="move jobs still under the old vendor-prefixed label to the new one, "
                                          "through the gated install (install.sh runs it)"
                   ).set_defaults(fn=do_migrate_labels)
    for name, fn in (("install", do_install), ("check", do_check), ("remove", do_remove)):
        p = sub.add_parser(name)
        p.add_argument("job", type=job_arg, metavar="job",
                       help="%s, farm-engines, farm-watch, or workflow-<slug>" % " | ".join(sorted(JOBS)))
        p.add_argument("--vault")
        p.add_argument("--repo", action="append", default=[])
        p.add_argument("--hour", type=int)
        p.add_argument("--minute", type=int)
        p.add_argument("--every", type=int, metavar="MINUTES",
                       help="farm-engines: the period (default 30; 5-30 dividing the hour, or whole hours); "
                            "workflow-<slug>: 15, 30 or 60")
        p.add_argument("--weekday", type=int,
                       help="workflow-<slug> jobs only: 0 or 7 Sunday, 1 Monday ... 6 Saturday "
                            "(default: daily)")
        p.set_defaults(fn=fn)
    a = ap.parse_args(argv)
    # Native Windows: 0.19.2 refused install/check/remove here (no launchd); since 0.20.1 they
    # run on Task Scheduler (schtasks), per user and without admin. Linux (0.20.1): systemd
    # --user or cron.
    try:
        return a.fn(a)
    except JournalDown as exc:                             # F5: a command was refused because the journal is down
        print("gt-schedule: refused -- %s; nothing was run" % exc, file=sys.stderr)
        return PROBLEM


if __name__ == "__main__":
    sys.exit(main())
