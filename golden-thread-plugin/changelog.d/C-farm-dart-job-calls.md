### gt-farm: a DART job's calls are counted, and a closed LOTR makes it wait

- **Added: six model calls per DART job, counted on disk** (`gt_farm_tickets.py`). A packet with a class may name its job
  (`job`, `submit --job-id ID`); a ticket is taken just before each post, each turn of a tool run takes one
  (`agent_start` payload `job`), and `gt_farm_send.py send --next --job-id ID` counts its own. A send that certainly
  never left gives its ticket back. New broker code `job_exhausted`.
  [tests: test_gt_farm_tickets, test_farm_broker_job_tickets, test_farm_send_job_id, test_farm_agent_wire]
- **Changed: LOTR's refusals are typed.** A closed or absent gateway answers `lotr_locked` (new code), its own call limit
  `rate_limited`, a sign-in fault `engine_config`. Before a routed send the broker pings LOTR and asks the unlock authority
  without a prompt; a `locked`, `step_up` or `failed_closed` answer touches `~/.claude/golden-thread/farm/lotr-waiting`.
  [tests: test_farm_broker_lotr_route]
- **Changed, for a job's packet only:** an engine's own fault found before any contact passes the job to the next engine;
  "no engine can take it" is not reported as refused content; an empty answer is `engine_bad_reply`; an unused engine is
  preferred, one that answered with an error status is left out, and one that answered empty is asked again only when no
  other can take the job. [tests: test_farm_broker_job_outcomes]
- **Fixed: job records.** An HTTP error status or a reply with no text is recorded as failed, not done; a record names the
  process sending it, so a killed broker's job no longer reads "running". The LOTR proof needs reply text.
  [tests: test_farm_broker_jobrecord, test_gt_farm_lotr_proof]
- **Changed: one engine's missing key file skips only that engine.** The signed-row key check (P3) no longer turns the
  whole request away as `hosted_off` because ANOTHER row's key file (a bare file name in the keys folder) does not
  exist. The asked row's own missing file, and anything else about any row's key (a path, a link, a folder, a name
  that cannot be examined), are judged as before. LOTR answering `unlock_unavailable` now stops the job
  (`engine_config`, naming it) instead of waiting. [tests: test_farm_broker_job_outcomes, test_farm_broker_lotr_route,
  test_farm_hostgate]
