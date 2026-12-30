- **BREAKING (gt-farm): until you mark your engines, every engine is untrusted, local ones included, and almost nothing
  is sent to it.** The farm sender now enforces the `trusted` and `cleared` marks. At your own terminal run
  `gt_farm_table_write.py set-cells --vault VAULT --services TABLE --engine NAME --trusted yes --cleared L3` for each
  engine (or `--rows FILE` for many); a table stamped by an older build needs `apply` once first. There is no override,
  and `--force` does not skip it.
  - **An untrusted engine** takes only an L0 (public) packet sent with a task class (`--class`) whose `untrusted` cell
    is `yes` in your vault's `farm-ladder.tsv`. Add that column by hand: a vault with no table, or no column, opens no
    class. `--ladder-table`, another `--vault`, the built-in table and the `default` row never open one. A one-off
    `--base-url` has no row, so it is untrusted.
  - **A trusted engine** takes nothing above its cleared level (empty `cleared` = L3). A packet with no level is L2.
    L4 to L6 keep their own rules and also need the full clearance (L3). `secrets_trust` alone no longer lets a local
    engine take a flagged line.
  - It holds on `send` (`--service`, `--pool`, `--base-url`, `--next`), `ladder` (`--next`, opinions), `pipeline` (its
    material is never below L2), local agent runs (agent calibration included) and so on every program that calls
    `send`: intake digests, judge, worker, workflow and review-loop farm steps. A `send` with no `--class` reaches no
    untrusted engine. One untrusted member refuses a whole `--pool` send.
  - The `ladder`'s hosted step leaves the marks to the broker, which enforces them where it releases (the broker's
    own entry); sender and broker ask one rule.
- **Added (gt-farm): a local send's data level is logged**, as a `local send` line in the level log (engine, level,
  class, hash; never text) and as `level` on its ledger line.
