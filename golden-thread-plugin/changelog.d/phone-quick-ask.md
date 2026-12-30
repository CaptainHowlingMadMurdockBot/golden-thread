- **Added: Quick ask on the phone page.** A phone paired with the type-prompts right (dispatch) can ask one question of
  a local or Claude model, outside every session: no history, files or tools. It needs `ui_claude_requests` on and
  `console_quick_ask` not off, is written to the command journal first, runs one at a time, at most 30 an hour, and the
  answer (credential lines hidden, cut at 6,000 characters) stays in that phone's feed for 15 minutes. Hosted engines are
  not offered: their approval is at the Mac. A Claude answer spends your allowance. Not tried on a real phone.
