### gt-farm: the scoped question level is removed; strict is the only mode

- **BREAKING: removed the setting `farm_question_level` and the paranoid part `paranoid.strict_writer_text`.** A
  question you type is always your own text, level L2, so a hosted engine gets it only inside an L2 window the owner
  opens. The "scoped" choice, which let one checked question line count at the level of the notes it was asked about,
  is gone, and so is the sticky strict record (`question-strict.json`), the check that a question repeats text from a
  more private note, and the status line. A `farm_question_level` or `paranoid.strict_writer_text` value left in
  `vault-config.json` is ignored, and a leftover `question-strict.json` is never read; delete them if you like. The
  daily spend cap `broker_daily_cap_usd` is unchanged. Help pages and the installer no longer ask the question.
  [tests: test_farm_strict_only, test_farm_levels, test_gt_settings, test_gt_paranoid]
- **Removed: the tests for that level** (`test_farm_question_level`, `test_gt_settings_farm_question`); what they pinned
  for the exact proof and the shipped scaffold is kept in `test_farm_strict_only`.
- **Not run for this entry:** no test counts are claimed here; the release's own "How this release was tested" section
  carries them.
