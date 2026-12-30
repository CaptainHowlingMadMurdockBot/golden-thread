#!/usr/bin/env python3
"""Merge a batch of reviewed commits into a repository, testing the exact merged result.

Library:  merge_batch(repo, items, verdicts, run_tests, log_path=None, after_merge=None,
                      on_conflict=None)
          -> {name: state}
          on_conflict(worktree_path, item) is optional and library only. It is called in the
          trial tree with the item's merge stopped on a conflict, on every rebuild. It returns
          true only if it resolved the conflict and committed the merge. The item counts as
          merged only when that is also what the trial tree shows (no merge in progress, no
          unmerged paths, a new commit containing both sides); otherwise the trial tree is put
          back at the commit before and the state is "conflict".
          after_merge(worktree_path, item) is optional and library only. It is called in the
          trial tree after each item merges, on every rebuild; what it commits there is part
          of the commit that is tested and landed. If it raises, that item is backed out.
CLI:      gt_build_merge.py merge --repo R --items F.json --verdicts F.json [--log F] -- CMD...

States: "no_evidence", "conflict", "backed_out", "merged".

Lookup:   landed(repo, ref) -> bool        (ref is an ancestor of the repository's HEAD)
Repair:   repair_tree(repo) -> {"repaired": bool, "reason": str, ...}
          After an interruption between the ref update and the checkout update, brings the
          index and files forward to HEAD. In any other state it changes nothing and says why.
CLI:      gt_build_merge.py landed --repo R --ref ID
          gt_build_merge.py repair --repo R
Standard library only.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

_FULL_ID = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")
_SCRUB_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX")


def _env():
    env = dict(os.environ)
    for key in _SCRUB_ENV:
        env.pop(key, None)
    return env


def _git(cwd, *args, check=True):
    proc = subprocess.run(
        ["git", *args], cwd=str(cwd), capture_output=True, text=True,
        errors="replace", env=_env(),
    )
    if check and proc.returncode != 0:
        raise RuntimeError(
            "git %s failed (%d): %s" % (args[0], proc.returncode, proc.stderr.strip())
        )
    return proc


def _head(cwd):
    return _git(cwd, "rev-parse", "HEAD").stdout.strip()


def _is_ancestor(cwd, ref, head="HEAD"):
    return _git(cwd, "merge-base", "--is-ancestor", ref, head, check=False).returncode == 0


def _has_evidence(item, verdicts):
    verdict = (verdicts or {}).get(item["name"])
    return (
        isinstance(verdict, dict)
        and verdict.get("verdict") == "PASS"
        and verdict.get("ref") == item["ref"]
    )


def _resolved(wt, prev, item, on_conflict):
    """Run `on_conflict` on a stopped merge; True only if the tree shows a committed resolution."""
    if _git(wt, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode != 0:
        # The merge failed without stopping: there is nothing for a resolver to resolve.
        return False
    try:
        said = on_conflict(wt, dict(item))
    except Exception:
        return False
    if not said:
        return False
    unmerged = _git(wt, "ls-files", "--unmerged", check=False)
    if unmerged.returncode != 0 or unmerged.stdout.strip():
        return False
    if _git(wt, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode == 0:
        return False
    now = _git(wt, "rev-parse", "HEAD", check=False)
    if now.returncode != 0 or not now.stdout.strip() or now.stdout.strip() == prev:
        return False
    return _is_ancestor(wt, prev) and _is_ancestor(wt, item["ref"])


def _build(wt, start, batch, after_merge=None, on_conflict=None):
    """Rebuild the worktree from `start`, merging `batch` in order.

    `on_conflict(wt, item)`, when given, runs with the merge stopped on a conflict. The item
    is merged only if it returns true and left a new commit containing both sides, with no
    merge in progress and no unmerged paths; otherwise the item is undone ("conflict").

    `after_merge(wt, item)`, when given, runs after each item that produced a merge commit;
    commits it makes on top stay in the build. If it raises, or leaves HEAD somewhere that
    does not contain the merge, the item is undone and its state is "backed_out".

    Returns (head, {name: "merged"|"conflict"|"backed_out"},
             [items that produced a merge commit and are in `head`]).
    """
    _git(wt, "reset", "-q", "--hard", start)
    _git(wt, "clean", "-q", "-fdx")
    states = {}
    applied = []
    for item in batch:
        name, ref = item["name"], item["ref"]
        if _is_ancestor(wt, ref):
            states[name] = "merged"
            continue
        prev = _head(wt)
        proc = _git(
            wt, "merge", "--no-ff", "--no-edit", "-q",
            "-m", "Merge %s (%s)" % (name, ref), ref, check=False,
        )
        if proc.returncode != 0:
            if on_conflict is None or not _resolved(wt, prev, item, on_conflict):
                _git(wt, "merge", "--abort", check=False)
                _git(wt, "reset", "-q", "--hard", prev)
                _git(wt, "clean", "-q", "-fdx")
                states[name] = "conflict"
                continue
            # Only what the resolver committed is kept: the tested tree is exactly the commit.
            _git(wt, "reset", "-q", "--hard", "HEAD")
            _git(wt, "clean", "-q", "-fdx")
        if after_merge is not None:
            merged_at = _head(wt)
            try:
                after_merge(wt, dict(item))
                hook_ok = _is_ancestor(wt, merged_at)
            except Exception:
                hook_ok = False
            if not hook_ok:
                _git(wt, "merge", "--abort", check=False)
                _git(wt, "reset", "-q", "--hard", prev)
                _git(wt, "clean", "-q", "-fdx")
                states[name] = "backed_out"
                continue
            # Only what the hook committed is kept: the tested tree is exactly the commit.
            _git(wt, "reset", "-q", "--hard", "HEAD")
            _git(wt, "clean", "-q", "-fdx")
        states[name] = "merged"
        applied.append(item)
    return _head(wt), states, applied


def _append_log(log_path, entry):
    if not log_path:
        return
    parent = os.path.dirname(os.path.abspath(str(log_path)))
    os.makedirs(parent, exist_ok=True)
    with open(str(log_path), "a") as fh:
        fh.write(json.dumps(entry, sort_keys=True) + "\n")
        fh.flush()
        try:
            os.fsync(fh.fileno())
        except OSError:
            pass


def merge_batch(repo, items, verdicts, run_tests, log_path=None, after_merge=None,
                on_conflict=None):
    repo = str(repo)
    items = [{"name": it["name"], "ref": it["ref"]} for it in items]
    results = {}
    eligible = []
    seen = set()
    for item in items:
        name = item["name"]
        if name in seen:
            raise RuntimeError("duplicate item name: %r" % (name,))
        seen.add(name)
        if _has_evidence(item, verdicts):
            eligible.append(item)
        else:
            results[name] = "no_evidence"
    if not eligible:
        return {it["name"]: results[it["name"]] for it in items}

    for item in eligible:
        ref = item["ref"]
        if not isinstance(ref, str) or not _FULL_ID.match(ref):
            raise RuntimeError("item %r: ref is not a full commit id" % (item["name"],))
        if _git(repo, "cat-file", "-e", ref + "^{commit}", check=False).returncode != 0:
            raise RuntimeError("item %r: ref is not a known commit" % (item["name"],))

    start = _head(repo)
    tmp = tempfile.mkdtemp(prefix="gt-build-merge-")
    wt = os.path.join(tmp, "wt")
    added = False
    try:
        _git(repo, "worktree", "add", "-q", "--detach", wt, start)
        added = True

        baseline = None

        def new_failures():
            return set(run_tests(wt) or ()) - baseline

        active = list(eligible)
        while True:
            head, states, applied = _build(wt, start, active, after_merge, on_conflict)
            if head == start or not applied:
                break
            if baseline is None:
                # Failures already present on the starting commit are ignored.
                _git(wt, "reset", "-q", "--hard", start)
                _git(wt, "clean", "-q", "-fdx")
                baseline = set(run_tests(wt) or ())
                head, states, applied = _build(wt, start, active, after_merge, on_conflict)
            if not new_failures():
                break
            # Smallest failing prefix; the full set is already known to fail.
            culprit = applied[-1]
            for k in range(1, len(applied)):
                _, sub_states, _ = _build(wt, start, applied[:k], after_merge, on_conflict)
                dropped = [
                    it for it in applied[:k] if sub_states.get(it["name"]) != "merged"
                ]
                if dropped:
                    # The hook (or the merge) failed for this item on the rebuild.
                    culprit = dropped[0]
                    break
                if new_failures():
                    culprit = applied[k - 1]
                    break
            results[culprit["name"]] = "backed_out"
            active = [it for it in active if it["name"] != culprit["name"]]

        for item in active:
            results[item["name"]] = states[item["name"]]

        if head != start:
            # `head` is the commit built and tested last in the worktree.
            if _head(repo) != start:
                raise RuntimeError("repository HEAD changed during merge; nothing moved")
            if _git(repo, "status", "--porcelain").stdout.strip():
                raise RuntimeError("repository is not clean; nothing moved")
            # Refuse before anything moves if the checkout could not follow the ref.
            dry = _git(repo, "read-tree", "-n", "-m", "-u", start, head, check=False)
            if dry.returncode != 0:
                raise RuntimeError(
                    "checkout cannot be brought to the tested commit; nothing moved: %s"
                    % (dry.stderr.strip(),)
                )
            merged_names = [it["name"] for it in applied]
            entry = {"step": "merge", "result": "intent", "target": head, "items": merged_names}
            _append_log(log_path, entry)
            message = "gt_build_merge: merge " + ", ".join(
                " ".join(str(name).split()) for name in merged_names
            )
            # One compare-and-swap update: the target moves only if it is still at `start`.
            moved = _git(repo, "update-ref", "-m", message, "HEAD", head, start, check=False)
            if moved.returncode != 0:
                raise RuntimeError(
                    "target is no longer at the start commit; nothing moved: %s"
                    % (moved.stderr.strip(),)
                )
            synced = _git(repo, "read-tree", "-m", "-u", start, head, check=False)
            if synced.returncode != 0:
                # The checkout changed after the pre-check: put the target back.
                back = _git(
                    repo, "update-ref", "-m", "gt_build_merge: roll back " + message,
                    "HEAD", start, head, check=False,
                )
                rolled = back.returncode == 0
                _append_log(
                    log_path, dict(entry, result="rolled_back" if rolled else "failed")
                )
                raise RuntimeError(
                    "checkout could not be brought to the tested commit (%s); %s"
                    % (
                        synced.stderr.strip(),
                        "target moved back to the start commit" if rolled
                        else "target could NOT be moved back: " + back.stderr.strip(),
                    )
                )
            entry = dict(entry, result="done")
            _append_log(log_path, entry)
    finally:
        if added:
            removed = _git(repo, "worktree", "remove", "--force", wt, check=False)
            shutil.rmtree(tmp, ignore_errors=True)
            if removed.returncode != 0:
                _git(repo, "worktree", "prune", check=False)
        else:
            shutil.rmtree(tmp, ignore_errors=True)

    return {it["name"]: results[it["name"]] for it in items}


# Reflog message prefix written by merge_batch when it moves the target (see `message` there).
_LANDED_PREFIX = "gt_build_merge: merge "


def landed(repo, ref):
    """True when `ref` is an ancestor of (or is) the repository's HEAD."""
    if not isinstance(ref, str) or not ref or ref.startswith("-"):
        return False
    repo = str(repo)
    if _git(repo, "cat-file", "-e", ref + "^{commit}", check=False).returncode != 0:
        return False
    return _is_ancestor(repo, ref)


def repair_tree(repo):
    """Bring the index and files forward after an interrupted landing.

    Acts only when HEAD is at a commit this module landed (per the reflog) and the index and
    files are still exactly the previous head. Otherwise nothing is changed and the returned
    dict says why: {"repaired": False, "reason": ...}.
    """
    repo = str(repo)

    def refuse(reason):
        return {"repaired": False, "reason": "nothing changed: " + reason}

    proc = _git(repo, "rev-parse", "-q", "--verify", "HEAD^{commit}", check=False)
    head = proc.stdout.strip()
    if proc.returncode != 0 or not head:
        return refuse("HEAD is not a commit")

    log = _git(repo, "log", "-g", "--format=%H %gs", "HEAD", check=False)
    entries = []
    if log.returncode == 0:
        for line in log.stdout.splitlines():
            new, _, msg = line.partition(" ")
            if new:
                entries.append((new, msg))
    prev = None
    for i in range(len(entries) - 1):
        new, msg = entries[i]
        if new == head and msg.startswith(_LANDED_PREFIX):
            prev = entries[i + 1][0]
            break
    if prev is None:
        return refuse("HEAD is not at a commit landed by gt_build_merge (none found in the reflog)")
    if prev == head or not _FULL_ID.match(prev):
        return refuse("the reflog does not name a previous head")
    if _git(repo, "cat-file", "-e", prev + "^{commit}", check=False).returncode != 0:
        return refuse("the previous head is not a known commit")

    at_head = _git(repo, "diff-index", "--cached", "--quiet", head, "--", check=False)
    if at_head.returncode == 0:
        return refuse("the index is already at HEAD; there is no interrupted landing to repair")
    at_prev = _git(repo, "diff-index", "--cached", "--quiet", prev, "--", check=False)
    if at_prev.returncode != 0:
        return refuse("the index is not exactly the previous head")
    files = _git(repo, "diff", "--quiet", check=False)
    if files.returncode != 0:
        return refuse("there are local edits to tracked files")
    others = _git(repo, "ls-files", "--others", "--exclude-standard", check=False)
    if others.returncode != 0 or others.stdout.strip():
        return refuse("there are untracked files")

    dry = _git(repo, "read-tree", "-n", "-m", "-u", prev, head, check=False)
    if dry.returncode != 0:
        return refuse("the checkout cannot be brought to HEAD: %s" % (dry.stderr.strip(),))
    synced = _git(repo, "read-tree", "-m", "-u", prev, head, check=False)
    if synced.returncode != 0:
        raise RuntimeError(
            "checkout could not be brought to HEAD: %s" % (synced.stderr.strip(),)
        )
    return {
        "repaired": True,
        "reason": "index and files brought from the previous head to HEAD",
        "head": head,
        "previous": prev,
    }


def _command_runner(cmd):
    cmd = [str(c) for c in cmd]

    def run_tests(path):
        try:
            proc = subprocess.run(
                cmd, cwd=str(path), stdout=subprocess.PIPE, stdin=subprocess.DEVNULL,
                text=True, errors="replace",
            )
        except OSError as exc:
            raise RuntimeError("cannot run test command: %s" % (exc,))
        if proc.returncode == 0:
            return set()
        ids = set()
        for line in proc.stdout.splitlines():
            if line.startswith("FAIL "):
                ident = line[5:].strip()
                if ident:
                    ids.add(ident)
        return ids or {"test-command"}

    return run_tests


def _load_json(path):
    with open(path) as fh:
        return json.load(fh)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--" in argv:
        split = argv.index("--")
        opts, cmd = argv[:split], argv[split + 1:]
    else:
        opts, cmd = argv, []

    parser = argparse.ArgumentParser(prog="gt_build_merge.py")
    sub = parser.add_subparsers(dest="command")
    sub.required = True
    merge = sub.add_parser("merge", help="merge reviewed commits, testing the merged result")
    merge.add_argument("--repo", required=True)
    merge.add_argument("--items", required=True)
    merge.add_argument("--verdicts", required=True)
    merge.add_argument("--log", default=None)
    landed_cmd = sub.add_parser("landed", help="report whether a commit is in the target")
    landed_cmd.add_argument("--repo", required=True)
    landed_cmd.add_argument("--ref", required=True)
    repair = sub.add_parser("repair", help="finish an interrupted landing's checkout update")
    repair.add_argument("--repo", required=True)
    args = parser.parse_args(opts)

    if args.command in ("landed", "repair"):
        try:
            if args.command == "landed":
                answer = landed(os.path.abspath(args.repo), args.ref)
                sys.stdout.write(json.dumps({"landed": answer}) + "\n")
                return 0 if answer else 1
            outcome = repair_tree(os.path.abspath(args.repo))
        except (RuntimeError, OSError) as exc:
            sys.stderr.write("gt_build_merge: error: %s\n" % (exc,))
            return 1
        sys.stdout.write(json.dumps(outcome, sort_keys=True) + "\n")
        return 0 if outcome.get("repaired") else 1

    if not cmd:
        parser.error("a test command is required after '--'")

    try:
        items = _load_json(args.items)
        verdicts = _load_json(args.verdicts)
        if not isinstance(items, list) or not isinstance(verdicts, dict):
            raise RuntimeError("items must be a JSON list and verdicts a JSON object")
        result = merge_batch(
            os.path.abspath(args.repo), items, verdicts, _command_runner(cmd),
            log_path=args.log,
        )
    except (RuntimeError, OSError, ValueError, KeyError, TypeError) as exc:
        sys.stderr.write("gt_build_merge: error: %s\n" % (exc,))
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
