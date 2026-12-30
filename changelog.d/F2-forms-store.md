### The forms store, bundles and sources (gt core, design-27 D10 package F2)

- **New: the gt-forms store** in `~/.claude/golden-thread/forms/` (this machine, never the vault; folders 700, files
  600, never written through a link): `forms/NAME.json` (the current definition), `history/NAME/<sha16>.json` (every
  saved version, content-addressed; at most 20 per form, oldest first, and never one a workflow or guide pins) and
  `index.json`, whose shape this package defines: `{"v": 1, "forms": {NAME: {"origin": "you" | "imported",
  "enabled", "version", "form_sha", "saved_at", "adopted_from": null | {"label", "sha", "at"}, "adopted": [SHA,
  ...] (imported forms: every sha you adopted)}}}`. F1's reader now
  checks `v`; any other index reads every form as imported (the stricter origin). `gt_form.py save FILE --base
  SHA|none` validates the whole form, refuses a name gt ships (read-only) and a base that is not the stored form
  (409), and sets `version` itself; `list` and `history NAME` show what is there. A pinned form resolves only from a
  history file whose content hashes to the pin; an imported form's pin resolves only for a sha you adopted (never
  its unreviewed original, and an adopted sha keeps resolving after later edits). gt's own forms are found from the
  installed hooks copy too (the MANIFEST beside the hooks folder names them; their bytes come from gt's release in
  the plugin cache), so a name gt ships is never saved over or imported. History pruning deletes nothing when the
  scan for pins could not read everything (too many files, a file too big, a link, an unreadable file or folder, a folder too deep), and it reads
  `GT_WORKFLOW_HOME` as gt-workflow does.
  [tests: test_gt_form_store]
- **New: bundles, the vault copy, import and adopt.** `gt_form.py export NAME [--out FILE | --vault V]` makes a
  `NAME.gtform.json` bundle (`bundle`, `kind`, `name`, `author_label`, `created` (a date), `content` without its
  version, `sha256`): never answers, drafts, approvals, paths, history or the index; a home-folder path or a key shape
  in the form is refused and named by its path in the document. `--vault` writes `Forms/NAME.md` through the vault
  write queue and the broker, as gt-workflow's export does. `import --file F | --from-folder DIR [--name N] | --vault V
  --name N [--sha S]` treats every bundle as untrusted: size-capped before it is parsed, never read through a link,
  hash-checked, validated as an imported form (no secret field, no target outside the user-form list), never
  replacing a name (gt's or yours), landing disabled with `adopted_from` recorded; nothing in it runs, and a folder is
  listed and copied from, never used in place. `adopt NAME --sha S` (at a terminal you are at, after a review and a
  y) shows everything the form carries (every field key, defaults, sources, notes, pages, the target), refuses a
  wrong sha before it asks and needs a terminal on stdin and stdout; it enables the form bound to the sha you
  reviewed (409 when it changed); a later save disables it again. Until then `fill` and `check --answers` refuse
  the form (`show` previews it), also when it is named by its path in the store, which now reads as the stored,
  imported form. A bundle that is not plain JSON text (a lone surrogate) is refused alone, never the folder
  listing; the home-path check looks past soft hyphens, joiners and line breaks. [tests: test_gt_form_store]
- **New: the source table and the modules' `source` verbs.** `gt_form.py source NAME [ARGS_JSON]` and
  `SourceReader` read the closed table of sixteen form sources. Arguments are checked by their own rule (a
  connection id by the `connection-id` pattern, and again by LOTR's own rule) before any command line is built;
  module sources run only the module's new `source` verb (`lotr_ui_wizard.py`, `gt_farm_wizard.py`,
  `gt_workflow_ui.py`), the installed release's MANIFEST-listed copy, with no shell, a clean environment, 60 s and
  256 KiB; answers are cut at 500 items (counted), hidden characters stripped, key shapes hidden, and an item whose
  value would change dropped; one read per source per page every 2 s. Core sources: your enabled forms, the vault's
  projects, the installed personas, and the settings a guide may change (every registered setting but the locked,
  terminal-only ones). Without D8's `lotr ops` or the workflow catalog, `lotr.ops` and `workflow.suggestions` read
  "unavailable" in plain words; `farm.detected` lists loopback engines only; a module's answer is marked
  `untrusted`. [tests: test_gt_form_sources]
- **One gate decides whether a stored form may be used** (`store_trust`, through `form_use`): `fill`, `check
  --answers`, `show`'s trust mark, the forms.saved source and every pin go through it. Where a file sits is found by
  identity (device and inode) and a direct lookup of the one store file its name names (no folder scan, no cap), so
  a path in another case, a relative path, a symbolic or a hard link to it is the stored form, and a file in the
  store that resolves to no form is refused. It may be used only at a sha you accepted (your own form at its current
  sha or one save recorded in the entry's new `saved` list; an imported form at a sha you adopted). The gate hands
  back the bytes it hashed and the form is built from those, so the file is read once. An import not yet adopted, one of its unreviewed history versions and a
  file changed outside save are refused, and `show` marks them untrusted. A module source's answer is marked
  untrusted whether it succeeded or not. [tests: test_gt_form_store, test_gt_form_sources]
- **BREAKING:** an index entry of an imported form written before this build has no `adopted` list, so none of its
  shas resolve and it cannot be filled until it is adopted again; an entry of your own form written before this build
  has no `saved` list: the version that entry records as current stays yours (the next save, changed or not,
  writes `saved` starting from it), and every older version is refused, with words that say to save the form again
  (not to adopt it) (no migration, no shim). A file outside the store with
  more than one name (a hard link) is refused unless it is a store form's own file. `_store_origin` is removed.
- **No limit in the forms store fails open.** The store lookup walks up a path to its top, however deep; a file
  outside the store is opened once (never through a link) and those bytes are used; a path holding a NUL is refused.
  Every remaining cap refuses or drops: the saved and adopted lists keep the newest 100 (older ones are refused), a
  file over 128 KiB is refused, the pin scan's file count, file size and depth make it incomplete (no pruning), a
  bundle over its cap is refused, a folder over 50 bundles says the rest were not read, and a source item over a
  cap (text, list length, keys, nesting) is dropped and counted. Listings (history, list) have no cap.
- Mutation guard: `dev/mutate_d10.py` gains rows M18a, M18b and B1-B128 (B49-B74 are the independent review's neighbour rows) (each fails a named test with only that
  guard removed); it now copies gt-lotr and gt-farm too, so a module row edits a copy, never the tree.
