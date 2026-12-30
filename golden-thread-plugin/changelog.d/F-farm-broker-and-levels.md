### gt-farm: a read-only query broker and the level setter

- **Added: `gt_farm_broker`, a read-only query broker for local and remote engines.** A question to an engine goes
  through the broker, not straight to it. A hosted row passes the farm's send checks first. Hosted use is limited by a
  daily spend cap, `broker_daily_cap_usd`. [tests: test_gt_farm_broker]
- **Changed: `gt_vault_answer` reaches engines only through the broker.** It adds its shipped scaffold lines and
  passage markers to every question, so an answer is read as data and never as an instruction. [tests:
  test_gt_vault_answer, test_gt_vault_answer_probe_egress, test_gt_vault_answer_start]
- **Added: `gt_farm_levelset`.** Sets a path or term to a level. It raises a level and never lowers one; to lower a
  level, edit the file yourself. [tests: test_farm_levelset]
- **Changed: the write queue accepts `farm-levels.json`**, so a level change is applied through the queue like other
  gt state files. [tests: test_farm_gate_and_queue_edits]
- **Changed: the gate allowlist now includes `threading.local`.** [tests: test_farm_gate_and_queue_edits]
- **Changed: the build-with-escalation workflow file is rebuilt.** The shipped file is regenerated; a copy of the old
  one that you saved under your own name is unchanged. [tests: test_review_loop_starter]
- **Not run for this entry:** no test counts are claimed here; the release's own "How this release was tested" section
  carries them.
