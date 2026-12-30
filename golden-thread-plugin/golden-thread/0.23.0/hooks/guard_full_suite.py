#!/usr/bin/env python3
"""Reserve the full suite for after the owner clears .gt-coding-open.

This Bash hook inspects commands without running them. It is a workflow guard,
not a shell sandbox: malformed input and unsupported syntax fail open. Silence
means no objection, not permission to skip the normal approval flow.
"""
import json
import os
import re
import shlex
import subprocess
import sys

FLAG = ".gt-coding-open"
NAME = "guard_full_suite"
SUITE_REASON = ("Coding is not complete (.gt-coding-open): run only the tests for the files "
                "you changed. The one full run comes after the owner says coding is done.")
FLAG_REASON = "Only the owner clears .gt-coding-open (type it with ! in the prompt)."

sys.dont_write_bytecode = True
try:
    import gt_refusals
except Exception:
    gt_refusals = None


def deny(payload, reason):
    try:
        if gt_refusals is not None:
            gt_refusals.use_session(payload)
            reason = gt_refusals.annotate(NAME, reason)
    except Exception:
        pass
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": reason,
    }}))


def repo_root(cwd):
    result = subprocess.run(
        ["git", "-C", cwd, "rev-parse", "--show-toplevel"],
        capture_output=True, text=True, timeout=4,
    )
    return result.stdout.rstrip("\r\n") if result.returncode == 0 else ""


# Keep operators separate from words so a quoted "#" or ">" remains data.
# A comment starts only at a token boundary; its newline still ends the command.
_TOKEN = re.compile(
    r"(?P<space>[ \t]+|\\\n)|(?P<comment>\#[^\n]*)"
    r"|(?P<redirect>(?:[0-9]*(?:<<<|<<-|<<|>>|>&|<&|<>|>\||[<>])|&>>?))"
    r"|(?P<boundary>&&|\|\||\|&|[;\n&|()])"
    r"""|(?P<word>(?:'[^']*'|"(?:\\[\s\S]|[^"\\])*"|\\[\s\S]|[^ \t\n;&|()<>'"\\])+)"""
)
_CONTINUATION = re.compile(r"""'[^']*'|\\[\s\S]""")


def _skip_heredocs(text, offset, heredocs):
    """Consume bodies in declaration order, leaving subsequent commands intact.

    Delimiters have already undergone quote removal. <<- strips leading tabs,
    not spaces. Bodies are data, not shell commands to inspect.
    """
    for delimiter, strip_tabs in heredocs:
        while offset < len(text):
            end = text.find("\n", offset)
            if end < 0:
                end = len(text)
            line = text[offset:end]
            offset = min(end + 1, len(text))
            if (line.lstrip("\t") if strip_tabs else line) == delimiter:
                break
        else:
            raise ValueError("unterminated heredoc")
    return offset


def _commands(text):
    """Return (argv, redirects) pairs, preserving arguments after redirections."""
    commands, words, redirects = [], [], []
    heredocs = []
    pending = None
    offset = 0
    while offset < len(text):
        match = _TOKEN.match(text, offset)
        if not match:
            raise ValueError("incomplete shell token")
        offset = match.end()
        kind, value = match.lastgroup, match.group()
        if kind in ("space", "comment"):
            continue
        if kind == "word":
            value = _CONTINUATION.sub(
                lambda m: "" if m.group() == "\\\n" else m.group(), value)
            if not value:
                continue
            word, = shlex.split(value)
            if pending:
                redirects.append((pending, word))
                if pending in ("<<", "<<-"):
                    heredocs.append((word, pending == "<<-"))
                pending = None
            else:
                words.append(word)
            continue
        if pending:
            raise ValueError("missing redirection target")
        if kind == "redirect":
            pending = value.lstrip("0123456789")
        else:
            if words or redirects:
                commands.append((words, redirects))
                words, redirects = [], []
            if value == "\n" and heredocs:
                offset = _skip_heredocs(text, offset, heredocs)
                heredocs = []
    if pending or heredocs:
        raise ValueError("incomplete redirection")
    if words or redirects:
        commands.append((words, redirects))
    return commands


_ASSIGNMENT = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*=")


def _argv(words):
    """Identify the executable after literal assignments and simple launchers."""
    i = 0
    value_options = {
        "sudo": {"-u", "--user", "-g", "--group", "-C", "--close-from",
                 "-D", "--chdir", "-R", "--chroot", "-p", "--prompt",
                 "-r", "--role", "-t", "--type", "-T", "--command-timeout"},
        "env": {"-u", "--unset", "-C", "--chdir"},
        "exec": {"-a"},
    }
    while i < len(words):
        word = words[i]
        if _ASSIGNMENT.match(word) or word in ("!", "if", "then", "elif", "else", "do"):
            i += 1
        elif word in ("sudo", "env", "command", "exec", "time", "nohup"):
            launcher = word
            i += 1
            while i < len(words):
                option = words[i]
                if option == "--":
                    i += 1
                    break
                if not option.startswith("-") or option == "-":
                    break
                if launcher == "env" and (option in ("-S", "--split-string")
                                          or option.startswith("--split-string=")
                                          or option.startswith("-S")):
                    return []
                if option in value_options.get(launcher, set()):
                    if i + 1 >= len(words):
                        return []
                    i += 2
                else:
                    i += 1
        else:
            break
    return words[i:]


def _basename(word):
    return word.replace("\\", "/").rsplit("/", 1)[-1]


_PYTEST_VALUES = {
    "-c", "-o", "-p", "-m", "-W", "-n", "-r",
    "--config-file", "--override-ini", "--confcutdir", "--rootdir",
    "--basetemp", "--maxfail", "--tb", "--capture", "--junitxml", "--junit-xml",
    "--junit-prefix", "--durations", "--durations-min", "--color", "--code-highlight",
    "--import-mode", "--ignore", "--ignore-glob", "--deselect", "--log-level",
    "--log-format", "--log-date-format", "--log-file", "--log-file-level",
    "--log-file-format", "--log-file-date-format", "--log-cli-level",
    "--log-cli-format", "--log-cli-date-format", "--numprocesses", "--dist", "--timeout",
}
_RUNNER_VALUES = {"-j", "--jobs", "--workers"}
_DISCOVER_VALUES = {"-s", "--start-directory", "-p", "--pattern", "-t", "--top-level-directory"}


def _options(args, takes_value):
    """Yield (option, value), or (None, operand), separating option values from targets."""
    it = iter(args)
    for arg in it:
        if arg == "--":
            for operand in it:
                yield None, operand
            return
        if arg == "-" or not arg.startswith("-"):
            yield None, arg
            continue
        option, eq, value = arg.partition("=")
        if option in takes_value:
            if not eq:
                value = next(it, None)
                if value is None:
                    raise ValueError("missing option value")
            yield option, value
        elif arg.startswith("--"):
            yield option, None
        else:
            for j, letter in enumerate(arg[1:]):
                short = "-" + letter
                if short in takes_value:
                    value = arg[j + 2:] or next(it, None)
                    if value is None:
                        raise ValueError("missing option value")
                    yield short, value
                    break
                yield short, None


def _full_run(runner, args):
    values = _PYTEST_VALUES | {"-k"} if runner == "pytest" else _RUNNER_VALUES
    if runner == "discover":
        values = _DISCOVER_VALUES | {"-k"}
    operands = []
    pattern = None
    for option, value in _options(args, values):
        if option in ("-h", "--help") or (runner == "pytest" and option == "--version"):
            return False
        if option == "-k" and runner in ("pytest", "discover"):
            return False
        if runner == "run" and option == "--affected":
            return False
        if option is None:
            operands.append(value)
        if runner == "discover" and option in ("-p", "--pattern"):
            pattern = value
    if runner == "discover":
        # The first discovery operand is a start directory, not a test target.
        # A literal test filename as the discovery pattern is a focused run.
        pattern = pattern if pattern is not None else (operands[1] if len(operands) > 1 else "")
        return not (pattern.endswith(".py") and not any(ch in pattern for ch in "*?["))
    return not operands


def _script_runner(path):
    path = path.replace("\\", "/")
    if _basename(path) == "prun.py":
        return "prun"
    if path == "tests/run.sh" or path.endswith("/tests/run.sh"):
        return "run"
    if path == "dev/release-check.sh" or path.endswith("/dev/release-check.sh"):
        return "release"
    return None


def _is_flag(path):
    return _basename(path) == FLAG


def _git_subcommand(args):
    """Skip Git global options, including their values, before finding the verb."""
    i = 0
    with_value = {"-C", "-c", "--git-dir", "--work-tree", "--namespace",
                  "--super-prefix", "--config-env", "--exec-path"}
    while i < len(args):
        arg = args[i]
        if arg == "--":
            return (args[i + 1], i + 1) if i + 1 < len(args) else None
        if not arg.startswith("-"):
            return arg, i
        if arg in with_value:
            if i + 1 >= len(args):
                raise ValueError("missing Git option value")
            i += 2
        else:
            # Attached values (-C., -cname=value, --git-dir=...) occupy one token.
            i += 1
    return None


def _git_clean(args):
    """Identify clean operations other than dry runs."""
    found = _git_subcommand(args)
    if not found or found[0] != "clean":
        return False
    i = found[1] + 1
    while i < len(args):
        arg = args[i]
        if arg == "--":
            break
        if arg == "--dry-run":
            return False
        if arg == "--exclude":
            if i + 1 >= len(args):
                raise ValueError("missing Git exclude value")
            i += 2
            continue
        if arg.startswith("--"):
            i += 1
            continue
        if arg.startswith("-") and arg != "-":
            cluster = arg[1:]
            for j, letter in enumerate(cluster):
                if letter == "n":
                    return False
                if letter == "e":
                    if j + 1 == len(cluster):
                        if i + 1 >= len(args):
                            raise ValueError("missing Git exclude value")
                        i += 1
                    break
        i += 1
    return True


# Match literal Python write modes, including update modes (r+, rb+, r+b).
# A read-only open does not count. Inspect only the code passed to Python -c.
_PYTHON_OPEN = re.compile(
    r"""\bopen\s*\(\s*(['"])(?P<path>[^'"]+)\1\s*,\s*"""
    r"""(?:mode\s*=\s*)?(['"])(?P<mode>[rwax][bt+]{0,2})\3"""
)
_PYTHON_PATH_WRITE = re.compile(
    r"""\bPath\s*\(\s*(['"])(?P<path>[^'"]+)\1\s*\)\s*"""
    r"""\.\s*(?:write_text|write_bytes|unlink|rename|replace|touch)\s*\("""
)


def _python_changes_flag(code):
    return (
        any(_is_flag(m["path"]) and (m["mode"][0] != "r" or "+" in m["mode"])
            for m in _PYTHON_OPEN.finditer(code))
        or any(_is_flag(m["path"]) for m in _PYTHON_PATH_WRITE.finditer(code))
    )


def _inspect(text, depth=0):
    if depth > 3:
        return False, False
    changes_flag = full_suite = False
    for words, redirects in _commands(text):
        while words and words[0] in ("{", "("):
            words = words[1:]
        while words and words[-1] in ("}", ")"):
            words = words[:-1]
        changes_flag |= any(
            (">" in op or op == "<>") and _is_flag(target) for op, target in redirects
        )
        argv = _argv(words)
        if not argv:
            continue
        exe, args = _basename(argv[0]), argv[1:]
        if any(_is_flag(arg) for arg in args):
            changes_flag |= exe in ("rm", "mv", "unlink", "truncate", "tee")
            changes_flag |= exe == "git" and _git_clean(args)
            changes_flag |= exe == "sed" and any(
                arg.startswith(("-i", "--in-place=")) or arg == "--in-place"
                for arg in args if arg.startswith("-")
            )

        runner = _script_runner(argv[0])
        if exe == "pytest":
            runner = "pytest"
        elif exe == "unittest" and args[:1] == ["discover"]:
            runner, args = "discover", args[1:]
        elif re.fullmatch(r"python(?:3(?:\.\d+)?)?", exe):
            while args and re.fullmatch(r"-[BEsSIuObq]+", args[0]):
                args = args[1:]
            if args[:2] == ["-m", "pytest"]:
                runner, args = "pytest", args[2:]
            elif args[:3] == ["-m", "unittest", "discover"]:
                runner, args = "discover", args[3:]
            elif args[:1] == ["-c"] and len(args) > 1:
                changes_flag |= _python_changes_flag(args[1])
            elif args:
                runner, args = _script_runner(args[0]), args[1:]
        elif exe in ("bash", "sh", "dash", "zsh", "ksh") and args:
            if len(args) > 1 and re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", args[0]):
                nested_change, nested_suite = _inspect(args[1], depth + 1)
                changes_flag |= nested_change
                full_suite |= nested_suite
            else:
                while args and re.fullmatch(r"-[eux]+", args[0]):
                    args = args[1:]
                if args[:1] == ["--"]:
                    args = args[1:]
                if args:
                    runner, args = _script_runner(args[0]), args[1:]
        if runner and _full_run(runner, args):
            full_suite = True
    return changes_flag, full_suite


def main():
    try:
        payload = json.load(sys.stdin)
        if payload.get("tool_name") != "Bash":
            return
        command = payload["tool_input"]["command"]
        if not isinstance(command, str) or not command.strip():
            return
        changed, full = _inspect(command)
        if not (changed or full):
            return
        root = repo_root(payload.get("cwd") or os.getcwd())
        if root and os.path.isfile(os.path.join(root, FLAG)):
            deny(payload, FLAG_REASON if changed else SUITE_REASON)
    except Exception:
        # An unavailable check must not grant permission or stop unrelated work.
        return


if __name__ == "__main__":
    main()
