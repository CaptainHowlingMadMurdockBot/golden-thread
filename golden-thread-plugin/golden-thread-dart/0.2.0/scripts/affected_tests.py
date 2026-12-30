"""Find candidate tests to run first, not a completeness guarantee.

An empty result means none found, not none needed. A non-empty result is
not exhaustive either: a test can reach edited code through importlib,
runpy, a subprocess or another test file.
The scan assumes a stable tree the user owns; a tree swapped during the
scan and Windows junctions are accepted limits.
"""

import argparse
import json
import os
from pathlib import Path
import re
import stat
import sys
import tokenize


def _refuse(reason, path):
    sys.exit(f"refused: {reason} {path}")


def _kind(path):
    try:
        mode = os.lstat(path).st_mode
    except OSError as exc:
        _refuse(str(exc), path)
    if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
        _refuse("not a regular file or real directory", path)
    return mode


def _words(names):
    return re.compile(r"(?<!\w)(?:" +
                      "|".join(re.escape(n) for n in sorted(names)) +
                      r")(?!\w)")


def _normalize(text):
    return text.replace('"', "'").casefold()


def scan(tests_dir, edit_files, behavior=None):
    root = Path(tests_dir)
    edits = list(edit_files)
    if not edits:
        _refuse("no edit files supplied for", root)
    if behavior == "":
        _refuse("empty behavior for", root)
    if not stat.S_ISDIR(_kind(root)):
        _refuse("not a directory", root)

    names = set()
    for edit in edits:
        path = Path(edit)
        try:
            if not stat.S_ISREG(os.stat(path).st_mode):
                _refuse("edit is not a regular file", path)
            with open(path, "rb") as source:
                source.read(1)
        except OSError as exc:
            _refuse(str(exc), path)
        names.update((path.name, path.stem))

    def walk_error(exc):
        _refuse(str(exc), exc.filename or root)

    texts = {}
    for directory, dirs, files in os.walk(
            root, onerror=walk_error, followlinks=False):
        for name in dirs + files:
            path = Path(directory) / name
            mode = _kind(path)
            if stat.S_ISREG(mode) and path.suffix == ".py":
                try:
                    with tokenize.open(path) as source:
                        texts[path.relative_to(root).as_posix()] = source.read()
                except (OSError, UnicodeError, SyntaxError, LookupError) as exc:
                    _refuse(str(exc), path)

    pattern = _words(names)
    phrase = _normalize(behavior) if behavior is not None else None
    seed = {
        path for path, text in texts.items()
        if pattern.search(text) or
        (phrase is not None and phrase in _normalize(text))
    }
    found = set(seed)
    frontier = set(seed)
    while frontier:
        pattern = _words({Path(path).stem for path in frontier})
        frontier = {
            path for path, text in texts.items()
            if path not in found and pattern.search(text)
        }
        found.update(frontier)

    def tests(paths):
        return sorted(path for path in paths
                      if Path(path).name.startswith("test_"))

    return {"affected": tests(found), "direct": tests(seed), "complete": False}


def find(tests_dir, edit_files, behavior=None):
    return scan(tests_dir, edit_files, behavior)["affected"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tests-dir", required=True)
    parser.add_argument("--edit", nargs="+", required=True)
    parser.add_argument("--behavior")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    result = scan(args.tests_dir, args.edit, args.behavior)
    if args.json:
        print(json.dumps(result))
    else:
        for path in result["affected"]:
            print(path)


if __name__ == "__main__":
    main()
