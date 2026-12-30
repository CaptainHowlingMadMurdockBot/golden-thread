- **Fixed: the fifth M5 attack round.**
  - **BREAKING: a unit without a ladder is refused by the plan check.** `gt_plan.py validate` now requires `ladder`
    (a list of at least one model) on every unit, because the chain refuses a unit with no model to run. A plan that
    left it out used to pass the check and then stop at run time. Add `"ladder": ["<model>"]` to each unit.
  - **`more budget <usd>` no longer drops a dead or unsaved run's reservation or spend.** It sets the cap and nothing
    else. A run that was killed, or whose closing write failed, keeps its `running` flag and reserved amount in the
    ledger, siblings count it in full, and the unit's next run settles it at spent plus reserved.
  - **`cancel` writes only the cancel flag.** The flag is the one cancel record and a job is reported as cancelled
    whenever it exists, so an answer or a run's end writing `status.json` at the same moment can no longer undo a
    cancel. No new lock.
  - **Limit of the spend figure:** spent plus reserved is the most a run could have spent only if each call's reserve
    is an upper bound on that call. The cap is checked after a call is charged, so a call that costs more than its
    reserve can overshoot it.
  - **Writes are durable and leftovers are named.** `gt_job.py` now fsyncs the folder after each replace, and
    `gt_job.py doctor` names any leftover `.NAME.XXXX.tmp` file an interrupted write left. A run killed after it logged
    `building` but before it wrote its reservation leaves a missing ledger, which counts as an unknown spend (it
    stops, never undercounts).
  - **The `push-decision` starter no longer shows a command with unquoted inputs.** Its `you` step now says what to
    run, with the full path of the script in the installed hooks folder, and tells you to quote the handoff path and
    reason.
