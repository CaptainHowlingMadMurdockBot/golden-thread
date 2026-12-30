#!/usr/bin/env python3
"""Lint a brief, then queue the build on dartq. usage: launch_item.py TITLE BRIEF LOCK EDIT [--read F] [--excerpt P=a-b,c-d] [--after TITLE[,TITLE]]
The lint runs first: a brief with findings is never queued (R47b is waived when --excerpt is given)."""
import subprocess, sys, os, re
HERE = os.path.dirname(os.path.realpath(__file__))
TOOLS = HERE
RUNS = os.environ.get("DART_RUNS")
if not RUNS:
    scratch = os.path.expanduser("~/.gt-scratch")
    RUNS = scratch if os.path.isdir(scratch) else os.path.expanduser("~/.claude/golden-thread/state/dart/runs")
os.makedirs(RUNS, exist_ok=True)
TREE = os.environ.get("DART_TREE") or os.getcwd()
title, brief, lock, edit, *rest = sys.argv[1:]
after = None
cleaned = []
i = 0
while i < len(rest):
    if rest[i] == "--after":
        if i + 1 == len(rest):
            print("NOT QUEUED: --after needs titles"); sys.exit(1)
        if after is None:
            after = rest[i + 1]
        i += 2
    else:
        cleaned.append(rest[i])
        i += 1
rest = cleaned
brief = os.path.abspath(brief)          # the job runs from another folder: a relative path became the design text (R68)
if not os.path.isfile(brief):
    print("NOT QUEUED: brief file not found: " + brief); sys.exit(1)
reads = [rest[i + 1] for i, x in enumerate(rest) if x == "--read"]
excerpt = "--excerpt" in rest
# the job looks for tests/test_row_<title>: a brief that names another module is refused after a wasted round (2026-12-21)
m = re.search(r"module (test_row_\w+)", open(brief, encoding="utf-8").read())
if m and m.group(1) != "test_row_" + re.sub(r"\W+", "", title).lower():
    print("NOT QUEUED: the brief names module %s but the job title is %r; the title must be %s" %
          (m.group(1), title, m.group(1)[len("test_row_"):])); sys.exit(1)
lint = subprocess.run([sys.executable, "-B", TOOLS + "/lint_brief.py", brief] + sum([["--read", r] for r in reads], []),
                      capture_output=True, text=True)
lines = [l for l in lint.stdout.splitlines() if l != "brief ok" and not (excerpt and l.startswith("R47b"))]
if lines:
    print("NOT QUEUED, fix the brief:\n" + "\n".join(lines)); sys.exit(1)
# R91 (R45 family): every Class.method the brief's Build section names must have its whole signature inside --excerpt,
# or the builder cannot write a SEARCH block for it and no reply can pass
import ast
build = re.search(r"^## Build.*?(?=^## |\Z)", open(brief, encoding="utf-8").read(), re.M | re.S)
hidden = []
for spec in [rest[i + 1] for i, x in enumerate(rest) if x == "--excerpt"]:
    path, ranges = spec.split("=", 1)
    src = os.path.join(TREE, "golden-thread-plugin", path)
    if not (build and path.endswith(".py") and os.path.isfile(src)):
        continue
    sent = set()
    for r in ranges.split(","):
        a, _, b = r.partition("-")
        sent.update(range(int(a), int(b or a) + 1))
    for c in ast.parse(open(src, encoding="utf-8").read()).body:
        for f in (c.body if isinstance(c, ast.ClassDef) else []):
            if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)) and \
                    re.search(r"(?<!\w)%s\.%s(?!\w)" % (c.name, f.name), build.group(0)):
                if not set(range(f.lineno, f.body[0].lineno)) <= sent:
                    hidden.append("%s %s.%s: add %d-%d" % (path, c.name, f.name, f.lineno, f.body[0].lineno))
if hidden:
    print("NOT QUEUED, --excerpt hides a signature the brief changes:\n" + "\n".join(hidden)); sys.exit(1)
out = RUNS + "/run-" + re.sub(r"\W+", "-", title).lower() + ".out"
cmd = [sys.executable, "-B", TOOLS + "/dartq.py", "submit", title, out, "--lock", lock, "--cwd",
       HERE] + (["--after", after] if after else []) + ["--", sys.executable, "-B", "dart_item.py", "--title", title,
       "--design", brief, "--tree", TREE, "--edit", edit] + rest
sys.exit(subprocess.run(cmd).returncode)
