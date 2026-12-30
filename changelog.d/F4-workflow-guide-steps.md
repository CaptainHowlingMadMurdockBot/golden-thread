### gt-workflow: guide step kinds and disabled imports (design-27 D10 package F4, first part)

- **Fail closed on unknown kinds.** `schedulable` and `unattended_ok` now refuse a `form`, `change`, `terminal` or
  `judge` step, any kind gt does not know, a step that is not an object, and a disabled workflow. Before, an unknown
  kind passed. [tests: test_workflow_forms]
- **New step kinds** `form`, `change`, `terminal`, `check`, `judge` and top keys `guide` and `disabled`. They are
  checked by gt core's `gt_form.py`, loaded from the installed hooks folder only; without it such a workflow does not
  check or run. [tests: test_workflow_forms]
- **Only `form` runs so far**: `run NAME --resume ID --fill STEP[=ANSWERS_FILE]`. Both routes end in your yes at your
  own terminal. `change`, `terminal`, `check` and `judge` steps wait, nothing is run and no result can be given for
  them. [tests: test_workflow_forms]
- **BREAKING: an import arrives disabled.** `import` no longer strips approvals or a schedule: it refuses them, and a
  `terminal` step. It never replaces a workflow, and `--force` is gone. [tests: test_workflow_forms,
  test_workflow_author, test_workflow_d8_review1, test_workflow_verdict_stops]
- **New `review NAME` and `enable NAME --sha HASH`.** `review` shows the whole file and its hash; `enable` asks you at
  your terminal and enables only those bytes. A disabled workflow is not run, approved, scheduled or called by another,
  and `edit` cannot change or drop the record. [tests: test_workflow_forms]
- **BREAKING**: `review` and `enable` are now reserved workflow names.
- **BREAKING: a workflow saved from a description arrives disabled** (`new NAME --from-description FILE --save`, the
  page's create route included), with why `prompt`. The same holds for `copy` and `new --from-workflow` of a starter that
  did not ship with gt. [tests: test_workflow_forms]
- **BREAKING: `run` takes only starters that shipped with gt**, both by name and with `--starter-file`; a folder named
  by `GT_WORKFLOW_STARTERS` is not run. [tests: test_workflow_forms]
- A chain is no longer copied with a disabled workflow pinned into it. [tests: test_workflow_forms]
- `enable` prints the whole review on your terminal before it asks, and refuses an import that gained a `terminal`
  step. The form engine is loaded from the account's home, never from `$HOME`. [tests: test_workflow_forms]
- gt-demo's workflow act follows: the drafted workflow is shown saved disabled, and the live run and the schedule gate
  use starters that ship with gt. [tests: test_demo_feature_acts]
- **Limit**: `disabled` stops an imported or drafted workflow from running by mistake. It is not a barrier against a
  session that rewrites an enabled workflow (`edit`, `insert`) or writes workflow files itself.
- Not built yet: `--answers`, `--ask`, form pins' "newer version" note, approvals bound to a form (AH2), `change`,
  `terminal`, `check` and `judge` execution, `import --file`.
