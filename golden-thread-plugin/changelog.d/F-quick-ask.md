- **Added: Quick Ask in the Console (setting `console_quick_ask`, on by default).** A Quick Ask button on the Console's
  title bar opens a small panel with a model picker and one text box. It makes one stateless call: only the typed question
  goes in (no session history, project files, plugins, MCP, hooks or tools, except the one web search choice below), and the answer shows in the panel only. It is
  never written into a session or to disk; "Paste into session" puts it in the composer without sending it. The panel keeps
  at most the last three exchanges, in the page only, and none of them is sent with the next question. The engines are the
  running local models the Console already lists (free), the Claude models (labelled as spending your allowance) and the
  hosted rows of your signed farm manifest (labelled paid, with a per-call cap). Routes: `GET /api/quickask/engines` and
  `POST /api/quickask` with exactly `{"engine", "text"}` (plus `"claim"` when re-asking a held hosted question). Both need the session token, the right Host and Origin (a POST
  without an Origin is refused), `ui_claude_requests` on and the Console unlocked. With `console_quick_ask` off both answer
  404 and the button is hidden. The engine must be one the server lists at that moment. The answer is sent `no-store` and
  passes the console's credential scrub. `console_quick_ask` is an ordinary preference on the Settings page: changing it
  needs no presence, so it is not a security switch. [tests: test_gt_ui_quickask, test_gt_ui_gate, test_gt_quick_ask]
- **Added: `console_quick_ask_cap_usd` (default 0.05), the per-call cap for a hosted Quick Ask.** It is a plain decimal
  (no sign, exponent or `$`, at most 32 characters). 0, or a value that does not parse, turns hosted Quick Ask off rather
  than granting spend. It is a security key: raising it asks for you (presence), lowering it does not, and the Settings page
  cannot change it. [tests: test_gt_settings]
- **Added (gt-farm): the broker's `ask` op and `gt_farm_broker.py ask ENGINE` / `engines`.** Core never imports gt-farm and
  never sends to a hosted engine itself: gt_quick_ask runs the installed broker's CLI, with the question on stdin only (the
  CLI refuses a question in argv, where other processes can read it). The broker builds exactly one user message with fixed
  `max_tokens` 1024 and temperature 0.3, for a hosted row of the signed manifest only (a local row, or a hosted row in the
  services table, is refused). Signed extras that would change those fields are refused. In order, before any contact: the
  P1-P4 host gate (first, before the payload is read), the payload (1 to 4000 characters, newline the only control), the row
  (the gate again, for this row's address, model and key file), the scrub, the Releasable gate over the frozen bytes, the
  per-call cap, then send_one's refusals. Every hosted ask is then held for your approval of its exact bytes (U7b): no L2
  window and no unattended grant carries one, so nothing goes that you have not seen. The Console tells you the pending id
  and the approval command (`gt_farm_approve.py approve <id>`). L3 is refused and never held. Each hold is its own
  request: an ask without a claim gets a new random claim, answered to that caller only and never written down, and the
  hold's pending id is an HMAC (under the broker's read-denied digest key) of the engine, that claim and the exact bytes.
  So the same words asked twice are two requests with two ids and two approvals. Your approval of one id is taken only by
  a re-ask that presents that id's claim over the same bytes; the held record is only what the approval window shows, so
  an approval you already gave still works if the record was pushed out. Nobody can ask your words first and own them,
  there is no "already held" answer, and an id says nothing about the words behind it. The panel keeps its claim in page
  memory and shows its request id; the server keeps no copy. The approval window names the request id first and says to
  approve only the id your own panel showed. A fresh hold never asks for an approval. The claim, like the question,
  reaches the broker CLI on stdin (`ask ENGINE --claim`: first line), never in argv. After you approve, asking the same
  question again from the same panel rebuilds the body and runs every check again, and the approval sends once. The
  audit line of an ask carries a digest of its request id, not of the question alone, so asking a guess leaves nothing to
  compare with your ask's line. Without the digest key a hosted ask is refused (`hosted_off`), never held under an id
  the bytes alone would give. The daily `broker_daily_cap_usd` still applies on top. The answer goes back to the
  caller only. Nothing of the question is kept beyond the pending record (read-denied, below) and the audit's HMAC digest.
  The farm levels log line for an approved ask carries HMAC digests (under the broker's digest key) of the bytes and the
  pending id, never their plain sha256 or the id. Hosted Quick Ask also refuses (`hosted_off`, naming
  `gt_sandbox.py apply`) until the held requests folder and the digest key are read-denied as below, so a machine upgraded
  without re-running the apply is not exposed. [tests: test_gt_farm_broker, test_gt_quick_ask, test_gt_ui_quickask]
- **Changed: gt sandbox mode read-denies gt-farm's held requests and digest key.** `~/.claude/golden-thread/broker/pending/`
  (a held request's exact bytes, which for Quick Ask is your typed question) and `broker/digest.key` (the key behind the
  audit's question digests) join the farm keys folder in `sandbox.filesystem.denyRead` and as `Read(...)` deny rules. The
  rest of the broker folder (socket, state, token) stays readable for a sandboxed broker client. The broker, the approval
  terminal and the vault server's check that a pending file exists run outside Claude Code's Bash sandbox, as they already
  must to read the farm keys. Run `gt_sandbox.py apply` to add the entries; until then hosted Quick Ask refuses.
  The console token file `ui/server.json` is NOT read-denied: a Claude session's `gt_ui.py open`, `status` and `stop` and
  the console doctor read it, and the token also sits in the console browser profile and the one-shot launch pages in
  `ui/`. Denying the file alone would break those without closing the path, so each hold is its own request with a claim only its requester has.
  [tests: test_gt_sandbox_farm_keys]
- **Changed: a Claude Quick Ask sends the question on stdin, not in argv**, so other processes cannot read it from the
  command line and a question starting with a dash is no longer refused. A local Quick Ask posts to `<base>/v1/chat/completions`,
  the same root the Console's probe uses for `/v1/models` (the launcher's base URL has no `/v1`). [tests: test_gt_quick_ask]
- **Changed tests (the tests were wrong, not the code).** Three broker quick-ask tests (held then approved, L3, and a window
  test) had no price for the engine, so the per-call cap refused them, as the missing-price test says it must; they now set a
  price. The window-send and window-purge tests are replaced by one test showing that an open window does not carry an ask,
  and that the approved ask sends one plain user message. The services-table hosted row (`tabled`) answers `engine_config`, as it already does for `chat`. The CLI test no
  longer expects a question in argv to be accepted. test_gt_ui_gate's preference list and count now include
  `console_quick_ask`.
- **Known limits.** The cap is an estimate made before the send: the frozen request's bytes/4 as prompt tokens plus the full
  1024 output tokens, priced from the farm's price table. A reply billed above that estimate (text that tokenises denser than
  bytes/4) can pass the cap by that difference; the settled charge goes to the daily ledger, not back against the per-call
  cap. A hosted row with no price cannot be used. A same-user process that can read the console token
  (`~/.claude/golden-thread/ui/server.json`, readable from a sandboxed session) can still POST `/api/quickask`. It can have a
  hosted ask of its own held (never sent without your approval; its hold and your hold are separate requests, and an
  approval goes only to the request it names), call the vault server's `farm_approve_open` to open the approval window
  for its own held ask, and use the local and Claude engines and read their answers: `claude -p` runs outside the
  session's sandbox and may use opus, spending your allowance. What is left to you: an approval window it opened shows
  its request, with its own id and its exact bytes. If you approve a window whose id is not the one your panel shows,
  those shown bytes are sent once and the answer goes to it, not to you. That holds even when the words are exactly
  yours, which it would have to know already: the window's bytes then look the same and only the request id differs.
  Nothing checks the id for you: the approval window shows the full id, and the Touch ID sheet shows its first 12
  characters and the first 12 of the body's sha256. The broker keeps at most 32 held requests, oldest out first, and any asker can fill
  them: that can remove your held ask before you approve it (the approval window then says there is no such request;
  asking again from the same panel holds it again under the same id), but it cannot take or redirect an approval. It
  can also open approval windows you did not ask for, and fill the audit with held asks.
  Outside this entry's scope (owner ruling: a hostile same-user process that runs outside gt's sandbox is not
  defended against here), for the record: the unlock authority's own audit keeps the first 12 characters of a pending
  id and the first 16 of the approved body's plain sha256 for each approval and take. It sits in the unlock folder,
  which a sandboxed session cannot read; a process that can read it could test a guess of an approved question against
  that digest. Side channels are not closed: the approval terminal's command line shows the pending id to other
  processes (the id says nothing about the words), and the timing of a request, the audit's one line per ask with its
  engine and outcome, and the daily spend ledger show that an ask was made, held or sent, though not what it said.
  The disk broker (`disk_read`, `disk_list`) now never serves or lists the held requests folder or the hosted key
  folder, with or without a presence approval. An ask asks the engine for at most 120 seconds, inside the caller's
  wait, whatever `gateway_call_timeout_seconds` says, so an approved answer is not charged after its caller gave up; an
  engine reply that arrives after that deadline is still settled against the daily ledger and discarded. The panel
  keeps a held ask's claim until it is answered, so a refusal or a lost connection that happens before the broker takes
  your approval does not orphan it (ask again within the approval's two minutes; an approval the broker did take is
  used up whatever the engine then did). The digest key is made once and never replaced by a concurrent
  first request. [tests: test_gt_io_policy, test_gt_farm_broker, test_gt_ui_quickask]
  The broker's own "same-user client relay" limit (its docstring's threat model) still applies. Whether `--setting-sources ''` also keeps Claude Code from loading `~/.claude/CLAUDE.md` was not checked here.
  Each Claude ask leaves an empty `~/.claude/projects/<temp folder>/memory` folder (Claude Code makes it for the throwaway
  working folder). The engine list asks the broker on every request, which starts it if it is not running. The phone quick-ask box (plan 10.2,
  "Phone") is not built. Broker refusals other than approval and the cap reach the panel as one general sentence, without
  the broker's reason.
- **Not run for this entry:** no test counts are claimed here; the release's own "How this release was tested" section
  carries them.
- **Added: "Claude sonnet with web search".** One more Quick Ask choice, run with the web search tool and no other. Your
  question can leave this computer as search queries. It is offered at the computer only, not on the phone. The other
  Claude choices still have no tools.
- **Fixed: Claude Quick Ask answered nothing on macOS** ("did not return an answer"): `USER` was left out of the CLI's
  environment, so it could not find the sign-in.
- **Accepted risk (web search):** a sandboxed Claude session that can read the console token can use this choice while
  `ui_claude_requests` is on and the Console is unlocked. A session steered by malicious text could then send data out as
  search queries without a permission prompt, past the sandbox's network limits. To close it, turn `ui_claude_requests`
  off or keep the Console locked. `console_quick_ask off` is not enough: the same session could turn it back on.
