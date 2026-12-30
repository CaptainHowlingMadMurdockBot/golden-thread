#!/usr/bin/env python3
"""gt_chain.py -- the chain modules and the executor that walks a unit's chain (M5; controller design section 18).

A unit's `chain` is a list of module ids from the approved plan, e.g.
    [run, accept, retry, climb, viability, fix, accept, owner-card]
plus `ladder` (models, lowest first) and `retry_limit`. Every module takes ONE envelope and returns one:

    {"unit", "status", "evidence", "trace_ref", "model", "spent", "note", "weaker_check"}
    status: pass | fail | viable | not-viable | fixed | owner | unconfirmed

The modules never call a model themselves. They call a CTX object (run, accept, viability, owner_card, log), so the
same chain runs against fakes in a test and against real engines in use. What a chain cannot change is held HERE, not
in any module: every loop is counted (retries up to retry_limit, climbs up to the rungs above the start, a total
step cap), a chain with no `accept` is refused, a pass whose evidence was not accepted is not a pass, a chain that
ends without a pass ends as `owner`, and `log` records every module that ran.

A weaker check (DART F1) is held here too: an accept reply that carries "weaker_check" is never a pass, whatever its
"ok" says. Only an absent mark, None or False is unmarked (marked()). One that would have passed ("ok" or "unconfirmed" True) ends the chain as `unconfirmed`, with the owner
card and no more engine calls. The envelope's `weaker_check` and the log lines carry the mark of the last check made
on the current evidence.

Spend (`max_spend` is the unit's budget_usd): before each engine call the CTX's `reserve` says the most that call can
cost; a call that could take the spend past the cap is not made (reserve before). After the call its real spend is
added and checked again (settle after). An unknown reserve or an unknown spend (anything but a finite number of 0 or
more) stops the unit: a capped unit never runs on a guess.

CTX methods (all return plain data; any exception is caught here and ends the unit as `owner`, never silently; an
exception's `spent` attribute, the cost of the call that failed, is added to the unit's spend; `Stop(note)` ends the
unit as `owner` with that note):
    reserve(action, unit, model)          -> float | None                                    (only asked under a cap)
    run(unit, model, hint)                -> {"evidence": str, "spent": float}
    accept(unit, evidence, model)         -> {"ok": bool, "evidence": str, "spent": float}   (the maker never sees the checker)
                                             optional: "weaker_check", "unconfirmed" (both bool; see above)
    viability(unit, model, evidence)      -> {"viable": bool, "reason": str, "spent": float}
    owner_card(envelope, trace)           -> None                  (the question card: status owner or unconfirmed)
    log(line: dict)                       -> None
"""
import json
import sys

STATUSES = ("pass", "fail", "viable", "not-viable", "fixed", "owner", "unconfirmed")
KEYS = ("unit", "status", "evidence", "trace_ref", "model", "spent", "note", "weaker_check")
# what each module takes and returns (the validator in gt_plan.py walks the same chains)
TAKES = {"run": {"start"}, "accept": {"pass", "fixed"}, "retry": {"fail"}, "climb": {"fail"},
         "viability": {"fail"}, "fix": {"viable"}, "owner-card": {"owner", "unconfirmed"}}
RETURNS = {"run": {"pass", "fail"}, "accept": {"pass", "fail", "unconfirmed"}, "retry": {"pass", "fail", "unconfirmed"},
           "climb": {"fail", "owner"}, "viability": {"viable", "not-viable"}, "fix": {"fixed"}, "owner-card": {"owner"}}
MAX_STEPS = 60
MAX_EVIDENCE = 4000


def envelope(unit, status, model, evidence="", trace_ref="", spent=0.0, note=""):
    return {"unit": unit, "status": status, "evidence": str(evidence)[:MAX_EVIDENCE], "trace_ref": str(trace_ref)[:200],
            "model": model, "spent": round(float(spent), 6), "note": str(note)[:300], "weaker_check": False}


def valid_envelope(env):
    return (isinstance(env, dict) and set(env) == set(KEYS) and env["status"] in STATUSES
            and isinstance(env["unit"], str) and isinstance(env["spent"], (int, float)) and not isinstance(env["spent"], bool))


def _money(v):
    """-> v as a float when it is a finite number of 0 or more, else None (unknown)."""
    # a chained comparison, not math.isfinite (which raises OverflowError on 10**400); NaN and infinity fail it
    if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 1e15:
        return float(v)
    return None


def marked(d):
    """True when a pick, an engine answer or an accept reply carries "weaker_check". Only absent, None or False is
    unmarked (by identity: 0 == False, and it is a mark), so a mark of the wrong shape is read the careful way."""
    v = d.get("weaker_check")
    return v is not None and v is not False


class _Stop(Exception):
    """The unit cannot go on: it ends as `owner` with this note."""


Stop = _Stop          # a CTX method raises gt_chain.Stop(note) to send the unit to the owner with a plain note


def run_chain(unit, ctx, max_spend=None, max_steps=MAX_STEPS, spent_before=0.0):
    """-> (final envelope, trace). `unit` needs id, chain, ladder (>= 1 model); retry_limit defaults to 0.
    `spent_before` is what the unit spent in its earlier runs (gt_job's ledger): the run starts there, so the cap and
    every note are the unit's totals, not this run's."""
    uid = str(unit.get("id", "?"))
    chain = unit.get("chain") if isinstance(unit.get("chain"), list) else []
    ladder = [m for m in (unit.get("ladder") or []) if isinstance(m, str) and m]
    limit = unit.get("retry_limit")
    limit = limit if isinstance(limit, int) and not isinstance(limit, bool) and 0 <= limit <= 10 else 0
    trace = []
    st = {"rung": 0, "retries": 0, "climbed": False, "reason": "", "spent": _money(spent_before), "steps": 0,
          "accepted": False, "weak": False}
    env = envelope(uid, "fail", ladder[0] if ladder else "", note="not started")
    if not chain or chain[-1] != "owner-card" or not ladder:
        return envelope(uid, "owner", ladder[0] if ladder else "", note="the unit has no valid chain or ladder"), trace
    if "accept" not in chain:
        # nothing would ever check the engine's answer: refused before anything runs
        return envelope(uid, "owner", ladder[0], note="the unit's chain has no accept step"), trace
    if max_spend is not None and not (isinstance(max_spend, (int, float)) and not isinstance(max_spend, bool)
                                      and 0 <= max_spend <= 1e15):
        # S2 LOW: a NaN cap compared false with every spend and turned the cap off; nothing runs under a bad cap
        return envelope(uid, "owner", ladder[0], note="the unit's spend cap is not a finite number of 0 or more"), trace
    if st["spent"] is None:
        return envelope(uid, "owner", ladder[0], note="the unit's earlier spend is not a finite number of 0 or more"), trace

    def model():
        return ladder[st["rung"]]

    def log(mod, e, extra=""):
        line = {"unit": uid, "module": mod, "status": e["status"], "model": e["model"], "spent": e["spent"], "note": extra or e["note"]}
        if st["weak"]:
            line["weaker_check"] = True
        trace.append(line)
        try:
            ctx.log(line)
        except Exception:                                   # noqa: BLE001  logging must never end a unit
            pass

    def reserve(action):
        """Reserve before: under a cap, the most the next call can cost must fit in what is left."""
        if max_spend is None:
            return
        fn = getattr(ctx, "reserve", None)
        amount = _money(fn(action, unit, model())) if callable(fn) else None
        if amount is None:
            raise _Stop("the cost of the next %s call is not known, so it was not made under the unit's cap" % action)
        if st["spent"] + amount > max_spend:
            raise _Stop("the next %s call could cost %.4f; with %.4f spent that passes the unit's cap %.4f"
                        % (action, amount, st["spent"], max_spend))

    def charge(r):
        """Settle after: the call's real spend is added, then the cap is checked again."""
        spent = _money(r.get("spent")) if isinstance(r, dict) else None
        if spent is None:
            raise _Stop("the last call did not report a known spend")
        st["spent"] += spent
        if max_spend is not None and st["spent"] > max_spend:
            raise _Stop("spending %.4f passed the unit's cap %.4f" % (st["spent"], max_spend))

    def do_run(hint="", action="run"):
        st["accepted"] = st["weak"] = False                  # new evidence has not been checked
        reserve(action)
        r = ctx.run(unit, model(), hint)
        charge(r)
        ev = str(r.get("evidence", "")) if isinstance(r, dict) else ""
        return envelope(uid, "pass" if ev.strip() else "fail", model(), ev, "run:%d" % st["steps"], st["spent"],
                        "" if ev.strip() else "the engine returned nothing")

    def do_accept(evidence):
        reserve("accept")
        r = ctx.accept(unit, evidence, model())
        d = r if isinstance(r, dict) else {}
        st["weak"] = marked(d)                               # before charge: a spend stop keeps the mark
        charge(r)
        ok = d.get("ok") is True and not st["weak"]
        st["accepted"] = ok
        status, note = "pass" if ok else "fail", "" if ok else "the acceptance check failed"
        if st["weak"] and (d.get("ok") is True or d.get("unconfirmed") is True):
            status, note = "unconfirmed", ("unconfirmed (weaker check): no qualified reviewer, so an unqualified one "
                                           "passed the draft; it is not reported as passed")
        return envelope(uid, status, model(), d.get("evidence", ""), "accept:%d" % st["steps"], st["spent"], note)

    i = 0
    status_start = True
    try:
        while i < len(chain):
            st["steps"] += 1
            if st["steps"] > max_steps:
                raise _Stop("more than %d steps" % max_steps)
            mod = chain[i]
            have = "start" if status_start else env["status"]
            if mod not in TAKES or have not in TAKES[mod]:
                i += 1                                       # a module that does not take this status is passed over
                continue
            if mod == "run":
                env = do_run()
                status_start = False
            elif mod == "accept":
                if st["accepted"]:
                    i += 1                                   # this evidence already passed its check: no second look
                    continue
                env = do_accept(env["evidence"])
            elif mod == "retry":
                while env["status"] == "fail" and st["retries"] < limit:
                    st["retries"] += 1
                    env = do_run("retry %d: %s" % (st["retries"], env["note"]))
                    if env["status"] == "pass":
                        env = do_accept(env["evidence"])
                    log("retry", env)
            elif mod == "climb":
                if st["rung"] + 1 >= len(ladder):
                    env = envelope(uid, "owner", model(), env["evidence"], env["trace_ref"], st["spent"],
                                   "the top of the ladder failed")
                else:
                    st["rung"] += 1
                    st["retries"] = 0
                    st["climbed"] = True
                    env = envelope(uid, "fail", model(), env["evidence"], env["trace_ref"], st["spent"],
                                   "climbed to " + model())
            elif mod == "viability":
                if not st["climbed"]:
                    i += 1
                    continue
                reserve("viability")
                r = ctx.viability(unit, model(), env["evidence"])
                charge(r)
                ok = isinstance(r, dict) and r.get("viable") is True
                st["reason"] = str(r.get("reason", ""))[:300] if isinstance(r, dict) else ""
                st["climbed"] = False
                env = envelope(uid, "viable" if ok else "not-viable", model(), env["evidence"], env["trace_ref"], st["spent"], st["reason"])
            elif mod == "fix":
                env = do_run("fix: " + st["reason"], "fix")
                env["status"] = "fixed" if env["status"] == "pass" else "fail"
            elif mod == "owner-card":
                break                                        # the card is sent once, after the loop
            log(mod, env)
            if env["status"] == "not-viable":                # pass it up: back to the climb, which is counted by the ladder
                back = [k for k in range(0, i) if chain[k] == "climb"]
                env = dict(env, status="fail")
                if back:
                    i = back[0]
                    continue
                env = dict(env, status="owner", note="not viable and nothing above to climb to")
            if env["status"] in ("owner", "unconfirmed"):
                break                                        # straight to the card
            i += 1
        if env["status"] == "pass" and not st["accepted"]:
            env = dict(env, status="owner", note="the chain ended on evidence no accept step passed")
        if env["status"] not in ("pass", "owner", "unconfirmed"):
            env = dict(env, status="owner", note=env["note"] or "the chain ended without a pass")
    except _Stop as s:
        env = envelope(uid, "owner", model(), env["evidence"], env["trace_ref"], st["spent"], str(s))
    except Exception as e:                                   # noqa: BLE001  a failing engine call is the owner's to see
        # what the failed call cost (e.spent, set by the worker's engine) still counts; without it the spend is unknown
        cost = _money(getattr(e, "spent", None))
        if cost is not None:
            st["spent"] += cost
        env = envelope(uid, "owner", model(), env["evidence"], env["trace_ref"], st["spent"],
                       "error: %s: %s%s" % (type(e).__name__, str(e)[:200],
                                            "" if cost is not None else " (spend unknown for this call)"))
    env = dict(env, weaker_check=st["weak"])
    if env["status"] in ("owner", "unconfirmed"):
        try:
            ctx.owner_card(env, trace)
        except Exception:                                    # noqa: BLE001
            env = dict(env, note=(env["note"] + "; the owner card could not be sent")[:300])
        log("owner-card", env)
    return env, trace


if __name__ == "__main__":
    print(json.dumps({"takes": {k: sorted(v) for k, v in TAKES.items()}, "returns": {k: sorted(v) for k, v in RETURNS.items()}}))
