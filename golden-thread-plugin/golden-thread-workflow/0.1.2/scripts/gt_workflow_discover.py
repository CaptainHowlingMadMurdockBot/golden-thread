#!/usr/bin/env python3
"""gt_workflow_discover.py: find procedures in the vault that could be workflows. Read only; no model.

  gt_workflow_discover.py scan [--vault DIR] [--min-steps N] [--json]
  gt_workflow_discover.py sweep [--vault DIR] [--max N] [--json]    draft up to N unseen finds into "proposed"
  gt_workflow_discover.py prose [--vault DIR] [--max N] [--json]    local engine drafts routines written as sentences
  gt_workflow_discover.py collect [--json]                          take in prose drafts a model finished since
  gt_workflow_discover.py proposed [--json]                         what is waiting there
  gt_workflow_discover.py accept NAME | dismiss NAME                make a proposal a workflow, or never show it again

It reads each project's runbook(s) (Projects/*/runbook.md and Projects/*/runbooks/*.md) and finds
  * numbered lists of three or more steps, and
  * shell blocks of two or more commands,
under their heading. Each step is matched to a workflow tool: a gt script on the tool list, git log/branch, a read
of a file, ssh to a host named in hosts.json. Anything else becomes a step that waits for you, holding the line as
written. `scan` prints a report (and with --json, the drafts); it saves nothing and creates no workflow.

`sweep` is the automatic version: it writes at most N (default 10) NEW valid drafts to <workflow home>/proposed/ and
records what it has shown, so the next sweep offers the next ones. A proposal is not a workflow: nothing runs, and no
approval, schedule, send or shell step is ever created. `accept` copies one into the person's workflows; `dismiss`
hides it for good. The sweep reads every note in the vault (not only runbooks), skipping Sources/, hidden folders and
node_modules. Prose it cannot map stays a step that waits for the person.

`prose` is the second pass for routines written as sentences. It picks note sections whose heading reads like a
routine (how to, steps, runbook, checklist, restart, deploy ...), at most N (default 5), and runs the "draft-from-note"
workflow on each, so a local farm engine reads it first (private notes never go to a hosted engine). When no engine can
take a section it is handed to Claude through the workflow engine's usual waiting step; `collect` then takes in the
ones a model has finished. The result is the same kind of proposal as the first pass: validated, tool steps and "you"
steps only, never on until the person says Use.
"""
import argparse
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import gt_file_read as fr  # noqa: E402
import gt_workflow as g  # noqa: E402

NUM = re.compile(r"^\s*\d+[.)]\s+(.*\S)\s*$")
FENCE = re.compile(r"^\s*```")
HEAD = re.compile(r"^#{1,4}\s+(.*\S)\s*$")
SCRIPT = re.compile(r"\b(gt_[a-z_]+\.py)\b")
PLACEHOLDER = re.compile(r"[<>$`{}|;&*]")


def vault_dir(arg):
    if arg:
        return arg
    cfg = fr._load(os.path.join(fr.HOME, ".claude", "vault-config.json")) or {}
    return cfg.get("vault_path") or cfg.get("vault") or ""


def slug(title, taken):
    s = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:34].strip("-") or "procedure"
    if len(s) < 2 or s in g.RESERVED:
        s = "do-" + s
    base, n = s, 2
    while s in taken:
        s = "%s-%d" % (base[:36], n)
        n += 1
    taken.add(s)
    return s


def step_for(sid, text, hosts):
    """One line of a procedure -> (workflow step, how it was matched)."""
    t = text.strip().strip("`").strip()
    if not PLACEHOLDER.search(t):
        try:
            w = shlex.split(t)
        except ValueError:
            w = []
        m = SCRIPT.search(t)
        if w and m and os.path.basename(w[0]) in ("python3", "python") and len(w) > 1 and os.path.basename(w[1]) == m.group(1) \
                and m.group(1) in g.RUN_SCRIPTS:
            return {"id": sid, "kind": "run", "title": "Run " + m.group(1), "script": m.group(1), "args": w[2:]}, "gt tool"
        if len(w) >= 3 and w[0] == "git" and w[1] in ("log", "branch"):
            return {"id": sid, "kind": "run", "title": "Read git " + w[1], "script": "gt_git_read.py",
                    "args": [w[1], w[2] if len(w) > 2 and not w[2].startswith("-") else "."]}, "git read"
        if len(w) == 2 and w[0] in ("cat", "less", "head", "tail") and w[1].startswith("/"):
            return {"id": sid, "kind": "run", "title": "Read " + os.path.basename(w[1]), "script": "gt_file_read.py",
                    "args": ["read", w[1]]}, "file read"
        if len(w) >= 3 and w[0] == "ssh" and w[1] in hosts:
            named = [k for k, v in (hosts[w[1]].get("reads") or {}).items() if v.strip() == " ".join(w[2:])]
            if named:
                return {"id": sid, "kind": "run", "title": "Ask %s: %s" % (w[1], named[0]), "script": "gt_host_read.py",
                        "args": ["run", w[1], named[0]]}, "host read"
    return {"id": sid, "kind": "you", "title": re.sub(r"\s+", " ", t)[:70], "message": t[:300],
            "question": "Done?", "choices": ["done", "stop"]}, "waits for you"


def procedures(text, min_steps):
    """-> [(heading, kind, [lines])] from a note."""
    out, head, num, block, in_fence = [], "", [], [], False

    def flush():
        nonlocal num
        if len(num) >= min_steps:
            out.append((head, "numbered list", num))
        num = []
    for ln in text.splitlines():
        if FENCE.match(ln):
            if in_fence and len(block) >= max(2, min_steps - 1):
                out.append((head, "shell block", block))
            in_fence, block = not in_fence, []
            continue
        if in_fence:
            c = ln.strip()
            if c and not c.startswith("#"):
                block.append(c.lstrip("$ "))
            continue
        h = HEAD.match(ln)
        if h:
            flush()
            head = h.group(1)
            continue
        m = NUM.match(ln)
        if m:
            num.append(m.group(1))
        elif ln.strip() and not ln.startswith((" ", "\t")):
            flush()
    flush()
    return out


SKIP_DIRS = {"Sources", "node_modules", "Templates", "Daily Notes"}
MAX_NOTES = 3000


def notes(vault):
    """-> note paths under the vault, runbooks first; hidden folders, Sources/ and node_modules are skipped."""
    first, rest = [], []
    for root, dirs, files in os.walk(vault):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in SKIP_DIRS)
        for f in sorted(files):
            if f.endswith(".md") and not f.startswith("."):
                p = os.path.join(root, f)
                (first if f == "runbook.md" or "runbooks" in root.split(os.sep) else rest).append(p)
        if len(first) + len(rest) > MAX_NOTES:
            break
    return (first + rest)[:MAX_NOTES]


def scan(vault, min_steps, wide=False):
    hosts = fr._load(os.path.join(fr.HOME, ".claude", "golden-thread", "workflow", "hosts.json")) or {}
    hosts = hosts.get("hosts") if isinstance(hosts.get("hosts"), dict) else {}
    taken = set(g.user_names()) | set(g.load_starters())
    found = []
    proj = os.path.join(vault, "Projects")
    groups = []
    if wide:
        groups = [(None, notes(vault))]
    else:
        for pr in sorted(os.listdir(proj)) if os.path.isdir(proj) else []:
            files = [os.path.join(proj, pr, "runbook.md")]
            rb = os.path.join(proj, pr, "runbooks")
            if os.path.isdir(rb):
                files += [os.path.join(rb, f) for f in sorted(os.listdir(rb)) if f.endswith(".md")]
            groups.append((pr, files))
    for pr, files in groups:
        for f in files:
            if pr is None:
                rel = os.path.relpath(f, vault).split(os.sep)
                pr = None
                prj = rel[1] if len(rel) > 2 and rel[0] == "Projects" else (rel[0] if len(rel) > 1 else "vault")
            else:
                prj = pr
            try:
                with open(f, encoding="utf-8") as fh:
                    text = fh.read(400000)
            except OSError:
                continue
            for head, kind, lines in procedures(text, min_steps):
                steps, how = [], []
                for i, ln in enumerate(lines[:40], 1):
                    st, hw = step_for("s%d" % i, ln, hosts)
                    steps.append(st)
                    how.append(hw)
                name = slug(head or prj, taken)
                doc = {"schema": 1, "name": name, "title": (head or name)[:80], "description": "Found in %s." % os.path.relpath(f, vault),
                       "tags": [re.sub(r"[^a-z0-9-]", "", prj.lower())[:24] or "vault"], "steps": steps, "source": "description"}
                bad = g.validate_workflow(doc) if hasattr(g, "validate_workflow") else []
                key = hashlib.sha256(("%s\n%s\n%s" % (os.path.relpath(f, vault), head, "\n".join(lines))).encode("utf-8", "replace")).hexdigest()[:16]
                found.append({"key": key, "name": name, "from": os.path.relpath(f, vault), "heading": head, "found_as": kind,
                              "steps": len(steps), "mapped": sum(1 for h in how if h != "waits for you"),
                              "how": how, "valid": not bad, "problems": bad[:3], "draft": doc})
    found.sort(key=lambda x: (-x["mapped"], -x["steps"]))
    return found


PROSE_HEAD = re.compile(r"(how to|steps?\b|procedure|runbook|checklist|process|routine|set ?up|install|deploy|restart|"
                        r"back ?up|rotate|release|onboard|troubleshoot|recover|maintenance)", re.I)
SECTION_MIN, SECTION_MAX = 200, 4000
DRAFT_WORKFLOW = os.path.join(os.path.dirname(HERE), "templates", "sweep", "draft-from-note.json")


def sections(text):
    """-> [(heading, body)] split at headings."""
    out, head, body = [], "", []
    for ln in text.splitlines():
        h = HEAD.match(ln)
        if h:
            if head or body:
                out.append((head, "\n".join(body).strip()))
            head, body = h.group(1), []
        else:
            body.append(ln)
    out.append((head, "\n".join(body).strip()))
    return out


def prose_candidates(vault, seen, limit):
    """Sections written as sentences: a routine-like heading, a body of a useful size, no numbered list the first pass took."""
    found = []
    for f in notes(vault):
        try:
            with open(f, encoding="utf-8") as fh:
                text = fh.read(400000)
        except OSError:
            continue
        rel = os.path.relpath(f, vault)
        for head, body in sections(text):
            if not head or not PROSE_HEAD.search(head) or not (SECTION_MIN <= len(body) <= SECTION_MAX):
                continue
            if len([1 for ln in body.splitlines() if NUM.match(ln)]) >= 3 or "```" in body:
                continue
            key = hashlib.sha256(("%s\n%s\n%s" % (rel, head, body)).encode("utf-8", "replace")).hexdigest()[:16]
            if key not in seen:
                found.append({"key": key, "from": rel, "heading": head, "body": body})
            if len(found) >= limit:
                return found
    return found


def run_workflow(note_text):
    """Run draft-from-note on one section. -> (status, obj_or_info): done + the reply, waiting + {run, ...}, or failed + why."""
    cmd = [sys.executable, os.path.join(HERE, "gt_workflow.py"), "run", "draft-from-note", "note=" + note_text,
           "--starter-file", DRAFT_WORKFLOW, "--json"]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
        res = json.loads(p.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        return "failed", type(e).__name__
    return read_result(res)


def read_result(res):
    status = res.get("status")
    if status == "done":
        out = fr._load(os.path.join(res.get("dir", ""), "draft.json"))
        return ("done", out) if isinstance(out, dict) else ("failed", "no result file")
    if status == "waiting":
        return "waiting", {"run": res.get("run"), "dir": res.get("dir"), "resume": (res.get("waiting") or {}).get("resume")}
    return "failed", status or "unknown"


def proposal_from_reply(reply, rel, head, hosts, taken):
    """A farm reply {title, steps[]} -> a validated draft document, or None."""
    if not isinstance(reply, dict) or not isinstance(reply.get("steps"), list):
        return None
    lines = [re.sub(r"\s+", " ", x).strip() for x in reply["steps"] if isinstance(x, str) and x.strip()][:40]
    if len(lines) < 2:
        return None
    steps = [step_for("s%d" % i, ln, hosts)[0] for i, ln in enumerate(lines, 1)]
    title = (reply.get("title") if isinstance(reply.get("title"), str) and reply["title"].strip() else head)[:80]
    name = slug(title, taken)
    doc = {"schema": 1, "name": name, "title": title, "description": "Drafted from the sentences under \"%s\" in %s by a local engine." % (head[:60], rel),
           "tags": ["drafted"], "notes": ["Written from prose, not from numbered steps. Read every step against the note before you use it."],
           "steps": steps, "source": "description"}
    return None if g.validate_workflow(doc) else doc


def _hosts():
    h = fr._load(os.path.join(fr.HOME, ".claude", "golden-thread", "workflow", "hosts.json")) or {}
    return h.get("hosts") if isinstance(h.get("hosts"), dict) else {}


def _save_proposal(doc, key):
    os.makedirs(proposed_dir(), exist_ok=True)
    path = os.path.join(proposed_dir(), doc["name"] + ".json")
    if os.path.exists(path):
        return False
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(doc, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    return True


def prose(vault, limit=5, runner=None):
    """Second pass. -> {"proposed": [...], "waiting": n, "skipped": n}. `runner(text)` is run_workflow (a test passes its own)."""
    runner = runner or run_workflow
    limit = max(1, min(int(limit), 20))
    ix = _index()
    seen = set(ix.get("seen") or [])
    waiting = ix.get("waiting") or []
    waiting_keys = {w.get("key") for w in waiting}
    taken = set(g.user_names()) | set(g.load_starters()) | {x["name"] for x in proposed_list()}
    hosts = _hosts()
    names, skipped = [], 0
    for c in prose_candidates(vault, seen | waiting_keys, limit):
        status, info = runner(c["body"])
        if status == "waiting":
            waiting.append({"key": c["key"], "from": c["from"], "heading": c["heading"], "run": info.get("run"), "dir": info.get("dir")})
            continue
        seen.add(c["key"])
        doc = proposal_from_reply(info, c["from"], c["heading"], hosts, taken) if status == "done" else None
        if doc and _save_proposal(doc, c["key"]):
            names.append(doc["name"])
        else:
            skipped += 1
    ix["seen"], ix["waiting"] = sorted(seen), waiting
    _write_index(ix)
    return {"proposed": names, "waiting": len(waiting), "skipped": skipped}


def collect():
    """Take in the waiting runs a model has since finished. -> {"proposed": [...], "still_waiting": n}"""
    ix = _index()
    seen, keep, names = set(ix.get("seen") or []), [], []
    taken = set(g.user_names()) | set(g.load_starters()) | {x["name"] for x in proposed_list()}
    hosts = _hosts()
    for w in ix.get("waiting") or []:
        reply = fr._load(os.path.join(w.get("dir") or "", "draft.json"))
        state = fr._load(os.path.join(w.get("dir") or "", "state.json")) or {}
        if state.get("status") != "done" or not isinstance(reply, dict):
            keep.append(w)
            continue
        seen.add(w.get("key"))
        doc = proposal_from_reply(reply, w.get("from", ""), w.get("heading", ""), hosts, taken)
        if doc and _save_proposal(doc, w.get("key")):
            names.append(doc["name"])
    ix["seen"], ix["waiting"] = sorted(seen), keep
    _write_index(ix)
    return {"proposed": names, "still_waiting": len(keep)}


def proposed_dir():
    return os.path.join(g.home_dir(), "proposed")


def _index():
    return fr._load(os.path.join(proposed_dir(), "index.json")) or {}


def _write_index(ix):
    os.makedirs(proposed_dir(), exist_ok=True)
    tmp = os.path.join(proposed_dir(), "index.json.tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(ix, fh, indent=1)
    os.replace(tmp, os.path.join(proposed_dir(), "index.json"))


def sweep(vault, limit=10, min_steps=3):
    """Write up to `limit` new valid drafts to proposed/. -> {"proposed": [names], "remaining": n, "found": n}"""
    limit = max(1, min(int(limit), 50))
    ix = _index()
    seen = set(ix.get("seen") or [])
    found = scan(vault, max(2, min_steps), wide=True)
    fresh = [x for x in found if x["key"] not in seen and x["valid"]]
    take = fresh[:limit]
    os.makedirs(proposed_dir(), exist_ok=True)
    names = []
    for x in take:
        d = x["draft"]
        d["source"] = "description"
        d["notes"] = ["Proposed from your notes (%s). Read every step before you use it." % x["from"]]
        path = os.path.join(proposed_dir(), x["name"] + ".json")
        if os.path.exists(path):
            continue
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(d, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        seen.add(x["key"])
        names.append(x["name"])
    ix["seen"] = sorted(seen)
    ix["last_sweep"] = {"found": len(found), "proposed": len(names)}
    _write_index(ix)
    return {"proposed": names, "remaining": max(0, len(fresh) - len(take)), "found": len(found)}


def proposed_list():
    out = []
    d = proposed_dir()
    for f in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        if f.endswith(".json") and f != "index.json":
            doc = fr._load(os.path.join(d, f)) or {}
            out.append({"name": f[:-5], "title": doc.get("title", f[:-5]), "steps": len(doc.get("steps") or []),
                        "description": doc.get("description", "")})
    return out


NAME_OK = re.compile(r"\A[a-z0-9][a-z0-9-]{1,38}\Z")


def accept(name):
    """Copy one proposal into the person's workflows (never over an existing one). -> (ok, message)"""
    if not NAME_OK.match(name or ""):
        return False, "not a proposal name"
    src = os.path.join(proposed_dir(), name + ".json")
    doc = fr._load(src)
    if not doc:
        return False, "no such proposal"
    if name in g.user_names() or name in g.load_starters():
        return False, "a workflow of that name already exists"
    bad = g.validate_workflow(doc)
    if bad:
        return False, "it no longer passes the check: %s" % bad[0]
    os.makedirs(g.user_dir(), exist_ok=True)
    dest = os.path.join(g.user_dir(), name + ".json")
    with open(dest, "x", encoding="utf-8", newline="\n") as fh:
        json.dump(doc, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    os.remove(src)
    return True, "saved as the workflow %s" % name


def dismiss(name):
    if not NAME_OK.match(name or ""):
        return False, "not a proposal name"
    src = os.path.join(proposed_dir(), name + ".json")
    if not os.path.isfile(src):
        return False, "no such proposal"
    os.remove(src)
    return True, "removed; it will not be proposed again"


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd")
    sc = sub.add_parser("scan")
    sc.add_argument("--vault")
    sc.add_argument("--min-steps", type=int, default=3)
    sc.add_argument("--json", action="store_true")
    sw = sub.add_parser("sweep")
    sw.add_argument("--vault")
    sw.add_argument("--max", type=int, default=10)
    sw.add_argument("--json", action="store_true")
    ps = sub.add_parser("prose")
    ps.add_argument("--vault")
    ps.add_argument("--max", type=int, default=5)
    ps.add_argument("--json", action="store_true")
    co = sub.add_parser("collect")
    co.add_argument("--json", action="store_true")
    pr_ = sub.add_parser("proposed")
    pr_.add_argument("--json", action="store_true")
    for verb in ("accept", "dismiss"):
        sub.add_parser(verb).add_argument("name")
    a = ap.parse_args(argv)
    if a.cmd == "proposed":
        lst = proposed_list()
        print(json.dumps({"proposed": lst}) if a.json else "\n".join(
            ["%d proposed" % len(lst)] + ["  %-34s %2d steps  %s" % (x["name"], x["steps"], x["description"]) for x in lst]))
        return 0
    if a.cmd in ("accept", "dismiss"):
        ok, msg = (accept if a.cmd == "accept" else dismiss)(a.name)
        print(msg)
        return 0 if ok else 1
    if a.cmd == "collect":
        r = collect()
        print(json.dumps(r) if a.json else "Took in %d finished draft(s); %d still waiting for a model." % (len(r["proposed"]), r["still_waiting"]))
        return 0
    if a.cmd == "prose":
        v = vault_dir(a.vault)
        if not v or not os.path.isdir(v):
            sys.stderr.write("no vault: pass --vault\n")
            return 2
        r = prose(v, a.max)
        if a.json:
            print(json.dumps(r))
        else:
            print("Read routines written as sentences: %d drafted into proposed, %d could not be turned into steps." % (len(r["proposed"]), r["skipped"]))
            for n in r["proposed"]:
                print("  " + n)
            if r["waiting"]:
                print("%d section(s) need a stronger model than your local engines. Ask Claude to finish the workflow sweep; "
                      "then run: gt_workflow_discover.py collect" % r["waiting"])
        return 0
    if a.cmd == "sweep":
        v = vault_dir(a.vault)
        if not v or not os.path.isdir(v):
            sys.stderr.write("no vault: pass --vault\n")
            return 2
        r = sweep(v, a.max)
        if a.json:
            print(json.dumps(r))
        else:
            print("Looked through the notes: %d possible routines found, %d drafted into proposed (nothing is a workflow yet)."
                  % (r["found"], len(r["proposed"])))
            for n in r["proposed"]:
                print("  " + n)
            if r["remaining"]:
                print("%d more are waiting. Run the sweep again to see the next %d." % (r["remaining"], min(10, r["remaining"])))
            more = len(prose_candidates(v, set(_index().get("seen") or []), 5))
            if more:
                print("%d section(s) read like routines written as sentences. To have a local engine draft them: "
                      "gt_workflow_discover.py prose" % more)
        return 0
    if a.cmd != "scan":
        ap.print_usage(sys.stderr)
        return 2
    v = vault_dir(a.vault)
    if not v or not os.path.isdir(v):
        sys.stderr.write("no vault: pass --vault\n")
        return 2
    found = scan(v, max(2, a.min_steps))
    if a.json:
        sys.stdout.write(json.dumps({"vault": v, "found": found}, ensure_ascii=False) + "\n")
        return 0
    print("%d possible workflows in %s (nothing saved)" % (len(found), v))
    for x in found[:60]:
        print("  %-34s %2d steps, %2d run by a tool  %s  [%s]" % (x["name"], x["steps"], x["mapped"], x["from"], "valid" if x["valid"] else "needs work"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
