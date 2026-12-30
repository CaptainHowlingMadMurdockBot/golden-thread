#!/usr/bin/env python3
"""gt_work_data.py -- the Work page's data (gt-console, 0.23.0): what is waiting to be done, in one object.

Read only. It writes no file, opens no network and answers nothing. Three sources, each from the program that owns it:

  tasks     templates/tools/gt_task.py list --vault V --json -- the SHIPPED copy (with its gt_tasks.py parser),
            never a copy inside the vault, which is vault-writable code
  handoffs  gt_handoff_status.py list --vault V --json; each handoff's items are read here with that module's pure
            item_states(). NOT its `items` command: that one back-fills ids into the handoff (it writes)
  requests  gt-workflow's gt_owner_request.py list --json, only when that module is installed and enabled

The next action is derived HERE from the rows the page is sent (tasks, handoffs, owner requests), after their
filtering and any cut for size, so it can never name one the page leaves out. gt_next.py is not run: it
reads the vault by its own rules.

Each source is ok / empty / absent / off / unknown-with-the-reason: one that fails or is not there is said, never
shown as empty or zero. With ui_vault_view off, no program that reads the vault is started (next, tasks, handoffs
are "off"); owner requests are not vault notes and are still listed. Vault text is untrusted: every string goes
through the one display normaliser, a command to copy is built only from ids that match a closed pattern and is
dropped when the console's cleaner would change it, and a note under a .gt-locked folder or that a link leads out
of the vault is not shown.

Output: one JSON object (schema 1) on stdout, at most OUT_CAP bytes. The console runs this with HOME set and a
clean environment, with a 30 s limit; the programs above run side by side with CHILD_TIMEOUT each.
"""
import concurrent.futures
import datetime
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import time

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import gt_active_data as D                                   # noqa: E402 -- the bounded, non-following readers
import gt_handoff_status as H                                # noqa: E402 -- item_states(): reads text, writes nothing

SCHEMA = 1
HANDOFF_TOOL = os.path.join(HERE, "gt_handoff_status.py")
TASK_TOOL = os.path.join(os.path.dirname(HERE), "templates", "tools", "gt_task.py")
OWNER_SCRIPT = "gt_owner_request.py"

CHILD_TIMEOUT = 18                    # each source program; they run side by side, under the console's 30 s
ITEMS_DEADLINE = 23                   # no handoff file is opened after this many seconds
OUT_CAP = 900 * 1024                  # the console refuses a reply over 1 MB
NEXT_ROOM = 4 * 1024                  # kept free of OUT_CAP for the next action, chosen after the lists are cut
TASKS_MAX = 1000                      # the console passes on at most 1000 entries of a list; urgent() ones are cut last
HANDOFFS_MAX = 100
ITEMS_MAX = 40                        # per handoff
ITEMS_TOTAL = 500
REQUESTS_MAX = 50
HANDOFF_CAP = 256 * 1024              # one handoff file
STALE_AFTER = 7 * 86400               # gt_owner_request.STALE_AFTER (a test pins it)

_NAME = r"[A-Za-z0-9_][A-Za-z0-9._-]{0,63}"
SLUG_RE = re.compile(r"^%s(?:/%s)?$" % (_NAME, _NAME))
TASK_ID_RE = re.compile(r"^%s(?:/%s)?:[0-9]{1,6}:[0-9a-f]{6}$" % (_NAME, _NAME))
REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,119}$")      # gt_owner_request.REQUEST_ID_RE
DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")


def T(v, cap=240):
    return D.T(v, cap)


def copies(pairs):
    """[(command, the id or name it was built from, or None)] -> the commands the console will pass on unchanged.
    The server hides a credential-shaped line; a Copy of that placeholder is worse than none, so the entry is
    dropped (all of them when the cleaner cannot load: the server sends nothing then)."""
    try:
        import gt_ui                                        # the console's own cleaner, so the two cannot differ
        return [c for c, ident in pairs
                if gt_ui.clean_text(c) == c and (ident is None or (gt_ui.clean_text(ident) == ident == T(ident, 400)))]
    except Exception:                                       # noqa: BLE001 -- fail closed
        return []


def source(state, why=""):
    return {"state": state, "why": T(why, 240)}


def as_date(v):
    if not isinstance(v, str) or not DATE_RE.match(v):
        return None
    try:
        return datetime.date.fromisoformat(v)
    except ValueError:
        return None


def whole(v, default=None):
    return v if isinstance(v, int) and not isinstance(v, bool) else default


def child(argv, name):
    """Run one source program (this interpreter, no shell, no stdin) -> (its JSON, None) or (None, why). Its stderr
    is dropped: it can quote vault text and paths."""
    try:
        p = subprocess.run([sys.executable, "-B", "-E", "-s"] + argv, cwd=HERE, stdin=subprocess.DEVNULL,
                           capture_output=True, timeout=CHILD_TIMEOUT)
    except subprocess.TimeoutExpired:
        return None, "%s did not answer in %d s" % (name, CHILD_TIMEOUT)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, "%s could not be started (%s)" % (name, type(exc).__name__)
    if p.returncode != 0:
        return None, "%s failed (exit %s)" % (name, p.returncode)
    try:
        return json.loads(p.stdout.decode("utf-8")), None
    except (ValueError, UnicodeDecodeError, RecursionError):
        return None, "%s printed no JSON" % name


# --- the vault ------------------------------------------------------------------------------------------------------
def view_on(cfg):
    """gt_ui.vault_view_on's rule: "on", or absent from a readable, non-empty config (a test pins the two equal)."""
    if not cfg:
        return False
    v = cfg.get("ui_vault_view")
    return v == "on" if v is not None else "ui_vault_view" not in cfg


def find_vault(home):
    """-> (real vault path, None) or (None, source dict saying why the vault sources are not read)."""
    try:
        cfg, _ = D.load_json(os.path.join(home, ".claude", "vault-config.json"), D.CONFIG_MAX)
    except FileNotFoundError:
        return None, source("absent", "no vault is set (there is no vault-config.json)")
    except D.Unreadable as exc:
        return None, source("unknown", "vault-config.json: %s" % exc)
    if not view_on(cfg):
        return None, source("off", "ui_vault_view is off, so the console shows no vault text")
    v = cfg.get("vault_path")
    if not isinstance(v, str) or not v:
        return None, source("absent", "no vault is set (vault_path in vault-config.json)")
    v = os.path.expanduser(v)
    if not os.path.isabs(v) or not os.path.isdir(v):
        return None, source("unknown", "the configured vault folder is not there")
    return os.path.realpath(v), None


def inside(vault, rel):
    """True when `rel` (vault-relative) resolves to a place inside the vault (no link leads out of it)."""
    try:
        real = os.path.realpath(os.path.join(vault, *rel.split("/")))
        return os.path.commonpath([real, vault]) == vault
    except (OSError, ValueError):
        return False


def locked(vault, rel):
    """True when any folder holding `rel` (the vault's root down to the file's own folder), as written or where its
    links resolve, has gt_lock.py's .gt-locked stub."""
    def stub_above(parts):
        cur = vault
        for part in [""] + parts[:-1]:
            cur = os.path.join(cur, part) if part else cur
            if os.path.lexists(os.path.join(cur, ".gt-locked")):
                return True
        return False
    parts = rel.split("/")
    real = os.path.relpath(os.path.realpath(os.path.join(vault, *parts)), vault).split(os.sep)
    return stub_above(parts) or stub_above(real)


def hidden_project(vault, slug):
    """True when a task's project is not shown: a locked folder, or a README (or INBOX.md) that leads out."""
    if slug != "inbox" and any(part in ("", ".", "..") for part in slug.split("/")):
        return True
    rel = "INBOX.md" if slug == "inbox" else "Projects/%s/README.md" % slug
    return not inside(vault, rel) or locked(vault, rel)


def project_dirs(vault, failed):
    """-> the project and sub-project folders; a folder that cannot be listed is added to `failed`."""
    root = os.path.join(vault, "Projects")
    out = []
    try:
        names = os.listdir(root)
    except OSError:
        failed.add(root)
        return out
    for name in names:
        p = os.path.join(root, name)
        if not os.path.isdir(p):
            continue
        out.append(p)
        try:
            out += [os.path.join(p, sub) for sub in os.listdir(p) if os.path.isdir(os.path.join(p, sub))]
        except OSError:
            failed.add(p)
    return out


def check_readable(path, failed):
    """Adds `path` to `failed` when it is there and cannot be opened (a missing file is not a failure)."""
    try:
        if stat.S_ISREG(os.stat(path).st_mode):
            with open(path, "rb") as fh:
                fh.read(1)
    except (FileNotFoundError, NotADirectoryError):
        pass
    except OSError:
        failed.add(path)


def unreadable_tasks(vault):
    """-> how many task files or folders gt_task.py would pass over in silence."""
    failed = set()
    check_readable(os.path.join(vault, "INBOX.md"), failed)
    for p in project_dirs(vault, failed):
        check_readable(os.path.join(p, "README.md"), failed)
    return len(failed)


def unreadable_handoffs(vault):
    """-> how many handoff files or folders gt_handoff_status.py would pass over in silence (a folder it cannot
    list globs as empty; a file it cannot open can fall out of the list)."""
    failed = set()
    for p in project_dirs(vault, failed):
        for folder, beside in ((p, True), (os.path.join(p, "handoff"), False)):
            try:
                names = os.listdir(folder)
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError:
                failed.add(folder)
                continue
            for n in names:
                if n.endswith(".md") and (not beside or n.startswith("handoff")):
                    check_readable(os.path.join(folder, n), failed)
    return len(failed)


def lock_stubs(vault):
    """True when a folder that holds tasks or handoffs has a .gt-locked stub. gt_lock.py leaves only the stub and
    ciphertext, so a locked folder's notes are not even there to be counted as left out."""
    root = os.path.join(vault, "Projects")
    folders = [vault, root]
    for p in project_dirs(vault, set()):
        folders += [p, os.path.join(p, "handoff")]
    return any(os.path.lexists(os.path.join(f, ".gt-locked")) for f in folders)


# --- tasks ----------------------------------------------------------------------------------------------------------
def urgent(row):
    return bool(row.get("overdue")) or (isinstance(row.get("p"), int) and row["p"] <= 1)


def trim_tasks(rows, keep):
    """-> `keep` of the rows, in their order: every overdue or priority-1 row before any other."""
    if len(rows) <= keep:
        return rows
    first = sorted(range(len(rows)), key=lambda i: (not urgent(rows[i]), i))[:keep]
    return [rows[i] for i in sorted(first)]


def read_tasks(vault, today):
    out = {"source": None, "rows": [], "total": 0, "more": 0, "urgent_cut": 0}
    if not os.path.isdir(os.path.join(vault, "Projects")):
        out["source"] = source("absent", "the vault has no Projects folder")
        return out
    got, why = child([TASK_TOOL, "list", "--vault", vault, "--json"], "gt_task.py list")
    if why is None and not (isinstance(got, list) and all(isinstance(t, dict) for t in got)):
        why = "gt_task.py list printed something that is not a list of tasks"
    if why:
        out["source"] = source("unknown", why)
        return out
    skipped, seen, rows = 0, {}, []
    for t in got:
        slug = t.get("project") if isinstance(t.get("project"), str) else ""
        if slug not in seen:
            seen[slug] = hidden_project(vault, slug)
        if seen[slug]:
            skipped += 1
            continue
        due = t.get("due") if isinstance(t.get("due"), str) else ""
        d = as_date(due)
        rows.append({"project": T(slug, 130), "p": whole(t.get("p"), 3), "text": T(t.get("text"), 300),
                     "waiting": T(t.get("waiting") or "", 24), "mine": t.get("waiting") == "user",
                     "due": T(due, 20), "since": T(t.get("since") or "", 20), "overdue": d is not None and d < today,
                     "slug": slug, "tid": t.get("id") if isinstance(t.get("id"), str) else ""})
    out["total"] = len(rows)
    out["rows"] = trim_tasks(rows, TASKS_MAX)
    out["more"] = len(rows) - len(out["rows"])
    out["urgent_cut"] = sum(map(urgent, rows)) - sum(map(urgent, out["rows"]))
    out["hidden"] = skipped
    why = []
    bad = unreadable_tasks(vault)
    if bad:
        why.append("%d task file(s) or folder(s) could not be read, so this list is incomplete" % bad)
    if skipped:
        why.append("%d task(s) in locked or linked-away folders are not shown" % skipped)
    if bad and not out["rows"]:
        out["source"] = source("unknown", "; ".join(why))
    else:
        state = "ok" if out["rows"] else "empty"
        out["source"] = source(state, "; ".join(why))
        out["partial"] = bool(bad)
    return out


# --- handoffs -------------------------------------------------------------------------------------------------------
def handoff_items(vault, rel):
    """-> (open items, settled count) of one handoff, or raises D.Unreadable. Reads only."""
    if not inside(vault, rel):
        raise D.Unreadable("it leads outside the vault")
    try:
        raw = D.read_file(os.path.join(vault, *rel.split("/")), HANDOFF_CAP + 1)
    except FileNotFoundError:
        raise D.Unreadable("it is gone")
    if len(raw) > HANDOFF_CAP:
        raise D.Unreadable("over %d KB" % (HANDOFF_CAP // 1024))
    try:
        text = raw.decode("utf-8").replace("\r\n", "\n")
        rows = H.item_states(text, os.path.splitext(rel.rsplit("/", 1)[-1])[0])
    except UnicodeDecodeError:
        raise D.Unreadable("not UTF-8 text")
    except Exception as exc:                                # noqa: BLE001 -- one odd handoff never hides the rest
        raise D.Unreadable("its items could not be parsed (%s)" % type(exc).__name__)
    left = [r for r in rows if not r["settled"]]
    return left, len(rows) - len(left)


def read_handoffs(vault, started):
    out = {"source": None, "rows": [], "more": 0}
    if not os.path.isdir(os.path.join(vault, "Projects")):
        out["source"] = source("absent", "the vault has no Projects folder")
        return out
    got, why = child([HANDOFF_TOOL, "list", "--vault", vault, "--json"], "gt_handoff_status.py list")
    if why is None and not (isinstance(got, list) and all(isinstance(r, dict) for r in got)):
        why = "gt_handoff_status.py list printed something that is not a list of handoffs"
    if why:
        out["source"] = source("unknown", why)
        return out
    skipped, total = 0, 0
    for r in got:
        rel = r.get("path") if isinstance(r.get("path"), str) else ""
        slug = r.get("project") if isinstance(r.get("project"), str) else ""
        if not rel or not inside(vault, rel) or locked(vault, rel):
            skipped += 1
            continue
        if len(out["rows"]) >= HANDOFFS_MAX:
            out["more"] += 1
            continue
        row = {"path": T(rel, 300), "project": T(slug, 130), "age_days": whole(r.get("age_days")),
               "note": T(r.get("note") or "", 160), "cited_open": whole(r.get("open_items"), 0),
               "items": [], "items_more": 0, "settled": 0, "items_why": "", "slug": slug}
        if time.monotonic() - started > ITEMS_DEADLINE:
            row["items_why"] = "not read: the page's time limit was close"
        else:
            try:
                left, row["settled"] = handoff_items(vault, rel)
                room = max(0, min(ITEMS_MAX, ITEMS_TOTAL - total))
                for it in left[:room]:
                    row["items"].append({"n": whole(it.get("n"), 0), "text": T(it.get("text"), 300),
                                         "resolution": T(it.get("resolution") or "", 20)})
                row["items_more"] = max(0, len(left) - room)
                total += len(row["items"])
            except D.Unreadable as exc:
                row["items_why"] = T(str(exc), 160)
        out["rows"].append(row)
    out["hidden"] = skipped
    why = []
    bad = unreadable_handoffs(vault)
    if bad:
        why.append("%d handoff file(s) or folder(s) could not be read, so this list is incomplete" % bad)
    if skipped:
        why.append("%d handoff(s) in locked or linked-away folders are not shown" % skipped)
    if bad and not out["rows"]:
        out["source"] = source("unknown", "; ".join(why))
    else:
        out["source"] = source("ok" if out["rows"] else "empty", "; ".join(why))
        out["partial"] = bool(bad)
    return out


# --- owner requests ---------------------------------------------------------------------------------------------------
def owner_script(home):
    """-> (path of gt-workflow's gt_owner_request.py, None) or (None, source dict)."""
    plugins = os.path.join(home, ".claude", "plugins", "installed_plugins.json")
    try:
        reg, _ = D.load_json(plugins, 512 * 1024)
        sett, _ = D.load_json(os.path.join(home, ".claude", "settings.json"), 512 * 1024)
    except FileNotFoundError:
        return None, source("absent", "the gt-workflow module is not installed")
    except D.Unreadable as exc:
        return None, source("unknown", "whether gt-workflow is installed cannot be read: %s" % exc)
    key = "gt-workflow@" + D.MARKET
    ent = reg.get("plugins").get(key) if isinstance(reg.get("plugins"), dict) else None
    if not (isinstance(ent, list) and ent and isinstance(ent[0], dict)):
        return None, source("absent", "the gt-workflow module is not installed")
    if not (isinstance(sett.get("enabledPlugins"), dict) and sett["enabledPlugins"].get(key)):
        return None, source("absent", "the gt-workflow module is turned off")
    p = ent[0].get("installPath")
    if not isinstance(p, str) or not os.path.isabs(p):
        return None, source("unknown", "gt-workflow is listed with no install folder")
    path = os.path.join(p, "scripts", OWNER_SCRIPT)
    if not os.path.isfile(path):
        return None, source("absent", "the installed gt-workflow has no owner requests")
    return path, None


def record_name(request_id):
    """gt_owner_request's file name for a request."""
    return hashlib.sha256(request_id.encode("utf-8", "replace")).hexdigest()[:32] + ".json"


def passed_over(folder, names, listed, more, now):
    """-> how many records the program left out for a reason that is not "answered or stale": it skips a file it
    cannot open or parse, or does not accept, without a word. `names` were there before it ran."""
    unreadable, odd = 0, 0
    for n in names:
        if n in listed:
            continue
        try:
            rec, _ = D.load_json(os.path.join(folder, n), 256 * 1024)
        except FileNotFoundError:
            continue                                        # withdrawn meanwhile
        except D.Unreadable:
            unreadable += 1
            continue
        made = rec.get("refreshed", rec.get("created"))
        if not (isinstance(made, (int, float)) and not isinstance(made, bool) and now - made > STALE_AFTER):
            odd += 1
    return unreadable + max(0, odd - more)                  # `more`: records beyond the program's own list cap


def read_requests(home, now):
    out = {"source": None, "rows": [], "more": 0}
    script, why_not = owner_script(home)
    if script is None:
        out["source"] = why_not
        return out
    folder = os.path.join(D.gt_home(home), "owner-requests", "open")
    try:                                                    # the program reads an unlistable folder as "none"
        names = [n for n in os.listdir(folder) if n.endswith(".json")]
    except FileNotFoundError:
        names = []
    except OSError as exc:
        out["source"] = source("unknown", "the owner-requests folder cannot be listed (%s)" % type(exc).__name__)
        return out
    got, why = child([script, "list", "--json"], "gt_owner_request.py list")
    if why is None and not (isinstance(got, dict) and isinstance(got.get("requests"), list)):
        why = "gt_owner_request.py list printed something that is not a list of requests"
    if why:
        out["source"] = source("unknown", why)
        return out
    recs = [r for r in got["requests"] if isinstance(r, dict)]
    out["more"] = max(0, whole(got.get("more"), 0)) + max(0, len(recs) - REQUESTS_MAX)
    for r in recs[:REQUESTS_MAX]:
        rid = r.get("request_id") if isinstance(r.get("request_id"), str) else ""
        made = r.get("refreshed", r.get("created"))
        age = max(0, int(now - made)) if isinstance(made, (int, float)) and not isinstance(made, bool) \
            and 0 <= made <= now + 60 else None
        choices = r.get("choices") if isinstance(r.get("choices"), list) else []
        out["rows"].append({"id": T(rid, 120), "gate": T(r.get("gate"), 20), "message": T(r.get("message") or "", 2000),
                            "choices": [T(c, 40) for c in choices[:8]], "age_s": age,
                            "copy": copies([(D.cmd(["python3", script, "show", rid]), rid)])
                            if REQUEST_ID_RE.match(rid) else []})
    listed = {record_name(r["request_id"]) for r in recs if isinstance(r.get("request_id"), str)}
    bad = passed_over(folder, names, listed, max(0, whole(got.get("more"), 0)), now)
    why = "%d owner-request record(s) could not be read, so this list is incomplete" % bad if bad else ""
    out["source"] = source("unknown" if bad and not out["rows"] else "ok" if out["rows"] else "empty", why)
    out["partial"] = bool(bad)
    return out


# --- the next action ----------------------------------------------------------------------------------------------------
def choose(tasks, handoffs, requests):
    """The first of: an overdue task (highest priority, then longest overdue), an owner request (the oldest), a task
    waiting on you, a waiting handoff (the oldest), a priority 0-2 task, nothing. From the rows as sent."""
    def of_task(kind, t, why):
        cmd, ident = "/gt:gt-handle task", None
        if t["project"] == "inbox":
            cmd = "/gt:gt-review"
        elif kind == "open":
            ident = t["project"].split("/")[0]
            cmd = "/gt:gt-open %s" % ident if SLUG_RE.match(ident) else ""
        return {"kind": kind, "action": T("%s (%s)" % (t["text"], t["project"]), 300), "why": why,
                "copy": copies([(cmd, ident)]) if cmd else []}

    late = sorted((t for t in tasks if t["overdue"]), key=lambda t: (t["p"], t["due"]))
    if late:
        more = " (%d more overdue)" % (len(late) - 1) if len(late) > 1 else ""
        return of_task("overdue", late[0], "overdue since %s%s." % (late[0]["due"], more))
    if requests:
        q = requests[0]
        return {"kind": "request", "action": T("Answer the owner request %s" % q["id"], 300),
                "why": T(q["message"] or "it waits for your answer.", 300), "copy": list(q["copy"])}
    mine = sorted((t for t in tasks if t["mine"]), key=lambda t: t["p"])
    if mine:
        return of_task("waiting", mine[0], "it is waiting on you%s." % (" (%d in all)" % len(mine) if len(mine) > 1 else ""))
    if handoffs:
        return {"kind": "handoff", "action": "Work through the handoff in %s" % handoffs[0]["project"],
                "why": "a handoff is waiting.", "copy": copies([("/gt:gt-handle handoff", None)])}
    soon = sorted((t for t in tasks if t["p"] <= 2), key=lambda t: t["p"])
    if soon:
        return of_task("open", soon[0], "it is your highest-priority listed task.")
    return {"kind": "clear", "action": "Nothing listed is waiting. Start something new",
            "why": "no listed task is overdue, waiting on you or priority 2 or higher, and no handoff or owner request "
                   "is waiting.",
            "copy": copies([("/gt:gt-create project", None)])}


def next_action(doc, tasks, handoffs, requests, hidden):
    """-> (row or None, source), from the lists in `doc` (as sent). "Nothing is waiting" is not said when a source
    could not be fully read, rows were cut, or something is hidden."""
    state = tasks["source"]["state"]
    waiting = doc["requests"]
    short = [name for name, s in (("tasks", tasks), ("handoffs", handoffs), ("owner requests", requests))
             if s["source"]["state"] == "unknown" or s.get("partial")]
    failed = "%s could not be fully read" % " and ".join(short)
    if state in ("off", "absent"):                          # no vault list: an owner request is not vault text
        if waiting:
            row = choose([], [], waiting)
            row["command"] = row["copy"][0] if row["copy"] else ""
            return row, source("ok", "the tasks and handoffs are not included: " + tasks["source"]["why"])
        return None, source("unknown", failed) if short else tasks["source"]
    if state == "unknown" and not waiting:
        return None, source("unknown", "the tasks could not be read")
    row = choose(doc["tasks"], doc["handoffs"], waiting)
    if row["kind"] == "clear":
        if short:
            return None, source("unknown", failed)
        left = doc["tasks_more"] + doc["handoffs_more"]
        if left:
            return None, source("unknown", "%d task(s) or handoff(s) did not fit and are not listed" % left)
        if hidden:
            row = {"kind": "hidden", "action": "Nothing listed is waiting, but some items are hidden",
                   "why": "a locked (.gt-locked) or linked-away folder is not read, so what waits there is not known.",
                   "copy": []}
    row["command"] = row["copy"][0] if row["copy"] else ""
    return row, source("ok", failed + ", so this may not be the right next action" if short else "")


# --- the whole ----------------------------------------------------------------------------------------------------------
def guarded(fn, empty, *args):
    """One source that raises is "unknown" and the others stand."""
    try:
        return fn(*args)
    except Exception as exc:                                # noqa: BLE001 -- said, never a crash of the page
        out = dict(empty)
        out["source"] = source("unknown", "this source could not be read (%s)" % type(exc).__name__)
        return out


def build(home, now=None, today=None):
    now = time.time() if now is None else now
    today = today or datetime.date.today()
    started = time.monotonic()
    vault, why_not = find_vault(home)
    nothing = {"source": why_not, "rows": [], "total": 0, "more": 0, "urgent_cut": 0}
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        jobs = {"requests": pool.submit(guarded, read_requests, {"rows": [], "more": 0}, home, now)}
        if vault:
            jobs["tasks"] = pool.submit(guarded, read_tasks, {"rows": [], "total": 0, "more": 0, "urgent_cut": 0}, vault, today)
            jobs["handoffs"] = pool.submit(guarded, read_handoffs, {"rows": [], "more": 0}, vault, started)
        got = {k: j.result() for k, j in jobs.items()}
    for k in ("tasks", "handoffs"):
        got.setdefault(k, nothing)
    tasks, handoffs, requests = got["tasks"], got["handoffs"], got["requests"]
    for t in tasks["rows"]:                                 # the commands, for the listed rows only
        slug, tid = t.pop("slug"), t.pop("tid")
        pairs = [("/gt:gt-review", None)] if slug == "inbox" else \
            [("/gt:gt-handle task %s" % slug, slug)] if SLUG_RE.match(slug) else []
        if TASK_ID_RE.match(tid):
            pairs.append(("/gt:gt-complete task %s" % tid, tid))
        t["copy"] = copies(pairs)
    for h in handoffs["rows"]:
        slug = h.pop("slug")
        h["copy"] = copies([("/gt:gt-handle handoff %s" % slug, slug)] if SLUG_RE.match(slug)
                           else [("/gt:gt-handle handoff", None)])
    doc = {"schema": SCHEMA, "page": "work", "today": today.isoformat(),
           "sources": {"next": None, "tasks": tasks["source"], "handoffs": handoffs["source"],
                       "requests": requests["source"]},
           "next": None,
           "tasks": tasks["rows"], "tasks_total": tasks.get("total", 0), "tasks_more": tasks.get("more", 0),
           "tasks_urgent_cut": tasks.get("urgent_cut", 0),
           "handoffs": handoffs["rows"], "handoffs_more": handoffs.get("more", 0),
           "requests": requests["rows"], "requests_more": requests.get("more", 0)}
    fit(doc, OUT_CAP - NEXT_ROOM)                           # cut first: the next action is one of the rows sent
    hidden = bool(vault) and bool(tasks.get("hidden") or handoffs.get("hidden") or lock_stubs(vault))
    doc["next"], doc["sources"]["next"] = next_action(doc, tasks, handoffs, requests, hidden)
    return doc


def fit(doc, cap):
    """Cuts the lists of `doc` until its JSON is at most `cap` bytes: tasks go first (overdue and priority-1 ones
    last of all), then the last handoffs, and the counts say so. -> the bytes, or None when it cannot fit."""
    while True:
        raw = json.dumps(doc, ensure_ascii=False).encode("utf-8", "replace")
        if len(raw) <= cap:
            return raw
        for key in ("tasks", "handoffs", "requests"):
            if doc.get(key):
                cut = max(1, len(doc[key]) // 4)
                if key == "tasks":
                    before = sum(map(urgent, doc[key]))
                    doc[key] = trim_tasks(doc[key], len(doc[key]) - cut)
                    doc["tasks_urgent_cut"] = doc.get("tasks_urgent_cut", 0) + before - sum(map(urgent, doc[key]))
                else:
                    doc[key] = doc[key][:-cut]
                doc[key + "_more"] += cut
                break
        else:
            return None


def encode(doc):
    """-> UTF-8 bytes within OUT_CAP (build() has already cut the lists to fit)."""
    return fit(doc, OUT_CAP) or json.dumps({"error": "the page's data was too large"}).encode("utf-8")


def main():
    out = encode(build(os.environ.get("HOME") or os.path.expanduser("~")))
    sys.stdout.buffer.write(out + b"\n")


if __name__ == "__main__":
    main()
