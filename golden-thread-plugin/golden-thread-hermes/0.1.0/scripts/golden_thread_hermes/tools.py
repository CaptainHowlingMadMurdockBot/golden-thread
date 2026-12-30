"""The 14 tools gt-hermes offers a Hermes model, and what each one may touch.

Read-only (nothing on disk changes):
  gt_help, gt_doctor, gt_list, gt_query, gt_digest, gt_review, gt_forget
Module state only (~/.claude/golden-thread/hermes/state.json, keyed by session, never the vault):
  gt_open, gt_close
Vault writes, every one through gt's write queue and broker: requests are built and validated by
gt_write_queue and drained by gt_broker.py, which holds a write to a file another live session has
claimed, deduplicates, escalates conflicts, and refuses the files gt generates or protects:
  gt_create (task, handoff), gt_work, gt_complete, gt_validation, gt_promote (Knowledge/ only)

The drain runs with CLAUDE_CODE_SESSION_ID, CLAUDE_SESSION_ID and GT_SESSION_ID removed from its
environment: a host started from a Claude Code shell inherits them, and the broker would otherwise
treat that session's claims as this writer's own. A replace-section carries the hash of the text
this module READ, so a change made in between is escalated, never overwritten.

Every path, slug and id an argument carries goes through vaultpath first; every one-line argument
is refused if it holds a hidden character (controls, NEL, Unicode line separators, format marks).
Every piece of vault text returned to the model -- file names, snippets, the broker's reasons --
is inside envelope.wrap(). Text a Hermes model writes into the vault is labelled "recorded via
Hermes, unverified" and quoted, so it cannot open a heading or forge a task field. No tool commits,
pushes, deletes, moves, takes a consent flag, or writes outside the vault and the state file.
"""
import datetime
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from . import corelink, envelope, state, vaultpath
from .vaultpath import Refused

SEARCH_TOPS = ("Knowledge", "Projects", "global-memory")
LOCK_STUB = vaultpath.LOCK_STUB
MAX_READ = vaultpath.MAX_READ
MAX_HITS = 20
MAX_FORGET = 50
HANDOFF_STATUSES = ("open", "handled", "deferred", "superseded")
LABEL = "recorded via Hermes, unverified"
SESSION_VARS = ("CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID", "GT_SESSION_ID")
OPEN_TASK = re.compile(r"^\s*- \[ \] ")


class Ctx:
    def __init__(self, vault, session):
        self.vault = str(vault)
        self.session = session


def _today():
    return datetime.date.today().isoformat()


def _err(why):
    return {"status": "error", "detail": str(why)}


def _read(path):
    data = vaultpath.read_bytes(path)
    return data[:MAX_READ].decode("utf-8", "replace"), len(data) > MAX_READ


def _text_arg(args, key, lo=1, hi=300, one_line=True):
    v = args.get(key)
    if not isinstance(v, str):
        raise Refused("%s is required" % key)
    v = v.strip()
    if one_line and vaultpath.hidden_count(v, keep=""):
        raise Refused("%s is one line of visible text (no control, separator or format character)" % key)
    if not one_line and ("\r" in v or vaultpath.hidden_count(v, keep="\n\t")):
        raise Refused("%s holds a control, separator or format character" % key)
    if not lo <= len(v) <= hi:
        raise Refused("%s is %d to %d characters" % (key, lo, hi))
    return v


def _escape_inline(text):
    """Task text cannot forge a Dataview field, a checkbox or a link: brackets are escaped and
    `::` is broken."""
    return text.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]").replace("::", ": :")


def _quote(text):
    """Model-written body text, quoted line by line so it cannot start a heading or a task."""
    return "\n".join(("> " + ln) if ln.strip() else ">" for ln in text.split("\n"))


def _project(ctx, args):
    """-> (slug, README path) for args.project or this session's open project."""
    raw = args.get("project") or state.active_project(ctx.session)
    if not raw:
        raise Refused("no project given and none open (gt_open first)")
    slug = vaultpath.slug(raw)
    readme = vaultpath.resolve(ctx.vault, "Projects/%s/README.md" % slug)
    return slug, readme


def _md_files(vault, tops=SEARCH_TOPS):
    """(rel, path) for .md files under `tops` that vaultpath.resolve accepts: no symlinks, no
    dot-folders, no locked folders, no hard links, no hidden characters or colons in the name."""
    root = os.path.realpath(vault)
    for top in tops:
        base = os.path.join(root, top)
        if os.path.islink(base) or not os.path.isdir(base):
            continue
        for dp, dns, fns in os.walk(base, followlinks=False):
            if LOCK_STUB in fns:
                dns[:] = []
                continue
            dns[:] = sorted(d for d in dns if not d.startswith(".")
                            and not os.path.islink(os.path.join(dp, d)))
            for f in sorted(fns):
                if not f.endswith(".md") or f.startswith("."):
                    continue
                rel = os.path.relpath(os.path.join(dp, f), root).replace(os.sep, "/")
                try:
                    yield rel, vaultpath.resolve(root, rel)
                except Refused:
                    continue


def _open_tasks(readme_text):
    wq = corelink.load("gt_write_queue")
    body = wq.section_body(wq.split_lines(readme_text), "Tasks") or ""
    return [ln for ln in body.split("\n") if OPEN_TASK.match(ln)], body


def _drain(vault, ids):
    """Run gt_broker.py drain with the inherited Claude session ids removed. -> ({id: row}, note)."""
    wq = corelink.load("gt_write_queue")
    broker = Path(wq.__file__).resolve().parent / "gt_broker.py"
    env = {k: v for k, v in os.environ.items() if k not in SESSION_VARS}
    try:
        p = subprocess.run([sys.executable, str(broker), "drain", "--vault", str(vault), "--json"],
                           capture_output=True, text=True, timeout=120, env=env)
        data = json.loads(p.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        return {}, "the drain did not run (%s); the write stays queued" % exc.__class__.__name__
    return {r.get("request"): r for r in data.get("results", []) if isinstance(r, dict)}, None


def _queue(ctx, writes):
    """Build, validate and queue `writes` with gt_write_queue, then drain them with gt_broker.

    writes: [{path, op, content, section?, key?, base?}]. `base` replaces the hash build() would
    take now with the hash of the text this module read (gt_complete). All-or-nothing at submit."""
    wq = corelink.load("gt_write_queue")
    vault = Path(ctx.vault)
    built = []
    for w in writes:
        req = wq.build(vault, w["path"], w["op"], w["content"], w.get("section"), ctx.session,
                       "session", None, key=w.get("key"))
        if "base" in w:
            req["base_sha256"] = w["base"]
        why = wq.validate(req, vault)
        if why:
            return {"status": "error", "decisions": ["refused"],
                    "text": envelope.wrap([("write queue", "%s: refused: %s" % (w["path"], why))])}
        built.append(req)
    inboxed = False
    for req in built:
        inboxed = wq.in_inbox(wq.deposit(vault, req)) or inboxed
    ids = [r["id"] for r in built]
    note = None
    rows = {}
    if inboxed:
        note = wq.INBOX_NOTE
    else:
        rows, note = _drain(ctx.vault, ids)
        missing = [i for i in ids if i not in rows]
        if missing:
            rows.update(wq.logged(vault, missing))
    lines, kinds = [], []
    for req in built:
        row = rows.get(req["id"]) or {}
        d = row.get("decision") or "queued"
        kinds.append(d)
        lines.append("%s: %s%s" % (req["path"], d, (": " + str(row.get("reason"))) if row.get("reason") else ""))
    k = set(kinds)
    status = ("error" if k & {"refused", "reject"} else "held" if "held" in k
              else "escalated" if "escalate" in k else "ok" if k <= {"apply", "deduplicate"} else "queued")
    out = {"status": status, "decisions": kinds, "text": envelope.wrap([("broker decisions", "\n".join(lines))])}
    if note:
        out["note"] = note
    return out


# ------------------------------------------------------------------------- read-only ----

def gt_help(ctx, args):
    return {"status": "ok", "tools": [{"name": t.name, "does": t.description} for t in TOOLS],
            "count": len(TOOLS)}


def gt_doctor(ctx, args):
    gp = corelink.load("gt_paths")
    core = vaultpath.core_rules_dir(ctx.vault, gp)
    layout = {name: os.path.exists(os.path.join(ctx.vault, name))
              for name in ("INBOX.md", "Projects", "Knowledge", "global-memory")}
    ok = bool(core) and all(layout.values())
    return {"status": "ok" if ok else "needs_attention", "vault": ctx.vault,
            "core_rules": str(core) if core else None, "core_scripts": corelink.core_scripts(),
            "layout": layout, "active_project": state.active_project(ctx.session)}


def _children(ctx, base, parent):
    """parent/child names for child folders that hold a README.md, one level only."""
    out = []
    pdir = os.path.join(base, parent)
    if os.path.islink(pdir) or not os.path.isdir(pdir):
        return out
    for c in sorted(os.listdir(pdir)):
        if not vaultpath.SLUG.match(c):
            continue
        name = "%s/%s" % (parent, c)
        try:
            vaultpath.resolve(ctx.vault, "Projects/%s/README.md" % name)
        except Refused:
            continue
        out.append(name)
    return out


def gt_list(ctx, args):
    kind = args.get("kind", "projects")
    if kind == "projects":
        base = os.path.join(ctx.vault, "Projects")
        names = []
        if os.path.isdir(base) and not os.path.islink(base):
            for n in sorted(os.listdir(base)):
                if not vaultpath.SLUG.match(n):
                    continue
                names.extend(_children(ctx, base, n))
                try:
                    vaultpath.resolve(ctx.vault, "Projects/%s/README.md" % n)
                except Refused:
                    continue
                names.append(n)
        return {"status": "ok", "projects": sorted(names)}
    slug, readme = _project(ctx, args)
    if kind == "tasks":
        tasks, _ = _open_tasks(_read(readme)[0])
        return {"status": "ok", "project": slug, "count": len(tasks),
                "text": envelope.wrap([("Projects/%s/README.md ## Tasks" % slug,
                                        "\n".join("%d. %s" % (i, t.strip()) for i, t in enumerate(tasks, 1)))])}
    if kind == "handoffs":
        folder = os.path.join(ctx.vault, "Projects", slug, "handoff")
        rows = []
        if os.path.isdir(folder) and not os.path.islink(folder):
            for f in sorted(os.listdir(folder)):
                stem = f[:-3]
                if not f.endswith(".md") or not vaultpath.ITEM.match(stem):
                    continue
                try:
                    p = vaultpath.resolve(ctx.vault, "Projects/%s/handoff/%s" % (slug, f))
                except Refused:
                    continue
                m = re.search(r"(?m)^status:\s*([a-z]+)\s*$", _read(p)[0][:2000])
                st = m.group(1) if m and m.group(1) in HANDOFF_STATUSES else "unknown"
                rows.append({"item": stem, "status": st})
        return {"status": "ok", "project": slug, "handoffs": rows}
    return _err("kind is projects, tasks or handoffs")


def gt_query(ctx, args):
    q = _text_arg(args, "q", lo=3, hi=200)
    ql = q.casefold()
    snippets = []
    for rel, p in _md_files(ctx.vault):
        try:
            text, _ = _read(p)
        except (OSError, Refused):
            continue
        i = text.casefold().find(ql)
        if i < 0:
            continue
        snippets.append((rel, text[max(0, i - 160):i + 240]))
        if len(snippets) >= MAX_HITS:
            break
    return {"status": "ok", "count": len(snippets), "text": envelope.wrap(snippets) if snippets else ""}


def gt_digest(ctx, args):
    rel = args.get("file", "")
    p = vaultpath.resolve(ctx.vault, rel, exts=(".md", ".txt"))
    text, cut = _read(p)
    lines = text.splitlines()
    return {"status": "ok", "line_count": len(lines), "truncated": cut,
            "text": envelope.wrap([(rel, "\n".join(lines[:60]))])}


def gt_review(ctx, args):
    try:
        p = vaultpath.resolve(ctx.vault, "INBOX.md")
    except Refused:
        return {"status": "ok", "count": 0, "text": "", "note": "the vault has no usable INBOX.md"}
    items = [ln.strip() for ln in _read(p)[0].splitlines() if OPEN_TASK.match(ln)]
    return {"status": "ok", "count": len(items), "text": envelope.wrap([("INBOX.md", "\n".join(items))]),
            "note": "read only: INBOX.md was not changed. Filing each item is /gt:gt-review in Claude Code."}


def gt_forget(ctx, args):
    try:
        claim = _text_arg(args, "claim", lo=6, hi=300)
    except Refused:
        return _err("a claim to forget is one line of at least 6 visible characters naming the fact")
    if not re.search(r"\w{3}", claim):
        return _err("a claim to forget names the fact in words")
    cl = claim.casefold()
    shown = []
    for rel, p in _md_files(ctx.vault):
        if len(shown) >= MAX_FORGET:
            break
        try:
            text, _ = _read(p)
        except (OSError, Refused):
            continue
        for n, line in enumerate(text.splitlines(), 1):
            if cl in line.casefold():
                shown.append(("%s:%d" % (rel, n), line))
                if len(shown) >= MAX_FORGET:
                    break
    return {"status": "ok", "count": len(shown), "text": envelope.wrap(shown) if shown else "",
            "note": ("nothing was changed. A person picks which of these to retract and runs "
                     "/gt:gt-forget in Claude Code; this tool never edits a note.")}


# ------------------------------------------------------------------- module state ----

def gt_open(ctx, args):
    slug = vaultpath.slug(args.get("project", ""))
    readme = vaultpath.resolve(ctx.vault, "Projects/%s/README.md" % slug)
    text = _read(readme)[0]
    state.set_active_project(ctx.session, slug)
    return {"status": "ok", "project": slug,
            "text": envelope.wrap([("Projects/%s/README.md" % slug, "\n".join(text.splitlines()[:40]))])}


def gt_close(ctx, args):
    was = state.active_project(ctx.session)
    state.set_active_project(ctx.session, "")
    return {"status": "ok", "closed": was}


# --------------------------------------------------------------------- vault writes ----

def gt_create(ctx, args):
    kind = args.get("kind")
    slug, readme = _project(ctx, args)
    if kind == "task":
        text = _escape_inline(_text_arg(args, "text", lo=3, hi=300))
        p = args.get("priority", 2)
        if p not in (1, 2, 3, "1", "2", "3"):
            raise Refused("priority is 1, 2 or 3")
        rel = "Projects/%s/README.md" % slug
        vaultpath.resolve(ctx.vault, rel, write=True)
        line = "- [ ] %s [p:: %s] [waiting:: agent] [since:: %s] [by:: hermes]" % (text, p, _today())
        return _queue(ctx, [{"path": rel, "op": "append", "section": "Tasks", "content": line}])
    if kind == "handoff":
        title = _text_arg(args, "title", lo=2, hi=60)
        body = _text_arg(args, "text", lo=3, hi=20000, one_line=False)
        name = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
        item = vaultpath.item_id("%s-%s-handoff" % (_today(), name or "note"))
        rel = "Projects/%s/handoff/%s.md" % (slug, item)
        if os.path.lexists(vaultpath.resolve(ctx.vault, rel, must_exist=False, write=True)):
            raise Refused("a handoff with that name already exists")
        content = ("---\ntype: handoff\nproject: %s\nstatus: open\ncreated: %s\n---\n\n# Handoff: %s\n\n"
                   "%s: written by a Hermes session through gt-hermes on %s.\n\n%s\n"
                   % (slug, _today(), name or "note", LABEL[:1].upper() + LABEL[1:], _today(), _quote(body)))
        return _queue(ctx, [{"path": rel, "op": "create", "content": content}])
    return _err("kind is task or handoff (a project is created with /gt:gt-create in Claude Code)")


def gt_work(ctx, args):
    slug, _ = _project(ctx, args)
    summary = _text_arg(args, "summary", lo=3, hi=20000, one_line=False)
    title = args.get("title") or summary.splitlines()[0][:80]
    title = _text_arg({"title": title}, "title", lo=1, hi=120).lstrip("#").strip() or "note"
    rel = "Projects/%s/research.md" % slug
    vaultpath.resolve(ctx.vault, rel, must_exist=False, write=True)
    content = "## %s: %s: %s\n\n%s\n" % (_today(), LABEL, _escape_inline(title), _quote(summary))
    return _queue(ctx, [{"path": rel, "op": "append", "content": content}])


def gt_complete(ctx, args):
    kind = args.get("kind")
    slug, readme = _project(ctx, args)
    if kind == "task":
        n = vaultpath.task_number(args.get("item", ""))
        rel = "Projects/%s/README.md" % slug
        vaultpath.resolve(ctx.vault, rel, write=True)
        raw = vaultpath.read_bytes(readme).decode("utf-8")
        tasks, body = _open_tasks(raw)
        if n > len(tasks):
            raise Refused("there are %d open tasks; no task %d" % (len(tasks), n))
        lines, seen = body.split("\n"), 0
        for i, ln in enumerate(lines):
            if OPEN_TASK.match(ln):
                seen += 1
                if seen == n:
                    lines[i] = ln.replace("- [ ] ", "- [x] ", 1) + " [done:: %s] [by:: hermes]" % _today()
                    break
        wq = corelink.load("gt_write_queue")
        return _queue(ctx, [{"path": rel, "op": "replace-section", "section": "Tasks",
                             "content": "\n".join(lines), "base": wq.sha(body)}])
    if kind == "handoff":
        item = vaultpath.item_id(args.get("item", ""))
        rel = "Projects/%s/handoff/%s.md" % (slug, item)
        vaultpath.resolve(ctx.vault, rel, write=True)
        return _queue(ctx, [{"path": rel, "op": "set-property", "key": "status", "content": "handled"},
                            {"path": rel, "op": "set-property", "key": "handled_by", "content": "hermes"}])
    return _err("kind is task or handoff")


def gt_validation(ctx, args):
    slug, _ = _project(ctx, args)
    claim = _escape_inline(_text_arg(args, "claim", lo=3, hi=500))
    status = args.get("status")
    if status not in ("established", "refuted", "undetermined"):
        raise Refused("status is established, refuted or undetermined")
    lines = ["## %s: %s: validation: %s" % (_today(), LABEL, claim[:80]), "", "- claim: %s" % claim,
             "- status: %s" % status]
    if args.get("file"):
        f = args["file"]
        p = vaultpath.resolve(ctx.vault, f, exts=None)
        digest = hashlib.sha256(vaultpath.read_bytes(p, limit=64 * MAX_READ)).hexdigest()
        lines.append("- file: %s (sha256 %s at the time of recording)" % (f, digest))
    lines.append("- recorded by: a Hermes session through gt-hermes; not independently verified")
    rel = "Projects/%s/research.md" % slug
    vaultpath.resolve(ctx.vault, rel, must_exist=False, write=True)
    return _queue(ctx, [{"path": rel, "op": "append", "content": "\n".join(lines) + "\n"}])


def gt_promote(ctx, args):
    src_rel, dst_rel = args.get("source", ""), args.get("to", "")
    src = vaultpath.resolve(ctx.vault, src_rel)
    if not isinstance(dst_rel, str) or not vaultpath.under(dst_rel, "Knowledge"):
        raise Refused("a promotion lands in a new page under Knowledge/")
    dst = vaultpath.resolve(ctx.vault, dst_rel, must_exist=False, write=True)
    if os.path.lexists(dst):
        raise Refused("that page exists; a promotion never overwrites a page")
    text, cut = _read(src)
    if cut:
        raise Refused("the source is larger than %d bytes" % MAX_READ)
    title = os.path.splitext(os.path.basename(dst_rel))[0]
    content = "# %s\n\n> %s: promoted from [[%s]] on %s by a Hermes session through gt-hermes.\n\n%s" % (
        title, LABEL, src_rel[:-3], _today(), text)
    return _queue(ctx, [{"path": dst_rel, "op": "create", "content": content}])


# ------------------------------------------------------------------------ registry ----

class Tool:
    def __init__(self, name, description, properties, required, handler):
        self.name, self.description, self.handler = name, description, handler
        self.properties, self.required = properties, required

    @property
    def schema(self):
        return {"name": self.name, "description": self.description,
                "parameters": {"type": "object", "properties": self.properties,
                               "required": list(self.required)}}


S = {"type": "string"}
PROJECT = {"type": "string", "description": "project slug; default: the project this session opened"}

TOOLS = [
    Tool("gt_help", "List the Golden Thread tools this provider offers.", {}, [], gt_help),
    Tool("gt_doctor", "Report the vault, its Core rules and the gt install this provider uses.", {}, [],
         gt_doctor),
    Tool("gt_list", "List projects, a project's open tasks, or its handoffs.",
         {"kind": {"type": "string", "enum": ["projects", "tasks", "handoffs"]}, "project": PROJECT}, [],
         gt_list),
    Tool("gt_open", "Open a project for this session: its README becomes the session's project context.",
         {"project": S}, ["project"], gt_open),
    Tool("gt_close", "Close this session's open project (no vault write).", {}, [], gt_close),
    Tool("gt_query", "Find vault pages under Knowledge/, Projects/ and global-memory/ that mention a phrase.",
         {"q": S}, ["q"], gt_query),
    Tool("gt_digest", "Show the start of one vault file (.md or .txt) and its line count.",
         {"file": {"type": "string", "description": "path relative to the vault"}}, ["file"], gt_digest),
    Tool("gt_review", "Show the unchecked lines of INBOX.md (read only).", {}, [], gt_review),
    Tool("gt_forget", "Find every vault line stating a fact that turned out wrong, for a person to pick "
         "and retract with /gt:gt-forget. Changes nothing.", {"claim": S}, ["claim"], gt_forget),
    Tool("gt_create", "Add a task to a project's README ## Tasks, or write a handoff for the next session.",
         {"kind": {"type": "string", "enum": ["task", "handoff"]}, "text": S,
          "title": {"type": "string", "description": "handoff only: a short name"},
          "priority": {"type": "integer", "enum": [1, 2, 3]}, "project": PROJECT}, ["kind", "text"], gt_create),
    Tool("gt_work", "Append a dated finding, labelled as recorded via Hermes, to the project's research.md.",
         {"summary": S, "title": S, "project": PROJECT}, ["summary"], gt_work),
    Tool("gt_complete", "Mark an open task done (by its number in gt_list tasks) or a handoff handled.",
         {"kind": {"type": "string", "enum": ["task", "handoff"]}, "item": S, "project": PROJECT},
         ["kind", "item"], gt_complete),
    Tool("gt_validation", "Append what a validation established to the project's research.md, with the "
         "checked file's content hash.",
         {"claim": S, "status": {"type": "string", "enum": ["established", "refuted", "undetermined"]},
          "file": {"type": "string", "description": "vault-relative file the claim is about"},
          "project": PROJECT}, ["claim", "status"], gt_validation),
    Tool("gt_promote", "Copy a vault page into a NEW page under Knowledge/, labelled as recorded via Hermes; "
         "never overwrites, never removes the source.", {"source": S, "to": S}, ["source", "to"], gt_promote),
]
BY_NAME = {t.name: t for t in TOOLS}


def schemas():
    return [t.schema for t in TOOLS]


def call(ctx, name, args):
    t = BY_NAME.get(name)
    if t is None:
        return _err("unknown tool: this provider offers %s" % ", ".join(BY_NAME))
    if not isinstance(args, dict):
        return _err("arguments must be an object")
    try:
        gp = corelink.load("gt_paths")
        vaultpath.check_vault(ctx.vault, gp)
        return t.handler(ctx, args)
    except Refused as e:
        return _err(e)
    except corelink.CoreMissing as e:
        return _err(e)
