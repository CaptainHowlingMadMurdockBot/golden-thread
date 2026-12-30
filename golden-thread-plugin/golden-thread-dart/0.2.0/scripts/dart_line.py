#!/usr/bin/env python3
"""DART's line: the command frame, the read-only status of one item, the admission of a candidate, its screen.

    dart_line.py status --item N     -> {"item": N, "state": S}, exit 0
    dart_line.py candidate --item N --tree LANE --into T --commit SHA --test MODULE
                                     -> {"item": N, "commit": SHA, "candidate": PATH}, exit 0
                                        {"error": "refused", "detail": WHY}, exit 1 (nothing written)
    dart_line.py screen --item N     -> {"item": N, "commit": SHA, "base": SHA, "gate_version": V, "clean": BOOL,
                                         "reason": WHY, "screen": PATH}, exit 0 clean, exit 1 not clean
                                        {"error": "refused", "detail": WHY}, exit 1 (nothing written)
    dart_line.py merge --item N --into T
                                     -> {"item": N, "result": R, ...}, exit 0 merged,
                                        exit 1 backed_out/conflict/no_evidence, exit 4 parked,
                                        exit 6 when another merge is still working
    dart_line.py record|report|nightly|shadow|writer
                                     -> {"error": "not built"}, exit 2

S is one of retrying, blocked, owner_needed, done, unknown, folded from the item's events in
<DART state>/line/events.jsonl (DART_STATE moves the state folder). status reads only: it never
creates the file or any folder.

candidate admits the lane's commit: LANE must be the top of a git work tree whose HEAD is SHA with
nothing uncommitted, and the item's stage record (dart_stage_store) must list and pass its tests and
review stages. It then writes <DART state>/candidates/N.json, bound to SHA, with the evidence kind
`dart-stage`. The record carries no time, so the same call twice leaves the same bytes; a new commit
replaces it, and a screen row for the old commit no longer matches the record's commit.

screen runs the candidate's tests away from the lane: a detached scratch work tree at the candidate's commit
(under <DART state>/scratch, removed afterwards), the gate's selection of test modules (gt_build_select with the
gate's exclusions, over the files the commit changes against the `into` branch), one unittest run, and one row
through gt_build_screen: clean only when tests ran, ended OK and none was skipped. The row is stored at
<DART state>/screens/N.json with the commit, the base (the `into` branch's commit) and the gate version, and one
`screen` event is appended. It only records: it moves no branch and changes neither the target nor the lane.

Every command prints one JSON object as its last line; bad arguments exit 2 with one JSON line.
Standard library only.
"""
import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))

UNBUILT = ("record", "report", "nightly", "shadow", "writer")
NEVER_ALLOWED = ("shadow", "writer")          # declared here, never on the allow list
FAILURES = ("fail", "backed_out", "no_evidence")
OWNER = ("parked", "conflict")
BLOCK_AT = 3                                  # failures since the last ok that make an item blocked

EVIDENCE_KIND = "dart-stage"
MUST_PASS = ("tests", "review")               # stages a candidate needs listed and passed, whatever else the job lists
ITEM_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}")          # dart_stage_store's own rule for a title
SHA_RE = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")
INTO_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,200}")
TEST_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,80}")
GIT_PLACE = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY",
             "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE", "GIT_CEILING_DIRECTORIES")
GIT_WAIT = 60
SCRATCH_WAIT = 600                            # checking a whole tree out can take longer than a question


class _Usage(Exception):
    pass


class _Refused(Exception):
    pass


class _WriterRefused(_Refused):
    pass


class _Busy(_Refused):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise _Usage(message)


def _siblings():
    if HERE not in sys.path:
        sys.path.insert(0, HERE)


def events_path():
    """Where the line's events are. Never creates anything (dart_jobs.state_dir() would make the folder)."""
    try:
        _siblings()
        import dart_jobs
        base = dart_jobs.state_path()
    except Exception:                          # noqa: BLE001 -- e.g. no fcntl on this platform
        base = os.environ.get("DART_STATE") or os.path.join(os.path.expanduser("~"), ".gt-scratch/keep/dart")
    return os.path.join(base, "line", "events.jsonl")


def fold(events):
    """One state word from one item's events, in file order."""
    last, failures = None, 0
    for event in events:
        if not isinstance(event, dict):
            continue
        last = event
        result = event.get("result")
        if result == "ok":
            failures = 0
        elif result in FAILURES:
            failures += 1
    if last is None:
        return "unknown"
    result = last.get("result")
    if not isinstance(result, str) or result == "unknown":
        return "unknown"
    if result == "merged":
        return "done"
    if result == "ok" and last.get("step") == "record":
        return "done"
    if result in OWNER:
        return "owner_needed"
    if result in FAILURES:
        return "blocked" if failures >= BLOCK_AT else "retrying"
    return "retrying"


def status(item):
    """The state word of `item`; an absent or unreadable log is unknown. Read only."""
    try:
        _siblings()
        import gt_build_events
        events = gt_build_events.read(events_path(), item)
    except Exception:                          # noqa: BLE001 -- unreadable means unknown, never a crash
        return "unknown"
    return fold(events)


def _git(tree, *args, wait=GIT_WAIT):
    """One git call in the lane's own repository (a read-only question, or the scratch tree's making and removal)."""
    env = {k: v for k, v in os.environ.items() if k not in GIT_PLACE}
    try:
        proc = subprocess.run(["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=" + os.devnull,
                               "-C", tree] + list(args), env=env,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=wait)
    except (OSError, subprocess.SubprocessError):
        raise _Refused("git could not be run in the lane")
    if proc.returncode != 0:
        raise _Refused("git %s failed in the lane: not a git work tree, or it has no commit" % args[0])
    return proc.stdout.decode("utf-8", "replace").strip()


def _lane_problem(tree, sha):
    """Raise _Refused unless `tree` is the top of a work tree whose HEAD is `sha` with nothing uncommitted."""
    if not os.path.isdir(tree):
        raise _Refused("the lane is not a folder")
    top = _git(tree, "rev-parse", "--show-toplevel")
    if not top or os.path.realpath(top) != os.path.realpath(tree):
        raise _Refused("the lane is not the top of a git work tree")
    head = _git(tree, "rev-parse", "--verify", "HEAD^{commit}").lower()
    if head != sha:
        raise _Refused("the lane head is %s, not the commit named" % (head[:12] or "unreadable"))
    if _git(tree, "status", "--porcelain"):
        raise _Refused("the lane is not clean: it has uncommitted or untracked files")


def _stage_evidence(item, module):
    """The item's `dart-stage` evidence from the stage store; _Refused when a stage is missing or failed."""
    try:
        _siblings()
        import dart_stage_store as store
        import dart_stages
    except Exception:                          # noqa: BLE001 -- e.g. no fcntl on this platform
        raise _Refused("the stage store cannot be loaded")
    try:
        need = store.required(item)
        if not need:
            raise _Refused("the item has no stage record that can be read")
        why = store.commit_problem(item)
        if why:
            raise _Refused(why)
        results = store.results(item)
        for name in MUST_PASS:
            if name not in need:
                raise _Refused("stage missing: " + name)
            if results.get(name) is not True:
                raise _Refused(("stage failed: " if name in results else "stage missing: ") + name)
        before = [n for n in need if n in dart_stages.REQUIRED_BEFORE_COMMIT]
        return {"kind": EVIDENCE_KIND, "required": list(need),
                "stages": {n: True for n in before},
                "test": module, "detail": store.detail(item, "tests")}
    except _Refused:
        raise
    except Exception:                          # noqa: BLE001 -- an unreadable record admits nothing
        raise _Refused("the stage record cannot be read")


def candidate_path(item):
    _siblings()
    import dart_jobs
    return os.path.join(dart_jobs.state_path(), "candidates", item + ".json")


def candidate(item, tree, into, sha, module):
    """Admit the lane's commit as the item's candidate. -> the record's path; _Refused writes nothing."""
    _lane_problem(tree, sha)
    evidence = _stage_evidence(item, module)
    record = {"item": item, "tree": os.path.realpath(tree), "into": into, "commit": sha,
              "test": module, "evidence": evidence}
    raw = (json.dumps(record, sort_keys=True, indent=1) + "\n").encode("utf-8")
    try:
        import dart_jobs
        path = candidate_path(item)
        dart_jobs.write(path, raw)
    except Exception:                          # noqa: BLE001
        raise _Refused("the candidate record could not be written")
    return path


def screen_path(item):
    _siblings()
    import dart_jobs
    return os.path.join(dart_jobs.state_path(), "screens", item + ".json")


def _candidate_record(item, evidence_kind=None):
    """Read one structurally valid candidate record.

    `screen` additionally requires the dart-stage evidence written by `candidate`.
    `merge` accepts only review evidence, checked separately through the gate.
    """
    try:
        with open(candidate_path(item), "r", encoding="utf-8") as stream:
            record = json.load(stream)
    except Exception:                          # noqa: BLE001 -- absent or damaged: nothing to use
        raise _Refused("the item has no candidate record that can be read")
    evidence = record.get("evidence") if isinstance(record, dict) else None
    tree = record.get("tree") if isinstance(record, dict) else None
    if not tree and isinstance(record, dict):
        tree = record.get("lane")
    ok = (isinstance(record, dict) and record.get("item") == item
          and isinstance(record.get("commit"), str) and SHA_RE.fullmatch(record["commit"]) is not None
          and isinstance(tree, str) and tree
          and isinstance(record.get("into"), str) and INTO_RE.fullmatch(record["into"]) is not None
          and isinstance(record.get("test"), str) and TEST_RE.fullmatch(record["test"]) is not None
          and isinstance(evidence, dict)
          and (evidence_kind is None or evidence.get("kind") == evidence_kind))
    if not ok:
        raise _Refused("the candidate record is not one this line wrote")
    if "tree" not in record:
        record = dict(record, tree=tree)
    return record


def _changed(tree, base, commit):
    """The files the commit changes against the base (from their merge base when they have one)."""
    try:
        out = _git(tree, "diff", "--name-only", "-z", "%s...%s" % (base, commit))
    except _Refused:
        out = _git(tree, "diff", "--name-only", "-z", base, commit)
    return [name for name in out.split("\0") if name]


def _drop_scratch(tree, scratch):
    """Remove the scratch work tree and git's note of it. Never raises."""
    removed = True
    try:
        _git(tree, "worktree", "remove", "--force", scratch, wait=SCRATCH_WAIT)
    except _Refused:
        removed = False
    if os.path.lexists(scratch):
        shutil.rmtree(scratch, ignore_errors=True)
    if not removed:
        try:
            _git(tree, "worktree", "prune")
        except _Refused:
            pass


def _scratch_tree(tree, commit):
    """A detached work tree at `commit` under <DART state>/scratch. -> its path; _Refused leaves nothing."""
    try:
        _siblings()
        import dart_jobs
        root = os.path.join(dart_jobs.state_path(), "scratch")
        dart_jobs.makedirs(root)
        scratch = tempfile.mkdtemp(prefix="screen-", dir=root)
    except Exception:                          # noqa: BLE001
        raise _Refused("the scratch folder could not be made")
    try:
        _git(tree, "worktree", "add", "--detach", scratch, commit, wait=SCRATCH_WAIT)
    except BaseException:
        _drop_scratch(tree, scratch)
        raise
    return scratch


def _run_tests(tests_dir, modules, wait):
    """One unittest run of `modules` in `tests_dir`. -> (exit code, output); -1 when it could not run or ran over."""
    env = {k: v for k, v in os.environ.items() if k not in GIT_PLACE}
    env["PYTHONUNBUFFERED"] = "1"
    kw = {"start_new_session": True} if os.name != "nt" else {}
    try:
        proc = subprocess.Popen([sys.executable, "-B", "-m", "unittest"] + list(modules), cwd=tests_dir, env=env,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **kw)
    except OSError as exc:
        return -1, "the tests could not be started: %s" % type(exc).__name__

    def stop():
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

    try:
        data, _ = proc.communicate(timeout=wait)
        return proc.returncode, (data or b"").decode("utf-8", "replace").replace("\r\n", "\n")
    except subprocess.TimeoutExpired:
        stop()
        try:
            proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        return -1, "the tests ran over %d seconds and were stopped" % wait
    except BaseException:
        stop()
        raise


def screen(item):
    """Screen the item's candidate. -> (the stored row, its path); _Refused writes nothing."""
    record = _candidate_record(item, EVIDENCE_KIND)
    tree, commit, into, module = record["tree"], record["commit"].lower(), record["into"], record["test"]
    if not os.path.isdir(tree):
        raise _Refused("the candidate's lane is not a folder any more")
    if _git(tree, "rev-parse", "--verify", commit + "^{commit}").lower() != commit:
        raise _Refused("the candidate's commit is not in the lane's repository")
    base = _git(tree, "rev-parse", "--verify", "refs/heads/%s^{commit}" % into).lower()
    if SHA_RE.fullmatch(base) is None:
        raise _Refused("the branch the candidate goes into has no commit")
    try:
        _siblings()
        import dart_jobs
        import gt_build_events
        import gt_build_gate
        import gt_build_screen
        import gt_build_select
    except Exception:                          # noqa: BLE001 -- e.g. no fcntl on this platform
        raise _Refused("the gate cannot be loaded")
    gate = gt_build_gate.gate_version()
    seen = {"modules": [], "detail": ""}

    def run(_item, _commit, _base):
        try:
            changed = _changed(tree, base, commit)
            scratch = _scratch_tree(tree, commit)
            try:
                tests_dir = os.path.join(scratch, "tests")
                modules = gt_build_select.select(tests_dir, changed, module, exclude=gt_build_gate.EXCLUDED)
                seen["modules"] = list(modules)
                if not modules:
                    return 0, "no test module was selected"
                return _run_tests(tests_dir, modules, gt_build_gate.TIMEOUT * len(modules))
            finally:
                _drop_scratch(tree, scratch)
        except Exception as exc:               # noqa: BLE001 -- a screen that could not run is not clean
            seen["detail"] = str(exc)[:200]
            return -1, str(exc)

    try:
        rows = gt_build_screen.screen([{"item": item, "commit": commit}], base, gate, run, parallel=1)
        row = dict(rows[0])
    except Exception:                          # noqa: BLE001
        raise _Refused("the screen could not be run")
    row["clean"] = row.get("clean") is True
    row["into"] = into
    row["modules"] = list(seen["modules"])
    if seen["detail"]:
        row["detail"] = seen["detail"]
    raw = (json.dumps(row, sort_keys=True, indent=1) + "\n").encode("utf-8")
    try:
        path = screen_path(item)
        dart_jobs.write(path, raw)
    except Exception:                          # noqa: BLE001
        raise _Refused("the screen row could not be written")
    event = {"item": item, "step": "screen", "actor": "script", "result": "ok" if row["clean"] else "fail",
             "commit": commit}
    cause = "; ".join(t for t in (row.get("reason") or "", seen["detail"]) if t)
    if cause:
        event["cause"] = cause[:300]
    try:
        gt_build_events.append(events_path(), event)
    except Exception:                          # noqa: BLE001 -- a row with no event is not left behind
        try:
            os.unlink(path)
        except OSError:
            pass
        raise _Refused("the screen event could not be written")
    return row, path


def _merge_writer(into):
    """Validate writer.json and return (real target tree, checked-out branch)."""
    tree = os.path.realpath(into)
    if not os.path.isdir(tree):
        raise _WriterRefused("writer authorization refused: the target is not a folder")
    try:
        _siblings()
        import dart_jobs
        with open(os.path.join(dart_jobs.state_path(), "writer.json"),
                  "r", encoding="utf-8") as stream:
            writer = json.load(stream)
    except Exception:                          # noqa: BLE001 -- malformed authorization fails closed
        raise _WriterRefused("writer authorization is missing or cannot be read")
    if not isinstance(writer, dict):
        raise _WriterRefused("writer authorization is malformed")
    allowed = writer.get("into")
    if (not isinstance(allowed, str) or not os.path.isabs(allowed)
            or allowed != os.path.realpath(allowed) or allowed != tree
            or writer.get("actor") != "owner"
            or not isinstance(writer.get("at"), str) or not writer["at"]):
        raise _WriterRefused("writer authorization does not name this target")
    top = _git(tree, "rev-parse", "--show-toplevel")
    if not top or os.path.realpath(top) != tree:
        raise _WriterRefused("writer target is not the top of a git work tree")
    branch = _git(tree, "symbolic-ref", "-q", "--short", "HEAD")
    if not branch or writer.get("branch") != branch:
        raise _WriterRefused("writer authorization does not name the checked-out branch")
    return tree, branch


def _merge_lock(tree):
    """Take the repository's dart_merge.lock without waiting."""
    common = _git(tree, "rev-parse", "--git-common-dir")
    if not os.path.isabs(common):
        common = os.path.join(tree, common)
    try:
        fd = os.open(os.path.join(os.path.realpath(common), "dart_merge.lock"),
                     os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        raise _Refused("the merge lock could not be opened")
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        raise _Busy("not yet: another merge is working in this repository")
    return fd


def _merge_event(item, result, key, base, ref, gate, failures=None, excused=None):
    """One complete merge event; failure ids are never truncated."""
    event = {"item": item, "step": "merge", "actor": "script", "result": result,
             "key": key, "base": base, "ref": ref, "gate_version": gate}
    if failures:
        event["failures"] = list(dict.fromkeys(failures))
    if excused:
        event["excused"] = list(dict.fromkeys(excused))
    return event


def _merge_events(events, key):
    return [event for event in events
            if event.get("step") == "merge" and event.get("key") == key]


def _stale_trials(tree):
    """Unregister detached merge trials left by a killed process."""
    try:
        listing = _git(tree, "worktree", "list", "--porcelain")
    except _Refused:
        return
    for line in listing.splitlines():
        if not line.startswith("worktree "):
            continue
        path = line[len("worktree "):]
        parent = os.path.basename(os.path.dirname(path))
        if parent.startswith("gt-build-merge-"):
            _drop_scratch(tree, path)


def _merge_hooks(tree, base):
    """Build optional merge hooks from scripts stored in the base commit."""
    def source(name):
        try:
            return _git(tree, "show", "%s:%s" % (base, name))
        except _Refused:
            return ""

    after = source("dev/after_merge.py")
    resolve = source("dev/on_conflict.py")

    def invoke(code, worktree, entry):
        try:
            proc = subprocess.run(
                [sys.executable, "-B", "-c", code, worktree, entry["name"]],
                cwd=worktree, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, timeout=SCRATCH_WAIT)
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError("base merge hook could not run: %s" % type(exc).__name__)
        if proc.returncode != 0:
            raise RuntimeError("base merge hook failed")

    def after_merge(worktree, entry):
        invoke(after, worktree, entry)

    def on_conflict(worktree, entry):
        try:
            invoke(resolve, worktree, entry)
            return True
        except RuntimeError:
            return False

    return after_merge if after else None, on_conflict if resolve else None


def merge(item, into):
    """Run one authorized, journalled merge."""
    tree, branch = _merge_writer(into)
    lock = _merge_lock(tree)
    try:
        return _merge_locked(item, tree, branch)
    finally:
        try:
            fcntl.flock(lock, fcntl.LOCK_UN)
        finally:
            os.close(lock)


def _merge_locked(item, tree, branch):
    _siblings()
    import dart_jobs
    import gt_build_effects
    import gt_build_events
    import gt_build_gate
    import gt_build_merge

    record = _candidate_record(item)
    ref = record["commit"].lower()
    evidence = record["evidence"]
    if record.get("into") != branch:
        raise _Refused("the candidate names another target branch")
    if (not gt_build_gate.accepts(evidence.get("kind"))
            or evidence.get("verdict") != "PASS"
            or not isinstance(evidence.get("commit"), str)
            or evidence["commit"].lower() != ref):
        return {"result": "no_evidence"}

    current_head = _git(tree, "rev-parse", "--verify", "HEAD^{commit}").lower()
    gate = gt_build_gate.gate_version()
    events = gt_build_events.read(events_path(), item)

    # If a previous invocation moved the target and died, recover its original
    # base and key instead of constructing a second operation at the new HEAD.
    pending = [event for event in events
               if event.get("step") == "merge"
               and event.get("result") == "intent"
               and event.get("ref") == ref
               and event.get("gate_version") == gate]
    base = current_head
    if pending and current_head != pending[-1].get("base"):
        base = pending[-1].get("base")
        if not isinstance(base, str) or SHA_RE.fullmatch(base) is None:
            raise _Refused("the pending merge intent is malformed")

    key = hashlib.sha256(
        ("%s\0%s\0%s\0%s" % (item, base, ref, gate)).encode("utf-8")
    ).hexdigest()
    matching = _merge_events(events, key)
    terminal = [event for event in matching
                if event.get("result") in ("merged", "backed_out", "conflict")]
    if terminal:
        if terminal[-1]["result"] == "merged":
            gt_build_merge.repair_tree(tree)
        return terminal[-1]

    observations = os.path.join(
        dart_jobs.state_path(), "line", "merge-tests", key + ".json")

    def observed():
        data = dart_jobs.load(observations)
        return data if isinstance(data, dict) else {}

    def test_summary():
        data = observed()
        before = list(data.get("base") or ())
        after = list(data.get("merged") or ())
        excused = [ident for ident in after if ident in set(before)]
        return after, excused

    def lookup(_key):
        now = _merge_events(gt_build_events.read(events_path(), item), key)
        done = [event for event in now
                if event.get("result") in ("merged", "backed_out", "conflict")]
        if done:
            if done[-1]["result"] == "merged":
                gt_build_merge.repair_tree(tree)
            return "done", done[-1]

        if gt_build_merge.landed(tree, ref):
            repaired = gt_build_merge.repair_tree(tree)
            if (not repaired.get("repaired")
                    and "already at HEAD" not in repaired.get("reason", "")):
                return "unknown", None
            failures, excused = test_summary()
            event = _merge_event(
                item, "merged", key, base, ref, gate, failures, excused)
            stored = gt_build_events.append(events_path(), event)
            return "done", stored
        return "absent", None

    def act():
        present = _merge_events(gt_build_events.read(events_path(), item), key)
        if not any(event.get("result") == "intent" for event in present):
            gt_build_events.append(
                events_path(),
                _merge_event(item, "intent", key, base, ref, gate))
        _stale_trials(tree)
        changed = _changed(tree, base, ref)

        def run_tests(worktree):
            head = _git(
                worktree, "rev-parse", "--verify", "HEAD^{commit}").lower()
            answer = gt_build_gate.failures(
                worktree, changed, record["test"], head, None)
            failures = list(answer.get("failures") or ())
            data = observed()
            data["base" if head == base else "merged"] = failures
            dart_jobs.write(observations, data)
            return set(failures)

        after_merge, on_conflict = _merge_hooks(tree, base)
        result = gt_build_merge.merge_batch(
            tree,
            [{"name": item, "ref": ref}],
            {item: {"verdict": "PASS", "ref": ref}},
            run_tests,
            after_merge=after_merge,
            on_conflict=on_conflict,
        )
        outcome = result[item]
        failures, excused = test_summary()
        event = _merge_event(
            item, outcome, key, base, ref, gate, failures, excused)
        return gt_build_events.append(events_path(), event)

    state, result = gt_build_effects.run_once(
        os.path.join(dart_jobs.state_path(), "line", "merge-effects.json"),
        key, lookup, act)
    if state == "done" and isinstance(result, dict):
        return result
    return {"result": "parked", "key": key, "base": base, "ref": ref,
            "gate_version": gate}


def _parser():
    parser = _Parser(prog="dart_line.py", add_help=False, allow_abbrev=False)
    sub = parser.add_subparsers(dest="command", parser_class=_Parser)
    for name in UNBUILT:
        sub.add_parser(name, add_help=False, allow_abbrev=False)
    st = sub.add_parser("status", add_help=False, allow_abbrev=False)
    st.add_argument("--item", required=True)
    me = sub.add_parser("merge", add_help=False, allow_abbrev=False)
    me.add_argument("--item", required=True)
    me.add_argument("--into", required=True)
    sc = sub.add_parser("screen", add_help=False, allow_abbrev=False)
    sc.add_argument("--item", required=True)
    ca = sub.add_parser("candidate", add_help=False, allow_abbrev=False)
    for flag in ("--item", "--tree", "--into", "--commit", "--test"):
        ca.add_argument(flag, required=True)
    return parser


def _emit(obj, code):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()
    return code


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in UNBUILT:
        return _emit({"error": "not built"}, 2)
    try:
        args = _parser().parse_args(argv)
        if not args.command:
            raise _Usage("a subcommand is required: status, candidate, screen, %s" % ", ".join(UNBUILT))
        if not args.item:
            raise _Usage("--item needs a name")
        if args.command in ("screen", "merge") and ITEM_RE.fullmatch(args.item) is None:
            raise _Usage("--item is letters, digits, dots, underscores and hyphens, at most 81")
        if args.command == "merge" and not args.into:
            raise _Usage("--into needs a target folder")
        if args.command == "candidate":
            if ITEM_RE.fullmatch(args.item) is None:
                raise _Usage("--item is letters, digits, dots, underscores and hyphens, at most 81")
            if not args.tree:
                raise _Usage("--tree needs a folder")
            if INTO_RE.fullmatch(args.into) is None:
                raise _Usage("--into needs a branch name")
            if SHA_RE.fullmatch(args.commit.lower()) is None:
                raise _Usage("--commit needs a full commit id")
            if TEST_RE.fullmatch(args.test) is None:
                raise _Usage("--test needs a test module name")
    except _Usage as exc:
        return _emit({"error": "bad arguments", "detail": str(exc)[:200]}, 2)
    except SystemExit:
        return _emit({"error": "bad arguments"}, 2)
    if args.command == "merge":
        try:
            answer = merge(args.item, args.into)
        except _Busy as exc:
            return _emit({"error": "refused", "item": args.item,
                          "detail": str(exc)[:200]}, 6)
        except _WriterRefused as exc:
            return _emit({"error": "refused", "item": args.item,
                          "detail": str(exc)[:200]}, 2)
        except _Refused as exc:
            return _emit({"error": "refused", "item": args.item,
                          "detail": str(exc)[:200]}, 1)
        except Exception as exc:               # noqa: BLE001 -- CLI always returns one JSON object
            return _emit({"error": "refused", "item": args.item,
                          "detail": str(exc)[:200]}, 1)
        result = answer.get("result")
        code = 0 if result == "merged" else 4 if result == "parked" else 1
        return _emit(dict(answer, item=args.item), code)
    if args.command == "candidate":
        sha = args.commit.lower()
        try:
            path = candidate(args.item, args.tree, args.into, sha, args.test)
        except _Refused as exc:
            return _emit({"error": "refused", "item": args.item, "detail": str(exc)[:200]}, 1)
        return _emit({"item": args.item, "commit": sha, "candidate": path}, 0)
    if args.command == "screen":
        try:
            row, path = screen(args.item)
        except _Refused as exc:
            return _emit({"error": "refused", "item": args.item, "detail": str(exc)[:200]}, 1)
        return _emit({"item": args.item, "commit": row.get("commit"), "base": row.get("base"),
                      "gate_version": row.get("gate_version"), "clean": row["clean"],
                      "reason": row.get("reason") or "", "screen": path}, 0 if row["clean"] else 1)
    return _emit({"item": args.item, "state": status(args.item)}, 0)


if __name__ == "__main__":
    sys.exit(main())
