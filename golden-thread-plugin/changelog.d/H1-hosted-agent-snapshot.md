- **Added: the snapshot of a hosted agent run (hosted agent runs, phase H1; gt-farm 0.21.5).** New
  `gt_farm_agent_snapshot.py`. The session packs a repo folder's files into one tar in `~/.gt-scratch/farm/`
  (`pack`, applying the workspace copy's rules: no links, no `.git`, no secret-shaped files, no caches). The
  library the broker will call (`open_snapshot`) opens that tar by plain name the way `read_packet` opens a
  packet: no link followed, a regular file of yours with one link, its own size cap. It reads the tar as a
  stream and refuses links, hard links, devices, FIFOs, contiguous and sparse members, absolute paths, `..`,
  `.git` in any case, duplicates (also by case or Unicode form) and paths under a file. Total unpacked bytes,
  member count and file size are capped. Files are unpacked into a new mode-700 folder outside the home folder
  (the macOS per-user temp folder), every file and folder made relative to a verified folder descriptor with
  O_EXCL and O_NOFOLLOW. Every file, every path, the task, the test command and the allow and deny globs then
  go through the secret scan and the never-send list. A hit refuses the run, and so does a scanner that cannot
  load or fails, or a never-send list that cannot be read. Refused on anything but macOS with the seatbelt
  backend. The result is the run's descriptor: every path with size, sha256 and exec bit, the first-turn
  messages after the scrub (test command and globs rendered in), the engine's host and model, every cap, a
  canonical serialization and its sha256. Nothing calls it yet: there are no broker ops, no loop, no send and
  no approval window (H2 to H5).
- **Changed:** `gt_farm_agent.system_text` now builds the agent's system text, and the local loop calls it. The
  text the local loop sends is unchanged. With `allow` globs, which only the hosted descriptor passes, it adds
  one "Change only files matching" line.
- **Fixed: a `pack` that refuses or fails no longer leaves an earlier run's tar of that name** for a caller to pick
  up. Once the name is accepted, `pack` first removes the old file, and only if it is one `pack` itself would have
  written (your own plain file, mode 600, one link, a tar with `pack`'s headers). Anything else is left alone.
- Tests: test_farm_agent_snapshot.py 45 (new).
