"""Open a separate work tree ("lane") for one build (stdlib only).

Usage: dart_lane.py open --tree T --name NAME

Makes a git work tree at <parent folder of T>/lane-NAME on a new branch
build/lane-NAME, starting at T's HEAD commit, so several builds can run at
once.

A lane is handed out exactly once.  If the folder lane-NAME or the branch
build/lane-NAME already exists, a build may still be running there, so the
script refuses and changes nothing; the caller must pick a different NAME.
There is no owner or process check to get wrong: whoever creates the lane
owns it, and git's own work tree creation decides the winner when two calls
race for the same NAME.

The last line printed is always one JSON object:
  {"ok": true, "tree": PATH, "branch": BRANCH, "base": COMMIT}   exit 0
  {"ok": false, "problems": [plain sentences]}                  exit 1

It never deletes, resets, merges, commits or pushes.
"""
import argparse
import json
import os
import re
import subprocess
import sys

NAME_RE = re.compile(r"[a-z][a-z0-9-]{0,40}")
BRANCH_PREFIX = "build/"
GIT_TIMEOUT = 120
USAGE = "usage: dart_lane.py open --tree T --name NAME"
# Variables that would point git at a different repository than --tree.
_DROP_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_PREFIX")


class Refusal(Exception):
    def __init__(self, problems):
        Exception.__init__(self, "; ".join(problems))
        self.problems = list(problems)


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Refusal(["Bad arguments: %s. %s" % (message, USAGE)])


def _git(cwd, *args):
    """Run git in cwd; return (returncode, stdout, stderr), never raise."""
    env = {k: v for k, v in os.environ.items() if k not in _DROP_ENV}
    try:
        proc = subprocess.run(
            ["git", "-C", cwd, *args],
            capture_output=True,
            text=True,
            env=env,
            timeout=GIT_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        return 127, "", str(e)
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


def _toplevel(folder):
    rc, out, _ = _git(folder, "rev-parse", "--show-toplevel")
    if rc != 0 or not out:
        return None
    return os.path.realpath(out)


def _current_branch(folder):
    rc, out, _ = _git(folder, "symbolic-ref", "-q", "--short", "HEAD")
    if rc != 0 or not out:
        return None
    return out


def _head_commit(folder):
    rc, out, _ = _git(folder, "rev-parse", "--verify", "-q", "HEAD^{commit}")
    if rc != 0 or not out:
        return None
    return out


def open_lane(tree, name):
    """Create the lane; return the ok object or raise Refusal.

    An existing lane is never handed out again: it may be in use by a live job.
    """
    if not isinstance(name, str) or NAME_RE.fullmatch(name) is None:
        raise Refusal(
            [
                "The name %r is not allowed; it must match [a-z][a-z0-9-]{0,40}."
                % (name,)
            ]
        )
    if not isinstance(tree, str) or not tree or not os.path.isdir(tree):
        raise Refusal(["The tree %r is not a folder." % (tree,)])

    tree_real = os.path.realpath(tree)
    top = _toplevel(tree_real)
    if top is None:
        raise Refusal(["The tree %s is not a git work tree." % tree_real])
    if top != tree_real:
        raise Refusal(
            ["The tree %s is not the top folder of its git work tree (%s)." % (tree_real, top)]
        )

    current = _current_branch(tree_real)
    if current is None:
        raise Refusal(["The tree %s is not on a branch." % tree_real])
    if not current.startswith(BRANCH_PREFIX):
        raise Refusal(
            [
                "The tree %s is on branch %s, which does not start with %s."
                % (tree_real, current, BRANCH_PREFIX)
            ]
        )

    head = _head_commit(tree_real)
    if head is None:
        raise Refusal(["The tree %s has no commit at HEAD." % tree_real])

    branch = BRANCH_PREFIX + "lane-" + name
    lane = os.path.join(os.path.dirname(tree_real), "lane-" + name)
    if lane == tree_real:
        raise Refusal(["The lane folder %s is the tree itself." % lane])

    if os.path.lexists(lane):
        raise Refusal(
            [
                "The lane folder %s already exists and may be in use by a running "
                "build; a lane is never handed out twice. Use a different --name."
                % lane
            ]
        )

    rc, _, _ = _git(tree_real, "show-ref", "--verify", "--quiet", "refs/heads/" + branch)
    if rc == 0:
        raise Refusal(
            [
                "The branch %s already exists (the folder %s does not), so the lane "
                "name is taken. Use a different --name." % (branch, lane)
            ]
        )

    rc, _, err = _git(tree_real, "worktree", "add", "-b", branch, lane, head)
    if rc != 0:
        detail = " ".join(err.split()) or "no detail from git"
        raise Refusal(["git worktree add failed for %s: %s" % (lane, detail)])

    return {"ok": True, "tree": lane, "branch": branch, "base": head}


def _parse(argv):
    ap = _Parser(prog="dart_lane.py", description="Open a separate work tree for one build.")
    sub = ap.add_subparsers(dest="command")
    op = sub.add_parser("open", help="open the lane work tree")
    op.add_argument("--tree", required=True)
    op.add_argument("--name", required=True)
    args = ap.parse_args(argv)
    if args.command != "open":
        raise Refusal(["Bad arguments: a command is required. %s" % USAGE])
    return args


def main(argv=None):
    try:
        try:
            args = _parse(argv)
            result = open_lane(args.tree, args.name)
        except Refusal as r:
            result = {"ok": False, "problems": r.problems}
        except SystemExit:
            result = {"ok": False, "problems": ["Nothing was done. %s" % USAGE]}
        except Exception as e:  # never a traceback
            result = {
                "ok": False,
                "problems": ["Unexpected error: %s: %s" % (type(e).__name__, e)],
            }
    except BaseException as e:
        result = {
            "ok": False,
            "problems": ["Interrupted: %s." % type(e).__name__],
        }
    sys.stdout.flush()
    print(json.dumps(result, sort_keys=True))
    return 0 if result.get("ok") is True else 1


if __name__ == "__main__":
    sys.exit(main())
