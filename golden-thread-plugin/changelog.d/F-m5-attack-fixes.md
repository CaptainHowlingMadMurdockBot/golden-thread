- **Fixed: the M5 worker, chain and job store, after an independent attack round** (findings M1, M2, L1, L2, L5-L9, L12):
  - **BREAKING: unit.json is held to the plan's unit rules.** `gt_job.py run` checks a job's unit.json with the
    same unit rules `gt_plan.py check` uses (new `gt_plan.validate_unit`) before any engine call: role, kind,
    depends_on, chain shape, retry_limit, budget_usd and `accept` are required, and an unknown key is refused (the
    plan check now reports unknown unit keys too, as `P_UNIT_KEY`; the worker's own `acceptance`, `accept_cmd`,
    `allow_remote` and `routing_log` are known). A unit whose `accept.check` is `tests` or `script` and that has no
    `accept_cmd` is refused (`P_ACCEPT_CMD`): before, the check was never run and the reviewer alone passed it. A
    refused unit.json goes to the owner with the reason on the card. A unit.json written for 0.23.0 previews that
    lacks these fields must add them.
  - **A send that raises is charged, never free.** When an engine call raises (a timeout after the provider billed,
    a lost reply), the call is charged that engine's reserve price, the most it could have cost; with no price the
    spend is unknown and the unit stops. A reviewer error that carries no spend is unknown, not 0. The chain now adds
    the spend an engine error carries to the unit's total (it dropped it before). A unit can no longer pass its
    `budget_usd` by having an engine fail after billing.
  - **Untrusted text stays in its frame.** Engine output quoted to a reviewer is JSON with every non-ASCII character
    escaped, so U+2028, U+2029 and U+0085 (line breaks to many readers) cannot split the data out of its line.
  - **The scratch folder is removed inside the sandbox.** After the acceptance check, the scratch folder is deleted
    with `gt_sandbox_launch.remove_walled`, so a folder chain too deep for `shutil.rmtree`, a FIFO or a link written
    there by sandboxed code no longer crashes or misleads the cleanup.
  - **No sandbox: straight to the owner.** When the acceptance command cannot run because no scratch sandbox is
    usable, the unit goes to the owner at once with a card that says the sandbox is missing. Before, the chain
    retried, climbed and asked reviewers, every call paid for, on a check that could never run.
  - **Maker and reviewer are compared by model.** A reviewer never runs the model that drafted the unit, even under
    another engine id, and a climb never reruns a model that drafted at a lower rung (a rung whose only engine runs
    that model is refused and the unit goes to the owner).
  - **Private means host-tested local.** A private unit (no `allow_remote: true`) goes only to an engine that the
    farm's service table marks `local: yes` AND whose host gt_farm_send finds on this machine's network (the flag
    `farm_price` already loads). The environment file's own `privacy` field no longer suffices. With no farm table,
    nothing counts as local and a private unit is refused rather than sent.
  - **Cancel stops a running unit.** `gt_job.py cancel` now also leaves a `cancel` flag in the job folder; a running
    unit stops before its next engine call, writes no owner card, and the job ends `cancelled` whatever the run had
    in memory.
  - **One run per job.** `run`, `rerun` and `answer` hold a per-job lock (`.run.lock`, the OS's flock, freed when the
    process ends). A second run, or an answer, while a run holds it is refused at once ("already running"), so two
    runs never execute together and an answer is never overwritten by the run's status write. `cancel` takes no lock.
- Tests: test_gt_worker.py 38 (12 new), test_gt_chain.py 24 (2 new), test_gt_worker_build.py 6 (1 new),
  test_gt_job_unit.py 14 (4 new), test_gt_plan.py 35 (4 new), test_gt_worker_farm_engine.py 6 (1 new),
  test_gt_job.py 20, test_gt_roles.py 7, test_workflow_pool_role.py 6, test_farm_engine.py 113: all pass on
  Python 3.12. 29 mutations over the fixes (verdict prefix match, last-line verdict, viability prefix and last line
  among them): every one caught.
