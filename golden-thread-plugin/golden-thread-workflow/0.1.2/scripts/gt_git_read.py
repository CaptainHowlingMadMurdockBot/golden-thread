#!/usr/bin/env python3
"""gt_git_read.py: read-only git for a workflow step.

  gt_git_read.py log|branch|status REPO [--max BYTES]

One JSON line like gt_file_read.py. REPO must be under a folder gt_file_read.py allows. Fixed argument sets only: no
checkout, add, commit, push, reset or any other change. `diff` is NOT offered. `status` compares the work tree and
so can run a filter or fsmonitor command named in the repository's own config; it therefore refuses any repository
whose config names one (filter.*, diff.*, core.fsmonitor, include*), and it ignores the user's and the system's
config. `log` and `branch` only read refs.
"""
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gt_file_read as fr  # noqa: E402

VERBS = {
    "log": ["log", "--oneline", "-n", "30", "--no-show-signature", "--no-ext-diff", "--no-textconv"],
    "branch": ["branch", "--list", "-vv"],
    "status": ["status", "--porcelain=v1", "-b", "--untracked-files=normal", "--no-renames"],
}
RISKY = r"^(filter\.|diff\.|core\.fsmonitor|core\.sshcommand|core\.hookspath|include|extensions\.worktreeconfig)"


def main(argv):
    if len(argv) < 2 or argv[0] not in VERBS:
        sys.stderr.write("usage: gt_git_read.py log|branch|status REPO [--max BYTES]\n")
        return 2
    limit = fr.DEFAULT_MAX
    if "--max" in argv:
        i = argv.index("--max")
        limit = fr.clamp(argv[i + 1] if i + 1 < len(argv) else None)
    real, why = fr.allowed(argv[1])
    if why:
        return fr.emit({"ok": False, "error": why})
    if not os.path.isdir(real):
        return fr.emit({"ok": False, "error": "not a folder"})
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_PAGER="cat", GIT_TERMINAL_PROMPT="0")
    if argv[0] == "status":
        try:
            q = subprocess.run(["git", "-C", real, "config", "--local", "--name-only", "--get-regexp", RISKY],
                               capture_output=True, timeout=15, env=dict(env, GIT_CONFIG_GLOBAL=os.devnull,
                                                                           GIT_CONFIG_SYSTEM=os.devnull))
        except (OSError, subprocess.TimeoutExpired) as e:
            return fr.emit({"ok": False, "error": "git did not answer: %s" % type(e).__name__})
        if q.returncode != 1:
            return fr.emit({"ok": False, "error": "status refused: this repository's config names a filter, diff "
                            "driver, fsmonitor or include, which could run a command"})
        env = dict(env, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    cmd = ["git", "-C", real, "-c", "core.fsmonitor=false", "-c", "core.pager=cat", "-c", "log.showSignature=false", "--no-pager"] + VERBS[argv[0]]
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=30, env=env)
    except (OSError, subprocess.TimeoutExpired) as e:
        return fr.emit({"ok": False, "error": "git did not answer: %s" % type(e).__name__})
    text = fr.mask(p.stdout[:limit].decode("utf-8", "replace"))
    return fr.emit({"ok": p.returncode == 0, "path": real, "verb": argv[0], "truncated": len(p.stdout) > limit,
                    "text": text, "error": "" if p.returncode == 0 else fr.mask(p.stderr[:300].decode("utf-8", "replace"))})


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
