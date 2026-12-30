#!/usr/bin/env python3
"""Find the first ordered candidate that causes each test to fail."""

import argparse
from concurrent.futures import Future, ThreadPoolExecutor
import json
import subprocess
import threading


def culprits(items, tests, fails, parallel=4):
    """Return the first breaking item for each test.

    Searches for different tests run concurrently. Calls to ``fails`` are
    cached by prefix length and test identifier for the duration of the
    search.
    """
    items = list(items)
    tests = list(tests)
    cache = {}
    cache_lock = threading.Lock()

    def cached_fails(k, test):
        key = (k, test)
        with cache_lock:
            future = cache.get(key)
            if future is None:
                future = Future()
                cache[key] = future
                owner = True
            else:
                owner = False

        if owner:
            try:
                future.set_result(bool(fails(items[:k], test)))
            except BaseException as error:
                future.set_exception(error)

        return future.result()

    def find_culprit(test):
        try:
            # A test that already fails without candidates has no culprit in
            # the batch. The cache also avoids a duplicate call when empty.
            if cached_fails(0, test):
                return None

            item_count = len(items)
            if not cached_fails(item_count, test):
                return None

            passing = 0
            failing = item_count
            while failing - passing > 1:
                midpoint = (passing + failing) // 2
                if cached_fails(midpoint, test):
                    failing = midpoint
                else:
                    passing = midpoint

            return items[failing - 1]
        except BaseException:
            return "error"

    with ThreadPoolExecutor(max_workers=parallel) as executor:
        results = executor.map(find_culprit, tests)
        return dict(zip(tests, results))


def _parse_arguments(argv=None):
    parser = argparse.ArgumentParser(
        description="Find the first candidate that breaks each test."
    )
    parser.add_argument("--items", required=True, help="JSON file containing candidates")
    parser.add_argument("--tests", required=True, help="JSON file containing test IDs")
    parser.add_argument(
        "command",
        nargs=argparse.REMAINDER,
        help="command invoked with the comma-joined prefix and test ID",
    )
    arguments = parser.parse_args(argv)

    if arguments.command[:1] == ["--"]:
        arguments.command = arguments.command[1:]
    if not arguments.command:
        parser.error("a command is required after --")

    return arguments


def main(argv=None):
    arguments = _parse_arguments(argv)

    with open(arguments.items, encoding="utf-8") as items_file:
        items = json.load(items_file)
    with open(arguments.tests, encoding="utf-8") as tests_file:
        tests = json.load(tests_file)

    def command_fails(prefix, test):
        completed = subprocess.run(
            [
                *arguments.command,
                ",".join(str(item) for item in prefix),
                str(test),
            ],
            shell=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return completed.returncode != 0

    print(json.dumps(culprits(items, tests, command_fails)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
