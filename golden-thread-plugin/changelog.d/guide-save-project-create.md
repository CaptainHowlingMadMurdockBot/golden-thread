- **Added: save a new project from the guided path (console Work page).** The Create new project guide now saves:
  gt shows the exact change, asks for its presence check, journals it and runs its own `vault_init.py
  create-project`. A name already in use, or another session's claim on `Projects/README.md`, is refused.
  `create-project` takes `--description`, written into the new `idea.md`.
