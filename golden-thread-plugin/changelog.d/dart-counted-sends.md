- **gt-farm: DART counts sends where a provider gives no remaining figure.** Set `totals` in
  `~/.claude/golden-thread/farm/next.json`, for example `{"totals": {"google": {"sends": 1500, "period": "day"}}}`
  (period month, week or day, in UTC). gt counts its own sends from the usage ledger and weighs the provider by what is
  left; a used-up total takes it out. Every pick and status line says `source`: provider, counted or none. With no
  total the weight is neutral. Sends the ledger does not hold (the savings ledger off, hosted agent runs) are not
  counted, nor are items accepted by hand or lines dated in the future; a rate limit still rests the engine.
- Tests: test_farm_dart_counted.py (new).
