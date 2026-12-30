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

- **Added (PREVIEW): `gt_chatgpt_login.py`, to run GPT models on your ChatGPT plan with no API key.** It follows OpenAI's own "Sign in with
  ChatGPT" path for local open-source tools: a browser sign-in (OAuth authorization code with PKCE, a `127.0.0.1` callback, the tool
  registers itself on first use), tokens kept in the macOS Keychain (service `gt-chatgpt`; elsewhere a mode-600 file), refreshed under a
  lock because the refresh token rotates, never printed or logged. `login`, `status`, `models`, `probe` (lists your plan's models and
  makes one tiny request, so it shows whether your account works with this path) and `logout` (revokes the refresh token at OpenAI).
  It does not read the Codex CLI's `~/.codex/auth.json`. Usage counts against your ChatGPT plan (on Plus the five-hour limit is shared
  with ChatGPT and Codex; per-app caps are in ChatGPT Settings > Usage). OpenAI labels the program a preview and one of its pages says it
  is offered to select partners, so whether it works for a given account is what `probe` tells you. Not yet wired into the translator or
  the console: that follows a successful probe.
