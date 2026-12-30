### Remote engines: `hosted_gate` setting, the ladder's route through the broker, calibration through the broker (BREAKING)

- **BREAKING: new setting `hosted_gate`** (`standard` default, `strict`). `standard` checks the approval factor (P2) and the signed
  manifest (P3); `strict` keeps all four hosted gates (P1 to P4) and is the choice for anyone who wants today's behaviour.
  An unknown value reads as `strict`. The doctor reports P1 and P4 as hardening advice under `standard`.
- **The ladder reaches hosted engines.** Rung 3 of `gt_farm_send.py ladder` submits the packet to the broker instead of being
  skipped. A held packet exits with the **new exit code 8** (printed with the pending id and the approve command); it never falls
  through to Claude. Exit codes 0 to 7 keep their meaning. Hosted answers are labelled "External engine output (hosted, untrusted)"
  and held for review.
- **BREAKING: an owner-opened window may carry a packet** within its byte budget (before, every packet was held for per-packet
  approval). L3 is never sent; L2 only inside a window or on approval of the exact bytes; the bytes actually sent are spent
  from the window all or nothing; an answer whose window closed while it was out is discarded.
- **Hosted calibration runs through the broker:** each shipped probe is one packet (20 per engine), held for approval or carried
  by a window; answers are kept 24 h so no approval is asked twice. Rung 3 needs a non-stale calibration standing. The 0.22
  direct route stays removed.
