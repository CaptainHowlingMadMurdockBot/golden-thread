### gt-farm: every hosted request checks the four hosted preconditions first

- **BREAKING: a hosted vault answer or farm packet is refused unless all four hosted preconditions hold at that
  moment.** The broker checks them first on every hosted request, before it builds anything, on every route
  (unattended, inside your window, or approved by you). The four are:
  - P1: gt sandbox mode is on, Claude Code's sandbox is on as gt sets it, and this platform has an OS sandbox (so
    hosted answers stay off on native Windows and WSL1). Gt's sandbox must also still be exactly as
    `gt_sandbox.py apply` wrote it: every gt entry still in your user settings, and nothing in your user or managed
    settings loosening it. That covers commands run outside the sandbox (`sandbox.excludedCommands`), Unix-socket,
    Mach-lookup or Apple-events allowances, the weaker sandbox modes, nested user namespaces, a `ripgrep` override,
    the filesystem layer turned off, and any allowWrite, allow rule or additionalDirectories entry that re-opens a
    folder gt denies. These are the same findings `gt_sandbox.py check` reports as drift. Quick Ask's held-request
    check applies the same test;
  - P2: Touch ID or Windows Hello is enrolled, with unlock on;
  - P3: the engine is a row of the manifest you signed, and its key is a file in
    `~/.claude/golden-thread/farm/keys/` (Keychain and sign-in token references are still refused);
  - P4: that keys folder is read-denied to Claude's shell and file tools, and no hosted provider host is on the
    sandbox network, WebFetch or gt-vault `net_fetch` allow lists (and `net_fetch` is not in open mode).

  If one fails, the request gets `hosted_off` with the precondition named, and nothing is held, counted or taken
  from your window or approvals. The settings are read fresh on every request, so a fix applies to the next request.
  Any error while checking refuses the request. `gt_doctor.py --only hosted-p4` shows what to fix. Its key-files row
  makes the same check as the gate, so the two agree. A deny in a project's settings alone no longer passes that row,
  because the gate never reads project files.
  [tests: test_farm_hostgate, test_gt_farm_broker, test_gt_doctor_hosted_p4, test_sandbox_review2]
- **The gate also asks Claude Code itself.** Claude Code skips a whole settings file when one value in it fails its
  schema (a hand edit, another tool, or an upgrade that tightens a type). Every gt entry can then still be in the
  file while Claude Code runs with no sandbox. So the gate (and Quick Ask's held-request check) now also requires
  `claude sandbox status` to report the sandbox enabled, strict mode on and filesystem policy `strict`. The policy
  check also covers a remote config relaxing the filesystem policy. When that command does not answer (Claude Code
  not found, too old, or timed out), the request is refused, naming `gt_sandbox.py check`. "Not found" also covers
  a pinned path that is gone: `gt_sandbox.py apply` pins the claude it finds, and when that file is gone, claude is
  not asked. The refusal then names the pinned path and says to re-run `gt_sandbox.py apply`. That command and the
  doctor's p4-keys row now report the same answer. The answer is reused while the user and managed settings
  files, the managed-preferences plist and the claude binary are unchanged, for at most 5 minutes, and a
  non-answer for 30 seconds. So a hosted request does not start a process each time; one call takes about 0.1 to
  0.4 s and is bounded at 10 s.
  [tests: test_farm_hostgate, test_gt_doctor_hosted_p4, test_sandbox_review2]
- Paths in settings are compared without case on macOS and Windows, as those disks, Seatbelt and Claude Code
  compare them. So `~/.Claude/golden-thread` in an allowWrite, an `Edit(...)` allow rule or additionalDirectories
  is reported like the exact spelling. A glob is judged from its last whole folder name, so
  `~/.claude/golden-*/**` and `~/.cl*/golden-thread/farm/keys` count as re-opening gt's folders.
  `sandbox.network.httpProxyPort` and `socksProxyPort` outside managed settings count as loosening: your own proxy
  replaces Claude Code's, so the network allow list no longer bounds sandboxed traffic.
  [tests: test_farm_hostgate, test_gt_sandbox_farm_keys]
- The doctor's p4-keys row now agrees with the gate in three more cases:
  - it judges the farm keys folder itself even when the services table names no key file;
  - it fails on a damaged user or managed settings file;
  - its fix runs `gt_sandbox.py apply` instead of telling you to add the deny entries by hand.
  [tests: test_gt_doctor_hosted_p4]
- `gt_sandbox.py check` now also reports `sandbox.allowNestedUserNamespaces` and a `sandbox.ripgrep` override (outside
  managed settings) as drift. A `//`-prefixed `sandbox.filesystem` path is read as the absolute path it names.
  [tests: test_sandbox_review2, test_farm_hostgate]
- **Not run for this entry:** no test counts are claimed here; the release's own "How this release was tested"
  section carries them.
