- **Fixed: the translator dropped tools silently when a provider takes fewer than a session loads.** gt-vault and LOTR
  tools are now kept first, then Claude Code's own, then other MCP tools; the model and the log are told which were
  left out, and a request whose gt tools alone do not fit is refused. A provider set to take no tools at all gets
  none, gt's included, with the same notice instead of a refusal. Only the tools of gt's own plugins count as gt's.
- **Changed: on the ChatGPT plan the three model slots differ** (haiku gpt-6.1-terra, sonnet gpt-6.1-sol, opus
  gpt-6.2-sol), so a small agent no longer runs on the largest model.
- **Changed: a provider's 429 reaches the session as a 429**, so it backs off and tries again; before, an API-key
  provider's limit showed as a bad request. gt sets no usage cap of its own.
