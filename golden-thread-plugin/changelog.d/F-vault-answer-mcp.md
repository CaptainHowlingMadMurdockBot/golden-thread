### gt: vault answers over the gt-vault MCP server take no route from the environment; the review window opens from there

- **BREAKING: `vault_report {report: local_answer}` is gone; use the new gt-vault tool `vault_answer`.** Under
  sandbox mode a vault question now reaches `gt_vault_answer.py` only through `vault_answer`. The tool runs the script
  isolated (`python3 -I`) and passes none of the server's `GT_*` or `PYTHON*` variables. So nothing in the environment
  picks the farm broker, its folder, the gt-farm module, the platform or the credential scanner: each is found beside
  the install. The old report passed the server's whole environment to the script. `{question}` asks a local engine,
  as before. [tests: test_gt_vault_answer]
- **New: hosted vault answers from gt-query.** `gt_vault_answer.py hosted --grammar T --slot PAGE` sends gt-farm's
  broker one of the four shipped questions about a page you reviewed (`vault_answer {grammar: {t, slot}}` under
  sandbox mode). `--question LINE` (`{question, hosted: true}`) sends one line of free text, which always needs you.
  The script never sends passages, a temperature or a max_tokens. Every quote is checked against the passages the
  broker says it sent, which come from your reviewed copies; the live vault is not read. The broker's new refusals
  come back as escalations that name them, and none is retried: `hosted_off`, `needs_approval`,
  `daily_cap_reached`, `no_match` and `rate_limited`. gt-query tries this after a local escalation, only for a
  question about one page. [tests: test_gt_vault_answer]
- **New: `farm_review_open`, the review window opened from the session.** This gt-vault tool takes no argument. It
  opens gt-farm's review terminal for you through the platform's terminal service: Terminal on macOS, or a terminal
  emulator started apart from Claude Code with a login shell on Linux. No Claude Code process sits above the window.
  The window runs only the installed `gt_farm_corpus.py` that `installed_plugins.json` records, as
  `python3 -I <script> review <fresh random id>`. It reads no `GT_*` variable and hands none to the window. Nothing is
  reviewed or signed by the call, and it is off on native Windows. [tests: test_gt_vault_mcp]
- **Not run for this entry:** no test counts are claimed here; the release's own "How this release was tested"
  section carries them.
