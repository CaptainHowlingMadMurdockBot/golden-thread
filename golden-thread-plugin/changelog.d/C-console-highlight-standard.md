- **Changed: one highlight standard for console answers.** Figures (dates, times, versions, amounts, sizes, plain numbers) are
  blue and bold; caution words (not yet, not, never, failed, error, blocked, refused, cannot, missing, overdue, unverified,
  undecided) are amber and bold. It applies to the whole answer (paragraphs, lists, tables, the key-facts box), not only
  digits inside the box; digits glued to a name (MSTP3, c4) and code spans are never marked. Values in the key-facts box
  wrap instead of being cut at 140 characters (the limit is now 400). The rules are one table in `claude-md.js`, pinned by
  tests; the marking is plain code, never a model.
- **Changed: the timed Auto and Accept edits banner is shown only when it needs you.** The "keep this on?" prompt as the time runs
  out, and the "ended" notice, still show. The open state is no longer drawn: the mode chip under the prompt already shows the mode
  and its time left, and it can be stopped from the chip or the Session menu.
- **Fixed: a message sent to a console session the server no longer has.** After a console restart (or a stopped session) the page
  kept the dead session, so each Enter added another "not sent" line with no reason. The page now says once that the session
  ended and the message is back in the box, forgets the dead session, and the next Enter starts a new one with the text.
- **Changed: `gt_ui.py stop` says how many running console sessions it ends, and `gt_ui.py stop --if-idle` refuses (exit 3)
  while one is running**, so a restart never cuts a session off without being asked.
