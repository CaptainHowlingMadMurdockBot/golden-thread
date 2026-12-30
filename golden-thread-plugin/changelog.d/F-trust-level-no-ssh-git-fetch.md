- **BREAKING: the trust-network level no longer allows `ssh`, `git fetch` or `git pull` without a prompt.** Each runs any
  local command through an option (`ssh -o ProxyCommand=...`, `git fetch --upload-pack=...`, `git -c alias.x='!cmd'`),
  so "any other shell command asks" was false for them at that level. After upgrading, `Bash(ssh:*)`, `Bash(git fetch:*)`
  and `Bash(git pull:*)` leave your settings the next time the level is applied; those commands ask again. To stop being
  asked for one you use often, grant the exact command with `/gt:gt-grant` (for example `git fetch origin` or
  `ssh host uptime`); a bare `ssh*` or `git*` pattern is refused. The chart in the README, INSTALL, MANUAL and SECURITY
  and the help page now read "scp/rsync, git push, web fetch". Other prefixes at the level (scp, rsync, git push,
  curl/wget, installs) are unchanged by this release.
