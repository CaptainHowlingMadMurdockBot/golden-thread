- **BREAKING: the console and phone views are now Minimal, Typical (the default), Full user and Everything** (2026-11-30). simple,
  answers and steps are gone, with no aliases; a ui_session_view holding one reads as the default. Every switch works in every
  view, a view is picked at the top of the console, each view keeps your changes, and Reset puts them back. In Typical an
  action is one short line, edit changes are folded, and a failed action still shows.
  - [tests: test_gt_ui_view_switches, test_gt_ui_console, test_gt_ui_session_page, test_gt_phone_page, test_gt_phone_relay, test_gt_settings]
