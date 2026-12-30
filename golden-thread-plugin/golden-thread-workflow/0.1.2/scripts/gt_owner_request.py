#!/usr/bin/env python3
"""gt_owner_request.py -- owner requests: what waits for the owner, bound to a hash, and how it may be answered
(design-27 D7 section 9, package P11).

    gt_owner_request.py ask      --gate G --id REQUEST_ID --bind JSON [--choices A,B] [--message TEXT] [--ttl S]
    gt_owner_request.py list     [--json]
    gt_owner_request.py show     REQUEST_ID
    gt_owner_request.py withdraw REQUEST_ID
    gt_owner_request.py phone    is the phone route available here? (exit 0 yes, 1 no)

A REQUEST is a record of what waits: {request_id, gate, bind, choices, message, action_hash = card_hash(bind,
choices, message) -- sha256 of the canonical {bind, choices, message}, so the text a card shows is part of what is
approved -- created, refreshed, expires (<= 600 s, the deadline a phone statement may carry), route}. It is written
600 in ~/.claude/golden-thread/owner-requests/ (folders 700). It is NEVER an answer: nothing reads an answer from it,
and a consumer never trusts its action_hash either -- every consumer recomputes the hash from its own state when the
owner answers. A message holds no control characters; everything printed is escaped (shown()).

HOW A REQUEST IS ANSWERED (the only two ways):
  1. The Mac (the fallback, and the only route until D2's P9 is built): the consumer's own command, at the owner's own
     terminal, asks with gt_workflow.present() (`gt_workflow.py run ... --confirm STEP`, `gt_review_loop.py answer
     ITEM ...`, `release_gate.py owner ...`). A pipe, Claude's Bash tool, `!` and a scheduler have no terminal.
  2. The phone (P9): answer_with_proof(). The proof is P9's WebAuthn assertion over a statement {client_id,
     request_id, action_hash, nonce, expires, decision} (anchor-sessions-and-t3.md 4.3). P9's verifier says only "an
     enrolled device-bound key signed exactly these statement bytes, with user verification"; this file then checks
     the binding itself: the request id and the action hash are the consumer's, the decision is one of the choices,
     the statement has not expired and expires at most 600 s ahead, and neither the nonce nor this card (request id
     and action hash) was used. The used markers are files under HOME (owner-requests/used/): they stop a replay
     while they exist; removing them, or another HOME, lets a still-live statement (at most 600 s) through again,
     where the consumer's own state has not moved on (a done step, a new ledger head).
A FILE RECORD NEVER ANSWERS: the proof bytes count only after the P9 verifier accepts them, and until P9 is built
there is no verifier, so every proof is refused (phone_verifier() below is the seam P9 fills).

Exit codes: 0 ok | 1 no (phone: unavailable) | 2 refused or unusable input.
"""
import argparse
import hashlib
import hmac
import json
import os
import re
import sys
import tempfile
import time

V = 1
MAX_TTL = 600                       # D7 9 and D2 4.3: a statement expires at most 600 s after it is made
PROOF_CAP = 64 * 1024
STALE_AFTER = 7 * 86400             # a request nobody refreshed or withdrew for a week is dropped from `list`
MESSAGE_CAP = 2000
LIST_CAP = 50
# gate -> may it go to the phone once P9 is built (the D7 section 9 table). Secrets findings stay on the Mac (the
# values never leave it), G2 is the Touch ID sensor, G3 is the work-Mac session's reply compared by script.
GATES = {"you": True, "park": True, "plan": True, "G1": True, "G4": True, "device": True,
         "secrets": False, "G2": False, "G3": False}
REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,119}$")
CHOICE_RE = re.compile(r"^[a-z0-9](?:[a-z0-9 _.-]{0,38}[a-z0-9_.-])?$")     # no leading or trailing space
# what a terminal may act on: C0 (newline and tab included), DEL, C1 (U+009B CSI included), and the bidi and mark
# controls that reorder or hide text
CONTROL_RE = re.compile("[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
NONCE_RE = re.compile(r"^[A-Za-z0-9_.:-]{8,128}$")
CLIENT_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
STATEMENT_KEYS = ("action_hash", "client_id", "decision", "expires", "nonce", "request_id")


class Refused(Exception):
    pass


def canonical(obj):
    """Sorted keys, no whitespace, UTF-8 (the one canonical form, D7 13 R5)."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def action_hash(bind):
    return hashlib.sha256(canonical(bind).encode("utf-8")).hexdigest()


def card_hash(bind, choices, message):
    """The action hash of a request: what it binds, its choices and the text its card shows."""
    return action_hash({"bind": bind, "choices": list(choices), "message": message})


def shown(text):
    """`text` safe to print to a terminal: every control character becomes a visible \\xNN / \\uNNNN escape."""
    return CONTROL_RE.sub(lambda m: "\\x%02x" % ord(m.group()) if ord(m.group()) < 0x100
                          else "\\u%04x" % ord(m.group()), str(text))


def root():
    """Fixed under the home folder: no environment variable or argument moves it."""
    return os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "owner-requests")


def _name(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


def request_path(request_id):
    return os.path.join(root(), "open", _name(request_id) + ".json")


def _private_dir(d):
    """`d` (under root()) and every folder between it and root(), created 700 (makedirs sets the leaf's mode only)."""
    r = root()
    for p in (r, d) if d != r else (r,):
        os.makedirs(p, mode=0o700, exist_ok=True)
        if os.name != "nt":
            os.chmod(p, 0o700)


def _write_private(path, text):
    d = os.path.dirname(path)
    _private_dir(d)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _time(v):
    """A finite number of seconds, or None."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    try:
        f = float(v)
    except OverflowError:
        return None
    return f                        # nan and inf fail the expiry checks by themselves (never now < nan; inf too far)


def _finite(v):
    """A record time: finite, so `list --json` and `show` print strict JSON (no NaN or Infinity)."""
    f = _time(v)
    return f is not None and f == f and f not in (float("inf"), float("-inf"))


def check_choices(choices):
    if not isinstance(choices, list) or not 1 <= len(choices) <= 8:
        raise Refused("choices must be a list of 1 to 8 short answers")
    for c in choices:
        if not (isinstance(c, str) and CHOICE_RE.fullmatch(c)):
            raise Refused("choice %r is not a short answer" % (c,))
    if len(set(choices)) != len(choices):
        raise Refused("choices must not repeat")
    return list(choices)


# ----------------------------------------------------------------------------------------------------------------
# THE PHONE SEAM (D2 P9). P9 fills phone_verifier() below; it may also have to change check_statement's decision
# rule: gt_approval's statement takes `decision` as allow or deny only (gt_approval.py DECISIONS), while an owner
# request needs one of its choices, so P9 either carries the choice in the signed statement or binds it into the
# action hash (one hash per choice, decision allow), and changes the decision check here to match (the D2 P9
# condition, anchor-sessions-and-t3.md 4.3). The verifier's contract:
#   phone_verifier() -> None when the phone route is not available on this machine (P9 not built, no
#     `approve_effects` client, no enrolled webauthn-device-bound key, no bridge), or a callable
#     verify(proof: bytes) -> dict, which returns the statement {client_id, request_id, action_hash, nonce, expires,
#     decision} only when a WebAuthn assertion with userVerification "required", by a key enrolled through
#     gt_phone_relay.py passkey (gt_approval "webauthn-device-bound"), signs exactly canonical(statement); it raises
#     ValueError on anything else. It checks the signature, the key and the sign count, nothing about the request.
#   The verifier is loaded from code P9 ships in the sealed install, never from a path an environment variable, a
#   stray HOME file or an argument names (the M10 rule present() follows).
# Until then there is no verifier: route() is "mac" for every gate and every proof is refused.
# ----------------------------------------------------------------------------------------------------------------

def phone_verifier():
    return None


def route(gate):
    if gate not in GATES:
        raise Refused("unknown gate %r (one of: %s)" % (gate, ", ".join(sorted(GATES))))
    return "phone" if GATES[gate] and phone_verifier() is not None else "mac"


# ----------------------------------------------------------------------------------------------------------------
# requests (what waits; never an answer)
# ----------------------------------------------------------------------------------------------------------------

def ask(gate, request_id, bind, choices, message="", ttl=MAX_TTL, now=None):
    """Raise (or refresh) the request. The same request id with the same hash keeps its record and moves `expires`;
    a different hash replaces it (what it binds changed, so an older statement no longer fits)."""
    now = time.time() if now is None else now
    r = route(gate)
    if not (isinstance(request_id, str) and REQUEST_ID_RE.fullmatch(request_id)):
        raise Refused("request id %r is not a short id" % (request_id,))
    if not isinstance(bind, dict) or not bind:
        raise Refused("--bind is one JSON object: what the answer approves")
    choices = check_choices(choices)
    if not isinstance(ttl, (int, float)) or isinstance(ttl, bool) or not 0 < ttl <= MAX_TTL:
        raise Refused("--ttl is 1 to %d seconds" % MAX_TTL)
    message = "" if message is None else message
    if not isinstance(message, str) or len(message) > MESSAGE_CAP:
        raise Refused("the message is text of at most %d characters" % MESSAGE_CAP)
    if CONTROL_RE.search(message):
        raise Refused("the message holds a control character (escape codes, newlines and bidi marks are refused)")
    rec = {"v": V, "request_id": request_id, "gate": gate, "bind": bind, "choices": choices, "message": message,
           "action_hash": card_hash(bind, choices, message), "created": now, "refreshed": now, "expires": now + ttl,
           "route": r}
    old = _read_json(request_path(request_id))
    if isinstance(old, dict) and old.get("action_hash") == rec["action_hash"] and old.get("request_id") == request_id \
            and _time(old.get("created")) is not None:
        rec["created"] = _time(old["created"])
    _write_private(request_path(request_id), json.dumps(rec, indent=2, sort_keys=True) + "\n")
    return rec


def withdraw(request_id):
    try:
        os.unlink(request_path(request_id))
        return True
    except OSError:
        return False


def valid_record(rec, name):
    """A record `list`, the hook and the tick may use: its own file name, a short id, a known gate, valid choices,
    finite times. Anything else is skipped, never an error (a planted file is information only)."""
    try:
        return (isinstance(rec, dict) and isinstance(rec.get("request_id"), str)
                and REQUEST_ID_RE.fullmatch(rec["request_id"]) is not None and name == _name(rec["request_id"]) + ".json"
                and rec.get("gate") in GATES and check_choices(rec.get("choices")) is not None
                and _finite(rec.get("created")) and _finite(rec.get("refreshed", rec.get("created"))))
    except Refused:
        return False


def open_requests(now=None, include_stale=False):
    """The open requests, oldest first. A record that is not valid_record() is skipped; one not refreshed for
    STALE_AFTER is skipped too unless `include_stale` (the tick, which withdraws it)."""
    now = time.time() if now is None else now
    d = os.path.join(root(), "open")
    out = []
    try:
        names = sorted(os.listdir(d))
    except OSError:
        return out
    for n in names:
        if not n.endswith(".json"):
            continue
        rec = _read_json(os.path.join(d, n))
        if not valid_record(rec, n):
            continue
        if not include_stale and now - _time(rec.get("refreshed", rec["created"])) > STALE_AFTER:
            continue
        out.append(rec)
    return sorted(out, key=lambda r: (_time(r["created"]), r["request_id"]))


# ----------------------------------------------------------------------------------------------------------------
# the phone answer (P9): the binding, checked here
# ----------------------------------------------------------------------------------------------------------------

def _same(got, want):
    """Constant-time equal for two strings; a non-ASCII value (compare_digest would raise on it) is simply unequal."""
    return isinstance(got, str) and got.isascii() and want.isascii() and hmac.compare_digest(got, want)


def check_statement(stmt, request_id, want_hash, choices, now):
    """-> the decision. `request_id`, `want_hash` and `choices` come from the CONSUMER's own state, never from the
    proof or a request record."""
    if not isinstance(stmt, dict) or tuple(sorted(stmt)) != STATEMENT_KEYS:
        raise Refused("the phone statement does not have exactly the keys %s" % ", ".join(STATEMENT_KEYS))
    if not _same(stmt["request_id"], request_id):
        raise Refused("the proof answers another request, not %s" % request_id)
    if not (isinstance(stmt["action_hash"], str) and HEX64_RE.fullmatch(stmt["action_hash"])
            and _same(stmt["action_hash"], want_hash)):
        raise Refused("the proof approves something else: its action hash is not what waits now")
    exp = _time(stmt["expires"])
    if exp is None:
        raise Refused("the statement's expiry is not a time")
    if not now < exp:
        raise Refused("the proof expired")
    if exp - now > MAX_TTL:
        raise Refused("the statement expires more than %d s ahead" % MAX_TTL)
    if not (isinstance(stmt["nonce"], str) and NONCE_RE.fullmatch(stmt["nonce"])):
        raise Refused("the statement's nonce is not one")
    if not (isinstance(stmt["client_id"], str) and CLIENT_RE.fullmatch(stmt["client_id"])):
        raise Refused("the statement's client id is not one")
    if not (isinstance(stmt["decision"], str) and stmt["decision"] in choices):
        raise Refused("the decision is not one of the choices (%s)" % ", ".join(choices))
    return stmt["decision"]


def _mark(path):
    """Create `path` once (O_EXCL), mode 600 in a 700 folder. -> False when it was already there."""
    _private_dir(os.path.dirname(path))
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    except FileExistsError:
        return False
    os.close(fd)
    return True


def consume(request_id, want_hash, nonce):
    """A statement is used once and a card is answered once: an O_EXCL marker for each, the nonce first. The card is
    the request id AND its action hash, so a request id raised again for a new state (a park with a new ledger head)
    is a new card that takes a new proof."""
    used = os.path.join(root(), "used")
    if not _mark(os.path.join(used, "n-" + _name(nonce))):
        raise Refused("the proof was used before (a replay)")
    if not _mark(os.path.join(used, "r-" + _name(request_id + "\n" + want_hash))):
        raise Refused("request %s was answered before (a replay)" % request_id)


def answer_with_proof(proof_path, request_id, want_hash, choices, answer=None, now=None):
    """-> (decision, statement). The phone answer: refused unless P9's verifier accepts the proof, and then only
    when the statement binds exactly this request (check_statement) and was never used."""
    verify = phone_verifier()
    if verify is None:
        raise Refused("the phone route needs D2's P9, which is not built here: answer at the Mac, at your own "
                      "terminal (a file never answers)")
    if not choices:
        raise Refused("a step without choices is answered at the Mac only")
    choices = check_choices(list(choices))
    try:
        with open(proof_path, "rb") as fh:
            data = fh.read(PROOF_CAP + 1)
    except OSError as e:
        raise Refused("the proof cannot be read: %s" % (e.strerror or e))
    if len(data) > PROOF_CAP:
        raise Refused("the proof is over %d bytes" % PROOF_CAP)
    try:
        stmt = verify(data)
    except Exception as e:                                       # noqa: BLE001 -- any failure is a refusal
        raise Refused("not a phone proof the enrolled key signed (%s)" % type(e).__name__)
    now = time.time() if now is None else now
    decision = check_statement(stmt, request_id, want_hash, choices, now)
    if answer is not None and answer != decision:
        raise Refused("the proof decides %r, not %r" % (decision, answer))
    consume(request_id, want_hash, stmt["nonce"])
    withdraw(request_id)
    return decision, stmt


# ----------------------------------------------------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------------------------------------------------

def cmd_ask(a):
    try:
        bind = json.loads(a.bind)
    except ValueError:
        raise Refused("--bind is one JSON object")
    choices = [c.strip() for c in a.choices.split(",")] if a.choices else ["yes"]
    rec = ask(a.gate, a.id, bind, choices, a.message or "", a.ttl)
    print(printable(rec))
    return 0


def printable(obj):
    """JSON for a terminal: every non-ASCII character escaped, so no control or bidi character is printed raw."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def cmd_list(a):
    reqs = open_requests()
    if a.json:
        print(printable({"requests": reqs[:LIST_CAP], "more": max(0, len(reqs) - LIST_CAP)}))
        return 0
    if not reqs:
        print("no owner request waits")
    for r in reqs[:LIST_CAP]:
        print(shown("%s  %s  %s  hash %s  (%s)" % (r["request_id"], r["gate"], "|".join(r["choices"]),
                                                  str(r.get("action_hash"))[:12], r.get("route"))))
    if len(reqs) > LIST_CAP:
        print("... and %d more (gt_owner_request.py list --json)" % (len(reqs) - LIST_CAP))
    return 0


def cmd_show(a):
    rec = _read_json(request_path(a.request_id))
    if not isinstance(rec, dict) or rec.get("request_id") != a.request_id:
        raise Refused("no open request %s" % shown(a.request_id)[:130])
    print(printable(rec))
    return 0


def cmd_withdraw(a):
    print(printable({"request_id": a.request_id, "withdrawn": withdraw(a.request_id)}))
    return 0


def cmd_phone(a):
    ok = phone_verifier() is not None
    print(canonical({"phone": "available" if ok else "unavailable",
                     "why": None if ok else "D2's P9 (the phone approval route) is not built: owner requests are "
                                            "answered at the Mac"}))
    return 0 if ok else 1


def parser():
    ap = argparse.ArgumentParser(prog="gt_owner_request.py", description="owner requests (D7 section 9)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("ask", help="raise or refresh a request (what waits; never an answer)")
    p.add_argument("--gate", required=True, choices=sorted(GATES))
    p.add_argument("--id", required=True)
    p.add_argument("--bind", required=True, help="one JSON object: what an answer approves (hashed)")
    p.add_argument("--choices", help="comma-separated answers (default: yes)")
    p.add_argument("--message")
    p.add_argument("--ttl", type=int, default=MAX_TTL)
    p = sub.add_parser("list", help="the open requests")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("show")
    p.add_argument("request_id")
    p = sub.add_parser("withdraw")
    p.add_argument("request_id")
    sub.add_parser("phone", help="is the phone route available (exit 0) or not (exit 1)")
    return ap


def main(argv=None):
    a = parser().parse_args(argv)
    fn = {"ask": cmd_ask, "list": cmd_list, "show": cmd_show, "withdraw": cmd_withdraw, "phone": cmd_phone}[a.cmd]
    try:
        return fn(a)
    except Refused as e:
        print("gt_owner_request: %s" % shown(e), file=sys.stderr)
        return 2
    except OSError as e:
        print("gt_owner_request: %s: %s" % (type(e).__name__, e.strerror or e), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
