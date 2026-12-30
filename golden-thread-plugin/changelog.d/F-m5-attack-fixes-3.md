- **Fixed: the third M5 attack round** (findings M1, M2, L1-L6):
  - **BREAKING: workflow `run` steps can no longer call `gt_job.py answer` or `gt_job.py cancel`.** A run step puts
    `{{steps.X.output}}` into its arguments, so a farm step followed by `run gt_job.py answer 7 {{...}}` recorded
    engine text as the owner's answer, `more budget <usd>` included. The step passed the format check and ran with no
    prompt. Both verbs are now off the `gt_job.py` list. A workflow can still add a job and read its status or
    result. Only the owner answers, through the console, which asks first.
  - **The plan's own unit entry is the unit.** When a job folder holds `plan.json`, the job runs the plan's entry for
    the id that `unit.json` names. Nothing else in `unit.json` is read. Before, `unit.json` brought its own
    `budget_usd`, `allow_remote`, `ladder` and `accept_cmd`. A unit could spend 0.9 against a plan entry capped at 0.5
    and send its packet to a hosted engine.
  - **A plan is identified by its content, not its bytes.** Sibling jobs count as one plan when their `plan.json`
    files hold the same canonical JSON. A re-indented or re-ordered copy is no longer a separate plan with its own
    budget.
  - **A cancelled unit can no longer block its plan for good.** A cancelled sibling with an unknown spend, or with a
    reservation left by a run that died, blocked every other unit of the plan, and nothing could clear it. The card
    now names the blocking job. The owner settles it with `gt_job.py answer <id> "more budget <usd>"` on that
    cancelled job: the figure is what the plan counts it as having spent, never less than what its ledger knows. The
    job stays cancelled. A running sibling counts as dead when no process holds its run lock. That lock is the
    operating system's own, so a killed run releases it.
  - **Very large numbers are refused, not a crash.** `gt_plan.py` refuses a budget above 10,000,000 USD and a
    `max_minutes` above 1,000,000 (P_FIELD). A spend of 10**400 in a ledger or an engine reply now counts as unknown.
    Before, such an integer raised OverflowError and left the job queued with no card.
  - **No reservation is left after a refused state change.** The job's state changes come before the spend
    reservation, so an illegal transition no longer leaves `running: true` in the ledger.
  - **An unreadable `spend.json` stays a stop.** `more budget` refuses rather than start the spend again at 0. A run
    never writes over an unreadable ledger. `gt_job.py doctor` names the job. When the job is stuck under the job
    lock with `running` set, `more budget <usd>` now also clears that dead run's reservation.
  - **The card offers `more budget <usd>`** in place of a bare `more budget` option, which did nothing.
  - Other routes checked for engine text that could become an owner answer or a budget figure. The orchestrator
    preset asks before every `answer` (round 2). `gt_review_loop.py` has no `answer` verb on the workflow list. Still
    open, none of them a job answer: `gt_job.py new` (engine text can become a new job's brief, and a brief that
    starts with `?` raises an owner question), `gt_handoff_status.py mark` (engine text can go into `--reason`, and a
    step can set a handoff's status), and `gt_write_queue.py` (engine text queued as a vault write, by design).
- Tests: test_gt_job_unit.py 38 (13 new or extended), test_gt_plan.py 37 (1 new), test_gt_chain.py 26 (1 new),
  test_gt_worker.py 42 (1 new), test_workflow_format.py 103 (1 new), plus test_gt_job.py, test_gt_ui_session.py,
  test_gt_ui_session_gtjob_rule.py, test_gt_worker_build.py, test_gt_roles.py, test_gt_worker_farm_engine.py,
  test_workflow_pool_role.py, test_farm_engine.py, test_workflow_run.py, test_workflow_author.py,
  test_workflow_catalog_wiring.py and test_workflow_catalog.py, all unchanged. Every file passes on Python 3.12 when
  run alone. One test runs two real processes against the per-plan lock; they wait on a file barrier and no signal
  is sent. Mutations: one removal per protection, run on a copy of the tree.
