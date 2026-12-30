- **Changed: the console's gt pane, [ Arrange ] and [ Update Actions ], are real editors in the page** (they used to type
  "reorder my gt pane buttons" / "change my gt pane buttons" into the session and wait for the gt-pane skill). Both edit
  the terminal pane's own file, `~/.claude/golden-thread/pane/buttons.json`, written in the pane's own format (the
  same bytes `gt_pane.py` and Arrange in the terminal write), so the terminal pane and the skill keep working on it
  and a change made there shows in the console on its next refresh. No model and no session are involved.
- **Added: Arrange** (pick a button, Up, Down, Top, Bottom or the arrow keys, Home and End, the number keys pick;
  Done saves, Cancel or Esc drops it). A reorder changes no word a button sends, so it is cosmetic: it asks for no
  Touch ID, only the open console. It goes to `POST /api/pane/order {base, order}`, where `order` is a permutation of
  the positions of the list the file holds now, so no text can travel on that route; it is written to the command
  journal first (surface `console-page`, no button text), refused when the journal cannot be written, and limited
  to 30 a minute.
- **Added: Update Actions** (edit a button's label or the words it sends, add, remove, reset to your role's or another
  role's defaults, at most 12). What a button sends is later typed as a prompt, so saving is a gated change through
  the existing route (`/api/change/prepare` then `/api/change/apply`, kind `pane-buttons`): the page shows the exact
  words before and after, the Touch ID dialog names the change's SHA-256, every label and prompt is scanned for
  credentials, and the write is journaled first and refused when the journal cannot be written. "Ask Claude instead"
  stays as a link that types the old request into the session.
- **Rules are the pane's, tightened only where the terminal's own reader is stricter** (`gt_pane.py check_button`): 1 to 12
  buttons, a label of at most 22 characters and a prompt of at most 500, neither empty, no control or bidi character,
  exactly `{label, prompt}`; tests pin the console's rules, serializer bytes and role defaults equal to the pane CLI's
  and to the terminal JS's. One difference, by design: a text of only JavaScript whitespace (a label that is just
  U+FEFF) is empty here because the terminal's `parseButtons` refuses it (and then shows no buttons); the CLI still
  accepts it. The terminal pane and the CLI are unchanged.
- **What a save writes, and what you approve.** The editor never writes back text it was shown: a button you did not
  edit is sent as its position and the server copies its words from the file, so a link with a query
  (`https://host/d?orgId=1`) or a user name the page shows hidden is left exactly as it was. Such a button can be
  moved or removed but not edited in the page. New text is refused when the console would have to hide part of it to
  show it, when it holds an invisible character (controls, no-break and other fixed spaces, the soft hyphen, fillers,
  zero-width and direction marks, every Unicode format character, variation selectors, private use, tag characters:
  a pinned code-point table), or a credential shape, found as typed, with such characters removed, or as the
  reply carries it (JSON text), or this session's own token (also with joiners or keycap marks put inside it). Two
  shapes the shared scanner only finds with the text around them are screened in a single word too: a keyword
  (password, passwd, pwd, token, secret, api key, bearer) followed by `=` or `:` and a value of 6 or more characters
  whose opening quote is never closed (`password="abcdefgh`), and a bare `sk-` key of 20 or more characters. Words
  such as "Set a password reminder", "the token budget" or "ask-me-first" stay accepted. The
  zero-width joiner is accepted only between two emoji, and the emoji variation selector only straight after an
  emoji or as a keycap (a digit, `#` or `*` followed by U+20E3), so emoji sequences work. One label or prompt holds
  at most 8 joiners (the longest emoji sequences use 4). That caps how many joiners a text holds, not what they can
  encode: a joiner between two emoji can be there or not with no visible difference, and where the 8 go carries
  information (about 64 bits in a 500-character prompt of emoji, about 27 in a label, about 1,100 across 12
  buttons). This channel is not closed. The editor is a guardrail for your own buttons, not a security boundary.
  Look-alike letters (homoglyphs) and the composed and decomposed (NFC/NFD) forms of one letter are another channel
  these rules do not limit.
- **What you approve is what is written (the structural rule).** One function builds both the list to write and the
  confirmation, at prepare and again at apply. Every word in a confirmation line is shown between quotes with its
  backslashes and quotes escaped (`\\` and `\"`), so a label such as `Go", sends "Plan day` shows as
  `label "Go\", sends \"Plan day"` and cannot fake the line's structure. The confirmation is then put through the
  reply's own cleaning, and the change is refused (nothing stored) unless every new word stands whole, in that
  escaped form, in each line that shows it. A label and a prompt that are each clean but whose line the cleaning
  would hide are refused; before, such a line was shown hidden and the words were written anyway (escaped, the
  known cases no longer look like a credential as a line; those whose one word does, such as `password="abcdefgh`,
  are refused by the screen above, and the rest are shown whole). Apply works the change out again from the file and
  the stored request and writes only if the list and the confirmation equal what was approved. A changed button's
  line says "the same label" or "sends the same words" for the part that did not change, and the old words are on the line before, with any invisible character
  spelled `\u{...}`. Only an old-words line can be shortened: one whose spelled-out characters are too long for one
  reply string (over 4,000 characters, for example 480 tag characters) ends in `[cut]`. A list whose shown words the
  reply would refuse is not offered for editing (it is reported unusable, and Reset still works). Known display
  limits: the confirmation lines do not wrap (a long prompt scrolls sideways in its box), and two or more spaces in a
  row can show as one where the page collapses spaces; the words written keep every space.
- **Both writes use one writer**: a directory lock, the base checked, a temp file beside the target, fsync, the base
  checked again, rename; mode 600 (the copy of a damaged list is created 600). A change made since the page loaded the
  list (the terminal pane, a second tab) is refused at prepare and again at apply (`base` is the file's SHA-256) and
  never overwritten; the editor then reloads and keeps your draft. The terminal pane takes no lock, so one of its
  writes landing between the console's last check and the rename (microseconds) is the one window left. A
  `buttons.json` that is not a regular file (a FIFO, a directory) or over 64 KiB is refused without being read.
- **Fixed in the editor:** the pane's number keys do nothing while Update Actions is open (they used to press a
  button and send its prompt to the session); a change made at the terminal while the editor is open reloads it.
- **Changed (page size):** the two editors live in `templates/ui/claude-pane.js` and `claude-pane.css`, included into
  `claude.html` the way `claude-assets.js` is, so `claude.html` stays under `MAX_TEMPLATE` with its margin.
- **BREAKING: none.** The terminal pane and the gt-pane skill are untouched. Old tests that pinned "Arrange asks the
  session" were changed to pin the editor.
- **Tests:** `tests/test_gt_ui_pane_editor.py`, `_r2.py` and `_r3.py` (117 tests on Python 3.12 and on
  3.9; 103 run anywhere, 14 more need a real headless Chrome on a POSIX host with `GT_TEST_BROWSER=1`). They include
  32 label and prompt pairs that looked like a credential only together (quote, backslash, `\u` and `\n` forms),
  eleven labels that try to fake a line's structure, and fixed-seed fuzzes (2,000 general pairs, 1,000 heavy in
  quotes and backslashes) checking that every accepted change shows each written word whole and escaped in its own
  line; the two screened shapes in each place a word arrives, with 8 variants, 20 terminated shapes and 5 ordinary
  phrases. A guard-mutation run removed each of 65 guards in turn and each was caught by its own test; eight more
  (the escaped-word check, the every-word-shown check, the escaping, apply's second check, the keycap rule, the
  joiner cap, the open-quote shape, the bare `sk-` shape) are removed in turn on a copy by a test in the suite. The existing console, smoke (browser pane test at 1280 and 390), pane module, run-fix, gate, session-page,
  verify and assets suites stay green; `claude.html` is 317,283 bytes (cap test 317,440).
