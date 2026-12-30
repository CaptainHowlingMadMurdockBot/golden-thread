#!/usr/bin/env python3
"""gt_farm_ladder.py -- the pure half of ladder mode (no network): the task-class table, the
checks that FILTER a reply, and the per-class report. `gt_farm_send.py ladder`
does the sending; this module reads each class's bar and says whether a reply is good enough
to stop. It is imported by gt_farm_send.py and has no command line of its own.

THE LADDER. The engines of a class are ordered by quality and price (gt_farm_next.ladder); a packet gets at most
MAX_TRIES farm answers, one per model, and then the session's own Claude, which is not sent to from here.

THE TASK-CLASS TABLE (`farm-ladder.tsv`, tab-separated, one row per class):

    task_class  bar  check  audit_rate  public

`bar` (0 to 1) is the quality an engine needs to take the class (gt_farm_next); `-` or blank: 0.90 for the checks
quote and log-lines, else 0.80.
`pick` (optional column): `sampled` opts the class into DART's grades (gt_farm_next SAMPLED PICK: tested build
attempts, gt_farm_grades), and only with a bar written in the row and the `tests-pass` check; `-`, blank or `ladder`:
today's ladder over calibration and the usage ledger.

`check` is one of the names in CHECKS. `audit_rate` is the share of ACCEPTED results marked for
a blind Claude audit ("-" or blank: the `farm_audit_rate` setting, default 0.2). `public` (optional
column, default no) says material of this class may be sent to a hosted engine when the packet also clears
the Releasable gate. DATA LEVELS (2026-11-13): an optional `max_level` column (L0, L1, L2 or `-`) is the
highest data level the class takes on a hosted engine (see gt_farm_levels.py); without it, `public: yes` reads as
L1 and `public: no` as no hosted level. `max_level` `-` (or blank) means "not stated: read the `public`
column", so `-` with `public: yes` is L1 and `-` with `public: no` is no hosted level. `public: no` means no
hosted level whatever `max_level` says. A row's `public` is
then "has a hosted level". The built-in default is DEFAULT_TABLE; `<vault>/farm-ladder.tsv` or
`--ladder-table FILE` overrides it. A class the table does not name uses its `default` row.
UNTRUSTED ENGINES (DART draft 5 default 6): an optional `untrusted` column (yes, no; `-` or blank = no) says an
engine the owner has not marked trusted may take work of this class. A table without the column, and a class the
table does not name (whatever its `default` row says), read no. The broker and the send routes both enforce it
(gt_farm_hostgate.clearance).
SECOND AND THIRD OPINIONS (design 21 piece 5): an optional `opinions` column (1 to 5, `-` or blank = 1) asks for
that many engines on different hosts, of different makers (DART's spread), to answer each packet of the class;
`gt_farm_send.py ladder` compares them (opinions_agreement) and sends the packet to the paid model when they disagree
or one is missing.

CHECKS FILTER, THEY DO NOT FAIL. A check gets the packet and the parsed reply and returns the
reply with what is wrong REMOVED, plus a verdict on what is left: the quote check drops quotes
that are not in the material and passes when at least three remain; the log check drops problems
whose cited lines do not exist. An empty answer is a failure unless the packet says results may be
empty. Every check ships with a test against known-good and known-bad output
(tests/test_farm_ladder.py).

THE AUDIT LOOP. A sampled accepted result carries `audit: pending` in the savings ledger. A Claude subagent grades
it blind and `gt_farm_send.py audit-result KEY pass|fail` records the verdict; a failed audit counts that job as a
fail in the engine's quality (gt_farm_next). Nothing else is stored.
"""
import datetime
import json
import os
import re

CHECK_NAMES = ("quote", "log-lines", "schema", "tests-pass", "diff-scope", "media-file")
DEFAULT_AUDIT_RATE = 0.2
MAX_TRIES = 3                # farm answers one packet may get, one per model; then Claude
BARS = {"quote": 0.90, "log-lines": 0.90}    # the quality bar by the class's check, when the table states none
DEFAULT_BAR = 0.80
MAX_OPINIONS = 5             # design 21 piece 5: a class asks for at most this many engines' answers to one packet
AGREE_BAR = 0.5              # two answers agree when what they are compared on overlaps at least this much (Jaccard)

DEFAULT_TABLE = (
    "task_class\tbar\tcheck\taudit_rate\tpublic\tuntrusted\n"
    "log-triage\t0.90\tlog-lines\t-\tno\tyes\n"
    "quote-extract\t0.90\tquote\t-\tno\tyes\n"
    "extract\t0.80\tschema\t-\tno\tyes\n"
    "classify\t0.80\tschema\t-\tno\tyes\n"
    "draft\t0.80\tschema\t-\tno\tno\n"
    "inline-reasoning\t0.80\tschema\t0.1\tno\tno\n"
    "generalize\t0.80\tschema\t-\tno\tno\n"
    "agent-code\t0.80\ttests-pass\t0.2\tno\tno\n"
    "security-leads\t0.80\tschema\t-\tyes\tno\n"
    "review\t0.80\tschema\t0.2\tyes\tno\n"
    "image-gen\t0.80\tmedia-file\t-\tyes\tno\n"
    "audio-gen\t0.80\tmedia-file\t-\tyes\tno\n"
    "video-gen\t0.80\tmedia-file\t-\tyes\tno\n"
    "default\t0.80\tschema\t-\tno\tno\n")


def farm_dir():
    return os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "farm")


def runs_path():
    return os.path.join(farm_dir(), "ladder-runs.jsonl")


def _truthy(v):
    return str(v or "").strip().lower() in ("yes", "y", "true", "on", "1")


# ---- the task-class table ---------------------------------------------------------------

def parse_table(text):
    """-> {task_class: row}. Raises ValueError listing every bad row."""
    rows, problems, header = {}, [], None
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        cells = [c.strip() for c in line.split("\t")]
        if header is None:
            header = [re.sub(r"[\s-]+", "_", c.lower()) for c in cells]
            if "task_class" not in header:
                problems.append("line %d: the first row must be the header (task_class, "
                                "bar, check, audit_rate[, public])" % n)
                break
            continue
        d = dict(zip(header, cells))
        cls = d.get("task_class", "").lower()
        if not cls:
            problems.append("line %d: no task_class" % n)
            continue
        check = d.get("check", "").lower() or "schema"
        if check not in CHECK_NAMES:
            problems.append("line %d (%s): unknown check %r (known: %s)"
                            % (n, cls, check, ", ".join(CHECK_NAMES)))
            continue
        raw = d.get("bar", "")
        bar_set = raw not in ("", "-")
        try:
            bar = BARS.get(check, DEFAULT_BAR) if not bar_set else float(raw)
            if not 0.0 <= bar <= 1.0:
                raise ValueError
        except ValueError:
            problems.append("line %d (%s): bar must be 0-1 or '-', got %r" % (n, cls, raw))
            continue
        rate = None
        raw = d.get("audit_rate", "")
        if raw not in ("", "-"):
            try:
                rate = float(raw)
                if not 0.0 <= rate <= 1.0:
                    raise ValueError
            except ValueError:
                problems.append("line %d (%s): audit_rate must be 0-1 or '-', got %r" % (n, cls, raw))
                continue
        # data levels (2026-11-13): `max_level` (L0-L2) is the highest level this class takes on a hosted engine;
        # an older table without it reads public yes -> L1, no -> none. `public` stays "has a hosted level".
        # no table opens L3, L4, L5 or L6 (gt_farm_levels.LOCAL_ONLY): L4, L5 and L6 are not values here, and L3 (accepted as
        # it always was) still takes no L3 packet to a hosted engine
        lvl = (d.get("max_level") or "").strip().upper()
        if lvl not in ("", "-", "NONE", "NO") and lvl not in ("L0", "L1", "L2", "L3"):
            problems.append("line %d (%s): max_level must be L0, L1, L2, L3 or '-', got %r" % (n, cls, d.get("max_level")))
            continue
        maxl = lvl if lvl in ("L0", "L1", "L2", "L3") else ("L1" if _truthy(d.get("public")) else None)
        if (d.get("public") or "").strip() not in ("", "-") and not _truthy(d.get("public")):
            maxl = None                             # the stricter cell wins: `public no` beats a max_level left behind
        # design 21 piece 5: `opinions` (optional column, 1 to MAX_OPINIONS, `-` or blank = 1) is how many engines, on
        # different hosts and of different makers, answer one packet of this class; 2 or more compares them
        raw_op = (d.get("opinions") or "").strip()
        if raw_op in ("", "-"):
            ops = 1
        else:
            try:
                ops = int(raw_op)
                if not 1 <= ops <= MAX_OPINIONS:
                    raise ValueError
            except ValueError:
                problems.append("line %d (%s): opinions must be 1-%d or '-', got %r" % (n, cls, MAX_OPINIONS, raw_op))
                continue
        # DART grades (2026-11-29): an optional `pick` column; `sampled` makes the class's pick read only the broker's
        # grades (gt_farm_grades) with a sampled draw; `-`, blank or `ladder` keeps today's rule. The owner opts in.
        pk = (d.get("pick") or "").strip().lower()
        if pk not in ("", "-", "ladder", "sampled"):
            problems.append("line %d (%s): pick must be sampled, ladder or '-', got %r" % (n, cls, d.get("pick")))
            continue
        # `untrusted` (optional column, default no): may an engine not marked trusted take this class. Only the words
        # shown: a looser reading (true, 1, on) would open work on a cell the owner did not mean
        raw_un = (d.get("untrusted") or "").strip().lower()
        if raw_un not in ("", "-", "yes", "no"):
            problems.append("line %d (%s): untrusted must be yes, no or '-', got %r" % (n, cls, d.get("untrusted")))
            continue
        rows[cls] = {"task_class": cls, "bar": bar, "check": check, "audit_rate": rate,
                     "public": maxl is not None, "max_level": maxl, "opinions": ops,
                     "pick": "sampled" if pk == "sampled" else "ladder", "bar_set": bar_set,
                     "untrusted": raw_un == "yes"}
    if header is None:
        problems.append("the table is empty")
    if problems:
        raise ValueError("; ".join(problems))
    return rows


def load_table(explicit, vault):
    """-> (rows, where). --ladder-table FILE, else <vault>/farm-ladder.tsv, else the built-in."""
    path = None
    if explicit:
        path = os.path.expanduser(explicit)
    elif vault and os.path.isfile(os.path.join(vault, "farm-ladder.tsv")):
        path = os.path.join(vault, "farm-ladder.tsv")
    if path is None:
        return parse_table(DEFAULT_TABLE), "built-in default"
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    return parse_table(text), path


def class_row(table, cls):
    """-> (row, used_default). A class the table does not name takes its `default` row."""
    key = (cls or "").strip().lower()
    if key in table:
        return table[key], False
    d = table.get("default") or {"task_class": "default", "bar": DEFAULT_BAR, "check": "schema",
                                 "audit_rate": None, "public": False, "max_level": None, "opinions": 1,
                                 "pick": "ladder", "bar_set": False}
    return dict(d, task_class=key or "default", untrusted=False), True   # never open by the default row


# ---- the run log (one line per ladder run, for the escalation rate) -----------------------

def append_run(rec):
    os.makedirs(farm_dir(), exist_ok=True)
    with open(runs_path(), "a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(rec, sort_keys=True, separators=(",", ":")) + "\n")


def read_runs(days):
    since = (datetime.datetime.now(datetime.timezone.utc)
             - datetime.timedelta(days=days)).strftime("%Y-%m-%d")
    out = []
    try:
        with open(runs_path(), encoding="utf-8") as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict) and str(r.get("ts", ""))[:10] >= since:
                    out.append(r)
    except OSError:
        pass
    return out


def class_report(farm_lines, runs):
    """-> {task_class: figures}: runs, escalated past the first engine, sent on to Claude, audits graded, audits
    passed."""
    rep = {}

    def slot(c):
        return rep.setdefault(c, {"runs": 0, "escalated": 0, "to_claude": 0, "audits": 0,
                                  "audit_pass": 0, "pending": 0})
    for r in runs:
        s = slot(str(r.get("task_class") or "default"))
        s["runs"] += 1
        s["escalated"] += 1 if int(r.get("attempts", 0) or 0) > 1 else 0
        s["to_claude"] += 0 if r.get("accepted") else 1
    for e in farm_lines:
        if not e.get("ladder") or not e.get("task_class"):
            continue
        a = e.get("audit")
        if a not in ("pending", "pass", "fail"):
            continue
        s = slot(str(e["task_class"]))
        if a == "pending":
            s["pending"] += 1
        else:
            s["audits"] += 1
            s["audit_pass"] += 1 if a == "pass" else 0
    for s in rep.values():
        s["escalation_rate"] = round(s["escalated"] / s["runs"], 3) if s["runs"] else None
        s["audit_pass_rate"] = round(s["audit_pass"] / s["audits"], 3) if s["audits"] else None
    return rep


# ---- reading a reply ---------------------------------------------------------------------

def parse_text_contract(t):
    """A FINDINGS:/GAPS: text block -> the same dict the JSON contract gives, or None."""
    # [^\S\n] is whitespace within the line: `^\s*` rescans a run of blank lines from every one of them
    m = re.search(r"^[^\S\n]*GAPS:", t, re.M)
    if not (re.search(r"^[^\S\n]*FINDINGS:", t, re.M) and m):
        return None
    head, tail = t[:m.start()], t[m.end():]
    findings, cur = [], None
    for line in head.splitlines():
        mm = re.match(r"\s*(?:-\s*)?(claim|source|confidence):\s*(.*)$", line)
        if not mm:
            continue
        k, v = mm.group(1), mm.group(2).strip()
        if k == "claim":
            cur = {"claim": v, "source": "NONE", "confidence": "low"}
            findings.append(cur)
        elif cur is not None:
            cur[k] = v
    gaps = [g.strip() for g in re.findall(r"^[^\S\n]*-\s*(.+)$", tail, re.M) if g.strip()]
    return {"findings": findings, "gaps": gaps}


# A reply is walked recursively later (copied, unscrubbed), and a real one is only a few levels deep.
MAX_REPLY_DEPTH = 64
_TOO_DEEP = "the reply's JSON is nested too deeply"


def _too_deep(obj):
    stack = [(obj, 1)]
    while stack:
        v, depth = stack.pop()
        if isinstance(v, (dict, list)):
            if depth > MAX_REPLY_DEPTH:
                return True
            stack.extend((x, depth + 1) for x in (v.values() if isinstance(v, dict) else v))
    return False


# int() of a long digit string takes quadratic time, and not every Python limits it (this is 3.11's default limit)
MAX_INT_DIGITS = 4300


def parse_int(s):
    """json's parse_int for an engine's reply: raises on an integer over MAX_INT_DIGITS digits."""
    if len(s.lstrip("-")) > MAX_INT_DIGITS:
        raise ValueError("an integer in the reply is too long")
    return int(s)


def parse_reply(text):
    """-> (obj, how) or (None, why). The reply as a dict: JSON (fenced or not), else the
    FINDINGS:/GAPS: text contract."""
    t = (text or "").strip()
    if t.startswith("```"):
        t = re.sub(r"^```[a-z]*\n|\n```$", "", t).strip()
    try:
        obj = json.loads(t, parse_int=parse_int)
        if isinstance(obj, dict):
            return (None, _TOO_DEEP) if _too_deep(obj) else (obj, "JSON")
        return None, "the reply is JSON but not an object"
    except RecursionError:
        return None, _TOO_DEEP
    except ValueError:
        pass
    s, e = t.find("{"), t.rfind("}")
    if 0 <= s < e:
        try:
            obj = json.loads(t[s:e + 1], parse_int=parse_int)
            if isinstance(obj, dict):
                return (None, _TOO_DEEP) if _too_deep(obj) else (obj, "JSON (extracted from prose)")
        except RecursionError:
            return None, _TOO_DEEP
        except ValueError:
            pass
    obj = parse_text_contract(t)
    if obj is not None:
        return obj, "text contract"
    return None, "the reply is neither a JSON object nor a FINDINGS:/GAPS: block"


# ---- the packet --------------------------------------------------------------------------

def inputs_text(body):
    """The material: everything between `### INPUTS` and `### RETURN CONTRACT`."""
    i = body.find("### INPUTS")
    if i == -1:
        return ""
    j = body.find("### RETURN CONTRACT", i)
    return body[i + len("### INPUTS"):j if j != -1 else len(body)].strip("\n")


MAY_BE_EMPTY = re.compile(
    r"(may|can|could|might) (legitimately |also )?(be|come back|return|come out) (empty|none|nothing)"
    r"|(empty|no) (list|result|results|answer|answers|findings) (is|are) (fine|ok|okay|acceptable|valid|allowed|expected)"
    r"|(return|give|answer with|reply with) (an )?empty (list|result|array|answer)"
    r"|if (there is |there are )?(nothing|no [a-z ]{1,40}|none)[^.\n]{0,60}(return|reply|answer|say)[^.\n]{0,30}(empty|none|nothing)"
    r"|results? may be empty|zero results (is|are) (fine|ok|acceptable)", re.I)


def may_be_empty(body):
    return bool(MAY_BE_EMPTY.search(body or ""))


# ---- the checks ---------------------------------------------------------------------------
# A check is  f(body, obj) -> (ok, why, obj_filtered, dropped).  It never mutates `obj`.

_QUOTE_FOLD = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"',
                             " ": " "})


def _norm(s):
    return re.sub(r"\s+", " ", str(s).translate(_QUOTE_FOLD)).strip()


def _unwrap_quote(q):
    """A model wraps a quote in quotation marks, a leading `Quote:` label or an ellipsis; none of
    those is part of the passage."""
    q = _norm(q)
    q = re.sub(r"^(quote|passage)\s*:\s*", "", q, flags=re.I)
    q = q.strip().strip("\"'`").strip()
    q = re.sub(r"^(\.\.\.|…)\s*|\s*(\.\.\.|…)$", "", q)
    return q


def _copy(obj):
    return json.loads(json.dumps(obj))


def _items_key(obj, names):
    for k in names:
        if isinstance(obj.get(k), list):
            return k
    return None


def _note_gap(out, text):
    gaps = out.get("gaps")
    if isinstance(gaps, list):
        gaps.append(text)
    elif "gaps" not in out:
        out["gaps"] = [text]


def _quote_threshold(body):
    m = re.search(r"\b(?:up to|at most|no more than|exactly|only)\s+(\d+)\s+(?:verbatim\s+)?"
                  r"(?:quotes?|passages?|quotations?)", body or "", re.I)
    if m:
        return max(1, min(3, int(m.group(1))))
    return 3


def check_quote(body, obj):
    """Drop every quote that is not in the material (whitespace and curly quotes normalised);
    pass if at least three remain (fewer when the packet asks for fewer)."""
    key = _items_key(obj, ("quotes", "findings"))
    if key is None:
        return False, "the reply has no quotes[] or findings[] list", obj, 0
    material = _norm(inputs_text(body) or body)
    out, kept, dropped = _copy(obj), [], []
    for it in obj[key]:
        raw = it.get("quote", it.get("claim", it.get("text", ""))) if isinstance(it, dict) else it
        q = _unwrap_quote(raw)
        (kept if q and q in material else dropped).append(it)
    out[key] = kept
    need = _quote_threshold(body)
    if dropped:
        _note_gap(out, "%d of %d quotes were dropped: not verbatim in the inputs"
                  % (len(dropped), len(dropped) + len(kept)))
    if len(kept) >= need:
        return True, "%d quote%s verbatim%s" % (len(kept), "" if len(kept) == 1 else "s",
                                               (", %d dropped" % len(dropped)) if dropped else ""), \
            out, len(dropped)
    if not obj[key] and may_be_empty(body):
        return True, "no quotes, and the packet says results may be empty", out, 0
    return False, "%d of %d quotes verbatim (need %d)" % (len(kept), len(obj[key]), need), out, len(dropped)


_LINE_REF = re.compile(r"\b(?:lines?|ln|l)\.?\s*[:#]?\s*((?:\d+(?:\s*[-–]\s*\d+)?)"
                       r"(?:\s*(?:,|;|and|&)\s*(?:\d+(?:\s*[-–]\s*\d+)?))*)", re.I)
ERRORISH = re.compile(r"error|fail|exception|traceback|fatal|denied|refused|timed? ?out|abort|"
                      r"panic|cannot|could not|unable", re.I)


# An engine writes the text these numbers come from, so both are bounded: one range is a few bytes of
# reply and thousands of integers here.
MAX_REFS_PER_TEXT = 10000
MAX_REFS_PER_REPLY = 100000


def parse_line_refs(text):
    """Line numbers named in free text: 'line 12', 'lines 3-5, 9', 'L40'. At most MAX_REFS_PER_TEXT."""
    out = []
    # one space per whitespace run: the patterns below take quadratic time on a long run
    for m in _LINE_REF.finditer(re.sub(r"\s+", " ", str(text or ""))):
        for part in re.split(r"\s*(?:,|;|and|&)\s*", m.group(1)):
            r = re.split(r"\s*[-–]\s*", part.strip())
            if any(len(x) > MAX_INT_DIGITS for x in r):
                continue
            try:
                if len(r) == 2:
                    a, b = int(r[0]), int(r[1])
                    out.extend(range(a, min(b, a + 2000) + 1))
                elif r and r[0]:
                    out.append(int(r[0]))
            except ValueError:
                continue
            if len(out) >= MAX_REFS_PER_TEXT:
                return out[:MAX_REFS_PER_TEXT]
    return out


def _log_lines_of(material):
    """-> the set of line numbers the material has. Numbered lines ('12<TAB>text', '12: text',
    '12| text') name themselves; otherwise 1..N over the non-blank lines."""
    lines = [l for l in material.splitlines() if l.strip()]
    nums = [int(m.group(1)) for l in lines for m in [re.match(r"\s*(\d+)\s*[\t:|]", l)] if m]
    if nums and len(nums) >= max(1, len(lines) // 2):
        return set(nums)
    return set(range(1, len(lines) + 1))


def check_log_lines(body, obj):
    """Verify cited line numbers exist in the log: drop a cited line that does not, drop a problem
    that is left with none. Pass if a problem remains, or the log shows nothing error-like, or the
    packet says an empty answer is fine."""
    key = _items_key(obj, ("problems", "findings"))
    if key is None:
        return False, "the reply has no problems[] or findings[] list", obj, 0
    material = inputs_text(body) or body
    valid = _log_lines_of(material)
    out, kept, dropped, cited = _copy(obj), [], 0, 0
    for it in obj[key]:
        if not isinstance(it, dict):
            dropped += 1
            continue
        refs = []
        for x in (it.get("lines") or []) if isinstance(it.get("lines"), list) else []:
            if isinstance(x, str) and len(x) > MAX_INT_DIGITS:
                continue
            try:
                refs.append(int(x))
            except (TypeError, ValueError, OverflowError):
                pass
        refs += parse_line_refs(it.get("source")) + parse_line_refs(it.get("claim"))
        cited += len(refs)
        if cited > MAX_REFS_PER_REPLY:
            return False, "the reply cites more than %d line numbers" % MAX_REFS_PER_REPLY, obj, 0
        good = sorted({r for r in refs if r in valid})
        if not good:
            dropped += 1
            continue
        it = dict(it)
        if isinstance(it.get("lines"), list):
            it["lines"] = good
        kept.append(it)
    out[key] = kept
    if dropped:
        _note_gap(out, "%d of %d problems were dropped: they cite no line that exists in the log"
                  % (dropped, dropped + len(kept)))
    if kept:
        return True, "%d problem%s, every cited line exists%s" % (
            len(kept), "" if len(kept) == 1 else "s", (", %d dropped" % dropped) if dropped else ""), \
            out, dropped
    if not obj[key]:
        if may_be_empty(body):
            return True, "no problems, and the packet says results may be empty", out, 0
        if not any(ERRORISH.search(l) for l in material.splitlines()):
            return True, "no problems, and the log shows nothing error-like", out, 0
        return False, "empty answer for a log that has error-like lines", out, 0
    return False, "all %d problems cite lines that do not exist" % dropped, out, dropped


def check_schema(body, obj):
    """The generic contract check: the reply honours the FINDINGS/GAPS contract, no finding has an
    empty claim, and an empty findings list is a failure unless the packet allows it."""
    if not isinstance(obj.get("findings"), list) or not isinstance(obj.get("gaps"), list):
        return False, "the reply does not carry findings[] and gaps[]", obj, 0
    out, kept, dropped = _copy(obj), [], 0
    for f in obj["findings"]:
        if (isinstance(f, dict) and str(f.get("claim") or "").strip()
                and all(k in f for k in ("claim", "source", "confidence"))):
            kept.append(f)
        else:
            dropped += 1
    out["findings"] = kept
    if dropped:
        _note_gap(out, "%d malformed findings were dropped (no claim, source or confidence)" % dropped)
    if kept:
        return True, "%d finding%s, contract honoured%s" % (
            len(kept), "" if len(kept) == 1 else "s", (", %d dropped" % dropped) if dropped else ""), \
            out, dropped
    if not obj["findings"] and may_be_empty(body):
        return True, "no findings, and the packet says results may be empty", out, 0
    return False, ("empty answer: no findings, and the packet does not say results may be empty"
                   if not obj["findings"] else "every finding was malformed"), out, dropped


def _accept_result(obj):
    """The acceptance result an agent-code reply carries: obj itself, or obj["__accept__"] (gt_farm_accept.evaluate)."""
    if isinstance(obj, dict):
        inner = obj.get("__accept__")
        return inner if isinstance(inner, dict) else obj
    return {}


def check_tests_pass(body, obj):
    """agent-code: the visible tests (and any held-out ones) passed with at least one test counted. Reads, from the
    gt_farm_accept.evaluate result: ok, why, tests_ran, tests_failed. The object passes through unchanged."""
    r = _accept_result(obj)
    if "tests_ran" not in r:
        return False, "no acceptance result came with this reply, so the tests were not run", obj, 0
    if not r.get("tests_ran"):
        return False, r.get("why") or "no tests were counted", obj, 0
    if r.get("tests_failed"):
        return False, r.get("why") or "%s test(s) failed" % r["tests_failed"], obj, 0
    if not r.get("ok"):
        return False, r.get("why") or "the acceptance checks did not pass", obj, 0
    return True, "%s tests passed" % r["tests_ran"], obj, 0


def check_diff_scope(body, obj):
    """agent-code: the patch stayed in scope. Reads, from the gt_farm_accept.evaluate result: changed_files,
    out_of_scope, scope_why. Nothing changed, or any file out of scope or a test file touched, fails."""
    r = _accept_result(obj)
    if "changed_files" not in r:
        return False, "no acceptance result came with this reply, so the patch scope was not checked", obj, 0
    if not r.get("changed_files"):
        return False, "the patch changes no files", obj, 0
    if r.get("out_of_scope"):
        return False, r.get("scope_why") or ("out of scope: " + ", ".join(r["out_of_scope"][:5])), obj, 0
    return True, "%d file(s) changed, all in scope" % len(r["changed_files"]), obj, 0


# ---- second and third opinions (design 21 piece 5) ---------------------------------------------------------------
# Several engines on different hosts answer one packet; the ladder compares what came back. The comparison is plain
# and the same for every class: an answer is reduced to what it says (answer_signature) and two answers agree when
# those overlap by AGREE_BAR or more. Agreement is reported, never trusted on its own: it does not replace a check or
# a test, and disagreement (or an opinion missing) sends the packet to the paid model.

_ITEM_KEYS = ("findings", "quotes", "problems", "items")


def _claims_of(obj):
    """-> frozenset of an answer's folded claims (each item's claim, quote, or the item itself)."""
    key = _items_key(obj, _ITEM_KEYS) if isinstance(obj, dict) else None
    out = set()
    for f in (obj[key] if key else []):
        if isinstance(f, dict):
            c = _norm(f.get("claim") or f.get("quote") or json.dumps(f, sort_keys=True))
        else:
            c = _unwrap_quote(f)
        if c:
            out.add(c.lower())
    return frozenset(out)


def answer_signature(obj):
    """-> (basis, frozenset) what an answer is compared on: its `verdict` when it carries one; else the `source` of
    every item when each item names one (where it found it); else the items' claims; else the whole object. Text is
    folded (whitespace, curly quotes, case) so wording that only differs in those does not count as a difference."""
    if not isinstance(obj, dict):
        return "json", frozenset([json.dumps(obj, sort_keys=True)])
    if isinstance(obj.get("verdict"), str):
        return "verdict", frozenset([_norm(obj["verdict"]).lower()])
    key = _items_key(obj, _ITEM_KEYS)
    if key is None:
        rest = {k: v for k, v in obj.items() if k not in ("gaps", "__accept__", "__code__")}
        return "json", frozenset([json.dumps(rest, sort_keys=True)])
    items = [f for f in obj[key] if f not in (None, "")]
    srcs = [_norm(f.get("source")).lower() for f in items if isinstance(f, dict)]
    if items and len(srcs) == len(items) and all(x and x != "none" for x in srcs):
        return "sources", frozenset(srcs)
    return "claims", _claims_of(obj)


def _overlap(x, y):
    if not x and not y:
        return 1.0
    return len(x & y) / float(len(x | y))


def opinions_agreement(objs):
    """objs: [checked answer] (two or more) -> {"agree", "score", "basis", "pairs": [(i, j, score)]}. Every pair is
    compared on the same basis (the common one; answers of different shapes on their claims); `score` is the lowest
    pair's overlap, and `agree` is true only when it reaches AGREE_BAR (a verdict: only when every verdict is the same).
    Fewer than two answers never agree."""
    if len(objs) < 2:
        return {"agree": False, "score": None, "basis": None, "pairs": []}
    sigs = [answer_signature(o) for o in objs]
    if len({b for b, _ in sigs}) == 1:
        basis, sets = sigs[0][0], [x for _, x in sigs]
    else:
        basis, sets = "claims", [_claims_of(o) for o in objs]
    pairs = [(i, j, round(_overlap(sets[i], sets[j]), 3)) for i in range(len(sets)) for j in range(i + 1, len(sets))]
    score = min(p[2] for p in pairs)
    return {"agree": score == 1.0 if basis == "verdict" else score >= AGREE_BAR, "score": score, "basis": basis,
            "pairs": pairs}


def check_media_file(body, obj):
    """Media stub: no media check exists yet, so every reply fails."""
    return False, "no media check exists yet, so every reply fails", obj, 0


CHECKS = {"quote": check_quote, "log-lines": check_log_lines, "schema": check_schema,
          "tests-pass": check_tests_pass, "diff-scope": check_diff_scope, "media-file": check_media_file}


def run_check(name, body, obj):
    """-> (ok, why, filtered_obj, dropped)."""
    return CHECKS[name](body, obj)
