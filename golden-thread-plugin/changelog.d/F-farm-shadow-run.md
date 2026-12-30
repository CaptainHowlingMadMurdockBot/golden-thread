- **Added: the shadow run step (gt-farm 0.21.5).** `gt_farm_shadow.py run PACKET --engine NAME --class CLS
  --baseline FILE` sends a packet Claude already answered to a LOCAL engine, compares the findings and records one
  line; `report` prints every class and engine pair. Only the agreement classes are scored (extract, classify,
  log-triage, quote-extract). A disagreement is stored unsettled, and a pair with one cannot pass. Not built: the
  adjudicator, the farm hook that would run this on real work, and the go-live token.
- Tests: test_farm_shadow_run.py 12 (new).
