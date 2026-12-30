### gt console: a line that starts with "!" runs in a Terminal

- **Added: `! command` in the message box** (owner, 2026-11-28: a shortcut to open a terminal and run it; the box
  changes colour, as the Claude prompt does). While the first character is "!" the box takes the colour of the theme
  token `--c-user` (`--c-bad` in high contrast). Enter or Send asks Touch ID, naming the whole command, then a Terminal
  window opens in the vault folder and runs it with `/bin/zsh -c`. The window waits for Return, so the output can be
  read there. Nothing is captured: the page, the session and the model never see the output or the exit code.
- It uses the fix buttons' run route (`POST /api/run/prepare {"bang": ...}`, `POST /api/run/apply`) and the same presence
  check, rate limit and command journal (surface `console-page`). Only on a Mac with gt unlock and Touch ID, only while
  the console is on and unlocked (checked again after the Touch ID answer), only from this computer, and only from your
  own Enter or Send: a pane button or any other programmatic send does not run it. A paired phone cannot run it.
- Refused, never cut or rewritten, because the Touch ID dialog could not show it exactly: more than 145 characters, a
  double quote (use single quotes), two spaces in a row, a tab, a line break, a character outside printable ASCII,
  pasted text chips, a command starting with "-" or "+", and anything that looks like a key or password.
- A "!" line is no longer sent to the model or to an attached terminal session. While the console is attached to (or
  following) a terminal session it is refused, so there is no doubt which folder it would run in: detach first.
- A pane button cannot run or leave a "!" line on the prompt, and a Quick Ask answer or queued text given back by Esc
  never comes back as one.
  [tests: test_gt_ui_bang, test_gt_ui_bang_page]
