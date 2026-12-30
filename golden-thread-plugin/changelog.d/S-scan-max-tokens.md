- **Changed: the credential scan no longer reads `max_tokens` as a credential.** The generic `generic.assigned-credential`
  rule flagged the request-size parameter of model API calls (`"max_tokens": max_tokens`, `max_tokens=a.max_tokens`,
  `"max_tokens": HOSTED_MAX_TOKENS`) because the name holds the word "token", so every farm packet of code that builds a
  request body was refused on every engine. One owner allowlist now covers it, for that rule and that token only: an
  assignment is let through when its key or its value is exactly `max_tokens` AND the value is that name (any case) with
  fewer than 8 characters in front of it. Anything else assigned to `max_tokens` (a random string, a long prefix before the
  name), a near-miss key (`self.max_tokens`, `MAX_TOKENS`, `max_tokens_x`), a credential beside it on the same line, and
  every vendor and private-key rule are judged as before. The allowlist is a constant in `gt_secrets.py`, not a setting: no
  session, vault or pack can extend it. Every caller of the scan (the secrets gate, the I/O brokers, the intake scan, farm
  packets, `farm_review_leads`) gets it from that one place.
- Tests: test_scan_max_tokens_allowlist.py 15 (new); one test turns the allowlist off and shows the same lines are flagged.
