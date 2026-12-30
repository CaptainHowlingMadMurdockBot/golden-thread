### gt-farm: L1 means reviewed; where a file sits no longer lowers its level

- **BREAKING: a vault note is L1 only when you reviewed it.** Before, every note under `Knowledge/`, `Projects/`,
  `Sources/`, `global-memory/`, `Templates/`, `core-rules/` and the vault's `index.md`, `log.md`, `TASKS.md` and
  `INBOX.md` was L1 (internal) because of where it was, so a hosted engine could get it with no window. Now a file is L1
  only when all of these hold: the signed farm corpus (the manifest you sign with Touch ID or Windows Hello after
  reviewing pages in the review terminal) lists it by its path in your configured vault, its bytes are still the bytes
  you accepted, and no Claude session has written it since your review. Anything else is L2 (private), which a hosted
  engine gets only inside an L2 window you open. That includes: no corpus signed yet, a signature that does not hold, a
  page edited after review, a page a session wrote through the vault tools since, a missing or damaged session-write
  note, a folder named as a source, and a file outside the configured vault. Until you sign a corpus, hosted farm
  packets built from vault notes are refused unless an L2 window is open. Local engines are not affected.
- **Changed: the shipped level map has no L1 rules.** The ten location rules are gone from
  `templates/farm-levels.json`, and a rule below the default level is ignored if one is added back. The rules that
  raise a level still win over a review: a reviewed page under `Daily Notes/`, `Projects/automated-trading-system/` or
  `Projects/claude-mail/` is still L2, a key-shaped file name is still L3, and the secrets scan still makes any hit L3.
  A vault's own `farm-levels.json` still only raises.
  [tests: test_farm_level_reviewed, test_farm_levels]
- **The session-write note never forgets a write.** The note that records every vault write a Claude session caused
  is kept in 16 MB generations. Before, when a generation was dropped, what it knew was lost: a session could fill the
  note on purpose, and a page it had written then showed as "written by: owner" after any later rename, permission
  change, Obsidian move or owner edit. Now each dropped generation is first folded into a compact list,
  `~/.claude/golden-thread/state/session-writes/carried.json`: every path a session wrote, with the time, and the
  file identities still needed to follow a renamed or linked page. Its size grows with the files sessions wrote, not
  with the number of writes. (Without a `vault_path` in `vault-config.json`, gt cannot see which identities are still
  in use, so it keeps them all.) A page a session wrote stays "session" however much time passes. A page only you
  changed reads "owner", and a page whose permissions alone changed is not asked again. A `carried.json` that is
  damaged, or missing next to an older generation, counts every page as session-written until you delete the
  `session-writes` folder. A note from an earlier 0.23.0 test build that already rotated counts this way too. Writes
  never wait for the note: if another process holds the note's lock, the write goes ahead and a later write tidies
  the note. A note whose first line was damaged by a crash still gets tidied, so it stays bounded in size.
- **New: you can clear a "session" label in the review terminal.** Answering one by one, `o` accepts the file and
  labels it written by you. Before, a "session" label stayed for good once signed.
  [tests: test_session_write_note, test_gt_farm_corpus]
- **Not run for this entry:** no test counts are claimed here; the release's own "How this release was tested" section
  carries them.
