- **Added: confined runs without Docker (design D7 v5, build 1a).** New core `gt_confined.py` (with its in-box
  supervisor `gt_confined_runner.py`, passed with `-c`, never read from disk in the box) is the door for code the owner
  did not type. macOS: each run gets a box (a temp folder outside the home) and a box TAG, a real empty file in
  `~/.claude/golden-thread/state/confined/tags/` beside `ctl`; the profile denies that folder to every box (read and
  write) and allows only the box's own tag, so `sandbox_check` by pid labels the box's processes. The supervisor proves
  it is inside its own box (parent, host EPERM, sandboxed, own tag, ctl denied, its process cap), writes START, runs the
  command, writes END, then loops the fenced `__kill(-1, SIGKILL, 0)` until ESRCH and writes CLEAN. The lines travel on
  a pipe only the supervisor holds. The host then scans the user's processes (real and effective uid, newest first,
  20 passes; a pid labelled in any pass is a stray). END without CLEAN, no END, a duplicate or out-of-order line, a
  stray or a disk-cap trip is a `fail` with the box kept for a 10-minute cool-down; no START, a nested sandbox, a
  missing tag (`unknown-label`) or a missing private call is `infra`. gt never kills a process it found by scanning:
  `gt_confined.py strays` lists them for you. Above 64 live strays, below the disk floor or with an unknown tag,
  `select()` says `pause` and lifts by itself. Linux (bwrap, pid-namespace teardown) is written but UNVERIFIED; Windows
  has no backend yet.
- **Found and handled (measured 2026-11-22):** a same-user zombie anywhere on the Mac (the kernel counts zombies as
  found for `kill(-1)` and skips the sandbox check for them) keeps the cleanup from ever seeing ESRCH. A box can always
  kill its own processes, so a cleanup that says DIRTY while the host's scan finds no live process of the box is
  `infra` ("reap unconfirmed"), never `ran` and never a strike; the verdict rests on that run's own evidence alone (no
  second look at the zombie). DIRTY with a stray in the scan is still `fail`.
- **BREAKING: `gt_test_run.py` runs the test file confined by default.** The current folder is copied into a box (links
  kept as links; `.git`, `.env`, keys and specials skipped, the names compared without case or compatibility forms, so
  `.ENV` and `SERVER.PEM` are skipped too; 1 GB per file, 2 GB and 200,000 entries in all, each file judged on the open
  file and never read past that size) and the file runs there with the box's HOME and no network. No confined backend
  (Windows, a nested sandbox, a pause) or a file that kept changing through three more copies ("changed while
  copying"): exit 3 with the reason, nothing runs. `--host` runs it on this machine as before, only after
  `gt_integrity.require_presence` (presence proves only that a terminal is open, not who typed the command); the JSON
  says `"where": "host"` or `"box"`.
- **Changed: gt_worker's scratch check** (`accept_cmd`) runs through `gt_confined.run` in place on the scratch folder;
  no backend is still "accept_cmd not run: no usable scratch sandbox", and code that misbehaves in the box fails the
  check.
- **Changed (launcher, `gt_sandbox_launch`): keyword-only D7 options, all off by default** so every direct caller
  (`gt_island_scan`, the doctor's sandbox-python probe, `gt_disposable`, `gt_review_loop.rm_walled`,
  `gt_farm_workspace.run_command`, `review_gates._walled`) keeps exactly its old profile: `signals="same-sandbox"`,
  `box_tag`, `pass_fds`, an absolute `nproc`, `stop_grace`, `exit_drain` and `watch` (gt_confined only; a static test
  enforces it and forbids `**kwargs` passing them through), `shm="narrow"` (opt-in), and `network`
  (`{"port": N, "host": "localhost" | "*"}`, SBPL takes no other form) with `engine_session` (the CLI binary as one
  literal read, the timezone database, no writes to `ws/.claude` or the config dir's `settings*.json`) for the codetest
  engine session in build 1b. A write path that holds the tag folder is refused.
- **BREAKING (launcher): a resource limit that cannot be set now fails the launch** (`isolated: false` with a
  `reason`) instead of being skipped silently, for every write-mode caller. An absolute `nproc` is set as soft = hard
  exactly and never lowered quietly to the hard limit.
- **Process cap for a box:** `min(live + 512, kern.maxprocperuid - max(256, kern.maxprocperuid / 4))`, set by the
  launcher's preexec on sandbox-exec and checked by the supervisor's fence; infra when it leaves fewer than 128 free.
  `live` is read at each launch, so the second term is the absolute ceiling strays from many boxes share.
- **Tests:** `test_gt_confined.py`, `test_gt_confined_launcher.py`, `test_gt_confined_callers.py` (new);
  `test_gt_test_run.py` (updated for the confined default, exit 3 and `--host`).
- **Known limits (tracked):**
  - The copier holds one open folder per level, so a tree nested deeper than the soft open-file limit (256 under
    launchd) cannot be copied: exit 3.
  - A file deleted between the folder listing and its own lookup (an editor's or build's temp file) stops the whole
    copy: exit 3, run it again.
  - A DIRTY cleanup with an empty scan removes the box and its tag at once (no cool-down), so a later scan cannot
    re-check that box.
  - The copier writes every byte (no APFS clone): a clone would carry the source's flags, such as user-immutable,
    into the box.
- **Not in this build (1b and 2):** the codetest engine session in its box and the fixture command through
  gt_confined, the farm workspace (`run_command` through gt_confined, `allow_unisolated` deleted), the in-place hidden
  test copy, the per-test B0 table and `EXPECTED_UNCHECKED` in the base kit, the review loop, Docker, settings, the
  doctor's confined-run row, SECURITY.md and MANUAL.md sections, MANIFEST entries for the two new core files.
