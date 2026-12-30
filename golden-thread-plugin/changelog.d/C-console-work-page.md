- **Added: the Work page in the gt console.** One page (ribbon icon "Work") lists the one next action, chosen from the
  tasks, handoffs and owner requests the page shows, the owner requests waiting (gt-workflow, when that module is installed and on), the waiting handoffs with their
  unsettled items, and the open tasks with filters by project, priority, waiting on you and overdue. Read only: it runs
  nothing and answers nothing; each item offers the `/gt:` command to copy (an owner request offers the command that
  shows it). Tasks come from the shipped `templates/tools/gt_task.py`, never a copy inside the vault; handoff items are
  read without `gt_handoff_status.py items`, which writes ids into the file; folders holding a `.gt-locked` stub are
  left out; overdue and priority-1 tasks are the last to be cut from a very long list. A source that fails or is absent says so and is never shown as empty. `ui_vault_view off` hides every
  vault source (no program that reads the vault is started); `ui_lock_landing` locks the page like the Dashboard, and a
  lock clears what was on screen. The Dashboard's "Vault and tasks" and "Projects" tiles and the Status page's
  "Handoffs and tasks" tile now lead to it; it has no Dashboard tile of its own. [tests: test_gt_ui_work_page]
