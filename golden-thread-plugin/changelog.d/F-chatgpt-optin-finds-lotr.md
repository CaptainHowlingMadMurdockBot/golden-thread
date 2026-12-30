- **Fix: `gt_farm_gpt_route.py optin` works without a `lotr` command on PATH.** It now falls back to the installed
  gt-lotr (`python3 -I lotr.py`). Before, the first real opt-in stopped at "the lotr command was not found".
