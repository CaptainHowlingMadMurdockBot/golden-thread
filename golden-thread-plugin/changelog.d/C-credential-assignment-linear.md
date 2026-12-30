- **Fixed: three credential-assignment patterns ran in cubic time** on a long run of name characters (a few thousand
  characters took seconds): the skill run log's redaction, `gt_live_data`'s flag mask and the bridge permission hook's
  `name = value` rule. All are linear now and replace what they replaced before, checked against the old patterns on
  generated strings (`tests/test_secret_assignment_linear.py`).
- **Fixed: the permission hook's `--flag value` rule was cubic too** (a run like `-key-key...` stalled it). Linear now,
  with the same replacements.
