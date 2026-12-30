#!/usr/bin/env python3
"""gt_active.py -- the Active View's judgement writer (gt 0.23.0, phase B): the system records what happened to each piece of
work, the console's Active View page shows it. Nothing here is hand-edited.

    gt_active.py item ID [--group G] [--title T] [--what W] [--why Y] [--area A] [--role R] [--model M] [--effort E]
                        [--started S] [--builder-id ID] [--deps D] [--ledger-note N]
                        [--wf-name N] [--wf-run RUN] [--wf-step STEP] [--wf-status S]      create or update an item
    gt_active.py stage ITEM NAME --state done|now|todo [--verdict V] [--tone good|bad|warn]
    gt_active.py evidence ITEM TEXT
                        [--test-cmd C --counts "N passed"] [--reviewer ID] [--builder-id ID] [--who ID]
    gt_active.py finding open ITEM FID --severity high|medium|low --text T [--family F]  |  finding close ITEM FID
    gt_active.py round ITEM --result clean|not-clean [--n N] [--high N] [--medium N] [--low N] [--family F]
    gt_active.py decision open DID --question Q [--recommendation R]  |  decision answer DID --answer A
                        |  decision supersede DID [--by DID2]
    gt_active.py incident TEXT | incident --clear
    gt_active.py note --kind event|rule|fact TEXT [--name parallel_limit|installs_gated]
    gt_active.py report ITEM --who ID [--role reviewer|builder] --verdict V [--high N --medium N --low N]
                        [--family F] [--finding "high|family|text" ...] [--test-cmd C] [--tests "mod=N ..."]
                        [--summary S] [--n N]                          ingest a subagent hand-back
    gt_active.py import --from FILE [--date YYYY-MM-DD] [--tz-offset-hours H]          backfill from the hand-kept board
    gt_active.py show [ITEM] [--json]                                                   read only

EVERY MUTATING RUN names the vault: `--vault V`, or `--dry-run` (prints the lines it would queue, writes nothing). A
run with neither is refused (exit 2). A run only ever APPENDS journal lines (Projects/golden-thread/active/item-<id>.md,
active-global.md) and only through the vault write queue: gt_write_queue.submit queues them, gt_broker.py drain applies
them, a file another live session has claimed is left queued (held), and this tool never opens a vault file for
writing (the one file it makes is active.key, under HOME). The model (gt_active_model.py) has the record shape and the evidence-label rule.

EVIDENCE LABELS are earned, never typed, and checked against what the machine recorded (gt_active_model.py has the rule):
`independent` needs --reviewer to be an agent id the recorder hook saw END (its day files under
~/.claude/golden-thread/active/) and a builder id (--builder-id, or the item's) that DIFFERS from it; `self-verified`
needs --test-cmd AND --counts (with a digit) AND a passing gt test receipt (gt_test_receipt.py record) for that same
command, whose test count is in --counts, made within a day before; proof offered that the machine does not bear out is
stored as `builder report` and said so; nothing offered is `unverified`. The label is then SIGNED (an HMAC under this
machine's Active View key, active.key in the Active View data folder under HOME, never the vault, made by the first real evidence
write and never printed), so it does not expire with the recorder's 7 days; no usable key means the line is stored
unsigned and a note says so. There is no --claim and no --strike: a strike
is counted from the recorded rounds only. The report text of a hand-back is
not stored beyond a 400-character summary. No free-text field may hold a credential shape (refused, not masked), a
control character or more than its cap. After the third strike on one family, `round` prints the ladder's escalation
line. Exit: 0 done (or would be) | 1 refused or not applied | 2 usage.
"""
import argparse
import datetime
import html
import json
import os
import re
import secrets
import stat
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import gt_active_data as D                                   # noqa: E402 -- the bounded reader, shared with the page
import gt_active_model as M                                  # noqa: E402

ITEM_FLAGS = ("title", "what", "why", "area", "role", "model", "effort", "started", "deps", "ledger_note")
IMPORT_MAX = 1024 * 1024
OK_DECISIONS = ("apply", "deduplicate", "queued")


class Refuse(Exception):
    pass


# --- the one file this script makes itself: this machine's Active View key (never in the vault) ---------------------------------
# ACTIVE-KEY-BEGIN
def create_key(home):
    """-> (key, None) or (None, why): make this machine's Active View key in the Active View data folder under HOME (never the
    vault): 32 random bytes, mode 0600, created exclusively and without following a link, in a real folder this user
    owns. If the file appeared meanwhile it is read, not replaced. Called only by a real write of an evidence line, never
    by a read and never by a dry run; the reason names no byte of the key."""
    path = D.key_path(home)
    folder = os.path.dirname(path)
    try:
        try:
            st = os.lstat(folder)
        except FileNotFoundError:
            os.makedirs(folder, mode=0o700, exist_ok=True)
            st = os.lstat(folder)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            return None, "the Active View data folder is not a real folder"
        if hasattr(os, "getuid") and st.st_uid != os.getuid():
            return None, "the Active View data folder is owned by another user"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) |
                     getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0), 0o600)
    except FileExistsError:
        return D.read_key(home)
    except OSError as exc:
        return None, "cannot make it (%s)" % (exc.strerror or type(exc).__name__)
    key = os.urandom(M.KEY_BYTES)
    try:
        with os.fdopen(fd, "wb") as fh:
            if hasattr(os, "fchmod"):
                os.fchmod(fh.fileno(), 0o600)
            fh.write(key)
            fh.flush()
            os.fsync(fh.fileno())
    except OSError as exc:
        try:
            os.unlink(path)
        except OSError:
            pass
        return None, "cannot write it (%s)" % (exc.strerror or type(exc).__name__)
    return key, None
# ACTIVE-KEY-END


# --- time and ids ----------------------------------------------------------------------------------------------------
class Clock:
    """Unique, increasing record ids even inside one millisecond (a journal is ordered by (t, n))."""
    last = 0

    @classmethod
    def n(cls, ms=None):
        ms = int(time.time() * 1000) if ms is None else ms
        cls.last = max(cls.last + 1, ms)
        return "%d-%s" % (cls.last, secrets.token_hex(2))


def iso(epoch=None):
    d = datetime.datetime.fromtimestamp(time.time() if epoch is None else epoch, tz=datetime.timezone.utc)
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


# --- context ---------------------------------------------------------------------------------------------------------
class Ctx:
    def __init__(self, args):
        self.args = args
        self._ground = None
        self._key = None
        self._key_tried = False
        self.dry = bool(getattr(args, "dry_run", False))
        self.json = bool(getattr(args, "json", False))
        self.vault = None
        self.who = None
        sess = getattr(args, "session", None) or os.environ.get("CLAUDE_CODE_SESSION_ID")
        if sess and M.WHO_RE.match(sess):
            self.who = sess
        explicit = getattr(args, "vault", None)
        if explicit:
            if not os.path.isdir(explicit):
                raise Refuse("the vault %s is not a folder" % explicit)
            self.vault = os.path.abspath(explicit)
        elif self.dry or args.cmd == "show":
            try:                                            # read-only: the vault the config names, for history
                import gt_write_queue
                v = gt_write_queue.find_vault(None)
                self.vault = str(v) if v else None
            except Exception:                               # noqa: BLE001
                self.vault = None
        elif not self.dry:
            raise Refuse("name the vault: --vault VAULT (or --dry-run to see the lines without queueing them)")
        self.notes = []

    def ground(self):
        """What evidence proof is checked against (read once per run, from HOME)."""
        if self._ground is None:
            self._ground = D.read_ground(os.environ.get("HOME") or os.path.expanduser("~"))
        return self._ground

    def signing_key(self):
        """-> this machine's Active View key, or None (the line is then written unsigned, and a note says why). A missing key
        is made here, by a real write only: a dry run makes none and a read never reaches this."""
        if self._key_tried:
            return self._key
        self._key_tried = True
        home = os.environ.get("HOME") or os.path.expanduser("~")
        key, why = D.read_key(home)
        if key is None and why == "absent":
            if self.dry:
                why = "this machine has none yet (a real run makes it)"
            else:
                key, why = create_key(home)
                if key is not None:
                    self.notes.append("made this machine's Active View key (active.key, mode 600, never in the vault): "
                                      "evidence lines are signed with it from now on")
        if key is None:
            self.notes.append("active.key: %s; this line is stored unsigned, so its label reads from the recorder and "
                              "the test receipts for as long as they last" % why)
        self._key = key
        return key

    def folder(self):
        if not self.vault:
            return None
        f, why = D.active_folder(self.vault)
        if f is None:
            raise Refuse("the Active View folder: %s" % why)
        return f

    def history(self, item_id):
        """-> (records, known): the item's journal. known False when there is no vault to read (a dry run)."""
        f = self.folder()
        if f is None:
            return [], False
        path = os.path.join(f, "%s%s%s" % (M.ITEM_PREFIX, item_id, M.ITEM_SUFFIX))
        recs, _bad, err, size = D.load_journal(path, M.ITEM_OPS, item_id)
        if err and err != "absent":
            raise Refuse("the journal of %s cannot be read (%s); nothing recorded" % (item_id, err))
        if size >= M.JOURNAL_WRITE_CAP:
            raise Refuse("the journal of %s is full (%d KB); close it and start a new item" % (item_id, size // 1024))
        return recs, True

    def exists(self, item_id):
        f = self.folder()
        return bool(f) and os.path.lexists(os.path.join(f, "%s%s%s" % (M.ITEM_PREFIX, item_id, M.ITEM_SUFFIX)))


def need_item(ctx, item_id):
    """-> the item's records. The item must have an item record (a dry run with no vault cannot check and says so)."""
    M.strict_id(item_id, M.ITEM_ID_RE, "item id")
    recs, known = ctx.history(item_id)
    if not known:
        ctx.notes.append("no vault to read: the item %s was not checked to exist" % item_id)
    elif not any(r["op"] == "item" for r in recs):
        raise Refuse("no such item: %s. Create it first: gt_active.py item %s --title TITLE --vault V" % (item_id, item_id))
    return recs


def rec(op, **fields):
    r = {"v": M.SCHEMA, "op": op, "n": Clock.n(), "t": iso()}
    r.update({k: v for k, v in fields.items() if v is not None})
    return r


def event(ctx, text):
    return rec("note", kind="event", text=cut(text, M.CAPS["note"]))


def cut(s, cap):
    s = " ".join(str(s).split())
    return s if len(s) <= cap else s[:cap - 1] + "…"


# --- writing: only through the queue ---------------------------------------------------------------------------------
def render(records, ground=None, key=None):
    """-> [(path, [json line])] after the strict check of every record and of every whole line. key: when given, an
    evidence line also carries the label it was derived as, signed (M.sign_evidence); no other kind of line is."""
    by_path = {}
    for r in records:
        c = M.check_record(r, strict=True, ground=ground)
        if key and c["op"] == "evidence":
            c["signed_label"], c["sig"] = M.sign_evidence(key, c, c["label"])
        line = json.dumps(c, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
        if len(line.encode("utf-8")) > M.LINE_MAX:
            raise M.Bad("a record is over %d bytes" % M.LINE_MAX)
        if c["op"] in M.ITEM_OPS:
            rel = "%s/%s%s%s" % (M.ACTIVE_REL, M.ITEM_PREFIX, c["item"], M.ITEM_SUFFIX)
        else:
            rel = "%s/%s" % (M.ACTIVE_REL, M.GLOBAL_FILE)
        by_path.setdefault(rel, []).append(line)
    return list(by_path.items())


def commit(ctx, records, sign=False):
    """Queue (and drain) the records; -> exit code. A refused record queues none. sign: sign the evidence lines among
    them (a typed or imported line never is)."""
    if ctx.who:
        for r in records:
            r.setdefault("by", ctx.who)
    try:
        key = ctx.signing_key() if sign and any(r.get("op") == "evidence" for r in records) else None
        writes = render(records, ctx.ground(), key)
    except M.Bad as exc:
        print("gt_active: refused -- %s" % exc, file=sys.stderr)
        return 1
    if ctx.vault:
        global_rel = "%s/%s" % (M.ACTIVE_REL, M.GLOBAL_FILE)
        for path, lines in writes:
            if path == global_rel:
                folder = ctx.folder()
                _, _, err, size = D.load_journal(os.path.join(folder, M.GLOBAL_FILE), M.GLOBAL_OPS)
                if err and err != "absent":
                    raise Refuse("the global journal cannot be read (%s); nothing recorded" % err)
                if size >= M.JOURNAL_WRITE_CAP:
                    raise Refuse("the global journal is full (%d KB); nothing recorded" % (size // 1024))
    if ctx.dry:
        if ctx.json:
            print(json.dumps({"dry_run": True, "writes": [{"path": p, "lines": [json.loads(x) for x in ls]}
                                                           for p, ls in writes], "notes": ctx.notes}))
        else:
            for p, ls in writes:
                print("would append to %s:" % p)
                for x in ls:
                    print("  " + x)
            for n in ctx.notes:
                print("note: " + n)
        return 0
    import gt_write_queue as WQ
    payload = [{"path": p, "op": "append", "content": "\n".join(ls), "hint": "the Active View's journal"} for p, ls in writes]
    results, note = WQ.submit(Path(ctx.vault), payload, session=ctx.args.session, origin="session", drain=True,
                              batch=len(payload) > 1)
    bad = [r for r in results if r.get("decision") not in OK_DECISIONS]
    if ctx.json:
        print(json.dumps({"results": results, "note": note, "notes": ctx.notes}))
    else:
        for r in results:
            line = "%s %s" % (r.get("decision"), r.get("path"))
            if r.get("reason"):
                line += " (%s)" % r["reason"]
            print(line)
        if note:
            print("note: %s" % note)
        for n in ctx.notes:
            print("note: " + n)
    return 1 if bad else 0


# --- subcommands -----------------------------------------------------------------------------------------------------
def cmd_item(ctx, a):
    iid = M.strict_id(a.id, M.ITEM_ID_RE, "item id")
    f = {k: getattr(a, k) for k in ITEM_FLAGS}
    f.update({"builder_id": a.builder_id, "wf_name": a.wf_name, "wf_run": a.wf_run, "wf_step": a.wf_step,
              "wf_status": a.wf_status})
    if a.group:
        f["group"] = M.GROUP_ARG[a.group]
    recs, known = ctx.history(iid)
    prior = [r for r in recs if r["op"] == "item"]
    out = []
    if not prior and not (known is False) and not f.get("title"):
        raise M.Bad("a new item needs --title")
    if not prior and "group" not in f:
        f["group"] = M.GROUPS[3]
    out.append(rec("item", item=iid, **f))
    last_group = ([r["group"] for r in prior if "group" in r] or [None])[-1]
    title = f.get("title") or ([r["title"] for r in prior if "title" in r] or [iid])[-1]
    if not prior:
        out.append(event(ctx, "Item %s created: %s." % (iid, title)))
    elif f.get("group") and f["group"] != last_group:
        out.append(event(ctx, "Item %s moved to %s." % (iid, f["group"])))
    return commit(ctx, out)


def cmd_stage(ctx, a):
    need_item(ctx, a.item)
    return commit(ctx, [rec("stage", item=a.item, name=a.name, state=a.state, verdict=a.verdict, tone=a.tone)])


def evidence_record(ctx, item, recs, text, cmd, counts, reviewer, builder, who):
    builder = builder or ([r["builder_id"] for r in recs if r["op"] == "item" and "builder_id" in r] or [None])[-1]
    r = rec("evidence", item=item, text=text, cmd=cmd, counts=counts, reviewer=reviewer, builder=builder, who=who)
    c = M.check_record(r, strict=True)
    label, note = M.label_for(c.get("cmd"), c.get("counts"), c.get("reviewer"), c.get("builder"), c.get("who"),
                              c["t"], ctx.ground())
    if note:
        ctx.notes.append("stored as %s, not as proven: %s" % (label, note))
    return r, label


def cmd_evidence(ctx, a):
    recs = need_item(ctx, a.item)
    r, label = evidence_record(ctx, a.item, recs, a.text, a.test_cmd, a.counts, a.reviewer, a.builder_id, a.who)
    rc = commit(ctx, [r], sign=True)
    print("label: %s" % label)
    return rc


def cmd_finding(ctx, a):
    recs = need_item(ctx, a.item)
    M.strict_id(a.fid, M.FID_RE, "finding id")
    open_ids = {x["fid"] for x in recs if x["op"] == "finding" and x["state"] == "open"}
    if a.action == "open":
        if not a.severity or not a.text:
            raise M.Bad("finding open needs --severity and --text")
        return commit(ctx, [rec("finding", item=a.item, fid=a.fid, state="open", sev=a.severity, text=a.text,
                                family=a.family)])
    known = {x["fid"] for x in recs if x["op"] == "finding"}
    if ctx.vault and a.fid not in known:
        raise Refuse("no finding %s on item %s" % (a.fid, a.item))
    if ctx.vault and a.fid not in open_ids:
        ctx.notes.append("finding %s was already closed" % a.fid)
    return commit(ctx, [rec("finding", item=a.item, fid=a.fid, state="closed")])


def cmd_round(ctx, a):
    recs = need_item(ctx, a.item)
    result = "CLEAN" if a.result == "clean" else "NOT CLEAN"
    rounds = sorted((x for x in recs if x["op"] == "round"), key=lambda x: (x["t"], x["n"]))
    rn = a.n or ((rounds[-1]["rn"] + 1) if rounds else 1)
    if result == "NOT CLEAN" and not a.family:
        raise M.Bad("a NOT CLEAN round names its family (--family): strikes count per family")
    strike = M.fold_item(a.item, recs)["strike"]
    strike = M.strike_after([{"result": rounds[-1]["result"], "family": rounds[-1].get("family"), "strike": strike}]
                            if rounds else [], result, a.family)
    r = rec("round", item=a.item, rn=rn, result=result, high=a.high, medium=a.medium, low=a.low, family=a.family,
            strike=strike)
    M.check_record(r, strict=True)
    text = "%s round %d %s (%d high, %d medium, %d low)" % (a.item, rn, result, a.high, a.medium, a.low)
    if result == "NOT CLEAN":
        text += ', family "%s" strike %d of %d' % (a.family, strike, M.STRIKE_LIMIT)
    rc = commit(ctx, [r, event(ctx, text + ".")])
    line = M.escalation_line(strike, a.family or "")
    if line:
        print("ESCALATE: " + line)
    return rc


def cmd_decision(ctx, a):
    M.strict_id(a.did, M.FID_RE, "decision id")
    if a.action == "open":
        if not a.question:
            raise M.Bad("decision open needs --question")
        out = [rec("decision", did=a.did, state="open", question=a.question, rec=a.recommendation),
               event(ctx, "Question for the owner: %s" % a.question)]
    elif a.action == "answer":
        if not a.answer:
            raise M.Bad("decision answer needs --answer")
        out = [rec("decision", did=a.did, state="answered", answer=a.answer),
               event(ctx, "Owner answered %s: %s" % (a.did, a.answer))]
    else:
        out = [rec("decision", did=a.did, state="superseded", by_did=a.by),
               event(ctx, "Question %s superseded%s." % (a.did, (" by " + a.by) if a.by else ""))]
    return commit(ctx, out)


def cmd_incident(ctx, a):
    if a.clear == bool(a.text):
        raise M.Bad("give the incident text, or --clear (not both)")
    if a.clear:
        return commit(ctx, [rec("incident", cleared=True), event(ctx, "Incident cleared.")])
    return commit(ctx, [rec("incident", text=a.text), event(ctx, "Incident recorded.")])


def cmd_note(ctx, a):
    if (a.kind == "fact") != bool(a.name):
        raise M.Bad("--name goes with --kind fact (and only there): %s" % ", ".join(M.FACT_NAMES))
    return commit(ctx, [rec("note", kind=a.kind, text=a.text, name=a.name)])


def parse_finding(spec):
    parts = spec.split("|", 2)
    if len(parts) != 3 or parts[0] not in M.SEVERITIES:
        raise M.Bad('--finding is "high|medium|low | family | text"')
    return parts[0], parts[1].strip(), parts[2].strip()


def cmd_report(ctx, a):
    recs = need_item(ctx, a.item)
    who = M.strict_id(a.who, M.WHO_RE, "--who")
    verdict = M.strict_text(a.verdict, 60, "verdict")
    result = re.sub(r"[-\s]+", " ", verdict.upper().split(":", 1)[0]).strip()
    if result not in M.RESULTS:
        print("note: verdict %s could not be read; nothing recorded" % verdict)
        return 1
    summary = M.strict_text(a.summary, M.CAPS["summary"], "summary", required=False) or ""
    head = "%s: %s; %d high, %d medium, %d low" % (who, verdict, a.high, a.medium, a.low)
    if a.tests:
        head += "; tests " + a.tests
    text = head + (". " + summary if summary else ".")
    out = []
    reviewer = who if a.role == "reviewer" else None
    r, label = evidence_record(ctx, a.item, recs, text, a.test_cmd, a.tests, reviewer, a.builder_id, who)
    out.append(r)
    stamp = Clock.n().split("-")[1]
    for i, spec in enumerate(a.finding or []):
        sev, fam, ftext = parse_finding(spec)
        out.append(rec("finding", item=a.item, fid="r%s-%d" % (stamp, i + 1), state="open", sev=sev, text=ftext,
                       family=fam or a.family))
    if result == "NOT CLEAN" and not a.family:
        ctx.notes.append("a NOT CLEAN verdict without --family is not counted as a round (strikes are per family)")
    elif result in M.RESULTS:
        rounds = sorted((x for x in recs if x["op"] == "round"), key=lambda x: (x["t"], x["n"]))
        rn = a.n or ((rounds[-1]["rn"] + 1) if rounds else 1)
        previous_strike = M.fold_item(a.item, recs)["strike"]
        strike = M.strike_after([{"result": rounds[-1]["result"], "family": rounds[-1].get("family"),
                                  "strike": previous_strike}] if rounds else [], result, a.family)
        out.append(rec("round", item=a.item, rn=rn, result=result, high=a.high, medium=a.medium, low=a.low,
                       family=a.family, strike=strike))
        line = M.escalation_line(strike, a.family or "")
        if line:
            print("ESCALATE: " + line)
    out.append(event(ctx, "%s report from %s: %s (%d high, %d medium, %d low)." % (a.item, who, verdict, a.high,
                                                                                    a.medium, a.low)))
    rc = commit(ctx, out, sign=True)
    print("label: %s" % label)
    return rc


def cmd_show(ctx, a):
    active, src = D.read_active(os.environ.get("HOME") or os.path.expanduser("~"), time.time(), vault=ctx.vault)
    if a.item:
        active = dict(active, items=[c for c in active["items"] if c["id"] == a.item])
    if a.json:
        print(json.dumps({"source": src, "active": active}, ensure_ascii=False, sort_keys=True))
        return 0
    print("active: %s%s" % (src["state"], (" (%s)" % src["why"]) if src["why"] else ""))
    for c in active["items"]:
        if c.get("unknown"):
            print("  %s: %s" % (c["id"], c["unknown"]))
            continue
        print("  [%s] %s: %s -- %s" % (c["group"], c["id"], c["title"], c["ledger"]))
        for s in c["stages"]:
            print("      %-6s %s %s" % (s["state"], s["name"], s["verdict"]))
        for e in c["evidence"]:
            print("      evidence (%s): %s" % (e["label"], e["text"]))
            if e.get("sig_note"):
                print("        note: %s" % e["sig_note"])
        for f in c["findings"]:
            print("      open %s: %s" % (f["sev"], f["text"]))
    for d in active["decisions"]:
        print("  question [%s] %s -> %s" % (d["state"], d["question"], d["rec"] or d["answer"] or "(no recommendation)"))
    if active["incident"]:
        print("  incident: %s" % active["incident"]["text"])
    return 0


# --- import: backfill from the hand-kept board's data block -----------------------------------------------------------
class JsParse:
    """A tiny reader for the JavaScript object literals of the hand-kept board's data block (objects, arrays, quoted
    strings, numbers, null/true/false and names bound earlier). It evaluates nothing: any other token is an error."""

    def __init__(self, text, env):
        self.s, self.i, self.env = text, 0, env

    def ws(self):
        s = self.s
        while self.i < len(s):
            if s[self.i].isspace():
                self.i += 1
            elif s.startswith("//", self.i):
                j = s.find("\n", self.i)
                self.i = len(s) if j < 0 else j
            elif s.startswith("/*", self.i):
                j = s.find("*/", self.i)
                self.i = len(s) if j < 0 else j + 2
            else:
                break

    def value(self, depth=0):
        if depth > 12:
            raise ValueError("nested too deep")
        self.ws()
        s, c = self.s, self.s[self.i:self.i + 1]
        if c == "{":
            self.i += 1
            out = {}
            while True:
                self.ws()
                if s[self.i] == "}":
                    self.i += 1
                    return out
                key = self.string() if s[self.i] in "'\"" else self.ident()
                self.ws()
                if s[self.i] != ":":
                    raise ValueError("expected : at %d" % self.i)
                self.i += 1
                out[key] = self.value(depth + 1)
                self.ws()
                if s[self.i] == ",":
                    self.i += 1
        if c == "[":
            self.i += 1
            out = []
            while True:
                self.ws()
                if s[self.i] == "]":
                    self.i += 1
                    return out
                out.append(self.value(depth + 1))
                self.ws()
                if s[self.i] == ",":
                    self.i += 1
        if c in "'\"":
            return self.string()
        m = re.compile(r"-?\d+(?:\.\d+)?").match(s, self.i)
        if m:
            self.i = m.end()
            return float(m.group()) if "." in m.group() else int(m.group())
        name = self.ident()
        if name in ("null", "undefined"):
            return None
        if name in ("true", "false"):
            return name == "true"
        if name in self.env:
            return self.env[name]
        raise ValueError("unknown name %s" % name)

    def ident(self):
        m = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*").match(self.s, self.i)
        if not m:
            raise ValueError("unexpected character at %d" % self.i)
        self.i = m.end()
        return m.group()

    def string(self):
        q = self.s[self.i]
        self.i += 1
        out = []
        while True:
            ch = self.s[self.i]
            self.i += 1
            if ch == q:
                return "".join(out)
            if ch == "\\":
                e = self.s[self.i]
                self.i += 1
                out.append({"n": " ", "t": " ", "r": " "}.get(e, e))
            else:
                out.append(ch)


def js_const(text, name, env):
    m = re.search(r"const\s+%s\s*=\s*" % re.escape(name), text)
    if not m:
        return None
    p = JsParse(text, env)
    p.i = m.end()
    return p.value()


def clean(v, cap):
    """Import: any value -> one plain line within cap (control characters become spaces; too long is cut)."""
    if v is None:
        return None
    s = "".join(" " if (ord(c) < 32 or 127 <= ord(c) < 160) else c for c in str(v))
    s = cut(s, cap)
    return s or None


def import_records(text, date, tz_h):
    """-> (records list, skipped reasons list). Nothing is written here."""
    skipped, out = [], []
    env = {}
    env["NONE_WF"] = js_const(text, "NONE_WF", env) or {}
    cards = js_const(text, "CARDS", env) or []
    events = js_const(text, "EVENTS", env) or []
    questions = js_const(text, "QUESTIONS", env) or []
    ms = int(time.time() * 1000)

    def n():
        nonlocal ms
        ms += 1
        return Clock.n(ms)

    def mk(op, t=None, **f):
        return dict({"v": M.SCHEMA, "op": op, "n": n(), "t": t or iso()}, **{k: v for k, v in f.items() if v is not None})

    for c in cards:
        iid = str(c.get("id", ""))
        if not M.ITEM_ID_RE.match(iid):
            skipped.append("card %r: not a valid item id" % iid)
            continue
        wf = c.get("wf") if isinstance(c.get("wf"), dict) else {}
        wf_name = clean(str(wf.get("name") or "").split(" (")[0], 120) if not str(wf.get("name") or "").startswith("none") else None
        step = str(wf.get("step") or "").split(" ")[0]
        fam = re.search(r'[Ff]amily "([^"]+)"', c.get("ledger") or "")
        recs = [mk("item", item=iid, group=c.get("g"), title=clean(c.get("title"), 120), what=clean(c.get("what"), 300),
                   why=clean(c.get("why"), 300), area=clean(c.get("area"), 200), role=clean(c.get("role"), 80),
                   model=clean(c.get("model"), 40), effort=clean(c.get("effort"), 20), started=clean(c.get("started"), 40),
                   deps=clean(c.get("deps"), 400), ledger_note=clean(c.get("ledger"), 200), wf_name=wf_name,
                   wf_run=wf.get("run") if M.RUN_ID_RE.match(str(wf.get("run") or "")) else None,
                   wf_step=step if M.STEP_RE.match(step or "") else None, wf_status=clean(wf.get("status"), 160))]
        for s in c.get("stages") or []:
            recs.append(mk("stage", item=iid, name=clean(s.get("n"), 40), state=s.get("s"),
                           verdict=clean(s.get("v"), 120), tone=s.get("t")))
        for e in c.get("ev") or []:
            lab = e.get("l")
            recs.append(mk("evidence", item=iid, text=clean(e.get("t"), 520),
                           was=("hand-kept: %s" % lab) if lab else None))
        for k, o in enumerate(c.get("open") or []):
            m = re.match(r"^(high|medium|low)\b\s*[:,-]?\s*(.*)$", str(o), re.I)
            recs.append(mk("finding", item=iid, fid="i%d" % (k + 1), state="open", sev=m.group(1).lower() if m else "unrated",
                           text=clean(m.group(2) if m and m.group(2) else o, 300), family=clean(fam.group(1), 120) if fam else None))
        for r in recs:
            try:
                M.check_record(r, strict=True)
                out.append(r)
            except M.Bad as exc:
                skipped.append("%s %s: %s" % (iid, r["op"], exc))
    for tm, tx in events:
        try:
            hh, mm = [int(x) for x in str(tm).split(":")]
            base = datetime.datetime.strptime(date, "%Y-%m-%d").replace(hour=hh, minute=mm, tzinfo=datetime.timezone.utc)
            t = (base - datetime.timedelta(hours=tz_h)).strftime("%Y-%m-%dT%H:%M:%SZ")
        except (ValueError, TypeError):
            skipped.append("event %r: unreadable time" % (tm,))
            continue
        r = mk("note", t=t, kind="event", text=clean(tx, 300))
        try:
            M.check_record(r, strict=True)
            out.append(r)
        except M.Bad as exc:
            skipped.append("event %s: %s" % (tm, exc))
    for k, (q, rc) in enumerate(questions):
        rc = str(rc or "")
        state = "answered" if rc.lower().startswith("adopted") else "superseded" if rc.lower().startswith("superseded") else "open"
        none = rc.lower().startswith("no recommendation")
        r = mk("decision", did="q%d" % (k + 1), state=state, question=clean(q, 300),
               rec=None if (none or state != "open") else clean(rc, 300), answer=clean(rc, 300) if state == "answered" else None)
        try:
            M.check_record(r, strict=True)
            out.append(r)
        except M.Bad as exc:
            skipped.append("question %d: %s" % (k + 1, exc))
    inc = re.search(r'<section id="incident">.*?<div class="alert"><p>(.*?)</p>', text, re.S)
    if inc:
        r = mk("incident", text=clean(html.unescape(re.sub(r"<[^>]+>", "", inc.group(1))), 600))
        try:
            M.check_record(r, strict=True)
            out.append(r)
        except M.Bad as exc:
            skipped.append("incident: %s" % exc)
    rules = re.search(r'<section id="findings">(.*?)</section>', text, re.S)
    for li in re.findall(r"<li>(.*?)</li>", rules.group(1), re.S) if rules else []:
        r = mk("note", kind="rule", text=clean(html.unescape(re.sub(r"<[^>]+>", "", li)), 300))
        try:
            M.check_record(r, strict=True)
            out.append(r)
        except M.Bad as exc:
            skipped.append("rule: %s" % exc)
    pl = re.search(r'<div class="fact"><b>(\d+)</b><span>Parallel limit</span>', text)
    if pl:
        out.append(mk("note", kind="fact", name="parallel_limit", text=pl.group(1)))
    return out, skipped


def cmd_import(ctx, a):
    try:
        with open(a.src, "rb") as fh:
            raw = fh.read(IMPORT_MAX + 1)
    except OSError as exc:
        raise Refuse("cannot read %s (%s)" % (a.src, exc.strerror or type(exc).__name__))
    if len(raw) > IMPORT_MAX:
        raise Refuse("the file is over %d KB" % (IMPORT_MAX // 1024))
    text = raw.decode("utf-8", "replace")
    date = a.date
    if not date:
        m = re.search(r"Last updated (\d{4}-\d{2}-\d{2})", text)
        date = m.group(1) if m else None
    if not date or not re.match(r"^\d{4}-\d{2}-\d{2}$", date):
        raise Refuse("no date: pass --date YYYY-MM-DD (the events carry a time of day only)")
    try:
        records, skipped = import_records(text, date, a.tz_offset_hours)
    except (ValueError, IndexError, RecursionError) as exc:
        raise Refuse("the data block could not be read (%s)" % exc)
    keep = []
    f = ctx.folder() if ctx.vault else None
    for r in records:
        if f:
            target = os.path.join(f, (M.ITEM_PREFIX + r["item"] + M.ITEM_SUFFIX) if "item" in r else M.GLOBAL_FILE)
            if os.path.lexists(target):
                msg = "%s already has a journal: not imported again" % (r.get("item") or "the global journal")
                if msg not in skipped:
                    skipped.append(msg)
                continue
        keep.append(r)
    counts = {}
    for r in keep:
        counts[r["op"]] = counts.get(r["op"], 0) + 1
    print("import: %d record(s): %s; %d skipped" % (len(keep), ", ".join("%s %d" % kv for kv in sorted(counts.items())),
                                                   len(skipped)))
    for s in skipped:
        print("  skipped: " + s)
    if not keep:
        return 0
    if not ctx.dry:
        print("(writing through the queue)")
    return commit(ctx, keep)


# --- command line ----------------------------------------------------------------------------------------------------
def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--vault", help="the vault to write (required unless --dry-run)")
    common.add_argument("--dry-run", action="store_true", help="show the lines that would be queued; write nothing")
    common.add_argument("--session", help="originating session id (default: $CLAUDE_CODE_SESSION_ID)")
    common.add_argument("--json", action="store_true")
    ap = argparse.ArgumentParser(prog="gt_active.py", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add(name, **kw):
        return sub.add_parser(name, parents=[common], **kw)
    p = add("item")
    p.add_argument("id")
    p.add_argument("--group", choices=sorted(M.GROUP_ARG))
    for k in ITEM_FLAGS:
        p.add_argument("--" + k.replace("_", "-"), dest=k)
    p.add_argument("--builder-id")
    for k in ("name", "run", "step", "status"):
        p.add_argument("--wf-" + k, dest="wf_" + k)
    p = add("stage")
    p.add_argument("item")
    p.add_argument("name")
    p.add_argument("--state", required=True, choices=M.STAGE_STATES)
    p.add_argument("--verdict")
    p.add_argument("--tone", choices=M.TONES)
    p = add("evidence")
    p.add_argument("item")
    p.add_argument("text")

    p.add_argument("--test-cmd")
    p.add_argument("--counts")
    p.add_argument("--reviewer")
    p.add_argument("--builder-id")
    p.add_argument("--who")
    p = add("finding")
    p.add_argument("action", choices=("open", "close"))
    p.add_argument("item")
    p.add_argument("fid")
    p.add_argument("--severity", choices=M.SEVERITIES)
    p.add_argument("--text")
    p.add_argument("--family")
    p = add("round")
    p.add_argument("item")
    p.add_argument("--result", required=True, choices=("clean", "not-clean"))
    p.add_argument("--n", type=int)
    for k in ("high", "medium", "low"):
        p.add_argument("--" + k, type=int, default=0)
    p.add_argument("--family")

    p = add("decision")
    p.add_argument("action", choices=("open", "answer", "supersede"))
    p.add_argument("did")
    p.add_argument("--question")
    p.add_argument("--recommendation")
    p.add_argument("--answer")
    p.add_argument("--by")
    p = add("incident")
    p.add_argument("text", nargs="?")
    p.add_argument("--clear", action="store_true")
    p = add("note")
    p.add_argument("text")
    p.add_argument("--kind", required=True, choices=M.NOTE_KINDS)
    p.add_argument("--name", choices=M.FACT_NAMES)
    p = add("report")
    p.add_argument("item")
    p.add_argument("--who", required=True)
    p.add_argument("--role", choices=("reviewer", "builder"), default="reviewer")
    p.add_argument("--verdict", required=True)
    for k in ("high", "medium", "low"):
        p.add_argument("--" + k, type=int, default=0)
    p.add_argument("--family")
    p.add_argument("--finding", action="append")
    p.add_argument("--test-cmd")
    p.add_argument("--tests")
    p.add_argument("--summary")
    p.add_argument("--builder-id")
    p.add_argument("--n", type=int)
    p = add("import")
    p.add_argument("--from", dest="src", required=True, help="the hand-kept board's page (HTML) or its data block")
    p.add_argument("--date")
    p.add_argument("--tz-offset-hours", type=int, default=-6)
    p = sub.add_parser("show", parents=[common])
    p.add_argument("item", nargs="?")
    return ap


HANDLERS = {"item": cmd_item, "stage": cmd_stage, "evidence": cmd_evidence, "finding": cmd_finding, "round": cmd_round,
            "decision": cmd_decision, "incident": cmd_incident, "note": cmd_note, "report": cmd_report,
            "import": cmd_import, "show": cmd_show}


def main(argv=None):
    ap = build_parser()
    a = ap.parse_args(argv)
    try:
        ctx = Ctx(a)
    except Refuse as exc:
        print("gt_active: %s" % exc, file=sys.stderr)
        return 2
    try:
        return HANDLERS[a.cmd](ctx, a)
    except M.Bad as exc:
        print("gt_active: refused -- %s" % exc, file=sys.stderr)
        return 1
    except Refuse as exc:
        print("gt_active: refused -- %s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
