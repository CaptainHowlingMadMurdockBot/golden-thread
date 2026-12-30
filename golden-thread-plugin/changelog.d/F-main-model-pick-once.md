- **Changed: pick your main model once and every start uses it.** `model_provider` takes `chatgpt` (your ChatGPT
  plan, sign-in, no API key); `gt_claude.py` then starts through gt-ai-translator, and `gt_claude.py --route` names the
  provider and model. A new locked setting `main_model` (terminal only; setup never asks you to type it) picks the
  model; a name the provider does not serve stops the start rather than being replaced. **BREAKING:**
  `install.sh --model-provider chatgpt` on macOS used to only sign you in; it now also records ChatGPT as the provider
  and turns gt-ai-translator on. Plain `claude` still talks to Anthropic. The gt window does not follow this setting
  yet.
