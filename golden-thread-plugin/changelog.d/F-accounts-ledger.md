- **Added: a per-account usage ledger and `gt_accounts.py`, so what each account used (and what is left, where that is
  known) is kept separately.** Accounts are never merged: `claude`, `chatgpt-plan`, `google-ai-pro` (flat fee: calls,
  tokens and 429s, no dollars), `google-payg` (metered: dollars), `openrouter` (metered: dollars), `local` (no limit), plus
  `google-unassigned` for Google farm rows no map entry names and `unassigned` for any other row. One append-only JSONL,
  `~/.claude/golden-thread/usage/accounts.jsonl` (mode 600, appended through O_NOFOLLOW|O_NONBLOCK, never through a link,
  a hard link or into a FIFO; at 256 KiB renamed to a new generation `accounts.jsonl.<UTC ns>-<pid>-<random>`, and the
  oldest generations removed once all of them pass 8 x 256 KiB), holds counts only, one line per call: time, account, engine,
  model, input and output tokens (the reply's own usage; estimated from lengths only when absent, marked `estimated`),
  status, `limit_hit` (a 429 or the plan's `subscription_sharing_usage_limit_exceeded`), `usd` (metered accounts only),
  source (`translator`, `farm`, `provider`, `probe`, `manual`). Never content, a token, a header or a key; an engine or
  model name of another shape, or shaped like a key, is stored as `other`. Writers, each a few lines and failure-silent
  (a ledger that cannot be written never fails a call): the translator (proxy.js) on every ChatGPT-plan call (write-only:
  it never reads the ledger); gt_farm_send.py for every farm request line (the farm line's own counts, not a second count;
  the savings line now also carries `account`); the broker (gt_farm_broker.py) for every hosted call it makes; and
  `gt_accounts.py probe`. Reader: `gt_accounts.py show [--json]` prints per account used today / this week / this month
  (UTC; week and 5 h rolling), the last limit hit with the tokens in the 5 h and 7 days before it and since, and remaining
  where known: the Claude plan's weekly percent from gt-usage's newest status-line reading, OpenRouter's monthly farm
  budget from gt-farm's glance file, a cap you entered. `set-cap ACCOUNT KIND VALUE` (KIND `calls|tokens|usd` -
  `5h|day|week|month`) stores a vendor cap in a mode-600 file; at 80 % `show` prints a WARN line and never stops or refuses
  a job. `map --row NAME | --key SOURCE ACCOUNT` says which account a farm row uses, by row name or by its key source NAME
  (`keychain:SERVICE/ACCOUNT` or a key-file path; a key value is never read); the map is a mode-600 file beside the ledger
  written only by this command, so the farm's service table is never written (and never becomes writable through the
  write queue). `probe chatgpt-plan` runs gt_chatgpt_login.py's probe (now also a `probe()` function returning counts);
  the Google accounts have no cheap probe (every Gemini request spends quota and there is no remaining-quota API), so
  their probe says so.
- **Added: usage by workflow.** Every ledger line made inside a workflow step carries `workflow`, `run` and `step`: the
  workflow engine now hands `GT_WORKFLOW`, `GT_RUN` and `GT_STEP` to the processes a step starts (`Runner.step_env`;
  an inherited value is never passed on). Nothing passed them before. gt-farm's environment closure takes them in
  `gt_farm_env.enter` (kept in the module, never put back into the environment; the kept-name list is unchanged); the
  translator under `run` takes them from its settings snapshot. A label that is not `[A-Za-z0-9._-]{1,64}`, or is
  shaped like a key, is dropped, not stored. `gt_accounts.py show --by workflow [NAME] [--run ID]` groups calls, tokens
  and dollars by workflow, run, step and account; `gt_accounts.run_usage(run_id)` returns one run's usage by account and
  step for the workflow view page (not wired into the page yet).
- **Known limits.** A read of the ChatGPT plan's own used percent and reset time is not built: it needs an owner decision
  (the only known source is an unofficial ChatGPT endpoint that needs another app's sign-in token, which gt does not read);
  `gt_accounts.plan_usage_percent()` is the marked extension point and returns None, and the chatgpt-plan row says
  `remaining: unknown (see chatgpt.com/settings/usage, or Codex /status)`. The two Google farm rows in the owner's table
  share one key source name, so they cannot be told apart by key and count as `google-unassigned` until the owner maps
  them. The translator records ChatGPT-plan calls only, not keyed providers (a keyed translator provider would need the
  map, and the translator stays write-only). The translator daemon and the broker are long-lived, so their lines carry no
  workflow labels (only `run` sessions and farm processes started by a step do). gt_farm_send.py writes the line only
  when it writes the savings line (the `savings_ledger` setting on, no `--no-ledger`); a pipeline run's several calls are
  one line. gt_provider.py writes nothing (its `run` has no usage figure: the translator under it records). Month figures
  cover only what the kept generations hold (about 2 MiB of lines); `show` names the oldest line. On Windows a file held
  open cannot be renamed, so the ledger there does not rotate: it grows, and `show` reads its newest 512 KiB and says so.
  Two writers rotating at the same instant can leave one small extra generation (it is read, and counts toward the
  2 MiB). Generations named `accounts.jsonl.1` .. `.8` by earlier builds of this release are neither read nor removed.
- **Fixed before release: writers rotating the ledger at the same time lost whole generations.** First, a writer whose
  rename found no file fell back to emptying the file it held (by then the first old generation), losing up to 256 KiB;
  a ledger in a folder that cannot be renamed in was emptied the same way at every rotation. That emptying is removed.
  Second, rotation was an 8-step numbered rename chain (`.7` to `.8` ... the ledger to `.1`) behind one "the name is still
  my file" check: two writers could both pass the check and their chains overlap, so a rename landed on a slot the other
  had just filled and a 256 KiB generation was overwritten (an attack run of 8 Python and 8 translator writers kept 818
  to 1707 of 4800 lines). The numbered chain is removed: a writer that finds the ledger at 256 KiB, while the name still
  names the file it opened, renames it to a new name no file has (UTC nanoseconds, process id and 4 random bytes) and
  then prunes the oldest generations by total bytes (8 x 256 KiB), never by count. A rename onto a new name overwrites
  nothing, so a writer that passed the check after another writer rotated only moves that writer's fresh, small ledger
  to a second new generation; nothing is lost and nothing is written twice. Both writers (gt_accounts.py and the
  translator) name and prune generations the same way; the reader (`show`, `read_lines`) lists them and orders them by
  the timestamp in the name. Tested: a writer that passed the check while another rotated, with the other writer let in
  before each of its renames in turn, and 4 Python plus 4 translator writers appending 4800 lines at once at the real
  cap, keep every line once while the history is under 2 MiB (above it, the oldest generations are removed by design).
  Both writers also refuse a ledger with more than one link, so a hard link to another file is never written, chmodded
  or emptied.
- **Fixed before release: a ledger that cannot rotate hid its newest usage.** The reader read each file from its start,
  up to 512 KiB; a ledger whose folder refuses the rename keeps growing, so its newest lines were never read. Each file is
  now read from its end (its newest 512 KiB), and `show` (and `show --json` under `problems`) says in one line that the
  ledger cannot rotate once it is 64 KiB past the cap.
- **Fixed before release:** finding gt-usage's newest release folder raised on a folder name of non-ASCII digits (a
  superscript 2, say): only ASCII digits count as a version number now; any other name sorts below every release.
