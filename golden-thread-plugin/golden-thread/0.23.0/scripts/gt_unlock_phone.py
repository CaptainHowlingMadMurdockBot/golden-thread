#!/usr/bin/env python3
"""gt_unlock_phone -- the owner's phone as an approver for the unlock authority (away mode).

REMOVABLE. This file and gt_approval.py beside it are the whole of it. A build that leaves out both, or this one, has
an authority that starts and answers as one that never had them (gt_unlockd.load_parts skips an absent part without a
word; a verifier left behind alone is imported by nothing). This file without its verifier, or either one broken, is a
failed part: audited, shown by status and doctor, and done without. Nothing outside these two files imports them; the
authority reaches this one only through the part hooks (attach, methods, factor_methods, on_tick, options, sample,
route, eligible, generation, card, serves).

WHAT THE PHONE APPROVES: ONE THING -- a plain unlock of a session's seat (the gt setting `phone_approves`, whose only
value is `unlock`). Every step-up, and every request whose content a caller describes (a `context`), goes to the Mac;
so does every scope in PHONE_REFUSED_SCOPES. There is no wider mode in this file to switch on: approving more needs the
broker to derive the exact action, a later job. An approved unlock installs a grant for the seat's ordinary scopes and
never doubles as the confirmation of the request that occasioned it.

WHAT IT DOES. It SHOWS an ask and BRINGS BACK the owner's signed yes or no. Nothing more. The authority makes the ask,
once, from what it knows (gt_unlockd, "asks"): the session and seat, the authenticated program that asks and the one it
asks for, how long the unlock would last and the generation it was made in. The card is derived from that request alone:
no word of a caller's is on it. This part keeps no table of asks, no approval and no denial, and takes no lock of its
own: an allow is a state of the authority's ask and is spent by the authority's one commit, under its lock, in the same
hold as the grant. Every change this part makes to what its decisions rest on (the off marker, the pinned phone, its own
generation) is made holding that same lock.

THE SAMPLE. What this part decides on is read ONCE per authority decision, into `sample(eff, screen)` (called under the
authority's lock by its snapshot): the off marker and the administrator files, the pinned phone, whether a core factor is
enrolled, this part's epoch and whether the screen reads locked. `eligible`, `route`, `generation` and `serves` are
functions of that sample and their arguments alone; none reads a file, the policy or the screen.

ELIGIBLE: the request is no step-up and no content a caller describes (need["described"]); its scope is not in
PHONE_REFUSED_SCOPES; nothing switches the stand-in off (unlock off, the phone-stand-in-off marker, an administrator
policy, a policy that denies gt:mc:remote); a phone and a core factor are enrolled (enrolled, not "usable now": a closed
lid changes nothing); and the screen reads locked. An unreadable screen reads unlocked. A relay's last listing is not part
of it (a listing proves a caller polled, not that a phone is there); `seen` is kept for status only.
What the phone proved is the factor "phone", no factor of core's: it makes nothing fresh, and a grant made with it alone
carries the credential and generation that proved it (its `tag`), which the authority checks on every use and which serve
no refused scope and no step-up scope without a confirmation at the Mac.

SWITCHED OFF: no ask is listed, no allow counts and a grant the phone alone proved serves nothing. A deny still counts.
`phone_off` (writes the marker anew each time), `unenroll phone` and the confirm of a new phone each change the marker
or the pin, advance this part's generation and end what was open, in ONE hold of the authority's lock. A switch made by
editing files or policy ends it at the authority's next tick or at the next request; until then eligible says no and a
grant made by it is void. An unlocked screen is not "off": waiting asks stay answerable. The one exception is the enrol
ask below: no phone is enrolled yet, and enrolling is what removes the marker, so the marker alone leaves it open.

ENROLMENT. `enroll phone` begin {record, pair_id} -> {ask_id}: a person's terminal only, then core's step-up + K (a
phone is never the first factor), then an ask of purpose "enrol" verified against the OFFERED record. Nothing is
written. The world the terminal's session was in (the locks and the ends of that session) is read BEFORE that local
proof and must be the same when the ask is published, answered and pinned: a session that ended meanwhile, though its
terminal is still running, enrols nothing. After the phone allowed it, `enroll phone` confirm {ask_id} (a person's
terminal again) pins the record. One enrolment at a time. `unenroll phone` takes a step-up and ends every ask; with
nothing pinned it ends an open enrolment (no step-up) and still answers not_enrolled.

THE WIRE. `phone_asks` lists the asks (the enrol ask first); `phone_answer` brings back the phone's answer, to an ask
that is still in the world it was made in (an answer to one that has ended, allow or deny, counts for nothing). An allow
counts only when the pinned passkey signed, with user verification, SHA-256(JSON(["gt-away-ask-v1", pair_id, ask_id,
text_sha256])) -- the text being the authority's own copy of the card, which ends in `Request id: <digest>` of the
request, so the signature covers the ask's id and what it is for. The authority checks that itself: a client carries a
proof, it never asserts one (I2). A deny needs no proof: it only takes away.

THE PHONE'S RECORD is read from enrolment.json, never from a caller:
    {"factors": {"phone": {"record": <gt_approval record, type "webauthn-synced">, "pair_id": str, ...}}}
"phone" is NOT a factor: it is in no registry, never counts toward K and never appears in a collect plan.

MEMORY ONLY (I3): asks, approvals and denials are never written down; a restart drops all of them. They age out in the
authority (wall OR monotonic time, whichever passes first): a waiting ask 12 h or until its session root exits; an unused
allow 4 h from the tap, checked when it is spent; a denial holds its need for 30 minutes. An enrolment lasts 10 minutes
from begin, answered or not, or until the terminal's root exits. A lock, a clock rollback, the end of a session or of
its seat's server, a change of policy and a change of the pinned phone each end the generation an ask was made in, so it
can be neither answered nor spent. Screen lock and sleep do not: they are when the phone is used.
"""
import copy
import hashlib
import json
import os
import re
import secrets
import time

import gt_accept_preview as AP
import gt_approval
import gt_ipc
import gt_unlock_policy as P

IS_WINDOWS = os.name == "nt"

CHALLENGE_TAG = "gt-away-ask-v1"
RECORD_TYPE = "webauthn-synced"          # the one type taken: its assertion always carries the user-verified flag
STAND_IN_OFF = "phone-stand-in-off"      # marker in the unlock home: the owner switched the stand-in off
FACTOR = "phone"                         # what a grant a phone alone proved names; never in P.FACTORS
# What the phone may never approve (design D3 A, D9 A): what would widen the phone's own reach, switch a guard off, or
# publish; and, until the owner says otherwise, accepting or destroying in the vault.
PHONE_REFUSED_SCOPES = frozenset({
    "gt:unlock:policy", "gt:unlock:enroll", "gt:hub:enroll", "gt:mc:remote", "gt:lockdown:loosen",
    "gt:settings:hooks", "gt:settings:security", "gt:action:token", "gt:code:write", "gt:publish",
    "gt:vault:accept", "gt:vault:destructive",
})
APPROVES = "unlock"                      # the one thing the phone approves (the gt setting phone_approves has no other value)
KEEP_S = 4 * 3600                        # how long an unused allow is kept, from the tap (D10)
ASK_TTL_S = 12 * 3600
ENROL_TTL_S = 10 * 60                    # from begin to confirm: a step-up does not stand for 12 h
MAX_TEXT = 1000
MAX_LINES = 20
MAX_WAIT_S = 120
_ASK_ID = re.compile(r"\A[0-9a-f]{32}\Z")
_SHA256 = re.compile(r"\A[0-9a-f]{64}\Z")
_PAIR = re.compile(r"\A[A-Za-z0-9_-]{1,64}\Z")
_ORIGIN = re.compile(r"\Ahttps://([a-z0-9.-]{1,253})(?::[0-9]{1,5})?\Z")


def attach(auth, denied):
    """The authority's one way in."""
    return PhoneAsks(auth, denied, gt_approval)


def previewable(text):
    """Can the phone draw this whole? At most MAX_TEXT characters and MAX_LINES lines, and no character it would not
    draw (gt_accept_preview's one hidden-character rule; only the newline is let through)."""
    return isinstance(text, str) and 0 < len(text) <= MAX_TEXT and text.count("\n") < MAX_LINES \
        and not AP.hidden_count(text, keep="\n")


def identity_of(pinned):
    """What an approval is tied to: the pinned key, where it signs from and the pairing. `pinned` is (record, pair_id)."""
    if pinned is None:
        return None
    record, pair = pinned
    return [pair] + [record.get(k) for k in ("x", "y", "rp_id", "origin")]


def generation_of(sample):
    """What an ask or a grant of this part is made under: this part's epoch, the pinned phone's identity and whether
    away mode is off (a policy, an administrator, the owner's marker, no phone, no other factor). Switching it off thus
    ends what was asked and given when anything looks at it while it is off (a request, a listing, an answer or the
    tick, which also advances the epoch). An off marker written by hand and removed again between two looks is not
    seen: phone_off, the one writer the authority knows, advances the epoch itself."""
    return [sample["epoch"], sample["identity"], away_why(sample) is not None]


def off_why(sample, marker=True):
    """-> why the owner or the policy has the stand-in off, or None. Enrolment and the screen are not part of this.
    `marker` False leaves the owner's own off switch out (enrolling removes it)."""
    return sample["off"] if marker else sample["off_aside_from_marker"]


def away_why(sample):
    """-> why away mode is off altogether (the screen aside), or None."""
    off = off_why(sample)
    if off:
        return off
    if sample["identity"] is None:
        return "no phone is enrolled"
    # enrolled, not usable: Touch ID reads unusable with the lid closed, which is when the phone is needed
    if not sample["core"]:
        return "no other factor is enrolled, and a phone is never the only one"
    return None


class PhoneAsks:
    """One authority's phone. Holds no lock of its own: `auth.lock` guards what it decides on."""

    def __init__(self, auth, denied, verifier):
        self.auth = auth
        self.Denied = denied
        self.verifier = verifier
        self.enrolling = None            # the one enrolment between begin and confirm: its ask, with the offered record
        self.seen = None                 # when a carrier last called phone_asks (status only)
        self.epoch = 0                   # advanced, under auth.lock, by everything that ends the phone's proofs

    # ------------------------------------------------------------------ the phone
    @staticmethod
    def _pinned(entry):
        """-> (record, pair_id) of an enrolment.json phone entry, or None."""
        if not isinstance(entry, dict):
            return None
        record, pair = entry.get("record"), entry.get("pair_id")
        if not isinstance(record, dict) or record.get("type") != RECORD_TYPE or not isinstance(pair, str) or not pair:
            return None
        return record, pair

    def sample(self, eff, screen=False):
        """Everything this part's decisions rest on, read once. Called by the authority's snapshot, under its lock, with
        the policy it read for that decision. `screen` also reads whether the screen is locked."""
        auth = self.auth
        factors = auth.enrolment().get("factors") or {}
        pinned = self._pinned(factors.get(FACTOR))
        why = None
        if not eff.enabled:
            why = "unlock is off"
        elif eff.level(P.MC_REMOTE_SCOPE) == "deny":
            why = "the policy denies %s" % P.MC_REMOTE_SCOPE
        elif any(os.path.lexists(p) for p in (auth.admin_paths or P.admin_paths())) \
                or (IS_WINDOWS and P._admin_registry() is not None):
            why = "an administrator policy applies"
        marker = os.path.lexists(auth.path(STAND_IN_OFF))
        locked = None
        if screen:
            try:
                locked = bool(auth._screen_locked())
            except Exception:                                # noqa: BLE001 - unknown reads as not locked
                locked = False
        return {"epoch": self.epoch, "pinned": copy.deepcopy(pinned), "identity": identity_of(pinned),
                "core": bool(set(factors) & set(P.FACTORS)), "locked": locked,
                "off_aside_from_marker": why,
                "off": why or ("the phone stand-in is switched off" if marker else None)}

    def carrier_age(self):
        """Seconds since a carrier last called phone_asks, or None. For status: it decides nothing."""
        seen = self.seen
        return None if seen is None else self.auth.age(seen)

    def generation(self, sample):
        return generation_of(sample)

    # ------------------------------------------------------------------ the hooks the authority asks (functions of the sample)
    def eligible(self, sample, need):
        """-> {"factor", "gen"} if the phone may approve this request as the sample has things, else None. `need`: the
        scope, the level the policy gives it, and whether a caller describes content for it. The one place that is decided:
        asked when the authority makes an ask, and again when it claims one. Reads nothing and changes nothing."""
        if need["described"] or need["scope"] in PHONE_REFUSED_SCOPES or need["level"] not in ("unlocked", "open"):
            return None
        if away_why(sample) is not None or sample["locked"] is not True:
            return None
        return {"factor": FACTOR, "gen": generation_of(sample)}

    def route(self, sample, need, options):
        """The authority's question when it has a request to prompt for -> how to ask the phone, or None: prompt at the
        Mac."""
        got = self.eligible(sample, need)
        if got is None:
            return None
        return dict(got, wait_s=options.get("phone_wait_s", 0), ask_s=ASK_TTL_S, keep_s=KEEP_S)

    def card(self, request, digest):
        """The words the owner signs, from the authority's request alone: which session and seat, who asks and for whom,
        how far the unlock reaches and for how long, and the request's id. None when they cannot be shown whole: prompt at
        the Mac."""
        ttl = request["ttl_s"]
        span = "%d h" % (ttl // 3600) if ttl % 3600 == 0 else "%d min" % -(-ttl // 60)
        lines = ["Unlock gt for this session and seat.",
                 "Session: %s, seat %s." % (self.auth.describe(request["root"][0]), request["seat"]),
                 "Asked by program: %s" % (request["peer"] or "unknown")]
        if request["subject"]:
            lines.append("On behalf of program: %s" % request["subject"])
        lines.append("Reach: unlocks every ordinary scope for that seat, for up to %s." % span)
        lines.append("A fresh confirmation, publishing and gt's own security still need the Mac.")
        lines.append("Request id: %s" % digest[:16])
        if not all(l.isprintable() for l in lines):      # every line: the names are others' words
            return None
        text = "\n".join(lines)
        return text if previewable(text) else None

    def serves(self, sample, factors, scope, level, tag):
        """What a grant proved by the phone alone is, for `scope` at policy level `level`: "serves"; "not_here" (a grant
        that counts but does not reach a refused scope or a step-up: the Mac confirms that one check); or "void" (it no
        longer counts: not the credential and generation that proved it, or away mode is off). Nothing for a grant that
        is not the phone's."""
        if list(factors) != [FACTOR]:
            return None
        if tag != generation_of(sample) or away_why(sample) is not None:
            return "void"
        return "serves" if scope not in PHONE_REFUSED_SCOPES and level in ("unlocked", "open") else "not_here"

    def options(self, params):
        """What the phone reads out of a check or unlock request: how long to wait."""
        wait = params.get("phone_wait_s", 0)
        if type(wait) is not int or not 0 <= wait <= MAX_WAIT_S:
            raise self.Denied("bad_request", "phone_wait_s is a whole number of seconds, 0 to %d" % MAX_WAIT_S)
        return {"phone_wait_s": wait}

    # ------------------------------------------------------------------ ending things (all under the authority's lock)
    def _mine(self, g):
        return g.factors == [FACTOR]

    def _end(self, why, enrolment=False):
        """Everything of this part's that was open ends: its generation advances, its asks go, its grants are revoked,
        each by identity. The caller holds auth.lock."""
        with self.auth.lock:
            self.epoch += 1
            if enrolment:
                self._enrol_drop(why)
            self.auth.ask_sweep()
            self.auth.revoke_where(self._mine, why)

    def end_if_off(self):
        """Away mode switched off ends what it had open and given (denials stay: they only tighten). The owner's
        marker leaves an open enrolment, which is how the stand-in is switched on again."""
        with self.auth.lock:
            sample = self.auth.snapshot().parts.get(__name__)
            if sample is None or away_why(sample) is None:
                return
            if self.enrolling is not None or any(a["name"] == __name__ for a in self.auth.asks.values()) \
                    or any(self._mine(g) for g in self.auth.grants.values()):
                self._end("switched_off", enrolment=sample["off_aside_from_marker"] is not None)

    def _enrol_drop(self, why):
        pending, self.enrolling = self.enrolling, None
        if pending is not None:
            self.auth.audit("phone_drop", ask=pending["ask_id"], reason=why)

    @staticmethod
    def _enrol_world(snap, root):
        """The generation a terminal's session is in, for an enrolment: the locks and clock rollbacks so far, and the
        ends of that session (its logical end, not its process's)."""
        return [snap.ended_all, snap.ended.get(tuple(root))]

    def _enrol_live(self, pending, snap):
        return pending is not None and self.auth.age(pending["at"]) < ENROL_TTL_S \
            and pending["world"] == self._enrol_world(snap, pending["root"]) \
            and gt_ipc.alive(pending["root"][0], pending["root"][1])

    def _enrol_prune(self, snap):
        if self.enrolling is not None and not self._enrol_live(self.enrolling, snap):
            self._enrol_drop("expired")

    def on_tick(self):
        self.end_if_off()
        with self.auth.lock:
            snap = self.auth.snapshot()
            sample = snap.parts.get(__name__)
            self._enrol_prune(snap)
            self.auth.revoke_where(
                lambda g: self._mine(g) and (sample is None or self.serves(sample, g.factors, "", "unlocked", g.tag) == "void"),
                "void_proof")

    def methods(self):
        """The wire methods. Any same-user caller may call them: listing shows only prompt text, an allow proves
        itself, and a deny and off only take away."""
        return {"phone_asks": self.phone_asks, "phone_answer": self.phone_answer, "phone_off": self.phone_off}

    def phone_off(self, peer, params, conn=None, rid=None):
        """Switch the stand-in off. The marker is written anew each time, so an enrolment that is open sees it
        (enrolling a phone is what switches it on again). Marker, generation and everything given end in one hold of the
        authority's lock. This is the ONE writer of the marker: anything that switches the stand-in off (the `away off`
        command included) calls this method."""
        path = self.auth.path(STAND_IN_OFF)
        new = "%s.%s" % (path, secrets.token_hex(8))
        with self.auth.lock:
            os.close(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600))
            os.replace(new, path)
            self._end("switched_off")
        self.auth.audit("phone_off", subject=peer.get("pid"))
        return {"on": False}

    # ------------------------------------------------------------------ enrolment
    def factor_methods(self):
        """The factor this part enrols itself -> (enroll, unenroll). Core's `enroll` and `unenroll` hand over with its
        own two checks (`checks.require_full`, `checks.terminal_only`)."""
        return {"phone": (self.enroll, self.unenroll)}

    def enroll(self, peer, params, checks, conn=None, rid=None):
        phase = params.get("phase") or "begin"
        _kind, root = checks.terminal_only(peer, "enrolling a phone")
        if phase == "begin":
            return self._begin(peer, params, (root["pid"], root["start"]), checks, conn, rid)
        if phase == "confirm":
            return self._confirm(peer, params)
        raise self.Denied("bad_request", "enroll phone takes phase begin or confirm")

    def _offered(self, record, pair):
        """-> (record, pair_id): the offered passkey record, its known keys only, or Denied bad_request. The fingerprint
        and the origin are what the owner reads, so the fingerprint must be this credential id's and the origin a bare
        https address whose host is the rp id."""
        def refuse(what):
            raise self.Denied("bad_request", "enroll phone begin needs record and pair_id: %s" % what)
        if not isinstance(pair, str) or not _PAIR.match(pair):
            refuse("pair_id is not a pairing id")
        if not isinstance(record, dict) or record.get("type") != RECORD_TYPE or record.get("alg") != -7:
            refuse("the record is not a %s ES256 record" % RECORD_TYPE)
        try:
            cred = self.verifier.unb64u(record.get("cred_id"), 255)
            sizes = [len(self.verifier.unb64u(record.get(k), 32)) for k in ("x", "y")]
        except (self.verifier.Refusal, ValueError):
            refuse("the credential id or the key is not base64url")
        if not cred or sizes != [32, 32]:
            refuse("the credential id is empty or the key is not P-256")
        if record.get("fingerprint") != hashlib.sha256(cred).hexdigest()[:16]:
            refuse("the fingerprint is not this credential's")
        origin = record.get("origin")
        got = _ORIGIN.match(origin) if isinstance(origin, str) else None
        if got is None or record.get("rp_id") != got.group(1):
            refuse("the origin is not a plain https address on the rp id's host")
        if type(record.get("sign_count")) is not int or record["sign_count"] < 0:
            refuse("the sign count is not a count")
        keys = ("type", "alg", "cred_id", "x", "y", "sign_count", "fingerprint", "rp_id", "origin")
        return {k: record[k] for k in keys}, pair

    def _barred(self, snap):
        """Refuse an enrolment this machine could never use: the owner's off switch is the one thing it overrides."""
        if snap.eff.failed_closed:
            raise self.Denied("failed_closed", "; ".join(snap.eff.problems))
        off = off_why(snap.parts[__name__], marker=False) if snap.parts.get(__name__) else None
        if off:
            raise self.Denied("away_off", "the phone stand-in cannot be on (%s): nothing was enrolled" % off)

    def _off_switch(self):
        """Which off marker is there now, or None."""
        try:
            st = os.lstat(self.auth.path(STAND_IN_OFF))
        except FileNotFoundError:
            return None
        return st.st_ino, st.st_mtime_ns

    def _begin(self, peer, params, root, checks, conn, rid):
        record, pair = self._offered(params.get("record"), params.get("pair_id"))
        with self.auth.lock:
            before = self.auth.snapshot()                 # the world this enrolment is begun in, read BEFORE the proof
            self._barred(before)
            world = self._enrol_world(before, root)
            off = self._off_switch()
        text = ("%s asks to enrol a phone for gt away mode: while the Mac is locked, that phone's approvals stand in "
                "for Touch ID.\nPage address: %s\nPasskey: %s\nPairing: %s"
                % (self.auth.describe(peer["pid"]), record["origin"], record["fingerprint"], pair))
        if not previewable(text):
            raise self.Denied("not_previewable", "the phone cannot show this request whole; approve it at the Mac")
        # the step-up, holding no lock: it prompts
        used = checks.require_full(peer, "enrol the phone with passkey %s at %s (pairing %s)"
                                   % (record["fingerprint"], record["origin"], pair), conn, rid, params)
        if not used:
            raise self.Denied("enrol_first", "no factor can be used here, and a phone is never the first one: enrol "
                              "Touch ID or an authenticator code first")
        ask = {"ask_id": secrets.token_hex(16), "purpose": "enrol", "scope": "", "text": text,
               "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "root": tuple(root),
               "at": self.auth.stamp(), "record": record, "pair": pair, "off": off, "state": "waiting",
               "world": world}
        with self.auth.lock:
            snap = self.auth.snapshot()
            if self._enrol_world(snap, root) != world or not gt_ipc.alive(root[0], root[1]):
                raise self.Denied("stale_proof", "the session this was begun in ended while you confirmed: nothing was "
                                  "enrolled. Begin again.")
            self._enrol_prune(snap)
            self._enrol_drop("replaced")
            self.enrolling = ask
        self.auth.audit("phone_ask", ask=ask["ask_id"], purpose="enrol", session=root[0])
        self.auth.audit("enroll_begin", factor="phone", verdict="ok", fingerprint=record["fingerprint"],
                        origin=record["origin"])
        return {"ask_id": ask["ask_id"], "next": "confirm", "fingerprint": record["fingerprint"],
                "origin": record["origin"]}

    def _confirm(self, peer, params):
        ask_id = params.get("ask_id")
        if not isinstance(ask_id, str) or not _ASK_ID.match(ask_id):
            raise self.Denied("bad_request", "enroll phone confirm needs the ask_id that begin gave")
        with self.auth.lock:
            snap = self.auth.snapshot()
            self._barred(snap)
            self._enrol_prune(snap)
            ask = self.enrolling
            if ask is None or ask["ask_id"] != ask_id:
                raise self.Denied("no_ask", "no such enrolment is open (unknown, confirmed, replaced or expired): "
                                  "begin again")
            if ask["state"] == "waiting":
                raise self.Denied("phone_pending", "Waiting for the phone (ask %s): approve it there, then confirm "
                                  "again." % ask_id[:8])
            self.enrolling = None
            if ask["state"] == "denied":
                raise self.Denied("phone_denied", "the phone denied this enrolment: nothing was enrolled")
            record = ask["record"]
            entry = {"record": record, "pair_id": ask["pair"], "enrolled_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
            # the new pin and the end of what the old one proved are one step
            self.auth.change_enrolment(lambda data: data.setdefault("factors", {}).__setitem__("phone", entry))
            self._end("phone_enrolled")
            # enrolling switches the stand-in on, unless it was switched off again after the step-up
            if ask["off"] is not None and self._off_switch() == ask["off"]:
                try:
                    os.unlink(self.auth.path(STAND_IN_OFF))
                except OSError:
                    pass                     # it stays off, and "on" below says so
        self.auth.audit("enroll", factor="phone", verdict="ok", fingerprint=record["fingerprint"],
                        origin=record["origin"], subject=peer.get("pid"))
        return {"enrolled": "phone", "fingerprint": record["fingerprint"], "origin": record["origin"],
                "on": self._off_switch() is None}

    def unenroll(self, peer, params, checks, conn=None, rid=None):
        if "phone" not in (self.auth.enrolment().get("factors") or {}):
            with self.auth.lock:         # nothing pinned, but an open enrolment ends: that only takes away
                self._enrol_drop("phone_unenrolled")
            raise self.Denied("not_enrolled", "phone is not enrolled")
        checks.require_full(peer, "remove phone", conn, rid, params)
        with self.auth.lock:
            def remove(data):            # whatever the entry holds: a damaged one goes too
                (data.get("factors") or {}).pop("phone", None)
            self.auth.change_enrolment(remove)
            self._end("phone_unenrolled", enrolment=True)
        self.auth.audit("unenroll", factor="phone", verdict="ok", subject=peer.get("pid"))
        return {"removed": "phone"}

    # ------------------------------------------------------------------ the wire
    def phone_asks(self, peer, params, conn=None, rid=None):
        with self.auth.lock:
            snap = self.auth.snapshot(screen=True)
            sample = snap.parts.get(__name__)
            self.auth.ask_sweep(snap)                   # what an ended generation asked is not shown
            self._enrol_prune(snap)
            self.seen = self.auth.stamp()
            if sample is None:
                return {"away": {"on": False, "why": "the phone part could not be read"}, "asks": []}
            why = away_why(sample)
            if why is None:
                on, why = (True, "the screen is locked") if sample["locked"] else (False, "the screen is not locked")
            else:
                on = False
            shown = off_why(sample) is None and sample["identity"] is not None
            enrol_shown = off_why(sample, marker=False) is None
            entries = []
            if self.enrolling is not None and self.enrolling["state"] == "waiting" and enrol_shown:
                entries.append(self.enrolling)          # the enrol ask first: a carrier may show only so many
            if shown:
                entries += self.auth.asks_waiting()
            asks = [{"ask_id": a["ask_id"], "purpose": a["purpose"], "text": a["text"],
                     "created": int(a["at"]["wall"])} for a in entries]
        return {"away": {"on": on, "why": why}, "asks": asks}

    def phone_answer(self, peer, params, conn=None, rid=None):
        ask_id, decision = params.get("ask_id"), params.get("decision")
        shown, passkey = params.get("text_sha256"), params.get("passkey")
        if not (isinstance(ask_id, str) and _ASK_ID.match(ask_id) and decision in ("allow", "deny")
                and isinstance(shown, str) and _SHA256.match(shown)
                and (passkey is None or isinstance(passkey, dict))):
            raise self.Denied("bad_request", "phone_answer needs ask_id, decision (allow or deny), text_sha256 and "
                              "passkey (an assertion or null)")
        # One hold, from finding the ask to marking it, from one snapshot: the signature is checked against the ask as
        # it is now, the pinned phone as it is now, and nothing that decides it can change in between.
        no_ask = "no such ask is waiting (unknown, already answered, ended, or dropped)"
        with self.auth.lock:
            snap = self.auth.snapshot()
            sample = snap.parts.get(__name__)
            self.auth.ask_prune()
            self._enrol_prune(snap)
            enrol = self.enrolling is not None and self.enrolling["ask_id"] == ask_id \
                and self.enrolling["state"] == "waiting"
            ask = self.enrolling if enrol else self.auth.asks.get(ask_id)
            # an ask that has ended is not answered, allow or deny: nothing below has an effect on it
            if ask is None or ask["state"] != "waiting" or sample is None \
                    or (not enrol and not self.auth.ask_live(ask, snap)):
                raise self.Denied("no_ask", no_ask)
            if shown != ask["text_sha256"]:
                self._refused(peer, ask, "text_changed", "the phone hashed other words than this ask's")
            fingerprint = None
            if decision == "allow":
                why = off_why(sample, marker=not enrol)
                if why:
                    self._refused(peer, ask, "away_off", "the phone stand-in is off (%s): nothing was allowed" % why)
                # an enrol ask is signed by the phone being enrolled; every other by the pinned one
                got = (ask["record"], ask["pair"]) if enrol else sample["pinned"]
                count = self._check_passkey(peer, ask, passkey, got)
                fingerprint = got[0].get("fingerprint")                 # of the record just checked
                if count > (got[0].get("sign_count") or 0):             # a counting authenticator must keep rising
                    if enrol:
                        ask["record"] = dict(got[0], sign_count=count)
                    else:
                        self._keep_count(sample["identity"], count)
            if enrol:
                ask["state"] = "allowed" if decision == "allow" else "denied"
            elif not self.auth.ask_decide(ask, decision, snap):
                raise self.Denied("no_ask", no_ask)
            self.auth.audit("phone_answer", verdict=decision, ask=ask_id, purpose=ask["purpose"],
                            fingerprint=fingerprint, subject=peer.get("pid"))
        return {"ok": True, "decision": decision, "ask_id": ask_id}

    def _refused(self, peer, ask, code, message):
        """An answer that does not count: on record, and the ask keeps waiting."""
        self.auth.audit("phone_answer", verdict="refused", ask=ask["ask_id"], reason=code, subject=peer.get("pid"))
        raise self.Denied(code, message)

    def _check_passkey(self, peer, ask, passkey, got):
        """-> the sign count, when the passkey of `got` (record, pair_id) signed exactly this ask."""
        if got is None:
            self._refused(peer, ask, "passkey", "the passkey check failed: no phone is enrolled")
        record, pair = got
        if passkey is None:
            self._refused(peer, ask, "passkey", "the passkey check failed: the answer carries no passkey")
        parts = [CHALLENGE_TAG, pair, ask["ask_id"], ask["text_sha256"]]
        challenge = self.verifier.b64u(hashlib.sha256(
            json.dumps(parts, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).digest())
        wall, _mono = self.auth._clock()
        res = self.verifier.verify_assertion(record, passkey, {"challenge": challenge}, int(wall))
        if res.get("ok") is not True:
            self._refused(peer, ask, "passkey", "the passkey check failed (%s)" % res.get("code"))
        return res.get("sign_count") or 0

    def _keep_count(self, identity, count):
        """Save the pinned phone's sign count, into the record that was checked and no other: one read, one write."""
        def rise(data):
            got = self._pinned((data.get("factors") or {}).get("phone"))
            if identity_of(got) != identity or count <= (got[0].get("sign_count") or 0):
                return False
            got[0]["sign_count"] = count
        self.auth.change_enrolment(rise)
