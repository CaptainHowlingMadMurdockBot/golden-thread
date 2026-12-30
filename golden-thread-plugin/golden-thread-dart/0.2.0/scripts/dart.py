#!/usr/bin/env python3
"""dart.py: the build and review actions. Sending to DART IS how something gets built here (owner 2026-12-01).

  dart.py build NAME --brief-file F --edit PATH... --tests test_x... [--read PATH...] [--hidden DIR]
                [--tree DIR] [--check] [--hold] [--test-net] [--passes-before] [--claude-first] [--write-tests]
                --prior-work REPORT [--reuses TEXT]   (refused without a fresh prior_work.py report)
      (every pass is held, with or without --hold: nothing is committed until you read the patch and run
       dart_step.py --apply HELD)
      Writes the job file and runs dart_step.py on it: DART picks the engine, the tests judge the copy, a pass is
      held, then committed on the tree's build/ branch when applied. Paths are relative to <tree>/golden-thread-plugin.
      --claude-first moves Claude's one turn from last to first. Claude uses the release checks a hosted send shares
      (stop and lockdown, open farm period, level and class cap, never-send, secrets, private data) but not LOTR unlock
      or the signed engine-row checks (Claude has no row); level 2 goes on the owner's separate ruling for Claude plus
      an open period. When a check or the weekly pacing line says no, or Claude does not answer, the normal engine order
      runs, with no Claude turn at its end, and the job's events say why. A restart never sends that turn again.
      --write-tests marks a job that writes tests, which must fail on the unchanged code; dart_step grades it with
      dart_write and holds it.
      --remove-test names a test a test-writing job removes on purpose, as <module>:<Class>.<test_method>.
      --direct REASON builds a job that did not come from a workflow while the 'workflow-only' switch is on (the
      file 'workflow-only' in the DART state folder, first word 'on'; off by default). The time, job name and reason
      are appended to direct-builds.jsonl there. --check, package-check and review are never refused by the switch.
  dart.py build|package-check --job KEY [ROW] [--check] [--rounds N] [--claude-first]
      The row (the first one not applied when none is named), its brief and the tree come from the Build's plan.json,
      and dart_gate must admit it. A row being rebuilt after a review gets the findings at the end of its brief
      (briefs/.ROW.rebuild.txt in the Build's folder).
  dart.py package-check NAME ...same arguments as build...
      Lists every reason dart.py's admission would refuse the package, all at once, and sends nothing.
      (dart_step.py's own refusals, such as tests that cannot run in its sandbox, are not covered.)
  dart.py types --tree DIR [--base REF] [--replay]   (report only)
  dart.py review PACKET [--model gpt-6.2-sol]
      Sends one review packet (a diff plus what to look for) after the farm's secrets scan; the reply is printed and
      kept beside the packet as PACKET.reply.json.
  dart.py review --job KEY --design [--model M]
      Sends the Build's skeleton and design to a model from a maker other than the design's author, and writes
      design-review.json from its verdict.
  dart.py review --job KEY --patch [ROW] [--model M]
      Sends a held run (the row named, else the first waiting for review) to a model from a maker other than its
      builder, and writes reviews/<job_id>.json from the verdict.
"""
import argparse
import glob
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.expanduser("~")
JOBS_DIR = os.path.join(HOME, ".gt-scratch/keep/dart/jobs")
DART_MAP = os.path.join(HOME, ".claude/golden-thread/dart-map.json")
MAX_PACKET = 200 * 1024
CLAUDE_MODELS = ("opus", "sonnet", "fable")   # send() runs these on Claude
GPT_MODELS = ("gpt-6.2-sol",)                 # the other reviewer names known; send() runs them through ChatGPT
OTHER_MAKERS = ("gem", "google", "minimax", "qwen", "deepseek", "llama", "mistral", "nemotron", "nvidia",
                "glm", "kimi", "grok")

REVIEW_HEADER = ("Review this change. Put your verdict alone on the first line, exactly one of: approve, "
                 "approve with changes, reject. Then give each finding with its file, its line and the input "
                 "that shows it. Last, under the heading 'Noticed outside the change', list anything you saw "
                 "that this change does not touch.\n\n")


def patch_packet(brief, patch_text, tests, changed, base_dir, accepted=""):
    limit = MAX_PACKET - 4096
    refusal = "the change is too big to review in one packet: split the row"
    out = (REVIEW_HEADER + "## Brief\n" + brief.rstrip("\n") + "\n\n## Patch\n" +
           patch_text.rstrip("\n") + "\n")
    if accepted.strip():
        out += "\n## Accepted findings\n" + accepted.rstrip("\n") + "\n"

    for rel in changed:
        if not os.path.isfile(os.path.join(base_dir, rel)):
            out += "new file, no base text: %s\n" % rel

    if len(out.encode("utf-8")) > limit:
        return "", refusal

    parts = [("Test module " + label, text) for label, text in tests]
    for rel in changed:
        path = os.path.join(base_dir, rel)
        if os.path.isfile(path):
            with open(path, encoding="utf-8", errors="replace") as f:
                parts.append(("Before the change: " + rel, f.read()))

    left_out = []
    for name, body in sorted(parts, key=lambda p: (len(p[1].encode("utf-8")), p[0])):
        piece = "\n## " + name + "\n" + body.rstrip("\n") + "\n"
        if len((out + piece).encode("utf-8")) <= limit:
            out += piece
        else:
            left_out.append(name)
    for name in left_out:
        out += "left out for size: %s\n" % name

    if len(out.encode("utf-8")) > MAX_PACKET:
        return "", refusal
    return out, ""


def base_dir(tree):
    """Where job paths start: <tree>/golden-thread-plugin, or the tree itself for a flat repo (tools): no entry
    of that name and a tests/ that is a real folder, not a link out of the tree."""
    gt = os.path.join(tree, "golden-thread-plugin")
    tests = os.path.join(tree, "tests")
    flat = not os.path.lexists(gt) and os.path.isdir(tests) and not os.path.islink(tests)
    return tree if flat else gt


def job_path(tree, p):
    """`p` without a leading golden-thread-plugin/, which means something only in the plugin layout."""
    lead = "golden-thread-plugin/"
    tree = os.path.expanduser(tree or "")
    return p[len(lead):] if p.startswith(lead) and base_dir(tree) != tree else p


def behavior_gaps(tree, edits, tests, behavior):
    if not behavior or not behavior.strip():
        sys.exit("refused: --changes-behavior must not be empty")
    if not tree:
        sys.exit("refused: --changes-behavior requires --tree")
    sys.path.insert(0, HERE)
    import affected_tests
    plugin = base_dir(tree)
    found = affected_tests.find(os.path.join(plugin, "tests"),
                                [os.path.join(plugin, edit) for edit in edits], behavior)
    test_modules = {os.path.splitext(os.path.basename(t))[0] for t in tests}
    return [path for path in found
            if os.path.splitext(os.path.basename(path))[0] not in test_modules]


def earlier_job(short, project):
    """True when dart_jobs.ROOT holds a job folder of `short` (SHORT.<hex>, SHORT-t.<hex> or row-SHORT-<anything>.<hex>)
    whose job.json is of `project`. Anything unreadable means no."""
    try:
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        import dart_jobs
        root = str(dart_jobs.ROOT)
        wanted = re.compile(r"(?:%s(?:-t)?|row-%s-.+)\.[0-9a-f]+" % (re.escape(short), re.escape(short)))
        for entry in sorted(os.listdir(root)):
            if not wanted.fullmatch(entry):
                continue
            try:
                with open(os.path.join(root, entry, "job.json"), encoding="utf-8") as f:
                    saved = json.load(f)
            except (OSError, ValueError):
                continue
            if not isinstance(saved, dict):
                continue
            theirs = saved.get("project")
            if theirs is None or (isinstance(theirs, str) and not theirs.strip()):
                theirs = "golden-thread"
            if theirs == project:
                return True
    except Exception:                                # noqa: BLE001 -- unreadable means no
        pass
    return False


def item_of(name, project):
    """The item a job named `name` builds: without a leading "row-", without one ending "-t", "-tests", "-tests<digits>"
    or "-<digits>", and without glued ending digits when an earlier job of the shorter name exists for `project`.
    Never raises and never returns ""."""
    try:
        item = name
        if item.startswith("row-") and len(item) > 4:
            item = item[4:]
        match = re.fullmatch(r"(.+?)-(?:t|tests[0-9]*|[0-9]+)", item)
        if match:
            item = match.group(1)
        match = re.fullmatch(r"(.*[A-Za-z])[0-9]+", item)
        if match and earlier_job(match.group(1), project):
            item = match.group(1)
        return item or name or "item"
    except Exception:                                # noqa: BLE001 -- the name itself is always an answer
        return name if isinstance(name, str) and name else "item"


def job_file(a, folder=JOBS_DIR):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,60}", a.name):
        sys.exit("refused: a job name is letters, digits, dots and hyphens")
    project = getattr(a, "project", None)
    if project is None or (isinstance(project, str) and not project.strip()):
        project = "golden-thread"
    if not isinstance(project, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,59}", project):
        sys.exit("refused: --project must start with a letter or digit and contain at most 60 letters, digits, "
                 "dots, hyphens and underscores")
    with open(a.brief_file, encoding="utf-8") as f:
        brief = f.read().strip()
    if not brief:
        sys.exit("refused: the brief is empty")
    tests = [os.path.splitext(os.path.basename(t))[0] for t in a.tests]       # dart_step takes module names
    tree = getattr(a, "tree", None)
    if not tree or not tree.strip():
        sys.exit("refused: --tree is required")
    # tree, check and hold: a killed job is restarted from this file alone (dart_check.py)
    job = {"name": a.name, "project": project, "brief": brief, "edit": a.edit, "read": a.read or [], "tests": tests,
           "tree": os.path.abspath(os.path.expanduser(tree)), "hold": True, "check": bool(getattr(a, "check", False))}
    item = getattr(a, "item", None)
    if item is None:
        item = item_of(a.name, project)
    elif not isinstance(item, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,60}", item):
        sys.exit("refused: --item must start with a letter or digit and contain at most 61 letters, digits, dots, "
                 "hyphens and underscores, got %r" % (item,))
    build_id = getattr(a, "build_id", None)
    if build_id is None:
        build_id = "B-" + hashlib.sha256((project + "\0" + item).encode("utf-8")).hexdigest()[:6]
    elif not isinstance(build_id, str) or not re.fullmatch(r"B-[0-9a-f]{6}", build_id):
        sys.exit("refused: --build-id must be B- and 6 lowercase hex characters, got %r" % (build_id,))
    job["item"], job["build_id"] = item, build_id    # from the job's first moment: dart_step copies this file to job.json
    names = getattr(a, "not_engine", None) or []
    for name in names:
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,79}", name):
            sys.exit("refused: --not-engine takes an engine name, got %r" % (name,))
    if names:
        job["not_engine"] = list(dict.fromkeys(names))
    job["run"] = "%s-%s" % (time.strftime("%Y%m%d-%H%M%S"), secrets.token_hex(4))   # each build a new job id
    if getattr(a, "excerpt", None):       # PATH=name,name: send only those defs/classes (Class.method) of a large file
        job["excerpt"] = {}
        for spec in a.excerpt:
            rel, _, names = spec.partition("=")
            if not rel or not names.strip():
                sys.exit("refused: --excerpt takes PATH=name[,name...], got %r" % spec)
            entries = []
            for item in names.split(","):
                item = item.strip()
                if not item:
                    continue
                match = re.fullmatch(r"(-?[0-9]+)-(-?[0-9]+)", item)
                if match:
                    start, end = map(int, match.groups())
                    if start < 1 or end < start:
                        sys.exit("refused: --excerpt range %s requires 1 <= N <= M" % item)
                    entries.append([start, end])
                else:
                    entries.append(item)
            job["excerpt"].setdefault(rel, []).extend(entries)     # one file may be named by several specs
    if a.hidden:
        job["hidden_tests"] = os.path.abspath(os.path.expanduser(a.hidden))
    if getattr(a, "test_net", False):
        job["test_net"] = True
    if getattr(a, "passes_before", False):
        job["passes_before"] = True
    if getattr(a, "claude_first", False):
        job["claude_first"] = True        # in the job file, so a resumed job keeps it
    if getattr(a, "write_tests", False):
        job["write_tests"] = True
    if getattr(a, "remove_test", None):
        job["remove_tests"] = list(a.remove_test)
    changes_behavior = getattr(a, "changes_behavior", None)
    if changes_behavior is not None:
        job["changes_behavior"] = changes_behavior
    if getattr(a, "job", None):           # which Build and which text of which row: the gate matches a held run by these
        job["job"], job["row_sha"] = a.job, a.row_sha
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, a.name + ".json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(job, f, indent=1)
    return path


SUBTREE = "golden-thread-plugin"   # dart_step puts job paths under <tree>/golden-thread-plugin


def normalize_paths(a):
    """Job paths are relative to <tree>/golden-thread-plugin. Strip a leading 'golden-thread-plugin/' the caller added,
    and refuse here, before any engine is asked, a path that does not resolve (a new file needs an existing folder)."""
    base = base_dir(os.path.abspath(os.path.expanduser(a.tree or "")))
    bad = []
    for attr in ("edit", "read"):
        out = []
        for p in getattr(a, attr, None) or []:
            q = job_path(a.tree, p)
            full = os.path.join(base, q)
            if not (os.path.exists(full) or (attr == "edit" and os.path.isdir(os.path.dirname(full)))):
                bad.append("--%s %s" % (attr, p))
            out.append(q)
        setattr(a, attr, out)
    if bad:
        sys.exit("refused: not found under %s: %s" % (base, ", ".join(bad)))


def auto_prior_work(a):
    """No --prior-work given: run prior_work.py for this job's files and name, so the caller need not."""
    import re as _re
    folder = os.path.join(os.path.expanduser("~"), ".gt-scratch", "keep", "dart", "prior")
    os.makedirs(folder, exist_ok=True)
    report = os.path.join(folder, a.name + ".txt")
    ignored = {"fix", "add", "new", "test", "tests", "job", "the"}
    terms = [t for t in _re.split(r"[^A-Za-z0-9]+", a.name) if len(t) > 2 and t.lower() not in ignored] or [a.name]
    edits = [job_path(a.tree, p) for p in a.edit]
    cmd = [sys.executable, os.path.join(HERE, "prior_work.py"), "--terms"] + terms + ["--files"] + edits + ["--out", report]
    subprocess.run(cmd, stdout=subprocess.DEVNULL, check=False)
    a.prior_work = report


def preflight_log(path, hidden_dir=""):
    """Every reason the job at `path` could not run, printed and appended to preflight.jsonl. Report only: it never
    stops a build, and a preflight that cannot run says so. Call after DART_TREE is set (dart_step reads it on import)."""
    rec = {"at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "job_file": path}
    try:
        with open(path, encoding="utf-8") as f:
            job = json.load(f)
        if HERE not in sys.path:
            sys.path.append(HERE)
        import dart_preflight
        import dart_step
        import gt_farm_send

        def gate(text):
            # the real send replaces loopback names with neutral ones first (gt_farm_send.LOOPBACK), so judge the
            # packet as it would leave, not the raw text (owner 2026-12-11: 127.0.0.1 is not a leak)
            for a, b in gt_farm_send.LOOPBACK:
                text = re.sub(re.escape(a), b, text, flags=re.I)
            return gt_farm_send.gate(text, {"name": "hosted", "local": False})

        rec["name"] = job.get("name")
        rec["problems"] = dart_preflight.problems(job, step=dart_step, gate=gate, hidden_dir=hidden_dir)
        log = os.path.join(os.path.dirname(dart_step.LOG), "preflight.jsonl")
        os.makedirs(os.path.dirname(log), exist_ok=True)
        with open(log, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
        for line in rec["problems"]:
            print("preflight: %s" % line)
        if not rec["problems"]:
            print("preflight: ready")
    except (Exception, SystemExit) as e:               # noqa: BLE001 -- a note, never a reason to lose the build
        print("preflight: could not run (%s)" % type(e).__name__)


def hidden_check(a):
    """Refuse a job whose hidden test asserts something false about behaviour the change keeps (check_hidden.py),
    or uses a name an edited file does not define and the brief does not state."""
    if not getattr(a, "hidden", None):
        return
    sys.path.insert(0, HERE)
    import check_hidden
    import dart_step
    root = dart_step.project_dir(os.path.abspath(os.path.expanduser(a.tree or ".")))
    stubs = [s[len("golden-thread-plugin/"):] if s.startswith("golden-thread-plugin/") else s for s in a.stub]
    with open(a.brief_file, encoding="utf-8") as f:
        brief = f.read()
    edits = [p[len("golden-thread-plugin/"):] if p.startswith("golden-thread-plugin/") else p
             for p in (getattr(a, "edit", None) or [])]
    files = {os.path.splitext(os.path.basename(e))[0]: e for e in edits}
    for test in sorted(glob.glob(os.path.join(os.path.expanduser(a.hidden), "test_*.py"))):
        missing = check_hidden.unstated(test, root, edits, brief)
        if missing:
            parts = ["%s, which %s does not define" % (n, files[n.split(".")[0]]) for n in missing]
            if len(missing) == 1:
                sys.exit("refused: the hidden test uses %s and the brief does not name; name it in the brief; "
                         "nothing sent" % parts[0])
            sys.exit("refused: the hidden test uses %s, and the brief does not name them; name them in the brief; "
                     "nothing sent" % ", and ".join(parts))
        if not check_hidden.unchanged_tests(test):
            print("hidden check: %s marks no test_unchanged_* case; old behaviour it asserts is NOT checked"
                  % os.path.basename(test))
            continue
        code, text = check_hidden.check(root, test, stubs)
        print("hidden check: " + text)
        if code:
            sys.exit("refused: the hidden test check did not pass; nothing sent")


DIRECT_ROW_RE = re.compile(r"row-(.+)-(?:\d+|tests(?:-r\d+)?)\Z")     # the names dart_feed.py gives


def direct_gate_problem(name, direct=""):
    """"" when the build may go on, else the text of the refusal. Decision only: it reads the 'workflow-only' switch
    and the stored stage list, and writes nothing."""
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    import dart_jobs
    try:
        with open(os.path.join(dart_jobs.state_dir(), "workflow-only"), encoding="utf-8") as f:
            words = f.read(4096).split()
    except (OSError, UnicodeError):
        return ""                                   # missing or unreadable: the switch is off
    if words[:1] != ["on"]:
        return ""
    if isinstance(direct, str) and direct.strip():
        return ""
    m = DIRECT_ROW_RE.match(name if isinstance(name, str) else "")
    if m:
        try:
            import dart_stage_store
            if dart_stage_store.required(dart_stage_store.key(m.group(1))):
                return ""
        except Exception:                           # noqa: BLE001 -- a record that cannot be read is no stage list
            pass
    return ("builds go through the dart-build-item workflow (the 'workflow-only' switch is on) and '%s' did not come "
            "from one: it is not a workflow row with a stored stage list. To build it directly anyway, add "
            "--direct REASON; the reason is kept in direct-builds.jsonl. Nothing sent" % name)


def direct_log(name, reason):
    """Append one JSON line (time, job name, reason) to direct-builds.jsonl. -> "" when written, else why not."""
    try:
        import dart_jobs
        line = json.dumps({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "job": name, "reason": reason})
        with open(os.path.join(dart_jobs.state_dir(), "direct-builds.jsonl"), "a", encoding="utf-8") as f:
            f.write(line + "\n")
            f.flush()
            os.fsync(f.fileno())
    except (OSError, ValueError, TypeError) as e:
        return str(e) or e.__class__.__name__
    return ""


def build(a):
    sys.path.insert(0, HERE)
    direct = (getattr(a, "direct", None) or "").strip()
    if not a.check:
        why = direct_gate_problem(a.name, direct)
        if why:
            sys.exit("refused: " + why)
    import prior_work
    if not (a.prior_work or "").strip() and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,60}", a.name or ""):
        auto_prior_work(a)
    problems = admission_problems(a)
    if problems:
        sys.exit("\n".join(["refused: " + p for p in problems] +
                           ["%d problem(s): fix them all, then run build." % len(problems)]))
    normalize_paths(a)
    hidden_check(a)
    ok, why, hits = prior_work.check_report(a.prior_work or "")
    if not ok:
        sys.exit("refused: %s. Search prior work first: prior_work.py --terms ... --files ... --out REPORT, then "
                 "build with --prior-work REPORT (and --reuses TEXT when it found something)." % (why or "no --prior-work report"))
    if hits and not (a.reuses or "").strip():
        sys.exit("refused: the prior-work report lists %d finding(s): read %s, then pass --reuses '<what this reuses, or "
                 "why none of it applies>'" % (hits, a.prior_work))
    print("prior work: %d finding(s) in %s" % (hits, a.prior_work))
    if getattr(a, "changes_behavior", None) is not None:
        gaps = behavior_gaps(a.tree,
                             [job_path(a.tree, p) for p in a.edit],
                             a.tests, a.changes_behavior)
        if gaps:
            sys.exit("refused: the finder lists %d test file(s) that may assert the old behaviour and are not in "
                     "--tests: %s. Rewrite each to the new behaviour, then add it to --tests." %
                     (len(gaps), ", ".join(gaps)))
    if direct and not a.check and direct_gate_problem(a.name):     # --direct is what let this build through
        why = direct_log(a.name, direct)
        if why:
            sys.exit("refused: the --direct line could not be written to direct-builds.jsonl (%s); nothing sent" % why)
    path = job_file(a)
    env = dict(os.environ)
    if a.tree:
        env["DART_TREE"] = os.path.abspath(a.tree)
        os.environ["DART_TREE"] = env["DART_TREE"]
    preflight_log(path, getattr(a, "hidden", None) or "")
    args = [sys.executable, "-B", os.path.join(HERE, "dart_step.py"), path] + (["--check"] if a.check else []) + (["--hold"] if a.hold else [])
    if getattr(a, "rounds", None):
        args += ["--rounds", str(int(a.rounds))]
    track = None if a.check else track_begin(a)
    try:
        return subprocess.run(args, env=env).returncode
    finally:
        track_end(track)


def process_chain():
    """This process's pid, its parent, then each further parent ps can name (at most 20 steps)."""
    chain = [os.getpid()]
    try:
        pid = int(os.getppid())
        chain.append(pid)
        seen = set(chain)
        for _ in range(20):
            if pid <= 1:
                break
            out = subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, text=True)
            pid = int(str(out.stdout).strip())
            if pid <= 1 or pid in seen:
                break
            seen.add(pid)
            chain.append(pid)
    except Exception:
        pass
    return chain


def _track_read(dartq, p):
    """A running record as a dict, via dartq.load when it can read it, else plain JSON; None when unreadable."""
    for arg in (p, os.path.splitext(os.path.basename(p))[0]):
        try:
            rec = dartq.load(arg)
            if isinstance(rec, dict):
                return rec
        except Exception:
            pass
    try:
        with open(p) as f:
            rec = json.load(f)
        return rec if isinstance(rec, dict) else None
    except Exception:
        return None


def track_begin(a):
    """Record which session owns this build and declare it to the worker check. Never raises.
    Returns (record, running path, finished path) for a direct build, else None."""
    track = None
    try:
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        import dartq
        running = str(dartq.R) if getattr(dartq, "R", None) else os.path.join(str(dartq.ROOT), "running")
        finished = str(dartq.F) if getattr(dartq, "F", None) else os.path.join(str(dartq.ROOT), "finished")
        queued = {}
        for p in sorted(glob.glob(os.path.join(running, "*.json"))):
            rec = _track_read(dartq, p)
            try:
                if rec is not None and not rec.get("direct"):
                    queued.setdefault(int(rec["pid"]), rec)
            except Exception:
                continue
        owner = None
        if queued:
            for pid in process_chain():
                if pid in queued:
                    owner = queued[pid]
                    break
        if owner is not None:
            session, pid = owner.get("session"), int(owner["pid"])
        else:
            session, pid = os.environ.get("CLAUDE_CODE_SESSION_ID"), os.getpid()
            if not session:
                return None
            jid = secrets.token_hex(4)
            rec = {"id": jid, "title": "%s (direct)" % a.name, "session": session, "pid": pid,
                   "started": time.strftime("%Y-%m-%d %H:%M:%S"), "cwd": os.getcwd(), "plain": True,
                   "lock": None, "direct": True}
            os.makedirs(running, exist_ok=True)
            rpath = os.path.join(running, jid + ".json")
            with open(rpath, "w") as f:
                json.dump(rec, f)
            track = (rec, rpath, os.path.join(finished, jid + ".json"))
        if session:
            denv = dict(os.environ)
            denv["CLAUDE_CODE_SESSION_ID"] = session
            subprocess.run([sys.executable, "-B", os.path.join(gt_scripts(), "gt_workers.py"), "declare", str(pid),
                            "DART build %s" % a.name], env=denv, capture_output=True, text=True, timeout=30)
    except Exception:
        pass
    return track


def track_end(track):
    """Move a direct build's record from running to finished. Never raises."""
    if not track:
        return
    rec, rpath, fpath = track
    try:
        rec["ended"] = time.strftime("%Y-%m-%d %H:%M:%S")
        os.makedirs(os.path.dirname(fpath), exist_ok=True)
        with open(fpath, "w") as f:
            json.dump(rec, f)
    except Exception:
        pass
    try:
        os.remove(rpath)
    except Exception:
        pass


def admission_problems(a):
    """Every reason `build` would refuse this package, not just the first. Reads only; writes no job file, sends nothing.
    Mirrors build() and job_file(); a refusal added there belongs here too."""
    problems = []
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,60}", a.name or ""):
        problems.append("a job name is letters, digits, dots and hyphens")
    try:
        with open(a.brief_file, encoding="utf-8") as f:
            if not f.read().strip():
                problems.append("the brief is empty")
    except (OSError, ValueError):
        problems.append("the brief file cannot be read")
    tree = getattr(a, "tree", None)
    tree_ok = False
    if not tree or not tree.strip():
        problems.append("--tree is required")
    elif not os.path.isdir(os.path.expanduser(tree)):
        problems.append("--tree %r is not a folder" % tree)
    else:
        tree_ok = True
    if tree and tree.strip():
        base = base_dir(os.path.abspath(os.path.expanduser(tree)))
        for attr in ("edit", "read"):
            for p in getattr(a, attr, None) or []:
                q = job_path(tree, p)
                full = os.path.join(base, q)
                if not (os.path.exists(full) or (attr == "edit" and os.path.isdir(os.path.dirname(full)))):
                    problems.append("not found under %s: --%s %s" % (base, attr, p))
    if tree_ok:
        inside = subprocess.run(["git", "-C", os.path.expanduser(tree), "rev-parse", "--is-inside-work-tree"],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, check=False)
        if inside.returncode == 0 and inside.stdout.strip() == "true":
            branch = subprocess.run(["git", "-C", os.path.expanduser(tree), "branch", "--show-current"],
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, check=False)
            name = branch.stdout.strip() if branch.returncode == 0 and branch.stdout.strip() else "HEAD"
            if not name.startswith("build/"):
                problems.append("the tree is on '%s', not a build/ branch" % name)
        tests_dir = os.path.join(base_dir(os.path.expanduser(tree)), "tests")
        hidden = getattr(a, "hidden", None) or ""
        write_tests = getattr(a, "write_tests", False)
        edits_set = set()
        if write_tests:
            edits_set = {job_path(a.tree, p) for p in (getattr(a, "edit", None) or [])}
        for t in getattr(a, "tests", None) or []:
            module = os.path.splitext(os.path.basename(t))[0]
            test_path = "tests/" + module + ".py"
            if test_path in edits_set:
                continue
            if not (os.path.isfile(os.path.join(tests_dir, module + ".py")) or
                    (hidden and os.path.isfile(os.path.join(os.path.expanduser(hidden), module + ".py")))):
                problems.append("the test module %s was not found in %s or the --hidden folder" % (module, tests_dir))
    if tree and tree.strip() and not tree_ok:
        tests_dir = os.path.join(base_dir(os.path.expanduser(tree)), "tests")
        hidden = getattr(a, "hidden", None) or ""
        write_tests = getattr(a, "write_tests", False)
        edits_set = set()
        if write_tests:
            edits_set = {job_path(a.tree, p) for p in (getattr(a, "edit", None) or [])}
        for t in getattr(a, "tests", None) or []:
            module = os.path.splitext(os.path.basename(t))[0]
            test_path = "tests/" + module + ".py"
            if test_path in edits_set:
                continue
            if not (os.path.isfile(os.path.join(tests_dir, module + ".py")) or
                    (hidden and os.path.isfile(os.path.join(os.path.expanduser(hidden), module + ".py")))):
                problems.append("the test module %s was not found in %s or the --hidden folder" % (module, tests_dir))
    sys.path.insert(0, HERE)
    import prior_work
    ok, why, hits = prior_work.check_report(a.prior_work or "")
    if not ok:
        problems.append("%s. Search prior work first: prior_work.py --terms ... --files ... --out REPORT, then build "
                        "with --prior-work REPORT (and --reuses TEXT when it found something)"
                        % (why or "no --prior-work report"))
    elif hits and not (a.reuses or "").strip():
        problems.append("the prior-work report lists %d finding(s): read %s, then pass --reuses '<what this reuses, "
                        "or why none of it applies>'" % (hits, a.prior_work))
    remove = list(getattr(a, "remove_test", None) or [])
    if remove and not getattr(a, "write_tests", False):
        problems.append("--remove-test needs --write-tests")
    if getattr(a, "write_tests", False):
        sys.path.insert(0, HERE)
        import dart_write
        edits = [job_path(a.tree, p) for p in (getattr(a, "edit", None) or [])]
        modules = [os.path.splitext(os.path.basename(t))[0] for t in (getattr(a, "tests", None) or [])]
        job_check = {"edit": edits, "tests": modules}
        if remove:
            job_check["remove_tests"] = remove
        if getattr(a, "hidden", None):
            job_check["hidden_tests"] = a.hidden
        why = dart_write.refuse(job_check)
        if why:
            problems.append(why)

    behavior = getattr(a, "changes_behavior", None)
    if behavior is not None:
        if not behavior.strip():
            problems.append("--changes-behavior must not be empty")
        elif tree_ok:
            try:
                gaps = behavior_gaps(
                    os.path.expanduser(tree),
                    [job_path(a.tree, p) for p in a.edit],
                    a.tests, behavior)
            except Exception as exc:                                # noqa: BLE001 -- report it, do not stop the list
                problems.append("the affected-tests finder could not run (%s)" % type(exc).__name__)
            else:
                if gaps:
                    problems.append("the finder lists %d test file(s) that may assert the old behaviour and are not in "
                                    "--tests: %s. Rewrite each to the new behaviour, then add it to --tests." %
                                    (len(gaps), ", ".join(gaps)))
    return problems


def package_check(a):
    """One look at everything `build` would refuse for this package. -> 0 when none, 1 otherwise."""
    problems = admission_problems(a)
    for p in problems:
        print("refused: " + p)
    if problems:
        print("%d problem(s): fix them all, then run build." % len(problems))
        return 1
    print("package ok: build would be admitted (this checks dart.py's admission only, not dart_step.py's)")
    return 0


def keyed_build(what, args):
    """build|package-check --job KEY [ROW]: the row, its brief and the tree come from the Build's plan.json, so none of
    them can be given here. Nothing is written for a row dart_gate does not admit."""
    ap = argparse.ArgumentParser(prog="dart.py " + what, allow_abbrev=False)
    ap.add_argument("--job", required=True)
    ap.add_argument("row", nargs="?")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--rounds", type=int)
    ap.add_argument("--claude-first", action="store_true")
    ap.add_argument("--direct", metavar="REASON")
    a = ap.parse_args(args)
    sys.path.insert(0, HERE)
    import dart_gate
    if not dart_gate.KEY_RE.match(a.job):
        print("refused: KEY is not a build key")
        return 1
    build_dir = os.path.join(dart_gate.BUILDS, a.job)
    name = a.row
    if not name:
        rows = dart_gate.state(build_dir)["rows"]       # none when a stage refuses: admit then says why
        name = next((r["name"] for r in rows if r["state"] != "applied"), "")
        if rows and not name:
            print("refused: every row is applied; nothing to build")
            return 1
    reasons = dart_gate.admit(build_dir, name)
    if reasons:
        for why in reasons:
            print("refused: " + why)
        print("%d problem(s): fix them all, then run build." % len(reasons))
        return 1
    plan = dart_gate.load_plan(build_dir)
    row = next(r for r in plan["rows"] if r["name"] == name)
    brief_file = os.path.join(build_dir, row["brief_file"])
    status = next(r for r in dart_gate.state(build_dir)["rows"] if r["name"] == name)
    if status["state"] == "rebuild" and status["findings"]:    # the builder is told what the review found
        with open(brief_file, encoding="utf-8") as f:
            brief = f.read()
        brief_file = os.path.join(build_dir, "briefs", ".%s.rebuild.txt" % name)
        os.makedirs(os.path.dirname(brief_file), exist_ok=True)
        with open(brief_file, "w", encoding="utf-8") as f:
            # a review is shown the hidden tests, so its words may quote them: the builder never gets those
            findings = ("The last run was rejected in review. Read the brief again and meet every point of it."
                        if row.get("hidden") else status["findings"])
            f.write(brief.rstrip("\n") + "\n\n## Review findings to fix\n" + findings + "\n")
    ns = argparse.Namespace(
        name=name, project=None, brief_file=brief_file, edit=row["edit"],
        tests=row["tests"], read=row.get("read", []),
        hidden=os.path.join(build_dir, row["hidden"]) if row.get("hidden") else None, excerpt=row.get("excerpt"),
        stub=row.get("stub", []), test_net=bool(row.get("test_net")), write_tests=bool(row.get("write_tests")),
        reuses=row.get("reuses"), changes_behavior=row.get("changes_behavior"), tree=plan["tree"], check=a.check,
        rounds=a.rounds, claude_first=a.claude_first, hold=True, prior_work=None, passes_before=False,
        remove_test=[], job=a.job, row_sha=dart_gate.row_sha(build_dir, row), direct=a.direct)
    resolve_tree(ns)
    return build(ns) if what == "build" else package_check(ns)


def types_report(a):
    print(f"map: {DART_MAP}")
    try:
        with open(DART_MAP, encoding="utf-8") as f:
            config = json.load(f)
        if not isinstance(config, dict) or not isinstance(config.get("types"), dict):
            raise ValueError("types must be an object")
        component_map = config.get("map")
        if not isinstance(component_map, list) or not all(
            isinstance(row, dict) and isinstance(row.get("glob"), str)
            and isinstance(row.get("types"), list) for row in component_map
        ):
            raise ValueError("map must be a list of objects with a string glob and a types list")
    except FileNotFoundError:
        print(f"no map: {DART_MAP} does not exist; nothing to select (report only)")
        return 0
    except (OSError, ValueError, RecursionError) as exc:
        reason = exc.strerror if isinstance(exc, OSError) else str(exc)
        print(f"no map: {DART_MAP} cannot be read ({reason})")
        return 0

    changes = []
    if not a.replay:
        try:
            diff = subprocess.run(
                ["git", "-C", a.tree, "diff", "--name-status", "-M", f"{a.base}...HEAD"],
                capture_output=True, text=True,
            )
        except (OSError, ValueError) as exc:
            print(f"git diff failed: {exc}")
            return 0
        if diff.returncode:
            lines = diff.stderr.rstrip().splitlines()
            reason = lines[-1] if lines else f"exit {diff.returncode}"
            print(f"git diff failed: {reason}")
            return 0

        prefix = "golden-thread-plugin/"

        def relative(path):
            return path[len(prefix):] if path.startswith(prefix) else path

        for line in diff.stdout.splitlines():
            fields = line.split("\t")
            if len(fields) == 3 and fields[0].startswith("R"):
                changes.append({"path": relative(fields[2]), "old_path": relative(fields[1])})
            elif len(fields) == 2:
                changes.append({"path": relative(fields[1])})

    try:
        sys.path.insert(0, HERE)
        import dart_step
        sys.path.insert(0, dart_step.FARM)
        import gt_farm_dart_select
        import gt_farm_dart_replay

        if a.replay:
            result = gt_farm_dart_replay.replay(JOBS_DIR, config["types"], component_map)
            counts = result["counts"]
            print(f"replayed {counts['jobs']} job(s): {counts['clean']} clean, "
                  f"{counts['stopped']} stopped, {counts['unreadable']} unreadable")
            for name, n in sorted(result["types"].items()):
                print(f"  type {name}: {n} job(s)")
            for path, n in sorted(result["unplaced"].items(), key=lambda item: (-item[1], item[0])):
                print(f"  unplaced {path}: {n} job(s)")
            if result["error"]:
                print(f"error: {result['error']}")
        else:
            result = gt_farm_dart_select.select(config["types"], component_map, changes, {})
            print("types: " + (", ".join(result["types"]) if result["types"] else "none"))
            for name in result["types"]:
                print(f"  {name}: " + ", ".join(result["files"].get(name, [])))
            for reason in result["stop"]:
                print(f"stop: {reason}")
    except (Exception, SystemExit) as exc:
        print(f"error: {exc}")
    return 0


def gt_scripts():
    return sorted(glob.glob(os.path.join(HOME, ".claude/plugins/cache/*/gt/*/scripts")))[-1]


def packet_refusal(text):
    if len(text.encode("utf-8")) > MAX_PACKET:
        return "the packet is over 200 KiB: send the diff in parts"
    sys.path.insert(0, HERE)
    import dart_step
    if dart_step.flagged(text):
        return "the secrets scan hit the packet, or could not run; nothing sent"
    return ""


def author_maker(author):
    """The maker of the model an Author: line names. Claude and GPT are known by any of their names, so "opus" or
    "claude3" is not a second maker beside claude-sonnet. Exits when no one known maker can be read: an unknown name
    would pass as a third maker and let a model review its own maker's work."""
    words = re.split(r"[^a-z0-9]+", author.lower())
    claude = any(w in CLAUDE_MODELS or w == "haiku" or "claude" in w or "anthropic" in w for w in words)
    gpt = any("gpt" in w or "openai" in w or "codex" in w or re.match(r"o[0-9]", w) for w in words)
    if claude and gpt:
        sys.exit("refused: the author %s names both Claude and GPT; nothing sent" % author)
    if claude or gpt:
        return "claude" if claude else "gpt"
    for w in words:
        for maker in OTHER_MAKERS:
            if w.startswith(maker):
                return maker
    sys.exit("refused: the maker of the author %s is not known; name the maker in Author:; nothing sent" % author)


def reviewer_for(author, model=None):
    """-> (model, reviewer). Exits unless send() runs `model` on a known maker that is not the builder's."""
    builder = author_maker(author)
    if model is None:
        model = "opus" if builder == "gpt" else "gpt-6.2-sol"
    # the same names send() routes by: any other goes down the ChatGPT route, whatever maker its name suggests
    if model in CLAUDE_MODELS:
        maker, reviewer = "claude", "claude-" + model
    elif model in GPT_MODELS:
        maker, reviewer = "gpt", model
    else:
        sys.exit("refused: --model %r is not a known reviewer (%s); nothing sent"
                 % (model, ", ".join(CLAUDE_MODELS + GPT_MODELS)))
    if maker == builder:
        sys.exit("refused: the reviewer %s is made by the builder's maker (%s); nothing sent" % (reviewer, author))
    return model, reviewer


def send_plan(text, model):
    engine = "plan-" + model
    if not any(line.startswith("### RETURN CONTRACT") for line in text.splitlines()):
        contract = "### RETURN CONTRACT\nReply in plain text."
        if not any(line.startswith("### TASK") for line in text.splitlines()):
            # the farm broker accepts only a packet with all three headings
            text = "### TASK\nDo what the text under INPUTS asks.\n\n### INPUTS\n" + text
        if not text:
            text = contract
        elif text.endswith("\n\n"):
            text += contract
        elif text.endswith("\n"):
            text += "\n" + contract
        else:
            text += "\n\n" + contract

    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    import dart_step

    packet = None
    try:
        os.makedirs(dart_step.DROP, mode=0o700, exist_ok=True)
        packet = os.path.join(dart_step.DROP, "review-" + secrets.token_hex(6) + ".packet.md")
        fd = os.open(packet, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)

        cmd = [sys.executable, "-I", os.path.join(dart_step.FARM, "gt_farm_broker.py"), "submit",
               os.path.basename(packet), "--class", "review", "--engine", engine]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
    except (subprocess.TimeoutExpired, OSError) as e:
        print("the review did not run: " + type(e).__name__, file=sys.stderr)
        return 1, None, ""
    finally:
        if packet is not None:
            try:
                os.remove(packet)
            except FileNotFoundError:
                pass

    lines = [line for line in r.stdout.splitlines() if line.strip()]
    try:
        got = json.loads(lines[-1])
        answer_kind = dart_step.kind(got)
    except (IndexError, ValueError, AttributeError, TypeError):
        print("the review did not run: bad broker reply", file=sys.stderr)
        return 1, None, r.stdout

    if answer_kind == "reply":
        result = dart_step.answer_text(got)
        if isinstance(result, str) and result.strip():
            return 0, result, r.stdout

    code = got.get("code") if isinstance(got, dict) else None
    message = got.get("message") if isinstance(got, dict) else None
    detail = code if code is not None else message
    detail = str(detail if detail is not None else "bad broker reply")[-300:]
    waiting = code in dart_step.WAIT_CODES
    print("the review did not run: " + ("waiting: " if waiting else "") + detail, file=sys.stderr)
    return 1, None, r.stdout


def send(text, model):
    send.stderr = ""                    # what the last failed ChatGPT-route send said, for review()'s limit check
    if model in CLAUDE_MODELS:
        return send_plan(text, model)
    cmd = ["claude", "-p", "--safe-mode", "--tools", "", "--strict-mcp-config", "--output-format", "json",
           "--model", model]
    if model not in CLAUDE_MODELS:
        # the reviewer has no tools; settings.json's defaultMode=auto cannot start on a non-Claude model (2026-12-16),
        # so the mode is named here and the user's own default never decides it
        cmd += ["--permission-mode", "dontAsk"]
        cmd = [sys.executable, "-B", os.path.join(gt_scripts(), "gt_provider.py"), "run",
               "translator-chatgpt", "--"] + cmd
    for _ in range(3):                  # a reviewer sometimes ends with no text at all (seen 2026-12-16): ask again
        r = subprocess.run(cmd, input=text, capture_output=True, text=True, timeout=900)
        result = None
        try:
            reply = json.loads(r.stdout)
            if not reply.get("is_error") and isinstance(reply.get("result"), str) and reply["result"].strip():
                result = reply["result"]
        except (ValueError, AttributeError, TypeError):
            result = None
        if result is not None or r.returncode != 0:
            break
    code = 0 if r.returncode == 0 and result is not None else 1
    if code:
        send.stderr = r.stderr or ""
        print("the review did not run (exit %d): %s" % (r.returncode, r.stderr.strip()[-300:]), file=sys.stderr)
    return code, result, r.stdout


def verdict(reply):
    first = reply.strip().splitlines()[0] if reply.strip() else ""
    cleaned = first.strip().strip("*").strip().rstrip(".").strip().lower()
    return cleaned if cleaned in ("approve", "approve with changes", "reject") else ""


REVIEW_DEFAULT = "gpt-6.2-sol"
REVIEW_FALLBACKS = ("opus", "sonnet")   # tried in this order when the default reviewer's plan is out of tokens


def model_was_named():
    """True when the command line names --model (or an abbreviation argparse would read as it)."""
    for w in sys.argv[1:]:
        flag = w.split("=", 1)[0]
        if len(flag) >= 3 and "--model".startswith(flag):
            return True
    return False


def limit_hit(raw, detail=""):
    """True when a failed send's output reads as a usage, quota or rate limit."""
    said = ((raw or "") + "\n" + (detail or "")).lower()
    return bool(re.search(r"usage[ _-]?limit|quota|rate[ _-]?limit|too many requests|limit reached", said))


def fallback_reviewers(text):
    """The reviewers to try after the default hit a limit: none unless the packet's Author: line names a known maker,
    and never one made by that maker."""
    found = re.search(r"(?m)^Author:[ \t]*(\S.*)$", text)
    if not found:
        print("no other reviewer tried: the packet has no Author: line", file=sys.stderr)
        return []
    try:
        builder = author_maker(found.group(1).strip())
    except SystemExit:
        print("no other reviewer tried: the maker of the author is not known", file=sys.stderr)
        return []
    if builder == "claude":
        print("no other reviewer tried: the author is made by Claude, and so are the fallbacks", file=sys.stderr)
        return []
    return [m for m in REVIEW_FALLBACKS if m in CLAUDE_MODELS]


def review(a):
    with open(a.packet, encoding="utf-8") as f:
        text = f.read()
    why = packet_refusal(text)
    if why:
        sys.exit("refused: " + why)
    explicit = model_was_named()
    first = a.model if getattr(a, "model", None) else REVIEW_DEFAULT
    code, result, raw = send(text, first)
    with open(a.packet + ".reply.json", "w", encoding="utf-8") as f:
        f.write(raw)
    if code and not explicit and limit_hit(raw, getattr(send, "stderr", "")):
        for model in fallback_reviewers(text):
            if model == first:
                continue
            refuse_redirected(model)
            print("%s hit a usage limit: trying claude-%s" % (first, model), file=sys.stderr)
            code, result, raw = send(text, model)
            with open(a.packet + ".reply.json", "w", encoding="utf-8") as f:
                f.write(raw)
            if not code:
                print("reviewed by claude-%s (%s hit a usage limit)" % (model, first), file=sys.stderr)
                break
            if not limit_hit(raw, getattr(send, "stderr", "")):
                break
    if code:
        return 1
    print(result)
    return 0


def accepted_findings(build_dir):
    """-> (the text of the Build's accepted.md, its sha256), both "" when there is none."""
    path = os.path.join(build_dir, "accepted.md")
    if not os.path.exists(path):
        return "", ""
    with open(path, "rb") as f:
        data = f.read()
    return data.decode("utf-8"), hashlib.sha256(data).hexdigest()


def ask_reviewer(packet, text, model):
    """Keep the packet, send it, keep the raw reply. -> (verdict, reply); the verdict is "" when there is nothing to
    record."""
    os.makedirs(os.path.dirname(packet), exist_ok=True)
    with open(packet, "w", encoding="utf-8") as f:
        f.write(text)
    code, result, raw = send(text, model)
    with open(packet + ".reply.json", "w", encoding="utf-8") as f:
        f.write(raw)
    if code:
        return "", result
    found = verdict(result)
    if not found:
        print("no verdict: run it again")
    return found, result


def refuse_redirected(model):
    """send() hands a Claude reviewer the session's environment, which can point elsewhere: exit when it does."""
    if model not in CLAUDE_MODELS:
        return
    moved = sorted(n for n in os.environ if n.startswith(("ANTHROPIC_", "CLAUDE_CODE_USE_"))
                   or n == "CLAUDE_CONFIG_DIR" or n.lower() in ("http_proxy", "https_proxy", "all_proxy"))
    if moved:
        sys.exit("refused: %s set, so the reviewer may not be Claude; unset and run again; nothing sent"
                 % ", ".join(moved))


def patch_review(dart_gate, build_dir, name, model):
    """Review a row's held run and write the reviews/<job_id>.json the gate trusts."""
    st = dart_gate.state(build_dir)
    for step in st["steps"]:
        if not step["ok"]:
            sys.exit("refused: stage %s: %s; nothing sent" % (step["step"], step["why"]))
    if not name:
        name = next((r["name"] for r in st["rows"] if r["state"] == "review"), "")
        if not name:
            sys.exit("refused: no row is waiting for review; nothing sent")
    row = next((r for r in st["rows"] if r["name"] == name), None)
    if row is None:
        sys.exit("refused: row %s is not in plan.json; nothing sent" % name)
    if row["state"] != "review":
        sys.exit("refused: row %s is %s: %s; nothing sent" % (name, row["state"], row["why"]))
    held = row["held"]
    with open(os.path.join(held, "meta.json"), encoding="utf-8") as f:
        meta = json.load(f)
    with open(meta["patch"], "rb") as f:
        shown = f.read()
    if re.search(rb"(?m)^GIT binary patch$", shown):
        sys.exit("refused: the held change holds a binary file, which a reviewer cannot read; nothing sent")
    built = re.search(r"Built by (\S+) \(picked by DART\)", meta["msg"])
    if not built:
        sys.exit("refused: the held run does not name its builder; nothing sent")
    author = built.group(1)
    model, reviewer = reviewer_for(author, model)
    refuse_redirected(model)

    plan_row = next(r for r in dart_gate.load_plan(build_dir)["rows"] if r["name"] == name)
    with open(os.path.join(build_dir, plan_row["brief_file"]), encoding="utf-8") as f:
        brief = f.read()
    folders = [os.path.join(held, "trial", "tests")]
    if plan_row.get("hidden"):
        folders.append(os.path.join(build_dir, plan_row["hidden"]))
    folders.append(os.path.join(base_dir(meta["tree"]), "tests"))
    tests = []
    for t in plan_row["tests"]:
        module = os.path.splitext(os.path.basename(t))[0]
        for folder in folders:
            path = os.path.join(folder, module + ".py")
            if os.path.isfile(path):
                with open(path, encoding="utf-8", errors="replace") as f:
                    tests.append(("tests/%s.py" % module, f.read()))
                break
    accepted, accepted_sha = accepted_findings(build_dir)
    text, why = patch_packet(brief, shown.decode("utf-8", errors="replace"), tests, meta["changed"],
                             os.path.join(held, "base"), accepted)
    if why:
        sys.exit("refused: %s; nothing sent" % why)
    why = packet_refusal(text)
    if why:
        sys.exit("refused: " + why)
    job_id = meta.get("job_id")
    packet = os.path.join(build_dir, "reviews", "%s.md" % job_id)
    found, result = ask_reviewer(packet, text, model)
    if not found:
        return 1
    record = {"verdict": found, "sha256": hashlib.sha256(shown).hexdigest(), "accepted_sha256": accepted_sha,
              "author": author, "reviewer": reviewer, "at": time.strftime("%Y-%m-%d %H:%M"), "job_id": job_id,
              "held": held, "packet": packet, "reply": result}
    with open(os.path.join(build_dir, "reviews", "%s.json" % job_id), "w", encoding="utf-8") as f:
        json.dump(record, f, indent=2)
    print(result)
    return 0


def keyed_review(args):
    """review --job KEY --design|--patch [ROW]: review a Build's design, or a row's held run, and write the record the
    gate trusts."""
    ap = argparse.ArgumentParser(prog="dart.py review", allow_abbrev=False)
    ap.add_argument("--job", required=True)
    what = ap.add_mutually_exclusive_group(required=True)
    what.add_argument("--design", action="store_true")
    what.add_argument("--patch", nargs="?", const="", metavar="ROW")
    ap.add_argument("--model", default=None)
    a = ap.parse_args(args)
    sys.path.insert(0, HERE)
    import dart_gate
    if not dart_gate.KEY_RE.match(a.job):
        sys.exit("refused: KEY is not a build key")
    build_dir = os.path.join(dart_gate.BUILDS, a.job)
    if a.patch is not None:
        return patch_review(dart_gate, build_dir, a.patch, a.model)
    try:
        k = dart_gate.kind(build_dir)
        if k in ("fix", "text"):
            sys.exit("refused: no design review needed for kind %s; nothing sent" % k)
        author = dart_gate.design_author(build_dir)
    except dart_gate.Refusal as e:
        sys.exit("refused: %s; nothing sent" % e)
    model, reviewer = reviewer_for(author, a.model)
    refuse_redirected(model)
    with open(os.path.join(build_dir, "design.md"), "rb") as f:
        design = f.read()
    with open(os.path.join(build_dir, "skeleton.md"), encoding="utf-8") as f:
        text = REVIEW_HEADER + "## Skeleton\n" + f.read() + "\n## Design\n" + design.decode("utf-8")
    accepted, accepted_sha = accepted_findings(build_dir)
    if accepted.strip():
        text += "\n## Accepted findings\n" + accepted
    why = packet_refusal(text)
    if why:
        sys.exit("refused: " + why)
    packet = os.path.join(build_dir, "reviews", "design-%s.md" % time.strftime("%Y%m%d-%H%M%S"))
    found, result = ask_reviewer(packet, text, model)
    if not found:
        return 1
    record = {"verdict": found, "sha256": hashlib.sha256(design).hexdigest(), "accepted_sha256": accepted_sha,
              "author": author, "reviewer": reviewer, "at": time.strftime("%Y-%m-%d %H:%M"), "job_id": "",
              "held": "", "packet": packet, "reply": result}
    with open(os.path.join(build_dir, "design-review.json"), "w", encoding="utf-8") as f:
        json.dump(record, f, indent=2)
    print(result)
    return 0


MAX_REQUEST_FILES = 256
MANY_LINES = 20
BATCH_LINES = 50


def accept_queued(a, sh=subprocess.run, D=None, jobs_dir=JOBS_DIR, out=print):
    """One owner review for every job whose last run was refused over vague secrets matches only."""
    if D is None:
        sys.path.insert(0, HERE)
        import dart_step as D
    last = {}
    try:
        with open(D.LOG, encoding="utf-8") as fh:
            for line in fh:
                try:
                    rec = json.loads(line)
                    last[rec["name"]] = rec
                except (ValueError, KeyError, TypeError):
                    continue
    except FileNotFoundError:
        pass
    jobs = []
    for name, rec in last.items():
        if not str(rec.get("result", "")).startswith("blocked: content refused (level)"):
            continue
        try:
            with open(os.path.join(jobs_dir, name + ".json"), encoding="utf-8") as fh:
                job = json.load(fh)
            plug = D.project_dir(job["tree"])
            found = D.scan_places(job, plug, excerpts=False)      # the review shows whole files
        except Exception as e:                       # noqa: BLE001 -- one bad job never hides the others
            out("left out %s: it could not be scanned (%s)" % (name, type(e).__name__))
            continue
        if not found:
            out("left out %s: no line is flagged, so there is nothing to accept" % name)
            continue
        if not all(vague for _f, _n, _r, vague in found):
            out("left out %s: a real key format is flagged" % name)
            continue
        job_info = {"name": name, "pairs": set(), "rules": {}, "paths": []}
        jobs.append(job_info)
        for rel, n, rule, _v in found:
            if rel == "brief":
                folder = os.path.join(HOME, ".gt-scratch/farm/briefs")
                os.makedirs(folder, mode=0o700, exist_ok=True)
                path = os.path.join(folder, name + ".txt")
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(job.get("brief") or "")
            else:
                path = os.path.join(plug, rel)
            path = os.path.realpath(path)
            if path not in job_info["paths"]:
                job_info["paths"].append(path)
            job_info["pairs"].add((path, n))
            job_info["rules"].setdefault(path, set()).add((n, rule))
    if not jobs:
        out("nothing is queued for review")
        return 0
    batches = []
    for job_info in jobs:
        count = len(job_info["pairs"])
        if count > BATCH_LINES:
            out("left out %s: it has %d flagged lines, more than one review shows (%d)"
                % (job_info["name"], count, BATCH_LINES))
            continue
        if not batches or len(batches[-1]["pairs"] | job_info["pairs"]) > BATCH_LINES:
            batches.append({"names": [], "pairs": set(), "rules": {}, "files": []})
        batch = batches[-1]
        batch["names"].append(job_info["name"])
        batch["pairs"] |= job_info["pairs"]
        for path in job_info["paths"]:
            if path not in batch["files"]:
                batch["files"].append(path)
            batch["rules"].setdefault(path, set()).update(job_info["rules"][path])
    for i, batch in enumerate(batches, 1):
        if len(batch["files"]) > MAX_REQUEST_FILES:
            out("refused: %d files are in batch %d and one request takes %d; nothing requested"
                % (len(batch["files"]), i, MAX_REQUEST_FILES))
            return 1
        for path in batch["files"]:
            for n, rule in sorted(batch["rules"][path]):
                out("  %s: %s:%d" % (rule, path, n))
        out("batch %d of %d: %d flagged line(s) in %d file(s), for: %s"
            % (i, len(batches), len(batch["pairs"]), len(batch["files"]), ", ".join(batch["names"])))
        r = sh([sys.executable, "-I", os.path.join(D.FARM, "gt_farm_secrets.py"), "request"] + batch["files"])
        if r.returncode:
            return r.returncode
    if len(batches) == 1:
        out("after the accept, run the build again for: %s" % ", ".join(batches[0]["names"]))
    elif batches:
        out("run the accept for batch 1, then the next; after each accept, run the builds for that batch's names again")
    return 0


def resolve_tree(a):
    """One real path for --tree, set once, so admission, prefix handling and the runner all read the same folder
    (abspath drops `..` before a symlink is followed, which can name a different repo)."""
    if getattr(a, "tree", None) and a.tree.strip():
        try:
            os.stat(os.path.expanduser(a.tree))        # realpath's strict= needs Python 3.10; macOS ships 3.9
            a.tree = os.path.realpath(os.path.expanduser(a.tree))
        except OSError:
            pass        # a path the filesystem cannot follow stays as given, and admission refuses it
    return a


def off_command(a):
    import dart_off
    kind = "providers" if a.provider else "engines"
    try:
        dart_off.set_off(kind, a.name, on=a.on)
        if a.on and not a.provider:
            dart_off.bench_pass(a.name, lift=True)   # the owner's "back on" lifts a bench too
    except ValueError as e:
        print(e)
        return 2
    print(f"{a.name} turned {'on' if a.on else 'off'}")
    return 0


def main(argv=None):
    args = sys.argv[1:] if argv is None else list(argv)
    if args[:1] == ["review"] and "--job" in args:
        return keyed_review(args[1:])
    if args[:1] in (["build"], ["package-check"]) and "--job" in args:
        return keyed_build(args[0], args[1:])
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="what", required=True)
    for what in ("build", "package-check"):                # the same package arguments; package-check only reports
        b = sub.add_parser(what)
        b.add_argument("name")
        if what == "build":
            b.add_argument("--project", metavar="NAME", help="project recorded on the job (default: golden-thread)")
        b.add_argument("--brief-file", required=True)
        b.add_argument("--item", metavar="NAME",
                       help="the item this job builds (default: worked out from the job name)")
        b.add_argument("--build-id", metavar="ID",
                       help="that build's ID, B-<6 hex> (default: derived from the project and the item)")
        b.add_argument("--not-engine", action="append", default=[], metavar="ENGINE",
                       help="an engine that may not build this job (it wrote the tests)")
        b.add_argument("--edit", nargs="+", required=True)
        b.add_argument("--tests", nargs="+", required=True)
        b.add_argument("--read", nargs="*")
        b.add_argument("--hidden")
        b.add_argument("--excerpt", nargs="+", help="PATH=item[,item...]: each item is a def/class name or an inclusive line range N-M (1 <= N <= M)")
        b.add_argument("--tree")
        b.add_argument("--check", action="store_true")
        b.add_argument("--test-net", action="store_true",
                       help="tests start a server or make Unix sockets: localhost test ports and a short temp folder")
        b.add_argument("--passes-before", action="store_true",
                       help="allow a job whose tests pass on the unchanged copy")
        b.add_argument("--prior-work", help="the report prior_work.py wrote for this job (under a day old)")
        b.add_argument("--rounds", type=int, help="most rounds before the job reports failed (dart_step's default if left out)")
        b.add_argument("--reuses", help="what the job reuses from the report, or why none of it applies")
        b.add_argument("--changes-behavior", help="the old behaviour this job removes; every test the finder lists for it must be in --tests")
        b.add_argument("--hold", action="store_true", help="keep a passing change for your approval")
        b.add_argument("--direct", metavar="REASON",
                       help="build outside the dart-build-item workflow while the 'workflow-only' switch is on; "
                            "the reason is kept in direct-builds.jsonl")
        b.add_argument("--claude-first", action="store_true",
                       help="Claude's one turn is the first round, not the last, when the farm's checks and pacing allow")
        b.add_argument("--stub", action="append", default=[],
                       help="REL::QUALNAME[::KWARG] a new name the hidden test uses; its test_unchanged_* cases are then "
                            "run against the unchanged behaviour before anything is sent (check_hidden.py)")
        b.add_argument("--write-tests", action="store_true",
                       help="the job writes tests: --edit names only tests/test*.py files and --tests names exactly those modules")
        b.add_argument("--remove-test", action="append", default=[],
                       help="<module>:<Class>.<test_method> a test this test-writing job removes on purpose")
    sub.add_parser("accept-queued")                        # one owner review for every job a vague match stopped
    o = sub.add_parser("off")
    o.add_argument("name")
    o.add_argument("--provider", action="store_true", help="NAME is a provider, not an engine")
    o.add_argument("--on", action="store_true", help="turn it back on")
    v = sub.add_parser("review")
    v.add_argument("packet")
    v.add_argument("--model", default="gpt-6.2-sol")
    t = sub.add_parser("types")
    t.add_argument("--tree", required=True)
    t.add_argument("--base", default="main")
    t.add_argument("--replay", action="store_true")
    parsed = ap.parse_args(argv)
    if parsed.what == "off":
        return off_command(parsed)
    a = resolve_tree(parsed)
    if a.what == "types":
        return types_report(a)
    if a.what == "package-check":
        return package_check(a)
    if a.what == "accept-queued":
        return accept_queued(a)
    return build(a) if a.what == "build" else review(a)


if __name__ == "__main__":
    sys.exit(main())
