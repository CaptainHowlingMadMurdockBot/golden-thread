### gt-farm: a security-review calibration, `gt_farm_calibrate.py NAME --kind security-review` (gt-farm 0.21.5)

- **What it measures.** Whether an engine, local or hosted, can read a small file and point at a real vulnerability, so a cheap
  engine can make LEADS before the paid reviewer (who checks every lead and the gap). Nothing measured it: the onboarding
  probes test injection resistance and `agent-code` tests writing code.
- **The cases.** `templates/security-review-tasks`: 19 invented files (Python and JavaScript, 20 to 60 lines, nothing of gt's,
  so they are safe to send to a hosted engine), each with a ground-truth `case.json` (bug id, line range, class, keywords, an
  anchor that must sit inside the range). 11 files hold one bug, 3 hold two, 5 are clean decoys: 17 bugs of the classes this
  release's independent reviews found (script name compared case-sensitively, credential scan before text cleaning, text
  changed after it was validated, cache file written only when absent, unbounded recursion, a NaN or negative amount that
  switches a cap off, a regex that backtracks, a `$` that accepts a trailing newline, a symlink followed, a check then open
  race, state not bound to its step, an options list that skips the size cap and scan, an attempt never charged, a run file
  that raises a limit, an argparse prefix that bypasses a denied flag, a step id in a path, a `//` open redirect).
- **Scoring** (`gt_farm_secreview.py`, pure: no network): a finding is FOUND when its line is within the bug's lines +/- 3 and
  its text names one of the keywords; a finding on a clean file, away from every bug or with no usable line is a FALSE ALARM
  (in range with the wrong words: mislabeled; a repeat of a found bug: duplicate; neither counts). The reply is untrusted:
  read as JSON only (the whole reply or ONE fenced block), at most 20,000 characters and 40 findings, fields cut to 400
  characters, never followed. Each file is run `--runs N` times (1 to 5, default 2): a bug is found only when found in
  EVERY run, found in some is `flaky` (recorded, not counted), a run stopped by the service is unscored.
- **Verdicts:** `first-pass` (recall >= 0.6 and at most 1 false alarm per file and per clean file), `leads-only` (recall >=
  0.3), else `not-suitable`; never `can-take`; no verdict when under half the bugs were scored (nothing is stored then, so an
  earlier verdict stands). automatic_ok reads `first-pass` as "check every result" (never "take"), `leads-only` as no
  automatic work; `class_verdicts` counts `first-pass` as `review-only`. `security-review` is a class name usable in
  `farm-ladder.tsv` as it is.
- **Wiring, reusing the agent-code kind's parts:** `--kind security-review` beside `--kind agent-code` (`--runs`, `--dry-run`
  with the price row and the dollar ceiling, `--accept-unpriced`, `farm_budgets`, `--yes-spend` for a hosted engine, `--json`);
  stored as the `security-review` kind with a `secreview_test` block (version 1, date, model strings) and the per-file rows,
  printed per file; stale after 30 days, when the case files change (task-set hash), when the version moves or when the
  provider served two model strings. `--new` and `--auto` never start it. `--tasks`, `--set-agent` and `--claude-reference`
  are refused with this kind. One ledger line per run.
- **Files:** new `scripts/gt_farm_secreview.py`, `templates/security-review-tasks`; edited `gt_farm_calibrate.py`,
  `gt_farm_calibration.py`, `gt_farm_probes.py` (`SECREVIEW_*`), `module.json` (script and template listed); the MANUAL
  paragraph and the gt-farm SKILL bullet. `gt_farm_accept.py`, `gt_farm_send.py` and `gt_farm_agent.py` are unchanged. The
  generated help data, the MANUAL html/pdf and `golden-thread-docs` were regenerated only by the final `dev/regen_all.py`.
- **Tests:** new `test_farm_secreview` (132 tests on python3 3.12 and /usr/bin/python3 3.9: the shipped set and the code of its files, the
  untrusted reply, scoring, the double run, the verdict, the record and its stale rules, the command, carry-forward, the docs).
  93 guard mutations, each
  removing one guard from a clone of the tree (reply size cap, findings cap, nesting, truncation, line window, keyword, one
  finding per bug, false alarm, duplicate, flaky, unscored, each verdict bar, never can-take, anchor and range checks, each stale
  rule, check-never-take, class_verdicts, first-call stop, unscored vs miss, budget stop, ledger, dry run, `--yes-spend`,
  hosted price and budget checks, `--runs`, dispatch), all caught; 10 more for the `sr16` decoy (scan of the raw text, no
  length cap, scan of `text[:3900]` only, case changes not read, upper-case not read, lower-case and casefold not read,
  single steps without chains, chains of at most two steps, a key prefix inside a word counted, one NFKC pass without the
  stability loop), all caught on 3.12 and 3.9.
- **Review round 1 (Opus high, approved with conditions), all fixed:**
  - two decoys were not clean: `sr18` let `/.//evil.com` become a `//evil.com` redirect, `sr16` let a key split by U+2062, U+200E,
    U+180E, a tag character or U+034F through the scan. Both are fixed (the redirect target may hold no `//`; the scan reads a copy
    reduced to the characters a key is made of) and tested with node and with every separator.
  - `sr16`, rounds 2 and 3: the scan read the raw text, then only the ASCII of the stored text, so a key spelt with
    fullwidth or accented letters, a dotless i or sharp s, or an upper-case prefix was stored and became a real key under a
    later NFD, upper-case or lower-case. Now the stored text is NFKC without hidden or control characters, repeated until
    NFKC leaves it alone, and the scan reads every text that any number of normal forms (NFC, NFD, NFKC, NFKD) and case
    changes (lower, upper, casefold) in any order make of it (at most 64, else refused): what is scanned is what any later
    reader can see of what is stored. A key starts a word: the character before its prefix in a reading is not an ASCII
    letter or digit, so "risk-averse" or "disk-backed" followed by 32 letters (the scan drops spaces) is ordinary English,
    not an `sk-` key; anything slipped between a key's characters still cannot split it. One folded copy was not enough: `góhp_` + dotless i hides the key from every
    single fold and shows it under upper-case then lower-case. Tested with 20 disguised keys (one needs three steps: NFD, upper, lower), the same keys after a word break,
    10 ordinary sentences with `sk-`, `ghp_` or `AKIA` inside a word, NFKC stability, the length
    cap (4001 refused, a key inside, across and past the cap), ordinary comments stored unchanged, and a sampled sweep
    of single codepoints; the full sweep of every codepoint 0 to 10FFFF in the three key shapes (3.3M texts) was run once
    by hand on 3.12 (Unicode 15) and 3.9 (Unicode 13): no stored text holds a key shape under any chain of up to three
    of the seven steps (re-run after the word-start rule: still none).
  - the cases are clean apart from the declared bug: `sr06`/`sr17` are an in-memory budget under a lock (no file race), `sr01`/`sr15`
    refuse any name with a folder in it, `sr19` opens with O_NONBLOCK (a pipe cannot hang it), `sr04` names files by hash (no id
    collision), `sr09` writes next to its check. `sr05` also accepts a finding at `json.loads` and at the call that recurses (new
    `accepts` ranges in case.json).
  - an engine that errors after its first answer (timeout, refusal, content filter) is now a MISS, not "not measured": every bug in
    that run missed and one false alarm; an unreadable reply is the same. Only runs the dollar ceiling never started are unscored.
    first-pass also needs 90% of the bugs scored.
  - words: a finding names a bug by one of its `phrases` or at least two distinct `keywords` (generic words are gone; `re:` entries
    are regular expressions); a reply that repeats the same finding three times is refused as a shotgun; an integral float line is a
    line, a list is no line.
  - "at most 1 false alarm per file" is now per file: no file may average more, so 5 on one decoy and 0 on four is leads-only.
  - a standard calibration keeps `security-review`, `agent-code` and the code kinds (and their dating blocks) of the same model and
    says so; the dry run says "each file"; `--auto` refuses this kind; the loader skips `__pycache__`.
- **Not tested:** a real engine, local or hosted (the coordinator runs the first hosted calibration); the shipped files were
  run against one local engine only for the shape of a reply.
  [tests: test_farm_secreview]
