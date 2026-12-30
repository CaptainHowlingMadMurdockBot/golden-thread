- **gt-farm: the pick for "no qualified reviewer"** (DART F1, draft 5 default 13). `stand_in()` in
  `gt_farm_final_reviewer.py` picks an unqualified engine for the `review` class, and no other class.
  - An engine refused for data, trust, level, clearance or the planted-bug check is dropped first; a check that cannot
    run drops that engine. The pick is among the rest.
  - Only when none of the rest is qualified: each is not calibrated, not suitable or below the bar. One qualified
    engine, even one that is down, rules it out.
  - It takes the strongest available engine (strength, then calibration agreement, then cost group). The draft's writer
    is taken only when no other engine is left. A separate session is required. The answer is marked `weaker_check`
    and carries a note to show each time.
  - Nothing calls it yet: the broker, the send routes, the worker's reviewer role and DART's pick are unchanged.
- Tests: test_farm_dart_standin.py (new).
