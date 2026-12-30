### gt: the daily note records everything the vault knows about the day; the doctor warns when the daily job is missing (gt 0.23.0)

- **The note for a busy day no longer reads "0 commit(s)".** gt writes the vault through the queue and does not commit it,
  so a day of recorded work with nothing committed produced `0 commit(s), 0 task(s) closed, 6 event(s)`. `gt_daily.py` now
  also records, per project and grouped by domain like the rest, as titles and counts only (no prose): the day's dated
  `## YYYY-MM-DD ...` headings in `research.md`, `design.md` and `decisions.md` (decisions under `## Decided`, the rest under
  `## Did`), handoff files created or changed that day, a count of other project files changed, session capture lines
  (the vault `log.md` and the write queue's own log: writes and sessions), and dated ledger entries and closeout
  questions. A new footer line, **Also recorded**, gives the totals.
- **Where it reads.** The working tree and git history together: a committed file counts by its commit date, an uncommitted
  one by its modification time on that day (so a later edit moves it out of the earlier day). `spool`, dot-folders and
  `node_modules` are not counted. A list is cut at 12 lines per project with a `+N more` line. A project with nothing that
  day adds no line. No new setting. The existing blocks, markers, finalize and `--sections-only` / `--check` / `--dry-run`
  behaviour are unchanged, and the `wrote ...` line gains the new counts after the event count.
- **Doctor: the daily job.** `gt_doctor.py` row `daily-job` is now a WARN, not an INFO, when the daily-note job is not
  installed, and its fix names the command (`gt_schedule.py install daily --vault V`). A WARN does not fail the gate. No gt
  setting turns the daily note off, so none excuses the row.
