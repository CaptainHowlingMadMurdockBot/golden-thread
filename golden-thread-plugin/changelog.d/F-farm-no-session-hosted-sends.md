### gt-farm: a session reaches a hosted engine only through the broker

- **BREAKING: gt-farm's in-session senders reach local engines only.** The broker (behind the gt-vault tools
  `vault_answer` and `farm_packet_submit`) is now the only route to a hosted engine. Each of these refuses a hosted
  engine before anything is sent or its key is read:
  - `gt_farm_send.py send --service <hosted row>` (and a `--pool` holding one) refuses with exit 2;
  - both wires in gt_farm_send, `post` and `send_lotr`, refuse a hosted row. So every command built on them is
    local-only too: the agent loop, calibration (`gt_farm_calibrate.py`), `engines check`, orchestration and the bug
    check.
  A row counts as local only when gt_farm_egress.is_local says so: the row says `local: yes` and every host it reaches
  is on this network. Local engines work exactly as before. [tests: test_farm_no_session_hosted, test_farm_send,
  test_farm_levels]
- **BREAKING: the ladder never tries a hosted engine.** A hosted engine is skipped on any rung, so rung 3 is always
  skipped. A packet that rungs 1 and 2 cannot settle escalates to Claude. `ladder --public` is still accepted so older
  callers parse, but it does nothing. The rung-3 cost ordering and calibration filter are deleted (`estimate_cost`,
  `cost_order`, `calibrated_for`), and `ladder_plan` takes `(body, by, start, vault)`. [tests: test_farm_ladder,
  test_farm_engine_ranking, test_farm_no_session_hosted]
- **BREAKING: the L2 window file and the `window` command are gone.** `gt_farm_send.py window open|close|status` no
  longer exists. `~/.claude/golden-thread/farm/l2-window.json` is no longer read or written, so a window file opens
  nothing, even a well-formed one. These are deleted from gt_farm_levels: `window`, `open_window`, `close_window`,
  `take_send`, `still_open` and `tag_files`, with their file lock. L2 now goes to a hosted engine only through the
  broker: inside the window you open with `gt_farm_approve.py window`, or once you approve its exact bytes. An L2 item
  packet (`gt_farm_item.py build`) is refused, because nothing opens L2 for a packet a session builds. You can delete
  an old `l2-window.json` by hand; nothing reads it. [tests: test_farm_levels, test_farm_item,
  test_farm_no_session_hosted]
- **BREAKING: agent runs are local-only everywhere.** Before, `run` and `farm` refused a hosted engine but the
  calibration runner still ran gt-farm's shipped tasks on one. Now `run_agent` itself refuses a hosted engine first,
  before any level check, workspace or key read. [tests: test_farm_agent_hosted_hold, test_farm_no_session_hosted]
- **Removed: the ChatGPT-plan stream route in gt_farm_send (`_post_plan`).** Every chatgpt-plan row is hosted, so
  nothing could reach it. The key source (`key_file: chatgpt-plan` in `load_key`) is unchanged.
- **Known gap: `gt_farm_hosted_setup.py` still offers its last step,** sending its check packet through
  `gt_farm_send.py send`. That step is now refused (it reports `failed` and sends nothing) until the setup script
  drops it. [tests: test_farm_hosted_setup]
- **Removed with the hosted wire: `served_by`** on a `send` ledger line (a hosted reply's serving host).
- **Left in place, now unreachable from a session:** gt_farm_send's month budgets (`farm_budgets`) and the glance
  file's spend columns, and gt_farm_agent's hosted pricing (spend caps, cost ceilings, price-row refusal, provider
  extras). They only ever applied to hosted engines. A later cleanup can delete them.
- **Tests deleted with the behaviour they covered:**
  - `test_farm_cost_order`, in full (hosted rung-3 cost order);
  - the window-file tests in `test_farm_levels`: expiry, forged documents, send counts, the two-process and Windows
    locks, `farming off`, close and purge, the owner-terminal open, and the window/status/close commands;
  - the window send-count tests in `test_farm_item`;
  - the hosted-run tests in `test_farm_agent`: window counting, the mid-run close, hosted spend caps, the price-row
    fallback and refusal, system-prompt scrubbing, provider extras, the plan text for a hosted row, and the share
    reservations for a priced run;
  - the `_post_plan` stream tests in `test_farm_chatgpt_plan`;
  - the `served_by` tests in `test_farm_send`;
  - the month-budget and glance-spend tests in `test_farm_spend`;
  - the hosted-rung tests in `test_farm_ladder`: calibrated, public-flag, scrubbed-and-mapped-back and inline-reasoning
    hosted sends.
  The suites that sent to a hosted row to check a wire shape now use a local row: `test_farm_direct_adapters`,
  `test_farm_lotr_extensible`, `test_farm_p1_review_fixes` and `test_farm_send_path_gates`. Tests that expected a
  hosted send now assert the refusal instead: `test_farm_first_party`, `test_farm_hosted_setup`,
  `test_farm_security_leads`, `test_farm_orchestrate`, `test_farm_lotr_transport`, `test_workflow_compose_local_only`
  and `test_workflow_farm`.
- **Not run for this entry:** no test counts are claimed here; the release's own "How this release was tested"
  section carries them.
