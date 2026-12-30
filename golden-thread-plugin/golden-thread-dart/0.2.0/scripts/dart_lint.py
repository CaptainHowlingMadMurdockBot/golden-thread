#!/usr/bin/env python3
"""Check a DART brief before it is queued using standard-library tools."""

import argparse
import os
import re
import sys


_EXTENSIONS = (".py", ".md", ".json", ".sh", ".html", ".txt", ".tsv")
_ENDINGS = (".", ")", "`", '"', "'", "!", "?", ":", "|")
_CREATION_WORDS = ("create", "new file", "placeholder", "add a new")
_PRIVATE_PREFIX = "".join(("192", ".", "168", "."))
_PRIVATE_ADDRESS = re.compile(re.escape(_PRIVATE_PREFIX) + r"\d")
_RARE_INPUTS = re.compile(
    r"^\**rare inputs[:.\-]", re.IGNORECASE
)
_BACKTICKED_NAME = re.compile(r"(?<!`)(`+)([^`\n]+)\1(?!`)")


def _exists_under(root, name):
    root = os.path.abspath(root)
    candidate = os.path.abspath(os.path.join(root, name))
    try:
        if os.path.commonpath((root, candidate)) != root:
            return False
    except ValueError:
        return False
    return os.path.exists(candidate)


def findings(text, tree, reads):
    """Return one-line findings for a brief and its referenced read files."""
    result = []
    plugin_root = os.path.join(tree, "golden-thread-plugin")
    root = plugin_root if os.path.isdir(plugin_root) else tree

    lines = text.splitlines()
    ignored = set()
    remaining = []

    for line in lines:
        if line.startswith("lint-ignore:"):
            values = line[len("lint-ignore:"):]
            ignored.update(
                value.strip() for value in values.split(",") if value.strip()
            )
        else:
            remaining.append(line)

    nonempty_remaining = [line for line in remaining if line.strip()]
    if not nonempty_remaining:
        result.append("R64 the brief is empty")
    else:
        last = nonempty_remaining[-1].rstrip()
        if not last.endswith(_ENDINGS) and not last.startswith("#"):
            result.append(
                "R64 the brief looks cut off: last line is %r" % last[-60:]
            )

    if text.count("```") % 2:
        result.append("R64 odd number of triple backticks: a code fence is unclosed")

    lowercase_text = text.lower()
    if not any(word in lowercase_text for word in _CREATION_WORDS):
        seen = set()
        for match in _BACKTICKED_NAME.finditer(text):
            name = match.group(2).strip()
            if name in seen or not name.lower().endswith(_EXTENSIONS):
                continue
            seen.add(name)
            if name in ignored:
                continue
            if not _exists_under(root, name):
                result.append(
                    "R51 names a file that is not in the tree: %s" % name
                )

    for path in reads or []:
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as stream:
                read_text = stream.read()
        except OSError:
            continue

        line_numbers = [
            number
            for number, line in enumerate(read_text.splitlines(), 1)
            if _PRIVATE_ADDRESS.search(line)
        ]
        if line_numbers:
            result.append(
                "R47b %s has private addresses on lines %s; "
                "pass --excerpt that avoids them"
                % (
                    path,
                    ", ".join(str(number) for number in line_numbers[:5]),
                )
            )

    if "tests that must pass" not in lowercase_text:
        result.append("R50 no 'Tests that must pass' section")

    if not any(_RARE_INPUTS.match(line) for line in lines):
        result.append("R70 no 'Rare inputs:' line")

    return result


def main(argv=None):
    """Run the command-line brief check."""
    parser = argparse.ArgumentParser(prog="dart_lint.py")
    parser.add_argument("brief")
    parser.add_argument("--tree", required=True)
    parser.add_argument("--read", action="append", default=[])
    arguments = parser.parse_args(argv)

    try:
        with open(
            arguments.brief, "r", encoding="utf-8", errors="replace"
        ) as stream:
            text = stream.read()
    except OSError as error:
        print("cannot read brief: %s" % (error.strerror or error))
        return 1

    problems = findings(text, arguments.tree, arguments.read)
    if problems:
        for problem in problems:
            print(problem)
        return 1

    print("brief ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
