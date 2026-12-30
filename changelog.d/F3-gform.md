### The page's form renderer, `G.form` (design-27 D10 package F3, the part not built before)

- **`G.form(box, def, opts)` in `ui/shell.html`** draws a form definition: pages with Back and Next (one field a screen
  on a narrow window when the form has no pages), labels and errors tied to their controls, Escape closes and changes
  nothing, and `readonly` shows every value with every control off. It includes the builder's two field types:
  `binding` (type a value, ask each time, or use an earlier result) and `condition` (the five `when` operators, four
  levels and sixteen tests at most). A secret field never draws an input and takes only a stored reference. Answers
  leave only through `submit`, and an editor the person started and did not finish holds it back. No shipped page calls
  it yet: the Workflows step panels (D8 W4) are the first user. [tests: test_gt_ui_form_render]
- **The page's field guard no longer reads the label of a radio or a checkbox.** Those words are a choice's (a list
  item such as a project or an operation), nothing can be typed into the control, and the form engine only warns on
  them. Text fields, boxes and lists are refused by label as before. [tests: test_gt_ui_form_render]
- **A key typed as a literal in a `when` condition is refused**, by the engine and the page, as in any other answer.
  [tests: test_gt_ui_form_logic]
- **The page checks answers as `gt_form` does** (type, length, pattern, range, choice, transform, key-shaped text)
  before sending them; the server's check stays the one used. `/api/form/patterns` now also returns the pattern table
  and the scanner's token shapes. The two web-address transforms (`https_base`, `host_of`) are left to the server.
  [tests: test_gt_ui_form_logic]
