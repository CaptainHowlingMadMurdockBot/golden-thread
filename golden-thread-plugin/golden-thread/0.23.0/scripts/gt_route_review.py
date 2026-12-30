#!/usr/bin/env python3
"""Weekly review of the routing log: per-class counts and proposed tier moves. REPORT ONLY.

    gt_route_review.py [--log-file F] [--rules F] [--policy F] [--capacity F] [--days N] [--now T] [--json]

Reads route-events.jsonl (gt_route.py's decision log: route lines and the outcome lines that refer to
them) from GT_ROUTE_HOME (default ~/.claude/golden-thread/route), with the person's route-policy.json
and route-capacity.json there if they exist. For each class it reports events, final results (ok,
failed, escalated, overridden), reopened work, validation agree or disagree, the tier a validator said
was needed against the tier used, and tokens (and cost, where the capacity file prices a tier) in total
and spent on rework. It then PROPOSES tier moves for the owner to accept; it never writes the policy,
the capacity file, the rules or the log. Standard library only, no model, no network.

Proposals are asymmetric on purpose. Moving a class UP needs little evidence: UP_MIN_OUTCOMES outcomes
with a third of them bad (failed, escalated, overridden, reopened, or a validator disagreeing), or rework
that costs a quarter of the class's total tokens. Moving DOWN needs far more: DOWN_MIN_OUTCOMES outcomes,
none of them bad and no rework at all, DOWN_MIN_AGREE agreeing validations and DOWN_MIN_NEEDED_LOWER of
them naming a lower tier as enough. The objective is total cost INCLUDING rework, not the call price, so
rework weighs against a cheaper tier. A move is one step on the ladder. A class with a floor, or one a
hard override routes to (security_critical), is never proposed down; classes starting at "main" or not
on the ladder, and "unsure", get no tier proposals. At most one class changes per week: `this_week` is
the first proposal (up moves first, by rework then bad share; then down moves).

Rework tokens are those of outcome records that failed or escalated (an attempt thrown away) and of
records marked reopened (work that came back). Tokens on a tier the capacity file does not price count
in tokens, not in cost.

Exit: 0 report printed (also when there is no log yet), 2 a named file is missing, or a file is invalid.
"""
import argparse, datetime, json, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import gt_route as gr  # noqa: E402

UP_MIN_OUTCOMES = 3
UP_BAD_SHARE = 1 / 3
UP_REWORK_SHARE = 0.25
DOWN_MIN_OUTCOMES = 20
DOWN_MIN_AGREE = 5
DOWN_MIN_NEEDED_LOWER = 3
DOWN_MAX_BAD = 0
RESULTS = ("ok", "failed", "escalated", "overridden")
WASTED = ("failed", "escalated")


def load_events(path):
    """-> (list of event dicts, count of lines that were not JSON objects)."""
    events, bad = [], 0
    for ln in Path(path).read_text().splitlines():
        if not ln.strip():
            continue
        try:
            e = json.loads(ln)
        except ValueError:
            bad += 1
            continue
        if isinstance(e, dict):
            events.append(e)
        else:
            bad += 1
    return events, bad


def _parse_ts(s):
    """-> a naive UTC datetime, or None."""
    if not isinstance(s, str):
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            t = datetime.datetime.strptime(s, fmt)
        except ValueError:
            continue
        if t.tzinfo is not None:
            t = (t - t.utcoffset()).replace(tzinfo=None)
        return t
    return None


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _price(capacity, tier):
    t = ((capacity or {}).get("tiers") or {}).get(tier)
    c = t.get("cost_per_mtok") if isinstance(t, dict) else None
    return c if _num(c) else None


def _blank():
    return {"events": 0, "no_outcome": 0, "ok": 0, "failed": 0, "escalated": 0, "overridden": 0, "reopened": 0,
            "bad": 0, "validation": {"agree": 0, "disagree": 0},
            "needed_vs_used": {"higher": 0, "same": 0, "lower": 0, "pairs": {}}, "tiers_used": {},
            "tokens": {"total": 0, "rework": 0}, "cost": {"total": 0.0, "rework": 0.0}, "_priced": False}


def _event_stats(c, ev, outs, ladder, capacity):
    c["events"] += 1
    used = ev.get("tier")
    c["tiers_used"][str(used)] = c["tiers_used"].get(str(used), 0) + 1
    if not outs:
        c["no_outcome"] += 1
        return
    final, bad = None, False
    for o in outs:
        if o.get("result") in RESULTS:
            final = o["result"]
        tier = o.get("tier") or used
        tok = o["tokens"] if _num(o.get("tokens")) and o["tokens"] >= 0 else 0
        waste = o.get("result") in WASTED or o.get("reopened") is True
        c["tokens"]["total"] += tok
        price = _price(capacity, tier)
        if price is not None and tok:
            c["_priced"] = True
            c["cost"]["total"] += tok * price / 1e6
            if waste:
                c["cost"]["rework"] += tok * price / 1e6
        if waste:
            c["tokens"]["rework"] += tok
            bad = True
    if final:
        c[final] += 1
    if final in WASTED or final == "overridden":
        bad = True
    if any(o.get("reopened") is True for o in outs):
        c["reopened"] += 1
    val = [o for o in outs if o.get("validation") in ("agree", "disagree")]
    if val:
        v = val[-1]
        c["validation"][v["validation"]] += 1
        if v["validation"] == "disagree":
            bad = True
        need, at = v.get("needed_tier"), v.get("tier") or used
        if need in ladder and at in ladder:
            nv = c["needed_vs_used"]
            d = ladder.index(need) - ladder.index(at)
            nv["higher" if d > 0 else "lower" if d < 0 else "same"] += 1
            if d:
                key = "%s->%s" % (at, need)
                nv["pairs"][key] = nv["pairs"].get(key, 0) + 1
            if d > 0:
                bad = True
    if bad:
        c["bad"] += 1


def _propose(name, c, rules, locked):
    """-> (proposal or None, the reason no move is possible, or None)."""
    ladder = rules.get("ladder") or []
    cls = rules["classes"].get(name, {})
    start = cls.get("start")
    if name == "unsure":
        return None, "unsure is a classifier miss, not a tier choice"
    if start not in ladder:
        return None, "starts at %s, not on the ladder" % start
    i = ladder.index(start)
    outcomes = c["events"] - c["no_outcome"]
    tot, rw = c["tokens"]["total"], c["tokens"]["rework"]
    rshare = (rw / tot) if tot else 0.0
    bshare = (c["bad"] / outcomes) if outcomes else 0.0
    if outcomes >= UP_MIN_OUTCOMES and (bshare >= UP_BAD_SHARE or rshare >= UP_REWORK_SHARE):
        if i + 1 >= len(ladder):
            return None, "already at the top of the ladder (%s)" % start
        why = ["%d of %d outcomes bad (failed, escalated, overridden, reopened or a validator disagreed)"
               % (c["bad"], outcomes), "rework %d of %d tokens (%.0f%%)" % (rw, tot, rshare * 100)]
        return {"class": name, "move": "up", "from": start, "to": ladder[i + 1], "why": why,
                "_key": (0, -rw, -bshare, name)}, None
    floor = cls.get("floor")
    if floor:
        return None, "has a floor (%s): never lowered" % floor
    if name in locked:
        return None, "a hard override routes here (floor class): never lowered"
    if i == 0:
        return None, None
    nv, agree = c["needed_vs_used"], c["validation"]["agree"]
    if (outcomes >= DOWN_MIN_OUTCOMES and c["bad"] <= DOWN_MAX_BAD and rw == 0 and agree >= DOWN_MIN_AGREE
            and c["validation"]["disagree"] == 0 and nv["higher"] == 0 and nv["lower"] >= DOWN_MIN_NEEDED_LOWER):
        why = ["%d outcomes, none bad, no rework" % outcomes,
               "%d validations agree, %d said a lower tier was enough" % (agree, nv["lower"])]
        return {"class": name, "move": "down", "from": start, "to": ladder[i - 1], "why": why,
                "_key": (1, -outcomes, 0, name)}, None
    return None, None


def review(events, rules, capacity=None, now=None, days=7):
    """-> the report dict. Pure: reads nothing, writes nothing."""
    gr.validate_rules(rules)
    ladder = rules.get("ladder") or []
    end = _parse_ts(now) if now else datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    if end is None:
        raise ValueError("now must be YYYY-MM-DD or YYYY-MM-DDTHH:MM:SS")
    since = end - datetime.timedelta(days=days) if days else None
    outs = {}
    for e in events:
        if e.get("type") == "outcome" and isinstance(e.get("ref"), str):
            outs.setdefault(e["ref"], []).append(e)
    classes = {}
    for e in events:
        if e.get("type") != "route" or not isinstance(e.get("id"), str) or not isinstance(e.get("class"), str):
            continue
        if since is not None:
            t = _parse_ts(e.get("ts"))
            if t is None or t < since or t > end:
                continue
        _event_stats(classes.setdefault(e["class"], _blank()), e, outs.get(e["id"], []), ladder, capacity)
    locked = {o.get("class") for o in rules.get("hard_overrides", []) if isinstance(o, dict)}
    proposals, blocked = [], []
    for name in sorted(classes):
        c = classes[name]
        spec = rules["classes"].get(name, {})
        c["start"], c["floor"], c["locked"] = spec.get("start"), spec.get("floor"), name in locked
        c["cost"] = {k: round(v, 6) for k, v in c["cost"].items()} if c.pop("_priced") else None
        p, why = _propose(name, c, rules, locked)
        if p:
            proposals.append(p)
        elif why:
            blocked.append({"class": name, "why": why})
    proposals.sort(key=lambda p: p["_key"])
    for p in proposals:
        p.pop("_key")
    return {"window": {"days": days, "since": since.strftime("%Y-%m-%dT%H:%M:%S") if since else None,
                       "until": end.strftime("%Y-%m-%dT%H:%M:%S")},
            "starts": {k: v.get("start") for k, v in sorted(rules["classes"].items())},
            "classes": classes, "proposals": proposals, "blocked": blocked,
            "this_week": proposals[0] if proposals else None,
            "writes": "none: report only; the owner applies an accepted move to route-policy.json"}


def _text(rep):
    w = rep["window"]
    out = ["Routing review (report only: nothing is written), %s to %s" % (w["since"] or "start", w["until"])]
    if rep.get("bad_lines"):
        out.append("  %d log lines were not readable and were skipped" % rep["bad_lines"])
    if not rep["classes"]:
        out.append("  no routed events in the window")
    for name, c in sorted(rep["classes"].items()):
        v, n = c["validation"], c["needed_vs_used"]
        cost = "" if c["cost"] is None else ", cost %.4f (rework %.4f)" % (c["cost"]["total"], c["cost"]["rework"])
        out.append("  %s (start %s): %d events, ok %d, failed %d, escalated %d, overridden %d, reopened %d, "
                   "no outcome %d; validation agree %d disagree %d; needed higher %d same %d lower %d; "
                   "tokens %d (rework %d)%s" % (name, c["start"], c["events"], c["ok"], c["failed"], c["escalated"],
                                                c["overridden"], c["reopened"], c["no_outcome"], v["agree"],
                                                v["disagree"], n["higher"], n["same"], n["lower"],
                                                c["tokens"]["total"], c["tokens"]["rework"], cost))
    if rep["proposals"]:
        out.append("Proposals (the owner decides; at most one class changes per week):")
        for i, p in enumerate(rep["proposals"]):
            out.append("  %s%s %s: %s -> %s (%s)" % ("this week: " if i == 0 else "", p["class"], p["move"],
                                                   p["from"], p["to"], "; ".join(p["why"])))
    else:
        out.append("No proposals.")
    for b in rep["blocked"]:
        out.append("  no move for %s: %s" % (b["class"], b["why"]))
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Weekly routing review (report only)")
    ap.add_argument("--log-file")
    ap.add_argument("--rules")
    ap.add_argument("--policy")
    ap.add_argument("--capacity")
    ap.add_argument("--days", type=int, default=7, help="window in days; 0 means the whole log")
    ap.add_argument("--now", help="end of the window, YYYY-MM-DD or YYYY-MM-DDTHH:MM:SS (UTC)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    sd = gr.state_dir()
    try:
        if a.days < 0:
            raise ValueError("--days must be 0 (all) or more")
        rules = gr._load(a.rules or gr.DEFAULT_RULES, True)
        gr.validate_rules(rules)
        pol = gr._load(a.policy or sd / "route-policy.json", bool(a.policy))
        if pol is not None:
            rules = gr.merge_overlay(rules, pol)
        cap = gr._load(a.capacity or sd / "route-capacity.json", bool(a.capacity))
        if cap is not None:
            gr.validate_capacity(cap, rules.get("ladder"))
        log = Path(a.log_file) if a.log_file else sd / "route-events.jsonl"
        if a.log_file and not log.is_file():
            raise OSError("log file not found: %s" % log)
        events, bad = load_events(log) if log.is_file() else ([], 0)
        rep = review(events, rules, cap, now=a.now, days=a.days)
    except (OSError, ValueError, gr.RulesError) as e:
        print("gt_route_review: problem: %s" % e, file=sys.stderr)
        return 2
    rep["bad_lines"] = bad
    print(json.dumps(rep, sort_keys=True) if a.json else _text(rep))
    return 0


if __name__ == "__main__":
    sys.exit(main())
