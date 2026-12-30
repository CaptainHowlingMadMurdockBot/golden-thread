- **Known limit (Linux): a walled run can change the mode of its own write folder.** Under bubblewrap a sandboxed run
  can `chmod 000` the one folder it may write in, which locks it out of its own workspace until someone changes the
  mode back. It cannot remove or move that folder, and it cannot touch anything outside it; the macOS sandbox denies
  the chmod, so this is a difference between the two, not a way out of the wall. Accepted by the owner on 2026-11-24;
  the sandbox test skips the chmod probe on Linux. [tests: test_gt_sandbox_launch]
