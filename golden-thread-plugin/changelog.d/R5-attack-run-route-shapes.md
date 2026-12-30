### The run route matches whole commands, and the locked list no longer depends on a file beside gt_form

- **BREAKING (security, independent attack on R5, M1): every locked setting is refused from the page, whatever is
  installed beside gt_form.** The run route's locked-setting refusal read `TERMINAL_ONLY` by parsing the
  `gt_settings.py` next to gt's hooks copy of `gt_form.py`. If that file was missing or not a plain literal, the
  refusal fell back to three keys (`ui_auto_until_max_hours`, `phone_relay`, `mc_remote`). The page's Terminal passes
  gt_settings' own terminal check, so `ui_session_remote`, `ui_session_mode_start`, `phone_setup`, `phone_protected`,
  `ui_phone_start`, `model_provider` and `model_proxy_url` could then be set from the page. The run-time read is gone:
  `gt_form.RUN_LOCKED_SETTINGS` is now the whole `TERMINAL_ONLY` list, written out. A test fails the test run when
  gt_settings gains a locked key that gt_form's list lacks. Every value of a locked key is refused from the page, the
  lowering values (`off`, `ask`, `per-session`) included. Set them at a terminal.
- **Decided: `gt_settings.py set NAME VALUE` from the page takes any setting that is not locked, with any one-word
  value.** The Settings and Farming pages offer a set box for any key. gt_settings checks the name and the value, and
  its presence and risk-acknowledgment gates still apply in the Terminal that opens. Touch ID names every word first.
- **BREAKING (L3, L4): the run route matches each command word for word.** The allowlist used to be (script, first
  word) pairs with a set of allowed options, the fewest and most plain words, and the options a command needed. That
  let through option sets no page offers, for example `gt_workflow.py run NAME --json` without `--dry-run`, `remove
  NAME` without `--yes`, and a repeated option. Each entry is now the list of whole commands the pages build. A slot
  takes one plain word that does not start with `-`. `gt_workflow.py run` also takes zero or more `name=value` inputs,
  each with a lowercase name. Any other word, a missing word, a repeated option or another order gets "Copy the
  command instead". Commands that ran before and now get Copy only: `gt_workflow.py run NAME` with `--dry-run` or
  `--json` alone or in the other order, `remove NAME` without `--yes`, `new NAME` without `--blank`, `runs` with no
  name, `gt_farm_send.py engines status` without `--refresh`, `gt_farm_usage_reset.py clear`, and any command with an
  option twice.
- **BREAKING (L2): the Status page's Core-rules fix runs without `--vault`.** The run route took `vault_init.py
  install-core-rules --vault` with any path. That writes folders, `CLAUDE.md` and `core_rules_path` in the real
  `vault-config.json`. Now the route accepts only `vault_init.py install-core-rules`. `vault_init.py
  install-core-rules` without `--vault` takes `vault_path` from `~/.claude/vault-config.json`, and exits 1 with an
  error row when none is set. The doctor offers that form for the configured vault. For another vault (`--vault`,
  `GT_VAULT`) it shows the full command with `--vault` as text to copy.
- **Fixed (L1): a step's output can no longer print a line that looks like the end of the "prompt for Claude"
  block.** The waiting card printed each prompt line as four spaces plus the text. The real marker is also four spaces
  plus `--- end of prompt ---`, so step output holding that line and then a `then: <command>` line printed exactly
  like the marker and the resume line. No control character was needed. The R5 entry's "cannot forge the
  end-of-prompt line" claim was wrong. Prompt lines now print behind a `    | ` gutter that the markers and the
  `then:` line never have. The prompt block now also escapes invisible format characters: zero-width space and
  joiners (U+200B to U+200D), word joiner (U+2060), BOM (U+FEFF), soft hyphen (U+00AD) and tag characters (U+E0000 to
  U+E007F). Text you copy from the block loses only those invisible characters and gains the gutter.
- Tests: one test per run-route row pins its shapes and checks every near variant against a matcher written
  separately in the test. The producer scan now checks shape by shape, so a shape no page builds fails it. The
  "gt_form copied alone" case is covered too. `dev/mutate_d10.py` has its stale anchors fixed (V1, V31, B12, B29, B56,
  B78, B84, B109, M24a, M24b). V36 to V38 were dropped with the code they guarded. New rows A1 to A8 cover the shapes,
  the vault slot and the prompt gutter. The script refuses to run if a mutated file is not inside its temporary copy.
  [tests: test_gt_form_security, test_gt_form_review1, test_gt_ui_run_fix, test_workflow_approval_inputs]
- **Not run for this entry:** no test counts are claimed here; the release's own "How this release was tested"
  section carries them.
