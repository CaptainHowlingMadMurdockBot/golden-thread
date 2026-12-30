#!/usr/bin/env python3
"""Sync AGENTS.md from CLAUDE.md, or check whether they match.

sync returns 0 on success, 1 on write failure, and 2 when CLAUDE.md is
missing. check returns 0 when files match and 1 otherwise.
"""

import argparse
import os
import stat
import sys
import tempfile
from pathlib import Path


def regular_file(path):
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except FileNotFoundError:
        return False


def atomic_write(path, data, mode):
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".AGENTS.md.")
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        if os.name != "nt":
            os.chmod(temporary, mode)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("sync", "check"))
    parser.add_argument("--vault", required=True, type=Path)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    source = args.vault / "CLAUDE.md"
    destination = args.vault / "AGENTS.md"
    if not source.is_file():
        print(f"error: missing {source}", file=sys.stderr)
        return 2

    data = source.read_bytes()
    mode = stat.S_IMODE(source.stat().st_mode)
    if args.command == "check":
        if not regular_file(destination):
            return 1
        try:
            return 0 if destination.read_bytes() == data else 1
        except OSError:
            return 1

    symlink = destination.is_symlink()
    same = regular_file(destination) and not symlink
    if same:
        try:
            same = destination.read_bytes() == data
        except OSError:
            same = False
    if same:
        print("unchanged")
        return 0
    action = "replace" if symlink else ("update" if destination.exists() else "create")
    if args.dry_run:
        print(f"would {action} {destination}")
        return 0
    try:
        atomic_write(destination, data, mode)
    except OSError as error:
        reason = error.strerror or str(error)
        print(f"error: cannot write {destination}: {reason}", file=sys.stderr)
        return 1
    print(f"{action}d {destination}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
