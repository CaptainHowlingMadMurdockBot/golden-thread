#!/usr/bin/env python3
"""Run the plugin tests across the worker VMs. vm_suite.py TREE [--workers gtw1,gtw2,gtw3] [--glob 'test_dart*.py'] [--jobs 10] [--timeout 600]
TREE = a golden-thread-plugin folder (contains tests/) inside a git work tree. Sends only the files git tracks under TREE
(`git ls-files`) to ~/wINT/golden-thread-plugin on each worker, splits the test files round-robin, runs each file as
`python3.12 -B FILE`, prints failures and a total. Exit 1 if any file failed. Refuses to send anything if TREE is not in
a git work tree or if tests/ holds a test_*.py file that git does not track."""
import argparse, concurrent.futures as cf, fnmatch, os, subprocess, sys, time
ap = argparse.ArgumentParser()
ap.add_argument("tree"); ap.add_argument("--workers", default="gtw1,gtw2,gtw3"); ap.add_argument("--glob", default="test_*.py")
ap.add_argument("--jobs", type=int, default=10); ap.add_argument("--timeout", type=int, default=600)
a = ap.parse_args()
tree = os.path.realpath(a.tree)
files = sorted(f for f in os.listdir(os.path.join(tree, "tests")) if fnmatch.fnmatch(f, a.glob) and f.startswith("test_"))
workers = a.workers.split(",")
SSH = ["ssh", "-o", "ConnectTimeout=15", "-o", "BatchMode=yes"]
def git_ls(*opts):
    # text mode everywhere; surrogateescape keeps odd file names intact on the way back out to rsync
    try:
        g = subprocess.run(["git", "-C", tree, "ls-files", "-z"] + list(opts),
                           capture_output=True, text=True, errors="surrogateescape")
    except OSError as e:
        sys.exit("cannot run git: %s; nothing sent" % e)
    if g.returncode:
        sys.exit("git ls-files failed in %s (not a git work tree?): %s; nothing sent"
                 % (tree, g.stderr.strip()[-300:]))
    return [p for p in g.stdout.split("\0") if p]
tracked = git_ls()
# ask git itself which files under tests/ it does not track (ignored files included)
untracked = sorted(p for p in git_ls("--others", "--", "tests")
                   if os.path.dirname(p) == "tests" and fnmatch.fnmatch(os.path.basename(p), "test_*.py"))
if untracked:
    sys.exit("not tracked by git: %s; nothing sent" % ", ".join(untracked))
# tracked files deleted from the working tree cannot be sent; leave them out so rsync does not fail on them
listing = "".join(p + "\0" for p in tracked if os.path.lexists(os.path.join(tree, p)))
def sync(w):
    # no --delete: it has no effect with --files-from (no recursion)
    r = subprocess.run(["rsync", "-a", "--files-from=-", "--from0", "-e", "ssh -o BatchMode=yes",
                        tree + "/", w + ":wINT/golden-thread-plugin/"], input=listing, capture_output=True,
                       text=True, errors="surrogateescape")
    return w, r.returncode, r.stderr[-300:]
def run(w, mine):
    envp = "HOME=$HOME/gtw-home " if w == "gtw4" else ""   # gtw4 is the owner's real Mac: tests run with a clean copy of a worker home
    script = ("cd ~/wINT/golden-thread-plugin/tests && printf '%s\\n' " + " ".join(mine) +
              " | " + envp + "xargs -P %d -I{} sh -c 'timeout %d python3.12 -B {} >/tmp/vs_{}.log 2>&1; echo \"{} $?\"'" % (a.jobs, a.timeout))
    r = subprocess.run(SSH + [w, script], capture_output=True, text=True)
    return w, [l.split() for l in r.stdout.splitlines() if l.strip().endswith(tuple("0123456789")) and len(l.split()) == 2]
t0 = time.time()
with cf.ThreadPoolExecutor(len(workers)) as ex:
    for w, rc, err in ex.map(sync, workers):
        if rc: sys.exit("sync to %s failed: %s" % (w, err))
    shards = {w: files[i::len(workers)] for i, w in enumerate(workers)}
    res = list(ex.map(lambda w: run(w, shards[w]), workers))
bad = [(w, f, rc) for w, rows in res for f, rc in rows if rc != "0"]
ran = sum(len(rows) for _, rows in res)
for w, f, rc in sorted(bad, key=lambda x: x[1]): print("FAIL rc=%s %s on %s (log %s:/tmp/vs_%s.log)" % (rc, f, w, w, f))
print("%d of %d files ran, %d failed, %.0f s on %s" % (ran, len(files), len(bad), time.time() - t0, ",".join(workers)))
sys.exit(1 if bad or ran < len(files) else 0)
