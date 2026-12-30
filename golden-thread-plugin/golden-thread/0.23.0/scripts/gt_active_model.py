#!/usr/bin/env python3
"""gt_active_model.py -- the Active View's judgement records (0.23.0, phase B): what a journal line is, how a line is checked,
and how a journal folds into an item card. Pure: no file, no process, no network. Shared by the writer
(gt_active.py, strict: a bad value is refused) and the reader (gt_active_data.py, lenient: a bad value is shown
normalised or withheld, never trusted).

The records live in the vault, one JSON object per line, in two kinds of .md file under Projects/golden-thread/active/:
    item-<id>.md      ops item, stage, evidence, finding, round -- one file per item (an append-only journal)
    active-global.md   ops decision, incident, note -- events, owner questions, the incident, findings not to repeat
Every line is written through the vault write queue (gt_write_queue.py, applied by gt_broker.py drain), never directly.

THE EVIDENCE LABEL IS NEVER A STORED CLAIM, AND NEVER EARNED BY TYPING. A line carries its proof (the test command and
the counts it ran; or the reviewer's id and the builder's id) and the reader derives the label from that proof again
(label_for), checking it against what the machine itself recorded (a Ground: the agent ids the recorder hook saw end, and
gt's test receipts). A stored `label` key is ignored, so a hand-edited line cannot read stronger than its proof, and
nothing re-labels an earlier line: a stronger label needs a new evidence line with its own proof.
    independent    a reviewer id that is an agent the recorder saw end, and a builder id that differs from it
    self-verified  the test command, the counts it printed (a digit), AND a passing gt test receipt for that same command
                   whose test count appears in the counts, made within a day before the line
    builder report something was offered as proof (a reviewer id, a command, counts) and the machine does not bear it
                   out, or the line is the builder's own (who == builder)
    unverified     nothing offered, nothing proved
A label does not expire (owner decision 2026-11-22): at WRITE time the writer signs the label it derived, an HMAC under
this machine's Active View key (active.key, under the Active View data folder in HOME, never the vault), over the item id, the record
kind and id, the label, a digest of the proof fields and the time; the line then also carries `sig` and `signed_label`.
At READ time a signature that verifies under the key on this machine shows `signed_label`; anything else (no signature,
no key, another machine's key, a changed field, a hand-edited label) is derived from the proof against the Ground as
above, so a line never reads stronger than its proof supports unless the machine itself signed it. The strike count is
not signed (it is recomputed from the rounds) and imported hand-kept labels are never signed.
"""
import calendar
import hashlib
import hmac
import json
import re
import sys
import time
import unicodedata
import os

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import gt_active_recorder as R                               # noqa: E402 -- the ONE display normaliser

SCHEMA = 1
ACTIVE_REL = "Projects/golden-thread/active"
GLOBAL_FILE = "active-global.md"
ITEM_PREFIX = "item-"
ITEM_SUFFIX = ".md"
LINE_MAX = 2000                       # one journal line, bytes
JOURNAL_WRITE_CAP = 400 * 1024        # the writer refuses to grow a journal past this (the reader's cap is larger)
JOURNAL_READ_CAP = 512 * 1024

GROUPS = ("Running", "Waiting on a verdict", "Closed", "Not started")
GROUP_ARG = {"running": GROUPS[0], "waiting": GROUPS[1], "closed": GROUPS[2], "not-started": GROUPS[3]}
STAGE_STATES = ("done", "now", "todo")
TONES = ("good", "bad", "warn")
SEVERITIES = ("high", "medium", "low")
SEVERITIES_ALL = SEVERITIES + ("unrated",)            # unrated: written only by the backfill (the CLI offers three)
RESULTS = ("CLEAN", "NOT CLEAN")
DECISION_STATES = ("open", "answered", "superseded")
NOTE_KINDS = ("event", "rule", "fact")
FACT_NAMES = ("parallel_limit", "installs_gated")
LABELS = ("self-verified", "independent", "builder report", "unverified")
STRIKE_LIMIT = 3
ITEM_OPS = ("item", "stage", "evidence", "finding", "round")
GLOBAL_OPS = ("decision", "incident", "note")

ITEM_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}\Z")
FID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,23}\Z")
WHO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}\Z")
RUN_ID_RE = re.compile(r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{4}\Z")
STEP_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}\Z")

# item field -> (cap, validator name or None)
ITEM_FIELDS = {"title": 120, "what": 300, "why": 300, "area": 200, "role": 80, "model": 40, "effort": 20,
               "started": 40, "deps": 400, "ledger_note": 200, "wf_name": 120, "wf_status": 160}
ITEM_FIELDS_ID = {"builder_id": WHO_RE, "wf_run": RUN_ID_RE, "wf_step": STEP_RE}
CAPS = {"stage": 40, "verdict": 120, "evidence": 520, "cmd": 200, "counts": 120, "finding": 300, "family": 120,
        "question": 300, "answer": 300, "recommendation": 300, "incident": 600, "note": 300, "summary": 400,
        "was": 40}
REJECTED = "[withheld: looked like a credential]"
WITHHELD_CTRL = "[withheld: control or invisible character]"
RECEIPT_WINDOW_S = 24 * 3600          # a test receipt backs a line made within this long after it
RECEIPT_SKEW_S = 120                  # and not more than this before it (clocks of one machine, a run recorded late)


class Bad(ValueError):
    """A value the writer refuses (the message says which field and why; never the value)."""


# --- text ------------------------------------------------------------------------------------------------------------
def secret_labels(text):
    """-> the credential-shape labels in text; a scan that cannot run raises Bad (the writer fails closed)."""
    try:
        import gt_secret_shapes
        return gt_secret_shapes.secret_findings(text)
    except Exception:                                       # noqa: BLE001
        raise Bad("the credential scan could not run, so nothing can be recorded")


def strict_text(value, cap, field, required=True):
    """The writer's check: one line, no control or invisible character, within cap, no credential shape.
    -> the NFC text (stripped), or None when empty and not required."""
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise Bad("%s is empty" % field)
        return None
    if not isinstance(value, str):
        raise Bad("%s is not text" % field)
    s = unicodedata.normalize("NFC", value).strip()
    for ch in s:
        cat = unicodedata.category(ch)
        if cat in ("Cc", "Cf", "Zl", "Zp", "Cs", "Co", "Cn"):
            raise Bad("%s holds a control or invisible character (one plain line only)" % field)
    if len(s) > cap:
        raise Bad("%s is %d characters; the limit is %d" % (field, len(s), cap))
    found = secret_labels(s)
    if found:
        raise Bad("%s looks like a credential (%s); nothing recorded" % (field, ", ".join(found)))
    return s


def lenient_text(value, cap):
    """The reader's check: the shared normaliser, then the credential scan (a hit or a scan that cannot run is
    withheld). Never raises."""
    return R._secret_free(R.show(value, cap))


def strict_id(value, rx, field):
    if not isinstance(value, str) or not rx.match(value):
        raise Bad("%s is not a valid id" % field)
    return value


def strict_int(value, lo, hi, field):
    if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
        raise Bad("%s must be a whole number from %d to %d" % (field, lo, hi))
    return value


def lenient_int(value, lo, hi):
    return value if isinstance(value, int) and not isinstance(value, bool) and lo <= value <= hi else None


def enum(value, allowed, field):
    if value not in allowed:
        raise Bad("%s must be one of: %s" % (field, ", ".join(allowed)))
    return value


# --- the evidence label ----------------------------------------------------------------------------------------------
class Ground:
    """What a label is checked against, read from the machine by gt_active_data (this module stays pure):
    agents    the ids of agents the recorder hook saw END (a SubagentStop, or a foreground end), from its journals
    receipts  (what, tests, at) of every PASSING gt test receipt (gt_test_receipt.py's ledger)
A Ground with neither proves nothing: every offered proof then reads as unproven."""

    def __init__(self, agents=(), receipts=(), key=None):
        self.agents = frozenset(agents)
        self.receipts = tuple(receipts)
        self.key = key                      # this machine's Active View key (bytes) or None; used only to verify, never shown

    def __repr__(self):
        return "Ground(agents=%d, receipts=%d, key=%s)" % (len(self.agents), len(self.receipts),
                                                           "present" if self.key else "absent")


NO_GROUND = Ground()


def epoch_of(t):
    """-> epoch seconds of a record's `t` (YYYY-MM-DDTHH:MM:SSZ), or None."""
    try:
        return calendar.timegm(time.strptime(t, "%Y-%m-%dT%H:%M:%SZ"))
    except (TypeError, ValueError, OverflowError):
        return None


def _is_withheld(v):
    """A text the reader withheld (a credential shape, a control character) or an empty one: never proof."""
    return not v or v in (REJECTED, WITHHELD_CTRL)


def receipt_backs(cmd, counts, t, ground):
    """True when a passing test receipt names exactly this command, its test count is a whole number in counts, and it
    was made no more than a day before this line (nor after it)."""
    if _is_withheld(cmd) or not counts:
        return False
    at = epoch_of(t)
    if at is None:
        return False
    nums = {int(x) for x in re.findall(r"(?<![0-9])[0-9]{1,9}(?![0-9])", counts)}
    for what, tests, rat in ground.receipts:
        if what == cmd and tests in nums and tests > 0 and at - RECEIPT_WINDOW_S <= rat <= at + RECEIPT_SKEW_S:
            return True
    return False


def label_for(cmd, counts, reviewer, builder, who=None, t=None, ground=None):
    """-> (label, note). The label the PROOF earns, checked against the ground; note says why an offered proof failed
    (None when nothing was offered or it held). See the module docstring."""
    g = ground if ground is not None else NO_GROUND
    note = None
    if reviewer:
        if not builder:
            note = "no builder id to differ from"
        elif reviewer == builder:
            note = "the reviewer is the builder"
        elif reviewer not in g.agents:
            note = "the reviewer id is not an agent the recorder saw end"
        else:
            return "independent", None
    if receipt_backs(cmd, counts, t, g):
        return "self-verified", None
    if cmd and counts:
        note = note or "no passing test receipt for this command and count"
    offered = bool(reviewer) or bool(cmd) or bool(counts)
    if offered or (who and builder and who == builder):
        return "builder report", note
    return "unverified", None


# --- the signed label ------------------------------------------------------------------------------------------------
KEY_NAME = "active.key"                # in the Active View data folder under HOME (gt_active_recorder.active_dir), never the vault
KEY_BYTES = 32
SIG_DOMAIN = b"gt-active-label\x00"
SIG_RE = re.compile(r"^hmac-sha256:[0-9a-f]{64}\Z")
PROOF_FIELDS = ("cmd", "counts", "reviewer", "builder", "who")
SIG_NOTES = {
    "malformed": "the line's signature is malformed; its label is derived from the proof instead",
    "nokey": "the line's signature cannot be checked here (no usable Active View key on this machine); its label is derived "
             "from the proof instead",
    "bad": "the line's signature does not verify (another machine's key, a changed line, or a hand edit); its label is "
           "derived from the proof instead",
}


def proof_digest(r):
    """-> sha256 hex of the proof fields (cmd, counts, reviewer, builder, who) of a line, or None when one is not text."""
    parts = {}
    for k in PROOF_FIELDS:
        v = r.get(k)
        if v is not None and not isinstance(v, str):
            return None
        parts[k] = v
    return hashlib.sha256(json.dumps(parts, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
                          .encode("ascii")).hexdigest()


def label_sig(key, item, kind, rid, label, digest, t):
    """-> `hmac-sha256:<hex>`: the signature over what makes a label this line's, under this machine's key."""
    msg = json.dumps({"item": item, "kind": kind, "rid": rid, "label": label, "proof": digest, "t": t}, sort_keys=True,
                     separators=(",", ":"), ensure_ascii=True).encode("ascii")
    return "hmac-sha256:" + hmac.new(key, SIG_DOMAIN + msg, hashlib.sha256).hexdigest()


def sign_evidence(key, c, label):
    """-> (signed_label, sig) for a checked evidence record c (strict output) under key, for the label it was derived as."""
    return label, label_sig(key, c["item"], c["op"], c["n"], label, proof_digest(c), c["t"])


def sig_verifies(key, raw, out):
    """True when raw's `sig` is the signature of its `signed_label` over this line, under key. raw is the line as read
    (the proof digest is taken from it, not from the normalised copy); out has the checked item, id and time."""
    if not key or not isinstance(key, (bytes, bytearray)):
        return False
    digest = proof_digest(raw)
    if digest is None:
        return False
    want = label_sig(bytes(key), out.get("item"), out.get("op"), out.get("n"), raw.get("signed_label"), digest,
                     out.get("t"))
    got = raw.get("sig")
    return isinstance(got, str) and hmac.compare_digest(got.encode("ascii", "replace"), want.encode("ascii"))


def family_key(family):
    return re.sub(r"[\W_]+", "-", (family or "").casefold()).strip("-")


def strike_after(previous_rounds, result, family):
    """The strike count of a new round: a NOT CLEAN round on the family the previous round was NOT CLEAN on counts one
    more; any other NOT CLEAN round is strike 1; a CLEAN round is 0 (the family closed, no strike)."""
    if result == "CLEAN":
        return 0
    if previous_rounds:
        p = previous_rounds[-1]
        if p.get("result") == "NOT CLEAN" and family_key(p.get("family")) == family_key(family):
            return min(9, (p.get("strike") or 0) + 1)
    return 1


def escalation_line(strike, family):
    if strike < STRIKE_LIMIT:
        return None
    return ('strike %d of %d on family "%s": three strikes on one problem at this model. The ladder moves one rung '
            'up and retries in fresh context with the whole family and the ledger; at Top it redesigns; after '
            'three strikes on the redesign it goes to the owner.' % (strike, STRIKE_LIMIT, family))


# --- one record: check (strict) or normalise (lenient) ---------------------------------------------------------------
def check_record(r, strict, ground=None):
    """The ONE shape of a journal line. strict (writer): a bad field raises Bad, nothing is changed. lenient (reader):
    -> a normalised dict, or None when the line is not a record at all; a bad TEXT is withheld, a bad enum or id
    makes the line None. Unknown keys are dropped."""
    if not isinstance(r, dict) or r.get("v") != SCHEMA:
        if strict:
            raise Bad("not a v%d record" % SCHEMA)
        return None
    op = r.get("op")
    if op not in ITEM_OPS + GLOBAL_OPS:
        if strict:
            raise Bad("unknown op")
        return None
    try:
        out = _check(r, op, strict, ground)
    except Bad:
        if strict:
            raise
        return None
    return out


def has_unsafe_char(value):
    """True when a text holds a character the writer refuses (control, invisible, unassigned)."""
    return isinstance(value, str) and any(
        unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp", "Cs", "Co", "Cn")
        for ch in unicodedata.normalize("NFC", value).strip())


def _txt(r, key, cap, strict, required=False, label=None, proof=False):
    """proof: a field a label rests on. The reader shows other text normalised (controls escaped), but a proof field
    that the writer would have refused is withheld whole: its escaped form still holds digits and letters."""
    v = r.get(key)
    if strict:
        return strict_text(v, cap, label or key, required)
    if v is None or v == "":
        if required:
            raise Bad(key)
        return None
    if proof and has_unsafe_char(v):
        return WITHHELD_CTRL
    return lenient_text(v, cap)


def _check(r, op, strict, ground=None):
    out = {"v": SCHEMA, "op": op}
    n = r.get("n")
    if not isinstance(n, str) or not re.match(r"^[0-9]{10,16}-[0-9a-f]{4}$", n):
        raise Bad("n")
    t = r.get("t")
    if not isinstance(t, str) or not re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$", t):
        raise Bad("t")
    out["n"], out["t"] = n, t
    by = r.get("by")
    if by is not None:
        if not isinstance(by, str) or not WHO_RE.match(by):
            if strict:
                raise Bad("by is not a valid id")
        else:
            out["by"] = by
    if op in ITEM_OPS:
        out["item"] = strict_id(r.get("item"), ITEM_ID_RE, "item")
    if op == "item":
        got = 0
        g = r.get("group")
        if g is not None:
            out["group"] = enum(g, GROUPS, "group")
            got += 1
        for k, cap in ITEM_FIELDS.items():
            v = _txt(r, k, cap, strict)
            if v is not None:
                out[k] = v
                got += 1
        for k, rx in ITEM_FIELDS_ID.items():
            if r.get(k) is not None:
                out[k] = strict_id(r.get(k), rx, k)
                got += 1
        if not got:
            raise Bad("an item record sets at least one field")
    elif op == "stage":
        out["name"] = _txt(r, "name", CAPS["stage"], strict, True, "stage name")
        out["state"] = enum(r.get("state"), STAGE_STATES, "state")
        v = _txt(r, "verdict", CAPS["verdict"], strict)
        if v is not None:
            out["verdict"] = v
        if r.get("tone") is not None:
            out["tone"] = enum(r.get("tone"), TONES, "tone")
    elif op == "evidence":
        out["text"] = _txt(r, "text", CAPS["evidence"], strict, True, "evidence text")

        for k in ("cmd", "counts"):
            v = _txt(r, k, CAPS[k], strict, proof=True)
            if v is not None:
                out[k] = v
        for k in ("reviewer", "builder", "who"):
            if r.get(k) is not None:
                out[k] = strict_id(r.get(k), WHO_RE, k)
        v = _txt(r, "was", CAPS["was"], strict)
        if v is not None:
            out["was"] = v
        out["label"], _ = label_for(out.get("cmd"), out.get("counts"), out.get("reviewer"), out.get("builder"),
                                    out.get("who"), out["t"], ground)           # derived here, never read from the line
        if r.get("sig") is not None or r.get("signed_label") is not None:
            well = isinstance(r.get("sig"), str) and SIG_RE.match(r["sig"]) and r.get("signed_label") in LABELS
            if strict:
                if not well:
                    raise Bad("sig and signed_label come together, as hmac-sha256:<64 hex> and a label")
                out["sig"], out["signed_label"] = r["sig"], r["signed_label"]   # shape only: the queue cannot hold the key
            elif not well:
                out["sig_note"] = SIG_NOTES["malformed"]
            elif ground is not None and sig_verifies(ground.key, r, out):
                out["label"], out["signed"] = r["signed_label"], True           # the machine signed it: it does not expire
            else:
                out["sig_note"] = SIG_NOTES["bad" if ground is not None and ground.key else "nokey"]
    elif op == "finding":
        out["fid"] = strict_id(r.get("fid"), FID_RE, "finding id")
        out["state"] = enum(r.get("state"), ("open", "closed"), "state")
        if out["state"] == "open":
            out["sev"] = enum(r.get("sev"), SEVERITIES_ALL, "severity")
            out["text"] = _txt(r, "text", CAPS["finding"], strict, True, "finding text")
        else:
            if r.get("sev") is not None:
                out["sev"] = enum(r.get("sev"), SEVERITIES_ALL, "severity")
            v = _txt(r, "text", CAPS["finding"], strict)
            if v is not None:
                out["text"] = v
        v = _txt(r, "family", CAPS["family"], strict)
        if v is not None:
            out["family"] = v
    elif op == "round":
        out["rn"] = strict_int(r.get("rn"), 1, 999, "round number")
        out["result"] = enum(r.get("result"), RESULTS, "result")
        for k in ("high", "medium", "low"):
            out[k] = strict_int(r.get(k, 0), 0, 9999, k)
        v = _txt(r, "family", CAPS["family"], strict, out["result"] == "NOT CLEAN", "family")
        if v is not None:
            out["family"] = v
        out["strike"] = strict_int(r.get("strike", 0), 0, 9, "strike")
    elif op == "decision":
        out["did"] = strict_id(r.get("did"), FID_RE, "decision id")
        out["state"] = enum(r.get("state"), DECISION_STATES, "state")
        v = _txt(r, "question", CAPS["question"], strict, out["state"] == "open", "question")
        if v is not None:
            out["question"] = v
        for k, cap in (("rec", CAPS["recommendation"]), ("answer", CAPS["answer"])):
            v = _txt(r, k, cap, strict, k == "answer" and out["state"] == "answered", k)
            if v is not None:
                out[k] = v
        if r.get("by_did") is not None:
            out["by_did"] = strict_id(r.get("by_did"), FID_RE, "superseded by")
    elif op == "incident":
        if r.get("cleared") is True:
            out["cleared"] = True
        else:
            out["text"] = _txt(r, "text", CAPS["incident"], strict, True, "incident text")
    elif op == "note":
        out["kind"] = enum(r.get("kind"), NOTE_KINDS, "kind")
        out["text"] = _txt(r, "text", CAPS["note"], strict, True, "note text")
        if out["kind"] == "fact":
            out["name"] = enum(r.get("name"), FACT_NAMES, "fact name")
    return out


# --- folding a journal into a card -----------------------------------------------------------------------------------
def _sort_key(r):
    return (r["t"], r["n"])


def fold_item(item_id, records):
    """records: checked item-journal records for this item. -> the card dict (see active.html for how it is drawn)."""
    card = {"id": item_id, "group": GROUPS[3], "title": item_id, "what": "", "why": "", "area": "", "role": "",
            "model": "", "effort": "", "started": "", "deps": "", "ledger_note": "", "builder_id": "",
            "wf": {"name": "", "run": "", "step": "", "status": ""}, "had_item_record": False}
    stages, evidence, findings, rounds, updated = {}, [], {}, [], ""
    for r in sorted(records, key=_sort_key):
        op = r["op"]
        updated = max(updated, r["t"])
        if op == "item":
            card["had_item_record"] = True
            for k in ("group", "title", "what", "why", "area", "role", "model", "effort", "started", "deps",
                      "ledger_note", "builder_id"):
                if k in r:
                    card[k] = r[k]
            for k in ("name", "run", "step", "status"):
                if "wf_" + k in r:
                    card["wf"][k] = r["wf_" + k]
        elif op == "stage":
            s = stages.setdefault(r["name"], {"name": r["name"], "state": "todo", "verdict": "", "tone": ""})
            s["state"] = r["state"]
            if "verdict" in r:
                s["verdict"] = r["verdict"]
            if "tone" in r:
                s["tone"] = r["tone"]
        elif op == "evidence":
            e = {"text": r["text"], "label": r["label"], "t": r["t"]}
            for k in ("cmd", "counts", "who", "was", "signed", "sig_note"):
                if k in r:
                    e[k] = r[k]
            evidence.append(e)
        elif op == "finding":
            f = findings.setdefault(r["fid"], {"fid": r["fid"], "sev": "unrated", "family": "", "text": "",
                                               "state": "open"})
            for k in ("sev", "family", "text"):
                if k in r:
                    f[k] = r[k]
            f["state"] = r["state"]
        elif op == "round":
            strike = strike_after(rounds, r["result"], r.get("family"))
            rounds.append({"rn": r["rn"], "result": r["result"], "high": r["high"], "medium": r["medium"],
                           "low": r["low"], "family": r.get("family", ""), "strike": strike})
    card["stages"] = list(stages.values())
    card["evidence"] = evidence[::-1]                                # newest first
    card["findings"] = [f for f in findings.values() if f["state"] == "open"]
    card["findings_closed"] = sum(1 for f in findings.values() if f["state"] == "closed")
    card["rounds"] = rounds[-5:]
    card["rounds_total"] = len(rounds)
    last = rounds[-1] if rounds else None
    card["strike"], card["family"], card["escalate"] = 0, "", None
    if last is None:
        card["ledger"] = card["ledger_note"] or "No strike recorded."
    elif last["result"] == "CLEAN":
        card["ledger"] = "Round %d CLEAN%s: no strike." % (last["rn"], (' (family "%s" closed)' % last["family"])
                                                           if last["family"] else "")
    else:
        card["strike"], card["family"] = last["strike"], last["family"]
        card["ledger"] = 'Family "%s": strike %d of %d.' % (last["family"], last["strike"], STRIKE_LIMIT)
        card["escalate"] = escalation_line(last["strike"], last["family"])
    card["updated"] = updated
    return card


def fold_global(records):
    events, rules, facts, decisions, incident = [], [], {}, {}, None
    for r in sorted(records, key=_sort_key):
        op = r["op"]
        if op == "note":
            if r["kind"] == "event":
                events.append({"t": r["t"], "text": r["text"]})
            elif r["kind"] == "rule":
                if r["text"] not in rules:
                    rules.append(r["text"])
            else:
                facts[r["name"]] = r["text"]
        elif op == "decision":
            d = decisions.setdefault(r["did"], {"did": r["did"], "state": "open", "question": "", "rec": "",
                                                "answer": "", "by_did": "", "t": r["t"]})
            d["state"] = r["state"]
            for k in ("question", "rec", "answer", "by_did"):
                if k in r:
                    d[k] = r[k]
        elif op == "incident":
            incident = None if r.get("cleared") else {"text": r["text"], "t": r["t"]}
    order = {"open": 0, "answered": 1, "superseded": 2}
    dl = sorted(decisions.values(), key=lambda d: (order[d["state"]], d["t"]))
    return {"events": events[::-1], "rules": rules, "facts": facts, "decisions": dl, "incident": incident}
