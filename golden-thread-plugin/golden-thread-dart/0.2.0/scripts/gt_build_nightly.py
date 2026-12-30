#!/usr/bin/env python3
"""Run the worker's nightly test command once and record the result."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile


_COUNT = re.compile(r"Ran ([0-9]+) tests? in\b")
_OK = re.compile(r"OK(?: \((?:skipped|expected failures)=[0-9]+"
                 r"(?:, (?:skipped|expected failures)=[0-9]+)*\))?")


def _passed(returncode, output):
    if returncode != 0:
        return False
    counted = False
    for line in output.splitlines():
        line = line.strip()
        match = _COUNT.match(line)
        if match:
            counted = int(match.group(1)) > 0
        elif counted and _OK.fullmatch(line):
            return True
    return False


def _previous_failures(store):
    try:
        with store.open(encoding="utf-8") as stream:
            data = json.load(stream)
    except FileNotFoundError:
        return set()
    if not isinstance(data, dict) or not isinstance(data.get("failed"), list):
        raise ValueError("nightly store must contain a failed list")
    if not all(isinstance(module, str) for module in data["failed"]):
        raise ValueError("invalid module name in nightly store")
    return set(data["failed"])


def _save(store, report):
    store.parent.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.NamedTemporaryFile(
        mode="w", dir=store.parent, encoding="utf-8", delete=False
    )
    try:
        with tmp:
            json.dump(report, tmp, indent=2)
            tmp.write("\n")
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp.name, store)
    finally:
        if os.path.exists(tmp.name):
            os.unlink(tmp.name)


def nightly(modules, run, store, commit, now):
    store = Path(store)
    previous = _previous_failures(store)
    ran = list(modules)
    if not ran:
        raise ValueError("no test modules found; nightly store unchanged")
    failed = {module for module in ran if not _passed(*run(module))}
    report = {
        "commit": commit,
        "timestamp": now,
        "ran": ran,
        "failed": sorted(failed),
        "new_failures": sorted(failed - previous),
        "fixed": sorted(previous.intersection(ran) - failed),
    }
    _save(store, report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tests-dir", type=Path, required=True)
    parser.add_argument("--store", type=Path, required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command
    if command[:1] == ["--"]:
        command = command[1:]
    if not command:
        parser.error("a runner command is required")

    directory = args.tests_dir.resolve()
    env = os.environ.copy()
    search = [str(directory)]
    if env.get("PYTHONPATH"):
        search.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(search)

    def run(module):
        proc = subprocess.run(command + [module], env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, errors="replace")
        return proc.returncode, proc.stdout

    try:
        modules = sorted(p.stem for p in directory.iterdir()
                         if p.match("test_*.py") and p.is_file())
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        report = nightly(modules, run, args.store, args.commit, now)
    except (OSError, ValueError) as exc:
        parser.exit(2, f"{parser.prog}: {exc}\n")
    print(json.dumps(report))
    return int(bool(report["new_failures"]))


if __name__ == "__main__":
    raise SystemExit(main())
