### gt-farm: hosted vault answers come only from the signed manifest, with pure retrieval and a daily cap

- **BREAKING: the broker serves a hosted engine only from the signed farm manifest.** A hosted row in the services
  table is no longer served by the broker. A hosted engine's name, address, model, key file and provider extras now
  come only from the manifest you sign with Touch ID or Windows Hello. Its key must be a file in
  `~/.claude/golden-thread/farm/keys/`. With no signed manifest there is no hosted engine. Local rows in the table
  work as before. [tests: test_gt_farm_broker]
- **BREAKING: a hosted vault question has a new shape, and the broker picks the passages itself.** The caller no
  longer names passages, a temperature or a max_tokens; sending any of them is refused. A hosted request is one of:
  - one of four shipped question sentences about a page you reviewed;
  - one free-text line.

  The broker finds the passages in the reviewed snapshots, never in the live vault. The same question always sends
  the same bytes, whatever has changed in the live vault since. Temperature is 0 and max_tokens is a fixed number.
  The reply lists the passages that were sent. [tests: test_gt_farm_broker, test_gt_vault_answer]
- **Changed: only shipped-sentence questions run without you.** A shipped-sentence question about an owner-written
  reviewed page goes out unattended only while the manifest's unattended grant is live and names that engine. It
  must also pass at L1. Unattended requests are limited to the grant's U a day (you set 30) and one a minute. Once U
  is reached, the rest of the day is refused, and a damaged counter refuses for the rest of the day too. A free-text
  question, or any question with no live grant, goes out only inside an L2 window you open. Otherwise it is held as
  `needs_approval`, and approving held requests arrives in a later step. L3 is always refused and is never held. If
  you edit a reviewed page after reviewing it, unattended questions that use it are refused until you review it
  again. [tests: test_gt_farm_broker]
- **Changed: the broker never probes a hosted engine.** A probe of a hosted engine is refused before any contact.
  Local engines are probed as before. [tests: test_gt_farm_broker]
- **Removed: the `question` and `sources` fields of a local chat.** They only served the removed scoped question
  level. `gt_vault_answer` no longer sends them. [tests: test_gt_farm_broker, test_gt_vault_answer]
- **Not run for this entry:** no test counts are claimed here; the release's own "How this release was tested"
  section carries them.
