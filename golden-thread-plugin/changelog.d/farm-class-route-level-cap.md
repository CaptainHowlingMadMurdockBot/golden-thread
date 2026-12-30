- **BREAKING (gt-farm): a packet sent with a task class now gets that class's hosted level cap from the broker
  itself.** `farm_packet_submit` with a class and `gt_farm_broker.py submit --class` used to take any L2 (private)
  packet to a standing hosted engine, whatever the vault's `farm-ladder.tsv` said, and told DART the data was
  public. The broker now reads the configured vault's `farm-ladder.tsv` with the ladder's own parser and meaning
  (`max_level`, else `public: yes` = L1 and `public: no` = no hosted level; a class the table does not name takes
  its `default` row) and refuses, before DART is asked and before anything is sent, a packet above that cap. A
  missing, unreadable or unparsable table means no class takes a hosted level. The refusal names the packet's
  level, the class's cap and the row it came from, and says to use a local engine or raise the class's
  `max_level`. DART is now told the packet's real level (L0, L1 or L2). What changes for you: a class whose row
  does not say `max_level L2` no longer sends L2 packets to hosted engines on this route; the ladder's `--public`
  and `--ladder-table FILE` no longer widen what the broker sends (the broker reads only the vault's table). Local
  engines, agent runs and farm jobs are unchanged. The table is a plain vault file: a session that can write the
  vault can still raise a class's cap.
- A class row with `public no` has no hosted level even if its `max_level` cell still says a level.
