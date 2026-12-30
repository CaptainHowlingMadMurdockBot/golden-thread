import argparse
import json
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor


_RAN_TESTS = re.compile(r"^Ran\s+(\d+)\s+tests\s+in\b")
_POSITIVE_SKIP = re.compile(
    r"\b(?:skip|skipped|skips)\s*(?:=|:)\s*[1-9]\d*"
    r"|\b[1-9]\d*\s+(?:skip|skipped|skips)\b",
    re.IGNORECASE,
)


class _RunResult(tuple):
    def __new__(cls, returncode, output):
        value = super().__new__(cls, (returncode, output))
        value.output = output
        return value


def _clean_result(returncode, output):
    if returncode != 0:
        return False, "runner returned {}".format(returncode)

    lines = str(output).splitlines()
    ran_index = None
    tests = 0

    for index, line in enumerate(lines):
        match = _RAN_TESTS.match(line)
        if match:
            ran_index = index
            tests = int(match.group(1))
            break

    if ran_index is None or tests <= 0:
        return False, "no positive test count reported"

    if not any(line.startswith("OK") for line in lines[ran_index + 1 :]):
        return False, "no later OK reported"

    if _POSITIVE_SKIP.search(str(output)):
        return False, "tests were skipped"

    return True, ""


def screen(candidates, base, gate_version, run, parallel=4):
    workers = max(1, int(parallel))

    def execute(candidate):
        item = candidate["item"]
        commit = candidate["commit"]
        try:
            result = run(item, commit, base)
            return candidate, result
        except Exception as error:
            return candidate, (-1, str(error))

    with ThreadPoolExecutor(max_workers=workers) as executor:
        results = list(executor.map(execute, candidates))

    rows = []
    for candidate, result in results:
        item = candidate["item"]
        commit = candidate["commit"]
        try:
            returncode, output = result
        except Exception as error:
            returncode, output = -1, str(error)

        clean, reason = _clean_result(returncode, output)
        row = {
            "item": item,
            "commit": commit,
            "base": base,
            "gate_version": gate_version,
            "clean": clean,
            "reason": reason,
        }
        if hasattr(result, "output"):
            row["output"] = result.output
        rows.append(row)

    return rows


def valid(row, commit, base, gate_version):
    return (
        row.get("clean") is True
        and row.get("commit") == commit
        and row.get("base") == base
        and row.get("gate_version") == gate_version
    )


def _main_screen(args):
    with open(args.candidates, "r", encoding="utf-8") as handle:
        candidates = json.load(handle)

    command = list(args.cmd)

    def run(item, commit, base):
        expanded = [
            argument.replace("{item}", str(item))
            .replace("{commit}", str(commit))
            .replace("{base}", str(base))
            for argument in command
        ]
        try:
            completed = subprocess.run(
                expanded,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                check=False,
            )
            output = (completed.stdout or "") + (completed.stderr or "")
            return _RunResult(completed.returncode, output)
        except Exception as error:
            return _RunResult(-1, str(error))

    rows = screen(candidates, args.base, args.gate, run)
    for row in rows:
        print(json.dumps(row))

    return 0 if all(row["clean"] for row in rows) else 1


def main(argv=None):
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)

    screen_parser = subparsers.add_parser("screen")
    screen_parser.add_argument("--candidates", required=True)
    screen_parser.add_argument("--base", required=True)
    screen_parser.add_argument("--gate", required=True)
    screen_parser.add_argument("--cmd", nargs=argparse.REMAINDER, required=True)

    args = parser.parse_args(argv)
    if args.command == "screen":
        return _main_screen(args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
