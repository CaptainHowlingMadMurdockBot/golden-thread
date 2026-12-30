#!/usr/bin/env python3
"""gt_workflow_ui.py -- the data for gt_ui's WORKFLOWS page (0.23.0), printed as one JSON object.

    gt_workflow_ui.py            # what gt_ui.py runs for /api/page/workflows
    gt_workflow_ui.py source NAME ARGS_JSON   # gt's form sources workflow.starters, workflow.names,
                                              # workflow.suggestions (design 27 D10 F2; read-only, no arguments)

gt_ui runs this with a clean environment and a time limit (see the page convention in gt_ui.py). It READS
only: your workflows (~/.claude/golden-thread/workflow/workflows/*.json), the tail of runs.jsonl and the
state.json of runs still waiting or failed. It writes nothing and never makes the approval key.

What it never prints:
  * step output: no run folder output file is opened; a waiting run's resolved message and prompt are not
    read into the page (they can hold values filled from earlier steps); a notify step's text is not shown
    (R9: a phone alert carries a title and a run id only, and the page treats every channel the same way)
  * a credential shape: every string is checked against gt's shapes (gt_secret_shapes when it can be found,
    and gt_workflow's own); a matching string is replaced whole
  * a raw failure note: a failure is shown as a plain reason chosen from a short list, never the note itself,
    which can carry a gateway's or a tool's text

The editor (0.23.0). Each workflow of yours also carries `edit`: whether the page's builder may edit it and,
if so, the workflow's whole JSON exactly as the file holds it, WITHOUT `approvals` (the page never sees,
sends or makes one; gt_ui carries the file's own over) and with its schedule unchanged (the page shows it
read-only; gt_ui refuses an edit that changes it). A workflow is left to the terminal (`editable` false, a
plain reason, the edit command) when any of its text looks like a credential, it is too big for the page's
change route, or it has a step of a kind the format does not know (a notify step's text is never shown).
`format` is the step kinds, their keys, the allowed gt scripts and the other closed lists, read from
gt_workflow's own tables so the page cannot drift from the checker. The edit itself goes through gt_ui's
presence-gated `workflow-edit` change, never through this script. `locked` names the locked tiles the file
holds (schedule, shell, owner_shell, approval; names only): with none, the page edits it without an unlock.

The builder's palette (0.23.0 drag-and-drop builder). `palette` adds what the format alone cannot: the LOTR
connection ids (from the workflow catalog, and from the lotr steps of your workflows and the starters), the ops
the catalog offers or those steps already use, and the gt agent names a step may hand to.

Loops (design 23, page step). A workflow with a `loop` step is edited in the page like any other: the loop's
passes (`repeat` or `over`), its stop rule (`until`, `exhausted`) and the ORDER of its body steps; body steps
are shown read-only and added only as a copy of a section. `sections` lists the installed sections, each with
its steps as the engine's own `_insert_steps` makes them, with the prefix and each input left as a marker
(PREFIX_MARK, INPUT_MARK) the page fills in one pass; nothing else is changed in the page, so the copy agrees
with `gt_workflow.py insert NAME SECTION --into LOOP` (tested). A section holding a step that cannot run in a
loop (a shell step, a LOTR write or consent, a loop), text that looks like a credential, or the marker text
itself is listed with why and no steps. A loop body holding a step the page cannot show (a shell step, an
unknown kind, something that is not a step) keeps the workflow at the terminal. The save path is unchanged:
gt_ui's check runs the engine's validate_workflow, whose loop rules are the only ones that decide.

A new workflow (0.23.0). `create` carries what the builder needs to make one: the engine's name rule (`rule`),
the starters to start from (`templates`, each one's JSON without approvals, schedule, name or date), the
command prefix for the terminal commands it names, and the terminal command that makes a blank one. The save is
gt_ui's presence-gated `workflow-create` change (name + the workflow's JSON), never this script: gt_ui runs
`gt_workflow.py new NAME --from-description FILE --save`, which refuses a name that exists, so nothing is
overwritten. A new workflow holds no locked tile, so making one needs no unlock; the presence check at Save stays.

Every action names one of three routes, and nothing else:
  change   a gt setting from gt_ui.CHANGE_SETTINGS, applied by gt_ui only after a presence check bound to the
           change's hash (here: turning ui_claude_requests on, so requests to Claude become possible)
  ask      a request to Claude (gt_ui proposal kind "request"), only while ui_claude_requests is on; Claude
           reads it as untrusted data and asks the person before anything runs
  command  a command shown in the shell's fix box (G.runBox): one "Run this in a terminal" button for a gt script
           (gt_ui asks Touch ID, rate-limits and journals it), else Copy command; edit, approve, schedule and a
           step's confirmation are Copy command only, and gt_ui refuses them if asked

A watchdog ends the script after BUDGET_SECONDS with a small "unknown" answer, so a slow disk cannot hold
the page; the reads are bounded too (MAX_WORKFLOWS files, the last LOG_TAIL_BYTES of runs.jsonl).
"""
import json
import os
import re
import shlex
import sys
import threading
import time

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

BUDGET_SECONDS = 8
MAX_WORKFLOWS = 200
LOG_TAIL_BYTES = 512 * 1024
MAX_WAITING = 30
MAX_FAILURES = 30
MAX_TEXT = 240
HIDDEN = "[hidden: this looked like a credential]"
PAGE = "workflows"
SETTING = "ui_claude_requests"

_OUT_LOCK = threading.Lock()
_DONE = []



def _q(word):
    """A word of a command the page shows. POSIX quoting everywhere but Windows, where a plain path (drive, backslashes)
    needs none and a quoted one would not run in the owner's shell as shown."""
    if os.name == "nt" and re.fullmatch(r"[\w:\\/.+=@%-]+", word):
        return word
    return shlex.quote(word)


def _emit(obj):
    """One JSON line, always UTF-8 bytes: a Windows console would write its own code page, and the reader decodes UTF-8."""
    line = (json.dumps(obj, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8", "replace")
    out = getattr(sys.stdout, "buffer", None)
    if out is None:
        sys.stdout.write(line.decode("utf-8"))
        sys.stdout.flush()
    else:
        out.write(line)
        out.flush()

def emit(obj):
    with _OUT_LOCK:
        if _DONE:
            return
        _DONE.append(True)
        _emit(obj)


def _watchdog():
    emit({"page": PAGE, "state": "unknown", "error": "the workflows took longer than %d s to read; try again"
          % BUDGET_SECONDS, "workflows": [], "waiting": [], "failures": [], "starters": [],
          "summary": {"workflows": 0, "waiting": 0, "failures": 0}, "empty": False, "empty_words": "",
          "claude_requests": False, "version": "", "generated": ""})
    os._exit(0)


# --- the credential check ----------------------------------------------------------------------------------
def _load_shapes(wf):
    path = wf.find_script("gt_secret_shapes.py")
    if not path:
        return None
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("gt_secret_shapes_for_workflow_ui", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.secret_findings if callable(getattr(mod, "secret_findings", None)) else None
    except (Exception, SystemExit):                               # noqa: BLE001
        return None


class Scrub(object):
    def __init__(self, wf):
        self.wf = wf
        self.findings = _load_shapes(wf)

    def text(self, s, cap=MAX_TEXT):
        s = " ".join(str(s if s is not None else "").split())
        if self.wf.looks_secret(s):
            return HIDDEN
        if self.findings is not None:
            try:
                if self.findings(s):
                    return HIDDEN
            except Exception:                                     # noqa: BLE001 -- fail closed
                return HIDDEN
        return s if len(s) <= cap else s[:cap - 1] + "…"

    def clean(self, v):
        """True when no string anywhere in `v` looks like a credential (fails closed). Nothing is changed."""
        if isinstance(v, str):
            if self.wf.looks_secret(v):
                return False
            if self.findings is not None:
                try:
                    return not self.findings(v)
                except Exception:                                 # noqa: BLE001 -- fail closed
                    return False
            return True
        if isinstance(v, list):
            return all(self.clean(x) for x in v)
        if isinstance(v, dict):
            return all(self.clean(k) and self.clean(x) for k, x in v.items())
        return True

    def tree(self, v):
        if isinstance(v, str):
            return self.text(v, 4000)
        if isinstance(v, list):
            return [self.tree(x) for x in v]
        if isinstance(v, dict):
            return {k: self.tree(x) for k, x in v.items()}
        return v


# --- reading ---------------------------------------------------------------------------------------------
def read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh), None
    except (OSError, ValueError) as e:
        return None, type(e).__name__


LINE_CAP = 4096


def is_link(path):
    """True when `path` is a symlink or, on Windows, any reparse point (a junction, a cloud placeholder). O_NOFOLLOW
    does nothing on Windows, so the reads below check the path itself first, as POSIX refuses a link at open().
    A path that cannot be examined is not called a link: the open that follows reports it."""
    import stat
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & 0x400)


def read_runs_tail(wf):
    """-> (rows, status): the parsed lines of the last LOG_TAIL_BYTES of runs.jsonl, in file order, and
    "ok", "missing" (no such file) or "unreadable" (permission, a symlink, not a regular file, any other error).
    Bounded and non-following: O_NOFOLLOW, regular file only, a line over LINE_CAP bytes is skipped."""
    rows = []
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    if is_link(wf.runs_log()):
        return rows, "unreadable"                                   # a link: never followed, on any platform
    try:
        fd = os.open(wf.runs_log(), flags)
    except (FileNotFoundError, NotADirectoryError):
        return rows, "missing"
    except OSError:
        return rows, "unreadable"                                   # EACCES, ELOOP (a symlink), ...
    try:
        import stat
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return rows, "unreadable"
        size = os.fstat(fd).st_size
        os.lseek(fd, max(0, size - LOG_TAIL_BYTES), os.SEEK_SET)
        chunks, got = [], 0
        while got < LOG_TAIL_BYTES + 1:
            c = os.read(fd, 65536)
            if not c:
                break
            chunks.append(c)
            got += len(c)
        blob = b"".join(chunks)
    except OSError:
        return rows, "unreadable"
    finally:
        os.close(fd)
    lines = blob.split(b"\n")
    if size > LOG_TAIL_BYTES:
        lines = lines[1:]                                          # the first line may be cut
    for ln in lines:
        if len(ln) > LINE_CAP:
            continue
        try:
            d = json.loads(ln.decode("utf-8", "replace"))
        except ValueError:
            continue
        if isinstance(d, dict) and isinstance(d.get("run"), str) and isinstance(d.get("name"), str):
            rows.append(d)
    return rows, "ok"


def run_lines(wf):
    """-> {run id: its newest line} from the last LOG_TAIL_BYTES of runs.jsonl."""
    rows = {}
    for d in read_runs_tail(wf)[0]:
        rows[d["run"]] = d
    return rows


RUN_ID = re.compile(r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{4}$")


def run_state(wf, rid):
    if not RUN_ID.fullmatch(rid or ""):
        return None
    st, _ = read_json(os.path.join(wf.runs_dir(), rid, "state.json"))
    return st if isinstance(st, dict) else None


def when_words(rid):
    m = re.match(r"^(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})", rid or "")
    return "%s-%s-%s %s:%s UTC" % m.groups() if m else ""


# --- plain words -----------------------------------------------------------------------------------------
def expansion(wf, doc):
    """-> the one expansion of `doc` this page build reads (slice 2a), or None when it cannot be expanded. None is never
    replaced by the raw document for a decision: such a workflow cannot run alone and "this page could not check it"."""
    try:
        if hasattr(wf, "expand_checked"):
            exp, bad = wf.expand_checked(doc)        # slice 2b-1: the hook reads the callees of a workflow step
            return None if bad else exp
        return wf.expand(doc)
    except Exception:                                             # noqa: BLE001
        return None


_NOT_GIVEN = object()


def shown_steps(wf, doc, flat=_NOT_GIVEN):
    """-> [(step, label)] over the EXPANDED steps of a workflow (a loop is shown as the ordinary steps it expands
    into, read-only); label says which loop and pass a generated step belongs to, else None. `flat`: the page's one
    expansion of `doc` (built here when not given). The labels name the loops as written (display only); a document
    that cannot be expanded (flat None) is SHOWN as written, as before, and decides nothing here."""
    flat = expansion(wf, doc) if flat is _NOT_GIVEN else flat
    flat = doc if flat is None else flat
    loops = [s.get("id") for s in (doc.get("steps") or []) if isinstance(s, dict) and s.get("kind") == "loop"
             and isinstance(s.get("id"), str)]
    rows = []
    tiles = flat.get("_tiles") if isinstance(flat, dict) and isinstance(flat.get("_tiles"), dict) else {}
    in_tile = {}
    for tid, entry in sorted(tiles.items(), key=lambda kv: len(kv[0])):     # the innermost tile names a step last
        for sid in (entry.get("steps") or []) if isinstance(entry, dict) else []:
            in_tile[sid] = (tid, entry.get("workflow"))
    for st in (flat.get("steps") or []) if isinstance(flat, dict) else []:
        if not isinstance(st, dict):
            continue
        sid, label = st.get("id") or "", None
        if isinstance(sid, str) and sid in in_tile:
            label = "workflow %s (step %s)" % (in_tile[sid][1], in_tile[sid][0])
        for lid in loops:
            m = re.match(r"^%s_p([0-9]+)_" % re.escape(lid), sid) if isinstance(sid, str) else None
            if m:
                label = "loop %s, pass %s" % (lid, m.group(1))
                break
            if sid == lid + "_exhausted":
                label = "loop %s, owner card" % lid
                break
        rows.append((st, label))
    return rows


def step_words(wf, doc, st, approvals, scrub):
    """-> (words, badges). Authored text only (titles, tasks, messages as written), never a value a run made."""
    kind = st.get("kind")
    title = st.get("title")
    badges = []
    if kind == "run":
        if "shell" in st:
            words, badges = "runs a shell command, and asks you first each time", ["waits for you"]
        else:
            what = (wf.RUN_SCRIPTS.get(st.get("script")) or {}).get("what") or "a gt tool"
            words = "runs a gt tool: %s" % what
    elif kind == "lotr":
        tier, where = st.get("tier"), "%s (%s)" % (st.get("connection"), st.get("op"))
        if tier == "read":
            words = "reads from %s" % where
        elif tier == "write":
            words = "changes something in %s" % where
            badges.append({"approved": "approved", "void": "approval void: it changed since"}.get(
                approvals.get(st.get("id")), "needs your approval"))
        else:
            words = "sends, merges or deletes in %s: it always asks you" % where
            badges.append("waits for you")
    elif kind == "farm":
        words = "asks your local AI engine: %s" % (st.get("task") or "")
    elif kind == "claude":
        words = "hands a task to Claude"
        badges.append("waits for Claude")
    elif kind == "agent":
        words = "hands a task to Claude's %s helper" % st.get("agent")
        badges.append("waits for Claude")
    elif kind == "you":
        words = "waits for you: %s" % (st.get("message") or "")
        badges.append("waits for you")
    elif kind == "notify":
        ch = st.get("channel")
        words = {"phone": "sends a phone alert (a title and the run number only)",
                 "macos": "shows a notice on this Mac", "email": "sends you an email"}.get(
                     ch, "sends a notice (%s)" % ch)
    elif kind == "validate":
        words = "checks that it worked (%s)" % (st.get("check") or "a check")
    elif kind == "wait":
        words = "waits %s seconds" % st.get("wait", st.get("seconds", "some"))
    elif kind == "set":
        words = "makes a value (%s) for the steps after it" % st.get("op")
    elif kind == "folder":
        if st.get("action") in ("write", "append"):
            words = "%s the file %s in this workflow's own folder" % (
                "adds to" if st.get("action") == "append" else "writes", st.get("path"))
            badges.append({"approved": "approved", "void": "approval void: it changed since"}.get(
                approvals.get(st.get("id")), "needs your approval"))
        else:
            words = "lists this workflow's own folder%s" % ((" (%s)" % st.get("path")) if st.get("path") else "")
    elif kind == "if":
        words = "a branch: the then steps run when its condition is true, the else steps when it is false"
    elif kind == "loop" and "escalation" in st and hasattr(wf, "escalation_resolve") \
            and wf.escalation_resolve(st.get("escalation"))[0] is not None:
        t = wf.escalation_resolve(st.get("escalation"))[0]
        name = st["escalation"] if isinstance(st["escalation"], str) else "your own table"
        words = "a loop that follows the escalation table %s: %s, then the owner card" % (
            name, " > ".join("%s %dx %s" % (r["model"], r["strikes"], r["action"]) for r in t["rows"]))
    elif kind == "loop":
        words = "a loop that does not check out yet (its problems are listed with the workflow)"
    elif kind == "workflow":
        words = "runs the steps of your workflow %s" % st.get("workflow")
    else:
        words = "a step of a kind this page does not know (%s)" % kind
    if st.get("presence"):
        badges.append("needs you at this machine")
    if st.get("when"):
        badges.append("only sometimes")
    if title:
        words = "%s: %s" % (title, words)
    return scrub.text(plain_refs(words)), [scrub.text(b, 60) for b in badges]


def plain_refs(text):
    """{{inputs.sprint}} -> <sprint>; any other reference -> "(a value from an earlier step)"."""
    def one(m):
        ref = m.group(1).strip()
        if ref.startswith("inputs."):
            return "<%s>" % ref[7:]
        if ref in ("run.id", "run.date", "vault"):
            return {"run.id": "<the run number>", "run.date": "<today>", "vault": "<your vault>"}[ref]
        return "(a value from an earlier step)"
    return re.sub(r"\{\{(.*?)\}\}", one, text)


RESULT = {"done": "finished", "failed": "failed", "waiting": "waiting", "needs-attention": "needs attention",
          "stopped": "stopped", "owner-decided": "closed by you after every pass failed"}

WAIT_WHY = {
    "write": "waits for your approval to change something in %s",
    "consent": "waits for you: a send, merge or delete in %s always asks",
    "shell": "waits for you to confirm a shell command",
    "you": "waits for you to say it is done",
    "claude": "waits for Claude to do a step",
    "agent": "waits for Claude to do a step",
    "farm": "waits for Claude: your local AI engine could not do a step",
}


def plain_reason(note, rc=None):
    """A failure's reason, from a short list. The note itself is never shown: it can carry outside text."""
    note = note if isinstance(note, str) else ""
    m = re.fullmatch(r"exit (\d{1,3})", note.strip())
    if m:
        return "the gt tool it runs stopped with an error (exit %s)" % m.group(1)
    low = note.lower()
    if low.startswith("its condition could not be read"):
        return "its 'only sometimes' condition could not be checked"
    if "gateway" in low or "lotr" in low or "connection" in low:
        return "the connected service refused the call or could not be reached"
    if "timed out" in low or "timeout" in low:
        return "it took too long and was stopped"
    if "missing" in low or "no field" in low or "not found" in low:
        return "a value it needs from an earlier step was missing"
    if "engine" in low or "farm" in low:
        return "your local AI engine could not do it"
    return "it stopped with an error" + (" (exit %s)" % rc if isinstance(rc, int) and rc else "")


# --- actions: three routes only ----------------------------------------------------------------------------
def command(label, argv):
    return {"route": "command", "label": label, "command": " ".join(_q(x) for x in argv)}


PLACEHOLDER = "EDIT-ME"
SAFE_INPUT = re.compile(r"^[a-z][a-z0-9_]*$")


def run_command(py, name, doc):
    """`run NAME`, plus NAME=EDIT-ME for each required input with no default (gt_workflow's own name=value
    syntax). The placeholder is a plain word, safe if pasted as it stands: no < > $ ` or quotes."""
    need = [d["name"] for d in doc.get("inputs") or [] if isinstance(d, dict)
            and isinstance(d.get("name"), str) and SAFE_INPUT.fullmatch(d["name"])
            and d.get("required", True) and d.get("default") is None]
    a = command("Run it in a terminal", py + ["run", name] + ["%s=%s" % (n, PLACEHOLDER) for n in need])
    if need:
        a["note"] = ("Before you press Enter, replace each %s with your own value (%s). If a value has spaces, "
                     "put it in quotes yourself." % (PLACEHOLDER, ", ".join(need)))
    return a


TRY_LABEL = "Try it (nothing runs)"


def try_it(py, name, doc, scrub):
    """The "Try it" button: `run NAME [INPUT...] --dry-run --json` (gt_workflow prints the plan and runs, sends and
    saves nothing). Still a command action: the page asks for the inputs, then sends it through G.runBox, so the same
    Touch ID gate and command journal apply. `try` carries what the page needs to build it: the command up to the
    inputs, and each input as a plain label (a value is passed as name=value, one plain word)."""
    ins = []
    for d in doc.get("inputs") or []:
        if not (isinstance(d, dict) and isinstance(d.get("name"), str) and SAFE_INPUT.fullmatch(d["name"])):
            continue
        default = d.get("default")
        ins.append({"name": d["name"],
                    "label": scrub.text(d.get("prompt") or d["name"].replace("_", " "), 120),
                    "required": bool(d.get("required", True) and default is None),
                    "default": None if default is None else scrub.text(str(default), 60)})
    a = command(TRY_LABEL, py + ["run", name, "--dry-run", "--json"])
    a["try"] = {"prefix": " ".join(_q(x) for x in py + ["run", name]), "suffix": "--dry-run --json",
                "inputs": ins}
    return a


def ask(label, payload):
    return {"route": "ask", "label": label, "kind": "request", "payload": payload}


def turn_on_requests():
    return {"route": "change", "label": "Turn on requests to Claude (confirm with Touch ID)", "kind": "setting",
            "payload": {"name": SETTING, "value": "on"}}


def wf_script(wf):
    """The module's own gt_workflow.py, named by its full path. The page's Run button runs only a gt script that sits in
    one of gt's scripts folders (gt_ui.run_folders: the core's and each module's scripts/); the hooks copy under
    ~/.claude/golden-thread/hooks is not one, so a command naming it could only be copied."""
    return os.path.join(HERE, "gt_workflow.py")


def claude_requests_on():
    path = os.path.join(os.path.expanduser("~"), ".claude", "vault-config.json")
    if not os.path.exists(path):
        return True  # no config file: registry default is on
    cfg, _ = read_json(path)
    # the file exists: unreadable, not JSON or not an object is off; a missing key is on
    return isinstance(cfg, dict) and cfg.get(SETTING, "on") == "on"


EDIT_MAX = 44 * 1024             # under gt_ui's WORKFLOW_TEXT_MAX (48 KiB), with room for the person's edits
# How deep a workflow's own JSON may nest and still be edited in the page. gt_ui cleans every reply down to its
# CLEAN_DEPTH (64) levels and replaces a deeper object or list by words; this page's data wraps a workflow in a few
# more levels, so 40 leaves room (a test pins the two). Deeper than this, the workflow is shown but not edited here.
EDIT_DEPTH_MAX = 40
TOO_DEEP_WHY = ("it nests more than %d levels deep, which is too deep to edit here, so it is edited only at your "
                "terminal" % EDIT_DEPTH_MAX)


def deeper_than(value, limit):
    """True when a JSON value nests deeper than `limit` (a scalar is 0, a container one more than its deepest
    member). Walked without recursion, so a file nested thousands deep is answered, not a crash."""
    todo = [(value, 0)]
    while todo:
        v, d = todo.pop()
        if isinstance(v, (dict, list, tuple)):
            if d + 1 > limit:
                return True
            todo.extend((x, d + 1) for x in (v.values() if isinstance(v, dict) else v))
    return False


def loop_lists(step):
    """The step lists a loop holds, as the engine walks them: its `body`, then its redesign body (design 27 slice 3:
    `redesign: {body: [steps], max: N}`), each as (what, value) with the value AS WRITTEN, so a reader that needs a
    list of steps can call anything else unreadable. A redesign that is not an object is returned as it is; an absent
    or null one, and a redesign with no body, are left out. A step that is not a loop has none."""
    if not (isinstance(step, dict) and step.get("kind") == "loop"):
        return []
    out = [("body", step.get("body"))]
    rd = step.get("redesign")
    if isinstance(rd, dict):
        if rd.get("body") is not None:
            out.append(("redesign", rd.get("body")))
    elif rd is not None:
        out.append(("redesign", rd))
    return out


def all_steps(steps):
    """Every step object of a workflow: each step, then (for a loop) its body steps and its redesign body steps, and
    (for each of those) their body steps and redesign body steps, and so on, so every step at any depth is returned
    once, with no recursion."""
    out = []
    todo = [steps]                                  # no recursion: an if's branches (and an if in them) are read too
    while todo:
        cur = todo.pop(0)
        for st in cur if isinstance(cur, list) else []:
            if not isinstance(st, dict):
                continue
            out.append(st)
            for _what, lst in loop_lists(st):
                if isinstance(lst, list):
                    todo.append(lst)
            if st.get("kind") == "if":              # 2026-11-22
                todo.extend(st.get(key) for key in ("then", "else"))
    return out


def _holds_hosted(value):
    """True when anything inside `value` has an "engines" key naming farm-hosted or holding a template ("{{...}}")."""
    todo = [(value, False)]
    while todo:
        v, in_engines = todo.pop()
        if isinstance(v, dict):
            todo.extend((x, in_engines or k == "engines") for k, x in v.items())
        elif isinstance(v, list):
            todo.extend((x, in_engines) for x in v)
        elif in_engines and isinstance(v, str) and (v == "farm-hosted" or "{{" in v):
            return True
    return False


def locked_parts(doc, expanded=None):
    """-> the locked tiles the file holds, read as core gt_ui.workflow_locked reads them and never looser
    (test_gt_ui_workflow_edit pins the two together): "schedule" and "owner_shell" (anything but absent, None or
    False), "shell" (a step with a shell key, of ANY kind, a loop's body and redesign body steps and an if's
    branches included), "approval" (the key is there at all), "disabled" (the key at all) and "farm-hosted"
    (_holds_hosted). A chain (a workflow step, top level or in a loop/if body) is read on its EXPANDED document
    -- `expanded`, the engine's `show --json --expanded` ({"steps": [...]}): a shell step in any pinned copy is
    a "shell" tile, farm-hosted in it is "farm-hosted", a farm step with remote in it is "remote". A chain given
    no readable expansion is "unreadable" (fails closed). A document that is not an object, or steps that are not
    a list of objects, is "unreadable" and counts as locked (fails closed). A loop body, redesign body, or if
    then/else branch that is not a list of dicts is "unreadable" too (read nested ones without recursion). A
    missing "steps" key is not unreadable. Only the terminal sets them. The page edits a workflow holding none
    without an unlock (owner ruling 0.23.0); one holding any stays gated. Only names go to the page: never an
    approval itself."""
    if not isinstance(doc, dict):
        return ["unreadable"]
    out = []
    steps = doc["steps"] if "steps" in doc else []
    chain = any(isinstance(s, dict) and s.get("kind") == "workflow" for s in all_steps(steps))
    if chain:
        x = expanded.get("steps") if isinstance(expanded, dict) else None
        if not isinstance(x, list) or not all(isinstance(s, dict) for s in x):
            out.append("unreadable")
        xs = x if (isinstance(x, list) and all(isinstance(s, dict) for s in x)) else []
    else:
        xs = []
    if doc.get("schedule") is not None and doc.get("schedule") is not False:
        out.append("schedule")
    if not isinstance(steps, list) or not all(isinstance(s, dict) for s in steps):
        out.append("unreadable")
    else:
        for st in all_steps(steps):
            for _w, lst in loop_lists(st):
                if not isinstance(lst, list) or not all(isinstance(b, dict) for b in lst):
                    out.append("unreadable")
                    break
            if st.get("kind") == "if":
                for key in ("then", "else"):
                    br = st.get(key)
                    if br is not None and (not isinstance(br, list) or not all(isinstance(b, dict) for b in br)):
                        out.append("unreadable")
                        break
    everything = list(all_steps(steps)) + list(all_steps(xs))
    if any("shell" in s for s in everything):
        out.append("shell")
    if doc.get("owner_shell") is not None and doc.get("owner_shell") is not False:
        out.append("owner_shell")
    if "approvals" in doc:
        out.append("approval")
    if "disabled" in doc:
        out.append("disabled")
    if _holds_hosted(doc.get("steps")) or _holds_hosted(xs):
        out.append("farm-hosted")
    if any(s.get("kind") == "farm" and s.get("remote") not in (None, False) for s in everything):
        out.append("remote")
    return list(dict.fromkeys(out))


def loop_body_problem(wf, steps):
    """-> why the page cannot show a loop's body or its redesign body (the workflow then stays at the terminal), or
    "". Fails closed: a body or a redesign that is not a list of steps, a step of a kind the format does not know or
    a nested loop, or a step carrying a shell key (of any kind) is the terminal's."""
    for st in steps:
        for what, body in loop_lists(st):
            if not isinstance(body, list) or not all(isinstance(b, dict) for b in body):
                return ("the %s of its loop cannot be read by the page, so it is edited only at your terminal"
                        % ("body" if what == "body" else "redesign"))
            if any("shell" in b for b in body):
                return "its loop holds a shell step, which only your terminal changes"
            if any(b.get("kind") not in wf.STEP_KINDS or b.get("kind") == "loop" for b in body):
                return "its loop holds a step the page cannot show, so it is edited only at your terminal"
    return ""


def edit_info(wf, py, name, doc, approvals, scrub):
    """-> the `edit` object for one workflow of yours (see the module docstring)."""
    cmds = {"edit": command("Edit it in a terminal", py + ["edit", name])["command"],
            "approve": command("Approve", py + ["approve", name])["command"],
            "schedule_off": command("Stop", py + ["schedule", name, "--off"])["command"],
            "schedule_weekly": command("Weekly", py + ["schedule", name, "--weekly", "DAY", "HH:MM"])["command"],
            "schedule_daily": command("Daily", py + ["schedule", name, "--daily", "HH:MM"])["command"]}
    info = {"editable": False, "why": "", "workflow": None, "commands": cmds, "locked": locked_parts(doc),
            "approved": {k: v for k, v in sorted(approvals.items()) if v in ("approved", "void")}}
    body = {k: v for k, v in doc.items() if k != "approvals"}
    steps = body.get("steps")
    if not isinstance(steps, list) or not all(isinstance(st, dict) for st in steps):
        info["why"] = "its steps cannot be read by the page"
    elif deeper_than(body, EDIT_DEPTH_MAX):
        info["why"] = TOO_DEEP_WHY                      # never offered with a part of it cut (gt_ui's CLEAN_DEPTH)
    elif loop_body_problem(wf, steps):
        info["why"] = loop_body_problem(wf, steps)
    elif any(st.get("kind") == "workflow" for st in all_steps(steps)):      # a loop's body and redesign body included
        # slice 2b-1: a chain (it calls other workflows) is shown read-only; the chain editor is a later slice
        info["why"] = ("it calls other workflows (each call is a tile, a workflow step): it is a chain. The page shows "
                       "its steps, copied in from those workflows, and does not edit it; a chain runs frozen copies of "
                       "those workflows, pinned at your terminal, so it is edited there")
    elif any(st.get("kind") not in wf.STEP_KINDS for st in steps):
        info["why"] = "it has a step of a kind the format does not know, so it is edited only at your terminal"
    elif not scrub.clean(body):
        info["why"] = "some of its text looks like a credential, so it is edited only at your terminal"
    elif len(json.dumps(body, ensure_ascii=False)) > EDIT_MAX:
        info["why"] = "it is too big to edit in the page"
    else:
        info.update(editable=True, workflow=body)
    return info


def edit_format(wf):
    """The closed lists the builder offers, from gt_workflow's own tables."""
    return {
        "kinds": {k: {"keys": list(v["keys"]), "need": list(v["need"]), "what": v["what"]}
                  for k, v in wf.STEP_KINDS.items()},
        "loop": {"max_passes": wf.LOOP_MAX_PASSES, "item": wf.ITEM_RE.pattern, "prefix": wf.PREFIX_RE.pattern,
                 "keys": list(wf.LOOP_KEYS)},
        "common_keys": list(wf.COMMON_STEP_KEYS),
        "run_scripts": [{"name": k, "what": v.get("what") or "", "subs": list(v.get("subs") or ())}
                        for k, v in sorted(wf.RUN_SCRIPTS.items())],
        "tiers": list(wf.TIERS), "input_keys": list(wf.INPUT_KEYS), "input_types": list(wf.INPUT_TYPES),
        "farm_classes": list(wf.FARM_CLASSES), "when_ops": list(wf.WHEN_OPS),
        "models": list(CLAUDE_MODELS), "efforts": list(wf.EFFORTS),
        "schema_types": list(wf.SCHEMA_TYPES), "max_steps": wf.MAX_STEPS,
        "step_id": wf.STEP_ID_RE.pattern, "input_name": wf.INPUT_NAME_RE.pattern,
        "run_refs": ["run.id", "run.date", "run.dir", "vault"],
        # the End tile: a top-level `outputs` object the page keeps as it is (shown read-only; not run yet)
        "outputs": {"max": wf.MAX_OUTPUTS, "value_max": wf.MAX_OUTPUT_TEXT, "name": wf.INPUT_NAME_RE.pattern},
        # 2026-11-22 tiles: the closed lists their forms offer
        "wait_max": getattr(wf, "WAIT_MAX", 3600),
        "set_ops": [{"name": k, "what": v} for k, v in getattr(wf, "SET_OPS", {}).items()],
        "set_date_formats": list(getattr(wf, "SET_DATE_FORMATS", {})),
        "folder_actions": list(getattr(wf, "FOLDER_ACTIONS", ())),
    }


# --- what the builder's palette offers beyond the format: connection names and agent names ------------------
# A connection tile needs a name the engine accepts (CONN_RE). The names come from the workflow catalog (the page
# never opens the gateway's registry files) and from the lotr steps of your workflows and the starters. The ops
# listed under a connection are those the catalog offers and those your workflows and the starters already use.
CATALOG_SLICE_MAX = 384 * 1024     # the catalog's part of the page data (D8 6.1; gt_ui caps the whole at 1 MiB)
CATALOG_SUGGEST_SHARE = 96 * 1024  # of which suggestions may take this much, so they are not crowded out by entries
PAGE_DATA_MAX = 1000 * 1024        # the whole answer stays under gt_ui's MAX_DATA (1 MiB), or the page shows nothing
MAX_HELD = 40
MAX_AFFECTED = 30
MAX_PARAMS = 40
MAX_CONNECTIONS = 40
MAX_OPS = 12
READER_AGENTS = ("gt-lotr:jira", "gt-lotr:github", "gt-lotr:m365", "gt-lotr:runner")
SERVICES = (("atlassian", "Jira"), ("jira", "Jira"), ("confluence", "Confluence"), ("github", "GitHub"),
            ("gitlab", "GitLab"), ("m365", "Microsoft 365"), ("microsoft", "Microsoft 365"),
            ("graph", "Microsoft 365"), ("outlook", "Microsoft 365"), ("slack", "Slack"), ("google", "Google"),
            ("notion", "Notion"), ("linear", "Linear"))


def service_words(cid):
    low = cid.lower()
    for prefix, words in SERVICES:
        if low.startswith(prefix):
            return words
    return re.split(r"[@:._-]", cid, 1)[0] or cid


CLAUDE_MODELS = ("sonnet", "opus", "fable", "haiku")
MAX_ENGINE_NAMES = 40


def engine_choices(wf):
    """-> {"services": [name, ...], "pools": [name, ...]} read by script from the farm service table the engine itself
    uses (`Runner.services_table`, then gt_farm_send's own parser): nothing typed, nothing asked of a model. Any
    failure gives empty lists, and the page then shows a plain text box."""
    out = {"services": [], "pools": []}
    try:
        table = wf.Runner.services_table(type("T", (), {"vault": None})())
        send = wf.find_script("gt_farm_send.py", "GT_FARM_SEND_PY", plugin="gt-farm")
        if not table or not send:
            return out
        import importlib.util
        spec = importlib.util.spec_from_file_location("gt_farm_send_for_workflow_ui", send)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        for row in mod.parse_services(table):
            e = mod.engine_from_row(row)
            for key, field in (("services", "name"), ("pools", "pool")):
                v = e.get(field)
                if isinstance(v, str) and v and v not in out[key] and len(out[key]) < MAX_ENGINE_NAMES:
                    out[key].append(v)
    except (Exception, SystemExit):                              # noqa: BLE001 -- a broken table is an empty list
        return {"services": [], "pools": roles_of_active_environment(wf)}
    for r in roles_of_active_environment(wf):                    # the active environment's roles come first
        if r not in out["pools"] and len(out["pools"]) < MAX_ENGINE_NAMES:
            out["pools"].insert(0, r)
    return out


def roles_of_active_environment(wf):
    """The role names of the active environment (planner, coder, reviewer, ...): a farm step's `pool` may name one. [] when
    there is no active environment, no gt_roles.py, or anything unreadable."""
    try:
        path = wf.find_script("gt_roles.py")
        if not path:
            return []
        import importlib.util
        spec = importlib.util.spec_from_file_location("gt_roles_for_workflow_ui", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        env, why = mod.load_env()
        roles = env.get("roles") if not why and isinstance(env, dict) else None
        return [r for r in roles if isinstance(r, str) and wf.ZONE_RE.fullmatch(r)][:MAX_ENGINE_NAMES] if isinstance(roles, dict) else []
    except (Exception, SystemExit):                              # noqa: BLE001
        return []


# --- the catalog's slice for the page (design 27 D8, W4) -------------------------------------------------------
# The catalog's names and words come from other systems, so only the keys named here go to the page, every
# identifier is checked, every other string goes through the credential check, and anything unexpected reads as
# no catalog. A suggestion's workflow goes untouched, and only when it holds nothing a page may not create.
def _catalog_module():
    """gt_workflow_catalog.py from this script's own folder only, or None."""
    name = "gt_workflow_catalog"
    path = os.path.join(HERE, name + ".py")
    mod = sys.modules.get(name)
    if mod is not None:
        return mod if os.path.dirname(os.path.abspath(getattr(mod, "__file__", "") or "")) == HERE else None
    if not os.path.isfile(path) or os.path.islink(path):
        return None
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    except Exception:                                             # noqa: BLE001
        sys.modules.pop(name, None)
        return None
    return mod


def _good(value, rx, scrub):
    return isinstance(value, str) and bool(rx.fullmatch(value)) and scrub.text(value, 200) == value


def _words_list(scrub, value, cap=30):
    return [x for x in (value if isinstance(value, list) else [])[:cap]
            if isinstance(x, str) and scrub.text(x, 200) == x]


def _output_fields(scrub, value):
    if not isinstance(value, list):
        return None
    return [{"path": f["path"], "type": scrub.text(f.get("type"), 20)} for f in value[:40]
            if isinstance(f, dict) and isinstance(f.get("path"), str) and scrub.text(f["path"], 200) == f["path"]]


def _list_of(value):
    return [x for x in value if isinstance(x, dict)] if isinstance(value, list) else []


def _entry_slice(wf, mod, scrub, e, conns):
    """-> one catalog entry as the page gets it, or None when it is not one the page can be shown."""
    kind = e.get("kind")
    if kind == "lotr":
        cid, zone, op, tier = e.get("connection"), e.get("zone"), e.get("op"), e.get("tier")
        if not (_good(cid, wf.CONN_RE, scrub) and _good(zone, mod.ZONE_RE, scrub) and (cid, zone) in conns
                and _good(op, wf.OP_RE, scrub) and isinstance(tier, str) and tier in wf.TIERS):
            return None
        params = []
        for q in _list_of(e.get("params"))[:MAX_PARAMS]:
            if not _good(q.get("name"), mod.NAME_OK, scrub):
                continue
            row = {"name": q["name"], "type": scrub.text(q.get("type"), 20), "required": q.get("required") is True,
                   "input": scrub.text(q.get("input"), 40)}
            if isinstance(q.get("enum"), list):
                row["enum"] = _words_list(scrub, q["enum"])
            params.append(row)
        summ = e.get("summary")
        mine = isinstance(summ, dict) and summ.get("untrusted") is False      # an MCP server's words are left out
        return {"kind": kind, "connection": cid, "zone": zone, "op": op, "tier": tier,
                "tier_by_args": e.get("tier_by_args") is True, "offered": e.get("offered") is True,
                "label": scrub.text(e.get("label"), 60), "summary": scrub.text(summ.get("text"), 120) if mine else "",
                "params": params, "output": _output_fields(scrub, e.get("output"))}
    if kind == "run":
        script, args = e.get("script"), e.get("args")
        if not (isinstance(script, str) and isinstance(args, list) and scrub.text(script, 200) == script
                and len(_words_list(scrub, args)) == len(args)):
            return None
        return {"kind": kind, "script": script, "args": list(args), "effect": scrub.text(e.get("effect"), 20),
                "needs_vault": e.get("needs_vault") is True, "output": _output_fields(scrub, e.get("output"))}
    if kind == "farm":
        return {"kind": kind, "class": scrub.text(e.get("class"), 40), "local": bool(mod.local_fit(e))}
    if kind in ("claude", "agent", "section", "you"):
        row = {"kind": kind, "key": scrub.text(e.get("key"), 120)}
        if kind == "claude":
            row["prompt"] = scrub.text(e.get("prompt"), 200)
        return row
    return None


def _suggestion_slice(scrub, s, zones):
    """-> one suggestion, or None unless its workflow passes everything a new workflow from the page must."""
    if not (isinstance(s, dict) and isinstance(s.get("id"), str) and isinstance(s.get("title"), str)):
        return None
    doc = s.get("workflow")
    if not (isinstance(doc, dict) and not deeper_than(doc, EDIT_DEPTH_MAX) and scrub.clean(s)):
        return None
    steps = doc.get("steps")
    if not (isinstance(steps, list) and steps and all(isinstance(x, dict) for x in steps)):
        return None
    if locked_parts(doc):                     # shell, owner_shell, approvals, a schedule, remote, a chain, unreadable
        return None
    for st in all_steps(steps):
        if "zone" in st and not (isinstance(st["zone"], str) and st["zone"] in zones):
            return None
    if len(json.dumps(doc, ensure_ascii=False)) > EDIT_MAX:
        return None
    return {"id": scrub.text(s["id"], 120), "title": scrub.text(s["title"], 120), "why": scrub.text(s.get("why"), 200),
            "pattern": scrub.text(s.get("pattern"), 20), "workflow": doc}


def catalog_for_page(wf, scrub):
    """-> the page's slice of catalog.json (at most CATALOG_SLICE_MAX bytes), or the "refresh" slice when there is
    no readable catalog (load_catalog caps its size and checks its sha) or anything in reading it fails."""
    refresh = command("Refresh what this Mac can do, in a terminal",
                      ["python3", os.path.join(HERE, "gt_workflow_catalog.py"), "refresh"])
    acts = [refresh]
    if claude_requests_on():
        acts.append(ask("Describe it to Claude", {"ask": "draft-workflow"}))
    absent = {"present": False, "words": "Refresh to see everything this Mac can do", "connections": [],
              "entries": [], "suggestions": [], "held": [], "affected": [], "actions": acts,
              "cut": {"entries": 0, "suggestions": 0}}
    mod = _catalog_module()
    if mod is None:
        return absent
    try:
        cat = mod.load_catalog(os.path.join(wf.home_dir(), "catalog", "catalog.json"))
        return absent if cat is None else _slice_of(wf, mod, scrub, cat, acts)
    except Exception:                                             # noqa: BLE001 -- the page still works without it
        return absent


def fit_catalog(cat, rest):
    """Shrink the slice until the whole answer fits: entries go first, then suggestions, then the rest of the lists.
    `rest`: the bytes the answer takes without the slice's lists."""
    def size(v):
        return len(json.dumps(v, ensure_ascii=False).encode("utf-8")) + 2

    over = rest + size(cat) - PAGE_DATA_MAX
    for key in ("entries", "suggestions", "affected", "held", "connections"):
        rows = list(cat.get(key) or [])
        dropped = 0
        while over > 0 and rows:
            over -= size(rows.pop())
            dropped += 1
        if dropped:
            cat = dict(cat, **{key: rows})
            if key in cat["cut"]:
                cat["cut"] = dict(cat["cut"], **{key: cat["cut"][key] + dropped})
    return cat


def _slice_of(wf, mod, scrub, cat, acts):
    cat = dict(cat, connections=_list_of(cat.get("connections")), entries=_list_of(cat.get("entries")))
    conns = []
    for row in _list_of(cat.get("connections")):
        if not row.get("gone") and _good(row.get("id"), wf.CONN_RE, scrub) \
                and _good(row.get("zone"), mod.ZONE_RE, scrub):
            conns.append(row)
    conns.sort(key=lambda r: r.get("offered") not in ("reads", "all"))
    conns = [{"id": r["id"], "zone": r["zone"], "service": scrub.text(r.get("service"), 60),
              "state": scrub.text(r.get("state"), 60), "listed": scrub.text(r.get("listed"), 20),
              "offered": scrub.text(r.get("offered"), 20), "flagged": bool(r.get("flagged"))}
             for r in conns[:MAX_CONNECTIONS]]
    keys = {(c["id"], c["zone"]) for c in conns}
    ids = {c["id"] for c in conns}
    out = {"present": True, "words": scrub.text(mod.status_line(cat)), "connections": conns, "entries": [],
           "suggestions": [], "held": [], "affected": [], "actions": acts, "cut": {"entries": 0, "suggestions": 0}}
    for h in _list_of(cat.get("held"))[:MAX_HELD]:
        if isinstance(h.get("connection"), str) and h["connection"] in ids:
            out["held"].append({"connection": h["connection"], "zone": scrub.text(h.get("zone"), 40),
                                "write": h["write"] if type(h.get("write")) is int else 0,
                                "consent": h["consent"] if type(h.get("consent")) is int else 0})
    try:
        out["affected"] = [{"workflow": scrub.text(w, 60), "step": scrub.text(st, 40), "why": scrub.text(why)}
                           for w, st, why in mod.affected_rows(cat)[:MAX_AFFECTED]]
    except Exception:                                             # noqa: BLE001
        pass

    def size(v):
        return len(json.dumps(v, ensure_ascii=False).encode("utf-8")) + 2

    used = size(out)
    src = cat.get("sources") if isinstance(cat.get("sources"), dict) else {}
    lotr = src.get("lotr") if isinstance(src.get("lotr"), dict) else {}
    zones = {c["zone"] for c in conns} | set(lotr.get("zones") if isinstance(lotr.get("zones"), dict) else {})
    suggestions = cat.get("suggestions") if isinstance(cat.get("suggestions"), list) else []
    taken = 0
    for s in suggestions:
        row = _suggestion_slice(scrub, s, zones) if taken < CATALOG_SUGGEST_SHARE else None
        n = size(row) if row is not None else 0
        if row is None or taken + n > CATALOG_SUGGEST_SHARE or used + n > CATALOG_SLICE_MAX - 4096:
            out["cut"]["suggestions"] += 1
            continue
        out["suggestions"].append(row)
        taken, used = taken + n, used + n

    entries = _list_of(cat.get("entries"))
    # offered actions first, then gt's own tools, then what is not offered yet
    entries.sort(key=lambda e: (1 if e.get("kind") != "lotr" else 0 if e.get("offered") is True else 2))
    for i, e in enumerate(entries):          # built (and scrubbed) one at a time: nothing unsent is read
        row = _entry_slice(wf, mod, scrub, e, keys)
        if row is None:
            continue
        n = size(row)
        if used + n > CATALOG_SLICE_MAX - 4096:
            out["cut"]["entries"] = len(entries) - i
            break
        out["entries"].append(row)
        used += n
    return out


def palette_extra(wf, docs, starters, scrub, flat_of=None, catalog=None):
    """-> {"connections": [{id, service, from, ops: [{op, tier}]}], "agents": [name, ...]}. `flat_of(doc)`: the page's
    one expansion of a document."""
    flat_of = flat_of or (lambda d: expansion(wf, d))
    conns, agents = {}, []

    def add(cid, source):
        if not (isinstance(cid, str) and wf.CONN_RE.fullmatch(cid)) or scrub.text(cid, 80) != cid:
            return None
        if cid not in conns and len(conns) < MAX_CONNECTIONS:
            conns[cid] = {"id": cid, "service": service_words(cid), "from": source, "ops": []}
        return conns.get(cid)

    catalog = catalog or {}
    for row in catalog.get("connections") or []:
        add(row["id"], "your catalog")
    for e in catalog.get("entries") or []:
        c = conns.get(e.get("connection")) if e.get("kind") == "lotr" and e.get("offered") else None
        if c is not None and len(c["ops"]) < MAX_OPS and {"op": e["op"], "tier": e["tier"]} not in c["ops"]:
            c["ops"].append({"op": e["op"], "tier": e["tier"]})
    for source, group in (("your workflows", docs), ("the starters", starters)):
        for doc in group.values():
            for st, _label in shown_steps(wf, doc, flat_of(doc)):
                if not isinstance(st, dict):
                    continue
                if st.get("kind") == "lotr":
                    c = add(st.get("connection"), source)
                    op, tier = st.get("op"), st.get("tier")
                    if c is not None and isinstance(op, str) and wf.OP_RE.fullmatch(op) and tier in wf.TIERS \
                            and scrub.text(op, 120) == op and len(c["ops"]) < MAX_OPS \
                            and {"op": op, "tier": tier} not in c["ops"]:
                        c["ops"].append({"op": op, "tier": tier})
                elif st.get("kind") == "agent":
                    a = st.get("agent")
                    if isinstance(a, str) and wf.AGENT_RE.fullmatch(a) and a not in agents:
                        agents.append(a)
    for a in READER_AGENTS:
        if a not in agents:
            agents.append(a)
    eng = engine_choices(wf)
    return {"connections": sorted(conns.values(), key=lambda c: (c["service"].lower(), c["id"])),
            "agents": agents[:20],
            "services": [x for x in eng["services"] if scrub.text(x, 60) == x],
            "pools": [x for x in eng["pools"] if scrub.text(x, 60) == x]}


# --- a new workflow from the page (0.23.0, gt_ui's `workflow-create` change) -----------------------------------
# The builder starts a new workflow on an empty canvas or on a copy of a starter. `create.rule` is the engine's
# own name rule (pattern, length, reserved words, the starters' names and yours), so the page can say at once
# what `gt_workflow.py new` would refuse; gt_ui runs `new` itself to decide. `create.templates` carries each
# starter's JSON with nothing a new workflow may not hold from the page (approvals, a schedule) and without
# its name, provenance and date (the page and the engine set those). A starter that holds a locked tile, a
# step kind the format does not know or text that looks like a credential is listed with why, and no JSON.
NAME_MIN = 2                     # gt_workflow.name_problem's own lower bound (it has no constant for it)
NEW_DROP = ("approvals", "schedule", "name", "created", "source")


def ingest_sheet(scrub):
    """The fill-in sheet for "Bring in one you already have": one file in the module, so the page and the skill agree."""
    p = os.path.join(os.path.dirname(HERE), "templates", "ingest", "bring-in-a-workflow.md")
    try:
        with open(p, encoding="utf-8") as fh:
            text = fh.read(12000)
    except OSError:
        return {"sheet": ""}
    return {"sheet": text, "path": p}


def name_rule(wf, yours, starters):
    return {"pattern": wf.NAME_RE.pattern, "min": NAME_MIN, "max": wf.MAX_USER_NAME, "reserved": sorted(wf.RESERVED),
            "starters": sorted(starters), "yours": sorted(yours)}


def create_templates(wf, starters, scrub):
    """-> [{name, title, description, steps, workflow (or None), why}] for the starters, as the builder's
    "Start from" list offers them."""
    out = []
    for name, doc in sorted(starters.items())[:MAX_WORKFLOWS]:
        body = {k: v for k, v in doc.items() if k not in NEW_DROP}
        if body.get("owner_shell") is None or body.get("owner_shell") is False:
            body.pop("owner_shell", None)
        steps = body.get("steps")
        row = {"name": name, "title": doc.get("title") or name, "description": doc.get("description") or "",
               "steps": len(steps) if isinstance(steps, list) else 0, "workflow": None, "why": ""}
        if not isinstance(steps, list) or not all(isinstance(st, dict) for st in steps):
            row["why"] = "its steps cannot be read by the page"
        elif deeper_than(body, EDIT_DEPTH_MAX):
            row["why"] = TOO_DEEP_WHY.split(", so it", 1)[0]
        elif loop_body_problem(wf, steps):
            row["why"] = loop_body_problem(wf, steps).split(", so it", 1)[0]
        elif any(st.get("kind") not in wf.STEP_KINDS for st in steps):
            row["why"] = "it has a step of a kind the format does not know"
        elif locked_parts(body):
            row["why"] = "it holds something only your terminal sets (%s)" % ", ".join(locked_parts(body))
        elif not scrub.clean(body):
            row["why"] = "some of its text looks like a credential"
        elif len(json.dumps(body, ensure_ascii=False)) > EDIT_MAX:
            row["why"] = "it is too big to build in the page"
        else:
            row["workflow"] = body
        out.append(row)
    return out


def copy_name(name):
    base = name[:35].rstrip("-")
    return base + "-copy"


# --- the sections the page copies into a loop's body (design 23, `insert --into`) -----------------------------
# The copy is the engine's own: _insert_steps runs here with the prefix and each input bound to a marker, and the
# page replaces each marker once (one pass over each string, never over what it put in), so the steps it adds are
# the steps `gt_workflow.py insert NAME SECTION --into LOOP --prefix P --set ...` writes (test_workflow_insert pins
# the two together). A section whose text holds the marker itself is not offered, so a marker is never ambiguous.
PREFIX_MARK = "@@P@@"
INPUT_MARK = "@@I:%s@@"
MARK_TEXT = "@@"
MAX_SECTIONS = 50
SECTION_NAME = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")


def section_template(wf, sec):
    """-> (steps with markers, why). `why` is "" when the page may offer the section."""
    steps = sec.get("steps")
    if MARK_TEXT in json.dumps(sec, ensure_ascii=False):
        return None, "its text holds %s, which the page uses as a marker" % MARK_TEXT
    if not (isinstance(steps, list) and steps and all(
            isinstance(st, dict) and isinstance(st.get("id"), str) and wf.STEP_ID_RE.fullmatch(st["id"]) for st in steps)):
        return None, "its steps cannot be read by the page"
    for st in steps:
        if st.get("kind") == "loop":
            return None, "it holds a loop, and a loop cannot be nested in a loop"
        if "shell" in st:
            return None, "it holds a shell step, which cannot run inside a loop"
        if st.get("kind") == "lotr" and st.get("tier") in ("write", "consent"):
            return None, "it holds a LOTR %s, which cannot run inside a loop" % st.get("tier")
        if st.get("kind") not in wf.STEP_KINDS:
            return None, "it holds a step of a kind the format does not know"
    declared = [i["name"] for i in sec.get("inputs") or [] if isinstance(i, dict) and isinstance(i.get("name"), str)]
    if not all(wf.INPUT_NAME_RE.fullmatch(n) for n in declared):
        return None, "its inputs cannot be read by the page"
    made, missing = wf._insert_steps(sec, PREFIX_MARK, {n: INPUT_MARK % n for n in declared})
    if missing:
        return None, "it uses {{inputs.%s}}, which it does not declare" % "}}, {{inputs.".join(missing)
    return made, ""


def sections_for_page(wf, scrub):
    """-> [{name, title, description, inputs, prefix, sha, kinds, steps (or None), why}]."""
    try:
        loaded = wf.load_sections()
    except Exception:                                             # noqa: BLE001
        loaded = {}
    out = []
    for name, sec in sorted(loaded.items())[:MAX_SECTIONS]:
        if not (isinstance(name, str) and SECTION_NAME.fullmatch(name)):
            continue
        prefix = name.replace("-", "_")
        ins = []
        for d in sec.get("inputs") or []:
            if isinstance(d, dict) and isinstance(d.get("name"), str):
                row = {"name": d["name"], "prompt": d.get("prompt") if isinstance(d.get("prompt"), str) else ""}
                if "default" in d:
                    row["default"] = str(d["default"])
                ins.append(row)
        row = {"name": name, "title": sec.get("title") if isinstance(sec.get("title"), str) else name,
               "description": sec.get("description") if isinstance(sec.get("description"), str) else "",
               "inputs": ins, "prefix": prefix if wf.PREFIX_RE.fullmatch(prefix) else "",
               "sha": wf.sha(wf.jdump(sec)),
               "kinds": [st.get("kind") for st in sec.get("steps") or [] if isinstance(st, dict)][:20],
               "steps": None, "why": ""}
        if not scrub.clean(sec):
            row["why"] = "some of its text looks like a credential"
        else:
            row["steps"], row["why"] = section_template(wf, sec)
        out.append(row)
    return out


def proposed_rows(wf, py, on, scrub):
    """The workflows gt_workflow_discover found in the person's notes and proposed (accept copies one into their own;
    dismiss removes it and it is not proposed again). With requests to Claude on, each action is an ask; otherwise a
    command to copy. Any failure: nothing proposed, never an error on the page."""
    try:
        import gt_workflow_discover as disc
        found = disc.proposed_list()[:20]
    except Exception:                                            # noqa: BLE001
        return []
    script = os.path.join(os.path.dirname(wf_script(wf)), "gt_workflow_discover.py")
    rows = []
    for r in found:
        name = r.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,38}", name):
            continue
        if on:
            acts = [ask("Ask Claude to add it to my workflows", {"ask": "accept-proposal", "workflow": name}),
                    ask("Not interested: ask Claude to remove it", {"ask": "dismiss-proposal", "workflow": name})]
        else:
            acts = [command("Add it to my workflows, in a terminal", ["python3", script, "accept", name]),
                    command("Not interested: remove it, in a terminal", ["python3", script, "dismiss", name])]
        rows.append({"name": scrub.text(name, 40), "title": scrub.text(r.get("title") or name, 80),
                     "description": scrub.text(r.get("description") or "", 240), "steps": int(r.get("steps") or 0),
                     "actions": acts})
    return rows


EXPLAINER_DATA = {
    "what": "A flow is a list of steps gt does for you, in order, the same way every time.",
    "example": "weekly-health",
    "chains": ("A chain is a flow where one step is another whole flow. A saved chain runs frozen copies, "
               "so changing the original never changes a chain you already trust."),
    "gates": [
        ("Look for earlier work", "Check whether this was already tried or decided before starting."),
        ("One item at a time", "Start the next item only when the last one is finished and approved."),
        ("Choose who builds it", "DART builds first. Claude takes over only after DART has failed twice."),
        ("Tests first", "The tests are written before the change and must fail without it."),
        ("Stop at the first failure", "The first failing result stops the line."),
        ("Fix that, then rerun", "Fix the whole family of that failure, then rerun from the break."),
        ("Independent review", "A different model reads the change and looks for what is wrong."),
        ("Hold for you", "Nothing is applied until you approve it."),
        ("Write it down", "What happened is recorded before the item counts as closed."),
    ],
}


MAX_CALLEE_STEPS = 40
MAX_STEP_ROWS = 2000


def callee_steps(scrub, steps, budget):
    """Step rows for a called workflow, drawn from the shared row budget."""
    rows = []
    if not isinstance(steps, list):
        return rows
    for st in steps:
        if len(rows) >= MAX_CALLEE_STEPS or not isinstance(budget, list) or budget[0] <= 0:
            break
        if not isinstance(st, dict):
            continue
        row = {"id": scrub.text(st.get("id"), 40), "kind": scrub.text(st.get("kind"), 20),
               "title": scrub.text(st["title"] if isinstance(st.get("title"), str) else "", 120)}
        if st.get("kind") == "workflow" and isinstance(st.get("workflow"), str):
            row["workflow"] = scrub.text(st["workflow"], 60)
        rows.append(row)
        budget[0] -= 1
    return rows


def available_rows(wf, docs, scrub, budget=None):
    """Return the workflows that can be used as steps in another workflow: the person's saved ones first, then the
    shipped starters (`shipped` true), within MAX_WORKFLOWS rows. A saved workflow with a starter's name appears once,
    as saved. Shadow copies are never listed."""
    if budget is None:
        budget = [MAX_STEP_ROWS]
    try:
        starters = wf.load_starters()
        shadows = wf.shadow_names()
        if not isinstance(starters, dict):
            return []
        starter_names = set(starters)
        shadow_names = set(shadows)
    except Exception:                                             # noqa: BLE001
        return []

    def field_names(doc, field):
        values = doc.get(field) or []
        if isinstance(values, dict):
            values = list(values)
        if not isinstance(values, list):
            return []
        names = []
        for value in values:
            if len(names) >= 20:
                break
            if isinstance(value, dict):
                value = value.get("name")
            if isinstance(value, str) and value:
                names.append(scrub.text(value, 40))
        return names

    offered = [(name, docs[name], False) for name in sorted(docs) if name not in shadow_names]
    offered += [(name, starters[name], True) for name in sorted(starter_names, key=str)
                if isinstance(name, str) and name not in docs and name not in shadow_names]
    rows = []
    for name, doc, shipped in offered:
        if len(rows) >= MAX_WORKFLOWS:
            break
        try:
            if not isinstance(doc, dict):
                continue
            try:
                _expanded, problem = wf.expand_checked(doc)
                blocked = scrub.text(problem, 200) if problem else ""
            except Exception:                                    # noqa: BLE001
                blocked = scrub.text("this workflow could not be checked", 200)
            doc_steps = doc.get("steps")
            if not isinstance(doc_steps, list):
                doc_steps = []
            uses = set()
            for st in doc_steps:
                if isinstance(st, dict) and st.get("kind") == "workflow" and isinstance(st.get("workflow"), str):
                    uses.add(scrub.text(st["workflow"], 60))
            params = []
            doc_inputs = doc.get("inputs")
            if isinstance(doc_inputs, list):
                for d in doc_inputs:
                    if len(params) >= MAX_PARAMS:
                        break
                    if isinstance(d, dict) and isinstance(d.get("name"), str):
                        params.append({
                            "name": scrub.text(d["name"], 40),
                            "required": bool(d.get("required", True)),
                            "has_default": d.get("default") is not None,
                            "prompt": scrub.text(d.get("prompt") or "", 200),
                        })
            rows.append({
                "name": scrub.text(name, 60),
                "summary": scrub.text(doc.get("title") or doc.get("description") or "", 120),
                "inputs": field_names(doc, "inputs"),
                "outputs": field_names(doc, "outputs"),
                "blocked": blocked,
                "title": scrub.text(doc.get("title") or "", 120),
                "description": scrub.text(doc.get("description") or "", 240),
                "uses": sorted(uses)[:20],
                "params": params,
                "steps": callee_steps(scrub, doc_steps, budget),
                "steps_total": sum(1 for s in doc_steps if isinstance(s, dict)),
                "shipped": shipped,
            })
        except Exception:                                         # noqa: BLE001
            continue
    return rows


def chain_rows(wf, docs, scrub, budget=None):
    """Pin state and called steps for each saved chain, keyed by workflow name then tile id."""
    if budget is None:
        budget = [MAX_STEP_ROWS]
    result = {}
    for name in sorted(docs):
        try:
            doc = docs[name]
            if not isinstance(doc, dict) or not isinstance(doc.get("steps"), list):
                continue
            if not any(isinstance(st, dict) and st.get("kind") == "workflow" for st in doc["steps"]):
                continue
            if scrub.text(name, 128) != name:
                continue
            try:
                rows = wf.pinned_copies(doc)
            except Exception:                                     # noqa: BLE001
                rows = []
            if not isinstance(rows, list):
                rows = []
            by = {r["tile"]: r for r in rows if isinstance(r, dict)}
            chain = {}
            for st in doc["steps"]:
                if not isinstance(st, dict) or st.get("kind") != "workflow":
                    continue
                sid = st.get("id")
                if not isinstance(sid, str) or scrub.text(sid, 40) != sid:
                    continue
                if not isinstance(st.get("workflow"), str):
                    continue
                shadow = st.get("shadow")
                pinned = isinstance(shadow, str) and wf.SHADOW_MARK in shadow and isinstance(st.get("pin"), str)
                called = shadow if pinned else st["workflow"]
                original = shadow.split(wf.SHADOW_MARK, 1)[0] if pinned else st["workflow"]
                r = by.get(sid) if pinned else None
                verified = r is not None and r.get("shadow") == shadow
                steps = []
                if verified:
                    try:
                        copy, e = wf.load_shadow(shadow)
                        if e is None and isinstance(copy, dict):
                            steps = callee_steps(scrub, copy.get("steps"), budget)
                    except Exception:                             # noqa: BLE001
                        steps = []
                chain[sid] = {
                    "workflow": scrub.text(called, 128),
                    "original": scrub.text(original, 60),
                    "pinned": pinned,
                    "verified": verified,
                    "newer": verified and r.get("newer") is True,
                    "gone": verified and r.get("original_gone") is True,
                    "steps": steps,
                }
            if chain:
                result[name] = chain
        except Exception:                                         # noqa: BLE001
            continue
    return result


def build(wf):
    scrub = Scrub(wf)
    on = claude_requests_on()
    py = ["python3", wf_script(wf)]
    runs = run_lines(wf)
    newest = {}
    for d in runs.values():
        cur = newest.get(d["name"])
        if cur is None or (d.get("started") or d["run"]) >= (cur.get("started") or cur["run"]):
            newest[d["name"]] = d

    workflows, docs, edits = [], {}, {}
    flats = {}

    def flat_of(d):
        """Slice 2a: each document is expanded once per page build; every reader below takes that expansion."""
        if id(d) not in flats:
            flats[id(d)] = (d, expansion(wf, d))          # the document is kept so its id is not reused
        return flats[id(d)][1]

    for name in wf.user_names()[:MAX_WORKFLOWS]:
        doc, e = wf.load_user(name)
        if not isinstance(doc, dict):
            workflows.append({"name": scrub.text(name, 60), "title": "", "description": "", "steps": [],
                              "schedule": None, "last_run": None, "can_run_alone": False, "why_not_alone": [],
                              "problems": ["this workflow's file could not be read (%s)" % (e or "not an object")],
                              "actions": [command("Look at it in a terminal", py + ["show", name])],
                              "edit": {"editable": False, "workflow": None, "approved": {},
                                       "why": "its file could not be read, so it is fixed at your terminal",
                                       "commands": {"edit": command("Edit", py + ["edit", name])["command"]}}})
            continue
        docs[name] = doc
        flat = flat_of(doc)
        try:
            if flat is None:
                raise ValueError("cannot be expanded")
            approvals = wf.approval_status(doc, flat)
        except Exception:                                         # noqa: BLE001
            approvals = {}
        steps = []
        for n, (st, label) in enumerate(shown_steps(wf, doc, flat)[:wf.MAX_STEPS], 1):
            words, badges = step_words(wf, doc, st, approvals, scrub)
            steps.append({"n": n, "id": scrub.text(st.get("id"), 40), "kind": scrub.text(st.get("kind"), 20),
                          "words": words, "badges": badges + ([scrub.text(label, 60)] if label else [])})
        try:
            if flat is None:
                raise ValueError("cannot be expanded")      # fix pass: never the raw document in its place
            alone, why = (wf.can_run_alone if hasattr(wf, "can_run_alone") else wf.schedulable)(doc, flat)
            problems = wf.validate_workflow(doc, flat)
        except Exception:                                         # noqa: BLE001
            alone, why, problems = False, [], ["this page could not check it"]
        last = newest.get(name)
        last_run = None
        if last:
            last_run = {"run": scrub.text(last["run"], 40), "when": when_words(last["run"]),
                        "result": RESULT.get(last.get("status"), "unknown"), "scheduled": bool(last.get("scheduled"))}
        acts = [try_it(py, name, doc, scrub), run_command(py, name, doc)]
        if on:
            acts.append(ask("Ask Claude to run it", {"ask": "run-workflow", "workflow": name}))
        unapproved = [s["id"] for s in (flat or {}).get("steps") or [] if isinstance(s, dict)
                      and ((s.get("kind") == "lotr" and s.get("tier") == "write")
                           or (s.get("kind") == "folder" and s.get("action") in ("write", "append")))
                      and approvals.get(s.get("id")) != "approved"]
        if unapproved:
            acts.append(command("Approve its changes at your terminal", py + ["approve", name] + unapproved))
        if doc.get("schedule"):
            acts.append(command("Stop it running on a schedule", py + ["schedule", name, "--off"]))
        dup = command("Make a copy, in a terminal", py + ["copy", name, copy_name(name)])
        dup["note"] = ("The copy is called %s; change that last word to the name you want (lower-case words "
                       "joined by -). Its changes are not approved and it has no schedule until you say so."
                       % copy_name(name))
        acts.append(dup)
        if on:
            acts.append(ask("Ask Claude to make a copy", {"ask": "copy-workflow", "workflow": name}))
        gone = command("Remove it, in a terminal", py + ["remove", name, "--yes"])
        gone["note"] = ("This deletes %s for good%s. Its past runs stay. Nothing is removed until you run "
                        "it." % (name, " and stops its schedule" if doc.get("schedule") else ""))
        acts.append(gone)
        if on:
            acts.append(ask("Ask Claude to remove it", {"ask": "remove-workflow", "workflow": name}))
        edits[name] = edit_info(wf, py, name, doc, approvals, scrub)
        wrow = {
            "name": scrub.text(name, 60), "title": scrub.text(doc.get("title")),
            "description": scrub.text(doc.get("description"), 400), "steps": steps,
            "schedule": scrub.text(wf.schedule_text(doc["schedule"]), 80) if doc.get("schedule") else None,
            "last_run": last_run, "can_run_alone": bool(alone), "why_not_alone": [scrub.text(x) for x in why][:10],
            "problems": [scrub.text(x) for x in problems][:10], "actions": acts}
        # J16: a draft the wizard saved with lines it could not finish (todo_N steps) can be carried on in the wizard
        if any(isinstance(st, dict) and str(st.get("id", "")).startswith("todo_")
               for st in (doc.get("steps") if isinstance(doc.get("steps"), list) else [])):
            wrow["unfinished"] = True
        workflows.append(wrow)

    waiting, failures = [], []
    for name, d in sorted(newest.items(), key=lambda kv: kv[1].get("started") or kv[1]["run"], reverse=True):
        status = d.get("status")
        if status not in ("waiting", "needs-attention", "failed", "stopped"):
            continue
        st = run_state(wf, d["run"])
        rid = d["run"]
        if status in ("waiting", "needs-attention"):
            if len(waiting) >= MAX_WAITING or st is None or st.get("status") != "waiting":
                continue
            w = st.get("waiting") if isinstance(st.get("waiting"), dict) else {}
            sid, kind = w.get("step") or d.get("waiting_at"), w.get("kind")
            step = next((s for s, _l in shown_steps(wf, docs.get(name) or {}, flat_of(docs.get(name) or {}))
                         if s.get("id") == sid), {})
            where = "%s (%s)" % (step.get("connection"), step.get("op")) if step.get("kind") == "lotr" else ""
            why = WAIT_WHY.get(kind, "waits at a step")
            why = why % where if "%s" in why else why
            acts = []
            if kind in ("claude", "agent", "farm"):
                if on:
                    acts.append(ask("Ask Claude to pick it up", {"ask": "pick-up-run", "workflow": name, "run": rid}))
                acts.append(command("See what it needs, in a terminal", py + ["run", name, "--resume", rid]))
            else:
                acts.append(command("Answer it at your terminal (it asks you to confirm there)",
                                    py + ["run", name, "--resume", rid, "--confirm", str(sid)]))
            waiting.append({"workflow": scrub.text(name, 60), "run": scrub.text(rid, 40), "step": scrub.text(sid, 40),
                            "when": when_words(rid), "why": scrub.text(why), "scheduled": bool(d.get("scheduled")),
                            "actions": acts})
        else:
            if len(failures) >= MAX_FAILURES:
                continue
            sid, note = None, None
            for k, rec in ((st or {}).get("steps") or {}).items():
                if isinstance(rec, dict) and rec.get("status") == "failed":
                    sid, note = k, rec.get("note")
            acts = [command("See its runs in a terminal", py + ["runs", name])]
            if on:
                acts.append(ask("Ask Claude why it failed", {"ask": "explain-failure", "workflow": name, "run": rid}))
            failures.append({"workflow": scrub.text(name, 60), "run": scrub.text(rid, 40),
                             "step": scrub.text(sid, 40) if sid else None, "when": when_words(rid),
                             "reason": plain_reason(note, d.get("exit")), "scheduled": bool(d.get("scheduled")),
                             "actions": acts})

    starters = []
    try:
        loaded = wf.load_starters()
    except Exception:                                             # noqa: BLE001
        loaded = {}

    example_name = EXPLAINER_DATA["example"]
    example = {
        "name": scrub.text(example_name, 60),
        "title": scrub.text("", 400),
        "steps": [],
        "missing": True,
    }
    if example_name in loaded:
        example_doc = loaded[example_name]
        example.update({
            "title": scrub.text(example_doc["title"], 400),
            "steps": [scrub.text(step["title"], 400) for step in example_doc["steps"]],
            "missing": False,
        })

    workflow_home = os.environ.get(
        "GT_WORKFLOW_HOME",
        os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "workflow"),
    )
    raw_workflows = getattr(wf, "WORKFLOWS", None)
    if raw_workflows is None:
        raw_workflows = os.path.join(workflow_home, "workflows")
    raw_paths = []
    try:
        with os.scandir(raw_workflows) as entries:
            for entry in entries:
                if not entry.name.endswith(".json") or ".bak" in entry.name:
                    continue
                try:
                    if entry.is_file(follow_symlinks=False):
                        raw_paths.append(entry.path)
                except OSError:
                    continue
    except OSError:
        pass

    chain_any = False
    for raw_path in sorted(raw_paths):
        try:
            with open(raw_path, encoding="utf-8") as raw_file:
                raw_doc = json.load(raw_file)
        except (OSError, ValueError, TypeError, RecursionError):
            continue
        if not isinstance(raw_doc, dict) or not isinstance(raw_doc.get("steps"), list):
            continue
        if any(isinstance(step, dict) and step.get("kind") == "workflow"
               for step in raw_doc["steps"]):
            chain_any = True
            break

    explainer = {
        "what": scrub.text(EXPLAINER_DATA["what"], 400),
        "example": example,
        "chains": {
            "words": scrub.text(EXPLAINER_DATA["chains"], 400),
            "any": chain_any,
        },
        "gates": [
            {"n": n, "name": scrub.text(name, 120), "stops": scrub.text(stops, 400)}
            for n, (name, stops) in enumerate(EXPLAINER_DATA["gates"], 1)
        ],
    }

    cat = catalog_for_page(wf, scrub)
    extra = palette_extra(wf, docs, {k: v for k, v in loaded.items() if isinstance(v, dict)}, scrub, flat_of,
                          catalog=cat)
    news = create_templates(wf, {k: v for k, v in loaded.items() if isinstance(v, dict)}, scrub)
    for name, doc in sorted(loaded.items())[:MAX_WORKFLOWS]:
        steps = []
        for n, (st, label) in enumerate(shown_steps(wf, doc, flat_of(doc))[:wf.MAX_STEPS], 1):
            words, badges = step_words(wf, doc, st, {}, scrub)
            steps.append({"n": n, "id": scrub.text(st.get("id"), 40), "kind": scrub.text(st.get("kind"), 20),
                          "words": words, "badges": badges + ([scrub.text(label, 60)] if label else [])})
        acts = [command("Make it yours (copy it), in a terminal", py + ["copy", name])]
        starters.append({"name": scrub.text(name, 60), "title": scrub.text(doc.get("title")),
                         "description": scrub.text(doc.get("description"), 400), "steps": steps, "actions": acts})

    empty = not workflows
    budget = [MAX_STEP_ROWS]
    out = {
        "page": PAGE, "version": os.path.basename(os.path.dirname(HERE)),
        "generated": time.strftime("%Y-%m-%d %H:%M:%S"), "claude_requests": on,
        "requests": {"on": on, "actions": [] if on else [turn_on_requests()],
                     "words": ("Requests to Claude are on: you can ask Claude to run a workflow; it asks you "
                               "before anything runs.") if on else
                              ("Requests to Claude are off, so this page offers commands to copy. Turn them on "
                               "to hand a workflow to Claude instead.")},
        "summary": {"workflows": len(workflows), "waiting": len(waiting), "failures": len(failures)},
        "workflows": workflows, "available": available_rows(wf, docs, scrub, budget),
        "chains": chain_rows(wf, docs, scrub, budget),
        "chain_depth_max": getattr(wf, "MAX_TILE_DEPTH", 4),
        "waiting": waiting, "failures": failures, "starters": starters,
        "explainer": explainer,
        "proposed": proposed_rows(wf, py, on, scrub),
        "empty": empty, "palette": extra, "catalog": {"actions": cat["actions"]},     # the whole slice goes in below
        "create": {"words": ("New workflow opens the builder on an empty flow or a copy of a starter: name it, "
                             "build it, and Save asks you to confirm with Touch ID. You can also make a blank one "
                             "at your terminal:"),
                   "kind": "workflow-create",
                   "describe": {"on": bool(on), "prefix": "/gt-workflow:gt-workflow make a workflow that "},
                   "prefix": " ".join(_q(x) for x in py),
                   "rule": name_rule(wf, wf.user_names()[:MAX_WORKFLOWS], [k for k in loaded]),
                   "templates": [{k: v for k, v in t.items() if k != "workflow"} for t in news],
                   "actions": [dict(command("Make a new blank workflow, in a terminal",
                                            py + ["new", "my-workflow", "--blank"]),
                                    note="Change my-workflow to the name you want (lower-case words joined by -).")]},
        "empty_words": ("You have no workflows yet. Start from one of the ready-made starters below: copy it "
                        "to make it yours, then run it by name.") if empty else "",
        "notes": ["Try it (nothing runs) shows what a workflow would do, in plain words, and runs, sends and saves "
                  "nothing. A real run, an approval and a schedule happen in your terminal or through Claude's "
                  "question; the page's Run button opens a terminal for a run after Touch ID.",
                  "What a step produced is never shown here."],
    }
    out["proposable"] = proposable(out)
    out = scrub.tree(out)
    out["catalog"] = cat                    # already checked string by string; a suggestion's workflow stays exact
    out["ingest"] = ingest_sheet(scrub)     # after the scrub: it folds line breaks, and the sheet is the module's own file
    # The editable JSON goes in after the scrub, untouched (the scrub folds spaces and shortens long text, which
    # would change the workflow): edit_info gave it only when every string in it passed the credential check.
    for w in out["workflows"]:
        e = edits.get(w["name"])
        if e is not None:
            w["edit"] = dict(scrub.tree({k: v for k, v in e.items() if k != "workflow"}), workflow=e["workflow"])
    for row, t in zip(out["create"]["templates"], news):          # the same, for each starter's JSON
        row["workflow"] = t["workflow"]
    out["sections"] = []                                           # the same: steps and input defaults stay exact
    for s in sections_for_page(wf, scrub):                         # only when the section passed the check
        row = scrub.tree({k: v for k, v in s.items() if k != "steps"})
        if s["steps"] is not None:
            row.update(steps=s["steps"], inputs=s["inputs"])
        else:
            row["steps"] = None
        out["sections"].append(row)
    out["format"] = edit_format(wf)
    # last: the slice takes only the room the rest of the answer leaves
    rest = len(json.dumps(dict(out, catalog=None), ensure_ascii=False, sort_keys=True).encode("utf-8"))
    out["catalog"] = fit_catalog(cat, rest)
    return out


def proposable(tree):
    """gt_ui accepts a request from this page only if the page was shown it: every "ask" action, exactly as
    the page sends it (kind "request" and its payload)."""
    found, stack = [], [tree]
    while stack:
        v = stack.pop()
        if isinstance(v, dict):
            if v.get("route") == "ask" and isinstance(v.get("payload"), dict):
                found.append({"kind": v.get("kind") or "request", "payload": v["payload"]})
            stack.extend(v.values())
        elif isinstance(v, list):
            stack.extend(v)
    return found


# --- the overview tile (design 24): bounded, read-only, one JSON object ----------------------------------
OVERVIEW_ITEMS = 50
OVERVIEW_STATE_FILES = 50
OVERVIEW_SECONDS = 3.0
OVERVIEW_TOTAL_SECONDS = 3.5
STATE_CAP = 256 * 1024
HANDLED = ("done", "owner-decided", "stopped", "failed")


def _bounded_state(wf, rid):
    """runs/<id>/state.json as a dict, or None: O_NOFOLLOW, regular file only, at most STATE_CAP bytes."""
    if not RUN_ID.fullmatch(rid or ""):
        return None
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    spath = os.path.join(wf.runs_dir(), rid, "state.json")
    if is_link(spath):
        return None
    try:
        fd = os.open(spath, flags)
    except OSError:
        return None
    try:
        import stat
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        blob = os.read(fd, STATE_CAP)
        d = json.loads(blob.decode("utf-8", "replace"))
    except (OSError, ValueError):
        return None
    finally:
        os.close(fd)
    return d if isinstance(d, dict) else None


def _scan_workflows(wf, deadline):
    """-> (names, schedules, bad, timed_out, capped, known). `capped`: the directory held more than MAX_WORKFLOWS
    .json files, so only the first MAX_WORKFLOWS (sorted) were read; `known`: how many valid workflow names were
    listed (read or not). Own bounded listing of the user workflows directory: at most
    MAX_WORKFLOWS entries, regular .json files only, O_NOFOLLOW|O_NONBLOCK, STATE_CAP bytes each. A symlink, an
    oversize file, a FIFO or bad JSON keeps its name (the file exists) but is skipped and counted in `bad`."""
    import stat
    names, scheduled, bad = [], set(), 0
    try:
        entries = []
        with os.scandir(wf.user_dir()) as it:
            for e in it:
                if e.name.endswith(".json") and "_chainshadow-" not in e.name:      # a chain's pinned copy is not one
                    entries.append(e.name)
                    if len(entries) > MAX_WORKFLOWS:               # one past the cap proves there are more
                        break
    except OSError:
        return [], set(), 0, False, False, 0
    capped = len(entries) > MAX_WORKFLOWS
    entries = sorted(entries)
    known = sum(1 for fn in entries if wf.NAME_RE.fullmatch(fn[:-5]))
    entries = entries[:MAX_WORKFLOWS]
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    for fn in entries:
        if time.time() > deadline:
            return sorted(names), scheduled, bad, True, capped, known
        name = fn[:-5]
        if not wf.NAME_RE.fullmatch(name):
            continue
        names.append(name)
        path = os.path.join(wf.user_dir(), fn)
        try:
            if is_link(path) or not stat.S_ISREG(os.lstat(path).st_mode):
                bad += 1
                continue
            fd = os.open(path, flags)
        except OSError:
            bad += 1
            continue
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                bad += 1
                continue
            blob = os.read(fd, STATE_CAP + 1)
            if len(blob) > STATE_CAP:
                bad += 1
                continue
            doc = json.loads(blob.decode("utf-8", "replace"))
        except (OSError, ValueError):
            bad += 1
            continue
        finally:
            os.close(fd)
        if isinstance(doc, dict) and doc.get("schedule"):
            scheduled.add(name)
    return sorted(names), scheduled, bad, False, capped, known


def overview_figures(wf):
    """The Workflows tile for gt-console: {"schema", "tile", "items", "more"}. Read-only; never raises on bad data."""
    t0 = time.time()
    deadline = t0 + OVERVIEW_TOTAL_SECONDS
    scrub = Scrub(wf)

    def cap(s, n):
        s = scrub.text(s, n)
        return s if len(s) <= n else s[:n - 1] + "…"

    rows, status = read_runs_tail(wf)
    by_run = {}
    for d in rows:
        by_run[d["run"]] = d                                       # the newest line of each run, as run_lines()
    newest = {}
    for d in by_run.values():                                      # the newest line per NAME, as build() does
        cur = newest.get(d["name"])
        if cur is None or (d.get("started") or d["run"]) >= (cur.get("started") or cur["run"]):
            newest[d["name"]] = d

    handled, other = {}, {}
    for d in by_run.values():
        st = d.get("status")
        if st in HANDLED:
            handled[d["name"]] = handled.get(d["name"], 0) + 1
        else:
            if st not in ("waiting", "needs-attention"):             # a word we do not know is "other"
                other[d["name"]] = other.get(d["name"], 0) + 1
    ids = sorted(r for r in by_run if RUN_ID.fullmatch(r))
    since = "%s-%s-%s" % (ids[0][:4], ids[0][4:6], ids[0][6:8]) if ids else ""

    # waiting: the newest line says waiting AND state.json says waiting, state files capped
    cands = sorted((d for d in newest.values() if d.get("status") in ("waiting", "needs-attention")),
                   key=lambda d: d.get("started") or d["run"], reverse=True)
    waiting, read, capped, timed_out = set(), 0, False, False
    for d in cands:
        if read >= OVERVIEW_STATE_FILES or time.time() - t0 > OVERVIEW_SECONDS:
            capped = True
            break
        read += 1
        st = _bounded_state(wf, d["run"])
        if st is not None and st.get("status") == "waiting":
            waiting.add(d["name"])

    names, scheduled, bad, scan_out, scan_capped, known = _scan_workflows(wf, deadline)
    timed_out = scan_out or time.time() > deadline
    complete = not (scan_out or scan_capped)        # False: some saved workflows were not read, so no "unsaved"
    saved = set(names)
    shown_names = names[:MAX_WORKFLOWS]
    run_names = {d["name"] for d in by_run.values()}
    active = scheduled | {n for n in shown_names if n in run_names}
    n_handled = sum(handled.values())                              # every name in the window, saved or not
    failed_newest = any(newest[n].get("status") == "failed" for n in newest)

    unsaved = sorted(run_names - saved) if complete else []
    items = []
    for name in sorted(shown_names):
        last = newest.get(name)
        bits = []
        state = "ok"
        if last:
            res = RESULT.get(last.get("status"), "unknown")
            bits.append("last %s %s" % (when_words(last["run"]) or "run", res))
            if last.get("status") == "failed":
                state = "attention"
        elif status == "unreadable":
            bits.append("run log unreadable")
            state = "unknown"
        else:
            bits.append("not run yet")
            state = "information"
        if name in waiting:
            bits.append("waiting")
            state = "attention"
        if name in scheduled:
            bits.append("scheduled")
        if other.get(name):
            bits.append("%d other" % other[name])
        items.append({"name": cap(name, 80), "figure": cap("%d handled" % handled.get(name, 0), 60),
                      "state": state, "detail": cap(", ".join(bits), 140)})
    tail = None
    if unsaved:
        uw = sum(1 for n in unsaved if n in waiting)
        uf = sum(1 for n in unsaved if newest.get(n, {}).get("status") == "failed")
        tail = {"name": "(not saved any more)",
                "figure": cap("%d handled" % sum(handled.get(n, 0) for n in unsaved), 60),
                "state": "attention" if (uw or uf) else "information",
                "detail": cap("%d waiting, %d failed" % (uw, uf), 140)}
    items = items[:OVERVIEW_ITEMS - (1 if tail else 0)]
    more = (len(names) if complete else max(known, len(names))) - len(items)
    if tail:
        items.append(tail)

    wcount = "%d%s waiting" % (len(waiting), "+" if capped else "")
    if status == "unreadable":
        tile = {"state": "unknown", "figure": "log unreadable", "label": "the run log could not be read"}
    elif scan_out or (timed_out and not scan_capped):
        tile = {"state": "unknown", "figure": "partial", "label": "ran out of time reading the workflows"}
    elif not names:
        tile = {"state": "none", "figure": "no workflows",
                "label": "no workflow is saved" if status == "missing" else
                "no workflow is saved" + ((", log since " + since) if since else "")}
    else:
        bad_state = bool(waiting) or capped or failed_newest
        if scan_capped:
            label = "showing the first %d of at least %d workflows" % (len(names), known)
        else:
            label = ("recorded since " + since) if since else "no runs recorded yet"
            label += ", all names"
        if waiting or capped:
            label += "; " + wcount
        if failed_newest:
            label += "; a latest run failed"
        if bad:
            label += "; %d unreadable" % bad
        tile = {"state": "attention" if bad_state else ("information" if scan_capped else "ok"),
                "figure": "%d active · %d handled" % (len(active), n_handled), "label": label}
    for k, n in (("figure", 60), ("label", 100)):
        tile[k] = cap(tile[k], n)
    out = {"schema": 1, "tile": tile, "items": items, "more": more}
    if not scrub.clean(out):
        out = {"schema": 1, "tile": {"state": "unknown", "figure": "hidden", "label": "a value looked like a credential"},
               "items": [], "more": 0}
    return out


# ------------------------------------------------------------------------------------------------ form sources
# gt 0.23.0, design 27 D10 F2: the workflow rows of gt_form's closed source table. Read-only: the starters, your
# workflow names, and D8 W3's catalog suggestions (`gt_workflow_catalog.py suggest --json`; without the catalog,
# `unavailable`). No arguments.
SOURCE_NAMES = ("workflow.starters", "workflow.names", "workflow.suggestions")
SOURCE_ITEMS = 500
SUGGEST_TIMEOUT = 20


def _suggestions():
    script = os.path.join(HERE, "gt_workflow_catalog.py")
    if not os.path.isfile(script) or os.path.islink(script):
        return None
    import subprocess
    env = {"HOME": os.path.expanduser("~"), "PATH": os.environ.get("PATH", ""), "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        p = subprocess.run([sys.executable, "-B", script, "suggest", "--json"], stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=SUGGEST_TIMEOUT, env=env)
        d = json.loads(p.stdout) if p.returncode == 0 and len(p.stdout) <= 256 * 1024 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    s = d.get("suggestions") if isinstance(d, dict) else None
    return s if isinstance(s, list) else None


def source(name, raw_args, wf=None, suggestions=_suggestions):
    if name not in SOURCE_NAMES:
        return {"ok": False, "status": 400, "error": "that is not a workflow source"}
    try:
        args = json.loads(raw_args) if isinstance(raw_args, str) and len(raw_args) <= 4096 else None
    except ValueError:
        args = None
    if args != {}:
        return {"ok": False, "status": 400, "error": "workflow sources take no arguments"}
    items = []
    if name == "workflow.suggestions":
        sugg = suggestions()
        if sugg is None:
            return {"ok": False, "state": "unavailable",
                    "why": "the workflow catalog has no suggestions here yet; describe what you want instead"}
        for s in sugg[:SOURCE_ITEMS]:
            if isinstance(s, dict) and isinstance(s.get("id"), str):
                items.append({"value": s["id"], "label": s.get("title") or s["id"], "why": s.get("why") or "",
                              "pattern": s.get("pattern") or ""})
        return {"ok": True, "items": items}
    if wf is None:
        import gt_workflow as wf
    if name == "workflow.starters":
        for n, doc in sorted(wf.load_starters().items())[:SOURCE_ITEMS]:
            if isinstance(n, str) and wf.NAME_RE.fullmatch(n):
                items.append({"value": n, "label": doc.get("title") if isinstance(doc.get("title"), str) else n})
    else:
        for n in wf.user_names()[:SOURCE_ITEMS]:
            if isinstance(n, str) and wf.NAME_RE.fullmatch(n):
                items.append({"value": n, "label": n})
    return {"ok": True, "items": items}


def source_main(argv):
    try:
        out = source(argv[1], argv[2] if len(argv) == 3 else "{}") if len(argv) in (2, 3) else \
            {"ok": False, "status": 400, "error": "usage: gt_workflow_ui.py source NAME [ARGS_JSON]"}
    except Exception as e:                                        # noqa: BLE001 -- never a traceback
        out = {"ok": False, "state": "unavailable", "why": "the workflows could not be read (%s); try again, or run /gt:gt-doctor to check the install" % type(e).__name__}
    _emit(out)
    return 0


def main():
    t = threading.Timer(BUDGET_SECONDS, _watchdog)
    t.daemon = True
    t.start()
    try:
        import gt_workflow as wf
        data = build(wf)
    except Exception as e:                                        # noqa: BLE001 -- the page shows "unknown"
        data = {"page": PAGE, "state": "unknown", "error": "the workflows could not be read (%s); try again, or run /gt:gt-doctor to check the install" % type(e).__name__,
                "workflows": [], "waiting": [], "failures": [], "starters": [], "empty": False, "empty_words": "",
                "summary": {"workflows": 0, "waiting": 0, "failures": 0}, "claude_requests": False}
    emit(data)
    t.cancel()
    return 0


if __name__ == "__main__":
    sys.exit(source_main(sys.argv[1:]) if sys.argv[1:2] == ["source"] else main())
