- **BREAKING, no shim: DART ranks quality before price (gt-farm 0.21.5).** The order is cost group (free, flat,
  metered, unpriced, Claude), then quality, then cost per accepted job. Comparable engines are those of the first
  group within 0.05 of its best quality (`quality_share` in `~/.claude/golden-thread/farm/next.json`). This replaces
  sharing among engines within 25% of the cheapest job cost. Free engines that are comparable share by weight, and
  flat-rate engines over their bar all share by weight, so the plans are levelled. Among comparable pay-per-use engines
  (metered, and unpriced) the one with the least cost per accepted job gets the work; engines of equal cost share by
  weight, a cost not known counts as dearest, and the others are the fallbacks, cheapest first. An engine more than
  0.05 weaker than the best gets none, however cheap. A class picked by sampling now takes the higher draw before the
  cheaper job. Each pick names its `comparable` engines, whatever their price. The local engines of
  `gt_farm_send.py ladder` follow the same order.
- Tests: test_farm_dart_order.py (new); test_farm_dart_ladder.py updated.
