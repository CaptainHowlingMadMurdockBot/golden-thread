---
name: gt-setup
description: "Finish installing gt from inside Claude Code, no terminal: pick modules, security level and vault, then run the installer. Use when the user says: finish the install, install all the modules, add a module, remove a module, gt is not set up, I just installed gt from the marketplace. For a vault or project wiring only, use /gt:gt-init."
plain:
  - cmd: "/gt:gt-setup"
    does: "Finishes the Golden Thread install from the prompt: modules, security level, vault."
    how: "Asks whether to install everything, pick modules or keep core only, then the security questions and where your vault lives, and runs the installer with your answers. You never open a terminal or install a plugin one at a time."
    when: "Right after /plugin install gt-all@golden-thread-plugin (or gt alone), or any time you want to add or remove modules."
    next: "/gt:gt-doctor"
    hear: "finish the install|install everything|install all the modules|add a module|gt is not set up"
model_intent: balanced
---

# Golden Thread Setup

**Under gt sandbox mode** (the session-start line says SANDBOX MODE; `gt_settings.py get sandbox_mode` prints `on`) Claude's shell cannot write `~/.claude`, so setup cannot run from here. Every step below that runs the installer is then a terminal step: ask the questions as usual, then give the user the exact command to run from a terminal.

| Shell step | Under gt sandbox mode |
|---|---|
| `gt_setup.py …` | **terminal**: it runs the installer, which writes `~/.claude` |
| `gt_chatgpt_login.py …` | **terminal**: it opens a browser and keeps the sign-in in the Keychain |
| `gt_key_put.py …` | **terminal**: it reads the key file the person names and writes the Keychain |
| `gt_farm_models.py …` | **terminal**: it writes the farm service table and settings |
| `gt_model_route.py …` | **terminal**: it reads and writes the model routing under `~/.claude`. Give the person the exact command |
| `gt_settings.py set …` | **terminal**: it changes a setting, which sandbox mode write-protects. Give the person the exact command |


Claude Code installs plugins; it cannot wire hooks, install gt's scripts, record a security level or create a vault. `install.sh` does those, and until 0.21.3 only a terminal could run it. This skill is the prompt route to the same installer: you ask the questions here, then run it with the answers. It is the machine-level half of
`/plugin marketplace add <github repo>/golden-thread.git` then `/plugin install gt-all@golden-thread-plugin`, and it is safe to re-run (to add or remove modules, or to change a choice).

Everything is driven by `gt_setup.py` in this plugin's `scripts/` folder. `<base_dir>` is the path in the `Base directory for this skill:` header; resolve `<base_dir>/../../scripts/gt_setup.py` to an absolute path before running it.

## Step 1 — Look at the machine

```bash
python3 <base_dir>/../../scripts/gt_setup.py plan --json
```

Read `set_up` (installer already run?), `installer` (null means the checkout holding `install.sh` could not be found: tell the user, ask for the `golden-thread-plugin` folder of their checkout, and run everything below with `GT_INSTALLER=<folder>/install.sh` in front), `modules` (name, summary, default, `in_bundle`), `module_question` and `vault`. If `set_up` is true, say so and ask whether they want to change modules or choices; otherwise carry on.

Also read `claude_code`: when `needs_update` is true, say its `say` line before anything else and recommend updating Claude Code first (`claude update`, then `claude --version`, then restart and run /gt:gt-setup again); the install still works from 2.1.292, so it is the person's choice to go on. When `version` is null nothing was read: say nothing about it.

## Step 2 — Ask, one question at a time, with AskUserQuestion

0. **Express or customise?** (phase 134) Ask this first, as one AskUserQuestion, and never choose it for them:
   - **Recommended**: every module and the installer's own defaults, the same as `install.sh --accept-defaults`. Say that the security level will be `strict`. Skip items 1 and 2 below; ask only the vault (item 3), then show the review screen and run `gt_setup.py run --recommended` (Step 3).
   - **Starter**: the small install for someone who is not a power user (core only, three questions, nothing scheduled, no sandbox, no credential helper, no git hooks path; undo with `install.sh --uninstall`). Ask only the security level (`lockdown`) and `model_profile`, the same way as item 2, then the vault (item 3), then run `gt_setup.py run --starter --set lockdown=<level> --set model_profile=<size>` (Step 3).
   - **Customise**: items 1 to 3 below, as before.
1. **Modules** (`module_question`): "Install everything (recommended)", "Choose modules", "Core only". Show each option's `explain` line. Never skip this question or answer it for them (in Customise).
   - Choose modules: ask which of `modules` they want, in AskUserQuestion's multi-select form (it takes up to four options per question, so group them: put the ones with `in_bundle` and `default: on` first and ask in as many questions as needed; the summary of each module is the option's description). `farm` and `lotr` are not in the everything bundle; offer them only here, and say that `lotr` is a gateway to GitHub/Jira/Microsoft 365 with its own setup.
2. **The installer's own questions.** Run `bash <installer> --questions --json` and ask each one exactly as `/gt:gt-init` does in its "Install choices" section: the security level (`lockdown`) first, then `sandbox_mode`, then the rest, in the listed order, showing each question's `plain_text` and options, the recommended and current value marked, never defaulting a security question for them. Skip a question whose `applies` is false. The `telemetry` question (off or local, default off) is asked like the others, with its `plain_text` shown as it is: it says that nothing is sent anywhere in this release. Never answer it `local` for them; an express install (recommended or starter) leaves it off. Do NOT ask the `pane` question again if they chose modules above: choosing the pane there answered it. The `obsidian_plugins` question (yes or no, default no) offers Obsidian's Terminal and Claudian plugins as pinned downloads: show its `plain_text`, and answer it `yes` only when they say yes; an express install leaves it `no`. Before or after, `python3 <scripts>/gt_prereqs.py check` lists what this machine lacks (git, Python, Obsidian, the Claude Code CLI and its sign-in, the two plugins) and `gt_prereqs.py plan` prints the exact command for each; offer to run a step, show the command first, and hand a step that needs an administrator or a sign-in to them. A plugin with no shipped pin is never fetched.
   - **The model questions** (`model_provider`, `model_proxy_url`; the second has `kind: text`). People rarely know these, so offer help before asking. `model_proxy_url` is listed with `applies: false`: never ask it; use what follows only when the person says they have a proxy. For `model_provider` show the four choices; anything except `anthropic` turns on the translator. For `model_proxy_url` ask with three options: "I have no proxy" (answer `none`), "Help me find it", and "I know it" (their address goes in the Other box). On "Help me find it": run `python3 <base_dir>/../../scripts/gt_model_route.py detect --json`, read `model_base_url`, `network_proxy`, `start_up_files` (file and line only) and `started_from`, say in plain words what you found, then run `gt_model_route.py probe ADDRESS` (one request, no login; any answer, even "no access", means it is set up; no answer means it is not yet) and ask them to confirm the address. Show any `site_hints` sentence as it is written. If nothing is found, run `gt_model_route.py find-sheet` and follow it: ask whether their company gave them a special web address for Claude. Never print or ask for a key, token, user name or password, and never put one in an address; `gt_model_route.py check ADDRESS` tells them if an address is usable. Both answers are locked settings (they decide where Claude's traffic goes), so a run from here cannot write them: the installer says "NOT APPLIED" and names the command. Offer that exact command (`python3 <scripts>/gt_settings.py set model_proxy_url <address>`) in a terminal window: show the exact command and ask one yes/no question, "Open a terminal window with this command?". Only on a yes, run `python3 ~/.claude/golden-thread/hooks/gt_terminal.py open --command '<the command>'`; it prints a `log:` path, and `python3 ~/.claude/golden-thread/hooks/gt_terminal.py wait <log>` gives the output, so never ask the user to paste it. On a no, the command stays shown for them to run. Never open a window without a yes, and never put a secret's value in the command. Then tell them `gt_claude.py` is what starts Claude on the recorded route.
3. **The vault.** If `vault.configured` is true, say which vault will be used and ask whether to keep it; if `vault_location` is not empty, show each finding's `label` and `why` first (it is in Documents or on a synced or shared drive) and say they may keep it. Otherwise ask: "Where should your vault live?" offering `default_vault` (`~/GoldenThread`, recommended), "a vault I already have" (they type the path), or "no vault yet" (`--no-vault`; the Core-rule enforcement hooks are wired against a vault, so say they stay unwired until one exists). For any path they type, run `python3 <base_dir>/../../scripts/gt_setup.py check-vault "<path>"`: exit 1 prints a plain-words warning; show it as it is and ask "Keep this path" or "Use `default_vault`" (a warning, never a refusal).

## Step 3 — One review screen, then run

Show every answer in one message (modules, each installer answer marked "chosen by you" or "kept", the vault) and ask whether to install or to change one. Nothing runs before they confirm.

Then run the installer through the helper, which passes exactly these answers and nothing else, and is not at a terminal:

```bash
python3 <base_dir>/../../scripts/gt_setup.py run --modules <everything|choose|core> [--with NAME ...] --set lockdown=<level> --set sandbox_mode=<off|on> [--set KEY=VALUE ...] (--vault "<path>" | --no-vault)
```

The express choices (item 0) are shorter: `gt_setup.py run --recommended (--vault "<path>" | --no-vault)` takes no `--set` (it is refused with one), and `gt_setup.py run --starter [--set lockdown=<level>] [--set model_profile=<size>] (--vault "<path>" | --no-vault)` takes no `--modules`.

With neither `--vault` nor `--no-vault` the helper uses the configured vault, else `default_vault`, and says which on stderr; a risky path's warning also goes to stderr and the run continues.

`--dry-run` prints the exact installer command without running it; use it if they ask what will happen. Show the installer's own lines about each applied choice. On **exit 5** a security question had no answer: ask it, then run again (never add `--accept-defaults` unless they say so in those words).

## Optional: other models (after the install, never before)

Offer this once, after the install ran, as one AskUserQuestion with "Not now" first. It is a preview, it is optional, and it changes nothing about the Claude models gt itself runs on. On macOS only (say so on any other system). Ask only for the parts they pick, one at a time. Any step that opens a browser, reads the Keychain or writes `~/.claude` is a terminal step under gt sandbox mode: give the exact command instead of running it.

a. **Run models on your ChatGPT plan (sign-in).** The browser sign-in lets gt use GPT models on the plan they already pay for, not on API billing. Run `python3 <base_dir>/../../scripts/gt_chatgpt_login.py status`; if it says signed in, say so and stop. Otherwise tell them the sign-in opens a browser and they finish it there, then run `gt_chatgpt_login.py login` (or give them the command for a terminal; `install.sh --model-provider chatgpt` does the same at the end of an install). `gt_chatgpt_login.py models` lists what their plan can use, and `probe` sends one tiny request to show it works. Tokens are kept in the Keychain and are never printed.

b. **Gemini.** It needs an API key. Never ask them to type or paste the key into this session. Show the command `python3 <base_dir>/../../scripts/gt_key_put.py GEMINI_API_KEY` (the form with no `--from-file`, which asks for the key with no echo) and offer it the same way as the `model_proxy_url` command in Step 2: the one yes/no question, and a terminal window only on a yes. The key is typed in that window, never in this session, and the command holds no key value. If they would rather keep the key in a file of their own (mode 600), the same command takes `--from-file <their file>`, and they run that form themselves in a terminal. It goes into the Keychain and is never shown. Ask them to say when it is stored; do not read the file.

c. **Hand text work to those models.** Needs the farm module. When `farm` is installed, run with `--dry-run` first and show what it would do:

```bash
python3 <farm-scripts>/gt_farm_models.py gemini --dry-run
python3 <farm-scripts>/gt_farm_models.py chatgpt --dry-run
```

then the same without `--dry-run` once they say yes (`gemini` needs (b) done, `chatgpt` needs (a)). It adds one row per model to the farm service table and checks each model against the provider's live list. Say these two things in plain words: `--read-only` keeps every result for their review before anything is filed; and without it, an engine that passes the checks gets `trust: autonomous` on its row so its results are filed automatically, and deleting the word `autonomous` from the row turns automatic filing off again at any time. Calibration (`--calibrate --yes-spend`) costs Claude tokens, so run it only when they ask for it by those words. If `farm` is not installed, say so and offer `/gt:gt-setup` with "Choose modules".

## Adding or updating one module

When gt is already set up and the user wants one module added or updated (a skill such as `gt-wiki-ingest` counts: it installs as the module that ships it), skip the questions above and run:

```bash
python3 <base_dir>/../../scripts/gt_setup.py only <NAME> --check
python3 <base_dir>/../../scripts/gt_setup.py only <NAME>
```

`--check` changes nothing (exit 0 current, 3 would install, update or repair). The second line installs just that module, leaves the vault, gt and every other module as they are, and ends with a PASS/FAIL self-proof; a failure is rolled back. If it refuses because gt itself is behind this checkout, run the full setup above instead. Then the user restarts Claude Code.

## Step 4 — Finish

Tell them to **restart Claude Code** so the wired hooks and the new plugins load (the installer says so too), then run `/gt:gt-doctor` in the new session. If they chose "everything", nothing else needs installing; if they later want `lotr` or `farm`, `/gt:gt-setup` again (choose modules).

## What this does not do

- It never changes a setting without asking, and never answers a security question.
- It does not install plugins by itself: that is `/plugin install`. `gt-all` pulls every module in as one install; `gt` alone is the minimal one. Running `/gt:gt-setup` with "Choose modules" or "Core only" over a `gt-all` install turns `gt-all` itself off (it would force the modules back on), and says so.
- Under gt sandbox mode this is a **terminal** step (it writes `~/.claude`): give the user `bash <installer> --all-modules --vault <path>` (or the flags above) to run themselves.
