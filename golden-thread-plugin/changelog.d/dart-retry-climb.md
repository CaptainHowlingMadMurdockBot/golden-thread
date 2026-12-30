- **gt-farm: DART's retry climb.** `gt_farm_next.next_strength(level, design_verdict)` answers which strength a retry
  asks for: a builder fault climbs small, mid, top, then stop and report; a design fault keeps the level; no verdict,
  no climb. Nothing calls it yet: the runner that counts tries does not exist.
- Tests: test_farm_dart_climb.py (new).
