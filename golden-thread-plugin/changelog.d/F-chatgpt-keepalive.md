- **Added (PREVIEW): `gt_chatgpt_login.py keepalive` and a refresh log for the ChatGPT-plan sign-in.** `keepalive` refreshes the access
  token now when it ends within 40 minutes, through the same refresh code and lock as every other refresh, and prints one line
  (`refreshed`, `not needed`, `not signed in`, or `refused: ... (status N)`); it exits 0 unless the refresh was refused, abandoned or
  failed (the store or its folder could not be read, the store would not take a write, or the new pair could not be stored). Every
  refresh attempt gt_chatgpt_login.py makes (on use, including the farm's, or by keepalive) appends one JSON line
  to `~/.config/gt-chatgpt/refresh-log.jsonl` (mode 600, never through a symlink, rotated at 256 KiB with one old file kept): time, trigger,
  outcome (`ok`, `refused`, `error` or `abandoned`), HTTP status, the error code only when it is on a fixed list of known codes (`other`
  otherwise), seconds since the last ok refresh or the sign-in, and the process id. No token, header, body or key is written. `status`
  now shows the last logged refresh and its age, and a refused refresh says its status and points at the log. Not yet scheduled:
  gt_schedule.py's job table has no interval row (see the report). The translator's refreshes run through gt_chatgpt_login.py too
  (below), so they are in this log, with trigger `use`.
- **Changed: the refresh lock is the translator's protocol.** gt_chatgpt_login.py took an `flock` on `refresh.lock` while the translator
  (proxy.js `cgLock`) creates that file exclusively and deletes it, so the two never excluded each other, and the Python side left the file
  behind for the translator to wait on and then take over. The Python side now creates `refresh.lock` exclusively (never through a symlink),
  writes its pid, deletes it when done and unlinks a lock older than 60 seconds (or one that is not a plain file), as proxy.js does.
  Like proxy.js, the takeover has a small race: two processes that both see the same stale lock can each unlink, and one can remove the
  fresh lock the other just made. A lock that cannot be unlinked (a folder) is waited on for 30 s, then the refresh gives up.
- **Changed: the refresh path treats its files and the token answer as untrusted.** `~/.config/gt-chatgpt` must be a real folder of this
  user (a link or another owner's folder is refused) and is set to mode 700 even when it already exists. A lock that cannot be removed no
  longer makes the lock loop spin: every pass checks the 30 s wait and sleeps. A lock is deleted on release only while it is still the file
  this process made. This process holds the lock at most 45 seconds, 15 s under the translator's 60 s takeover: in the lock a preflight
  store (10 s at most), a re-read (10 s), the request, and after the answer up to two store calls (20 s). The request (DNS included) gets
  all that is left of the hold but those 20 s, at least 1 s or nothing is sent. Before any request a token-free record (Keychain item
  `gt-chatgpt`/`preflight`, or `preflight.json`, holding `{}`) is written to the same store; when the store will not take that write (a
  locked Keychain, say) nothing is sent, the refresh token stays valid, and keepalive exits 1. The tokens are read after that write, so the
  refresh token sent is the one just read and a pair another refresher stored is never written back over; when that read shows a fresh pair,
  nothing is sent. `logout` removes the preflight record too. A request with no answer when the hold is spent is logged `abandoned` (status
  0), apart from an unreachable issuer (`error`, status 0), and keepalive says the refresh token may have been rotated and the next refresh
  may need a sign-in. After a dead-token answer the tokens are cleared only when the store still holds the refresh token that was sent, so a
  pair another refresher stored meanwhile is kept. A 200 answer without a usable access token but with a new refresh token stores that
  refresh token (the old one is spent) and reports the error. The refresh log is never opened in a way that can wait (a FIFO is refused),
  and when the old log cannot be replaced at rotation the log starts over rather than stopping. `tokens.json` is written as a new mode-600
  file then renamed into place, never rewritten in place (no write through a hard link, nothing left truncated by a crash), and a temp file
  of that exact name pattern left by a killed writer (a regular file of this user older than 45 s) is removed at the next write. The
  answer's fields are checked (a non-numeric `expires_in` means 3600 s, a malformed refresh token keeps the old one, a truncated answer is
  "unreachable"). An unreadable stored `expires_at` counts as ended. A store that cannot be read (a locked Keychain, a refused folder, a
  token file that is not a regular file, a record that does not parse as a JSON object, one over 1 MiB included) is an error for every
  command, never "not signed in": `status` says so and exits 1, `login` refuses before opening the browser (no new client or host id is
  registered over the old record), and `logout` refuses rather than remove a sign-in it could not revoke. install.sh's sign-in step reads
  `status`, so on such a store it runs `login`, which refuses and says why. No stored record at all is still "not signed in". The farm
  (gt_farm_send.py's chatgpt-plan key source and gt_farm_models.py's model list) now prints the one-line warning to stderr when a refreshed
  pair could not be stored, instead of dropping it; what they return is unchanged.
- **Known limits.** When the store takes the preflight write but fails in the seconds after a good answer, the new access token is used for
  that one call and the new pair is not kept anywhere: the stored refresh token may then be spent and the next refresh refused, which means
  signing in again. The preflight proves the store takes a write to its sibling record, not to the tokens record itself. A request abandoned
  when the hold is spent is not cancelled: its thread can still send the refresh token after the lock is released (a slow DNS lookup or
  connect, say). OpenAI may then rotate it with no one to keep the answer, and the next refresher sends the same, now spent, token, gets
  `refresh_token_reused` and clears the tokens: sign in again. When the server grants an access token of 40 minutes (2400 s) or less, every
  keepalive run refreshes. There is no backoff after a 5xx or 429 answer: the scheduler's interval is the backoff. The hold budget uses a
  monotonic clock, which on macOS stops during system sleep, while lock staleness is judged by file mtime (wall clock): a Mac that sleeps
  mid-hold can let another process take the lock over while this holder still has budget.
- **Changed: gt_chatgpt_login.py is the one refresher; the translator (proxy.js) no longer refreshes the ChatGPT-plan sign-in.**
  proxy.js only reads the stored pair. When the access token ends within 120 s, or the plan endpoint answers 401, it runs
  `<gt's Python> -I -S ~/.claude/golden-thread/hooks/gt_chatgpt_login.py token --fd 3` and takes the access token from that pipe;
  the run is handed only HOME, PATH, the user, locale, temp-folder and time-zone variables and, when daemon.json names a
  `ca_file`, that file as SSL_CERT_FILE (the trust the translator itself uses; the caller's own SSL_CERT_FILE is never
  handed on, as the translator never trusts it), never the rest of the translator's environment;
  requests that need it at the same time share one run. The new `token --fd N` subcommand goes through `fresh_token()` (the same
  lock, preflight, dead-token check and log as every other refresh) and writes the access token only to inherited descriptor N
  (3 or more, a pipe or a socket and not a copy of stdout or stderr, checked before any refresh), never to stdout, and never the
  refresh token; from those checks on it ignores SIGINT and SIGHUP, so a Ctrl-C or hang-up on the session's terminal cannot
  abandon a refresh whose rotated answer is on its way (SIGTERM still ends it); its refusal goes to
  stderr as `failed: ...`, which proxy.js passes to the caller as the error text (only a printable line of at most 500
  characters; any other output gives a fixed sentence). After a 401 the request is retried only when the token handed over
  differs from the refused one; it no longer forces a refresh of a token that is not ending (the answer then says to sign in).
  proxy.js's own lock (`cgLock`), stale-lock takeover, token write (`cgWrite`, its fixed `tokens.<pid>.tmp` name and unchecked
  `mkdirSync`), dead-token clear of both tokens and lock release are deleted, so the faults listed under them before are gone:
  no takeover from a live refresher, no clear of a pair another refresher stored, no release of a lock that is not its own, no
  fixed temp name, and its refreshes are logged. gt_chatgpt_login.py is now copied to gt's hooks folder (gt_components
  HOOK_DIR_SCRIPTS), where proxy.js looks for it as it does for gt_keystore.py. The interpreter is the one gt hands the
  translator: the daemon always gets it from gt_translator_exec.py, `run` from gt_provider.py when check_interpreter passes, and
  `proxy.js models` now takes `--handoff-fd N` too (gt_provider.py passes it; its wait went from 60 s to 200 s to leave room for a
  refresh, and the console's wait for it, gt_ui.py PROVIDER_PY_TIMEOUT, from 75 s to 210 s). An interpreter handed over on
  `--handoff-fd` now passes the same file rules as `--handoff-path` (an absolute path to a regular file named python..., not a
  venv's, this user's or root's and not group- or other-writable), or the translator does not start. Each failure is a plain error on that request: no interpreter handed over ("start it through gt ... or run
  gt_chatgpt_login.py keepalive"), the script not in the hooks folder ("re-run gt's install.sh"), an interpreter that cannot be
  run, a non-zero exit without a `failed:` line, an exit 0 without a usable token, or a run past 150 s, which is stopped and
  answered then even when a child it forked still holds its pipes. A failed run is answered again for 30 s without a new run,
  so failing requests do not retry back to back. 150 s
  sits above everything gt_chatgpt_login.py bounds itself to (a first store read of up to 60 s, the 30 s lock wait and the 45 s
  hold), so the stop never cuts off a run that holds the lock; it only ends a hung interpreter.
- **Known limits (translator).** A translator started by hand, not through gt, has no interpreter and cannot refresh: it serves
  until the access token is 120 s from its end, then each request fails saying so (a scheduled `keepalive` keeps the token
  fresh for it). A stopped run (past 150 s, SIGKILL) leaves `refresh.lock` behind for the 60 s takeover. After a failed run,
  a sign-in made within the next 30 s is used at once only when the new access token is not near its end (it is read from the
  store); otherwise requests keep the failure until the 30 s are up. The translator keeps the access token it last read while
  it is fresh: after `logout` (or a refresh that cleared the pair) a running translator goes on using that token until it is
  120 s from its end or the endpoint refuses it. daemon.json's `upstream_proxy` is not applied to the refresh, and its
  `ca_file`, handed over as SSL_CERT_FILE, replaces Python's default trust for the refresh rather than adding to it: behind
  a configured upstream proxy the refresh goes direct and fails as "unreachable" (about an hour after the sign-in, when
  the access token first needs one); this predates the change. New with it: a `ca_file` that holds only a private CA
  (one meant to add to the public roots, not to replace them) leaves the public issuer untrusted for the refresh, which
  then fails the same way; a `ca_file` that also holds the public roots, or none, does not. The template's
  `issuer` field is still required and checked but no longer used by proxy.js. The source MANIFEST.json files are not
  regenerated here (package.sh regenerates them in the staged copy).
