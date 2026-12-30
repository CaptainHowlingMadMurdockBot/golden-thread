"""Utilities for evaluating generated test files."""

import ast
import json
import re
import secrets
import shlex


_HARNESS = r'''import sys
_nonce = sys.stdin.readline().rstrip("\n")
import json
import os
import traceback
import unittest

_cwd = os.getcwd()
sys.path.insert(0, _cwd)
sys.path.insert(1, os.path.join(_cwd, "tests"))
_module = sys.argv[1]


def _test_id(test):
    return type(test).__name__ + "." + getattr(test, "_testMethodName", "")


class DartResult(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.rows = {}
        self.meta = []

    def startTest(self, test):
        super().startTest(test)
        if isinstance(test, unittest.case.TestCase):
            self.rows[_test_id(test)] = {"outcome": "pass", "detail": ""}

    def addSuccess(self, test):
        super().addSuccess(test)
        if isinstance(test, unittest.case.TestCase):
            self.rows[_test_id(test)] = {"outcome": "pass", "detail": ""}

    def addFailure(self, test, err):
        super().addFailure(test, err)
        if isinstance(test, unittest.case.TestCase):
            self.rows[_test_id(test)] = {
                "outcome": "fail",
                "detail": self._exc_info_to_string(err, test)[-2000:],
            }

    def addError(self, test, err):
        super().addError(test, err)
        if isinstance(test, unittest.case.TestCase):
            self.rows[_test_id(test)] = {
                "outcome": "error",
                "detail": self._exc_info_to_string(err, test)[-2000:],
            }
        else:
            self.meta.append("setup")

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        if isinstance(test, unittest.case.TestCase):
            self.rows[_test_id(test)] = {
                "outcome": "skip",
                "detail": str(reason)[-2000:],
            }

    def addExpectedFailure(self, test, err):
        super().addExpectedFailure(test, err)
        if isinstance(test, unittest.case.TestCase):
            self.rows[_test_id(test)] = {
                "outcome": "xfail",
                "detail": self._exc_info_to_string(err, test)[-2000:],
            }

    def addUnexpectedSuccess(self, test):
        super().addUnexpectedSuccess(test)
        if isinstance(test, unittest.case.TestCase):
            self.rows[_test_id(test)] = {
                "outcome": "uxsuccess",
                "detail": "",
            }

    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, err)
        if err is not None and isinstance(test, unittest.case.TestCase):
            kind = "fail" if issubclass(err[0], AssertionError) else "error"
            self.rows[_test_id(test)] = {
                "outcome": kind,
                "detail": self._exc_info_to_string(err, test)[-2000:],
            }


def _walk(test):
    if isinstance(test, unittest.TestSuite):
        for child in test:
            for item in _walk(child):
                yield item
    else:
        yield test


result = DartResult()
try:
    suite = unittest.defaultTestLoader.loadTestsFromName(_module)
    bad = [x for x in _walk(suite) if type(x).__name__ == "_FailedTest"]
    if bad:
        result.meta.append("load")
    suite.run(result)
except BaseException:
    result.meta.append("load")
if result.testsRun == 0:
    result.meta.append("zero")
if result.meta:
    result.rows["__DART_META__"] = {"outcome": "error", "detail": ",".join(result.meta)}
print("@@DARTREC " + _nonce + " " + json.dumps(result.rows, sort_keys=True))
'''


def refuse(job):
    edit = job.get("edit")
    if not isinstance(edit, list) or not edit:
        return "invalid test edit paths"
    pattern = re.compile(r"tests/test\w+\.py")
    if any(not isinstance(x, str) or pattern.fullmatch(x) is None for x in edit):
        return "invalid test path"
    tests = job.get("tests")
    expected = [x[6:-3] for x in edit]
    if not isinstance(tests, list) or len(tests) != len(expected):
        return "invalid tests"
    if len(set(tests)) != len(tests) or set(tests) != set(expected):
        return "invalid tests"
    if "hidden_tests" in job:
        return "hidden tests are not allowed"
    if "generate" in job:
        return "generate is not allowed"
    if "remove_tests" in job:
        remove = job["remove_tests"]
        if not isinstance(remove, list):
            return "invalid remove_tests"
        shape = re.compile(r"(test\w*):([A-Za-z_]\w*)\.(test\w*)")
        for item in remove:
            match = shape.fullmatch(item) if isinstance(item, str) else None
            if match is None or match.group(1) not in tests:
                return "invalid remove_tests"
        if len(set(remove)) != len(remove):
            return "invalid remove_tests"
    return ""


def meta_reason(meta, rows):
    """Why the harness flagged the module, kept in the message: 'load' (an import error or a module that is not
    there) or 'zero' (no test ran), plus the tail of the first recorded error. Always starts with ' ('."""
    detail = meta.get("detail") if isinstance(meta, dict) else ""
    detail = detail if isinstance(detail, str) else ""
    words = {"load": "a test module raised on import or was not found", "zero": "no test ran",
             "setup": "setUpClass or setUpModule raised: the new file or name does not exist yet, so check for it inside "
                      "setUp or each test, never in setUpClass or at module level"}
    text = ", ".join(words.get(part, part[:40]) for part in detail.split(",") if part) or "no reason recorded"
    for row in rows.values():
        if isinstance(row, dict) and isinstance(row.get("detail"), str) and row["detail"].strip():
            lines = [l.strip() for l in row["detail"].strip().splitlines() if l.strip()]
            last = lines[-1][:160]                      # the exception itself: a tail cut would lose it
            where = next((l[:120] for l in reversed(lines[:-1]) if l.startswith("File ")), "")
            text += "; first error: " + last + (" at " + where if where else "")
            break
    return " (" + text + ")"


def records(root, module, run):
    nonce = secrets.token_hex(16)
    command = (
        "printf '%s\\n' " + shlex.quote(nonce)
        + " | python3 -B -c " + shlex.quote(_HARNESS)
        + " " + shlex.quote(module)
    )
    try:
        rc, output, timed_out = run(command)
    except Exception as exc:
        return {}, "runner failed: " + str(exc)
    if timed_out:
        return {}, "tests timed out"
    if rc != 0:
        return {}, "test runner failed"
    prefix = "@@DARTREC " + nonce + " "
    lines = [line for line in output.splitlines() if line.startswith(prefix)]
    if len(lines) != 1:
        return {}, "invalid test record"
    try:
        data = json.loads(lines[0][len(prefix):])
    except Exception:
        return {}, "invalid test record"
    if not isinstance(data, dict):
        return {}, "invalid test record"
    meta = data.pop("__DART_META__", None)
    if meta is not None:
        return {}, "tests could not be loaded or ran" + meta_reason(meta, data)
    allowed = {"pass", "fail", "error", "skip", "xfail", "uxsuccess"}
    for key, value in data.items():
        if not isinstance(key, str) or not isinstance(value, dict):
            return {}, "invalid test record"
        if set(value) != {"outcome", "detail"}:
            return {}, "invalid test record"
        if value["outcome"] not in allowed or not isinstance(value["detail"], str):
            return {}, "invalid test record"
    if not data:
        return {}, "zero tests ran"
    return data, ""


def sources(path):
    try:
        with open(path, encoding="utf-8") as handle:
            tree = ast.parse(handle.read(), filename=path)
    except (OSError, SyntaxError, UnicodeError):
        return {}
    result = {"": ast.dump(tree)}
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if child.name.startswith("test"):
                        result[node.name + "." + child.name] = ast.dump(child)
    return result


def judge(before, after, before_src, after_src, removed=()):
    rows = []
    for test_id in sorted(after):
        if test_id not in before:
            state = "new"
        else:
            old_source = before_src.get(test_id)
            new_source = after_src.get(test_id)
            if old_source is None or new_source is None:
                changed = before_src.get("") != after_src.get("")
            else:
                changed = old_source != new_source
            state = "changed" if changed else "unchanged"
        row = after[test_id]
        rows.append((test_id, state, row["outcome"], row["detail"]))

    problems = []
    removed = set(removed)
    gone = removed & (set(before) - set(after))
    missing = sorted(set(before) - set(after) - gone)
    if missing:
        problems.append("missing tests: " + ", ".join(missing))
    missing_src = sorted(
        key for key in before_src
        if key and key not in after_src and key not in gone
    )
    if missing_src:
        problems.append("missing sources: " + ", ".join(missing_src))
    still_there = sorted(removed & set(after))
    if still_there:
        problems.append("listed for removal but still there: " + ", ".join(still_there))
    not_before = sorted(removed - set(before))
    if not_before:
        problems.append(
            "listed for removal but not in the tests before: " + ", ".join(not_before)
        )

    transitions = []
    for test_id, old in before.items():
        if test_id in after:
            new_outcome = after[test_id]["outcome"]
            if new_outcome in {"skip", "xfail", "uxsuccess"}:
                if old["outcome"] != new_outcome:
                    transitions.append(test_id)
    if transitions:
        problems.append("tests became non-running: " + ", ".join(sorted(transitions)))

    bad_unchanged = []
    for test_id, state, outcome, detail in rows:
        if state == "unchanged" and outcome in {"fail", "error"}:
            if before.get(test_id, {}).get("outcome") not in {"fail", "error"}:
                bad_unchanged.append(test_id)
    if bad_unchanged:
        problems.append("unchanged tests became red: " + ", ".join(bad_unchanged))

    # The build refuses a red test_unchanged_* (check_hidden) with nothing sent, so it is refused here, where the
    # writer can still answer it.
    wrong = [test_id for test_id, state, outcome, detail in rows
             if state != "unchanged" and outcome in {"fail", "error"}
             and test_id.rsplit(".", 1)[-1].startswith("test_unchanged_")]
    if wrong:
        problems.append("a test_unchanged_* test must pass on the unchanged code and these do not: " +
                        ", ".join(wrong) + " (assert only what the code does today, or rename the test without "
                        "that prefix, whatever name the task gave it)")

    newly_red = []
    for test_id, state, outcome, detail in rows:
        if outcome == "fail" and (
            state == "new" or before.get(test_id, {}).get("outcome") == "pass"
        ):
            newly_red.append(test_id)
    if not newly_red:
        errors = sorted(
            test_id
            for test_id, state, outcome, detail in rows
            if state in {"new", "changed"} and outcome == "error"
        )
        if errors:
            problems.append(
                "no newly failing tests: "
                + str(len(errors))
                + " new or changed test(s) raised an error instead of failing an assertion ("
                + ", ".join(errors)
                + "); on the unchanged code a test must fail by an assertion: check that a name the change adds exists with an assertion, for example self.assertTrue(hasattr(module, 'name')), before calling it"
            )
        else:
            problems.append("no newly failing tests")

    return "; ".join(problems), rows


def report(rows):
    lines = []
    for test_id, state, outcome, detail in rows:
        lines.append(test_id + "  " + state + "  " + outcome)
        if state in {"new", "changed"} and outcome in {"fail", "error"}:
            lines.extend("  " + line for line in detail.splitlines())
    return "\n".join(lines)
