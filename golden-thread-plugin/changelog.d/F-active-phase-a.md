- **Added: the Active View, a gt-console page of every job executing now (phase A).** One tab (ribbon icon "Active View") shows
  the agents running (type, description, model and effort with where the model came from: named, set or changed by
  gt's model guard, or the session's), the workflow runs running or waiting with their current step, an "Open flow"
  button to the run's workflow tab and "no progress for N min" when a run's state has not changed for 30 minutes, the
  open Mission Control jobs ("stuck" after 15 minutes without an update), and what is waiting on you (workflow
  you-steps, jobs in needs-owner, review-loop items parked for you), plus the recent agent events. It checks every
  10 seconds while you look at it and stops while the tab is hidden. Read only: commands are copy-only. A source that
  cannot be read says "unknown" with the reason. `ui_lock_landing` locks it like the Dashboard.
- **Added: the agent recorder hook (`gt_active_recorder.py`)** on PreToolUse/PostToolUse/PostToolUseFailure of
  `Agent|Task`, SubagentStop and SessionEnd. It keeps one line per event in `~/.claude/golden-thread/active/` (one file
  per day, 7 days), never the prompt or the reply, and matches an agent's end to its start only by Claude Code's ids
  (checked on Claude Code 2.1.330): an end with no matching start is counted, and a start with no end reads "no end
  reported" after 90 minutes. It fails open on every path and never writes to stdout, so it cannot block a spawn.
