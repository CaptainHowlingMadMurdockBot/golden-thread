- **BREAKING, gt-farm: the code test takes only an engine you marked trusted.** `gt_farm_codetest.py` runs a real
  `claude` session against the engine, which carries the CLI's own text and what the engine's commands print on this
  machine, and `--claude` can name any program. That is not "gt-farm's shipped test text only", so an untrusted engine
  is refused before it is contacted (`gt_farm_table_write.py set-cells --engine NAME --trusted yes`).
- **gt-farm: a code test session no longer tells the engine your home path.** The CLI sends its working directory,
  which was under `--out` (by default under your home, so it named the account). Sessions now run in a private folder
  under `/tmp`, removed afterwards; results and diffs still go to `--out`. Still sent to a trusted engine: platform,
  OS version, shell, and the output of walled commands (system files, your numeric user id).
