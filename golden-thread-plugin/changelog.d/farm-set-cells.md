- **Added (gt-farm): `gt_farm_table_write.py set-cells`, the owner's marks DART reads.** It sets `maker`, `strength`
  (small, mid, top), `trusted` (yes, no) and `cleared` (the highest data level: L0, L1, L2 or L3, never L4 to L6) on
  one row (`--engine NAME --maker M --strength S --trusted T --cleared L`) or on many (`--rows FILE`, one engine a
  line, `NAME column=value ...`), adding a missing column. One rows file is one confirmation; rows that this machine's
  override holds are written there and confirmed apart. As `set-trust`: only with you at the terminal, only the
  configured table, and never a table changed outside the tool (review that with `apply` first). One bad value or name
  and nothing is written. `secrets_trust` is not touched. A rows file is opened only once the table may be marked and you are at a
  terminal, and an error about it gives the line number and the kind of problem, never any of its text. The new cells are plain words: unlike `secrets_trust`, a
  later change of a row's address or model keeps them.
- **Changed (gt-farm): every table confirmation names who gains trust or clearance.** `apply`, `set-approval`,
  `set-trust`, `set-cells` and the tools that add rows list each engine marked `trusted: yes` after the write, those
  newly marked, those given a higher `cleared`, and trusted rows whose address, model or transport changes. For a table
  changed outside the tool, every mark in it is listed as new, so a mark written by hand or by a session is not
  recorded as yours without being named.
