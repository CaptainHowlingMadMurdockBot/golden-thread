#!/usr/bin/env python3
"""gt_farm_engines_status: one table of every engine in the services table. No network: caches only.

  gt_farm_engines_status.py --vault V [--services FILE] [--json] [ENGINE...]

Columns: name, local/hosted, effort, bind, Hugging Face scan (gt_farm_hfscan; 'override' where the owner used it;
a first-party engine shows "first-party (provenance only, no file scan)": its maker and host were checked, no file was),
max context, bug-check standing, real audits passed/graded, orchestrate standing ('-' with no file), `usable`:
yes only when the scan is clean, overridden or first-party, the context is determined and the bug check is qualified,
and the security-review standing (0.21.5: first-pass | leads-only | not-suitable | not measured, found/bugs, false
alarms per clean file, date; STALE when the measurement is out of date; json: `security_review`). The security-review
standing is not part of `usable`: it says what the engine may be used for in a security first pass, and the leads
script (dev/farm_review_leads.py) refuses an engine that is not-suitable or not measured.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gt_farm_env  # noqa: E402 -- standard library only; first, before any other farm, core or gateway module
gt_farm_env.enter(__name__)  # a farm program closes its environment here (design 28 move 8); imported: no-op


def orchestrate_path():
    return os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "farm", "engine-orchestrate.json")


def _load(p):
    try:
        with open(p, encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def _standing_text(BC, name, engine, data):
    """-> (text, state): 'qualified 5/5', 'probation 2/5', 'none' ... with the same counting as gt_farm_bugcheck --status."""
    sg, win = BC.sig(engine), BC.window_for(engine)
    kw = {"require_all": bool(engine.get("local"))} if hasattr(BC, "SCENARIOS") else {}    # gt_farm_orchestrate: a local engine needs every scenario on file
    state, n = BC.standing(name, data=data, sg=sg, window=win, **kw)
    if state == "none":
        return "none", state
    return "%s %d/%d" % (state, BC.passes(name, data=data, sg=sg, window=win), win), state


def rows_for(engines, vault):
    import gt_farm_bugcheck as BC
    import gt_farm_orchestrate as OR
    import gt_farm_hfscan as HF
    import gt_farm_send as F
    import gt_farm_calibration as CAL
    bug = BC.load()
    orch = _load(orchestrate_path())
    out = []
    for e in engines:
        n = e["name"]
        hf_state, over = HF.standing(e)
        hf = {"no-repo": "no hf_repo", "no-scan": "no scan on file"}.get(hf_state, hf_state)
        if over:
            hf += " (override)"
        verd = HF.verdict(e)
        maker = verd["maker"]
        if maker:
            hf = "%s: %s" % (HF.PROVENANCE_WORDS, maker)          # never "clean": nothing was scanned
        ctx, _src = F.context_limit(e, vault)
        btxt, bstate = _standing_text(BC, n, e, bug)
        passed, graded = F.audited_outcomes(n)
        otxt = "-" if orch is None else (_standing_text(OR, n, e, orch)[0] if n in orch else "none")
        scan_ok = verd["ok"]
        out.append({"name": n, "kind": "local" if e.get("local") else "hosted", "effort": e.get("effort") or "-",
                    "bind": e.get("bind") or "-", "hf_repo": e.get("hf_repo") or "", "hf_scan": hf, "hf_override": bool(over),
                    "provenance": HF.FIRST_PARTY if maker else "", "maker": maker or "",
                    "max_context": ctx, "bugcheck": btxt, "audits_passed": passed, "audits_graded": graded,
                    "orchestrate": otxt, "security_review": CAL.secreview_standing(n, e.get("model"), engine=e),
                    "usable": "yes" if (scan_ok and ctx and bstate == "qualified") else "no"})
        if e.get("local_claim"):                                 # marked local, address not local: shown, gate unchanged
            out[-1]["error"] = e["local_claim"]
    return out


def _scan_cell(r):
    """The fixed-width table's scan cell: a first-party row's long words go under the table, marked with *."""
    return "first-party %s*" % r["maker"] if r.get("provenance") else r["hf_scan"]


def render(rows):
    cols = [("engine", lambda r: r["name"], 22), ("kind", lambda r: r["kind"], 6), ("effort", lambda r: r["effort"], 6),
            ("bind", lambda r: r["bind"], 4), ("hf scan", _scan_cell, 24),
            ("context", lambda r: str(r["max_context"] or "-"), 8), ("bug check", lambda r: r["bugcheck"], 14),
            ("audits", lambda r: "%d/%d" % (r["audits_passed"], r["audits_graded"]), 6),
            ("orchestrate", lambda r: r["orchestrate"], 14),
            ("security review", lambda r: r["security_review"]["text"], 38), ("usable", lambda r: r["usable"], 6)]
    # fixed widths keep the line under 160 columns whatever the names; longer text is cut with a tilde
    def cell(t, w):
        return (t if len(t) <= w else t[:w - 1] + "~").ljust(w)
    lines = [" ".join(cell(h, w) for h, _f, w in cols).rstrip()]
    lines += [" ".join(cell(f(r), w) for _h, f, w in cols).rstrip() for r in rows]
    if any(r.get("provenance") for r in rows):
        import gt_farm_hfscan as HF
        lines.append("* %s: the maker's own hosted model on one of its listed hosts; no weights, so" % HF.PROVENANCE_WORDS)
        lines.append("  nothing was scanned (first-party-hosts.tsv; ADR-49).")
    for r in rows:
        if r.get("error"):
            lines.append("error: " + r["error"])
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("engines", nargs="*")
    ap.add_argument("--vault")
    ap.add_argument("--services")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    import gt_farm_send as F
    try:
        vault = F.vault_path(a.vault)
        sp = F.services_path(a.services, vault)
        if not sp:
            print("no service table: pass --vault or --services"); return 2
        engines = [F.engine_from_row(r) for r in F.parse_services(sp)]
    except SystemExit as ex:
        print(ex); return 2
    if a.engines:
        missing = [n for n in a.engines if n not in {e["name"] for e in engines}]
        if missing:
            print("not in the service table: %s" % ", ".join(missing)); return 2
        engines = [e for e in engines if e["name"] in a.engines]
    rows = rows_for(engines, vault)
    print(json.dumps(rows, indent=1, sort_keys=True) if a.json else render(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
