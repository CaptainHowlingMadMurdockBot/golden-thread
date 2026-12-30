- **Changed (tests and test seams only; no behaviour change): the farm's test hooks have module-level patch points.**
  `gt_farm_engine.CTL_STUB` (with `ctl_stub()`) and `gt_farm_engine.RAM_BUDGET_BYTES`, `gt_farm_send.RETRY_CAP_S` and
  `gt_farm_send.LOTR_CACHE_S` hold their production values (none, measured, 30 s, 30 s); a test replaces them in its
  own process. The `GT_FARM_*` variables they stand beside still work for now; design 28 P2a step 2 removes them.
- **Tests:** `tests/_farm_cli.py`, a tests-only launcher (never installed) that runs a farm script's `main()` with
  patches applied, and harness fixtures for what tests used to put in the environment: `write_farm_vault_config`
  (settings), `write_installed_plugins` (`installed_plugins.json`), `seed_farm_gate_caches` (the Hugging Face,
  bug-check and orchestrate gates pass for the test's engines with no network call) and `pass_farm_gates` (the
  in-process patch for a test that keeps one gate out of the way of another). Farm test files moved off the
  environment onto these, one file at a time; `tests/test_farm_patch_points.py` proves each patch point's default is
  unchanged.
