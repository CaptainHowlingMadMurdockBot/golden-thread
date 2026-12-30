- **Changed (security, P5 N2; owner ruling 2026-11-21): a job still under the old `com.markethaven.gt-*` label moves to
  `io.goldenthread.gt-*` again, but only through the same gated install a typed `install <job>` uses.** Since 0.20.1,
  `migrate-labels` (install.sh runs it, and `reconcile` first) registered whatever `ProgramArguments` an old plist held
  -- a plist in `~/Library/LaunchAgents` is a folder any process of your account can write -- with no person at a
  terminal and no check of the interpreter. The fix-pass of this release stopped registering anything from an old-label
  file; migration is now back, behind the gate: the job is installed through `install` itself (the recorded interpreter
  and its `interp_problem` check, then your yes at a terminal: the typed code, or gt unlock's step-up), and only after a
  successful install is the old label removed. What the new job runs and when comes from gt's own job table for the
  job NAME (and, for `daily`, the vault in `vault-config.json`, which the question names); nothing is read from the old
  file's contents -- it only says that an old label is present. With nobody at a terminal nothing is registered, and the
  exact command for your own terminal is printed. Decided by the job:
  - `lint-weekly`, `reminder`: moved from the table.
  - `daily`: moved with the vault from `vault-config.json` and the default time. The repos the old job counted as work
    and a changed time are not carried over; the output prints the `install daily --vault ... --repo PATH ...` that sets them.
    With no vault in the config it is named, not moved.
  - `sweep`: named, not moved (it needs the tree it sweeps, which only the old file would name); the command is printed.
  - a file under the old label for a job gt does not have, or one whose content gt does not recognise (not a plist, or
    another label), is left alone and named; delete it yourself if it is not yours.
  - an old label left beside a job already installed under the new one is still removed (that only takes a job away).
  A sandbox or another home never moves one. A machine coming from 0.20.0 or earlier converges with one install run
  at your terminal: it asks once per old-label job.
- Tests: test_gt_schedule 42 (was 33), test_schedule_presence_gate 44 (was 41), test_schedule_linux 17 (was 14),
  test_schedule_task_scheduler 17 (was 16): the hostile-plist cases (a planted `ProgramArguments`, with a person and
  without one, on macOS, systemd, cron and Task Scheduler) fail on code that registers from the old file.
