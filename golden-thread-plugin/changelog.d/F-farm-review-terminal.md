### gt-farm: the review terminal for hosted vault answers, and one renderer for what you review

- **New: `gt_farm_corpus.py review <id>`, the review terminal.** It is the only way to build the signed list of hosted
  rows and reviewed files that hosted vault answers use. It runs only at your own terminal, takes no path or option,
  and ignores every `GT_*` variable. Your vault comes from `vault-config.json`. In one run you choose the hosted rows
  (a row is offered only when its key is a file in `~/.claude/golden-thread/farm/keys/`; a Keychain or sign-in row is
  named with the reason it is not offered). You then set or keep unattended mode (`U ENGINE [DAYS]`, at most 30 days),
  choose the folders to review, and go through the files. Each file is read once: the bytes you see are the bytes that
  are hashed and kept, so a change on disk afterwards never reaches the list. A changed file is shown as a diff against
  the copy you signed. A new file, or one a session wrote since the last signing, is shown whole. Unchanged files are
  kept without asking. A file you leave out, delete or can no longer read drops out of the list. One Touch ID or
  Windows Hello signs the result through gt unlock, and the authority writes that prompt itself.
  [tests: test_gt_farm_corpus]
- **New: one renderer for the review and approval windows (`gt_farm_render.py`).** Every character outside printable
  ASCII is shown as a visible escape, using the same rule as the signing prompt. CR, ESC, C0 and C1 are named, a byte
  that is not UTF-8 is named, and trailing spaces and a missing final newline are marked. Long lines wrap with a
  continuation mark. A file holding control bytes, bidi or zero-width characters is never taken by "accept all": it
  is shown and asked on its own. [tests: test_gt_farm_render]
- **Not run for this entry:** no test counts are claimed here; the release's own "How this release was tested" section
  carries them.
