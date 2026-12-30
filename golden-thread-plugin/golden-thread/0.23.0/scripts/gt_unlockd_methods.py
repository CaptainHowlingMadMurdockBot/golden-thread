#!/usr/bin/env python3
"""gt_unlockd_methods -- the authority's wire methods, one function each (0.20.1).

Kept apart from gt_unlockd.py so each method's guard can be read next to what it guards. Every
method receives the KERNEL-identified peer (gt_ipc) and never trusts an identity, a factor
result or an approval carried in `params` (gt_unlockd invariants I1, I2).

Guards, by method:
  register_shim       the caller runs the INSTALLED gt-lotr lotr_mcp.py (realpath; review F7)
                      and its PARENT is a `claude` process; one live shim per session (first
                      wins); a shim REPLACING an earlier one (dead or alive) never inherits the
                      session's grant -- the grant is revoked and the new shim unlocks again
  enroll / unenroll / recovery_new / policy_set / policy_approve
                      "step-up + K": K FRESH factors, ignoring any grant (an agent riding an
                      unlocked session cannot change what unlocking means), with the platform
                      factor among them where one is usable -- its signature over the policy
                      hash IS the policy approval (review F3). Bootstrap (nothing enrolled yet)
                      must start with the platform factor where one exists, because enrolling
                      it needs a physical touch.
  secret / seal_*     a grant for gt:secrets held by the REQUESTING process (under mcp_only: the
                      shim, or lotrd naming the shim; review F4), or for a job the allow-listed
                      secret:<ref>; a sealed value is opened with a fresh platform factor every
                      time, or once per secrets_window_s per subject and grant
  sign_code           ONE fresh platform factor (Touch ID / Windows Hello) whose signature covers a
                      challenge bound to the digest it was asked to sign (purpose `code-sign`); the
                      prompt names the requester and the first 16 hex of the digest; never for a
                      scheduled job (0.21.0, `paranoid.signed_manifest`)
  sign_farm_corpus    (0.23.0, hosted vault answers U1) sign_code's shape for the hosted farm manifest: the
                      caller sends the MANIFEST, never a digest; it is schema-checked and digested HERE
                      (gt_integrity.farm_corpus_*); the prompt names files, rows (base_url, model, key
                      reference), U and expiry, escaped; ONE platform factor, an authenticator code where standard allows it; only the
                      installed gt_farm_corpus.py run as `python3 -I <script> <sub> <hex id>`, no loader
                      variable (DYLD_* / LD_PRELOAD ...), no claude ancestor and a login shell above it
                      (auth.interactive, confirm_action's rule; farm_corpus_requester_problem)
  sign_farm_secrets   (0.23.0) the same for the owner's accepted secret-scan lines (gt_integrity.farm_secrets_*):
                      manifest checked and digested HERE, only the installed gt_farm_secrets.py as
                      `python3 -I <script> accept <hex id>` from a person's terminal, ONE platform factor
  sign_farm_period    (0.23.0, farm) opens a farm-sending period of `days` (1 to 30): only the installed
                      gt_farm_open.py as `python3 -I <script> open <hex id>` from a person's terminal, ONE platform
                      factor; the id, the end (this clock), the hosts (the SIGNED farm manifest) and the bound
                      lockdown id are all read or made HERE; purpose `farm-period`, scope
                      `farm-period:<id>:<ends_at>:<lock>`; nothing is stored
  sign_fake_values    (0.23.0, ADR-74) signs the secrets scan's list of fake test values: the caller sends the
                      LIST, never a digest; it is checked and digested HERE (fake_values_check / _digest); EVERY
                      value is shown, escaped, in the sheet or in the details window first; only the installed
                      gt_secrets.py as `python3 -I <script> fake-values add` from a person's terminal; ONE
                      platform factor (Touch ID / Windows Hello) and never an authenticator code
  stop             a fresh factor while unlock is on (review F1); `lock` needs nothing --
                      it only tightens
  stop_if_stale       nothing, and it stops the authority ONLY when its code on disk changed
                      since it started (an install / upgrade / rollback, M12); it never grants:
                      every grant is revoked
  confirm_action      (0.23.0, D2) ONE fresh factor for one action of the closed CONFIRM_ACTIONS table, from
                      the requester kind the table names (the anchor's claude session, or a person's
                      terminal); the prompt is composed HERE from checked fields and names the requester
                      chain; no grant needed, none created, never a step-up; at most 3 prompts a minute
                      across every requester. `anchor_open` makes a run-window record that
                      `confirmation_match` answers for and `confirmation_drop` (no presence) removes
  confirm_action farm_send_decide / farm_window_open
                      (0.23.0, hosted vault answers U7a) the owner's decision on ONE pending hosted request (bound
                      to the engine, the pending id and the FULL body sha256, plus the max_output_tokens variant's),
                      or an L2 window to one engine (anchor, end <= 4 h, byte budget). Only the sealed
                      gt_farm_approve.py as `python3 -I <script> approve|window <hex id>` (for a decision, the id IS
                      the pending id) from a person's terminal (sign_farm_corpus's rule); ONE platform factor
                      wherever one is usable; under the farm's hosted_gate standard (design 21, 2026-11-23) with
                      none usable, ONE authenticator code (TOTP) and no other weaker factor, the prompt naming
                      the check; strict: the platform factor only. No phone and no approval_decide route; the
                      sheet shows the escaped preview whole or refuses (not_previewable). Records live in the
                      authority's memory only.
  farm_send_take / farm_window_take
                      only the installed gt-farm gt_farm_broker.py (python -I); no presence. A take POPS the
                      decision (one take, whatever its outcome; at most FARM_APPROVAL_TTL_S old); a window take
                      spends budget all or nothing, from the named window only when window_id is given (U10).
                      `farm_window_status` (the windows with their signed host and model) / `farm_window_close`
                      need nothing
  enroll totp with skip_platform
                      bootstrap without the platform factor only for a person's terminal, by
                      the kernel's process table (no claude ancestor, a tty, a login shell)
"""
import base64
import hashlib
import json
import os
import re
import secrets
import sys
import time
import types

import gt_accept_preview as AP
import gt_ipc
import gt_unlock_factors as F
import gt_unlock_policy as P
from gt_unlockd import PROMPT_COOLDOWN_S as D_COOLDOWN
from gt_unlockd import Denied, _has_tty, _sha, approval_bind, seat_of


def integrity_refusal(name):
    """Design 27 P5: no secret is released while gt is held -> the refusal text, or None. Review C1: when the gate
    module cannot load (or raises), never fail open on a latch: a bare stat of it, and refuse if it is there."""
    try:
        import gt_integrity_gate
        return gt_integrity_gate.refuse_if_held(name)
    except Exception:                                    # noqa: BLE001
        latch = os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "integrity-tripped.json")
        if os.path.exists(latch):
            return ("gt is TRIPPED (the integrity gate could not run, and the trip latch is there), so %s refuses"
                    % name)
        return None


def signing_factor(evidence):
    """The factor whose signature a signing method returns: the first platform factor with a signature, else
    "totp" when an authenticator code signed, else None. A platform signature always wins; "totp" is not a
    platform factor (P.PLATFORM_FACTORS is unchanged), so only the four signing methods look here."""
    sigs = (evidence or {}).get("sigs")
    if not isinstance(sigs, dict):
        return None
    name = next((n for n in P.PLATFORM_FACTORS if n in sigs), None)
    if name is None and "totp" in sigs:
        name = "totp"
    return name


def methods(auth):
    m = {}

    def method(fn):
        m[fn.__name__] = fn
        return fn

    def tty(params):
        return bool(params.get("tty"))

    def requester(peer):
        return auth.describe(peer["pid"])

    def require_full(peer, purpose, conn, rid, params, bind=None, evidence=None):
        """step-up + K: K fresh factors of those enrolled (never fewer than one when any is
        enrolled), the platform factor among them when one is usable. Returns the factor names
        used, or [] when no enrolled factor is usable here (nothing enrolled, or every enrolled one
        unavailable or not allowed): that is NOT an approval, it only means there is nothing to ask,
        so a caller that must not proceed unchecked (enroll) runs `_bootstrap_ok` on []. `bind` (a
        policy hash) makes the challenge the policy approval's, and `evidence` receives the
        platform signature over it (F3)."""
        auth.reload()
        usable = auth.usable_factors()
        if not usable:
            return []
        k = max(1, min(int((auth.eff.policy.get("factors") or {}).get("required", 1)),
                       len(usable)))
        plat = any(x in P.PLATFORM_FACTORS for x in usable)
        text = "%s asks to change gt unlock: %s" % (requester(peer), purpose)
        lk = auth._prompting(("full", peer["pid"]))
        try:
            ctx = auth._ctx(text, conn, rid, tty(params))
            return auth.collect(ctx, "change", ("policy:" + bind) if bind else purpose,
                                requester(peer), k=k, need_platform=plat,
                                use_recovery=bool(params.get("recovery")), evidence=evidence,
                                op="policy_change")
        finally:
            lk.release()

    def write_approval(h, used, evidence, serial, ts):
        """Record the approval of policy bytes with sha256 `h` in state.json: the platform
        signature when one was made (verified on every load, F3), else the hash (L1) -- both
        with the approval's serial and time (M3), and the serial becomes the floor no older
        approval may go below."""
        st = auth.state()
        st["policy_approved"] = h
        sigs = (evidence or {}).get("sigs") or {}
        name = next((n for n in P.PLATFORM_FACTORS if n in sigs), None)
        if name:
            st["policy_approval"] = {
                "hash": h, "factor": name, "requester": evidence["requester"],
                "nonce": base64.b64encode(evidence["nonce"]).decode("ascii"),
                "sig": base64.b64encode(sigs[name]).decode("ascii"),
                "serial": serial, "ts": ts}
        else:
            st["policy_approval"] = {"hash": h, "serial": serial, "ts": ts}
        auth.raise_floor(serial, h)
        return st

    def consumer_hint(peer):
        """The hint a not_a_consumer refusal carries: what is wrong with the asking process. A courtesy:
        it never raises, so it can never turn a refusal into an error."""
        hint = ("only gt-lotr's installed lotrd.py, started with python -I, may ask: "
                "python3 -I <gt-lotr install>/scripts/lotrd.py --zone <zone>")
        try:
            from gt_unlockd import lotr_daemon_problem
            diag = lotr_daemon_problem(peer)
        except Exception:
            diag = None
        return [hint if not diag else "%s -- diagnosis: %s" % (hint, diag)]

    def need_consumer(peer, what):
        if not auth.consumer_ok(peer):
            auth.audit(what, verdict="deny", reason="not_a_consumer", subject=peer.get("pid"))
            raise Denied("not_a_consumer", "only gt-lotr's installed daemon may ask for %s"
                         % ("a consent" if what == "consent" else "this"), hints=consumer_hint(peer))

    @method
    def ping(peer, params, conn=None, rid=None):
        eff = auth.reload()
        return {"pong": True, "version": auth_version(), "enabled": eff.enabled}

    @method
    def status(peer, params, conn=None, rid=None):
        return auth.status()

    @method
    def register_session(peer, params, conn=None, rid=None):
        kind, root, _s = auth.classify(peer)
        if kind not in ("claude", "terminal"):
            raise Denied("not_a_session", "only a session hook or a terminal can register")
        s = auth.session_for(root, kind, params.get("session_id"))
        auth.audit("register_session", session=root["pid"], kind=kind)
        return {"session": root["pid"], "kind": kind}

    @method
    def register_shim(peer, params, conn=None, rid=None):
        # role "lotr" (default): gt-lotr's lotr_mcp.py; role "vault" (gt sandbox mode, 0.20.1):
        # gt's own gt_vault_mcp.py. Each has its own seat, checked against its own installed
        # file, with the same rules: parent is claude, first wins, a replacement inherits no
        # grant.
        role = params.get("role") or "lotr"
        if role not in ("lotr", "vault"):
            raise Denied("bad_request", "register_shim role is lotr or vault")
        seat, had = ("shim", "had_shim") if role == "lotr" else ("vault_shim", "had_vault_shim")
        what = "gt-lotr lotr_mcp.py" if role == "lotr" else "gt gt_vault_mcp.py"
        chain = gt_ipc.ancestry(peer["pid"], limit=2)
        if len(chain) < 2 or chain[0]["start"] != peer["start"] \
                or not auth.is_claude(chain[1]):
            raise Denied("not_a_shim", "an MCP shim is started by claude itself; this process "
                         "was not")
        ok = auth.shim_ok(peer) if role == "lotr" else auth.vault_shim_ok(peer)
        if not ok:
            auth.audit("register_shim", verdict="deny", subject=peer["pid"],
                       reason="not_the_installed_shim", role=role)
            raise Denied("not_a_shim", "only the installed %s may take a session's %s seat"
                         % (what, "MCP shim" if role == "lotr" else "vault MCP"))
        root = {"pid": chain[1]["pid"], "start": chain[1]["start"]}
        s = auth.session_for(root, "claude", params.get("session_id"))
        me = {"pid": peer["pid"], "start": peer["start"]}
        with auth.lock:
            cur = getattr(s, seat)
            other = s.vault_shim if role == "lotr" else s.shim
            if other == me:
                raise Denied("seat_taken", "this process already holds the session's other seat")
            if cur and cur != me and gt_ipc.alive(cur["pid"], cur["start"]):
                auth.audit("register_shim", verdict="deny", subject=peer["pid"],
                           reason="seat_taken", session=root["pid"], role=role)
                raise Denied("seat_taken", "a shim is already registered for this session")
            replaced = (cur is not None and cur != me) or getattr(s, had)
            setattr(s, seat, me)
            setattr(s, had, False)
        if replaced:
            # F7: a new shim never inherits the grant an earlier one held -- its own seat's
            # (L4: the seats' grants are separate).
            auth.revoke_key(s.gkey("main" if role == "lotr" else "vault"),
                            "shim_replaced" if role == "lotr" else "vault_shim_replaced")
        auth.audit("register_shim", verdict="ok", subject=peer["pid"], session=root["pid"],
                   role=role)
        return {"session": root["pid"], "role": role}

    @method
    def revoke_session(peer, params, conn=None, rid=None):
        kind, root, s = auth.classify(peer)
        if root is None:
            return {"revoked": 0}
        key = (root["pid"], root["start"])
        g = auth.revoke_key(key, "session_end")
        with auth.lock:
            auth.sessions.pop(key, None)
        return {"revoked": 1 if g else 0}

    @method
    def unlock(peer, params, conn=None, rid=None):
        eff = auth.reload()
        if not eff.enabled:
            return {"enabled": False, "grant": None}
        if eff.failed_closed:
            raise Denied("failed_closed", "; ".join(eff.problems))
        kind, root, shim_s = auth.classify(peer, job=params.get("job"))
        if kind == "job":
            raise Denied("unattended", "a scheduled job cannot unlock; use the allow-list")
        options = auth.part_options(params)          # what an optional part reads; ignored with none
        target = shim_s
        seat = seat_of(kind)
        sp = params.get("session_pid")
        if sp is not None:
            with auth.lock:
                cands = [s for s in auth.sessions.values() if s.root["pid"] == int(sp)]
            if not cands:
                raise Denied("no_session", "no registered session with root pid %s" % sp)
            target = cands[0]
            # A terminal unlocking a named session (gt_unlock.py unlock --session N) unlocks
            # the seat its scope belongs to: gt:vault:* -> the vault MCP seat, else main (L4).
            seat = "vault" if str(params.get("scope") or "").startswith("gt:vault:") \
                else "main"
        if target is None:
            target = auth.session_for(root, kind)
        g = auth.do_unlock(target, requester(peer), params.get("scope") or "",
                           params.get("reason") or "", conn, rid, tty(params),
                           use_recovery=bool(params.get("recovery")), seat=seat, options=options, origin={"pid": peer["pid"]},
                           factor=params.get("factor"))
        return {"grant": g.gid, "factors": g.factors, "ttl_s": g.ttl, "age_s": g.idle,
                "session": target.root["pid"], "seat": seat, "kind": kind,
                "needs_reenrol": bool(auth.state().get("needs_reenrol"))}

    @method
    def check(peer, params, conn=None, rid=None):
        scope = params.get("scope")
        if not isinstance(scope, str) or not scope or len(scope) > 200:
            raise Denied("bad_request", "check needs a scope")
        subject = params.get("subject")
        if subject is not None:
            # I1: a subject is a process the CONSUMER identified through its own kernel peer
            # lookup. It must be alive with exactly that start time, or it is not that process.
            if not isinstance(subject, dict) or not gt_ipc.alive(subject.get("pid"),
                                                                  subject.get("start")):
                return {"allowed": False, "code": "subject_gone", "message": "the subject "
                        "process is not running", "grant": None, "level": "?", "hints": []}
            subject = {"pid": int(subject["pid"]), "start": subject["start"]}
        return auth.evaluate(peer, scope, subject=subject, request=bool(params.get("request")),
                             reason=str(params.get("reason") or "")[:300], conn=conn, rid=rid,
                             tty=tty(params), job=params.get("job"), context=params.get("context"),
                             options=auth.part_options(params))

    @method
    def presence(peer, params, conn=None, rid=None):
        need_consumer(peer, "presence")        # only gt-lotr's daemon may ask; it cannot be told
        r = auth.presence()
        auth.audit("presence", verdict="present" if r["active"] else "absent",
                   subject=peer.get("pid"))
        return r

    @method
    def lock(peer, params, conn=None, rid=None):
        n = auth.revoke_all("lock")
        return {"revoked": n}

    def terminal_only(peer, what):
        """-> the peer's classification when it is a person's terminal, else Denied. An agent (a
        Claude Code session, its shim, a scheduled job) cannot start a relax: that is the one thing
        this refusal is for."""
        kind, root, _shim = auth.classify(peer)
        if kind != "terminal" or not (_has_tty(peer) and auth.interactive(peer)):
            raise Denied("terminal_only", "%s needs a person at a terminal; an agent or a "
                         "process without one cannot do it" % what)
        return kind, root

    # ---------------------------------------------------------- code signing
    @method
    def sign_code(peer, params, conn=None, rid=None):
        """A platform-factor signature over the digest of gt's installed-code manifest (0.21.0,
        `paranoid.signed_manifest`). ONE fresh Touch ID / Windows Hello, whose prompt names the
        requester and the first 16 hex of the digest; the signature covers a challenge bound to
        THIS digest (purpose `code-sign`, scope `code:<digest>`), so it cannot be replayed onto
        another manifest, a policy approval or an unlock. The client verifies it under the
        enrolled public key (gt_integrity.verify_signature). A scheduled job may never ask. At most CONFIRM_RATE
        prompts a minute, shared with confirm_action and sign_farm_corpus (review G5)."""
        digest = params.get("digest")
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise Denied("bad_request", "sign_code needs a sha256 hex digest")
        eff = auth.reload()
        if not eff.enabled:
            raise Denied("disabled", "gt unlock is off")
        if eff.failed_closed:
            raise Denied("failed_closed", "; ".join(eff.problems))
        kind, root, _s = auth.classify(peer)
        if kind == "job":
            raise Denied("unattended", "a scheduled job cannot sign the code manifest")
        usable = auth.usable_factors()
        if not (any(x in P.PLATFORM_FACTORS for x in usable) or "totp" in usable):
            raise Denied("no_platform_factor", "signing needs Touch ID, Windows Hello or an authenticator code, "
                         "and none is enrolled and usable")
        now = time.monotonic()                      # review G5: the rate limit confirm_action and sign_farm_corpus share
        with auth.lock:
            recent = [t for t in auth.confirm_times if now - t < 60]
            if len(recent) >= CONFIRM_RATE:
                auth.confirm_times = recent
                raise Denied("rate", "at most %d confirmations a minute; wait and ask again" % CONFIRM_RATE)
            recent.append(now)
            auth.confirm_times = recent
        text = ("%s asks you to SIGN the list of gt's installed code (fingerprint %s).\n"
                "Approve (Touch ID, Windows Hello, or an authenticator code, which is weaker) only if the install or upgrade you just ran printed this same "
                "fingerprint (%s)." % (requester(peer), digest[:16], digest[:16]))
        lk = auth._prompting(("sign", peer["pid"]))
        evidence = {}
        try:
            ctx = auth._ctx(text, conn, rid, tty(params))
            auth.collect(ctx, "code-sign", "code:" + digest, requester(peer), k=1,
                         need_platform=True, evidence=evidence, op="code_sign")
        finally:
            lk.release()
        name = signing_factor(evidence)
        if name is None or not isinstance(evidence["sigs"][name], (bytes, bytearray)):
            raise Denied("no_signature", "no factor produced a signature")
        if not auth.audit("sign_code", verdict="ok", reason="digest " + digest[:16], factor=name):
            raise Denied("audit_failed", "the audit log could not be written")
        return {"factor": name, "digest": digest, "requester": evidence["requester"],
                "nonce": base64.b64encode(evidence["nonce"]).decode("ascii"),
                "sig": base64.b64encode(evidence["sigs"][name]).decode("ascii")}

    # ---------------------------------------------------------- farm corpus signing (0.23.0, hosted U1)
    @method
    def sign_farm_corpus(peer, params, conn=None, rid=None):
        """A platform-factor signature over the hosted farm corpus manifest (design rev 4 K1/K2/K4/K5). sign_code's
        structure, with three differences: the caller sends the MANIFEST (never a digest: any `digest`, `prompt` or
        text param is ignored), which is checked against the strict schema and digested HERE; the prompt is this
        side's text naming the files (total/added/changed/removed against the last manifest THIS authority signed),
        each row's base_url, model and key reference, U and expiry, all through the shared escape rule; and only the
        genuine sealed gt_farm_corpus.py may ask (farm_corpus_requester_problem: realpath, python -I, no DYLD_*,
        argv exactly [python, -I, script, subcommand, hex id], no claude ancestor, a login shell above it). Every
        mandatory line, extras included, is shown whole or the request is not_previewable. ONE fresh Touch ID / Windows
        Hello and an authenticator code where standard allows it; refused before any prompt when none is usable. At most CONFIRM_RATE prompts a
        minute, shared with confirm_action."""
        import gt_integrity as GI
        eff = auth.reload()
        if not eff.enabled:
            raise Denied("disabled", "gt unlock is off")
        if eff.failed_closed:
            raise Denied("failed_closed", "; ".join(eff.problems))
        wall, _mono = auth._clock()
        try:
            manifest = GI.farm_corpus_check(params.get("manifest"), int(wall))
        except GI.FarmCorpusError as e:
            raise Denied("bad_manifest", "the farm corpus manifest is refused: %s" % e)
        kind, _root, _s = auth.classify(peer)
        # confirm_action's terminal rule (U1 fix pass): no Claude Code session above it AND a person's terminal (a
        # login shell above it), so a detached orphan (setsid / double fork) with the exact argv cannot ask
        if kind != "terminal" or not auth.interactive(peer):
            auth.audit("sign_farm_corpus", verdict="deny", reason="wrong_requester", subject=peer.get("pid"))
            raise Denied("wrong_requester", "only the sealed %s, run by a person at a terminal (a login shell above "
                         "it, no Claude Code session above it), may ask to sign the farm corpus"
                         % GI.FARM_CORPUS_SCRIPT)
        why = farm_corpus_requester_problem(peer)
        if why:
            auth.audit("sign_farm_corpus", verdict="deny", reason="wrong_requester", subject=peer.get("pid"))
            raise Denied("wrong_requester", "the farm corpus is signed only through the sealed %s: %s"
                         % (GI.FARM_CORPUS_SCRIPT, why))
        usable = auth.usable_factors()
        if not (any(x in P.PLATFORM_FACTORS for x in usable) or "totp" in usable):
            raise Denied("no_platform_factor", "signing the farm corpus needs Touch ID, Windows Hello or an "
                         "authenticator code, and none is enrolled and usable")
        digest = GI.farm_corpus_digest(manifest)
        last = F.read_json(auth.path(FARM_CORPUS_LAST), {}) or {}
        prev = last.get("files") if isinstance(last, dict) and isinstance(last.get("files"), dict) else {}
        info = {}
        text = farm_corpus_text(requester(peer), manifest, digest, prev, wall, info)
        now = time.monotonic()
        with auth.lock:
            recent = [t for t in auth.confirm_times if now - t < 60]
            if len(recent) >= CONFIRM_RATE:
                auth.confirm_times = recent
                raise Denied("rate", "at most %d confirmations a minute; wait and ask again" % CONFIRM_RATE)
            recent.append(now)
            auth.confirm_times = recent
        lk = auth._prompting(("farm-sign", peer["pid"]))
        evidence = {}
        try:
            ctx = auth._ctx(text, conn, rid, tty(params))
            if info.get("details") and not farm_details_accepted(
                    ctx, farm_corpus_details(requester(peer), manifest, digest, wall)):
                auth.audit("sign_farm_corpus", verdict="deny", reason="details_not_accepted", digest=digest[:16])
                raise Denied("cancelled", "the details window was cancelled or could not be shown")
            try:
                auth.collect(ctx, GI.FARM_CORPUS_PURPOSE, GI.FARM_CORPUS_SCOPE + digest, requester(peer), k=1,
                             need_platform=True, evidence=evidence, op="farm_corpus", only=farm_signing_only())
            except Denied as e:
                auth.audit("sign_farm_corpus", verdict="deny", reason=e.code, digest=digest[:16])
                raise
        finally:
            lk.release()
        name = signing_factor(evidence)
        if name is None or not isinstance(evidence["sigs"][name], (bytes, bytearray)):
            raise Denied("no_signature", "no factor produced a signature")
        if not auth.audit("sign_farm_corpus", verdict="ok", reason="digest " + digest[:16],
                          files=len(manifest["files"]), rows=len(manifest["rows"]), factor=name):
            raise Denied("audit_failed", "the audit log could not be written")
        try:                     # what the next prompt counts against; display only, never a trust input
            F.write_private(auth.path(FARM_CORPUS_LAST), (json.dumps(
                {"digest": digest, "files": {e["path"]: e["sha256"] for e in manifest["files"]}},
                sort_keys=True) + "\n").encode("utf-8"))
        except OSError:
            pass
        return {"factor": name, "digest": digest, "requester": evidence["requester"],
                "nonce": base64.b64encode(evidence["nonce"]).decode("ascii"),
                "sig": base64.b64encode(evidence["sigs"][name]).decode("ascii"), "shown": text}

    # ---------------------------------------------------------- accepted secret-scan lines (0.23.0, farm)
    @method
    def sign_farm_secrets(peer, params, conn=None, rid=None):
        """A platform-factor signature over the owner's accepted secret-scan lines (gt_integrity.farm_secrets_*).
        sign_farm_corpus's rule: the caller sends the MANIFEST (any digest or text param is ignored), checked and
        digested HERE; only the sealed gt_farm_secrets.py run as `python3 -I <script> accept <hex id>` from a person's
        terminal (no Claude Code above it, a login shell above it) may ask; ONE fresh Touch ID / Windows Hello and
        an authenticator code where standard allows it. EVERY entry is shown, marked against the entries signed here last (farm_secrets_view): in the
        sheet when all fit and no line was sent, else in the details window first, which also shows each entry's line
        when the script sent them (`lines`, each checked against its entry's hash: farm_secrets_lines). A line is
        never put in the sheet text. Shares CONFIRM_RATE."""
        import gt_integrity as GI
        eff = auth.reload()
        if not eff.enabled:
            raise Denied("disabled", "gt unlock is off")
        if eff.failed_closed:
            raise Denied("failed_closed", "; ".join(eff.problems))
        try:
            manifest = GI.farm_secrets_check(params.get("manifest"))
        except GI.FarmSecretsError as e:
            raise Denied("bad_manifest", "the accepted-lines record is refused: %s" % e)
        kind, _root, _s = auth.classify(peer)
        why = None if kind == "terminal" and auth.interactive(peer) else "not a person's terminal"
        why = why or farm_secrets_requester_problem(peer)
        if why:
            auth.audit("sign_farm_secrets", verdict="deny", reason="wrong_requester", subject=peer.get("pid"))
            raise Denied("wrong_requester", "accepted lines are signed only through the sealed %s, run by a person at a "
                         "terminal: %s" % (GI.FARM_SECRETS_SCRIPT, why))
        usable = auth.usable_factors()
        if not (any(x in P.PLATFORM_FACTORS for x in usable) or "totp" in usable):
            raise Denied("no_platform_factor", "signing accepted lines needs Touch ID, Windows Hello or an "
                         "authenticator code, and none is enrolled and usable")
        digest = GI.farm_secrets_digest(manifest)
        if _mac() and (len(manifest["entries"]) > FARM_SECRETS_SHOW_LINES or params.get("lines") is None):
            # recheck round 2: on macOS the window always shows every entry's line; never "the terminal showed them"
            raise Denied("not_previewable", "on macOS every accepted line is shown before Touch ID or your authenticator code: send one line per "
                         "entry, at most %d entries at a time" % FARM_SECRETS_SHOW_LINES)
        lines = farm_secrets_lines(manifest, params.get("lines"))
        last = F.read_json(auth.path(FARM_SECRETS_LAST), {}) or {}
        prev = {}
        for k in (last.get("entries") if isinstance(last, dict) and isinstance(last.get("entries"), list) else []):
            if isinstance(k, list) and len(k) == 4 and all(isinstance(x, str) for x in k[:3]) and type(k[3]) is int:
                prev[tuple(k[:3])] = k[3]
        text, rows = farm_secrets_view(requester(peer), manifest, digest, prev, lines)
        now = time.monotonic()
        with auth.lock:
            recent = [t for t in auth.confirm_times if now - t < 60]
            if len(recent) >= CONFIRM_RATE:
                auth.confirm_times = recent
                raise Denied("rate", "at most %d confirmations a minute; wait and ask again" % CONFIRM_RATE)
            recent.append(now)
            auth.confirm_times = recent
        lk = auth._prompting(("farm-secrets", peer["pid"]))
        evidence = {}
        try:
            ctx = auth._ctx(text, conn, rid, tty(params))
            if rows is not None and not farm_details_accepted(ctx, rows, FARM_SECRETS_TITLE):
                auth.audit("sign_farm_secrets", verdict="deny", reason="details_not_accepted", digest=digest[:16])
                raise Denied("cancelled", "the details window was cancelled or could not be shown")
            try:
                auth.collect(ctx, GI.FARM_SECRETS_PURPOSE, GI.FARM_SECRETS_SCOPE + digest, requester(peer), k=1,
                             need_platform=True, evidence=evidence, op="farm_secrets", only=farm_signing_only())
            except Denied as e:
                auth.audit("sign_farm_secrets", verdict="deny", reason=e.code, digest=digest[:16])
                raise
        finally:
            lk.release()
        name = signing_factor(evidence)
        if name is None or not isinstance(evidence["sigs"][name], (bytes, bytearray)):
            raise Denied("no_signature", "no factor produced a signature")
        if not auth.audit("sign_farm_secrets", verdict="ok", reason="digest " + digest[:16],
                          entries=len(manifest["entries"]), factor=name):
            raise Denied("audit_failed", "the audit log could not be written")
        try:                     # what the next prompt counts against; display only, never a trust input
            F.write_private(auth.path(FARM_SECRETS_LAST), (json.dumps(
                {"digest": digest, "entries": [list(_fs_key(e)) + [e["count"]] for e in manifest["entries"]]},
                sort_keys=True) + "\n").encode("utf-8"))
        except OSError:
            pass
        return {"factor": name, "digest": digest, "requester": evidence["requester"],
                "nonce": base64.b64encode(evidence["nonce"]).decode("ascii"),
                "sig": base64.b64encode(evidence["sigs"][name]).decode("ascii"), "shown": text}

    # ---------------------------------------------------------- the farm-sending period (0.23.0, farm)
    @method
    def sign_farm_period(peer, params, conn=None, rid=None):
        """A platform-factor signature that opens a farm-sending period (gt_integrity.verify_farm_period checks it).
        The caller's only say is `days`; every other param is ignored. The id and the end are made HERE, the hosts
        on the sheet come from the SIGNED farm manifest read here, and a lockdown is read ONCE, before the prompt,
        so the `lock` signed is the one the sheet showed. sign_farm_corpus's requester rule, with the sealed
        gt_farm_open.py run as `python3 -I <script> open <hex id>`. ONE fresh Touch ID / Windows Hello and nothing
        weaker; every refusal below comes before any prompt. Shares CONFIRM_RATE. Stores nothing."""
        import gt_integrity as GI
        eff = auth.reload()
        if not eff.enabled:
            raise Denied("disabled", "gt unlock is off")
        if eff.failed_closed:
            raise Denied("failed_closed", "; ".join(eff.problems))
        days = params.get("days")
        if type(days) is not int or not 1 <= days <= FARM_PERIOD_MAX_DAYS:
            raise Denied("bad_days", "days must be a whole number from 1 to %d" % FARM_PERIOD_MAX_DAYS)
        kind, _root, _s = auth.classify(peer)
        why = None if kind == "terminal" and auth.interactive(peer) else "not a person's terminal"
        why = why or farm_open_requester_problem(peer)
        if why:
            auth.audit("sign_farm_period", verdict="deny", reason="wrong_requester", subject=peer.get("pid"))
            raise Denied("wrong_requester", "a farm period is opened only through the sealed %s, run by a person at a "
                         "terminal: %s" % (GI_FARM_OPEN_SCRIPT, why))
        usable = auth.usable_factors()
        if not (any(x in P.PLATFORM_FACTORS for x in usable) or "totp" in usable):
            raise Denied("no_platform_factor", "opening a farm period needs Touch ID, Windows Hello or an "
                         "authenticator code, and none is enrolled and usable")
        hosts = farm_period_hosts()
        if not hosts:
            raise Denied("bad_manifest", "no signed farm manifest with a hosted row: there is nowhere to send to")
        lock, reason = farm_period_lockdown()
        if lock is None:
            raise Denied("bad_lockdown", "a lockdown record is there but cannot be read: nothing is signed over it")
        period_id = secrets.token_hex(16)
        wall, _mono = auth._clock()
        ends_at = int(wall) + days * 86400
        where = hosts[0] if len(hosts) == 1 else "%s and %s" % (", ".join(hosts[:-1]), hosts[-1])
        lines = [] if lock == "-" else ["LOCKDOWN is on (%s). Approving ends it." % GI.farm_escape(reason)[:40]]
        lines.append("Send farm jobs to %s until %s. Any program running as you can submit jobs."
                     % (where, time.strftime("%a %d %b %H:%M", time.localtime(ends_at))))
        text = "\n".join(lines)
        if len(text) > AP.HELPER_CAP:
            raise Denied("not_previewable", "the hosts do not all fit the approval box, and the list is never cut")
        now = time.monotonic()
        with auth.lock:
            recent = [t for t in auth.confirm_times if now - t < 60]
            if len(recent) >= CONFIRM_RATE:
                auth.confirm_times = recent
                raise Denied("rate", "at most %d confirmations a minute; wait and ask again" % CONFIRM_RATE)
            recent.append(now)
            auth.confirm_times = recent
        lk = auth._prompting(("farm-period", peer["pid"]))
        evidence = {}
        try:
            ctx = auth._ctx(text, conn, rid, tty(params))
            try:
                auth.collect(ctx, "farm-period", "farm-period:%s:%d:%s" % (period_id, ends_at, lock), requester(peer),
                             k=1, need_platform=True, evidence=evidence, op="farm_period", only=farm_signing_only())
            except Denied as e:
                auth.audit("sign_farm_period", verdict="deny", reason=e.code, period=period_id[:16])
                raise
        finally:
            lk.release()
        name = signing_factor(evidence)
        if name is None or not isinstance(evidence["sigs"][name], (bytes, bytearray)):
            raise Denied("no_signature", "no factor produced a signature")
        if not auth.audit("sign_farm_period", verdict="ok", reason="period " + period_id[:16], days=days,
                          ends_at=ends_at, lock=lock, factor=name):
            raise Denied("audit_failed", "the audit log could not be written")
        return {"id": period_id, "ends_at": ends_at, "lock": lock, "shown": text,
                "proof": {"factor": name, "requester": evidence["requester"],
                          "nonce": base64.b64encode(evidence["nonce"]).decode("ascii"),
                          "sig": base64.b64encode(evidence["sigs"][name]).decode("ascii")}}

    # ---------------------------------------------------------- the secrets scan's fake test values (ADR-74)
    @method
    def sign_fake_values(peer, params, conn=None, rid=None):
        """A platform-factor signature over the secrets scan's list of fake test values (gt_secrets.py checks it with
        gt_integrity._verify_platform_sig). sign_farm_secrets's rule: the caller sends the LIST as
        {"v": 1, "values": [...]} (any digest or text param is ignored), checked and digested HERE; only the installed
        gt_secrets.py run as `python3 -I <script> fake-values add` from a person's terminal (no Claude Code above it,
        a login shell above it) may ask. EVERY value is shown, escaped and marked new or kept against the list signed
        here last: in the sheet when all fit, else in the details window first. ONE fresh Touch ID / Windows Hello and
        nothing weaker (owner: "adding a value needs your Touch ID"); every refusal below comes before any prompt.
        Shares CONFIRM_RATE."""
        eff = auth.reload()
        if not eff.enabled:
            raise Denied("disabled", "gt unlock is off")
        if eff.failed_closed:
            raise Denied("failed_closed", "; ".join(eff.problems))
        values = fake_values_check(params.get("manifest"))
        kind, _root, _s = auth.classify(peer)
        why = None if kind == "terminal" and auth.interactive(peer) else "not a person's terminal"
        why = why or fake_values_requester_problem(peer)
        if why:
            auth.audit("sign_fake_values", verdict="deny", reason="wrong_requester", subject=peer.get("pid"))
            raise Denied("wrong_requester", "the fake-values list is signed only through the installed %s, run by a "
                         "person at a terminal: %s" % (FAKE_VALUES_SCRIPT, why))
        only = tuple(P.PLATFORM_FACTORS)
        if not any(x in only for x in auth.usable_factors()):
            raise Denied("no_platform_factor", "signing the fake-values list needs Touch ID or Windows Hello, and "
                         "neither is enrolled and usable; an authenticator code is not accepted")
        digest = fake_values_digest(values)
        last = F.read_json(auth.path(FAKE_VALUES_LAST), {}) or {}
        prev = last.get("marks") if isinstance(last, dict) and isinstance(last.get("marks"), list) else []
        prev = [x for x in prev if isinstance(x, str)]
        text, rows = fake_values_view(requester(peer), values, digest, prev)
        now = time.monotonic()
        with auth.lock:
            recent = [t for t in auth.confirm_times if now - t < 60]
            if len(recent) >= CONFIRM_RATE:
                auth.confirm_times = recent
                raise Denied("rate", "at most %d confirmations a minute; wait and ask again" % CONFIRM_RATE)
            recent.append(now)
            auth.confirm_times = recent
        lk = auth._prompting(("fake-values", peer["pid"]))
        evidence = {}
        try:
            ctx = auth._ctx(text, conn, rid, tty(params))
            if rows is not None and not farm_details_accepted(ctx, rows, FAKE_VALUES_TITLE):
                auth.audit("sign_fake_values", verdict="deny", reason="details_not_accepted", digest=digest[:16])
                raise Denied("cancelled", "the details window was cancelled or could not be shown")
            try:
                auth.collect(ctx, FAKE_VALUES_PURPOSE, FAKE_VALUES_SCOPE + digest, requester(peer), k=1,
                             need_platform=True, evidence=evidence, op="fake_values", only=only)
            except Denied as e:
                auth.audit("sign_fake_values", verdict="deny", reason=e.code, digest=digest[:16])
                raise
        finally:
            lk.release()
        sigs = evidence.get("sigs")
        name = next((n for n in P.PLATFORM_FACTORS if n in sigs), None) if isinstance(sigs, dict) else None
        if name is None or not isinstance(sigs[name], (bytes, bytearray)):      # never an authenticator code
            raise Denied("no_signature", "no platform factor produced a signature")
        if not auth.audit("sign_fake_values", verdict="ok", reason="digest " + digest[:16], values=len(values),
                          factor=name):
            raise Denied("audit_failed", "the audit log could not be written")
        try:                     # what the next prompt marks against; display only, never a trust input
            F.write_private(auth.path(FAKE_VALUES_LAST), (json.dumps(
                {"digest": digest, "marks": sorted(_fv_mark(v) for v in values)}, sort_keys=True) + "\n"
            ).encode("utf-8"))
        except OSError:
            pass
        return {"factor": name, "digest": digest, "requester": evidence["requester"],
                "nonce": base64.b64encode(evidence["nonce"]).decode("ascii"),
                "sig": base64.b64encode(sigs[name]).decode("ascii"), "shown": text}

    # ---------------------------------------------------------- secrets
    def _secret_gate(peer, params, conn, rid, ref):
        held = integrity_refusal("gt_unlockd secret release")   # design 27 P5 (and review C1)
        if held:
            auth.audit("secret_resolve", ref=ref, verdict="deny", reason="integrity_held")
            raise Denied("integrity_held", held)
        job = params.get("job")
        subject = params.get("subject")
        if subject is not None and not auth.consumer_ok(peer):
            # A VALUE goes back to the caller, so only gt-lotr's daemon may ask on behalf of
            # another process (gt_unlockd.is_lotr_daemon). A shell child naming the shim as
            # subject gets nothing.
            auth.audit("secret_resolve", ref=ref, verdict="deny", reason="not_a_consumer",
                       subject=peer.get("pid"))
            raise Denied("not_a_consumer", "only gt-lotr's daemon may resolve a secret on "
                         "behalf of another process", hints=consumer_hint(peer))
        if subject is not None and not gt_ipc.alive(subject.get("pid"), subject.get("start")):
            raise Denied("subject_gone", "the subject process is not running")
        target = {"pid": int(subject["pid"]), "start": subject["start"]} if subject else None
        scope = ("secret:" + ref) if job else "gt:secrets"
        v = auth.evaluate(peer, scope, subject=target, request=bool(params.get("request", True)),
                          reason="read the secret %s" % ref, conn=conn, rid=rid,
                          tty=tty(params), job=job)
        if not v["allowed"]:
            raise Denied(v["code"], v["message"], v.get("hints"))
        return v

    @method
    def secret(peer, params, conn=None, rid=None):
        ref = params.get("ref")
        if not isinstance(ref, str) or ":" not in ref:
            raise Denied("bad_request", "secret needs a ref (scheme:target)")
        scheme, target = ref.split(":", 1)
        if scheme == "sealed":
            # Single-use token (item #32): paranoid.action_tokens.secrets_unseal. Asked BEFORE the
            # gate, so a refused unseal never costs a Touch ID; the window cache below cannot
            # skip it -- every unseal spends one token.
            #
            # EXEMPTION (0.21.0): gt-lotr's own daemon is not asked for one. It opens a connection's
            # credential only to make a downstream call, and every LOTR call is already gated by its
            # own lotr_read / lotr_write / lotr_consent token, so a second token per unseal would
            # only stop the connection working unattended. The exemption is keyed on WHO is asking
            # -- auth.consumer_ok(peer), i.e. gt_unlockd.is_lotr_daemon: the installed gt-lotr's
            # lotrd.py, identified by the operating system from the socket's peer -- and never on
            # anything the caller sends: no parameter, flag or token field can switch it on. Any
            # other caller (a shell, gt unlock run/secret) still needs the token.
            if not auth.consumer_ok(peer):
                import gt_action_token as AT
                try:
                    AT.check("secrets_unseal", params.get("token"), target)
                except AT.TokenError as e:
                    auth.audit("secret_resolve", ref=ref, verdict="deny", reason=e.code,
                               subject=(params.get("subject") or peer).get("pid"))
                    raise Denied(e.code, e.message, e.hints)
        v = _secret_gate(peer, params, conn, rid, ref)
        if scheme == "sealed":
            import gt_unlock_seal as S
            if not S.NAME.match(target):              # the name goes into the prompt text
                raise Denied("bad_name", "a sealed name is one plain segment")
            # Owner decision 2026-10-03 18:37: a fresh platform factor for EVERY unseal, or
            # once per secrets_window_s -- per subject and per grant, never global (F4).
            win = int(auth.eff.policy.get("secrets_window_s") or 0)
            who = params.get("subject") or peer
            key = (who.get("pid"), who.get("start"), v.get("grant"), target)
            now = time.monotonic()
            value = None
            if win and v.get("grant"):
                with auth.lock:
                    hit = auth.sealed_cache.get(key)
                    if hit and hit[1] > now:
                        value = hit[0]
                    elif hit:
                        auth.sealed_cache.pop(key, None)
            if value is None:
                ctx = auth._ctx("%s asks to open the sealed credential %s"
                                % (requester(peer), target), conn, rid, tty(params))
                try:
                    value = S.get(auth.home, target, auth.enrolment(), auth.factors, ctx)
                except S.SealError as e:
                    raise Denied(e.code, e.message)
                if win and v.get("grant"):
                    with auth.lock:
                        if v.get("grant") in {g.gid for g in auth.grants.values()}:
                            auth.sealed_cache[key] = (value, now + win)
        else:
            import gt_unlock_brokers as B
            try:
                value = B.resolve(ref)
            except B.BrokerError as e:
                raise Denied(e.code, e.message)
        if not auth.audit("secret_resolve", ref=ref, grant=v.get("grant"), verdict="allow",
                          subject=(params.get("subject") or peer).get("pid")):
            raise Denied("audit_failed", "the audit log could not be written, so the secret "
                         "is not released")
        return {"value": value, "grant": v.get("grant")}

    @method
    def seal_put(peer, params, conn=None, rid=None):
        import gt_unlock_seal as S
        name, value = params.get("name"), params.get("value")
        if not isinstance(value, str) or not value:
            raise Denied("bad_request", "seal_put needs a value")
        v = _secret_gate(peer, dict(params, job=None), conn, rid, "sealed:%s" % name)
        try:
            ctx = auth._ctx("%s: seal a credential as sealed:%s" % (requester(peer), name),
                            conn, rid, tty(params))
            out = S.put(auth.home, name, value, auth.enrolment(), auth.factors, ctx)
        except S.SealError as e:
            raise Denied(e.code, e.message)
        _drop_cached(name)
        auth.audit("seal_put", ref="sealed:%s" % name, grant=v.get("grant"), verdict="ok")
        return out

    @method
    def seal_list(peer, params, conn=None, rid=None):
        import gt_unlock_seal as S
        return {"sealed": S.names(auth.home)}

    @method
    def seal_rm(peer, params, conn=None, rid=None):
        import gt_unlock_seal as S
        name = params.get("name")
        v = _secret_gate(peer, dict(params, job=None), conn, rid, "sealed:%s" % name)
        ok = S.remove(auth.home, name)
        _drop_cached(name)
        auth.audit("seal_rm", ref="sealed:%s" % name, grant=v.get("grant"), verdict="ok")
        return {"removed": ok}

    def _drop_cached(name):
        with auth.lock:
            for k in [k for k in auth.sealed_cache if k[3] == name]:
                auth.sealed_cache.pop(k, None)

    # ---------------------------------------------------------- enrolment
    def _terminal_problem(peer):
        """None when `peer` is a person's own terminal, else why not (named in the refusal). A person's
        terminal is: no Claude Code session above it, a controlling terminal, and a login shell above it
        (the test read_without_unlock uses). The login-shell part is what stops a detached job that opens
        a pty of its own; a terminal that starts non-login shells (GNOME Terminal's default) passes by
        running `bash -l` / `zsh -l` first (review G3a: the refusal now says so)."""
        kind, _root, _s = auth.classify(peer)
        if kind != "terminal":
            return "a Claude Code session (or a gt helper process) is above this process"
        if not _has_tty(peer):
            return "this process has no controlling terminal"
        if not auth.interactive(peer):
            if gt_ipc.IS_WINDOWS:
                return "no shell or terminal window of yours is above this process: run the command in PowerShell or cmd"
            return ("no login shell is above this process (some terminals, GNOME Terminal's default among "
                    "them, start non-login shells): run `bash -l` or `zsh -l` in the terminal, then try again")
        return None

    def _bootstrap_ok(name, peer, params):
        """Nothing enrolled yet: start with the platform factor where this machine has one,
        because enrolling it takes a physical touch / PIN, which an agent cannot supply.

        M5 (usability run 2026-10-04): the platform factor is OPTIONAL. A person who does not
        want Touch ID / Windows Hello may enrol TOTP first with `enroll totp
        --without-platform` -- honoured only for a process the KERNEL shows is a person's
        terminal: no `claude` ancestor, a controlling terminal, a login shell above it (the
        same test read_without_unlock uses, F6/H2). An agent's shell is refused, so an agent
        still cannot bootstrap factors it would then hold."""
        has_platform = False
        for plat in P.PLATFORM_FACTORS:
            f = auth.factors.get(plat)
            if f is not None and f.available()[0]:
                has_platform = True
            if f is not None and f.available()[0] and name != plat:
                if name == "totp" and params.get("skip_platform"):
                    why = _terminal_problem(peer)
                    if why is None:
                        auth.audit("enroll_bootstrap", factor=name, verdict="ok",
                                   reason="without_platform", subject=peer["pid"])
                        return
                    auth.audit("enroll_bootstrap", factor=name, verdict="deny",
                               reason="without_platform_not_a_terminal", subject=peer["pid"])
                    raise Denied("platform_first", "enrolling TOTP without %s is allowed only "
                                 "from your own terminal, and this is not one: %s. Run "
                                 "gt_unlock.py enroll totp --without-platform in a terminal window"
                                 % (plat, why))
                if plat in (auth.enrolment().get("factors") or {}):
                    raise Denied("platform_first", "%s is enrolled but the policy does not allow it, so it cannot "
                                 "back this enrolment. To use TOTP without it, run in your own terminal: "
                                 "gt_unlock.py enroll totp --without-platform (SECURITY.md section 3)" % plat)
                raise Denied("platform_first", "enrol %s first: it needs your finger or PIN, "
                             "which is what makes the rest of the enrolment trustworthy. To use "
                             "TOTP without %s, run in your own terminal: gt_unlock.py enroll "
                             "totp --without-platform (then gt_unlock.py policy enable "
                             "--factors totp; SECURITY.md section 3)" % (plat, plat))
        if not has_platform:
            # No Touch ID / Hello / helper here, so no physical touch backs the first enrolment: it is a person's
            # terminal or nothing (review G3). Otherwise an agent enrols the only factor and then answers it itself.
            why = _terminal_problem(peer)
            if why is None:
                auth.audit("enroll_bootstrap", factor=name, verdict="ok", reason="no_platform_terminal",
                           subject=peer["pid"])
                return
            auth.audit("enroll_bootstrap", factor=name, verdict="deny", reason="no_platform_not_a_terminal",
                       subject=peer["pid"])
            raise Denied("terminal_first", "no platform factor here, so the first enrolment must come from your "
                         "own terminal, and this is not one: %s. Run gt_unlock.py enroll %s in a terminal "
                         "window" % (why, name))

    # what an optional part is handed to enrol a factor of its own: the same two checks, never copies of them
    checks = types.SimpleNamespace(require_full=require_full, terminal_only=terminal_only)

    def keep_factor(name, record):
        auth.change_enrolment(lambda data: data.setdefault("factors", {}).__setitem__(name, record))

    @method
    def enroll(peer, params, conn=None, rid=None):
        name = params.get("factor")
        theirs = auth.part_factor(name)
        if theirs:
            return theirs[0](peer, params, checks, conn, rid)
        phase = params.get("phase") or "begin"
        fac = auth.factors.get(name)
        if name not in ("totp", "touchid", "hello", "sso", "password") or fac is None:
            raise Denied("bad_factor", "enrolable factors: totp, touchid, hello, sso, password")
        if name == "totp" and phase == "confirm":
            code = params.get("code")
            if not isinstance(code, str):
                raise Denied("bad_request", "confirm needs the code")
            st = auth.state()
            try:
                F.TotpFactor().confirm(auth.home, code, st, auth.eff.policy)
            except F.FactorError as e:
                raise Denied("factor_" + e.code, e.message)
            st.pop("needs_reenrol", None)
            auth.save_state(st)
            # publish order: new key file durable, then the record naming it, then the old keys removed
            try:
                try:
                    sk = F.TotpFactor().new_sign_key(auth.home)
                except OSError as e:
                    raise Denied("totp_sign_key", "TOTP was enrolled but its signing key could not be written (%s): "
                                 "run gt_unlock.py enroll totp again" % (e.strerror or type(e).__name__))
            except F.FactorError as e:
                raise Denied("factor_" + e.code, e.message)
            keep_factor("totp", {"enrolled_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                                 "account": params.get("account") or "gt",
                                 "sign_pub": sk["sign_pub"], "sign_gen": sk["sign_gen"]})
            F.TotpFactor().drop_sign_keys(auth.home, sk["sign_gen"])
            auth.audit("enroll", factor="totp", verdict="ok")
            return {"enrolled": "totp"}
        ok, why = fac.available()
        if not ok:
            raise Denied("unavailable", "%s is not available here: %s" % (name, why))
        used = require_full(peer, "enrol %s" % name, conn, rid, params)
        if not used:                      # nothing enrolled OR none usable: both are a bootstrap (review G3c)
            _bootstrap_ok(name, peer, params)
        if name == "totp":
            uri = F.TotpFactor().begin(auth.home, params.get("account") or "gt")
            auth.audit("enroll_begin", factor="totp", verdict="ok")
            return {"uri": uri, "next": "confirm"}
        ctx = auth._ctx("%s: enrol %s for gt unlock" % (requester(peer), name), conn, rid,
                        tty(params))
        try:
            rec = fac.enroll(ctx)
            # A platform factor is proven once before it is saved: the enrolment itself needs
            # the finger / PIN, and a key that cannot sign is caught now, not at first use.
            if name in P.PLATFORM_FACTORS or name == "password":
                ch = hashlib.sha256(b"gt-unlock-enrol\0" + secrets.token_bytes(32)).digest()
                fac.prove(rec, ch, ctx)
        except F.FactorError as e:
            auth.audit("enroll", factor=name, verdict="deny", reason=e.code)
            raise Denied("factor_" + e.code, e.message)
        rec["enrolled_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        keep_factor(name, rec)
        st = auth.state()
        st.pop("needs_reenrol", None)
        auth.save_state(st)
        auth.audit("enroll", factor=name, verdict="ok")
        return {"enrolled": name}

    @method
    def unenroll(peer, params, conn=None, rid=None):
        name = params.get("factor")
        theirs = auth.part_factor(name)
        if theirs:
            return theirs[1](peer, params, checks, conn, rid)
        if name not in (auth.enrolment().get("factors") or {}):
            raise Denied("not_enrolled", "%s is not enrolled" % name)
        used = require_full(peer, "remove %s" % name, conn, rid, params)
        if not used and (name in P.PLATFORM_FACTORS or name == "totp"):
            # no enrolled factor can be used now, so there was nothing to ask. Removing this one stops the machine
            # signing, which hands the farm's trust back to its table (owner 2026-11-30): a person, or not at all
            terminal_only(peer, "removing %s while no factor can be used" % name)
        if name == "totp":
            F.TotpFactor().drop_sign_keys(auth.home, None)

        def remove(data):                    # by name, whatever it holds: a damaged entry (null, {}) goes too
            (data.get("factors") or {}).pop(name, None)
        auth.change_enrolment(remove)
        if name == "totp":
            try:
                os.unlink(F.TotpFactor.seed_path(auth.home))
            except OSError:
                pass
        auth.audit("unenroll", factor=name, verdict="ok")
        return {"removed": name}

    @method
    def recovery_new(peer, params, conn=None, rid=None):
        # core's own factors only: a part's entry is no factor, and require_full would find nothing to ask for
        if not set(auth.enrolment().get("factors") or {}) & set(P.FACTORS):
            raise Denied("enrol_first", "enrol a factor before making recovery codes")
        require_full(peer, "new recovery codes", conn, rid, params)
        codes = F.RecoveryFactor().generate(auth.home)
        auth.audit("recovery_new", verdict="ok", count=len(codes))
        return {"codes": codes}

    # ---------------------------------------------------------- policy
    @method
    def policy_get(peer, params, conn=None, rid=None):
        eff = auth.reload()
        user = F.read_json(auth.path("policy.json"))
        return {"effective": eff.policy, "user": user, "problems": eff.problems,
                "enabled": eff.enabled}

    @method
    def policy_set(peer, params, conn=None, rid=None):
        new = params.get("policy")
        if not isinstance(new, dict):
            raise Denied("bad_request", "policy_set needs a policy object")
        try:
            merged = P.merge(new, None)
        except (P.PolicyError, TypeError, ValueError) as e:
            raise Denied("policy_invalid", str(e))
        eff = auth.reload()
        if merged.get("enabled"):
            prob = auth._k_problem(merged)
            if prob:
                raise Denied("enrol_first", prob)
        enrolled = list((auth.enrolment().get("factors") or {}).keys())
        plan = P.confirm_mode_plan(eff.policy, merged, enrolled, auth.usable_factors())
        if plan["loosens"]:
            if plan["terminal_only"]:
                terminal_only(peer, "loosening the TOTP confirmation mode")
            if plan["deny"]:
                raise Denied(plan["deny"], "the enrolled Touch ID or Windows Hello is not usable here, so the confirmation mode cannot be loosened")
            if not plan["recovery_ok"] and params.get("recovery"):
                raise Denied("recovery_refused", "a recovery code cannot loosen the confirmation mode")
            if not plan["tty_ok"]:
                params = dict(params, tty=False)
        new = {k: v for k, v in new.items() if k != P.ADMIN_FLOOR_KEY}
        # 0.22.0 relax: turning the STANDING relax on is a person at a terminal with the factors, never
        # an agent that holds them. A tighten-only marker (relax_off) means the person switched it off;
        # a later unrelated policy change does not bring it back, only an explicit `relax standing on`
        # (params["relax_reenable"]) does.
        # Review F2: "was on" is what the AUTHORITY enforced -- unlock on, an approved policy, the
        # standing relax in effect -- never what the file says. A `standing: true` written while
        # unlock was off (no factor) or behind the authority's back is new when unlock goes on.
        erx = eff.policy.get("relax") or {}
        was_on = bool(eff.enabled and not eff.problems and erx.get("standing")
                      and erx.get("allow", True) is True)
        off_marked = P.relax_marker_present(auth.home) or auth._relax_latched
        nrx = new.get("relax") if isinstance(new.get("relax"), dict) else {}
        want_on = bool(nrx.get("standing"))
        if want_on and off_marked and not params.get("relax_reenable"):
            new["relax"] = dict(nrx, standing=False)
            want_on = False
        # The standing value only acts once unlock is on; turning unlock on re-checks it here.
        turns_on = want_on and not was_on and bool(merged.get("enabled"))
        if turns_on:
            terminal_only(peer, "turning the standing relax on")
        data = (json.dumps(new, indent=2, sort_keys=True) + "\n").encode("utf-8")
        h = _sha(data)
        serial, ts = auth.next_approval()
        evidence = {}
        used = []
        if eff.enabled or merged.get("enabled"):
            # Turning unlock on proves the factors work before anything is locked; changing
            # or turning it off needs the same proof (step-up + K) -- and the platform
            # factor's signature over THESE bytes is the approval (F3).
            purpose = "change the unlock policy"
            if turns_on:
                purpose += (" AND turn the standing relax on (pushes, fetches, writes and the other "
                            "relaxable checks stop asking for a fresh factor)")
            used = require_full(peer, purpose, conn, rid, params,
                                bind=approval_bind(h, serial, ts), evidence=evidence)
            if not used:
                raise Denied("enrol_first", "enrol your factors before turning unlock on")
        F.write_private(auth.path("policy.json"), data)
        if off_marked and (want_on or not (new.get("relax") or {}).get("standing")):
            auth._relax_latched = False                   # lifted by a signed write, never by a deletion
            P.set_relax_marker(auth.home, False)          # the signed policy now says what the marker said
        st = write_approval(h, used, evidence, serial, ts)
        st["unlock_on"] = bool(merged.get("enabled"))     # see gt_unlock_policy.enabled_at
        # off_by_owner: True only when unlock was effectively on before this change and the new policy is
        # off (that path already collected the factors); False whenever the new policy is enabled.
        if merged.get("enabled"):
            st["off_by_owner"] = False
        elif eff.enabled and not eff.problems:
            st["off_by_owner"] = True
        auth.save_state(st)
        P.set_marker(auth.home, bool(merged.get("enabled")))
        if not merged.get("enabled"):
            auth._off_by_policy = True
        auth.reload()
        # M5: a K the owner chose (gt_unlock.py policy enable --factors) is on record twice --
        # in the approved policy bytes and here -- so a lower K is never a silent one.
        chosen = (merged.get("factors") or {}).get("chosen")
        auth.audit("policy_set", verdict="ok", enabled=bool(merged.get("enabled")),
                   k=(merged.get("factors") or {}).get("required"),
                   k_default=(P.default_policy().get("factors") or {}).get("required"),
                   k_chosen_by_owner=",".join(chosen.get("factors") or [])
                   if isinstance(chosen, dict) else None)
        return {"enabled": bool(merged.get("enabled"))}

    @method
    def policy_approve(peer, params, conn=None, rid=None):
        h = auth._policy_file_hash()
        if h is None:
            raise Denied("no_policy", "there is no policy.json to approve")
        serial, ts = auth.next_approval()
        evidence = {}
        used = require_full(peer, "approve a policy.json edited outside gt_unlock.py", conn,
                            rid, params, bind=approval_bind(h, serial, ts), evidence=evidence)
        st = write_approval(h, used, evidence, serial, ts)
        pol = F.read_json(auth.path("policy.json")) or {}
        st["unlock_on"] = bool(pol.get("enabled"))
        if pol.get("enabled"):
            st["off_by_owner"] = False
        auth.save_state(st)
        P.set_marker(auth.home, bool(pol.get("enabled")))
        if not pol.get("enabled"):
            auth._off_by_policy = True
        auth.audit("policy_approve", verdict="ok")
        return {"approved": True}

    @method
    def audit_tail(peer, params, conn=None, rid=None):
        n = max(1, min(int(params.get("n") or 20), 500))
        try:
            with open(auth.path("audit.jsonl"), "r", encoding="utf-8") as f:
                lines = f.readlines()[-n:]
        except OSError:
            lines = []
        return {"lines": [ln.rstrip("\n") for ln in lines]}

    @method
    def code_status(peer, params, conn=None, rid=None):
        """M12: the pid, start time and whether this process runs the code now on disk."""
        return auth.code_status()

    @method
    def stop_if_stale(peer, params, conn=None, rid=None):
        """M12 (usability run 2026-10-04): install / upgrade / rollback left the authority on
        OLD code (the same pid survived all three). This stops it WITHOUT a factor, but only
        when its code on disk has changed since it started -- it never grants anything: every
        grant is revoked and the next request starts the authority again from the new code.
        A same-user process could end the daemon by signal anyway (the F1 residual); this
        only adds an orderly way that drops grants and says so in the audit log."""
        cs = auth.code_status()
        if not cs["stale"]:
            return dict(cs, stopping=False)
        n = auth.revoke_all("code_updated")
        auth.audit("daemon_stop", verdict="ok", reason="code_updated", revoked=n)
        ev = getattr(auth, "stop", None)
        if ev is not None:
            ev.set()
        return dict(cs, stopping=True, revoked=n)

    @method
    def stop(peer, params, conn=None, rid=None):
        # F1: stopping frees the authority's address. While unlock is on that needs a fresh
        # factor (the platform one where usable). It is friction, not a boundary: a same-user
        # process can still kill the daemon -- which is why every client now verifies the
        # server it reaches (gt_unlock_client), and a restart revokes every grant.
        eff = auth.reload()
        usable = auth.usable_factors() if eff.enabled else []
        if usable:
            plat = any(x in P.PLATFORM_FACTORS for x in usable)
            lk = auth._prompting(("stop", peer["pid"]))
            try:
                ctx = auth._ctx("%s asks to stop the gt unlock authority (every grant is "
                                "revoked)" % requester(peer), conn, rid, tty(params))
                auth.collect(ctx, "stop", "gt:unlock:stop", requester(peer), k=1,
                             need_platform=plat, op="stop")
            finally:
                lk.release()
        auth.revoke_all("daemon_stop")
        ev = getattr(auth, "stop", None)
        if ev is not None:
            ev.set()
        return {"stopping": True}

    # ---------------------------------------------------------- confirm_action (0.23.0, D2)
    @method
    def confirm_action(peer, params, conn=None, rid=None):
        """ONE fresh factor for one action of the closed CONFIRM_ACTIONS table, asked now (never a step-up
        that is still fresh, and it never sets one), with no grant needed and none created. The prompt is THIS
        side's text, built from the checked fields, and names the requester chain (pid and command of each link);
        no caller text is shown. Unknown action, bad field or the wrong requester: refused before any prompt.
        At most CONFIRM_RATE confirmations a minute, across every requester (factor-free ones count too).
        `anchor_open` also gets a record (see confirmation_match); `grant_decide` needs a live `anchor_open`
        record for its window.

        No factor is asked for `grant_decide` or `restore`, or once the owner has switched unlock off
        (`not eff.enabled and auth.state().get("off_by_owner") is True`); a machine where unlock was never
        turned on is not switched off. `anchor_open` always asks for a factor while unlock is on."""
        eff = auth.reload()
        if eff.failed_closed:
            raise Denied("failed_closed", "; ".join(eff.problems))
        action = params.get("action")
        spec = CONFIRM_ACTIONS.get(action) if isinstance(action, str) else None
        if spec is None:
            raise Denied("unknown_action", "no such confirm action")
        fields = confirm_fields(action, params.get("fields"))
        if spec["who"] == "farm":
            return farm_confirm(peer, params, conn, rid, action, spec, fields)
        ceiling = confirm_ceiling(params.get("ceiling")) if action == "anchor_open" else None
        kind, root, _shim = auth.classify(peer)
        if spec["who"] == "claude":
            if kind != "claude":
                raise Denied("wrong_requester", "%s is asked from inside a Claude Code session (the anchor) only"
                             % action)
        elif kind != "terminal" or not auth.interactive(peer) or (
                action in ("grant_decide", "restore") and not _has_tty(peer)):
            raise Denied("wrong_requester", "%s needs a person's terminal; an agent or a process without one "
                         "cannot ask for it" % action)
        if action == "grant_decide":
            if auth.live_confirmation(fields["window_id"]) is None:
                raise Denied("no_window", "no open run window %s is known to the unlock authority"
                             % fields["window_id"][:8])
        # No factor is needed for `grant_decide` or `restore`, or once the owner has switched unlock off;
        # a machine where unlock was never turned on is not "switched off".
        st = auth.state()
        factor_free = (action in ("grant_decide", "restore") or
                       (not eff.enabled and st.get("off_by_owner") is True and auth.off_is_approved()))
        if not factor_free:
            usable = auth.usable_factors()
            if not usable:
                raise Denied("no_factor", "this needs a fresh factor and none is enrolled: gt_unlock.py enroll touchid "
                             "(or hello, or totp)")
            plat = [x for x in usable if x in P.PLATFORM_FACTORS]
        now = time.monotonic()
        with auth.lock:
            recent = [t for t in auth.confirm_times if now - t < 60]
            if len(recent) >= CONFIRM_RATE:
                auth.confirm_times = recent
                raise Denied("rate", "at most %d confirmations a minute; wait and ask again" % CONFIRM_RATE)
            recent.append(now)
            auth.confirm_times = recent
        ctx = None
        if factor_free:
            used = []
            weaker = False
        else:
            text = confirm_text(action, fields, ceiling, requester_chain(peer["pid"]), weak=not plat)
            lk = auth._prompting(("confirm",))
            try:
                ctx = auth._ctx(text, conn, rid, tty(params))
                try:
                    used = auth.collect(ctx, "confirm", "confirm:" + action, requester(peer), k=1,
                                        need_platform=bool(plat), op="confirm_action")
                except Denied as e:
                    auth.audit("confirm_action", verdict="deny", action=action, reason=e.code,
                               channel=getattr(ctx, "channel", None),
                               deny_reason=getattr(ctx, "deny_reason", None))
                    raise
            finally:
                lk.release()
            weaker = not plat
        out = {"confirmed": True, "action": action, "factors": used, "weaker": weaker}
        if action == "anchor_open":
            wall, _m = auth._clock()
            window_id = secrets.token_hex(8)
            ends_at = int(wall + fields["hours"] * 3600)
            caps = {k: fields[k] for k in ANCHOR_CAPS if k in fields}
            digest = P.window_digest(window_id, ends_at, caps, ceiling)
            anchor = {"pid": root["pid"], "start": root["start"]}
            with auth.lock:
                auth.confirm_records[window_id] = {"window_id": window_id, "digest": digest, "anchor": anchor,
                                                   "at": wall, "ends_at": ends_at}
            out.update(window_id=window_id, ends_at=ends_at, caps=caps, ceiling=ceiling, anchor=anchor,
                       digest=digest)
        auth.audit("confirm_action", verdict="allow", action=action, factors=",".join(used),
                   window=out.get("window_id") or fields.get("window_id"),
                   channel=getattr(ctx, "channel", None),
                   deny_reason=getattr(ctx, "deny_reason", None))
        return out

    @method
    def confirmation_match(peer, params, conn=None, rid=None):
        """No presence. -> {"match": bool}: yes only for a live `anchor_open` record with this window id, this
        digest and this anchor, whose end time has not passed and whose anchor pid is alive with that start."""
        wid, digest, anchor = params.get("window_id"), params.get("digest"), params.get("anchor")
        if not (isinstance(wid, str) and WINDOW_ID_RE.match(wid) and isinstance(digest, str)
                and HEX64_RE.match(digest) and isinstance(anchor, dict)):
            return {"match": False}
        rec = auth.live_confirmation(wid)
        if rec is None:
            return {"match": False}
        same = (hashlib.sha256(digest.encode()).digest() == hashlib.sha256(rec["digest"].encode()).digest()
                and anchor.get("pid") == rec["anchor"]["pid"] and anchor.get("start") == rec["anchor"]["start"])
        return {"match": bool(same), "ends_at": rec["ends_at"] if same else None}

    @method
    def confirmation_drop(peer, params, conn=None, rid=None):
        """No presence: it only takes away. A dropped record never comes back."""
        wid = params.get("window_id")
        if not (isinstance(wid, str) and WINDOW_ID_RE.match(wid)):
            return {"dropped": False}
        return {"dropped": auth.drop_confirmation(wid, "closed")}

    @method
    def confirmation_drop_all(peer, params, conn=None, rid=None):
        """No presence: it only takes away. Drops EVERY run-window record (one window per Mac): a closer whose
        window.json is damaged and whose window id is lost uses it, so putting the files back gets no worker
        (re-check N3). -> {"dropped": n}."""
        return {"dropped": auth.drop_confirmations("closed-damaged")}

    # ---------------------------------------------------------- hosted send approval and window (0.23.0, U7a)
    def farm_confirm(peer, params, conn, rid, action, spec, fields):
        """confirm_action for the two "farm" actions (design rev 4 K4). Before any prompt: unlock on; the requester
        is a person's terminal (no claude ancestor, a login shell above it -- sign_farm_corpus's rule) running the
        sealed gt_farm_approve.py exactly as `python3 -I <script> <sub> <hex id>` (for farm_send_decide the id IS
        the pending id); a platform factor is usable, or (hosted_gate standard only, none usable) an authenticator
        code; the sheet text fits whole and names the kind of check. Then the global rate, ONE such factor over a
        challenge bound to the decision, and the record (memory only)."""
        eff = auth.reload()
        if not eff.enabled:
            raise Denied("disabled", "gt unlock is off")
        preview = None
        if action == "farm_send_decide":
            preview = params.get("preview")
            if not isinstance(preview, str) or not 1 <= len(preview) <= FARM_PREVIEW_MAX:
                raise Denied("bad_field", "farm_send_decide needs a preview: 1 to %d characters of the body"
                             % FARM_PREVIEW_MAX)
        kind, root, _s = auth.classify(peer)
        if kind != "terminal" or not auth.interactive(peer):
            auth.audit("confirm_action", verdict="deny", action=action, reason="wrong_requester",
                       subject=peer.get("pid"))
            raise Denied("wrong_requester", "%s is asked only through the sealed %s, run by a person at a terminal "
                         "(a login shell above it, no Claude Code session above it)" % (action, FARM_APPROVE_SCRIPT))
        why = sealed_requester_problem(peer, FARM_APPROVE_SCRIPT, farm_approve_scripts(), sub=spec["sub"],
                                       ident=fields.get("pending_id"))
        if why:
            auth.audit("confirm_action", verdict="deny", action=action, reason="wrong_requester",
                       subject=peer.get("pid"))
            raise Denied("wrong_requester", "%s is asked only through the sealed %s: %s"
                         % (action, FARM_APPROVE_SCRIPT, why))
        # The factor (design 21 decision 2, owner 2026-11-23): a platform factor wherever one is usable; only under
        # hosted_gate standard, with none usable, an authenticator code (TOTP) and no other weaker factor. strict, an
        # unreadable config or a value that is neither profile: the platform factor only, as before.
        usable = auth.usable_factors()
        if any(x in P.PLATFORM_FACTORS for x in usable):
            only = tuple(P.PLATFORM_FACTORS)
        elif "totp" in usable and farm_gate_profile() == "standard":
            only = ("totp",)
        elif farm_gate_profile() == "standard":
            raise Denied("no_factor", "%s needs an enrolled factor: Touch ID or Windows Hello, or an authenticator "
                         "code (gt_unlock.py enroll totp); none is enrolled and usable" % action)
        else:
            raise Denied("no_platform_factor", "%s needs Touch ID or Windows Hello, and neither is enrolled and "
                         "usable; no weaker factor is accepted (hosted_gate strict)" % action)
        check = FARM_CHECK_NAMES.get(next(x for x in usable if x in only), "gt unlock")
        text = farm_confirm_text(action, fields, requester(peer), preview, check=check)
        now = time.monotonic()
        with auth.lock:
            recent = [t for t in auth.confirm_times if now - t < 60]
            if len(recent) >= CONFIRM_RATE:
                auth.confirm_times = recent
                raise Denied("rate", "at most %d confirmations a minute; wait and ask again" % CONFIRM_RATE)
            recent.append(now)
            auth.confirm_times = recent
        if action == "farm_send_decide":
            purpose = FARM_SEND_PURPOSE
            scope = "farm-send:%s:%s:%s:%s:%s" % (fields["decision"], fields["pending_id"], fields["engine"],
                                                  fields["body_sha256"], fields.get("body_alt_sha256", "-"))
        else:
            purpose = FARM_WINDOW_PURPOSE
            scope = "farm-window:%s:%d:%d" % (fields["engine"], fields["minutes"], fields["budget"])
        # owner 2026-12-22: under hosted_gate standard, a person who cancels (or cannot use) the platform factor may
        # answer with an authenticator code instead, as the other confirmations do -- unless the policy says
        # step_up.totp_with_platform: false. strict never falls back.
        totp_fallback = (only == tuple(P.PLATFORM_FACTORS) and "totp" in usable
                         and farm_gate_profile() == "standard" and auth.totp_choice_allowed())
        farm_op = "farm_send" if action == "farm_send_decide" else "farm_window"
        lk = auth._prompting(("confirm",))
        try:
            ctx = auth._ctx(text, conn, rid, tty(params))
            try:
                used = auth.collect(ctx, purpose, scope, requester(peer), k=1,
                                    need_platform=only == tuple(P.PLATFORM_FACTORS), only=only, op=farm_op)
            except Denied as e:
                if not (totp_fallback and e.code in ("factor_cancelled", "factor_unavailable", "factor_timeout",
                                                     "factor_helper_failed", "factor_locked_out")):
                    auth.audit("confirm_action", verdict="deny", action=action, reason=e.code)
                    raise
                only = ("totp",)
                text = farm_confirm_text(action, fields, requester(peer), preview, check=FARM_CHECK_NAMES["totp"])
                ctx = auth._ctx(text, conn, rid, tty(params))
                try:
                    used = auth.collect(ctx, purpose, scope, requester(peer), k=1, need_platform=False, only=only,
                                        op=farm_op)
                except Denied as e2:
                    auth.audit("confirm_action", verdict="deny", action=action, reason=e2.code)
                    raise
                auth.audit("factor_fallback", factor="totp", scope=scope, requester=requester(peer), op=farm_op,
                           reason=e.code)
        finally:
            lk.release()
        if not used or any(x not in only for x in used):                    # collect(k=1, only) => one of `only`
            raise Denied("no_platform_factor", "the decision was not made with the factor it was asked with")
        wall, mono = auth._clock()
        out = {"confirmed": True, "action": action, "factors": used, "weaker": "totp" in used}
        if action == "farm_send_decide":
            hashes = [fields["body_sha256"]] + ([fields["body_alt_sha256"]] if "body_alt_sha256" in fields else [])
            rec = {"pending_id": fields["pending_id"], "engine": fields["engine"], "host": fields["host"],
                   "model": fields["model"], "hashes": hashes, "nbytes": fields["nbytes"],
                   "decision": fields["decision"], "at": wall, "ends_at": int(wall + FARM_APPROVAL_TTL_S),
                   "mono_end": mono + FARM_APPROVAL_TTL_S}
            auth.farm_approval_put(rec)
            out.update(pending_id=rec["pending_id"], decision=rec["decision"], engine=rec["engine"],
                       expires_at=rec["ends_at"])
            auth.audit("confirm_action", verdict="allow", action=action, factors=",".join(used),
                       decision=rec["decision"], pending=rec["pending_id"][:12], engine=rec["engine"],
                       body=fields["body_sha256"][:16], nbytes=rec["nbytes"])
        else:
            secs = fields["minutes"] * 60
            rec = {"window_id": secrets.token_hex(8), "engine": fields["engine"], "host": fields["host"],
                   "model": fields["model"], "anchor": {"pid": root["pid"], "start": root["start"]},
                   "budget": fields["budget"], "remaining": fields["budget"], "at": wall,
                   "ends_at": int(wall + secs), "mono_end": mono + secs}
            auth.farm_window_put(rec)
            out.update(window_id=rec["window_id"], engine=rec["engine"], ends_at=rec["ends_at"],
                       budget=rec["budget"], anchor=rec["anchor"])
            auth.audit("confirm_action", verdict="allow", action=action, factors=",".join(used),
                       window=rec["window_id"], engine=rec["engine"], minutes=fields["minutes"],
                       budget=rec["budget"])
        out["shown"] = text
        return out

    def need_farm_broker(peer, what):
        if not auth.farm_broker_ok(peer):
            auth.audit(what, verdict="deny", reason="not_the_broker", subject=peer.get("pid"))
            raise Denied("not_the_broker", "only gt-farm's installed gt_farm_broker.py, started with python -I, "
                         "may take a hosted send approval or window budget")

    @method
    def farm_send_take(peer, params, conn=None, rid=None):
        """The broker takes the owner's decision on ONE pending hosted request, once. No presence (the touch was
        farm_send_decide's). params {pending_id, engine, body_sha256}; body_sha256 is the FULL sha256 of the exact
        bytes about to be sent (or of their max_output_tokens retry form, when the decision carried it), compared in
        full in constant time -- a prefix never matches. The record is popped before it is judged: whatever the
        answer, a second take finds nothing. -> {approved: true, pending_id, engine, host, model, hashes, nbytes};
        Denied bad_request | not_the_broker | no_approval | declined | mismatch."""
        pid_, engine, body = params.get("pending_id"), params.get("engine"), params.get("body_sha256")
        if not (isinstance(pid_, str) and re.match(CONFIRM_FIELDS["pending_id"][0], pid_)
                and isinstance(engine, str) and re.match(CONFIRM_FIELDS["engine"][0], engine)
                and isinstance(body, str) and HEX64_RE.match(body)):
            raise Denied("bad_request", "farm_send_take needs pending_id, engine and a 64-hex body_sha256")
        need_farm_broker(peer, "farm_send_take")
        try:
            rec = auth.farm_approval_take(pid_, engine, body, full_hash_equal)
        except Denied as e:
            auth.audit("farm_send_take", verdict="deny", reason=e.code, pending=pid_[:12], engine=engine)
            raise
        auth.audit("farm_send_take", verdict="allow", pending=pid_[:12], engine=engine, body=body[:16])
        return {"approved": True, "pending_id": rec["pending_id"], "engine": rec["engine"], "host": rec["host"],
                "model": rec["model"], "hashes": list(rec["hashes"]), "nbytes": rec["nbytes"]}

    @method
    def farm_window_take(peer, params, conn=None, rid=None):
        """The broker spends `nbytes` of the owner's open window for `engine`, all or nothing. No presence.
        params {engine, nbytes, window_id?}: with window_id (U10) only THAT window is spent. -> {ok: true, window_id,
        remaining, ends_at}; Denied bad_request | not_the_broker | no_window | window_budget. The broker tags what it
        holds with window_id (see farm_window_status for the purge rule)."""
        engine, nbytes, wid_ = params.get("engine"), params.get("nbytes"), params.get("window_id")
        if not (isinstance(engine, str) and re.match(CONFIRM_FIELDS["engine"][0], engine)
                and isinstance(nbytes, int) and not isinstance(nbytes, bool) and 1 <= nbytes <= FARM_MAX_BYTES
                and (wid_ is None or (isinstance(wid_, str) and WINDOW_ID_RE.match(wid_)))):
            raise Denied("bad_request", "farm_window_take needs engine and nbytes (1 to %d), and a window_id of 16 "
                         "hex if any" % FARM_MAX_BYTES)
        need_farm_broker(peer, "farm_window_take")
        try:
            wid, left, ends_at = auth.farm_window_take(engine, nbytes, wid_)
        except Denied as e:
            auth.audit("farm_window_take", verdict="deny", reason=e.code, engine=engine, nbytes=nbytes)
            raise
        auth.audit("farm_window_take", verdict="allow", engine=engine, window=wid, nbytes=nbytes, remaining=left)
        return {"ok": True, "window_id": wid, "remaining": left, "ends_at": ends_at}

    @method
    def farm_window_status(peer, params, conn=None, rid=None):
        """No presence, read-only: the live windows {window_id, engine, host, model, ends_at, remaining} (host and
        model: the signed row the owner opened it for; the broker sends inside it only for that row) and this
        authority's `started` time. PURGE RULE for the caller: a held result whose window_id is not listed here (or
        listed under a different `started`, i.e. the authority restarted) is purged at the next look, never
        released."""
        auth.farm_prune()
        with auth.lock:
            engines = list(auth.farm_windows)
        out = []
        for e in engines:
            rec = auth.live_farm_window(e)
            if rec is not None:
                out.append({"window_id": rec["window_id"], "engine": rec["engine"], "host": rec["host"],
                            "model": rec["model"], "ends_at": rec["ends_at"], "remaining": rec["remaining"]})
        return {"windows": out, "started": auth.started}

    @method
    def farm_window_close(peer, params, conn=None, rid=None):
        """No presence: it only takes away. params {engine} (optionally window_id too). -> {closed: bool}."""
        engine, wid = params.get("engine"), params.get("window_id")
        if not (isinstance(engine, str) and re.match(CONFIRM_FIELDS["engine"][0], engine)):
            return {"closed": False}
        if wid is not None and not (isinstance(wid, str) and WINDOW_ID_RE.match(wid)):
            return {"closed": False}
        return {"closed": auth.farm_window_drop(engine, "closed", wid)}

    return m


# ---- confirm_action (0.23.0, D2): the closed action table ----------------------------------------
CONFIRM_RATE = 3                       # prompts a minute, GLOBAL (a process can make new session roots)
MAX_PER_UNIT = 18                      # gt_mc MAX_ATTEMPTS (3) x the most rounds (6)
WINDOW_ID_RE = re.compile(r"\A[0-9a-f]{16}\Z")
HEX64_RE = re.compile(r"\A[0-9a-f]{64}\Z")
ANCHOR_CAPS = ("parallel", "runs", "usd", "run_usd", "cap_gb", "ckpt_gb", "ckpt_files")
_INT = r"\A[1-9][0-9]{0,8}\Z"
_DEC = r"\A(?:0|[1-9][0-9]{0,6})(?:\.[0-9]{1,2})?\Z"
_ENDPOINT = r"\A[a-z0-9][a-z0-9-]{0,31}\Z"
_HEX12 = r"\A[0-9a-f]{12}\Z"
_PAIR = r"\A[0-9a-f]{16}\Z"
_FP = r"\A[0-9a-f]{8,64}\Z"
_SCOPE = r"(?:watch|approve|grant_watch|dispatch|approve_effects)"
# field -> (regex on the string form, converter)
CONFIRM_FIELDS = {
    "hours": (_DEC, float), "runs": (_INT, int), "usd": (_DEC, float), "run_usd": (_DEC, float),
    "parallel": (r"\A[1-7]\Z", int), "cap_gb": (_DEC, float), "ckpt_gb": (_DEC, float), "ckpt_files": (_INT, int),
    "entry_id": (r"\A\d{8}T\d{6}Z-[0-9a-f]{8}\Z", str), "decision": (r"\A(?:approve|deny)\Z", str),
    "sender": (_ENDPOINT, str), "body_sha12": (_HEX12, str), "action_sha12": (_HEX12, str),
    "request_id": (r"\A[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\Z", str),
    "plan_hash12": (_HEX12, str), "root12": (_HEX12, str), "window_id": (r"\A[0-9a-f]{16}\Z", str), "units": (r"\A[1-9][0-9]{0,3}\Z", int),
    "per_unit": (r"\A[1-9][0-9]?\Z", int),
    "n": (r"\A[1-9][0-9]{0,5}\Z", int), "files": (r"\A(?:0|[1-9][0-9]{0,8})\Z", int),
    "scopes": (r"\A" + _SCOPE + r"(?:," + _SCOPE + r"){0,4}\Z", str),
    "pair_id": (_PAIR, str),
    "endpoint": (r"\A(?:[a-z0-9][a-z0-9-]{0,31}|all-pages)\Z", str),
    "kind": (r"\A(?:mac|web-page|cloud-chat|phone)\Z", str),
    "level": (r"\A(?:queue|status|approve|run)\Z", str), "approver": (r"\A(?:yes|no)\Z", str),
    "key_fp": (_FP, str),
    # hosted vault answers (design rev 4 K4): an approval binds the FULL body hash, compared with full_hash_equal,
    # never a 12-hex prefix (the farm_send_decide action that carries it is unit U7a)
    "body_sha256": (r"\A[0-9a-f]{64}\Z", str),
    # U7a: farm_send_decide / farm_window_open. The engine is a manifest row name (gt_integrity _FC_ROW), the host
    # and model what the prompt shows (escaped all the same); the pending id is the sealed opener's argv id.
    "pending_id": (r"\A[0-9a-f]{16,64}\Z", str), "engine": (r"\A[a-z0-9][a-z0-9._-]{0,31}\Z", str),
    "host": (r"\A[a-z0-9.-]{1,253}(?::[1-9][0-9]{0,4})?\Z", str), "model": (r"\A[\x21-\x7e]{1,128}\Z", str),
    "nbytes": (r"\A[1-9][0-9]{0,7}\Z", int), "body_alt_sha256": (r"\A[0-9a-f]{64}\Z", str),
    "minutes": (r"\A[1-9][0-9]{0,2}\Z", int), "budget": (r"\A[1-9][0-9]{0,7}\Z", int),
}


def full_hash_equal(a, b):
    """True only when both are 64 lowercase hex and equal in full (constant time). A prefix never matches."""
    if not (isinstance(a, str) and isinstance(b, str) and HEX64_RE.match(a) and HEX64_RE.match(b)):
        return False
    import hmac
    return hmac.compare_digest(a, b)
# action -> who may ask ("claude": the anchor's session only; "terminal": a person's terminal only), the fields
# it must carry (exactly), and the optional ones
CONFIRM_ACTIONS = {
    "anchor_open": {"who": "claude", "fields": ("hours", "runs", "usd", "run_usd", "parallel", "cap_gb"),
                    "optional": ("ckpt_gb", "ckpt_files")},
    "approval_decide": {"who": "terminal", "fields": ("entry_id", "decision", "sender", "body_sha12")},
    "security_decide": {"who": "terminal", "fields": ("request_id", "decision", "sender", "action_sha12")},
    "grant_decide": {"who": "terminal", "fields": ("plan_hash12", "root12", "window_id", "units", "per_unit",
                                                   "decision")},
    "restore": {"who": "terminal", "fields": ("window_id", "n", "files")},
    "pair": {"who": "terminal", "fields": ("scopes",)},
    "renew": {"who": "terminal", "fields": ("pair_id",)},
    "relay_setup": {"who": "terminal", "fields": ()},
    "relay_on": {"who": "terminal", "fields": ()},
    "passkey": {"who": "terminal", "fields": ("pair_id",)},
    "enroll_create": {"who": "terminal", "fields": ("endpoint", "kind", "level")},
    "enroll_level": {"who": "terminal", "fields": ("endpoint", "level")},
    "enroll_approver": {"who": "terminal", "fields": ("endpoint", "approver", "key_fp")},
    "keys_rotate": {"who": "terminal", "fields": ()},
    "enroll_renew": {"who": "terminal", "fields": ("endpoint",)},
    "mc_remote_on": {"who": "terminal", "fields": ()},
    # U7a (hosted vault answers rev 4 K4). "farm": only the sealed gt_farm_approve.py, run by a person at a terminal
    # as `python3 -I <script> <sub> <hex id>`, and only with Touch ID / Windows Hello -- no TOTP, no phone, no
    # approval_decide route. farm_send_decide's argv id IS the pending id it decides.
    "farm_send_decide": {"who": "farm", "sub": "approve",
                         "fields": ("pending_id", "engine", "host", "model", "body_sha256", "nbytes", "decision"),
                         "optional": ("body_alt_sha256",)},
    "farm_window_open": {"who": "farm", "sub": "window", "fields": ("engine", "host", "model"),
                         "optional": ("minutes", "budget")},
}


def confirm_fields(action, raw):
    """-> the checked, converted fields of `action`, or Denied("bad_field") before any prompt. Every value must
    be a string (or a plain number) matching its field's pattern; nothing else is accepted, nothing extra."""
    spec = CONFIRM_ACTIONS[action]
    raw = {} if raw is None else raw
    if not isinstance(raw, dict):
        raise Denied("bad_field", "fields must be an object")
    want, opt = set(spec["fields"]), set(spec.get("optional", ()))
    if not want <= set(raw) or not set(raw) <= want | opt:
        raise Denied("bad_field", "%s takes exactly: %s" % (action, ", ".join(spec["fields"]) or "no fields"))
    out = {}
    for k, v in raw.items():
        if isinstance(v, bool) or not isinstance(v, (str, int, float)):
            raise Denied("bad_field", "field %s has the wrong type" % k)
        if isinstance(v, float):
            s = ("%.2f" % v).rstrip("0").rstrip(".")
            if float(s) != v:
                raise Denied("bad_field", "field %s has more than two decimals" % k)
        else:
            s = str(v)
        rx, conv = CONFIRM_FIELDS[k]
        if not re.match(rx, s):
            raise Denied("bad_field", "field %s is not valid" % k)
        out[k] = conv(s)
    if action == "anchor_open":
        if not 0 < out["hours"] <= 12:
            raise Denied("bad_field", "hours must be more than 0 and at most 12")
        if out["usd"] <= 0 or out["run_usd"] <= 0 or out["run_usd"] > out["usd"] or out["cap_gb"] <= 0:
            raise Denied("bad_field", "usd, run_usd and cap_gb must be more than 0, and run_usd at most usd")
        if "ckpt_gb" in out and not 0 < out["ckpt_gb"] <= out["cap_gb"]:
            raise Denied("bad_field", "ckpt_gb must be more than 0 and at most cap_gb")
    if action == "grant_decide" and not 1 <= out["per_unit"] <= MAX_PER_UNIT:
        raise Denied("bad_field", "per_unit must be from 1 to %d" % MAX_PER_UNIT)
    if action == "pair" and len(set(out["scopes"].split(","))) != len(out["scopes"].split(",")):
        raise Denied("bad_field", "a scope is named twice")
    if action == "farm_send_decide" and out["nbytes"] > FARM_MAX_BYTES:
        raise Denied("bad_field", "nbytes is over %d" % FARM_MAX_BYTES)
    if action == "farm_window_open":
        out.setdefault("minutes", FARM_WINDOW_DEFAULT_MIN)
        out.setdefault("budget", FARM_WINDOW_DEFAULT_BYTES)
        if not 1 <= out["minutes"] <= FARM_WINDOW_MAX_MIN:
            raise Denied("bad_field", "minutes must be from 1 to %d" % FARM_WINDOW_MAX_MIN)
        if out["budget"] > FARM_MAX_BYTES:
            raise Denied("bad_field", "budget is over %d bytes" % FARM_MAX_BYTES)
    return out


_CEIL_RE = re.compile(r"\A[\x20-\x7e]{1,200}\Z")


def confirm_ceiling(raw):
    """anchor_open's tool ceiling {allow: [...], deny: [...]} (at most 64 printable rules each). Shown in the
    prompt only as counts; the digest covers it whole."""
    raw = {} if raw is None else raw
    if not isinstance(raw, dict) or not set(raw) <= {"allow", "deny"}:
        raise Denied("bad_field", "the ceiling is {allow: [...], deny: [...]}")
    out = {}
    for k in ("allow", "deny"):
        v = raw.get(k) or []
        if not isinstance(v, list) or len(v) > 64 or not all(isinstance(x, str) and _CEIL_RE.match(x) for x in v):
            raise Denied("bad_field", "ceiling %s must be at most 64 printable rules" % k)
        out[k] = list(v)
    return out


CHAIN_SHOWN = 8


def requester_chain(pid):
    """The requester's chain as the kernel's process table gives it: "comm(pid) < comm(pid) < ...", the first eight
    links; a longer chain says "chain cut" and how many links up to the root are not shown (D2 review M1), so the
    person never takes a cut chain for the whole one. Commands are cut to 24 printable characters (the person reads
    it; nothing here is the caller's)."""
    import gt_unlockd                                    # loaded already (it imports this module)
    limit = gt_unlockd.CHAIN_LIMIT
    try:
        chain = gt_ipc.ancestry(pid, limit=limit + 1)
    except Exception:                                    # noqa: BLE001
        chain = []
    links = []
    for info in chain[:CHAIN_SHOWN]:
        comm = os.path.basename(str(info.get("comm") or "?").replace("\\", "/"))
        comm = re.sub(r"[^\x21-\x7e]", "?", comm)[:24] or "?"
        links.append("%s(%s)" % (comm, info.get("pid")))
    text = " < ".join(links) or "pid %s (gone)" % pid
    if len(chain) > CHAIN_SHOWN:
        more = len(chain) - CHAIN_SHOWN
        text += " < ... (chain cut: %s more link%s up to the root not shown)" % (
            "%d+" % more if len(chain) > limit else more, "" if more == 1 else "s")
    return text


def _money(v):
    return ("$%.2f" % v).replace(".00", "")


def confirm_text(action, f, ceiling, chain, weak=False):
    """The prompt, in this side's words only, from checked fields: counts and hash prefixes, never names."""
    d = f.get("decision")
    if action == "anchor_open":
        head = ("Open a run window for %s h: %d runs, %s, %d at once (up to %s a run); checkpoints up to %s GB."
                % (("%g" % f["hours"]), f["runs"], _money(f["usd"]), f["parallel"], _money(f["run_usd"]),
                   "%g" % f["cap_gb"]))
        if ceiling and (ceiling["allow"] or ceiling["deny"]):
            head += " Tool ceiling: %d allowed, %d denied." % (len(ceiling["allow"]), len(ceiling["deny"]))
    elif action == "approval_decide":
        head = "%s bridge request %s from %s (body sha256 %s...)." % (
            "Approve" if d == "approve" else "Deny", f["entry_id"], f["sender"], f["body_sha12"])
    elif action == "security_decide":
        head = "%s drone security request %s... from %s (action sha256 %s...)." % (
            "Approve" if d == "approve" else "Deny", f["request_id"][:8], f["sender"], f["action_sha12"])
    elif action == "grant_decide":
        if d == "approve":
            head = ("Allow plan %s... in work folder %s... (window %s...): %d units to write, up to %d launches per "
                    "unit, %d in all."
                    % (f["plan_hash12"], f["root12"][:8], f["window_id"][:4], f["units"], f["per_unit"],
                       f["units"] * f["per_unit"]))
        else:
            head = "Refuse plan %s... in work folder %s... (window %s...; %d units to write)." % (
                f["plan_hash12"], f["root12"][:8], f["window_id"][:4], f["units"])
    elif action == "restore":
        head = "Restore checkpoint %d of window %s...: %d files put back; files made later in its scopes removed." % (
            f["n"], f["window_id"][:4], f["files"])
    elif action == "pair":
        head = "Pair a phone with these rights: %s." % ", ".join(f["scopes"].split(","))
    elif action == "renew":
        head = "Renew phone %s... for 30 days." % f["pair_id"][:8]
    elif action == "relay_setup":
        head = "Set up the phone relay on this Mac."
    elif action == "relay_on":
        head = "Turn the phone relay on."
    elif action == "passkey":
        head = "Enrol a security key for phone %s... to approve effects." % f["pair_id"][:8]
    elif action == "enroll_create":
        head = "Admit bridge endpoint %s (%s) at level %s." % (f["endpoint"], f["kind"], f["level"])
    elif action == "enroll_level":
        head = "Set bridge endpoint %s to level %s." % (f["endpoint"], f["level"])
    elif action == "enroll_approver":
        head = "%s bridge endpoint %s as an approver (key %s...)." % (
            "Make" if f["approver"] == "yes" else "Remove", f["endpoint"], f["key_fp"][:8])
    elif action == "keys_rotate":
        head = "Rotate the bridge group's keys."
    elif action == "enroll_renew":
        head = ("Renew every bridge web-page endpoint." if f["endpoint"] == "all-pages"
                else "Renew bridge web-page endpoint %s." % f["endpoint"])
    elif action == "mc_remote_on":
        head = "Turn on network paths between machines (mc_remote): bridge sync and send, and the phone relay."
    else:                                                 # pragma: no cover - the table is closed
        raise Denied("unknown_action", "no such confirm action")
    tail = "\nAsked by: %s" % chain
    if weak:
        tail += "\n(No Touch ID or Windows Hello is enrolled: a TOTP code, the weaker check.)"
    return head + tail


# ---- sign_farm_corpus (0.23.0, hosted vault answers U1) ------------------------------------------
FARM_CORPUS_LAST = "farm_corpus_last.json"      # in the unlock home: the files of the last manifest signed here
FARM_ARGV_SUB = re.compile(r"\A[a-z]{1,16}\Z")
FARM_ARGV_ID = re.compile(r"\A[0-9a-f]{8,64}\Z")


def farm_corpus_scripts(plugins_file=None):
    """The realpaths the sealed gt_farm_corpus.py may run from: <installPath>/scripts/ of every installed `gt` or
    `gt-farm` plugin (installed_plugins.json, by realpath). It ships in gt-farm, as gt_farm_approve.py does."""
    import gt_unlockd
    return {os.path.realpath(os.path.join(d, "scripts", "gt_farm_corpus.py"))
            for name in ("gt", "gt-farm") for d in gt_unlockd.installed_plugin_dirs(name, plugins_file)}


def farm_corpus_requester_problem(peer, scripts=None):
    """None when `peer` runs the INSTALLED gt_farm_corpus.py (realpath of its __main__ file), started isolated with
    no DYLD_* variable (gt_ipc.isolation_problem), with argv exactly [python, -I, <script>, <subcommand>, <hex id>]
    -- no path argument, no other option; else the reason. Fails closed when argv cannot be read."""
    return sealed_requester_problem(peer, GI_FARM_CORPUS_SCRIPT,
                                    farm_corpus_scripts() if scripts is None else scripts)


GI_FARM_CORPUS_SCRIPT = "gt_farm_corpus.py"
GI_FARM_SECRETS_SCRIPT = "gt_farm_secrets.py"


def farm_secrets_scripts(plugins_file=None):
    """The realpaths the sealed gt_farm_secrets.py may run from (farm_corpus_scripts' rule: gt or gt-farm installs)."""
    import gt_unlockd
    return {os.path.realpath(os.path.join(d, "scripts", GI_FARM_SECRETS_SCRIPT))
            for name in ("gt", "gt-farm") for d in gt_unlockd.installed_plugin_dirs(name, plugins_file)}


def farm_secrets_requester_problem(peer, scripts=None):
    """None when `peer` runs the INSTALLED gt_farm_secrets.py as exactly [python, -I, <script>, accept, <hex id>]
    (sealed_requester_problem), else the reason."""
    return sealed_requester_problem(peer, GI_FARM_SECRETS_SCRIPT,
                                    farm_secrets_scripts() if scripts is None else scripts, sub="accept")


# ---- sign_farm_period (0.23.0, farm) -------------------------------------------------------------
GI_FARM_OPEN_SCRIPT = "gt_farm_open.py"
FARM_PERIOD_MAX_DAYS = 30
FARM_LOCK_ID = re.compile(r"\A[0-9a-f]{8,64}\Z")


def farm_open_scripts(plugins_file=None):
    """The realpaths the sealed gt_farm_open.py may run from (farm_corpus_scripts' rule: gt or gt-farm installs)."""
    import gt_unlockd
    return {os.path.realpath(os.path.join(d, "scripts", GI_FARM_OPEN_SCRIPT))
            for name in ("gt", "gt-farm") for d in gt_unlockd.installed_plugin_dirs(name, plugins_file)}


def farm_open_requester_problem(peer, scripts=None):
    """None when `peer` runs the INSTALLED gt_farm_open.py as exactly [python, -I, <script>, open, <hex id>]
    (sealed_requester_problem), else the reason."""
    return sealed_requester_problem(peer, GI_FARM_OPEN_SCRIPT,
                                    farm_open_scripts() if scripts is None else scripts, sub="open")


def farm_period_hosts():
    """The hosts of the SIGNED farm manifest under HOME, sorted; [] when there is none usable (missing, unreadable,
    wrong shape, signature that does not verify, or no hosted row)."""
    import urllib.parse
    import gt_integrity as GI
    path = os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "farm", "corpus", "current.json")
    try:
        if not os.path.isfile(path):                    # a pipe here must not hang the authority
            return []
        with open(path, encoding="utf-8") as f:
            body = json.load(f)
        ok, _why = GI.verify_farm_corpus(body["manifest"], body["signature"])
        if ok is not True:
            return []
        return sorted({urllib.parse.urlsplit(r["base_url"]).netloc for r in body["manifest"]["rows"]})
    except Exception:                                   # noqa: BLE001 - fail closed
        return []


def farm_period_lockdown():
    """-> (lock, reason) from the broker's lockdown record: ("-", None) when there is none; (its id, its reason) for
    a usable one; (None, None) when something is there that cannot be bound. Read only: never written or removed."""
    path = os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "broker", "lockdown.json")
    if not os.path.lexists(path):
        return "-", None
    try:
        if os.path.isfile(path):                        # not a directory, dangling link or pipe
            with open(path, encoding="utf-8") as f:
                rec = json.load(f)
            ident, reason = rec["id"], rec["reason"]
            if isinstance(ident, str) and FARM_LOCK_ID.match(ident) and isinstance(reason, str):
                return ident, reason
    except Exception:                                   # noqa: BLE001 - fail closed
        pass
    return None, None


FARM_SECRETS_LAST = "farm_secrets_last.json"   # in the unlock home: the entries last signed here (display only)
FARM_SECRETS_SHOW_LINES = 50                    # at most this many entries carry their line into the details window
FARM_SECRETS_LINE_MAX = 4000                    # gt_farm_secrets.LINE_SHOW_MAX
FARM_SECRETS_TITLE = "Let gt send these accepted secret-scan lines?"


def _mac():
    """True on macOS, where the details window can show every accepted line (a seam for the tests)."""
    return sys.platform == "darwin"


def _fs_key(e):
    return (e["rule"], e["path"], e["hash"])


def farm_secrets_lines(m, lines):
    """-> the checked lines (one per entry, in entry order) or None when none were sent. Each must hash to its own
    entry (gt_baseline.slow_hash), so the window can only ever show the line that entry accepts. Denied otherwise."""
    if lines is None:
        return None
    import gt_baseline as GB
    es = m["entries"]
    if not isinstance(lines, list) or len(lines) != len(es) or len(es) > FARM_SECRETS_SHOW_LINES or not all(
            isinstance(s, str) and len(s) <= FARM_SECRETS_LINE_MAX for s in lines):
        raise Denied("bad_lines", "lines must be one string per entry (at most %d entries, %d characters each)"
                     % (FARM_SECRETS_SHOW_LINES, FARM_SECRETS_LINE_MAX))
    for e, s in zip(es, lines):
        if GB.slow_hash(e["rule"], e["path"], s) != e["hash"]:
            raise Denied("bad_lines", "a line sent is not the line its entry accepts")
    return lines


def farm_secrets_view(requester, m, digest, prev, lines=None):
    """-> (sheet text, details rows or None): this side's words only, every caller-derived string escaped. EVERY entry
    is shown, marked added (+) or kept against the entries this authority signed last (`prev`, {key: count}), and
    every entry signed last that is gone (-). The sheet, within AP.HELPER_CAP, holds them all when they fit and no
    line was sent; otherwise the details window holds them all (with each entry's line, checked by
    farm_secrets_lines, when sent) and the sheet names the fingerprint. A line never goes into the sheet text."""
    import gt_integrity as GI
    E = GI.farm_escape
    es = m["entries"]
    cur = {_fs_key(e): e["count"] for e in es}
    prev = prev or {}
    added = {_fs_key(e) for e in es if prev.get(_fs_key(e)) != e["count"]}
    gone = sorted(k for k in prev if k not in cur)
    files = len({e["path"] for e in es})
    total = sum(e["count"] for e in es)
    req = E(requester)
    head = ["SIGN accepted secret-scan lines %s for %s?" % (digest[:16], req if len(req) <= 48 else req[:47] + "~"),
            "%d line%s in %d file%s: %d new or changed, %d kept, %d no longer accepted." % (
                total, "" if total == 1 else "s", files, "" if files == 1 else "s", len(added),
                len(es) - len(added), len(gone))]

    def item(e):
        return "%s %s (%s) x%d" % ("+" if _fs_key(e) in added else " ", E(e["path"]), E(e["rule"]), e["count"])
    every = [item(e) for e in es] + ["- %s (%s)" % (E(p), E(r)) for r, p, _h in gone]
    sheet = "\n".join(head + every)
    if lines is None and len(sheet) <= AP.HELPER_CAP:
        return sheet, None
    rows = [["h", "What you are approving"],
            ["p", "gt may send these accepted lines to online AI engines; any other secret-shaped line is still "
                  "refused."]]
    if lines is None:
        rows.append(["p", "The lines themselves are not shown here (more than %d, or not sent): they were shown in "
                          "your terminal." % FARM_SECRETS_SHOW_LINES])
    for i, e in enumerate(es):
        rows.append(["p", item(e)])
        if lines is not None:
            rows.append(["s", "      " + E(lines[i])])
    if gone:
        rows.append(["h", "No longer accepted"])
        rows += [["p", "- %s (%s)" % (E(p), E(r))] for r, p, _h in gone]
    rows += [["h", "Check"], ["p", "Reference %s. The approval box shows the same reference." % digest[:16]],
             ["s", "Asked for by %s" % req]]
    return "\n".join(head + ["Every entry is listed in the window shown before this."]), rows


# ---- sign_fake_values (0.23.0, ADR-74): the secrets scan's fake test values ----------------------
# gt_secrets.py holds the same domain, purpose, scope and limits (its FAKE_* constants): the digest made here must be
# the one it re-computes, and the challenge signed here the one it verifies.
FAKE_VALUES_SCRIPT = "gt_secrets.py"
FAKE_VALUES_DOMAIN = b"gt-secrets-fake-values-v1\0"
FAKE_VALUES_PURPOSE = "secrets-fake-values-sign"
FAKE_VALUES_SCOPE = "secrets-fake-values:"
FAKE_VALUES_MAX = 1000
FAKE_VALUES_MIN_LEN = 8
FAKE_VALUES_MAX_LEN = 512
FAKE_VALUES_ARGV = ["fake-values", "add"]
FAKE_VALUES_LAST = "fake_values_last.json"      # in the unlock home: marks of the values last signed (display only)
FAKE_VALUES_TITLE = "Let the secrets scan ignore these fake test values?"


def fake_values_check(m):
    """-> the values when `m` is exactly {"v": 1, "values": [1 to FAKE_VALUES_MAX strings]}, each one a usable fake
    value (gt_secrets._usable_fake's rule, plus a length cap so each can be shown whole) and named once; else
    Denied("bad_manifest"). The refusal never repeats a value."""
    if not isinstance(m, dict) or set(m) != {"v", "values"} or type(m["v"]) is not int or m["v"] != 1:
        raise Denied("bad_manifest", "the fake-values list must hold exactly v (1) and values")
    values = m["values"]
    if not isinstance(values, list) or not 1 <= len(values) <= FAKE_VALUES_MAX:
        raise Denied("bad_manifest", "values must be a list of 1 to %d" % FAKE_VALUES_MAX)
    for v in values:
        if not (isinstance(v, str) and FAKE_VALUES_MIN_LEN <= len(v) <= FAKE_VALUES_MAX_LEN
                and "PRIVATE KEY" not in v and not any(c in v for c in "\"'\\\r\n")):
            raise Denied("bad_manifest", "a fake value is %d to %d characters with no quote, backslash or line "
                         "break, and is never a private key" % (FAKE_VALUES_MIN_LEN, FAKE_VALUES_MAX_LEN))
    if len(set(values)) != len(values):
        raise Denied("bad_manifest", "a fake value is listed twice")
    return list(values)


def fake_values_digest(values):
    """sha256(FAKE_VALUES_DOMAIN + canonical JSON of the list, in its order), hex: gt_secrets.fake_digest's bytes.
    Computed here; no caller digest is read."""
    blob = json.dumps({"v": 1, "values": list(values)}, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True).encode("ascii")
    return hashlib.sha256(FAKE_VALUES_DOMAIN + blob).hexdigest()


def _fv_mark(v):
    return hashlib.sha256(b"gt-fake-values-last\0" + v.encode("utf-8", "surrogatepass")).hexdigest()


def fake_values_scripts(plugins_file=None):
    """The realpaths the installed gt_secrets.py may run from: <installPath>/scripts/ of every installed `gt` plugin
    (installed_plugins.json, by realpath), and the copy beside the authority's own code (the same install)."""
    import gt_unlockd
    out = {os.path.realpath(os.path.join(d, "scripts", FAKE_VALUES_SCRIPT))
           for d in gt_unlockd.installed_plugin_dirs("gt", plugins_file)}
    out.add(os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), FAKE_VALUES_SCRIPT)))
    return out


def fake_values_requester_problem(peer, scripts=None):
    """None when `peer`'s __main__ file is the INSTALLED gt_secrets.py (by realpath), the interpreter was started
    isolated with no loader variable, and argv is exactly [python, -I, <that script>, fake-values, add]; else the
    reason. Fails closed when anything cannot be read."""
    allowed = fake_values_scripts() if scripts is None else scripts
    pid = (peer or {}).get("pid")
    main = gt_ipc.main_script(pid)
    if not main:
        return "its main script could not be determined (pid %s)" % pid
    if os.path.realpath(main) not in allowed:
        return "pid %s does not run the installed %s" % (pid, FAKE_VALUES_SCRIPT)
    why = gt_ipc.isolation_problem(pid)
    if why:
        return why
    args = gt_ipc.process_args(pid)
    if not (len(args) == 5 and args[1] == "-I" and args[2] == main and list(args[3:]) == FAKE_VALUES_ARGV):
        return "its command line is not exactly: python3 -I <installed %s> fake-values add" % FAKE_VALUES_SCRIPT
    return None


def fake_values_view(requester, values, digest, prev=()):
    """-> (sheet text, details rows or None): this side's words only, every caller-derived string escaped. EVERY
    value is shown, between double quotes (a value holds none), marked new (+) or kept against the marks of the list
    this authority signed last. The sheet, within AP.HELPER_CAP, holds them all when they fit; otherwise the details
    window holds them all and the sheet names the fingerprint."""
    import gt_integrity as GI
    E = GI.farm_escape
    seen = set(prev or ())
    marks = [_fv_mark(v) for v in values]
    new = sum(1 for x in marks if x not in seen)
    gone = len(seen - set(marks))
    req = E(requester)
    req = req if len(req) <= 48 else req[:47] + "~"
    n = len(values)
    head = ["SIGN fake test values %s for %s?" % (digest[:16], req),
            "%d value%s the secrets scan will ignore as a quoted literal under tests/: %d new, %d kept, %d no "
            "longer listed." % (n, "" if n == 1 else "s", new, n - new, gone)]
    every = ['%s "%s"' % ("+" if x not in seen else " ", E(v)) for v, x in zip(values, marks)]
    sheet = "\n".join(head + every)
    if len(sheet) <= AP.HELPER_CAP:
        return sheet, None
    rows = [["h", "What you are approving"],
            ["p", "The secrets scan will not report these values where one stands as a whole quoted literal in a file "
                  "under a tests/ folder. Never list a real credential."]]
    rows += [["p", item] for item in every]
    rows += [["h", "Check"], ["p", "Reference %s. The Touch ID box shows the same reference." % digest[:16]],
             ["s", "Asked for by %s" % req]]
    return "\n".join(head + ["Every value is listed in the window shown before this."]), rows


def sealed_requester_problem(peer, script, allowed, sub=None, ident=None):
    """The sealed-script rule shared by sign_farm_corpus and the hosted-send approval actions (design rev 4 K4): None
    when `peer`'s __main__ file is one of `allowed` (realpaths), the interpreter was started isolated with no loader
    variable, and argv is exactly [python, -I, <that script>, <subcommand>, <hex id>]; `sub` / `ident`, when given,
    must equal argv's subcommand / id exactly. Else the reason. Fails closed when anything cannot be read."""
    pid = (peer or {}).get("pid")
    main = gt_ipc.main_script(pid)
    if not main:
        return "its main script could not be determined (pid %s)" % pid
    if os.path.realpath(main) not in allowed:
        return "pid %s does not run the installed %s" % (pid, script)
    why = gt_ipc.isolation_problem(pid)
    if why:
        return why
    args = gt_ipc.process_args(pid)
    if not (len(args) == 5 and args[1] == "-I" and args[2] == main and FARM_ARGV_SUB.match(args[3])
            and FARM_ARGV_ID.match(args[4])):
        return "its command line is not exactly: python3 -I <installed %s> <subcommand> <hex id>" % script
    if sub is not None and args[3] != sub:
        return "its subcommand is not %r" % sub
    if ident is not None and args[4] != ident:
        return "it was opened for another request id, not this one"
    return None


# The details window (owner 2026-11-26): when the manifest does not fit the Touch ID sheet, the AUTHORITY shows all of
# it first, grouped and in plain words, and the sheet carries the same fingerprint. Never a refusal for size.
# 600 s (2026-11-28, was 180): a list of ~370 lines needs time to read. The signing client waits longer
# (gt_integrity.FARM_SIGN_WAIT_S).
FARM_DETAILS_TIMEOUT_S = 600
FARM_HOSTS = {"api.openai.com": "OpenAI", "generativelanguage.googleapis.com": "Google",
              "openrouter.ai": "OpenRouter (passes work on to other companies' models)"}
_FARM_DETAILS_JXA = r"""
ObjC.import('Cocoa');
function run(argv) {
  // the rows come on standard input: a long file list would not fit on a command line
  var input = $.NSFileHandle.fileHandleWithStandardInput.readDataToEndOfFile;
  var rows = JSON.parse(ObjC.unwrap($.NSString.alloc.initWithDataEncoding(input, $.NSUTF8StringEncoding)));
  var app = $.NSApplication.sharedApplication;
  app.setActivationPolicy($.NSApplicationActivationPolicyAccessory);
  var scroll = $.NSScrollView.alloc.initWithFrame($.NSMakeRect(0, 0, 580, 460));
  var view = $.NSTextView.alloc.initWithFrame($.NSMakeRect(0, 0, 564, 460));
  view.editable = false;
  view.drawsBackground = false;
  var all = '', spans = [];
  rows.forEach(function (r) {
    var line = (r[0] === 'h' ? '\n' : '') + r[1] + '\n';
    spans.push([r[0], all.length, line.length]);
    all += line;
  });
  view.string = $(all);
  spans.forEach(function (sp) {
    var range = $.NSMakeRange(sp[1], sp[2]);
    view.setFontRange(sp[0] === 'h' ? $.NSFont.boldSystemFontOfSize(14)
                      : $.NSFont.systemFontOfSize(sp[0] === 's' ? 11 : 13), range);
    view.setTextColorRange(sp[0] === 's' ? $.NSColor.secondaryLabelColor : $.NSColor.labelColor, range);
  });
  scroll.documentView = view;
  scroll.hasVerticalScroller = true;
  scroll.drawsBackground = false;
  var alert = $.NSAlert.alloc.init;
  alert.messageText = $(argv[0]);
  alert.addButtonWithTitle('Continue to the approval box');
  alert.addButtonWithTitle('Cancel');
  alert.accessoryView = scroll;
  app.activateIgnoringOtherApps(true);
  // read ONCE: each read of that property shows the window again (Cancel used to show it twice)
  var pressed = alert.runModal;
  return pressed == 1000 ? 'ok' : 'cancel';
}
"""
FARM_DETAILS_TITLE = "Let these AI engines work for gt?"


def _farm_facts(r):
    """One row's sign-in, maker and settings as plain sentences. A setting with no plain wording is shown as it is."""
    import gt_integrity as GI
    E = GI.farm_escape
    key = r["key_ref"]
    if key == "chatgpt-plan":
        out = ["Signs in with your ChatGPT plan"]
    elif key.startswith("keychain:"):
        out = ["Signs in with the key in your Mac Keychain: " + E(key[len("keychain:"):])]
    elif key.startswith("farm:"):
        out = ["Signs in with the key file: " + E(key[len("farm:"):])]
    else:
        out = ["Signs in with: " + E(key)]
    if r["origin"]:
        out.append("Models made by " + E(r["origin"]))
    if r["provider"]:
        out.append("Service: " + E(r["provider"]))
    if r["api"] not in ("openai-chat", key):
        out.append("Connects with: " + E(r["api"]))
    rest = {}
    for k, v in sorted((r["extras"] or {}).items()):
        if k == "provider" and isinstance(v, dict):
            left = dict(v)
            if left.get("data_collection") == "deny":
                out.append("Not allowed to collect your data")
                del left["data_collection"]
            ign = left.get("ignore")
            if isinstance(ign, list) and ign and all(isinstance(x, str) for x in ign):
                out.append("Never run on: " + ", ".join(E(x) for x in ign))
                del left["ignore"]
            if left:
                rest[k] = left
        elif k == "reasoning" and isinstance(v, dict) and list(v) == ["effort"] and isinstance(v["effort"], str):
            out.append("thinking: " + E(v["effort"]))
        elif k == "reasoning" and v == {"enabled": False}:
            out.append("thinking: off")
        else:
            rest[k] = v
    if rest:
        out.append("Other settings: " + E(GI.farm_corpus_canonical(rest).decode("ascii")))
    return out


def farm_corpus_details(requester, m, digest, wall):
    """-> [[style, line]] for the details window: "h" heading, "p" text, "s" small print. Everything the signature
    covers about engines, permissions and the public folder is here whole; every manifest string is escaped."""
    import gt_integrity as GI
    E = GI.farm_escape
    out = []

    def add(style, line):
        out.append([style, line])

    names = [r["name"] for r in m["rows"]]
    standing = (m.get("standing") or {}).get("engines") or []
    default = (m.get("classes") or {}).get("default")
    u = m.get("unattended")
    marks = m.get("marks") or []
    add("h", "What you are approving")
    if names or not marks:
        add("p", "gt may send work to %d online AI engine%s." % (len(names), "" if len(names) == 1 else "s"))
    else:
        add("p", "No online AI engine is named for gt's signed routes by this.")
    if standing:
        who = "All of them" if len(standing) == len(names) else ", ".join(E(x) for x in standing)
        add("p", "%s may receive work WITHOUT asking you each time, with no limit and no end date." % who)
        add("p", "Secrets are still scanned for before anything is sent, and your spend cap still applies.")
    elif names:
        add("p", "Each piece of work still asks you first.")
    if u:
        add("p", "Unattended: %d a day on %s until %s UTC." % (
            u["U"], E(u["engine"]), time.strftime("%Y-%m-%d %H:%M", time.gmtime(u["expires_at"]))))
    if marks:                       # owner 2026-11-30: every trust and clearance mark, each shown plainly
        add("h", "Trust and clearance (%d engine%s)" % (len(marks), "" if len(marks) == 1 else "s"))
        for x in marks:
            add("p", "\u2022  " + GI.farm_mark_line(x))
    if "source_root" in m:
        add("h", "Code they may read")
        add("p", "The published gt code in this folder counts as public:")
        add("p", E(m["source_root"]))
    groups = {}
    for r in m["rows"]:
        groups.setdefault(r["base_url"][len("https://"):], []).append(r)
    for url in sorted(groups, key=lambda x: (len(groups[x]), x)):
        rows = groups[url]
        host = url.split("/")[0]
        add("h", "%s  \u2014  %d engine%s" % (FARM_HOSTS.get(host, E(host)), len(rows), "" if len(rows) == 1 else "s"))
        facts = {r["name"]: _farm_facts(r) for r in rows}
        common = [f for f in facts[rows[0]["name"]] if all(f in facts[r["name"]] for r in rows)]
        add("s", "Web address: %s" % E(url))
        for f in common:
            add("s", f)
        add("p", "")
        for r in rows:
            add("p", "\u2022  %s%s" % (E(r["name"]), "   \u2605 used by default" if r["name"] == default else ""))
            own = ["model " + E(r["model"])]
            if r["hf_repo"] and r["hf_repo"].lower() != r["model"].lower():
                own.append("published as " + E(r["hf_repo"]))
            own += [f for f in facts[r["name"]] if f not in common]
            add("s", "      " + "  \u00b7  ".join(own))
    classes = {k: v for k, v in (m.get("classes") or {}).items() if k != "default"}
    if classes:
        add("h", "Which engine does which job")
        for k, v in sorted(classes.items()):
            add("p", "• %s: %s" % (E(k), E(v)))
    add("h", "Vault pages they may be sent")
    if not m["files"]:
        add("p", "None.")
    for f in m["files"]:
        add("p", "• " + E(f["path"]) + ("   (written by a session)" if f.get("provenance") == "session" else ""))
        add("s", "     contents %s" % f["sha256"][:16])
    add("h", "Check")
    add("p", "Reference %s. The approval box shows the same reference." % digest[:16])
    add("s", "Asked for by %s" % E(requester))
    return out


def farm_details_window(rows, title=FARM_DETAILS_TITLE):
    """Show the details; True only when the person pressed Continue. No screen, an error, a timeout: False."""
    import subprocess
    if sys.platform != "darwin" or not F.ui_allowed():
        return False
    try:
        r = subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", _FARM_DETAILS_JXA, title],
                           input=json.dumps(rows), capture_output=True, text=True, timeout=FARM_DETAILS_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0 and r.stdout.strip() == "ok"


def farm_details_accepted(ctx, rows, title=FARM_DETAILS_TITLE):
    """The details window on a Mac; elsewhere (no window exists) the same rows at the requester's terminal."""
    if sys.platform == "darwin":
        return farm_details_window(rows, title)
    if not (ctx.tty and ctx.ask_client):
        return False
    text = "\n".join([title] + [str(r[1]) for r in rows] + ["Type ok to continue (what you type is not shown)"])
    return str(ctx.ask_client({"kind": "secret", "prompt": text}) or "").strip().lower() == "ok"


def farm_corpus_text(requester, m, digest, prev, wall, info=None):
    """The signing prompt, this side's words only, from the CHECKED manifest: at most AP.HELPER_CAP characters (the
    Touch ID helper's cap) or Denied("not_previewable") before any prompt. Every caller-derived string goes through
    gt_integrity.farm_escape. Mandatory: requester, fingerprint, file counts (plus session-written and hidden-name
    counts), every row (host/path -- the schema makes every base_url https --, model, key reference, api, origin and
    Hugging Face repo when set, extras WHOLE; summarised: the hosts and the origin / repo / api counts),
    the classes, U and expiry; any of it that does not fit is not_previewable (never a size-and-hash stand-in). Then
    as many changed names as fit (hidden-character names first)."""
    import gt_integrity as GI
    E = GI.farm_escape
    cap = AP.HELPER_CAP
    files = {e["path"]: e["sha256"] for e in m["files"]}
    prev = {k: v for k, v in (prev or {}).items() if isinstance(k, str)}
    added = sorted(p for p in files if p not in prev)
    changed = sorted(p for p in files if p in prev and prev[p] != files[p])
    removed = sorted(p for p in prev if p not in files)
    session = sum(1 for e in m["files"] if e.get("provenance") == "session")
    hidden = sum(1 for p in added + changed + removed if GI.farm_escape_needed(p))
    req = E(requester)
    lines = ["SIGN farm corpus %s for %s?" % (digest[:16], req if len(req) <= 48 else req[:47] + "~")]
    counts = "Files: %d total, %d added, %d changed, %d removed" % (len(files), len(added), len(changed),
                                                                    len(removed))
    if session:
        counts += "; %d written by a session" % session
    if hidden:
        counts += "; %d names with hidden characters" % hidden
    lines.append(counts + ".")
    head = lines

    marks = m.get("marks") or []

    def body():
        out = ["Hosted rows (all https):" if m["rows"] else "Hosted rows: none."]
        for r in m["rows"]:
            line = "%s: %s model %s key %s" % (E(r["name"]), E(r["base_url"][len("https://"):]), E(r["model"]),
                                              E(r["key_ref"]))
            # signed with the row since 2026-11-26. The api is named when it is not the default openai-chat (the
            # schema allows only those two); origin and repo are what the Hugging Face gate judges the row by, shown
            # whole, and left out when blank (a blank one is no claim)
            if r["api"] != "openai-chat":
                line += " api " + E(r["api"])
            if r["origin"]:
                line += " origin " + E(r["origin"])
            if r["hf_repo"]:
                line += " hf " + E(r["hf_repo"])
            if r["provider"]:
                line += " via " + E(r["provider"])
            if r["extras"]:
                line += " extras " + E(GI.farm_corpus_canonical(r["extras"]).decode("ascii"))
            out.append(line)
        if marks:                        # mandatory: no mark is signed unseen
            out.append("Trust marks:")
            out += [GI.farm_mark_line(x) for x in marks]
        if m.get("classes"):
            out.append("Classes: " + ", ".join("%s=%s" % (E(k), E(v)) for k, v in sorted(m["classes"].items())))
        if "source_root" in m:           # design 46 part 2: shown whole, like every mandatory line
            out.append("Published gt files under %s count as public (L0)." % E(m["source_root"]))
        st = (m.get("standing") or {}).get("engines") or []
        if st:                           # mandatory: a standing permission is never signed unseen
            out.append("NO APPROVAL, NO LIMIT, NO EXPIRY for farm packets to: %s."
                       % ("all %d rows" % len(st) if len(st) == len(m["rows"]) > 1 else ", ".join(E(x) for x in st)))
        u = m.get("unattended")
        if u:
            out.append("Unattended: %d a day on %s until %s UTC." % (
                u["U"], E(u["engine"]), time.strftime("%Y-%m-%d %H:%M", time.gmtime(u["expires_at"]))))
        else:
            out.append("Unattended: off.")
        out.append("Touch only if you just reviewed it.")
        return "\n".join(head + out)
    # Everything mandatory is shown WHOLE or nothing is signed (U1 fix pass): extras too long for the sheet are
    # refused, never replaced by a size and a fingerprint -- the owner signs only text he can read.
    text = body()
    summarised = len(text) > cap
    if summarised:                        # owner 2026-11-26: too many rows for the sheet are summarised, not refused
        hosts = {}
        for r in m["rows"]:
            h = r["base_url"][len("https://"):].split("/")[0]
            hosts[h] = hosts.get(h, 0) + 1
        st = (m.get("standing") or {}).get("engines") or []
        out = ["APPROVE %d hosted engines (each one is listed in the terminal):" % len(m["rows"]),
               ", ".join("%s %d" % (E(h), n) for h, n in sorted(hosts.items()))] if m["rows"] else []
        # what the Hugging Face gate judges the rows by, counted (the terminal lists each row's own values)
        makers = {}
        for r in m["rows"]:
            if r["origin"]:
                makers[r["origin"]] = makers.get(r["origin"], 0) + 1
        basis = "Origin " + (", ".join("%s %d" % (E(k), n) for k, n in sorted(makers.items())) or "none")
        basis += "; HF repo %d of %d" % (sum(1 for r in m["rows"] if r["hf_repo"]), len(m["rows"]))
        plan = sum(1 for r in m["rows"] if r["api"] != "openai-chat")
        if plan:
            basis += "; api chatgpt-plan %d" % plan
        if m["rows"]:
            out.append(basis + ".")
        if st:
            out.append("NO APPROVAL, NO LIMIT, NO EXPIRY for farm packets to: %s."
                       % ("all %d" % len(st) if len(st) == len(m["rows"]) else ", ".join(E(x) for x in st)))
        if marks:
            out.append("%d engine trust marks, %d trusted: each is listed in the window."
                       % (len(marks), sum(1 for x in marks if x["trusted"] == "yes")))
        default = (m.get("classes") or {}).get("default")
        if default:
            out.append("Farm packets go to %s." % E(default))
        other = len([k for k in (m.get("classes") or {}) if k != "default"])
        if other:
            out.append("%d job classes bound." % other)
        if "source_root" in m:
            out.append("Published gt files under %s count as public (L0)." % E(m["source_root"]))
        u = m.get("unattended")
        out.append("Unattended: %d a day on %s." % (u["U"], E(u["engine"])) if u else "Unattended: off.")
        out.append("Touch only if you just reviewed it.")
        text = "\n".join(head + out)
    if info is not None:
        info["details"] = summarised
    if len(text) > cap:                   # still too long: the sheet points at the details window, never refuses
        st = (m.get("standing") or {}).get("engines") or []
        out = ["%d hosted engines. Details were in the window, same reference." % len(m["rows"])]
        if marks:
            out.append("Trust marks: %d, listed in the window." % len(marks))
        if st:
            out.append("NO APPROVAL, NO LIMIT, NO EXPIRY for farm packets to: %s."
                       % ("all %d" % len(st) if len(st) == len(m["rows"]) else "%d of them" % len(st)))
        if "source_root" in m:
            out.append("A code folder counts as public (L0).")
        u = m.get("unattended")
        out.append("Unattended: %d a day." % u["U"] if u else "Unattended: off.")
        out.append("Touch only if you just reviewed it.")
        text = "\n".join(head + out)
        if info is not None:
            info["details"] = True
    if len(text) > cap:
        raise Denied("not_previewable", "the corpus cannot be shown whole in the approval box (%d of %d "
                     "characters)" % (len(text), cap))
    entries = [("-", p) for p in removed] + [("~", p) for p in changed] + [("+", p) for p in added]
    entries.sort(key=lambda t: not GI.farm_escape_needed(t[1]))      # stable: hidden-character names first
    if entries:
        reserve = len(" (+%d more)" % len(entries))
        shown = []
        for mark, p in entries:
            item = mark + E(p)
            if len(text) + len("\nNames: ") + len(", ".join(shown + [item])) + reserve > cap:
                break
            shown.append(item)
        more = len(entries) - len(shown)
        tail = "\nNames: " + ", ".join(shown) if shown else "\nNames:"
        if more:
            tail += " (+%d more)" % more
        if len(text) + len(tail) <= cap:
            text += tail
    return text


# ---- hosted send approval and window, authority side (0.23.0, hosted vault answers U7a) -------------
FARM_APPROVE_SCRIPT = "gt_farm_approve.py"
FARM_APPROVAL_TTL_S = 120              # an approval is taken within this or it is gone
FARM_WINDOW_DEFAULT_MIN = 30
FARM_WINDOW_MAX_MIN = 240              # 4 h cap
FARM_WINDOW_DEFAULT_BYTES = 262144     # 256 KiB of outgoing body
FARM_MAX_BYTES = 16 * 1024 * 1024
FARM_PREVIEW_MAX = 4096                # raw characters accepted before escaping (the sheet cap decides the rest)
FARM_SEND_PURPOSE = "farm-send"
FARM_WINDOW_PURPOSE = "farm-window"


def farm_approve_scripts(plugins_file=None):
    """The realpaths the sealed gt_farm_approve.py may run from: <installPath>/scripts/ of every installed `gt` or
    `gt-farm` plugin (installed_plugins.json, by realpath)."""
    import gt_unlockd
    return {os.path.realpath(os.path.join(d, "scripts", FARM_APPROVE_SCRIPT))
            for name in ("gt", "gt-farm") for d in gt_unlockd.installed_plugin_dirs(name, plugins_file)}


FARM_CHECK_NAMES = {"touchid": "Touch ID", "hello": "Windows Hello", "totp": "an authenticator code (TOTP)"}


def farm_signing_only():
    """-> collect()'s `only` for a farm signature: under hosted_gate strict, a platform factor and never a code."""
    return None if farm_gate_profile() == "standard" else tuple(P.PLATFORM_FACTORS)


def farm_gate_profile(path=None):
    """The farm's hosted_gate profile as gt_farm_hostgate.profile reads it, from ~/.claude/vault-config.json: missing
    file or unset key `standard` (the default); a value that is neither profile, or a file that cannot be read as a
    JSON object, `strict` (fail to the stricter profile). Read on every farm confirmation, never cached."""
    path = path or os.path.join(os.path.expanduser("~"), ".claude", "vault-config.json")
    try:
        with open(path, encoding="utf-8") as fh:
            cfg = json.load(fh)
    except FileNotFoundError:
        return "standard"
    except (OSError, ValueError):
        return "strict"
    if not isinstance(cfg, dict):
        return "strict"
    v = cfg.get("hosted_gate")
    if v is None:
        return "standard"
    v = str(v).strip().lower()
    return v if v in ("standard", "strict") else "strict"


def farm_confirm_text(action, f, requester, preview=None, check=None):
    """The Touch ID sheet for a farm action, this side's words only, every caller-derived string escaped with
    gt_integrity.farm_escape. At most AP.HELPER_CAP characters or Denied("not_previewable") -- never cut. `check`: the
    kind of check asked for; an authenticator code is named on its own line (the platform sheet names itself)."""
    import gt_integrity as GI
    E = GI.farm_escape
    req = E(requester)
    req = req if len(req) <= 48 else req[:47] + "~"
    if action == "farm_send_decide":
        verb = "APPROVE" if f["decision"] == "approve" else "DECLINE"
        lines = ["%s hosted send %s to %s: %s model %s?" % (verb, f["pending_id"][:12], E(f["engine"]), E(f["host"]),
                                                            E(f["model"])),
                 "Body sha256 %s..., %d bytes%s." % (f["body_sha256"][:12], f["nbytes"],
                                                   " (or its max_output_tokens retry form)"
                                                   if f.get("body_alt_sha256") else ""),
                 "Preview: " + E(preview if preview is not None else ""),
                 "Asked by: " + req]
        if f["decision"] == "approve":
            lines.insert(3, "One send only, within %d s." % FARM_APPROVAL_TTL_S)
    elif action == "farm_window_open":
        lines = ["OPEN a hosted send window to %s: %s model %s?" % (E(f["engine"]), E(f["host"]), E(f["model"])),
                 "For %d min, up to %d bytes: session-written text goes to this engine with no per-send approval."
                 % (f["minutes"], f["budget"]),
                 "It ends when this terminal closes, at its end, or when the unlock authority restarts.",
                 "Asked by: " + req]
    else:                                                 # pragma: no cover - the table is closed
        raise Denied("unknown_action", "no such confirm action")
    if check and check not in ("Touch ID", "Windows Hello"):
        lines.insert(len(lines) - 1, "Check: %s." % check)
    text = "\n".join(lines)
    if len(text) > AP.HELPER_CAP:
        raise Denied("not_previewable", "this cannot be shown whole in the approval box (%d of %d characters): "
                     "nothing was approved; the full body is in the approval terminal" % (len(text), AP.HELPER_CAP))
    return text


def auth_version():
    import gt_unlockd
    return gt_unlockd.VERSION
