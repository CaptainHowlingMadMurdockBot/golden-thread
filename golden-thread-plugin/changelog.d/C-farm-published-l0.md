- **Added: published gt files count as public (L0) for farming, so a review of gt's own code can go to a hosted engine
  through the broker.** One shipped list, core's `gt_published.py`, says what is published (what the public build and
  install ship; tests and dev tools never); the public build imports it and a test keeps install's copy lists equal to
  it. The owner signs the folder those files live in into the farm manifest (`source_root`, a new optional field: the
  review terminal asks for it, the Touch ID sheet shows it whole). A file counts only by its real path under that
  folder, with no link on the way, and only while the never-send list (`farm_never_send`) holds at least one word: an
  empty or missing list means no published file is L0 and no packet on the broker's packet route is below L2. A
  secrets-scan hit is still L3 and every level-map rule still raises.
- **Changed: a farm packet names its sources in a fixed header the broker reads** (never sent; no stamp file is used
  on that route, which sandbox mode cannot write anyway). The broker classes the task first, then the messages as
  sent, byte for byte against those files; the farm's system line and the first-pass review tool's fixed lines ship
  as packet scaffold. A numbered line is proven only when its number is that line's real number in the named file.
  `gt_farm_send.py ladder --source FILE` names the files, and the ladder's rung 3 predicts with the broker's own
  proof. The first-pass review tool now passes `--source` for files on its public list and no longer copies chunks
  into vault notes (`--scratch-dir` and `--keep-scratch` are gone); its packets no longer carry a file label.
