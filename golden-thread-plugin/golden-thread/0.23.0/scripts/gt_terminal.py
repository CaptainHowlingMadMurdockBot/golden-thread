#!/usr/bin/env python3
"""gt_terminal.py -- open a terminal window that holds a command for the user to run (0.22.0).

    gt_terminal.py open --command "CMD" [--cwd DIR] [--dry-run]
    gt_terminal.py wait LOG [--timeout SECONDS]

Claude shows the user the exact command and asks one yes/no question; only on a yes does it run this.
The script never runs the command. It writes it into a private file (mode 700) under
~/.claude/golden-thread/terminal/ and asks the operating system to open that file in a terminal window,
where the user watches it run, reads the output (the window waits for a key) and may close it.

The window shows the output live and also records it (0.23.0): `open` prints `log:` and `done:`; the window
runs the command on a real terminal (script(1)), so the user sees everything and can answer a prompt, while
the output is written to the log and, when the command ends, its exit code to the done marker. `wait LOG`
blocks until the marker exists (default 600 s; exit 4 and what it has on a timeout), then prints the log
with colour codes removed, cut to the last 60,000 characters, and every line that looks like a credential
replaced by a note, so the user never copies the output back and no secret value reaches the session.
`wait` reads only a `run-*.log` this tool made, in its own folder. Windows records through PowerShell's
transcript; without script(1) the window falls back to tee.

Refused with exit 2: an empty command, a newline in it, one over 2000 characters, one that looks like a
credential (the value is never printed or written), one that gt's command blocklist names while the
`command_blocklist` setting is on. Exit 6: the credential scanner could not load (it fails closed), or
the blocklist could not load. Exit 3: no terminal program was found (the command is printed to paste
instead).
macOS: iTerm2 if installed, else Terminal. Windows: a new cmd window. Linux: the first of
x-terminal-emulator, gnome-terminal, konsole, xterm.

Test hooks: GT_TERMINAL_PLATFORM, GT_TERMINAL_HAVE (space-separated programs present), GT_TERMINAL_NOOPEN.
"""
import argparse
import os
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import time

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
MAX_CHARS = 2000
KEEP = 20
LINUX_TERMINALS = ("x-terminal-emulator", "gnome-terminal", "konsole", "xterm")


def folder():
    return os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "terminal")


def platform():
    p = os.environ.get("GT_TERMINAL_PLATFORM") or sys.platform
    return "win32" if p.startswith(("win", "cygwin", "msys")) else ("darwin" if p == "darwin" else "linux")


def have(name, path=None):
    forced = os.environ.get("GT_TERMINAL_HAVE")
    if forced is not None:
        return name in forced.split()
    return os.path.isdir(path) if path else shutil.which(name) is not None


def scanner():
    """-> (gt_secrets module, detector rules); raises when the credential scanner cannot load (callers fail closed)."""
    if HERE not in sys.path:
        sys.path.append(HERE)
    import gt_secrets
    vault = None
    try:
        import json
        with open(os.path.join(os.path.expanduser("~"), ".claude", "vault-config.json"), encoding="utf-8") as fh:
            vault = json.load(fh).get("vault_path")
    except Exception:                                    # noqa: BLE001
        pass
    rules, _problems, _retracted = gt_secrets.rules_from_slot(vault)
    if not rules:
        raise RuntimeError("no detectors")
    return gt_secrets, rules


def check(command):
    """-> (exit code, message); 0 when the command may be placed in a window."""
    if not command.strip():
        return 2, "refused: the command is empty"
    if "\n" in command or "\r" in command:
        return 2, "refused: the command has a line break; give one command (join steps with &&)"
    if len(command) > MAX_CHARS:
        return 2, "refused: the command is over %d characters; put it in a script and open that" % MAX_CHARS
    try:
        gt_secrets, rules = scanner()
        hits = gt_secrets.scan_text(command, rules)
    except Exception as exc:                             # noqa: BLE001 -- a scanner that cannot run is a refusal
        return 6, "refused: the credential scan could not run (%s), so nothing was opened" % type(exc).__name__
    if hits:
        return 2, ("refused: the command looks like it holds a credential (rule %s); put the value in the "
                   "key store and name it by reference. Nothing was written or opened." % hits[0][1])
    try:
        if HERE not in sys.path:
            sys.path.append(HERE)
        import gt_command_blocklist
    except Exception as exc:                             # noqa: BLE001 -- a blocklist that cannot load is a refusal
        return 6, "refused: the command blocklist could not load (%s), so nothing was opened" % type(exc).__name__
    if gt_command_blocklist._setting_on():
        hit = gt_command_blocklist.check_command(command)
        if hit:
            rule, reason = hit
            return 2, "refused: %s: %s; nothing was written or opened" % (rule, reason)
    return 0, ""


def write_script(command, cwd, plat):
    d = folder()
    os.makedirs(d, mode=0o700, exist_ok=True)
    ext = {"win32": ".cmd", "darwin": ".command", "linux": ".sh"}[plat]
    stem = "run-%d-%s" % (int(time.time()), secrets.token_hex(3))
    path = os.path.join(d, stem + ext)
    log = os.path.join(d, stem + ".log")
    done = log + ".done"
    if plat == "win32":
        # The script runs itself a second time ("inner") under PowerShell's transcript, which shows the output
        # live and records it; the exit code goes to the done marker when the command ends.
        ps = ("Start-Transcript -Path '%s' -Force | Out-Null; & '%s' inner; "
              "Set-Content -Path '%s' -Value $LASTEXITCODE; Stop-Transcript | Out-Null" % (log, path, done))
        lines = ["@echo off", 'if "%~1"=="inner" goto inner']
        if cwd:
            lines.append('cd /d "%s"' % cwd)
        lines += ['powershell -NoProfile -Command "%s"' % ps, "echo.", "pause", "exit /b", ":inner", command]
        body = "\r\n".join(lines) + "\r\n"
    else:
        # The command runs in a shell under script(1): a real terminal, so the user sees it live and can answer a
        # prompt, while the same output is written to the log. The EXIT trap writes the exit code to the done marker.
        inner = "trap 'echo $? > \"$GT_DONE\"' EXIT; %s" % command
        if plat == "darwin":
            record = 'script -q "$GT_LOG" bash -c "$GT_INNER"'
        else:
            record = 'script -q -c "bash -c $(printf %q "$GT_INNER")" "$GT_LOG"'
        body = ("#!/bin/bash\n%sexport GT_LOG=%s GT_DONE=%s GT_INNER=%s\n"
                "if command -v script >/dev/null 2>&1; then\n  %s\nelse\n"
                "  bash -c \"$GT_INNER\" 2>&1 | tee \"$GT_LOG\"\nfi\n"
                "echo\n[ -n \"$GT_TERMINAL_NOWAIT\" ] || read -n 1 -r -s -p 'Done. Press any key to close this window.'\n") % (
            ("cd %s || exit 1\n" % shlex.quote(cwd)) if cwd else "",
            shlex.quote(log), shlex.quote(done), shlex.quote(inner), record)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(body)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    old = sorted((os.path.join(d, f) for f in os.listdir(d) if f.startswith("run-")), key=os.path.getmtime)
    for f in old[:-KEEP]:
        try:
            # A window still running (no .done marker yet, files under a day old) keeps its files.
            stem = os.path.join(d, os.path.basename(f).split(".")[0])
            if not os.path.exists(stem + ".log.done") and time.time() - os.path.getmtime(f) < 86400:
                continue
            os.remove(f)
        except OSError:
            pass
    return path, log, done


def launcher(plat, path):
    """-> argv, or None when no terminal program was found."""
    if plat == "darwin":
        return ["open", "-a", "iTerm" if have("iTerm", "/Applications/iTerm.app") else "Terminal", path]
    if plat == "win32":
        return ["cmd", "/c", "start", "gt", "cmd", "/k", path]
    for t in LINUX_TERMINALS:
        if have(t):
            return [t, "-e", "bash", path] if t != "gnome-terminal" else [t, "--", "bash", path]
    return None


def cmd_open(a):
    command = a.command.strip()
    code, why = check(a.command)
    if code:
        print(why, file=sys.stderr)
        return code
    plat = platform()
    if plat == "win32" and a.cwd and re.search(r'["&%^<>|\x00-\x1f\x7f]', a.cwd):
        print("refused: the working directory contains a character cmd.exe would act on; nothing was opened",
              file=sys.stderr)
        return 2
    written = None if a.dry_run else write_script(command, a.cwd, plat)
    argv = launcher(plat, "<script file>" if a.dry_run else written[0])
    if argv is None:
        print("no terminal program found on this machine; run this yourself:\n  %s" % command)
        return 3
    if a.dry_run:
        print("platform: %s\nwould open: %s\ncommand: %s" % (plat, " ".join(argv), command))
        return 0
    path = argv[-1]
    print("script: %s\nlog: %s\ndone: %s\nplatform: %s\ncommand: %s" % (path, written[1], written[2], plat, command))
    if os.environ.get("GT_TERMINAL_NOOPEN"):
        print("not opened (GT_TERMINAL_NOOPEN)")
        return 0
    try:
        subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        print("could not open a terminal (%s); run this yourself:\n  %s" % (type(exc).__name__, command))
        return 3
    print("opened a terminal window with the command")
    return 0


ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
CAP_CHARS = 60000
MAX_WAIT = 3600


def clean_log(raw, cap=CAP_CHARS):
    """-> (text, cut): the log as plain text, without colour codes, carriage returns or script(1)'s header lines."""
    text = raw.decode("utf-8-sig", errors="replace")
    text = ANSI.sub("", text).replace("\r\n", "\n").replace("\r", "")
    text = CONTROL.sub("", text)
    text = "\n".join(l for l in text.split("\n") if not l.startswith(("Script started on", "Script done on")))
    cut = len(text) > cap
    return (text[-cap:] if cut else text), cut


def redact(text):
    """The text with every line that looks like a credential replaced by a note; raises if the scanner cannot run."""
    gt_secrets, rules = scanner()
    lines = text.splitlines()
    for no, rule in gt_secrets.scan_text(text, rules):
        if 1 <= no <= len(lines):
            lines[no - 1] = "[redacted: this line looked like a credential (rule %s)]" % rule
    return "\n".join(lines)


def cmd_wait(a):
    d = os.path.realpath(folder())
    log = os.path.realpath(a.log)
    name = os.path.basename(log)
    if os.path.dirname(log) != d or not (name.startswith("run-") and name.endswith(".log")):
        print("refused: not a log this tool made (it reads only run-*.log files in %s)" % d, file=sys.stderr)
        return 2
    done = log + ".done"
    deadline = time.time() + max(0.0, min(a.timeout, MAX_WAIT))
    while not os.path.exists(done) and time.time() < deadline:
        time.sleep(0.25)
    finished = os.path.exists(done)
    try:
        with open(log, "rb") as fh:
            size = os.fstat(fh.fileno()).st_size
            fh.seek(max(0, size - 4 * CAP_CHARS))
            raw = fh.read()
    except OSError:
        raw = b""
    text, cut = clean_log(raw)
    try:
        text = redact(text)
    except Exception as exc:                             # noqa: BLE001 -- a scanner that cannot run returns nothing
        print("refused: the credential scan could not run (%s), so no output was returned" % type(exc).__name__,
              file=sys.stderr)
        return 6
    out = text.rstrip("\n")
    if cut:
        out = "[cut: only the last %d characters are shown]\n%s" % (CAP_CHARS, out)
    if not finished:
        print("%s\n---\nstill running: no exit code after %d s; the window may be open or was closed. "
              "Run wait again to keep waiting." % (out, int(a.timeout)))
        return 4
    try:
        with open(done, encoding="utf-8") as fh:
            code = fh.read().strip()
    except OSError:
        code = ""
    print("%s\n---\nexit code: %s" % (out, code if re.fullmatch(r"-?\d{1,4}", code) else "unknown"))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    o = sub.add_parser("open")
    o.add_argument("--command", required=True)
    o.add_argument("--cwd")
    o.add_argument("--dry-run", action="store_true")
    w = sub.add_parser("wait", help="block until a window's command ends, then print its recorded output")
    w.add_argument("log")
    w.add_argument("--timeout", type=float, default=600.0)
    a = ap.parse_args(argv)
    return {"open": cmd_open, "wait": cmd_wait}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
