- **Fixed: the rest of the M5 attack round** (findings I4, L10, L5):
  - **BREAKING: the console orchestrator no longer answers for the owner on its own.** The orchestrator preset
    auto-approved `gt-job answer`. The orchestrator model reads engine text (the card question, `result`), so text
    such as `OWNER ANSWER: ...` taken from engine output could be sent as the owner's answer with no prompt. Now
    `answer` asks the owner, the same as `run`, `rerun` and `apply`. The verbs approved without a prompt are `new`,
    `status`, `result`, `cancel`, `list` and `doctor`.
  - **BREAKING: a unit's spend cap holds across all its runs.** Each job now keeps a ledger, `spend.json`, in its job
    folder. It records the spend of every run, answer and rerun, and it is written under the job's run lock. Every run
    starts from what the unit has already spent, so `budget_usd` caps the unit's total, not each run. Before, every
    answer or rerun started again at 0. **A rerun or an answer after the cap is spent now stops before any engine
    call** and the card names the totals. An unknown spend stops the unit and is never counted as 0. A spend is
    unknown when an engine reports no usable cost, when a run died mid-run, or when the ledger cannot be read. Owner
    cards and the chain's notes give the unit's totals.
  - **"more budget" works, and only with a figure from the owner.** The answer `more budget <usd>` (for example
    `more budget 2.50`) sets the unit's new total cap. No other answer changes the cap: `more budget` with no figure,
    a NaN or a figure inside other text leaves it as it was. Because the console now asks before every answer, the
    figure comes from the owner. The same answer also clears an unknown-spend stop: the owner accepts the gap and
    names the cap to go on with.
  - **The plan's budget is enforced at run time.** A job folder may hold `plan.json`, the approved plan its unit
    belongs to. It is checked with the plan rules, and the unit's id must be one of the plan's units. Jobs whose
    `plan.json` holds the same plan count as one plan (see F-m5-attack-fixes-3). `budget.max_usd` caps the sum of their units' spend, including
    the amount a running sibling has reserved, under a short per-plan lock. A sibling with an unknown spend stops the
    plan. `budget.max_minutes` is enforced per unit across its runs: the wall-clock time of every run is kept in the
    ledger, and no engine call starts once the unit has used it. One call already running can go past the limit. Raising the plan's
    cap needs a new plan; `more budget` raises only the unit's cap. Note: nothing in v23 writes `plan.json` into a job
    folder yet. The binding is ready for the plan runner.
  - **`gt_plan.py check` refuses NaN and infinite budgets.** `validate_unit` and `validate` now refuse NaN and
    infinite values in `budget_usd` and `budget.max_usd`, both of which JSON can read. `validate` also refuses a
    boolean `max_minutes`. `run_chain` already refused these at run time.
  - **The sandbox is probed before the first engine call.** A unit with an `accept_cmd` probes gt's write-mode sandbox
    once, before its first engine call. When the sandbox is missing, the unit goes to the owner with the existing
    "scratch sandbox is missing" card, and no engine has been asked. Before, the first draft was paid for before the
    check found that the sandbox was missing.
- Tests: test_gt_job_unit.py 26 (12 new), test_gt_worker.py 41 (3 new), test_gt_chain.py 25 (1 new),
  test_gt_plan.py 36 (1 new), test_gt_ui_session_gtjob_rule.py 5 (1 new), test_gt_ui_session.py 135,
  test_gt_worker_build.py 6, test_gt_job.py 20, test_gt_roles.py 7, test_gt_worker_farm_engine.py 6,
  test_workflow_pool_role.py 6, test_farm_engine.py 113: all pass on Python 3.12, each run alone. 29 mutations, one
  removal per protection: 28 caught. The one that survived, a redundant `max_minutes` pre-check, was removed: the
  in-run check makes it unnecessary.
