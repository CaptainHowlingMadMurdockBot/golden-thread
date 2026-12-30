#!/usr/bin/env python3
"""gt_phone_pages: the phone's read-only Work and Builds digests (gt 0.23.0)."""
import json
import os
import re
import subprocess
import sys
import threading
import time

GT_COMMAND = re.compile(r"^/gt(?:-[a-z0-9]+)?:[a-z0-9][a-z0-9-]*(?:\s|$)")
WORK_CAP = 48 * 1024
BUILDS_CAP = 24 * 1024

SOURCE_NAMES = ("next", "tasks", "handoffs", "requests")


def default_scrub():
    """gt_ui_session.scrub_text from this script's folder, or None when it cannot be had."""
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        if here not in sys.path:
            sys.path.insert(0, here)
        import gt_ui_session
        found = gt_ui_session.scrub_text
        return found if callable(found) else None
    except Exception:
        return None


def encode(digest):
    return json.dumps(digest, separators=(",", ":"), ensure_ascii=False).encode("utf-8", errors="replace")


# ---- shared helpers -------------------------------------------------------------------------------------------------

def _text(scrub, value, cap):
    """Every string that leaves goes through here. Missing is ""; a scrubber that fails gives ""."""
    if isinstance(value, bool) or value is None:
        value = ""
    elif isinstance(value, (int, float)):
        value = str(value)
    elif not isinstance(value, str):
        value = ""
    try:
        out = scrub(value, cap)
    except Exception:
        return ""
    if not isinstance(out, str):
        return ""
    return out[:cap]


def _int(value, default=0):
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value == value and value not in (float("inf"), float("-inf")):
        return int(value)
    return default


def _rows(value):
    return [r for r in value if isinstance(r, dict)] if isinstance(value, (list, tuple)) else []


def _cmd(scrub, row):
    """The first GT command in the row's copy list, kept only when the scrubber leaves it untouched."""
    copy = row.get("copy")
    if not isinstance(copy, (list, tuple)):
        return ""
    for cand in copy:
        if isinstance(cand, str) and GT_COMMAND.match(cand):
            if len(cand) > 240:
                return ""
            try:
                same = scrub(cand, 240) == cand
            except Exception:
                same = False
            return cand if same else ""
    return ""


def _sources(scrub, doc, names):
    given = doc.get("sources")
    given = given if isinstance(given, dict) else {}
    out = {}
    for name in names:
        src = given.get(name)
        if isinstance(src, dict):
            out[name] = {"state": _text(scrub, src.get("state") or "unknown", 40),
                         "why": _text(scrub, src.get("why"), 240)}
        else:
            out[name] = {"state": _text(scrub, "unknown", 40),
                         "why": _text(scrub, doc.get("error") or "not read", 240)}
    return out


def _fit(digest, limit, steps):
    """Apply each step (drops one thing, False when nothing is left) in order until the digest fits."""
    for step in steps:
        while len(encode(digest)) > limit:
            if not step(digest):
                break
    return digest if len(encode(digest)) <= limit else None


# ---- the Work digest ------------------------------------------------------------------------------------------------

def _task_order(row):
    p = _int(row.get("p"), None)
    return (0 if row.get("overdue") else 1, 0 if row.get("mine") else 1, 10 ** 9 if p is None else p)


def _task(scrub, row):
    return {"project": _text(scrub, row.get("project"), 130), "p": _int(row.get("p"), None),
            "text": _text(scrub, row.get("text"), 200), "mine": bool(row.get("mine")),
            "due": _text(scrub, row.get("due"), 40), "overdue": bool(row.get("overdue")), "cmd": _cmd(scrub, row)}


def _handoff(scrub, row):
    src = row.get("items")
    src = list(src) if isinstance(src, (list, tuple)) else []
    if row.get("items_why"):
        opened = _int(row.get("cited_open"), 0)
    else:
        opened = len(src) + max(0, _int(row.get("items_more"), 0))
    items = []
    for item in src:
        if len(items) >= 5:
            break
        if isinstance(item, dict):
            items.append(_text(scrub, item.get("text"), 160))
        elif isinstance(item, str):
            items.append(_text(scrub, item, 160))
    return {"project": _text(scrub, row.get("project"), 130), "age_days": _int(row.get("age_days"), None),
            "note": _text(scrub, row.get("note"), 160), "open": opened, "items": items, "cmd": _cmd(scrub, row)}


def _request(scrub, row):
    choices = row.get("choices")
    choices = list(choices)[:8] if isinstance(choices, (list, tuple)) else []
    return {"gate": _text(scrub, row.get("gate"), 130), "message": _text(scrub, row.get("message"), 600),
            "choices": [_text(scrub, c, 40) for c in choices], "age_s": _int(row.get("age_s"), None)}


def _drop_handoff_item(digest):
    for row in reversed(digest["handoffs"]):
        if row["items"]:
            row["items"].pop()
            return True
    return False


def _drop_last(key):
    def step(digest):
        if not digest[key]:
            return False
        digest[key].pop()
        digest[key + "_missing"] += 1
        return True
    return step


def work_digest(doc, now=None, scrub=None):
    scrub = scrub or default_scrub()
    if scrub is None:
        return None
    if not isinstance(doc, dict):
        doc = {}

    nxt = doc.get("next")
    if isinstance(nxt, dict):
        nxt = {"kind": _text(scrub, nxt.get("kind"), 40), "action": _text(scrub, nxt.get("action"), 240),
               "why": _text(scrub, nxt.get("why"), 240), "cmd": _cmd(scrub, nxt)}
    else:
        nxt = None

    task_rows = sorted(_rows(doc.get("tasks")), key=_task_order)
    tasks = [_task(scrub, r) for r in task_rows[:40]]
    total = _int(doc.get("tasks_total"), None)
    if total is None or total < 0:
        total = len(task_rows)

    handoff_rows = _rows(doc.get("handoffs"))
    handoffs = [_handoff(scrub, r) for r in handoff_rows[:20]]
    request_rows = _rows(doc.get("requests"))
    requests = [_request(scrub, r) for r in request_rows[:20]]

    digest = {
        "schema": 1, "page": "work", "as_of": int(now or time.time()),
        "next": nxt,
        "tasks": tasks, "tasks_total": total, "tasks_missing": max(0, total - len(tasks)),
        "handoffs": handoffs,
        "handoffs_missing": len(handoff_rows) - len(handoffs) + max(0, _int(doc.get("handoffs_more"), 0)),
        "requests": requests,
        "requests_missing": len(request_rows) - len(requests) + max(0, _int(doc.get("requests_more"), 0)),
        "sources": _sources(scrub, doc, SOURCE_NAMES),
    }
    return _fit(digest, WORK_CAP,
                (_drop_handoff_item, _drop_last("tasks"), _drop_last("requests"), _drop_last("handoffs")))


# ---- the Builds digest ----------------------------------------------------------------------------------------------

BUILD_SOURCE_NAMES = ("agents", "runs", "jobs", "review", "active", "dart")
DART_LIVE_STATES = ("running", "queued", "waiting", "held")
ABS_PATH = re.compile(r"(?:~/|/(?:Users|home|private|tmp|var|opt)/)\S*")


def _free(scrub, value, cap):
    """_text, then every absolute file path replaced with "[path]" (after scrubbing), still within the cap."""
    return ABS_PATH.sub("[path]", _text(scrub, value, cap))[:cap]


def _dart_job(scrub, row):
    return {"item": _free(scrub, row.get("item"), 80), "state": _free(scrub, row.get("state"), 80),
            "stage": _free(scrub, row.get("stage"), 80), "rounds": _int(row.get("rounds"), None),
            "engine": _free(scrub, row.get("engine"), 80), "age_s": _int(row.get("age_s"), None),
            "elapsed_s": _int(row.get("elapsed_s"), None), "result": _free(scrub, row.get("result"), 160)}


def _agent(scrub, row):
    return {"desc": _free(scrub, row.get("desc"), 80), "type": _free(scrub, row.get("type"), 80),
            "model": _free(scrub, row.get("model"), 80), "state": _free(scrub, row.get("state"), 80),
            "ran_s": _int(row.get("ran_s"), None)}


def _waiting(scrub, row):
    return {"source": _free(scrub, row.get("source"), 20), "title": _free(scrub, row.get("title"), 80),
            "text": _free(scrub, row.get("text"), 300), "age_s": _int(row.get("age_s"), None)}


def _finished(row):
    return row["state"].strip().lower() not in DART_LIVE_STATES


ITEM_DONE_STATES = ("merged", "installed", "dropped")
ITEM_OPEN_LIMIT = 30


def _item_rank(status):
    key = status.strip().lower()
    if key == "waiting on you":
        return 0
    if key == "running":
        return 1
    return 2


def _build_items(scrub, rows):
    """{"counts", "open", "more"} from build_items rows, every row already known to be a dict."""
    counts = {}
    unfinished = []
    for row in rows:
        status = _free(scrub, row.get("status"), 40)
        counts[status] = counts.get(status, 0) + 1
        if status.strip().lower() in ITEM_DONE_STATES:
            continue
        unfinished.append({"name": _free(scrub, row.get("name"), 60), "status": status,
                           "since_s": _int(row.get("since_s"), None), "why": _free(scrub, row.get("why"), 160)})
    ordered = sorted(unfinished, key=lambda r: _item_rank(r["status"]))
    shown = ordered[:ITEM_OPEN_LIMIT]
    return {"counts": counts, "open": shown, "more": len(ordered) - len(shown)}


def _drop_item_row(digest):
    """Drops the last open build item row; the counts always stay. False when none is left."""
    items = digest.get("items")
    if not isinstance(items, dict) or not items["open"]:
        return False
    items["open"].pop()
    items["more"] += 1
    return True


def _drop_finished_dart(digest):
    """Drops the last finished DART job; False when none is left."""
    rows = digest["dart"]
    for i in range(len(rows) - 1, -1, -1):
        if _finished(rows[i]):
            del rows[i]
            digest["dart_missing"] += 1
            return True
    return False


def builds_digest(doc, now=None, scrub=None):
    scrub = scrub or default_scrub()
    if scrub is None:
        return None
    if not isinstance(doc, dict):
        doc = {}

    dart_part = doc.get("dart")
    dart_part = dart_part if isinstance(dart_part, dict) else {}
    now_part = doc.get("now")
    now_part = now_part if isinstance(now_part, dict) else {}

    dart_rows = _rows(dart_part.get("jobs"))
    dart = [_dart_job(scrub, r) for r in dart_rows[:20]]
    agent_rows = _rows(now_part.get("agents"))
    agents = [_agent(scrub, r) for r in agent_rows[:20]]
    waiting_rows = _rows(doc.get("waiting"))
    waiting = [_waiting(scrub, r) for r in waiting_rows[:20]]

    items = None
    item_reason = None
    raw_items = doc.get("build_items")
    if raw_items is None:
        item_reason = "build_items not given"
    elif not isinstance(raw_items, (list, tuple)):
        item_reason = "build_items is not a list"
    elif not all(isinstance(r, dict) for r in raw_items):
        item_reason = "build_items has a row that is not an object"
    else:
        try:
            items = _build_items(scrub, raw_items)
        except Exception:
            items = None
            item_reason = "build_items could not be read"

    given = doc.get("sources")
    given = dict(given) if isinstance(given, dict) else {}
    given["dart"] = dart_part.get("source")
    error = doc.get("error")
    error = error if isinstance(error, str) and error else None
    sources = _sources(scrub, {"sources": given, "error": error}, BUILD_SOURCE_NAMES)
    if items is None:
        sources["items"] = {"state": _text(scrub, "unknown", 40), "why": _text(scrub, item_reason, 240)}
    else:
        sources["items"] = {"state": _text(scrub, "ok", 40), "why": ""}
    for src in sources.values():
        src["why"] = ABS_PATH.sub("[path]", src["why"])[:240]

    digest = {
        "schema": 1, "page": "builds", "as_of": int(now or time.time()),
        "dart": dart, "agents": agents, "waiting": waiting,
        "dart_missing": len(dart_rows) - len(dart) + max(0, _int(dart_part.get("more"), 0)),
        "agents_missing": len(agent_rows) - len(agents),
        "waiting_missing": len(waiting_rows) - len(waiting),
        "sources": sources,
    }
    if items is not None:
        digest["items"] = items
    return _fit(digest, BUILDS_CAP,
                (_drop_item_row, _drop_finished_dart, _drop_last("dart"), _drop_last("waiting"),
                 _drop_last("agents")))


# ---- the Reader -----------------------------------------------------------------------------------------------------

READ_TIMEOUT_S = 30
READ_EVERY_S = 60
WANT_LASTS_S = 150


class Reader:
    """Runs the slow data scripts in one background thread, only while a tab is wanted, and keeps the last digests."""

    TABS = {"work": ("gt_work_data.py", work_digest), "builds": ("gt_active_data.py", builds_digest)}

    def __init__(self, home, run=None, clock=time.time, scrub=None):
        self._home = home
        self._run = run or self._run_script
        self._clock = clock
        self._scrub = scrub
        self._cond = threading.Condition(threading.Lock())
        self._wanted = {}
        self._started = {}
        self._digests = {}
        self._running = False

    def _known(self, name):
        return isinstance(name, str) and name in self.TABS

    def _run_script(self, name, timeout):
        here = os.path.dirname(os.path.abspath(__file__))
        env = dict(os.environ)
        env["HOME"] = str(self._home)
        done = subprocess.run([sys.executable, "-B", "-E", "-s", os.path.join(here, self.TABS[name][0])],
                              env=env, cwd=here, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
        if done.returncode != 0:
            raise RuntimeError("%s exited %d" % (self.TABS[name][0], done.returncode))
        return json.loads(done.stdout)

    def _next(self, now):
        """The first tab that is wanted and due, or None. Call with the lock held."""
        for name in self.TABS:
            seen = self._wanted.get(name)
            if seen is None or now - seen > WANT_LASTS_S:
                continue
            started = self._started.get(name)
            if started is None or now - started >= READ_EVERY_S:
                return name
        return None

    def want(self, name):
        if not self._known(name):
            return False
        now = self._clock()
        with self._cond:
            self._wanted[name] = now
            if not self._running:
                first = self._next(now)
                if first is not None:
                    # The first read is chosen and marked started here, under the lock.
                    previous = self._started.get(first)
                    self._started[first] = now
                    self._running = True
                    try:
                        threading.Thread(target=self._work, args=(first,),
                                         name="gt-phone-pages-reader", daemon=True).start()
                    except Exception:
                        if previous is None:
                            self._started.pop(first, None)
                        else:
                            self._started[first] = previous
                        self._running = False
                        self._cond.notify_all()
        return True

    def get(self, name):
        if not self._known(name):
            return None
        with self._cond:
            return self._digests.get(name)

    def hide(self):
        with self._cond:
            self._wanted.clear()

    def idle(self, timeout):
        try:
            timeout = max(0.0, float(timeout))
        except (TypeError, ValueError):
            timeout = 0.0
        with self._cond:
            self._cond.wait_for(lambda: not self._running, timeout)
            return not self._running

    def _read(self, name):
        try:
            doc = self._run(name, READ_TIMEOUT_S)
            if not isinstance(doc, dict):
                return
            digest = self.TABS[name][1](doc, now=self._clock(), scrub=self._scrub)
            if digest is not None:
                with self._cond:
                    self._digests[name] = digest
        except Exception:
            pass

    def _work(self, name):
        while True:
            self._read(name)
            with self._cond:
                try:
                    now = self._clock()
                    name = self._next(now)
                except Exception:
                    name = None
                if name is None:
                    # Decided and cleared under the same lock, so a want() arriving now starts a new thread.
                    self._running = False
                    self._cond.notify_all()
                    return
                self._started[name] = now
