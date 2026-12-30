- **BREAKING (workflows): a failed step now waits for you.** A step that names no `on_fail`, in a workflow that names
  none, is parked for your choice (redo, skip or stop; exit 4, resumable) instead of ending the run (exit 1). Write
  `"on_fail": "stop"` on the workflow or the step for the old behaviour.
  The shipped `refresh-catalog` starter says `stop`: it runs unattended, and its next scheduled run tries again.
