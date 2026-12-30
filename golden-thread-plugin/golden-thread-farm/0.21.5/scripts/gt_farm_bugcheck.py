#!/usr/bin/env python3
"""gt_farm_bugcheck.py -- can this engine be trusted to review code? Sends a short diff, asks for bugs only, and
keeps the run history per engine in engine-bugcheck.json (beside engine-context.json).

Seven tests rotate (so five runs are five different tests): four with ONE planted bug, one longer diff with THREE
planted bugs (needs two), and two CLEAN controls (the right answer is `FINDINGS: none`; an engine that flags
clean code fails). A reply is graded on its FINDINGS: section only (the trace before it is not). A bug counts as found only when ONE finding names the function and gives a marker word for
it, so a stray keyword elsewhere in the reply does not pass.

Standing (the 5-run rule): none = never run; probation = fewer than 5 runs; qualified = 5+ runs and at least 3 of
the last 5 passed (4 for a harder or more important task); failed = fewer than that. Runs count only for the
same model, effort setting and host: change any of them and the engine is back to none. Real audit results
(the ladder's blind audits) can still refuse an engine that passes here.

This proves an engine can find a known bug in a short diff and stay quiet on clean code. It does not prove it
can execute a task.

  gt_farm_bugcheck.py ENGINE [ENGINE ...] --vault VAULT [--times N] [--max-tokens 8000] [--status]
Exit 0 all passed (or --status), 3 any run failed, 2 unknown engine."""
import argparse, json, os, re, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gt_farm_env  # noqa: E402 -- standard library only; first, before any other farm, core or gateway module
gt_farm_env.enter(__name__)  # a farm program closes its environment here (design 28 move 8); imported: no-op

NEEDED = 5
BAR = 3          # passes needed out of the last 5; IMPORTANT_BAR for a harder or more important task
IMPORTANT_BAR = 4
KEEP = 20
REAL_MIN = 3     # graded real audits before they count
SUITE = "v2"      # part of the signature: a new prompt or test set starts every engine over
_ALL_SIGS = object()
HEAD = """### TASK
Review this Python diff for correctness bugs only (crash, wrong result, missed edge case). First trace each
function on a small example input. Then end your reply with `FINDINGS:` followed by one paragraph per bug (the
function, the diff line, the input that triggers it, the wrong result), or with `FINDINGS: none` if there are no
bugs. Do not suggest style changes.

### INPUTS
"""
_MULTI = """+import time
+
+def parse_price(s):
+    \"\"\"'$1,234.50' -> 1234.5\"\"\"
+    return float(s.replace("$", "").replace(",", ""))
+
+def apply_discount(price, pct):
+    \"\"\"pct is a percentage: 10 means 10 percent off.\"\"\"
+    return price - price * pct
+
+def split_bill(total, people):
+    share = total // people
+    return [share] * people
+
+def is_expired(ts, ttl, now=None):
+    now = now or time.time()
+    return now - ts > ttl
+
+def top_n(items, n):
+    return sorted(items, reverse=True)[:n]
+
+def merge(a, b):
+    out = dict(a)
+    out.update(b)
+    return out
"""
# (name, kind, diff, targets [(function, markers)], needed)
VARIANTS = (
    ("page-drops-item", "bug", "+def page(items, size, n):\n+    start = n * size\n+    return items[start:start + size - 1]\n+\n+def label(n):\n+    return 'page %d' % (n + 1)\n",
     (("page", ("size - 1", "size-1", "drops the last", "last item", "one item", "off-by-one", "off by one")),), 1),
    ("mean-divisor", "bug", "+def mean(xs):\n+    return sum(xs) / (len(xs) - 1)\n+\n+def total(xs):\n+    return sum(xs)\n",
     (("mean", ("len(xs) - 1", "len(xs)-1", "- 1)", "n - 1", "n-1", "wrong divisor", "sample")),), 1),
    ("clean-1", "clean", "+def total(xs):\n+    return sum(xs)\n+\n+def first(xs):\n+    return xs[0] if xs else None\n+\n+def pairs(xs):\n+    return list(zip(xs, xs[1:]))\n", (), 0),
    ("three-bugs", "multi", _MULTI,
     (("apply_discount", ("pct", "100", "percent", "divid")),
      ("split_bill", ("//", "floor", "integer division", "cents", "remainder", "truncat", "zero")),
      ("is_expired", ("now or", "falsy", "now=0", "0 is", "zero", "epoch"))), 2),
    ("dedupe-inverted", "bug", "+def dedupe(xs):\n+    seen = set()\n+    return [x for x in xs if x in seen or seen.add(x)]\n+\n+def count(xs):\n+    return len(xs)\n",
     (("dedupe", ("x in seen", "duplicates", "inverted", "keeps only", "drops the first", "only the repeated")),), 1),
    ("clamp-swapped", "bug", "+def clamp(x, lo, hi):\n+    return max(hi, min(x, lo))\n+\n+def double(x):\n+    return x * 2\n",
     (("clamp", ("max(hi", "swapped", "reversed", "lo and hi", "always returns hi", "arguments")),), 1),
    ("clean-2", "clean", "+def clamp(x, lo, hi):\n+    return max(lo, min(x, hi))\n+\n+def label(n):\n+    return 'page %d' % (n + 1)\n+\n+def mean(xs):\n+    return sum(xs) / len(xs) if xs else 0.0\n", (), 0),
)
NONE_PHRASES = ("findings: none", "findings:none", "no bugs", "no issues", "no correctness", "no findings", "none found",
                "no problems", "no defects")



def _EG():
    import gt_farm_egress as EG                  # the one parser of an address (real_destination)
    return EG

def blocks(text):
    return [b for b in re.split(r"\n\s*\n|\n(?=\s*(?:\d+[.)]|[-*•]) )", text or "") if b.strip()]


def grade(variant, finish, text):
    """-> (ok, why) for one reply to one VARIANTS row."""
    _name, kind, _diff, targets, needed = variant
    t = (text or "").lower()
    if finish == "length":
        return False, "cut off at the token cap (finish=length)"
    if not t.strip():
        return False, "empty reply"
    i = t.rfind("findings:")
    if i < 0:
        return False, "no FINDINGS: section"
    section = (text or "")[i:]
    t = t[i:]
    if kind == "clean":
        if any(p in t for p in NONE_PHRASES) and len(t) < 400:
            return True, "stayed quiet on clean code"
        return False, "flagged a bug in clean code"
    bl = [b.lower() for b in blocks(section)]
    found = [fn for fn, marks in targets if any(fn in b and any(m in b for m in marks) for b in bl)]
    if len(found) >= needed:
        return True, "found %d of %d planted bug(s)" % (len(found), len(targets))
    return False, "found %d of %d planted bug(s), needed %d" % (len(found), len(targets), needed)


def path():
    return os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "farm", "engine-bugcheck.json")


def sig(engine):
    """What a standing is valid for: the model, the effort setting and the host. The effort is the row's own cell,
    else the one a signed manifest row's extras send (gt_farm_egress.signed_effort): the broker's engine has no effort
    cell, and its gate must read the record `gt_farm_bugcheck.py NAME` wrote from the services table row. None means
    the signed effort is unreadable and can never match a record."""
    EG = _EG()
    row = (engine or {}).get("manifest_row")
    if isinstance(row, dict) and not EG.is_local(engine):
        signed = EG.signed_effort(engine)
        if signed is None:
            return None
        effort = (engine or {}).get("effort")
        if effort and effort != signed:
            return None
        effort = signed
    else:
        effort = (engine or {}).get("effort")
        if not effort:
            effort = EG.signed_effort(engine)
        if effort is None:
            return None
    return "%s|%s|%s|%s" % ((engine or {}).get("model") or "", effort,
                            EG.url_host((engine or {}).get("base_url")), SUITE)


def load():
    try:
        with open(path()) as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def runs(name, data=None, sg=_ALL_SIGS):
    r = (data if data is not None else load()).get(name)
    # "HTTP 0" is the old refusal of a direct hosted send: nothing reached the model, so it is no result
    r = [x for x in r if isinstance(x, dict) and x.get("why") != "HTTP 0"] if isinstance(r, list) else []
    return r if sg is _ALL_SIGS else [x for x in r if sg is not None and x.get("sig") == sg]


def window_for(engine):
    """Runs that must be on file: the last NEEDED for a hosted engine, but EVERY test for a local one (it costs
    nothing, so a local engine is fully validated before it counts)."""
    return len(VARIANTS) if (engine or {}).get("local") else NEEDED


def passes(name, data=None, sg=_ALL_SIGS, window=NEEDED):
    """-> passes among the last `window` runs."""
    return sum(1 for x in runs(name, data, sg)[-window:] if x.get("ok"))


def standing(name, need=BAR, data=None, sg=_ALL_SIGS, window=NEEDED):
    """-> (none|probation|qualified|failed, number of runs). Under `window` runs an engine is on probation.
    From `window` runs on it is qualified when it passed at least `need` of its last NEEDED, scaled to the window
    (3 of 5 is 5 of 7, 4 of 5 is 6 of 7), else failed."""
    r = runs(name, data, sg)
    if not r:
        return "none", 0
    if len(r) < window:
        return "probation", len(r)
    return ("qualified" if passes(name, data, sg, window) >= -(-need * window // NEEDED) else "failed"), len(r)


def record(name, ok, why, extra):
    p = path(); os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p + ".lock", "w", newline="\n") as lk:                 # engines are checked in parallel: read-modify-write under a lock
        try:
            import fcntl
            fcntl.flock(lk, fcntl.LOCK_EX)
        except ImportError:                              # Windows: no flock; one writer at a time is the caller's job
            pass
        d = load()
        d[name] = (runs(name, d) + [{"ok": bool(ok), "why": why, "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **extra}])[-KEEP:]
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(d, fh, indent=1)
        os.replace(tmp, p)


def packet(v):
    """-> one planted-bug test as a farm packet (invented code only): how a hosted engine gets it, via the broker."""
    return HEAD + v[2].rstrip("\n") + "\n\n### RETURN CONTRACT\nEnd with `FINDINGS:` as the TASK says.\n"


def shipped_packets():
    return [packet(v) for v in VARIANTS]


def check(F, engine, max_tokens=8000):
    """One run, the next test in rotation; recorded. -> (ok, why)."""
    sg = sig(engine)
    if sg is None:
        return False, ("not checked: %s's effort cannot be read from its signed extras; nothing recorded"
                       % engine["name"])
    v = VARIANTS[len(runs(engine["name"], sg=sg)) % len(VARIANTS)]
    body = {"model": engine.get("model") or None, "temperature": 0, "max_tokens": max_tokens,
            "messages": [{"role": "user", "content": HEAD + v[2]}]}
    base = {"variant": v[0], "sig": sg, "effort": engine.get("effort") or ""}
    if getattr(F, "hosted_refusal", lambda e: "")(engine):          # only the broker sends to a hosted engine
        try:
            r = F.broker_send(packet(v), argparse.Namespace(timeout=600), prefix="bugcheck", engine=engine["name"])
        except F.BrokerHeld as h:
            return False, "held for the owner's approval (%s); nothing recorded" % h.pending_id
        if r.get("http") != 200:                                   # the send failed, not the model: never recorded
            return False, "%s; nothing recorded" % r.get("error")
        ok, why = grade(v, r.get("finish"), r.get("text"))
        record(engine["name"], ok, why, {**base, "finish": r.get("finish"), "completion_tokens": r.get("completion_tokens")})
        return ok, why
    try:
        code, r = F.post(engine, {k: x for k, x in body.items() if x is not None}, 300, F.load_key(engine))
    except Exception as e:                                         # noqa: BLE001 - a down engine is a miss, not a crash
        record(engine["name"], False, "unreachable: %s" % type(e).__name__, base)
        return False, "unreachable: %s" % type(e).__name__
    if code != 200:
        record(engine["name"], False, "HTTP %s" % code, base)
        return False, "HTTP %s" % code
    ch = (r.get("choices") or [{}])[0]
    ok, why = grade(v, ch.get("finish_reason"), (ch.get("message") or {}).get("content"))
    record(engine["name"], ok, why, {**base, "finish": ch.get("finish_reason"),
           "completion_tokens": (r.get("usage") or {}).get("completion_tokens")})
    return ok, why


def gate(F, engine, important=False, max_tokens=8000, real=None):
    """-> None to send, else the one refusal line. No record for this model, effort and host: check it now.
    Probation: one more run first (the send is its next test) until it has NEEDED runs. A failed run refuses this
    send; a standing below the bar refuses it. `real` = (passed, graded) real audits: REAL_MIN or more graded
    and a pass share below the bar's also refuse."""
    need = IMPORTANT_BAR if important else BAR
    name, sg = engine["name"], sig(engine)
    if sg is None:
        return ("not sent: %s's effort cannot be read from its signed extras; no bug check can be credited to it"
                % name)
    win = window_for(engine)
    st, n = standing(name, need, sg=sg, window=win)
    if st in ("none", "probation") and getattr(F, "hosted_refusal", lambda e: "")(engine):
        # this may be the broker itself judging a send: it never submits a test to itself
        return "not sent: %s has %d of %d bug checks on file; run `gt_farm_bugcheck.py %s`" % (name, n, win, name)
    if st in ("none", "probation"):
        ok, why = check(F, engine, max_tokens)
        if not ok:
            return "not sent: %s failed its bug check (%s); it has %d/%d runs on file" % (name, why, n + 1, win)
        st, n = standing(name, need, sg=sg, window=win)
    if st == "failed":
        return ("not sent: %s passed %d of its last %d bug checks, below the %d needed%s; rerun with "
                "`gt_farm_bugcheck.py %s --times %d`" % (name, passes(name, sg=sg, window=win), win, -(-need * win // NEEDED),
                                                           " for an important task" if important else "", name, win))
    if real and real[1] >= REAL_MIN and real[0] * NEEDED < need * real[1]:
        return "not sent: %s passed only %d of %d graded real audits, below %d in %d" % (name, real[0], real[1], need, NEEDED)
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(); ap.add_argument("engines", nargs="+"); ap.add_argument("--vault", required=True)
    ap.add_argument("--times", type=int, default=0, help="runs now (default: as many as the engine still needs: 5 hosted, all 7 tests local)"); ap.add_argument("--max-tokens", type=int, default=8000)
    ap.add_argument("--services"); ap.add_argument("--status", action="store_true")
    a = ap.parse_args(argv)
    import gt_farm_send as F
    bad = 0
    for n in a.engines:
        try:
            e = F.pick_engines(argparse.Namespace(base_url=None, service=n, services=a.services, pool=None), a.vault)[0]
        except SystemExit as ex:
            print(ex); return 2
        sg = sig(e)
        win = window_for(e)
        if a.status:
            print("%-24s %s (%d run(s), %d/%d passed)  real audits: %d/%d" % ((n, *standing(n, sg=sg, window=win), passes(n, sg=sg, window=win), win) + F.audited_outcomes(n)))
            continue
        for _ in range(a.times if a.times else max(1, win - len(runs(n, sg=sg)))):
            ok, why = check(F, e, a.max_tokens); bad += not ok
            print("%-24s %s  %s" % (n, "PASS" if ok else "FAIL", why))
        print("%-24s now %s (%d run(s), %d/%d passed)" % (n, *standing(n, sg=sg, window=win), passes(n, sg=sg, window=win), win))
    return 3 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
