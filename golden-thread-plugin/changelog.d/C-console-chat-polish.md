### gt console: chat page fixes before the release

- **Behavior change: Esc now only interrupts a running turn** (owner, 2026-11-25). It stops the turn, keeps the session
  and what had been written (shown in the Minimal view too), and does nothing when no turn runs. Before, Esc ended the
  session, even from an idle, empty prompt. A message queued behind the turn is not sent after Esc: it goes back into the
  prompt box, after anything typed there (Ctrl+C and the Stop button send it as before). On the approval dialog Esc also
  stops the turn (the server denies what was waiting) instead of ending the session. Ending is the red **Stop the session** button, **Stop all**, or `/exit`.
  [tests: test_gt_ui_console_polish, test_gt_ui_card_row, test_gt_ui_card_row_browser]
- **Fixed: two script errors that stopped the footer and the page's own refresh** (a name that did not exist, and two
  elements with one id), and a script error is no longer reported as "Could not reach the gt_ui server".
- **Fixed on narrow and small screens:** the menu button stays on screen at 390 px; words in tables are not split (a wide
  table scrolls in its own box); the footer's buttons wrap instead of being cut; the first-run intro is four short lines.
- **Fixed in answers:** Minimal shows the opening text of an answer that starts with a heading; sub-bullets no longer
  restart a numbered list; Copy takes the message or answer as it was written, folded parts included; Find looks in
  folded text; copy buttons are reached with Tab.
- **Fixed in the prompt:** an image pasted with no session is refused instead of blocking the first message; a dropped
  file that is not a picture no longer replaces the page; Enter in the `@` file list picks the file instead of sending the
  half-typed line.
- **Fixed after review:** a long run of quote marks no longer crashes the tab; a link always names the site the browser
  would open (a non-ASCII name in its encoded form), with invisible and direction characters taken out of its words; a
  file dropped anywhere on the workbench no longer replaces it.
- **Fixed:** the status chip says "error" after a failure and is hidden after a stop, instead of saying "done"; a
  failed turn says its error once, not three times; "Other model…" with no provider set up shows the reason without
  empty pickers. Links, quoted lines and horizontal rules are drawn, and each code block has its own copy button.
- **Approval dialog, presentation only:** the command reads once and whole, with its real line breaks, in place of a cut
  summary above raw JSON; every other part of the input is a block of its own; a request taller than its box says that
  more is below, and never says that all of it was seen. Each value is a bordered block, so text inside one cannot pass
  for another. What is approved, what is sent and the approval path are unchanged. The dialog now shows exactly what runs or
  offers no Allow (C-console-dialog-exact).
  [tests: test_gt_ui_console_polish, test_gt_ui_card_row]
