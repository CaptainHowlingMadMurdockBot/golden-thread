"""Command line for the weekly archive job."""
import argparse
import json
import os
import stat
import sys

SETTINGS = {"max_files": 100}
MAX_RUN_BYTES = 64 * 1024


def build_parser():
    p = argparse.ArgumentParser(prog="archive", allow_abbrev=False)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--run-file")
    return p


def read_run_file(path):
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_RUN_BYTES:
            raise ValueError("the run file must be a small regular file")
        with os.fdopen(fd, "rb", closefd=False) as fh:
            try:
                doc = json.loads(fh.read(MAX_RUN_BYTES + 1).decode("utf-8"))
            except (ValueError, RecursionError):
                raise ValueError("the run file is not usable JSON")
    finally:
        os.close(fd)
    return doc if isinstance(doc, dict) else {}


def limit_for(run):
    asked = run.get("max_files", SETTINGS["max_files"])
    if isinstance(asked, bool) or not isinstance(asked, int) or asked < 0:
        asked = SETTINGS["max_files"]
    return min(asked, SETTINGS["max_files"])


def main(argv):
    args = build_parser().parse_args(argv)
    run = read_run_file(args.run_file) if args.run_file else {}
    print("would archive up to", limit_for(run), "files")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
