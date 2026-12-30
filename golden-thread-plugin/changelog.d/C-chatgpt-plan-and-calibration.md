- **Added (PREVIEW): the ChatGPT plan as a model provider, `translator-chatgpt`.** Pick "OpenAI models on your ChatGPT plan" in the wizard or the
  Session menu's Model select after one `gt_chatgpt_login.py login`. The translator (new shipped template `chatgpt`, provider field
  `tokenSource`) reads the sign-in from the Keychain, refreshes it under a lock, sends `/v1/responses` with `store:false` and `stream:true`,
  drops the fields plan usage refuses, accumulates the stream to the completed response, retries once after a 401, and answers a usage
  limit as a 429 in plain words. `gt_provider.py` gains `translator-chatgpt`; a session refuses to start when you are not signed in and says how.
  Daemon status shows `chatgpt unusable (not signed in: gt_chatgpt_login.py login)` until you are.
- **Added: calibration results ship with gt** (`templates/calibration/hosted-models.json`, written by `dev/calibration_bundle.py` from
  `dev/agent_calibrate.py` runs): for each model on four routes (your ChatGPT plan, a Gemini API key, the Codex CLI sign-in, the Antigravity CLI
  sign-in), a verdict per task class, the injection result and the average time, measured 2026-11-21 with gt's synthetic farm probes and
  checked by script (no model judge). Counts only, no probe text or answer. Measured: of the 10 plan models, 9 passed every class and the
  injection probes (`gpt-5.6-terra` is review-only on extraction); of 11 Gemini API models, 9 did (`gemini-3.5-flash` and `-3.6-flash` are
  review-only on extraction). The wizard and the Model select mark a model that passed every class with a check mark and name what a partial one misses.
- **Fixed: the Gemini default.** `gemini-2.5-flash` and `-pro` are in Google's model list but return 404 for current keys, so the translator's
  Gemini default is now the calibrated `gemini-3.8-flash` (the older aiproxy entry uses `gemini-3.5-flash-lite` for haiku, `gemini-3.8-flash` for sonnet,
  `gemini-3.1-pro-preview` for opus). The wizard's common-name fallback is updated to match.
