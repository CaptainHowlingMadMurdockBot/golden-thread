#!/usr/bin/env python3
"""dart_step.py JOB.json [--rounds N] [--check] | --resume ID | --cancel ID -- one build job: DART picks the engine, the engine edits a copy
of the build tree, gt_farm_accept.evaluate judges the copy (once per test module), a pass is held for the owner's
approval: a run never commits. `dart_step.py --apply HELD` commits it.

JOB.json: {"name": "...", "brief": "...", "edit": [paths], "read": [paths], "tests": [test modules],
           "generate": "dev/x.py"     -- optional: a committed script run in the box after the reply (page hashes)
  "hidden_tests": "folder"  -- optional: holds <module>.py for each test that is not committed yet,
           "passes_before": true     -- required when every test already passes on the unchanged copy,
           "excerpt": {path: [def/class names or [first, last] lines]}  -- optional, for large files
           "test_net": true  -- optional (macOS): tests may use reserved localhost ports and import cryptography,
           "tree": dir, "hold": true, "rounds": N  -- optional: what a restart needs (dart.py writes them; its "check" is a
           record only: a --check run sends nothing, keeps no state and is never restarted)
           "preflight": false  -- optional: send even when the unchanged copy looks unable ever to pass
           Preflight also checks that the grader sandbox can import the job's non-optional dependencies.}
Paths are relative to <tree>/golden-thread-plugin. --check runs the tests on the unchanged copy and sends nothing.
Every copy that is run or judged is `git archive` of the commit the job started on: uncommitted and untracked files
are not in it.

TESTS. "edit" never names a test or test-harness file (the grader's own rule). Each module in "tests" is either
committed and unchanged (taken from the commit the job started on, never from the working tree) or a file in "hidden_tests": a folder under the
home folder and outside the tree, which the packet never holds. A hidden test runs on the unchanged copy and then
in the grader after the visible ones; the engine hears nothing of its output; it is committed with the change only
when everything passes. Each copy that is judged holds one of the job's test modules, plus test modules it imports
(kept for the import, their own tests switched off). The verdict is evaluate()'s; this tool only adds refusals (no
test run, a changed file the grader did not see).

Before anything is sent the tests run on the unchanged copy. A failure there is normal (a new test before its
change), but a missing tool, module or test file, something the wall forbids, or a result the grader could never
accept stops the job (exit 3): no engine is asked. Every failed round in jobs.jsonl carries "category" and "error"
(first failing test and its error line, left out when the secrets scan hits it); "before" lists the modules that
already failed on the unchanged copy.

Sends through gt-farm's broker (`submit REF --class agent-code --job-id ID`), which scans for credentials and picks
among the owner's signed hosted engines (owner, 2026-11-27: build on OpenRouter). Every job is one line in jobs.jsonl.

CALLS AND WAITING. A job's calls are tickets on disk (gt_farm_tickets), taken just before the post, and the farm's
ticket status decides when they are used up; a farm that cannot count them runs nothing. A closed door, a busy or dead
broker and an empty answer are waited out (30 s, no deadline); an engine that gives nothing usable is left out of the
next asks. When no other engine is eligible, Claude (the owner's plan, via the CLI) gets one round, held to the weekly pacing line.

RECOVERY. A job's id is its name and a hash of its file. Its state is in ~/.gt-scratch/keep/dart/run/<id> (dart_jobs):
one run at a time, a heartbeat, every reply saved before it is graded, a passing change saved before it is landed or
held. dart_check.py restarts a job whose process is gone; `--resume ID` is what it runs. A restart grades a saved reply
before any new call and never lands or holds the same change twice. `--cancel ID` closes a job for good.
Engine-written code only ever runs in gt_confined's box (the one run_walled uses), on the grader's throwaway copy,
read-only there. So the tool's own code (grader, walled
runner, secrets scanner, levels, everything they import) comes from the installed release, never from the tree being
edited or its commits, and the scan's baseline is the committed one.

KNOWN LIMIT OF THIS LEVEL (gt_farm_accept itself; no guard is added here). The code under test runs inside the test
process, so it can forge the result: a wrong change can be accepted and committed, hidden tests or not. The grader's
source scan of the changed files narrows this but does not close it. Reproduced routes: A2, a module written under
the box's TMPDIR and imported through sys.path, switches the checks off; A6, listing tests/ without a name the scan
knows, reading the check tests from the read-only copy and printing a forged run in place of the real one. What
contains it: the code is in the commit, visible to a reader, and the owner approves the merge. A verdict that code
cannot reach needs the separate judge (level 2).

A job does not start while anything is staged or a merge (or the like) is unfinished, and it commits only the paths it
names, and only while HEAD is still the commit it started on (so of two jobs on one tree, the second to finish is
refused: give each parallel stream its own worktree). A passing change that does not end in that commit is taken out of the tree and index again; it is saved first
as a patch under ~/.gt-scratch/keep/dart/patches (`git apply` it from the tree's top). A killed process (SIGKILL)
cannot undo: the patch is there, and a later job refuses those files only if its "edit" names them."""
import collections
import argparse, ast, fcntl, glob, importlib.util, inspect, io, json, math, os, random, re, shlex, shutil, signal, subprocess, sys, tarfile, tempfile, time
import threading, uuid

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import dart_jobs as J  # noqa: E402
import dart_flow  # noqa: E402
import dart_stage_store  # noqa: E402
import dart_write  # noqa: E402
import dart_off  # noqa: E402  -- at import: its state files sit under the same HOME as everything here

def project_dir(tree):
    gt = os.path.join(tree, "golden-thread-plugin")
    tests = os.path.join(tree, "tests")
    flat = not os.path.lexists(gt) and os.path.isdir(tests) and not os.path.islink(tests)
    return tree if flat else gt


def prefix():
    return "" if os.path.normpath(PLUG) == os.path.normpath(TREE) else os.path.relpath(PLUG, TREE) + "/"


HOME = os.path.expanduser("~")
TREE = os.environ.get("DART_TREE") or os.path.join(HOME, "gt-worktrees/b0.23.0-rebuild")   # one worktree per parallel stream
PLUG = project_dir(TREE)

def state_dir(home):
    return os.environ.get("DART_STATE") or os.path.join(home, ".gt-scratch/keep/dart")

LOG = J.LOG
DROP = os.path.join(HOME, ".gt-scratch/farm")
PY = "/opt/homebrew/bin/python3" if os.path.isfile("/opt/homebrew/bin/python3") else sys.executable

def private_pattern(home):
    """What is never sent: local network addresses, and the user's own words (one regular expression per line in
    dart-private.txt). Home-folder paths are not private (owner, 2026-12-09). A file that cannot be used refuses:
    nothing is sent."""
    parts = [r"192\.168\.\d"]
    path = os.path.join(home, ".claude/golden-thread/dart-private.txt")
    try:
        if os.path.lexists(path):
            with open(path, encoding="utf-8") as fh:
                for line in fh.read().splitlines():
                    line = line.strip()
                    if line and not line.startswith("#"):
                        re.compile(line)
                        parts.append("(?:%s)" % line)
        return re.compile("|".join(parts))
    except (OSError, ValueError, re.error) as e:
        sys.exit("refused: %s cannot be used (%s); nothing sent" % (path, type(e).__name__))


PRIVATE = private_pattern(HOME)

def installed(pattern):
    """The newest release's scripts folder, or a path that does not exist: a missing install is farm_ready's to say,
    not a crash that leaves a restarted job open."""
    found = sorted(glob.glob(pattern), key=lambda p: [int(x) for x in p.split("/")[-2].split(".")])
    return found[-1] if found else os.path.join(HOME, ".claude/plugins/cache/not-installed/0/scripts")


FARM = installed(os.path.join(HOME, ".claude/plugins/cache/*/gt-farm/*/scripts"))
CORE = installed(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(FARM))), "gt/*/scripts"))
sys.dont_write_bytecode = True                # leave the installed release as it was installed
sys.path.insert(0, FARM)                      # never a folder under TREE: that code would run outside the box


UNREADABLE_WAITS = 5          # in a row, then the job stops
WAIT_S = 30
LONG_WAIT_S = 300
BACKOFF_MAX_S = 1920
BACKOFF_TOTAL_S = 6 * 3600
WAITED = [0.0, False]         # seconds waited since the last reply; whether the alert was sent
LAST_WAIT = ["", ""]          # code and reason of the last wait
PSEUDO = ("", "local", "agent")      # ticket names that are not a broker row
NEED_HOLD = [""]              # why this passing change may only be held
STOP_WHEN = [None]             # a job cancelled while DART waits: the wait must end at once


def nap(seconds):
    """Wait `seconds`, in steps of at most a second, and stop at once when the job is cancelled: a wait can be
    half an hour, and a cancelled job must not sit in it. The count and the alert come after the wait, not before
    it: a wait cut short by a cancellation adds nothing and says nothing."""
    started = time.monotonic()
    beat()
    end = started + seconds
    last_report = started
    while True:
        if STOP_WHEN[0] is not None and STOP_WHEN[0]():
            return
        now = time.monotonic()
        left = end - now
        if left <= 0:
            break
        if now - last_report >= 30:
            beat()
            print(f"waiting: {int(left)} seconds left", flush=True)
            last_report = now
        time.sleep(min(1, left))
    if STOP_WHEN[0] is not None and STOP_WHEN[0]():     # cancelled at the very end: nothing counted, nothing said
        return
    WAITED[0] += seconds
    if WAITED[0] >= LONG_WAIT_S and not WAITED[1]:
        WAITED[1] = True
        tell_long_wait()


sleep = nap


def note_wait(code, reason):
    LAST_WAIT[0], LAST_WAIT[1] = str(code), str(reason)


def progressed():
    WAITED[0], WAITED[1] = 0.0, False
    LAST_WAIT[:] = ["", ""]


def current_job_name():
    try:
        with open(EVENTS, "rb") as events:
            events.seek(0, os.SEEK_END)
            end = events.tell()
            start = max(0, end - 8192)
            events.seek(start)
            data = events.read(8192)
        lines = data.split(b"\n")
        if start and lines:
            lines = lines[1:]
        for line in reversed(lines):
            try:
                event = json.loads(line)
            except Exception:
                continue
            if isinstance(event, dict) and isinstance(event.get("job"), str):
                return event["job"]
    except Exception:
        pass
    return ""


def tell_long_wait():
    try:
        import re
        name = current_job_name()
        ref = "dart job=" + name if re.fullmatch(r"^[A-Za-z0-9._-]{1,120}$", name) else "dart"
        if CORE not in sys.path:
            sys.path.insert(0, CORE)
        import gt_notify
        message = "A DART job has waited more than 5 minutes for an engine or the farm service"
        level = "informational"                  # a full queue is normal: no pop-up (owner 2026-12-26)
        if LAST_WAIT[0] == "lotr_caller":
            level = "action_required"            # a real refusal: the owner must act
            message = (
                "A DART job has waited more than 5 minutes because LOTR refuses the farm broker (%s). "
                "Start gt_farm_lotr_serve.py from your own terminal window; it cannot be started from a Claude session."
                % (LAST_WAIT[1] or "no reason")
            )
        gt_notify.notify("dependency_unavailable", level, message, ref=ref)
    except Exception:
        pass


BEAT = [None]                 # the running job's beat. Only the job's own thread calls it, so a stuck call shows


def beat():
    if BEAT[0]:
        try:
            BEAT[0]()
        except OSError:
            pass


def use_tree(tree):
    global TREE, PLUG
    TREE = os.path.abspath(tree)
    PLUG = project_dir(TREE)


MARKETS = os.path.join(HOME, ".claude/plugins/known_marketplaces.json")


def tree_refused(tree):
    """-> "" or why no job may run on `tree`: it names none, or it is, holds or sits inside a folder that a
    `directory` marketplace reads (the live plugin source). Paths are compared by real path."""
    if not isinstance(tree, str) or not tree.strip():
        return "the job names no tree (dart.py build --tree DIR)"
    try:
        with open(MARKETS, encoding="utf-8") as fh:
            known = json.load(fh)
    except FileNotFoundError:
        return ""
    except (OSError, ValueError):
        return "%s cannot be read" % MARKETS
    if not isinstance(known, dict):
        return "%s cannot be read" % MARKETS
    mine = os.path.realpath(os.path.expanduser(tree))
    for name, entry in sorted(known.items()):
        src = entry.get("source") if isinstance(entry, dict) else None
        if not isinstance(src, dict) or src.get("source") != "directory":
            continue
        path = src.get("path")
        if not isinstance(path, str):
            continue
        live = os.path.realpath(os.path.expanduser(path))
        if mine == live or mine.startswith(live + os.sep) or live.startswith(mine + os.sep):
            return "%s is the live plugin source (marketplace %s reads %s)" % (tree, name, path)
    return ""


def tickets():
    """gt-farm's ticket module, from the installed release."""
    if FARM not in sys.path:
        sys.path.insert(0, FARM)
    import gt_farm_tickets
    return gt_farm_tickets


def farm_has(name, mark):
    """Whether the installed gt-farm script `name` holds `mark`."""
    try:
        with open(os.path.join(FARM, name), encoding="utf-8") as fh:
            return mark in fh.read()
    except OSError:
        return False


def farm_ready():
    """-> "" or why the installed gt-farm cannot run a job whose calls are counted."""
    if not os.path.isdir(FARM) or not os.path.isdir(CORE):
        return "gt-farm or gt is not installed"
    try:
        tickets()
    except ImportError:
        return "the installed gt-farm has no ticket module (gt_farm_tickets): install the farm release first"
    if not farm_has("gt_farm_broker.py", '"--job-id"'):
        return "the installed broker takes no --job-id: install the farm release first"
    return ""


SH_BEAT_S = 30


def sh(*a, **kw):
    beat()
    timeout = kw.pop("timeout", None)
    deadline = None if timeout is None else time.monotonic() + timeout
    proc = subprocess.Popen(a, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **kw)
    while True:
        wait = SH_BEAT_S
        if deadline is not None:
            left = deadline - time.monotonic()
            if left <= 0:
                proc.kill()
                proc.communicate()
                raise subprocess.TimeoutExpired(a, timeout)
            wait = min(wait, left)
        try:
            out, err = proc.communicate(timeout=wait)
        except subprocess.TimeoutExpired:
            beat()
        else:
            return subprocess.CompletedProcess(a, proc.returncode, out, err)


def read(root, rel):
    with open(os.path.join(root, rel), encoding="utf-8") as fh:
        return fh.read()


def spans(rel, wanted):
    """The [first, last] line pairs for `wanted`: def/class names (dotted for a method) or the pairs themselves."""
    found = {}
    if rel.endswith(".py"):
        def walk(node, prefix):
            for c in ast.iter_child_nodes(node):
                if isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    first = min([c.lineno] + [d.lineno for d in c.decorator_list])
                    found[prefix + c.name] = (first, c.end_lineno)
                    walk(c, prefix + c.name + ".")
                else:
                    walk(c, prefix)
        walk(ast.parse(read(PLUG, rel)), "")
    out = []
    for w in wanted:
        if isinstance(w, str) and w not in found:
            sys.exit("refused: %s has no def or class named %r" % (rel, w))
        out.append(tuple(found[w] if isinstance(w, str) else w))
    return out


STAND_IN = "<<dart withheld line %d>>"
STAND_IN_LINE = re.compile(r"^[ \t]*<<dart withheld line (\d+)>>[ \t]*$", re.M)
STAND_IN_NOTE = ("(A line reading <<dart withheld line N>> stands for a line of the file that is not sent. Where it "
                 "falls inside a SEARCH or REPLACE block, write it exactly as shown.)\n")


def text_hits(text, path):
    """[(line number, rule)] of the secrets scan over `text`, without the lines the owner accepted. Raises when the
    scan cannot run."""
    if FARM not in sys.path:
        sys.path.insert(0, FARM)
    import gt_farm_send as FS
    import gt_farm_levels as LV
    found = FS.secret_scanner(vault_dir())
    if not found or not found[0]:
        raise RuntimeError("the secrets scan could not be loaded")
    gt_secrets, rules = found[0]
    return sorted(set(LV.accepted_filter(gt_secrets.scan_text(text, rules), text, gt_secrets, path)))


def withheld(rel, text):
    """The numbers of the lines of file `rel` that no packet shows: flagged by the vague detector only. A line with a
    real key format stays, so the farm's scan still refuses the packet; so does everything when the scan cannot run."""
    try:
        import gt_farm_levels as LV
        hits = text_hits(text, os.path.join(PLUG, rel))
    except Exception:                                        # noqa: BLE001 -- the farm's own scan still judges
        return set()
    return ({n for n, rule in hits if rule in LV.VAGUE_RULES} -
            {n for n, rule in hits if rule not in LV.VAGUE_RULES})


def shown(rel):
    """File `rel` as a packet may show it: each withheld line replaced by its stand-in."""
    text = read(PLUG, rel)
    held = withheld(rel, text)
    if not held:
        return text
    return "".join(STAND_IN % n + "\n" if n in held else line
                   for n, line in enumerate(text.splitlines(True), 1))


NAMED_CALL = re.compile(r"`((?:\w+\.)?\w+)\(")


def with_named(rel, wanted, brief):
    """`wanted`, plus each function of the .py file `rel` that the task names as `name(` and the excerpt leaves out:
    line ranges go stale when another job lands first, and no reply can edit a function it was not shown."""
    if not rel.endswith(".py"):
        return wanted
    found = {}

    def walk(node, prefix):
        for c in ast.iter_child_nodes(node):
            if isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef)):
                found[prefix + c.name] = (min([c.lineno] + [d.lineno for d in c.decorator_list]), c.end_lineno)
            walk(c, prefix + c.name + "." if isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                 else prefix)
    walk(ast.parse(read(PLUG, rel)), "")
    sent, out = spans(rel, wanted), list(wanted)
    for name in dict.fromkeys(NAMED_CALL.findall(brief)):
        match = [name] if name in found else [k for k in found if k.endswith("." + name)]
        if len(match) == 1 and not any(a <= found[match[0]][0] and found[match[0]][1] <= b for a, b in sent):
            out.append(match[0])
    return out


def excerpt(rel, wanted):
    """Only the parts of a large file the job names: a def/class name (dotted for a method) or a [first, last]
    line pair. SEARCH/REPLACE still applies to the whole file."""
    lines = shown(rel).splitlines()
    parts = ["... (lines %d-%d) ...\n%s" % (a, b, "\n".join(lines[a - 1:b])) for a, b in spans(rel, wanted)]
    return "\n".join(parts) + "\n"


def vault_dir(home=None):
    """Return the configured Golden Thread vault directory."""
    if home is None:
        home = HOME
    env_vault = os.environ.get("GT_VAULT")
    if env_vault:
        return env_vault
    try:
        with open(os.path.join(home, ".claude/vault-config.json"), encoding="utf-8") as config_file:
            config = json.load(config_file)
        vault_path = config.get("vault_path") if isinstance(config, dict) else None
        if isinstance(vault_path, str) and vault_path:
            return os.path.expanduser(vault_path)
    except (OSError, UnicodeError, ValueError):
        pass
    return os.path.join(home, "Code.noindex/Obsidian")


def flagged(text):
    """True when the farm's secret scan hits `text`, or cannot run."""
    import gt_farm_send as FS
    import gt_farm_levels as L
    # A diff hunk carries a file's line again behind a "+" or "-": the owner's accepted line is the line itself, so the
    # marker is taken off before the check. Every line is still scanned; only the exact accepted lines clear.
    text = "\n".join(l[1:] if l[:1] in "+-" and l[:3] not in ("+++", "---") else l for l in text.split("\n"))
    return L.scan_hits(text, FS.secret_scanner(vault_dir())) != 0


def retry_feedback(answer, out):
    """The next round's feedback. A flagged last answer is left out and flagged output lines are dropped
    (owner, 2026-11-28): nothing flagged is sent back, and the retry still sees what failed."""
    head = "\n--- your last answer (DISCARDED: the files above are unchanged; answer against them) ---\n%s\n" % answer
    if re.match(r"a SEARCH text for .* matches 0 places", out):
        head = ("\n--- your last answer was discarded and is not repeated here: a SEARCH text in it was not the file's "
                "text. Copy every SEARCH line from the files above, character for character ---\n")
    elif flagged(answer):
        head = "\n--- your last answer was discarded and is not repeated here; the files above are unchanged ---\n"
    if flagged(out):
        out = "\n".join(l for l in out.splitlines() if not flagged(l))
    return head + "--- why it failed ---\n%s\n" % out


# Sent only to a job that writes tests: a hidden test stricter than the task fails every build of it.
TEST_RULES = ("Assert only what the TASK states, not one way of writing it. Unless the TASK gives the exact text, "
              "compare a path with os.path.realpath() on both sides (str() it first): a temporary folder is reached "
              "through a link on some systems, and '..' may be left in a joined path. If a test reads a source file, "
              "search the whole text for what the TASK names: one route or function may be written in two places, so "
              "do not cut the file into one block, and do not use a pattern that needs both ends on one line. In prose "
              "(a skill, a manual, a page), require only the words the TASK's test section names, no phrase of your "
              "own, and compare them ignoring case and with every run of white space as one space. When the TASK lists the "
              "cases, write those and no others. Never evaluate or run one line cut out of a source file: its variables "
              "are not yours to guess. Test behaviour by running the code rather than searching its source, and where one "
              "rule has several routes in, test every route. A test that starts node passes OPENSSL_CONF=/dev/null in "
              "that process's env.\n")


FAKE_VALUES_HEAD = ("Made-up test values. When a test needs a password, token or address with a password, use one of "
                    "these exactly, as a whole quoted literal under tests/; invent no other:")


def fake_values_section():
    """The owner's approved made-up test values (ADR-74) as a section of the brief, from the gt_secrets module the
    scan already loads. "" when the list is empty or cannot be loaded: the brief is then unchanged. The scan itself
    is not touched."""
    try:
        if FARM not in sys.path:
            sys.path.insert(0, FARM)
        import gt_farm_send as FS
        found = FS.secret_scanner(vault_dir())
        if not found or not found[0]:
            return ""
        gt_secrets = found[0][0]
        values = gt_secrets.load_fake_values(TREE)       # a list inside the tree being built counts for nothing
        values = [v for v in dict.fromkeys(values or []) if isinstance(v, str) and v.strip() and "\n" not in v]
    except Exception:                                    # noqa: BLE001 -- no list: the job runs as before
        return ""
    if not values:
        return ""
    return FAKE_VALUES_HEAD + "\n" + "".join("  %s\n" % v for v in values)


def packet(job, feedback):
    parts = ["### TASK\n%s\nEvery test module in INPUTS must pass.\n%s%s\n### INPUTS\n"
             % (job["brief"], TEST_RULES if job.get("write_tests") else "", fake_values_section())]
    for kind, paths in (("EDITABLE", job["edit"]), ("READ ONLY", job.get("read", []))):
        for rel in paths:
            wanted = job.get("excerpt", {}).get(rel)
            if kind == "EDITABLE" and not os.path.exists(os.path.join(PLUG, rel)):
                parts.append("--- %s file %s (new: it does not exist yet) ---\n" % (kind, rel))
                continue
            if wanted and kind == "EDITABLE":
                wanted = with_named(rel, wanted, job["brief"])
            body = excerpt(rel, wanted) if wanted else shown(rel)
            parts.append("--- %s file %s%s ---\n%s%s\n" % (kind, rel, " (parts only)" if wanted else "",
                                                            STAND_IN_NOTE if STAND_IN_LINE.search(body) else "", body))
    parts.append(feedback)
    parts.append("\n### RETURN CONTRACT\nCODE:\nAnswer ONLY with fenced blocks, one per change, each fence tagged `text` (a "
                 "block is an edit script, not a module). First line of a block: `FILE: <path>` (an EDITABLE path). Then one or more hunks exactly as:\n<<<<<<< SEARCH\n(lines "
                 "copied exactly from the file, enough to be unique)\n=======\n(replacement lines)\n>>>>>>> REPLACE\n"
                 "For a new file, after the FILE line write `NEW` on its own line and then the whole file.\n")
    return "".join(parts)


HUNK = re.compile(r"^<<<<<<< SEARCH\n(.*?)(?:^|(?<=\r))=======\n(.*?)(?:^|(?<=\r))>>>>>>> REPLACE$", re.S | re.M)
MARK = re.compile(r"^(<<<<<<< SEARCH|>>>>>>> REPLACE)$", re.M)


def whitespace_matches(text, wanted):
    """Return (start, end) spans of text where wanted differs only in tolerated whitespace."""
    if not wanted.strip(" \t\r\n"):
        return []

    def physical_lines(value):
        lines = []
        start = 0
        while start < len(value):
            match = re.search(r"\r\n|\r|\n", value[start:])
            if match:
                body_end = start + match.start()
                end = start + match.end()
                lines.append((value[start:body_end], value[body_end:end], start, body_end, end))
                start = end
            else:
                lines.append((value[start:], "", start, len(value), len(value)))
                break
        return lines

    source = physical_lines(text)
    search = physical_lines(wanted)
    if not search:
        return []

    first_body = search[0][0]
    first_has_indent = first_body.startswith((" ", "\t"))
    first_wanted = first_body.rstrip(" \t")
    if first_has_indent:
        first_wanted = first_wanted.lstrip(" \t")

    spans = []
    for index, source_line in enumerate(source):
        if index + len(search) > len(source):
            break

        body, _separator, line_start, body_end, _separator_end = source_line
        trimmed = body.rstrip(" \t")

        if first_has_indent:
            if trimmed.lstrip(" \t") != first_wanted:
                continue
            span_start = line_start
        elif first_wanted:
            if not trimmed.endswith(first_wanted):
                continue
            offset = len(trimmed) - len(first_wanted)
            indent_end = len(trimmed) - len(trimmed.lstrip(" \t"))
            if offset != indent_end and (offset == 0 or trimmed[offset - 1] not in " \t"):
                continue
            span_start = line_start + offset
        else:
            if trimmed:
                continue
            span_start = line_start

        matched = True
        span_end = body_end
        for line_number, wanted_line in enumerate(search):
            candidate = source[index + line_number]
            candidate_body, candidate_separator, _, candidate_body_end, candidate_end = candidate

            if line_number:
                wanted_body = wanted_line[0].strip(" \t")
                if candidate_body.strip(" \t") != wanted_body:
                    matched = False
                    break

            if wanted_line[1]:
                if not candidate_separator:
                    matched = False
                    break
                span_end = candidate_end
            else:
                span_end = candidate_body_end

        if matched:
            spans.append((span_start, span_end))

    return spans


def apply(reply, root, editable):
    """-> "" and the files changed, or why the reply cannot be applied."""
    if re.search(r"FILE:.*\nNEW$", reply, re.M):
        lines = reply.split("\n")
        lines[:-1] = [line + "\n" for line in lines[:-1]]

        fence = re.compile(r"```(\S*) *\n?")

        def fence_label(line):
            match = fence.fullmatch(line)
            return match.group(1) if match else None

        labels = [fence_label(line) for line in lines]
        if all(label is None for label in labels):
            return "the reply has no code block", []
        headers = [
            index for index, line in enumerate(lines)
            if line.startswith("FILE:") and (index == 0 or labels[index - 1] is not None)
        ]
        if not headers:
            return "the reply has no code block", []
        pairs = []
        for start, end in zip(headers, headers[1:] + [len(lines)]):
            if end < len(lines) and end > start + 1 and labels[end - 1]:
                end -= 1
            for index in range(end - 1, start, -1):
                if labels[index] == "":
                    end = index
                    break
            path = lines[start][len("FILE:"):].strip()
            pairs.append((path, "".join(lines[start + 1:end])))
    else:
        parts = re.split(r"^(?:`{3,}[\w-]*\n)?FILE:(.*)\n?", reply, flags=re.M)
        pairs = list(zip(parts[1::2], parts[2::2]))
        if MARK.search(parts[0]):
            if len(editable) != 1:
                return "a hunk comes before any FILE: line, and the job has more than one editable path", []
            pairs.insert(0, (editable[0], parts[0]))
        if not pairs:
            return "the reply has no FILE: line and no SEARCH/REPLACE hunk", []
    total = sum(len(HUNK.findall(body)) for _, body in pairs)
    hunk_number = 0
    texts = {}
    for path, body in pairs:
        rel = path.strip()
        if rel not in editable:
            return "a block names %r, which is not an editable path; the editable paths are exactly: %s" % (
                rel, ", ".join(editable)), []
        if body.startswith("NEW\n"):
            texts[rel] = body[4:]
            continue
        if rel not in texts and not os.path.isfile(os.path.join(root, rel)):
            return "the block for %s edits a file that does not exist; send the whole file as NEW" % rel, []
        if rel in texts:
            text = texts[rel]
        else:
            with open(os.path.join(root, rel), "r", encoding="utf-8", newline="") as fh:
                text = fh.read()
        hunks = HUNK.findall(body)
        if any(STAND_IN_LINE.search(part) for hunk in hunks for part in hunk):
            original = read(root, rel)               # the packet's line numbers are the file's before any hunk
            lines, held = original.splitlines(), withheld(rel, original)

            def put_back(part):
                return STAND_IN_LINE.sub(
                    lambda m: lines[int(m.group(1)) - 1] if int(m.group(1)) in held else m.group(0), part)
            hunks = [(put_back(old), put_back(new)) for old, new in hunks]
        if MARK.search(HUNK.sub("", body)) or any(MARK.search(old) or MARK.search(new) for old, new in hunks):
            return "a SEARCH/REPLACE hunk for %s is not finished: the reply is cut, or a mark is missing" % rel, []
        if not hunks:
            return "the block for %s has no SEARCH/REPLACE hunk" % rel, []
        for old, new in hunks:
            hunk_number += 1
            count = text.count(old)
            tolerant = []
            if old and count == 0:
                tolerant = whitespace_matches(text, old)
                count = len(tolerant)
            if not old or count != 1:
                if old and count == 0:
                    lines = re.split(r"\r\n|\r|\n", text)
                    for line in re.split(r"\r\n|\r|\n", old):
                        if line.strip() and line not in lines:
                            detail = "this SEARCH line is not a line of the file: " + line[:200]
                            break
                    else:
                        detail = "every SEARCH line is a line of the file, but they are not together there in this order"
                    return ("a SEARCH text for %s matches 0 places, not 1 (hunk %d of %d in the reply)\n%s" %
                            (rel, hunk_number, total, detail)), []
                return "a SEARCH text for %s matches %d places, not 1" % (rel, count if old else 0), []
            if tolerant:
                start, end = tolerant[0]
                text = text[:start] + new + text[end:]
            else:
                text = text.replace(old, new)
        texts[rel] = text
    for rel, text in texts.items():
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
    return "", sorted(texts)


class NotRun(Exception):
    """The walled runner would not run the tests."""


# Node treats an OpenSSL config it may not open (Homebrew's, which the wall hides) as fatal, so point it at an empty
# one. The wall is unchanged. A test that starts node with an environment of its own still has to pass this on.
TEST_ENV = "OPENSSL_CONF=/dev/null"
# One command for the preflight and the grader. discover, so the grader's planted check tests are found.
CMD = "%s PYTHONNOUSERSITE=1 %s -B -m unittest discover -s tests" % (TEST_ENV, PY)
BLOCK = re.compile(r"^={50,}\n(?:ERROR|FAIL): ([^\n]*)\n(?:[^-\n][^\n]*\n)?-{50,}\n(.*?)(?=^={50,}$|^-{50,}\nRan \d+ test|\Z)", re.S | re.M)
RAISED = re.compile(r"^(?:\w+\.)*\w*(?:Error|Exception|Exit|Expired|Interrupt)\b.*$", re.M)
WALL = re.compile(r"(?:PermissionError: \[Errno 1\]|Operation not permitted|OpenSSL configuration error|"
                  r"path to the Xcode folder|out of pty devices)")
# nested_note()'s line, printed raw or inside a repr(); not the source line that prints it (there a quote or a
# doubled backslash stands before the "\n").
BOXED = re.compile(r'''(?:^|(?<![\\"])\\n)(\[confined run failed: [^\]\n]*\])''', re.M)
LINE_END = re.compile(r"\n|(?<!\\)\\n")            # a real one, or one a repr() wrote


def failures(output):
    """-> [(test, its error line, its text)]; a module that died outside any test is one entry (its last lines)."""
    found = []
    for name, body in BLOCK.findall(output) or [("", "\n".join(output.strip().splitlines()[-30:]))]:
        hit = RAISED.search(body)
        lines = [l for l in body.splitlines() if l.strip() and not set(l.strip()) <= set("-=")]
        found.append((name, hit.group(0) if hit else (lines[-1] if lines else "no output"), body))
    return found


def provided(name, root, editable):
    """Whether a module that was not found is one the job writes, or one the tree has (a path the change may fix)."""
    parts = name.split(".")
    if any({parts[0], parts[-1]} & set(os.path.splitext(rel)[0].split("/")) for rel in editable):
        return True
    return any(parts[0] + ".py" in files or parts[0] in dirs for _, dirs, files in os.walk(root))


def source_texts(root):
    """The text of every source file in the copy the tests ran on."""
    out = []
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in ("_deps", ".git", "__pycache__")]
        for name in files:
            if name.endswith((".py", ".js", ".sh", ".html")):
                try:
                    with open(os.path.join(folder, name), encoding="utf-8", errors="replace") as fh:
                        out.append(fh.read())
                except OSError:
                    pass
    return out


def quoted(line, hit, texts):
    """Whether the wall words in `line` stand there as they do in a source file, with what is before or after them.
    One side is enough: adjacent string literals are joined in a syntax tree but not in the file."""
    for near in (line[max(0, hit.start() - 16):hit.end()], line[hit.start():hit.end() + 16]):
        if len(near) - len(hit.group(0)) < 8:                # too little to tell it from a real message
            continue
        for _ in range(3):                                   # each repr() around it doubled the backslashes
            if any(near in t for t in texts):
                return True
            near = near.replace("\\\\", "\\").replace("\\'", "'").replace('\\"', '"')
    return False


def wall_line(body, root):
    """The first line of `body` saying the box stopped something, else None. A failed assertion can print the tree's
    own source, which names the wall: a traceback's code lines, and words quoted from a source file, say nothing."""
    texts, code = None, False
    for line in LINE_END.split(body):
        if line.lstrip().startswith('File "'):
            code = True
            continue
        code = code and line.startswith("    ")
        if code:
            continue
        for hit in WALL.finditer(line):
            if line.startswith("[Errno") or (RAISED.match(line) and not line.startswith("AssertionError")):
                return line
            texts = source_texts(root) if texts is None else texts
            if not quoted(line, hit, texts):
                return line
    return None


def blocked(run, root, editable):
    """-> (category, test, line) when this failure is not the code under change, else None. Only positive evidence
    counts: a failed assertion or a missing name is how a new test looks before its change."""
    if run["rc"] == 0 and not run["timed_out"]:
        return None
    broke = BOXED.search(run["out"])
    if broke:
        return "sandbox restriction", "", broke.group(1)
    if run["rc"] in (126, 127):
        return "missing tool", "", failures(run["out"])[-1][1]
    for name, line, body in failures(run["out"]):
        gone = re.search(r"ModuleNotFoundError: No module named '([\w.]+)'", body)
        if gone and not provided(gone.group(1), root, editable):
            return "missing module", name, gone.group(0)
        wall = wall_line(body, root)
        if wall:
            return "sandbox restriction", name, wall
        tool = re.search(r"FileNotFoundError: \[Errno 2\] No such file or directory: '([^'/.]+)'", body)
        if tool and "subprocess.py" in body and not any(tool.group(1) == os.path.basename(r) for r in editable):
            return "missing tool", name, tool.group(0)
    return None


def safe(line, limit=1500):
    """One line fit to keep: left out when the farm's secret scan hits it (or cannot run), else cut short."""
    line = " ".join(str(line).split())
    try:
        hit = flagged(line)
    except Exception:                                        # noqa: BLE001 - no scan: keep nothing
        hit = True
    return "(left out: the secrets scan flagged it)" if hit else line[:limit]


def why_failed(run, root, editable):
    """-> (category, "module: test: error line") for one failed module."""
    if run["timed_out"]:
        category, name, line = "timeout", "", "no result before the time limit"
    else:
        found = blocked(run, root, editable)
        if found:
            category, name, line = found
        else:
            name, line, _ = failures(run["out"])[0]
            kind = line.split(":")[0].split(".")[-1]
            category = ("syntax error" if kind in ("SyntaxError", "IndentationError", "TabError") else
                        "import error" if kind in ("ImportError", "ModuleNotFoundError") else
                        "assertion" if kind == "AssertionError" else
                        "no output" if line == "no output" else "test error")
    return category, safe(": ".join(x for x in (run["module"], name, line) if x))


def held_out_fail(run, why, count, trial, editable):
    """The private diagnosis kept for the author after a held-out failure; feedback reveals no held-out details."""
    own = [m for m in BLOCK.finditer(run["out"]) if "test_sentinel_" not in m.group(1)]
    text = "\n".join(m.group(0) for m in own)
    if run["timed_out"]:
        category, detail = "timeout", "no result before the time limit"
    elif own:
        category, detail = why_failed({"module": "", "rc": 1, "timed_out": False, "out": text},
                                      trial, editable)
    else:
        category, detail = "no failure shown", safe(why.split(" Last output:")[0])
    line = "%d held-out test(s) failed" % count
    out = {
        "category": "hidden test failed",
        "error": line,
        "feedback": "the visible tests pass, but " + line +
                    ". They are not shown to you. Read the TASK again and handle every case it states.",
        "held_out": {"category": category, "error": detail},
        "output": text[-20000:],
    }
    if category == "sandbox restriction":
        out.update(category="sandbox restriction", error="held-out test: " + detail, stop=True)
    return out


# A job with "test_net": true is for tests that start a stand-in server: the box opens its reserved localhost ports
# (gt_confined test_net), tests/_wall hands those out for "port 0", and the packages such tests import are copied into
# _deps/ of the throwaway copy only. _deps is part of the grader's baseline, so it is never in a diff or a commit.
DEPS = ("cryptography", "cryptography-*", "cffi", "cffi-*", "_cffi_backend*", "pycparser")
DEPS_FROM = [os.path.join(HOME, "Library/Python/3.14/lib/python/site-packages"),
             "/opt/homebrew/lib/python3.14/site-packages"]          # the first folder holding a package wins


def deps(base):
    dest = os.path.join(base, "_deps")
    os.makedirs(dest)
    for pattern in DEPS:
        found = next(filter(None, (glob.glob(os.path.join(d, pattern)) for d in DEPS_FROM)), None)
        if not found:
            sys.exit("refused: \"test_net\" needs the package %r, which was not found; nothing sent" % pattern)
        for src in found:                                    # Homebrew's files are links: copy what they point at
            to = os.path.join(dest, os.path.basename(src))
            if os.path.isdir(src):
                shutil.copytree(src, to, ignore=shutil.ignore_patterns("__pycache__"))
            else:
                shutil.copy2(src, to)


def command(net):
    flat = (prefix() == "")
    parts = []
    if net:
        parts.extend(['$PWD/tests/_wall', '$PWD/_deps'])
    if flat:
        parts.append('$PWD')
    if parts:
        return 'PYTHONPATH="%s" ' % ':'.join(parts) + CMD
    return CMD


def nested_note():
    try:
        res = subprocess.run(["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)", "/usr/bin/true"],
                             capture_output=True, timeout=30)
        if b"sandbox_apply" in res.stderr:
            sys.__stderr__.write("\n[confined run failed: this test starts a box inside DART's box, which cannot nest; the test must replace preflight and judge]\n")
            sys.__stderr__.flush()
    except (OSError, subprocess.SubprocessError):
        pass


WORKERS_FILE = os.path.join(HOME, ".gt-scratch", "dart-workers.json")
ROTATE_FILE = os.path.join(HOME, ".gt-scratch", "dart-worker-next")
_WORKER_NAME = re.compile(r"[a-z][a-z0-9-]{0,30}")
_WORKER_HOME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_BUSY = {}
_BUSY_LOCK = threading.Lock()
_next_index = 0


def worker_plan():
    """[(name, home)] when the owner switched workers on, else [] (run locally). Never raises, never writes."""
    try:
        if os.environ.get("DART_LOCAL_TESTS") == "1":
            return []
        with open(WORKERS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or data.get("enabled") is not True:
            return []
        workers = data.get("workers")
        if not isinstance(workers, list) or not workers:
            return []
        plan = []
        for e in workers:
            if not isinstance(e, dict):
                continue
            name = e.get("name")
            if not isinstance(name, str) or not _WORKER_NAME.fullmatch(name):
                continue
            home = None
            if "home" in e:
                home = e["home"]
                if not isinstance(home, str) or not _WORKER_HOME.fullmatch(home):
                    continue
            plan.append((name, home))
        return plan
    except Exception:
        return []


def worker_command(module, home=None):
    pre = 'PYTHONPATH="$PWD" ' if prefix() == "" else ""
    cmd = pre + TEST_ENV + " PYTHONNOUSERSITE=1 python3.12 -B -m unittest discover -s tests -p " + module + ".py"
    if isinstance(home, str):
        cmd = 'HOME="$HOME/%s" ' % home + cmd
    return cmd


def _worker_run():
    try:
        import dart_worker_run
        return dart_worker_run.run_on_worker
    except Exception:
        return None


def _shared_next():
    """a counter shared by all processes: returns the number read, stores number+1. Never raises."""
    try:
        fd = os.open(ROTATE_FILE, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            raw = b""
            while True:
                chunk = os.read(fd, 4096)
                if not chunk:
                    break
                raw += chunk
            try:
                n = int(raw.decode("ascii").strip())
                if n < 0:
                    n = 0
            except Exception:
                n = 0
            os.lseek(fd, 0, os.SEEK_SET)
            os.ftruncate(fd, 0)
            os.write(fd, str(n + 1).encode("ascii"))
            return n
        finally:
            os.close(fd)
    except Exception:
        return os.getpid()


def _pick_index(names):
    start = _shared_next() % len(names)
    order = names[start:] + names[:start]
    try:
        import dart_worker_pick
        pick = getattr(dart_worker_pick, "pick_worker", None)
        if pick is not None:
            with _BUSY_LOCK:
                busy = dict(_BUSY)
            answer = pick(workers=order, busy=busy)
            if isinstance(answer, str) and answer in names:
                return names.index(answer)
    except Exception:
        pass
    return start


def _pick(names):
    return names[_pick_index(names)]


def _say(line):
    """print a worker line; text the real stdout cannot encode (lone surrogates) is escaped, never raised."""
    try:
        print(line, flush=True)
        return
    except UnicodeEncodeError:
        pass
    try:
        enc = getattr(sys.stdout, "encoding", None) or "utf-8"
        print(line.encode(enc, "backslashreplace").decode(enc, "replace"), flush=True)
    except Exception:
        pass


READY_LIMIT_S = 20            # one readiness question to a worker
READY_KEEP_S = 300            # how long its answer is remembered in this process
_READY = {}                   # worker name -> (when asked, ready, why not)


def ready_probe(name, home=None, run=subprocess.run):
    """Ask worker `name` whether it can take work: its own `dart_worker_update.py ready --python 3.12`, by ssh, as an
    argv list. -> (ready, why not). A script with no `ready` command (exit 2), no answer in time and no ssh all
    count as not ready. Never raises."""
    script = ".gt-worker/dart_worker_update.py"
    argv = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", name]
    if isinstance(home, str):
        argv.append('HOME="$HOME/%s"' % home)
        script = home + "/" + script
    argv += ["python3", "-B", script, "ready", "--python", "3.12"]
    try:
        done = run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=READY_LIMIT_S)
    except subprocess.TimeoutExpired:
        return False, "no answer in %d s" % READY_LIMIT_S
    except OSError:
        return False, "ssh unavailable"
    except Exception as e:                           # noqa: BLE001 -- a probe that cannot run is a worker not ready
        return False, type(e).__name__
    if done.returncode == 0:
        return True, ""
    if done.returncode == 2:
        return False, "no ready command"
    said = [l.strip() for l in str(getattr(done, "stdout", "") or "").splitlines() if l.strip()]
    return False, (said[-1][:80] if said else "exit %s" % done.returncode)


def worker_ready(name, home=None, probe=None):
    """ready_probe's answer for `name`, asked once and remembered for READY_KEEP_S seconds. -> (ready, why not)."""
    now = time.monotonic()
    kept = _READY.get(name)
    if kept is not None and now - kept[0] < READY_KEEP_S:
        return kept[1], kept[2]
    ok, why = (probe or ready_probe)(name, home)
    _READY[name] = (time.monotonic(), bool(ok), why)
    return bool(ok), why


def test(root, modules, net=False, remote=True):
    """The unchanged copy, one module at a time. -> one {module, rc, timed_out, out} per module. Never a verdict on
    an engine's work: that is judge()."""
    runs = []
    for m in modules:
        if not net:
            plan = worker_plan() if remote else None
            run_on_worker = _worker_run() if plan else None
            if run_on_worker is not None:
                first = _pick_index([p[0] for p in plan])
                name = home = None
                not_ready = []
                for cand, cand_home in plan[first:] + plan[:first]:      # the next worker before running locally
                    ok, why = worker_ready(cand, cand_home)
                    if ok:
                        name, home = cand, cand_home
                        break
                    if cand not in [x[0] for x in not_ready]:
                        not_ready.append((cand, why))
                if name is None:
                    for cand, why in not_ready:
                        _say("  %s not ready (%s): running %s locally" % (cand, why, m))
                    run_on_worker = None
            if run_on_worker is not None:
                with _BUSY_LOCK:
                    _BUSY[name] = _BUSY.get(name, 0) + 1
                try:
                    w = run_on_worker(name, root, ["sh", "-c", worker_command(m, home=home)],
                                      "t" + uuid.uuid4().hex[:20], timeout=600)
                finally:
                    with _BUSY_LOCK:
                        _BUSY[name] -= 1
                if w["rc"] is not None or w["timed_out"]:
                    wout, werr = w["out"], w["err"]
                    wlines = (wout + werr).splitlines()
                    runs.append({"module": m, "rc": w["rc"], "timed_out": w["timed_out"], "out": wout + "\n" + werr})
                    _say("  %s [on %s]: rc %s, %s" % (m, name, w["rc"], wlines[-1][:160] if wlines else "no output"))
                    continue
                _say("  %s unavailable (%s): running %s locally" % (name, w["reason"], m))
        import gt_farm_workspace as W
        r = W.run_walled(root, "%s -p %s.py" % (command(net), m), timeout=600, **({"test_net": True} if net else {}))
        if "refused" in r:
            nested_note()
            raise NotRun(r["refused"])
        out = r["out"] if isinstance(r["out"], str) else r["out"].decode("utf-8", "replace")
        err = r["err"] if isinstance(r["err"], str) else r["err"].decode("utf-8", "replace")
        tail = (out + err).strip().splitlines()
        print("  %s: rc %s, %s" % (m, r["rc"], tail[-1][:160] if tail else "no output"), flush=True)
        runs.append({"module": m, "rc": r["rc"], "timed_out": r["timed_out"], "out": out + "\n" + err})
    return runs


def generator_problem(job, rev):
    """-> "" or why job["generate"] may not be used: one committed, unchanged script that the job does not edit."""
    rel = job.get("generate")
    if rel is None:
        return ""
    if not isinstance(rel, str) or os.path.isabs(rel) or os.path.normpath(rel) != rel or rel.split("/")[0] == "..":
        return "\"generate\" must be one plain path inside the plugin folder"
    if rel.lower() in [r.lower() for r in job.get("edit", [])]:
        return "\"generate\" is also in \"edit\""
    full = prefix() + rel
    if (sh("git", "-C", TREE, "cat-file", "-e", rev + ":./" + full).returncode
            or sh("git", "-C", TREE, "status", "--porcelain", "--", full).stdout.strip()):
        return "\"generate\" must be a committed, unchanged file: %s" % rel
    return ""


def generate(job, base, rev, trial):
    """Run the job's committed script on a throwaway copy of the replied-to workspace, in the box, and copy back only
    the editable files (a page hash is one). The script comes from the base, never from the reply. -> "" or why."""
    rel = job.get("generate")
    if not rel:
        return ""
    import gt_farm_workspace as W
    C = W._core("gt_confined")
    if C is None:
        return "the generator was not run: gt's confined runner was not found"
    with tempfile.TemporaryDirectory(dir=os.path.dirname(trial)) as tmp:
        copy = os.path.join(os.path.realpath(tmp), "golden-thread-plugin")
        shutil.copytree(trial, copy, symlinks=True, ignore=shutil.ignore_patterns(".git"))
        shutil.rmtree(os.path.join(copy, "tests"), ignore_errors=True)
        export(rev, prefix() + "tests", copy)
        os.makedirs(os.path.dirname(os.path.join(copy, rel)), exist_ok=True)
        if os.path.lexists(os.path.join(copy, rel)):
            os.remove(os.path.join(copy, rel))
        shutil.copyfile(os.path.join(base, rel), os.path.join(copy, rel))
        r = C.run(copy, [sys.executable, "-B", rel], shell=False, writable_tree=True, timeout=120)
        reaped = r.get("status") == "infra" and (r.get("why") or "").startswith("reap unconfirmed") and not r.get("strays")
        if not (r.get("status") == "ran" or reaped) or r.get("rc") != 0 or r.get("timed_out"):
            out = ((r.get("out") or b"") + (r.get("err") or b"")).decode("utf-8", "replace")
            return safe("the generator failed (%s): %s" % (r.get("why") or "rc %s" % r.get("rc"), out.strip()[-200:]))
        for name in job["edit"]:
            made, into = os.path.join(copy, name), os.path.join(trial, name)
            if os.path.realpath(made) != made or not os.path.isfile(made) or os.path.islink(into):
                continue
            shutil.copyfile(made, into)
    return ""


def vet(job, hidden_dir, work, rev):
    """Refuse (exit) a job whose test files the engine could touch or see. -> ({module: snapshot of its hidden test},
    (category, line) when a test file is missing, else None). The snapshot is what is judged and committed."""
    if job.get("write_tests"):
        why = dart_write.refuse(job)
        if why:
            sys.exit("refused: %s; nothing sent" % why)
    import gt_farm_accept as A
    for key in ("edit", "read", "keep"):
        for rel in job.get(key, []):
            if os.path.isabs(rel) or os.path.normpath(rel) != rel or rel.split("/")[0] == "..":
                sys.exit("refused: %r in %r is not a plain path inside the plugin folder; nothing sent" % (rel, key))
    for rel in job["edit"]:
        if not job.get("write_tests"):
            why = A._scope([rel, rel.lower()], (), (), ())[1]      # the grader's rule, in either letter case
            if why:
                sys.exit("refused: \"edit\" names a test or test-harness file: %s; nothing sent" % why[0])
        if os.path.realpath(os.path.join(PLUG, rel)) != os.path.join(os.path.realpath(PLUG), rel):
            sys.exit("refused: %r in \"edit\" goes through a link; nothing sent" % rel)
    why = generator_problem(job, rev)
    if why:
        sys.exit("refused: %s; nothing sent" % why)
    mods = job.get("tests") or []
    if not mods or len(set(mods)) != len(mods) or not all(re.fullmatch(r"test\w*", m) for m in mods):
        sys.exit("refused: \"tests\" must name at least one test module (test...), each once; nothing sent")
    folder = ""
    if hidden_dir:
        folder = os.path.realpath(hidden_dir)
        tree, home = os.path.realpath(TREE), os.path.realpath(HOME)
        inside = lambda a, b: (a.lower() + os.sep).startswith(b.lower() + os.sep)
        if not os.path.isdir(folder) or not inside(folder, home) or inside(folder, tree) or inside(tree, folder):
            sys.exit("refused: \"hidden_tests\" must be a folder under the home folder (the sandbox hides it) and "
                     "outside the build tree; nothing sent")
        for rel in job["edit"] + job.get("read", []):
            if inside(os.path.realpath(os.path.join(PLUG, rel)), folder):
                sys.exit("refused: %r reaches into the hidden tests; nothing sent" % rel)
    hidden, missing = {}, None
    for m in mods:
        rel = prefix() + "tests/%s.py" % m
        committed = not sh("git", "-C", TREE, "cat-file", "-e", rev + ":./" + rel).returncode
        src = os.path.join(folder, m + ".py") if folder else ""
        if src and os.path.lexists(src):
            if committed or os.path.lexists(os.path.join(TREE, rel)):
                sys.exit("refused: %s is both a hidden test and a file in the tree; a hidden test needs a new name; "
                         "nothing sent" % m)
            if os.path.islink(src) or not os.path.isfile(src) or not A._hidden_count([src]):
                sys.exit("refused: hidden test %s is not a plain file with a test in it; nothing sent" % m)
            os.makedirs(os.path.join(work, "hidden"), exist_ok=True)
            hidden[m] = shutil.copyfile(src, os.path.join(work, "hidden", m + ".py"))
        elif committed:
            if sh("git", "-C", TREE, "status", "--porcelain", "--", rel).stdout.strip():
                sys.exit("refused: uncommitted changes in the job's test %s: tests are taken as committed (commit "
                         "it, or supply new tests under a new name in \"hidden_tests\"); nothing sent" % rel)
        elif os.path.lexists(os.path.join(TREE, rel)):
            sys.exit("refused: %s is not committed: move it to the job's \"hidden_tests\" folder; nothing sent" % rel)
        elif not job.get("write_tests"):
            missing = ("missing test file", safe("tests/%s.py is neither committed nor a hidden test" % m))
    return hidden, missing


def imported(path):
    """The module names a Python file imports; none when it cannot be read (its own run will say so)."""
    try:
        with open(path, "rb") as fh:
            tree = ast.parse(fh.read())
    except (OSError, SyntaxError, ValueError):
        return set()
    return {name.split(".")[0] for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))
            for name in ([a.name for a in n.names] if isinstance(n, ast.Import) else [n.module or ""])}


# older Pythons have no tarfile filter; the archive is git's own, of a commit in this repository
TAR_FILTER = {"filter": "data"} if hasattr(tarfile, "data_filter") else {}


def export(rev, path, base):
    """Unpack `path` as commit `rev` has it (no uncommitted or untracked file) into the copy `base`."""
    tar = subprocess.run(["git", "-C", TREE, "archive", "--format=tar", rev, path], capture_output=True,
                         check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(tar)) as t:
        p = prefix()
        if not p:
            os.makedirs(base, exist_ok=True)
            t.extractall(base, **TAR_FILTER)
        elif p == os.path.basename(base) + "/":
            t.extractall(os.path.dirname(base), **TAR_FILTER)
        else:
            os.makedirs(base, exist_ok=True)
            members = []
            for m in t.getmembers():
                if m.name == p.rstrip("/"):
                    continue
                if m.name.startswith(p):
                    m.name = m.name[len(p):]
                members.append(m)
            t.extractall(base, members=members, **TAR_FILTER)


def read_tests(job):
    """For a write-tests job: the test modules the job lists to read (its new module is not in the tree yet, so
    nothing it imports would be kept otherwise). Empty for any other job."""
    if not job.get("write_tests"):
        return []
    out = []
    # `keep` (owner-agreed 2026-12-15): test files the grader's copy keeps WITHOUT their text going into the packet, so
    # a test file the packet scan must not see (a loopback address in it) can still be imported by the new test.
    for rel in list(job.get("read") or []) + list(job.get("keep") or []):
        parts = rel.replace("\\", "/").split("/")
        if "tests" in parts[:-1] and parts[-1].startswith("test") and parts[-1].endswith(".py"):
            if parts[-1][:-3] not in out:
                out.append(parts[-1][:-3])
    return out


def committed_tests(base, rev, modules, hidden=(), also=()):
    """Replace the copy's tests/ with commit `rev`'s, keeping only the job's test modules and the test modules they import
    (their own tests switched off: the job does not name them); and drop test files in folders the grader would plant
    its check tests in before tests/ (discover would never see them there)."""
    import gt_farm_accept as A
    shutil.rmtree(os.path.join(base, "tests"), ignore_errors=True)
    export(rev, prefix() + "tests", base)
    have = {os.path.basename(f)[:-3]: f for f in glob.glob(os.path.join(glob.escape(base), "tests", "*.py"))}
    seeds = [m for m in also if m in have and m not in modules]       # a write-tests job's new module is not in the tree
    todo = [have[m] for m in modules if m in have] + [have[m] for m in seeds] + list(dict(hidden).values())
    keep = set(modules) | set(seeds)
    while todo:                                      # through helpers too: a helper may import a test module
        for m in imported(todo.pop()):
            if m in have and m not in keep:
                keep.add(m)
                todo.append(have[m])
    for m, f in have.items():
        if m.startswith("test"):
            if m not in keep:
                os.remove(f)
            elif m not in modules:                   # imported only: as before, its tests are not run
                with open(f, "a", encoding="utf-8") as fh:
                    fh.write("\n\ndef load_tests(loader, tests, pattern):  # dart_step: imported by a job test\n"
                             "    return type(tests)()\n")
    while True:
        dirs = A._test_dirs(base)
        if not dirs or dirs[0] == "tests":
            return
        for n in os.listdir(os.path.join(base, dirs[0])):
            rel = (dirs[0] + "/" + n).lstrip("/")
            if n.endswith(".py") and A._is_test_file(rel):
                os.remove(os.path.join(base, rel))


def preflight(base, job, hidden):
    """The job's tests on the unchanged copy. -> ((category, line) when they can never pass here, else None;
    {module: first failure} for what fails before the change, which is normal for a new test)."""
    import gt_farm_accept as A
    root = base
    if hidden:                                       # its own copy: the judged copies start without them
        root = os.path.join(os.path.dirname(base), "before", "golden-thread-plugin")
        shutil.copytree(base, root, symlinks=True)
        for m, src in hidden.items():
            shutil.copyfile(src, os.path.join(root, "tests", m + ".py"))
    before, stop = {}, None
    JOBSAVE_BEFORE[0] = ""
    try:
        runs = test(root, job["tests"], job.get("test_net") is True, remote=not hidden)
    except NotRun as e:
        return ("not run", safe(e)), before
    JOBSAVE_BEFORE[0] = "\n".join(r["out"] for r in runs)
    for r in runs:
        m, parsed = r["module"], A._parse(r["out"])
        if re.search(r"^Ran 0 tests? in", r["out"], re.M):
            return ("no tests", safe("%s runs zero tests" % m)), before
        if parsed["tampered"]:
            stop = stop or ("unreadable", safe("%s: the grader cannot read this test's output (it prints summary-like "
                                               "lines)" % m))
        walled = blocked(r, root, job["edit"])
        if walled:
            stop = stop or why_failed(r, root, job["edit"])
        elif m not in hidden and re.search(r"unittest\.loader\._FailedTest|^ERROR: setUp(Class|Module) ", r["out"], re.M):
            stop = stop or ("count mismatch", safe("%s fails before any of its tests run, and the grader wants as many "
                                                   "tests after the change as before: supply it as a hidden test" % m))
        if r["rc"] == 0 and not r["timed_out"]:
            continue
        category, line = why_failed(r, root, job["edit"])
        before[m] = {"category": category, "error": line}
        print("  before the change %s fails (%s): %s" % (m, category, line))
        if m not in hidden:
            print("    note: that test is committed and unchanged. Check that the files in \"edit\" can make it pass.")
    if hidden:
        shutil.rmtree(root, ignore_errors=True)
    return stop, before


def net_retry(base, job, hidden, stop, before):
    """Retry preflight with test networking when its failure specifically shows that networking support is needed."""
    original_stop, original_before = stop, before
    if stop is None or "test_net" in job or job.get("write_tests"):
        return original_stop, original_before
    permission = (stop[0] == "sandbox restriction" and
                  stop[1].endswith("PermissionError: [Errno 1] Operation not permitted"))
    missing = (stop[0] == "missing module" and
               re.search(r"No module named ['\"]?(?:cryptography|cffi|_cffi_backend)(?:[.'\"]|$)", stop[1]))
    if not (permission or missing):
        return original_stop, original_before
    try:
        globals()["deps"](base)
    except SystemExit:
        shutil.rmtree(os.path.join(base, "_deps"), ignore_errors=True)
        return original_stop, original_before
    job["test_net"] = True
    retried_stop, retried_before = globals()["preflight"](base, job, hidden)
    if retried_stop is None:
        print("  test_net was switched on automatically")
        return retried_stop, retried_before
    del job["test_net"]
    shutil.rmtree(os.path.join(base, "_deps"), ignore_errors=True)
    return original_stop, original_before


def boxed(runs, net=False):
    """The grader's runner: gt_confined's box (run_walled's), on the grader's own throwaway copy, READ-ONLY. Writable,
    engine code could add a module beside itself, import it and switch checks off (security review, 2026-11-29). The
    price: the grader's check-test file cannot delete itself there, so code under test can read it (see KNOWN LIMIT).
    Never runs unconfined."""
    def run(workspace, args, *, timeout=300.0, max_out=200000, env=None, **_):
        import gt_farm_workspace as W
        C = W._core("gt_confined")
        if C is None:
            raise NotRun("gt's confined runner (gt_confined) was not found")
        # node is installed but cannot open Homebrew's OpenSSL config inside the box (2026-12-05): give it none
        r = C.run(os.path.realpath(workspace), args["command"], shell=True, writable_tree=False,
                  timeout=W._confined_timeout(timeout), env=dict(env or {}, OPENSSL_CONF="/dev/null"), max_out=max_out, **({"test_net": True} if net else {}))
        why = r.get("why") or ""
        reaped = (r.get("status") == "infra" and why.startswith("reap unconfirmed") and r.get("rc") is not None
                  and not r.get("strays"))                     # as run_walled: the command's result stands
        if r.get("status") == "infra" and not reaped:
            nested_note()
            raise NotRun(why or "the confined run could not start")
        rc = r.get("rc") if reaped or r.get("status") == "ran" else None          # "fail": never a pass
        notes = [n for n, on in (("timed out", r.get("timed_out")), ("output truncated", r.get("truncated"))) if on]
        out = ((r.get("out") or b"") + (r.get("err") or b"")).decode("utf-8", "replace")
        runs.append({"out": out, "timed_out": bool(r.get("timed_out"))})
        return "exit %s%s\n%s" % (rc, " (%s)" % ", ".join(notes) if notes else "", out)
    return run


def line_review(lines, patch=None, builder=None, task=""):
    """The os calls the grader let through only because the file already made them: no model is asked (release 2: DART
    makes no review call of its own). -> "" when there are none, else why the change is held for the owner to read."""
    if not lines:
        return ""
    where = ", ".join("%s:%d" % (x["file"], x["line"]) for x in lines)
    return "it makes os calls the grader let through only because the file already made them; read %s" % where


def drop_source_scan(A):
    """Owner, 2026-12-05: on macOS, whose box passed tests/test_dart_box_isolation.py, the grader no longer refuses
    Python source for reaching into process or test facilities. A compiled module is still refused, and so are the
    scope, harness and shadowing checks. The in-box test result stays forgeable until the separate judge is wired in."""
    if sys.platform != "darwin" or getattr(A._tamper_scope, "dart_no_source_scan", False):
        return
    scan = A._tamper_scope

    def binaries_only(files, *args, **kw):
        return scan([f for f in files if not A._norm(f).lower().endswith(A._PY_SUFFIXES)], *args, **kw)

    binaries_only.dart_no_source_scan = True
    A._tamper_scope = binaries_only


def graded(trial, job, hidden, changed):
    """gt_farm_accept.evaluate on one workspace the reply was applied to. `hidden`: {} or the one module's snapshot.
    -> (its result, None when it passes, else {category, error, feedback}). The feedback never holds anything a
    hidden-test run printed."""
    import gt_farm_accept as A
    drop_source_scan(A)
    runs = []                                        # evaluate runs: unchanged copy, visible tests, hidden tests
    net = job.get("test_net") is True
    ev = A.evaluate(trial, test_command=command(net), allow=tuple(job["edit"]), timeout=600,
                    hidden_tests={"tests/%s.py" % m: p for m, p in hidden.items()} or None, runner=boxed(runs, net),
                    **({"repeated_calls": True} if "repeated_calls" in inspect.signature(A.evaluate).parameters else {}))
    JOBSAVE_TESTS.append("\n".join(r["out"] for r in runs))
    unseen = sorted(set(changed) - set(ev["changed_files"]))
    need = max(1, A._hidden_count(hidden.values()))
    if ev["ok"] and ev["tests_ran"] >= need and not unseen:
        NEED_HOLD[0] = line_review(ev.get("review_lines")) or NEED_HOLD[0]
        return ev, None
    reason = ev["why"].split(" Last output:")[0]
    fail = {"category": "rejected", "error": reason, "feedback": reason}
    if ev["ok"] and unseen:
        fail.update(category="not judged", error="a changed file is not in the graded patch: " + ", ".join(unseen))
        fail["feedback"] = fail["error"]
    elif ev["ok"]:
        fail.update(category="no tests", error="only %d test(s) ran, %d needed" % (ev["tests_ran"], need))
        fail["feedback"] = fail["error"]
    elif ev["out_of_scope"]:
        fail["category"] = "out of scope"
    elif len(runs) > 2:                              # the hidden run: private details are kept only for the author
        fail.update(held_out_fail(runs[2], ev["why"], ev["tests_failed"], trial, job["edit"]))
    elif len(runs) == 2:
        own = [m for m in BLOCK.finditer(runs[1]["out"]) if "test_sentinel_" not in m.group(1)]
        text = "\n".join(m.group(0) for m in own)
        if runs[1]["timed_out"]:
            fail["category"] = "timeout"
        elif own:
            fail["category"], fail["error"] = why_failed({"module": "", "rc": 1, "timed_out": False, "out": text},
                                                         trial, job["edit"])
        text = re.sub(r"(?:/private)?/var/folders/[^\s\"']*?/patched\b", ".", text)
        fail["feedback"] = reason + "\n" + re.sub(r"(?:/private)?/var/folders/[^\s\"']+", "TMPDIR", text)[-6000:]
    fail["error"] = safe(fail["error"])
    return ev, fail


def write_run(root, net=False):
    def run(command):
        import gt_farm_workspace as W
        C = W._core("gt_confined")
        if C is None:
            raise NotRun("gt's confined runner (gt_confined) was not found")
        r = C.run(os.path.realpath(root), command, shell=True, writable_tree=False,
                  timeout=W._confined_timeout(600), env={"OPENSSL_CONF": "/dev/null"},
                  max_out=200000, **({"test_net": True} if net else {}))
        why = r.get("why") or ""
        reaped = (r.get("status") == "infra" and why.startswith("reap unconfirmed") and r.get("rc") is not None
                  and not r.get("strays"))
        if r.get("status") == "infra" and not reaped:
            nested_note()
            raise NotRun(why or "the confined run could not start")
        rc = r.get("rc") if reaped or r.get("status") == "ran" else -1
        output = ((r.get("out") or b"") + (r.get("err") or b"")).decode("utf-8", "replace")
        return rc, output, bool(r.get("timed_out"))
    return run


def write_before(base, job):
    before = {}
    net = job.get("test_net") is True
    for m in job["tests"]:
        path = os.path.join(base, "tests", m + ".py")
        if os.path.exists(path):
            recs, why = dart_write.records(base, m, write_run(base, net))
            if why:
                return {}, ("not run", safe("tests/%s.py cannot be run before the change: %s" % (m, why)))
            before[m] = recs
        else:
            before[m] = {}
    return before, None


def brief_gaps(brief, hidden):
    """Hidden assertion literals not stated in the brief; for a terminal-only preflight warning."""
    gaps = set()
    for path in hidden.values():
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                tree = ast.parse(fh.read())
        except (OSError, SyntaxError, ValueError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Assert):
                expressions = (node.test, node.msg)
            elif isinstance(node, ast.Call) and isinstance(node.func, (ast.Attribute, ast.Name)):
                name = node.func.attr if isinstance(node.func, ast.Attribute) else node.func.id
                if not name.startswith("assert"):
                    continue
                expressions = (*node.args, *(keyword.value for keyword in node.keywords))
            else:
                continue
            for expression in expressions:
                if expression is None:
                    continue
                for child in ast.walk(expression):
                    if not isinstance(child, ast.Constant):
                        continue
                    value = child.value
                    if isinstance(value, str):
                        if len(value.strip()) < 4 or value in brief:
                            continue
                    elif isinstance(value, (int, float)) and not isinstance(value, bool):
                        if abs(value) < 10 or re.search(
                                r"(?<![\w.])" + re.escape(str(value)) + r"(?![\w.])", brief):
                            continue
                    else:
                        continue
                    gaps.add(repr(value)[:60])
    return sorted(gaps)


def sandbox_imports(base, job, run):
    """Return why the grader sandbox cannot import a required external module, or None."""
    names = set()

    def caught(kind):
        if kind is None:
            return True
        if isinstance(kind, (ast.Tuple, ast.List)):
            return any(caught(item) for item in kind.elts)
        name = kind.id if isinstance(kind, ast.Name) else kind.attr if isinstance(kind, ast.Attribute) else ""
        return name in ("ImportError", "ModuleNotFoundError", "Exception")

    class Imports(ast.NodeVisitor):
        def __init__(self):
            self.optional = 0

        def visit_Import(self, node):
            if not self.optional:
                names.update(alias.name.split(".")[0] for alias in node.names
                             if alias.name.split(".")[0] not in ("__future__", "__main__"))

        def visit_ImportFrom(self, node):
            if (not self.optional and not node.level and node.module
                    and node.module.split(".")[0] not in ("__future__", "__main__")):
                names.add(node.module.split(".")[0])

        def visit_Try(self, node):
            optional = any(caught(handler.type) for handler in node.handlers)
            if optional:
                self.optional += 1
            for child in node.body:
                self.visit(child)
            if optional:
                self.optional -= 1
            for handler in node.handlers:
                self.visit(handler)
            for child in node.orelse:
                self.visit(child)
            for child in node.finalbody:
                self.visit(child)

        visit_TryStar = visit_Try

    paths = [os.path.join(base, rel) for rel in job.get("edit", [])]
    paths += [os.path.join(base, "tests", m + ".py") for m in job.get("tests", [])]
    for path in paths:
        try:
            with open(path, "rb") as fh:
                tree = ast.parse(fh.read())
        except (OSError, SyntaxError, ValueError):
            continue
        Imports().visit(tree)

    names = {name for name in names
             if name not in sys.stdlib_module_names and not provided(name, base, [])}
    if not names:
        return None
    ordered = sorted(names)
    code = ("import importlib\n"
            "for name in %r:\n"
            " try:\n"
            "  importlib.import_module(name)\n"
            " except Exception:\n"
            "  print('@@MISSING ' + name)\n") % ordered
    command_line = "%s -B -c %s" % (shlex.quote(globals().get("PY", "python3")), shlex.quote(code))
    try:
        rc, output, timed_out = run(command_line)
    except NotRun:
        return None
    if timed_out:
        return None
    missing = sorted(set(re.findall(r"^@@MISSING ([A-Za-z_][A-Za-z0-9_]*)$", output, re.M)) & names)
    if not missing:
        return None
    return "sandbox import", safe("the grader sandbox cannot import: " + ", ".join(missing))


def write_judge(job, base, reply, rounddir):
    before, stop = write_before(base, job)
    if stop:
        raise NotRun(stop[1])
    trial = os.path.join(rounddir, "0", "golden-thread-plugin")
    if os.path.exists(trial):
        shutil.rmtree(trial)
    shutil.copytree(base, trial, symlinks=True)
    why, wrote = apply(reply, trial, job["edit"])
    if why:
        return why, [], trial, 0, None
    changed = [r for r in wrote if contents(os.path.join(trial, r)) != contents(os.path.join(base, r))]
    ran = 0
    all_rows = []
    net = job.get("test_net") is True
    for m in job["tests"]:
        after, why = dart_write.records(trial, m, write_run(trial, net))
        rows = []
        if not why:
            removed = [entry.split(":", 1)[1] for entry in job.get("remove_tests", [])
                       if entry.split(":", 1)[0] == m]
            if removed:
                why, rows = dart_write.judge(
                    before[m], after,
                    dart_write.sources(os.path.join(base, "tests", m + ".py")),
                    dart_write.sources(os.path.join(trial, "tests", m + ".py")),
                    removed=removed)
            else:
                why, rows = dart_write.judge(
                    before[m], after,
                    dart_write.sources(os.path.join(base, "tests", m + ".py")),
                    dart_write.sources(os.path.join(trial, "tests", m + ".py")))
        if why:
            feedback = why + ("\n" + dart_write.report(rows) if rows else "")
            return "", changed, trial, ran, {
                "category": "rejected", "error": safe(why), "feedback": feedback, "failing": [m]
            }
        all_rows.append(rows)
        ran += len(after)
    print("  written tests (red on purpose):")
    for rows in all_rows:
        print(dart_write.report(rows))
    return "", changed, trial, ran, None


def judge(job, base, rev, hidden, reply, rounddir):
    """The reply, graded once per test module (each alone with what it imports, committed ones first); all must pass.
    -> (why it cannot be applied, else ""; files it changed; the last workspace; tests run; None or why it failed)"""
    if job.get("write_tests"):
        return write_judge(job, base, reply, rounddir)
    import gt_farm_workspace as W
    ran, changed, trial = 0, [], ""
    for i, m in enumerate(sorted(job["tests"], key=lambda m: m in hidden)):
        beat()
        mine = {m: hidden[m]} if m in hidden else {}
        committed_tests(base, rev, [m], mine)
        trial = os.path.join(rounddir, str(i), "golden-thread-plugin")
        W.make_workspace(base, trial)          # the grader's workspace: its own git baseline, before the reply
        why, wrote = apply(reply, trial, job["edit"])
        why = why or generate(job, base, rev, trial)
        if why:
            return why, [], trial, ran, None
        wrote = sorted(set(wrote) | set(job["edit"] if job.get("generate") else []))
        changed = [r for r in wrote if contents(os.path.join(trial, r)) != contents(os.path.join(base, r))]
        ev, fail = graded(trial, job, mine, changed)
        ran += ev["tests_ran"]
        if fail:
            return "", changed, trial, ran, dict(fail, failing=[m])
    return "", changed, trial, ran, None


# jobsave: the session kept whole in the job's replies folder. Written only, never read back into a packet.
JOBSAVE_PACKET = [""]                 # the packet text last sent: kept as N.packet for the reply saved as N
JOBSAVE_TESTS = []                    # this round's graded test output, one entry per graded module
JOBSAVE_BEFORE = [""]                 # the tests' output on the unchanged copy
JOBSAVE_HELD_LINE = "a held-out test failed; its output is kept apart"


def save_whole(state, name, text):
    """replies/<name> holds `text` whole. A write that fails is skipped: it never costs the job a round."""
    try:
        J.write(state.path("replies", name), str(text).encode("utf-8", "replace"))
    except Exception:                                # noqa: BLE001 -- a kept copy is best effort
        pass


EVENTS = os.path.join(HOME, ".claude/golden-thread/farm/dart-events.jsonl")


def note(event, job, engine="", reason="ok"):
    """One line in the DART event log. A release without the log module records nothing; never stops a job."""
    try:
        if FARM not in sys.path:
            sys.path.insert(0, FARM)
        import gt_farm_dartlog
        gt_farm_dartlog.record(EVENTS, event, job, engine=str(engine).replace("who's next: ", "").split(" (")[0],
                               reason=reason)
    except Exception:                                # noqa: BLE001
        pass


def why_code(message):
    """The farm's refusal -> one of the log's fixed reason words."""
    low = str(message).lower()
    for word, code in (("gate check", "gate"), ("level check", "level"), ("never-send", "never_send"),
                       ("bugcheck", "bugcheck"), ("context", "context"), ("timed out", "timeout"),
                       ("no calibrated engine", "no_engine"), ("unreachable", "unreachable")):
        if word in low:
            return code
    return "other"


def spread(message):
    """The farm's own message, whole, with each engine's reason on its own line."""
    return str(message).replace("; ", ";\n    ")


def scan_places(job, plug, excerpts=True):
    """[(file, or "brief", line number, rule, vague)] for the job's lines the secrets scan flags and the owner has not
    accepted. Never a line's text. Raises when the scan cannot run."""
    if FARM not in sys.path:
        sys.path.insert(0, FARM)
    import gt_farm_levels as LV
    hits = text_hits
    out = [("brief", n, rule, rule in LV.VAGUE_RULES) for n, rule in hits(job.get("brief") or "", None)]
    for rel in list(job.get("edit") or []) + list(job.get("read") or []):
        path = os.path.join(plug, rel)
        if not os.path.isfile(path):
            continue
        wanted = (job.get("excerpt") or {}).get(rel) if excerpts else None
        sent = spans(rel, wanted) if wanted else None         # only these lines went into the packet
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        out += [(rel, n, rule, rule in LV.VAGUE_RULES) for n, rule in hits(text, path)
                if not sent or any(a <= n <= b for a, b in sent)]
    return out


def flagged_places(job):
    """For a gate or level refusal: the job's lines the secrets scan flags (rule, file, line) and the files holding a
    private address. Neither the line nor the address is printed (the broker withholds them on purpose)."""
    out = []
    try:
        for rel, n, rule, vague in scan_places(job, PLUG):
            out.append("%s: %s:%d%s" % (rule, rel, n, "" if vague else " (real key format: not queued)"))
    except Exception as e:                           # noqa: BLE001 -- a hint only, never a reason to stop
        out.append("could not list the secrets matches (%s)" % type(e).__name__)
    try:
        if FARM not in sys.path:
            sys.path.insert(0, FARM)
        from gt_farm_send import internal_names
        for rel in list(job.get("edit") or []) + list(job.get("read") or []):
            path = os.path.join(PLUG, rel)
            if not os.path.isfile(path):
                continue
            wanted = (job.get("excerpt") or {}).get(rel)
            sent = spans(rel, wanted) if wanted else None     # only these lines went into the packet
            with open(path, encoding="utf-8", errors="replace") as fh:
                for i, line in enumerate(fh, 1):
                    if sent and not any(a <= i <= b for a, b in sent):
                        continue
                    # a host NAME goes to a hosted engine (owner 2026-12-10); only an address still refuses
                    if any(":" in x or re.fullmatch(r"[0-9.]+", x) for x in internal_names(line)):
                        out.append("flagged as an internal host or address: %s:%d" % (rel, i))
                        break
    except Exception as e:                           # noqa: BLE001 -- a hint only, never a reason to stop
        out.append("could not work out the flagged file (%s)" % type(e).__name__)
    return out or ["no line is flagged here; the cause is a level rule or a never-send word"]


def find(obj, key):
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for v in obj.values():
            got = find(v, key)
            if got is not None:
                return got
    return None


def submit(text, ref, jid, exclude=()):
    """One ask of the broker for job `jid`. Never raises for what the broker does: a lost or garbled answer is one."""
    os.makedirs(DROP, mode=0o700, exist_ok=True)
    path = os.path.join(DROP, ref)
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as fh:
        fh.write(text)
    more = [x for name in exclude for x in ("--exclude", name)]
    try:
        r = sh(sys.executable, "-I", os.path.join(FARM, "gt_farm_broker.py"), "submit", ref, "--class", "agent-code",
               "--job-id", jid, *more, timeout=900)
    except subprocess.TimeoutExpired:
        return {"ok": False, "code": "broker_timeout", "message": "no answer from the broker in 900 s"}
    except OSError as e:
        return {"ok": False, "code": "broker_unavailable", "message": type(e).__name__}
    try:
        got = json.loads(r.stdout.strip().splitlines()[-1])
        return got if isinstance(got, dict) else {"ok": False, "error": "not an answer"}
    except (ValueError, IndexError):
        return {"ok": False, "error": (r.stdout + r.stderr)[-400:]}


WAIT_CODES = {"lotr_locked", "lotr_policy", "lotr_caller", "no_lotr_route", "rate_limited", "daily_cap_reached", "broker_busy", "signin_unavailable",
              "farm_off", "farm_lockdown", "no_period", "no_daily_cap"}
TOKEN_CODES = ("rate_limited", "daily_cap_reached")      # out of tokens: a failure for the bench (dart_off)
UNRESOLVED_CODES = {"broker_unavailable", "broker_timeout"}
BROKEN_CODES = {"engine_down", "engine_bad_reply", "reply_withheld", "response_too_large"}
SETUP_CODES = {"engine_config", "engine_unknown", "signin_required", "signin_failed"}   # skip that engine
STOP_CODES = {"bad_request", "farm_incompatible", "hosted_off", "not_calibrated", "needs_approval", "no_match",
              "no_pending", "window_closed", "no_packet", "broker_refused", "broker_unsafe_dir", "wrong_media_type",
              "internal_error", "spend_cap_reached", "lotr_stop"}


def answer_text(got):
    try:
        return got["response"]["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError, TypeError):
        return ""


def usage_tokens(usage):
    if not isinstance(usage, dict):
        return None

    def valid(value):
        return isinstance(value, int) and not isinstance(value, bool) and value >= 0

    total = usage.get("total_tokens")
    if valid(total):
        return total
    parts = [usage.get(name) for name in ("prompt_tokens", "completion_tokens")]
    valid_parts = [value for value in parts if valid(value)]
    return sum(valid_parts) if valid_parts else None


def kind(got):
    """What the broker's answer means: reply, empty, broken, setup, content, none, exhausted, wait, unresolved, stop or
    unreadable."""
    if got.get("ok") is True:
        if got.get("code") not in (None, 200):
            return "broken"
        return "reply" if answer_text(got).strip() else "empty"
    if got.get("sent") is True:
        return "stop"
    code = got.get("code")
    if not code:
        return "unreadable"                      # no code and not ok: not an answer at all
    if code == "engine_refused":
        # A refusal for the packet's LEVEL or the gate carries no content flag, but no retry can change it: it goes the
        # content way (one local try, never a hosted retry) instead of waiting forever as a broken engine.
        said = " ".join([str(got.get("message") or "")] + [str(d.get("message")) for d in got.get("skipped") or []
                                                          if isinstance(d, dict)])
        by_level = any(w in said for w in ("level check", "gate check"))
        return "content" if got.get("content") is True or by_level else "broken"
    for codes, what in ((("job_exhausted",), "exhausted"), (("no_engine",), "none"), (WAIT_CODES, "wait"),
                        (UNRESOLVED_CODES, "unresolved"), (BROKEN_CODES, "broken"), (SETUP_CODES, "setup")):
        if code in codes:
            return what
    return "stop"


def kept(err):
    """A failed send's reason as the job record keeps it: whole up to 4000 characters, scanned like any other line."""
    return safe(err, 4000)


def local_first(ref, work, jid, shown):
    """local(), after one line saying it can take long: `shown` is the caller's list, empty until the line is out."""
    if not shown:
        print("  trying a local engine (this can take up to 1800 s)", flush=True)
        shown.append(True)
    return local(ref, work, jid)


def local(ref, work, jid):
    """The hosted route refused: DART picks one of the owner's own engines (the gate allows them). One `send` may make
    several model calls (retries), so it is used only when the installed gt_farm_send counts them itself."""
    if not farm_has("gt_farm_send.py", '"--job-id"'):
        return None, "none", "not sent: the installed gt-farm cannot count a local send's calls"
    out = os.path.join(work, ref + ".reply")
    try:
        r = sh(sys.executable, os.path.join(FARM, "gt_farm_send.py"), "send", os.path.join(DROP, ref), "--next",
               "--class", "agent-code", "--out", out, "--max-tokens", "24000", "--fresh", "--job-id", jid, cwd=work,
               timeout=1800)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, "none", "the local send failed: " + type(e).__name__
    said = r.stdout + r.stderr
    who = next((l for l in said.splitlines() if l.startswith("who's next")), "")
    if r.returncode or not os.path.exists(out):
        return None, who, (r.stderr + r.stdout)[-4000:]
    with open(out, encoding="utf-8") as fh:
        text = fh.read()
    if re.search(r"(?m)^# Result -- ", text):   # only the answer: the header names the engine and its address
        text = text.partition("\n## Returned\n")[2].lstrip("\n")
        if not text.strip():
            return None, who, "not sent: the local result holds no answer"
    return text, who, ""


def claude_refusal(text):
    """-> the first reason `text` may not go to Claude, or None. DART no longer asks Claude itself; a refused job whose
    packet fails this is never marked "no engine", which would hand it to a Claude agent."""
    try:
        if PRIVATE.search(text):
            return "a private term"
        if flagged(text):
            return "the secret scan"
        import gt_farm_send as FS
        import gt_farm_levels as LV
        if FS.never_send_refusal(text):
            return "a never-send word"
        vault = LV.configured_vault()
        low = text.lower()
        if any(t in low for t in FS.forbidden_terms(vault)):
            return "a private term"
        if LV.level_of_text(text, vault, scanner=FS.secret_scanner(vault))[0] in ("L5", "L6"):
            return "the level check (L5 or L6)"
    except Exception as e:                           # noqa: BLE001 -- a check that cannot run refuses
        return "a privacy check could not run (%s)" % type(e).__name__
    return None


def log(rec):
    if rec.get("job_id"):
        try:
            rec["calls"] = len(tickets().used(rec["job_id"]))
        except Exception:                            # noqa: BLE001 -- the count is a note, never a reason to lose the line
            pass
        try:
            saved = J.load(J.Job(rec["job_id"]).path("job.json"))
            if isinstance(saved, dict):
                for key in ("item", "build_id"):
                    if isinstance(saved.get(key), str):
                        rec.setdefault(key, saved[key])
        except Exception:                            # noqa: BLE001 -- the line is always written
            pass
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec) + "\n")
    rec["_logged"] = True
    LOGGED[0] = True


LOGGED = [False]              # this process wrote a job's line: the post-mortem is due (see the end of this file)
OPTIMIZE = os.path.join(os.path.dirname(os.path.realpath(__file__)), "dart_optimize.py")
OPTIMIZE_OUT = os.path.join(HOME, ".gt-scratch/keep/dart/optimize")
REPAIR_OUT = os.path.join(HOME, ".gt-scratch/keep/dart/repair")

CANARY_FIXTURES = os.path.join(HOME, ".gt-scratch/keep/dart/canary/fixtures.jsonl")
CANARY_PATCHES = os.path.join(HOME, ".gt-scratch/keep/dart/canary/patches")
REGISTRY = os.path.join(HOME, ".gt-scratch/keep/dart-loop/remediations.tsv")
REPAIR_MODE_FILE = os.path.join(HOME, ".gt-scratch/keep/dart-loop/repair_mode")
REPAIR_ROOT = os.path.join(HOME, ".gt-scratch/keep/dart-loop/repair")
CHAIN = "tools"


def stage_of(result):
    """-> str: the stage derived from result text."""
    if not isinstance(result, str):
        result = ""
    text = result.lower()
    if text.startswith("committed"):
        return "commit"
    if text.startswith("held"):
        return "scan" if "scan" in text else "hold"
    if text.startswith("not run"):
        return "preflight"
    if "hidden test" in text:
        return "hidden-tests"
    if "scan" in text:
        return "scan"
    if "apply" in text:
        return "apply"
    if "test" in text:
        return "tests"
    return "build"


def repair_kwargs():
    """-> {"repair_mode": "off"|"observe"|"on", "repair_root": REPAIR_ROOT}. Never raises; reads one file."""
    mode = "off"
    try:
        with open(REPAIR_MODE_FILE, "r", encoding="utf-8") as fh:
            words = fh.read().split()
        word = words[0].lower() if words else ""
        if word in ("off", "observe", "on"):
            mode = word
    except Exception:  # noqa: BLE001
        mode = "off"
    return {"repair_mode": mode, "repair_root": REPAIR_ROOT}


def repair_after(line):
    """-> the level dart_repair.after_job returned, or None. Never raises."""
    try:
        import dart_repair
        return dart_repair.after_job(line, LOG, REPAIR_OUT, optimizer=OPTIMIZE, registry=REGISTRY, **repair_kwargs())
    except Exception:  # noqa: BLE001
        return None


def record_after(line):
    """-> the fixture dict dart_canary.record_commit returned, or None. Never raises."""
    try:
        import dart_canary
        return dart_canary.record_commit(line, TREE, CANARY_FIXTURES, CANARY_PATCHES)
    except Exception:  # noqa: BLE001
        return None


def optimize_after_job(spawn=subprocess.Popen, now=None):
    """The post-mortem nobody has to remember (owner, 2026-12-13). Once a job's line is in the log, start
    pm/dart_optimize.py over the log in the background: it writes the day's snapshot under OPTIMIZE_OUT and alerts
    the owner when a finding crosses its threshold. At most once a day: when the day's snapshot is there, nothing is
    started (and dart_optimize.py itself refuses a second snapshot or a second run in that folder). The cutoff is the
    minute after now, so the line just written is inside the window. What it prints goes to OPTIMIZE_OUT/last-run.log.
    It never costs the job: whatever goes wrong here, nothing is raised. -> the argv started, or None."""
    try:
        current = now or time.localtime()
        until = time.strftime("%Y-%m-%d %H:%M", time.localtime(time.mktime(current) + 60))
        if until[:10] != time.strftime("%Y-%m-%d", current) or not os.path.isfile(OPTIMIZE) or os.path.lexists(os.path.join(OPTIMIZE_OUT, until[:10])):
            return None
        argv = [PY, "-B", OPTIMIZE, "--jobs", LOG, "--until", until, "--out", OPTIMIZE_OUT, "--alert"]
        os.makedirs(OPTIMIZE_OUT, exist_ok=True)
        with open(os.path.join(OPTIMIZE_OUT, "last-run.log"), "a", encoding="utf-8") as out:
            spawn(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
        return argv
    except Exception:                                # noqa: BLE001 -- a post-mortem problem is never the job's
        return None


def log_crash(rec, e):
    """A run that died after it started still gets its line (a finished one already has it)."""
    if rec is None or rec.get("_logged"):
        return
    result = "crashed: %s" % type(e).__name__
    tb = e.__traceback__
    chosen, own = None, None
    here = os.path.dirname(os.path.realpath(__file__))
    while tb is not None:
        chosen = tb
        if os.path.dirname(os.path.realpath(tb.tb_frame.f_code.co_filename)) == here:
            own = tb
        tb = tb.tb_next
    chosen = own or chosen
    if chosen is not None:
        result += " at %s:%d (%s)" % (os.path.basename(chosen.tb_frame.f_code.co_filename),
                                      chosen.tb_lineno, chosen.tb_frame.f_code.co_name)
    rec["result"] = result
    try:
        log(rec)
    except OSError:
        pass                                     # the crash itself is what the caller must see


def contents(path):
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except FileNotFoundError:
        return None


def locked():
    """One job at a time reads the tree to start or changes it to land; side-by-side jobs wait here."""
    path = os.path.join(state_dir(HOME), "dart_commit.lock")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    lock = open(path, "w")
    fcntl.flock(lock, fcntl.LOCK_EX)
    return lock                                     # closing it (`with`) releases it


def unfinished():
    """-> why a commit here could take along work that is not the job's, else ""."""
    for name in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply"):
        got = sh("git", "-C", TREE, "rev-parse", "--git-path", name)
        if got.returncode:
            return "git cannot read the tree"
        if os.path.exists(os.path.join(TREE, got.stdout.strip())):
            return "%s: a merge, rebase, cherry-pick or revert is unfinished" % name
    got = sh("git", "-C", TREE, "diff", "--cached", "--name-only")
    if got.returncode:
        return "git cannot read the index"
    return "already staged: " + ", ".join(got.stdout.split()[:8]) if got.stdout.strip() else ""


def keep_patch(name, base, trial, changed):
    """Save the job's change outside the tree, as a patch `git apply` takes from the tree's top. -> its path."""
    keep = os.path.join(HOME, ".gt-scratch/keep/dart/patches")
    os.makedirs(keep, mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="dart-patch-") as d:
        for side, root in (("a", base), ("b", trial)):
            os.mkdir(os.path.join(d, side))
            for rel in changed:
                data = contents(os.path.join(root, rel))
                if data is not None:
                    to = os.path.join(d, side, prefix() + rel)
                    os.makedirs(os.path.dirname(to), exist_ok=True)
                    with open(to, "wb") as fh:
                        fh.write(data)
        out = subprocess.run(["git", "-c", "core.autocrlf=false", "diff", "--no-index", "--no-prefix", "--no-ext-diff",
                              "--no-textconv", "--binary", "a", "b"], cwd=d, capture_output=True).stdout
    fd, path = tempfile.mkstemp(prefix="%s-%s-" % (name, time.strftime("%m%d-%H%M%S")), suffix=".patch", dir=keep)
    os.close(fd)                                 # the name is ours; J.write puts the bytes there, synced
    J.write(path, out)
    return path


def scan_refusal(rc, out, changed, root=None):
    """"" when the tree's scan lets the job commit, else why not, naming rule, file and line (never the text). A match
    on a real key format always refuses. A vague match refuses only on a line the job added: one in a file the job
    did not change, or one whose count across the changed files is no higher than at HEAD, so an edit or a move is not
    an addition and a copy is (owner 2026-12-14)."""
    try:
        doc = json.loads(out)
        found, summary = doc["findings"], doc["summary"]
        ran = rc in (0, 1) and isinstance(found, list) and not summary["unreadable"] and not any(n.startswith("PROBLEM") for n in doc["notes"])
    except (ValueError, KeyError, TypeError):
        ran = False
    if not ran:
        return "the secrets scan did not run cleanly (exit %s)" % rc
    if not found:
        return "" if rc == 0 else "the secrets scan failed and named nothing"
    try:
        if FARM not in sys.path:
            sys.path.insert(0, FARM)
        from gt_farm_levels import VAGUE_RULES as vague
    except ImportError:
        vague = frozenset()                      # cannot tell which are vague: all of them refuse
    def text(data):
        return [x.strip() for x in data.splitlines()]

    old, new, now = collections.Counter(), collections.Counter(), {}
    for rel in changed:
        got = sh("git", "-C", TREE, "show", "HEAD:./%s%s" % (prefix(), rel))
        old.update(text(got.stdout) if got.returncode == 0 else [])
        now[rel] = text((contents(os.path.join(root or PLUG, rel)) or b"").decode("utf-8", "replace"))
        new.update(now[rel])
    held = []
    mine = {os.path.normpath(rel) for rel in changed}
    for f in sorted(found, key=lambda f: (f["path"], f["line"])):
        rel, n = f["path"], f["line"]
        if os.path.normpath(rel) not in mine:      # a file the job did not change is not the job's to answer for (owner 2026-12-14)
            continue
        if f["rule"] in vague:
            if rel not in now:
                continue
            line = now[rel][n - 1] if 0 < n <= len(now[rel]) else None
            if line is not None and new[line] <= old[line]:
                continue
        held.append("%s %s:%d (%s)" % (f["rule"], rel, n, "new line" if f["rule"] in vague else "real key format"))
    return "secrets scan: " + "; ".join(held[:12]) if held else ""


def judged_tree(rev, trial, changed):
    """The git tree for `rev` with each changed path set to its judged raw bytes."""
    with tempfile.TemporaryDirectory() as d:
        env = dict(os.environ, GIT_INDEX_FILE=os.path.join(d, "index"))
        r = sh("git", "-C", TREE, "read-tree", rev, env=env)
        if r.returncode:
            raise RuntimeError(r.stderr or r.stdout)
        for rel in changed:
            full = prefix() + rel
            trial_path = os.path.join(trial, rel)
            if not os.path.exists(trial_path):
                r = sh("git", "-C", TREE, "update-index", "--force-remove", "--", full, env=env)
                if r.returncode:
                    raise RuntimeError(r.stderr or r.stdout)
                continue
            r_blob = sh("git", "-C", TREE, "hash-object", "-w", "--no-filters", "--", trial_path)
            if r_blob.returncode:
                raise RuntimeError(r_blob.stderr or r_blob.stdout)
            r_ls = sh("git", "-C", TREE, "ls-tree", rev, "--", full)
            mode = r_ls.stdout.strip().split()[0] if not r_ls.returncode and r_ls.stdout.strip() else "100644"
            r = sh("git", "-C", TREE, "update-index", "--add", "--cacheinfo",
                   "%s,%s,%s" % (mode, r_blob.stdout.strip(), full), env=env)
            if r.returncode:
                raise RuntimeError(r.stderr or r.stdout)
        r = sh("git", "-C", TREE, "write-tree", env=env)
        if r.returncode:
            raise RuntimeError(r.stderr or r.stdout)
        return r.stdout.strip()


def sync_tree(base, trial, changed):
    """Write judged files into live paths that still hold their base bytes; leave and name all other paths."""
    left = []
    for rel in changed:
        base_path = os.path.join(base, rel)
        src = os.path.join(trial, rel)
        dst = os.path.join(PLUG, rel)
        was, made, now = contents(base_path), contents(src), contents(dst)

        # A previous apply may have moved HEAD and synchronized this path before it was killed.
        if made is None:
            if not os.path.lexists(dst):
                continue
        elif now == made and os.path.isfile(dst) and not os.path.islink(dst):
            continue

        if now != was or (was is None and os.path.lexists(dst)):
            left.append(rel)
            continue
        if made is None:
            if os.path.lexists(dst):
                os.remove(dst)
            continue

        os.makedirs(os.path.dirname(dst), exist_ok=True)
        fd, temp = tempfile.mkstemp(prefix=".dart-sync-", dir=os.path.dirname(dst))
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(made)
            os.chmod(temp, os.stat(dst).st_mode if os.path.isfile(dst) and not os.path.islink(dst) else os.stat(src).st_mode)   # an existing file keeps its mode, as copying onto it did
            os.replace(temp, dst)
        finally:
            try:
                os.remove(temp)
            except FileNotFoundError:
                pass
    return left


def stage_key(name):
    """The stage-record key of a row job's name, else "": row-<row id>-<number>, or one of the row's test-writing jobs."""
    found = re.fullmatch(r"row-(.+?)-(?:[0-9]+|tests(?:2|-check|-r[0-9]+)?)", name) if isinstance(name, str) else None
    return dart_stage_store.key(found.group(1)) if found else ""


def stage_problem(key, name):
    """Why a workflow job's change may not be committed, else "". A review counts only for the attempt it passed."""
    why = dart_stage_store.commit_problem(key)
    if why or "review" not in dart_stage_store.required(key):
        return why
    passed = dart_stage_store.detail(key, "review")
    return "the review passed %s, not %s" % (passed, name) if passed not in ("", name) else ""


def commit(paths, changed, trial, work, msg, added, rev=None, tree=None, ref=None, name=""):
    """Commit exactly the judged tree, then synchronize its files into the live tree. -> (committed, result).
    The pre-commit hook runs; commit-msg and post-commit hooks do not."""
    rev = rev or sh("git", "-C", TREE, "rev-parse", "HEAD").stdout.strip()
    built = judged_tree(rev, trial, changed)
    if tree and built != tree:
        return False, "passed, not committed: the held files no longer make the judged tree"
    scan_root = os.path.join(work, "scan", "golden-thread-plugin")
    export(built, prefix().rstrip("/") or ".", scan_root)
    baseline = os.path.join(work, "secrets-baseline.json")      # as committed, not as edited
    got = sh("git", "-C", TREE, "show", "HEAD:./%stests/secrets-baseline.json" % prefix())
    with open(baseline, "w", encoding="utf-8") as fh:
        fh.write(got.stdout if got.returncode == 0 else json.dumps({"format": 2, "entries": []}))
    scan = sh(sys.executable, "-I", "-B", os.path.join(CORE, "gt_secrets.py"), ".", "--json",
              "--exclude", "golden-thread/0.1[0-5].*", "--exclude", "golden-thread/0.16.[0-4]",
              "--exclude", "golden-thread-*/0.*", "--exclude", "dev/pdf-sources.json",
              "--exclude", "tests/.pytest_cache/*", "--exclude", ".pytest_cache/*", "--baseline", baseline,
              cwd=scan_root)
    why = scan_refusal(scan.returncode, scan.stdout, changed, root=scan_root)
    key = stage_key(name)
    if key:                                      # a workflow job: every stage it lists must have passed
        dart_stage_store.note(key, "scan", not why, why or "")
        why = why or stage_problem(key, name)
    if why:
        return False, "passed, not committed: " + why
    hook_index = os.path.join(work, "pre-commit-index")
    hook_env = dict(os.environ, GIT_INDEX_FILE=hook_index, GIT_WORK_TREE=scan_root)
    prepared = sh("git", "-C", TREE, "read-tree", built, env=hook_env)
    if prepared.returncode:
        return False, "passed, not committed: could not prepare the pre-commit index"
    git_dir = sh("git", "-C", TREE, "rev-parse", "--absolute-git-dir")
    if git_dir.returncode:
        return False, "passed, not committed: could not locate the repository for the pre-commit hook"
    hook = sh("git", "--git-dir=" + git_dir.stdout.strip(), "--work-tree=" + scan_root,
              "hook", "run", "--ignore-missing", "pre-commit", cwd=scan_root, env=hook_env)
    if hook.returncode:
        output = hook.stdout + hook.stderr
        return False, "passed, not committed: the pre-commit hook refused: " + safe(output[-300:])
    hooked = sh("git", "-C", TREE, "write-tree", env=hook_env)
    if hooked.returncode or hooked.stdout.strip() != built:
        return False, "passed, not committed: the pre-commit hook changed the files"
    msg_path = os.path.join(work, "msg")
    with open(msg_path, "w", encoding="utf-8", newline="") as fh:
        fh.write(msg)
    c = sh("git", "-C", TREE, "commit-tree", built, "-p", rev, "-F", msg_path)
    if c.returncode:
        return False, "passed, commit failed: " + safe(c.stderr[-300:])
    new_rev = c.stdout.strip()
    target = ref or "HEAD"
    u = sh("git", "-C", TREE, "update-ref", *(["--no-deref"] if ref is None else []),
           "-m", "dart apply", target, new_rev, rev)
    if u.returncode:
        return False, "passed, not committed: HEAD moved while landing"
    added.append(True)
    current = sh("git", "-C", TREE, "symbolic-ref", "-q", "HEAD")
    current_ref = current.stdout.strip() if current.returncode == 0 else None
    if current_ref != ref:
        return True, "committed %s on %s; the worktree is on another branch and was not touched" % (new_rev[:7], target)
    left = sync_tree(os.path.join(os.path.dirname(trial), "base"), trial, changed)
    sh("git", "-C", TREE, "reset", "-q", "--", *paths)
    result = "committed " + sh("git", "-C", TREE, "rev-parse", "--short", "HEAD").stdout.strip()
    if left:
        result += "; left as found, changed by someone else: " + ", ".join(left)
    return True, result


def changed_since(base, changed):
    """-> the job's files no longer as it found them in the tree; a path it creates must still be unoccupied."""
    moved = []
    for rel in changed:
        was, path = contents(os.path.join(base, rel)), os.path.join(PLUG, rel)
        # a dangling link has no contents to read, yet the path is taken
        if was != contents(path) or (was is None and os.path.lexists(path)):
            moved.append(rel)
    return moved


def hold(job, rev, base, trial, changed, msg):
    """Keep a passing change for the owner to read; nothing in the tree is touched. -> the job's result."""
    patch = keep_patch(job["name"], base, trial, changed)
    held = patch[:-len(".patch")] + ".held"
    for side, root in (("base", base), ("trial", trial)):
        os.makedirs(os.path.join(held, side), exist_ok=True)
        for rel in changed:
            if os.path.isfile(os.path.join(root, rel)):
                J.write(os.path.join(held, side, rel), contents(os.path.join(root, rel)))
    symbolic = sh("git", "-C", TREE, "symbolic-ref", "-q", "HEAD")
    meta = {"name": job["name"], "rev": rev, "changed": changed, "msg": msg,
            "patch": patch, "tree": judged_tree(rev, trial, changed), "worktree": TREE,
            "ref": symbolic.stdout.strip() if symbolic.returncode == 0 else None,
            "tests": [t for t in job.get("tests") or [] if isinstance(t, str)]}
    if job.get("test_net") is True:
        meta["test_net"] = True
    if job.get("write_tests") is True:
        meta["write_tests"] = True
    if isinstance(job.get("job"), str) and job["job"]:
        match = re.search(r"(?m)^DART-Job: (\S+)$", msg)
        meta.update({"job": job["job"], "run": job.get("run"), "row_sha": job.get("row_sha"),
                     "job_id": match.group(1) if match else None})
    meta["branch"] = meta["ref"] or ""                # apply refuses a worktree that has since changed branch
    J.write(os.path.join(held, "meta.json"), meta)    # last: without it nothing was held
    moved = changed_since(base, changed)     # the job's own files decide, wherever HEAD is
    if moved:
        return "held: tree moved; apply %s by hand (changed since the job started: %s)" % (patch, ", ".join(moved))
    return "held for your approval: read %s then run dart_step.py --apply %s" % (patch, held)


def _apply_held(held, out):
    """Land exactly what was judged and shown, if the tree is still where the job started. -> exit code."""
    with open(os.path.join(held, "meta.json"), encoding="utf-8") as fh:
        m = json.load(fh)
    if isinstance(m.get("job"), str) and m.get("job"):
        import dart_gate
        reasons = dart_gate.admit_apply(held)
        if reasons:
            sys.exit("refused: %s; nothing changed" % "; ".join(reasons))
    expected_tree = m.get("tree")
    worktree = m.get("worktree")
    # Compatibility with holds made by this release before tree ids were persisted:
    # their "tree" value was the worktree path, and they had no judged-tree value.
    if not worktree and isinstance(expected_tree, str) and not re.fullmatch(r"[0-9a-fA-F]{40,64}", expected_tree):
        worktree, expected_tree = expected_tree, None
    if worktree:                              # this is a new process: use the tree the job ran in, not the default
        why = tree_refused(worktree)
        if why:
            sys.exit("refused: %s; nothing changed" % why)
        use_tree(worktree)
    if "branch" in m:                         # an older hold has no key and is applied as before
        now = sh("git", "-C", TREE, "symbolic-ref", "-q", "HEAD")
        current = now.stdout.strip() if now.returncode == 0 else ""
        if current != m["branch"]:
            sys.exit("refused: the change was held with the worktree %s and it is now %s; nothing changed"
                     % tuple("on " + b if b else "detached" for b in (m["branch"], current)))

    snapshot = tempfile.mkdtemp(prefix="dart-apply-snapshot-")
    try:
        base = os.path.join(snapshot, "base")
        trial = os.path.join(snapshot, "trial")
        for side, dest in (("base", base), ("trial", trial)):
            source = os.path.join(held, side)
            if os.path.isdir(source):
                shutil.copytree(source, dest, symlinks=True)
            else:
                os.makedirs(dest)

        with open(m["patch"], "rb") as fh:
            shown = fh.read()
        again = keep_patch(m["name"], base, trial, m["changed"])
        with open(again, "rb") as fh:
            same = fh.read() == shown
        try:
            os.remove(again)
        except OSError:                          # a patch that may not be deleted must not stop what was judged from landing
            pass
        if not same:
            sys.exit("refused: the held files no longer match the patch you read; nothing changed")
        if m.get("landing"):                     # an earlier --apply was killed inside land()
            undo(m, base, trial)
        jid = re.search(r"(?m)^DART-Job: (\S+)$", m["msg"])
        done = jid and committed_before(jid.group(1), m["rev"])
        if done:
            left = sync_tree(base, trial, m["changed"])
            sh("git", "-C", TREE, "reset", "-q", "--", *sorted(prefix() + rel for rel in m["changed"]))
            result = "committed %s (already applied)" % done
            if left:
                result += "; left as found, changed by someone else: " + ", ".join(left)
            try:
                J.write(os.path.join(held, "applied.json"),
                        {"at": time.strftime("%Y-%m-%d %H:%M"), "result": result})
            except OSError:
                pass
            out["result"] = result
            print("result: " + result)
            return 0
        work = tempfile.mkdtemp(prefix="dart-apply-")
        try:
            J.write(os.path.join(held, "meta.json"), dict(m, landing=True))
            hidden_modules = {}
            for rel in m["changed"]:
                if rel.startswith("tests/") and rel.endswith(".py") and os.path.isfile(os.path.join(trial, rel)):
                    hidden_modules[os.path.basename(rel)[:-3]] = os.path.join(trial, rel)
            landing_job = {"name": m["name"],
                           "tests": m["tests"] if isinstance(m.get("tests"), list) else [],
                           "test_net": m.get("test_net") is True,
                           "edit": [rel for rel in m["changed"] if not rel.startswith("tests/")],
                           "hidden_modules": hidden_modules}
            if m.get("write_tests") is True:
                landing_job["write_tests"] = True
            result = land(landing_job,
                          m["rev"], base, trial, m["changed"], work, m["msg"], expected_tree, m.get("ref"))
            J.write(os.path.join(held, "meta.json"), dict(m, landing=False))    # returned: nothing of ours is half there
        finally:
            shutil.rmtree(work, ignore_errors=True)
        if result.startswith("committed"):
            try:
                J.write(os.path.join(held, "applied.json"),
                        {"at": time.strftime("%Y-%m-%d %H:%M"), "result": result})
            except OSError:
                pass
        out["result"] = result
        print("result: " + result)
        return 0 if result.startswith("committed") else 1
    finally:
        shutil.rmtree(snapshot, ignore_errors=True)


def push_after_commit(result, branch=None, run=subprocess.run):
    """Push a fresh integration commit to the build workers when the owner switched that on. Never raises."""
    try:
        if not isinstance(result, str) or not result.startswith("committed ") or " on " in result:
            return ""
        with open(WORKERS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or data.get("enabled") is not True or data.get("push") is not True:
            return ""
        push_branch = data.get("push_branch")
        if not isinstance(push_branch, str):
            return ""
        workers = data.get("workers")
        names = []
        if isinstance(workers, list):
            for e in workers:
                if not isinstance(e, dict):
                    continue
                name = e.get("name")
                if isinstance(name, str) and _WORKER_NAME.fullmatch(name):
                    names.append(name)
        if not names:
            return ""
        if branch is None:
            got = subprocess.run(["git", "-C", TREE, "symbolic-ref", "--short", "-q", "HEAD"],
                                 capture_output=True, text=True)
            branch = (got.stdout or "").strip() if got.returncode == 0 else None
        if branch != push_branch:
            return ""
        joined = ",".join(names)
    except BaseException:                           # noqa: BLE001 -- unreadable settings mean no push
        return ""
    try:
        script = os.path.join(os.path.dirname(os.path.realpath(__file__)), "dart_worker_push.py")
        done = run([sys.executable, "-B", script, "--tree", TREE, "--workers", joined],
                   capture_output=True, text=True, timeout=3600)
        if done.returncode == 0:
            return "pushed to " + joined
        text = "%s%s" % (getattr(done, "stdout", "") or "", getattr(done, "stderr", "") or "")
        return "push failed: " + text.strip()[-300:]
    except BaseException as e:                      # noqa: BLE001 -- push trouble is only reported
        try:
            return "push failed: " + ("%s: %s" % (type(e).__name__, e))[-300:]
        except BaseException:                       # noqa: BLE001
            return "push failed: " + type(e).__name__


def apply_held(held, approver="owner"):
    """Apply a held change and append an audit line without changing the apply's outcome."""
    out = {}
    name = job_id = None
    try:
        with open(os.path.join(held, "meta.json"), encoding="utf-8") as fh:
            meta = json.load(fh)
        if isinstance(meta, dict):
            name = meta.get("name")
            msg = meta.get("msg")
            if isinstance(msg, str):
                found = re.search(r"(?m)^DART-Job: (\S+)$", msg)
                job_id = found.group(1) if found else None
    except Exception:                               # noqa: BLE001 -- the apply itself reports malformed metadata
        pass
    try:
        value = _apply_held(held, out)
        try:
            pushed = push_after_commit(value if isinstance(value, str) else out.get("result"))
            if pushed:
                print(pushed)
        except Exception:                           # noqa: BLE001 -- push trouble never changes the apply
            pass
        return value
    except SystemExit as e:
        out["result"] = str(e.code)
        raise
    except BaseException as e:                      # noqa: BLE001 -- record and preserve the original outcome
        out["result"] = "crashed: %s" % type(e).__name__
        raise
    finally:
        try:
            folder = os.path.dirname(LOG)
            if folder:
                os.makedirs(folder, exist_ok=True)
            with open(os.path.join(folder, "applies.jsonl"), "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M"), "name": name, "job_id": job_id,
                                     "held": held, "result": out.get("result"),
                                     "approver": "automated" if approver == "automated" else "owner"}) + "\n")
        except Exception:                           # noqa: BLE001 -- audit trouble never changes the apply
            pass




def rebase_check(job, rev, head, base, trial, changed, hidden, work):
    """Retest a passing change on a newer HEAD when none of its changed files were touched."""
    try:
        paths = [prefix() + rel for rel in changed]
        got = sh("git", "-C", TREE, "diff", "--name-only", rev, head, "--", *paths)
        if got.returncode:
            return False, "could not compare HEAD with the judged revision", None, None
        touched = got.stdout.splitlines()
        if touched:
            return False, "HEAD moved and changed: " + ", ".join(touched), None, None

        folder = os.path.join(work, "rebase")
        new_base = os.path.join(folder, "base")
        new_trial = os.path.join(folder, "trial")
        export(head, prefix().rstrip("/") or ".", new_base)
        import gt_farm_workspace as W
        committed_tests(new_base, head, job["tests"], hidden)
        W.make_workspace(new_base, new_trial)
        if job.get("write_tests") is True:
            code = list(changed)
        else:
            code = [rel for rel in changed if not rel.startswith("tests/")]
        for rel in code:
            src = os.path.join(trial, rel)
            dst = os.path.join(new_trial, rel)
            if os.path.isfile(src):
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                fd, temp = tempfile.mkstemp(prefix=".dart-rebase-", dir=os.path.dirname(dst))
                os.close(fd)
                try:
                    shutil.copyfile(src, temp)
                    shutil.copymode(src, temp)
                    os.replace(temp, dst)
                finally:
                    try:
                        os.remove(temp)
                    except FileNotFoundError:
                        pass
            elif os.path.lexists(dst):
                os.remove(dst)
        _, fail = graded(new_trial, job, hidden, code)
        if fail is not None:
            return False, "the retest on the new HEAD failed: " + fail["error"], None, None
        return True, "", new_base, new_trial
    except Exception as e:  # noqa: BLE001 -- a retest failure must not escape landing
        return False, "the retest on the new HEAD could not run: " + type(e).__name__, None, None


def land(job, rev, base, trial, changed, work, msg, tree=None, ref=None):
    """-> the job's result for a passing change. Without a commit, the tree and index are left as they were found:
    only what this run wrote is undone, and a file someone else changed meanwhile is left and named."""
    patch = keep_patch(job["name"], base, trial, changed)
    with locked():
        symbolic = sh("git", "-C", TREE, "symbolic-ref", "-q", "HEAD")
        current_ref = symbolic.stdout.strip() if symbolic.returncode == 0 else None
        if ref is not None and current_ref != ref:
            return "passed, not committed: the tree is on %s, the job ran on %s" % (current_ref or "detached HEAD", ref)
        ref = current_ref
        why = unfinished()
        head = sh("git", "-C", TREE, "rev-parse", "HEAD").stdout.strip()
        head_moved = head != rev
        if not why and head_moved:
            ok, rebase_why, new_base, new_trial = rebase_check(
                job, rev, head, base, trial, changed, job.get("hidden_modules") or {}, work)
            if ok:
                base, trial, rev = new_base, new_trial, head
                head_moved = False
            else:
                why = rebase_why
        moved = changed_since(base, changed)
        if why or moved:
            why = why or "changed since the job started: " + ", ".join(moved)
            return "passed, not committed: %s (patch: %s)" % (why, patch)
        paths = sorted({prefix() + r for r in changed})
        was = {r: contents(os.path.join(PLUG, r)) for r in changed}
        ours = {r: contents(os.path.join(trial, r)) for r in changed}
        # an interrupt here would leave the tree half done: hold it until the commit or the undo is over
        held = {n: signal.signal(n, lambda *_: None) for n in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
        done, added, result, left = False, [], "passed, not committed", []
        try:
            done, result = commit(paths, changed, trial, work, msg, added, rev, tree, ref,
                                  name=job["name"])
        except Exception as e:                       # noqa: BLE001 -- whatever stopped it, undo and record
            result = "passed, not committed: %s while landing" % type(e).__name__
        finally:
            if not done:
                if added:                            # nothing was staged when we took the lock
                    sh("git", "-C", TREE, "reset", "-q", "--", *paths)
                for rel in changed:
                    path = os.path.join(PLUG, rel)
                    now = contents(path)
                    if now == was[rel]:
                        continue
                    if now != ours[rel]:
                        left.append(rel)
                    elif was[rel] is None:
                        os.remove(path)              # this run created it
                    else:
                        with open(path, "wb") as fh:
                            fh.write(was[rel])
            for n, handler in held.items():
                signal.signal(n, handler or signal.SIG_DFL)
        if stage_key(job["name"]):
            dart_stage_store.note(stage_key(job["name"]), "commit", done, result)
    if done:
        try:
            os.remove(patch)                         # this run's own file; the commit holds the change
        except OSError as e:                         # a refused delete leaves it: the commit still stands
            print("  the spare patch was left behind (%s): %s" % (e.strerror, patch))
        return result
    if left:
        result += "; left as found, changed by someone else: " + ", ".join(left)
    return "%s (patch: %s)" % (result, patch)


def committed_before(jid, rev):
    """-> the commit after `rev` that this job already made, else ""."""
    got = sh("git", "-C", TREE, "log", "--format=%h", "--fixed-strings", "--grep", "DART-Job: " + jid, rev + "..HEAD")
    return "" if got.returncode or not got.stdout.split() else got.stdout.split()[0]


def save_pass(state, base, trial, changed, meta):
    """The judged change, kept before it is landed or held. meta.json is written last: without it nothing was kept."""
    shutil.rmtree(state.path("pass"), ignore_errors=True)
    for side, root in (("base", base), ("trial", trial)):
        J.makedirs(state.path("pass", side))
        for rel in changed:
            data = contents(os.path.join(root, rel))
            if data is not None:
                J.write(state.path("pass", side, rel), data)
    J.write(state.path("pass", "meta.json"), dict(meta, changed=changed))


def blob_id(path, full):
    """git's name for this file's bytes as it would be committed at `full`, else None (no file)."""
    if not os.path.isfile(path):
        return None
    return sh("git", "-C", TREE, "hash-object", "--path=" + full, path).stdout.strip()


def our_index_lock(rev, ours):
    """The index.lock a killed `git add` or `git commit` of this land left: its path when what it holds differs from
    `rev` by exactly our files and our bytes (`ours`: {path: blob id}), else None. Anything else is someone's."""
    lock = os.path.join(TREE, sh("git", "-C", TREE, "rev-parse", "--git-path", "index.lock").stdout.strip())
    if not ours or not os.path.isfile(lock):
        return None
    with tempfile.TemporaryDirectory(prefix="dart-lock-") as d:
        copy = shutil.copyfile(lock, os.path.join(d, "index"))        # git reads the copy, never the lock
        got = sh("git", "-C", TREE, "diff-index", "--cached", "--no-renames", "-z", rev,
                 env=dict(os.environ, GIT_INDEX_FILE=copy))
    parts = got.stdout.split("\0")[:-1]
    holds = {path: head.split()[3] for head, path in zip(parts[::2], parts[1::2])}
    return lock if not got.returncode and holds == ours else None


def undo(meta, base, trial):
    """A kill part way through a land: take out only what that land wrote (the same bytes, in the tree, the index and
    its lock), so the tree is as before and it can be landed again. A file a later commit changed is not touched."""
    with locked():
        p = prefix()
        ours = {}
        for rel in meta["changed"]:
            if contents(os.path.join(base, rel)) != contents(os.path.join(trial, rel)):
                full = p + rel
                ours[full] = blob_id(os.path.join(trial, rel), full)
        lock = our_index_lock(meta["rev"], ours)
        if lock:
            os.remove(lock)
        for full, new in ours.items():
            rel = full[len(p):]
            path, was = os.path.join(PLUG, rel), contents(os.path.join(base, rel))
            head = subprocess.run(["git", "-C", TREE, "cat-file", "blob", "HEAD:" + full], capture_output=True)
            if (None if head.returncode else head.stdout) != was:
                continue
            staged = sh("git", "-C", TREE, "ls-files", "-s", "--", full).stdout.split()
            if staged and staged[1] == new:
                sh("git", "-C", TREE, "reset", "-q", "--", full)
            if contents(path) == contents(os.path.join(trial, rel)):
                if was is None:
                    os.remove(path)
                else:
                    with open(path, "wb") as fh:
                        fh.write(was)


def deliver(job, state, work):
    """Hold the saved passing change for the owner's approval, once however often this is called. -> the job's result."""
    with open(state.path("pass", "meta.json"), encoding="utf-8") as fh:
        meta = json.load(fh)
    base, trial = state.path("pass", "base"), state.path("pass", "trial")
    if meta.get("landing"):                  # an earlier run was killed inside land(): before any other look
        undo(meta, base, trial)
    done = committed_before(state.id, meta["rev"])
    if done:
        left = sync_tree(base, trial, meta["changed"])
        sh("git", "-C", TREE, "reset", "-q", "--", *sorted(prefix() + rel for rel in meta["changed"]))
        result = "committed " + done
        if left:
            result += "; left as found, changed by someone else: " + ", ".join(left)
        return result
    if meta.get("result"):
        return meta["result"]
    result = hold(job, meta["rev"], base, trial, meta["changed"], meta["msg"])
    if meta.get("why_hold"):
        result += " (held because: %s)" % meta["why_hold"]
    note("held", job["name"], meta.get("engine") or "")
    J.write(state.path("pass", "meta.json"), dict(meta, result=result, landing=False))
    return result


def suspect_test(rounds):
    """True when the last two graded answers, from different engines, each failed the same number of hidden tests
    and the same first one: the test is then the likelier fault than both engines (W6, 2026-12-12: four rounds on
    one wrong assertion). The same count of different tests is two different faults."""
    graded = [r for r in rounds if "passed" in r]
    if len(graded) < 2:
        return False
    x, y = graded[-2:]

    def which(r):                                    # "module: test", without the error line, which varies by answer
        return ((r.get("held_out") or {}).get("error") or "").split(": ")[:2]

    return (which(x) == which(y) and x.get("category") == y.get("category") == "hidden test failed" and x.get("error") == y.get("error")
            and bool(x.get("engine")) and bool(y.get("engine")) and x["engine"] != y["engine"])


def repeated_failure(rounds):
    """True when the last two graded rounds were rejected for the same category and the same non-empty reason, from
    any engines: resending the same packet will not change that (2026-12-17: 91 identical rounds on one job)."""
    graded = [r for r in rounds if "passed" in r]
    if len(graded) < 2:
        return False
    x, y = graded[-2:]
    return (not x["passed"] and not y["passed"] and bool(y.get("error")) and bool(y.get("category"))
            and x.get("category") == y.get("category") and x.get("error") == y.get("error"))


def add_hidden(trial, hidden, changed):
    if not hidden:
        return None
    tests = os.path.join(trial, "tests")
    os.makedirs(tests, exist_ok=True)
    for m, src in hidden.items():
        shutil.copyfile(src, os.path.join(tests, m + ".py"))
        changed.append(os.path.join("tests", m + ".py"))
    return None


def settle(job, a, rec, one, n, base, rev, hidden, work, reply, state, saved):
    """One returned answer, whichever route: saved, judged and, when it passes, held for the owner's approval (a run
    never commits; `dart_step.py --apply HELD` does). `saved`: its number if it is already on disk, else None. -> (True held; False rejected; None no verdict, stop) and the next round's
    feedback."""
    if saved is None:
        record = {"reply": reply, "one": dict(one), "rev": rev}
        saved = state.save_reply(record)
        if JOBSAVE_PACKET[0]:
            save_whole(state, "%d.packet" % saved, JOBSAVE_PACKET[0])
    if state.done() or tickets().status(state.id) == "closed":    # it ended while the call was out: kept, not graded
        rec["result"] = closed_result(state.id)
        return None, ""
    state.grading(saved)
    NEED_HOLD[0] = ""
    JOBSAVE_TESTS[:] = []
    try:
        if one.get("finish") in ("length", "error"):
            why = "the answer is not finished: the engine stopped before its end (finish: %s); nothing was applied" % one["finish"]
            changed, trial, ran, fail = [], "", 0, None
        else:
            why, changed, trial, ran, fail = judge(job, base, rev, hidden, reply, os.path.join(work, "round%d" % n))
    except Exception as e:            # noqa: BLE001 -- no verdict: not the engine's failure, and not a pass
        one.update(category="not run" if isinstance(e, NotRun) else "grader error",
                   error=safe("%s: %s" % (type(e).__name__, e)))
        rec["result"] = "not run: " + one["error"]
        return None, ""
    try:
        if fail and fail.get("held_out"):
            round_out = JOBSAVE_HELD_LINE
        else:
            round_out = "\n".join(JOBSAVE_TESTS)
    except Exception:                                # noqa: BLE001 -- a kept copy never costs the round
        round_out = ""
    if round_out:
        save_whole(state, "%d.tests" % saved, round_out)
    stop_round = False
    if why:
        ok, out = False, why
        one["category"] = "reply not applied" if reply.strip() else "empty reply"
        one["error"] = safe(why.split("\n")[0])
        print("  not applied: " + why)
    else:
        ok, out = fail is None, ""
        one["tests_ran"] = ran
        if not ok:
            out = fail.pop("feedback")
            stop_round = bool(fail.pop("stop", False))
            held_output = fail.pop("output", "")
            if fail.get("held_out"):
                for module, src in hidden.items():
                    try:
                        dest = state.path("hidden", module + ".py")
                        if not os.path.exists(dest):
                            with open(src, "rb") as fh:
                                J.write(dest, fh.read())
                    except Exception:                # noqa: BLE001 -- each private snapshot is best effort
                        pass
                try:
                    J.write(state.path("replies", "%d.heldout" % saved), held_output.encode("utf-8"))
                except Exception:                    # noqa: BLE001 -- private output must never cost the job
                    pass
            one.update(fail)
            print("  %s rejected (%s): %s" % (one["failing"][0], one["category"], one["error"]))
        else:
            print("  accepted by the grader: %d test(s) ran" % ran)
    one["passed"] = ok
    if stop_round:
        note("error", job["name"], one["engine"] or "", "other")
    else:
        note("graded_pass" if ok else "graded_fail", job["name"], one["engine"] or "",
             "ok" if ok else "tests_failed")
        bench_result(one.get("engine"), ok)       # every route's build is judged here: two rejections in a row bench
    if not ok:
        feedback = retry_feedback(reply[-8000:], out)
        state.save_verdict(saved, {"one": one, "feedback": feedback})
        if stop_round:
            rec["result"] = ("stopped: sandbox restriction in a held-out test, so the answer was not judged: " +
                             one["held_out"]["error"])
            return None, feedback
        if suspect_test(rec["rounds"]):
            rec["result"] = ("stopped: suspect the hidden test: two engines failed the same way (%s); check the test "
                             "before running again" % one["error"])
            return None, feedback
        if repeated_failure(rec["rounds"]):
            rec["result"] = ("stopped: the same rejection twice in a row (%s: %s); a third packet would get the same "
                             "answer. Fix the brief or the job, then run it again" % (one["category"], one["error"]))
            return None, feedback
        return False, feedback
    if state.done() or tickets().status(state.id) == "closed":    # cancelled while it was graded: nothing is held
        state.save_verdict(saved, {"one": one, "feedback": ""})
        rec["result"] = closed_result(state.id)
        return None, ""
    add_hidden(trial, hidden, changed)
    built = ("Built by %s (picked by DART)" % one["engine"] if one["engine"] else
             "Built by a hosted engine (the broker does not name it)")
    test_sentence = ("Tests written (dart_write), red on purpose: %s." if job.get("write_tests")
                     else "Tests passed (gt_farm_accept): %s.") % ", ".join(job["tests"])
    msg = ("%s\n\n%s, %d round(s). %s"
           "\nNot independently reviewed.\n\nDART-Job: %s" % (job["name"], built, n, test_sentence, state.id))
    save_pass(state, base, trial, changed, {"rev": rev, "msg": msg, "engine": one["engine"],
                                            "hold": True,
                                            "why_hold": NEED_HOLD[0]})
    state.save_verdict(saved, {"one": one, "feedback": ""})
    rec["result"] = deliver(job, state, work)
    return True, ""


EXHAUSTED = "exhausted: no calls left"


def closed_result(job_id):
    try:
        path = os.path.join(tickets()._job_dir(job_id, None), "closed")
        return J.load(path).get("result") or "stopped: job closed"
    except Exception:
        return "stopped: job closed"


def reason_of(got):
    reason = got.get("reason")
    if isinstance(reason, str) and re.fullmatch(r"[a-z_]{1,40}", reason):
        return reason
    return ""


def wait_line(code, reason, got):
    if code == "lotr_locked":
        if reason in ("locked", "step_up"):
            return "waiting: lotr_locked: LOTR is locked; give your fingerprint at the supervisor's Terminal"
        if reason in ("authority_silent", "unreachable"):
            return "waiting: lotr_locked: the unlock authority is not answering; the supervisor's prompt starts it"
        if reason == "daemon_down":
            return "waiting: lotr_locked: the LOTR daemon is not running; the supervisor starts it"
    elif code == "lotr_policy":
        return "waiting: the unlock policy is broken (failed_closed): fix ~/.claude/golden-thread/unlock/policy.json or the machine policy; waiting jobs go on by themselves"
    elif code == "lotr_caller":
        return "waiting: lotr_caller: LOTR refuses this broker (%s)" % (reason or "no reason")
    elif code == "no_lotr_route":
        engines = ", ".join(d.get("engine") for d in got.get("skipped") or [] if d.get("engine"))
        return "waiting: no_lotr_route: %s have no LOTR route; start the supervisor" % (engines if engines else "the engines")
    elif code == "broker_busy" and reason == "calls_in_flight":
        return "waiting: all 12 calls are taken and some are still in flight; a refund may free one"
    return None


LOCAL_SAID = re.compile(r"\b(job_closed|job_exhausted|calls_in_flight|%s)\b" % "|".join(sorted(WAIT_CODES)))


def local_said(err):
    """-> the ticket or wait code a failed local try's output names (job_closed, job_exhausted, calls_in_flight or
    a WAIT_CODES code), else None: the try failed for a reason of its own."""
    hit = LOCAL_SAID.search(err or "")
    return hit.group(1) if hit else None


def local_wait_line(code):
    if code == "calls_in_flight":
        return wait_line("broker_busy", "calls_in_flight", {})
    return wait_line(code, "", {}) or "waiting: %s (the local try)" % code


def local_cause(err):
    """A failed local send's cause: its first line that is not blank and not the `who's next` line."""
    line = next((l.strip() for l in (err or "").splitlines()
                 if l.strip() and not l.strip().startswith("who's next")), "")
    return safe(line) if line else "the local try returned nothing"


def engine_name(engine):
    """The engine's short name, without a local-try prefix."""
    if not isinstance(engine, str):
        return ""
    if engine.startswith("who's next: "):
        engine = engine[len("who's next: "):]
    words = engine.split()
    return words[0] if words else ""


def bench_result(engine, passed, reset=None):
    """Tell the bench (dart_off) what one engine did: its build passed, or it failed (the build was rejected, or it
    is out of tokens). -> True when this failure benched it. A state file that cannot be written never costs the job."""
    name = engine_name(engine)
    if name in PSEUDO:
        return False
    try:
        if passed:
            dart_off.bench_pass(name)
            return False
        return dart_off.bench_fail(name, reset=reset)
    except (OSError, ValueError):
        return False


def out_of_tokens(got, engines):
    """-> {engine: the reset time it reported, or None} for each engine a broker answer says is out of tokens: a 429
    reply, or rate_limited / daily_cap_reached for an engine it passed over or named (`engines`). Only an engine the
    answer identifies is in it, and a reset time goes only to the engine that answered with it."""
    dart = got.get("dart") if isinstance(got.get("dart"), dict) else {}
    skipped = [d for d in got.get("skipped") or dart.get("skipped") or [] if isinstance(d, dict)]
    out = {d.get("engine"): None for d in skipped
           if d.get("code") in TOKEN_CODES and d.get("reason") != "signin_unavailable"}   # a sign-in is not tokens
    if got.get("code") == 429:
        name = dart.get("engine") or (engines[-1] if engines else None)
        if name:
            out[name] = got.get("reset_at")
    elif got.get("code") in TOKEN_CODES and not skipped:
        out.update(dict.fromkeys(engines))
    return out


def bench_tokens(got, engines):
    """Count the engines out_of_tokens names. -> True when one was benched by this."""
    newly = [bench_result(name, False, reset) for name, reset in out_of_tokens(got, engines).items()]
    return any(newly)


def bench_local(who, err):
    """A local try that failed for want of tokens counts against the engine its `who's next` line named."""
    hit = re.match(r"who's next: (\S+) \(", who or "")
    if hit and re.search(r"rate.limited|HTTP 429|daily_cap_reached|usage.limit", err or ""):
        bench_result(hit.group(1), False)


def barred(job, engine):
    """Whether the engine is barred from this job's hosted ask."""
    name = engine_name(engine)
    if not name:
        return False
    values = job.get("not_engine")
    if not isinstance(values, list):
        return False
    return any(isinstance(value, str) and value == name for value in values)


def barred_first(job, names):
    """The broker exclusions, with this job's barred engines first."""
    values = job.get("not_engine")
    first = []
    if isinstance(values, list):
        for value in values:
            if isinstance(value, str) and value and value not in first:
                first.append(value)
    if not first:
        return list(names[:3])
    for value in names:
        if value not in first:
            first.append(value)
    return first[:3]


def leave_out(taken, bad, preference):
    """The names the next ask leaves out (the broker takes three): the engines that gave nothing usable, then, as a
    preference only, the ones this job has already used. Newest first."""
    names = list(reversed(bad))
    if preference:
        names += [t["engine"] for t in reversed(taken) if t["engine"] not in PSEUDO]
    return list(dict.fromkeys(names))[:3]


def log_ask(state, entry):
    if not os.path.isdir(state.dir):
        os.makedirs(state.dir, exist_ok=True)
    with open(state.path("asks.jsonl"), "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")


def count_asks(state):
    log_path = state.path("asks.jsonl")
    if not os.path.isfile(log_path):
        return 0
    count = 0
    with open(log_path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                data = json.loads(line)
                if isinstance(data, dict) and "at" in data:
                    count += 1
            except Exception:
                pass
    return count


def ask_engines(state_id, ref):
    out = []
    for row in tickets().used(state_id):
        if "ask" in row:
            ask_id = row["ask"]
        else:
            path = os.path.join(tickets()._job_dir(state_id, None), "calls", str(row["n"]))
            data = J.load(path)
            ask_id = data.get("ask") if isinstance(data, dict) else None
        if ask_id == ref:
            e = row.get("engine")
            if e and e not in PSEUDO:
                out.append(e)
    return out


def ask_rounds(job, a, rec, state, base, rev, hidden, work, n, feedback):
    """The one-shot route: ask, grade, ask again, until it lands, three replies fail, the calls run out, or an answer
    only the owner can act on. Waits have no deadline."""
    progressed()                                   # one job's wait never carries into the next job in this process
    STOP_WHEN[0] = lambda: bool(state.done() or tickets().status(state.id) == "closed")            # a cancelled job ends the wait at once
    prefer, broken, setup, hosted, said, answered, garbled = True, [], [], "", None, bool(n), 0
    cause = ""
    tried_local = []                               # the long local try is announced once per run
    local_announced = False
    backoff = WAIT_S
    backoff_total = 0
    backoff_what, backoff_count = None, 0
    rung_said = False                              # "claude rung:" is said once per streak of refused rungs
    moved = job.get("claude_first") is True or claude_draw(job, state, n)      # its one Claude turn is the first round: no last-resort turn
    first = moved and not n and not any(state.options().get(k) for k in ("claude_first_started", "claude_first_done"))
    while n < a.rounds:
        if state.done():
            rec["result"] = state.done()["result"]
            return
        st = tickets().status(state.id)
        if st == "closed":
            rec["result"] = closed_result(state.id)
            return
        if st == "exhausted":
            rec["result"] = EXHAUSTED
            return
        if st == "full":
            sleep(WAIT_S)
            continue
        taken = tickets().used(state.id)
        beat()
        text = packet(job, feedback.replace(HOME, "~"))   # the home path in a failure stops no retry
        JOBSAVE_PACKET[0] = text
        hit = PRIVATE.search(text)
        if hit:                   # from round 2 the feedback can hold it: the rounds so far are still recorded
            why_not = "the packet holds a private term near character %d" % hit.start()
            where = "the feedback" if PRIVATE.search(feedback.replace(HOME, "~")) else "the packet"
            rec.update(result="blocked: content (private term in %s)" % where, blocked="content",
                       category="private term", error=why_not)
            return
        if first:
            first = False
            state.update(claude_first_started=True)   # on disk before the packet can leave: a restart never sends it
            got = claude_first(job, a, rec, n, base, rev, hidden, work, text, state)     # again, heard back or not
            if got:
                ended, feedback = got
                if ended:
                    return
                n, answered = n + 1, True
            continue                              # the status checks again before anything else is sent
        ref = "dart-%s-%d-%d.md" % (job["name"], n + 1, count_asks(state) + 1)
        bad = setup + broken
        exclude = barred_first(job, leave_out(taken, bad, prefer))
        note("received", job["name"])
        log_ask(state, {"ask": ref, "at": time.strftime("%Y-%m-%dT%H:%M:%S")})
        got = submit(text, ref, state.id, exclude)
        what = kind(got)
        w = backoff if what in ("unresolved", "empty", "broken") else WAIT_S if what in ("wait", "unreadable") else 0
        log_ask(state, {"ask": ref, "code": got.get("code"), "kind": what, "wait": w})
        garbled = garbled + 1 if what == "unreadable" else 0
        if what == "unreadable":
            if garbled > UNREADABLE_WAITS:
                rec["rounds"].append({"category": what, "error": safe(str(got.get("error") or ""))})
                rec["result"] = "stopped: broker answer unreadable"
                return
            print("waiting: the broker's answer could not be read", flush=True)
            sleep(WAIT_S)
            continue
        new = ask_engines(state.id, ref)
        newly = bench_tokens(got, new or [e for e in [got.get("engine") or (got.get("dart") or {}).get("engine")] if e])
        if what == "reply":
            backoff_what, backoff_count = None, 0
            progressed()
            resp, dart = got["response"], got.get("dart") or {}
            usage = resp.get("usage") or {}
            one = {"route": "hosted", "engine": dart.get("engine"), "skipped": dart.get("skipped"),
                   "skip_reasons": got.get("skip_reasons"), "usd": usage.get("cost"), "tokens": usage_tokens(usage)}
            if resp["choices"][0].get("finish_reason") not in (None, "stop"):
                one["finish"] = resp["choices"][0]["finish_reason"]
            hosted = hosted or one["engine"] or ""
            n, prefer, said, answered, backoff = n + 1, True, None, True, WAIT_S
            backoff_total = 0
            ok, feedback = settle_reply(job, a, rec, one, n, base, rev, hidden, work, answer_text(got), state)
            if ok is None or ok:
                return
            continue
        if what == "exhausted":
            rec["result"] = EXHAUSTED
            return
        code = str(got.get("code") or "no answer")
        message = str(got.get("message") or got.get("error") or "")
        reason = reason_of(got)
        listed = got.get("skipped") or []                    # the broker cuts its summary line; this list is whole
        engines = new or [e for e in [got.get("engine") or (got.get("dart") or {}).get("engine")] if e]  # no ticket: named
        if (code, what, reason) != said:
            said = (code, what, reason)
            if what == "wait":
                note_wait(code, reason)
            line = wait_line(code, reason, got) if what == "wait" else None
            if line:
                print(safe(line, 4000), flush=True)
            else:
                print("%s: %s %s" % ("waiting" if what in ("wait", "unresolved", "empty", "broken") else "hosted route", code,
                                     spread(safe(message, 4000))), flush=True)
            if code in TOKEN_CODES and not engines and not any(d.get("engine") for d in listed):
                print("  bench: the answer names no engine, so this %s is counted against none" % code, flush=True)
            if what not in ("wait", "unresolved"):
                note("error" if what != "content" else "refused", job["name"], reason=why_code(message))
                rec["rounds"].append({"category": what, "engine": (engines or [None])[0],
                                      "error": safe("%s %s" % (code, message), 4000)})
        if what == "wait":
            backoff_what, backoff_count = None, 0
            if newly:
                continue                       # that engine is benched now: ask for the next one at once
            if code == "rate_limited":
                got_rung = claude_rung(job, a, rec, n, base, rev, hidden, work, feedback, state)
                if got_rung is not None:
                    ended, feedback = got_rung
                    if ended:
                        return
                    n, answered, rung_said = n + 1, True, False
                    continue
                if not rung_said:
                    rung_said = True
                    print("claude rung: %s" % (rec.get("claude_held") or "not offered"), flush=True)
            else:
                rung_said = False
            sleep(WAIT_S)
            continue
        if what == "unresolved":
            wait_what = code
            backoff_count = backoff_count + 1 if backoff_what == wait_what else 1
            backoff_what = wait_what
            if backoff_total + backoff > BACKOFF_TOTAL_S:
                rec["result"] = "stopped: no engine answered in %d s (limit %d s); nothing was changed" % (
                    backoff_total, BACKOFF_TOTAL_S)
                return
            print("  waiting %s s before the next ask (%s, %d in a row)" %
                  (backoff, wait_what, backoff_count), flush=True)
            backoff_total += backoff
            sleep(backoff)
            backoff = min(2 * backoff, BACKOFF_MAX_S)
            continue
        if what in ("empty", "broken"):
            broken += [e for e in engines if e not in broken]
            if engines:                      # that engine is left out and says nothing about the others: ask the next at once
                backoff_what, backoff_count = None, 0
                continue
            wait_what = "empty" if what == "empty" and not got.get("code") else code
            backoff_count = backoff_count + 1 if backoff_what == wait_what else 1
            backoff_what = wait_what
            if backoff_total + backoff > BACKOFF_TOTAL_S:
                rec["result"] = "stopped: no engine answered in %d s (limit %d s); nothing was changed" % (
                    backoff_total, BACKOFF_TOTAL_S)
                return
            print("  waiting %s s before the next ask (%s, %d in a row)" %
                  (backoff, wait_what, backoff_count), flush=True)
            backoff_total += backoff
            sleep(backoff)                   # no engine could be named: wait, and wait longer each time
            backoff = min(2 * backoff, BACKOFF_MAX_S)
            continue
        if what == "stop":
            if code == "lotr_stop":
                rec["result"] = "stopped: LOTR refuses this job (%s)" % (reason or "no reason")
            else:
                rec["result"] = "stopped: %s: %s" % (code, safe(message))
            return
        fresh = [e for e in engines if e not in setup]
        if what == "setup" and fresh:
            setup += fresh
            sleep(WAIT_S)
            continue
        if prefer and leave_out(taken, bad, True) != leave_out(taken, bad, False):
            prefer = False                       # only a preference kept an engine out: ask without it
            continue
        if what == "none" and broken:            # all that is left gave nothing usable: ask it again, not never
            broken, prefer = [], True
            sleep(WAIT_S)
            continue
        if what == "setup" or (what == "none" and setup):
            rec["result"] = "stopped: %s: %s" % (code if what == "setup" else "engine setup fault", safe(message))
            return
        break                                    # a content refusal, or no engine at all: one local try
    else:
        # the rounds ran out without a landing: Claude is the last rung of the ladder (owner 2026-12-11), one round,
        # only for a packet claude_refusal passes and only while the pacing line admits it
        if answered and not moved:
            text = packet(job, feedback.replace(HOME, "~"))
            JOBSAVE_PACKET[0] = text
            if claude_refusal(text) is None:
                claude_round(job, a, rec, n, base, rev, hidden, work, text, state)
        return
    for d in listed:
        print("    %s: %s" % (d.get("engine"), d.get("message") or d.get("code")))
    if any(k in message or any(k in str(d.get("message")) for d in listed) for k in ("gate check", "level check")):
        for line in flagged_places(job):
            print("    " + line)
    if what == "content" and hosted:             # a hosted engine started this job: never retry on a weaker local one
        rec["rounds"].append({"category": "stopped", "error": "%s had the job; the retry was refused and a local "
                              "engine is weaker" % hosted})
        print("  stopped: %s had the job and the retry was refused; not moved to a local engine" % hosted)
    else:
        said_local = None
        while True:                          # a wait is not the local try's answer: wait, then try it again
            if state.done():
                rec["result"] = state.done()["result"]
                return
            st = tickets().status(state.id)
            if st == "closed":
                rec["result"] = closed_result(state.id)
                return
            if st == "exhausted":
                rec["result"] = EXHAUSTED
                return
            if st == "full":
                code = "calls_in_flight"     # local() is not called while every ticket is taken
            else:
                if not local_announced:
                    print("local try: asking one of your own engines (up to 30 min)", flush=True)
                    local_announced = True
                reply, who, err = local_first(ref, work, state.id, tried_local)
                code = None if reply is not None and reply.strip() else local_said(err)
                if code == "job_closed":
                    rec["result"] = closed_result(state.id)
                    return
                if code == "job_exhausted":
                    rec["result"] = EXHAUSTED
                    return
                if code is None:
                    break
            if code != said_local:           # said once, not on every wait
                said_local = code
                print(local_wait_line(code), flush=True)
            sleep(WAIT_S)
        note("routed" if reply is not None else "no_route", job["name"], who, "ok" if reply is not None else why_code(err))
        one = {"route": "local", "engine": who, "hosted_refused": safe(message, 4000), "usd": 0}
        if reply is None or not reply.strip():
            bench_local(who, err)
            print("  local send failed (%s):\n    %s" % (who, spread(kept(err))))
            rec["rounds"].append(dict(one, category="send failed", error=kept(err)))
            cause = local_cause(err)
        else:
            answered = True
            ok, _ = settle_reply(job, a, rec, one, n + 1, base, rev, hidden, work, reply, state)
            if ok is None or ok:
                return
            cause = "the local try failed its tests"
    may_claude = not answered and claude_refusal(text) is None
    if what == "content":
        places = flagged_places(job)
        rec.update(result="blocked: content refused (%s)" % why_code(message), blocked="content", flagged=places)
        for line in places:
            print("    " + line)
    else:
        if may_claude and not moved:             # q12: Claude is an engine of the process, last in line, held to the pacing line
            if claude_round(job, a, rec, n, base, rev, hidden, work, text, state) is not None:
                return
        rec["result"] = "stopped: no eligible engine (%s)" % cause if cause else "stopped: no eligible engine"
    if may_claude:
        rec["no_engine"] = True                  # the spawn guard reads this field


# -- Claude as an engine (q12) -------------------------------------------------------------------------------------
# The owner's own Claude plan through the CLI, never a reseller (owner 2026-12-03, 2026-12-09). It is asked when no other
# engine was eligible, only for a packet that passes claude_refusal; a claude_first job instead asks it in the first round
# only, for what claude_release lets go. Either way only while the weekly pacing line admits it.
CLAUDE_MODEL = "claude-sonnet-5-6"
CLAUDE_TESTS_MODEL = "claude-opus-5-6"
USAGE_FILE = os.path.join(HOME, ".claude/golden-thread/usage/latest.json")
NEXT_FILE = os.path.join(HOME, ".claude/golden-thread/farm/next.json")


def claude_model(job):
    """The model Claude runs for this job: Opus writes a job's tests, Sonnet builds (owner: opus writes tests,
    sonnet builds). A job that is not a dict, or has no write_tests key, gets CLAUDE_MODEL."""
    if isinstance(job, dict) and job.get("write_tests"):
        return CLAUDE_TESTS_MODEL
    return CLAUDE_MODEL


def claude_weight(job, now=None):
    """-> float 0..100. 0 when pacing does not allow, else the headroom weight scaled by the farm cap."""
    ok, _ = claude_pacing(job)
    if not ok:
        return 0.0
    try:
        import gt_farm_next as N
        try:
            with open(USAGE_FILE, encoding="utf-8") as fh:
                usage = json.load(fh)
        except (OSError, ValueError):
            return 0.0
        try:
            with open(NEXT_FILE, encoding="utf-8") as fh:
                config = json.load(fh)
        except FileNotFoundError:
            config = {}
        except (OSError, ValueError):
            return 0.0
        t = time.time() if now is None else now
        w, why = N.claude_headroom(usage, (config.get("reserve") or {}).get("claude", 0), t)
        if why == N.NO_READING:
            return 0.0
        w = w * min(100, max(0, float((config.get("caps") or {}).get("claude", 100)))) / 100.0
        if not math.isfinite(w) or w < 0:
            return 0.0
        return w
    except Exception:                                  # noqa: BLE001
        return 0.0


def claude_draw(job, state, n):
    """The draw picks the claude_first path only and authorizes nothing; 100 stands for the two other paid plans at their
    on-pace weight of 50."""
    if job.get("claude_first") is True:
        return False
    opts = state.options()
    if "claude_draw" in opts:
        return opts["claude_draw"] is True
    if n != 0:
        return False
    w = claude_weight(job)
    d = random.random() < w / (w + 100.0)
    state.update(claude_draw=d)
    return d


def claude_pacing(job, now=None):
    """-> (allowed, why). The pacing line is gt_gateway.pacing_decision, read only from the installed farm (FARM), never
    from the job's own tree: a job must not supply the code that paces it. No such function means no way to hold the line:
    Claude is not asked. A missing or unreadable usage file fails open, as the function does for a bad reading."""
    import dart_off
    if dart_off.off("claude-cli"):
        return False, "turned off by the owner"
    try:
        for d in [FARM]:
            if os.path.exists(os.path.join(d, "gt_gateway.py")):
                spec = importlib.util.spec_from_file_location("dart_pacing_gw", os.path.join(d, "gt_gateway.py"))
                sys.path.insert(0, d)
                try:
                    mod = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(mod)
                finally:
                    sys.path.remove(d)
                if hasattr(mod, "pacing_decision"):
                    break
        else:
            return False, "no pacing function is installed"
        try:
            with open(USAGE_FILE, encoding="utf-8") as fh:
                u = json.load(fh)
        except (OSError, ValueError):
            u = {}
        t = time.time() if now is None else now
        ok, why, retry = mod.pacing_decision(u.get("seven_day"), u.get("seven_day_resets"), u.get("ts"), t, 100, 3600)
        return ok, (why if ok else "%s (the line catches up in %d s)" % (mod.QUOTA_WORDS, retry))
    except Exception as e:                                  # noqa: BLE001
        return False, "the pacing check failed: %s" % type(e).__name__


def claude_send(text, work, model=None):
    """-> (reply or None, usage, why not). No tools, no MCP; the provider variables are dropped so it goes direct."""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("ANTHROPIC_", "CLAUDE_CODE_USE_", "AWS_BEARER_TOKEN_"))}
    try:
        r = subprocess.run(["claude", "-p", "--safe-mode", "--tools", "", "--strict-mcp-config", "--output-format",
                            "json", "--model", model or CLAUDE_MODEL], input=text, capture_output=True, text=True,
                           timeout=900, cwd=work, env=env)
        got = json.loads(r.stdout)
        if r.returncode or got.get("is_error") or not got.get("result"):
            return None, {}, "exit %d: %s" % (r.returncode, str(got.get("result") or r.stderr)[-300:])
        return got["result"], got.get("usage") or {}, ""
    except (OSError, ValueError, AttributeError, subprocess.TimeoutExpired) as e:
        return None, {}, "%s: %s" % (type(e).__name__, str(e)[-300:])


def claude_round(job, a, rec, n, base, rev, hidden, work, text, state, restore=()):
    """Claude goes through LOTR as a plan engine; no direct send."""
    rec["claude_held"] = "Claude goes through LOTR as a plan engine; no direct send"
    print("Claude not asked: " + rec["claude_held"], flush=True)
    return None


def claude_rung(job, a, rec, n, base, rev, hidden, work, feedback, state):
    """The Claude rung when every hosted engine is out (rate_limited): the same turn as the last-resort one. -> None
    when the packet is refused or Claude was not used, else claude_round's (ended, feedback)."""
    text = packet(job, feedback.replace(HOME, "~"))
    if claude_refusal(text) is not None:
        return None
    return claude_round(job, a, rec, n, base, rev, hidden, work, text, state)


def claude_release(text):
    """The release checks a hosted send of `text` shares with Claude's first turn, through the farm's own functions: not
    switched off or locked down, an open farm period, the class's level cap, never-send, secrets, internal names, private
    terms. Not LOTR unlock or the signed engine-row checks (Claude has no row); level 2 goes on the owner's separate
    ruling for Claude plus the open period. -> (why not or None, the packet the gate judged, what restores the reply's
    placeholders)."""
    why = claude_refusal(text)
    if why:
        return why, "", []
    try:
        import gt_farm_broker as BR
        import gt_farm_send as FS
        BR.stop_check()
        BR.period_check()
        vault = FS.LV.configured_vault()
        cap = vault and BR.class_cap(FS, BR.AGENT_CODE_CLASS, vault)[0]
        proof = cap and FS.packet_file_level(FS.packet_task(text), FS.LV.packet_sources(text), vault,
                                             FS.secret_scanner(vault))
        if not proof or proof["level"] in FS.LV.PACKET_NEVER:
            return "the farm's level check", "", []
        ok, said, judged, restore = FS.release(proof["msgs"], {"name": "claude", "local": False}, vault, accepts=cap,
                                               claim=proof["task_level"], sources=proof["sources"], exact=True,
                                               stamps=False, standing=True)
        if not ok:
            return "the farm's %s check" % ("level" if said.startswith("level:") else "gate"), "", []
        packet = FS.scrub_text(proof["msgs"], vault)[0]           # as a hosted engine gets it
        if FS.render_blank_runs(packet) != judged:                # the gate reads it with the blank lines dropped
            return "the farm's gate check (it judged another packet)", "", []
    except Exception as e:                        # noqa: BLE001 -- a refusal, or a check that cannot run: nothing goes
        return "the farm's checks refused or could not run (%s)" % (getattr(e, "code", None) or type(e).__name__), "", []
    return None, packet, restore


def claude_first(job, a, rec, n, base, rev, hidden, work, text, state):
    """The one Claude turn of a claude_first job, sent only what claude_release lets go. -> claude_round's answer; None
    says why in the job's events, and the normal order goes on."""
    why, packet, restore = claude_release(text)
    got = None
    if why:
        print("Claude not asked: %s" % why, flush=True)
        rec["claude_held"] = safe(why)
    else:
        got = claude_round(job, a, rec, n, base, rev, hidden, work, packet, state, restore)
    if got is None:
        note("no_route", job["name"], claude_model(job),
             why_code(why or rec.get("claude_held") or rec["rounds"][-1]["error"]))
    return got


def settle_reply(job, a, rec, one, n, base, rev, hidden, work, reply, state):
    if barred(job, one.get("engine")):
        print("round %d: %s wrote this job's tests, so its reply is not used" % (n, engine_name(one.get("engine"))), flush=True)
        rec["rounds"].append(dict(one, category="barred", error="this engine wrote the job's tests"))
        return False, ""
    print("round %d: DART picked %s (%s)" % (n, one["engine"], one["route"]), flush=True)
    note("sent", job["name"], one["engine"])
    note("returned", job["name"], one["engine"])
    rec["rounds"].append(one)
    return settle(job, a, rec, one, n, base, rev, hidden, work, reply, state, None)


def resumed(job, a, rec, state, base, rev, hidden, work):
    """What an earlier run of this job left: its graded rounds, and a reply it never graded, which is graded now,
    before any new call. -> (graded rounds, feedback, True when that reply ended the job)."""
    n, feedback = 0, ""
    for _, _, verdict in state.replies():
        if verdict and verdict.get("one"):
            rec["rounds"].append(verdict["one"])
            if verdict["one"].get("passed") is not None:
                n, feedback = n + 1, verdict.get("feedback") or ""
    while n < a.rounds and state.pending():
        number, record = state.pending()
        one = dict(record["one"])
        paths = [prefix() + p for p in job["edit"]]
        if record["rev"] != rev and sh("git", "-C", TREE, "diff", "--quiet", record["rev"], rev, "--", *paths).returncode:
            print("  a saved reply was written against files that have changed since: not graded")
            state.save_verdict(number, {"one": dict(one, category="stale reply"), "feedback": ""})
            continue
        print("grading the reply an earlier run saved, before any new call", flush=True)
        n += 1
        rec["rounds"].append(one)
        ok, feedback = settle(job, a, rec, one, n, base, rev, hidden, work, record["reply"], state, number)
        if ok is None or ok:
            return n, feedback, True
    return n, feedback, False


def terminate(state, result, code, line=None):
    """The one way a job ends (design 3.5). First the farm's tickets().close(job, result, code): its `closed` record is
    the fence that refuses any later call and the result, and the first ending to link it wins. Then the winner is
    copied to done.json (first write wins). Whoever writes done.json logs `line` (the job's jobs.jsonl record) with the
    winner's result. -> (the winning record, the calls still in flight)."""
    try:
        winner, flying = tickets().close(state.id, result, code)
    except (ImportError, OSError):                   # a farm with no ticket module ran nothing: done.json alone
        winner, flying = {"result": result, "code": code}, []
    if state.finish(winner["result"], winner["code"]) and line is not None:
        line["result"] = winner["result"]
        line.setdefault("chain", CHAIN)
        line.setdefault("stage", stage_of(line["result"]))
        log(line)
        repair_after(line)
        record_after(line)
    return winner, flying


def exit_code(rec):
    if rec["result"].startswith(("committed", "held")):
        return 0
    return 5 if rec.get("blocked") == "content" else 1


def build(job, a, state, hidden_dir, work, started):
    """One run of an admitted job (`state`), or the --check run (state None). Ends in sys.exit."""
    branch = sh("git", "-C", TREE, "branch", "--show-current").stdout.strip()
    if not branch.startswith("build/"):
        sys.exit("refused: the tree is on %r, not a build/ branch" % branch)
    paths = [prefix() + p for p in job["edit"]]
    base = os.path.join(work, "golden-thread-plugin")

    def record(**more):
        rec = {"at": time.strftime("%Y-%m-%d %H:%M"), "name": job["name"], "rounds": [], "result": "failed"}
        if state:
            rec["job_id"] = state.id
        rec.update(more)
        started[0] = rec
        return rec

    def end(rec):
        own = rec["result"]
        winner, _ = terminate(state, rec["result"], exit_code(rec), None if rec.get("_logged") else rec)
        said = winner["result"]
        if own.startswith("held") and said != own:
            held_path = re.search(r"--apply (\S+)|apply (\S+) by hand", own)
            said += "; a passing patch was kept at %s and not offered" % (next(g for g in held_path.groups() if g),)
        print("result: " + said)
        sys.exit(winner["code"])

    if state and os.path.exists(state.path("pass", "meta.json")):     # judged and passed before: only deliver it
        rec = record()
        rec["rounds"] = [v["one"] for _, _, v in state.replies() if v and v.get("one")]
        rec["result"] = deliver(job, state, work)
        end(rec)
    rev = hidden = stop = cannot = rec = None
    before = {}
    auto_test_net = False

    def step_preflight():
        nonlocal rev, hidden, stop, before, auto_test_net, cannot
        with locked():                        # never a copy of another job's half-landed files
            if not a.check:
                why = unfinished()
                if why:
                    sys.exit("refused: %s; nothing sent" % why)
                dirty = sh("git", "-C", TREE, "status", "--porcelain", "--", *paths).stdout.strip()
                if dirty:
                    sys.exit("refused: uncommitted changes in the job's files:\n" + dirty)
            rev = sh("git", "-C", TREE, "rev-parse", "HEAD").stdout.strip()      # the tests before the change
            hidden, stop = vet(job, hidden_dir, work, rev)
            if not stop:
                export(rev, prefix().rstrip("/") or ".", base)
                committed_tests(base, rev, job["tests"], hidden, also=read_tests(job))
                if job.get("test_net") is True:
                    deps(base)
        before = {}
        auto_test_net = False
        if job.get("write_tests"):
            before, stop = write_before(base, job)
            before = {}
        elif not stop:
            auto_test_net = "test_net" not in job
            stop, before = preflight(base, job, hidden)
            before_out = JOBSAVE_BEFORE[0]
            stop, before = net_retry(base, job, hidden, stop, before)
            auto_test_net = auto_test_net and job.get("test_net") is True
            if auto_test_net:                    # the retried run is the one that stands
                before_out = JOBSAVE_BEFORE[0]
            if state:
                save_whole(state, "before.tests", before_out)
        if not stop:
            try:
                stop = sandbox_imports(base, job, write_run(base, job.get("test_net") is True))
            except Exception:
                pass
        if not stop:
            try:
                gaps = brief_gaps(job.get("brief") or "", hidden)
                if gaps:
                    print("  note: the hidden tests assert %d value(s) the brief never states: %s%s" %
                          (len(gaps), ", ".join(gaps[:10]), " ..." if len(gaps) > 10 else ""))
            except Exception:
                pass
        cannot = stop and "the tests cannot pass here (%s): %s" % stop
        return True

    def step_tests():
        nonlocal stop, cannot
        if not job.get("write_tests") and not stop and not before:
            print("  before the change every test passes")
            if not job.get("passes_before"):
                if a.check:
                    print("check: a build would be refused without \"passes_before\": true in the job file")
                else:
                    stop = ("passes before", "every test passes on the unchanged copy")
                    cannot = stop[1] + "; set \"passes_before\": true in the job file if that is expected"
        if a.check:
            if cannot:
                print("check: " + cannot)
            sys.exit(3 if stop else 1 if before else 0)
        return True

    def step_build():
        nonlocal rec
        rec = record(fail_before=bool(before), **({"test_net": "auto"} if auto_test_net else {}))
        if before:
            rec["before"] = before
        if stop and (job.get("preflight", True) or stop[0] in ("not run", "missing test file", "no tests",
                                                              "passes before")):
            rec.update(result="not run: " + cannot, category=stop[0], error=stop[1])
            log(rec)
            print("result: %s\nNothing was sent." % rec["result"])
            sys.exit(3)
        try:
            n, feedback, over = resumed(job, a, rec, state, base, rev, hidden, work)
            if not over:
                ask_rounds(job, a, rec, state, base, rev, hidden, work, n, feedback)
        except Exception as e:                       # noqa: BLE001 -- run_flow contains it: name it in the job's line first
            log_crash(rec, e)
            raise
        return True

    chain = job.get("chain") if isinstance(job.get("chain"), str) else "tools"
    result = dart_flow.run_flow(chain, {"preflight": step_preflight, "tests": step_tests, "build": step_build})
    if not result.get("ok") and rec is None:
        sys.exit("refused: the %s stage failed: %s" % (result.get("stage"), result.get("cause")))
    end(rec)


def cancel(jid):
    state = J.Job(jid)
    if not state.options():
        sys.exit("refused: there is no job %s" % jid)
    line = {"at": time.strftime("%Y-%m-%d %H:%M"), "name": state.options().get("name") or jid, "job_id": jid, "rounds": []}
    winner, flying = terminate(state, "cancelled by the owner", 1, line)
    print("result: " + winner["result"])
    if flying:
        print("in flight: %d dispatch(es): %s" % (len(flying), ", ".join(str(t.get("dispatch")) for t in flying)))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("job", nargs="?")
    ap.add_argument("--hold", action="store_true", help="keep a passing change for approval, commit nothing")
    ap.add_argument("--apply", metavar="HELD", help="commit a held change")
    ap.add_argument("--approver", choices=("owner", "automated"), default="owner")
    ap.add_argument("--rounds", type=int)
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--packet", action="store_true", help="print the packet size, run and send nothing")
    ap.add_argument("--resume", metavar="ID", help="take up a job a killed run left (dart_check.py does this)")
    ap.add_argument("--cancel", metavar="ID", help="close a job: it is never restarted")
    a = ap.parse_args(argv)
    if a.apply:
        sys.exit(apply_held(a.apply, a.approver))
    if a.cancel:
        return cancel(a.cancel)
    opts = {}
    if a.resume:
        opts = J.Job(a.resume).options()
        if not opts:
            sys.exit("refused: there is no job %s" % a.resume)
        a.job, a.hold, a.rounds = J.Job(a.resume).path("job.json"), opts["hold"], opts["rounds"]
    if not a.job:
        ap.error("a job file is needed")
    with open(a.job, "rb") as fh:
        raw = fh.read()
    job = json.loads(raw)
    tree = opts.get("tree") if a.resume else job.get("tree")     # run.json's on a resume; never a default
    if job.get("route") is not None:
        why_tree = 'the agent route was removed: take "route" out of the job file'
    else:
        why_tree = tree_refused(tree)
    if why_tree and not a.resume:
        sys.exit("refused: %s; nothing sent" % why_tree)
    if not why_tree:
        use_tree(tree)
    a.rounds = a.rounds or job.get("rounds") or 3
    a.hold = bool(a.hold or job.get("hold"))
    if a.packet:
        print("packet: %d characters" % len(packet(job, "")))
        return
    hidden_dir = opts.get("hidden") or job.get("hidden_tests")
    if hidden_dir and not opts.get("hidden"):       # relative to the job file
        hidden_dir = os.path.join(os.path.dirname(os.path.abspath(a.job)), os.path.expanduser(hidden_dir))
    state = held = None
    started = [None]                            # the run's record, once there is one
    if not a.check:
        why = farm_ready()
        if why:
            line = {"at": time.strftime("%Y-%m-%d %H:%M"), "name": job["name"], "rounds": [], "result": "not run: " + why}
            if a.resume:                  # a restart ends here, or it is restarted until the starts run out
                held = J.lock(a.resume)
                if held is None:
                    print("result: not run: already running (job %s)" % a.resume)
                    sys.exit(3)
                line["job_id"] = a.resume
                terminate(J.Job(a.resume), line["result"], 3, line)
                held.close()
            else:
                log(line)
            print("result: not run: %s\nNothing was sent." % why)
            sys.exit(3)
        if why_tree:                              # only a resume gets here: the job ends, nothing is sent
            held = J.lock(a.resume)
            if held is None:
                print("result: not run: already running (job %s)" % a.resume)
                sys.exit(3)
            result = "refused: %s; nothing sent" % why_tree
            terminate(J.Job(a.resume), result, 1, {"at": time.strftime("%Y-%m-%d %H:%M"), "name": job["name"],
                                                   "job_id": a.resume, "rounds": []})
            held.close()
            sys.exit(result)
        try:
            jid = a.resume or J.job_id(job["name"], raw, "" if job.get("tree") else TREE)
        except ValueError as e:
            sys.exit("refused: %s" % e)
        held = J.lock(jid)
        if held is None:
            print("result: not run: already running (job %s)" % jid)
            sys.exit(3)
        state = J.Job(jid)
        done = state.done()
        closed = J.load(os.path.join(tickets()._job_dir(jid, None), "closed"))      # read, not counted
        if done or closed:                                # an ended id is final: its result again, nothing run
            winner, _ = terminate(state, (done or {}).get("result") or "stopped: job closed", (done or {}).get("code", 1),
                                  {"at": time.strftime("%Y-%m-%d %H:%M"), "name": job["name"], "job_id": jid,
                                   "rounds": []})
            held.close()
            print("result: %s" % winner["result"])
            print("already ended (job %s); dart.py build makes a new job" % jid)
            sys.exit(winner["code"])
        state.admit(raw, {"name": job["name"], "tree": TREE, "hold": a.hold, "rounds": a.rounds, "hidden": hidden_dir,
                          "python": sys.executable})
        print("job %s" % jid, flush=True)
    work = tempfile.mkdtemp(prefix="dart-step-")
    BEAT[0] = state.beat if state else None
    beat()
    try:
        build(job, a, state, hidden_dir, work, started)
    except SystemExit as e:
        if state and not state.done():
            rec = started[0]
            result = rec["result"] if rec and rec.get("_logged") else str(e.code)
            line = {"at": time.strftime("%Y-%m-%d %H:%M"), "name": job["name"], "job_id": state.id, "rounds": []} if a.resume and not (rec and rec.get("_logged")) else None
            terminate(state, result, e.code if isinstance(e.code, int) else 1, line)
        raise
    except KeyboardInterrupt as e:                   # killed: the job stays open and dart_check.py takes it up
        log_crash(started[0], e)
        raise
    except BaseException as e:                       # noqa: BLE001 -- recorded, then raised as it was
        log_crash(started[0], e)
        if state and state.crashed():
            terminate(state, (state.done() or {}).get("result") or ("crashed %d times: not started again" % J.MAX_CRASHES), 1)
        raise
    finally:
        BEAT[0] = None
        if held:
            held.close()
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    try:
        main()
    finally:
        if LOGGED[0]:                               # only a run that wrote a job's line; never a test's import
            optimize_after_job()
