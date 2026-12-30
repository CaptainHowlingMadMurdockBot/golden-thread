#!/usr/bin/env python3
"""dart_feed.py ROWS.json --items build.json --tree DIR [--full DIR] [--out DIR] [-j N]: take ledger rows through DART with no model in the calling session.

ROWS.json: [{"id": "A15", "edit": [...], "read": [...]}], paths relative to <tree>/golden-thread-plugin.
A row may add "excerpt": ["PATH=name,name"] to send only those defs/classes of a large file (dart.py --excerpt).
Per row: DART writes the tests (kept as hidden tests, not applied), DART builds against them, DART reviews the
diff, and the patch is applied only on "VERDICT: APPLY". One line per row goes to OUT/results.tsv (OUT is the
rows file's folder unless given). Titles and designs come from --items; a design that list cut short is taken whole
from --full/<ID>.json."""
import argparse
import glob
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

import dart_jobs
import dart_record
import dart_stage_store as stages

TOOLS = os.path.dirname(os.path.abspath(__file__))
HERE = TREE = FULL = ""                # set from the command line
HELD = re.compile(r"result: held for your approval: read (\S+)\.patch then run dart_step\.py --apply (\S+)\.held")
VERDICT = re.compile(r"VERDICT: (APPLY|HOLD)")
ROW_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]*")
SUSPECT = "stopped: suspect the hidden test"


def timeout_record(argv, now=None):
    """A jobs.jsonl-shaped record for a step that timed out (the killed child wrote none)."""
    argv = [str(a) for a in argv]
    name = argv[-1] if argv else ""
    for i, a in enumerate(argv):
        if a in ("build", "review"):
            if i + 1 < len(argv):
                name = argv[i + 1]
            break
    if now is None:
        now = time.time()
    if hasattr(now, "timestamp"):
        now = now.timestamp()
    epoch = int(now)
    return {"at": time.strftime("%Y-%m-%d %H:%M", time.localtime(epoch)), "name": name,
            "job_id": "timeout-%s-%d" % (name, epoch), "result": "stopped: step timed out",
            "category": "timeout", "chain": "feed"}


def log_timeout(argv):
    """Record a timed-out step in the job log and tell the self-repair trigger. Never raises."""
    try:
        import dart_step
        import dart_repair
        rec = timeout_record(argv)
        with open(dart_step.LOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec) + "\n")
        dart_repair.after_job(rec, dart_step.LOG, dart_step.REPAIR_OUT,
                              optimizer=dart_step.OPTIMIZE, registry=dart_step.REGISTRY,
                              **dart_step.repair_kwargs())
    except Exception:                                       # noqa: BLE001 -- must never break the feed
        pass


def hold_record(rid, now=None):
    """A jobs.jsonl-shaped record for a row the reviewer held three times."""
    low = str(rid).lower()
    if now is None:
        now = time.time()
    if hasattr(now, "timestamp"):
        now = now.timestamp()
    epoch = int(now)
    return {"at": time.strftime("%Y-%m-%d %H:%M", time.localtime(epoch)), "name": "row-%s-3" % low,
            "job_id": "hold-%s-%d" % (low, epoch), "result": "stopped: review HOLD three times",
            "category": "review", "chain": "feed"}


def log_hold(rid):
    """Record a row held three times in the job log and tell the self-repair trigger. Never raises."""
    try:
        import dart_step
        import dart_repair
        rec = hold_record(rid)
        with open(dart_step.LOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec) + "\n")
        dart_repair.after_job(rec, dart_step.LOG, dart_step.REPAIR_OUT,
                              optimizer=dart_step.OPTIMIZE, registry=dart_step.REGISTRY,
                              **dart_step.repair_kwargs())
    except Exception:                                       # noqa: BLE001 -- must never break the feed
        pass


def run(argv, log, timeout=3600):
    """-> (exit code, stdout, stderr)."""
    timed_out = False
    try:
        p = subprocess.run(argv, cwd=TOOLS, capture_output=True, text=True, errors="replace", timeout=timeout)
        got = p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        got = -1, "", "timed out"
        timed_out = True
    with open(log, "a", encoding="utf-8") as fh:
        fh.write("$ %s\n%s%s\nexit %d\n" % (" ".join(argv[2:5]), got[1], got[2], got[0]))
    if timed_out:
        log_timeout(argv)
    return got


def held_result(rc, stdout):
    """(patch, held) only from a successful run that announced exactly one hold, as its own line."""
    found = [m for m in map(HELD.fullmatch, stdout.splitlines()) if m]
    if rc or len(found) != 1 or found[0].group(1) != found[0].group(2):
        return None
    return found[0].group(1) + ".patch", found[0].group(2) + ".held"


def verdict(rc, stdout):
    """"APPLY" or "HOLD" only when the review ran and its last line is its one verdict; else ""."""
    lines = [l.strip() for l in stdout.splitlines() if l.strip()]
    found = [m.group(1) for m in map(VERDICT.fullmatch, lines) if m]
    if rc or len(found) != 1 or not VERDICT.fullmatch(lines[-1]):
        return ""
    return found[0]


SCAN_REFUSED = "the secrets scan hit the packet"


def signoff_request(held):
    """Ask for the owner's sign-off on the held change's files (gt_farm_secrets.py request: it reads no file and shows
    no line) -> the command the owner runs in their own terminal, or why none could be made. Never signs anything."""
    try:
        with open(os.path.join(held, "meta.json"), encoding="utf-8") as fh:
            changed = json.load(fh).get("changed", [])
        files = [os.path.join(held, "trial", rel) for rel in changed if os.path.isfile(os.path.join(held, "trial", rel))]
        if not files:
            return "no changed file to request a sign-off for"
        import dart_step
        script = os.path.join(dart_step.FARM, "gt_farm_secrets.py")
        p = subprocess.run([sys.executable, "-B", script, "request", *files], capture_output=True, text=True, timeout=60)
        for line in p.stdout.splitlines():
            if line.startswith("python3 -I ") and " accept " in line:
                return "owner runs: " + line.strip()
        return "the sign-off request gave no command (exit %d)" % p.returncode
    except Exception as e:                                  # noqa: BLE001 -- a hint for the owner, never a reason to crash
        return "the sign-off request failed (%s)" % type(e).__name__


def digest(patch, held):
    """One hash of the patch and everything apply reads from the hold; None when they are not one change."""
    try:
        with open(os.path.join(held, "meta.json"), encoding="utf-8") as fh:
            if json.load(fh).get("patch") != patch:
                return None
        h = hashlib.sha256()
        files = [os.path.join(top, n) for top, _, names in os.walk(held) for n in names]
        for path in [patch] + sorted(files):
            with open(path, "rb") as fh:
                data = fh.read()
            h.update(("%s\0%d\0" % (path, len(data))).encode("utf-8") + data)
        return h.hexdigest()
    except (OSError, ValueError):
        return None


def why(out):
    lines = [l.strip() for l in out.splitlines() if l.startswith(("result:", "refused", "  stopped"))]
    return (lines[-1] if lines else (out.strip().splitlines() or ["no output"])[-1])[:240]


def held_out_errors(out):
    """The held-out error strings from the verdict files of the job that `out` names; [] when none can be read."""
    jobs = re.findall(r"(?m)^job ([A-Za-z0-9][A-Za-z0-9_.-]*)$", out)
    if not jobs:
        return []
    job = jobs[0]
    replies = os.path.join(dart_jobs.ROOT, job, "replies")
    errors = []
    for path in sorted(glob.glob(os.path.join(glob.escape(replies), "*.verdict"))):
        try:
            with open(path, encoding="utf-8") as fh:
                error = json.load(fh)["one"]["held_out"]["error"]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if error:
            errors.append(str(error))
    return errors


def new_file(patch, rel):
    """The whole of `rel` as the patch creates it, or "" when the patch does anything but create it."""
    out, state = [], ""
    with open(patch, encoding="utf-8", newline="") as fh:
        for line in fh.read().split("\n"):
            if line.startswith("diff --git "):
                if state == "body":
                    break
                state = "head" if line.endswith("/" + rel) else ""
            elif state == "head":
                if line.startswith("new file mode "):
                    state = "new"
                elif line.startswith("@@"):
                    return ""                      # a change to a file that exists
            elif state == "new" and line.startswith("@@"):
                state = "body"
            elif state == "body":
                if line.startswith("+"):
                    out.append(line[1:] + "\n")
                elif line.startswith("\\") and out:
                    out[-1] = out[-1][:-1]
                elif line and not line.startswith("@@"):
                    return ""
    return "".join(out)


def plug():
    """Where job paths start: the plugin folder, or the tree itself for a flat repo such as tools."""
    sub = os.path.join(TREE, "golden-thread-plugin")
    return sub if os.path.isdir(sub) else TREE


def dart(name, brief, edit, read, tests, log, *extra, net=False):
    argv = [sys.executable, "-B", os.path.join(TOOLS, "dart.py"), "build", name, "--tree", TREE,
            "--brief-file", brief, "--edit", *edit, "--tests", *tests, "--hold",
            "--reuses", "none: the backlog list holds this as not built", *extra]
    if net:                                      # a row with "test_net": true: its tests start a stand-in server
        argv.append("--test-net")
    if read:
        argv += ["--read", *read]
    rc, out, err = run(argv, log)
    return held_result(rc, out), out + err


def test_author(held_dir):
    """The engine a held test's message names as its builder, or "" when none can be read."""
    try:
        with open(os.path.join(held_dir, "meta.json"), encoding="utf-8") as fh:
            msg = json.load(fh)["msg"]
        match = re.search(r"(?m)^Built by (.+?) \(picked by DART\)", msg)
        if not match:
            return ""
        name = match.group(1)
        if name.startswith("who's next: "):
            name = name[len("who's next: "):]
        name = name.split()[0]
        return name if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,79}", name) else ""
    except (OSError, ValueError, TypeError, KeyError, IndexError, RecursionError):
        return ""


def full_design(item):
    """build.json's designs were cut at 500 characters by the sweep: take the whole one from the ledger check, and
    refuse a cut one rather than send half a spec."""
    short = item["design"]
    if len(short) < 500:
        return short
    try:
        with open(os.path.join(FULL, item["id"] + ".json"), encoding="utf-8") as fh:
            whole = json.load(fh).get("design") or ""
    except (OSError, ValueError):
        whole = ""
    return whole if whole.startswith(short[:480]) else None


def note_review(held, said):
    if said == "APPLY":
        record_next(held[1], "accepted")
    elif said == "HOLD":
        record_next(held[1], "rejected")


TEST_RULES = ("The tests run in a sandbox with a fake home folder: there is NO farm install, NO secrets scanner, "
              "NO git identity and NO network. A test must never let code run that needs them: patch such functions "
              "on the module under test with unittest.mock, and say which in a comment. Use a real temporary git "
              "repository only for HEAD ids and diffs. Every assertion must be required by the spec text above: if "
              "the spec does not say a message, a count or an order, do not assert it. Assert exact strings only "
              "where the spec quotes them.")


def test_head(module):
    """The head of the tests brief: the generic head, then the sandbox rules."""
    return ("Write ONLY the tests for the change below, in tests/%s.py, with unittest. They must "
            "fail on the present code for the reason the change fixes, and pass once it is built. Do not "
            "write the change. Never start a server or reach the network.\n\n" % module) + TEST_RULES


def check_packet(spec, source):
    """The review packet that checks a written test against its spec."""
    return ("# Check a hidden test against its spec\n\n"
            "Reply with one line per problem, then a last line that is exactly VERDICT: OK or VERDICT: FIX. "
            "A problem is: an assertion the spec does not require; an assertion the spec contradicts; a test that "
            "needs the farm install, the secrets scanner, git identity or network to run; a spec case with no "
            "test.\n\n## Spec\n%s\n## Test\n````\n%s\n````\n" % (spec, source))


def check_verdict(text):
    """"OK", "FIX" or "" from the last non-blank line of `text`."""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    if lines and lines[-1] == "VERDICT: OK":
        return "OK"
    if lines and lines[-1] == "VERDICT: FIX":
        return "FIX"
    return ""


def hold_decision(findings_text, held_dir, holds):
    """-> (action, why) from the farm hold policy for a build whose tests passed. Never raises."""
    try:
        with open(os.path.join(held_dir, "meta.json"), encoding="utf-8") as fh:
            changed = json.load(fh).get("changed", [])
        if not isinstance(changed, list):
            changed = []
        changed = [c for c in changed if isinstance(c, str)]
    except Exception:                                       # noqa: BLE001 -- never raises
        return "owner", "the hold record could not be read"
    try:
        import importlib.util
        plugin = os.path.dirname(os.path.dirname(os.path.dirname(TOOLS)))
        found = sorted(glob.glob(os.path.join(plugin, "golden-thread-farm", "*", "scripts",
                                              "gt_farm_dart_policy.py")))
        if not found:
            return "owner", "the hold policy could not be loaded"
        spec = importlib.util.spec_from_file_location("gt_farm_dart_policy", found[-1])
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        classify = mod.classify_hold
    except Exception:                                       # noqa: BLE001 -- never raises
        return "owner", "the hold policy could not be loaded"
    try:
        text = findings_text if isinstance(findings_text, str) else ""
        findings = [l.strip() for l in text.splitlines() if l.strip()]
        result = classify(findings, changed, True, holds)
        if isinstance(result, dict) and "action" in result and "why" in result:
            return result["action"], result["why"]
    except Exception:                                       # noqa: BLE001 -- never raises
        pass
    return "owner", "the hold policy gave no answer"


def record_build(key, commit):
    """One ledger row for a committed workflow job, and its record stage. The commit stands either way."""
    if not stages.required(key):
        return
    try:
        written = dart_record.append(os.path.join(dart_jobs.state_dir(), "builds.tsv"), key, commit, stages.results(key))
    except Exception:                                       # noqa: BLE001 -- the ledger never undoes a commit
        written = False
    stages.note(key, "record", written)


def one(row, item):
    rid = row["id"]
    key = stages.key(rid)
    try:
        stages.reset(key, "tests")                          # an earlier try's results do not count
    except (OSError, ValueError):
        pass
    os.makedirs(os.path.join(HERE, "feed"), exist_ok=True)
    d = tempfile.mkdtemp(prefix=rid + "-", dir=os.path.join(HERE, "feed"))      # this run's own
    hidden = os.path.join(d, "hidden")
    os.makedirs(hidden)
    log = os.path.join(d, "log.txt")
    module = "test_row_%s" % rid.lower()
    design = full_design(item)
    if design is None:
        stages.note(key, "tests", False, "no whole design")
        return rid, "no-spec", "the design is cut at 500 characters and the full one was not found"
    spec = "%s\n\n%s\n" % (item["title"], design)
    briefs = {}
    for kind, head in (("tests", test_head(module) + "\n\n"),
                       ("build", "Make this change. Change nothing else.\n\n")):
        briefs[kind] = os.path.join(d, kind + ".md")
        with open(briefs[kind], "w", encoding="utf-8") as fh:
            fh.write(head + spec)
    rel = "tests/%s.py" % module
    cut = ["--excerpt", *row["excerpt"]] if row.get("excerpt") else []
    claude = ("--claude-first",) if row.get("claude_first") is True else ()   # Claude's one turn first: hosted engines paused
    reads = [f for f in row["edit"] + row.get("read", []) if os.path.isfile(os.path.join(plug(), f))]
    held, out = dart("row-%s-tests" % rid.lower(), briefs["tests"], [rel], reads,
                     [module], log, "--write-tests", *cut, *claude)
    if not held:
        stages.note(key, "tests", False, why(out))
        return rid, "no-tests", why(out)
    source = new_file(held[0], rel)
    if not source:
        stages.note(key, "tests", False, "no test file")
        return rid, "no-tests", "the held patch does not create %s" % rel
    authors = []                                # the engines that wrote a test taken: none of them builds
    author = test_author(held[1])
    if author:
        authors.append(author)
    with open(os.path.join(hidden, module + ".py"), "w", encoding="utf-8") as fh:
        fh.write(source)
    stages.note(key, "tests", True)
    checked = False
    if not checked:                            # one check of the written test against the spec, never blocking
        checked = True
        try:
            check_file = os.path.join(d, "check.md")
            with open(check_file, "w", encoding="utf-8") as fh:
                fh.write(check_packet(spec, source))
            rc_c, out_c, _ = run([sys.executable, "-B", os.path.join(TOOLS, "dart.py"), "review", check_file], log)
            if not rc_c and check_verdict(out_c) == "FIX":
                with open(briefs["tests"], encoding="utf-8") as fh:
                    tests_brief_c = fh.read()
                retry_c = os.path.join(d, "tests-check.md")
                with open(retry_c, "w", encoding="utf-8") as fh:
                    fh.write("%s\nA reviewer checked the previous test against the spec and listed problems. "
                             "If a problem listed is real, fix the test; if it is not, send the test unchanged.\n"
                             "## Previous test\n%s\n## What failed\n%s\n" % (tests_brief_c, source, out_c))
                held_c, _ = dart("row-%s-tests-check" % rid.lower(), retry_c, [rel], reads,
                                 [module], log, "--write-tests", *cut, *claude)
                again_c = new_file(held_c[0], rel) if held_c else ""
                if again_c:
                    source = again_c
                    author_c = test_author(held_c[1])
                    if author_c and author_c not in authors:
                        authors.append(author_c)
                    with open(os.path.join(hidden, module + ".py"), "w", encoding="utf-8") as fh:
                        fh.write(source)
        except Exception:                                   # noqa: BLE001 -- the check never stops the build
            pass
    scope = ("This job may change only: %s. Parts of the spec that need other files are separate jobs; do not "
             "fail the review for their absence." % ", ".join(row["edit"]))
    with open(briefs["build"], encoding="utf-8") as fh:
        base_brief = fh.read() + "\n" + scope + "\n"
    found, diff, holds = "", "", 0
    attempt, limit, rewritten = 0, 6, False
    while attempt < limit:                     # three reviews, and rebuilds when another row moved the branch
        attempt += 1
        with open(briefs["build"], "w", encoding="utf-8") as fh:
            fh.write(base_brief)
            if found:
                fh.write("\nA reviewer refused the last attempt. Keep what was right and fix every finding.\n"
                         "## Findings\n%s\n## Last attempt\n%s" % (found, diff))
        held, out = dart("row-%s-%d" % (rid.lower(), attempt), briefs["build"], row["edit"], row.get("read", []),
                         [module], log, "--hidden", hidden, *cut,
                         *(arg for name in authors for arg in ("--not-engine", name)),
                         *claude, net=bool(row.get("test_net")))
        if not held:
            reason = why(out)
            stages.note(key, "hidden-tests" if SUSPECT in out else "build", False, reason)
            if SUSPECT not in out:
                return rid, "not-built", reason
            if rewritten:
                return rid, "not-built", "after one test rewrite: %s" % reason
            rewritten = True
            results = [l.strip() for l in out.splitlines() if l.startswith("result:")]
            failed = held_out_errors(out) or [results[-1] if results else reason]
            with open(briefs["tests"], encoding="utf-8") as fh:
                tests_brief = fh.read()
            retry = os.path.join(d, "tests2.md")
            with open(retry, "w", encoding="utf-8") as fh:
                fh.write("%s\nThe previous test failed against two independent implementations. If the test is wrong "
                         "or the spec reads two ways, fix the test to follow the spec. If the test is right, send it "
                         "unchanged.\n## Previous test\n%s\n## What failed\n%s\n"
                         % (tests_brief, source, "\n".join(failed)))
            held, _ = dart("row-%s-tests2" % rid.lower(), retry, [rel], reads,
                           [module], log, "--write-tests", *cut, *claude)
            again = new_file(held[0], rel) if held else ""
            if not again:
                return rid, "not-built", reason
            source = again
            author = test_author(held[1])
            if author and author not in authors:
                authors.append(author)
            with open(os.path.join(hidden, module + ".py"), "w", encoding="utf-8") as fh:
                fh.write(source)
            limit += 1
            continue
        try:
            stages.reset(key, "build")
        except (OSError, ValueError):
            pass
        stages.note(key, "build", True)
        stages.note(key, "hidden-tests", True)              # a change is held only after they passed on it
        packet = os.path.join(d, "review-%d.md" % attempt)
        seen = digest(*held)
        if seen is None:
            record_next(held[1], "needs you")
            return rid, "held", "the patch and the hold do not match: %s" % held[1]
        with open(held[0], encoding="utf-8") as fh:
            diff = fh.read()
        if digest(*held) != seen:                   # what is reviewed is what was hashed
            record_next(held[1], "needs you")
            return rid, "held", "the change moved while it was read: %s" % held[1]
        with open(packet, "w", encoding="utf-8") as fh:
            fh.write("Review this change. Look for: a behaviour it gets wrong or leaves out against the spec, a way "
                     "it weakens a check, tests that would pass without the change. %s The diff also adds %s: it is this job's "
                     "test and is committed with the change, so it is in scope. End with exactly one line: "
                     "'VERDICT: APPLY' if it is safe to commit as it is, else 'VERDICT: HOLD' with the reason "
                     "above. You have no tools and cannot run anything: judge from the text below only, and do not try to call a tool.\n\n## Spec\n%s\n## Hidden test that ran (%s)\n%s\n## Diff\n%s" % (scope, rel, spec, rel, source, diff))
        record_next(held[1], "in review")
        rc, found, err = run([sys.executable, "-B", os.path.join(TOOLS, "dart.py"), "review", packet], log)
        said = verdict(rc, found)
        if not said and SCAN_REFUSED in found + err:    # the packet holds lines only the owner can accept: ask, do not retry
            record_next(held[1], "needs you")
            stages.note(key, "review", False, SCAN_REFUSED)
            return rid, "held", "review refused by the secrets scan; %s: %s" % (signoff_request(held[1]), held[1])
        if not said:                    # the first reviewer gave nothing (its plan is used up, or it failed): the other maker
            rc, found, _ = run([sys.executable, "-B", os.path.join(TOOLS, "dart.py"), "review", packet,
                                "--model", "opus"], log)
            said = verdict(rc, found)
        if not said:
            record_next(held[1], "needs you")
            stages.note(key, "review", False, "no verdict")
            return rid, "held", "review gave no verdict: %s" % held[1]
        note_review(held, said)
        hold_apply = False
        if said == "HOLD" and holds == 2:           # this is the third HOLD: the hold policy may allow the apply
            hold_apply = hold_decision(found, held[1], holds + 1)[0] == "apply"
            if hold_apply:
                holds += 1
        stages.note(key, "review", said == "APPLY" or hold_apply, "row-%s-%d" % (rid.lower(), attempt))
        if said == "HOLD" and not hold_apply:
            holds += 1
            if holds == 3:
                record_next(held[1], "needs you")
                log_hold(rid)
                return rid, "held", "review HOLD three times: %s" % held[1]
            if attempt < limit:                     # another build follows: the test writer sees the findings too
                with open(briefs["tests"], encoding="utf-8") as fh:
                    tests_brief = fh.read()
                again_brief = os.path.join(d, "tests-r%d.md" % holds)
                with open(again_brief, "w", encoding="utf-8") as fh:
                    fh.write("%s\nA reviewer refused the change built against the current test. Change the test only "
                             "where a finding shows a gap or a wrong assertion, otherwise send it unchanged.\n"
                             "## Findings\n%s\n## Current test\n%s\n" % (tests_brief, found, source))
                retest, _ = dart("row-%s-tests-r%d" % (rid.lower(), holds), again_brief, [rel], reads,
                                 [module], log, "--write-tests", *cut, *claude)
                again = new_file(retest[0], rel) if retest else ""
                if again:
                    source = again
                    author = test_author(retest[1])
                    if author and author not in authors:
                        authors.append(author)
                    with open(os.path.join(hidden, module + ".py"), "w", encoding="utf-8") as fh:
                        fh.write(source)
            continue
        if digest(*held) != seen:
            record_next(held[1], "needs you")
            stages.note(key, "review", False, "the change moved while it was reviewed")
            return rid, "held", "the change moved while it was reviewed: %s" % held[1]
        rc, out, err = run([sys.executable, "-B", os.path.join(TOOLS, "dart_step.py"), "--apply", held[1]], log)
        done = re.search(r"(?m)^result: committed ([0-9a-f]{7,40})"
                         r"(?: \(branch had moved; tests (?:ran on the older base|rerun on the new HEAD)\))?$", out)
        if not rc and done:
            record_build(key, done.group(1))
            return rid, "committed", done.group(1)
        if "HEAD moved since the job started" not in out + err and "on the moved branch" not in out + err:
            record_next(held[1], "needs you")
            return rid, "held", "%s: %s" % (why(out + err), held[1])
        found = ""                                  # another commit landed first: build again on it
    record_next(held[1], "needs you")
    return rid, "held", "the branch kept moving: %s" % held[1]


def next_file():
    """Where the next-step log is, looked up at each call."""
    return os.path.join(dart_jobs.state_dir(), "next.jsonl")


def record_next(held, label):
    """Append one line to the next-step log: the hold's folder name and its label."""
    path = next_file()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"held": os.path.basename(held.rstrip(os.sep)), "next": label}) + "\n")
    except OSError:
        return None


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("rows")
    ap.add_argument("--items", required=True, help="JSON list of {id, title, design}")
    ap.add_argument("--tree", required=True)
    ap.add_argument("--full", default="", help="folder of <ID>.json files holding designs the list cut")
    ap.add_argument("--out", default="", help="where results.tsv and each row's folder go")
    ap.add_argument("-j", type=int, default=3)
    a = ap.parse_args(argv)
    global HERE, TREE, FULL
    TREE, FULL = os.path.abspath(a.tree), a.full
    HERE = os.path.abspath(a.out or os.path.dirname(os.path.abspath(a.rows)))
    with open(a.items, encoding="utf-8") as fh:
        items = {r["id"]: r for r in json.load(fh)}
    with open(a.rows, encoding="utf-8") as fh:
        rows = json.load(fh)
    ids = [r["id"] for r in rows]
    if not all(isinstance(i, str) and ROW_ID.fullmatch(i) for i in ids):
        ap.error("a row id is letters, digits, dots and hyphens")
    if len(ids) != len(set(ids)):
        ap.error("a row id is listed twice")
    with ThreadPoolExecutor(a.j) as ex:
        for rid, state, note in ex.map(lambda r: one(r, items[r["id"]]), rows):
            line = "%s\t%s\t%s" % (rid, state, note)
            print(line, flush=True)
            with open(os.path.join(HERE, "results.tsv"), "a", encoding="utf-8") as fh:
                fh.write(line + "\n")


if __name__ == "__main__":
    main()
