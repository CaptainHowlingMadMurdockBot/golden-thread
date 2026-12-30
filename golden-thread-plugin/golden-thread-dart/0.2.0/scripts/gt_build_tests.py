#!/usr/bin/env python3
"""wltests: the build gate that runs the test modules, one process per module.

run(tests_dir, modules, workers, timeout) starts `python -B -m unittest MODULE` for each module, in the
tests folder, with stdin closed and no shell. A module passes when it exits 0 or 5 (5: no tests ran).
A module that exits with anything else gives one id per `ERROR:` / `FAIL:` header in its output
(`module:ERROR:test_name`), or `module:crashed` when it printed no such header. A module that runs over
`timeout` seconds is stopped and listed under `timed_out`, not under `failures`.

The result does not depend on the worker count: modules are reported in the order given, and the run
time unittest prints ("Ran 3 tests in 0.012s") is cut to "Ran 3 tests".

Standard library only, Python 3.8+.
"""
import argparse
import os
import re
import signal
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

PASS_EXITS = (0, 5)                 # 5: unittest's "no tests ran" (Python 3.12+)
DEFAULT_TIMEOUT = 600

_MODULE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*\Z")
_HEADER = re.compile(r"^(ERROR|FAIL):[ \t]+(\S+)", re.MULTILINE)
_RAN = re.compile(r"^(Ran \d+ tests?) in [0-9.]+s[ \t]*$", re.MULTILINE)


def _stop(proc):
    """Kill the module's process (and, on POSIX, the process group it leads)."""
    if os.name != "nt":
        try:
            os.killpg(proc.pid, signal.SIGKILL)
            return
        except OSError:
            pass
    try:
        proc.kill()
    except OSError:
        pass


def _text(data):
    text = (data or b"").decode("utf-8", "replace").replace("\r\n", "\n")
    return _RAN.sub(r"\1", text)


def _ids(module, code, output):
    """The failure ids of a module that exited with `code`. Exit 0 or 5 passes, whatever it printed."""
    if code in PASS_EXITS:
        return []
    ids = []
    for kind, name in _HEADER.findall(output):
        ident = "%s:%s:%s" % (module, kind, name)
        if ident not in ids:
            ids.append(ident)
    return ids or ["%s:crashed" % module]


def _run_one(tests_dir, module, timeout):
    """-> (exit code or None, timed out, output) for one module."""
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"   # what the module printed before a crash or a timeout is kept
    kw = {"start_new_session": True} if os.name != "nt" else {}
    try:
        proc = subprocess.Popen(
            [sys.executable, "-B", "-m", "unittest", module],
            cwd=str(tests_dir), env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **kw)
    except OSError as exc:
        return None, False, "could not start %s: %s\n" % (module, exc)
    try:
        data, _ = proc.communicate(timeout=timeout)
        return proc.returncode, False, _text(data)
    except subprocess.TimeoutExpired:
        _stop(proc)
        try:
            data, _ = proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            data = b""
        return None, True, _text(data)
    except BaseException:
        _stop(proc)
        raise


def run(tests_dir, modules, workers=1, timeout=DEFAULT_TIMEOUT):
    """Run each module in its own process. -> {"failures": [...], "timed_out": [...], "outputs": {module: text}}."""
    modules = [str(m) for m in modules]
    for m in modules:
        if not _MODULE.match(m):
            raise ValueError("not a module name: %r" % m)
    try:
        workers = max(1, int(workers))
    except (TypeError, ValueError):
        workers = 1
    workers = min(workers, max(1, len(modules)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        done = list(pool.map(lambda m: _run_one(tests_dir, m, timeout), modules))
    failures, timed_out, outputs = [], [], {}
    for module, (code, late, output) in zip(modules, done):
        outputs[module] = output
        if late:
            timed_out.append(module)
        else:
            failures.extend(_ids(module, code, output))
    return {"failures": failures, "timed_out": timed_out, "outputs": outputs}


def _discover(tests_dir):
    try:
        names = os.listdir(str(tests_dir))
    except OSError:
        return []
    return sorted(n[:-3] for n in names if n.startswith("test_") and n.endswith(".py"))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run test modules, one process per module.")
    ap.add_argument("tests_dir")
    ap.add_argument("modules", nargs="*", help="module names (default: every test_*.py in the folder)")
    ap.add_argument("--workers", type=int, default=os.cpu_count() or 1)
    ap.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, help="seconds per module")
    args = ap.parse_args(argv)
    modules = args.modules or _discover(args.tests_dir)
    if not modules:
        print("wltests: no test modules in %s" % args.tests_dir, file=sys.stderr)
        return 1
    try:
        result = run(args.tests_dir, modules, workers=args.workers, timeout=args.timeout)
    except ValueError as exc:
        print("wltests: %s" % exc, file=sys.stderr)
        return 2
    bad = {i.split(":", 1)[0] for i in result["failures"]} | set(result["timed_out"])
    for module in modules:
        if module in bad:
            print("----- %s -----" % module)
            print(result["outputs"][module].rstrip("\n"))
    for ident in result["failures"]:
        print("FAILED %s" % ident)
    for module in result["timed_out"]:
        print("TIMED OUT %s" % module)
    if bad:
        return 1
    print("wltests: %d module(s) passed" % len(modules))
    return 0


if __name__ == "__main__":
    sys.exit(main())
