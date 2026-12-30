### gt sandbox mode: the pinned claude, Unicode folding and an explicit filesystem setting

- **`gt_sandbox.py apply` pins the claude executable it finds.** `claude sandbox status` (asked by `check`, the
  doctor and the farm's hosted gate) runs that absolute path from then on and never looks at PATH again, so a later
  `claude` earlier on PATH cannot answer for Claude Code. A pin that is no longer an executable file means claude is
  not asked: the answer is "no answer", which refuses hosted requests. The message now names the pinned path and says
  to re-run `gt_sandbox.py apply`, instead of "Claude Code not found" or "not on PATH". A re-apply with no claude on
  PATH drops the old pin.
  [tests: test_gt_sandbox, test_farm_hostgate]
- **Paths in settings are folded as APFS, NTFS and Seatbelt compare them.** Before, the folding was NFC plus
  `lower()`, so `keyſ` (U+017F, long s) and the `ﬁ` ligature, which those disks open as `keys` and `fi`, did not
  match. An allowRead of `~/.claude/golden-thread/farm/keyſ` or `~/.ſecrets` was not reported as re-opening a denied
  folder. Each path part is now folded the way `gt_review_target.fold` folds it: NFKC, format characters dropped,
  then casefold. A test pins the two together. Ordinary paths match as before.
  [tests: test_gt_sandbox_farm_keys]
- **`apply` writes `sandbox.filesystem.disabled: false` explicitly** rather than leaving it to Claude Code's default,
  so a remote config cannot turn the filesystem layer off by default. The setting is tracked like gt's other entries:
  `remove` deletes it only when gt added it and it still reads `false`. An existing `false` of your own stays.
  [tests: test_gt_sandbox]
- **Not run for this entry:** no test counts are claimed here; the release's own "How this release was tested"
  section carries them.
