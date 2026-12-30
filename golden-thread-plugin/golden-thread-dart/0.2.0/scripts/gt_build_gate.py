#!/usr/bin/env python3
"""wlgate: the build gate. Select the test modules a change needs, run them, run the failing ones again.

failures(tree, changed_files, named, commit, flaky_store) ->
    {"failures": [...], "left_for_full_run": [...], "flaky": [...], "modules": [...]}

  1. gt_build_select.select picks the modules in TREE/tests (EXCLUDED left out);
  2. gt_build_tests.run runs them with WORKERS workers, TIMEOUT seconds per module;
  3. the modules that failed run once more with RETRY_WORKERS workers;
  4. `failures` holds what failed BOTH times. A test that failed and then passed is not a failure: it is noted
     with gt_build_flaky for this commit and listed under `flaky`. A flaky record is never read here, so it
     cannot hide a test that fails twice.
  5. A module that ran over the timeout (in either run) is not a failure: it is listed under
     `left_for_full_run`, for the full run to decide.

gate_version() -> a hash of the four gate files (GATE_FILES) as installed beside this one; it changes when any
one of them changes. accepts(kind) -> True only for the review kinds in ACCEPTED_KINDS.

Standard library only, Python 3.8+.
"""
import hashlib
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import gt_build_flaky    # noqa: E402
import gt_build_select   # noqa: E402
import gt_build_tests    # noqa: E402

# Copied from the handler.
EXCLUDED = frozenset({"test_farm_agent_unit_broker", "test_gt_doctor_postinstall"})
TIMEOUT = 150            # seconds per module, both runs
WORKERS = 8              # first run
RETRY_WORKERS = 2        # second run: only the failing modules

# The files that make up the gate, as installed in this folder. gate_version() hashes exactly these.
GATE_FILES = ("gt_build_gate.py", "gt_build_select.py", "gt_build_tests.py", "gt_build_flaky.py")
# The only kinds of review the gate takes a result from.
ACCEPTED_KINDS = frozenset({"session-review", "hand-review"})


def gate_version():
    """A hash of the four gate files as installed (read now, from this file's folder).

    The same while no file changes; different when any one of them changes. A file that cannot be read is
    hashed as missing, so the version still differs from that of a whole install.
    """
    digest = hashlib.sha256()
    for name in GATE_FILES:
        try:
            with open(os.path.join(HERE, name), "rb") as stream:
                data = stream.read()
            state = b"file"
        except OSError:
            data, state = b"", b"missing"
        # name, state and length are framed so no two different sets of files give the same input
        digest.update(("%s\0" % name).encode("utf-8") + state + ("\0%d\0" % len(data)).encode("ascii"))
        digest.update(data)
    return digest.hexdigest()


def accepts(kind):
    """True only for a review kind the gate takes: `session-review` or `hand-review`."""
    return isinstance(kind, str) and kind in ACCEPTED_KINDS


def _module(ident):
    return str(ident).split(":", 1)[0]


def _unique(items):
    out = []
    for item in items:
        if item not in out:
            out.append(item)
    return out


def failures(tree, changed_files, named, commit, flaky_store):
    """Run the gate for one change. See the module docstring for the result."""
    tests_dir = os.path.join(os.fspath(tree), "tests")
    modules = gt_build_select.select(tests_dir, list(changed_files or ()), named, exclude=EXCLUDED)
    result = {"failures": [], "left_for_full_run": [], "flaky": [], "modules": list(modules)}
    if not modules:
        return result

    first = gt_build_tests.run(tests_dir, modules, workers=WORKERS, timeout=TIMEOUT)
    first_failed = _unique(first.get("failures") or ())
    left = _unique(first.get("timed_out") or ())
    if not first_failed:
        result["left_for_full_run"] = left
        return result

    failing = {_module(ident) for ident in first_failed}
    retry_modules = [m for m in modules if m in failing]
    second = gt_build_tests.run(tests_dir, retry_modules, workers=RETRY_WORKERS, timeout=TIMEOUT)
    second_failed = _unique(second.get("failures") or ())
    retry_late = _unique(second.get("timed_out") or ())
    left = _unique(left + retry_late)

    reported, flaky = [], []
    for module in retry_modules:
        if module in retry_late:
            continue                                    # no second answer: the full run decides
        before = [i for i in first_failed if _module(i) == module]
        after = [i for i in second_failed if _module(i) == module]
        both = [i for i in before if i in after]
        # The module failed both times under different ids (a crash, then a named test): still a failure.
        reported.extend(both or after)
        flaky.extend(i for i in before if i not in after)

    noted = []
    if flaky_store and commit:
        now = time.time()
        for ident in flaky:
            try:
                gt_build_flaky.note(flaky_store, ident, commit, now)
                noted.append(ident)
            except (OSError, TypeError, ValueError):
                pass                                    # a note never changes the gate's answer

    result["failures"] = reported
    result["left_for_full_run"] = left
    result["flaky"] = noted
    return result
