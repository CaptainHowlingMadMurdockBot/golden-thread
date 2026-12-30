#!/usr/bin/env python3
"""gt-farm's dashboard overview (design 24.4): ONE JSON object for the gt-console tile and its drill-in list.

Read-only, no network, no subprocess, no writes. It reads two files, both opened with O_NOFOLLOW and refused
unless regular: the engines-check record (~/.claude/golden-thread/farm/engines-check.json) and the tail of the
savings ledger (~/.claude/golden-thread/usage/savings.jsonl). It does NOT import gt_farm_send (large); the few
field names it needs are carried here. From the ledger tail (2026-11-14, "a bit light on info"): per engine the ok
sends, the last attempt and its failure text (capped at 60), how long ago it was, and the tokens saved
(counterfactual_eq - actual_eq of ok sends); the tile label adds the total saved when it fits. The figure is "usable at last check": the engines-check record's own
`usable` flag per engine, NOT the Farming page's `usable`, which also needs the Hugging Face scan and service table.
"""
import json
import os
import re
import socket
import sys
import time
if os.path.dirname(os.path.abspath(__file__)) not in sys.path:   # a library load by path finds gt_farm_env
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gt_farm_env  # noqa: E402 -- standard library only; first, before any other farm, core or gateway module
gt_farm_env.enter(__name__)  # a farm program closes its environment here (design 28 move 8); imported: no-op

STALE_S = 30 * 60
RECORD_CAP = 1024 * 1024
TAIL = 1024 * 1024
LINE_CAP = 4096
MAX_ITEMS = 50
CRED = re.compile(r"(?<![A-Za-z0-9])(?:gh[pousr]_|github_pat_|sk-|xox[a-z]-|AKIA|eyJ|hf_|glpat-|AIza)[A-Za-z0-9_.-]{8,}")
PATH_PREFIXES = ("/Users/", "/home/")
DRIVE_PATH = re.compile(r"^[A-Za-z]:[\\/]")
EMBEDDED_PATH = re.compile(r"[=:](?:/Users/|/home/)")
FAIL_WORDS = ("failed", "rejected", "refused")
BUDGET_S = 3.0
START = time.time()
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}")


class Unreadable(Exception):
    pass


class OutOfTime(Exception):
    pass


def check_time():
    try:
        budget = float(BUDGET_S)                        # a test patches BUDGET_S
    except (TypeError, ValueError):
        budget = 3.0
    if time.time() - START >= budget:
        raise OutOfTime()


def home():
    return os.path.expanduser("~")


def now():
    """The clock (a test patches this function)."""
    return time.time()


def machine_name():
    return socket.gethostname().split(".")[0].strip().lower()


def clean(s, cap):
    """Short, printable text. Control characters become spaces, whitespace collapses, length is capped. Names are
    kept intact (slashes, long hosted-style ids). Only a home-directory path and a known credential prefix are
    replaced; the core runs its own credential scrub over all output as well."""
    s = str(s if s is not None else "")
    s = "".join(" " if (ord(c) < 32 or 127 <= ord(c) < 160) else c for c in s)
    h = home()
    toks = []
    for tok in s.split():
        if (tok.startswith(PATH_PREFIXES) or DRIVE_PATH.match(tok) or EMBEDDED_PATH.search(tok)
                or (len(h) > 1 and h in tok)):
            tok = "[path]"
        toks.append(CRED.sub("[redacted]", tok))
    return " ".join(toks)[:cap]


def open_regular(path):
    """-> fd of a regular file, or None when missing; Unreadable for a symlink, a non-regular file or an error."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        # O_NOFOLLOW does nothing on Windows: look at the path itself first (a symlink, or any reparse point)
        import stat
        lst = os.lstat(path)
        if stat.S_ISLNK(lst.st_mode) or getattr(lst, "st_file_attributes", 0) & 0x400:
            raise Unreadable(path)
    except FileNotFoundError:
        return None
    except Unreadable:
        raise
    except OSError:
        raise Unreadable(path)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None
    except OSError:
        raise Unreadable(path)
    try:
        st = os.fstat(fd)
        import stat
        if not stat.S_ISREG(st.st_mode):
            raise Unreadable(path)
    except Unreadable:
        os.close(fd)
        raise
    except OSError:
        os.close(fd)
        raise Unreadable(path)
    return fd


def read_head(path, cap):
    """-> bytes, or None when missing. Unreadable when over the cap, a symlink or unreadable."""
    fd = open_regular(path)
    if fd is None:
        return None
    try:
        data = os.read(fd, cap + 1)
        while len(data) <= cap:
            more = os.read(fd, cap + 1 - len(data))
            if not more:
                break
            data += more
    except OSError:
        raise Unreadable(path)
    finally:
        os.close(fd)
    if len(data) > cap:
        raise Unreadable(path)
    return data


def read_tail(path, size):
    """-> (bytes of the last `size`, whether the start was cut), or None when missing."""
    fd = open_regular(path)
    if fd is None:
        return None
    try:
        total = os.fstat(fd).st_size
        start = max(0, total - size)
        os.lseek(fd, start, os.SEEK_SET)
        chunks, got = [], 0
        while got < size:
            c = os.read(fd, size - got)
            if not c:
                break
            chunks.append(c)
            got += len(c)
        return b"".join(chunks), start > 0
    except OSError:
        raise Unreadable(path)
    finally:
        os.close(fd)


def load_record():
    """-> ("none", why) | ("unknown", why) | ("ok", doc)"""
    path = os.path.join(home(), ".claude", "golden-thread", "farm", "engines-check.json")
    try:
        raw = read_head(path, RECORD_CAP)
    except Unreadable:
        return "unknown", "engines-check record unreadable"
    if raw is None:
        return "none", "not checked yet"
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return "unknown", "engines-check record unreadable"
    if not isinstance(doc, dict) or not isinstance(doc.get("engines", {}), dict):
        return "unknown", "engines-check record unreadable"
    if doc.get("machine") != machine_name():
        return "none", "not checked on this machine"
    return "ok", doc


def ledger_on():
    path = os.path.join(home(), ".claude", "vault-config.json")
    try:
        raw = read_head(path, RECORD_CAP)
        v = json.loads(raw.decode("utf-8")) if raw else {}
    except (Unreadable, ValueError, UnicodeDecodeError):
        return True
    v = v.get("savings_ledger") if isinstance(v, dict) else None
    return str(v or "on").strip().lower() != "off"


def read_ledger():
    """-> dict(sends={engine: n}, total, last={engine: result}, since, cut) or None (missing); Unreadable."""
    path = os.path.join(home(), ".claude", "golden-thread", "usage", "savings.jsonl")
    got = read_tail(path, TAIL)
    if got is None:
        return None
    data, cut = got
    lines = data.split(b"\n")
    if cut:
        lines = lines[1:]                       # the first line is cut part-way
    out = {"sends": {}, "total": 0, "last": {}, "since": None, "cut": cut, "saved": {}, "saved_total": 0,
           "last_at": {}}
    for k, ln in enumerate(lines):
        if k % 2000 == 0:
            check_time()
        if not ln or len(ln) > LINE_CAP:
            continue
        try:
            ev = json.loads(ln.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            continue
        if not isinstance(ev, dict) or ev.get("mechanism") != "farm":
            continue
        ts = ev.get("ts")
        if isinstance(ts, str) and DATE.match(ts):
            d = ts[:10]
            if out["since"] is None or d < out["since"]:
                out["since"] = d
        svc = ev.get("service")
        svc = svc if isinstance(svc, str) else ""
        if ev.get("purpose") == "calibration":      # a calibration run claims no saving: not a work send
            continue
        status = ev.get("status")
        outcome = ev.get("outcome")
        outcome = outcome if isinstance(outcome, str) else ""
        if status in ("failed", "rejected") or ev.get("ok") is False or outcome in FAIL_WORDS:
            word = outcome if outcome in FAIL_WORDS else (status if status in ("failed", "rejected") else "failed")
            if word == "rejected" or (status == "rejected" and not outcome):
                why = "contract"
            else:
                why = clean(ev.get("failure") or "", 60)
            out["last"][svc] = "%s%s" % (word, " (%s)" % why if why else "")
            note_time(out, svc, ts)
            continue
        out["sends"][svc] = out["sends"].get(svc, 0) + 1
        out["total"] += 1
        out["last"][svc] = "ok"
        a, c = ev.get("actual_eq"), ev.get("counterfactual_eq")
        if all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in (a, c)):
            out["saved"][svc] = out["saved"].get(svc, 0) + (c - a)
            out["saved_total"] += c - a
        note_time(out, svc, ts)
    return out


def note_time(out, svc, ts):
    """The newest attempt per engine, as epoch seconds (an ISO ts with a Z; anything else is skipped)."""
    if not (isinstance(ts, str) and DATE.match(ts)):
        return
    try:
        import calendar
        t = calendar.timegm(time.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return
    if t > out["last_at"].get(svc, 0):
        out["last_at"][svc] = t


def tokens_text(n):
    n = int(n)
    sign, n = ("-" if n < 0 else ""), abs(n)
    if n >= 1000000:
        return "%s%.1fM" % (sign, n / 1e6)
    if n >= 1000:
        return "%s%.1fk" % (sign, n / 1e3)
    return "%s%d" % (sign, n)


def age_text(secs):
    secs = max(0, int(secs))
    if secs < 3600:
        return "%d min" % (secs // 60)
    if secs < 86400:
        return "%d h" % (secs // 3600)
    return "%d d" % (secs // 86400)


def num(x):
    return x if isinstance(x, (int, float)) and not isinstance(x, bool) else 0


def _engines():
    t = now()
    check_time()
    st, doc = load_record()
    check_time()
    if st != "ok":
        return {"schema": 1, "tile": {"state": st, "figure": "no engine check" if st == "none" else "unreadable",
                                      "label": doc}, "items": [], "more": 0}
    engines = doc.get("engines") or {}
    top_at = num(doc.get("at"))
    rows = []
    for name in sorted(engines, key=str):
        e = engines[name]
        if not isinstance(e, dict):
            rows.append((name, None, True, 0, None))
            continue
        checked = num(e.get("checked_at")) or top_at
        stale = (t - checked) > STALE_S if checked else True
        rows.append((name, e, stale, (t - checked) if checked else None, bool(e.get("usable") is True)))
    on = ledger_on()
    check_time()
    ledger, ledger_bad = None, False
    if on:
        try:
            ledger = read_ledger()
        except Unreadable:
            ledger_bad = True
    fresh = [r for r in rows if not r[2]]
    usable = sum(1 for r in rows if r[4])
    fresh_usable = sum(1 for r in fresh if r[4])
    total = len(rows)
    if not rows:
        state = "none"
    elif len(fresh) == total:
        state = "ok" if fresh_usable else "attention"
    elif fresh_usable:
        state = "ok"
    else:
        state = "information"
    stale_ages = [r[3] for r in rows if r[2] and r[3] is not None]
    figure = "%d of %d engines usable at last check" % (usable, total)
    if not on:
        sends_txt = None
        if state != "attention":
            state = "information"
    elif ledger_bad:
        sends_txt = "sends unreadable"
        if state in ("ok",):
            state = "unknown"
    else:
        sends_txt = "%d ok sends" % (ledger["total"] if ledger else 0)
    if sends_txt:
        figure += " · " + sends_txt
    if not on:
        label = "ledger off, sends not counted"
    elif ledger_bad:
        label = "savings ledger unreadable"
    elif ledger is None:
        label = "no farm sends recorded yet"
    elif ledger["since"]:
        label = ("farm sends in the last 1 MB of the ledger, from %s" if ledger["cut"]
                 else "farm sends recorded since %s") % ledger["since"]
    else:
        label = "no farm sends in the ledger window"
    if stale_ages and state == "information" and on:
        label += "; oldest check %s ago" % age_text(max(stale_ages))
    if on and not ledger_bad and ledger and ledger["total"]:      # the savings figure, when it fits the label
        more = "; saved ~%s tokens" % tokens_text(ledger["saved_total"])
        if len(label) + len(more) <= 100:
            label += more
    items = []
    for name, e, stale, age, ok in rows[:MAX_ITEMS]:
        nm = clean(name, 80) or "engine"
        if e is None:
            items.append({"name": nm, "figure": "unreadable entry", "state": "unknown", "detail": "entry not readable"})
            continue
        if ok:
            what, est = "usable", "ok"
            reason = ""
        else:
            failed = e.get("failed")
            failed = [clean(f, 24) for f in failed[:6]] if isinstance(failed, list) else []
            parts = []
            if failed:
                parts.append("failed " + ", ".join(f for f in failed if f))
            if e.get("state"):
                parts.append("state " + clean(e.get("state"), 24))
            what, est = "held back", "information"
            reason = "; ".join(parts) or "not usable at last check"
        if stale:
            est = "information"
        bits = [reason] if reason else []
        facts = []                                        # what the engine is, from the check record itself
        if e.get("tier"):
            facts.append(clean(e.get("tier"), 12))
        model = clean(e.get("model"), 28) if isinstance(e.get("model"), str) else ""
        if model:                                         # absent in a record made before 0.23: the row is as before
            facts.append(model)
        ctx = e.get("context")
        if isinstance(ctx, int) and not isinstance(ctx, bool) and ctx > 0:
            facts.append("%dk context" % (ctx // 1000) if ctx >= 1000 else "%d context" % ctx)
        tr = e.get("trust")
        if isinstance(tr, dict) and tr.get("mode"):
            facts.append(clean(tr.get("mode"), 16))
        if e.get("latency_class") and e.get("latency_class") != "unknown":
            facts.append("latency " + clean(e.get("latency_class"), 16))
        bits = ([", ".join(facts)] if facts else []) + bits
        if stale:
            bits.append("checked %s ago" % age_text(age) if age is not None else "check time unknown")
        if on and not ledger_bad:
            n = (ledger["sends"].get(name, 0) if ledger else 0)
            last = ledger["last"].get(name) if ledger else None
            bits.append("%d ok sends" % n)
            bits.append("last attempt %s" % (last or "none"))
            when = ledger["last_at"].get(name) if ledger else None
            if when:
                bits.append("%s ago" % age_text(t - when))
            if ledger and ledger["saved"].get(name):
                bits.append("saved ~%s tokens" % tokens_text(ledger["saved"][name]))
        items.append({"name": nm, "figure": clean("%s%s" % (what, " (stale)" if stale else ""), 60),
                      "state": est, "detail": clean("; ".join(bits), 140)})
    return {"schema": 1, "tile": {"state": state, "figure": figure[:60], "label": clean(label, 100)},
            "items": items, "more": max(0, total - MAX_ITEMS)}


def build():
    out = _engines()
    try:
        import gt_farm_dartlog

        t = now()
        path = os.path.join(home(), ".claude", "golden-thread", "farm", "dart-events.jsonl")
        events = gt_farm_dartlog.read(path, t - 86400)
        if not events:
            return out
        health = gt_farm_dartlog.health(events, t)
        state, figure = {
            "green": ("ok", "working"),
            "red": ("attention", "stuck or not routed"),
            "amber": ("attention", "hitting errors"),
        }[health["state"]]
        detail = "%d sent, %d returned, %d refused, %d errors, %d not routed; last %s ago" % (
            health["sent"], health["returned"], health["refused"], health["errors"],
            health["no_route"], age_text(t - health["last_t"]))
        if health["stuck"]:
            detail += "; stuck: " + ", ".join(health["stuck"])
        if health["by_reason"]:
            detail += "; reasons: " + ", ".join(
                "%s %d" % (reason, count) for reason, count in sorted(health["by_reason"].items()))
        row = {"name": "DART", "figure": figure, "state": state, "detail": clean(detail, 140)}
    except Exception:                                   # DART must not change an otherwise usable tile
        return out
    out["items"].insert(0, row)
    if state == "attention":
        out["tile"]["state"] = "attention"
    return out


def main():
    try:
        out = build()
    except OutOfTime:
        out = {"schema": 1, "tile": {"state": "unknown", "figure": "unreadable", "label": "overview ran out of time"},
               "items": [], "more": 0}
    except Exception:                                   # noqa: BLE001 -- the tile must say unknown, never crash
        out = {"schema": 1, "tile": {"state": "unknown", "figure": "unreadable", "label": "overview failed"},
               "items": [], "more": 0}
    sys.stdout.write(json.dumps(out, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
