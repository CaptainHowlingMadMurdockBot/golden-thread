"""Lint a DART brief and submit its build to the queue."""

import argparse
import importlib.util
import os
import re
import subprocess
import sys


_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import dart_stage_store  # noqa: E402
import dart_stages  # noqa: E402


def _sibling_path(filename):
    return os.path.join(_HERE, filename)


def _load_sibling(name):
    path = _sibling_path(name + ".py")
    spec = importlib.util.spec_from_file_location("_dart_launch_" + name, path)
    if spec is None or spec.loader is None:
        raise ImportError("cannot load " + path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def prepare(title, brief, edit, tree, reads=(), excerpts=(), lint=None):
    """Return the brief's problems and, when valid, its build command."""
    try:
        with open(brief, "r", encoding="utf-8", errors="replace") as source:
            text = source.read()
    except OSError:
        return ["the brief cannot be read: " + os.fspath(brief)], []

    problems = []
    expected_title = re.sub(r"\W", "", title).lower()
    module_names = re.findall(r"\bmodule\s+test_row_(\w+)\b", text)
    if any(name != expected_title for name in module_names):
        problems.append("the title must be " + expected_title)

    if lint is None:
        lint = _load_sibling("dart_lint").findings
    for line in lint(text, tree, reads):
        if excerpts and line.startswith("R47b"):
            continue
        problems.append(line)

    if problems:
        return problems, []

    command = [
        sys.executable,
        "-B",
        _sibling_path("dart_item.py"),
        "--title",
        title,
        "--design",
        os.path.abspath(brief),
        "--tree",
        os.path.abspath(tree),
        "--edit",
        edit,
    ]
    for read in reads:
        command.extend(["--read", read])
    for excerpt in excerpts:
        command.extend(["--excerpt", excerpt])
    return [], command


def _start_record(title, stages, tree):
    """Check for earlier work, then start the job's stage record. -> lines saying why not, [] when started."""
    try:
        found = _load_sibling("dart_prior").same(title, _load_sibling("dartq").ROOT, tree)
    except RuntimeError as error:
        return ["NOT QUEUED, earlier work could not be checked: %s" % error]
    if found:
        return ["NOT QUEUED, already queued or built:"] + [str(match) for match in found]
    key = dart_stage_store.key(title)
    try:
        dart_stage_store.begin(key, stages)
    except (OSError, ValueError) as error:
        return ["NOT QUEUED, the stage record could not be written: %s" % error]
    dart_stage_store.note(key, "prior", True)
    dart_stage_store.note(key, "brief", True)
    return []


_AFTER_TITLE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}")


def _after_problems(after, title):
    """Return the lines saying why the --after value is refused, [] when it is good."""
    problems = []
    for name in after.split(","):
        if not _AFTER_TITLE.fullmatch(name):
            problems.append("--after title %r must match [A-Za-z0-9][A-Za-z0-9._-]{0,80}" % name)
        elif name == title:
            problems.append("--after must not name the build's own title: " + name)
    return problems


def main(argv=None):
    parser = argparse.ArgumentParser(prog="dart_launch.py")
    parser.add_argument("title")
    parser.add_argument("brief")
    parser.add_argument("edit")
    parser.add_argument("--tree", required=True)
    parser.add_argument("--lock")
    parser.add_argument("--out")
    parser.add_argument("--read", action="append", default=[])
    parser.add_argument("--excerpt", action="append", default=[])
    parser.add_argument("--stages", help="the stages this job must pass, from its workflow")
    parser.add_argument("--after", help="TITLE[,TITLE]: start only after each named job has committed")
    args = parser.parse_args(argv)

    if args.after is not None:
        after_problems = _after_problems(args.after, args.title)
        if after_problems:
            print("NOT QUEUED, fix --after:")
            for problem in after_problems:
                print(problem)
            return 1

    stages = None
    if args.stages is not None:
        try:
            stages = dart_stages.parse(args.stages)
        except ValueError as error:
            print("NOT QUEUED, fix the stage list:")
            print(error)
            return 1

    problems, command = prepare(
        args.title,
        args.brief,
        args.edit,
        args.tree,
        reads=args.read,
        excerpts=args.excerpt,
    )
    if problems:
        print("NOT QUEUED, fix the brief:")
        for problem in problems:
            print(problem)
        return 1

    lock = args.lock
    if lock is None:
        lock = os.path.basename(args.edit)

    out = args.out
    if out is None:
        dartq = _load_sibling("dartq")
        out_title = re.sub(r"\W+", "-", args.title.lower())
        out = os.path.join(
            os.fspath(dartq.ROOT),
            "run-" + out_title + ".out",
        )

    queue_command = [
        sys.executable,
        "-B",
        _sibling_path("dartq.py"),
        "submit",
        args.title,
        out,
        "--lock",
        lock,
        "--cwd",
        _HERE,
    ]
    if args.after is not None:
        queue_command.extend(["--after", args.after])
    queue_command = queue_command + ["--"] + command
    if stages is not None:                       # before the queue: the job can start at once and records its own stages
        refused = _start_record(args.title, stages, args.tree)
        if refused:
            print("\n".join(refused))
            return 1
    return subprocess.run(queue_command).returncode


if __name__ == "__main__":
    sys.exit(main())
