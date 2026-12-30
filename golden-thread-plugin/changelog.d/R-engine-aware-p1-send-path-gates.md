- **BREAKING: a hosted engine is sent only over https on port 443 to openrouter.ai or a first-party host.** Every send
  through the farm scripts (send, ladder, pipeline, agent runs, calibration probes, manual `--services` and lotr rows)
  now refuses, before any byte leaves, a row that is not local unless its address is https on port 443 (or no port)
  at exactly `openrouter.ai` or a host on the first-party list. `http://openrouter.ai/...`, `https://openrouter.ai:8443/...`,
  a subdomain, and any other provider's host (for example `api.deepseek.com`) are refused with "not sent". For a lotr
  row, LOTR's pinned address must be https on 443 and every host the connection may reach must be allowed; a pin that
  cannot be read is refused. Local engines are unchanged. To use another hosted provider, add its host to
  `first-party-hosts.tsv` in your configured vault (that file is your policy, not an enforcement boundary).
- **BREAKING: the `provider` label no longer decides where a row's requests go.** The host alone names the provider
  family. A row on another host labelled `openrouter` no longer gets OpenRouter's request fields; it is refused by the
  rule above instead. `provider` stays the price and budget key.
- **BREAKING: the first-party host list is read from your configured vault only** (`vault_path` in
  `~/.claude/vault-config.json`), never from `--vault` or `$GT_VAULT`; with no list there, the shipped list applies.
  The Hugging Face gate, the engines table, the Farming page, the hosted setup and the wizard all read the same list.
- **BREAKING: Claude tier names are refused as farm models and row names.** A model id with a letter run equal to
  `haiku`, `sonnet`, `opus` or `fable` (`sonnet`, `Opus-4`, `sonnet4.5`, `opus45`, `Fable5`, `haiku3`) is never
  sent, a reply that names one is thrown away, and a row whose name is one is refused (rename it). A non-Claude model
  id with such a word, such as `Helsinki-NLP/opus-mt-*`, is refused too (fail closed).
- **BREAKING: a service table that names an engine twice is refused**, in the table, in this machine's override or
  after the two are merged; before, the first or last row was picked silently. An override file that cannot be read,
  or holds no table with a `name` column, now stops the command instead of being ignored.
- **BREAKING: one rung rule.** A hosted row is always rung 3, whatever its `rung` cell says, so it can never skip the
  checks that rung 3 runs. A local row is its `rung` cell (1 to 3), else rung 2, everywhere, including calibration
  records and recommendations (calibration used rung 1 before). A `rung` cell other than 1, 2, 3 or blank is refused.
- **BREAKING: names that only look different are one name.** `Box-A`, `box-a` with a zero-width character and a
  full-width `ｂox-a` count as the same engine; a table, override or merge holding two of them is refused.
- **Changed: the OpenRouter request fields go only to exactly `openrouter.ai`** (a subdomain is not OpenRouter, and is
  refused by the allowlist anyway).
- **Fixed: a reply that says a Claude model served it is thrown away for every reply shape**, including Gemini's
  `modelVersion` (before, only a top-level `model` was read on the direct wire).
- **Fixed: farm state files are written through a new temp file that is never a link** (the reuse cache, the engines
  check cache, the usage glance and the Hugging Face scan cache); a link planted at the temp name is removed, never
  written through.
- **Fixed: the vault answer's engine probe no longer follows redirects or uses a proxy.** It carries the engine's key,
  so it now goes through the farm's own opener, which does neither.
- **Fixed: the status bar no longer goes blank after a farm send.** `usage-glance.json` is rewritten after every
  packet; the rewrite now keeps the status bar's own `local` and `days` entries instead of dropping them until the
  next engine check. A missing or unreadable file is tolerated.
