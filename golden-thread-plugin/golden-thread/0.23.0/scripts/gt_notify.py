#!/usr/bin/env python3
"""gt_notify: one entry for every notification the gt console bubbles up (gt 0.23.0, owner ruling 2026-11-21).

A tool calls `notify(type, level, message, ref)` (or the CLI below). The notification is recorded in a private
queue file (mode 600, in a mode 700 folder under ~/.claude/golden-thread/notify/). The console reads the queue
when its page polls and shows what the owner's Notifications settings let through as a dialog in the upper right
corner; it stays there until the owner dismisses it, and the dismissal is recorded with its time.

Usage:
  gt_notify.py send TYPE LEVEL MESSAGE [--ref REF] [--json]
  gt_notify.py list [--all] [--json]
  gt_notify.py dismiss ID [--json]
  gt_notify.py dismiss --all [--json]
  gt_notify.py types [--json]
  gt_notify.py desktop TYPE LEVEL

  send      record one notification. Exit 0 recorded (or folded into an identical one), 2 refused.
  list      the notifications waiting to be dismissed that the settings let bubble; --all shows every record.
  dismiss   mark one (ID) or every waiting one (--all) dismissed, with the time.
  types     every functional type and alert level, with its setting and whether it bubbles now.
  desktop   raise the desktop notification for TYPE at LEVEL (critical or action_required only). notify() starts
            this itself; the words shown are fixed (the level and the type), never a message.
  --ref     a short pointer to what the notification is about (a workflow, run or page name); letters, digits
            and  _ . , : / # @ = + -  and spaces only.
  --json    print the result as JSON.

Rules (each has a test):
  * TYPE is one of TYPES, LEVEL one of LEVELS; anything else is refused.
  * No secret in a message or ref: text the credential shapes (gt_secret_shapes) flag is refused, and so is every
    message when that scanner cannot load. The refusal names the shape, never the text.
  * One line of at most MESSAGE_MAX characters; control characters are refused.
  * De-duplication: an identical notification (same type, level, message and ref) that is still waiting is
    counted on the waiting record, not added again; one repeated within QUIET_S seconds of its dismissal is
    counted on the dismissed record and does not come back (a critical one always comes back).
  * What bubbles is the owner's choice, read through gt_settings: a level bubbles when notify_level_<level> is
    on, a type when notify_type_<type> is on; both must be on. Defaults: warning and above on, informational off,
    every type on. Everything is recorded whatever the settings say, so a changed setting applies at once.
  * The queue keeps the newest KEEP records: dismissed ones go first, then the oldest.
  * Desktop (setting notify_desktop, on by default): a NEW critical or action-required notification that the
    settings let bubble also raises a desktop notification (macOS notification centre, Linux notify-send, a Windows
    balloon) when no console page has reported the focus in the last FOCUS_FRESH_S seconds. It goes through the
    cache-expiry guard's own desktop path (gt_expiry_guard.notify), from a child started with an argument list
    (no shell), and carries only fixed words: the level and the type. Off means the in-console dialog only. A test
    or sandbox (GT_TEST_SANDBOX) never starts a notifier.

Standard library only. A message is DATA: it is shown as plain text and never run, linked or interpreted.
"""
import contextlib
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import time

# (id, label, the level a caller normally uses, what it means) -- the functional types the owner can choose from
TYPES = (
    ("run_start", "Run started", "informational", "a workflow, chain or farm run began"),
    ("run_complete", "Run complete", "informational", "a run finished and every step passed"),
    ("step_failure", "Step or tile failure", "warning", "a step or a chain tile failed"),
    ("security_stop", "Security stop", "critical", "a run was stopped by a security check (a hard stop)"),
    ("approval_needed", "Approval needed", "action_required", "something waits for your approval"),
    ("checkpoint_parked", "Checkpoint or parked run", "action_required", "a run paused at a checkpoint and waits for you"),
    ("scheduled_parked", "Scheduled run parked", "action_required", "a scheduled run stopped where it needs you"),
    ("budget_cap", "Budget or spend cap reached", "warning", "a budget, spend cap or usage ceiling was reached"),
    ("dependency_unavailable", "Dependency unavailable", "warning", "an engine, connection or tool a run needs cannot be reached"),
    ("shadow_invalidated", "Shadow invalidated", "warning", "a pinned shadow copy changed, so its workflow needs a new check"),
    ("system_error", "System error", "critical", "gt itself hit an error it could not handle"),
    ("farm_held", "Farm held an item for review", "action_required", "the farm kept a returned item back for your review"),
    ("farm_service", "Farm service", "critical",
     "the farm service is down, locked down, off, or its farm period is ending or over"),
    ("improvement", "Improvement suggestion", "warning", "gt suggests a change that would make something work better"),
)
# (id, label, bubbles by default) -- the alert levels, lowest first
LEVELS = (
    ("informational", "Informational", "off"),
    ("warning", "Warning", "on"),
    ("action_required", "Action required", "on"),
    ("critical", "Critical", "on"),
)
TYPE_IDS = tuple(t[0] for t in TYPES)
LEVEL_IDS = tuple(lv[0] for lv in LEVELS)
TYPE_LABEL = {t[0]: t[1] for t in TYPES}
LEVEL_LABEL = {lv[0]: lv[1] for lv in LEVELS}
LEVEL_DEFAULT = {lv[0]: lv[2] for lv in LEVELS}

MESSAGE_MAX = 500
REF_MAX = 200
REF_RE = re.compile(r"^[A-Za-z0-9 _.,:/#@=+-]*$")
KEEP = 200
QUIET_S = 60
FILE_MAX = 2_000_000
VERSION = 1
DESKTOP_LEVELS = ("action_required", "critical")
DESKTOP_SETTING = "notify_desktop"
FOCUS_FRESH_S = 25                # a focused page polls every 10 s; older than this and no page is in front
FOCUS_WRITE_GAP_S = 5
DESKTOP_SENDER = None             # tests put a recorder here; None starts the real child (never from a sandbox)


def level_setting(level):
    return "notify_level_" + level


def type_setting(type_):
    return "notify_type_" + type_


def setting_defaults():
    """{setting name: "on" | "off"}: the shipped choice for every level and type."""
    out = {level_setting(lv): LEVEL_DEFAULT[lv] for lv in LEVEL_IDS}
    out.update({type_setting(t): "on" for t in TYPE_IDS})
    return out


def queue_dir(home=None):
    return os.path.join(home or os.path.expanduser("~"), ".claude", "golden-thread", "notify")


def queue_path(home=None):
    return os.path.join(queue_dir(home), "queue.json")


def focus_path(home=None):
    return os.path.join(queue_dir(home), "focus.json")


def _write_private(path, data, home=None):
    tmp = os.path.join(queue_dir(home), ".%s.%d.%s.tmp" % (os.path.basename(path), os.getpid(), os.urandom(4).hex()))
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(tmp, flags, 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    os.replace(tmp, path)


def _focus_at(home=None):
    try:
        fd = os.open(focus_path(home), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    except OSError:
        return None
    try:
        raw = json.loads(os.read(fd, 4096).decode("utf-8"))
    except (OSError, ValueError):
        return None
    finally:
        os.close(fd)
    at = raw.get("at") if isinstance(raw, dict) else None
    return at if isinstance(at, int) and not isinstance(at, bool) else None


def page_seen(home=None, now=None):
    """The console page says it is open AND has the focus (its poll; gt_ui calls this). Written at most every
    FOCUS_WRITE_GAP_S seconds. Never raises."""
    now = int(time.time() if now is None else now)
    try:
        at = _focus_at(home)
        if at is not None and 0 <= now - at < FOCUS_WRITE_GAP_S:
            return
        os.makedirs(queue_dir(home), mode=0o700, exist_ok=True)
        _write_private(focus_path(home), json.dumps({"at": now}).encode("utf-8"), home)
    except OSError:
        pass


def page_focused(home=None, now=None):
    """Did a console page report the focus in the last FOCUS_FRESH_S seconds? A time in the future is not trusted."""
    now = int(time.time() if now is None else now)
    at = _focus_at(home)
    return at is not None and 0 <= now - at <= FOCUS_FRESH_S


def desktop_words(type_, level):
    """-> (title, body) for the desktop notification: fixed words from the closed tables, or None when this type and
    level never raise one. The message and ref are not parameters here on purpose."""
    if type_ not in TYPE_IDS or level not in DESKTOP_LEVELS:
        return None
    return "gt: " + LEVEL_LABEL[level], TYPE_LABEL[type_] + ". Open the gt console to read it."


def _guard():
    """gt_expiry_guard, whose notify(title, body) is the one desktop path gt has (osascript, notify-send, a balloon)."""
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    import gt_expiry_guard
    return gt_expiry_guard


def send_desktop(type_, level):
    """Raise the desktop notification now, through the expiry guard's path. -> False when this type and level never
    raise one. The guard refuses to start a notifier from a test or sandbox, and swallows a notifier's failure."""
    words = desktop_words(type_, level)
    if words is None:
        return False
    _guard().notify(words[0], words[1])
    return True


def desktop_argv(type_, level):
    return [sys.executable, "-B", os.path.abspath(__file__), "desktop", type_, level]


def _raise_desktop(rec, home, now):
    """Called for a NEW record: start the desktop notification when it is due. -> True when one was started."""
    try:
        if desktop_words(rec["type"], rec["level"]) is None:
            return False
        getter = _settings_getter(home)
        if getter(DESKTOP_SETTING) != "on" or not bubbles(rec["type"], rec["level"], read_filter(getter)):
            return False
        if page_focused(home, now):
            return False
        if DESKTOP_SENDER is not None:
            DESKTOP_SENDER(rec["type"], rec["level"])
            return True
        if os.environ.get("GT_TEST_SANDBOX") or os.environ.get("GT_NOTIFY_NO_DESKTOP"):
            return False
        # a child of its own, so a slow notifier (the Windows balloon waits 16 s) never holds the caller
        subprocess.Popen(desktop_argv(rec["type"], rec["level"]), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, close_fds=True)
        return True
    except Exception:                                # noqa: BLE001 -- a notifier problem never costs the record
        return False


def _norm_level(level):
    return str(level or "").strip().lower().replace("-", "_").replace(" ", "_")


def _scan(text):
    """-> (labels, error). Fails closed: no scanner, no notification."""
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        if here not in sys.path:
            sys.path.insert(0, here)
        import gt_secret_shapes
        return list(gt_secret_shapes.secret_findings(text)), None
    except Exception as exc:                         # noqa: BLE001
        return [], "the credential scanner could not load (%s)" % type(exc).__name__


def check(type_, level, message, ref=""):
    """-> (clean values or None, why). Everything a notification must pass before it is recorded."""
    if type_ not in TYPE_IDS:
        return None, "unknown type %r: one of %s" % (str(type_)[:40], ", ".join(TYPE_IDS))
    lv = _norm_level(level)
    if lv not in LEVEL_IDS:
        return None, "unknown level %r: one of %s" % (str(level)[:40], ", ".join(LEVEL_IDS))
    if not isinstance(message, str) or not message.strip():
        return None, "a notification needs a message"
    ref = "" if ref is None else ref
    if not isinstance(ref, str):
        return None, "ref is text"
    message, ref = message.strip(), ref.strip()
    if any(ord(c) < 32 or ord(c) == 127 for c in message):
        return None, "a message is one line of plain text (no control characters)"
    if len(message) > MESSAGE_MAX:
        return None, "a message is at most %d characters" % MESSAGE_MAX
    if len(ref) > REF_MAX or not REF_RE.match(ref):
        return None, "ref is at most %d characters of letters, digits, spaces and _ . , : / # @ = + -" % REF_MAX
    found, err = _scan(message + "\n" + ref)
    if err:
        return None, "nothing recorded: " + err
    if found:
        return None, "nothing recorded: the text looks like it holds a secret (%s)" % ", ".join(sorted(set(found)))
    return {"type": type_, "level": lv, "message": message, "ref": ref}, None


def _key(rec):
    raw = "\x1f".join((rec["type"], rec["level"], rec["message"], rec["ref"]))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


@contextlib.contextmanager
def _locked(home):
    """One writer at a time (advisory). Where no lock can be taken the write still goes through a rename."""
    d = queue_dir(home)
    os.makedirs(d, mode=0o700, exist_ok=True)
    try:
        if not os.path.islink(d):
            os.chmod(d, 0o700)
    except OSError:
        pass
    fd = None
    try:
        fd = os.open(os.path.join(d, "queue.lock"),
                     os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
        try:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX)
        except ImportError:                          # Windows
            try:
                import msvcrt
                msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
            except Exception:                        # noqa: BLE001
                pass
    except OSError:
        fd = None
    try:
        yield
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


def _valid(item):
    return (isinstance(item, dict) and isinstance(item.get("id"), int) and not isinstance(item.get("id"), bool)
            and item.get("type") in TYPE_IDS and item.get("level") in LEVEL_IDS
            and isinstance(item.get("message"), str) and isinstance(item.get("ref"), str)
            and isinstance(item.get("at"), int))


def _read(home=None):
    """The queue as {"next": n, "items": [...]}. A missing, damaged, linked or foreign file reads as empty."""
    empty = {"next": 1, "items": []}
    try:
        fd = os.open(queue_path(home), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    except OSError:
        return empty
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > FILE_MAX:
            return empty
        if hasattr(os, "getuid") and st.st_uid != os.getuid():
            return empty
        chunks, left = [], FILE_MAX + 1
        while left > 0:
            b = os.read(fd, min(left, 65536))
            if not b:
                break
            chunks.append(b)
            left -= len(b)
        raw = json.loads(b"".join(chunks).decode("utf-8"))
    except (OSError, ValueError):
        return empty
    finally:
        os.close(fd)
    if not isinstance(raw, dict) or not isinstance(raw.get("items"), list):
        return empty
    items = [i for i in raw["items"] if _valid(i)]
    top = max([i["id"] for i in items] or [0])
    nxt = raw.get("next")
    nxt = nxt if isinstance(nxt, int) and not isinstance(nxt, bool) and nxt > top else top + 1
    return {"next": nxt, "items": items}


def _write(q, home=None):
    path = queue_path(home)
    tmp = os.path.join(queue_dir(home), ".queue.%d.%s.tmp" % (os.getpid(), os.urandom(4).hex()))
    data = json.dumps({"v": VERSION, "next": q["next"], "items": q["items"]}, sort_keys=True).encode("utf-8")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(tmp, flags, 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    os.replace(tmp, path)


def _trim(items):
    """Keep the newest KEEP: dismissed records leave first (oldest first), then the oldest waiting ones."""
    over = len(items) - KEEP
    if over <= 0:
        return items
    drop = [i["id"] for i in sorted((i for i in items if i.get("dismissed_at")), key=lambda i: i["id"])][:over]
    if len(drop) < over:
        gone = set(drop)
        drop += [i["id"] for i in sorted((i for i in items if i["id"] not in gone),
                                         key=lambda i: i["id"])][:over - len(drop)]
    gone = set(drop)
    return [i for i in items if i["id"] not in gone]


def notify(type, level, message, ref="", home=None, now=None):       # noqa: A002 (the owner's signature)
    """Record one notification. -> {"ok", "id", "duplicate", "error"}; nothing is raised for a refused one."""
    rec, why = check(type, level, message, ref)
    if rec is None:
        return {"ok": False, "id": None, "duplicate": False, "error": why, "desktop": False}
    now = int(time.time() if now is None else now)
    key = _key(rec)
    try:
        with _locked(home):
            q = _read(home)
            same = [i for i in q["items"] if i.get("key") == key]
            waiting = [i for i in same if not i.get("dismissed_at")]
            quiet = [i for i in same if i.get("dismissed_at") and now - i["dismissed_at"] < QUIET_S
                     and rec["level"] != "critical"]
            hit = (waiting or quiet or [None])[-1]
            if hit is not None:
                hit["count"] = int(hit.get("count") or 1) + 1
                hit["last_at"] = now
                _write(q, home)
                return {"ok": True, "id": hit["id"], "duplicate": True, "error": None, "desktop": False}
            item = dict(rec, id=q["next"], key=key, at=now, last_at=now, count=1, dismissed_at=None)
            q["items"].append(item)
            q["next"] += 1
            q["items"] = _trim(q["items"])
            _write(q, home)
    except OSError as exc:
        return {"ok": False, "id": None, "duplicate": False, "desktop": False,
                "error": "the notification queue could not be written (%s)" % type_name(exc)}
    return {"ok": True, "id": item["id"], "duplicate": False, "error": None, "desktop": _raise_desktop(rec, home, now)}


def type_name(exc):
    return exc.__class__.__name__


def _settings_getter(home=None):
    """The settings accessor: gt_settings.get. For a home other than the one gt_settings reads (the relay's own
    home, a test's sandbox) the same registry and defaults are applied to that home's vault-config.json."""
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    import gt_settings
    if home is None:
        return gt_settings.get
    path = os.path.join(home, ".claude", "vault-config.json")
    if os.path.abspath(path) == os.path.abspath(gt_settings.CONFIG):
        return gt_settings.get
    try:
        with open(path, encoding="utf-8") as fh:
            cfg = json.load(fh)
    except (OSError, ValueError):
        cfg = {}
    cfg = cfg if isinstance(cfg, dict) else {}

    def get(name):
        spec = gt_settings.SETTINGS.get(name) or {}
        v = cfg.get(name)
        return v if v in (spec.get("values") or ()) else spec.get("default")
    return get


def read_filter(getter=None, home=None):
    """{setting name: "on" | "off"} for every level and type, through the settings accessor (gt_settings.get).
    A value that is not exactly on or off, or an accessor that cannot load, reads as the shipped default."""
    out = setting_defaults()
    if getter is None:
        try:
            getter = _settings_getter(home)
        except Exception:                            # noqa: BLE001
            return out
    for name in list(out):
        try:
            v = getter(name)
        except Exception:                            # noqa: BLE001
            v = None
        if v in ("on", "off"):
            out[name] = v
    return out


def bubbles(type_, level, flt=None):
    """Does a notification of this type and level reach the screen under these settings?"""
    flt = setting_defaults() if flt is None else flt
    return flt.get(level_setting(level)) == "on" and flt.get(type_setting(type_)) == "on"


def _public(i):
    return {"id": i["id"], "type": i["type"], "type_label": TYPE_LABEL[i["type"]], "level": i["level"],
            "level_label": LEVEL_LABEL[i["level"]], "message": i["message"], "ref": i["ref"], "at": i["at"],
            "last_at": i.get("last_at") or i["at"], "count": int(i.get("count") or 1),
            "dismissed_at": i.get("dismissed_at")}


def records(home=None):
    """Every record in the queue, oldest first (dismissed ones included)."""
    return [_public(i) for i in sorted(_read(home)["items"], key=lambda i: i["id"])]


def pending(home=None, getter=None, flt=None):
    """What the console shows now: waiting records the settings let bubble, oldest first."""
    wait = [i for i in records(home) if not i["dismissed_at"]]
    if not wait:
        return []
    flt = read_filter(getter, home) if flt is None else flt
    return [i for i in wait if bubbles(i["type"], i["level"], flt)]


def dismiss(ident, home=None, now=None):
    """Mark one record dismissed, with the time. -> True when a waiting record with that id was found."""
    if not isinstance(ident, int) or isinstance(ident, bool):
        return False
    now = int(time.time() if now is None else now)
    try:
        with _locked(home):
            q = _read(home)
            for i in q["items"]:
                if i["id"] == ident and not i.get("dismissed_at"):
                    i["dismissed_at"] = now
                    _write(q, home)
                    return True
    except OSError:
        return False
    return False


def dismiss_all(home=None, now=None):
    """Dismiss every waiting record. -> how many."""
    now = int(time.time() if now is None else now)
    n = 0
    try:
        with _locked(home):
            q = _read(home)
            for i in q["items"]:
                if not i.get("dismissed_at"):
                    i["dismissed_at"] = now
                    n += 1
            if n:
                _write(q, home)
    except OSError:
        return 0
    return n


def catalog(getter=None):
    """Every type and level with its setting and current choice: what the Notifications section lists."""
    flt = read_filter(getter)
    return {"levels": [{"id": lv[0], "label": lv[1], "setting": level_setting(lv[0]), "default": lv[2],
                        "value": flt[level_setting(lv[0])]} for lv in LEVELS],
            "types": [{"id": t[0], "label": t[1], "usual_level": t[2], "what": t[3], "setting": type_setting(t[0]),
                       "default": "on", "value": flt[type_setting(t[0])]} for t in TYPES]}


def _stamp(sec):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(sec)) if sec else "-"


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(prog="gt_notify.py", description="record, list and dismiss gt console notifications")
    sub = ap.add_subparsers(dest="cmd")
    s = sub.add_parser("send", help="record one notification")
    s.add_argument("type")
    s.add_argument("level")
    s.add_argument("message")
    s.add_argument("--ref", default="")
    s.add_argument("--json", action="store_true")
    ls = sub.add_parser("list", help="the notifications waiting to be dismissed")
    ls.add_argument("--all", action="store_true")
    ls.add_argument("--json", action="store_true")
    d = sub.add_parser("dismiss", help="dismiss one notification, or all")
    d.add_argument("id", nargs="?", type=int)
    d.add_argument("--all", action="store_true")
    d.add_argument("--json", action="store_true")
    t = sub.add_parser("types", help="every type and level, and whether it bubbles")
    t.add_argument("--json", action="store_true")
    dk = sub.add_parser("desktop", help="raise the desktop notification for a type at a level (fixed words)")
    dk.add_argument("type")
    dk.add_argument("level")
    a = ap.parse_args(argv)
    if a.cmd == "desktop":
        if desktop_words(a.type, _norm_level(a.level)) is None:
            print("gt_notify: desktop takes a known type and the level critical or action_required", file=sys.stderr)
            return 2
        try:
            send_desktop(a.type, _norm_level(a.level))
        except Exception:                            # noqa: BLE001 -- best effort, like the guard's own
            pass
        return 0
    if a.cmd == "send":
        res = notify(a.type, a.level, a.message, a.ref)
        if a.json:
            print(json.dumps(res, sort_keys=True))
        elif res["ok"]:
            print("recorded notification %d%s" % (res["id"], " (counted on the identical one)" if res["duplicate"] else ""))
        else:
            print("gt_notify: " + res["error"], file=sys.stderr)
        return 0 if res["ok"] else 2
    if a.cmd == "list":
        rows = records() if a.all else pending()
        if a.json:
            print(json.dumps({"notifications": rows}, sort_keys=True))
        elif not rows:
            print("No notifications%s." % ("" if a.all else " waiting"))
        else:
            for r in rows:
                print("%4d  %s  %-15s  %-28s  %s%s%s%s" % (
                    r["id"], _stamp(r["at"]), r["level_label"], r["type_label"], r["message"],
                    "  [%s]" % r["ref"] if r["ref"] else "", "  x%d" % r["count"] if r["count"] > 1 else "",
                    "  (dismissed %s)" % _stamp(r["dismissed_at"]) if r["dismissed_at"] else ""))
        return 0
    if a.cmd == "dismiss":
        if a.all == (a.id is not None):
            print("gt_notify: dismiss takes an ID or --all", file=sys.stderr)
            return 2
        n = dismiss_all() if a.all else int(dismiss(a.id))
        if a.json:
            print(json.dumps({"dismissed": n}, sort_keys=True))
        else:
            print("dismissed %d notification%s" % (n, "" if n == 1 else "s"))
        return 0 if (a.all or n) else 2
    if a.cmd == "types":
        cat = catalog()
        if a.json:
            print(json.dumps(cat, sort_keys=True))
        else:
            print("Alert levels (a level bubbles when its setting is on):")
            for lv in cat["levels"]:
                print("  %-16s %-3s  %s" % (lv["label"], lv["value"], lv["setting"]))
            print("Types (a type bubbles when its setting is on):")
            for ty in cat["types"]:
                print("  %-30s %-3s  %s  (%s)" % (ty["label"], ty["value"], ty["setting"], ty["what"]))
        return 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
