#!/usr/bin/env python3
"""gt_integrity_gate -- the check every hook makes about its own files before it runs
(0.21.0, `paranoid.signed_manifest`; request 2026-10-08-installed-code-integrity).

HOT PATH, so deliberately tiny: standard library only, nothing imported at module level but
os/sys/json, and with the group off the whole cost is a few stat() calls of the record and the sealed
marker in ~/.claude/golden-thread/integrity/ (absent = nothing to check, return).

WHAT IT CHECKS. install.sh (via gt_integrity.py) records every installed code file's SHA-256 in
integrity.json (signed with the unlock key when unlock is enrolled, else pinned -- weaker, and
said so) and, after the OS lock is applied, a stamp of each hooks-dir file in
integrity-stamps.json:

    [sha256, inode, size, mtime_ns, ctime_ns]

A hook calls check() with its own path. The files checked are that entry and the gt modules it
imports (a static list the sealing step worked out, in the stamps file). Each file is compared by
its stamp: a handful of stat() calls, no hashing -- microseconds. ctime is in the stamp because
nothing can set it: a write, a chmod or a rename always moves it, so a file edited and then
`touch -d`-ed back to its old mtime still shows. Only a stamp that DIFFERS costs a hash, and a
file that was merely touched (same bytes) then passes.

ON A MISMATCH
  guard   (kind "guard": the PreToolUse hooks)  FAILS CLOSED: a `deny` that names the file and
          the way out. The one deliberate exception to "a gt hook fails open", and only when the
          group is on.
  other   (kind "reporter")  fails LOUD: a systemMessage naming the file, and the hook does not
          run (code that does not match the record is not run to find out what it does).
Either way the process exits 0 with the JSON on stdout; it never prints "allow". A gate that
itself cannot run (no interpreter, a broken module) fails open like every gt hook -- the OS lock
and `gt_integrity.py verify` are the other layers.

TRIPPED AND UPDATING (0.23.0, design 27 P2). A mismatch also TRIPS: the first detector writes the latch
~/.claude/golden-thread/integrity-tripped.json (temp file then link(), a random 16-hex trip id) and starts a
detached alert. While the latch is there EVERY guard denies and every other gated hook does not run, whatever
its own files say, until the files are back to the sealed bytes and the owner clears it (gt_integrity.py
clear at the Mac, a reinstall, or one signed phone restore). While an install holds the tree
(integrity/txn.json) hooks refuse with "gt is being updated", except in the install's own descendants (their
environment carries the holder's nonce, whose sha256 is in txn.json): those get the ordinary check, never latched.
held() is stat-only. The gate only trips and
refuses: it never removes a latch or a txn and never re-locks (that is session start, the doctor and the
console). refuse_if_held(name) is the same check for daemons, MCP servers and scheduled jobs.

STATED LIMITS (design 27 section 3e). A process running as you can delete the latch (the next detector trips
again while a file still differs) or write one (every guard then denies until you clear it at the Mac; the
latch is a Bash-guard protected path, which only makes that visible), and can rewrite the command journal's
anchor. A release key pinned before anything was sealed is unauthenticated: the only anchor is the
fingerprint you compare with the README. A same-user process that also has your presence factor is out of
scope.

DESIGN LIMIT, stated plainly: this detects drift from the RECORD. An attacker who can rewrite the
record can bless a change; with the OS lock on that needs the unlock first (presence), and in
signed mode `gt_integrity.py verify` (run by the doctor and at session start) checks the record's
signature, which the per-hook path does not (it would cost milliseconds per hook).
"""
import json
import os
import sys

NAME = "integrity.json"
SEALED = "paranoid-sealed.json"
STAMPS = "integrity-stamps.json"
# 0.23.0 (design 27, P2): the meta files live in one locked subdirectory. The per-hook gate reads ONLY that place,
# exactly as the ten shell wrappers do (review F8c): a 0.22.x record at the old place is the upgrade window, which
# the install's own seal moves (gt_integrity.migrate_meta); gt_integrity's detectors read both places.
META = "integrity"
LATCH = "integrity-tripped.json"            # TRIPPED: beside the meta dir, never locked
TXN = "txn.json"                            # UPDATING: inside the meta dir, made by the install holder
RELAY_EXEMPT = ("gt_phone_relay",)          # refuse_if_held(): the relay's own entry keeps serving
ROUTE = ("python3 ~/.claude/golden-thread/hooks/gt_integrity.py verify   (what changed); then "
         "`gt_integrity.py restore` (puts the sealed bytes back) and `gt_integrity.py clear` at the Mac, "
         "or Restore from the paired phone; after a real upgrade, re-run install.sh")


def _gt_home():
    return os.path.join(os.path.expanduser("~"), ".claude", "golden-thread")


def _meta_file(gt, name):
    return os.path.join(gt, META, name)


def active(gt=None):
    """Is there a sealed record to check against? Two stat() calls. The sealed marker counts too: paranoid was
    turned on, so a MISSING integrity.json is tampering, not "nothing to check" (0.22.0, validation F3)."""
    gt = gt or _gt_home()
    m = os.path.join(gt, META)
    return os.path.exists(os.path.join(m, NAME)) or os.path.exists(os.path.join(m, SEALED))


def held(gt=None):
    """-> "tripped", "updating" or None. Called only after active(). Stat-only: it never opens the latch,
    the txn or the install holder's locked sidecar (design 27 L3). TRIPPED wins over UPDATING."""
    gt = gt or _gt_home()
    if os.path.exists(os.path.join(gt, LATCH)):
        return "tripped"
    if os.path.exists(os.path.join(gt, META, TXN)):
        return "updating"
    return None


LATCH_MAX_BYTES = 65536                     # a latch gt writes is a few KB; anything bigger is not read
PROBLEMS_MAX, PROBLEM_CHARS, PROBLEMS_TOTAL = 12, 300, 3600
# bidi embeddings/overrides/isolates, zero-width and invisible format characters (C0/C1 controls are by code point)
_INVISIBLE = frozenset("؜᠎​‌‍‎‏‪‫‬‭‮"
                       "⁠⁡⁢⁣⁤⁦⁧⁨⁩﻿")
_HEX = frozenset("0123456789abcdef")


def _clean(text, limit):
    """`text` with C0/C1 controls, bidi and zero-width characters removed, at most `limit` characters."""
    out = []
    for ch in str(text):
        o = ord(ch)
        if o < 0x20 or 0x7f <= o <= 0x9f or ch in _INVISIBLE:
            continue
        out.append(ch)
        if len(out) >= limit:
            break
    return "".join(out)


def read_latch(gt=None):
    """-> the latch {trip_id, problems, detector, count, ts}, or None when it cannot be read. The latch is never
    locked, so anything running as you can write it (review L1): the trip id comes back only when it is exactly 16
    lowercase hex (else None), the problems as at most 12 strings of 300 characters (3600 in all) with control,
    bidi and zero-width characters removed, the rest cleaned the same way. Whether gt is TRIPPED is held(), a stat
    of the file: a latch with a garbage id still holds every surface."""
    try:
        with open(os.path.join(gt or _gt_home(), LATCH), "rb") as fh:
            raw = fh.read(LATCH_MAX_BYTES + 1)
        if len(raw) > LATCH_MAX_BYTES:
            return {"schema": 1, "trip_id": None, "problems": ["the trip latch is oversized (over 64 KB: not read)"],
                    "count": 1, "detector": "", "ts": None}
        d = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(d, dict):
        return None
    tid = d.get("trip_id")
    tid = tid if isinstance(tid, str) and len(tid) == 16 and set(tid) <= _HEX else None
    probs, total = [], 0
    src = d.get("problems")
    for p in (src if isinstance(src, list) else [])[:PROBLEMS_MAX]:
        c = _clean(p, min(PROBLEM_CHARS, PROBLEMS_TOTAL - total))
        if not c:
            continue
        probs.append(c)
        total += len(c)
        if total >= PROBLEMS_TOTAL:
            break
    count = d.get("count")
    ts = d.get("ts")
    return {"schema": 1, "trip_id": tid, "problems": probs,
            "count": count if isinstance(count, int) and not isinstance(count, bool) and 0 <= count < 10 ** 9
            else len(probs),
            "detector": _clean(d.get("detector") or "", 64),
            "ts": ts if isinstance(ts, int) and not isinstance(ts, bool) and 0 <= ts < 10 ** 12 else None}


def _spawn_alert(gt, trip_id):
    """A detached `gt_integrity.py alert <trip_id>` (journal + notification), so the hook never waits on it."""
    if os.environ.get("GT_INTEGRITY_NO_ALERT") == "1":
        return
    import subprocess
    tool = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gt_integrity.py")
    if not os.path.isfile(tool):
        return
    kw = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
          "close_fds": True}
    if os.name == "nt":
        kw["creationflags"] = 0x00000008 | 0x00000200          # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    try:
        subprocess.Popen([sys.executable, tool, "alert", trip_id], **kw)
    except OSError:
        pass


def trip(gt, problems, detector="gate"):
    """Write the latch if there is none: a temp file, then link() to the latch name, so it is whole or absent
    and only the FIRST detector wins. -> (trip_id, first). Only the first detector alerts."""
    import secrets
    import time
    gt = gt or _gt_home()
    latch = os.path.join(gt, LATCH)
    tid = secrets.token_hex(8)
    body = {"schema": 1, "trip_id": tid, "problems": [str(p) for p in list(problems)[:12]],
            "count": len(problems), "detector": str(detector)[:64], "ts": int(time.time())}
    tmp = "%s.tmp.%d.%s" % (latch, os.getpid(), secrets.token_hex(4))
    first = False
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(body, sort_keys=True) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.link(tmp, latch)
            first = True
        except FileExistsError:
            first = False
        except OSError:
            # no hard links here (some file systems): O_EXCL still lets only the first detector win; a reader
            # can then see a half-written latch for a moment, which still reads as TRIPPED (review F8b)
            try:
                fd = os.open(latch, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o644)
            except FileExistsError:
                first = False
            else:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                    fh.write(json.dumps(body, sort_keys=True) + "\n")
                    fh.flush()
                    os.fsync(fh.fileno())
                first = True
    except OSError:
        return None, False
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    if first:
        _spawn_alert(gt, tid)
        return tid, True
    cur = read_latch(gt) or {}
    return cur.get("trip_id"), False


def refuse_if_held(name, gt=None):
    """For daemons, MCP servers and scheduled jobs at request entry: -> None to serve, else the refusal text.
    The phone relay's own entry is exempt (it carries the restore and the journal accept)."""
    if name in RELAY_EXEMPT:
        return None
    gt = gt or _gt_home()
    if not active(gt):
        return None
    h = held(gt)
    if h is None:
        return None
    if h == "updating":
        return "gt is being updated (an install holds it); %s refuses until it finishes" % name
    lt = read_latch(gt) or {}
    return ("gt is TRIPPED (trip %s): its installed code does not match the sealed record, so %s refuses. "
            "Route: %s" % (lt.get("trip_id") or "?", name, ROUTE))


def latch_fallback(name, gt=None):
    """Review C1: when the full check cannot run, a bare stat of the latch: refuse if it is there. Every surface
    that loads this module carries its own copy of this check for when the module itself cannot load."""
    try:
        if os.path.exists(os.path.join(gt or _gt_home(), LATCH)):
            return ("gt is TRIPPED (the integrity check could not run, and the trip latch is there), so %s refuses. "
                    "Route: %s" % (name, ROUTE))
    except Exception:                                      # noqa: BLE001
        pass
    return None


def _stamp(st):
    return [st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns]


def _sha(path):
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _names(stamps, rel):
    """The entry and everything it reaches: the modules, then their bytecode. The stamps file holds the
    DIRECT import graph (linear in the module count); the closure is walked here, over only the modules
    this entry reaches. A stamps file from before 0.22.0 holds the closure itself ("deps")."""
    graph = stamps.get("graph")
    if not isinstance(graph, dict):
        return [rel] + [d for d in (stamps.get("deps") or {}).get(rel, []) if d != rel]
    edges, pycs = graph.get("edges") or {}, graph.get("pycs") or {}
    seen, todo = {rel}, [rel]
    while todo:
        for d in edges.get(todo.pop(), ()):
            if d not in seen:
                seen.add(d)
                todo.append(d)
    return [rel] + sorted(d for d in seen if d != rel) + sorted(x for d in seen for x in pycs.get(d, []))


def verify_entry(entry, gt=None):
    """-> a list of 'file: what is wrong' for the entry file and the modules it imports ([] = clean)."""
    gt = gt or _gt_home()
    if not os.path.exists(_meta_file(gt, NAME)):
        return ["%s: missing (paranoid is on, so the record was deleted, not never written)" % NAME]
    try:
        with open(_meta_file(gt, STAMPS), encoding="utf-8") as fh:
            stamps = json.load(fh)
    except (OSError, ValueError):
        return ["%s: the integrity stamps are missing or unreadable (a sealed record exists "
                "without them)" % STAMPS]
    files = stamps.get("files") or {}
    rel = os.path.relpath(os.path.abspath(entry), gt).replace(os.sep, "/")
    names = _names(stamps, rel)
    if rel not in files:
        return ["%s: not in the sealed manifest (a hook file that was added after the seal)"
                % os.path.basename(entry)]
    problems = []
    for n in names:
        rec = files.get(n)
        if rec is None:
            problems.append("%s: not in the sealed manifest" % os.path.basename(n))
            continue
        path = os.path.join(gt, n)
        try:
            st = os.lstat(path)
        except OSError:
            problems.append("%s: missing" % os.path.basename(n))
            continue
        if rec[1:] == _stamp(st):
            continue
        try:
            same = _sha(path) == rec[0]
        except OSError:
            problems.append("%s: unreadable" % os.path.basename(n))
            continue
        if not same:
            problems.append("%s: changed since it was sealed (its fingerprint differs from the "
                            "manifest)" % os.path.basename(n))
    return problems


def _refusal(kind, entry, problems, held=None, trip_id=None):
    more = "" if len(problems) <= 4 else " (+%d more)" % (len(problems) - 4)
    if held == "updating":
        head = "gt is being updated (an install holds it), so %s did not run" % os.path.basename(entry)
        body = ("%s.\n  %s" % (head, "The action it guards is blocked until the update finishes."
                                if kind == "guard" else "It runs again when the update is done."))
    else:
        tag = (" -- gt is TRIPPED (trip %s)" % trip_id) if trip_id else ""
        body = ("INTEGRITY CHECK FAILED (gt paranoid.signed_manifest) for %s%s: %s%s.\n"
                "  %s\n  What to do: %s"
                % (os.path.basename(entry), tag, "; ".join(problems[:4]), more,
                   "This guard did not run, and the action it guards is blocked until the record "
                   "matches again and the trip is cleared." if kind == "guard"
                   else "This hook did not run.", ROUTE))
    if kind == "guard":
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                       "permissionDecisionReason": body}}
    return {"systemMessage": "gt: " + body.replace("\n  ", " ")}


def _holder_nonce_ok(gt):
    """In the UPDATING branch only: does this process carry the install holder's nonce (GT_INTEGRITY_HOLD_NONCE),
    whose sha256 is txn.json's `nonce_sha`? One small read of txn.json, only while an install runs."""
    nonce = os.environ.get("GT_INTEGRITY_HOLD_NONCE") or ""
    if not os.environ.get("GT_INTEGRITY_HOLD") or len(nonce) != 32:
        return False
    try:
        with open(os.path.join(gt, META, TXN), encoding="utf-8") as fh:
            want = (json.load(fh) or {}).get("nonce_sha")
    except (OSError, ValueError, AttributeError):
        return False
    if not isinstance(want, str):
        return False
    import hashlib
    import hmac
    return hmac.compare_digest(hashlib.sha256(nonce.encode("utf-8")).hexdigest(), want)


def decide(entry, kind="reporter", gt=None):
    """-> the refusal dict, or None to run. active() first; then held() (stat-only); then this entry's own
    files. A mismatch TRIPS (the latch) and refuses. The gate never heals: it never removes a latch or a txn
    and never re-locks anything."""
    gt = gt or _gt_home()
    if not active(gt):
        return None
    h = held(gt)
    if h == "updating":
        if not _holder_nonce_ok(gt):
            return _refusal(kind, entry, [], held="updating")
        # the install's OWN descendants (its post-install gate runs gt's hooks): checked against the record as
        # usual, refused on a mismatch, but never latched -- the holder judges the tree when the install ends. Only
        # a process whose environment carries the holder's nonce (txn.json holds its sha256) gets this branch; a
        # mismatching or absent nonce is treated as no holder (review H4).
        problems = verify_entry(entry, gt)
        return _refusal(kind, entry, problems) if problems else None
    if h == "tripped":
        lt = read_latch(gt) or {}
        probs = [str(p) for p in (lt.get("problems") or [])] or ["the latch is there but unreadable"]
        return _refusal(kind, entry, probs, held="tripped", trip_id=lt.get("trip_id"))
    problems = verify_entry(entry, gt)
    if not problems:
        return None
    try:
        tid, _first = trip(gt, problems, detector=os.path.basename(entry))
    except Exception:                                      # noqa: BLE001 -- the refusal stands without a latch (F8a)
        tid = None
    return _refusal(kind, entry, problems, held="tripped", trip_id=tid)


def job_guard(name, gt=None):
    """A scheduled job or a daemon's entry: while gt is TRIPPED or being updated, say why on stderr and stop
    (exit 0: a skipped run, not a failed one). Never raises; with integrity off it costs two stat() calls."""
    try:
        why = refuse_if_held(name, gt)
    except Exception:                                      # noqa: BLE001 -- review C1: never fail open on a latch
        why = latch_fallback(name, gt)
    if why:
        sys.stderr.write("gt: %s\n" % why)
        raise SystemExit(0)


def load_installed(home=None):
    """For a MODULE's code: the installed gate (~/.claude/golden-thread/hooks/gt_integrity_gate.py) loaded by path,
    or None when core is not installed there."""
    path = os.path.join(os.path.expanduser(home or "~"), ".claude", "golden-thread", "hooks", "gt_integrity_gate.py")
    if not os.path.isfile(path):
        return None
    import importlib.util
    spec = importlib.util.spec_from_file_location("gt_integrity_gate_installed", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def check(entry, kind="reporter", when=True, gt=None):
    """Called at the top of a hook. Returns when all is well (or the group is off); otherwise
    prints the refusal and exits 0. `when=False` is for a script that is only SOMETIMES a hook
    (gt_components.py check --hook vs gt_components.py apply, which is the repair route)."""
    if not when:
        return
    try:
        out = decide(entry, kind, gt)
    except Exception:                                      # noqa: BLE001 - fail open like every gt hook
        return
    if out is None:
        return
    sys.stdout.write(json.dumps(out) + "\n")
    sys.stdout.flush()
    raise SystemExit(0)


def main(argv=None):
    """Shell wrappers: `gt_integrity_gate.py check <guard|reporter> <hook file>` -> exit 0 clean,
    3 after printing a refusal (the wrapper then exits 0 without running the hook)."""
    a = list(sys.argv[1:] if argv is None else argv)
    if len(a) >= 3 and a[0] == "check":
        try:
            out = decide(a[2], a[1])
        except Exception:                                  # noqa: BLE001
            return 0
        if out is None:
            return 0
        sys.stdout.write(json.dumps(out) + "\n")
        return 3
    sys.stderr.write("usage: gt_integrity_gate.py check <guard|reporter> <hook file>\n")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
