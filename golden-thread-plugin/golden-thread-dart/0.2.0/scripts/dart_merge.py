"""Bring one finished lane into the integration branch only when it breaks nothing.

Usage: dart_merge.py --lane L --into T [--tests MODULE[,MODULE...]]
                     [--timeout SECONDS]

The lane is merged and tested in a temporary detached work tree at T's HEAD.
T itself only ever moves with `git merge --ff-only`, and only when no test
fails that did not fail before the merge. The last line printed is one JSON
object. Nothing is pushed, nothing is reset and no branch other than T's is
touched.
"""

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile

LOCK_NAME = "dart_merge.lock"
PRODUCT = "golden-thread-plugin"
RULE = "=" * 70
HEADER = re.compile(r"^(?:FAIL|ERROR): (\S+) \(([^()\s]+)\)")
RAN = re.compile(r"^Ran (\d+) tests? in ", re.M)
MODULE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$")


class Refusal(Exception):
    def __init__(self, problems, new_failures=None):
        Exception.__init__(self, "; ".join(problems))
        self.problems = list(problems)
        self.new_failures = list(new_failures or [])


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Refusal(["bad arguments: %s" % message])


def _tail(text):
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    return lines[-1] if lines else ""


def _git(cwd, *args):
    try:
        done = subprocess.run(
            ["git", "-C", cwd] + list(args), stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            encoding="utf-8", errors="surrogateescape")
    except OSError as exc:
        raise Refusal(["git could not be started: %s" % exc])
    return done.returncode, done.stdout, done.stderr


def _must(cwd, what, *args):
    code, out, err = _git(cwd, *args)
    if code != 0:
        raise Refusal(["%s: %s" % (what, _tail(err) or "git failed")])
    return out.strip("\n")


def _tree(path, label):
    """Return (real top folder, real git common folder) or refuse."""
    if not os.path.isdir(path):
        raise Refusal(["%s is not a folder: %s" % (label, path)])
    real = os.path.realpath(path)
    code, out, _ = _git(real, "rev-parse", "--show-toplevel")
    if code != 0 or os.path.realpath(out.strip("\n")) != real:
        raise Refusal(["%s is not the top folder of a git work tree: %s"
                       % (label, path)])
    common = _must(real, "could not find the repository of %s" % label,
                   "rev-parse", "--git-common-dir")
    if not os.path.isabs(common):
        common = os.path.join(real, common)
    return real, os.path.realpath(common)


def _lock(common):
    try:
        import fcntl
    except ImportError:
        raise Refusal(["this system cannot lock files, so dart_merge.py "
                       "cannot run here"])
    path = os.path.join(common, LOCK_NAME)
    try:
        handle = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    except OSError as exc:
        raise Refusal(["could not open the lock file %s: %s" % (path, exc)])
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(handle)
        raise Refusal(["Another dart_merge.py run is already working in this "
                       "repository; wait for it to finish, then run this "
                       "again."])
    return handle


def _product(tree):
    inner = os.path.join(tree, PRODUCT)
    return inner if os.path.isdir(inner) else tree


def _changed(lane, base, lane_head):
    code, out, err = _git(lane, "diff", "--name-status", "--no-renames", "-z",
                          base, lane_head)
    if code != 0:
        raise Refusal(["could not list what the lane changed: %s"
                       % (_tail(err) or "git failed")])
    parts = out.split("\0")
    changed = []
    for index in range(0, len(parts) - 1, 2):
        if parts[index + 1]:
            changed.append((parts[index][:1], parts[index + 1]))
    return changed


def _pick(lane, tree, changed, scratch):
    """Modules affected by what the lane changed, added or deleted."""
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        if here not in sys.path:
            sys.path.insert(0, here)
        import affected_tests
    except Exception as exc:
        raise Refusal(["affected_tests.py could not be loaded: %s" % exc])
    holder = os.path.join(scratch, "names")
    edits = []
    for number, (_status, path) in enumerate(changed):
        full = os.path.join(lane, *path.split("/"))
        if os.path.isfile(full):
            edits.append(full)
            continue
        # A file the lane deleted (or that is no longer a plain file) still
        # has to select the tests that mention it: stand in an empty file
        # with the same name, which is all the scan looks at.
        spot = os.path.join(holder, str(number))
        os.makedirs(spot)
        stand = os.path.join(spot, path.rsplit("/", 1)[-1])
        with open(stand, "w"):
            pass
        edits.append(stand)
    modules = set()
    if edits:
        # Scan the lane's tests and the tests at T's HEAD: a test only one
        # side has can still depend on a file the lane changed or removed.
        for root in (lane, tree):
            tests_dir = os.path.join(_product(root), "tests")
            if not os.path.isdir(tests_dir):
                continue
            try:
                found = affected_tests.scan(tests_dir, edits)
            except SystemExit as exc:
                raise Refusal(["could not work out which tests to run: %s"
                               % (exc.code,)])
            for rel in found["affected"]:
                modules.add(rel[:-3].replace("/", "."))
    prefix = "tests/"
    if os.path.isdir(os.path.join(lane, PRODUCT)):
        prefix = PRODUCT + "/tests/"
    for status, path in changed:
        name = path.rsplit("/", 1)[-1]
        if (status != "D" and path.startswith(prefix)
                and name.startswith("test_") and name.endswith(".py")):
            modules.add(path[len(prefix):-3].replace("/", "."))
    return sorted(modules)


def _has_module(tests_dir, module):
    path = os.path.join(tests_dir, *module.split("."))
    return (os.path.isfile(path + ".py")
            or os.path.isfile(os.path.join(path, "__init__.py")))


def _kill(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, AttributeError):
        try:
            proc.kill()
        except OSError:
            pass


def _run_proc(command, cwd, timeout):
    """Return (exit code, output); the code is None on a timeout or no start."""
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        proc = subprocess.Popen(
            command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            start_new_session=True)
    except OSError as exc:
        return None, str(exc)
    try:
        out, _ = proc.communicate(timeout=timeout)
        return proc.returncode, out.decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        _kill(proc)
        out, _ = proc.communicate()
        return None, out.decode("utf-8", "replace")
    except BaseException:
        _kill(proc)
        try:
            proc.communicate()
        except Exception:
            pass
        raise


def _test_id(module, name, qual):
    if qual.startswith("unittest.loader._FailedTest"):
        return "%s (could not be loaded)" % module
    if qual == name or qual.endswith("." + name):
        return qual
    return "%s.%s" % (qual, name)


def _run_module(module, tests_dir, timeout):
    """Return (set of failing test ids, number of tests run)."""
    crash = "%s (crashed or timed out)" % module
    code, out = _run_proc([sys.executable, "-B", "-m", "unittest", module],
                          tests_dir, timeout)
    if code is None:
        return {crash}, 0
    ran = sum(int(count) for count in RAN.findall(out))
    if code == 0:
        return set(), ran
    ids = set()
    previous = ""
    for line in out.splitlines():
        if previous.startswith(RULE):
            match = HEADER.match(line)
            if match:
                ids.add(_test_id(module, match.group(1), match.group(2)))
        previous = line
    if code == 5 and not ids and "NO TESTS RAN" in out:
        return set(), 0
    if code < 0 or not ids:
        ids.add(crash)
    return ids, ran


def _tidy(tree):
    """Drop anything the first test run left behind in the temporary tree."""
    _code, out, _ = _git(tree, "status", "--porcelain")
    if out.strip():
        _git(tree, "checkout", "-q", "-f", "HEAD", "--", ".")
        _git(tree, "clean", "-fdq")


def _remove_tree(into, tree):
    _git(into, "worktree", "remove", "--force", tree)
    if os.path.lexists(tree):
        shutil.rmtree(tree, ignore_errors=True)
    code, out, _ = _git(into, "worktree", "list", "--porcelain")
    if code == 0 and ("worktree " + tree) in out.splitlines():
        _git(into, "worktree", "prune")


def _locked(args, lane, into):
    problems = []
    branches = {}
    for label, tree in (("--lane", lane), ("--into", into)):
        code, out, _ = _git(tree, "symbolic-ref", "-q", "--short", "HEAD")
        branch = out.strip() if code == 0 else ""
        branches[label] = branch
        if not branch.startswith("build/"):
            problems.append(
                "%s must be on a branch whose name starts with build/, "
                "but %s is on %s" % (label, tree, branch or "no branch"))
        code, out, err = _git(tree, "status", "--porcelain")
        if code != 0:
            problems.append("could not read the state of %s: %s"
                            % (label, _tail(err) or "git failed"))
        elif out.strip():
            problems.append("%s has uncommitted changes; commit or remove "
                            "them first: %s" % (label, tree))
    if problems:
        raise Refusal(problems)
    lane_branch = branches["--lane"]
    into_branch = branches["--into"]
    lane_head = _must(lane, "--lane has no commit", "rev-parse", "--verify",
                      "HEAD^{commit}")
    into_head = _must(into, "--into has no commit", "rev-parse", "--verify",
                      "HEAD^{commit}")
    if _git(into, "merge-base", "--is-ancestor", lane_head, into_head)[0] == 0:
        return {"ok": True, "merged": False, "commit": into_head, "tests": 0}
    code, out, _ = _git(into, "merge-base", into_head, lane_head)
    base = out.strip()
    if code != 0 or not base:
        raise Refusal(["%s and %s share no history, so there is nothing to "
                       "merge onto" % (lane_branch, into_branch)])
    changed = _changed(lane, base, lane_head)

    explicit = args.tests is not None
    if explicit:
        named = [item.strip() for item in args.tests.split(",")
                 if item.strip()]
        bad = [item for item in named if not MODULE.match(item)]
        if bad or not named:
            raise Refusal(["--tests takes test module names separated by "
                           "commas, not: %s" % (", ".join(bad) or "nothing")])

    scratch = os.path.realpath(tempfile.mkdtemp(prefix="dart-merge-"))
    tree = os.path.join(scratch, "tree")
    try:
        code, _, err = _git(into, "worktree", "add", "--detach", "-q", tree,
                            into_head)
        if code != 0:
            raise Refusal(["could not make the temporary work tree: %s"
                           % (_tail(err) or "git failed")])
        if explicit:
            modules = sorted(set(named))
        else:
            modules = _pick(lane, tree, changed, scratch)

        # Before the merge. A module that is not there yet has no failing
        # tests before: if it cannot even be loaded after the merge, that is
        # a new failure, not an old one.
        before = set()
        tests_dir = os.path.join(_product(tree), "tests")
        for module in modules:
            if _has_module(tests_dir, module):
                ids, _count = _run_module(module, tests_dir, args.timeout)
                before |= ids
        _tidy(tree)

        code, _, err = _git(tree, "merge", "--no-ff", "--no-edit", "-m",
                            "Merge %s into %s" % (lane_branch, into_branch),
                            lane_head)
        if code != 0:
            _code, names, _ = _git(tree, "diff", "--name-only",
                                   "--diff-filter=U", "-z")
            files = sorted(set(name for name in names.split("\0") if name))
            if files:
                raise Refusal(["merge conflict in %s" % name
                               for name in files])
            raise Refusal(["git could not merge %s into %s: %s"
                           % (lane_branch, into_branch,
                              _tail(err) or "git failed")])

        product = _product(tree)
        regen = os.path.join(product, "dev", "regen_all.py")
        if os.path.isfile(regen):
            code, out = _run_proc([sys.executable, "-B", regen], product,
                                  args.timeout)
            if code is None:
                raise Refusal(["dev/regen_all.py did not finish after the "
                               "merge: %s" % (_tail(out) or "timed out")])
            if code != 0:
                raise Refusal(["dev/regen_all.py failed after the merge: %s"
                               % (_tail(out) or "exit %d" % code)])
            _code, out, _ = _git(tree, "status", "--porcelain")
            if out.strip():
                _must(tree, "could not stage what dev/regen_all.py changed",
                      "add", "-A")
                _must(tree, "could not commit what dev/regen_all.py changed",
                      "commit", "-q", "-m",
                      "Regenerate after merging %s" % lane_branch)
        new_commit = _must(tree, "could not read the merged commit",
                           "rev-parse", "--verify", "HEAD^{commit}")

        # After the merge. A picked module the merge removed is not run; a
        # module named with --tests always is, so a wrong name shows up.
        after = set()
        count = 0
        tests_dir = os.path.join(product, "tests")
        for module in modules:
            if explicit or _has_module(tests_dir, module):
                ids, ran = _run_module(module, tests_dir, args.timeout)
                after |= ids
                count += ran
        new = sorted(after - before)
        if new:
            raise Refusal(
                ["merging %s would break %d test%s that did not fail before; "
                 "%s was left as it was"
                 % (lane_branch, len(new), "" if len(new) == 1 else "s",
                    into_branch)], new)

        code, out, _ = _git(into, "rev-parse", "--verify", "HEAD^{commit}")
        code2, out2, _ = _git(into, "symbolic-ref", "-q", "--short", "HEAD")
        if (code != 0 or out.strip() != into_head or code2 != 0
                or out2.strip() != into_branch):
            raise Refusal(["%s moved while the tests were running; nothing "
                           "was merged, run dart_merge.py again"
                           % into_branch])
        code, _, err = _git(into, "merge", "--ff-only", "-q", new_commit)
        if code != 0:
            raise Refusal(["could not move %s to the merged commit: %s"
                           % (into_branch, _tail(err) or "git failed")])
        return {"ok": True, "merged": True, "commit": new_commit,
                "tests": count}
    finally:
        try:
            _remove_tree(into, tree)
        finally:
            shutil.rmtree(scratch, ignore_errors=True)


def _work(argv):
    parser = _Parser(description=__doc__)
    parser.add_argument("--lane", required=True)
    parser.add_argument("--into", required=True)
    parser.add_argument("--tests")
    parser.add_argument("--timeout", type=float, default=600.0)
    args = parser.parse_args(argv)
    if not args.timeout > 0:
        raise Refusal(["--timeout must be more than zero seconds"])
    lane, lane_common = _tree(args.lane, "--lane")
    into, into_common = _tree(args.into, "--into")
    if lane == into:
        raise Refusal(["--lane and --into are the same work tree"])
    if lane_common != into_common:
        raise Refusal(["--lane and --into are not work trees of the same "
                       "repository"])
    handle = _lock(into_common)
    try:
        return _locked(args, lane, into)
    finally:
        os.close(handle)


def _stop(_signum, _frame):
    raise KeyboardInterrupt()


def main(argv=None):
    for name in ("SIGTERM", "SIGHUP"):
        if hasattr(signal, name):
            try:
                signal.signal(getattr(signal, name), _stop)
            except (OSError, ValueError):
                pass
    try:
        answer = _work(sys.argv[1:] if argv is None else argv)
        code = 0
    except Refusal as refusal:
        answer = {"ok": False, "problems": refusal.problems,
                  "new_failures": refusal.new_failures}
        code = 1
    except KeyboardInterrupt:
        answer = {"ok": False,
                  "problems": ["dart_merge.py was stopped before it "
                               "finished; nothing was merged"],
                  "new_failures": []}
        code = 1
    except Exception as exc:
        answer = {"ok": False,
                  "problems": ["dart_merge.py stopped on an unexpected "
                               "error: %s: %s" % (type(exc).__name__, exc)],
                  "new_failures": []}
        code = 1
    if not answer.get("ok"):
        for problem in answer.get("problems", []):
            sys.stderr.write(str(problem) + "\n")
    print(json.dumps(answer))
    return code


if __name__ == "__main__":
    sys.exit(main())
