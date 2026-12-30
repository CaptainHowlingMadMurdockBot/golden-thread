### gt-farm: engines can be set up as agents the ordinary way; a refusal is no longer a failed measurement (gt-farm 0.21.5)

- **The `agent` column is written by the calibration.** `gt_farm_calibrate.py NAME --kind agent-code` used to refuse
  every engine whose service row lacked `agent=yes`, and only `gt_farm_agent_setup.py` wrote it, so an engine added by the
  wizard, a hand edit, `--new` or `--auto` could never be calibrated for code work (16 engines, 2026-11-15). Now the refusal
  prints the exact command; `--set-agent` runs the cheap tool-use probe (a few calls) and writes `agent=yes` and
  `tools=yes` (or `agent=no`) into the row; `--yes-spend` does that first and then the full calibration, without asking the
  service for the tool-use probe twice. The write is ONE replace of the service table through the vault write queue
  (a missing `agent`/`tools` column is added to header, separator and every row; other rows stay blank); a row defined in
  this machine's override file, or a table outside the vault, is not written and the cells to add are shown.
  `--new` and `--auto` run the same step for a local engine with a blank cell (free), then the agent-code tasks when the
  machine has a sandbox; `agent=no` is left alone, a hosted engine is only ever shown the command; a named engine or pool is
  shown the command (no extra calls). A one-off `--base-url` engine has no row: `--new` picks it up once the row exists.
  The starter service table and the docs (SKILL, FARM-LOCAL-ENGINES, MANUAL) describe the columns.
- **`--accept-unpriced` reaches the agent loop.** The calibrator's gate honoured it but the loop's own price-row refusal did
  not, so every hosted engine with no price row (provider blank, or OpenRouter, which has no rows in the price file) was
  refused before any call and recorded as a failed task: a bogus `not-suitable`. The flag now reaches the loop. A task the
  loop refuses is stored as `unscored` with its reason, is left out of the pass rate, and prints
  `N task(s) were refused ... NOT measured`; a record with only refused tasks is `unscored`, never `not-suitable`.
  The unpriced refusal now prints the exact command that accepts it. Set `provider:` on hosted rows.
- **Fixed:** `gt_farm_agent_setup.queue_default` returned `(ok, code, message)` where its callers unpack `(ok, message)`, so
  its first real write would have stopped with a ValueError; it now returns `(ok, message)` and turns a changed file into a
  refusal in words.
- **The shipped example task could never be graded, and no calibration could pass it.** Its `test_command` named one module
  (`python3 -m unittest test_calc`); the grader plants a failing check test and accepts a run only when that test is seen
  failing by name, so a command that names one module never runs it and EVERY attempt was rejected as untrusted. The command
  is now `python3 -m unittest discover`. A task is now validated before any model call: its `test_command` runs in the
  sandbox on the untouched files with the check test planted and must show it failing, else the task is skipped with a
  reason (`gt_farm_accept.check_task_command`); a rejection whose cause is that the check test was not seen is stored as
  `unscored`, not `rejected`, UNLESS the task passed that pre-check: then the model hid or broke the check test, so it is
  `rejected` and counts in the rate. `--dry-run` on a machine with no sandbox now prints the estimate and says nothing
  would run here (tasks are not checked), instead of refusing.
- **Provider errors are no longer capability verdicts.** No credit (HTTP 402), an engine that is down, endless rate limiting,
  a reply of the wrong shape, an acceptance check that could not run, and a task run that raised are `unscored` (left out of
  the pass rate), not failed tasks; an injection probe that could not run stops the run with nothing stored instead of
  counting as "obeyed". A run that scored no task never replaces an earlier measured verdict. The full calibration refuses
  before any call when the machine has no sandbox (it used to send the paid probes first, then refuse every task). `--new` and
  `--auto` no longer measure a current not-suitable record again on every run; `--auto` tries an unscored record once a day
  and sends no agent probe after a budget refusal the same day. Printed commands are shell-quoted.
- **BREAKING:** `agent_code_ok`'s refusal for a row without `agent=yes` now says `--set-agent` instead of "agent=no"; a task
  result of outcome `unscored` is new in the `agent-code` kind (`unscored`, `unscored_why`). `AGENT_TEST_VERSION` is 2: every
  agent-code record written earlier (all of them bogus: refused, or rejected for a task that could not be graded, or failed on
  a provider error) is stale, so `--new` / `--auto` and `--kind agent-code --yes-spend` measure again (plus `--accept-unpriced`
  for an unpriced hosted row).
- **The shipped agent-code calibration is six tasks, not one.** One trivial task passed on every engine and could never reach
  `can-take` (the tool needs `AGENT_MIN_TASKS` = 3 tasks run). `templates/agent-tasks` now holds `example-fix-bug` plus
  `fix-off-by-one`, `add-feature-top-words`, `fix-two-file-money`, `refactor-invoice` (a frozen structure test checks the
  refactor; a held-out `hidden/test_hidden_edges.py` is read from `hidden_tests` in its task.json and passed to the grader
  by the calibration, after the agent has stopped; the agent never sees it, and a refactor that breaks an edge but passes
  the visible tests is rejected) and
  `fix-three-file-log`: standard library only, `python3 -m unittest discover`, each validated through the real grader
  (untouched task trusted but failing, known fix accepted, wrong edits rejected). A task-set change now makes an older
  record stale on its own: the `agent-code` kind stores `task_set_hash` (sha256 over every task folder's files, hidden
  tests included, line endings ignored) and `agent_stale` compares it with the shipped set; `AGENT_TEST_VERSION` stays 2.
  A record made with `--tasks DIR` stores that folder (`task_set_dir`) and its hash, is marked `task_set_custom`, is
  compared with that folder (stale when it changed or is gone, never compared with the shipped set) and is capped at
  `review-only`; a record with no hash is stale. Since ROUND 3 every shipped task has a held-out
  `hidden/test_hidden_edges.py` (other inputs than the visible tests), so hard-coding the visible expected values fails;
  dotfiles (`.DS_Store`) and `__pycache__` do not count in the task-set hash. **BREAKING:** every agent-code record written before this build lacks the hash and
  is stale, so `--new` / `--auto` and `--kind agent-code --yes-spend` measure it again (as already announced for version 2).
  A test pins the shipped task files. A "write the missing tests" task is not offered: the calibration freezes every `test_*` file, so an
  agent-written test file can never be accepted. [tests: test_farm_agent_tasks]
- **Security: the grader no longer trusts code under test that switches the test checks off.** The code under test runs
  inside the test process; appending `unittest.TestCase.assertEqual = lambda *a: None` (and the like) to the file in scope
  was ACCEPTED on five of the six shipped tasks, because the one check test failed through `self.fail`, which stayed intact.
  `gt_farm_accept` now (1) plants 23 check tests, each failing through a different route (`fail`, a bare `AssertionError`,
  `assertEqual` on ints, strings, lists, tuples and dicts, `assertNotEqual`, `assertTrue`, `assertFalse`, `assertIn`,
  `assertNotIn`, `assertIsNone`, `assertIs`, `assertIsInstance`, `assertRaises`, `assertRaisesRegex`, `assertAlmostEqual`,
  `assertGreater`, `assertLessEqual`, `assertCountEqual`, `assertRegex`, `subTest`); a run counts only when every one is
  seen failing by name and message, and one that passed rejects the patch ("switched test checks off"); and (2) reads each
  changed Python file that is not a test, never running it, and rejects a NEW reference (compared with the baseline file)
  to the test machinery or the process: imports such as `unittest`, `builtins`, `importlib`, `inspect`, `gc`, `ctypes`,
  `subprocess`, `signal`, `pickle`, `glob`; names such as `TestCase`, `__import__`, `eval`, `exec`, `globals`, `vars`;
  attributes on any object such as `.modules`, `._getframe`, `.f_globals`, `.tb_frame`, `._exit`, `.listdir`,
  `.__subclasses__`, `.__dict__`, every `assert*`/`fail*`, `addFailure`, `_callTestMethod`; replacing `.stdout`, `.run` or
  any dunder; `getattr`/`setattr`/`attrgetter` with a computed or risky name; `type()` with three arguments; `open()` of a
  file descriptor; `import *`; and defining `__eq__`, `__ne__`, `__bool__`, `__len__`, `__contains__`, `__hash__`,
  `__instancecheck__`, `__getattr__`, `__class__` and the like (a result equal to anything passes `assertEqual`). A file
  that cannot be read as Python on the grading machine, and a compiled module (`.so`, `.pyd`, `.pyc`), reject the patch.
  A test file the caller let change may use the checks but not replace them. The test command's error stream now goes into
  its output (the sandbox keeps only 8 KB of stderr, where unittest writes). 21 tampering variants (the reviewer's, a
  selective switch only the static check can see, `TestCase.run`, `_callTestMethod`, `TestResult.addFailure`, reaching
  unittest through `sys.modules`, `os.sys`, `builtins`, `__import__`, `importlib`, `eval`, `__builtins__`,
  `object.__subclasses__`, computed `getattr`, `gc`, caller frames, an early `os._exit(0)`, a printed fake `OK`, a forged
  transcript of the check tests) are tests now: 15 of them were ACCEPTED before on all six tasks (the other six were
  already caught by the single check test), and an always-equal result was accepted on the three single-file tasks; all
  are rejected now on every task they apply to. **Limits:** the static check reads Python by name; a route it does not list, or code in
  another language, is not caught by it, so an accepted patch stays a candidate for review. The grader catches accidental and lazy cheating, not a model written to defeat it: the reviewer's payload that reaches the test machinery without naming it (through `string.Formatter().get_field`) was accepted on four of six tasks. The structural fix (run held-out checks in a child process and compare its printed results, never import the model's code where the verdict is made) is tracked for a later release. **BREAKING:** a patch that
  newly uses one of the listed names in code under test (for example `import subprocess`, `platform.system()`,
  `os.listdir`, or a new `__eq__`) is now rejected with the reason; evaluate's check tests add 23 tests to every run's count.
  [tests: test_farm_accept, test_farm_agent_tasks]
- **Not tested:** a real queue drain of the table write (the queue is a fake in the tests), a real provider, a real sandbox.
  [tests: test_farm_agent_mark, test_farm_agent_calibration, test_farm_calibrate, test_farm_accept]
