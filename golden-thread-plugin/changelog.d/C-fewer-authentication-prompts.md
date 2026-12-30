- **BREAKING: fewer authentication prompts.** With gt unlock on, everyday actions ask for no factor: vault reads and writes, locked folders,
  the disk, network and write brokers, LOTR operations, `git push` and `git commit`. Every caller still asks the unlock authority, and an
  administrator's floor still wins. Secrets, publishing, guards, hooks, the unlock policy, enrolment, pairing, remote access and keys keep
  their factor (SECURITY.md 5.5c).
- **BREAKING: removed** `gt_unlock.py relax` and `unlock_relax`, `owner_gate_presence`, `consent_requires_factor` (accepted and ignored)
  and the presence gates for the actions above. LOTR confirms a consent-tier operation with its own dialog; `local.confirm: biometric` is
  read as `dialog`.
- **Changed: the default lockdown level (strict) now adds allow rules** for gt's read tools (vault, disk, LOTR find and read), so they run
  without a Claude Code prompt. `trust-network` adds `net_fetch`; `insecure` adds gt's write tools. LOTR consent operations still ask.
- **Changed:** `gt_unlock.py status` and `gt_doctor.py` warn while authentication is off. A run-window decision and a restore ask for no
  factor, and neither does anything after you switch unlock off.
