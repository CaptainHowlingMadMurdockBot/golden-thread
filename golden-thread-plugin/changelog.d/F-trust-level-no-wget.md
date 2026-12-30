- **BREAKING: the trust-network level no longer allows `wget` without a prompt.** GNU wget runs a local program through
  an option (`--use-askpass=CMD`, `-e use_askpass=CMD`, a `--config` file, or `WGET_ASKPASS`), the same class as the
  `ssh`, `scp`, `rsync`, `git fetch`/`pull`/`push` prefixes already taken out. After upgrading, `Bash(wget:*)` leaves
  your settings the next time the level is applied (or at the next session start); wget asks again. To stop being asked
  for one download you repeat, grant the exact command with `/gt:gt-grant`. `curl` and the package installs stay allowed
  while install_guard is on. The chart in the README, INSTALL, MANUAL and SECURITY and the help page now read "curl and
  npm/pip/brew install".
