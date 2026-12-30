- **A DART grade says whose fault a failure was** (E1). `grades.jsonl` lines carry `fault` (`engine`, `brief`,
  `sandbox` or `design`, on a failed attempt only), `level` (the request's data level; L2 when it had none) and
  `strength` (the engine's, when its row has one). Every grade is kept; only passes and engine faults count towards an
  engine's record, one per job, run and engine (a pass if any attempt passed), so retries cannot put an engine out. A line written before this has no `fault` and counts as the engine's.
