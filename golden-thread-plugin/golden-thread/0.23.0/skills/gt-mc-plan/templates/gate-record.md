# Gate record — G<n> <name>, iteration <i>, round <r>

Written by the orchestrator after the layers below have run. A gate is not passed until this file
says PASS and every layer has its evidence.

| field | value |
|---|---|
| stage under test | S<n> <name> |
| produced by | unit ids and models |
| artifacts checked | paths and sha256 (first 12) |
| plan_hash / brief_hash in force | |

## Layer 1 — mechanical (scripts, no model)
| check | command | exit | output file |
|---|---|---|---|
Every gate lists the checks in framework.md for its stage. A check that could not run is NOT a
pass: write `could not run` and the reason.

## Layer 2 — independent review
| reviewer unit | model (different from the producer's) | verdict | blocking findings |
|---|---|---|---|
The reviewer's file ends with `VERDICT: approved` or `VERDICT: not approved`, then one line per
blocking finding with an id.

## Layer 3 — owner decision (only gates G1, G3, GX, and any escalation)
| asked via | question | answer in the owner's words | at |
|---|---|---|---|

## Ledger (same finding, same reason, across reviews)
| finding id | round 1 | round 2 | round 3 |
|---|---|---|---|
The same finding with the same reason in three reviews in a row goes to the owner. It is not sent
back to the producer a fourth time.

## Outcome
`PASS` | `REFINE <stage> (findings: ids)` | `REWIND <stage> because <reason>` | `ESCALATE <trigger>`

## Handoff
What the next stage reads (paths), what it must not assume, open items, spend so far (usd, turns,
minutes) against the plan.
