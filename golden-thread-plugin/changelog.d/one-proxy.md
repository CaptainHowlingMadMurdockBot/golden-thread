---
- **BREAKING: gt-aiproxy is removed and gt-ai-translator is the one proxy** (2026-11-30). The Python module gt-aiproxy is
  removed and all its work is done by the Node 18 module gt-ai-translator. One install run removes gt-aiproxy and turns
  gt-ai-translator on for a machine that had it. Stored keys keep working (service gt-aiproxy, nothing to store again).
  The translator needs Node 18 or newer (gt-aiproxy needed only Python). Old entry names and variables are gone and map
  to the new ones: anthropic-direct; translator-chatgpt; translator-openai (key OPENAI_API_KEY); translator-gemini (key
  GEMINI_API_KEY); translator-openrouter (key GT_AI_OPENROUTER_KEY, the model named in GT_AI_OPENROUTER_MODEL);
  translator-localengine (a farm local engine named in GT_AI_LOCAL_ENGINE, no key). The entries aiproxy-openai,
  aiproxy-gemini, aiproxy-openrouter, aiproxy-local and the variables GT_AIPROXY_MODEL and GT_AIPROXY_ENGINE are gone,
  with no aliases. The translator now refuses requests outside its supported subset with a 400, refuses an answer that
  calls a tool the request did not offer or has an unknown finish_reason with a 502, takes 32 connections in `run`, and
  exits 126 for a command that cannot run.
  All translator entries need the gt-ai-translator module (Node 18 or newer). translator-openrouter and
  translator-localengine always run a translator of their own, never the daemon. openrouter.json.example is gone, and a
  user template on openrouter.ai or named openrouter or localengine is now refused.
  A Gemini refusal no longer shows any of Google's own message, only gt's words and the status number. A reply that
  calls a tool the turn did not allow (tool_choice none, or a different named tool) is a 502.
  - [tests: tests/gt_ai_translator.test.js, tests/gt_ai_translator_daemon.test.js, tests/test_gt_provider.py,
    tests/test_gt_ui_main_model_routes.py]
