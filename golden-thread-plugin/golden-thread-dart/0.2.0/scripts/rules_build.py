"""Post-mortem: the four rules over one window of build rows, each giving findings with the exact rounds behind them.

  held_out(rows)      the held-out test fails in a large share of all rounds
  not_applied(rows)   replies that could not be applied, against the rounds that were answered
  tests_rejected(rows)  the tests step rejects the written tests as not loading or running
  engine_yield(rows)  an engine that answers a lot and passes little (one finding per engine)

`rows` is the window's (line number, row) pairs. Rounds are read only from rows whose `rounds` is a list of objects.
A round's key is (line number, position in `rounds`). A finding is
{rule, kind, suggestion, expect, keys, usd, tokens, evidence: [{metric, value}], names}; `rounds` is added by
pm_rules.rank. `kind`, `suggestion` and `expect` are fixed words: no name is ever put in them. Error text is only
matched (pm_labels.label), never stored. Thresholds are arguments.

`measures(rows)` gives every subject's count, fired or not: {subject: {"matched", "of"}}; `subject(finding)` names a
finding's line there. The alert step uses them to tell "back under its threshold" from "too little data to say"."""

from numbers import Number

import check_flow
import pm_labels

NOT_APPLIED = ("search_no_match", "no_code_block", "empty_path", "unfinished", "no_edit", "not_applied_other")
SUGGESTION = {
    "held-out-failures": "Review the held-out tests and briefs of the listed submissions; "
                         "the rule cannot tell which is at fault.",
    "reply-not-applied": "Replies are not being applied.",
    "tests-rejected": "The tests step rejects written tests as not loading or running; the grader's copy of the "
                      "tests or the job's read list is the first place to look, before the engines.",
    "engine-yield": "Review this engine's place for this work; this is observed yield, and later rounds are harder.",
}


def _rounds(rows):
    """Every round of the usable rows: (key, row, round, facts, label), in line order."""
    out = []
    for line, row in rows:
        for position, round_ in enumerate(check_flow.rounds_of(row) or ()):
            out.append(((line, position), row, round_, pm_labels.facts(round_), pm_labels.label(round_)))
    return out


def _sum(rounds, field):
    total = 0
    for round_ in rounds:
        value = round_.get(field)
        if isinstance(value, Number) and not isinstance(value, bool):
            total += value
    return round(total, 6) if isinstance(total, float) else total


def _finding(rule, matched, evidence, names):
    """matched: the (key, row, round, facts, label) entries the rule matched."""
    rounds = [m[2] for m in matched]
    return {"rule": rule, "kind": rule, "suggestion": SUGGESTION[rule], "expect": "",
            "keys": [m[0] for m in matched], "usd": _sum(rounds, "usd"), "tokens": _sum(rounds, "tokens"),
            "evidence": [{"metric": metric, "value": value} for metric, value in evidence], "names": names}


def _distinct(values):
    seen = []
    for value in values:
        if isinstance(value, str) and value not in seen:
            seen.append(value)
    return seen


def held_out(rows, min_rounds=30, share=0.15):
    """Fires when the window has at least min_rounds rounds and the held-out label is at least `share` of them."""
    every = _rounds(rows)
    matched = [e for e in every if e[4] == "held_out_failed"]
    if not every or len(every) < min_rounds or len(matched) / len(every) < share:
        return None
    engines = {}                                    # line -> the picked engines that failed the held-out test there
    for key, _row, round_, facts, _label in matched:
        names = engines.setdefault(key[0], set())
        if facts["picked"]:
            names.add(round_["engine"])
    causes = ("sandbox restriction", "missing module", "missing tool", "syntax error", "import error",
              "assertion", "no output", "test error", "timeout", "no failure shown")
    cause_counts = {cause: 0 for cause in causes}
    for _key, _row, round_, _facts, _label in matched:
        held_out_detail = round_.get("held_out")
        if not isinstance(held_out_detail, dict):
            continue
        cause = held_out_detail.get("category")
        if isinstance(cause, str) and cause in cause_counts:
            cause_counts[cause] += 1
    evidence = [("rounds", len(every)), ("share", round(len(matched) / len(every), 4)), ("rows", len(engines)),
                ("rows_two_engines", sum(1 for names in engines.values() if len(names) >= 2))]
    evidence += [("held_out_" + cause.replace(" ", "_"), cause_counts[cause])
                 for cause in causes if cause_counts[cause]]
    return _finding("held-out-failures", matched, evidence, _distinct(e[1].get("name") for e in matched))


def not_applied(rows, min_rounds=30, share_answered=0.10):
    """Fires when at least min_rounds rounds were answered and the rounds with a not-applied label (answered or
    not) number at least `share_answered` of the answered rounds."""
    every = _rounds(rows)
    answered = sum(1 for e in every if e[3]["answered"])
    matched = [e for e in every if e[4] in NOT_APPLIED]
    if not answered or answered < min_rounds or len(matched) / answered < share_answered:
        return None
    evidence = [("answered", answered), ("share", round(len(matched) / answered, 4))]
    evidence += [(label, sum(1 for e in matched if e[4] == label)) for label in NOT_APPLIED]
    return _finding("reply-not-applied", matched, evidence, [])


def tests_rejected(rows, min_rounds=30, share=0.10):
    """Fires when the window has at least min_rounds rounds and the tests-rejected label is at least `share` of them."""
    every = _rounds(rows)
    matched = [e for e in every if e[4] == "tests_rejected"]
    if not every or len(every) < min_rounds or len(matched) / len(every) < share:
        return None
    evidence = [("rounds", len(every)), ("share", round(len(matched) / len(every), 4)),
                ("rows", len(_distinct(e[1].get("name") for e in matched)))]
    return _finding("tests-rejected", matched, evidence, _distinct(e[1].get("name") for e in matched))


def _by_engine(every):
    """{engine: its answered rounds}, picked engines only."""
    engines = {}
    for entry in every:
        if entry[4] != "test_box" and entry[3]["picked"] and entry[3]["answered"]:
            engines.setdefault(entry[2]["engine"], []).append(entry)
    return engines


def engine_yield(rows, min_rounds=30, share=0.15):
    """One finding per picked engine with at least min_rounds answered rounds of which under `share` passed."""
    found = []
    for engine, answered in sorted(_by_engine(_rounds(rows)).items()):
        passed = [e for e in answered if e[3]["passed"]]
        if len(answered) < min_rounds or len(passed) / len(answered) >= share:
            continue
        first = [e for e in answered if e[0][1] == 0]
        evidence = [("answered", len(answered)), ("passed", len(passed)), ("first_round_answered", len(first)),
                    ("first_round_passed", sum(1 for e in first if e[3]["passed"]))]
        found.append(_finding("engine-yield", [e for e in answered if not e[3]["passed"]], evidence, [engine]))
    return found


def subject(finding):
    """What a finding is about, as one word: the rule, and for a per-engine rule the engine too."""
    rule = finding.get("rule", "")
    if rule == "engine-yield" and finding.get("names"):
        return "%s:%s" % (rule, finding["names"][0])
    return rule


def measures(rows):
    """{subject: {"matched": n, "of": d}} for every subject the rules look at, whether its rule fired or not.
    `matched` is what the rule would put in `keys`; `of` is the count its share is taken of."""
    every = _rounds(rows)
    answered = sum(1 for e in every if e[3]["answered"])
    out = {"held-out-failures": {"matched": sum(1 for e in every if e[4] == "held_out_failed"), "of": len(every)},
           "reply-not-applied": {"matched": sum(1 for e in every if e[4] in NOT_APPLIED), "of": answered},
           "tests-rejected": {"matched": sum(1 for e in every if e[4] == "tests_rejected"), "of": len(every)}}
    for engine, rounds in sorted(_by_engine(every).items()):
        out["engine-yield:%s" % engine] = {"matched": sum(1 for e in rounds if not e[3]["passed"]), "of": len(rounds)}
    return out
