- **Added: the Active View records judgement, written by the system as work happens (phase B).** `gt_active.py` keeps each piece of
  work as an item with stages and verdicts, evidence lines, open findings, review rounds with the strike count per
  family (the third strike on one family prints the escalation ladder's line), owner questions with the controller's
  recommendation (open, answered, superseded), the incident and the findings not to repeat. The Active View page groups
  the items Running, Waiting on a verdict, Closed and Not started and shows each one's stage track, evidence with its
  label, open findings, ledger line, workflow link and the Active View events newest first. The Dashboard has a small Active View
  tile (running, waiting, open questions). Subcommands: `item`, `stage`, `evidence`, `finding`, `round`, `decision`,
  `incident`, `note`, `report` (a subagent hand-back: a 400-character summary is kept, never the report text), `import`
  (backfill from the hand-kept board page, dry run first) and `show`.
- **An evidence label is earned from what the machine recorded, not from what is typed.** `independent` needs a reviewer
  id that is an agent the recorder hook saw end (its day files under `~/.claude/golden-thread/active/`) and a builder id
  that differs from it, so typing two ids, or reporting as the builder's own session, earns nothing; `self-verified`
  needs the test command, the counts it printed and a passing gt test receipt (`gt_test_receipt.py record`) for that
  same command, made within a day before and whose test count is in the counts; proof offered that the machine does not
  bear out is stored as `builder report` and said so; nothing offered is `unverified`. The page derives the label from
  the proof and these records again, so a hand-edited line never reads stronger and a later write never upgrades an
  earlier line. **A label does not expire:** the writer signs the label it derived (an HMAC-SHA256 under a per-machine
  key, `active.key`, in `~/.claude/golden-thread/active/`, mode 0600, made by the first real evidence write, never in the
  vault and never printed) over the item, the record, the label, a digest of the proof fields and the time, and stores
  it as `signed_label` with `sig`. The reader shows `signed_label` only when `sig` verifies under the key on this
  machine, so the label outlives the recorder's 7 days and the receipt ledger's 500 rows; a line whose signature does
  not verify (hand-edited, another machine's key, key lost) reads as the proof derives it, never stronger, with a one-line
  note. No usable key means the line is written unsigned and the writer says so; a read never makes a key. The key is
  per machine: a line signed here reads as derived on another machine, and losing the key makes old signatures
  unverifiable (they read as derived). Strikes are not signed (recomputed from the rounds) and imported hand-kept labels
  stay unsigned. **BREAKING (no shim):** `evidence --claim` and
  `round --strike` are gone, a strike is counted from the recorded rounds only, and a family reworded (case,
  punctuation) is the same family. A `report` verdict is read as `clean`, `not-clean`, `NOT CLEAN: 2 high` and the like,
  and one that cannot be read exits 1 and records nothing.
- **Safety:** every write goes only through the vault write queue (held on a claim, applied once); every mutating run
  names the vault (`--vault`) or is a `--dry-run`; no free-text field may hold a credential shape (refused), a control
  character or more than its length; a journal that cannot be read shows `unknown: <reason>`. A workflow `run` step may
  only read the Active View (`gt_active.py show`). The vault write queue takes a write into `Projects/golden-thread/active/` only
  as an append of lines the Active View's own check passes, to the journal they belong to and not dated ahead, so a hand-made
  line or a replace there is refused at submit and at drain; the global journal has the same write cap as an item
  journal; the agent type in the recorder's journal goes through the credential scan. SECURITY.md section 10.6c.
