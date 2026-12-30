- **gt-farm: the shipped class table has a `review` row** (bar 0.80, schema check, audit 0.2, public, closed to untrusted
  engines), so a new user's review work does not fall to `default`, which no hosted engine takes. An existing
  `<vault>/farm-ladder.tsv` is not changed. The data level and approval rules on hosted sends are unchanged.
- Tests: test_farm_ladder.py.
