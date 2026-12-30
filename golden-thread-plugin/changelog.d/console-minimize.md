- **gt-console performs the cut `/gt:gt-minimize` asks for** (2026-11-30): minimize writes a handoff then compacts, minimize clear
  writes a handoff then clears, and your next message picks up from the handoff. Typing `/gt-minimize` now highlights
  `/gt:gt-minimize`, not `/compact`.
  - [tests: test_gt_ui_console_cut]
