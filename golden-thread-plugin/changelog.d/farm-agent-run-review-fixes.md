- **Fixed (gt-farm): a hosted agent run no longer writes the scrub's stand-ins into your code.** A file the engine
  cannot be shown as it is (a host name, path, loopback name or private word in it is replaced) cannot be written in
  that run, and content carrying a stand-in the engine was given is refused.
- **Changed (gt-farm): `pack` sends what git keeps.** In a git work tree the snapshot holds tracked files and new
  files git does not ignore; ignored data, notes, logs and build output stay home. A work tree git cannot list is
  refused.
- **Fixed (gt-farm): the test command is run once on a copy before the first paid send.** A command that cannot run,
  or never runs the host's check test, ends the run with nothing sent. The model is now told its commands see a
  read-only copy.
- **Fixed (gt-farm): a run's id is the approval's pending id**, so a lost start reply loses nothing, and only a live
  run keeps the broker up (an unfetched result no longer blocks an install for 24 h).
- **Fixed (gt-farm): smaller hosted-run points.** A scan refusal names the file (never the line); a signed row with an
  explicit port can be approved; refusals keep their own codes; leftover run folders are removed; the working copy
  lives in the run folder; a patch too large to return says so; a snapshot holding files the run would drop is refused
  before approval; the approval window says what a command can learn about this Mac.
- **Fixed (gt-farm): review round 1 of those fixes.** Stand-ins shown in the task or system text, or used in a file's
  path, are not written either. A hosted run's result stays for the broker's idle time counted from when the run ends,
  and asking for the same run again before the result is fetched returns it instead of asking for a second approval.
  `pack` honours ignore files named by `XDG_CONFIG_HOME` and `GIT_CONFIG_GLOBAL`, and refuses to pack no files.
