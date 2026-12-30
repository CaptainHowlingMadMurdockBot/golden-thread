#!/usr/bin/env python3
"""Offline replay of past prompts through the Layer 1 router. Aggregates only, never prompt text.

    gt_route_replay.py PROMPTS.jsonl [--rules F] [--policy F] [--capacity F] [--mode interactive|background] [--json]

PROMPTS.jsonl holds one prompt per line: a JSON string, or an object with a "prompt" (or "text") string.
Each is classified by gt_route.route with the shipped rules plus the person's route-policy.json and
route-capacity.json from GT_ROUTE_HOME when they exist (or the files named). The output is counts only:
how many prompts, how many lines were skipped, class counts, the unsure count and rate, and the tier
distribution. It never prints, logs or writes any prompt text, and writes no file at all: nothing goes
to route-events.jsonl, and no error message quotes a prompt line, an argument or the prompts path. Use it to
see how a rules change would move real traffic before shipping it. Standard library only.

Exit: 0 report printed, 2 the prompts file is missing or unreadable, or a rules, policy or capacity
file is missing or invalid.
"""
import argparse, json, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import gt_route as gr  # noqa: E402


class _Parser(argparse.ArgumentParser):
    """argparse quotes bad arguments back ("unrecognized arguments: ..."); they may be prompt text."""

    def error(self, message):
        self.print_usage(sys.stderr)
        print("gt_route_replay: bad arguments (not shown); give one PROMPTS.jsonl path", file=sys.stderr)
        sys.exit(2)


def read_prompts(path):
    """-> (list of prompt strings, count of lines skipped). Blank lines are not counted."""
    prompts, skipped = [], 0
    with open(path, encoding="utf-8", errors="replace") as f:
        for ln in f:
            if not ln.strip():
                continue
            try:
                v = json.loads(ln)
            except ValueError:
                skipped += 1
                continue
            if isinstance(v, dict):
                v = v.get("prompt", v.get("text"))
            if isinstance(v, str):
                prompts.append(v)
            else:
                skipped += 1
    return prompts, skipped


def replay(prompts, rules, capacity=None, mode="interactive", skipped=0):
    """-> aggregate counts for the prompts. Logs nothing, keeps no text."""
    classes, tiers, unsure = {}, {}, 0
    for t in prompts:
        r = gr.route(t, rules, capacity, mode)
        classes[r["class"]] = classes.get(r["class"], 0) + 1
        tier = str(r["tier"])
        tiers[tier] = tiers.get(tier, 0) + 1
        unsure += 1 if r["class"] == "unsure" else 0
    n = len(prompts)
    return {"prompts": n, "skipped": skipped, "classes": classes, "unsure": unsure,
            "unsure_rate": round(unsure / n, 3) if n else 0.0, "tiers": tiers}


def _text(rep):
    out = ["Replay: %d prompts, %d lines skipped; unsure %d (%.1f%%)"
           % (rep["prompts"], rep["skipped"], rep["unsure"], rep["unsure_rate"] * 100)]
    out.append("  classes: " + (", ".join("%s %d" % kv for kv in sorted(rep["classes"].items())) or "none"))
    out.append("  tiers: " + (", ".join("%s %d" % kv for kv in sorted(rep["tiers"].items())) or "none"))
    return "\n".join(out)


def main(argv=None):
    ap = _Parser(description="Replay past prompts through the router; prints aggregates only")
    ap.add_argument("prompts_file")
    ap.add_argument("--rules")
    ap.add_argument("--policy")
    ap.add_argument("--capacity")
    ap.add_argument("--mode", default="interactive", choices=gr.MODES)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    sd = gr.state_dir()
    try:
        rules = gr._load(a.rules or gr.DEFAULT_RULES, True)
        gr.validate_rules(rules)
        pol = gr._load(a.policy or sd / "route-policy.json", bool(a.policy))
        if pol is not None:
            rules = gr.merge_overlay(rules, pol)
        cap = gr._load(a.capacity or sd / "route-capacity.json", bool(a.capacity))
        if cap is not None:
            gr.validate_capacity(cap, rules.get("ladder"))
    except (OSError, ValueError, gr.RulesError) as e:
        print("gt_route_replay: problem with the rules, policy or capacity file: %s" % e, file=sys.stderr)
        return 2
    try:
        prompts, skipped = read_prompts(a.prompts_file)
    except OSError:
        print("gt_route_replay: the prompts file could not be read", file=sys.stderr)
        return 2
    rep = replay(prompts, rules, cap, a.mode, skipped)
    print(json.dumps(rep, sort_keys=True) if a.json else _text(rep))
    return 0


if __name__ == "__main__":
    sys.exit(main())
