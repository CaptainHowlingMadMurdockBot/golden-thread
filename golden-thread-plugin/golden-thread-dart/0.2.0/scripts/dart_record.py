"""Append completed DART build records to a ledger."""

import argparse
import datetime
import errno
import json
import os
import sys


HEADER = "when\ttitle\tcommit\tstages"


def _clean(value):
    """Return a field with characters that would disrupt the ledger removed."""
    return str(value).replace("\t", " ").replace("\r", " ").replace("\n", " ")


def row(title, commit, stages, when):
    """Build one tab-separated ledger row without a trailing newline."""
    stage_results = ",".join(
        "{}={}".format(_clean(name), "ok" if result is True else "FAIL")
        for name, result in stages.items()
    )
    if not stage_results:
        stage_results = "-"

    return "\t".join(
        (_clean(when), _clean(title), _clean(commit), stage_results)
    )


def append(ledger, title, commit, stages, when=None):
    """Append a row to the ledger and confirm that it is present on disk."""
    if when is None:
        when = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")

    ledger = os.fspath(ledger)
    parent = os.path.dirname(os.path.abspath(ledger))
    os.makedirs(parent, exist_ok=True)

    ledger_row = row(title, commit, stages, when)
    flags = os.O_RDWR | os.O_CREAT | os.O_APPEND
    flags |= getattr(os, "O_BINARY", 0)

    descriptor = os.open(ledger, flags, 0o666)
    try:
        size = os.fstat(descriptor).st_size
        if size == 0:
            text = HEADER + "\n" + ledger_row + "\n"
        else:
            os.lseek(descriptor, -1, os.SEEK_END)
            final_byte = os.read(descriptor, 1)
            prefix = "" if final_byte == b"\n" else "\n"
            text = prefix + ledger_row + "\n"

        encoded = text.encode("utf-8")
        written = os.write(descriptor, encoded)
        if written != len(encoded):
            raise OSError(errno.EIO, "short write")
    finally:
        os.close(descriptor)

    with open(ledger, "rb") as ledger_file:
        contents = ledger_file.read()

    return ledger_row.encode("utf-8") in contents.split(b"\n")


def _load_stages(path):
    if path is None:
        return {}

    with open(path, "r", encoding="utf-8") as stages_file:
        stages = json.load(stages_file)

    if not isinstance(stages, dict):
        raise ValueError("stages file must contain a JSON object")
    if any(not isinstance(value, bool) for value in stages.values()):
        raise ValueError("stage results must be booleans")

    return stages


def main(argv=None):
    parser = argparse.ArgumentParser(prog="recordstage")
    parser.add_argument("--ledger", required=True, metavar="FILE")
    parser.add_argument("--title", required=True, metavar="T")
    parser.add_argument("--commit", required=True, metavar="SHA")
    parser.add_argument("--stages", metavar="FILE")
    arguments = parser.parse_args(argv)

    if not arguments.title or not arguments.commit:
        print("record: failed: title and commit must not be empty")
        return 1

    try:
        stages = _load_stages(arguments.stages)
        written = append(
            arguments.ledger,
            arguments.title,
            arguments.commit,
            stages,
        )
    except Exception as error:
        print("record: failed: {}".format(error))
        return 1

    if written:
        print("record: written")
        return 0

    print("record: failed: row not found in ledger")
    return 1


if __name__ == "__main__":
    sys.exit(main())
