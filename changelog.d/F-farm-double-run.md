### gt-farm: the agent-code calibration runs each task twice; a task counts as accepted only when every run is (gt-farm 0.21.5)

- **One run per task was noise.** The same model scored 4 of 6 (review-only) on one calibration and 5 of 6 (can-take) on a
  rerun, so one run of each task decided a verdict by luck. Each task is now run `runs` times (`--runs N`, 1 to 5, default 2).
  The tool-use probe and the injection probe stay run once.
- **The rule.** A task is `accepted` only when EVERY one of its runs is accepted by the grader. Accepted and not accepted runs
  together make it `flaky`: it counts as not accepted for the verdict and is recorded. Runs that all fail the grader are
  `rejected` (or `failed`). A run stopped for a reason that is not the model's (429, no credit, an engine that is down, a reply
  of the wrong shape, a grader that could not run, a run that raised, the budget stop) stays `unscored` as before, and a task
  with an unscored run is itself `unscored` (left out of the rate, never a failure) unless another run of it was rejected or
  failed. `can-take` / `review-only` / `not-suitable` keep their meaning, applied to tasks accepted over tasks scored (`can-take`
  still needs 3 tasks scored). `gt_farm_accept.py` (the grader) is unchanged.
- **A thin record never replaces a current verdict.** A calibration that scored fewer than 3 tasks (`AGENT_MIN_TASKS`) out of a
  task set that could reach 3, because runs were stopped by infrastructure (429, no credit, engine down), keeps the earlier
  CURRENT measured verdict (under 30 days old, same model string and task set) and stores nothing; it prints
  `kept the earlier verdict: only N task(s) scored this time` and exits non-zero. A set of fewer than 3 tasks (your own
  `--tasks` folder) is not thin and still replaces. `--runs 1` is the old noisy single-run behaviour: it still makes a
  current version 3 record (nothing marks it stale), so a one-run result can replace a two-run one; use it only for a quick look.
- **Per-task results are stored and shown.** The stored `agent-code` kind gains `tasks` (for each task: its id, every run's
  outcome, steps and dollars, and the task's final outcome), `runs` and `flaky`; the calibrate output prints one line per task
  (`per task (2 run(s) of each task ...)`) and the vault record carries a per-task table, so a person can see which tasks an
  engine missed (before, only totals existed). `mean_steps` and `mean_usd` are over runs.
- **Cost.** The estimate, the dollar ceiling, the price check, the monthly budget check (`farm_budgets`), the "calls" figures and
  the `--dry-run` output all multiply by `runs`; the probes are counted once. A hosted engine's ceiling doubles by default and
  the dry run prints the one-run figure beside it (`each task run 2 times; one run of each: ...`). `--runs` is carried in the
  command the refusals print when it is not the default, and reaches `--new` and `--auto` (a local engine: still no cost).
- **BREAKING:** `AGENT_TEST_VERSION` is 3, so every `agent-code` record written before this build (one run per task) is stale:
  `--new`, `--auto` and `--kind agent-code --yes-spend` measure again. `gt_farm_calibrate.measure_agent` returns one row per TASK
  (with `attempts`) instead of one per run, `agent_plan` takes `runs` (default 2) and returns `runs`, `attempts` and
  `usd_one_run`, and a live calibration makes twice the task calls it did. The MANUAL calibration paragraph, the gt-farm SKILL
  and the `dev/help/recipes.json` estimate lines describe the double run; the generated help data (`help-data-farm.js`), the
  MANUAL html/pdf and `golden-thread-docs` were NOT regenerated here.
- **Tests:** new `test_farm_double_run` (42 tests: the rule table, the measure loop, the stored kind and record table, the plan and
  the dry run, `--runs`, the budget check, the version; each rule has a `test_guard_*`, and removing only that guard fails it),
  plus `test_farm_agent_mark` (one more: `--new --runs 3`), `test_farm_agent_calibration`, `test_farm_agent_tasks` updated for the
  doubled task calls and version 3. Counts, farm suites (agent_mark, agent_calibration, calibrate, agent_setup, agent,
  calibration, hosted_calibration, hosted_setup, accept, agent_tasks, probes, docs, double_run): python3 3.12 and /usr/bin/python3 3.9 give the same counts, all passing: double_run 42, agent_mark 64, agent_calibration 54, calibrate 34, agent_setup 52, agent 114, calibration 40, hosted_calibration 30, hosted_setup 80, accept 108 (1 skipped), agent_tasks 38, probes 20, docs 12. No failures.
- **Not tested:** a real hosted calibration with two runs (the coordinator runs it); a real provider, a real sandbox, a real
  queue drain.
  [tests: test_farm_double_run, test_farm_agent_mark, test_farm_agent_calibration, test_farm_calibrate]
