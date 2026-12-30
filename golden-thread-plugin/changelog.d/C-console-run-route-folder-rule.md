### gt console: the run route's folder rule has no zero-word gap

- **Fixed (security, review console F1 HIGH).** The run route let a script that is not in its exact-command list fall
  back to an empty shape, so a script with no words skipped the folder rule. A `gt_farm_usage_reset.py` written into
  any folder (a project a session may write) was held for Touch ID, and the dialog named only the basename, the same
  text as the Farming page's real button. The fallback is removed: only a full path in the exact-command list (the
  phone relay's `pair --scopes ...`) is exempt from the folder rule, and only for its listed words.
- Unchanged: the Farming page's Reset button and every other command the pages offer still run.
  [tests: test_gt_ui_run_fix (RunRouteAllowlist), test_farm_ui_window, test_gt_ui_run_llm, test_gt_phone_pair_app,
  test_gt_phone_relay, test_gt_form_security]
