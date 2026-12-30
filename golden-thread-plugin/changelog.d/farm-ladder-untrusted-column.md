- **Added (gt-farm): `farm-ladder.tsv` has an optional `untrusted` column (`yes` or `no`, default `no`).** It marks
  the task classes an engine you have not marked trusted may take. The shipped template says `yes` for `log-triage`,
  `quote-extract`, `extract` and `classify`. Any other word is refused like other bad cells; a table without the
  column still reads, with `no` for every class, and a class the table does not name is always `no`. The sender
  and the broker enforce it, and gt never edits your vault's table: add the column by hand if you want it.
