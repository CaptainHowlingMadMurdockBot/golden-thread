### The page's "Run this in a terminal" runs only the commands the pages offer

- **BREAKING (security, independent recheck R5 round 2): the run route is now an allowlist.** It used to refuse
  `gt_settings`, `gt_workflow` and `gt_terminal` commands by name and run any other `gt_*.py` in gt's scripts folders.
  Several of those run whatever command they are given (`gt_spill.py run`, `gt_metrics.py time`,
  `gt_sandbox_copy.py run`, `gt_owner_cmd.py hold`, and commands taken by `gt_unlock`, `gt_pipeline`, `gt_disposable`
  and `gt_validate_step`), so after one Touch ID the page could start any program. Now the server runs a command only
  when it matches, word for word, one of the commands in `gt_form.RUN_ROUTE`, written as the page's own fix boxes
  build them: `gt_settings.py set NAME VALUE`, `gt_ui.py open`, `vault_init.py install-core-rules` (the Status page's
  Core-rules fix, on the configured vault), the phone relay's `pair --scopes`, the Farming page's engine status, calibration
  and hosted setup (each as a `--dry-run`), its usage reset, and the Workflows pages' `run`, `show`, `runs`, `copy`,
  `remove`, `new`, and a proposal's `accept` and `dismiss`. Anything else gets the existing "Copy the command instead"
  answer. Any option a shape does not write out is refused, so argparse cannot read a prefix of a longer option
  (`--run` for `--runner`); so are an option before the subcommand, an option twice and options in another order
  (see R5-attack-run-route-shapes.md).
- **Changed:** commands that used to run and that no page offers are Copy only now. Examples are `gt_settings.py show`,
  `gt_terminal.py wait`, `gt_doctor.py`, a module page's own `gt_*.py`, and `gt_workflow.py run` with `--confirm`,
  `--starter-file` or `--complete`.
- The locked-setting refusal (a `gt_settings` command naming a terminal-only key) is kept, because `gt_settings.py
  set` is on the list. The separate refusals of a workflow approve, schedule or edit and of `gt_terminal.py open` are
  removed: neither is on the run route's list or on the guides' terminal-step list, so nothing reaches them.
- When gt_form cannot be loaded from gt's hooks folder (or a hooks copy has no `run_route_refusal`), the page runs
  **no** command (fail closed). Before, it refused only the three named scripts.
- A test reads every command the producers build (gt_ui, gt_doctor, the Farming page's data and wizard, the
  Workflows page's data, LOTR's page data, the page templates). It fails when the page would offer Run for a command
  that matches no allowlist shape, or when a shape matches no command a page builds. Every literal word of a shape
  must be one its script defines.
- **Fixed (A-LOW1): the waiting card's "prompt for Claude" shows terminal controls as escapes.** It is rendered from
  step outputs and was printed raw. Each line now shows its C0 (ESC included), DEL, C1 and bidi controls as `\xNN` /
  `\uNNNN`, and nothing else, so a prompt in any language stays copyable. (Escaping controls alone did not stop a
  plain `--- end of prompt ---` line from printing like the real marker; the gutter that does is in
  R5-attack-run-route-shapes.md.)
- **Fixed (A-LOW2): a workflow step-up never shows a cut card in the Touch ID dialog.** The reason was the escaped
  card cut at 280 characters, while the terminal showed all of it. gt unlock's authority also quotes at most 160
  characters of a caller's reason and cuts the rest without a mark (`gt_unlockd.prompt_text`). So a card whose escaped
  reason is longer than 160 characters is now refused with "shorten the card's question". It is never cut.
  [tests: test_gt_ui_run_fix, test_gt_form_security, test_gt_form_review1, test_farm_ui_window,
  test_workflow_approval_inputs]
- **Not run for this entry:** no test counts are claimed here; the release's own "How this release was tested"
  section carries them.
