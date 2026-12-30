### gt console: Active View is now GT Live, organized by project

- **Changed: the page shows projects first**, then a project's sessions, runs and processes, then one session: its
  conversation (readable, with tool calls folded away), its processes and its agents. An open session refreshes about
  every five seconds. Sessions and processes tied to no project are listed apart; inactive projects are one click away.
- A session's project is the one it registered, else a guess from the files its own tool calls touched, marked as a
  guess. Tool output is never shown; credential-shaped lines, key-like flag values and e-mail addresses are hidden.
- The page still runs nothing: to stop a run or a process it gives a command to copy. [tests: test_gt_live, test_gt_active_page]
- `/gt:gt-open` records the project (`gt_session.py register --project`), so GT Live need not guess for it.
- A conversation in GT Live is drawn with the Console's own rows, colours, answer text and Minimal rule, and starts at your `ui_session_view` level; the answer shows at every level.
- Minimal always shows what you are asked to give ("What I need from you", "Needs from you"), in the Console and in GT Live.
- A locked project's session shows no conversation, even when the project is only guessed or the vault view is off. Processes show the program name only. A value under a secret-named key or flag is always hidden in the session log, and text is checked past a cut before it is cut.
