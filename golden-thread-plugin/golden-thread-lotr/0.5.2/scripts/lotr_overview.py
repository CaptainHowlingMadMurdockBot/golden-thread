#!/usr/bin/env python3
"""lotr_overview.py -- LOTR's tile for the gt dashboard overview (gt-lotr 0.5.2, gt 0.23.0; design 24).

    python3 lotr_overview.py     # prints ONE JSON object and exits

  {"schema":1,"tile":{"state","figure","label"},"items":[{"name","figure","state","detail"}],"more":N}

States: ok, attention, unknown, information, none. Connections, each with its last good use and (2026-11-14) its
call count from the tail of the gateway's audit log (the last 256 KB, opened without following a link; only the
`connection` field of each line is read).
Read-only: it asks the FIRST gateway on this machine for `status` with check false (the page's own ask_status,
one call, 4 s at most, no connection is contacted) and starts no daemon. It reuses lotr_ui_page's code, which
imports without side effects (main() runs only as a script). Never printed: error text, URLs, hostnames,
credential references or token-shaped strings.
"""
import json
import os
import re
import sys
import threading
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

AUDIT_TAIL = 256 * 1024     # the audit log's tail read for call counts (2026-11-14); one line is capped at 4 KB
AUDIT_LINE_CAP = 4096
TOTAL_TIMEOUT = 5.5         # the core kills this script at 7 s (lotr.overview.json); ask_status takes 4 s at most
MAX_ITEMS = 50
CAPS = {"figure": 60, "label": 100, "detail": 140, "name": 80}

# The page's connection state word -> (item state, fixed detail). One explicit table; a word not in it makes
# that item, and the tile, unknown (a test fails when the page gains a word this table lacks).
STATE_MAP = {
    "connected": ("ok", "Works."),
    "needs sign-in": ("attention", "Needs you to sign in again."),
    "error": ("attention", "Not working: the last try failed."),
    "not used yet": ("attention", "Set up, but not used yet."),
    "disabled": ("attention", "Turned off: Claude cannot use it."),
    "unknown": ("unknown", "Unknown: the gateway cannot say whether this works."),
}

_SECRET = re.compile(r"(?i)(?<![A-Za-z0-9_])(?:gh[pousr]_|github_pat_|sk-|xox[a-z]?-|glpat-|AKIA|AIza|eyJ|hf_)"
                     r"[A-Za-z0-9_\-.]{8,}")
_LONGRUN = re.compile(r"(?<![A-Za-z0-9_\-])[A-Za-z0-9+/=]{32,}(?![A-Za-z0-9_\-])")
# A dot in the domain: id@zone stays. One match per run of address characters, group 1 set only for an address:
# linear, and it hides what `[L]+@domain` hid (that pattern rescanned a long run without an `@` from every character).
_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+(@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+)?")
# Only what is clearly a network address; a bare dotted word (GitHub.com, jira.work) is a label and stays.
_ADDR = re.compile(r"(?i)\b(?:\d{1,3}\.){3}\d{1,3}\b"
                   r"|(?<![0-9a-f:])(?:[0-9a-f]{0,4}:){2,7}[0-9a-f]{0,4}(?![0-9a-f:])"
                   r"|\b[a-z0-9_-]+://\S*|\bkeychain:\S*"
                   r"|\b[a-z0-9-]+(?:\.[a-z0-9-]+)*:\d{1,5}\b")


def _long_run(m):
    t = m.group(0)
    return "[secret]" if re.search(r"[A-Za-z]", t) and re.search(r"\d", t) else t


def clean(text, kind):
    """A short plain string: addresses and secret shapes made neutral words, then cut to the field's cap."""
    s = str(text if text is not None else "")
    try:
        from lotrlib.redact import scrub_text
        s = scrub_text(s)
    except Exception:                                          # noqa: BLE001 -- the local scrub still runs
        pass
    s = _EMAIL.sub(lambda m: "[identity]" if m.group(1) else m.group(0), s)
    s = _SECRET.sub("[secret]", s)
    s = _LONGRUN.sub(_long_run, s)
    s = _ADDR.sub("[address]", s)
    s = re.sub(r"[\x00-\x1f\x7f]+", " ", s).strip()
    return s[:CAPS[kind]]


def tile(state, figure, label):
    return {"state": state, "figure": clean(figure, "figure"), "label": clean(label, "label")}


def result(t, items=(), more=0):
    return {"schema": 1, "tile": t, "items": list(items), "more": int(more)}


def audit_counts(home):
    """-> ({connection id: calls}, cut) from the last AUDIT_TAIL bytes of <home>/state/audit.jsonl, or None when the
    log is missing, a link, not a regular file or unreadable. Only the `connection` field is read: no op, status,
    error text or digest leaves this function."""
    import stat
    path = os.path.join(str(home), "state", "audit.jsonl")
    try:
        lst = os.lstat(path)
        if stat.S_ISLNK(lst.st_mode) or getattr(lst, "st_file_attributes", 0) & 0x400:
            return None
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
                     | getattr(os, "O_BINARY", 0))
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None
        start = max(0, st.st_size - AUDIT_TAIL)
        os.lseek(fd, start, os.SEEK_SET)
        data, got = [], 0
        while got < AUDIT_TAIL:
            c = os.read(fd, AUDIT_TAIL - got)
            if not c:
                break
            data.append(c)
            got += len(c)
    except OSError:
        return None
    finally:
        os.close(fd)
    lines = b"".join(data).split(b"\n")
    if start > 0:
        lines = lines[1:]
    out = {}
    for ln in lines:
        if not ln or len(ln) > AUDIT_LINE_CAP:
            continue
        try:
            rec = json.loads(ln.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            continue
        cid = rec.get("connection") if isinstance(rec, dict) else None
        if isinstance(cid, str) and cid:
            out[cid] = out.get(cid, 0) + 1
    return out, start > 0


def _gateway_word(daemon):
    code = (daemon or {}).get("code")
    if code in ("daemon_unreachable", "no_front_door"):
        return "The LOTR gateway is not running"
    return "The LOTR gateway did not answer"


def build():
    import lotr_ui_page as page
    homes = page.gateway_homes()
    if not homes:
        return result(tile("none", "no gateway", "No LOTR gateway on this machine."))
    home = homes[0]
    which = " (first gateway)" if len(homes) > 1 else ""
    cfg = page._read_json(home / "gateway.json") or {}
    mode = cfg.get("mode") if cfg.get("mode") in ("local", "hub", "client", "hybrid") else "local"

    from lotrlib.registry import Registry
    try:
        reg = Registry.load(home / "registry.json")
    except Exception:                                          # noqa: BLE001 -- a registry problem is the gateway's
        reg = None
    if reg is None and mode != "client":
        return result(tile("attention", "gateway problem",
                           "LOTR's list of connections could not be read%s." % which))

    status, daemon = page.ask_status(home, mode)
    if mode == "client":
        return result(tile("information", "via a hub", "This machine reaches LOTR through a hub" + which + "."))
    if reg is None:
        return result(tile("attention", "gateway problem", "LOTR's list of connections could not be read%s." % which))

    rows = page.connection_rows(home, reg, status, daemon, mode)
    total = len(reg.connections)
    if not rows:
        return result(tile("none", "0 connections", "No connections yet%s." % which))

    items, unmapped, counts = [], False, {"ok": 0, "attention": 0, "unknown": 0}
    audit = audit_counts(home)
    for r in rows:
        word = r.get("state")
        mapped = STATE_MAP.get(word)
        if mapped is None:
            unmapped = True
            st, detail = "unknown", "State not recognised."
        else:
            st, detail = mapped
            if word == "connected" and r.get("last_ok"):
                detail = "Works. Last used %s." % r["last_ok"]
        counts[st] += 1
        if audit is not None:
            n = audit[0].get(r.get("id"), 0)
            detail += " %d call%s in the %s." % (n, "" if n == 1 else "s",
                                                 "audit log's newest 256 KB" if audit[1] else "audit log")
        items.append({"name": clean(r.get("name") or r.get("id"), "name"), "figure": clean(word or "unknown", "figure"),
                      "state": st, "detail": clean(detail, "detail")})
    figure = "%d connection%s" % (total, "" if total == 1 else "s")
    if status is None:
        t = tile("unknown", figure, "%s%s." % (_gateway_word(daemon), which))
    elif unmapped:
        t = tile("unknown", figure, "A connection has a state this page does not know%s." % which)
    else:
        bad = counts["attention"] + counts["unknown"]
        if bad:
            t = tile("attention", figure, "%d of %d need a look%s." % (bad, len(rows), which))
        else:
            t = tile("ok", figure, "All %d work%s." % (len(rows), which))
    return result(t, items[:MAX_ITEMS], max(0, total - min(len(items), MAX_ITEMS)))


def main():
    box = {}

    def work():
        try:
            box["d"] = build()
        except Exception as exc:                               # noqa: BLE001 -- never a traceback in the tile
            box["d"] = result(tile("unknown", "unknown", "LOTR could not be read (%s)." % type(exc).__name__))
    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.join(TOTAL_TIMEOUT)
    d = box.get("d") or result(tile("unknown", "unknown", "The LOTR gateway did not answer in time."))
    sys.stdout.write(json.dumps(d, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    os._exit(0)


if __name__ == "__main__":
    main()
