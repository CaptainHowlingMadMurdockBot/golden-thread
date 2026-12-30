### gt console: readable answers, key facts, dropdowns, flows in a tab, a test-count script

- **Answers are drawn as text, not raw marks.** **Bold**, `code`, lists, headings, code blocks and tables become real
  elements at every level (tables with borders and a header; a wide one scrolls). Built with textContent only, never HTML,
  by fixed rules: no model decides what prints (`claude-md.js`, `claude-md.css`). [tests: test_gt_ui_answer_text]
- **Minimal always shows the answer.** The opening paragraph, the first table, up to six key facts (a "Label: value"
  bullet whose value holds a number, shown as a small grid with the numbers in the accent colour) and the closing
  question. "Show the rest (N more lines)" opens the rest. A stamp-only answer ("what time is it") is no longer hidden. [tests: test_gt_ui_answer_text, test_gt_ui_console]
- **View flow opens in a browser tab of its own.** The workflow editor offers dropdowns: Claude and agent steps get Model
  and Effort; engine service and pool come from the farm service table by script; connection, operation and agent from
  what the machine knows. "Other (type it)" and as-written values stay. [tests: test_gt_ui_flowtab, test_workflow_editor_dropdowns]
- **`dev/test_counts.py`**: the release's own test count and its functionality / invalid / adversarial split, collected
  not run. A grep or a model must not be used to quote a test count. [tests: test_gt_ui_answer_text,
  test_gt_ui_console, test_gt_ui_flowtab, test_workflow_editor_dropdowns]
