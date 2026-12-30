### gt-hermes 0.1.0: Golden Thread for a Hermes agent host (new module, off by default)

Credit: based on PR #33 by CaptainHowlingMadMurdockBot. The module is rewritten for gt's vault layout, write broker and security rules.
It is **untested against a real Hermes host**; the tests drive it through a stand-in host.

- **Added: a Hermes memory provider with 14 tools.** The original contribution listed 52; the stubs, the aliases and the
  unsafe tools are left out. The read tools are `gt_help`, `gt_doctor`, `gt_list`, `gt_query`, `gt_digest`, `gt_review`
  and `gt_forget`, which lists matches and edits nothing. `gt_open` and `gt_close` change only the module's own 0600
  state file. The write tools are `gt_create` (a task or a handoff), `gt_work`, `gt_complete`, `gt_validation` (it
  appends) and `gt_promote` (a new page; it never overwrites). [tests: test_hermes_provider]
- **Every vault write goes through `gt_write_queue` and `gt_broker`.** A file another live session claims is held, not
  written. [tests: test_hermes_provider]
- **Every model-supplied path stays inside the vault.** Absolute paths, `..`, dot-folders and symlinks are refused.
  Slugs and ids must match strict patterns. [tests: test_hermes_provider]
- **Core rules are read from the vault's `core-rules/` at run time.** Vault text sent to the model is wrapped in a
  nonce-marked untrusted-data envelope, and model replies are never logged. [tests: test_hermes_provider]
- **No commit, push, LOTR or consent tool. The host config is never written.** [tests: test_hermes_provider,
  test_hermes_module]
- **Added: a pre-tool guard: a speed bump, not a boundary.** It refuses the common spellings of a few destructive
  shell commands, including `rm -rf ~`, `/bin/rm`, `find ~ -delete`, base64 piped into a shell and raw device
  writes, while `> /dev/null`, "endpoints" and "checkpoints" pass. It also refuses credential-shaped tool arguments,
  using gt's own shapes; dictionary keys and values split across arguments are checked too. The README lists what
  it misses. [tests: test_hermes_guardrails]
- **Changed during review (P6), before release:** [tests: test_hermes_review_fixes]
  - No write lands in a `core-rules/` folder at any depth, or in any file named `core_*`.
  - The drain runs without inherited Claude session ids, so another session's claim always holds.
  - Hidden characters are refused in arguments and paths, and task text cannot forge a field.
  - Text written by a Hermes model is labelled "recorded via Hermes, unverified" and quoted. File names and broker
    reasons stay inside the envelope.
  - Hard links, `.gt-locked` folders, `:` and a vault that is your home folder, `/`, or has no Core rules are
    refused.
  - Files are opened without following links.
  - The open project is kept per session, and gt's modules load under private names.
  - Promotions go to `Knowledge/` only.
- **Changed during review (P7 fix pass):** [tests: test_hermes_review_fixes, test_hermes_guardrails]
  - The vault must hold the Core-rules marker at the recorded path, the root `core-rules/` or the legacy place, and is
    never searched; a folder that holds the home folder is refused (a parent of the real vault was accepted).
  - Reads open every folder step by step without following a link (a swapped-in parent folder was followed).
  - gt's own `gt_*` imports are served from gt's folder; a `gt_*` module already imported from elsewhere is refused.
  - The guard also refuses `rm -rf ~/*/`, `cp`/`tee -i`/`>|` to a device, `systemctl poweroff`, `launchctl reboot`,
    osascript shut down, `shutil.rmtree` of a variable and `os.system('rm -rf ' + HOME)`; `echo 'rm -rf /' >> notes.md`
    and `{"api_key": "sk-REPLACE-ME"}` no longer refuse. The README lists what still passes.
  - A completed handoff carries `handled_by: hermes`; the handoff label keeps its capital H.
- **Changed during review (fix pass 2):** [tests: test_hermes_review_fixes, test_hermes_guardrails, test_gt_paths]
  - The guard's echo/printf/grep exemption now applies only to one plain segment (no pipe, list or substitution, no
    redirect into a hidden, start-up, cron or /etc file); only exact placeholder phrases pass the credential check.
  - The guard also refuses `cat img >& /dev/disk2`, `cp -t /dev/disk2`, `systemctl start poweroff.target`, a raw
    AppleEvent to loginwindow, `rmtree(path=...)`, `subprocess.run(['rm','-rf',home])` and `rm -rf ~/../..`; it no
    longer refuses `rmtree(tempdir)` in code that also names HOME, or `pytest -k 'rm -rf /'`.
  - gt's import hook is pinned to the folder `load()` used and is removed by the provider's `shutdown()`.
  - Reads open folders with O_SEARCH/O_PATH, and the Windows fallback checks the opened file's identity again.
  - A vault, or a folder holding home, is recognised by file identity, whatever its case.
  - **Changed (core):** `gt_paths.find_core_rules(record=True)` records only a canonical or legacy hit, never a search
    result, so a `vault_path` that is a parent of the real vault is no longer vouched for by a recorded path. A
    renamed core-rules folder is still found by search on each call but is no longer recorded.
- **Fixed (core): `gt_paths.find_core_rules` tries `<vault>/core-rules` and the legacy location before searching.**
  When no `core_rules_path` was recorded, the search could pick a planted `Knowledge/core-rules/` decoy.
  A hit at either place now returns before any search, and `/`, the home folder and a folder holding it are never
  searched. [tests: test_gt_paths_decoy, test_gt_paths]
- **Added (gt-hermes): PR #33 follow-on commits 6944e78 and c200daf, read side only.** `on_session_switch` carries the
  open project to the new session id on a resume, branch or compression (a reset, or no parent id, starts empty); the
  state stays in the module's own 0600 file and a failure never breaks the host's switch. Project slugs accept one
  nested level (`parent/child`), each part checked, symlinks refused, listed only when `child/README.md` exists. Still
  no project creation, and every vault write still goes through the write queue. Not taken: the PR's
  `<vault>/.gt` claims file, its repo-tree script lookup, its core-rules port and its adapter docs.
  [tests: test_hermes_provider (7 new), test_hermes_module]
- **Not run for this entry:** no test counts are claimed here; the release's own "How this release was tested" section
  carries them.
