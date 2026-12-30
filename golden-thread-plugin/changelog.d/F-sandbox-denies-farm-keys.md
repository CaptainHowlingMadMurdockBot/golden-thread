### gt sandbox mode read-denies the farm keys folder

- **Sandbox mode now read-denies `~/.claude/golden-thread/farm/keys/` to Claude's shell and file tools.** This is
  where hosted key files live. `gt_sandbox.py apply` (and `gt_settings.py set sandbox_mode on`) adds the folder to
  `sandbox.filesystem.denyRead` and adds a `Read(//…/farm/keys/**)` deny rule. Until now you had to add both by hand,
  so the hosted gate's P4 check could never pass after a plain apply. Like every other gt entry, both are recorded as
  gt's, so `gt_sandbox.py remove` takes out only what gt added, and your own identical entry stays. They are written
  whether or not gt-farm is installed. On native Windows only the Read rule is written.
- **If sandbox mode is already on:** `gt_sandbox.py check` and `status` list the two entries as missing until you run
  `gt_sandbox.py apply` again. `status` now shows the folder as read-denied.
- What the farm accepts as a key source has not changed.
  [tests: test_gt_sandbox_farm_keys]
- **Not run for this entry:** no test counts are claimed here; the release's own "How this release was tested"
  section carries them.
