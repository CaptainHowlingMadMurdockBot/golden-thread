### Guides, forms and locked workflow parts (design-27 D10 package F3, rest)

- **`disabled` and a `farm-hosted` engine are locked tiles** on the Workflows page. A page edit never adds or changes a
  step that may run on a hosted engine, and never changes or clears the `disabled` record (the file's own is carried
  over). A new workflow's preview and result say it arrives disabled. [tests: test_gt_ui_workflow_locks,
  test_gt_ui_workflow_locks_page]
- **The Work page's wizard checks the release's `gt_task.py` and `vault_init.py` against the release manifest** before
  running either. It also checks the whole `templates/tools` folder those two load: every listed file must match, and a
  link or an importable file the manifest does not list is refused. The files checked are the files run (one resolved
  release root). A mismatch runs and journals nothing. [tests: test_gt_work_wizard_release_copy]
- **Install copies `gt_gate_client.py`** into the hooks folder. From there it reaches a page server that is already
  running; it cannot start one, because `gt_ui.py` is not in that folder. [tests: test_gt_gate_client]
- Result offers: the core's shape check (`clean_offers`) exists; nothing produces or draws offers yet.
  [tests: test_gt_ui_guide_offers]
