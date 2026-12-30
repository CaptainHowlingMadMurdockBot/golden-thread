#!/usr/bin/env python3
"""gt_bridge_snapshot: the versioned SNAPSHOT the first Mac sends a Mission Control (MC) mobile client (the browser
page, later the iPhone app), and the checks a client applies to it and to the requests it may send back. No network,
no model, read only. The contract is help/mobile-contract.md; tests/fixtures/mobile/ holds the shared examples.

  gt_bridge_snapshot.py build [--now ISO] [--ttl SECONDS] [--drones FILE] [--approvals FILE] [--shapes-dir DIR]
  gt_bridge_snapshot.py validate FILE [--now ISO] [--shapes-dir DIR]
  gt_bridge_snapshot.py validate-request FILE [--now ISO]

`build` prints the canonical snapshot: the dashboard rows from gt_ui's status cache (ui/status-cache.json, read only;
gt_doctor is never run here), this Mac's long jobs (gt_job.read_jobs), each drone's last status (FILE: a JSON list of
{"endpoint", "at", "data"}, data being a runner status reply's JSON block) and the waiting approvals (FILE: a JSON list
of forward-shaped {req_id, drone, tool, summary, expires}). Rules:
  * named fields only: every section is rebuilt field by field from a whitelist; nothing is copied wholesale
  * every text field: control characters to spaces, invisible/format characters shown as <U+XXXX>, capped, then
    checked with gt_secret_shapes (on the text, on it with format characters removed and on its NFKC form); any
    finding hides the whole field. The canonical text is checked once more; a finding there refuses the build.
    No scrubber loadable: refused (fail closed)
  * an approval never carries the match number, the action hash or a command's output: id, drone, tool, the
    forward's summary, the 8-hex digest the out-of-band alert shows, expiry
  * every number is an integer; times are UTC `YYYY-MM-DDTHH:MM:SSZ`
  * canonical form: JSON, keys sorted, no whitespace, ASCII only (\\uXXXX escapes); `hash` = sha256 hex of the
    canonical form of the snapshot without `hash`
  * cap MAX_BYTES (200 KB) on the canonical form; over it, items are dropped from the END of lists in TRUNCATION_ORDER
    (first list first) until it fits, and `truncated` counts what each list lost
Exit codes: 0 ok (valid), 1 refused (the reasons are printed, one code per line), 2 usage error.
"""
import argparse, hashlib, importlib.util, json, os, re, sys, time, unicodedata

SCHEMA, SCHEMA_VERSION = "gt-mc-snapshot", 1
MAX_BYTES = 200 * 1024
TTL_DEFAULT, TTL_MAX = 15 * 60, 60 * 60
SKEW = 300                                   # a snapshot dated more than this ahead of the client's clock is refused
REQUEST_MAX = 4096                           # a request body, as the relay reads it (gt_bridge SEC_BODY_MAX)
HIDDEN = "[hidden credential]"              # fits the shortest text cap (20)

# Shapes shared with gt_bridge / gt_bridge_core / gt_job (a test checks they agree).
ENDPOINT_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,31}\Z")
UUID4 = r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
UUID4_RE = re.compile(UUID4 + r"\Z")
TOOL_RE = re.compile(r"[A-Za-z0-9_.:-]{1,100}\Z")
JOB_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
TIME_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")
DIGEST_RE = re.compile(r"[0-9a-f]{8}\Z")
HASH_RE = re.compile(r"[0-9a-f]{64}\Z")
DECISION_RE = re.compile(r"security-reply:(" + UUID4 + r")\Z")
PRESENCE_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,31}\Z")
B64U_RE = re.compile(r"[A-Za-z0-9_-]*\Z")
DIGEST_TAG = "gt-summary/1"

CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")
JOB_STATES = ("running", "done", "failed", "stalled")
CHECK_STATES = ("fail", "warn", "unknown", "skipped", "note", "ok")      # gt_doctor's; anything else reads unknown
INT_MAX = 2 ** 53 - 1                                                    # exact in every client's number type

# Caps: (items) per list and (characters) per text field.
CAP_CHECKS, CAP_JOBS, CAP_DRONES, CAP_SESSIONS, CAP_APPROVALS = 80, 20, 50, 20, 50
TEXT = {"why": 300, "check": 80, "summary": 300, "title": 80, "unit": 20, "runner": 20, "name": 60, "status": 20,
        "folder": 60, "approval_summary": 2000}
TRUNCATION_ORDER = ("drones.sessions", "drones.jobs", "dashboard.checks", "jobs", "drones", "approvals")

TOP_KEYS = frozenset(("schema", "schema_version", "generated_at", "expires_at", "dashboard", "jobs", "drones",
                      "approvals", "truncated", "hash"))
DASH_KEYS = frozenset(("as_of", "available", "why", "checks"))
CHECK_KEYS = frozenset(("check", "state", "summary"))
JOB_KEYS = frozenset(("id", "title", "state", "done", "total", "unit", "eta_seconds", "age_seconds"))
DRONE_KEYS = frozenset(("endpoint", "as_of", "runner", "requests_today", "daily_cap", "last_sync", "flagged_waiting",
                        "sessions", "jobs"))
SESSION_KEYS = frozenset(("name", "status", "age_s", "folder"))
APPROVAL_KEYS = frozenset(("req_id", "drone", "tool", "summary", "digest", "expires"))
DECISION_KEYS = frozenset(("v", "req_id", "decision", "match", "via", "presence", "proof"))
PROOF_KEYS = {"authenticatorData": 512, "clientDataJSON": 1024, "signature": 80}     # most bytes each, decoded


class Refused(Exception):
    """The snapshot cannot be built safely (no scrubber, or a credential shape survived)."""


# ---- the scrubber: gt core's gt_secret_shapes, loaded from one named folder, never from sys.path ----
_SHAPES = {}


def shapes_dir_default():
    return os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "hooks")


def load_shapes(shapes_dir=None):
    """gt_secret_shapes from `shapes_dir` (default: gt core's installed hooks folder) by file location; Refused when it
    is missing or does not load."""
    d = os.path.realpath(shapes_dir or shapes_dir_default())
    if d not in _SHAPES:
        path = os.path.join(d, "gt_secret_shapes.py")
        try:
            spec = importlib.util.spec_from_file_location("gt_secret_shapes_mc", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            mod.secret_findings("probe")
        except Exception as e:                       # noqa: BLE001 -- fail closed
            raise Refused(f"scanner-unavailable: gt_secret_shapes did not load from {d} ({type(e).__name__})")
        _SHAPES[d] = mod
    return _SHAPES[d]


def _is_format(ch):
    return unicodedata.category(ch) in ("Cf", "Co", "Cs", "Cn")     # zero-width, bidi, tag, private, unassigned


def shaped(shapes, s):
    """True when `s` holds a credential shape, looked for as written, with format characters removed, and NFKC."""
    bare = "".join(ch for ch in s if not _is_format(ch))
    return any(shapes.secret_findings(t) for t in {s, bare, unicodedata.normalize("NFKC", bare)})


def text(shapes, v, n):
    """A text field as a client may show it: one line, format characters visible, at most n characters, hidden whole
    when credential-shaped."""
    # Cut to n + 64 BEFORE the check: nothing past n is ever sent, the 64 keep a shape that straddles the cut whole
    # enough to be found, and the scan's cost stays bounded (gt_secret_shapes is quadratic on long runs of word
    # characters: about 0.13 s for 2000).
    s = CONTROL.sub(" ", ("" if v is None else str(v))[:n + 64])
    if shaped(shapes, s):
        return HIDDEN
    m = "".join(f"<U+{ord(ch):04X}>" if _is_format(ch) else ch for ch in s)
    m = m if len(m) <= n else m[:n - 1] + "…"
    return HIDDEN if m != s and shaped(shapes, m) else m


def integer(v, lo=0, hi=INT_MAX):
    """An integer in [lo, hi], or None. A float is cut toward zero; bool, NaN, inf and anything else are None."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    if isinstance(v, float) and not (v == v and abs(v) < 1e300):
        return None
    v = int(v)
    return v if lo <= v <= hi else None


def utc(epoch):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(epoch)))


def parse_utc(s):
    """`YYYY-MM-DDTHH:MM:SSZ` -> epoch seconds, else None."""
    if not (isinstance(s, str) and TIME_RE.match(s)):
        return None
    try:
        import calendar
        return calendar.timegm(time.strptime(s, "%Y-%m-%dT%H:%M:%SZ"))
    except (ValueError, OverflowError):
        return None


def as_time(v):
    """An epoch number or a UTC string (a fraction dropped) -> the canonical UTC string, else None."""
    if isinstance(v, str):
        m = re.match(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.\d{1,6})?Z\Z", v)
        return m.group(1) + "Z" if m and parse_utc(m.group(1) + "Z") is not None else None
    e = integer(v, 0, 253402300799)
    return utc(e) if e is not None else None


def canonical(doc):
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")


def content_hash(doc):
    return hashlib.sha256(canonical({k: v for k, v in doc.items() if k != "hash"})).hexdigest()


def digest(req_id, tool, summary):
    """The 8 hex an approval card shows beside the out-of-band alert's: gt_bridge.sec_digest over the forward's fields."""
    return hashlib.sha256("\n".join((DIGEST_TAG, req_id, tool, summary)).encode("utf-8")).hexdigest()[:8]


# ---- the sections, each rebuilt from named fields ----
def status_cache_path(home=None):
    return os.path.join(home or os.path.expanduser("~"), ".claude", "golden-thread", "ui", "status-cache.json")


def read_status_cache(home=None):
    """gt_ui's status cache (schema 1) as a dict, or None. Read only; a link, a big file or another shape is None."""
    p = status_cache_path(home)
    try:
        if os.path.islink(p) or os.path.getsize(p) > 4 * 1024 * 1024:
            return None
        with open(p, encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError, RecursionError):
        return None
    ok = isinstance(d, dict) and d.get("schema") == 1 and isinstance(d.get("sources"), dict)
    return d if ok else None


def dashboard_section(shapes, cache):
    doc = (cache or {}).get("sources", {}).get("doctor") if isinstance(cache, dict) else None
    if not isinstance(doc, dict):
        return {"as_of": None, "available": False, "why": "no status cache yet (the dashboard has not gathered)",
                "checks": []}
    rows = []
    for r in doc.get("checks") if isinstance(doc.get("checks"), list) else []:
        if not isinstance(r, dict) or not isinstance(r.get("check"), str):
            continue
        st = r.get("state") if r.get("state") in CHECK_STATES else "unknown"
        rows.append({"check": text(shapes, r["check"], TEXT["check"]), "state": st,
                     "summary": text(shapes, r.get("summary"), TEXT["summary"])})
    rows.sort(key=lambda r: CHECK_STATES.index(r["state"]))       # stable: attention first, then the doctor's order
    return {"as_of": as_time(doc.get("at")), "available": doc.get("ok") is True,
            "why": text(shapes, doc.get("why") or "", TEXT["why"]), "checks": rows[:CAP_CHECKS]}


def job_item(shapes, j):
    if not (isinstance(j, dict) and isinstance(j.get("id"), str) and JOB_ID_RE.match(j["id"])
            and j.get("state") in JOB_STATES):
        return None
    done, total, age = integer(j.get("done")), integer(j.get("total")), integer(j.get("age_seconds"))
    if done is None or total is None or age is None:
        return None
    return {"id": j["id"], "title": text(shapes, j.get("title") or "", TEXT["title"]), "state": j["state"],
            "done": done, "total": total, "unit": text(shapes, j.get("unit") or "", TEXT["unit"]),
            "eta_seconds": integer(j.get("eta_seconds")), "age_seconds": age}


def jobs_section(shapes, jobs):
    out = [x for x in (job_item(shapes, j) for j in jobs or []) if x]
    return out[:CAP_JOBS]                                          # gt_job's order: newest update first


def drone_item(shapes, d):
    if not (isinstance(d, dict) and isinstance(d.get("endpoint"), str) and ENDPOINT_RE.match(d["endpoint"])):
        return None
    data = d.get("data") if isinstance(d.get("data"), dict) else {}
    mac = data.get("mac") if isinstance(data.get("mac"), dict) else {}
    sessions = []
    for s in data.get("sessions") if isinstance(data.get("sessions"), list) else []:
        if isinstance(s, dict):
            sessions.append({"name": text(shapes, s.get("name") or "", TEXT["name"]),
                             "status": text(shapes, s.get("status") or "", TEXT["status"]),
                             "age_s": integer(s.get("age_s")), "folder": text(shapes, s.get("folder") or "", TEXT["folder"])})
    jobs = data.get("jobs") if isinstance(data.get("jobs"), list) else []
    return {"endpoint": d["endpoint"], "as_of": as_time(d.get("at")),
            "runner": text(shapes, mac.get("runner") or "", TEXT["runner"]),
            "requests_today": integer(mac.get("requests_today")), "daily_cap": integer(mac.get("daily_cap")),
            "last_sync": as_time(mac.get("last_sync")), "flagged_waiting": integer(mac.get("flagged_waiting")) or 0,
            "sessions": sessions[:CAP_SESSIONS], "jobs": jobs_section(shapes, jobs)}


def drones_section(shapes, drones):
    seen, out = set(), []
    for x in (drone_item(shapes, d) for d in drones or []):
        if x and x["endpoint"] not in seen:                         # the first entry per drone wins
            seen.add(x["endpoint"])
            out.append(x)
    return sorted(out, key=lambda x: x["endpoint"])[:CAP_DRONES]


def approvals_section(shapes, approvals, now):
    out, seen = [], set()
    for a in approvals or []:
        if not (isinstance(a, dict) and isinstance(a.get("req_id"), str) and UUID4_RE.match(a["req_id"])
                and isinstance(a.get("drone"), str) and ENDPOINT_RE.match(a["drone"])
                and isinstance(a.get("tool"), str) and TOOL_RE.match(a["tool"]) and isinstance(a.get("summary"), str)):
            continue
        exp = as_time(a.get("expires"))
        if exp is None or parse_utc(exp) <= now or a["req_id"] in seen:   # an expired request is no longer waiting
            continue
        seen.add(a["req_id"])
        summary = text(shapes, a["summary"], TEXT["approval_summary"])
        out.append({"req_id": a["req_id"], "drone": a["drone"], "tool": a["tool"], "summary": summary,
                    "digest": digest(a["req_id"], a["tool"], a["summary"]) if summary == a["summary"] else "withheld",
                    "expires": exp})
    return sorted(out, key=lambda x: (x["expires"], x["req_id"]))[:CAP_APPROVALS]


def _lists(doc, name):
    """The lists TRUNCATION_ORDER names, in the order items leave them (the last drone's first)."""
    if name == "drones.sessions":
        return [d["sessions"] for d in reversed(doc["drones"])]
    if name == "drones.jobs":
        return [d["jobs"] for d in reversed(doc["drones"])]
    if name == "dashboard.checks":
        return [doc["dashboard"]["checks"]]
    return [doc[name]]


def truncate(doc, cap=MAX_BYTES):
    """Drop items from the end of the lists in TRUNCATION_ORDER until the canonical form (hash included) fits."""
    hashed = len(',"hash":""') + 64
    size = len(canonical(doc)) + hashed
    while size > cap:
        est = size                                  # an estimate (an item and its comma); the real size decides
        for name in TRUNCATION_ORDER:
            for lst in _lists(doc, name):
                while lst and est > cap:
                    est -= len(canonical(lst.pop())) + 1
                    doc["truncated"][name] = doc["truncated"].get(name, 0) + 1
        if est > cap:                               # every list is empty and it still does not fit
            raise Refused("too-big: the snapshot does not fit even with every list empty")
        size = len(canonical(doc)) + hashed
    return doc


def build(now=None, ttl=TTL_DEFAULT, cache=None, jobs=None, drones=None, approvals=None, shapes_dir=None, cap=MAX_BYTES):
    """-> the snapshot dict, valid and hashed. Inputs are untrusted data; `cache` is gt_ui's status-cache dict."""
    shapes = load_shapes(shapes_dir)
    now = int(time.time() if now is None else now)
    ttl = integer(ttl, 1, TTL_MAX)
    if ttl is None:
        raise ValueError(f"ttl must be 1 to {TTL_MAX} seconds")
    doc = {"schema": SCHEMA, "schema_version": SCHEMA_VERSION, "generated_at": utc(now), "expires_at": utc(now + ttl),
           "dashboard": dashboard_section(shapes, cache), "jobs": jobs_section(shapes, jobs),
           "drones": drones_section(shapes, drones), "approvals": approvals_section(shapes, approvals, now),
           "truncated": {}}
    truncate(doc, cap)
    if shapes.secret_findings(canonical(doc).decode("ascii")):
        raise Refused("credential-shaped: a credential shape survived the field scrub; nothing is sent")
    doc["hash"] = content_hash(doc)
    return doc


# ---- validation (the client's checks; the builder's output passes them) ----
def _dup_free(pairs):
    d = {}
    for k, v in pairs:
        if k in d:
            raise ValueError("duplicate-key")
        d[k] = v
    return d


def _no_const(_):
    raise ValueError("not-a-number")


def parse(raw):
    """Bytes or text -> (object, None) or (None, reason code): at most MAX_BYTES, UTF-8, no duplicate keys, no NaN."""
    b = raw.encode("utf-8") if isinstance(raw, str) else raw
    if len(b) > MAX_BYTES:
        return None, "too-big"
    try:
        return json.loads(b.decode("utf-8"), object_pairs_hook=_dup_free, parse_constant=_no_const), None
    except ValueError as e:
        return None, "duplicate-key" if "duplicate-key" in str(e) else "not-json"
    except RecursionError:
        return None, "not-json"


def _int(v, lo=0, hi=INT_MAX):
    return isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi


def _str(v, n):
    return isinstance(v, str) and len(v) <= n and not CONTROL.search(v) and not any(_is_format(c) for c in v)


def _time_or_null(v):
    return v is None or parse_utc(v) is not None


def _keys(obj, keys, where, errs):
    if not isinstance(obj, dict):
        errs.append(f"bad-field:{where}")
        return False
    if set(obj) - keys:
        errs.append(f"unknown-key:{where}")
    if keys - set(obj):
        errs.append(f"missing-key:{where}")
    return set(obj) == keys


def _job_ok(j):
    return (JOB_ID_RE.match(j["id"]) if isinstance(j["id"], str) else False) and _str(j["title"], TEXT["title"]) \
        and j["state"] in JOB_STATES and _int(j["done"]) and _int(j["total"]) and _str(j["unit"], TEXT["unit"]) \
        and (j["eta_seconds"] is None or _int(j["eta_seconds"])) and _int(j["age_seconds"])


def validate(doc, now=None, shapes_dir=None):
    """-> [] when `doc` is a valid snapshot (and, with `now`, a live one), else the reason codes. With `shapes_dir`
    (or the default hooks folder present) the credential check runs too; a client without a port of the shapes skips
    only that check."""
    errs = []
    if not _keys(doc, TOP_KEYS, "snapshot", errs):
        return errs or ["bad-field:snapshot"]
    if doc["schema"] != SCHEMA:
        errs.append("wrong-schema")
    if not _int(doc["schema_version"], 0) or doc["schema_version"] != SCHEMA_VERSION:
        return errs + ["wrong-version"]
    g, e = parse_utc(doc["generated_at"]), parse_utc(doc["expires_at"])
    if g is None or e is None:
        return errs + ["bad-time"]
    if not 0 < e - g <= TTL_MAX:
        errs.append("bad-lifetime")
    if now is not None:
        if now >= e:
            errs.append("expired")
        if g > now + SKEW:
            errs.append("from-future")
    d = doc["dashboard"]
    if _keys(d, DASH_KEYS, "dashboard", errs):
        if not (_time_or_null(d["as_of"]) and isinstance(d["available"], bool) and _str(d["why"], TEXT["why"])
                and isinstance(d["checks"], list) and len(d["checks"]) <= CAP_CHECKS):
            errs.append("bad-field:dashboard")
        for i, c in enumerate(d["checks"] if isinstance(d["checks"], list) else []):
            if _keys(c, CHECK_KEYS, f"dashboard.checks[{i}]", errs) and not (
                    _str(c["check"], TEXT["check"]) and c["state"] in CHECK_STATES and _str(c["summary"], TEXT["summary"])):
                errs.append(f"bad-field:dashboard.checks[{i}]")
    for name, cap in (("jobs", CAP_JOBS), ("drones", CAP_DRONES), ("approvals", CAP_APPROVALS)):
        if not (isinstance(doc[name], list) and len(doc[name]) <= cap):
            errs.append(f"bad-field:{name}")
            doc = dict(doc, **{name: []})
    for i, j in enumerate(doc["jobs"]):
        if _keys(j, JOB_KEYS, f"jobs[{i}]", errs) and not _job_ok(j):
            errs.append(f"bad-field:jobs[{i}]")
    for i, x in enumerate(doc["drones"]):
        w = f"drones[{i}]"
        if not _keys(x, DRONE_KEYS, w, errs):
            continue
        if not (isinstance(x["endpoint"], str) and ENDPOINT_RE.match(x["endpoint"]) and _time_or_null(x["as_of"])
                and _str(x["runner"], TEXT["runner"]) and (x["requests_today"] is None or _int(x["requests_today"]))
                and (x["daily_cap"] is None or _int(x["daily_cap"])) and _time_or_null(x["last_sync"])
                and _int(x["flagged_waiting"]) and isinstance(x["sessions"], list) and len(x["sessions"]) <= CAP_SESSIONS
                and isinstance(x["jobs"], list) and len(x["jobs"]) <= CAP_JOBS):
            errs.append(f"bad-field:{w}")
            continue
        for k, s in enumerate(x["sessions"]):
            if _keys(s, SESSION_KEYS, f"{w}.sessions[{k}]", errs) and not (
                    _str(s["name"], TEXT["name"]) and _str(s["status"], TEXT["status"])
                    and (s["age_s"] is None or _int(s["age_s"])) and _str(s["folder"], TEXT["folder"])):
                errs.append(f"bad-field:{w}.sessions[{k}]")
        for k, j in enumerate(x["jobs"]):
            if _keys(j, JOB_KEYS, f"{w}.jobs[{k}]", errs) and not _job_ok(j):
                errs.append(f"bad-field:{w}.jobs[{k}]")
    for i, a in enumerate(doc["approvals"]):
        if _keys(a, APPROVAL_KEYS, f"approvals[{i}]", errs) and not (
                isinstance(a["req_id"], str) and UUID4_RE.match(a["req_id"]) and isinstance(a["drone"], str)
                and ENDPOINT_RE.match(a["drone"]) and isinstance(a["tool"], str) and TOOL_RE.match(a["tool"])
                and _str(a["summary"], TEXT["approval_summary"])
                and (a["digest"] == "withheld" or isinstance(a["digest"], str) and DIGEST_RE.match(a["digest"]))
                and parse_utc(a["expires"]) is not None):
            errs.append(f"bad-field:approvals[{i}]")
    t = doc["truncated"]
    if not (isinstance(t, dict) and set(t) <= set(TRUNCATION_ORDER) and all(_int(v, 1) for v in t.values())):
        errs.append("bad-field:truncated")
    if errs:
        return errs
    if len(canonical(doc)) > MAX_BYTES:
        errs.append("too-big")
    if not (isinstance(doc["hash"], str) and HASH_RE.match(doc["hash"]) and doc["hash"] == content_hash(doc)):
        errs.append("hash-mismatch")
    if shapes_dir is not False:
        try:
            shapes = load_shapes(shapes_dir)
            if shapes.secret_findings(canonical(doc).decode("ascii")) or any(
                    shaped(shapes, s) for s in _strings(doc)):
                errs.append("credential-shaped")
        except Refused:
            errs.append("scanner-unavailable")
    return errs


def _strings(v):
    if isinstance(v, str):
        yield v
    elif isinstance(v, dict):
        for x in v.values():
            yield from _strings(x)
    elif isinstance(v, list):
        for x in v:
            yield from _strings(x)


def validate_bytes(raw, now=None, shapes_dir=None):
    doc, why = parse(raw)
    return [why] if why else validate(doc, now, shapes_dir)


# ---- requests a client may send ----
def _b64u_ok(s, most):
    if not (isinstance(s, str) and B64U_RE.match(s)) or len(s) % 4 == 1 or len(s) > (most * 4 + 2) // 3:
        return False
    import base64
    b = base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii") == s


def validate_request(req):
    """-> (kind, []) for a well-formed request, else (kind or None, reason codes). `req` is
    {"sender": <the client's endpoint id>, "subject": <mail subject>, "body": <the body text>}: what the client seals.
    Kinds: status-refresh, deny, approve. The relay (gt_bridge sec_decision_parse / sec_relay) is the authority; this is
    the same shape check, so a client can test before it sends."""
    if not (isinstance(req, dict) and set(req) == {"sender", "subject", "body"}):
        return None, ["bad-request"]
    sender, subject, body = req["sender"], req["subject"], req["body"]
    if not (isinstance(sender, str) and ENDPOINT_RE.match(sender)) or not isinstance(subject, str) \
            or not isinstance(body, str):
        return None, ["bad-request"]
    if len(body.encode("utf-8", "replace")) > REQUEST_MAX:
        return None, ["too-big"]
    if subject == "status":
        return "status-refresh", [] if body == "status" else ["bad-body"]
    m = DECISION_RE.match(subject)
    if not m:
        return None, ["unknown-subject"]
    try:
        d = json.loads(body, object_pairs_hook=_dup_free, parse_constant=_no_const)
    except ValueError as e:
        return None, ["duplicate-key" if "duplicate-key" in str(e) else "not-json"]
    except RecursionError:
        return None, ["not-json"]
    if not isinstance(d, dict):
        return None, ["not-json"]
    kind = {"allow": "approve", "deny": "deny"}.get(d.get("decision")) if isinstance(d.get("decision"), str) else None
    if set(d) - DECISION_KEYS:
        return kind, ["unknown-key"]
    if DECISION_KEYS - set(d):
        return kind, ["missing-key"]
    if not _int(d["v"], 0) or d["v"] != 1:
        return kind, ["wrong-version"]
    if d["req_id"] != m.group(1):
        return kind, ["req-id-mismatch"]
    if kind is None:
        return None, ["bad-decision"]
    if d["via"] != "endpoint:" + sender:
        return kind, ["via-mismatch"]
    if not (isinstance(d["presence"], str) and PRESENCE_RE.match(d["presence"])):
        return kind, ["bad-presence"]
    if kind == "deny":
        return kind, [] if d["match"] is None and d["proof"] is None else ["deny-carries-match-or-proof"]
    if d["proof"] is None:
        return kind, ["page-allow-needs-passkey-proof"]
    if not _int(d["match"], 0, 99):
        return kind, ["bad-match"]
    if d["presence"] != "passkey":
        return kind, ["bad-presence"]
    p = d["proof"]
    if not (isinstance(p, dict) and set(p) == set(PROOF_KEYS) and all(_b64u_ok(p[k], n) for k, n in PROOF_KEYS.items())):
        return kind, ["bad-proof"]
    return kind, []


# ---- CLI ----
def _read_json_file(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _now(a):
    if a.now is None:
        return None
    n = parse_utc(a.now)
    if n is None:
        sys.exit("gt_bridge_snapshot: --now is not YYYY-MM-DDTHH:MM:SSZ")
    return n


def main(argv=None):
    p = argparse.ArgumentParser(prog="gt_bridge_snapshot.py", description=__doc__.split("\n")[0])
    s = p.add_subparsers(dest="cmd", required=True)
    b = s.add_parser("build")
    b.add_argument("--now"), b.add_argument("--ttl", type=int, default=TTL_DEFAULT)
    b.add_argument("--drones"), b.add_argument("--approvals"), b.add_argument("--shapes-dir")
    v = s.add_parser("validate")
    v.add_argument("file"), v.add_argument("--now"), v.add_argument("--shapes-dir")
    r = s.add_parser("validate-request")
    r.add_argument("file"), r.add_argument("--now")
    a = p.parse_args(argv)
    try:
        if a.cmd == "build":
            import gt_job
            doc = build(now=_now(a), ttl=a.ttl, cache=read_status_cache(), jobs=gt_job.read_jobs(),
                        drones=_read_json_file(a.drones) if a.drones else [],
                        approvals=_read_json_file(a.approvals) if a.approvals else [], shapes_dir=a.shapes_dir)
            sys.stdout.write(canonical(doc).decode("ascii") + "\n")
            return 0
        if a.cmd == "validate":
            with open(a.file, "rb") as fh:
                errs = validate_bytes(fh.read(MAX_BYTES + 1), _now(a) or time.time(), a.shapes_dir)
        else:
            kind, errs = validate_request(_read_json_file(a.file))
            print(kind or "unknown")
    except Refused as e:
        print(str(e), file=sys.stderr)
        return 1
    except (OSError, ValueError) as e:
        print(f"gt_bridge_snapshot: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    print("\n".join(errs) if errs else "ok")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    sys.exit(main())
