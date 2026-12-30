#!/usr/bin/env python3
"""gt_test_run.py -- run ONE test file and say what happened, as one JSON line.

    gt_test_run.py tests/test_x.py [--timeout SECONDS] [--host]

Why it exists: a workflow's `run` step may name only allow-listed gt scripts, and no allowed one runs a
single test file (gt_test_receipt.py run runs the whole suite). This is that step, kept narrow:

  * the file must be a regular file named test_*.py, directly in a folder named `tests`, inside the current
    folder (after resolving links); anything else is refused (exit 2), so a workflow cannot run arbitrary code
  * 0.23.0 (D7, BREAKING): it runs CONFINED by default, through gt_confined.run_test_file from the installed core: the
    current folder is copied into a fresh box (links kept as links, .git/.env/keys skipped), `python -B FILE -v` runs
    there from the copy's folder above `tests`, with the box's own HOME, an empty environment (PATH, LANG, HOME,
    TMPDIR), no network, no reads of the home folder, writes only inside the box, and a time limit. When no confined
    backend can run (Windows, a nested sandbox, a pause) nothing runs and the exit is 3 with the reason.
  * `--host` runs it on this machine instead, as before 0.23.0, only after gt_integrity.require_presence: presence
    proves only that a terminal is open, not who typed the command. The JSON then says "where": "host".
  * the last stdout line is one JSON object: {"ok", "file", "tests", "failed": [names], "exit", "elapsed", "where"}
    (and "reason" when refused, not run or timed out). Exit 0 = all passed, 1 = a test failed (or the code under test
    misbehaved in the box), 2 = refused, 3 = not run (no confined backend), 124 = timed out.
"""
import importlib.util
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

MAX_TIMEOUT = 1800
DEFAULT_TIMEOUT = 600


def _emit(obj, code):
    print(json.dumps(obj, sort_keys=True))
    return code


def _refuse(why, file=None):
    return _emit({"ok": False, "file": file, "tests": 0, "failed": [], "exit": 2, "elapsed": 0.0, "reason": why}, 2)


def check_path(arg, cwd=None):
    """-> (real path, None) or (None, reason)."""
    cwd = os.path.realpath(cwd or os.getcwd())
    if not isinstance(arg, str) or not arg or "\0" in arg:
        return None, "no test file given"
    real = os.path.realpath(arg if os.path.isabs(arg) else os.path.join(cwd, arg))
    if not (real == cwd or real.startswith(cwd + os.sep)):
        return None, "the test file is outside the current folder"
    if not os.path.isfile(real):
        return None, "not an existing regular file"
    base = os.path.basename(real)
    if not re.fullmatch(r"test_[A-Za-z0-9_]+\.py", base):
        return None, "only files named test_*.py run here"
    if os.path.basename(os.path.dirname(real)) != "tests":
        return None, "the file must sit directly in a folder named tests"
    return real, None


def parse_output(text):
    """unittest's report -> (tests run, [names of failed or errored tests])."""
    m = re.search(r"^Ran (\d+) tests? in", text, re.M)
    failed = re.findall(r"^(?:FAIL|ERROR): (\S+) \(", text, re.M)
    return (int(m.group(1)) if m else 0), failed[:50]


def _kill_tree(proc):
    """Kill the test and its own children. POSIX: the whole process group (the test was started as its leader).
    Windows has no os.killpg (AttributeError) and no groups of that kind: taskkill /F /T takes the tree, and the
    process itself is killed whatever that says."""
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=30)
        except (OSError, subprocess.SubprocessError):
            pass
        try:
            proc.kill()
        except OSError:
            pass
        return
    try:
        os.killpg(proc.pid, 9)                      # the whole group: a test's own children die with it
    except (OSError, AttributeError):
        proc.kill()


HERE = os.path.dirname(os.path.realpath(__file__))
HOST_REASON = "gt_test_run --host"
PRESENCE_NOTE = "presence proves only that a terminal is open, not who typed the command"


def _core(name):
    """A sibling core module, loaded from THIS folder (the installed core), never from elsewhere on sys.path."""
    mod = sys.modules.get(name)
    path = os.path.join(HERE, name + ".py")
    if mod is not None and os.path.realpath(getattr(mod, "__file__", "") or "") == path:
        return mod
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run(file_arg, timeout=DEFAULT_TIMEOUT, cwd=None, host=False):
    real, why = check_path(file_arg, cwd)
    if why:
        return _refuse(why, file_arg if isinstance(file_arg, str) else None)
    timeout = max(1, min(int(timeout), MAX_TIMEOUT))
    if not host:
        return run_confined(real, timeout, cwd)
    ok, how, msg = _core("gt_integrity").require_presence(HOST_REASON, force=True)
    if not ok:
        return _refuse("--host needs a person at a terminal (%s): %s" % (PRESENCE_NOTE, msg or how), file_arg)
    return run_host(real, timeout, cwd)


def run_confined(real, timeout, cwd=None):
    """The default: the current folder copied into a gt_confined box, the file run there."""
    root = os.path.realpath(cwd or os.getcwd())
    rel = os.path.relpath(real, root).replace(os.sep, "/")
    started = time.time()
    r = _core("gt_confined").run_test_file(root, rel, timeout=timeout)
    out = (r.get("out") or b"").decode("utf-8", "replace") + (r.get("err") or b"").decode("utf-8", "replace")
    tests, failed = parse_output(out)
    res = {"ok": False, "file": rel, "tests": tests, "failed": failed, "elapsed": round(time.time() - started, 1),
           "where": "box", "backend": r.get("backend")}
    if r.get("status") == "infra":
        res.update(exit=3, reason="not run: " + (r.get("why") or "no confined backend"))
        return _emit(res, 3)
    if r.get("status") == "fail":
        res.update(exit=1, reason="the code under test misbehaved in the box: " + (r.get("why") or ""))
        sys.stderr.write(out[-3000:])
        return _emit(res, 1)
    code = 124 if r.get("timed_out") else r.get("rc")
    res["exit"] = code
    if code == 124:
        res["reason"] = "timed out after %d s" % timeout
    elif code == 0 and tests == 0:
        res["reason"] = "the file passed but ran no tests"
    res["ok"] = code == 0 and tests > 0
    if not res["ok"]:
        sys.stderr.write(out[-3000:])
    return _emit(res, 0 if res["ok"] else (124 if code == 124 else 1))


def run_host(real, timeout, cwd=None):
    """--host only (after the presence check): the pre-0.23.0 run on this machine."""
    home = tempfile.mkdtemp(prefix="gt-test-home-")
    env = {"HOME": home, "PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": os.environ.get("LANG", "C.UTF-8"),
           "TMPDIR": home, "PYTHONDONTWRITEBYTECODE": "1"}
    started = time.time()
    proc = subprocess.Popen([sys.executable, "-B", real], cwd=os.path.dirname(os.path.dirname(real)), env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
    try:
        so, se = proc.communicate(timeout=timeout)
        out, code, reason = (so or "") + (se or ""), proc.returncode, None
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        so, se = proc.communicate()
        out, code, reason = (so or "") + (se or ""), 124, "timed out after %d s" % timeout
    finally:
        shutil.rmtree(home, ignore_errors=True)
    tests, failed = parse_output(out)
    ok = code == 0 and tests > 0
    if code == 0 and tests == 0:
        reason = "the file passed but ran no tests"
    res = {"ok": ok, "file": os.path.relpath(real, os.path.realpath(cwd or os.getcwd())).replace(os.sep, "/"), "tests": tests,
           "failed": failed, "exit": code, "elapsed": round(time.time() - started, 1), "where": "host"}
    if reason:
        res["reason"] = reason
    if not ok:
        sys.stderr.write(out[-3000:])
    return _emit(res, 0 if ok else (124 if code == 124 else 1))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="gt_test_run", description="run one tests/test_*.py file; one JSON line out")
    ap.add_argument("file")
    ap.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT)
    ap.add_argument("--host", action="store_true",
                    help="run on this machine, outside the box, after a presence check (%s)" % PRESENCE_NOTE)
    a = ap.parse_args(argv)
    return run(a.file, a.timeout, host=a.host)


if __name__ == "__main__":
    sys.exit(main())
