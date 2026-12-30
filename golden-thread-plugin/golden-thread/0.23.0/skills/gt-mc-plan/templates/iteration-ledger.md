# Iteration ledger — plan `<plan_id>`

`gt_mc.py` generates `mc/ledger.md` from `state.json` each time you run `ledger add`; this file shows its
shape. One row per pass through G7, listing the finding ids the G7 verifier raised.

| iteration | measures met / total | open blockers | open majors | spend (usd) | minutes | finding ids at G7 |
|---|---|---|---|---|---|---|
| I0 | | | | | | |

## Stop rule
- there is no fixed iteration cap;
- the same finding id in the G7 verdicts of three iterations in a row stops the loop and goes to the owner;
- a G7 verifier reuses the id listed in the last column for an issue it has seen before, and gives a new id only to a new issue;
- the plan's dollar and wall-clock budgets are the hard backstop.
