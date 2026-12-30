#!/usr/bin/env python3
"""Test-module selection for the build gate (read-only).

select(tests_dir, changed_files, named=None, exclude=()) -> sorted module names:
  1. `named` exists and the change brings no test file -> only `named`;
  2. else the test files the change brings;
  3. else every test module whose text names a changed file (stem for .py,
     base name otherwise; bounded so `foo` does not match `foo-bar` or `xfoo`),
     ignoring MANIFEST.json and module.json;
  4. excluded and missing modules are dropped.
"""

import re
import sys
from pathlib import Path, PurePosixPath

IGNORED = frozenset({"MANIFEST.json", "module.json"})


def _posix(path):
    return PurePosixPath(str(path).replace("\\", "/"))


def own_tests(changed_files):
    """Module names of the test files the change itself brings."""
    mods = set()
    for changed in changed_files:
        path = _posix(changed)
        if (
            path.name.startswith("test_")
            and path.suffix == ".py"
            and path.parent.name == "tests"
        ):
            mods.add(path.stem)
    return sorted(mods)


def _keys(changed_files):
    keys = set()
    for changed in changed_files:
        path = _posix(changed)
        if not path.name or path.name in IGNORED:
            continue
        key = path.stem if path.suffix == ".py" else path.name
        if key:
            keys.add(key)
    return sorted(keys)


def affected(tests_dir, changed_files):
    """Test modules whose text names a changed file, with bounded names."""
    keys = _keys(changed_files)
    if not keys:
        return []
    pattern = re.compile(
        r"(?<![\w-])(?:" + "|".join(re.escape(k) for k in keys) + r")(?![\w-])"
    )
    mods = []
    for path in sorted(Path(tests_dir).glob("test_*.py")):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if pattern.search(text):
            mods.append(path.stem)
    return sorted(mods)


def select(tests_dir, changed_files, named=None, exclude=()):
    tests_dir = Path(tests_dir)
    changed_files = [str(c) for c in changed_files]
    own = own_tests(changed_files)
    if named and not own and (tests_dir / f"{named}.py").is_file():
        mods = [named]
    else:
        mods = own or affected(tests_dir, changed_files)
    excluded = set(exclude or ())
    return sorted(
        m
        for m in set(mods)
        if m not in excluded and (tests_dir / f"{m}.py").is_file()
    )


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("tests_dir")
    parser.add_argument("changed", nargs="*")
    parser.add_argument("--named", default=None)
    parser.add_argument("--exclude", action="append", default=[])
    args = parser.parse_args(argv)
    for mod in select(args.tests_dir, args.changed, args.named, args.exclude):
        print(mod)
    return 0


if __name__ == "__main__":
    sys.exit(main())
