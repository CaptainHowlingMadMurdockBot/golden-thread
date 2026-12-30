- **Added: the judge runner (`gt_judge.py`, design 27 D10 package FJ).** A workflow's or a guide's `judge` step asks
  a model only where judgement is needed, and the step always finishes without one: when no model answers, the
  person fills the step's own fallback form. `resolve_engine` is gt's one rule for which engine takes a judge or
  agent step: a run you start tries your local engine, then the live session (only for what you typed), then
  headless on your plan login; a run nobody is watching tries your local engine, then headless inside a run window,
  and never the live session. A hosted farm engine is asked only when the step lists it, `workflow_hosted_ok` is on
  and the scan is clean, and never for an every-N, event, then or wait start. Rungs climb from the local engine to
  sonnet, opus and fable (never haiku); three failed replies at one rung climb one rung, three at the top go to the
  form. Each reply is at most 64 KB, one JSON object, scanned for keys, masked before it is kept, and checked against
  the step's schema and its list of choices. The step's `cost_cap_usd` and the run's cap are checked before every
  attempt (a run can go over by at most one attempt), and every attempt is in the command journal before it starts
  (surface `judge`), with engine, rung, cost and billing when it ends.
- **Judge budgets and limits.** A run may only lower `judge_paid` and `judge_run_cap_usd`, never raise them, and the
  click (or the y) that lets a paid model answer counts for that one step. Every attempt is charged, including a live
  session's (its reported cost, else one base envelope's estimate); a reply or a list of choices holding a key shape,
  or the input and the choices over 16 KB together, never leaves; a reply nested more than 32 deep is a failed
  attempt. A state file resumes only a waiting attempt of the same run (run id and folder), and only when the current
  input renders exactly the same (type for type); its reply is used only if the run's settings, consent and caps
  allow the session at that moment. A finished state never answers for a new run. A state or run file with a link
  anywhere in its path is refused before anything runs; both are locked while a run reads and writes them, and
  written whole (a temp file, then a rename) or not at all. A number too large for a float counts as no number. The click
  counts for one step of one run. The run file keeps each step's spending, so a reset state file buys nothing, and an
  estimated cost is marked as one in the journal. The step's input is scanned again before every hosted attempt. The
  runner's folder is read as the runner reads it (`$BRIDGE_HOME`, and the default folder too).
- **Judge spending and files (review 4).** The run file is written before the state, and both are checked writable
  before anything can be spent, so a state file that cannot be written never loses what a run spent. Called without
  a run file, a judge asks nothing paid. A farm attempt writes its packet into a fresh private folder, and that
  exact file is what the scan reads and what is sent; a service table that names one engine twice is refused, and a
  row that says local is local only on a local address. A waiting state's journal row must be this run's and still
  open; a state the run drops closes its row. NaN or infinity in a judge's input is refused at the start. A state
  file over 256 KB, or holding a reason text longer than the runner writes, is refused before it is read further.
  A path with `..` in it is refused like a link, and every write checks its path again.
- **Changed:** `judge_paid`, `workflow_hosted_ok` and `judge_run_cap_usd` are now guarded settings. With gt unlock
  on, every change to them asks the unlock authority. With it off, turning one up (on, a larger cap) needs a person
  at a terminal, and lowering one needs nobody.
- **Judge files (review 5).** Before a paid attempt starts, the run file is written with that attempt's budget
  already charged (the real figure replaces it at the end), so a run file that stops taking writes never loses a
  charge; a session's reply is used only once its cost is in the run file. The state and run files are written as
  ASCII, so a reply holding a lone surrogate can never make a write fail; such text in a judge's input is refused at
  the start. A journal row with any finish record stays finished. An attempt's folder is removed when the attempt
  ends.
- **Judge steps never jam (review 6).** A state file whose waiting attempt is over (its journal row is finished,
  or older than the journal still keeps) starts the step again instead of refusing every later call; its reply is
  never used and what it cost stays in the run file. A reply given when nothing is waiting is not used, and the step
  asks again. A farm reply that is not one JSON object is a failed attempt, a deeply nested file is no file, and a
  judge run with no run folder removes its own folder when it ends.
- **Added: setting `workflow_hosted_ok`** (off by default): whether a judge step that lists farm-hosted may use a
  hosted farm engine.
- **Added: settings `judge_paid`** (`off` only your local engine; `ask`, the default, a click or a y before anything
  paid; `on`) **and `judge_run_cap_usd`** (0.05 to 1.00, default 0.25), the budget every judge step of one run shares.
- **Changed:** the farm step's engine call (scan, pick, calibrate, one send per engine) is now in core as
  `gt_judge.farm_try` / `farm_attempt`, so a judge's farm rungs use the farm step's own code; a test pins that it
  answers exactly as gt-workflow's call does (gt-workflow's farm step switches to it in package F4).
- **Not yet:** `headless` is reported unavailable until the gt-bridge runner takes a judge envelope's model and
  no-tools fields (package FJ-r); until then a judge that would need it falls back to the form. The caps use the
  $0.02 placeholder until FJ-r measures one judge envelope's base cost.
- **BREAKING: none.**
- Tests: test_gt_judge.py 161 on Python 3.12, all pass (re-run 2026-11-17; the Python 3.9 figure was 156 before round 6 and has not been re-run); FJ's mutation rows in
  dev/mutate_d10.py (M13, M14a, M14b, J1-J53, the reviews' K, E, G and J2N rows, P1-P36, J2Q1-J2Q15, J3a-J3w,
  R4b-R4z3, R5a-R5l): 198 mutations, every one caught on both.
