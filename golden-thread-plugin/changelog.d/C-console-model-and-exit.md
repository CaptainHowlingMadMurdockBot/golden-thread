- **Added: the Console picks the model a new session starts on, and can save a default.** The Session menu has a
  Model select: Claude (haiku, sonnet, opus; always direct) and Local (the models in `~/.config/llm-engine/local-models.json`,
  written by your launcher; a model that is not the loaded one shows "not loaded: llm start <alias>"). `POST
  /api/session/start` takes an optional `"model"` (`haiku`, `sonnet`, `opus` or `local:<alias>`; `fable` and `best` stay
  refused from the page) and `GET /api/session/models` lists them (no cost figures). A local model starts only when it is
  the loaded one and its engine answers `GET /v1/models`; the session gets its own environment (loopback base URL, dummy
  token, the alias for every model slot and subagents, no non-essential traffic, and the auto-compact window only when the
  engine's context is 100k or more) and keeps that one provider for its whole life: `/model` is refused in it. If the
  model is not loaded the server answers with the command that loads it and starts nothing; it never falls back to a
  Claude model. The list file is untrusted data: a regular, mode-600 file of yours under 64 KiB, loopback address only,
  at most 64 models, a fresh stamp (24 hours) for "running"; anything else is ignored.
- **Added: setting `ui_session_model`** (empty, `haiku`, `sonnet`, `opus` or `local:<alias>`; `none` clears it). A new
  session without a chosen model (including one started by another client) uses it; an explicit model wins; empty is the
  behaviour before this release. The Session menu's "Make this my default" and "Clear default" change it through the
  same presence-checked change route as the other page settings, and `gt_settings.py set ui_session_model none` clears it.
- **Changed: `/exit` and `/quit` end a Console session.** As the whole message (any case, spaces around), they stop that
  session exactly like Stop and the page shows "Session ended"; before, they were refused as terminal-only. With other
  words after them they are still refused. A terminal-attach send never carries a "/" line, as before. `slash_lists`
  and `GET /api/session/slash` now carry an `end` list and no longer list `/exit` and `/quit` as terminal-only.
