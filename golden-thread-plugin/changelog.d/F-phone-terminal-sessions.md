- Phone: terminal Claude Code sessions on the Mac can now show on the paired phone (folder name and state,
  read-only; a session asking for you raises the usual alert). New setting `phone_terminal_sessions`, off by
  default, set only at a terminal. New bridge hooks on SessionStart, UserPromptSubmit, Notification, Stop and
  SessionEnd; they do nothing while the setting is off.
  From the phone a note can be queued for a terminal session; it shows at the next prompt typed there, as a
  message, never an instruction.
  [tests: test_gt_phone_terminal]
