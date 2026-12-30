- **BREAKING: the trust-network level no longer allows `scp`, `rsync` or `git push` without a prompt.** Each runs any
  local program through an option (`scp -S <program>`, `scp`/`rsync -o ProxyCommand=...`, `rsync -e '<cmd>'`,
  `git push --receive-pack='<cmd>'`), the same reason `ssh` and `git fetch`/`git pull` left the level. After upgrading,
  `Bash(scp:*)`, `Bash(rsync:*)` and `Bash(git push:*)` leave your settings at the next session start or level change
  (the same rule you added yourself stays); those commands ask again. To stop being asked for one you use often, grant the exact command with `/gt:gt-grant`
  (for example `git push origin main`). trust network now reads "web fetch; curl/wget and npm/pip/brew install while
  install_guard is on".
- Lockdown fails closed when it cannot read which modules are on: the change (or the session-start sweep's re-check)
  is refused and says so, instead of reading "no modules" and taking every module's deny rules out.
- A grant with no id, a non-string id, or an id another grant already holds is refused before anything is written.
  Before, such a grant could put its rule in settings.json with no record to revoke or expire it, or overwrite the
  record of the earlier grant so that grant's rule was never taken out.
- A lockdown state file whose level is not a string (a list, an object) reads as the default level instead of
  stopping the session-start sweep with a TypeError.
