### gt-farm: a DART job's call limit is a setting

- **Changed: the 12-call limit is two locked settings.** `dart.job_calls` (default 25) for an ordinary job and
  `dart.agent_job_calls` (default 150) for a multi-step one, each 1 to 1000. Raising one takes a person at a terminal;
  lowering one works from anywhere, with no unlock confirmation, and applies to a running job. A value that cannot be
  read or is not valid is the default. A job is multi-step once a tool run's turn holds one of its tickets
  (`gt_farm_agent_wire.post`); the agent route for jobs is still off, so no job reaches the higher limit yet.
  [tests: test_dart_call_limits, test_farm_broker_job_tickets]
