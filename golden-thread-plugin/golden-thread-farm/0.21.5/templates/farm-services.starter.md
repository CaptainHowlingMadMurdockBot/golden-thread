# Farm service table: starter (SAMPLE: not a real provider, and no verdicts)

Copy the table into your services file (the one `farm_services` in `~/.claude/vault-config.json` names), keep the rows
you want, and replace every `example` value with your own. This file ships **no calibration results**: a verdict is a
measurement of one model on your setup (`--status` shows when each was taken), and a hosted engine gets no automatic
work until you have measured it yourself. After editing, for each row you keep:

```
python3 <farm-scripts>/gt_farm_calibrate.py NAME --dry-run     # the plan and the estimated cost; sends nothing
python3 <farm-scripts>/gt_farm_calibrate.py NAME               # run it (a hosted engine only when you name it)
python3 <farm-scripts>/gt_farm_calibrate.py --status           # each engine: model, calibration, verdicts
```

The `agent` and `tools` columns are left blank on purpose (never probed). Do not type `yes`: run
`gt_farm_calibrate.py NAME --kind agent-code --set-agent --dry-run`, then without `--dry-run`. It sends a cheap tool-use
probe and writes `agent: yes` and `tools: yes` (or `agent: no`) into the row through the vault write queue. `agent: yes`
is what lets an engine be calibrated and used for code work (class `agent-code`); only `api: openai-chat` takes tool calls.
A hosted row with no price row needs `--accept-unpriced` (the refusal prints the exact command); set `provider` on
every hosted row so the price table can find it.

The key file is mode 600 and written by a script you run, never typed into a session. `local: yes` rows are your own
machine or network; `local: no` rows are hosted, are reached only through the broker (public or scrubbed material only) and need a
price (`reference_rate_per_mtok`, or a price row for the `provider`) before gt will cost them. `FARM-LOCAL-ENGINES.md`
sections 13 to 16 walk through each kind.

```services
| name | transport | base_url | model | pool | local | key_file | reference_rate_per_mtok | provider | agent | tools |
|---|---|---|---|---|---|---|---|---|---|---|
| example-local | chat-completions | http://127.0.0.1:8080/v1 | example-local-model | local | yes | | 0 | | | |
| example-hosted-small | chat-completions | https://api.example-provider.invalid/v1 | example-small-model | hosted | no | ~/.config/gt/farm/example-provider.key | 0.30 | example-provider | | |
| example-hosted-large | chat-completions | https://api.example-provider.invalid/v1 | example-large-model | hosted | no | ~/.config/gt/farm/example-provider.key | 3.00 | example-provider | | |
```
