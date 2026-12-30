- **gt-farm: `setup` asks whether you trust each engine.** `gt_farm_send.py setup` (and `setup --apply`), run at your
  own terminal, asks about every engine whose `trusted` cell is neither `yes` nor `no`. Each question shows the model,
  where requests really go, and whether gt treats the engine as local or hosted, and says what `yes` opens: every kind
  of task at the row's data levels. `yes` writes `trusted: yes` (and `cleared: L3` only when the row has no `cleared`
  value) through `set-cells` with its usual person check (typed code, then gt unlock); a typed `no` is saved the same
  way as `trusted: no`; anything else leaves it untrusted and writes nothing. A row that changes while you answer is not written. A `trusted: yes` that does not count is said,
  with the command. With no person at a terminal nothing is asked and the command to run is named; `--check`, `--json`,
  `--apply-template` and `--skip-setup` never ask. Hosted approval rules are unchanged. A table not last written by the
  farm's table tool must be reviewed with `apply` first.
- **gt-farm: asking again about an unconfirmed table leaves no second proposal file.** The table tool reuses a staged
  proposal that holds the same text.
