- **DART learns from real build results (gt-farm 0.21.5, opt-in per class).** A new file,
  `~/.claude/golden-thread/farm/grades.jsonl`, holds one grade per tested build attempt (engine row, model, job, run,
  attempt, pass or fail), written by the step program that applied the reply and ran the tests
  (`gt_farm_grades.record`). Calibration and the usage ledger never count there, and nothing older is imported. A
  `tests-pass` class whose `farm-ladder.tsv` row says `pick` `sampled` and has a `bar` of its own then picks its
  hosted engines by a sampled draw over each one's last 60 grades: a cautious start, never a worse chance than an
  ungraded engine before 10 grades, and an occasional open draw so an engine that is only down gets a turn. The first engine in
  order (band, then price per attempt over the draw) whose draw clears the bar takes the job: headroom and a partial
  `caps` figure no longer share the work among them (`caps` 0 still holds one back). Local engines are not graded and
  stay on the ladder. Every other class, and any table without the column, is picked as before. Grades are advice, not a security boundary: any process of this user can write them. A skewed record buys a worse or dearer coder tried first, and, by failing every other row (or by `exclude`), a choice of WHICH calibrated standing row gets the code without the held approval that naming an engine needs.
- New: `gt_farm_next.py report [--class C] [--bar B] [--data L] [--runs N] [--json]`: per class, today's ladder
  beside the sampled pick (who would take the work, how often each engine clears the bar, how often no farm engine
  would), with a warning when a class would be left without one or has no grade yet. It reads the service table and
  the calibration cache; the broker uses the signed rows and its own calibration judgement, so its picks can differ.
  Each sampled pick logs every engine's draw, and the caller's `exclude`.
- **Changed (approval):** for a class picked by sampling, a request that names its engine is ALWAYS held for the
  owner's approval, even when a draw would have named the same engine. Other classes are unchanged.
- **Opt a class in only once it has grades:** with none every hosted engine stays a newcomer. Under gt sandbox mode
  `gt_farm_grades.record` raises PermissionError (the farm folder is write-denied), so nothing is recorded there.
- Fixed: a damaged line in `grades.jsonl` is skipped (it stopped every pick of the class); a usage-ledger figure that
  is not a usable number (null, NaN, infinite) is ignored in every class.
- New: the broker's class route takes `exclude` (`submit REF --class C --exclude NAME`, at most 3): engines a job
  already tried, left out with every row of their models. Its answer now names the signed row's `model`.
- Tests: test_farm_grades.py (new); test_gt_farm_broker.py (exclusion); test_farm_override_nohold, _banner, _log
  (a sampled class is always held).
