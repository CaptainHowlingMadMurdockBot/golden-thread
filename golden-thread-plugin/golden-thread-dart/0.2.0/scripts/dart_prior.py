"""Check whether queued, running, or committed DART work has the same title."""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path


def _queued_matches(title, queue_root):
    matches = []
    root = Path(queue_root)

    for state, label in (("queue", "queued"), ("running", "running")):
        folder = root / state
        if not folder.is_dir():
            continue

        for job_path in sorted(folder.glob("*.json")):
            try:
                with job_path.open("r", encoding="utf-8") as job_file:
                    job = json.load(job_file)
            except (OSError, UnicodeError, json.JSONDecodeError):
                continue

            if isinstance(job, dict) and job.get("title") == title:
                matches.append("{}: {}".format(label, job_path.stem))

    return matches


def _committed_matches(title, tree):
    command = [
        "git",
        "-C",
        str(tree),
        "log",
        "--format=%h%x09%s",
        "HEAD",
    ]

    try:
        result = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=60,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("git check timed out") from exc
    except OSError as exc:
        raise RuntimeError(str(exc)) from exc

    if result.returncode != 0:
        reason = result.stderr.strip() or "git exited with status {}".format(
            result.returncode
        )
        raise RuntimeError(reason)

    subject_pattern = re.compile(
        r"row-" + re.escape(title.lower()) + r"-[0-9]+\Z"
    )
    matches = []

    for line in result.stdout.splitlines():
        if "\t" not in line:
            continue
        short_sha, subject = line.split("\t", 1)
        if subject_pattern.fullmatch(subject):
            matches.append("committed: {}".format(short_sha))

    return matches


def same(title, queue_root, tree):
    """Return descriptions of queued, running, and committed matching work."""
    matches = _queued_matches(title, queue_root)
    matches.extend(_committed_matches(title, tree))
    return matches


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("title", metavar="TITLE")
    parser.add_argument("--queue", required=True, metavar="DIR")
    parser.add_argument("--tree", required=True, metavar="DIR")
    args = parser.parse_args(argv)

    if not args.title:
        print("prior: not checked: empty title")
        return 2

    try:
        matches = same(args.title, args.queue, args.tree)
    except RuntimeError as exc:
        print("prior: not checked: {}".format(exc))
        return 2

    if matches:
        for match in matches:
            print(match)
        return 1

    print("prior: clear")
    return 0


if __name__ == "__main__":
    sys.exit(main())
