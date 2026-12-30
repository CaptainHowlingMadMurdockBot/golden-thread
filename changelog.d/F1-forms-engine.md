### The form engine (gt core, design-27 D10 package F1)

- **New `gt_form.py`**, the one form format every guided path, the Workflows page's form creator and gt-workflow will
  share: declarative JSON (format 1), typed fields (text, longtext, integer, number, boolean, choice, multi, date,
  connection, op, info, secret; binding and condition for the workflow builder only; no hidden type), optional pages,
  `when` with gt-workflow's five operators (at most 4 deep, 16 tests), named patterns only (no author regex), a closed
  table of transforms that agree with the farm wizard's own rules, closed tables of sources and targets, and limits on
  every part (a definition over 32 KiB, or a text over 128 KiB before it is even parsed, is refused). Answers to hidden
  fields are dropped; defaults are marked "(preset by the form)" on the generated review; `form_sha` ignores `version`.
  Commands: `fill` (numbered choices, `<` goes back, `--out` writes the answers 600), `show --json` (a data envelope; an
  imported form is marked untrusted), `check [--answers]` (exit 3 on problems), `patterns --json`. Problems carry codes
  F1-F13 with a plain sentence and the path. [tests: test_gt_form, test_gt_form_security]
- **No secret is collected.** A `secret` field (gt's own shipped forms and guides only) hands the person to `lotr secret
  put NAME` as a child on the same terminal (never `--force`), after their yes, journaled first on the new surface
  `form`; no journal, no child. Every answer and every definition string is credential-scanned (the scanner is loaded
  by path beside the engine; if it cannot load, nothing is accepted) and a hit is refused without being echoed.
  [tests: test_gt_form_security]
- **The taint rule, in one place for every runner** (`validate_steps`, `slot_problems`, `render_terminal`): a change
  payload and a terminal argument take only what a person saw or typed (form answers, `form` step outputs, inputs of an
  attended start, earlier change results, `run.*`). Outputs of farm, claude, agent, judge, LOTR, run and check steps
  are refused there; a judge's output never reaches a write or consent call, directly or through another step; each
  judge's fallback form must ask for every reply property a later step uses; inputs of a run started by an event, a
  `then` chain or a `wait` are untrusted for payloads. User-made and imported forms target only farm-engine-add,
  lotr-connect (github, jira, m365, template, url), workflow-create, task-add and project-create. [tests: test_gt_form_security]
- **BREAKING: the console's "Run this in a terminal" rule now lives in `gt_form.py` in gt's hooks folder.** gt_ui's run
  route loads `run_locked_refusal` from `~/.claude/golden-thread/hooks/gt_form.py` only (a plain file there; never
  beside gt_ui, on sys.path or from an environment variable). Until install.sh has put it there, every `gt_settings.py`
  and `gt_workflow.py` command on the page is Copy only (fail closed). `mc_remote` joins the fixed list of locked
  settings, and gt_settings' `TERMINAL_ONLY` is read by parsing the file beside the engine, never by importing it.
  No shim. [tests: test_gt_form_security, test_gt_ui_run_fix]
- **The command journal gains the surfaces `form` and `judge`**, and `gt_form.py` and `gt_judge.py`
  join the hooks-folder list (the last arrives with its package). [tests: test_gt_form_security]
- **Hardened after the independent review (round 1):** the R5 rule compares script and setting names case-folded, and
  the run route refuses a script not named exactly as on disk (`gt_Settings.py` on a case-insensitive disk); the
  credential scan sees each text as given and as cleaned (a zero-width, bidi, soft-hyphen or control character can no
  longer split a key past it) and runs in overlapping windows after the length caps, so its cost is linear; references
  are found with a linear scan; every string kept in a definition is cleaned and everything printed (review, prompts,
  problems) is escaped, and a key-shaped name is never echoed; a workflow's lotr-connect takes only a literal service;
  any argparse abbreviation or `=` form of a denied flag is refused; `fill --answers-in` is checked before it is shown
  and keeps its marks (a prefill is never "typed"), and `fill` needs a terminal; a form is gt's only when the release's
  MANIFEST lists its hash and no link leads to it; a judge never joins a guide that enables, adopts, imports or sets,
  never reaches a write through a check step or its `select`, and its fallback fields must be required, always shown
  and of the reply's type; info-action references are checked; `form_sha` is of the definition as written, the format
  must be the integer 1, nesting is bounded, NaN and infinity are refused, a corrupt store index means imported,
  `check --answers` refuses a record made for another form, TERMINAL_ONLY is read with Python's assignment rules, and
  lotr is used only from a release whose MANIFEST lists it. [tests: test_gt_form_review1]
- **Review round 2: a definition is checked exactly as it is kept.** Its text is never cleaned behind the checks:
  any key or string holding a hidden character (a control, format, direction, separator or private-use character, a
  variation selector, a grapheme joiner or a filler that prints as nothing) is refused, so two payload keys can no
  longer collapse into one (`service` + zero-width space became `service`: stdio) and a reference can no longer appear
  only after cleaning. A newline and a tab stay allowed in a description, an info text and a default. Answers are
  still cleaned first, and the cleaned copy is what is checked and kept. The credential scan runs the token shapes
  (a JWT of any length) over the whole text, the rest in windows. A
  judge never joins a guide with a terminal step that sets a setting, the model policy, or touches the seal or the
  journal. [tests: test_gt_form_review2]
- **Review round 3 (owner ruling: ordinary text is not refused):** the hidden-character rule is a pinned table (the
  same verdict on every Python) applied by place: strict for keys, ids, names, references and choice values; payloads,
  arguments and step text may hold a newline and a tab (all 21 shipped gt-workflow templates validate clean);
  display-only text may also hold joiners, soft hyphens and line breaks. A one-line field's default with a tab or a
  line break is refused, never kept shortened. Answers are no longer Unicode-normalised, so a choice written
  decomposed can be answered. The keyword rule runs over the whole text in linear time (a quoted value of any length),
  a wrapped, indented paste is joined for the scan, and the no-judge terminal list (now with gt_launch and gt_upgrade)
  is read from the terminal table. Not caught, stated: a PEM body without its header line. [tests: test_gt_form_review3]
- **Review round 4:** the key-word rule (F7) reads display text with its display-only characters removed
  (`to<soft hyphen>ken` is `token`); every key not listed as display or value text stays strict (lotr connection
  and op, check target, agent, secret name); a shell line and arguments keep newlines, tabs and CRLF; the scan again
  sees white space shortened (a bearer or basic-auth shape padded with spaces); the pinned table adds the braille
  blank, the Khitan filler, shorthand and musical format characters, the specials U+FFF0-FFFB and the rest of the
  tag block. [tests: test_gt_form_review4]
- **Review round 5:** every word rule on display text reads the views one helper builds (line breaks, tabs and CR
  as spaces, never deleted; and that with the display-only characters deleted), so `password` split by a line break
  or a soft hyphen, or a `key` joined by a deleted mark, is still seen; a terminal argument's literal text around a
  reference keeps to the word rule; the command and Copy lines are built from escaped words (no raw CR or ESC).
  [tests: test_gt_form_review5]
- **Review round 6:** the key-word rule (gt_form's F7 and the page's secretFieldWhy, one regex source pinned equal)
  refuses plurals, trailing digits, joined forms (passkey, sshkey, apikey) and `_key` ids, with ASCII-only word edges
  on both sides and ASCII-only case folding in Python; keyboard, monkey, turkey, hotkey, Keynote, passage and
  Passport still pass. [tests: test_gt_form_review6]
- **Review round 7 (the word rule as a superset of the pre-round-6 rule):** the long words (password, passphrase,
  passwd, passkey, secret, token, bearer, credential, and api/private/ssh/access/auth/openai + key) match anywhere,
  so joined and camel-case words are refused (mysecret, dbpass, accessToken, clientSecret, authkey, openaikey); a
  bare "pass" keeps only a trailing edge and a bare "key" ASCII edges (`_` counts as one), plus a camel-case Key rule
  (deployKey). Owner rulings of 2026-11-16: the rule also reads info text, the form title and every description
  (server and page); and an allow list of honest phrases, owner-approved on 2026-11-16, is blanked out of every text
  before the rule runs, on server and page: tokenizer, Secretary, Issue key, Max tokens, Sort key, Primary key, Key
  results, Bypass the cache, Pass count (exact phrases, exact case, whole words; never a bare word, so "key" alone is
  still refused). [tests: test_gt_form_review7]
- **The secret-word rule redesigned (owner decision 2026-11-16, after review round 8):** the rule is a guardrail for
  the form-creation tool and a prompt for the reviewer at adopt, NOT a security boundary (anyone can write a form by
  hand). The real defences are an imported form staying off until it is adopted, the terminal review that prints every
  word of it, and the credential scan of every typed answer. It REFUSES (F7) only in a field that takes typed input
  (text, longtext, integer, number, date, connection, op, a choice or multi with a source): its label, id, placeholder
  and help. Every other text (info text, the title, descriptions, choice labels and values, defaults, preset notes,
  page titles, boolean labels, the label of a static choice) only WARNS: `form_warnings` lists each (where, the words,
  the text), `show`, `check` and the terminal adopt review print them loudly ("WARNING: this text asks for a secret
  (the word 'token'): ...") before any question, and the json carries `warnings`. A form with warnings only imports
  normally (still off until adopted). The rule maps every Unicode space to a plain one and also reads an NFKC view
  (fullwidth letters); lookalike letters from other scripts are out of scope. The owner-approved allow list now
  counts only as an exact whole text (the phrase-blanking code is gone). The page keeps the hard rule for its input
  fields and exports `secretWordsIn`; F3 must show the warnings as a banner: "This form asks for a secret in its
  instructions. Only continue if you trust who sent it." [tests: test_gt_form_review8]
- **Known, not fixed (tracked):** a form counts as gt's when the release's MANIFEST.json lists its hash, and lotr is
  taken from the newest gt-lotr release whose own MANIFEST.json lists it; both MANIFEST files are plain files this
  user can write (mode 644) and gt_integrity's seal is not consulted, so a same-user process can plant a release
  (for example gt-lotr/99.0.0 with its own MANIFEST) and be chosen. The fix is to check the sealed record when
  integrity is on (F2 owns the store and shipped-form lookup; the lotr locator moves with it). [no-test: tracked]
- **Tests:** Python 3.12 and 3.9, the same counts, all pass: test_gt_form 31, test_gt_form_security 69,
  test_gt_form_review1 42, test_gt_form_review2 13, test_gt_form_review3 13, test_gt_form_review4 5, test_gt_form_review5 5, test_gt_form_review6 4, test_gt_form_review7 8, test_gt_form_review8 11 (new), and the suites the edits touch: test_gt_ui_run_fix 37 (its fixture now puts
  gt_form.py in the sandbox hooks folder), test_gt_exec_audit 57, test_gt_components 72. Mutation guard
  `dev/mutate_d10.py` (copies the tree, never edits it): F1's 180 mutations, each removing one guard, all caught.
  At that round test_check_wiring_coverage (3 tests) was red:
  two files listed for the hooks folder had not shipped then; the listing was corrected later.
  [no-test: counts]
- **Not built here (later packages):** the form store, history, bundles, imports and the source providers (F2); the
  page renderer, the guide routes, the gate client and `gt_form.py guide` (F3); gt-workflow's new step kinds (F4); the
  judge runner (FJ). `fill` shows a change or workflow target's review but does not apply it (that is the gate's, F3).
  Not tested: Windows (the pseudo-terminal tests skip there), a real LOTR store. [no-test: a statement of what was not
  built or tested]
