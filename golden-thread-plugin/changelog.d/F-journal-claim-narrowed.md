- **Changed: what the command journal covers, stated exactly.** The journal (`gt_exec_audit`, files under
  `~/.claude/golden-thread/audit/`) records a `begin` line before a command starts and a `finish` line after it, and
  refuses to start the command when it cannot write the `begin` line. Earlier text said every command gt runs for a
  person is journaled. That is not true for every Console path. Journaled today: Console page and fix-button commands,
  the Farm and LOTR wizards, requests from the paired phone, Mission Control starts and drone starts, `gt_form` secret
  steps, and judge steps. **Not journaled:** a Console session's `claude` launch and its start, send, decide and attach
  actions (`gt_ui_session.py`, `gt_ui_attach.py`), and Quick Ask (`gt_quick_ask.py`). The same actions from the phone are
  journaled. The surface names `console-session` and `claude-session` exist in the journal's list, but nothing writes
  them yet. Use the journal to trace the paths above, not to prove a Console session did nothing else.
