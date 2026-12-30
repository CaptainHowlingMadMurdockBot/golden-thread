### Unlock and approval changes (BREAKING)

- **BREAKING: gate commands live in `plan.json` under `gate_commands`** (unverified: where they were read from before is not recorded in the handoff; fill in at the integration pass). `gt_gate_client.py` is a hook-directory script (it now exists; install copies it).
- **First enrolment with no platform factor needs a person's terminal** (no Touch ID or Windows Hello and no authenticator
  enrolled): the installer and `gt unlock` print what is needed instead of guessing.
- **New policy `grant.keepalive_s`, default 7200 (2 h)** for how long an approval stays valid between uses. BREAKING for anyone
  who relied on the shorter default; set it lower in settings.
- `gate off` saves the policy before removing the hook and reports a hook it cannot remove (exit 1). `accept_cut` runs the
  presence check itself. `secret:*` scopes need the MCP-only door; `../` in a scope is refused.
