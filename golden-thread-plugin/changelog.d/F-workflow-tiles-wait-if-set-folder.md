### gt-workflow: four new tiles: wait, if, set and folder

- **New: `wait`.** A step that waits a set number of seconds (`seconds`, 1 to 3600) before the next step. The run
  sleeps in its own process, so no timer or background job is left behind. All the waits of one workflow together may
  be at most 3600 seconds (a loop counts every pass). A run every 15, 30 or 60 minutes may wait 600 seconds in all, so
  it ends well before the next one starts. In the workflow view it is a script step drawn as a clock.
- **New: `if`.** A visible branch: a `condition` (the same words as `when`: equals, exists, not, all, any), a `then`
  list of steps and an optional `else` list. Nothing new decides at run time: the if is expanded, like a loop, into its
  steps, each then step carrying the condition and each else step its opposite, joined with the step's own `when`. The
  ids stay as written, so a later step can read a branch step's result (use `exists`, because the other branch's
  steps do not run). The condition may read only inputs and the steps before the if. An if cannot hold a loop, a
  workflow step, a shell step or a security step. A write (LOTR or folder) may stand in an if: its approval binds its
  `when`, and so the condition and the branch it stands in; it may hold an if, at most three deep; it cannot stand in
  a loop.
  The editor page edits the condition with the same rows as a `when` and shows the branch steps; the view draws a
  diamond with its two arms side by side and outlines the arm that ran last time.
- **New: `set`.** Make one text value from earlier results with no code: `op` is one of text, json_path (`path` like
  `items.0.title`), join (`sep`), count, first, last, lower, upper,
  trim or date (`from` is today, tomorrow, yesterday, a date or a time; `days` moves it; `format` shows it, the
  weekday and month names always in English). Later steps read it as `{{steps.ID.output.value}}`: the existing
  reference form, so every rule that already follows step references (approval binding, the farm-answer rule, a write
  fed by an earlier step waiting every run) covers it with no new path. A result may be at most 4000 characters, and
  what an op reads at most 65536. json_path and join work only on a list or object reached through one whole
  `{{steps.ID.output...}}` reference; a text is never read as JSON (count, first and last read a text's lines). An
  error inside a set step is always a plain failure of that step, so its `on_fail` holds and the run never stays
  "running".
- **New: `folder`.** Each workflow has its own folder, `workflow-data/NAME` under the workflow home
  (`~/.claude/golden-thread/workflow/`), folders 0700 and files 0600. `action: list` returns the names, types, sizes
  and modification times of one folder level (at most 500 entries); it is a read and runs on its own, in an interval
  run too. `action: write` and `action: append` write a text file there, and are writes exactly like a LOTR write: one
  waits for you on every run, showing the whole path and the whole text, until you approve it at your terminal
  (`gt_workflow.py approve NAME STEP`). The approval binds every field of the step but its title (action, path, text,
  its when, an if's condition, its policy) and the inputs it reads, by its hash, so any change voids it. A write whose
  path or text comes from an earlier step waits every run. A folder write never runs in an interval run, never in a
  loop, and a local engine's answer cannot decide one. The `path` is relative: plain parts (letters, digits, `.`, `_`
  and `-`; no space, since Windows drops a space before the extension and `con .txt` is the device) joined by `/`, no `..`, no
  empty part, no backslash, no colon (so no drive letter or stream), no control character or NUL, not starting at `/`
  or `~`, no Windows device name, at most 200 characters and 8 deep; it is checked when saved and again after its
  references are filled in. A link is never followed and a file that has a second name (a hard link) is never
  written. Caps: 64 KB a write, 1 MB a file, 20 MB and 1000 entries for the whole folder (the entry count includes
  the folders a write makes on the way, and the byte count walks every folder). Text that looks like a credential is
  refused, when saved and again at run time.
- **BREAKING: a step derived from a farm answer cannot carry `on_fail: fallback:STEP`.** That is a farm step, or any
  step that reads a farm step's output or status, directly or through another step (a `set` included). Whether such a
  step fails is the engine's answer, and a fallback passes over every step between, so a local engine could decide
  whether a write, a consent op or a `you` step is reached. `check` now refuses it; give the step stop, retry:N or
  continue (skip and bubble also never jump). A saved workflow that has one fails `check` and does not run until it is
  changed.
- **BREAKING: a LOTR write's approval binds every field of the step but its id and title, its `when` included.**
  Before, it bound the connection, op and arguments only, so negating its `when`, or moving it to the other branch of
  an `if` (or changing either inside a called workflow), kept it approved. Now it binds as a folder write does. Every
  existing approval of a LOTR write that carries any field besides its op (a `when`, an `on_fail`, a `select`, a
  timeout) is void: `approve` it again. An approval of a write holding only its connection, op, arguments and zone
  is unchanged.
- **BREAKING: `gt_file_read.py` (and `gt_git_read.py`, which shares its rule) never reads a workflow run folder
  (`runs/` under the workflow home) or a workflow's own folder (`workflow-data/`)**, under the default workflow home
  or `GT_WORKFLOW_HOME`, in any letter case. A run folder holds every step's saved output, a farm answer among them;
  a run step reading `{{run.dir}}/STEP.json` handed a farm answer past the farm-answer rule, which follows references.
  Other folders under the workflow home (`fetched/` included) stay readable. Read a step's result with
  `{{steps.STEP.output...}}`.
- **BREAKING: the farm-answer rule goes by position (the phase rule).** A local engine's answer may fill references
  and choose among declared branches; it never decides whether you are asked, a write is made or a change is run.
  Until now `check` followed the answer from step to step, and each review found one more way round (a fallback, the
  run folder, a vault file a later step read back). Now nothing is followed. From the workflow's first farm step on,
  every step counts as derived from a farm answer, whatever it reads. Four kinds stay clean after a farm step: a `you`
  step (your own answer) and, when every step they refer to is clean, a `set`, a `gt_test_run.py` step without
  `--host` (the test file you named decides, in a box that reads no run folder) and an escalation loop's own
  position step. What `check` now refuses:
  - **BREAKING: a `when` (an `if`, a loop's `until`, a conditional workflow step) on a step that acts may read only
    inputs and clean steps.** A step that acts is a `you` step, a LOTR write or consent op, a folder write, a shell
    step, or a `run` step whose script is not a read. Before, only a step that named a farm step (or a step that
    did) was refused; a `run` step, a LOTR read, a folder list, a `claude` or `agent` step that named none could
    gate one after a farm step. Move the read before the first farm step, or ask with a `you` step and gate on the
    answer.
  - **BREAKING: a `run` step that changes things counts as a write.** `gt_write_queue.py`, `gt_task.py add`,
    `gt_host_read.py put` and `fetch`, `gt_handoff.py`, `gt_broker.py drain`, `gt_review_loop.py`, `gt_test_run.py`,
    `gt_session.py` (but check and list), `gt_sandbox_copy.py` (but diff), `gt_job.py handoff`,
    `gt_workflow_catalog.py refresh`, and any script with no effect listed: after a farm step it takes no derived
    `when` and its arguments name no derived step. Before, such a step ran unasked, gated by a farm answer or carrying
    one. A sub-command given as a reference never counts as a read.
  - **BREAKING: a derived step takes no `stop_when` with `stop: pause`** (a checkpoint asked only when the engine's
    answer says so); use `stop: error`. The `on_fail: fallback:STEP` ban now covers every step after a farm step,
    not only one that names it. stop, bubble, skip, continue and retry:N stay allowed: ending or parking the run on
    a failure is never refused.
  - **BREAKING: a workflow with a write (approved or not) or a `run` step that changes things after a farm step
    cannot be scheduled**, and a scheduled run of one refuses to start. A failed step ends the run, so with nobody
    there the engine's answer would decide whether the change is made. A run you start yourself is unchanged.
  - **Changed (looser): what a `you` step answered is your own**, so it may gate a later step and fill a `run` step's
    arguments even when its message showed a farm answer. Before, such a `you` step counted as derived.
  - A folder step's `path` still may not come from a derived step. A LOTR or folder write whose arguments or text
    come from an earlier step still waits for you every run, showing the values. Approvals and their hashes are
    unchanged.
  No shipped starter changed: `build-item` and `build-with-escalation` keep their farm draft before the test loop
  because the test runner's verdict is clean (without that, `check` would refuse both).
- **BREAKING: a `run` step may not name another run's folder or a workflow's own folder.** An argument (or the value
  after `=` in an option) that is an existing path inside `runs/` or `workflow-data/` under the workflow home, or a
  folder that holds one of them (the workflow home, `~/.claude`, your home folder), fails the step before the script
  starts, for every script on the list (`gt_validate_step.py`, `gt_scan.py`, `gt_check.py`, `gt_sandbox_copy.py`
  among them; links resolved, letter case ignored). This run's own folder (`{{run.dir}}`) may be named. A step before
  the first farm step is clean, so it must not be able to read another run's farm answer.
- **BREAKING: `gt_file_read.py` does not read a file that has more than one name (a hard link).** A run folder's
  file linked into an allowed folder would have been read under its other name.
- **BREAKING: step results are strict JSON.** `NaN`, `Infinity`, `-Infinity` and a number too large to hold (`1e999`)
  are refused in a farm reply, a gateway answer, a `run` step's JSON line and a result handed to `--complete`
  (which is then kept as text). A `NaN` confidence compared false with everything, so it passed `confidence_min`
  and a schema's `minimum` and `maximum`.
- **Changed: a result nested too deeply is a plain step failure.** A Claude or agent result handed to `--complete`,
  a farm reply, a gateway answer or a run step's JSON line nested more than 200 deep (or past the parser's own limit)
  is refused where it is read: the step fails and its `on_fail` holds (a farm reply goes to Claude like any reply that
  is not JSON). Before, it could leave the run "waiting" with a traceback.
- **Changed:** the editor palette has tiles for all four ("If… then… else", "Wait a while", "Make a value: …", "List
  this workflow's folder", "Save text to a file", "Add text to the end of a file"); `gt_workflow.py format`, the
  skill's step table, the README and the help text list them.
- **Changed:** `gt_ui.workflow_locked` (core) reads an if's branches, nested ifs included, as the module's
  `locked_parts` does, so the server's reading is never looser.
- **Changed:** `dev/mutate_tiles.py` copies the whole tree for its mutated runs (it linked most of it, so a test that
  wrote beside itself wrote into the real tree), and the module's pin on the low-level open counts every spelling
  (`_o = os.open`, `from os import open`, `getattr(os, "open")`, `posix.open`, `io.open`) and scans the copy named by
  `GT_WF_UNDER_TEST`; it now also counts the module handed about (`vars(os)`, `os.__dict__`, `sys.modules`,
  `globals()`, `attrgetter("open")(os)`) and an `__import__` or `import_module` whose name is not written out. The
  console's approval explanation reads `approval_fields` from the engine. The round-2 tests in
  `test_workflow_tiles_wait_if_set_folder` stood below the file's `unittest.main()` and did not run when the file
  was run directly; they do now.
  [tests: test_workflow_tiles_wait_if_set_folder, test_gt_ui_workflow_edit, test_workflow_module,
  test_gt_tool_scripts; mutation guard: dev/mutate_tiles.py]

**Known limits.**
- The phase rule trusts three things it cannot prove from the workflow: that a script listed as a read changes
  nothing, that a confined test run cannot see a run folder (run a workflow from a folder that does not hold the
  workflow home), and that a `you` step is answered by you. A step that fails still ends an attended run, so an
  answer that makes a derived step fail stops the steps after it; it cannot make one run.
- On Windows (no `dir_fd`), the folder step checks each part with `lstat` and refuses a link or junction before it
  opens it; a link swapped in between that check and the open is not caught there. On macOS and Linux every part is
  opened relative to the one above it with `O_NOFOLLOW`, so it is.
- The branch steps of an if are changed at the terminal (`gt_workflow.py edit`); the page edits the condition only.
  A section (`insert`) that holds an if does not re-prefix the branch step ids.
- A chain's steps copied in from another workflow write to the chain's own folder, not the called workflow's.
- A folder `list` of a workflow that has no folder yet makes `workflow-data/NAME` (0700, empty).
- A wait in a test-mode run really waits.
- **Not run for this entry:** no full-suite counts are claimed here; the release's own "How this release was tested"
  section carries them.
