- **BREAKING (gt, gt-farm): the vault's `farm-ladder.tsv` is yours, like `design.md`; no gt tool or session writes
  it.** The farm broker reads that table to cap which data each task class may send to a hosted engine, so a session
  that could edit it could widen its own sends. It is now the third built-in entry of the review-target list
  (`gt_review_target.py`, both shipped copies): the file at the vault root by any folded spelling (`FARM-LADDER.TSV`,
  `FARM-L~1.TSV`), a symlink to it, or a hard link to it under any name. Every consumer of that list refuses it the
  way it refuses `design.md`: the gt MCP tools (`owner_only`; the one-line message now reads "design.md,
  global-memory/ and farm-ladder.tsv are changed by you, in an editor — gt tools never write them"), the write broker
  (escalated, never applied — a note linked to the table used to be written through), `gt_closeout` log appends, the
  presence route of `gt_broker.py accept`, and `gt_apply` (an add-on fix to it, or to a hard link of it inside or
  outside the vault, is refused). `guard_protected_paths` **denies** a Write/Edit to it (also through a hard link in
  `~/.claude/skills/` or another area that would otherwise only ask) and these Bash shapes: a redirect (`>`, `>>`), `tee`, `sed`/`perl`/`ruby -i`, `cp`/`mv`/`ln`/`install`/`rsync`/`dd` naming it as the destination (or copying a file named `farm-ladder.tsv` into the vault root), `rm`/`unlink`/`truncate` naming it, and inline code that opens it for writing
  (`protected_paths off` silences this, as for every path it guards). Other shell routes are NOT seen -- `git
  checkout/restore/rm` of it, `find -delete`, `ln` with the table as the source, an archive unpacked into the vault, a
  script that opens it -- and under the default hosted profile (`standard`) no sandbox backs the guard up; SECURITY.md
  lists them. Fixed on the way, for every root the shell reader guards (settings.json, the hooks, vault.manifest.json):
  an inline-code read at the front of a command no longer hides a plain write after it, and `perl`/`ruby -pi` edits are
  seen. What changes for you: ask the assistant which row to change, then edit the file yourself in an editor.
  `install.sh` and `gt_farm_send.py setup --apply[-template]` still create the table from the shipped template when it
  is missing, and never change an existing one. `gt_broker.py accept`, at your terminal, can still apply an escalated
  write to a note hard-linked to the table: that is your own action, as for design.md.
