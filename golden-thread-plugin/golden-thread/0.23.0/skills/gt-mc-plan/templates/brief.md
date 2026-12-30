# Brief — <title>   (iteration <n>, revision <r>)

Written at Stage 1 (Define). The orchestrator drafts it WITH the owner, asking questions until
every section is filled or listed under Unknowns. The owner approves it in words at gate G1.
Later iterations add a `## Delta` section at the top and leave the earlier text in place.

## Delta (iteration 2 and later only)
What the last test round showed, what changes in this brief because of it, and which success
measure ids it touches. Cite the gate record: `mc/gates/G7-verdict.md`.

## Outcome (general terms first, then sharpened each iteration)
One paragraph: what exists at the end, for whom, and why it matters. Refined, never replaced
without a Delta entry.

## Success measures
Each needs an id, an observable signal and a pass threshold. A measure no signal can see is not a
measure; it goes under Unknowns.

| id | measure | signal (what is observed) | threshold | how collected (script, test, probe) |
|---|---|---|---|---|
| M1 | | | | |

## Iteration targets
What each iteration must reach, so every pass has an exit before it starts.

| iteration | fidelity | exit criterion (measures met, defects allowed) |
|---|---|---|
| I0 Frame | brief, design sketch, riskiest assumption tested | |
| I1 Skeleton | one thin slice end to end, instrumented, tested on at least one measure | |
| I2 Complete | every measure implemented; most pass | |
| I3 Hardened | every measure passes; non-functional, security, regression, runbook | |

## Constraints
Time, money (plan budget), machines allowed, what must not change, standing rulings that apply
(no production while the market is open, no secrets in a session, no commits until the build
contents are agreed).

## Non-goals
What this will not do, so a drone does not drift into it.

## Unknowns
| id | unknown | who resolves it | by when / at which gate |
|---|---|---|---|

## Escalate to the owner when
The plan's `escalate_on` list, plus any item specific to this work.

## Approval
`approved_by`, `approved_at`, `brief_hash` — written by the owner, never by the orchestrator.
