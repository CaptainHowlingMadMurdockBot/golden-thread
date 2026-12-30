### Six shell commands are never run for you (`command_blocklist`)

- New setting `command_blocklist` (`on`, default) and a PreToolUse hook, `gt_command_blocklist.py`, registered for Bash
  and wired by the installer on every install and upgrade. It refuses, with the reason, a command on a list of six:
  `rm` with a recursive flag aimed at `/`, `~`, `$HOME` or the home glob; `mkfs` / `mkfs.<type>`; `dd of=/dev/<disk>`;
  a fork bomb; `reboot`, `shutdown`, `poweroff`, `halt`; `curl` or `wget` piped to `sh`, `bash`, `zsh`, `dash` or `ksh`.
  It never edits a command. `rm -rf ./build`, `rm -rf /tmp/x`, `dd of=file.img`, `curl url > file.sh` and `echo reboot`
  are not refused.
- A text match, a speed bump, not a boundary: it does not see variables, substitution, scripts run later, other
  languages, `sh -c`, `xargs` or a pipe from anything but `curl` / `wget`. The sandbox is the boundary.
- A hook, not `permissions.deny` rules: a Bash rule's `*` matches any text (it cannot tell `rm -rf /*` from
  `rm -rf /tmp/x`), cannot hold a fork bomb or a pipe, and cannot say why. Claude Code documents "Deny rules block in
  every mode, including bypassPermissions" for permission rules; for a hook's deny it documents "prevents the tool
  call", and gt has not verified that it also holds in `bypassPermissions`. A grant or lockdown level (allow rules)
  does not lift it.
- `command_blocklist` is a security setting: off from a session needs a person at a terminal (or the unlock step-up).
  `gt_doctor.py` reports it as `command-blocklist`. SECURITY.md section 7c.
- **BREAKING**: a command on the list that worked before (with your approval) is refused after the upgrade until
  `gt_settings.py set command_blocklist off` is run at a terminal, or the command is run in your own terminal.
  [tests: test_command_blocklist]
