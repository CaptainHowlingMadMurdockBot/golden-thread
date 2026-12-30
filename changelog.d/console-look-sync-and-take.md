### gt console: one look with the phone (the Mac's side), and moving a terminal session into the console

- **The Mac keeps the shared look** (`gt_ui_look.py`, `~/.claude/golden-thread/ui/look.json`): theme, line height, wrap,
  timestamps, highlighting, the colours and the word lists, 40 keys. Console pages send only the keys they changed
  (`gt-look.js`, `/api/look`) and take the Mac's copy back; the same key changed in two places goes to whoever reached
  the Mac first. A relay that takes it is handed a read and a write that reach that one file. The phone's side is not
  part of this change.
- **The Reset buttons keep fixed colours**, so an unreadable choice can always be undone.
- **Names**: "Size" is now "Text size", as on the Settings page.
- **`/gt:gt-console`** (`gt_ui.py take ID`) moves a terminal session into the console: type `/exit` there and the console
  carries the same conversation on (`claude -p --resume`). It is refused while that session is, or may be, running. A
  conversation started in the home folder cannot be moved. Not available on Windows.
  [tests: test_gt_ui_look_store, test_gt_ui_look_routes, test_gt_ui_look_page, test_gt_ui_resume]
