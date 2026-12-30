- **Changed: the review kit's wall is read-only (design d11 revision 8, phase W; dev only for the kit).**
  `dev/review_gates.py` gives every walled run (each test file of `tests --sandbox` and `seatbelt-qualify`, each
  checker of `docs --sandbox`) its own box: a fresh folder under a temp root that is never under HOME, holding a
  `cp -c` clone of the input tree (a read path of the write-mode profile, so a write into it gets EPERM) and a scratch
  HOME (TMPDIR inside it), the only writable path. The box itself is never writable by the run. Afterwards it is
  deleted inside the wall; the kit never opens, lists or stats anything a walled run could write. Before, the input
  tree itself was a write path of every test file's run, and the docs step copied into a folder an earlier walled
  checker could write.
- **Changed: results come back by pipe only.** Exit code and output, stdout capped at 8 MiB (a capped stream is a
  failure). Under unittest the report (stderr) is folded into stdout inside the wall. Under pytest the junit file is
  read inside the wall (`O_NOFOLLOW|O_NONBLOCK`, regular file by `fstat`, at most 8 MiB) and streamed on stdout in a
  frame; a link, a FIFO, a device, an oversized file or a document with a DOCTYPE or ENTITY is a test failure.
- **Changed: docs.** For each tree a copy with this tree's four checkers copied in is built before that tree's
  walled checkers; each checker runs on its own read-only clone of it. Output lines blank the clone's path as
  `<tree>`, so the item's and the base's failure lines compare equal.
- **Added: `WRITABLE_TREE_TESTS`**, one data list of the test files that cannot pass on a read-only tree, with the
  measured reason for each (test_gt_doctor_postinstall, test_gt_translator_exec, test_guest_probe,
  test_install_vault_upgrade). Each still gets its own box. `tests` reports `"tree": "read-only"` or
  `"writable-clone"` per file.
- **Added: `gt_sandbox_launch.remove_walled(path, timeout)`** (core). It deletes a folder from inside the write-mode
  wall, the folder its only write path, walking by chdir and names: no link followed, no FIFO opened, no recursion,
  no long path (`/bin/rm -rf` inside the seatbelt stopped with "File name too long" on a 1200-deep chain). With no
  wall it removes nothing.
- **Fixed (core): the launcher caps output while it reads it** (POSIX). It keeps the first and the last `max_out`
  bytes as the stream arrives, with the same head-and-tail result as before. A child printing 300 MB grew the parent
  to 774 MB before.
- **Fixed (workflow): `run_kit` gives the kit its own temp folder.** Before, TMPDIR was the kit's HOME, so every
  walled clone sat under HOME, whose read paths the launcher drops, and every walled run failed. `run_kit` now deletes
  that folder with `remove_walled`. The workflow MANIFEST.json is stale until the staging merge regenerates it.
- **Fixed (dev): full_pass's unittest parser** blanks lines over 4 KB before its regex, which was quadratic on a long
  blank line after a test name (200 000 blanks: 40 s, now under 5 s).
- **Fixed (core): /usr no longer reopens /usr/local or /opt/homebrew in write mode.** The launcher derived "/usr" from
  /usr/bin/python3 and granted reads on all of it, so a walled run could read /usr/local/etc (measured: an openssl
  config). /usr/local and /opt/homebrew now count as hidden, so "/usr" and "/opt" are dropped as too broad; their
  library folders stay open through READ_ALLOW. `probe_sandbox_python` now deletes its walled temp folder with
  `remove_walled`, which also removes a folder whose own entry was replaced by a FIFO or a link.
- **Fixed (core): a write path's own entry is no longer writable from inside the wall** (seatbelt). Writes are granted
  strictly below each write path (`(regex #"^ROOT/")`), not on `(subpath ROOT)`, so a walled command can no longer
  `rmdir ROOT; ln -s VICTIM ROOT`. Before, every later `realpath(ROOT)` followed such a link: the next run's grant, the
  farm's host-side tools, and `remove_walled`'s own grant. A setsid daemon flipping the root emptied a folder outside
  the box in 3 of 6 trials. mkdir, mv, ln, rm and a Python import below the root still work. bwrap already had this
  property: a bind mount's root cannot be removed or renamed from inside. `remove_walled` now empties the folder inside
  the wall and removes the folder itself with a plain `rmdir` in the caller, which never follows a link.
- **Install order:** the loop and the kit need the gt core that has `gt_sandbox_launch.remove_walled` (0.23.0). The
  loop finds the INSTALLED core first; with an older one installed, `run_kit` prints one line and leaves its temp
  folder. Install gt core 0.23.0 before running the loop.
- **Known limits (tracked, not fixed):**
  - The walled delete gives up, and leaves the box, on a folder of mode 000 or 500, a `uchg` flag, a path over about
    16 KB, an extremely wide folder, or a `setsid` leftover still writing.
  - A `setsid` process a walled command leaves behind outlives `run()`. It can write only below its own write paths,
    which are deleted or left, never read.
  - The brew prefixes hidden from the interpreter-prefix grant are /usr/local and /opt/homebrew; a MacPorts /opt/local
    is not on the list.
  - full_pass's unittest parser is still super-linear within one 4096-byte line: about 36 to 44 s worst case per
    file.
  - Not tested: Linux with bwrap (the strictly-below grant is reasoned, not measured, there), Windows (no wall, so the
    box stays), and mount-point tricks.
- **Not yet (needs gt_review_loop.py):** the once-per-gate wall probe and its park signal, the base-copy comparison,
  the single-test kit kind for failing-first, and removing `run_one_test` and `run_test_file`.
