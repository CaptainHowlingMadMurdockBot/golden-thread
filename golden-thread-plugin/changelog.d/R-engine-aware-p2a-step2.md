- **BREAKING: environment variables no longer change anything gt-farm does.** Every gt-farm program now keeps only a
  short list of variables when it starts (`HOME`, `PATH`, the temp folder, the locale, colour, `SHELL` and the test
  marker `GT_TEST_SANDBOX`; on Windows also the system and profile folders and `USERNAME`) and deletes every other one,
  before it loads anything else. The farm, every module it loads and every program it starts see only those names.
  What stops working:
  - `GT_<SETTING>` overrides of farm settings (for example `GT_FARM_BUDGETS`, `GT_FARM_SHARE`,
    `GT_FARM_AGENT_BUDGET_USD_DAY`, `GT_FARM_LADDER`, `GT_FARMING`, the gateway settings): set them in
    `~/.claude/vault-config.json` (`gt_settings.py set ...`) instead;
  - `GT_VAULT` for the farm: the vault is `vault_path` in vault-config, or `--vault` where a command takes it;
  - the gate switches `GT_FARM_HFSCAN=off`, `GT_FARM_BUGCHECK=off` and `GT_FARM_ORCHESTRATE_GATE=off`, with no
    replacement: the Hugging Face, bug-check and orchestrate gates always run (a local row's own `hf_override: yes`
    is unchanged);
  - `GT_FARM_AUTO=1`: pass `--auto`;
  - `GT_CALIBRATION_RUNNER` for the farm's calibration: pass `--runner` or set `model_calibration_runner`;
  - locators and test hooks (`GT_CORE_SCRIPTS`, `GT_USAGE_SCRIPTS`, `GT_PLUGIN_CACHE`, `GT_LOTR_SCRIPTS`,
    `GT_HOOKS_DIR`, `GT_GATEWAY_DIR`, `GT_FARM_LOTR_HOME`, `LOTR_HOME`, `GT_FARM_HOSTNAME`, `GT_FARM_NOW`,
    `GT_FARM_PLATFORM`, `GT_FARM_CTL_STUB`, `GT_FARM_RAM_BUDGET_BYTES`, `GT_FARM_SYSTEM_ROOT`, `GT_FARM_CALIBRATE`,
    `GT_FARM_RETRY_CAP_S`, `GT_FARM_LOTR_CACHE_S`, `GT_FARM_BUDGET_S`, `GT_FARM_SHARE_STATE`): the farm finds gt,
    gt-usage and gt-lotr under `HOME` (the plugin cache and `installed_plugins.json`), uses LOTR's default gateway
    home, and reads the machine name from the system.
  The Claude CLI the farm starts (the calibration runner and the Claude reference run) gets the same short
  environment, so it takes its login and provider settings from `~/.claude`; a machine whose Claude login exists only
  as shell exports fails at the first calibration with the CLI's own error.
- **BREAKING: a program that only imports gt-farm cannot reach an engine.** Sending, probing or opening a gateway
  client from a process that did not start through a gt-farm program is refused with "not sent: this process did not
  start through a farm entry point", and nothing leaves. gt-workflow's and the judge's farm steps, the Models and cost
  page and `gt_persona.py farm-tasks --engines` now ask gt-farm in its own process instead (new read-only verb
  `gt_farm_send.py automatic-ok NAME... --class C --services T`, and `gt_farm_calibrate.py --status --json`).
- **Changed:** the Farming page's data script takes its page parameters as arguments (`--change-settings JSON`,
  `--wizard`); gt_ui passes them that way. gt_ui no longer hands the Farming summary a machine name.
- **Changed:** the Hugging Face scan's request uses an opener with no proxy, like every other farm request.
- **Removed:** the `farm_share off` warning about a `GT_FARM_SHARE` override (there is none any more).
