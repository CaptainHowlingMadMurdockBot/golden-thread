### gt console and phone relay: the unlock dialog says what it opens, the token stays out of sandboxed sessions, phone Quick Ask works when installed

- **Fixed (security, review console F2).** The unlock dialog named one page, picked by whoever asked
  (`/api/unlock {"page": ...}`), while one unlock opens every page, the Claude console's
  sessions and approval cards included. The dialog now has fixed words: "unlock every gt_ui page, the Claude console
  included, in every window of this console until it locks" (without the console part while `ui_claude_requests` is
  off). The unlock belongs to the console's one token, so it holds in every window and tab the console opens until
  the idle lock or the 8-hour cap; closing a window does not lock it. The lock card says the same. `/api/unlock`
  takes an empty body only. What an unlock opens is unchanged.
- **Fixed (review console F4).** Phone Quick Ask was refused on every installed Mac ("gt core on this Mac has no Quick
  Ask") and its engine list was empty: the relay loaded `gt_quick_ask` and `gt_ui_session` from gt's hooks folder,
  which holds neither. Its test had patched the loader, so the suite passed anyway. The console now hands the relay its
  own `gt_quick_ask` when it attaches it. The phone still gets local and Claude engines only: no hosted engine and no
  web search.
- **Fixed (review console F7).** Quick Ask's Claude rows showed "the claude command was not found" when the gt app
  started the console, because the app gives it a bare PATH. Quick Ask now finds `claude` the same way console
  sessions do.
- **BREAKING (security, review console F5): a sandboxed session can no longer read the console token or the
  phone keys.** gt sandbox mode now read-denies, for the shell and for the file tools, every place gt writes the
  console token: the console's session file `~/.claude/golden-thread/ui/server.json`, the Chrome window's profile
  `ui/console-profile` (its history keeps each launch link), the gt window's link inbox `ui/host/inbox`, and
  `ui/private`, a new 0700 folder where the Chrome launch page and server.json's temporary copy are now written
  (they were in `ui/`). It also read-denies the phone relay folder `~/.claude/golden-thread/phone-relay` (each
  phone's key, the open pairing's key, the push keys). The gt-vault disk reader treats the same paths as never
  readable, at every lockdown level. Not covered: when the console falls back to your everyday browser
  (`ui_window browser`, or no clean window could be made), the link is in that browser's own history. `gt_ui.py open` no longer prints the token, in any mode: it prints the page's
  address, and the link with the token goes only to the window it opens. `open --no-browser` starts the server and
  says that no link is printed.
  - What stops working: `gt_ui.py open`, `status` and `stop` run from Claude's shell in sandbox mode. Each one says it
    cannot read the session file and to use a terminal or the gt app. It starts nothing and exits non-zero (4 for
    `open`, 2 for the others). Before this change, a sandboxed `open` could not start a server anyway, because gt's
    folder was already write-denied. It could, however, print the token of a server that was already running.
  - `gt_console_doctor.py` run from that shell skips its Console and relay checks and says why, instead of reporting
    them as off. `gt_phone_relay.py` commands run from that shell say they cannot read the relay folder: `status`
    reports the relay off with that reason, and the others exit 2.
  - To apply: run `gt_sandbox.py apply` again and restart Claude Code. Then stop and reopen the console at a
    terminal (`gt_ui.py stop`, then `gt_ui.py open`): a console started by an older release keeps a token that `open`
    printed into earlier session transcripts.
  - Not changed (owner decision open): with no window at all (an SSH session, a headless machine), the only way to
    the link is to read `ui/server.json` at your own terminal.
- **Accepted risk, owner decision open (review console F3).** Anything that holds the console token can change the
  Settings page's preferences without presence, in both directions. That includes turning off the critical alerts,
  the security-stop alerts and the desktop alerts (and dismissing what is waiting), and turning `console_quick_ask`
  back on. Behaviour is unchanged. A code comment that said `console_quick_ask` "hides the panel only" now says it
  also gates the Quick Ask routes.
  [tests: test_gt_ui_console (DialogWords), test_gt_ui_gate, test_gt_ui_workbench, test_gt_phone_quickask
  (QuickAsk, RealModule), test_gt_ui_phone_start (HandsQuickAsk), test_gt_quick_ask (ClaudeFromTheApp),
  test_gt_sandbox (PhoneRelayDeny, ConsoleTokenDeny, ConsoleTokenPlaces), test_gt_ui (OpenAndStop),
  test_gt_console_doctor_context (SandboxedShell), test_gt_ui_window (LaunchPageIsPrivate, BridgeCleanupTest),
  test_gt_phone_relay (SandboxedShell), test_gt_io_policy (Classify)]
