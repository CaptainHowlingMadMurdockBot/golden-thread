- **Security fix (gt-farm): workspace clean-up no longer reaches outside the workspace.** `gt_farm_workspace.rmtree`
  removed a workspace, a fresh copy or a command's temp folder with an unwalled `shutil.rmtree`. Its retry handler
  called `os.chmod`, which follows links. A sandboxed command could run `ln -s OUTSIDE lnk; chflags -h uchg lnk` and
  the clean-up then changed the mode of a file outside the workspace (measured: 755 to 600). A FIFO at the temp
  folder's root hung the clean-up, and a deep chain of folders crashed it.
  - Where a wall exists (macOS seatbelt, Linux bwrap), the folder is now removed from inside the wall with gt core's
    `gt_sandbox_launch.remove_walled`, the folder its only write path. The unwalled rmtree and its retry are removed
    on those machines.
  - What the walled delete cannot remove (a `uchg` flag, a mode-000 folder) is left in place.
  - On a machine with no wall (Windows, Linux without bwrap), no command ever ran sandboxed, so the folder is removed
    as before; the retry never chmods a link.
  - Needs gt core 0.23.0 (`remove_walled`). With an older core installed, the folder is left and one line says so.
- **Fixed (gt-farm): ORCHESTRATE's toy repo.** `gt_farm_orchestrate` removed the repo, a sandboxed write path, with an
  unwalled `shutil.rmtree`; it now uses `gt_farm_workspace.rmtree`. Its snapshot and file reads open a path only as a
  regular file (`O_NOFOLLOW|O_NONBLOCK`, type checked on the descriptor): a FIFO a test run left in the repo hung
  verify, and is now seen as a change, never opened.
- **Closed by the core change** (writes strictly below a write path): a sandboxed command can no longer swap the
  workspace or its temp folder for a link, which had sent the next `run_command` and the host-side `list_dir`,
  `read_file` and `write_file` into the link's target.
- Tests: test_farm_workspace.py adds 5 (a locked link in the workspace and in the temp folder, a 1200-deep chain, a
  FIFO in the temp folder, the workspace swapped for a link); test_farm_orchestrate.py adds 1 (a FIFO in the repo).
