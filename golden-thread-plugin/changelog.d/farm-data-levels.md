- **Changed (gt-farm, BREAKING for level words): data levels are now L0 public, L1 internal, L2 private, L3 own code,
  L4 has a password, L5 never send, L6 your own block.** No packet, vault answer, job or ask takes L3 or higher to a
  hosted engine, and none is held for approval; a local engine takes every level.
  - **L3** is specialised code you wrote. Only your own `<vault>/farm-levels.json` rule or a caller's claim gives it. A
    hosted agent run, which you approve, takes it.
  - **L4** is a password-shaped finding (the vague generic detector alone). **No hosted engine is sent it, trusted or
    not**, on send, ladder, opinions or the broker's class route. A local engine you marked trusted still takes it on
    send, ladder and opinions.
  - **L5** is what the system gives: key files and key folders by name, real key formats, a scan or level map that
    cannot be trusted, source classing over its budget, a level word the build does not know.
  - **L6** is yours alone: write it by hand, or run `gt_farm_levelset.py set ... L6` at your own terminal (typed code,
    then gt unlock). The vault write queue refuses to add one, and a claim or stored stamp of L6 reads L5.
- **If your farm-levels.json has L3 rules written before this build, they now mean "own code", not "never send".**
  Packets still refuse them, but a hosted agent run no longer does. Raise them to L5 or L6 (raising is free:
  `gt_farm_levelset.py set PATH L5`). A stored stamp from the older build that says L3 is read as L5.
- **Machines on different builds share your vault: KEEP each old L3 never-send rule beside the new L5 or L6 one until
  every machine is updated.** An older gt-farm does not know L4, L5 or L6 and drops such a rule, so a path with only the
  new rule reads L2 there. `gt_farm_levelset.py set` replaces the rule for the same path, so keep the old one by editing
  the file by hand (both entries in `paths` or `terms`; the newer build takes the higher). Nothing adds such rules for
  you.
- **Changed (gt-farm): your farm-levels.json must have the shape the vault write queue takes** (`paths` and `terms` as
  lists of `{glob or term, level, why?}`, levels spelled L0 to L6). A map of another shape used to lose its rules one by
  one without saying so; it now counts as L5 everywhere until you mend it, and only you can.
- **Changed (gt-farm): L6 and "set by the owner" come from your configured vault's map alone.** An L6 in a
  farm-levels.json elsewhere (a `--vault`) reads L5.
- **Added (gt-farm): more secret stores are never sent by name** (`*.env`, `.envrc`, Terraform state and variables,
  `.pgpass`, `.my.cnf`, `.htpasswd`, `wp-config.php`, more key and key-store formats, cloud, kube, docker and gh
  credential files, password database exports, shell history files).
- **Restart every Claude Code session after installing, before you edit farm-levels.json.** A vault write queue still
  in memory from the older build does not know these levels.
- **Changed (gt-farm): by name, never-send is password and key files only.** `*secret*` and `*credential*` are replaced
  by secret and credential store names (`credentials.json`, `.git-credentials`, `secrets.yaml`, `prod-secrets.yaml`,
  `client_secret*.json` and the like), and the rules for security findings, security reviews, exploits, pentests and
  vulnerabilities are removed. **Source, tests, notes and reviewed vault pages that only mention secrets or security are
  no longer refused by name**; the secrets scan still raises a file that holds one, and your own map can raise any.
  Not caught by name: a store under another name (`secrets-prod.yaml`, a backup archive).
- **Changed (gt-farm): a refusal says which level and who set it (the system or you), never your rule's text.**
- **Fixed (gt-farm): with `farm_never_send` empty or missing, a packet's named sources still raise its level.**
- **Changed (gt-farm): a hosted agent run refuses a repo holding an L4, L5 or L6 path**, before anything is held.
  `gt_farm_agent_snapshot.py pack` now records the source folder, as named and with links resolved, in the tar so your
  folder rules apply. **Limits: this check trusts the folder the tar names, and a path rule does not follow a copy or
  another worktree of a folder.** Term rules are not applied to file contents.
- **Fixed (gt-farm): classing a packet's sources reads only regular files** (a FIFO in a named folder hung it) and has
  a budget of 10 seconds and 64 MB. Over it, or past 20,000 files, the packet is refused.
- **Fixed (gt-farm): a broken level map is never sent**, the shipped one included.
- Limit: a gt-farm older than this does not know L4 to L6 and drops such a rule (see the note on shared vaults).
