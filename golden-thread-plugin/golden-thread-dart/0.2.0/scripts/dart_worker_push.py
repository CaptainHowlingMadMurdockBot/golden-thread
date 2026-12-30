"""Push a committed tree to every worker and mark it ready (stdlib only).

Each commit lands in its own folder gt-incoming/trees/<commit>/ so a worker
still installing from an earlier commit is never disturbed; gt-incoming/ready
then names the commit id.
"""
import argparse
import json
import re
import subprocess
import sys
import tempfile

WORKER_RE = re.compile(r"[a-z][a-z0-9-]{0,30}")
COMMIT_RE = re.compile(r"[0-9a-f]{6,40}")
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=15"]
EXCLUDES = ["--exclude", ".git", "--exclude", "__pycache__"]


def _valid(worker, commit):
    return (
        isinstance(worker, str)
        and isinstance(commit, str)
        and WORKER_RE.fullmatch(worker) is not None
        and COMMIT_RE.fullmatch(commit) is not None
    )


def _run_ok(run, argv):
    try:
        return run(argv, capture_output=True, timeout=900).returncode == 0
    except Exception:
        return False


def _push_one(tree, commit, worker, run):
    ssh = ["ssh", *SSH_OPTS, worker]
    dest = f"gt-incoming/trees/{commit}/"
    if not _run_ok(run, ssh + ["mkdir -p " + dest]):
        return False
    src = str(tree).rstrip("/") + "/"
    rsync = [
        "rsync", "-a", "--delete", *EXCLUDES,
        "-e", "ssh " + " ".join(SSH_OPTS),
        src, f"{worker}:{dest}",
    ]
    if not _run_ok(run, rsync):
        return False
    mark = (
        "t=$(mktemp gt-incoming/.ready.XXXXXX) && printf '%s\\n' "
        + commit
        + " > \"$t\" && mv \"$t\" gt-incoming/ready"
    )
    return _run_ok(run, ssh + [mark])


def push(tree, commit, workers, run=subprocess.run):
    results = {}
    for worker in workers:
        if not _valid(worker, commit):
            results[worker] = False
            continue
        results[worker] = _push_one(tree, commit, worker, run)
    return results


def main(argv=None):
    ap = argparse.ArgumentParser(description="Push committed HEAD of a tree to workers.")
    ap.add_argument("--tree", required=True)
    ap.add_argument("--workers", required=True, help="comma-separated worker names")
    args = ap.parse_args(argv)
    workers = [w for w in args.workers.split(",") if w]

    try:
        commit = subprocess.run(
            ["git", "-C", args.tree, "rev-parse", "HEAD"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        archive = subprocess.run(
            ["git", "-C", args.tree, "archive", "--format=tar", "HEAD"],
            capture_output=True, check=True,
        ).stdout
        with tempfile.TemporaryDirectory(prefix="gtw-tree-") as tmp:
            subprocess.run(["tar", "-x", "-C", tmp], input=archive, check=True)
            result = push(tmp, commit, workers)
    except (OSError, subprocess.CalledProcessError) as e:
        print(f"export failed: {e}", file=sys.stderr)
        return 1

    print(json.dumps(result, sort_keys=True))
    return 0 if all(result.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
