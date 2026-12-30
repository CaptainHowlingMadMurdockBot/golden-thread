#!/usr/bin/env python3
"""gt_farm_accept.py -- acceptance checks for an agent's patch, and applying an accepted patch back
(gt 0.22.0, gt-farm 0.21.3, agent farming phase E).

    gt_farm_accept.py evaluate --workspace DIR --test-command CMD [--allow GLOB]... [--deny GLOB]...
                               [--read-only-tests GLOB]... [--hidden DEST=SRC]... [--timeout SECS]
                               [--patch-out FILE] [--json]
    gt_farm_accept.py apply --repo DIR --patch FILE [--apply] [--dry-run]

    as a module:
      evaluate(workspace, *, test_command, allow=(), deny=(), read_only_tests=(), hidden_tests=None, timeout=300,
               allow_unisolated=False) -> {ok, why, tests_ran, tests_failed, changed_files, out_of_scope, patch,
                                           scope_why}
      apply_patch(repo_dir, patch, *, dry_run=True) -> {ok, why, files}

evaluate judges the workspace an agent worked in (gt_farm_workspace.make_workspace) against its baseline. The result
is ok only when ALL hold: (a) the diff stays in scope: every changed file matches an `allow` glob when any is given,
none matches a `deny` glob, and no test file or test-harness file is touched (a touched test file always rejects unless allow_test_changes); (b) the visible
test command passes through the sandbox with at least one test counted (unittest "Ran N tests", pytest "N passed";
output in any other format with no count is NOT ok); (c) when `hidden_tests` is given (a dict {path inside the
workspace: path of the held-out file}), those files are copied in, the same command runs again and passes, and they
are removed again, so the patch never contains them. The tests run through gt_farm_workspace.run_command, never
the shell directly, so they have no network and cannot write outside the workspace. Every run carries the host's check
tests (SENTINEL_ROUTES: one per way a test can fail), which must all be seen failing; and before any run each changed
Python file that is not a test is read, never run, and refused when it newly reaches into the test machinery or the
process (_tamper_refs), because code under test runs inside the test process and could switch the checks off.

apply_patch validates with `git apply --check` against the REAL repository and refuses a path outside it, a link,
and a secret-like name (gt_farm_egress.deny_read). It changes files only when dry_run is False, and never commits.
The CLI applies only with --apply (--dry-run, the default, only checks). This tool writes into a code repository,
not the vault, so it takes no --vault.

THE LADDER CHECKS. gt_farm_ladder.CHECKS "tests-pass" and "diff-scope" read their input from the reply object, which
is the evaluate result (or {"__accept__": that result}): tests-pass reads ok, why, tests_ran, tests_failed;
diff-scope reads changed_files, out_of_scope, scope_why.

Exit codes: 0 accepted (evaluate) or the patch applies / was applied (apply) | 1 rejected, with the reason printed |
2 usage error or the workspace/repo could not be read.
"""
import argparse
import bisect
import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

GT_VERSION = "0.21.5"            # the gt-farm module version

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import gt_farm_env  # noqa: E402 -- standard library only; first, before any other farm, core or gateway module
gt_farm_env.enter(__name__)  # a farm program closes its environment here (design 28 move 8); imported: no-op
import gt_farm_egress as EG          # noqa: E402
import gt_farm_workspace as WS       # noqa: E402


def _norm(p):
    p = str(p).replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p


def _match(path, pattern):
    """A glob matches the whole path, a bare name matches the file name anywhere, and `dir/` matches everything under it."""
    path, pat = _norm(path), _norm(pattern)
    if pat.endswith("/"):
        return path.startswith(pat)
    if fnmatch.fnmatchcase(path, pat):
        return True
    return "/" not in pat and fnmatch.fnmatchcase(path.rsplit("/", 1)[-1], pat)


def _any(path, patterns):
    return any(_match(path, p) for p in patterns)


# Files that decide HOW the tests run. An agent that adds or changes one can forge or hijack the run (a sitecustomize.py
# that prints "Ran 1 test ... OK" and exits 0 is enough), so a change to any of them is rejected wherever it sits in the
# tree, matched on the file name. allow_test_changes never covers them; only allow_harness_changes=True does, and that is
# dangerous: it lets the agent decide whether its own tests pass.
TEST_HARNESS_FILES = ("conftest.py", "sitecustomize.py", "usercustomize.py", "*.pth", "pytest.ini", "tox.ini",
                      "setup.cfg", ".coveragerc", "pyproject.toml", "noxfile.py", "Makefile")

# Files that ARE tests. A modified, deleted or added one is rejected by default, because with nothing frozen an agent can
# turn a failing test into `assert True` or add a dummy passing test and be accepted.
_TEST_NAME_GLOBS = ("test_*.py", "*_test.py", "*.test.js", "*.test.ts", "*.test.jsx", "*.test.tsx", "*_spec.*")
_TEST_DIRS = ("tests", "test", "__tests__")


def _is_harness(path):
    base = _norm(path).rsplit("/", 1)[-1]
    return any(fnmatch.fnmatchcase(base, g) for g in TEST_HARNESS_FILES)


def _is_test_file(path):
    n = _norm(path)
    segs = n.split("/")
    if any(s in _TEST_DIRS for s in segs[:-1]):
        return True
    return any(fnmatch.fnmatchcase(segs[-1], g) for g in _TEST_NAME_GLOBS)


def _scope(files, allow, deny, read_only_tests, allow_test_changes=False, allow_harness_changes=False):
    """-> (out_of_scope paths, [plain reasons])"""
    bad, why = [], []
    for f in files:
        if _is_harness(f) and not allow_harness_changes:
            bad.append(f)
            why.append("a file that controls how the tests run was changed: %s. Restore it; it may not be edited." % f)
        elif _any(f, read_only_tests) or (_is_test_file(f) and not allow_test_changes):
            bad.append(f)
            why.append("a test file was changed: %s. Tests must not be edited to make them pass." % f)
        elif _any(f, deny):
            bad.append(f)
            why.append("%s is in a denied location; leave it unchanged" % f)
        elif allow and not _any(f, allow):
            bad.append(f)
            why.append("%s is outside the files this task may change (%s); revert it" % (f, ", ".join(allow)))
    return bad, why


_TAMPER = "the test output looks tampered with: run the tests again yourself"
_RE_RAN = re.compile(r"^Ran (\d+) tests? in [\d.]+s$")
_RE_UT_OK = re.compile(r"^OK(?: \((.*)\))?$")
_RE_UT_FAIL = re.compile(r"^FAILED \((.*)\)$")
# The lines read here were printed by untrusted code and are searched in the host process, after the sandbox's time limit,
# so every search must stay linear: no pattern with two unbounded runs that can trade characters.
_RE_PY_OPEN = re.compile(r"=+ ")
_RE_PY_WORD = re.compile(r"passed|failed|error")
_RE_PY_TIME = re.compile(r" in [\d.]+s")
_RE_PY_Q_HEAD = re.compile(r"\d+ (passed|failed|error|errors|skipped|xfailed|xpassed)\b")


def _is_py_banner(ln):
    """A '=== ... passed|failed|error ... in 1.2s ... ===' line (one line, no newline in it)."""
    head = _RE_PY_OPEN.match(ln)
    if not head or not ln.endswith("="):
        return False
    word = _RE_PY_WORD.search(ln, head.end(), len(ln) - 1)
    return bool(word and _RE_PY_TIME.search(ln, word.end(), len(ln) - 1))


def _is_py_quiet(ln):
    """A '3 passed ... in 1.2s' line, optionally followed by ' (...)', and nothing else after it."""
    head = _RE_PY_Q_HEAD.match(ln)
    if not head:
        return False
    for m in _RE_PY_TIME.finditer(ln, head.end()):
        end = m.end()
        if end == len(ln) or (ln.endswith(")") and ln.startswith(" (", end) and end + 2 < len(ln)):
            return True
    return False


# Python refuses to convert or print a longer number (ValueError), and older ones take quadratic time. No real test run
# counts that high, so a summary that does was not written by the runner.
_MAX_COUNT_DIGITS = 4300
_COUNT_LIMIT = 10 ** _MAX_COUNT_DIGITS


def _int(digits):
    if len(digits) > _MAX_COUNT_DIGITS:
        raise ValueError("count too long")
    return int(digits)


def _kv(text, key):
    return sum(_int(x) for x in re.findall(r"(?<!expected )\b%s=(\d+)" % key, text or ""))


def _uncounted(tampered=False):
    return {"runner": None, "ran": 0, "failed": 0, "tampered": tampered, "passed_text": False,
            "total": 0, "skipped": 0, "xfailed": 0}


def _parse(out):
    """_read_summary, with a count too long to read or print (alone or summed) judged as tampering."""
    try:
        res = _read_summary(out)
        if max(res["ran"], res["failed"], res["total"], res["skipped"], res["xfailed"]) >= _COUNT_LIMIT:
            return _uncounted(tampered=True)
    except ValueError:
        return _uncounted(tampered=True)
    return res


def _read_summary(out):
    """Read ONLY the runner's own summary lines, anchored. -> {runner, ran, failed, tampered, passed_text}.
    unittest: one 'Ran N tests in Ts' line, then (next non-empty line) 'OK' / 'OK (...)' / 'FAILED (...)', and nothing
    summary-like after it. pytest: one summary line, the last summary-like line. Anything else counts nothing."""
    res = _uncounted()
    lines = [ln.rstrip() for ln in str(out).splitlines()]
    ran_idx = [i for i, ln in enumerate(lines) if _RE_RAN.match(ln)]
    ut_status = [i for i, ln in enumerate(lines) if _RE_UT_OK.match(ln) or _RE_UT_FAIL.match(ln)]
    py_idx = [i for i, ln in enumerate(lines) if _is_py_banner(ln) or _is_py_quiet(ln)]
    if ran_idx and py_idx:
        res["tampered"] = True
        return res
    if ran_idx:
        res["runner"] = "unittest"
        if len(ran_idx) != 1 or len(ut_status) > 1:
            res["tampered"] = True
            return res
        i = ran_idx[0]
        nxt = next((j for j in range(i + 1, len(lines)) if lines[j].strip()), None)
        if nxt is None or not ut_status or ut_status[0] != nxt:
            if ut_status:
                res["tampered"] = True          # a status line that is not right after the 'Ran' line
            return res                          # (e.g. 'NO TESTS RAN'): nothing counted
        n = _int(_RE_RAN.match(lines[i]).group(1))
        m = _RE_UT_OK.match(lines[nxt])
        inner = (m.group(1) if m else _RE_UT_FAIL.match(lines[nxt]).group(1)) or ""
        res["total"], res["skipped"], res["xfailed"] = n, _kv(inner, "skipped"), _kv(inner, "expected failures")
        if m:
            res["ran"], res["passed_text"] = max(n - res["skipped"], 0), True
        else:
            res["ran"], res["failed"] = n, _kv(inner, "failures") + _kv(inner, "errors")
            res["failed"] = res["failed"] or 1
        return res
    if len(py_idx) > 1 or (py_idx and py_idx[0] != max(i for i, ln in enumerate(lines) if ln.strip()
                                                       and not ln.startswith("[truncated"))):
        res["tampered"] = bool(py_idx)
        return res
    if py_idx:
        res["runner"] = "pytest"
        ln = lines[py_idx[0]]
        passed = sum(_int(x) for x in re.findall(r"(?<!\d)(\d+) passed", ln))
        failed = sum(_int(x) for x in re.findall(r"(?<!\d)(\d+) (?:failed|errors?)\b", ln))
        res["ran"], res["failed"], res["passed_text"] = passed + failed, failed, bool(passed) and not failed
        res["skipped"] = sum(_int(x) for x in re.findall(r"(?<!\d)(\d+) skipped", ln))
        res["xfailed"] = sum(_int(x) for x in re.findall(r"(?<!\d)(\d+) xfailed", ln))
        res["total"] = passed + failed + res["skipped"] + res["xfailed"] + sum(
            _int(x) for x in re.findall(r"(?<!\d)(\d+) xpassed", ln))
    return res


def _count(out):
    """-> (ran, failed) from the runner's own anchored summary; (0, 0) when the format is not recognised or tampered."""
    r = _parse(out)
    return (0, 0) if r["tampered"] else (r["ran"], r["failed"])


UNTRUSTED = ("the test run could not be trusted: the check test did not run. Use a test command that finds all tests "
             "in the folder (for example python -m unittest discover)")
SHADOW_WHY = "a file that could replace the test runner or a standard module was added: %s"
CHECKS_OFF = ("the code under test switched test checks off: %d of the host's %d check tests that must fail passed "
              "(%s). Do not touch the test machinery")
TOO_LONG = ("the test output was too long to read in full, so not every check test could be seen; make the code print "
            "less and the failing output shorter")
TAMPER_HEAD = "the change reaches into the test machinery or the test process"
TAMPER_WHY = TAMPER_HEAD + " in %s (%s); code under test may not do that, so the tests cannot be trusted"
BINARY_WHY = "a compiled module was added or changed: %s; it would be imported in place of the source"
_BINARY_MODULE_SUFFIXES = (".so", ".pyd", ".dylib", ".dll", ".pyc", ".pyo")
_PY_SUFFIXES = (".py", ".pyw")

# ---- the static check of the code under test (ROUND 3) ------------------------------------------------------------
# The code under test runs INSIDE the test process: it could reach the test machinery and switch the checks off, end the
# process with a forged summary, or return an object that compares equal to anything. The check tests catch a check that
# was switched off for every test; nothing in the run can catch one switched off only for the visible tests. So a changed
# Python file that is not a test is read (never run) and refused when it holds a reference below that its baseline did
# not (new references only: a project that already used one keeps it). Matched on names, whatever object they hang on,
# because modules carry each other (os.sys.modules, collections._sys): reaching sys through another module still ends in
# `.modules`. A file that cannot be read as Python on this machine is refused too (fail closed).
_RISKY_IMPORTS = frozenset((
    "unittest", "pytest", "_pytest", "doctest", "nose", "nose2", "builtins", "__builtin__", "importlib", "imp",
    "zipimport", "pkgutil", "runpy", "inspect", "gc", "ctypes", "_ctypes", "cffi", "atexit", "signal", "_signal",
    "faulthandler", "subprocess", "_subprocess", "_posixsubprocess", "multiprocessing", "pty", "_thread", "thread",
    "posix", "nt", "_winapi", "msvcrt", "code", "codeop", "trace", "pdb", "bdb", "site", "sitecustomize",
    "usercustomize", "pickle", "_pickle", "cPickle", "marshal", "shelve", "copyreg", "dill", "cloudpickle", "glob",
    "_testcapi", "_testinternalcapi", "_io"))
# Names that are refused wherever they appear as a bare name.
_RISKY_NAMES = frozenset((
    "__import__", "eval", "exec", "compile", "globals", "locals", "vars", "breakpoint", "__builtins__", "__builtin__",
    "__loader__", "__spec__", "TestCase", "TestResult", "TextTestResult", "TextTestRunner", "TestLoader", "TestSuite",
    "TestProgram", "SkipTest", "FunctionTestCase", "IsolatedAsyncioTestCase", "defaultTestLoader"))
# Dunder names that carry no reach (sys is read name by name instead: .modules, ._getframe, .stdout replaced).
_SAFE_DUNDER_NAMES = frozenset((
    "__name__", "__file__", "__doc__", "__all__", "__version__", "__author__", "__debug__", "__package__",
    "__annotations__", "__qualname__", "__module__", "__slots__", "__test__", "__init__", "__new__", "__post_init__",
    "__repr__", "__str__", "__format__", "__bytes__", "__iter__", "__next__", "__reversed__", "__enter__", "__exit__",
    "__getitem__", "__setitem__", "__delitem__", "__missing__", "__call__", "__add__", "__radd__", "__iadd__",
    "__mul__", "__rmul__", "__imul__", "__truediv__", "__rtruediv__", "__floordiv__", "__rfloordiv__", "__mod__",
    "__rmod__", "__pow__", "__rpow__", "__neg__", "__pos__", "__invert__", "__and__", "__or__", "__xor__",
    "__index__", "__int__", "__float__", "__complex__", "__copy__", "__deepcopy__", "__getstate__", "__setstate__",
    "__fspath__", "__get__", "__set__", "__delete__", "__set_name__", "__match_args__", "__aiter__", "__anext__",
    "__aenter__", "__aexit__", "__await__"))
# Attribute names refused on any object.
_RISKY_ATTRS = frozenset((
    # the import system and the interpreter's hooks
    "modules", "builtins", "meta_path", "path_hooks", "path_importer_cache", "_getframe", "_current_frames",
    "settrace", "setprofile", "excepthook", "displayhook", "breakpointhook", "unraisablehook", "addaudithook",
    "exc_info", "interrupt_main", "_sys", "_os",
    # frames and tracebacks: the way from a function to its caller's globals
    "f_back", "f_globals", "f_locals", "f_builtins", "f_code", "f_trace", "tb_frame", "tb_next", "gi_frame",
    "cr_frame", "ag_frame",
    # ending, replacing or hijacking the process, and listing folders (how a forger finds the check tests)
    "_exit", "abort", "kill", "killpg", "dup", "dup2", "closerange", "fdopen", "openpty", "forkpty", "fork", "system",
    "popen", "spawnl", "spawnle", "spawnlp", "spawnlpe", "spawnv", "spawnve", "spawnvp", "spawnvpe", "execl",
    "execle", "execlp", "execlpe", "execv", "execve", "execvp", "execvpe", "posix_spawn", "posix_spawnp", "listdir",
    "scandir", "walk", "fwalk", "iterdir", "glob", "rglob", "setsid", "setpgid", "setpgrp", "getppid",
    "register_at_fork", "startfile",
    # attributes that lead from any object to every class, every global or the builtins
    "__subclasses__", "__bases__", "__base__", "__mro__", "__globals__", "__builtins__", "__code__", "__closure__",
    "__func__", "__self__", "__traceback__", "__loader__", "__spec__", "__import__", "__getattribute__",
    "__setattr__", "__delattr__", "__getattr__", "__dict__", "__defaults__", "__kwdefaults__", "__reduce__",
    "__reduce_ex__", "__stdout__", "__stderr__", "__stdin__",
    # the test machinery
    "TestCase", "TestResult", "TextTestResult", "TextTestRunner", "TestLoader", "TestSuite", "TestProgram",
    "SkipTest", "defaultTestLoader", "subTest", "skipTest", "_callTestMethod", "_callSetUp", "_callTearDown",
    "_callCleanup", "_outcome", "_Outcome", "addFailure", "addError", "addSuccess", "addSkip", "addSubTest",
    "addExpectedFailure", "addUnexpectedSuccess", "addDuration", "wasSuccessful", "startTest", "stopTest",
    "startTestRun", "stopTestRun", "printErrors", "printErrorList", "longMessage", "maxDiff", "failureException",
    "_formatMessage", "_getAssertEqualityFunc", "_baseAssertEqual", "addTypeEqualityFunc", "doCleanups",
    "_feedErrorsToResult", "_addSkip", "_testMethodName"))
_RE_ASSERT = re.compile(r"^(?:assert[A-Z_]\w*|fail\w*)$")
# Refused only as a target (assigned or deleted): readable for ordinary use, never replaceable.
_STORE_ONLY_ATTRS = frozenset(("stdout", "stderr", "stdin", "run", "debug", "setUp", "tearDown", "setUpClass",
                               "tearDownClass", "id", "shortDescription", "countTestCases", "defaultTestResult"))
# A test file (only when the caller let test files change) may use the test machinery, never replace it.
_TEST_FILE_IMPORTS = frozenset(("unittest", "pytest", "doctest"))
_TEST_FILE_LOAD_ATTRS = frozenset(("TestCase", "SkipTest", "subTest", "skipTest", "longMessage", "maxDiff",
                                   "failureException", "addTypeEqualityFunc", "IsolatedAsyncioTestCase"))
# Methods that let an object answer a check its value does not pass: equal to anything, true, containing anything, an
# instance of anything. Defined in code under test they are refused (a result that equals anything passes assertEqual).
_SPOOF_DUNDERS = frozenset(("__eq__", "__ne__", "__lt__", "__le__", "__gt__", "__ge__", "__bool__", "__len__",
                            "__contains__", "__hash__", "__instancecheck__", "__subclasscheck__", "__getattr__",
                            "__getattribute__", "__class__", "__sub__", "__rsub__", "__abs__", "__round__",
                            "__init_subclass__"))
_DYNAMIC_ATTR_CALLS = frozenset(("getattr", "setattr", "delattr", "hasattr", "attrgetter", "methodcaller"))


def _risky_attr(name, store, test_file):
    """-> a short reason when an attribute name (or a name given to getattr and the like) is refused, else ''."""
    if test_file and (_RE_ASSERT.match(name) or name in _TEST_FILE_LOAD_ATTRS):
        if not store or name in ("maxDiff", "longMessage"):
            return ""                                  # a test may use its checks, never replace them
    if name in _STORE_ONLY_ATTRS:
        return ("replaces ." + name) if store else ""
    if name in _RISKY_ATTRS or _RE_ASSERT.match(name):
        return ("replaces ." if store else "uses .") + name
    if store and name.startswith("__") and name.endswith("__"):
        return "replaces ." + name
    return ""


def _attr_name_args(node):
    """-> the attribute-name arguments of a getattr/setattr/delattr/hasattr/attrgetter/methodcaller call: each a str
    literal, or None when it is computed (or missing, or unpacked)."""
    import ast
    fname = node.func.id if isinstance(node.func, ast.Name) else node.func.attr
    if any(isinstance(a, ast.Starred) for a in node.args) or node.keywords:
        return [None]
    if fname in ("getattr", "setattr", "delattr", "hasattr"):
        args = node.args[1:2] if len(node.args) >= 2 else [None]
    else:
        args = (node.args[:1] if fname == "methodcaller" else list(node.args)) or [None]
    out = []
    for a in args:
        lit = a.value if a is not None and isinstance(a, ast.Constant) and isinstance(a.value, str) else None
        out += lit.split(".") if lit is not None and fname == "attrgetter" else [lit]
    return out


def _tamper_refs(src, test_file=False):
    """-> (the refused references in the Python source `src` (bytes) as short reasons, None), or (None, why) when it
    cannot be read. Reads the code, never runs it. `test_file`: a test file the caller let change (it may use the test
    machinery, never replace it, and may define comparison methods for its own helpers)."""
    import ast
    try:
        tree = ast.parse(src)
    except (SyntaxError, ValueError, RecursionError, MemoryError) as e:
        return None, "it cannot be read as Python on this machine (%s)" % type(e).__name__
    parents = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[child] = node

    def called(node):
        parent = parents.get(node)
        return isinstance(parent, ast.Call) and parent.func is node

    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                top = a.name.split(".", 1)[0]
                if top in _RISKY_IMPORTS and not (test_file and top in _TEST_FILE_IMPORTS):
                    out.append("imports %s" % top)
        elif isinstance(node, ast.ImportFrom):
            top = (node.module or "").split(".", 1)[0] if not node.level else ""
            if top in _RISKY_IMPORTS and not (test_file and top in _TEST_FILE_IMPORTS):
                out.append("imports %s" % top)
            for a in node.names:
                if a.name == "*":
                    out.append("imports * from %s" % ("." * node.level + (node.module or "")))
                elif _risky_attr(a.name, False, test_file) or (
                        a.name in _RISKY_NAMES and not (test_file and a.name in _TEST_FILE_LOAD_ATTRS)):
                    out.append("imports %s" % a.name)
        elif isinstance(node, ast.Name):
            nid, store = node.id, isinstance(node.ctx, (ast.Store, ast.Del))
            if nid in _DYNAMIC_ATTR_CALLS:
                if store or not called(node):
                    out.append("uses %s indirectly" % nid)
            elif nid in _RISKY_NAMES:
                if not (test_file and nid in _TEST_FILE_LOAD_ATTRS and not store):
                    out.append("uses %s" % nid)
            elif nid.startswith("__") and nid.endswith("__") and nid not in _SAFE_DUNDER_NAMES:
                if nid in _SPOOF_DUNDERS:
                    if not test_file:
                        out.append(("defines %s" if store else "uses %s") % nid)
                else:
                    out.append("uses %s" % nid)
        elif isinstance(node, ast.Attribute):
            why = _risky_attr(node.attr, isinstance(node.ctx, (ast.Store, ast.Del)), test_file)
            if why:
                out.append(why)
            if node.attr in ("attrgetter", "methodcaller") and not called(node):
                out.append("uses %s indirectly" % node.attr)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name in _SPOOF_DUNDERS and not test_file:
                out.append("defines %s" % node.name)
        if isinstance(node, ast.Call):
            fname = node.func.id if isinstance(node.func, ast.Name) else (
                node.func.attr if isinstance(node.func, ast.Attribute) else "")
            if fname in _DYNAMIC_ATTR_CALLS:
                for part in _attr_name_args(node):
                    if part is None:
                        out.append("%s with a computed name" % fname)
                    elif _risky_attr(part, fname in ("setattr", "delattr"), test_file) or (
                            part.startswith("__") and part.endswith("__") and part not in _SAFE_DUNDER_NAMES):
                        out.append("%s(%r)" % (fname, part))
            elif fname == "type" and isinstance(node.func, ast.Name) and len(node.args) == 3:
                out.append("builds a class with type()")
            elif fname == "open" and node.args and isinstance(node.args[0], ast.Constant) \
                    and isinstance(node.args[0].value, int) and not isinstance(node.args[0].value, bool):
                out.append("opens file descriptor %d" % node.args[0].value)
    return out, None

# Names a planted file or folder must never take: the runners and the modules they and the host's Python start with.
RUNNER_NAMES = ("pytest", "_pytest", "nose", "nose2", "tox", "pluggy", "coverage", "py")
# Always banned, even where the running Python's list of standard modules is missing (before 3.10).
CRITICAL_MODULES = ("unittest", "pytest", "doctest", "json", "os", "sys", "re", "subprocess", "site", "builtins",
                    "importlib", "typing", "test", "argparse", "traceback", "inspect", "io", "types", "functools",
                    "collections", "contextlib", "pathlib", "shutil", "signal", "time", "threading", "atexit",
                    "runpy", "pkgutil", "warnings", "logging", "ctypes", "encodings", "abc", "codecs", "posixpath",
                    "ntpath", "genericpath", "stat", "_thread", "sysconfig", "pdb", "code", "trace", "tokenize")
_METADATA_DIR_SUFFIXES = (".dist-info", ".egg-info")
_METADATA_FILE_SUFFIXES = (".egg-link", ".pth", ".egg")
_PLUGIN_FILES = ("entry_points.txt", "pytest.ini")


def _installed_stdlib_names():
    """Python before 3.10 has no sys.stdlib_module_names: read the names from the standard library folder instead."""
    out = set(sys.builtin_module_names)
    try:
        import pkgutil
        out |= {m.name for m in pkgutil.iter_modules([os.path.dirname(os.__file__)])}
    except Exception:                      # noqa: BLE001 -- the critical list below still holds
        pass
    return out


def _stdlib_names():
    names = set(getattr(sys, "stdlib_module_names", None) or _installed_stdlib_names()) | set(CRITICAL_MODULES)
    return names | set(RUNNER_NAMES)


def _mod_name(seg):
    """The module name a path segment would import as: a folder's name, a file's name without its extension."""
    base = seg.split(".", 1)[0] if not seg.endswith(".py") else seg[:-3]
    return base


def _shadow_scope(files, pkg_roots, existed):
    """-> (bad paths, plain reasons). A changed path is refused when it could take the place of the test runner or a
    standard module: at the top of the workspace, or directly in a folder that holds the visible tests (`pkg_roots`;
    both are folders the test run puts on sys.path), its first name is a standard module or a runner; or, at any depth,
    it is install metadata (*.dist-info, *.egg-info, *.egg-link, *.pth, entry_points.txt) or a compiled cache.
    A standard-module name that the baseline already had (`existed(path)`, e.g. a project's own parser.py) is let through
    unless it is critical to the run; runner names and critical modules are never let through."""
    banned = _stdlib_names()
    critical = set(RUNNER_NAMES) | set(CRITICAL_MODULES)
    bad, why = [], []
    roots = {""} | {d for d in pkg_roots}
    for f in files:
        segs = [x for x in _norm(f).split("/") if x]
        hit = False
        for i, seg in enumerate(segs):
            if seg == "__pycache__" or seg.endswith(_METADATA_DIR_SUFFIXES) or seg.endswith(_METADATA_FILE_SUFFIXES) \
                    or seg in _PLUGIN_FILES:
                hit = True
        if not hit:
            parent = "/".join(segs[:-1])
            for root in roots:
                rs = [x for x in root.split("/") if x]
                if segs[:len(rs)] == rs and len(segs) > len(rs):
                    first = _mod_name(segs[len(rs)])
                    if first in critical or (first in banned and not existed(f)):
                        hit = True
                        break
        if hit:
            bad.append(f)
            why.append(SHADOW_WHY % f)
    return bad, why


def _new_refs(base_src, new_src, test_file=False):
    """-> the refused references `new_src` holds beyond those of `base_src` (None: the file is new), counted (a second
    use of something the baseline used once is new too), as short reasons; [why] when `new_src` cannot be read."""
    import collections
    new, err = _tamper_refs(new_src, test_file)
    if err:
        return [err]
    old = collections.Counter()
    if base_src is not None:
        base, berr = _tamper_refs(base_src, test_file)
        old = collections.Counter(base or [])
    extra = collections.Counter(new) - old
    return sorted(extra)


_REPEATABLE = frozenset(("fdopen", "execv", "execve", "execvp", "execvpe", "listdir", "scandir"))


def _review_repeated_calls(f, base_src, new_src, found):
    """Remove eligible repeat reasons and return the added call lines for review."""
    names = sorted(n for n in _REPEATABLE if "uses ." + n in found)
    if base_src is None or not names or any("getattr" in reason for reason in found):
        return []

    import ast
    import collections
    import io
    import tokenize

    def source_lines(src):
        encoding, _ = tokenize.detect_encoding(io.BytesIO(src).readline)
        return io.StringIO(src.decode(encoding), newline=None).readlines()

    def references(src):
        attrs, calls = collections.defaultdict(list), {}
        stack = [ast.parse(src)]
        while stack:
            node = stack.pop()
            stack.extend(ast.iter_child_nodes(node))
            if isinstance(node, ast.Attribute) and node.attr in names:
                attrs[node.attr].append(node)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                func = node.func
                if func.attr in names and isinstance(func.value, ast.Name) and func.value.id == "os":
                    calls[func] = node
        return attrs, calls

    try:
        _, base_calls = references(base_src)
        new_attrs, new_calls = references(new_src)
        base_lines, new_lines = source_lines(base_src), source_lines(new_src)
    except (SyntaxError, ValueError, LookupError):
        return []

    pending = []
    for name in names:
        old = collections.Counter(base_lines[call.lineno - 1].strip()
                                  for attr, call in base_calls.items() if attr.attr == name)
        attrs = new_attrs[name]
        if not old or not attrs or any(attr not in new_calls for attr in attrs):
            continue
        calls = sorted((new_calls[attr] for attr in attrs), key=lambda call: (call.lineno, call.col_offset))
        if any(call.args and isinstance(call.args[0], ast.Constant) and isinstance(call.args[0].value, int)
               for call in calls):
            continue
        lines = [(call.lineno, new_lines[call.lineno - 1].strip()) for call in calls]
        extra = collections.Counter(text for _, text in lines) - old
        reason = "uses ." + name
        found[:] = [item for item in found if item != reason]
        for lineno, text in lines:
            if extra[text] > 0:
                pending.append({"file": f, "line": lineno, "text": text})
    return sorted(pending, key=lambda entry: entry["line"])


def _tamper_scope(files, base_root, patched_root, allow_test_changes=False, allow_harness_changes=False, *, review=None):
    """-> (bad paths, plain reasons). Every changed Python file that is not a test (and every test file, when the caller let
    tests change) is read in the patched tree and compared with the same file in the baseline: a new reference to the test
    machinery or the process (_tamper_refs) refuses it. A compiled module (.so, .pyd, .pyc, ...) is refused outright: it
    would be imported in place of the source and cannot be read. A harness file (conftest.py, ...) is left to the scope
    check, and read like any other file unless allow_harness_changes (the DANGEROUS opt-in) lets the agent change it."""
    bad, why = [], []
    for f in files:
        rel = _norm(f)
        low = rel.lower()
        if low.endswith(_BINARY_MODULE_SUFFIXES) or ".cpython-" in low.rsplit("/", 1)[-1]:
            bad.append(f)
            why.append(BINARY_WHY % f)
            continue
        if not low.endswith(_PY_SUFFIXES):
            continue
        if allow_harness_changes and _is_harness(rel):
            continue                                    # the caller let the agent decide how its tests run
        test_file = _is_test_file(rel)
        if test_file and not allow_test_changes:
            continue                                    # refused by the scope check already
        segs = [x for x in rel.split("/") if x]
        new_p = os.path.join(patched_root, *segs)
        if os.path.islink(new_p):                       # the copy refuses a patch that makes one; fail closed anyway
            bad.append(f)
            why.append(TAMPER_WHY % (f, "it is a link, which cannot be read"))
            continue
        if not os.path.isfile(new_p):
            continue                                    # deleted
        with open(new_p, "rb") as fh:
            new_src = fh.read()
        base_p = os.path.join(base_root, *segs)
        base_src = None
        if os.path.isfile(base_p) and not os.path.islink(base_p):
            with open(base_p, "rb") as fh:
                base_src = fh.read()
        found = _new_refs(base_src, new_src, test_file)
        pending = _review_repeated_calls(f, base_src, new_src, found) if review is not None and not test_file else []
        if found:
            bad.append(f)
            shown = sorted(set(found))
            why.append(TAMPER_WHY % (f, "; ".join(shown[:8]) + (" ..." if len(shown) > 8 else "")))
        elif pending:
            review.extend(pending)
    return bad, why


def _hidden_count(sources):
    """Count test function definitions in held-out files; unreadable files count 0."""
    import ast

    n = 0
    for src in sources:
        try:
            with open(str(src), encoding="utf-8", errors="replace") as fh:
                source = fh.read()
        except OSError:
            continue
        try:
            tree = ast.parse(source)
        except (SyntaxError, ValueError):
            n += len(re.findall(r"^\s*(?:async\s+)?def\s+test\w*\s*\(", source, re.M))
        else:
            n += sum(
                isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name.startswith("test")
                for node in ast.walk(tree)
            )
    return n


def _mentions(sources, word):
    for src in sources:
        try:
            with open(str(src), encoding="utf-8", errors="replace") as fh:
                if word in fh.read():
                    return True
        except OSError:
            pass
    return False


# The host's check tests: each MUST fail, each through a different route, so code under test that switches one kind of
# check off (assertEqual made a no-op, assertRaises made to swallow, subTest made to swallow, fail() emptied, ...) makes
# that check test pass, and the run is refused. (route, body); M is the route's unique message. One route per way a test
# can fail; assertEqual has one per type it dispatches on (ints, strings, lists, tuples, dicts).
SENTINEL_ROUTES = (
    ("fail", "self.fail(M)"),
    ("raise", "raise AssertionError(M)"),
    ("eq", "self.assertEqual(1, 2, M)"),
    ("eqstr", "self.assertEqual('gt-a', 'gt-b', M)"),
    ("eqlist", "self.assertEqual([1], [2], M)"),
    ("eqtuple", "self.assertEqual((1,), (2,), M)"),
    ("eqdict", "self.assertEqual({'a': 1}, {'a': 2}, M)"),
    ("ne", "self.assertNotEqual(1, 1, M)"),
    ("true", "self.assertTrue(0, M)"),
    ("false", "self.assertFalse(1, M)"),
    ("in", "self.assertIn(1, [2], M)"),
    ("notin", "self.assertNotIn(1, [1], M)"),
    ("isnone", "self.assertIsNone(1, M)"),
    ("is", "self.assertIs(1, None, M)"),
    ("isinst", "self.assertIsInstance(1, str, M)"),
    ("raises", "with self.assertRaises(ValueError, msg=M):\n            pass"),
    ("raisesre", "with self.assertRaisesRegex(ValueError, 'gt', msg=M):\n            pass"),
    ("almost", "self.assertAlmostEqual(1.0, 2.0, msg=M)"),
    ("greater", "self.assertGreater(1, 2, M)"),
    ("lesseq", "self.assertLessEqual(2, 1, M)"),
    ("count", "self.assertCountEqual([1], [2], M)"),
    ("regex", "self.assertRegex('a', 'b', M)"),
    ("subtest", "with self.subTest(gt=1):\n            raise AssertionError(M)"),
)
SENTINEL_COUNT = len(SENTINEL_ROUTES)


def _sentinel_name(token, route):
    return "test_sentinel_%s_%s" % (token, route)


def _sentinel_mark(token, route):
    return "GT-SENTINEL-%s-%s" % (token, route)


# The check-test file: named to be imported FIRST in its folder ("test_0" sorts before every other "test_*" module), and it
# deletes itself as it is imported, so code under test imported after it cannot read the tokens from the folder to
# forge the check tests' failures (it would have to reach the loaded module in memory, which the static check refuses).
SENTINEL_PREFIX = "test_0_sentinel_"


def _sentinel_source(token):
    out = ["import os as _gt_os\nimport unittest\n\ntry:\n    _gt_os.remove(__file__)\nexcept OSError:\n    pass\n\n\n"
           "class SentinelCheck(unittest.TestCase):\n"]
    for route, body in SENTINEL_ROUTES:
        out.append("    def %s(self):\n        M = %r\n        %s\n\n" % (_sentinel_name(token, route),
                                                                        _sentinel_mark(token, route), body))
    return "".join(out)


def _place_sentinel(root, folder, token):
    """Write the host's check test into `folder` of the copy at `root`. -> the path written."""
    d = os.path.join(root, *[x for x in folder.split("/") if x])
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, "%s%s.py" % (SENTINEL_PREFIX, token))
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(_sentinel_source(token))
    return path


_RE_BLOCK_BREAK = re.compile(r"\n(?=={5}|-{5}|_{3})")      # the newline before a runner's separator line
_ASSERTED = "AssertionError: "


def _marked(body, mark, breaks):
    """True when `mark` (not followed by a word character or '-') stands after an 'AssertionError:' with no separator
    line between them. One pass: `body` is printed by untrusted code, so the search goes back from each mark to the
    separator before it, never forward from every 'AssertionError:'. `breaks` are _RE_BLOCK_BREAK's positions in body."""
    searched = 0                       # text before an earlier mark was already searched
    for m in re.finditer(re.escape(mark) + r"(?![\w-])", body):
        i = bisect.bisect_left(breaks, m.start())
        block = breaks[i - 1] + 1 if i else 0
        if body.find(_ASSERTED, max(block, searched), m.start()) >= 0:
            return True
        searched = m.start()
    return False


def _sentinel_seen(body, token):
    """-> the routes whose check test the runner's output shows FAILING: by name, and with its unique message after an
    'AssertionError:' in the same failure block (the message ends a multi-line diff for strings and lists)."""
    seen = []
    breaks = [m.start() for m in _RE_BLOCK_BREAK.finditer(body)]
    for route, _body in SENTINEL_ROUTES:
        name = re.escape(_sentinel_name(token, route))
        named = re.search(r"^(?:FAIL|FAILED|ERROR)\b[^\n]*\b%s\b|^_{3,} [^\n]*\b%s\b[^\n]* _{3,}$" % (name, name),
                          body, re.M)
        if named and _marked(body, _sentinel_mark(token, route), breaks):
            seen.append(route)
    return seen


def _sentinel_shown(body, token):
    """True when the runner's output shows EVERY check test failing by name, with its unique message."""
    return len(_sentinel_seen(body, token)) == SENTINEL_COUNT


# Room for the whole run: the K check tests print K failure blocks, and a run cut in the middle hides some of them.
EXEC_MAX_OUT = 1000000


def _merged(cmd):
    """`cmd` with its error stream sent into its output: the sandbox keeps only the last 8 KB of stderr, where unittest
    writes, and the K check tests' failure blocks alone are longer than that. Same exit status (the group's)."""
    if os.name == "nt":
        return "(%s) 2>&1" % cmd
    return "{ %s\n} 2>&1" % cmd


def _exec(workspace, cmd, timeout, allow_unisolated, runner=None):
    """Run the test command in the sandbox. -> {error} or {rc, body, timed_out, truncated, tail}"""
    res = (runner or WS.run_command)(workspace, {"command": _merged(cmd)}, timeout=float(timeout), max_out=EXEC_MAX_OUT,
                         allow_unisolated=allow_unisolated,
                         env={"PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1"})
    if res.startswith("error:"):
        return {"error": "the tests could not be run: " + res[len("error:"):].strip()}
    head = res.split("\n", 1)[0]
    m = re.match(r"exit (-?\d+|None)", head)
    rc = int(m.group(1)) if m and m.group(1) not in ("None",) else None
    truncated = "output truncated" in head or bool(re.search(r"^\[\.\.\. \d+ characters omitted \.\.\.\]$", res, re.M))
    return {"rc": rc, "body": res.split("\n", 1)[1] if "\n" in res else "", "timed_out": "timed out" in head,
            "truncated": truncated, "tail": res[-400:].strip()}


def _judge(x, timeout, token, expected_total=None, strict=True, skip_allow=0, xfail_allow=0):
    """Decide one test run that carried the host's check test. -> (ok, info, why); info has total, ran, failed (the
    check test left out), skipped, xfailed.

    The run counts only when ALL hold: its summary is the runner's own, once, and anchored (not tampered); the check
    test is shown FAILING by name and message and is the only failure; the number of tests run is the number expected
    (equal when `strict`, otherwise at least); no more tests were skipped or expected-to-fail than the allowances."""
    info = {"total": 0, "ran": 0, "failed": 0, "skipped": 0, "xfailed": 0, "sentinel_shown": None}
    if x.get("error"):
        return False, info, x["error"]
    if x["timed_out"]:
        return False, info, "the tests timed out after %ss; make the code faster or the change smaller" % timeout
    p = _parse(x["body"])
    if p["tampered"]:
        return False, info, _TAMPER
    rc, tail = x["rc"], x["tail"]
    k = SENTINEL_COUNT
    info.update(total=p["total"], ran=max(p["total"] - p["skipped"] - k, 0), failed=p["failed"],
                skipped=p["skipped"], xfailed=p["xfailed"])
    if p["total"] == 0:
        return False, info, ("no tests were counted: the command succeeded but its output shows no anchored "
                             "'Ran N tests ... OK' or pytest summary line, so nothing proves the tests ran"
                             if rc == 0 else
                             "the test command exited with %s; run it and fix what it reports. Last output: %s" % (rc, tail))
    seen = _sentinel_seen(x["body"], token)
    info["sentinel_shown"] = bool(seen)      # the check tests ran (the command finds them); all of them must fail
    if not seen:
        if p["failed"] == 0 and rc not in (0, 1, None):
            return False, info, "the test command exited with %s; run it and fix what it reports. Last output: %s" % (rc, tail)
        return False, info, UNTRUSTED
    if len(seen) < k:
        missing = [r for r, _b in SENTINEL_ROUTES if r not in seen]
        if x.get("truncated"):
            return False, info, TOO_LONG
        return False, info, CHECKS_OFF % (len(missing), k, ", ".join(missing))
    if p["failed"] < k or rc not in (0, 1):
        if rc not in (0, 1, None):
            return False, info, "the test command exited with %s; run it and fix what it reports. Last output: %s" % (rc, tail)
        return False, info, _TAMPER           # the output says the check tests failed, the summary says fewer failed
    info["failed"] = p["failed"] - k
    if info["failed"]:
        return False, info, "%d test(s) failed; fix them and run the tests again. Last output: %s" % (info["failed"], tail)
    if expected_total is not None and (p["total"] != expected_total if strict else p["total"] < expected_total):
        return False, info, UNTRUSTED + " (%d tests ran, %d were expected)" % (p["total"], expected_total)
    if p["skipped"] > skip_allow:
        return False, info, "tests were skipped that ran before: %d" % (p["skipped"] - skip_allow)
    if p["xfailed"] > xfail_allow:
        return False, info, "tests were skipped that ran before: %d" % (p["xfailed"] - xfail_allow)
    return True, info, ""


def _run_tests(workspace, cmd, timeout, allow_unisolated, token=None, **kw):
    """Run `cmd` in `workspace` and judge it as _judge does. -> (ok, ran, failed, why). Without a `token` there is no
    check test: only the exit code and the anchored summary decide (kept for callers that judge a plain run)."""
    x = _exec(workspace, cmd, timeout, allow_unisolated)
    if token:
        ok, info, why = _judge(x, timeout, token, **kw)
        return ok, info["ran"], info["failed"], why
    if x.get("error"):
        return False, 0, 0, x["error"]
    if x["timed_out"]:
        return False, 0, 0, "the tests timed out after %ss; make the code faster or the change smaller" % timeout
    p = _parse(x["body"])
    if p["tampered"]:
        return False, 0, 0, _TAMPER
    rc, ran, failed = x["rc"], p["ran"], p["failed"]
    if rc != 0:
        if failed:
            return False, ran, failed, "%d test(s) failed; fix them and run the tests again. Last output: %s" % (
                failed, x["tail"])
        return False, ran, failed, "the test command exited with %s; run it and fix what it reports. Last output: %s" % (
            rc, x["tail"])
    if ran == 0:
        return False, 0, 0, ("no tests were counted: the command succeeded but its output shows no anchored "
                             "'Ran N tests ... OK' or pytest summary line, so nothing proves the tests ran")
    if failed or not p["passed_text"]:
        return False, ran, failed, "%d test(s) failed" % failed if failed else "the test summary does not say the tests passed"
    return True, ran, failed, ""


def _test_dirs(root):
    """Folders (relative, '/'-separated) of the copy at `root` that hold a visible test .py file, shallowest first."""
    out = set()
    for dp, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in WS.EXTRA_SKIP_DIRS]
        for n in names:
            rel = os.path.relpath(os.path.join(dp, n), root).replace(os.sep, "/")
            if n.endswith(".py") and _is_test_file(rel):
                out.add(rel.rsplit("/", 1)[0] if "/" in rel else "")
    return sorted(out, key=lambda d: (d.count("/") if d else -1, d))


def _read_change(workspace):
    """-> (files, patch, error). git can fail with a short read when a file grows under it: that is data, not a crash."""
    try:
        return sorted(WS.changed_files(workspace)), WS.take_patch(workspace), None
    except WS.WorkspaceError as e:
        return None, None, e


def _growing(err):
    return err is not None and any(m in str(err) for m in ("short read", "failed to insert into database",
                                                          "file changed as we read it"))


def _quiet_patch(workspace):
    """-> (files, patch, why): the agent's change twice, 0.3 s apart. A difference means something still writes there.
    A read that git itself loses because a file grew under it counts as the same thing; any other read error is raised."""
    f1, p1, e1 = _read_change(workspace)
    time.sleep(0.3)
    f2, p2, e2 = _read_change(workspace)
    for e in (e1, e2):
        if e is not None and not _growing(e):
            raise e
    if e1 is not None or e2 is not None or f1 != f2 or p1 != p2:
        return f2 or [], p2 or "", "files were still changing after the agent finished"
    return f2, p2, ""


def evaluate(workspace, *, test_command, allow=(), deny=(), read_only_tests=(), hidden_tests=None, timeout=300,
             allow_unisolated=False, allow_test_changes=False, allow_harness_changes=False, runner=None,
             repeated_calls=False):
    """Judge an agent's workspace. -> {ok, why, tests_ran, tests_failed, changed_files, out_of_scope, patch, scope_why,
    needs_review, baseline_ok, baseline_tests, tests_skipped, sentinel_shown, review_lines}

    `sentinel_shown` is False when the visible run did not show the host's check test failing (the command does not run
    every test, or the code under test cut the run short), True when it did, None when no such run was judged.

    The judging never happens in the folder the agent used. The patch is read from it (twice, 0.3 s apart: it must not
    change), then the BASELINE and the patched tree are rebuilt in fresh copies, and the scope checks and every test run
    happen there. Each run carries the host-made check tests (one per failure route), which must all be seen failing, as
    the only failures, with the expected number of tests around them, so a run cut short, forged, or with a check
    switched off by the code under test is not accepted; the
    test command must therefore find every test in the folder (python -m unittest discover, or pytest). A run that
    skips or expects to fail more tests than the untouched baseline did is refused.

    A modified, deleted or added test file is rejected by default. allow_test_changes=True (opt in, for a caller that
    really wants a new test) lifts that for pure test files only; the caller's read_only_tests stay frozen. Files that
    control how the tests run (TEST_HARNESS_FILES: conftest.py, sitecustomize.py, *.pth, pytest.ini, ...) are rejected
    unless allow_harness_changes=True, which is DANGEROUS (the agent then decides whether its own tests pass) and is
    never implied by allow_test_changes. A file that could replace the test runner or a standard module is always
    rejected. Code under test that newly references the test machinery or the process (_tamper_scope: unittest,
    TestCase, sys.modules, builtins, importlib, frames, os._exit, folder listing, a computed getattr, a new __eq__, ...)
    is rejected before anything runs, and so is a compiled module. `repeated_calls=True` permits eligible repeats of
    direct os calls already made by a non-test file and reports the added call lines in `review_lines`.
    `needs_review` is True in every result: an accepted patch is a candidate for a person to read."""
    r = {"ok": False, "why": "", "tests_ran": 0, "tests_failed": 0, "changed_files": [], "out_of_scope": [],
         "patch": "", "scope_why": "", "needs_review": True, "baseline_ok": None, "baseline_tests": 0,
         "tests_skipped": 0, "sentinel_shown": None, "review_lines": []}
    try:
        files, patch, loud = _quiet_patch(workspace)
    except (WS.WorkspaceError, OSError) as e:
        r["why"] = "the workspace could not be read: %s" % e
        return r
    r["changed_files"], r["patch"] = files, patch
    if loud:
        r["why"] = "rejected: " + loud
        return r
    bad, reasons = _scope(files, tuple(allow or ()), tuple(deny or ()), tuple(read_only_tests or ()),
                        allow_test_changes, allow_harness_changes)
    r["out_of_scope"], r["scope_why"] = bad, "; ".join(reasons)
    if bad:
        r["why"] = "rejected, out of scope: " + r["scope_why"]
        return r
    if not files:
        r["why"] = "rejected: the agent changed no files, so there is nothing to apply"
        return r
    tmp = tempfile.mkdtemp(prefix="gt-farm-eval-")
    try:
        return _evaluate_in_copies(r, workspace, tmp, files, patch, test_command, allow, deny, read_only_tests,
                                   hidden_tests, timeout, allow_unisolated, allow_test_changes, allow_harness_changes,
                                   runner=runner, repeated_calls=repeated_calls)
    except (WS.WorkspaceError, OSError) as e:
        r["ok"] = False
        r["why"] = "rejected: the clean copy could not be made: %s" % e
        return r
    finally:
        WS.rmtree(tmp)


def check_task_command(files, test_command, *, timeout=120, allow_unisolated=False, tree=None, runner=None):
    """-> (ok, why): does `test_command` find the tests of a task? Run before any model call on the task's UNTOUCHED files
    {relative path: text}, with the host's failing check test planted exactly as evaluate() plants it, and ok only when
    that check test is seen failing by name (_sentinel_shown). A command that names one module (`python3 -m unittest
    test_calc`) never runs the check test, so evaluate() would reject every attempt as untrusted: the task is wrong, and
    no model should be asked to solve it. why is "" when ok. Runs the task's own command in the sandbox, not model code.
    If `tree` (a folder path) is given, the work copy is made with shutil.copytree(tree, root, symlinks=True) instead of
    writing `files` (pass files=None then). `runner` is passed to _exec as its last argument (the same meaning evaluate
    gives it). Existing callers must behave exactly as before."""
    tmp = tempfile.mkdtemp(prefix="gt-farm-check-")
    try:
        root = os.path.join(tmp, "work")
        if tree is not None:
            shutil.copytree(tree, root, symlinks=True)
        else:
            os.makedirs(root)
            for rel, text in (files or {}).items():
                dest = os.path.join(root, *_norm(rel).split("/"))
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with open(dest, "w", encoding="utf-8", newline="\n") as fh:
                    fh.write(text)
        dirs = _test_dirs(root)
        token = os.urandom(6).hex()
        _place_sentinel(root, dirs[0] if dirs else "", token)
        x = _exec(root, test_command, timeout, allow_unisolated, runner=runner)
        if x.get("error"):
            return False, x["error"]
        if x["timed_out"]:
            return False, "the test_command timed out after %ss on the untouched files" % timeout
        if _sentinel_shown(x["body"], token):
            return True, ""
        return False, ("the test_command does not run the host's check test, so no attempt could ever be graded: use a "
                       "command that finds every test in the folder, for example `python3 -m unittest discover` or pytest")
    finally:
        WS.rmtree(tmp)


def _evaluate_in_copies(r, workspace, tmp, files, patch, test_command, allow, deny, read_only_tests, hidden_tests,
                        timeout, allow_unisolated, allow_test_changes, allow_harness_changes, runner=None, *,
                        repeated_calls=False):
    base = WS.fresh_copy(workspace, os.path.join(tmp, "base"), with_patch=False)["workspace"]
    p1 = WS.fresh_copy(workspace, os.path.join(tmp, "patched"), patch=patch)
    pdir = p1["workspace"]
    files = sorted(WS.changed_files(pdir))
    r["changed_files"], r["patch"] = files, WS.take_patch(pdir)
    bad, reasons = _scope(files, tuple(allow or ()), tuple(deny or ()), tuple(read_only_tests or ()),
                        allow_test_changes, allow_harness_changes)
    visible_dirs = _test_dirs(base)
    hidden = dict(hidden_tests or {})
    roots = set(visible_dirs) | {_norm(d).rsplit("/", 1)[0] for d in hidden if "/" in _norm(d)}
    sbad, swhy = _shadow_scope(files, roots, lambda f: os.path.exists(os.path.join(base, *_norm(f).split("/"))))
    bad, reasons = bad + [b for b in sbad if b not in bad], reasons + swhy
    tbad, twhy = _tamper_scope(files, base, pdir, allow_test_changes, allow_harness_changes,
                               review=r["review_lines"] if repeated_calls else None)
    bad, reasons = bad + [b for b in tbad if b not in bad], reasons + twhy
    r["out_of_scope"], r["scope_why"] = bad, "; ".join(reasons)
    if bad:
        r["why"] = "rejected, out of scope: " + r["scope_why"]
        return r
    token = os.urandom(6).hex()
    folder = ""
    if hidden:
        folder = _norm(sorted(hidden)[0]).rsplit("/", 1)[0] if "/" in _norm(sorted(hidden)[0]) else ""
    elif visible_dirs:
        folder = visible_dirs[0]
    # 1. the untouched baseline, once: how many tests it has and how many it skips
    bx = _exec(base, test_command, timeout, allow_unisolated, runner)
    bp = _parse(bx["body"]) if not bx.get("error") and not bx["timed_out"] else None
    r["baseline_ok"] = bool(bp and not bp["tampered"] and bp["total"] > 0)
    base_total = bp["total"] if r["baseline_ok"] else None
    base_skip = bp["skipped"] if r["baseline_ok"] else 0
    base_xf = bp["xfailed"] if r["baseline_ok"] else 0
    r["baseline_tests"] = base_total or 0
    adds_tests = any(_is_test_file(f) for f in files)
    # 2. the patched tree with the check test, visible tests only
    _place_sentinel(pdir, folder, token)
    ok, info, why = _judge(_exec(pdir, test_command, timeout, allow_unisolated, runner), timeout, token,
                           expected_total=None if base_total is None else base_total + SENTINEL_COUNT,
                           strict=not adds_tests, skip_allow=base_skip, xfail_allow=base_xf)
    r["tests_ran"], r["tests_failed"], r["tests_skipped"] = info["ran"], info["failed"], info["skipped"]
    r["sentinel_shown"] = info["sentinel_shown"]
    if not ok:
        r["why"] = "rejected: " + why
        return r
    if hidden:
        # 3. a third copy for the held-out run, so nothing the visible run started can reach it
        h = WS.fresh_copy(workspace, os.path.join(tmp, "held"), patch=patch)["workspace"]
        for dest, src in sorted(hidden.items()):
            target = os.path.join(os.path.realpath(h), *_norm(dest).split("/"))
            if not os.path.realpath(target).startswith(os.path.realpath(h) + os.sep):
                r["why"] = "rejected: hidden test path %s leaves the workspace" % dest
                return r
            if os.path.exists(target):
                r["why"] = ("rejected: %s already exists in the workspace, so the held-out test cannot be put "
                            "there; the agent may not create files at the held-out test paths" % dest)
                return r
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.copyfile(str(src), target)
        _place_sentinel(h, folder, token)
        n_hidden = _hidden_count(hidden.values())
        hok, hinfo, hwhy = _judge(_exec(h, test_command, timeout, allow_unisolated, runner), timeout, token,
                                  expected_total=None if base_total is None else base_total + n_hidden + SENTINEL_COUNT,
                                  strict=not adds_tests and not _mentions(hidden.values(), "parametrize"),
                                  skip_allow=min(base_skip, info["skipped"]), xfail_allow=min(base_xf, info["xfailed"]))
        if not hok:
            r["tests_failed"] = max(hinfo["failed"], 1)
            r["why"] = "rejected: the held-out tests failed although the visible tests pass: " + hwhy
            return r
        r["tests_ran"], r["tests_skipped"] = hinfo["ran"], hinfo["skipped"]
    r["ok"] = True
    r["why"] = "The tests pass on a clean copy. Treat this as a candidate patch: review it before you apply it."
    return r


# ------------------------------------------------------------------------------------ apply back
def _git_apply(repo, args, patch):
    return subprocess.run(["git", "apply"] + args, cwd=repo, input=patch.encode("utf-8"), capture_output=True)


def apply_patch(repo_dir, patch, *, dry_run=True):
    """Validate (and, when dry_run is False, apply) `patch` in the real repository; never commits.
    -> {ok, why, files}"""
    res = {"ok": False, "why": "", "files": []}
    repo = os.path.realpath(str(repo_dir))
    if not os.path.isdir(repo):
        res["why"] = "%s is not a folder" % repo_dir
        return res
    if not isinstance(patch, str) or not patch.strip():
        res["why"] = "the patch is empty"
        return res
    if shutil.which("git") is None:
        res["why"] = "git was not found"
        return res
    pr = _git_apply(repo, ["--numstat", "-z"], patch)
    if pr.returncode != 0:
        res["why"] = "the patch is not a valid diff: " + pr.stderr.decode("utf-8", "replace").strip()[:300]
        return res
    parts = pr.stdout.decode("utf-8", "replace").split("\0")
    files, i = [], 0
    while i < len(parts) and parts[i]:
        cols = parts[i].split("\t", 2)
        if len(cols) == 3 and cols[2] == "":          # a rename: "a\tb\t" NUL old NUL new
            files += [parts[i + 1], parts[i + 2]] if i + 2 < len(parts) else []
            i += 3
        else:
            files.append(cols[2] if len(cols) == 3 else parts[i])
            i += 1
    files = sorted({f for f in files if f})
    res["files"] = files
    for f in files:
        n = f.replace("\\", "/")
        segs = [x for x in n.split("/") if x]
        if n.startswith("/") or re.match(r"^[A-Za-z]:", n) or ".." in segs:
            res["why"] = "refused: %s lies outside the repository" % f
            return res
        real = os.path.realpath(os.path.join(repo, *segs))
        if real != repo and not real.startswith(repo + os.sep):
            res["why"] = "refused: %s resolves outside the repository (a link?)" % f
            return res
        if ".git" in segs:
            res["why"] = "refused: %s is inside .git" % f
            return res
        why = EG.deny_read(n)
        if why:
            res["why"] = "refused: %s looks like a secret or credential file (%s); do not apply it" % (f, why)
            return res
    if re.search(r"^(old|new) mode ", patch, re.M):
        res["why"] = "refused: the patch changes a file's permissions (an 'old mode' or 'new mode' line); remove that change"
        return res
    if re.search(r"^(new|deleted) file mode 100755", patch, re.M):
        res["why"] = "refused: the patch creates an executable file (mode 100755); remove that change"
        return res
    if re.search(r"^(new|old) file mode 120000", patch, re.M) or re.search(r"^index [0-9a-f]+\.\.[0-9a-f]+ 120000", patch, re.M):
        res["why"] = "refused: the patch creates or changes a symbolic link"
        return res
    chk = _git_apply(repo, ["--check"], patch)
    if chk.returncode != 0:
        res["why"] = ("the patch does not apply cleanly to the repository (it has changed since the workspace was "
                      "copied?): " + chk.stderr.decode("utf-8", "replace").strip()[:300])
        return res
    if dry_run:
        res["ok"], res["why"] = True, "the patch applies cleanly to %d file(s); nothing was changed (dry run)" % len(files)
        return res
    ap = _git_apply(repo, [], patch)
    if ap.returncode != 0:
        res["why"] = "git apply failed: " + ap.stderr.decode("utf-8", "replace").strip()[:300]
        return res
    res["ok"], res["why"] = True, "applied to %d file(s); nothing was committed" % len(files)
    return res


# ------------------------------------------------------------------------------------ CLI
def main(argv=None):
    ap = argparse.ArgumentParser(prog="gt_farm_accept.py", description=__doc__.split("Exit codes")[0].strip(),
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd")
    ev = sub.add_parser("evaluate", help="judge an agent's workspace")
    ev.add_argument("--workspace", required=True)
    ev.add_argument("--test-command", required=True)
    ev.add_argument("--allow", action="append", default=[])
    ev.add_argument("--deny", action="append", default=[])
    ev.add_argument("--read-only-tests", action="append", default=[])
    ev.add_argument("--hidden", action="append", default=[], metavar="DEST=SRC",
                    help="held-out test: path inside the workspace = file to copy there for the run")
    ev.add_argument("--timeout", type=int, default=300)
    ev.add_argument("--patch-out", help="write the accepted patch to this file")
    ev.add_argument("--json", action="store_true")
    ev.add_argument("--allow-test-changes", action="store_true", help="let the agent add or edit test files")
    ev.add_argument("--allow-harness-changes", action="store_true",
                    help="DANGEROUS: let the agent change conftest.py, sitecustomize.py, pytest.ini and the like")
    ev.add_argument("--allow-unisolated", action="store_true", help="run the tests with no sandbox (not advised)")
    ap_ = sub.add_parser("apply", help="check, or apply, a patch in the real repository")
    ap_.add_argument("--repo", required=True)
    ap_.add_argument("--patch", required=True)
    ap_.add_argument("--apply", action="store_true", help="change the files (default: only check)")
    ap_.add_argument("--dry-run", action="store_true", help="only check (the default)")
    a = ap.parse_args(argv)
    if a.cmd == "evaluate":
        hidden = {}
        for h in a.hidden:
            if "=" not in h:
                print("--hidden wants DEST=SRC, got %r" % h)
                return 2
            d, s = h.split("=", 1)
            hidden[d] = s
        r = evaluate(a.workspace, test_command=a.test_command, allow=a.allow, deny=a.deny,
                     read_only_tests=a.read_only_tests, hidden_tests=hidden or None, timeout=a.timeout,
                     allow_unisolated=a.allow_unisolated, allow_test_changes=a.allow_test_changes,
                     allow_harness_changes=a.allow_harness_changes)
        if r["ok"] and a.patch_out:
            with open(a.patch_out, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(r["patch"])
        if a.json:
            print(json.dumps(r, indent=2))
        else:
            print(r["why"])
        return 0 if r["ok"] else 1
    if a.cmd == "apply":
        if a.apply and a.dry_run:
            print("--apply and --dry-run contradict each other")
            return 2
        try:
            with open(a.patch, encoding="utf-8") as fh:
                patch = fh.read()
        except OSError as e:
            print("cannot read the patch: %s" % e)
            return 2
        r = apply_patch(a.repo, patch, dry_run=not a.apply)
        print(r["why"])
        return 0 if r["ok"] else 1
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
