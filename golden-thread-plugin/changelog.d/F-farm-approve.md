### gt-farm: approve a held hosted vault answer by its exact bytes

- **New: a held hosted request now waits for you instead of failing.** A hosted vault question that needs you (free
  text, or no live unattended grant, with no window open) is held. The answer is `needs_approval` with a pending id.
  The held bytes are kept for 15 minutes, at most 32 at once, in `~/.claude/golden-thread/broker/pending/`. The same
  question over the same reviewed pages is the same held request. [tests: test_gt_farm_broker]
- **New: `gt_farm_approve.py approve <pending id>`, the approval terminal.** It runs only at your own terminal, takes
  no path or option, and ignores every `GT_*` variable. It shows the engine, with the host and model from the manifest
  you signed, and the full sha256 of the held bytes. The body is shown field by field through the shared renderer,
  so every hidden or control character is visible. If the bytes are not the broker's plain form of what is shown,
  you see the exact bytes instead, and `r` shows the exact bytes at any time. `a` asks for one Touch ID or Windows
  Hello. The approval is bound to the pending id, the engine, its host and model, and the full sha256 of the bytes you
  saw. `d` declines and drops the held request. `q` leaves it held. [tests: test_gt_farm_approve]
- **Changed: an approved request goes when the session asks again.** The session asks the same question again within
  two minutes. The broker rebuilds the body and runs every check again. It sends only when the rebuilt bytes have the
  sha256 you approved, for the host and model you approved. Each approval sends once. The broker never sends bytes
  read back from the held record, and the scrub's originals are never written to disk. [tests: test_gt_farm_broker]
- **New: `gt_farm_approve.py window <id>` opens an L2 window to one engine from the signed manifest, with one Touch ID
  or Windows Hello.** You can type the minutes and byte budget, or keep the defaults. [tests: test_gt_farm_approve]
- **Not run for this entry:** no test counts are claimed here; the release's own "How this release was tested" section
  carries them.
