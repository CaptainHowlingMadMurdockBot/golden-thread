### gt console: no Allow unless what the dialog shows is exactly what runs

- **Behavior change (owner, 2026-11-25): Allow approves only what the dialog showed.** Before, a long input was cut,
  long lists and keys were cut, two names could merge into one and masked text was still allowable. Now the server
  writes the input as rows (the tool, then every name and value, in the input's own order), the page only prints them,
  and Allow goes back with the checksum of what the page received to draw. The server takes a console Allow only for a
  request that is exact, with that checksum.
- **One rule.** A request is exact only when its rows read back as the whole input and nothing hides or changes any of
  it on the way. Otherwise the dialog says why and offers **Deny only** (and Stop). Deny only now:
  - text a credential scan flags, including a name and value that look like a credential only together;
  - a URL with a query (`?...`), or with a name and password in it (also in a plan or a question);
  - more than 65,536 characters of rows;
  - text that holds this dialog's own spelling of a character (`⟨U+0041⟩`), the session's page token, or an input the
    console's cleaners would change.
- Characters that cannot be seen (control, zero-width, direction, other blank ones, every tab, spaces with nothing
  after them on their line, a value's last line break) are written out as `⟨U+202E⟩`. A tool input holding half of a
  character pair, which was dropped without a card, is shown as Deny only. A value that is not text is shown as JSON, and its name ends in `(JSON)`.
- Plan and question cards show every part of their input, not only the plan or the questions.
- The rows are kept in memory beside the waiting request: they are not written to the session log, and the log's copy
  of the input is the same 4 KiB copy as before. A request the reply's cleaners would refuse (a credential only its
  JSON shows) is now shown with the input hidden, where it was dropped from the page.
- The credential scanner no longer takes tens of seconds on a long unbroken run of letters and digits (same matches).
- Unchanged: the phone, what is sent to Claude (the input as received), Deny, Stop and the 0.7 s guard.
- Fixed: the console's banner tip says "Esc stops the turn".
  [tests: test_gt_ui_session (ExactCard), test_gt_ui_card_row, test_gt_ui_card_row_browser, test_gt_ui_session_page,
  test_gt_ui_console]
