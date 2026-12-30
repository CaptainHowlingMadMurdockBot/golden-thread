- **Fixed: the fourth M5 attack round.**
  - **BREAKING: `gt-job cancel` now asks the owner in the console orchestrator.** A cancelled job never runs again, and
    the orchestrator can take a job id from engine text, so `cancel` is no longer approved without a prompt. The verbs
    approved without a prompt are exactly `doctor`, `list`, `new`, `result` and `status`; `answer`, `apply`, `cancel`,
    `run`, `rerun`, `handoff` and `resume` always ask. The bare name `gt-job` the orchestrator is approved to run is
    not installed by gt: it runs whatever `gt-job` resolves to on the session's PATH (none here), so put your own
    wrapper there if you use the orchestrator.
  - **BREAKING: workflow steps can no longer run `gt_job.py new` or `gt_handoff_status.py mark`.** A step's args can
    hold engine text, which would then become a job brief or defer or settle a handoff. A workflow step may read only
    `gt_job.py` status, list, result and doctor (and its own handoff and resume), and `gt_handoff_status.py` list and
    items. The `push-decision` starter now asks you to run the `mark` command yourself in a `you` step.
  - **A plan with a unit that has no ladder now counts its siblings.** `gt_plan.py validate` used to add
    `"ladder": []` to the plan it was given, so the plan's id changed after the check and never matched the plan.json
    its sibling jobs hold. The plan's `max_usd` was then not summed across units, and a sibling with an unknown spend
    stopped nothing. `validate` no longer changes what it is given. The plan id also treats `1` and `1.0` as one number.
  - **A sibling whose `spend.json` cannot be read has its own message** ("spend.json cannot be read: the owner must
    repair or remove the job"), not an offer of `more budget`, which cannot settle it. A `spend.json` that is missing
    from a job that already ran is an unknown spend, never 0.
  - **A dead run is settled automatically at spent plus reserved.** A ledger that says running while no run holds the
    job's lock is counted at its spend plus what it reserved, the most it could have spent. The unit's next run settles
    it in its ledger, a sibling counts it in full meanwhile, and `more budget` on a cancelled job never settles below
    it. Before,
    it was an unknown spend that only an owner's figure, possibly too low, could clear.
  - **A run's metered spend is not lost to a read error.** The run writes the ledger it holds in memory when it ends,
    so a read error at that moment cannot lose the spend. If that write fails, the unit ends on a card and the old file
    keeps its reservation, which counts in full: the owner's `more budget` answer changes only the cap and leaves that
    reservation (and the spend in the file) in the ledger, so the unit's next run settles it at spent plus reserved. A run that is stopped before any engine call (the plan's cap, a sibling) also
    leaves a ledger.
  - **Atomic writes use a unique temp file.** `gt_job.py` wrote every JSON file through one shared temp name, so a
    cancel and a run writing `status.json` together could clobber each other. Each write now uses its own temp file in
    the same folder, then fsync and replace. `cancel` still takes no job lock, so it reaches a running unit; it stops
    the unit through its cancel flag.
  - **Known limit (not fixed): a sibling's job lock** was held for a moment by a liveness check. That check is gone
    now that a dead run is simply counted at spent plus reserved.
