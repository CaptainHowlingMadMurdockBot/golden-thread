- **Fixed: two redaction patterns ran in quadratic time.** `gt_secret_shapes.URL_CREDENTIALS` rescanned a long `a-a-a-...` run from
  every letter, and the e-mail mask in `gt_ui_session.py` (also in `gt_live_data.py` and LOTR's `lotr_overview.py`) rescanned a long
  run without an `@` from every character (40 KB took one to two seconds). Both are linear now and find what they found before: the
  same passwords and e-mail addresses, checked against the old patterns on edge cases and 20,000 generated strings
  (`tests/test_redaction_linear.py`). The URL match can start later in a scheme like `git+ssh` (at `ssh`); the password it hides is the same.
