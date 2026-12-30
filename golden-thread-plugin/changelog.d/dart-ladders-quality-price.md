- **BREAKING: DART picks by a quality and price ladder per task class (gt-farm 0.21.5).** An engine's quality is its
  calibration agreement together with its last 30 jobs of the class (from the savings ledger); under the class's `bar`
  it is out. Job results demote only; calibration stays the entry gate. The order is local, then flat-rate (ChatGPT
  plan, Gemini), then metered by cost per accepted job, then unpriced (never refused), then Claude. One try per model,
  three farm tries, then Claude. `gt_farm_next.py status` prints the ladder.
- **BREAKING, no shim:** `farm-ladder.tsv` has a `bar` column (default 0.80; 0.90 for quote and log-lines) and
  `start_rung` is no longer read. The service table's `rung` column, audit-driven rung moves,
  `gt_farm_calibrate.py --recommend` and `ladder --start-rung` are removed (`ladder --hosted-only` re-runs after an
  approval). `ladder` and `pipeline` now ask only engines calibrated for the class: a class with no calibration goes
  to Claude. Delete `start_rung` from your vault's farm-ladder.tsv and add `bar` where you want another value.
- Fixed: a hosted answer's ledger line names the engine row that answered, not `broker`.
- Tests: test_farm_dart_ladder.py (new).
