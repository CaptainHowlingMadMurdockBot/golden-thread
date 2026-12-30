- **Changed: the status bar's farm segment is three groups by kind, over a window, and no longer names an engine** (gt-usage
  0.1.13; the owner's decisions of 2026-11-16). It reads `farm: local 2/3 up, 14 jobs; open ~$0.42; other ~$1.10`:
  `local` is engines up of total and jobs done, `open` is what hosted open-source models cost (a hosted service-table
  row that names an `hf_repo`, any provider) and `other` is what every other hosted model costs (Gemini and the like).
  At most three entries, an unknown kind merges into `other`, a hosted group with no jobs is hidden, local is shown
  whenever a local engine is set up (a `?` when its check is over two hours old), and a `~` marks every dollar as an
  estimate. Per-provider and per-engine detail moved to `gt_usage.py --now` and the console's Farming page. **Removed:**
  the per-engine and per-provider entries, with their "80% of budget" and "429 in the last hour" warnings; a budget
  still refuses a send exactly as before, it just no longer speaks on the bar. `usage_external` is `off` (hidden) or
  anything else (shown); `on` and `auto` now do the same.
- **Added: the glance file carries what the bar reads.** `~/.claude/golden-thread/farm/usage-glance.json` gains a `local`
  block (up, total, as-of), written by the engine check (`gt_farm_engines_check.py`: `engines check`, `engines status
  --refresh`, the session-start refresh), and `days`, per-UTC-day buckets of jobs and estimated dollars per kind. `days` is
  recomputed from the ledger in `gt_farm_send.write_glance` after EVERY packet (so the hosted groups follow each packet,
  hosted-only setups included, with no engine check) and by the engine check; `write_glance` carries `local` over. The
  file holds no engine, provider, URL or key.
- **Added: a window, and a reset.** The farm figures count the last 7 days; `gt_usage.py --reset` (and the "Count afresh
  from now" button on the console's Farming page, through the fix box) makes them count from that moment, and
  `--reset clear` goes back. A reset is display only: it writes one small marker (`usage/farm-window.json`, atomic, bad
  JSON is no reset) and never deletes a ledger, a reading or touches a `farm_budgets` cap. The detail views say "last 7
  days" or "since reset DATE". New `gt_farm_usage_reset.py` is the button's script (it calls the same `gt_usage.reset`).
- **Fixed: the Farming page's "Spent on hosted engines" was always $0.00** (it iterated the ledger's list with `.values()`).
  The page's window also changed from 30 to 7 days.
- **Known limits (not fixed):** a reset older than 62 days sees only 62 days of buckets; the Farming page's window code
  (`lines_since` in `gt_farm_ui_data.py`) swaps `fs.read_farm_lines` for the length of one block, which is not
  thread-safe; `write_glance` and the engine check's `write_groups` can race on the file (the last writer wins, the next
  packet or check repairs it). The reset button first rebuilds the buckets from the ledger so its starting point is current.
