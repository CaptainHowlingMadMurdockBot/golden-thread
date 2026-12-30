"""gt_farm_final_reviewer.py -- who does the final review: the user's choice,
else the best measured reviewer. No vendor is required.

stand_in() is DART's F1 pick, apart from choose(): who takes a review class when NO engine is qualified for it. Its
answer is always a weaker check. Nothing calls it yet."""
import argparse
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
__all__ = ["choose", "candidates", "builder_model", "stand_in", "main"]


def candidates(rows, models):
    """Engine status rows (gt_farm_engines_status.py --json) -> choose()'s candidates. `models`: name -> model id."""
    out = []
    for r in rows:
        sr = r.get("security_review") or {}
        bugs = sr.get("bugs") or 0
        out.append({"name": r.get("name"), "model": models.get(r.get("name")) or r.get("name"),
                    "verdict": sr.get("verdict"), "recall": sr.get("found", 0) / bugs if bugs else None,
                    "false_alarms": sr.get("fa_clean"), "stale": bool(sr.get("stale"))})
    return out


def builder_model(builder, models):
    """The builder named as an engine or as a model id -> the model id."""
    return models.get(builder) or builder


def stand_in(cls, rows, verdicts, rungs, records, blocked, unavailable=None, writer=None, leads=False, main="claude"):
    """DART F1 (draft 5 default 13, settled 18:30): the pick when no engine is qualified for review class `cls`.

    A pure pick: it reads no file, sends nothing, approves nothing and reserves nothing.

    Parameters
    ----------
    cls : str
        The task class. Only gt_farm_probes.REVIEW_CLASSES, spelled exactly, can be overridden.
    rows : list[dict]
        Service table rows. `strength` must come from the owner's table.
    verdicts : dict
        {name: {class: verdict}}, the caller's own calibration judgement (what DART's pick is given).
    rungs : dict
        gt_farm_next.ladder() of those rows for `cls`, never a sampled one: `below` and `band` are read.
    records : dict
        gt_farm_next.records_by_engine(): the calibration agreement is read.
    blocked : callable
        row -> why a data, trust, level, clearance or planted-bug rule (or any other refusal that is not about
        qualification or availability) keeps the row from THIS packet, else None. An approval that is still owed is
        not a refusal. Required. A refused row, or one whose check breaks, is dropped BEFORE qualification is judged;
        the pick is among the rest. A real key in the packet refuses the whole request: the caller does that itself,
        before calling this.
    unavailable : callable | None
        row -> why the row cannot be asked now (down, no headroom), else None. Such a row is passed over; it still
        counts as qualified.
    writer : str | None
        Engine name or model id that wrote the draft. Picked only when no other engine is left (one-engine users);
        the answer says so.
    leads : bool
        As in the pick: a leads-only engine is then qualified.
    main : str
        The main model (next.json `main`), never picked here.

    Returns
    -------
    dict
        Picked: engine, model, weaker_check True, overridden True, separate_session True (the sender MUST use a
        fresh, stateless send), wrote_the_draft, unqualified (why it is not qualified), barred ({name: why}), note (show it every time).
        Not picked: engine None, weaker_check False, overridden False, why.
    """
    import gt_farm_next as N
    import gt_farm_probes as P
    if not callable(blocked):
        raise TypeError("blocked must be the caller's data, trust, level and clearance check")

    def no(why):
        return {"engine": None, "weaker_check": False, "overridden": False, "why": why}

    def asked(check, row):
        try:
            return check(row) or ""
        except Exception as exc:                         # noqa: BLE001 -- not judged: refused
            return "its check could not run (%s)" % type(exc).__name__

    if cls not in P.REVIEW_CLASSES:
        return no("%r is not a review class: no override" % (cls,))
    reviewers, seen = [], set()
    for row in rows:
        name = row.get("name")
        if not name or name in seen or str(row.get("transport") or "") != "chat-completions":
            continue
        seen.add(name)
        if not N.is_main(row, str(main).strip().lower()) and N._adapter_kind(row) == "text":
            reviewers.append(row)
    if not reviewers:
        return no("no engine that DART may pick can review")

    barred = {}
    for row in reviewers:
        why = asked(blocked, row)
        if why:
            barred[row["name"]] = why
    allowed = [r for r in reviewers if r["name"] not in barred]
    if not allowed:
        return no("no override: every engine is refused (%s)" % "; ".join("%s: %s" % kv for kv in sorted(barred.items())))
    unqualified = {}
    for row in allowed:
        name = row["name"]
        verdict = (verdicts.get(name) or {}).get(cls)
        below = (rungs.get(name) or {}).get("below")
        if verdict is None:
            unqualified[name] = "not calibrated for %s" % cls
        elif verdict == "not-suitable" or (verdict == "leads-only" and not leads):
            unqualified[name] = "%s for %s" % (verdict, cls)
        elif below:
            unqualified[name] = below
        else:
            return no("%s is qualified for %s: no override" % (name, cls))
    gone = {r["name"]: asked(unavailable, r) for r in allowed} if unavailable else {}
    left = [r for r in allowed if not gone.get(r["name"])]
    if not left:
        return no("no override: no engine is available (%s)" % "; ".join("%s: %s" % kv for kv in sorted(gone.items())))

    def wrote_it(row):
        return bool(writer) and str(writer).lower() in (row["name"].lower(), str(row.get("model") or "").lower())

    def order(row):
        name, strength = row["name"], N.strength_of(row)
        model, kinds = records.get(name) or ("", {})
        local = str(row.get("local") or "").strip().lower() == "yes"
        if model and row.get("model") and model != row["model"] and not local:
            kinds = {}                                   # as the ladder: a record of another model says nothing
        agreement = (kinds.get(cls) or {}).get("agreement")
        band = (rungs.get(name) or {}).get("band") or N.band_of(row, None)
        return (wrote_it(row), -(N.STRENGTHS.index(strength) + 1 if strength else 0),
                -(agreement if isinstance(agreement, (int, float)) else -1.0), N.BANDS.index(band), name)

    best = min(left, key=order)
    name, model = best["name"], best.get("model") or ""
    wrote = wrote_it(best)
    note = ("Weaker check: no engine of yours is qualified for %s, so DART picked your strongest available one, %s "
            "(%s), in a session separate from the writer's.%s Its result is never counted as passed."
            % (cls, name, unqualified[name], " %s also wrote the draft." % name if wrote else ""))
    return {"engine": name, "model": model, "weaker_check": True, "overridden": True, "separate_session": True,
            "wrote_the_draft": wrote, "unqualified": unqualified[name], "barred": barred, "note": note}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="gt_farm_final_reviewer.py", description="Say who should do the final review.")
    ap.add_argument("--vault", required=True)
    ap.add_argument("--builder", help="the engine name or model id that wrote the code")
    ap.add_argument("--pin", help="your own choice (an engine name), or auto")
    ap.add_argument("--services", help="the farm service table")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    import gt_farm_send as FS
    extra = ["--services", a.services] if a.services else []
    p = subprocess.run([sys.executable, os.path.join(HERE, "gt_farm_engines_status.py"), "--vault", a.vault, "--json"] + extra,
                       capture_output=True, text=True, timeout=180, stdin=subprocess.DEVNULL)
    try:
        rows = json.loads(p.stdout)
        table = FS.parse_services(FS.services_path(a.services, a.vault))
    except (ValueError, OSError):
        print("the engines could not be read; no reviewer was picked", file=sys.stderr)
        return 2
    models = {e["name"]: e.get("model") for e in (FS.engine_from_row(r) for r in table) if e.get("model")}
    r = choose(candidates(rows, models), builder=builder_model(a.builder, models) if a.builder else None, pinned=a.pin)
    print(json.dumps(r) if a.json else "%s (%s): %s" % (r["name"] or "nobody", r["strength"], r["why"]))
    return 0 if r["name"] else 1


def choose(candidates, builder=None, pinned=None):
    """
    Return the final reviewer.

    Parameters
    ----------
    candidates : list[dict]
        Each dict has keys: name, model, verdict, recall, false_alarms, stale.
    builder : str | None
        Model id that produced the code (case‑insensitive).
    pinned : str | None
        Name of a reviewer to force, or ``None``/``"auto"`` for automatic choice.

    Returns
    -------
    dict
        Keys ``name`` (str or None), ``strength`` (one of
        ``"first-pass"``, ``"leads-only"``, ``"unmeasured"``, ``"none"``),
        and ``why`` (plain sentence).
    """
    builder_lc = builder.lower() if isinstance(builder, str) else None

    # ---------- Automatic selection ----------
    if pinned is None or pinned == "auto":
        eligible = []
        for c in candidates:
            if c.get("stale"):
                continue
            v = c.get("verdict")
            if v not in ("first-pass", "leads-only"):
                continue
            m = c.get("model")
            if builder_lc and isinstance(m, str) and m.lower() == builder_lc:
                continue
            eligible.append(c)

        if not eligible:
            return {
                "name": None,
                "strength": "none",
                "why": "No suitable reviewer found; calibrate the system.",
            }

        def key(c):
            v = c["verdict"]
            priority = 0 if v == "first-pass" else 1
            recall = c.get("recall")
            recall_val = recall if recall is not None else 0.0
            fa = c.get("false_alarms")
            fa_val = fa if fa is not None else float("inf")
            name = c.get("name") or ""
            return (priority, -recall_val, fa_val, name)

        best = min(eligible, key=key)
        why = (
            f"Selected {best['name']} as the final reviewer based on verdict "
            f"priority, recall and false alarms."
        )
        return {"name": best["name"], "strength": best["verdict"], "why": why}

    # ---------- Pinned reviewer ----------
    target = next((c for c in candidates if c.get("name") == pinned), None)

    if target is None:
        return {
            "name": None,
            "strength": "none",
            "why": f"{pinned} is not among your engines; choose another or add it.",
        }

    model = target.get("model")
    if builder_lc and isinstance(model, str) and model.lower() == builder_lc:
        return {
            "name": None,
            "strength": "none",
            "why": f"{pinned} wrote the code and never reviews its own work; choose another.",
        }

    measured = (
        not target.get("stale")
        and target.get("verdict") in ("first-pass", "leads-only")
    )
    strength = target["verdict"] if measured else "unmeasured"
    why = (
        f"Pinned reviewer {pinned} selected as final reviewer."
        if measured
        else f"Pinned reviewer {pinned} selected despite being unmeasured."
    )
    return {"name": target["name"], "strength": strength, "why": why}


if __name__ == "__main__":
    sys.exit(main())
