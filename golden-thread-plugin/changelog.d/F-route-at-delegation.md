- New setting `route` (off by default): the pre-model router runs at each delegation to a subagent and logs what it
  would have chosen, and you are told when a delegation has no log line. It never blocks or changes a spawn.
- `gt_route_hook.py report` shows accepted farm runs beside the delegations the router thought an engine could take.
