### New Core rule: programmatic over agentic

- **Added: `core_programmatic_over_agentic`** (Core/Reminder): turn agentic processes into programmatic ones wherever
  possible and practical; script every step a script can do, and use a model only where judgment is needed. New
  vaults get it, and `gt-upgrade` adds it to existing ones. No hook can check it, so it is a reminder.
  [tests: test_core_rules_refresh, test_gt_upgrade, test_vault_init]
