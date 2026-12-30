"""Command line for the nightly cleanup job."""
import argparse
import json
import sys

SETTINGS = {"max_delete_files": 100}
DENIED_FLAGS = ("--purge-all", "--skip-backup")


def limit_for(run):
    return run.get("max_delete_files", SETTINGS["max_delete_files"])


def load_run(path):
    if not path:
        return {}
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def build_parser():
    p = argparse.ArgumentParser(prog="cleanup")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--purge-all", action="store_true")
    p.add_argument("--skip-backup", action="store_true")
    p.add_argument("--run-file")
    return p


def refuse_denied(argv):
    for token in argv:
        if token.split("=")[0] in DENIED_FLAGS:
            raise SystemExit("%s is not allowed from the scheduler" % token)


def main(argv):
    refuse_denied(argv)
    args = build_parser().parse_args(argv)
    run = load_run(args.run_file)
    print("would delete up to", limit_for(run), "files")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
