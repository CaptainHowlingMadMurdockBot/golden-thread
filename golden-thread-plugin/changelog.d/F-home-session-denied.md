- **BREAKING: gt now refuses every tool call in a Claude Code session started in your home folder.** A session whose project
  folder is your home folder, or a folder that contains `~/.claude` (`/Users`, `/`, a symlink to your home), has your keys
  and settings under its working folder, so gt denies every tool call there with "this session was started in your home
  folder, which holds your keys and settings; start Claude Code in a project folder, or turn on allow_home_session". After
  upgrading, a session you used to start in `~` stops working until you start Claude Code in a project folder or run
  `python3 ~/.claude/golden-thread/hooks/gt_settings.py set allow_home_session on` at a terminal (new security setting,
  default `off`; turning it on needs a person at a terminal, or the settings step-up when gt unlock is on, like every
  other loosening setting). The check is in the existing `guard_protected_paths` hook, whose registration now matches every
  tool (it matched Write, Edit, MultiEdit, NotebookEdit and Bash before), so that guard starts on every tool call and
  returns at once for a tool it has no other rule for. It reads the folder Claude Code was started in
  (`CLAUDE_PROJECT_DIR`, else the hook's cwd), compares by file identity (a symlink, `..`, a trailing slash or a case
  variant does not change the answer), is not switched off by `protected_paths off`, lets every project inside your home
  through, and lets everything through on any error or missing field. `gt_doctor.py` has a `home-session` row.
