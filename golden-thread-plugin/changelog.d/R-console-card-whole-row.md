- **Changed: a Console's approval request is shown in the browser's own modal dialog, opened by the top page**
  (owner direction, 2026-11-17). The card is no longer drawn inside the Console. The workbench opens the dialog for
  the consoles in its frames; the Console page opens it itself when it is no frame. A modal dialog is drawn by the
  browser above everything else of the page, and the browser makes the rest of the page inert: the command palette,
  the drawers, the close question, the other tabs and every box behind it take no click and no key while it is open.
  The dialog says which console asks, the tool, who asked, the blocked path, the preset, the time left, and the
  action: the summary and the whole input, in a box that scrolls inside the dialog. Nothing is cut or refused for
  length, and the buttons stay in view however long the action is (in a window too small to hold the dialog, about
  320 px high, the dialog itself scrolls to them).
- **The buttons are the same**: Deny, Allow once and Stop the session (Esc); Decline and Send answer on a question
  (its answers are picked in the dialog); Keep planning and Approve plan on a plan. The card default (Allow once, or
  Deny where ui_card_default or this browser says so) has the focus, so Enter presses it; Left, Right and Tab move
  the focus. While a draft is being typed in a box of the page, the request's text takes the focus, not a button, so
  a key meant for the draft decides nothing; a letter typed on a button moves the focus to the text in the same way
  (typing is not choosing: "Your typing was not taken as a choice: click a button, or press Tab to reach one."). When
  the dialog closes the focus goes back to where it was, to the box inside a console's frame too.
- **One guard.** Allow and Deny are taken only once the page has been visible for 0.7 s since the request was shown,
  or since the browser tab was seen again. A request that takes the place of another starts its own 0.7 s, and so
  does a choice the server did not record ("Not recorded: ..." is said in the dialog). A key that repeats (a held
  Enter or Space) decides nothing. Nobody is made to scroll to the end before choosing. Stop and Esc are never held:
  Esc closes the dialog and stops that console's session, as the card's Esc did.
- **Several consoles: one dialog, one at a time.** A request from a console that is behind another tab, or in a
  closed panel or side, shows in the same dialog, over whatever is in front; the others wait in line and each takes
  its own 0.7 s. The answer goes back to the console that asked, and that console sends the decision for its own
  session, as before.
- **The dialog never outlives its request.** It is released on Allow or Deny once the choice is recorded, on Stop
  and Esc at once, when the server withdraws the request (answered in another tab), when the session ends, when the
  request's time is over, when the console's tab is closed or its frame loads again, and, as a safety, when a console
  has not repeated its request for 5 s (a console says a waiting request again every second). A choice that never
  reached its console can be made again after 5 s, so the dialog is not left on "Sent: waiting for the reply."
- **Fixed: a late reply to one decision no longer takes the next request down.** When the server's record of a
  decision reached the Console before the reply to the decide request did, the reply hid whatever request was up by
  then and it was shown again, its 0.7 s starting over.
- **The words are the request's data, as plain text.** The dialog is built from the data the Console received
  (tool, summary, input), never from an element of the Console's page, with textContent. Control characters,
  zero-width characters and direction marks are written out as their codes (U+202E), and the action is drawn
  strictly left to right, so nothing in a request can reorder what is shown. The dialog is marked translate="no".
  A line the server replaced ("[hidden: this line looked like a credential]") shows as it is, and the dialog no
  longer says "exactly as shown".
- **Removed** (the machinery of the earlier builds of this change, none of it released): the fold line and the
  "whole decision row on screen" rule, the hit test over the row, the rules about open menus and layers, the
  "shown" message between the workbench and its consoles, the inert root of a hidden Console's frame, the
  window.confirm fallback and its 600-character cap, the highlight with its Left/Right/Enter rules in the prompt
  box, "Show details" on the Simple card (the action is always in the dialog), and templates/ui/claude-card.css.
- **Changed behaviour to know.** A request now takes the keyboard from whatever was being typed: keys pressed while
  the dialog is open are not delivered to the box behind it. The dialog has the workbench's colours (light or dark
  with the system), not the Console's own theme. A session shown in two console tabs asks once for each tab, one
  after the other: the second goes away within a read once the first is answered, and a late answer is still
  refused as "Already decided in another tab". The Console keeps its first guard as it was (no decision is sent in
  the first 0.7 s after it received a request); the dialog's guard starts later and covers it. The phone page and
  the server's decide route are untouched.
- **What this does not defend against.** A script inside the page (it can press a button or close the dialog; a
  dialog that is closed by anything but the page's own code is taken as Stop). Another application's window, or an
  operating-system overlay, drawn over the browser: the page is told nothing about it unless the browser reports
  the tab hidden. A user style sheet or an extension that restyles or hides the dialog. A browser without the
  modal dialog element cannot show a request at all: the Console says so, and the request is denied when its time
  is over. Tested in Chrome only.
