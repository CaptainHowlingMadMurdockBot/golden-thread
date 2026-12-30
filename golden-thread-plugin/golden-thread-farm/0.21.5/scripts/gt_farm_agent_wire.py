#!/usr/bin/env python3
"""gt_farm_agent_wire.py -- the broker's side of held hosted agent runs (gt-farm 0.21.5, phase H3): gives
gt_farm_agent_ops its dependencies from gt_farm_broker. Every turn passes the same gates a hosted packet does
(P1-P4 gate, wire gate, key, rate, Releasable gate, daily spend cap, circuit, send log). `pick` (phase H4) chooses the one engine; the owner's
approval names it."""
import hashlib
import os
import shutil
import time
import urllib.error

import gt_farm_agent_ops as OPS
import gt_farm_agent_snapshot as SN

RUN_USD_CAP = 1.0                   # one run's own spend cap, shown in the approval window
RUN_LIMITS = {"usd_cap": RUN_USD_CAP}       # the run's caps as the descriptor fixes them (open_fn), max_tokens included
# A run's data level (DART draft 5 default 5): L3 for a folder holding the owner's own code, else L2, never "public".
# gt_farm_agent_snapshot.run_level reads it before the pick (advisory: DART chooses with it); what may be held and sent
# is judged on the level proven on the opened snapshot (check_fn, then every turn).
OPNAMES = ("agent_start", "agent_status", "agent_stop")
START_KEYS = frozenset({"tar", "task", "class", "test_command", "allow", "deny"})


def run_reply_tokens():
    """-> the reply size every turn of a run asks for: the max_tokens of RUN_LIMITS through gt_farm_agent._limits,
    which open_snapshot writes into the descriptor and the loop sends on each turn. pick's context check and every
    turn's use this one figure."""
    import gt_farm_agent as A
    return int(A._limits(RUN_LIMITS)["max_tokens"])


def allowed(B, cls):
    """The run-wide conditions pick relied on, asked again on every turn (recheck): class agent-code, the P1-P4
    gate, a configured vault, the ladder table's level for the class at L2 (max_level L2, and public not no). -> (manifest, FS, vault); raises
    BrokerError naming the one that fails."""
    if cls != B.AGENT_CODE_CLASS:
        raise B._fail("bad_request", "only class 'agent-code' is supported for hosted agent runs")
    manifest = B.hostgate()["manifest"]
    FS = B._farm()[0]
    vault = FS.LV.configured_vault()
    if not vault:
        raise B._fail("hosted_off", "no configured vault for hosted runs")
    level = (FS._table_or_default(vault).get(cls) or {}).get("max_level")
    if level != "L2":
        raise B._fail("hosted_off", "the ladder table gives agent-code %s, not L2: agent runs send private code, so "
                                    "in your farm-ladder.tsv set its max_level to L2 and its public cell to yes or "
                                    "'-' (public no means no hosted level, whatever max_level says)"
                      % ("hosted level %s" % level if level else "no hosted level"))
    return manifest, FS, vault


def row_ok(B, snap, manifest, FS, vault, cls, name, text="", reply_tokens=None, live=True, data="L3"):
    """-> engine `name` when it may take, or keep, a hosted agent run of class `cls` NOW; else raises BrokerError
    naming why. pick decides each row with it and every turn asks it again (recheck), so what pick relied on still
    holds when each turn goes: a signed standing row offered for the class (gt_farm_corpus_lib.class_rows: standing,
    and the class binding), served from that row, hosted, openai-chat, priced, calibrated for the class with a verdict
    DART gives a turn; then, as the standing class route on its chosen row, P3 for this row (hostgate) and send_one's
    refusals with the class and the signed adapter (hosted_checks) over `text` with `reply_tokens` kept free (default
    run_reply_tokens). `live` False: the Hugging Face check reads what is on file only and writes nothing (no entry
    refuses), and the owner's marks for data at `data` (release_policy: untrusted or not cleared is refused; a run is
    never held above clearance). Reads only; nothing is sent."""
    CL = B._cl()
    row = next((r for r in CL.class_rows(manifest, cls) if r.get("name") == name), None)
    if row is None:
        raise B._fail("engine_config", "%s is not a signed standing engine offered for %s" % (name, cls))
    eng = (snap.get("engines") or {}).get(name)
    if not eng or not B.hosted(eng) or eng.get("manifest_row") != row:
        raise B._fail("engine_config", "%s is not served from its signed row" % name)
    if eng.get("local") or eng.get("api") != "openai-chat":
        raise B._fail("engine_config", "%s cannot make tool calls (an openai-chat hosted row)" % name)
    if B.lotr_connection(FS, name) is None:
        raise B._fail("no_lotr_route", "%s has no LOTR route, and a hosted agent turn goes only through LOTR; "
                                       "nothing was sent" % name)
    if B.price(FS, eng, 1000, 1000) is None:
        raise B._fail("engine_config", "%s has no price row" % name)
    verdicts, _missing = CL.class_calibration([row], cls, vault)
    verdict = (verdicts.get(name) or {}).get(cls)
    if verdict is None:
        raise B.BrokerError("not_calibrated", "%s is not calibrated for %s" % (name, cls), uncalibrated=[name])
    if verdict in CL.OUT_VERDICTS:
        raise B.BrokerError("not_calibrated", "%s was measured %s for %s" % (name, verdict, cls))
    B.hostgate(eng)
    B.hosted_checks(FS, eng, {"messages": [{"role": "user", "content": text}]}, cls,
                    reply_tokens=reply_tokens or run_reply_tokens(), hf_cached=not live)
    above = B.release_policy(eng, data, cls, vault)
    if above:
        raise B._fail("engine_refused", "%s is %s" % (name, above))
    return eng


def recheck(B, broker, engine, payload):
    """Every turn of a hosted agent run, before post: allowed and row_ok again for the run's engine, over the whole
    text of this turn's messages with the larger of this turn's max_tokens and run_reply_tokens kept free, the Hugging
    Face check from what is on file only (no fetch, no write). The row must still be the one the run was approved for.
    Raises BrokerError naming why (fail closed): a manifest re-signed without the row or its standing, a changed class
    binding, a ladder below L2, a calibration or orchestrate standing lost, a conversation the engine's window cannot
    hold. NOT re-run per turn: DART's own filters (the owner's caps, `main`, headroom) and its ordering, which pick
    asked once; a turn takes no DART reservation."""
    cls = B.AGENT_CODE_CLASS
    manifest, FS, vault = allowed(B, cls)
    text = "\n".join(B.strings_in(payload.get("messages") or []))
    reply = max(int(payload.get("max_tokens") or 0), run_reply_tokens())
    eng = row_ok(B, broker.snapshot(), manifest, FS, vault, cls, engine["name"], text, reply, live=False,
                 data=engine.get("run_level") or "L3")              # unsaid: the highest a run takes
    if eng.get("manifest_row") != engine.get("manifest_row") or \
            any(eng.get(k) != engine.get(k) for k in ("base_url", "model", "api")):
        raise B._fail("engine_config", "%s's signed row changed during the run" % engine["name"])


def pick(B, broker, snap, cls, prefer=None, ref=None):
    """-> the engine for a run of class `cls`: a signed STANDING row that is calibrated for agent-code, speaks
    openai-chat (tool calls) and has a price row; DART orders them, and the first one row_ok passes is the run's.
    `prefer` (the engine an earlier held request for the same run was shown with) goes first while it is still
    eligible. `ref`: the snapshot's name, whose level DART and each row's check are given. Nothing is sent here."""
    # 1-3. The run-wide conditions (class, P1-P4, vault, ladder at L2): the same function every turn asks again.
    manifest, FS, vault = allowed(B, cls)

    # 4. Gather usable engines from the signed‑standing rows (DART's input; row_ok decides the chosen row).
    CL = B._cl()
    signed_rows = CL.class_rows(manifest, cls)          # each row has at least a "name"
    engines_by_name = {}
    usable_rows = []

    snap_engines = snap.get("engines", {})
    for row in signed_rows:
        name = row.get("name")
        eng = snap_engines.get(name)
        if not eng:
            continue
        if not B.hosted(eng):
            continue
        if eng.get("manifest_row") != row:
            continue
        if eng.get("local"):
            continue
        if eng.get("api") != "openai-chat":
            continue
        if B.price(FS, eng, 1000, 1000) is None:
            continue
        engines_by_name[name] = eng
        usable_rows.append(row)

    if not usable_rows:
        raise B._fail(
            "engine_config",
            "no signed standing engine for agent-code can make tool calls and has a price row"
        )

    # 5. Calibration check.
    verdicts, missing = CL.class_calibration(usable_rows, cls, vault)
    calibrated_rows = [r for r in usable_rows if r.get("name") in verdicts]
    if not calibrated_rows:
        raise B.BrokerError(
            "not_calibrated",
            "no standing engine is calibrated for agent-code: " + ", ".join(missing),
            uncalibrated=missing
        )

    # 6. DART ordering, at the run's own level.
    data = SN.run_level(ref)
    order, pick_id, outs = B.dart_order(calibrated_rows, cls, verdicts, vault, level=data, agent_run=True)
    if pick_id:
        B.dart_release(pick_id)
    if not order:
        raise B.BrokerError("no_engine", "DART offers no calibrated engine for class %s now: %s" % (
            cls, "; ".join("%s: %s" % (n, w) for n, w in sorted(outs.items()))), uncalibrated=missing)

    # 7. The first engine in that order that row_ok passes: every check the standing class route runs on its chosen
    # row (gt_farm_broker._packet_standing) before a body exists, with the run's own reply size. The text is empty
    # here: each turn's own text is checked when it is sent (recheck). A refused row is skipped and named.
    if prefer in order:
        order = [prefer] + [n for n in order if n != prefer]
    skipped = []
    for name in order:
        if name not in engines_by_name:
            continue
        try:
            eng = row_ok(B, snap, manifest, FS, vault, cls, name, data=data)
        except B.BrokerError as e:
            skipped.append({"engine": name, "code": e.code, "message": e.message})
            continue
        return eng

    raise B.BrokerError("engine_refused", "every calibrated engine DART offered for class %s was refused before any "
                                          "contact: %s" % (cls, "; ".join("%s: %s" % (d["engine"], d["message"])
                                                                         for d in skipped) or "none offered"),
                        uncalibrated=missing, skipped=skipped)


def post(B, broker, engine, payload, timeout, level="agent-run", approval="per-run", data="L3", shipped=False):
    """One turn -> (http code, reply dict). Also the grade op's turn (gt_farm_broker.op_grade). The P1-P4 gate (U0)
    runs first on EVERY turn, for this row: a run outlives the request that started it, so sandbox mode turned off or
    a manifest re-signed without this row stops the next turn before its key is read. `data` (the level of what is
    sent; unsaid, the highest a hosted run takes) is checked against the engine's marks as send() checks it. `shipped`
    is the grade op's alone (release_policy): no agent run passes it. An engine carrying a `job` (a DART job's run)
    takes one of the job's tickets per turn (upstream_chat's `ticket`); with none left the turn is job_exhausted."""
    B.hostgate(engine)
    FS, EG, GW = B._farm()
    name, svc = engine["name"], "farm:" + engine["name"]
    above = B.release_policy(engine, data, B.AGENT_CODE_CLASS, FS.LV.configured_vault(), shipped)
    if above:
        raise B._fail("engine_refused", "%s is %s" % (name, above))
    key = broker.ready(FS, EG, engine)
    frozen = B.freeze(FS, engine, dict(payload, model=engine["model"]))
    B.gate_check(FS, B.json.loads(frozen), engine)
    via = B.lotr_via(FS, engine, frozen)
    if via is None and B.hosted(engine):
        raise B._fail("no_lotr_route", "%s has no LOTR route, and a hosted agent turn goes only through LOTR; nothing "
                                       "was sent" % engine["name"])
    if via is not None:
        B.lotr_look(via, job=bool(engine.get("job")))
    ticket = B.JobTickets(engine["job"], broker.farm_dir(), agent=True) if engine.get("job") else None
    reserve = broker.spend_reserve(FS, engine, frozen, int(payload.get("max_tokens") or B.HOSTED_MAX_TOKENS))
    actual, lease, done, t0, got = 0.0, False, False, time.monotonic(), {}
    try:
        lease = broker.breaker(svc)
        FS.LV.append_log({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "event": "hosted send", "engine": name,
                          "via": "broker", "level": level, "approval": approval,
                          **({"lotr": via[2]} if via is not None else {})})
        broker.rate_take(name)
        actual = None                              # from here a failure may still cost: keep the reserve
        try:
            code, resp = B.upstream_chat(FS, EG, engine, frozen, key, t0 + timeout, None, got, via=via, ticket=ticket)
        except B.BrokerError as e:
            if e.code in ("job_exhausted", "engine_config") and not got.get("opened"):
                actual = 0.0                        # no ticket, so no post: nothing was spent
            raise
        except EG.WireRefused:
            raise B._fail("engine_refused", "the farm's egress gate refused this send or its reply")
        except (urllib.error.URLError, OSError, ValueError, B._Late, B._Oversize):
            B.account_line(FS, engine, 0, None, len(frozen), 0)
            raise B._fail("engine_down", "the engine did not answer")
        B.account_line(FS, engine, code, resp, len(frozen), got.get("reply_bytes", 0))
        actual = B.charge(FS, engine, len(frozen), got.get("reply_bytes", 0), resp) if code == 200 else 0.0
        GW.record_result(svc, "ok" if code == 200 else "other_error", int((time.monotonic() - t0) * 1000))
        done = True
        return code, resp or {}
    finally:
        broker.spend_settle(engine, reserve, actual)
        if lease and not done:
            GW.record_result(svc, "other_error", int((time.monotonic() - t0) * 1000))


def make_runs(B, broker):
    import gt_farm_agent_hosted as HA

    def open_fn(ref, **kw):
        return SN.open_snapshot(ref, limits=dict(RUN_LIMITS), **kw)

    def check_fn(snap, engine):
        """Release's rule on the PROVEN level, before the run is held, approved or started: a run is never held above
        an engine's clearance (D6: DART picks it, so it is out)."""
        try:
            above = B.release_policy(engine, snap.get("level") or "L3", B.AGENT_CODE_CLASS,
                                     B._farm()[0].LV.configured_vault())
        except B.BrokerError as e:
            raise OPS.Refused(e.code, e.message)
        if above:
            raise OPS.Refused("engine_refused", "%s is %s" % (engine["name"], above))

    def run_fn(snap, engine, *, post_fn):
        # the configured vault: the loop's own window check reads the same calibration records as context_guard. The
        # run's level travels with the engine, so every turn is judged at it
        return HA.run_snapshot(snap, dict(engine, run_level=snap.get("level") or "L3"), post_fn=post_fn,
                               vault=B._farm()[0].LV.configured_vault())

    def ledger(line):
        B._farm()[0].LV.append_log(dict(line, at=time.strftime("%Y-%m-%dT%H:%M:%S"), event="hosted agent run"))

    # L2: sweep leftover run-* directories from a previous broker kill
    try:
        root = SN.work_root()
    except (SN.Refused, OSError):
        pass
    else:
        for name in os.listdir(root):
            if name.startswith("run-"):
                p = os.path.join(root, name)
                if os.path.isdir(p) and not os.path.islink(p):
                    shutil.rmtree(p, ignore_errors=True)

    def post_fn(eng, payload, timeout):
        """Every turn: what pick relied on, again (recheck), then the send's own gates (post). A turn's refusal ends
        the run with its code and bounded message (H2: never a key, header, URL or upstream text), carried as
        OPS.Refused so the run's status names why, not only the exception's type."""
        try:
            recheck(B, broker, eng, payload)
            return post(B, broker, eng, payload, timeout, data=eng.get("run_level") or "L3")
        except B.BrokerError as e:
            raise OPS.Refused(e.code, e.message)

    def take_fn(pid, name, sha, base_url, model):
        return B.authority_take(pid, name, sha, B.host_of(base_url), model)

    runs = OPS.AgentRuns(
        open_fn=open_fn, run_fn=run_fn, check_fn=check_fn,
        post_fn=post_fn,
        hold_fn=lambda pid, name, body: B.pending_put(pid, name, body, ["the agent run's snapshot"]),
        take_fn=take_fn, drop_fn=B.pending_drop,
        reserve_fn=lambda *a: None, settle_fn=lambda *a: None,      # post() holds the daily cap itself
        price_fn=lambda eng, i, o: B.price(B._farm()[0], eng, i, o),
        ledger_fn=ledger, discard_fn=SN.discard, ended_fn=broker.run_ended)
    runs.picked = {}                           # {the run asked for: the engine its held request was shown with}
    return runs


def handle(B, broker, runs, req, snap):
    """The three ops. -> the response dict; raises BrokerError."""
    op, payload = req["op"], req["payload"]
    try:
        if op == "agent_start":
            if set(payload) - START_KEYS or not isinstance(payload.get("class"), str):
                raise B._fail("bad_request", "agent_start is {tar, task, class, test_command, allow, deny}")
            asked = hashlib.sha256(B.json.dumps(payload, sort_keys=True).encode("utf-8", errors="surrogatepass")).hexdigest()
            engine = pick(B, broker, snap, payload["class"], prefer=runs.picked.get(asked), ref=payload.get("tar"))
            if len(runs.picked) >= 32:
                runs.picked.clear()
            runs.picked[asked] = engine["name"]
            out = runs.start({k: v for k, v in payload.items() if k != "class"}, engine)
        else:
            if set(payload) != {"id"} or not isinstance(payload["id"], str):
                raise B._fail("bad_request", "%s is {id}" % op)
            out = (runs.status if op == "agent_status" else runs.stop)(payload["id"])
    except OPS.NeedsApproval as e:
        raise B.BrokerError("needs_approval", "held for the owner: approve the run in the window gt-vault's "
                            "farm_approve_open opens (gt_farm_approve.py approve %s), then ask again within 2 minutes"
                            % e.pending_id, e.pending_id)
    except (OPS.Refused, SN.Refused) as e:
        raise B._fail(e.code, getattr(e, "message", str(e)))
    return dict(out, ok=True)
