- **Added (gt-farm): `gt_farm_hostgate.engine_policy(engine)` says what each engine is trusted and cleared for (the sender
  and the broker enforce it: their own entries).** It reads the `trusted` and `cleared` cells (`set-cells`) only from the configured table (and this
  machine's override), only while those files are the ones you confirmed and as you confirmed them, and only for the
  engine the row describes. An empty `cleared` on a trusted row means `L3`; nothing opens `L4` to `L6`. A missing or
  unrecognised value, a table changed any other way, a mismatch or any error means untrusted and cleared `L0`, with the
  command that fixes it. `secrets_trust` is a separate mark.
- **BREAKING (gt-farm): the table stamp records which files you confirmed, so apply your table once after upgrading.**
  A stamp written before this holds no such record, and until you run `gt_farm_table_write.py apply` on the table, no
  `secrets_trust`, `trusted`, `cleared` or approval setting in it counts (approvals are read the stricter way).
- **Fixed (gt-farm): losing this machine's override no longer brings back what the shared table says.** Deleting the
  override, or a host name change (the override's file name holds it), now leaves nothing in the table honoured. Only
  `apply` forgets the override on record, and says so before you confirm; every other write keeps it. Each confirmation
  also names the approval settings it brings into force (`approval` off, a window or byte budget over the default), as
  it names trust and clearance. After a real host rename: rename
  `farm-services.<old>.md` to `farm-services.<new>.md` and `apply` the new file (`set-cells` and `set-trust` print the
  command). To do without it: remove it and `apply` the shared table.
- **Fixed (gt-farm): a table swapped while it was read could pass as yours.** Each table file is now read once, and the
  bytes checked against your stamp are the bytes parsed.
