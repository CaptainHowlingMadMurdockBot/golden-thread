#!/usr/bin/env python3
"""PreToolUse guard (A15): refuse searches rooted at the whole disk, the home folder or
~/Library/CloudStorage. Such searches stalled five agents for 1 d 21 h.

Reads the PreToolUse JSON payload on stdin. A refusal prints one JSON line with
permissionDecision "deny"; anything else prints nothing. Exit 0 always, and fail open on
any error, bad JSON or unknown shape.
"""
import json
import os
import re
import shlex
import sys

HOME = os.path.expanduser("~")
CLOUD = os.path.join(HOME, "Library", "CloudStorage")

REASON = ("This search is rooted at the whole disk, the home folder or "
          "~/Library/CloudStorage, which can run for hours. Search a narrower folder "
          "(the project or the specific subfolder you need) instead.")

KILL_REASON = ("This kills by name or pattern, which also stops other sessions' and "
               "agents' runs of the same name. Kill only a process you started, by "
               "its process id (or stop a background task with TaskStop).")


def _norm(p):
    if not isinstance(p, str) or not p:
        return None
    for var in ("${HOME}", "$HOME"):
        if p == var or p.startswith(var + "/"):
            p = HOME + p[len(var):]
            break
    if p == "~" or p.startswith("~/"):
        p = HOME + p[1:]
    n = os.path.normpath(p)
    if n.startswith("//"):
        n = "/" + n.lstrip("/")
    return n


def is_bad_root(p):
    n = _norm(p)
    if n is None:
        return False
    if n == "/" or n == os.path.normpath(HOME) or n == os.path.normpath(CLOUD):
        return True
    return os.path.dirname(n) == os.path.normpath(CLOUD)


def _segments(command):
    lex = shlex.shlex(command, posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    segs, cur = [], []
    for tok in lex:
        if tok and all(c in "();<>|&" for c in tok):
            if cur:
                segs.append(cur)
            cur = []
        else:
            cur.append(tok)
    if cur:
        segs.append(cur)
    return segs


def _kill_segments(command):
    lex = shlex.shlex(command, posix=True, punctuation_chars=";<>|&")
    lex.whitespace_split = True
    segs, ops, cur = [], [], []
    for tok in lex:
        if tok and all(c in ";<>|&" for c in tok):
            if cur:
                segs.append(cur)
                cur = []
            ops.append(tok)
        else:
            cur.append(tok)
    if cur:
        segs.append(cur)
    return segs, ops


DETACH_REASON = ("This detaches a command (nohup, setsid or disown with &) while a "
                 "gt-auto window is open, so nothing wakes the session when it ends. "
                 "Run the plain command with run_in_background true and timeout "
                 "7200000, so the session is woken when it ends.")

_DETACHERS = {"nohup", "setsid", "disown"}
_SHELL_WORDS = {"{", "!", "if", "then", "else", "elif", "do", "while", "until"}


def _is_assignment(word):
    return ("=" in word and not word.startswith(("-", "/")) and
            bool(word.split("=", 1)[0]))


def _program(seg):
    i = 0
    while i < len(seg) and _is_assignment(seg[i]):
        i += 1

    wrappers = {"sudo", "env", "command", "nohup", "time", "nice", "exec"}
    option_args = {
        "sudo": {"-u", "-g", "-h", "-p", "-r", "-t", "-C",
                 "--user", "--group", "--host", "--prompt", "--role",
                 "--type", "--close-from"},
        "env": {"-u", "--unset", "-C", "--chdir", "-S", "--split-string"},
        "nice": {"-n", "--adjustment"},
        "time": {"-f", "-o", "--format", "--output"},
    }

    while i < len(seg):
        wrapper = os.path.basename(seg[i])
        if wrapper not in wrappers:
            break
        i += 1
        while i < len(seg):
            word = seg[i]
            if word == "--":
                i += 1
                break
            if wrapper == "env" and _is_assignment(word):
                i += 1
                continue
            if not word.startswith("-") or word == "-":
                break
            option = word.split("=", 1)[0]
            i += 1
            if option in option_args.get(wrapper, set()) and "=" not in word:
                if i < len(seg):
                    i += 1
        while i < len(seg) and _is_assignment(seg[i]):
            i += 1

    if i >= len(seg):
        return None, i
    return os.path.basename(seg[i]), i


def _has_pgrep_substitution(args):
    text = " ".join(args)
    pgrep = (r"(?:[^\s()`]*/)?(?:pgrep|ps|pidof|lsof)"
             r"(?=[\s();<>|&`]|$)")
    return bool(re.search(r"\$\s*\(\s*" + pgrep, text) or
                re.search(r"`\s*" + pgrep, text))


def _xargs_runs_kill(args):
    options_with_value = {
        "-a", "--arg-file", "-d", "--delimiter", "-E", "-e", "--eof",
        "-I", "-i", "--replace", "-L", "-l", "--max-lines", "-n",
        "--max-args", "-P", "--max-procs", "-s", "--max-chars",
        "--process-slot-var",
    }
    i = 0
    while i < len(args):
        word = args[i]
        if word == "--":
            i += 1
            break
        if not word.startswith("-") or word == "-":
            break
        option = word.split("=", 1)[0]
        i += 1
        if option in options_with_value and "=" not in word:
            if i < len(args):
                i += 1
    return i < len(args) and os.path.basename(args[i]) == "kill"


def _bash_kill_bad(command):
    try:
        segs, ops = _kill_segments(command)
    except Exception:
        return False

    programs = []
    for seg in segs:
        name, i = _program(seg)
        programs.append((name, seg, i))
        if name in ("pkill", "killall"):
            return True
        if name == "kill":
            kargs = seg[i + 1:]
            if _has_pgrep_substitution(kargs):
                return True
            start = 0
            if kargs:
                first = kargs[0]
                if first == "--":
                    start = 1
                elif first in ("-s", "--signal", "-n"):
                    start = min(2, len(kargs))
                elif first in ("-1", "-0"):
                    # a lone -1/-0 is a bare target; otherwise a signal number
                    start = 0 if len(kargs) == 1 else 1
                elif first.startswith("-") and first != "-":
                    start = 1
            if start < len(kargs) and kargs[start] == "--":
                start += 1
            if any(a in ("-1", "0", "-0") for a in kargs[start:]):
                return True

    listers = {"pgrep", "ps", "pidof", "lsof"}
    for i, right in enumerate(programs):
        if right[0] != "xargs":
            continue
        if not _xargs_runs_kill(right[1][right[2] + 1:]):
            continue
        j = i - 1
        while j >= 0 and j < len(ops):
            op = ops[j]
            if "|" not in op or "||" in op:
                break
            if programs[j][0] in listers:
                return True
            j -= 1
    return False


def _bash_detach_bad(command):
    """True when the command runs nohup, setsid or disown together with a lone '&'."""
    try:
        segs, ops = _kill_segments(command)
    except Exception:
        return False
    if "&" not in ops:
        return False
    for seg in segs:
        clean = list(seg)
        while clean:
            first = re.sub(r"^(?:\$?\(|`)+", "", clean[0])
            if first == "" or first in _SHELL_WORDS:
                clean.pop(0)
                continue
            clean[0] = first
            break
        if not clean:
            continue
        try:
            _, i = _program(clean)
        except Exception:
            i = 0
        for word in clean[:i + 1]:
            if os.path.basename(word).rstrip(")`") in _DETACHERS:
                return True
    return False


def _load_module(name, attr, dirs):
    """Import `name`, preferring a copy in `dirs` that defines `attr`."""
    import importlib
    import importlib.util
    mod = sys.modules.get(name)
    if mod is not None and hasattr(mod, attr):
        return mod
    for d in dirs:
        path = os.path.join(d, name + ".py")
        if not os.path.isfile(path):
            continue
        try:
            spec = importlib.util.spec_from_file_location(name, path)
            mod = importlib.util.module_from_spec(spec)
            sys.modules[name] = mod
            spec.loader.exec_module(mod)
            if hasattr(mod, attr):
                return mod
        except Exception:
            sys.modules.pop(name, None)
    mod = importlib.import_module(name)
    return mod


def _gt_auto_window_open():
    """True only when this process's gt-auto window is open; any error means no."""
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        scripts = os.path.normpath(os.path.join(here, "..", "scripts"))
        dirs = [here, scripts]
        for p in reversed(dirs):
            if p in sys.path:
                sys.path.remove(p)
            sys.path.insert(0, p)
        gt_expiry_guard = _load_module("gt_expiry_guard", "claude_ancestor", dirs)
        gt_auto = _load_module("gt_auto", "window_until", dirs)
        anc = gt_expiry_guard.claude_ancestor()
        if not anc:
            return False
        pid, start = anc[0], anc[1]
        until = gt_auto.window_until(pid, start)
        if not until:
            return False
        if isinstance(until, (int, float)) and not isinstance(until, bool) \
                and until > 1e9:
            import time
            return until > time.time()
        return True
    except Exception:
        return False


def _bash_bad(command):
    try:
        segs = _segments(command)
    except Exception:
        return False
    for seg in segs:
        i = 0
        while i < len(seg) and "=" in seg[i] and not seg[i].startswith(("-", "/")):
            i += 1
        if i >= len(seg):
            continue
        name = os.path.basename(seg[i])
        args = seg[i + 1:]
        if name == "find":
            for a in args:
                if a.startswith("-") or a in ("(", ")", "!"):
                    break
                if is_bad_root(a):
                    return True
        elif name == "fd":
            if any(not a.startswith("-") and is_bad_root(a) for a in args):
                return True
        elif name in ("grep", "egrep", "fgrep", "rg", "ag"):
            if name in ("rg", "ag"):
                recursive = True
            else:
                recursive = any(a in ("--recursive",) or
                                (a.startswith("-") and not a.startswith("--")
                                 and ("r" in a[1:] or "R" in a[1:]))
                                for a in args)
            if not recursive:
                continue
            explicit_pattern = any(a == "-e" or a == "-f" or a.startswith("--regexp")
                                   for a in args)
            files = [a for a in args if not a.startswith("-")]
            if not explicit_pattern:
                files = files[1:]
            if any(is_bad_root(a) for a in files):
                return True
    return False


def main():
    try:
        data = json.loads(sys.stdin.read())
        tool = data.get("tool_name")
        ti = data.get("tool_input")
        if not isinstance(ti, dict):
            return 0
        bad = False
        kill_bad = False
        detach_bad = False
        if tool in ("Glob", "Grep"):
            bad = is_bad_root(ti.get("path"))
        elif tool == "Bash":
            cmd = ti.get("command")
            if isinstance(cmd, str):
                bad = _bash_bad(cmd)
                kill_bad = _bash_kill_bad(cmd)
                if not kill_bad and _bash_detach_bad(cmd):
                    detach_bad = _gt_auto_window_open()
        if detach_bad:
            print(json.dumps({"hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": DETACH_REASON}}))
        elif kill_bad:
            print(json.dumps({"hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": KILL_REASON}}))
        elif bad:
            print(json.dumps({"hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": REASON}}))
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    main()
    sys.exit(0)
