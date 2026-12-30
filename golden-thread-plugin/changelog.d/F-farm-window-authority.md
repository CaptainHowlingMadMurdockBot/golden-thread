### gt-farm: the hosted-answer window lives in gt unlock; farm packets always wait for you

- **BREAKING: the farm broker never reads the window file.** A hosted vault answer no longer goes out because
  `~/.claude/golden-thread/farm/l2-window.json` exists. That file is what `gt_farm_send.py window open` writes, and a
  session outside sandbox mode could write it too. The broker's only window is now the one you open with one Touch ID
  or Windows Hello in `gt_farm_approve.py window`. That window is held in gt unlock's memory only, so a restart closes
  it. It is bound to one engine of your signed manifest, with that engine's host and model, and it has a byte budget.
  The broker sends inside the window only for that engine, host and model. Each send spends the exact length of the
  outgoing body from that same window. If the budget is spent, or the window was closed or replaced, the request is
  held for your approval instead. The window file still serves the in-session senders (send, ladder, batch, item,
  agent) until they are removed. [tests: test_gt_farm_broker, test_farm_levels, test_unlock_farm_approval]
- **New: an answer is not released if its window ended while the request was out.** Once the engine answers, the
  window must still be listed under the same id, and gt unlock must not have restarted since. Otherwise the answer is
  thrown away and the result is `window_closed`. [tests: test_gt_farm_broker]
- **New: `farm_packet_submit`, a gt-vault tool that hands gt-farm's broker one farm packet.** The packet is a file you
  (or the session) wrote to `~/.gt-scratch/farm/<ref>`. The folder must have mode 700, and the tool takes only that
  file name. The broker picks the engine itself: the signed manifest's engine for class `default`, or its only row.
  It refuses a link, a hard link, a path, a file that is not a farm packet, and any engine or parameter. It builds the
  farm's own body, then scrubs and gates it as it does for vault answers. **Every packet is held for your approval of
  its exact bytes, whatever its level.** No unattended grant and no window carries a packet. A packet with a secret
  (L3) is refused and never held. Once you approve, the same submit sends those bytes once. [tests:
  test_gt_farm_broker, test_gt_vault_mcp]
- **New: `farm_approve_open`, a gt-vault tool that opens your approval window for one held request.** It takes the
  `pending_id` from a `needs_approval` result, from `farm_packet_submit` or `vault_answer`. It opens the installed
  `gt_farm_approve.py approve <pending id>` through the platform's terminal service, the same way `farm_review_open`
  opens the review window. It opens nothing unless the broker holds that request. It is off on native Windows.
  [tests: test_gt_vault_mcp]
- **Not run for this entry:** no test counts are claimed here; the release's own "How this release was tested"
  section carries them.
