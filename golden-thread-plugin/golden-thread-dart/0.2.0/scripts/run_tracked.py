#!/usr/bin/env python3
"""run_tracked.py TITLE OUTFILE -- COMMAND...   Run a build as THIS process's child (so it stays under the Claude session in
the process panel), register it as a console job, and mark the job done or failed from the run's last result line."""
import os, subprocess, sys, re, contextlib, io, json, argparse
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import job_track as T
J = T.J
title, out = sys.argv[1], sys.argv[2]
cmd = sys.argv[sys.argv.index("--") + 1:]
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    J.cmd_new(argparse.Namespace(project="golden-thread", text="DART build: %s (run output %s)" % (title, out)))
job_id = int(re.search(r"job (\d+)", buf.getvalue()).group(1))
jd = J.get_root() / str(job_id)
st = json.load(open(jd / "status.json")); st["worker"] = "dart"
T.move(jd, st, "planning", "DART build started"); T.move(jd, st, "building", "DART build running: " + title)
print("job %d registered for %s" % (job_id, title), flush=True)
with open(out, "w") as fh:
    rc = subprocess.call(cmd, stdout=fh, stderr=subprocess.STDOUT)
text = open(out, errors="replace").read()
lines = [l for l in text.splitlines() if "\t" in l]
last = lines[-1] if lines else "exit %d, no result line" % rc
T.move(jd, st, "validating", "build ended; reading the result")
T.move(jd, st, "done" if "\tcommitted\t" in last else "failed", last.replace("\t", " "))
(jd / "result.md").write_text(text[-4000:], encoding="utf-8")
print(open(out, errors="replace").read()[-1500:])
