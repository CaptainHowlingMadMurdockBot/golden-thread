---
name: gt-console
description: "Move this terminal session into gt-console. Use when the user says: move this to the console."
plain:
  - cmd: "/gt:gt-console"
    does: "Moves this terminal session into gt-console."
    how: "Records this session's id and opens the console. You type /exit here, and the console carries the same conversation on, with its memory."
    when: "You started in a terminal and want the console's view, approval cards or your phone."
    next: "/exit"
    hear: "move this to the console|carry this on in gt-console"
model_intent: fast
---

# Move this session into gt-console

**Under gt sandbox mode** this is a **terminal** step (it writes gt's state and opens a window): give the user the
command below, with the session id filled in, to run themselves.

Run exactly this. `<base_dir>` is this skill's folder:

```bash
python3 <base_dir>/../../scripts/gt_ui.py take "$CLAUDE_CODE_SESSION_ID"
```

Then say, in two lines at most:

- when it printed that the console will carry the session on: **type `/exit` here**. The console waits until this
  session has ended, then carries it on. Earlier messages are remembered but not drawn there.
- when it refused: its reason, unchanged. Do not work around it.

Do not run `claude --resume` yourself and do not end this session for the user. Two processes never share one
conversation: the console refuses while this one is still running.

A conversation started in your home folder cannot be moved: console sessions never run there.
