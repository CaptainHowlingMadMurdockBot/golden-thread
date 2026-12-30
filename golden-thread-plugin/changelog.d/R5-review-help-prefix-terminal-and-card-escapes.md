- **Fixed (independent review M1): a prefix of `--help-all` no longer slips a workflow approve, schedule or edit past
  the page's terminal-only rule.** `gt_workflow.py --help-a approve NAME STEP` (or `--help-`, `--help-al`) used to
  parse as `--help-all` and then run the command after it, while the run route's R5 rule looked only at the first
  word. `--help-all` is now matched letter for letter by `main()` only (argparse no longer knows it, so a prefix is a
  prefix of `--help` and just prints the help). The run route no longer looks for the subcommand at all: it is now
  an allowlist (see R5-run-route-allowlist.md), so a word before the subcommand and a workflow approve, schedule or
  edit are refused because they are not on it.
- **Fixed (M2): the page's run route refuses `gt_terminal.py open`.** It opens a window running whatever `--command`
  names (`--command X`, `--command=X` or any abbreviation argparse accepts), so from the page it was any executable
  at all. It is Copy only now. Since the run route became an allowlist (R5-run-route-allowlist.md), no
  `gt_terminal` command runs from the page, `wait` included. When gt_form cannot load, the page runs no command at
  all (fail closed).
- **Fixed (L1, L3): a workflow's terminal text shows every character that is not printable ASCII as an escape.**
  `card_shown` now escapes the way `gt_schedule.shown` does (`\xNN`, `\uNNNN`, `\UNNNNNNNN`), so zero-width and
  joiner marks, BOM, soft hyphen, line and paragraph separators, tag characters and look-alike letters are visible,
  not only C0/C1 and bidi controls. The WAITING block (every wait, a test-mode stop, the carry-back question) now
  runs each message line through it. The "prompt for Claude" in that block escapes only terminal controls, so a
  prompt in another language can still be copied (R5-run-route-allowlist.md, A-LOW1). **Changed:** non-ASCII letters in a card or waiting message (an accented name,
  an ellipsis) now print as escapes.
- Tests: test_gt_ui_run_fix.py (the M1 and M2 forms added to the terminal-only refusals; new: the Terminal banner
  shows controls as escapes, L2), test_owner_request.py (new: card_shown escapes, the WAITING message escapes, a
  `--help-all` prefix runs no command).
