### gt console: the session layout is applied, not just saved; gt-farm: the picker is called DART

- **New: `gt_layout.py apply` (design 45, step 2).** It runs the layout filter on
  `~/.claude/golden-thread/ui/layout.conf`, prints the accepted settings and a short hash, and records the file's SHA-256
  in the macOS Keychain (item `gt-layout`). A console page uses the template only while the file still matches that
  record; a file never applied, or edited since, gets the shipped look, with the reason in the page's `gt-user-css` tag
  and in `gt_layout.py check` (which now exits 1 for a template that is not in use). Only the tab and panel views look
  the record up, and the answer is cached for ten seconds per file signature.
- **Limit, stated in the manual and the setting.** The record catches stray edits only: it can be rewritten by `apply`
  or by any program running as you, a Claude session included.
- **BREAKING on Windows and Linux:** there is no store for the record yet (design 45 leaves it open), so `apply` refuses
  there and an existing `layout.conf` reverts to the shipped look. `user.css` is unchanged.
- **DART.** The who's-next picker (`gt_farm_next.py`; `send --next`, `ladder --next`, workflow `pool: next`) is named
  DART, the Dynamic AI Routing Tool, in the manual, the gt-farm skill, `--next` help and the `farm_first` and
  `farm_ladder` settings text. Command, flag, file and setting names are unchanged.
  [tests: test_gt_layout, test_gt_settings, test_gt_ui_stylesheet, test_farm_next, test_farm_docs, test_farm_module]
