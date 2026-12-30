- **gt-farm: `gt_farm_next.py pick --spread N`** takes up to N engines of N different makers, in DART's own order, and
  says how many are missing and why each other engine was passed over. Each engine has its own reservation. The broker
  and the sender do not ask for a spread yet.
- Tests: test_farm_dart_spread.py (new).
