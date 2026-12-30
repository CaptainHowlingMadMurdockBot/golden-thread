### gt phone app: the message box stays above the keyboard

- **Fixed: tapping the message box left it behind the on-screen keyboard** (owner, 2026-12-12). iOS lays the keyboard
  over the page without resizing it, so the page now sizes itself to the part that is still visible.
  [tests: test_gt_phone_keyboard]
