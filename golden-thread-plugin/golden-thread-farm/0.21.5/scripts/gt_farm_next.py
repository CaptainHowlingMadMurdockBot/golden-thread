#!/usr/bin/env python3
"""gt_farm_next.py -- DART (Dynamic AI Routing Tool), "who's next": which engine should take this request.

    gt_farm_next.py pick   --class K --data private|public [--exclude NAME]... [--leads] [--no-claude] [--dry-run]
                           [--strength small|mid|top]
                           [--max-tokens N]   (a local engine the send would refuse, N kept free, is out)
                           [--spread N]       (N engines of N different makers)
    gt_farm_next.py done   ID                      release a reservation
    gt_farm_next.py status --class K --data ...    every engine's weight, or why it is out
    gt_farm_next.py report [--class K] [--data L] [--bar B] [--runs N] [--json]
                                                   per class, today's ladder beside the sampled pick over the
                                                   grades: who would take the work, and how often nobody. L is
                                                   private, public or a level L0 to L6 (default L1)

Filters first (calibration, data privacy, up, budget): neither a weight nor the ladder overrides them. Then THE
LADDER of the class (ladder(), computed at each pick, nothing stored): quality q = (calibration agreement x its
probes + jobs passed) / (probes + jobs run), over the engine's last JOB_WINDOW jobs of the class on its current
model, read from the usage ledger (the farm lines with `ok`; a failed audit makes that job a fail; a failed line
with no reply says nothing about quality). Job results can put an engine out, never let one in. Under the class's
`bar` (farm-ladder.tsv) it is out. The rest are ordered by cost group (free: local; flat: ChatGPT plan, Gemini;
metered: priced; unpriced: no price row, never refused; Claude last), then by quality q, then by cost per accepted
job, (price + Claude's check when every result must be checked) / q. COMPARABLE engines (comparable()) are, in the flat
group every engine over its bar, in any other group the first group's engines with q within `quality_share` (0.05) of
its best. Free and flat ones share the work by weighted round robin on headroom (percentage left against time left in
the window), so the plans are levelled. Among pay-per-use ones (metered, unpriced) the work goes to the least cost per
accepted job (takers(); a cost not known counts as dearest), equal cost sharing by weight, and the fallbacks (`then`)
are the other comparable ones cheapest first, then the rest of the ladder. A pick's `comparable` names every
comparable engine, whatever its price: the same for the same state, whoever's turn it is; empty when a sampled row is
first (its draw is new each pick). --exclude NAME also excludes every other row serving NAME's model. Output is JSON.
Nothing is sent.

The dart.pick_mode setting can choose balanced (the ladder above), cheapest, best, spread (share by weight across
all eligible farm engines), or fastest (ledger seconds per passed job). An optional default and CLASS=MODE overrides
are comma-separated. No mode lifts a filter.

HEADROOM OF A HOSTED ROW. A recent rate limit rests it (the provider's own word, and the backstop for any count).
Else an owner-set monthly dollar budget against the ledger's estimate, and/or a count of gt's own sends against a total
the owner sets per provider (`totals`: the usage ledger's farm lines, one send each, a failed one too; not a reused
result, an item accepted by hand (gt_farm_item) or a line dated in the future; the period is the UTC month, week from
Monday, or day); with both, the tighter one binds. With neither, the weight
is neutral. Every answer and status line says `source`: provider, counted (by gt) or none.

SAMPLED PICK (2026-11-29). A class opts in only when its farm-ladder.tsv row has `pick: sampled`, an explicit `bar`
and the `tests-pass` check; every other class keeps the ladder above, unchanged. Only HOSTED rows are sampled: the
local send route records no grade, so a local row of an opted class stays on the ladder above (ledger record, shared
turn); grades it does have (the job worker's) can only put it out.
A sampled row's record is DART's grades only (gt_farm_grades: tested build attempts, written by whatever ran the tests;
calibration never counts there and stays the only way in): its counted grades (passes and engine faults, one per job,
run and engine) of the class
on its current model SINCE ITS LATEST CALIBRATION PASS for the class, the last SAMPLED_WINDOW of them, plus a cautious
start of START_FAILS fails; each pick draws q from Beta(1 + passes, 1 + START_FAILS + fails).
DOWN OR OUT (G4). A row with fewer than JUDGE_AFTER grades, or with a record on or over the bar, is only ever DOWN: out
of the picks its draw misses, and back by a later draw. A row that was under the bar with JUDGE_AFTER or more grades is
OUT, a local row of the class too: no draw, the open one included, and later grades do not undo it. Only passing
calibration for the class again, which restarts its window, brings it back.
A row with fewer than JUDGE_AFTER grades counts them all, but where that would give it less chance of clearing the
bar than a row with no grades, it is drawn as a row with none. In one pick in 1 / RETRY_SHARE a row also gets an
open draw (uniform), so a row that is down is tried now and then. A draw under the bar takes the row out of that pick;
the rest are ordered as above with q = the draw (cost = price per attempt / draw), and THE FIRST IN THAT ORDER TAKES
THE JOB: no round robin among sampled rows. So headroom, a shared
allowance and a partial `caps` figure do not scale a sampled row's share (they only break an exact tie); weight 0 still
takes it out. Each pick logs every draw and the caller's `exclude`. No draw clears: no farm engine (exit 5, every row's
draw named). `report` shows the owner, per class, today's ladder beside the sampled pick before a class is opted in.

--strength asks for exactly that level: a row of another level or with none is out, with that reason, after the
exceptions and the qualification and before up and budget; never a fallback. The session's own Claude endpoint has no row, so it is out too.
An unknown level is refused.

--spread N takes up to N engines of N different makers (maker_of; Claude's is anthropic), each the first of its maker
in DART's order, after the same filters: {"engines": [...], "asked": N, "missing": how many are not there,
"passed_over": {name: why}, "comparable": [...]}. Each engine has its own reservation (`done ID` per engine); none at
all is exit 5. Spreads take turns on their own, apart from single picks.

ONE ENGINE (one non-main row in the table): the reasons show no strength. A row or Claude of another strength is
still out, as "does not match this request" (not worded as a data block); the refusal pick prints names the data level
all the same. The pick log records the data level, and the strength asked, as ever.

RETRY CLIMB. next_strength(level, design_verdict), pure, for a runner that has counted its tries and run the design
check: "builder" climbs small, mid, top, then STOP (stop and report); "design" (the fault is the design, brief or tests)
keeps the level; no verdict, no climb.

Config (optional): ~/.claude/golden-thread/farm/next.json
    {"caps": {"NAME": 0..100}, "reserve": {"claude": 35}, "slots": {"NAME": 2}, "window_hours": {...},
     "quality_share": 0.05, "totals": {"PROVIDER": {"sends": 1500, "period": "month"|"week"|"day"}}}
"main" (default "claude") names the main model: an engine name or provider. It is called directly, never picked
here; Claude is a farm endpoint only when something else is main, and then, being hosted, takes public data only.
cap scales an engine's weight (0 holds it back). reserve is the percentage of an allowance never handed out.
"""
import argparse
import calendar
import datetime
import json
import math
import os
import random
import re
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

HERE = Path(__file__).resolve().parent
# `data` a hosted row stays in for: public, or a level label (L0-L2) the farm broker passes on its class route after
# its level release held the packet to the class row's cap (gt_farm_broker.class_cap). Claude stays public-only. L3
# (the owner's own code) is not here: only a hosted AGENT run takes it (`agent_run`), never a packet route.
HOSTED_DATA = ("public", "L0", "L1", "L2")
NEUTRAL = 50.0          # no headroom data: neither favoured nor starved
NO_READING = "no usage reading"
PERIODS = ("month", "week", "day")      # what a `totals` entry counts over, in UTC
TIME_FLOOR = 0.02       # the last 2% of a window counts as 2%, so the ratio stays finite
COOLDOWN_429 = 600      # seconds an engine is left alone after a rate limit
CHECK_FRESH = 3600      # an older up/down check is not trusted
TTL = 900               # a reservation nobody released lapses after this
CLAUDE = "claude"
BANDS = ("free", "flat", "metered", "unpriced", "claude")
STRENGTHS = ("small", "mid", "top")
STOP = "stop"                                           # next_strength: no level left; never a strength to ask for
VERDICTS_OF_DESIGN_CHECK = ("design", "builder")
# organisations that only repackage others' weights (never the maker), and the "models/..." path prefix
NOT_MAKERS = ("ggml-org", "unsloth", "bartowski", "mlx-community", "lmstudio-community", "thebloke", "quantfactory",
              "mradermacher", "models")
MAKER_ALIASES = {"z-ai": "zai", "zai-org": "zai", "meta-llama": "meta", "minimaxai": "minimax",
                 "deepseek-ai": "deepseek", "moonshotai": "moonshot", "mistralai": "mistral", "ibm-granite": "ibm",
                 "x-ai": "xai", "xai-org": "xai", "coherelabs": "cohere", "cohereforai": "cohere", "ai21labs": "ai21",
                 "liquidai": "liquid"}
JOB_WINDOW = 30         # jobs of a class that count towards an engine's quality
THIN_JOBS = 10          # fewer than this and the line says the ranking rests on calibration
QUALITY_SHARE = 0.05    # within this of the group's best quality, engines are comparable (next.json quality_share)
PAY_PER_USE = ("metered", "unpriced")    # of comparable ones the cheaper gets the work (takers)
MODE_WHY = {
    "balanced": "Balanced uses the ladder and its usual sharing.",
    "cheapest": "Cheapest picks the lowest cost per passed job.",
    "best": "Best picks the highest quality.",
    "spread": "Spread shares turns by weight across eligible farm engines.",
    "fastest": "Fastest picks the fewest ledger seconds per passed job.",
}
SAMPLED_WINDOW = 60     # sampled pick: the grades of a class that count towards a row's draw
START_FAILS = 2         # ... the cautious start every record begins with
JUDGE_AFTER = 10        # ... under this many grades a row is never drawn below a newcomer, nor put out
PASSING = ("can-take", "review-only", "leads-only")    # a calibration verdict that passed the class
LEVEL_WORDS = ("L0", "L1", "L2", "L3", "L4", "L5", "L6")      # gt_farm_levels.LEVELS: what `report --data` also takes
RETRY_SHARE = 0.05      # ... the share of picks in which a row also gets an open draw (the way back for a row that is down)
CHECK_TOKENS, CHECK_RATE = 2200, 15.0    # a check by Claude when the ledger has no figure yet


def now_s():
    return time.time()


def _class_kind(cls):
    here = Path(__file__).resolve().parent
    if str(here) not in sys.path:
        sys.path.insert(0, str(here))
    import gt_farm_corpus_lib  # noqa: PLC0415 -- beside this module
    return gt_farm_corpus_lib.class_kind(cls)


def _adapter_kind(row):
    here = Path(__file__).resolve().parent
    if str(here) not in sys.path:
        sys.path.insert(0, str(here))
    import gt_farm_adapters  # noqa: PLC0415 -- beside this module
    return gt_farm_adapters.produces(row.get("api"))


def read_json(path, default):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def farm_dir():
    return Path(os.path.expanduser("~")) / ".claude" / "golden-thread" / "farm"


def read_config(base):
    """next.json as a dict. Missing, unreadable, or holding anything else reads as {}: one bad file must not fail
    every send."""
    config = read_json(Path(base) / "next.json", {})
    if isinstance(config, dict):
        return config
    sys.stderr.write("gt-farm: next.json does not hold an object; its caps and settings are ignored\n")
    return {}


# ---- headroom -----------------------------------------------------------------------------------

def pace_weight(left_pct, time_left, reserve=0.0):
    """0..100. left_pct: percentage of the allowance still unused. time_left: fraction of the window still ahead.
    On pace is 50; more allowance than time left raises it (it would expire unused), less lowers it."""
    reserve = max(0.0, min(99.0, float(reserve)))
    usable = max(0.0, float(left_pct) - reserve) / (100.0 - reserve) * 100.0
    if usable <= 0:
        return 0.0
    t = max(TIME_FLOOR, min(1.0, float(time_left)))
    return round(min(100.0, 50.0 * (usable / 100.0) / t), 1)


def month_time_left(now):
    d = datetime.datetime.fromtimestamp(now, datetime.timezone.utc)
    days = calendar.monthrange(d.year, d.month)[1]
    done = (d.day - 1) + (d.hour * 3600 + d.minute * 60 + d.second) / 86400.0
    return max(0.0, 1.0 - done / days)


def claude_headroom(usage, reserve, now):
    """-> (weight, why). The weekly and 5-hour windows both bind: the tighter one wins."""
    found = []
    for used_k, reset_k, span, label in (("seven_day", "seven_day_resets", 7 * 86400, "weekly"),
                                         ("five_hour", "five_hour_resets", 5 * 3600, "5-hour")):
        used, reset = (usage or {}).get(used_k), (usage or {}).get(reset_k)
        if used is None or not reset or reset <= now:
            continue
        left, t = 100.0 - float(used), (reset - now) / span
        found.append((pace_weight(left, t, reserve if label == "weekly" else 0),
                      "%s: %.0f%% left, %.0f%% of the window left" % (label, left, 100 * min(1.0, t))))
    if not found:
        return NEUTRAL, NO_READING
    return min(found)


# ---- counted sends ------------------------------------------------------------------------------

def period_window(period, now):
    """-> (the start of the UTC period `now` is in, as the ledger stamps a line; the fraction of it still ahead)."""
    day = datetime.datetime.fromtimestamp(now, datetime.timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "month":
        start, days = day.replace(day=1), calendar.monthrange(day.year, day.month)[1]
    elif period == "week":
        start, days = day - datetime.timedelta(days=day.weekday()), 7
    else:
        start, days = day, 1
    left = 1.0 - (now - start.timestamp()) / (days * 86400.0)
    return start.strftime("%Y-%m-%dT%H:%M:%SZ"), max(0.0, min(1.0, left))


def totals_of(config):
    """-> ({provider: (sends, period)}, {provider: why its entry is ignored}) from next.json's `totals`."""
    raw, good, bad = config.get("totals"), {}, {}
    for name, entry in (raw.items() if isinstance(raw, dict) else ()):
        entry = entry if isinstance(entry, dict) else {}
        sends, period = _num(entry.get("sends")), entry.get("period")
        if sends is not None and sends > 0 and period in PERIODS:
            good[name.strip().lower()] = (sends, period)
        else:
            bad[name.strip().lower()] = "needs sends above 0 and a period of %s" % ", ".join(PERIODS)
    return good, bad


def counted_sends(path, rows, totals, now):
    """-> {provider of `totals`: gt's sends in its current period}, from the usage ledger's farm lines: one per key (an
    audit re-writes its line), none for a reused result, a local engine, an item accepted by hand (`purpose: item`,
    gt_farm_item: nothing was sent from here) or a line dated after `now`. A line is its row's provider (provider_of);
    a line of a row not given here is the provider the line itself names."""
    of = {r.get("name"): provider_of(r) for r in rows if r.get("name")}
    starts = {p: period_window(period, now)[0] for p, (_sends, period) in totals.items()}
    got, count = {}, dict.fromkeys(totals, 0)
    latest = datetime.datetime.fromtimestamp(now, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for i, line in enumerate(fh):
                if '"farm"' not in line:
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if isinstance(ev, dict) and ev.get("mechanism") == "farm" and isinstance(ev.get("service"), str):
                    got[str(ev.get("key") or i)] = ev
    except OSError:
        return count
    for ev in got.values():
        provider = of.get(ev["service"]) or str(ev.get("provider") or "").lower()
        if not ev.get("reused") and not ev.get("local") and ev.get("purpose") != "item" and provider in starts \
                and starts[provider] <= str(ev.get("ts") or "") <= latest:
            count[provider] += 1
    return count


def strength_of(row):
    val = row.get("strength")
    if not isinstance(val, str):
        return ""
    s = val.strip().lower()
    return s if s in STRENGTHS else ""


def strength_out(row, asked):
    """-> why this row cannot take a request for strength `asked`, else "" (exact level, never a fallback)."""
    have = strength_of(row)
    if asked is None or have == asked:
        return ""
    cell = str(row.get("strength") or "").strip()
    if have:
        return "strength %s, request asks %s" % (have, asked)
    if cell not in ("", "-"):
        return "strength %r is not one of %s; request asks %s" % (cell, ", ".join(STRENGTHS), asked)
    return "no strength set, request asks %s" % asked


def next_strength(level, design_verdict):
    """-> the strength a retry asks for after the failures at `level` (one of STRENGTHS), or STOP. `design_verdict`:
    the design check's answer, "builder" or "design"; None or "" when it has not answered. Only "builder" climbs.
    Anything else is a ValueError. Counting the tries is the caller's."""
    if level not in STRENGTHS:
        raise ValueError("unknown strength %r: one of %s" % (level, ", ".join(STRENGTHS)))
    if design_verdict not in (None, "") + VERDICTS_OF_DESIGN_CHECK:
        raise ValueError("unknown design verdict %r: one of %s" % (design_verdict, ", ".join(VERDICTS_OF_DESIGN_CHECK)))
    if design_verdict != "builder":
        return level
    up = STRENGTHS.index(level) + 1
    return STRENGTHS[up] if up < len(STRENGTHS) else STOP


def is_main(row, main_is):
    """True when this row is the main model: `main_is` (lower case) names the engine or, for a hosted one, its
    provider."""
    local = str(row.get("local") or "").strip().lower() == "yes"
    return main_is in (str(row.get("name")).lower(), "" if local else provider_of(row))


def main_of(config):
    return str(config.get("main") or CLAUDE).strip().lower()


def one_engine(rows, config):
    """True when the table holds exactly one row that is not the main model: the user is then shown no strength."""
    main_is = main_of(config)
    return len({r["name"] for r in rows if r.get("name") and not is_main(r, main_is)}) == 1


def _maker_name(value):
    """-> the maker a cell or a repo's organisation names, one spelling per maker; "" for none or a packager."""
    m = value.strip().lower() if isinstance(value, str) else ""
    return "" if m == "-" or m in NOT_MAKERS else MAKER_ALIASES.get(m, m)


def maker_of(row):
    """-> who made the row's model, else "" (unknown, never guessed from a model's name): its `maker` column, then
    `origin`, then the organisation of an "organisation/name" `model` or `hf_repo` (a longer path, or a host first,
    names none), then a first-party API host."""
    for key in ("maker", "origin"):
        m = _maker_name(row.get(key))
        if m:
            return m
    for key in ("model", "hf_repo"):
        v = row.get(key)
        parts = v.split("/") if isinstance(v, str) else []
        if len(parts) == 2 and parts[1].strip() and "." not in parts[0]:
            m = _maker_name(parts[0])
            if m:
                return m
    url = str(row.get("base_url") or "").lower()
    if "api.openai.com" in url:
        return "openai"
    if "googleapis.com" in url:
        return "google"
    return ""


def spread(rows, n):
    """-> {"rows": up to n rows of different makers, in the order given (the caller's ranking), "missing": how many
    of the n are not there, "out": {name: why a row was passed over for its maker}}."""
    n = max(0, n)
    got, seen, out = [], {}, {}
    for r in rows if n else ():
        name, m = r.get("name"), maker_of(r)
        if not m:
            out[name] = "maker unknown: set the row's maker or origin column"
        elif m in seen:
            out[name] = "same maker (%s) as %s" % (m, seen[m])
        elif len(got) < n:
            seen[m] = name
            got.append(r)
    return {"rows": got, "missing": n - len(got), "out": out}


def provider_of(row):
    url = str(row.get("base_url") or "").lower()
    if "openrouter.ai" in url:
        return "openrouter"
    if "api.openai.com" in url:
        return "openai"
    if "googleapis.com" in url:
        return "google"
    return str(row.get("provider") or "other").lower()


def hosted_headroom(name, provider, glance, reserve, now, total=None):
    """-> (weight, why, source). `total`: (the owner's sends, period, sends counted) for the provider, else None.
    source: "provider" (a rate limit), "counted" (gt's own figure against the owner's budget or total) or "none"."""
    for src in ((glance.get("engines") or {}).get(name), (glance.get("providers") or {}).get(provider)):
        at = (src or {}).get("last_429")
        if at:
            try:
                ts = datetime.datetime.fromisoformat(str(at).replace("Z", "+00:00")).timestamp()
            except ValueError:
                continue
            if now - ts < COOLDOWN_429:
                return 0.0, "rate limited %d s ago" % (now - ts), "provider"
    found = []
    for src, label in (((glance.get("engines") or {}).get(name), name),
                       ((glance.get("providers") or {}).get(provider), provider)):
        budget = (src or {}).get("budget_usd")
        if budget:
            spent = float(src.get("month_usd") or 0)
            left, t = max(0.0, 100.0 * (1 - spent / float(budget))), month_time_left(now)
            found.append((pace_weight(left, t, reserve), "%s budget: $%.2f of $%.2f left, %.0f%% of the month left"
                          % (label, budget - spent, budget, 100 * t)))
            break
    if total:
        allowed, period, used = total
        t = period_window(period, now)[1]
        found.append((pace_weight(max(0.0, 100.0 * (1 - used / allowed)), t, reserve),
                      "%s: %d of %d sends this %s counted by gt, %.0f%% of the %s left"
                      % (provider, used, allowed, period, 100 * t, period)))
    if not found:
        return NEUTRAL, "no budget or allowance figure", "none"
    return min(found) + ("counted",)                        # the tighter figure binds


# ---- filters ------------------------------------------------------------------------------------

def endpoint_ids(rows):
    """-> {row name: calibration endpoint id}: engines on one model share one record, listed under its `endpoints`."""
    try:
        import gt_farm_calibration as C
        import gt_farm_send as S
        return {r["name"]: C.endpoint_id(S.engine_from_row(r)) for r in rows if r.get("name") and r.get("base_url")}
    except (Exception, SystemExit):                      # noqa: BLE001 -- then a record counts only under its own name
        return {}


def _utc_stamp(local_time):
    """A record's local "YYYY-MM-DD[THH:MM:SS]" as the UTC time text a grade carries; "" when unreadable."""
    for text, form in ((str(local_time)[:19], "%Y-%m-%dT%H:%M:%S"), (str(local_time), "%Y-%m-%d")):
        try:
            when = datetime.datetime.strptime(text, form)
            return when.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except (ValueError, OverflowError, OSError):
            continue
    return ""


def measured_at(record, cls, kind, paid_blocks):
    """-> when `record`'s entry `kind` for `cls` was measured, UTC. The entry's own `measured_at`; an entry from before
    that stamp: for a paid kind the date of its own test block (never the record's, which a later standard calibration
    that only carries the kind moves), else the record's time. "" when nothing says."""
    own = str(kind.get("measured_at") or "")
    if re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", own):
        return own
    block = paid_blocks.get(cls)
    if block:
        return _utc_stamp((record.get(block) or {}).get("date") or kind.get("date") or "")
    return _utc_stamp(kind.get("date") or record.get("at") or record.get("date") or "")


def records_by_engine(calibration, ids=None):
    """-> {engine name: (model, {class: that class's calibration entry})} from the newest records; an older record of
    the SAME model fills the gaps. A record counts for the engine it names and, given `ids`, for every engine whose
    endpoint it lists. An entry's `passed_at` is the latest time the class was passed on that model (measured_at), ""
    or absent when it never was: where DART's grade window starts (G4)."""
    by = {}
    for rec in ((calibration or {}).get("models") or {}).values():
        if not isinstance(rec, dict):
            continue
        names = {rec["engine"]} if rec.get("engine") else set()
        names |= {n for n, i in (ids or {}).items() if i and i in (rec.get("endpoints") or [])}
        for n in names:
            by.setdefault(n, []).append(rec)
    out = {}
    for name, recs in by.items():
        recs.sort(key=lambda r: str(r.get("at") or r.get("date") or ""), reverse=True)
        model = recs[0].get("model_id") or recs[0].get("model")
        got, passed = {}, {}
        try:
            from gt_farm_calibration import PAID_KIND_BLOCKS as paid
        except Exception:                                # noqa: BLE001 -- no module: dated by the record
            paid = {}
        for r in recs:
            if (r.get("model_id") or r.get("model")) != model:
                continue
            for k, v in (r.get("kinds") or {}).items():
                v = dict(v) if isinstance(v, dict) else {"verdict": v}
                v.setdefault("n", v.get("tasks_run") or r.get("probes_per_class"))
                v.pop("passed_at", None)
                got.setdefault(k, v)
                if v.get("verdict") in PASSING:
                    passed[k] = max(passed.get(k, ""), measured_at(r, k, v, paid))
        for k, when in passed.items():
            got[k]["passed_at"] = when
        try:
            from gt_farm_calibration import KIND_STANDS_IN_FOR as stands
        except Exception:                                # noqa: BLE001 -- no stand-in: only what was measured
            stands = {}
        for cls, other in stands.items():                # the calibration's own rule (kind_of)
            if other in got:
                got.setdefault(cls, got[other])
        out[name] = (model, got)
    return out


def verdicts_by_engine(calibration, ids=None):
    """-> {engine name: {class: verdict}} (records_by_engine)."""
    return {n: {k: v.get("verdict") for k, v in kinds.items()}
            for n, (_model, kinds) in records_by_engine(calibration, ids).items()}


# ---- the ladder: quality and price ---------------------------------------------------------------

def _num(v):
    """-> the figure as a float, else None: not a number, NaN, infinite or absurdly large reads as no figure."""
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and -1e12 < v < 1e12 else None


def ledger_jobs(path, cls):
    """-> the usage ledger's farm job lines of this class (those with `ok`), oldest first, one per key (the newest
    line of a key wins: an audit re-writes its line)."""
    got = {}
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for i, line in enumerate(fh):
                if '"farm"' not in line:
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if isinstance(ev, dict) and ev.get("mechanism") == "farm" and "ok" in ev and ev.get("task_class") == cls:
                    got[ev.get("key") or i] = ev
    except OSError:
        return []
    return sorted(got.values(), key=lambda e: str(e.get("ts") or ""))


def class_policy(cls, vault=None):
    """-> (bar, pick, why) of the class from farm-ladder.tsv (`vault`, else the configured one); a table that cannot
    be read: the default bar and the ladder, never no bar. pick is "sampled" only for the class's OWN row (not the
    table's default) with `pick: sampled`, a bar written in the row and the `tests-pass` check; `why` says what
    keeps a row that asks for it on the ladder."""
    import gt_farm_ladder as L
    try:
        if vault is None:
            import gt_farm_send as S
            vault = S.vault_path(None)
        row, used_default = L.class_row(L.load_table(None, vault)[0], cls)
    except Exception:                                    # noqa: BLE001 -- the bar only ever takes rows out
        return L.DEFAULT_BAR, "ladder", ""
    if row.get("pick") != "sampled" or used_default:
        return row["bar"], "ladder", ""
    if not row.get("bar_set"):
        return row["bar"], "ladder", "pick: sampled needs a bar written in the row; the ladder is used"
    if row.get("check") != "tests-pass":
        return row["bar"], "ladder", "pick: sampled is for a tests-pass class only; the ladder is used"
    return row["bar"], "sampled", ""


def class_bar(cls, vault=None):
    """-> the class's quality bar (class_policy)."""
    return class_policy(cls, vault)[0]


def band_of(row, price):
    if str(row.get("local") or "").strip().lower() in ("yes", "true"):
        return "free"
    api = str(row.get("api") or "").strip().lower()
    if api in ("gemini-image", "gemini-audio", "gemini-video"):
        return "metered"
    if api == "chatgpt-plan" or api.startswith("gemini") or provider_of(row) == "google":
        return "flat"                                    # owner: paid by the month, whatever the price table says
    return "metered" if price else "unpriced"


def price_of(row):
    try:
        import gt_farm_send as S
        return S.price_row(str(row.get("provider") or "") or provider_of(row), row.get("model"))
    except Exception:                                    # noqa: BLE001 -- no price table: unpriced
        return None


def _clears(a, b, bar):
    """-> the chance a draw from Beta(a, b), whole a and b, is at or above `bar`."""
    n = a + b - 1
    return sum(math.comb(n, k) * bar ** k * (1 - bar) ** (n - k) for k in range(a))


def draw(passes, fails, rng, bar):
    """SAMPLED PICK: one draw of a row's pass rate from its record (passes, fails), the cautious start included."""
    if passes + fails < JUDGE_AFTER and (_clears(1 + passes, 1 + START_FAILS + fails, bar)
                                         < _clears(1, 1 + START_FAILS, bar)):
        passes = fails = 0                               # not judged yet: never a worse chance than a newcomer's
    q = rng.betavariate(1 + passes, 1 + START_FAILS + fails)
    if rng.random() < RETRY_SHARE:                       # the way back for a row that is down
        q = max(q, rng.random())                         # (a row that is out is never drawn: put_out)
    return q


def put_out(grades, bar):
    """G4: -> (passed, of) at the first point where these grades (oldest first), JUDGE_AFTER or more of the last
    SAMPLED_WINDOW, were under the bar, else None. Found once, it stays: later grades do not bring a row back."""
    for end in range(JUDGE_AFTER, len(grades) + 1):
        window = grades[max(0, end - SAMPLED_WINDOW):end]
        passed = sum(1 for e in window if e.get("ok") is True)
        if passed / len(window) < bar:
            return passed, len(window)
    return None


def ladder(rows, cls, bar, records, jobs, verdicts, price_fn=None, rng=None, ledger=None, gone_of=None):
    """-> {name: {band, q, passed, jobs, evidence, cost, secs, below, model}} for the rows. `secs`: ledger seconds per
    passed job, or None without timing evidence. `below`: why the bar takes the
    row out, else "". `cost` None: not known (sorts after every known cost of its band). With `rng` it is the SAMPLED
    PICK: `jobs` are the class's grades (gt_farm_grades.for_class) and `ledger` the usage ledger's job lines. A hosted
    row then reads only the grades (q is this pick's draw, calibration's agreement is not mixed in); a local row is
    judged from `ledger` exactly as without `rng`. `gone_of` ({}): kept between calls over the SAME rows, grades and
    bar, so who is put out is worked out once per row (report). Either is PUT OUT by its grades (put_out) since its latest
    calibration pass for the class: no draw at all, and q None for a hosted one."""
    used = jobs if rng is None else (ledger or [])           # the usage ledger's lines
    checks = [e["claude_overhead"] * e["rate_per_mtok"] / 1e6 for e in used
              if _num(e.get("claude_overhead")) and _num(e.get("rate_per_mtok"))]
    check_usd = sum(checks) / len(checks) if checks else CHECK_TOKENS * CHECK_RATE / 1e6
    out = {}
    for row in rows:
        name = row.get("name")
        local = str(row.get("local") or "").strip().lower() in ("yes", "true")
        model = str(row.get("model") or "")
        rec_model, kinds = records.get(name) or ("", {})
        if model and rec_model and rec_model != model and not local:
            kinds = {}                                   # a record of another model says nothing about this one
        k = kinds.get(cls) or {}
        current = model or rec_model or ""
        same = re.compile(re.escape(current) + r"(-\d[\d-]*)?")     # the model, or a dated snapshot of it
        agree, probes = _num(k.get("agreement")), int(_num(k.get("n")) or 2)
        verdict = (verdicts.get(name) or {}).get(cls)
        below = ""
        sampled = rng is not None and not local
        graded, gone = [], None
        if rng is not None:                              # G4: the grades since the latest calibration pass
            since = str(k.get("passed_at") or "")
            graded = [e for e in jobs if e.get("service") == name and str(e.get("ts") or "") >= since
                      and (not current or same.fullmatch(str(e.get("model"))))]
            if verdict != "leads-only":
                known = {} if gone_of is None else gone_of
                if name not in known:
                    known[name] = put_out(graded, bar)
                gone = known[name]
        out_why = gone and ("put out: %d of %d graded, under the bar %.2f; it returns only by passing calibration "
                            "for %s again" % (gone + (bar, cls)))
        if sampled:                                      # SAMPLED PICK: every graded attempt counts, as it stands
            mine = graded[-SAMPLED_WINDOW:]
            passed = sum(1 for e in mine if e.get("ok") is True)
            q = None if gone else draw(passed, len(mine) - passed, rng, bar)
            evidence = ("%d of %d graded" % (passed, len(mine)) if mine else "no grades yet") + (
                ", not judged yet" if len(mine) < JUDGE_AFTER else "")
            if gone:
                below = out_why
            elif q < bar and verdict != "leads-only":
                below = "sampled draw %.2f under the bar %.2f (%s)" % (q, bar, evidence)
        else:
            mine = [e for e in used if e.get("service") == name and (not current or same.fullmatch(str(e.get("model"))))
                    and (e.get("ok") or e.get("completion_tokens"))][-JOB_WINDOW:]
            passed = sum(1 for e in mine if e.get("ok") and e.get("audit") != "fail")
            if agree is None:
                q = passed / len(mine) if mine else None
            else:
                q = (agree * probes + passed) / (probes + len(mine))
            evidence = ("%d/%d jobs passed" % (passed, len(mine)) if len(mine) >= THIN_JOBS else
                        "calibration (%d probes) and %d jobs" % (probes, len(mine)) if mine else
                        "calibration only (%d probes)" % probes if agree is not None else "no evidence")
            if q is not None and q < bar and verdict != "leads-only":     # leads are all checked: no bar for them
                below = "below the bar %.2f: q %.2f, %s" % (bar, q, evidence)
            below = out_why or below
        price = None if local else (price_fn or price_of)(row)
        band = band_of(row, price)
        usd = 0.0 if band in ("free", "flat") else None
        if band == "metered":
            spent = [_num(e.get("usd_spent")) for e in mine if (sampled or e.get("completion_tokens"))
                     and _num(e.get("usd_spent")) is not None]
            tok = k.get("tokens") or {}
            if spent:
                usd = sum(spent) / len(spent)
            elif tok:
                usd = (float(tok.get("prompt") or 0) * float(price.get("in_per_mtok") or 0)
                       + float(tok.get("completion") or 0) * float(price.get("out_per_mtok") or 0)) / 1e6 / max(1, probes)
            else:
                usd = _num(k.get("mean_usd"))
        cost = None
        if usd is not None and q != 0:
            cost = round((usd + (check_usd if verdict not in (None, "can-take") else 0.0)) / (q or 1.0), 6)
        timed = []
        for e in reversed(used):
            if (e.get("service") != name or (current and not same.fullmatch(str(e.get("model"))))
                    or not (e.get("ok") or e.get("completion_tokens"))):
                continue
            wall = _num(e.get("wall_s"))
            if wall is not None and wall > 0 and math.isfinite(wall):
                timed.append((wall, bool(e.get("ok")) and e.get("audit") != "fail"))
                if len(timed) == JOB_WINDOW:
                    break
        timed_passes = sum(ok for _, ok in timed)
        secs = sum(wall for wall, _ in reversed(timed)) / timed_passes if timed_passes else None
        out[name] = {"band": band, "q": None if q is None else round(q, 3), "passed": passed, "jobs": len(mine),
                     "evidence": evidence, "cost": cost, "secs": secs, "below": below, "model": current}
        if sampled:
            out[name]["pick"] = "sampled"
    return out


def _shipped_for(row, records, base, vault):
    """-> gt_farm_shipped.lookup's answer for a row with no own record of its current model, else None. A hosted row
    asks by its model (quant unknown); a local row only by what the engine check found it serving
    (engines-check.json engines[name]["shipped"]). Any error: None."""
    try:
        name, model = row.get("name"), str(row.get("model") or "")
        local = str(row.get("local") or "").strip().lower() in ("yes", "true")
        own = records.get(name)
        if own and (local or not own[0] or own[0] == model):
            return None                                  # the engine's own record decides
        if local:
            got = ((read_json(Path(base) / "engines-check.json", {}).get("engines") or {}).get(name) or {}).get("shipped")
            if not isinstance(got, dict) or not got.get("model"):
                return None
            model, quant = str(got["model"]), got.get("quant")
        else:
            quant = None
        if not model:
            return None
        if vault is None:
            import gt_farm_send as S
            vault = S.vault_path(None)
        import gt_farm_shipped
        return gt_farm_shipped.lookup(model, quant, vault)
    except Exception:                                    # noqa: BLE001 -- no shipped data for this row
        return None


def ladder_inputs(rows, cls, base, vault=None, bar=None, verdicts=None, kind=None, pick=None):
    """-> {records, verdicts, jobs, ledger, bar, pick, why}: what ladder() reads, from this machine's files
    (ladder_for). `pick` None: the class's own (class_policy); "sampled": jobs are the grades of the class and ledger
    the usage ledger's farm lines (for the local rows); "ladder": jobs are those lines and ledger is None."""
    base = Path(base)
    cache = read_json(base / "engine-calibration.json", {})
    ids = endpoint_ids(rows)
    records = records_by_engine(cache, ids)
    own_verdicts = verdicts is None
    if verdicts is None:
        verdicts = verdicts_by_engine(cache, ids)
    for row in rows:
        found = _shipped_for(row, records, base, vault)
        if found:
            name = row.get("name")
            records[name] = (str(row.get("model") or ""), found["kinds"])
            if own_verdicts:
                verdicts[name] = {k: "review-only" if v.get("verdict") == "can-take" else v.get("verdict")
                                  for k, v in found["kinds"].items()}
    own_bar, own_pick, why = class_policy(cls, vault)
    pick = pick or own_pick
    jobs, ledger = ledger_jobs(base.parent / "usage" / "savings.jsonl", cls), None
    if pick == "sampled":
        import gt_farm_grades as G
        jobs, ledger = G.counted(G.for_class(G.read(), cls)), jobs     # E1: only the engine's own faults
    if kind and kind != cls:
        records = {n: (m, dict(k, **{cls: k[kind]}) if kind in k else k) for n, (m, k) in records.items()}
        verdicts = {n: dict(v, **{cls: v.get(kind)}) for n, v in verdicts.items()}
    return {"records": records, "verdicts": verdicts, "jobs": jobs, "ledger": ledger,
            "bar": own_bar if bar is None else bar, "pick": pick, "why": why}


def ladder_for(rows, cls, base, vault=None, bar=None, verdicts=None, kind=None, price_fn=None, rng=None, pick=None):
    """ladder() over this machine's files: the calibration cache in `base` and the usage ledger beside it (a class
    with `pick: sampled`: for its hosted rows the grades, and a draw from `rng`, else the system's randomness). `kind`: the
    calibration class that judges `cls`, when it has another name. -> (rungs, verdicts used). A row with no own record
    of its current model may use the calibration shipped with gt (gt_farm_shipped.lookup); its verdicts are used only
    when the caller passed none, and a shipped can-take counts as review-only (always checked)."""
    got = ladder_inputs(rows, cls, base, vault=vault, bar=bar, verdicts=verdicts, kind=kind, pick=pick)
    if got["pick"] == "sampled" and rng is None:
        rng = random.SystemRandom()
    return ladder(rows, cls, got["bar"], got["records"], got["jobs"], got["verdicts"], price_fn=price_fn,
                  rng=rng if got["pick"] == "sampled" else None, ledger=got["ledger"]), got["verdicts"]


def order_key(c):
    """The ladder's order: cost group, then quality (a sampled row's: this pick's draw), then cost per accepted job."""
    band = c.get("band") or ("free" if c.get("local") else "metered")
    cost = c.get("cost", 0.0)
    return (BANDS.index(band), -(c.get("q") or 0.0), float("inf") if cost is None else cost)


def quality_share(config):
    """-> next.json's `quality_share` (0 to 1), else QUALITY_SHARE."""
    v = _num(config.get("quality_share"))
    return v if v is not None and 0.0 <= v <= 1.0 else QUALITY_SHARE


def pause_out(row, now):
    """-> "unavailable until HH:MM" when the gateway's shared pause record for this hosted row's service is paused with
    a next_probe still ahead of `now`, else "". A local row, a missing or unreadable state, or any doubt: ""."""
    try:
        if str(row.get("local") or "").strip():
            return ""
        provider = str(row.get("provider") or "").strip().lower()
        if str(row.get("api") or "").strip().lower() == "chatgpt-plan" or provider == "chatgpt-plan":
            key = "chatgpt-plan"
        elif provider.startswith("google"):
            key = "google-ai-pro"
        else:
            key = str(row.get("name") or "")
        state = read_json(Path.home() / ".claude" / "golden-thread" / "gateway" / "state.json", {})
        rec = state.get("429:" + key) if isinstance(state, dict) else None
        if not isinstance(rec, dict) or rec.get("paused") is not True:
            return ""
        probe = _num(rec.get("next_probe"))
        if probe is None or probe <= now:
            return ""
        return "unavailable until %s" % datetime.datetime.fromtimestamp(probe).strftime("%H:%M")
    except Exception:                                    # noqa: BLE001 -- no reading: no change
        return ""


def bench_out(row, now):
    """-> "benched until HH:MM" while DART's bench (dart-bench.json: the engine failed twice in a row, written by
    dart_off) holds this row, else ""."""
    try:
        state = read_json(Path.home() / ".claude" / "golden-thread" / "farm" / "dart-bench.json", {})
        until = _num(state["engines"][str(row.get("name") or "")]["until"])
        if until is None or until <= now:
            return ""
        return "benched until %s" % datetime.datetime.fromtimestamp(until).strftime("%H:%M")
    except Exception:                                    # noqa: BLE001 -- no reading: no change
        return ""


def off_out(row):
    """-> "turned off by the owner" when the owner's file lists this row or its provider, else ""."""
    try:
        state = read_json(Path.home() / ".claude" / "golden-thread" / "farm" / "dart-off.json", {})
        if not isinstance(state, dict):
            return ""
        engines, providers = state.get("engines"), state.get("providers")
        if (not isinstance(engines, list) or not isinstance(providers, list)
                or not all(isinstance(name, str) for name in engines)
                or not all(name.__class__ is str for name in providers)):
            return ""
        name = str(row.get("name") or "")
        provider = str(row.get("provider") or "").lower()
        if name in engines or provider_of(row) in providers or provider in providers:
            return "turned off by the owner"
        return ""
    except Exception:                                    # noqa: BLE001 -- no reading: no change
        return ""


def candidates(rows, cls, data, verdicts, checks, glance, usage, config, reservations, now, leads=False,
               with_claude=True, exclude=(), refusal=None, rungs=None, strength=None, sends=None, agent_run=False):
    """-> [ {name, weight, out, why, check, via, source} ]. `out` is the reason an engine may not take this (else "").
    `refusal(row)`: the caller's own send refusal for a row that passed every filter here (its line, or None), so an
    engine the send would refuse is never picked. `rungs` (ladder()): each row's band, quality and cost; a row under
    the bar is out. The ladder only takes rows out and orders the rest. `strength`: see strength_out. `sends`
    (counted_sends): what the config's `totals` are measured against; None: no total is applied. `agent_run` (the
    broker's agent runs alone): a hosted row also stays in for L3."""
    caps, reserve, slots = config.get("caps") or {}, config.get("reserve") or {}, config.get("slots") or {}
    live = [r for r in reservations if now - r.get("at", 0) < TTL]
    fresh = now - float(checks.get("at") or 0) < CHECK_FRESH
    main_is = main_of(config)
    totals, bad_totals = totals_of(config)
    single = one_engine(rows, config)

    def of_strength(row):
        why = strength_out(row, strength)
        return "does not match this request" if why and single else why
    seen, result = set(), []
    rungs = rungs or {}
    tried = {str(r.get("model")): r.get("name") for r in rows if r.get("name") in exclude and r.get("model")}
    for row in rows:
        name = row.get("name")
        if not name or name in seen or str(row.get("transport") or "") != "chat-completions":
            continue
        seen.add(name)
        local = str(row.get("local") or "").strip().lower() == "yes"
        c = {"name": name, "weight": 0.0, "out": "", "why": "", "check": True, "local": local,
             "via": "send" if local else "broker", "source": "none"}
        c.update({k: v for k, v in (rungs.get(name) or {}).items() if k not in ("below", "model")})
        result.append(c)
        v = (verdicts.get(name) or {}).get(cls)
        if held := bench_out(row, now):                  # not a filter: pick() only puts such a row behind the others
            c["bench"] = held
        if is_main(row, main_is):
            c["out"] = "the main model: call it directly"
        elif name in exclude:
            c["out"] = "excluded by the caller"
        elif str(row.get("model") or "") in tried:
            c["out"] = "same model as %s, excluded by the caller" % tried[str(row.get("model"))]
        elif _adapter_kind(row) != _class_kind(cls):
            c["out"] = "produces %s, and this class needs %s" % (_adapter_kind(row), _class_kind(cls))
        elif not local and data not in HOSTED_DATA and not (agent_run and data == "L3"):
            c["out"] = "hosted engine, and the data is not public"
        elif v is None:
            c["out"] = "not calibrated for %s" % cls
        elif v == "not-suitable" or (v == "leads-only" and not leads):
            c["out"] = "%s for %s" % (v, cls)
        elif (rungs.get(name) or {}).get("below"):
            c["out"] = rungs[name]["below"]
        elif of_strength(row):
            c["out"] = of_strength(row)
        elif (off := off_out(row)):
            c["out"] = off
        elif not local and pause_out(row, now):
            c["out"] = pause_out(row, now)
        elif local:
            st = (checks.get("engines") or {}).get(name) or {}
            if not fresh:
                c["out"] = "no recent up check (run: gt_farm_send.py engines status --refresh)"
            elif st.get("state") != "available" or st.get("usable") is False:
                c["out"] = "down"
        if not c["out"] and refusal is not None:
            c["out"] = refusal(row) or ""
        if c["out"]:
            continue
        c["check"] = v != "can-take" or not (local and str(((checks.get("engines") or {}).get(name) or {})
                                                          .get("trust", {}).get("mode")) == "autonomous")
        if local:
            n = max(1, int(slots.get(name, 1)))
            busy = sum(1 for r in live if r.get("engine") == name)
            c["weight"], c["why"] = round(100.0 * max(0, n - busy) / n, 1), "%d of %d slots free" % (max(0, n - busy), n)
        else:
            provider = provider_of(row)
            total = totals[provider] + (sends.get(provider, 0),) if sends is not None and provider in totals else None
            c["weight"], c["why"], c["source"] = hosted_headroom(
                name, provider, glance, reserve.get(name, reserve.get(provider, 0)), now, total)
            if provider in bad_totals:
                c["why"] += "; total ignored: %s" % bad_totals[provider]
            own = ((glance.get("engines") or {}).get(name) or {}).get("budget_usd")
            c["pool"] = "" if own and total is None else provider
    if with_claude:
        c = {"name": CLAUDE, "weight": 0.0, "out": "", "why": "", "check": False, "local": False, "via": "claude",
             "band": "claude", "source": "none"}
        if main_is == CLAUDE:
            c["out"] = "the main model: call it directly"
        elif CLAUDE in exclude:
            c["out"] = "excluded by the caller"
        elif _class_kind(cls) != "text":
            c["out"] = "produces text, and this class needs %s" % _class_kind(cls)
        elif data != "public":
            c["out"] = "hosted, and the data is not public"
        elif of_strength({}):
            c["out"] = of_strength({})
        else:
            c["weight"], c["why"] = claude_headroom(usage, reserve.get(CLAUDE, 0), now)
            c["source"] = "none" if c["why"] == NO_READING else "provider"
        result.append(c)
    # engines drawing on ONE allowance share its weight: twelve models on one budget are one budget, not twelve
    sharing = {}
    for c in result:
        if not c["out"] and c.get("pool") and c["weight"] > 0:
            sharing[c["pool"]] = sharing.get(c["pool"], 0) + 1
    for c in result:
        n = sharing.get(c.get("pool") or "", 0)
        if not c["out"] and n > 1:
            c["weight"] = round(c["weight"] / n, 2)
            c["why"] += "; shared by %d %s engines" % (n, c["pool"])
    for c in result:
        if not c["out"]:
            cap = max(0.0, min(100.0, float(caps.get(c["name"], 100))))
            c["weight"] = round(c["weight"] * cap / 100.0, 2)
            if c["weight"] <= 0:
                c["out"] = "no headroom (%s)" % (c["why"] if cap else "cap 0")
    return result


def _pick_mode(cls, cands):
    """Read the mode once, validating the whole setting before applying a class override."""
    unreadable = "The dart.pick_mode setting cannot be read. " + MODE_WHY["balanced"]
    try:
        import gt_farm_send as S
        raw = S.setting("dart.pick_mode", "balanced")
    except Exception:
        return "balanced", unreadable
    if not isinstance(raw, str):
        return "balanced", unreadable
    default, overrides = None, {}
    for item in raw.split(","):
        first, eq, value = item.strip().partition("=")
        if eq:
            if not re.fullmatch(r"[A-Za-z0-9._-]+", first) or first in overrides or value not in MODE_WHY:
                return "balanced", unreadable
            overrides[first] = value
        else:
            if default is not None or first not in MODE_WHY:
                return "balanced", unreadable
            default = first
    mode = overrides.get(cls, default or "balanced")
    why = "The dart.pick_mode setting selects %s for class %s. " % (mode, cls) if cls in overrides else ""
    if mode == "fastest" and not any(not c["out"] and c.get("secs") is not None for c in cands):
        return "balanced", (why + "Fastest is left out because the ledger has no timing for eligible engines. "
                            + MODE_WHY["balanced"])
    return mode, why + MODE_WHY[mode]


def _mode_order_key(c, mode):
    ladder_key = order_key(c)
    if mode == "balanced":
        return ladder_key
    claude = (c.get("via") == "claude",)
    cost = c.get("cost")
    cost = float("inf") if cost is None else cost
    if mode == "cheapest":
        return claude + (cost,) + ladder_key
    if mode == "best":
        return claude + (-(c.get("q") or 0.0), cost) + ladder_key
    if mode == "fastest":
        secs = c.get("secs")
        return claude + (float("inf") if secs is None else secs,) + ladder_key
    return claude + ladder_key + (-c["weight"],)


def _eligible(cands, mode="balanced"):
    def key(c):
        ranked = _mode_order_key(c, mode)
        return ranked + (-c["weight"],) if mode == "balanced" else ranked
    return sorted((c for c in cands if not c["out"]), key=key)


def comparable(cands, share=QUALITY_SHARE, mode="balanced"):
    """-> the candidates a caller can name, in mode order. Empty when nobody is eligible or a sampled row is first.
    Balanced uses the first cost group: all flat engines, otherwise those within `share` of its best quality.
    Spread includes every eligible table row (the claude endpoint only if alone); other modes include only the first
    engine."""
    eligible = _eligible(cands, mode)
    if not eligible or eligible[0].get("pick") == "sampled":
        return []
    if mode == "spread":
        return [c for c in eligible if c.get("via") != "claude"] or eligible
    if mode != "balanced":
        return eligible[:1]
    group = order_key(eligible[0])[0]
    first = [c for c in eligible if order_key(c)[0] == group]
    if group == BANDS.index("flat"):
        return first
    best = max(c.get("q") or 0.0 for c in first)
    return [c for c in first if best - (c.get("q") or 0.0) <= share + 1e-9]    # 1e-9: 1.0 - 0.95 is over 0.05


def takers(ok):
    """-> (comparable() in the order they are taken, those who get the work now). Free and flat: the ladder order, all
    of them. Pay-per-use: cheapest cost per accepted job first (not known: last), and only those of the least cost."""
    if not ok or order_key(ok[0])[0] not in [BANDS.index(b) for b in PAY_PER_USE]:
        return ok, ok
    ranked = sorted(ok, key=lambda c: order_key(c)[2])       # stable: equal cost keeps the ladder order
    return ranked, [c for c in ranked if order_key(c)[2] == order_key(ranked[0])[2]]


def choose(cands, counters, share=QUALITY_SHARE, take=None, mode="balanced"):
    """-> (winner or None, fallbacks, new counters). Balanced rotates among the takers() unless a sampled row is
    first. Spread rotates among all eligible farm engines, with fallbacks in ladder order. The other modes take the
    first engine without rotating. `take` names a comparable winner; it uses a turn only if it is in the rotation."""
    eligible = _eligible(cands, mode)
    if not eligible:
        return None, [], counters
    if mode == "spread":
        ok = [c for c in eligible if c.get("via") != "claude"]
        if not ok:
            return eligible[0], eligible[1:], counters
        ranked = near = eligible
    elif mode != "balanced" or eligible[0].get("pick") == "sampled":
        return eligible[0], eligible[1:], counters
    else:
        near = comparable(eligible, share, mode)
        ranked, ok = takers(near)
    named = next((c for c in comparable(eligible, share, mode) if c["name"] == take), None) if take else None
    cur = {c["name"]: float(counters.get(c["name"], 0.0)) + c["weight"] for c in ok}
    win = named or max(ok, key=lambda c: (cur[c["name"]], c["weight"], c["local"]))
    if win in ok:
        cur[win["name"]] -= sum(c["weight"] for c in ok)
    else:
        cur = dict(counters)
    rest = [c for c in ranked + [c for c in eligible if c not in near] if c is not win]
    return win, rest, cur


# ---- state --------------------------------------------------------------------------------------

@contextmanager
def locked(path, wait=10.0):
    lock = str(path) + ".lock"
    os.makedirs(os.path.dirname(lock), exist_ok=True)
    end = time.time() + wait
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o600)
            break
        except FileExistsError:
            try:
                if time.time() - os.path.getmtime(lock) > 60:     # a holder that died
                    os.unlink(lock)
                    continue
            except OSError:
                continue
            if time.time() > end:
                raise SystemExit("gt_farm_next: the state file is locked: %s" % lock)
            time.sleep(0.05)
    try:
        yield
    finally:
        os.close(fd)
        try:
            os.unlink(lock)
        except OSError:
            pass


def write_json(path, value):
    tmp = "%s.%d.tmp" % (path, os.getpid())
    fd = os.open(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(value, fh)
    os.replace(tmp, path)


# ---- command line -------------------------------------------------------------------------------

def refresh_checks(args, base):
    """Run the farm's own up/down check when the cached one is too old to trust. A failure leaves the old one."""
    if now_s() - float(read_json(base / "engines-check.json", {}).get("at") or 0) < CHECK_FRESH:
        return
    try:
        subprocess.run([sys.executable, os.path.join(args.farm_scripts, "gt_farm_send.py"), "engines", "status",
                        "--refresh"], stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        pass

def send_refusal(args):
    """-> the `refusal` for pick: a LOCAL row is asked gt_farm_send.next_refusal (the send's own engine refusals,
    read-only, as `send --next` does), so this command never offers an engine the send would refuse. A hosted row is
    the broker's to judge (its own checks run on each row before any contact): None."""
    def refusal(row):
        if str(row.get("local") or "").strip().lower() != "yes":
            return None
        if args.farm_scripts not in sys.path:
            sys.path.insert(0, args.farm_scripts)
        try:
            import gt_farm_send as fs
        except Exception as exc:                         # noqa: BLE001 -- not judged: not picked
            return "the send's checks could not run (%s)" % type(exc).__name__
        return fs.next_refusal(row, argparse.Namespace(cls=args.cls, vault=args.vault, important=False,
                                                       max_tokens=args.max_tokens))
    return refusal


def table_rows(args):
    sys.path.insert(0, args.farm_scripts)
    import gt_farm_send as fs
    path = fs.services_path(args.services, fs.vault_path(args.vault))
    if not path or not os.path.isfile(path):
        raise SystemExit("gt_farm_next: no service table (farm_services in vault-config.json)")
    return fs.parse_services(path)


def spread_pick(cands, rows, n, counters, share, mode="balanced"):
    """-> ({"engines": the candidates taken, "asked", "missing", "passed_over": {name: why}}, new counters): spread()
    over choose()'s order. An engine of unknown maker is passed over before the turn is taken."""
    by = {}
    for r in rows:
        if str(r.get("transport") or "") == "chat-completions":
            by.setdefault(r.get("name"), r)

    def as_row(c):
        return {"name": c["name"], "maker": "anthropic"} if c["via"] == "claude" else by[c["name"]]
    unknown = [c for c in cands if not c["out"] and not maker_of(as_row(c))]
    win, rest, counters = choose([c for c in cands if c not in unknown], counters, share, mode=mode)
    ranked = [win] + rest if win else []
    got = spread([as_row(c) for c in ranked], n)
    taken = [r["name"] for r in got["rows"]]
    passed = dict(spread([as_row(c) for c in unknown], n)["out"], **got["out"])
    engines = [dict(c, maker=maker_of(as_row(c))) for c in ranked if c["name"] in taken]
    return {"engines": engines, "asked": n, "missing": got["missing"], "passed_over": passed}, counters


def answer_of(c, rid):
    """-> what a pick says about the engine it took."""
    got = {"engine": c["name"], "via": c["via"], "check": c["check"], "weight": c["weight"], "why": c["why"],
           "source": c["source"], "id": rid, "band": c.get("band"), "q": c.get("q"), "passed": c.get("passed"),
           "jobs": c.get("jobs"), "cost": c.get("cost")}
    if c.get("pick") == "sampled":
        got["pick"] = "sampled"
    return got


def sends_for(rows, config, base, now):
    """-> counted_sends for the config's totals; the ledger is read only when there is one."""
    totals = totals_of(config)[0]
    return counted_sends(Path(base).parent / "usage" / "savings.jsonl", rows, totals, now) if totals else {}


def pick(rows, cls, data, base, usage_path=None, exclude=(), leads=False, with_claude=True, dry_run=False,
         status=False, verdicts=None, refusal=None, vault=None, strength=None, spread_n=None, agent_run=False,
         take=None, bench=True):
    """-> (answer or None, candidates). Takes the next engine under the state lock and reserves it unless dry_run.
    `verdicts` ({name: {class: verdict}}): the caller's own calibration judgement, used instead of the cache's (the
    broker passes gt_farm_corpus_lib.class_calibration's, so DART and the broker cannot disagree about it). `refusal`:
    see candidates (gt_farm_send's `send --next` passes send_one's engine refusals). The answer's `comparable` is
    comparable()'s names, sorted, for a caller that asks whether an engine it named is among them. `strength`: ask for
    one of STRENGTHS exactly (candidates); any other value is a ValueError before anything is read. `spread_n`: that
    many engines of different makers (spread_pick); the answer is then {"engines", "asked", "missing", "passed_over"},
    with an empty list rather than None when there is none. `take` (not with spread_n): a request named this engine.
    When it is in the comparable set it is the answer's engine, reserved, counted and logged (`named`) in place of
    DART's winner; when it is not, nothing is reserved, counted or logged, and the answer is the dry run's.
    `bench`: an engine DART benched (bench_out) is passed over while another may take the request, and comes last in
    `then`; when none other may, benches are ignored. It never applies to `spread_n` or `take`."""
    if strength is not None and strength not in STRENGTHS:
        raise ValueError("unknown strength %r: one of %s" % (strength, ", ".join(STRENGTHS)))
    if spread_n is not None and (type(spread_n) is not int or spread_n < 1 or status):
        raise ValueError("spread is a pick of 1 or more engines, not %r%s"
                         % (spread_n, " for status" if status else ""))
    base = Path(base)
    exclude = sorted(set(exclude))
    excluded = {"exclude": exclude} if exclude else {}      # logged: a draw above the winner's then has its reason
    state_path, log_path = base / "next-state.json", base / "next-log.jsonl"
    usage = read_json(usage_path or base.parent / "usage" / "latest.json", {})
    rungs, verdicts = ladder_for(rows, cls, base, vault=vault, verdicts=verdicts)
    checks, glance = read_json(base / "engines-check.json", {}), read_json(base / "usage-glance.json", {})
    config = read_config(base)
    with locked(state_path):
        state, now = read_json(state_path, {}), now_s()
        live = [r for r in state.get("reservations") or [] if now - r.get("at", 0) < TTL]
        cands = candidates(rows, cls, data, verdicts, checks, glance, usage, config, live, now, leads=leads,
                           with_claude=with_claude, exclude=set(exclude), refusal=refusal, rungs=rungs,
                           strength=strength, sends=sends_for(rows, config, base, now), agent_run=agent_run)
        for c in cands:
            if c["via"] != "claude":
                c["secs"] = (rungs.get(c["name"]) or {}).get("secs")
        late = []                                    # benched, and somebody else may take it: they go to the back
        if bench and take is None and not spread_n and any(not c["out"] and not c.get("bench") for c in cands):
            late = [c for c in cands if not c["out"] and c.get("bench")]
            for c in late:
                c["out"] = c["bench"]
        mode, mode_why = _pick_mode(cls, cands)
        mode_fields = {"mode": mode, "mode_why": mode_why}
        # each strength rotates on its own: choose() replaces a key's counters with those of the engines that shared
        key = "%s/%s" % (cls, data) + ("/%s" % strength if strength else "") + ("/spread" if spread_n else "")
        before = (state.get("counters") or {}).get(key) or {}
        if take is not None and take not in [c["name"] for c in comparable(cands, quality_share(config), mode)]:
            take, dry_run = None, True                   # the caller will not send to it: nobody's turn is used up
        if spread_n:
            several, counters = spread_pick(cands, rows, spread_n, before, quality_share(config), mode)
            taken = several["engines"]
            win, rest = (taken[0] if taken else None), []
        else:
            several = None
            win, rest, counters = choose(cands, before, quality_share(config), take=take, mode=mode)
            taken = [win] if win else []
        if status:                                   # one line per engine: eligible in mode order, then out
            cands.sort(key=lambda c: (bool(c["out"]),) + _mode_order_key(c, mode))
            for i, c in enumerate(cands, 1):
                c["position"] = None if c["out"] else i
                c["state"] = "out" if c["out"] else "picked" if win and c["name"] == win["name"] else "next"
            return None, cands
        if win is None:
            if not dry_run and any(c.get("pick") == "sampled" for c in cands):
                with open(log_path, "a", encoding="utf-8", newline="\n") as fh:   # "no farm engine", and why
                    fh.write(json.dumps(dict(excluded, engine=None, at=int(now), cls=cls, data=data,
                                             draws={c["name"]: c.get("q") for c in cands
                                                    if c.get("pick") == "sampled"}, **mode_fields)) + "\n")
            return (dict(several, **mode_fields), cands) if spread_n else (None, cands)
        held = [{"id": uuid.uuid4().hex[:12], "engine": c["name"], "at": now} for c in taken]
        said = [answer_of(c, None if dry_run else h["id"]) for c, h in zip(taken, held)]
        if spread_n:
            answer = dict(several, engines=[dict(a, maker=c["maker"]) for a, c in zip(said, taken)])
        else:
            answer = dict(said[0], then=[c["name"] for c in
                                         rest + sorted(late, key=lambda c: _mode_order_key(c, mode))])
        answer["comparable"] = sorted(c["name"] for c in comparable(cands, quality_share(config), mode))
        answer.update(mode_fields)
        if not dry_run:
            state.setdefault("counters", {})[key] = counters
            state["reservations"] = live + held
            write_json(state_path, state)
            with open(log_path, "a", encoding="utf-8", newline="\n") as fh:
                line = dict(answer, at=int(now), cls=cls, data=data, **excluded,
                            **({"strength": strength} if strength else {}),
                            **({"named": True} if take else {}),
                            weights={c["name"]: c["weight"] for c in cands if not c["out"]})
                if any(c.get("pick") == "sampled" for c in cands):     # the sampled pick's "why", in one line
                    line["draws"] = {c["name"]: c.get("q") for c in cands if c.get("pick") == "sampled"}
                fh.write(json.dumps(line) + "\n")
    return answer, cands


def _filters_only(why):
    """True when a row is out only because of its draw (or not out at all): the rest of the filters let it in."""
    return not why or why.startswith("sampled draw")


REPORT_NOTE = ("advice only: read from the service table and the calibration cache. The broker uses the signed "
               "standing rows and its own calibration judgement (a shipped can-take counts as review-only), so its "
               "picks can differ.")


def class_check(cls, vault=None):
    """-> the class's check from farm-ladder.tsv, "" when the table cannot be read."""
    import gt_farm_ladder as L
    try:
        if vault is None:
            import gt_farm_send as S
            vault = S.vault_path(None)
        return L.class_row(L.load_table(None, vault)[0], cls)[0].get("check") or ""
    except Exception:                                    # noqa: BLE001 -- only a warning depends on it
        return ""


def report(rows, cls, data, base, vault=None, bar=None, runs=1000, seed=0):
    """BEFORE AND AFTER for one class, for the owner (nothing is reserved, sent or written): `before` is today's
    ladder (the usage ledger and calibration, the class's own bar); `after` is the sampled pick over the grades at
    `bar` (else the class's own), simulated `runs` times with a fixed seed. Headroom and slots are read as they are
    now; the send's own refusals and the session's own claude endpoint are left out (table rows only). -> dict."""
    base = Path(base)
    checks, glance = read_json(base / "engines-check.json", {}), read_json(base / "usage-glance.json", {})
    usage, config, now = read_json(base.parent / "usage" / "latest.json", {}), read_config(base), now_s()

    sends = sends_for(rows, config, base, now)

    def cands_for(rungs, verdicts):
        return candidates(rows, cls, data, verdicts, checks, glance, usage, config, [], now, with_claude=False,
                          rungs=rungs, sends=sends)
    own_bar, own_pick, why = class_policy(cls, vault)
    rungs, verdicts = ladder_for(rows, cls, base, vault=vault, pick="ladder")
    cs = cands_for(rungs, verdicts)
    before = {"bar": own_bar, "order": [c["name"] for c in sorted((c for c in cs if not c["out"]), key=order_key)],
              "q": {c["name"]: c.get("q") for c in cs if not c["out"]},
              "out": {c["name"]: c["out"] for c in cs if c["out"]}}
    inp = ladder_inputs(rows, cls, base, vault=vault, bar=bar, pick="sampled")
    rng, wins, clears, none, seen = random.Random(seed), {}, {}, 0, {}
    gone_of = {}                                             # who is put out does not change from draw to draw
    for _ in range(max(1, int(runs))):
        r = ladder(rows, cls, inp["bar"], inp["records"], inp["jobs"], inp["verdicts"], rng=rng, ledger=inp["ledger"],
                   gone_of=gone_of)
        cs = cands_for(r, inp["verdicts"])
        for c in cs:
            if _filters_only(c["out"]):
                seen[c["name"]] = (c.get("passed"), c.get("jobs"))
                clears[c["name"]] = clears.get(c["name"], 0) + (0 if c["out"] else 1)
        win = choose(cs, {}, quality_share(config))[0]
        if win is None:
            none += 1
        else:
            wins[win["name"]] = wins.get(win["name"], 0) + 1
    n = float(max(1, int(runs)))
    local = {r.get("name") for r in rows if str(r.get("local") or "").strip().lower() in ("yes", "true")}
    out_after = {c["name"]: c["out"] for c in cs if not _filters_only(c["out"])}
    after = {"bar": inp["bar"], "runs": int(n), "none": round(none / n, 3), "out": out_after,
             "rows": {k: {"passed": p, "graded": g, "clears": round(clears.get(k, 0) / n, 3),
                          "takes": round(wins.get(k, 0) / n, 3), "local": k in local}
                      for k, (p, g) in sorted(seen.items())}}
    warn = []
    if not before["order"]:
        warn.append("today no farm engine takes %s" % cls)
    if after["none"] >= 0.5:
        warn.append("under the sampled pick %d%% of %s picks find no farm engine (the work goes to the main model)"
                    % (round(100 * after["none"]), cls))
    if not inp["jobs"] and class_check(cls, vault) == "tests-pass":
        warn.append("no grade is recorded for %s: do not opt it in until grades are recorded, or every "
                    "hosted engine stays a newcomer" % cls)
    return {"class": cls, "data": data, "pick": own_pick, "why": why, "before": before, "after": after,
            "warnings": warn, "note": REPORT_NOTE}


def report_text(rep):
    b, a = rep["before"], rep["after"]
    lines = ["%s: pick %s%s" % (rep["class"], rep["pick"], " (%s)" % rep["why"] if rep["why"] else "")]
    lines.append("  before (ladder, bar %.2f): %s" % (b["bar"], ", ".join(
        "%d. %s q %s" % (i, n, "-" if b["q"].get(n) is None else "%.2f" % b["q"][n]) for i, n in enumerate(b["order"], 1))
        or "no farm engine"))
    lines.append("  after (sampled, bar %.2f, %d draws):" % (a["bar"], a["runs"]))
    for name, r in sorted(a["rows"].items(), key=lambda kv: -kv[1]["takes"]):
        if r["local"]:                                       # nothing grades it: the ladder's own record
            record = "local, on the ladder, %d of %d jobs" % (r["passed"] or 0, r["graded"] or 0)
        else:
            record = "%d of %d graded" % (r["passed"], r["graded"]) if r["graded"] else "no grades"
        lines.append("    %-28s %s: clears the bar %3d%%, takes %3d%% of picks"
                     % (name, record, round(100 * r["clears"]), round(100 * r["takes"])))
    lines.append("    no farm engine on %d%% of picks" % round(100 * a["none"]))
    for name, why in sorted(a["out"].items()):
        label = "put out by its grades (sampled pick only)" if why.startswith("put out") else "out either way"
        lines.append("    %s: %s (%s)" % (label, name, why[:90]))
    for w in rep["warnings"]:
        lines.append("  WARNING: " + w)
    lines.append("  " + rep["note"])
    return "\n".join(lines)


def log_override(base, cls, data, engine, dart, sampled=False, uncleared=False):
    """Record that a request named its engine; `dart` is DART's pick at the time or None. `sampled`: the class is
    picked by sampling and has no single pick, so None does not mean DART had no engine. `uncleared`: the request is
    held because the engine is not cleared for `data` (D6)."""
    try:
        with open(Path(base) / "next-log.jsonl", "a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(dict({"event": "override", "at": int(now_s()), "cls": cls,
                                      "data": data, "engine": engine, "dart": dart},
                                     **({"sampled": True} if sampled else {}),
                                     **({"uncleared": True} if uncleared else {}))) + "\n")
    except OSError:
        pass


def release(rid, base, dry_run=False):
    """Give a reservation back. -> True when it was held."""
    state_path = Path(base) / "next-state.json"
    with locked(state_path):
        state = read_json(state_path, {})
        before = state.get("reservations") or []
        state["reservations"] = [r for r in before if r.get("id") != rid]
        found = len(state["reservations"]) != len(before)
        if found and not dry_run:
            write_json(state_path, state)
    return found


def main(argv=None):
    ap = argparse.ArgumentParser(prog="gt_farm_next.py", description=__doc__.split("\n")[0])
    ap.add_argument("command", choices=("pick", "status", "done", "report"))
    ap.add_argument("id", nargs="?")
    ap.add_argument("--class", dest="cls")
    ap.add_argument("--data", choices=("private", "public") + LEVEL_WORDS, default=None,
                    help="pick and status: private (default) or public; report also takes a level, default L1")
    ap.add_argument("--exclude", action="append", default=[])
    ap.add_argument("--leads", action="store_true", help="allow leads-only engines (every lead is then checked)")
    ap.add_argument("--no-claude", action="store_true")
    ap.add_argument("--strength", help="only engines of exactly this strength: %s" % ", ".join(STRENGTHS))
    ap.add_argument("--spread", type=int, help="pick: this many engines, each of a different maker")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-refresh", action="store_true", help="do not re-run a stale engine up/down check")
    ap.add_argument("--services")
    ap.add_argument("--vault")
    ap.add_argument("--farm-scripts", default=str(HERE))
    ap.add_argument("--state-dir", default=None)
    ap.add_argument("--max-tokens", type=int, default=None,
                    help="the reply size the send will ask for (its context check keeps it free)")
    ap.add_argument("--bar", type=float, default=None, help="report: the bar for the sampled column (else the row's)")
    ap.add_argument("--runs", type=int, default=1000, help="report: simulated picks per class")
    ap.add_argument("--json", action="store_true", help="report: JSON")
    args = ap.parse_args(argv)
    if args.data is None:
        args.data = "L1" if args.command == "report" else "private"
    elif args.data in LEVEL_WORDS and args.command != "report":
        ap.error("--data %s is for report; pick and status take private or public" % args.data)
    if args.strength is not None and args.strength not in STRENGTHS:
        ap.error("unknown strength %r: one of %s" % (args.strength, ", ".join(STRENGTHS)))
    if args.spread is not None and (args.command != "pick" or args.spread < 1):
        ap.error("--spread is for pick and needs 1 or more")
    base = Path(args.state_dir) if args.state_dir else farm_dir()
    if args.command == "done":
        if not args.id:
            ap.error("done needs the reservation ID")
        found = release(args.id, base, args.dry_run)
        print(json.dumps({"released": found, "id": args.id}))
        return 0 if found else 3
    if args.command == "report":
        import gt_farm_ladder as L
        import gt_farm_send as fs
        rows = table_rows(args)
        vault = fs.vault_path(args.vault)
        classes = [args.cls] if args.cls else sorted(L.load_table(None, vault)[0])
        reps = [report(rows, c, args.data, base, vault=vault, bar=args.bar, runs=args.runs) for c in classes]
        print(json.dumps(reps, indent=1) if args.json else "\n".join(report_text(r) for r in reps))
        return 0
    if not args.cls:
        ap.error("--class is required")
    rows = table_rows(args)
    if not args.no_refresh and not args.state_dir:
        refresh_checks(args, base)
    answer, cands = pick(rows, args.cls, args.data, base, exclude=args.exclude, leads=args.leads,
                         with_claude=not args.no_claude, dry_run=args.dry_run, status=args.command == "status",
                         refusal=send_refusal(args), vault=args.vault, strength=args.strength, spread_n=args.spread)
    if args.command == "status":
        print(json.dumps({"class": args.cls, "data": args.data, "engines": cands}, indent=1))
        return 0
    if answer is None or (args.spread and not answer["engines"]):
        none = answer if args.spread else {"engine": None}
        if one_engine(rows, read_config(base)):
            none = dict(none, data=args.data)
        print(json.dumps(dict(none, out={c["name"]: c["out"] for c in cands})))
        return 5
    print(json.dumps(answer))
    return 0


if __name__ == "__main__":
    sys.exit(main())
