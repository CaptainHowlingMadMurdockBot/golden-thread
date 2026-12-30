### gt-ai-translator: Codex models run through the translator (Responses API)

- **A Claude Code session can run a Codex model.** Codex models (gpt-5-codex, gpt-5.x-codex, codex-*) are served only by
  OpenAI's Responses API, not by /chat/completions. The shipped openai template now carries a second model entry with
  `"api": "responses"`; a request for a model it owns goes to `/responses` with a Responses-shaped body (instructions,
  input items, function_call and function_call_output, `store: false`), and the answer comes back as a normal message,
  tool calls included. Every other gpt and o model still uses /chat/completions. Same provider, same host, same key, same
  checks: no new provider, key variable or network path. `api` may only be `"responses"`, only on a chat-completions
  provider; Claude models still never pass through. Start one with `gt_provider.py run translator-openai` and a Codex
  model name. Checked against a fake upstream only: not against the live API. [tests: tests/gt_ai_translator.test.js
  (4 new)]
