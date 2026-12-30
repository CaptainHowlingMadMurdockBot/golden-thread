### gt-farm: "who's next" shares work by headroom

- **New: `send --next --class CLASS` and `ladder --next`** pick the local engine whose turn it is, weighted by headroom
  (percentage left against time left), instead of always using the lowest rung. `gt_farm_next.py` shows each engine's
  weight or why it is out. Calibration, data privacy, up and budget filters are never overridden by a weight.
- The farm-first note now says `ladder --next`; the ladder is the fallback. Hosted engines are still chosen by the
  broker's manifest.
- `engines status --refresh` also re-runs a lapsed Hugging Face scan for any row that names a repo, hosted rows
  included, so a listed model no longer reads "Not scanned yet" after 7 days.
- A workflow farm step with `pool: next` asks its allowed engines in headroom order.
