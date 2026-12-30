#!/usr/bin/env python3
"""gt_phone_relay -- the phone path for the gt_ui Claude console, relayed through GitHub (0.23.0, HOME Mac only).

The phone never connects to the Mac. Both sides talk to one private GitHub repository OF ITS OWN (owner ruling
0.23.0): never the bridge's mailbox repository, whose `main` the bridge reads and locks its group down on any
unexpected file in. Its name is the relay config's (`setup --repo OWNER/NAME`), never built in; setup and every
start refuse the repository the bridge uses (~/.agent-bridge/remote). The files sit on a branch (default
`gt-phone`). One server or two: `repo`, `branch` and `api` are the AWAY server, on GitHub; the config may also (or
instead) hold `home_server` {"api", "repo", "branch", "token_file"}, a server at home (`setup --home-api ...
--home-repo OWNER/NAME [--home-branch B] --home-token-file PATH`; `--home-api none` removes it, `--repo none`
removes the away server; no address is built in and no option takes a token). With both, requests are read from
both and each phone's feed goes to one of them (gt_phone_servers.HomeAwayTransport). The files:

    phone/in/<pid>/<id>.json         a request client <pid> wrote (sealed with ITS key, signed); the Mac reads it,
                                     acts, deletes it
    phone/in/pair-<pid>.json         a pairing request (sealed with the pairing secret, self-signed)
    phone/out/<pid>/state.json       client <pid>'s feed (sealed): the session list (ended ones too), the live
                                     session's header (model, mode, context reading), its last events in the
                                     console's own event shape, pending approvals, suggested next prompts, read-only
                                     settings, an audit summary, acks, its own scopes and expiry, the run window
    phone/out/<pid>/view-<sid>.json  one session's record for that client (sealed; pruned), a delta after a cursor
    phone/out/<pid>/live.json        phone GT Live data (sealed), for a `live` pairing whose page is open: the
                                     conversation of this Mac's terminal sessions, built by gt_ui's gate
                                     (gt_live_gate), only while phone_live and phone_terminal_sessions are "on"

Clients (0.23.0, D2 P5): up to MAX_CLIENTS phones, each with its own K (keys/<pid>.key), its own P and its own
paths; the additional data binds the pair id and the path, so a file cannot move between clients. Scopes are fixed
at pairing (SCOPES, an allow list): watch, approve, grant_watch (reserved for the event feed), dispatch;
approve_effects is reserved for the phone route of effects, which is not built. `live` (only with watch, only
paired at a terminal) lets the phone read live.json and sends no request of its own; `look` adds the feed's `look`
block and the look_set request. A pairing lasts CLIENT_DAYS;
`renew <pid>` at a terminal (a fresh factor) gives another CLIENT_DAYS from now, never more; `revoke <pid>` needs
nothing (it only takes away). An expired client gets one sealed {expired: true} and then no feed. `mc_remote`
(gt core's machine switch for network paths, read through gt_anchor from gt core's hooks folder) must be on for
attach, pairing and every poll.

Receipts (D2 P6): relay-receipts.db (sqlite, this folder) records every request a client sent, BEFORE it acts: a
retry with the same id and body gets the stored answer again and never runs twice; the same id with another body
is refused (id-reused); a request found pending at start (a crash) is answered interrupted, never re-run. Console
approvals are idempotent through its `decisions` table.

The feed (FEED_VERSION 2) keeps the branch small: a write goes out only when what the phone would see changed, at
most every STREAM_GAP seconds while the phone page is open (IDLE_GAP when it is not; approvals, acks and turn ends
at once), within WRITES_PER_HOUR commits, with a heartbeat; view files are pruned (VIEWS_KEPT, VIEW_TTL); after
COMPACT_AFTER commits the branch is replaced by one parentless commit of the same tree (GhTransport.compact), and a
GitHub rate-limit answer backs the relay off. Console events carry whitelisted fields only: no cost event, no token count,
no dollar figure (the console's FIGURES rule). A tool's output and an Edit call's old and new strings are sent (item
10g, the owner's request), each cut to a fixed cap (OUTPUT_CAP, DIFF_CAP) and marked when cut.

The Mac makes OUTBOUND calls only, with the `gh` login already on this Mac; it never holds the phone's GitHub token.
The phone holds a fine-grained token (contents read/write on that one repository) in its own browser only.
The phone page (templates/phone.html) is static and may be hosted anywhere (a public GitHub Pages repository of its
own): it carries no repository name, address or secret; the repository, branch and (optionally) the API base come
in the pairing link's fragment, which never reaches a server. The page connects to GitHub and, when a home server is
set up here, to that one https origin, which gt_phone_repos.py writes into its policy when it publishes; it refuses a
link that names any other host (a GitHub Enterprise API base included). Origin (MEDIUM-2, not solved in code): on GitHub Pages the
page lives at https://<account>.github.io/<repo>/ and EVERY Pages site of that account shares that one origin, so a
script on any other page of the same account could use the phone's keys (not extractable, but usable) and its stored
token. Use a dedicated GitHub account or organization for the phone page and publish nothing else there.

Keys (set at pairing, shown on the Mac behind a presence check):
  K    32 random bytes, AES-256-GCM, both directions; the additional data binds the format, the direction, the
       pair id and the file path, so a file cannot be replayed in the other direction or under another name.
       It reaches the phone only in the pairing QR code (the fragment of the page link, never sent to a server).
  P    the phone's ECDSA P-256 key pair, made by WebCrypto in the phone's browser, private half not extractable.
       Every request is signed with it; the Mac keeps only the public half. A request needs BOTH: K to open it and
       P to be believed. A stolen GitHub token alone can neither read nor write anything the Mac acts on.
A six-digit confirmation code (from K, the pair id and P's public half) is shown on the phone and typed at the Mac:
a second phone that saw the QR code cannot pair in its place.

What the phone may do (everything else is refused and audited; phone content is untrusted data, never an
instruction to this relay):
  hello      "I am here": keeps the "phone connected" indicator on
  quickask   (dispatch) one question to a LOCAL or CLAUDE engine, outside every session (the console's own
             gt_quick_ask, handed over by attach: no history, files or tools); never a hosted engine or web
             search. Needs ui_claude_requests on and console_quick_ask not off, is journalled first, one at a
             time; the answer is in this phone's feed for QUICKASK_TTL
  prompt     send a prompt into the LIVE console session, in whatever mode that session is in (the phone
             follows it, as the Claude app does; in_ask says when it cannot take input); a gt slash command
             (/gt:..., /gt-farm:...) is allowed, Claude Code's own slash commands are not; every tool call it causes still
             raises an approval card
  approve    allow ONE pending tool request, bound to its request id and action hash, only when in_ask allows,
             only a tool request or a whole plan (never a question; no biometric on the phone: owner ruling 0.23.0). Owner
             ruling 2026-11-13: full access to work on a project -- reading, searching, editing, writing, running
             commands and git are all approvable here, because the phone only answers and the Mac executes. NOT
             approvable here: a request that gives out a secret (credential-named files, ~/.claude, keys, the
             environment) or destroys (rm and its kin, a forced or wiping git command, find -delete), and one the
             CLI marked as a safety check: those are answered at the Mac (gt_ui_session.phone_blocked, a pattern
             speed bump; the protection is the whole input on the card and the owner's tap). The card
             shows the WHOLE request or the request cannot be allowed from the phone (TOO_LONG_WHY). Whole is:
             the Mac's exact rows (Console.exact_rows: what the Mac's own dialog prints, every value of the
             input, invisible characters spelled out), sent in full and scrolled by the page, at most
             CARD_ROWS_MAX JSON characters for all the cards of one feed; a card whose rows do not fit beside
             the ones before it follows when those are answered (LATER_WHY), and a request whose rows alone are
             over CARD_ROWS_MAX is refused at once, without asking, while the phone's page is shown, so Claude
             sends it smaller (TOO_BIG_REASON). Where the Mac has no exact rows (an older manager, a possible
             credential, a line the Mac hid) the earlier rule holds (approval_input: at most PHONE_WHOLE_CHARS
             characters and PHONE_WHOLE_LINES line breaks, every character drawn, nothing the Mac cut or hid);
             under that rule the card shows the path of a Write, Edit and NotebookEdit, never the content
  answer     answer a question Claude asked (AskUserQuestion) with an offered option or typed text of up to 1000
             characters, {question: answer} (a list for a multi-select); the Mac validates the answers
             (gt_ui_session._answers)
  deny       deny one pending request (any kind)
  focus      which live session this phone looks at (its feed, events and composer); no authority
  start      {model, folder, text}: start a console session for this phone (SessionManager.phone_start holds the
             policy: the ui_phone_start switch, the owner's model and folder lists, limits, Ask mode); the first
             prompt passes the same rules as `prompt`; journaled before it starts
  engine     {text}: a local-engine request in words (status, boot, stop, swap), read by the front-door model
             into one of gt_engines' fixed actions checked against the owner's table (SessionManager.phone_engine)
  engine_run {verb, engine}: the confirmation of a plan `engine` showed (a stop asks first)
  stop       end the console session (the kill switch, from the phone)
  interrupt  interrupt the running turn
  view       write one session's record (live or ended) to phone/out/view-<sid>.json: a read, nothing runs
  setting    change ONE of the two console defaults in PHONE_SETTABLE, to one of its listed values only:
             ui_session_view (the console's starting view level) and ui_card_default (the approval card's
             highlighted button). Neither is a guard. The relay writes that one key into vault-config.json itself
             (write_phone_setting); it never calls a general settings writer, so no other key can be reached.
             Any other key (ui_session_mode, phone_relay, ui_auto_until_max_hours, ...) or value is refused and
             audited as Mac only; a change is audited with its key and value.
  accept_audit_cut  {count, head}: accept a cut of gt's command journal (gt_exec_audit), the one presence-gated gt
             action with a remote route (owner, 2026-11-14). The feed's `journal` block shows the cut and the head;
             the phone signs exactly that head. The authority is the signature this relay verifies, never a journal
             record. Refused unless the chain is intact, there is a cut, and the head is still exactly the one signed;
             at most CUT_ACCEPTS_PER_HOUR an hour; journaled (surface phone, method signed, the key's fingerprint).
             The CLI `gt_exec_audit.py anchor --accept` stays presence-gated and takes no method.
  integrity_restore  {trip_id, digest}: while gt is TRIPPED (its installed code does not match the sealed record,
             design 27 T11), put the sealed bytes back and clear the trip. The feed's `integrity` block shows the state,
             the trip id, the record digest and whether a phone restore may clear it; the phone signs exactly that trip
             id and digest. The authority is the paired phone's signature this relay verifies (with replay, the time
             window and RESTORES_PER_HOUR), never a record a local process could write. Then gt_integrity.remote_restore
             checks again: the trip id is the current one, the digest the sealed record's, a fresh verify adds nothing
             that names the relay's own or a core integrity file, every file has a local copy (all or nothing), and the
             tree verifies clean after; it journals the clear (method signed, the key's fingerprint). It can only put
             back bytes the record already names, never bless new ones.
             Both also carry `passkey` (owner, 2026-11-26), as approve does: a WebAuthn assertion with user
             verification over passkey_cut_challenge / passkey_restore_challenge (each its own tag, the pair, this
             request's id, and the count and head or the trip id and digest), checked against the client's pinned
             passkey before anything moves. While TRIPPED, refused from the phone when the trip names the verifier
             (gt_approval.py) or gt's integrity code cannot load (_verifier_trusted).
  look_set  (look) {gen, base, set}: change the shared look (theme, tints, hot words ...). It calls gt_ui's look writer
             and nothing else; no setting or approval is reachable through it. The writer holds the allowed names.
             At most LOOK_SETS_PER_HOUR an hour per phone; the audit keeps the key names, never a value
  window_close  close gt's run window (gt_anchor.close("owner"); scope approve): it only takes away.
Each type belongs to a scope (SCOPES); a client may send only the types of the scopes it was paired with.
While gt is held (TRIPPED or UPDATING), only hello, view, stop, interrupt and accept_audit_cut are carried out, plus
integrity_restore while TRIPPED; every other request is refused (code "held"). While this Mac's bridge is LOCKED (its
LOCKED file), only hello, view, focus, deny, stop, interrupt and window_close are carried out (code "locked"): a locked
Mac reports and takes away, and runs nothing. With ui_session_remote per-session, a session not switched on at the Mac
is neither listed in the feed nor readable with view. When gt core's integrity code cannot load,
the relay never fails open: a bare stat of the trip latch, held if it is there.
Mac only, always: raising the mode (Accept edits, Auto), every other setting (the feed shows them read
only), enrolment and pairing, the Touch ID unlock of the console, turning the relay on.

Controls: replay protection (a request id is used once; ts/exp checked, at most MAX_LIFETIME seconds of life and
MAX_SKEW of clock skew), rate limits (per minute, prompts per hour), a lockout after FAILS_PER_HOUR files in an hour that open with
the pairing key K but are not signed by the phone (a K leak; the relay turns itself off until `on` at the Mac; a file
that does not open with K, or has a bad name or size, is deleted and audited but never counted, so a branch writer
without K cannot switch the relay off; the requests already opened in that poll are handled and acknowledged first), the kill switch (`off` here, or the
`phone_relay` setting in vault-config.json, which must be exactly "on"), an audit log (audit.jsonl, mode 600: the
time, the request type, id, the decision and why, a prompt's hash and length, never its text), and the home
check: the relay refuses to run unless `setup --home-mac` was done on THIS Mac (its hardware id is bound into the
config, so a config copied to another Mac is refused). The work Mac must never relay through personal GitHub.

State lives in ~/.claude/golden-thread/phone-relay/ (dir 700, files 600; never in the vault):
config.json (with `clients`), keys/<pid>.key (each client's K, raw), pairing.json (an open pairing),
relay-receipts.db (receipts and console decisions), restores.json (the last hour's integrity_restore times),
runtime.json (the indicator), audit.jsonl, session-files.json (the session files on each server) with its .lock and
.hold. migrate() turns a 0.23.0-early single phone (config "phone", pair.key,
seen.json) into one client.

Command line (a plain terminal; setup, on, pair and renew ask gt unlock's confirm_action for a fresh factor):
    gt_phone_relay.py setup --home-mac --repo OWNER/NAME [--branch gt-phone] [--page-url https://...]
                            [--api-base https://api.github.com]
    gt_phone_relay.py pair [--page-url https://...] [--scopes watch,approve]   QR code, then the phone's code
    gt_phone_relay.py renew PID | revoke PID | revoke --all | sessions
    gt_phone_relay.py on | off | unpair (= revoke --all) | status
    gt_phone_relay.py clear-files        delete the sessions' sealed files from the server and write none for
                                         FILES_HOLD seconds (what `set mc_remote off` and its like run first)
    gt_phone_relay.py audit [--last N]
gt_ui runs the relay in its own process (attach()), because the console sessions live in its memory; its console
pairs a phone too (the QR code only, behind Touch ID), but never turns the relay on.
Exit codes: 0 ok, 2 refused, 3 not set up / not paired, 4 transport failed.
"""
import urllib.parse
import argparse, base64, contextlib, hashlib, hmac, importlib.util, json, os, re, secrets, sqlite3, stat, subprocess, sys
import threading, time, unicodedata
import fcntl
from contextlib import contextmanager

FORMAT = "gt-phone/1"
BRANCH_DEFAULT = "gt-phone"
API_DEFAULT = "https://api.github.com"
IN_DIR = "phone/in"
OLD_OUT_PATH = "phone/out/state.json"   # the single-phone feed before clients (removed by migrate)
PAIR_SECONDS = 300
MAX_SKEW = 120                 # a request may be stamped at most this far in the Mac's future
MAX_LIFETIME = 300             # exp - ts
MAX_FILE = 64 * 1024           # the most a request of any type but "attach" may be (checked once it is opened)
MAX_REQUEST_FILE = 1000000     # the most any request file may be (GitHub returns contents inline only up to 1 MB)
MAX_FILES_PER_POLL = 20
RATE_PER_MINUTE = 20
PROMPTS_PER_HOUR = 500
FAILS_PER_HOUR = 10
CONNECTED_SECONDS = 600
POLL_ACTIVE, POLL_IDLE = 1, 10      # 1 s while the phone page is open, 10 s when not: reads only, no GitHub writes
ALERT_FAST_SECONDS = 300            # after a "needs you" alert went out: POLL_ACTIVE too, the page about to open
POLL_ERROR = 30                     # the wait after a failed poll, which the shorter idle read does not shrink
HEARTBEAT, HEARTBEAT_IDLE = 300, 900
MAX_PROMPT = 8000
# A gt slash command (/gt:gt-next, /gt-farm:gt-farm ...) may be sent from the phone (owner ruling 2026-11-13). Claude
# Code's own commands (/clear, /model, /config ...) stay refused. The test is on the plugin namespace, nothing looser.
GT_COMMAND = re.compile(r"^/gt(?:-[a-z0-9]+)?:[a-z0-9][a-z0-9-]*(?:\s|$)")
FEED_VERSION = 2
OUT_DIR = "phone/out"
VIEW_RE = re.compile(r"view-([0-9a-f]{16})\.json\Z")
FEED_SKIP = ("thinking",)       # streamed thinking pieces: thousands per session, no text on the phone
LINES_TO_PHONE = 100           # the last lines of a session the phone is sent (line_window: the one place they count)
EVENTS_KEPT = 240              # held in memory between polls, more when the lines need them
VIEW_EVENTS = 1200             # the same, for one view file
EVENTS_HELD_MAX = 10000        # held at most, whatever the lines need
TEXT_CAP = 4000                # a prompt, as the phone sees it
ANSWER_CAP = 12000             # an answer
LINE_CAP = 300                 # a summary, a reason, a system line
FEED_MAX = 512 * 1024          # plaintext of state.json (sealed it stays well under the contents API's 1 MB)
VIEW_MAX = 512 * 1024
PHONE_OPEN_SECONDS = 300       # a hello within this: the page is open (it says hello every 120 s while shown)
PRESENCE_STATES = ("hidden", "closed")   # what the page may tell the Mac when it hides or closes (6d); "open" is a hello
PAGE_SHOWN_SECONDS = 150       # J8: a hello within this and no presence since: the page is being looked at
FAST_GAP, FAST_SECONDS = 2, 60      # STREAM_GAP's place for a minute after a phone prompt (owner 2026-12-13)
STREAM_GAP, IDLE_GAP = 8, 60   # least time between two writes that are not urgent: page open / not open
WRITES_PER_HOUR = 300          # every commit the Mac makes; writes that are not urgent stop at 80 % of it
VIEWS_PER_HOUR = 30
# phone GT Live data (live.json, one sealed file per `live` pairing)
LIVE_MAX = 256 * 1024          # the plaintext handed to seal()
LIVE_SEALED_MAX = 360 * 1024   # the sealed bytes handed to the transport
LIVE_TTL = 300                 # exp - at
LIVE_STALE = 20                # a finished build older than this is not published
LIVE_GAP = 40                  # least time between two builds, and between two content writes to one pairing
LIVE_BEAT = 240                # rewrite of an unchanged file, best effort
LIVE_WRITES_PER_HOUR = 90      # content writes, all pairings together
LIVE_SHARE = 0.6               # of WRITES_PER_HOUR: no content write at or above it
LIVE_WORDS = ("Your prompts, Claude's replies, the session's name and status, the full working folder, tool names with "
              "their description, file name or search, the answers you chose and messages from other sessions go to "
              "this phone, sealed. Credential-shaped lines and private keys are replaced by pattern matching, which is "
              "not a guarantee: an ordinary password, an internal address, a customer or repository name, code, dollar "
              "amounts and token counts in the conversation reach the phone. GitHub stores the sealed file and can see "
              "its size and when it changes. Old sealed copies stay in the repository's history; a phone that was "
              "paired, or anyone who later gets its key, can open the copies made while it was paired. Pairing again "
              "makes a new key; it does not protect what the old key sealed. A session is hidden for a locked project "
              "only when it is registered to that project, runs in its folder or its own recent tool calls name it, "
              "and that takes effect at the next update, not at once.")
VIEWS_KEPT, VIEW_TTL = 3, 2 * 3600
# the phone's page files (design-phone-rich C4), in phone/out/<pid>/: the ONE tuple of their names, for the code that
# writes them and the code that deletes them (at expiry, on the server the phone left, PAGE_FILES_TTL after that
# pairing's last `page` request)
PAGE_FILES = ("page-work.json", "page-builds.json")
PAGE_FILES_TTL = 3600
PAGE_NAMES = ("work", "builds")
PAGE_GAP = 60
PAGE_WRITES_PER_HOUR = 24
PAGE_MAX = 256 * 1024
# the look sync (`look` scope): look_set reaches gt_ui's look writer and nothing else
LOOK_MAX = 8 * 1024            # a look_set's plaintext, and the feed's `look` block
LOOK_SETS_PER_HOUR, LOOK_SETS_PER_HOUR_ALL = 30, 60       # per pairing, and all pairings together
LOOK_ACK_MAX = 2000            # its answer names the keys, so it is longer than other acks
LOOK_KEY_RE = re.compile(r"[a-z0-9_]{1,24}\Z")
LOOK_GEN_RE = re.compile(r"[0-9a-f]{16}\Z")
LOOK_NEVER = ("card",)         # the approval card's default is never part of a look
PRUNE_EVERY = 600
COMPACT_AFTER, COMPACT_GAP = 500, 6 * 3600
BACKOFF_FIRST, BACKOFF_MAX = 60, 900
SESSIONS_CACHE, EXTRAS_CACHE, STATS_CACHE = 20, 60, 15
SESSIONS_TO_PHONE = 30
MAX_LIVE_TO_PHONE = 8            # live sessions one phone can switch between
MAX_PENDING_TO_PHONE = 12        # waiting requests across all of them in one feed
VIEW_LEVELS = ("minimal", "typical", "full", "everything")
# The Mac settings the phone may change, each with its ONLY allowed values (a closed whitelist: two display
# defaults, no guard among them). Nothing else is ever written from the phone.
PHONE_SETTABLE = (("ui_card_default", ("allow", "deny")), ("ui_session_view", VIEW_LEVELS))
MAC_SETTINGS = (("phone_relay", "Phone relay"), ("ui_session_mode", "Session modes"),
                ("ui_card_default", "Approval card default"), ("ui_session_view", "Console view level"))
SUMMARY_KEYS = ("command", "file_path", "notebook_path", "path", "pattern", "url", "query", "prompt", "description")
# the console's rule (claude.html FIGURES): a line holding a dollar amount or a token count is not shown
FIGURES = re.compile(r"\$\s?\d|\b\d[\d,.]*\s*(?:k\s*)?tokens?\b|\btokens?\b|\busd\b", re.I)
LIMIT_RE = re.compile(r"budget|limit|max_budget", re.I)
SUGGEST_YES_NO = (("Yes", "Yes, go ahead."), ("No", "No, not now."))
SUGGEST_BASE = (("Continue", "Continue."), ("Explain", "Explain that in more detail."),
                ("Summarize", "Summarize that in a few short lines."))
SUGGEST_MAX = 8
ACKS_KEPT = 20
SEEN_CAP = 5000
SETTING = "phone_relay"

REPO_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}\Z")
BRANCH_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,62}\Z")
ID_RE = re.compile(r"[0-9a-f]{32}\Z")
PAIR_ID_RE = re.compile(r"[0-9a-f]{16}\Z")
SID_RE = re.compile(r"[0-9a-f]{16}\Z")
HASH_RE = re.compile(r"[0-9a-f]{64}\Z")
RID_RE = re.compile(r"[\x21-\x7e]{1,128}\Z")
NAME_RE = re.compile(r"[A-Za-z0-9 ._-]{1,32}\Z")
REQ_FILE_RE = re.compile(r"([0-9a-f]{32})\.json\Z")
API_RE = re.compile(r"https://([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)(?:/[A-Za-z0-9._~-]+)*\Z")
GIT_URL_RE = re.compile(r"[:/]([A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}?)(?:\.git)?/*\Z")
PAIR_FILE_RE = re.compile(r"pair-([0-9a-f]{16})\.json\Z")

# the exact keys each request type carries (besides v, type, id, pair, ts, exp); anything else is refused
SHAPES = {"hello": set(), "prompt": {"session", "text"},
          "approve": {"session", "request_id", "action_hash", "passkey"},
          "deny": {"session", "request_id", "action_hash"}, "stop": {"session"}, "interrupt": {"session"},
          "view": {"session", "after"}, "focus": {"session"}, "setting": {"key", "value"}, "window_close": set(),
          "answer": {"session", "request_id", "action_hash", "answers"},
          "accept_audit_cut": {"count", "head", "passkey"}, "integrity_restore": {"trip_id", "digest", "passkey"},
          "start": {"model", "folder", "text"}, "engine": {"text"}, "engine_run": {"verb", "engine"},
          "push": {"endpoint", "p256dh", "auth"}, "note": {"session", "text"}, "quickask": {"engine", "text"},
          "look_set": {"gen", "base", "set"}, "rename": {"session", "label"},
          "presence": {"state"}, "model_set": {"session", "model", "effort"},
          "attach": {"session", "mime", "data", "text"},
          "permission_mode": {"session", "mode"},
          "clear": {"session"},
          # owner 2026-12-24: "Show it" -- open a suspected-credential request on the phone that asked
          "reveal": {"session", "request_id", "action_hash"},
          "mac_run": {"session", "text"},
          # away mode (awayrelay23): the phone's signed answer to one of the unlock daemon's asks, carried unchanged
          "away_answer": {"ask_id", "decision", "text_sha256", "passkey"}}
# 10c: the phone may only TIGHTEN a session's permission mode (strictest first); loosening stays at the Mac
PHONE_MODE_RANK = {"plan": 0, "default": 1, "ask": 1, "acceptEdits": 2, "auto": 3}
PHONE_MODE_TARGETS = ("plan", "default", "ask")
ATTACH_MIMES = ("image/png", "image/jpeg", "image/gif", "image/webp")   # the console's send takes images only
ATTACH_MAX_BYTES = 3 * 1024 * 1024                                      # decoded size, strict cap
EFFORT_LEVELS = ("low", "medium", "high")
MODEL_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
QUICKASKS_PER_HOUR = 30        # quick asks from phones, all phones together
QUICKASK_ANSWER_CAP, QUICKASK_TTL = 6000, 900
CUT_ACCEPTS_PER_HOUR = 3       # accept_audit_cut requests (every one counted, refused or not)
JOURNAL_CACHE = 20             # seconds between two reads of the command journal's state for the feed
RESTORES_PER_HOUR = 3          # integrity_restore requests (every one counted, refused or not; design 27 T11)
INTEGRITY_CACHE = 10           # seconds between two reads of the integrity state for the feed (requests read it fresh)
HELD_ALLOWED = ("hello", "view", "focus", "stop", "interrupt", "accept_audit_cut", "presence")   # while TRIPPED or UPDATING (design 27 §3)
# owner 2026-11-26: these two need a fresh passkey assertion (user verified) as `approve` does. A body WITHOUT the
# passkey field passes the shape gate and is refused in the action itself, after its hourly cap has counted it.
PASSKEY_IN_ACTION = ("accept_audit_cut", "integrity_restore")
# the passkey verifier the relay loads (gt_approval.py beside this file): while gt is TRIPPED it is used only when no
# problem names it, so an altered verifier never decides a phone request (restore or accept that at the Mac)
VERIFIER_RE = re.compile(r"(^|/)gt_approval\.py\Z")
# while this Mac's bridge is LOCKED it "runs nothing": only reads and what takes away (deny, stop, interrupt, close)
LOCKED_ALLOWED = ("hello", "view", "focus", "deny", "stop", "interrupt", "window_close", "presence")
# An approval card on the phone shows the WHOLE request or the phone may not allow it (owner: show the action,
# make it unhideable). Whole is the Mac's exact rows (Console.exact_rows, what the Mac's own dialog prints) sent in
# full: at most CARD_ROWS_MAX JSON characters for all the cards of one feed; a card that does not fit beside the ones
# before it follows later (LATER_WHY); rows that alone are over CARD_ROWS_MAX are never whole and the request is
# refused at once (TOO_BIG_REASON). With NO exact rows the earlier rule holds: at most this many characters and line
# breaks in all the shown text fields together; a field with a character a phone does not draw (control, format,
# bidi), a line the Mac hid as a credential, or an input the Mac already cut is never whole, and for
# Write/Edit/NotebookEdit the phone shows the path, never the content (LOW-6).
# Owner rule: every approval dialog has Approve. A long command is sent WHOLE and may be allowed: the ceilings sit far
# above real commands and inside what one feed carries (CARD_ROWS_MAX JSON characters for all cards, checked again in
# the feed, where a card that does not fit beside the ones before it follows later and cannot be allowed until then).
PHONE_WHOLE_CHARS, PHONE_WHOLE_LINES, PHONE_WHOLE_KEYS = 150000, 20000, 12
CONTENT_KEYS = {"Write": ("content",), "Edit": ("old_string", "new_string"), "MultiEdit": ("edits",),
                "NotebookEdit": ("new_source",)}
TOO_LONG_WHY = "too long to approve on the phone: approve on the Mac"
CARD_ROWS_MAX = 160 * 1024       # the most JSON characters all cards' exact rows may take in one feed
LATER_WHY = "another request is shown first; this one follows when it is answered"
TOO_BIG_REASON = "the phone cannot show this request in full, so it was refused without asking: send it smaller, or another way"
COMMON = {"v", "type", "id", "pair", "ts", "exp"}
MAC_ONLY = {"mode", "set_mode", "accept_edits", "auto", "window", "settings",
            "enrol", "enroll", "pair", "pair_confirm", "unlock", "relay_on", "on",
            # D2 P6: client management and the run window's start are done at the Mac only
            "renew", "scopes", "revoke", "passkey", "window_open"}
MAC_ONLY_PREFIXES = ("enrol", "pair")      # enrol*, enroll*, pair*: every enrolment and pairing word
# D2 P5: what each scope lets a client send. An ALLOW list: a type in no scope of the client is refused.
# integrity_restore stays where it was before scopes: with the approve-class actions (accept_audit_cut beside it).
SCOPES = {"watch": ("hello", "view", "focus", "push", "presence"),   # focus: which of the live sessions this phone is looking at (no authority)
          "approve": ("approve", "deny", "answer", "stop", "interrupt", "accept_audit_cut", "window_close",
                      "integrity_restore", "reveal", "permission_mode"),
          "approve_effects": ("access_decide",),     # the phone route of effects (P9): not built, never granted
          "grant_watch": ("follow",),                # reserved for the event feed (D3)
          "dispatch": ("prompt", "setting", "start", "engine", "engine_run", "note", "quickask", "rename",
                       "model_set", "attach", "clear", "mac_run"),
          "live": (),                                      # reading live.json: no request type; only with watch
          "look": ("look_set",)}                           # the shared look: read it in the feed, change it
# away mode (awayrelay23): answering the unlock daemon's asks is an approval, so it rides the approve scope
SCOPES["approve"] = tuple(SCOPES.get("approve") or ()) + ("away_answer",)
# A page wish grants access only to the named view's sealed page file.
SHAPES["page"] = {"name", "open"}
SCOPES["page"] = ("page",)
AWAY_ASKS_MAX = 6              # asks carried in one feed (the daemon holds at most 6, plus one enrolment)
AWAY_TEXT_MAX = 1000           # an ask's card text (gt_unlock_phone.MAX_TEXT): a longer one is left out, never cut
AWAY_CACHE = 5                 # seconds between two phone_asks calls for the feed
AWAY_ASK_RE = re.compile(r"[0-9a-f]{32}\Z")
AWAY_PURPOSE_RE = re.compile(r"[a-z]{1,20}\Z")
RESERVED_TYPES = {"access_decide": "approving effects from the phone is not built in this release",
                  "follow": "following a plan grant is not built yet"}
PAIRABLE_SCOPES = ("watch", "approve", "grant_watch", "dispatch", "live", "look", "page")
DEFAULT_SCOPES = ("watch", "approve")
MIGRATED_SCOPES = ("watch", "approve", "dispatch")   # what the one phone of 0.23.0-early could do
MAX_CLIENTS = 3
CLIENT_DAYS = 30
EXPIRING_DAYS = 5
LAST_SEEN_EVERY = 60
RECEIPTS_KEEP = 24 * 3600
RECEIPTS_MAX = 5000
CURSOR_GAP = 1000
MC_CACHE = 10
# one relay per home (bug 2026-12-25: two console servers each ran one, and the phone's feed flipped between them)
RELAY_LOCK = "relay.lock"      # phone-relay/relay.lock: an exclusive flock, held from before the first poll to the end
RELAY_LOCK_RETRY = 5           # seconds between two tries of a relay that waits for it


class Refused(Exception):
    def __init__(self, msg, rc=2, code="refused"):
        super().__init__(msg)
        self.rc, self.code = rc, code


# ---------------------------------------------------------------- files

def relay_dir(home):
    return os.path.join(os.path.abspath(home), ".claude", "golden-thread", "phone-relay")


def _path(home, name):
    return os.path.join(relay_dir(home), name)


def _ensure(home):
    d = relay_dir(home)
    os.makedirs(d, mode=0o700, exist_ok=True)
    os.chmod(d, 0o700)
    return d


def _write_private(path, data):
    """Atomic write, mode 600, never through a symlink."""
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    tmp ="%s.%s.tmp" % (path, secrets.token_hex(4))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
    try:
        os.write(fd, data if isinstance(data, bytes) else data.encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, path)


def _read_private(path, cap=1024 * 1024):
    """-> bytes or None. Refuses a symlink, a non-regular file or one readable by others."""
    try:
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode) or stat.S_IMODE(st.st_mode) & 0o077:
            raise Refused("%s is not a private regular file (mode 600): refused" % os.path.basename(path), 3)
        with open(path, "rb") as fh:
            return fh.read(cap)
    except FileNotFoundError:
        return None
    except PermissionError:                                 # review R2: gt sandbox mode read-denies this folder
        raise Refused("cannot read the phone relay folder here (gt sandbox mode read-denies it): run this in a "
                      "terminal outside Claude Code", 2) from None


def _read_json(path, default):
    raw = _read_private(path)
    if raw is None:
        return default
    try:
        v = json.loads(raw.decode("utf-8"))
    except ValueError:
        raise Refused("%s is damaged" % os.path.basename(path), 3)
    return v if isinstance(v, type(default)) else default


def load_config(home):
    return _read_json(_path(home, "config.json"), {})


def save_config(home, cfg):
    _ensure(home)
    _write_private(_path(home, "config.json"), json.dumps(cfg, sort_keys=True, indent=1))


def audit(home, event, clock=time.time, **fields):
    """One line per decision. Only short, plain values: never a prompt's text, a key or a token."""
    rec = {"at": int(clock()), "event": str(event)[:40]}
    for k, v in fields.items():
        if v is None:
            continue
        if isinstance(v, bool) or isinstance(v, int):
            rec[k] = v
        else:
            rec[k] = "".join(c for c in str(v) if c.isprintable())[:200]
    _ensure(home)
    path = _path(home, "audit.jsonl")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
    try:
        os.write(fd, (json.dumps(rec, sort_keys=True) + "\n").encode("utf-8"))
    finally:
        os.close(fd)


# ---------------------------------------------------------------- crypto

def _crypto():
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.asymmetric import ec, utils
        from cryptography.hazmat.primitives import hashes
        from cryptography.exceptions import InvalidSignature, InvalidTag
    except ImportError:
        raise Refused("the Python package `cryptography` is missing (the bridge module needs it)", 3)
    return AESGCM, ec, utils, hashes, InvalidSignature, InvalidTag


def b64u(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def unb64u(text, cap=MAX_FILE):
    if not isinstance(text, str) or len(text) > cap * 2 or not re.fullmatch(r"[A-Za-z0-9_-]*", text):
        raise ValueError("not base64url")
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def aad(direction, pair_id, path):
    return ("%s|%s|%s|%s" % (FORMAT, direction, pair_id, path)).encode("ascii")


def seal(key, direction, pair_id, path, plain):
    AESGCM = _crypto()[0]
    n = os.urandom(12)
    c = AESGCM(key).encrypt(n, plain, aad(direction, pair_id, path))
    return json.dumps({"v": FORMAT, "p": pair_id, "n": b64u(n), "c": b64u(c)}, sort_keys=True).encode("ascii")


def unseal(key, direction, pair_id, path, raw):
    """-> plaintext bytes; ValueError for anything that is not a file sealed with `key` for this place."""
    AESGCM, InvalidTag = _crypto()[0], _crypto()[5]
    try:
        doc = json.loads(raw.decode("ascii"))
    except (UnicodeDecodeError, ValueError):
        raise ValueError("not a sealed file")
    if not isinstance(doc, dict) or set(doc) != {"v", "p", "n", "c"} or doc["v"] != FORMAT or doc["p"] != pair_id:
        raise ValueError("not a sealed file for this pairing")
    n, c = unb64u(doc["n"]), unb64u(doc["c"], MAX_REQUEST_FILE)
    if len(n) != 12:
        raise ValueError("bad nonce")
    try:
        return AESGCM(key).decrypt(n, c, aad(direction, pair_id, path))
    except InvalidTag:
        raise ValueError("does not open with this key")


def verify_sig(pub_raw, body, sig_raw):
    """ECDSA P-256 / SHA-256 over the exact body bytes; sig_raw is WebCrypto's r||s (64 bytes)."""
    _, ec, utils, hashes, InvalidSignature, _ = _crypto()
    if not isinstance(sig_raw, bytes) or len(sig_raw) != 64:
        return False
    try:
        pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), pub_raw)
        der = utils.encode_dss_signature(int.from_bytes(sig_raw[:32], "big"), int.from_bytes(sig_raw[32:], "big"))
        pub.verify(der, body, ec.ECDSA(hashes.SHA256()))
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


def confirm_code(key, pair_id, pub_raw):
    """The six digits the phone shows and the owner types at the Mac."""
    d = hmac.new(key, b"gt-phone/1 confirm|" + pair_id.encode("ascii") + b"|" + pub_raw, hashlib.sha256).digest()
    return "%06d" % (int.from_bytes(d[:4], "big") % 1000000)


def fingerprint(pub_raw):
    return hashlib.sha256(pub_raw).hexdigest()[:16]


# ---------------------------------------------------------------- the home check

def machine_id():
    """This machine's id: on Linux the /etc/machine-id value in 8-4-4-4-12 upper case form, on macOS the
    hardware UUID (IOPlatformUUID). None on other platforms or when it cannot be read or is not valid."""
    if sys.platform.startswith("linux"):
        try:
            with open("/etc/machine-id", "r", encoding="utf-8") as f:
                raw = f.read(33)
        except (OSError, ValueError):
            return None
        if not isinstance(raw, str):
            return None
        raw = raw.strip()
        if not re.fullmatch(r"[0-9A-Fa-f]{32}", raw) or int(raw, 16) == 0:
            return None
        raw = raw.upper()
        return "%s-%s-%s-%s-%s" % (raw[:8], raw[8:12], raw[12:16], raw[16:20], raw[20:])
    if sys.platform != "darwin":
        return None
    try:
        p = subprocess.run(["/usr/sbin/ioreg", "-rd1", "-c", "IOPlatformExpertDevice"], capture_output=True,
                           text=True, timeout=10, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r'"IOPlatformUUID"\s*=\s*"([0-9A-Fa-f-]{36})"', p.stdout or "")
    return m.group(1).upper() if m else None


def machine_hash(mid):
    return hashlib.sha256(("gt-phone-relay machine|%s" % mid).encode("ascii")).hexdigest()


def bridge_repo(home):
    """-> "owner/name" of the repository the bridge uses (its `remote` file), lower case, or None."""
    for d in (os.environ.get("BRIDGE_HOME"), os.path.join(os.path.abspath(home), ".agent-bridge")):
        if not d:
            continue
        try:
            with open(os.path.join(d, "remote"), encoding="utf-8") as fh:
                url = fh.read(2048).strip()
        except (OSError, UnicodeDecodeError):
            continue
        m = GIT_URL_RE.search(url)
        if m:
            return m.group(1).lower()
    return None


def _repo_problem(home, repo):
    """The relay's repository must be its own: never the bridge's mailbox repository (owner ruling 0.23.0)."""
    if not REPO_RE.match(repo or ""):
        return "give --repo OWNER/NAME (a private repository of the relay's own)"
    if bridge_repo(home) == repo.lower():
        return ("%s is the bridge's mailbox repository: the phone relay uses a separate private repository of its "
                "own" % repo)
    return None


def _api_problem(api):
    if not isinstance(api, str) or not API_RE.match(api):
        return "the API base must be a plain https address with no query, fragment or trailing slash"
    return None


def home_check(home, machine=None):
    """-> the config, or Refused. The relay runs only on a Mac configured as home, and only that very Mac."""
    cfg = load_config(home)
    if cfg.get("home") is not True:
        raise Refused("this machine is not configured as the home Mac: the phone relay runs only there "
                      "(gt_phone_relay.py setup --home-mac, at the home Mac, with Touch ID)", 3, "not-home")
    mid = machine() if callable(machine) else (machine if machine is not None else machine_id())
    if not mid or not hmac.compare_digest(machine_hash(mid), str(cfg.get("machine", ""))):
        raise Refused("the phone relay was set up on another machine; this one is not the home Mac", 3, "not-home")
    has_home = "home_server" in cfg
    if not (has_home and "repo" not in cfg):               # home only: no away server to check
        if not REPO_RE.match(str(cfg.get("repo", ""))) or not BRANCH_RE.match(str(cfg.get("branch", ""))):
            raise Refused("the relay config names no valid repository and branch", 3, "not-home")
        why = _repo_problem(home, str(cfg["repo"])) or (_api_problem(cfg["api"]) if "api" in cfg else None)
        if why:
            raise Refused(why, 3, "not-home")
    if has_home:                                           # never the token file: a missing one only fails home
        hs = cfg["home_server"] if isinstance(cfg["home_server"], dict) else {}
        why = _servers_lib().gitea_problem(hs.get("api"), hs.get("repo"), hs.get("branch"))
        if why:
            raise Refused(why, 3, "not-home")
    return cfg


def setting_on(home):
    """The kill switch: vault-config.json `phone_relay` must be exactly "on". Unreadable = off (fail closed)."""
    try:
        with open(os.path.join(os.path.abspath(home), ".claude", "vault-config.json"), encoding="utf-8") as fh:
            d = json.load(fh)
        # The phone setup is off unless phone_setup is exactly "on" (0.23.0 default is off).
        return isinstance(d, dict) and d.get(SETTING) == "on" and d.get("phone_setup") == "on"
    except (OSError, ValueError):
        return False


# ---- descriptive push text (owner 2026-12-26, phone_push_detail). The text made here goes ONLY into the encrypted
# web push payload (its `t`): never an audit line, a log, the runtime file or any file on a server.
PUSH_DETAIL_SETTING = "phone_push_detail"
PUSH_DETAIL_MAX = 120
_PUSH_DROP = re.compile("|".join((
    r"[A-Za-z][A-Za-z0-9+.-]*://[^\s/@]+@\S*",                                     # an address with credentials
    r"\beyJ[A-Za-z0-9_-]{8,}(?:\.[A-Za-z0-9_-]+)*",                                # a JWT
    r"\b(?:gh[pousr]_|github_pat_|glpat-|sk-|pk-|rk-|xox[abeprs]-|AKIA|ASIA|AIza|ya29\.)[A-Za-z0-9_./+=-]{6,}",
    r"(?i:\b(?:pass(?:word|wd|phrase|code)?|pwd|secret|token|credential|bearer|authorization|"
    r"(?:api|access|private|secret|auth)[ _-]?key)s?\b\s*(?:(?:[:=]|\bis\b)\s*)?\S+)",   # the word and what follows it
    r"\b[0-9A-Fa-f]{16,}\b",                                                       # a long hex string
)))
_PUSH_LONG = re.compile(r"[A-Za-z0-9+/=_.~%-]{20,}")
_PUSH_WORD = re.compile(r"[A-Za-z][a-z]*(?:[-.][A-Za-z]?[a-z]+)*")                  # a long but ordinary word
_PUSH_TOOL = re.compile(r"[A-Za-z][A-Za-z0-9_.:-]{0,63}")


def push_detail_on(home):
    """phone_push_detail is exactly "descriptive". Unset, unknown or unreadable: basic (the fixed words)."""
    try:
        with open(os.path.join(os.path.abspath(home or os.path.expanduser("~")), ".claude", "vault-config.json"),
                  encoding="utf-8") as fh:
            d = json.load(fh)
        return isinstance(d, dict) and d.get(PUSH_DETAIL_SETTING) == "descriptive"
    except (OSError, ValueError):
        return False


def push_scrub(text, limit=PUSH_DETAIL_MAX):
    """-> `text` as one plain line with everything that looks like a secret taken out, cut to `limit`; None when in
    doubt (key material, or too little left to say anything): the caller then sends the fixed words."""
    if not isinstance(text, str) or not text.strip():
        return None
    if "-----BEGIN" in text or "PRIVATE KEY" in text.upper():
        return None
    t = "".join(" " if unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp", "Co", "Cs") else ch for ch in text)
    t = _PUSH_DROP.sub(" ", t)
    t = _PUSH_LONG.sub(lambda m: m.group(0) if _PUSH_WORD.fullmatch(m.group(0)) else " ", t)
    t = " ".join(t.split())
    if len(re.findall(r"[^\W_]", t)) < 3:
        return None
    limit = max(8, int(limit))
    if len(t) > limit:
        t = t[:limit - 1].rstrip() + "\u2026"
    return t


def _push_lines(text):
    out = []
    for ln in str(text).splitlines():
        ln = re.sub(r"^[\s#>*\-`|]+", "", ln).replace("`", "").replace("**", "").strip()
        if ln:
            out.append(ln)
    return out


def push_reply_line(text):
    """The line of a reply a notification shows: its closing question, else its first line. None when empty."""
    lines = _push_lines(text)
    if not lines:
        return None
    if lines[-1].endswith("?"):
        return re.split(r"(?<=[.!?])\s+", lines[-1])[-1]
    return lines[0]


def load_key(home):
    raw = _read_private(_path(home, "pair.key"), 64)
    if raw is None or len(raw) != 32:
        return None
    return raw


# ---------------------------------------------------------------- clients (D2 P5)

def in_dir(pid):
    return "%s/%s" % (IN_DIR, pid)


def out_dir(pid):
    return "%s/%s" % (OUT_DIR, pid)


def out_path(pid):
    return "%s/%s/state.json" % (OUT_DIR, pid)


def live_path(pid):
    return "%s/live.json" % out_dir(pid)


def view_path(pid, sid):
    return "%s/%s/view-%s.json" % (OUT_DIR, pid, sid)


def key_path(home, pid):
    return os.path.join(relay_dir(home), "keys", "%s.key" % pid)


def load_client_key(home, pid):
    if not PAIR_ID_RE.match(str(pid)):
        return None
    raw = _read_private(key_path(home, pid), 64)
    return raw if raw is not None and len(raw) == 32 else None


def _write_key(home, pid, key):
    d = os.path.dirname(key_path(home, pid))
    os.makedirs(d, mode=0o700, exist_ok=True)
    os.chmod(d, 0o700)
    _write_private(key_path(home, pid), key)


def _rm(path):
    try:
        os.remove(path)
    except FileNotFoundError:
        pass


MAC_RUN_FILE = "mac-run.json"
MAC_RUN_LOCK = "mac-run.lock"
MAC_RUN_TTL = 24 * 3600
MAC_RUN_MAX = 5


@contextmanager
def _mac_run_locked(home):
    """Serialize queue changes with other relay and revoke processes."""
    path = _path(home, MAC_RUN_LOCK)
    _ensure(home)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or stat.S_IMODE(st.st_mode) & 0o077:
            raise Refused("the Mac command queue lock is not private", code="queue")
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _mac_run_rows(home):
    raw = _read_private(_path(home, MAC_RUN_FILE), 32769)
    if raw is None:
        return []
    if len(raw) > 32768:
        raise Refused("the Mac command queue is too large", code="queue")
    try:
        rows = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError):
        raise Refused("the Mac command queue is damaged", code="queue")
    if not isinstance(rows, list) or not all(
            isinstance(r, dict) and set(r) == {"id", "at", "pair", "session", "text"}
            and isinstance(r["id"], str) and ID_RE.match(r["id"])
            and type(r["at"]) is int and isinstance(r["pair"], str) and PAIR_ID_RE.match(r["pair"])
            and isinstance(r["session"], str) and SID_RE.match(r["session"])
            and isinstance(r["text"], str) and 1 <= len(r["text"]) <= 2000 and r["text"].isprintable()
            for r in rows):
        raise Refused("the Mac command queue is damaged", code="queue")
    return rows


def _mac_run_current(rows, now):
    return [r for r in rows if 0 <= now - r["at"] < MAC_RUN_TTL]


def _mac_run_save(home, rows):
    _write_private(_path(home, MAC_RUN_FILE), json.dumps(rows, sort_keys=True))


def mac_run_list(home):
    """Commands awaiting the owner at the Mac. Reading this does not execute them."""
    try:
        bridge = os.environ.get("BRIDGE_HOME") or os.path.join(os.path.expanduser("~"), ".agent-bridge")
        if os.path.exists(os.path.join(bridge, "LOCKED")):
            return []
        integrity = _core_module(home, "gt_integrity")
        if integrity is not None:
            state = integrity.trip_state(home)
            if not isinstance(state, dict) or state.get("state") in ("TRIPPED", "UPDATING"):
                return []
        with _mac_run_locked(home):
            now = int(time.time())
            paired = clients(load_config(home))
            return [dict(r) for r in _mac_run_current(_mac_run_rows(home), now)
                    if r["pair"] in paired and not client_expired(paired[r["pair"]], now)]
    except (Refused, OSError, ValueError, TypeError):
        return []


def mac_run_drop(home, rid):
    """Remove one queued command; never open or execute it."""
    if not isinstance(rid, str) or not ID_RE.match(rid):
        return
    with _mac_run_locked(home):
        rows = _mac_run_rows(home)
        remaining = [r for r in rows if r["id"] != rid]
        if len(remaining) != len(rows):
            _mac_run_save(home, remaining)


def _mac_run_drop_pair(home, pid):
    with _mac_run_locked(home):
        rows = _mac_run_rows(home)
        remaining = [r for r in rows if r["pair"] != pid]
        if len(remaining) != len(rows):
            _mac_run_save(home, remaining)


def clean_scopes(scopes, pairing=True):
    """-> a sorted tuple of scope names, or Refused. Pairing may grant PAIRABLE_SCOPES only (approve_effects is the
    phone route of effects, which is not built)."""
    if isinstance(scopes, str):
        scopes = [x.strip() for x in scopes.split(",") if x.strip()]
    if not isinstance(scopes, (list, tuple)) or not scopes:
        raise Refused("give the scopes as a comma list of: %s" % ", ".join(PAIRABLE_SCOPES), 2, "scope")
    allowed = PAIRABLE_SCOPES if pairing else tuple(SCOPES)
    bad = [x for x in scopes if x not in allowed]
    if bad or len(set(scopes)) != len(scopes):
        raise Refused("unknown or repeated scope: %s (allowed: %s)" % (", ".join(map(str, bad)) or "repeated",
                                                                       ", ".join(allowed)), 2, "scope")
    if "live" in scopes and "watch" not in scopes:
        raise Refused("the live scope needs watch too", 2, "scope")
    return tuple(x for x in SCOPES if x in scopes)


def scope_types(scopes):
    out = set()
    for s in scopes or ():
        out.update(SCOPES.get(s, ()))
    return out


ALL_TYPES = scope_types(SCOPES)


def clients(cfg):
    """The well-formed clients of `cfg`: {pair id: record}."""
    out = {}
    for pid, c in ((cfg or {}).get("clients") or {}).items():
        if PAIR_ID_RE.match(str(pid)) and isinstance(c, dict) and isinstance(c.get("pub"), str) and \
                isinstance(c.get("expires_at"), int) and isinstance(c.get("scopes"), list):
            out[pid] = c
    return out


def client_expired(c, now):
    return now >= int(c.get("expires_at") or 0)


def client_row(pid, c, now):
    return {"pid": pid, "name": c.get("name"), "fingerprint": c.get("fingerprint"), "scopes": list(c.get("scopes") or []),
            "passkey": bool(c.get("passkey")), "paired_at": c.get("paired_at"), "expires_at": c.get("expires_at"),
            "last_seen": c.get("last_seen"), "state": "expired" if client_expired(c, now) else "active"}


def _points(v):
    """True for [yellow, red] percentages."""
    return isinstance(v, list) and len(v) == 2 and all(type(x) is int and 1 <= x <= 100 for x in v) and v[0] <= v[1]


def sessions(home, clock=time.time):
    """`sessions`: every client with pid, name, fingerprint, scopes, passkey yes/no, paired_at, expires_at,
    last_seen and state."""
    cfg = migrate(home, clock)
    now = clock()
    return [client_row(pid, c, now) for pid, c in sorted(clients(cfg).items())]


def migrate(home, clock=time.time):
    """0.23.0-early kept ONE phone (config "phone", pair.key, seen.json). -> the config with that phone as one
    client: watch, approve and dispatch (today's rights, never approve_effects), expiring CLIENT_DAYS from now. The
    config is written first and each later step is redone when found half done, so a kill between steps recovers:
    config (client added) -> keys/<pid>.key -> live seen.json ids as refused/replay receipts -> config (phone gone,
    old_out_pending) -> pair.key and seen.json removed. The old phone/out/state.json is removed at the next poll."""
    cfg = load_config(home)
    old = cfg.get("phone")
    if not isinstance(old, dict):
        for f in ("pair.key", "seen.json"):              # a kill after the last config write left them: finished here
            _rm(_path(home, f))                            # (review L3; nothing else reads either once "phone" is gone)
        return cfg
    pid = str(old.get("pair_id") or "")
    if not PAIR_ID_RE.match(pid) or not isinstance(old.get("pub"), str):
        cfg.pop("phone", None)
        save_config(home, cfg)
        return cfg
    now = int(clock())
    cl = cfg.setdefault("clients", {})
    if pid not in cl:
        cl[pid] = {"pub": old["pub"], "passkey": None, "name": old.get("name") or "phone",
                   "fingerprint": old.get("fingerprint") or fingerprint(unb64u(old["pub"])),
                   "scopes": list(MIGRATED_SCOPES), "paired_at": old.get("paired_at") or now,
                   "expires_at": now + CLIENT_DAYS * 86400, "last_seen": None, "state": "active"}
        save_config(home, cfg)
    if load_client_key(home, pid) is None:
        k = load_key(home)
        if k is not None:
            _write_key(home, pid, k)
    try:
        seen = _read_json(_path(home, "seen.json"), {})
    except Refused:
        seen = {}
    if seen:
        rc = Receipts(home, clock)
        try:
            for rid, exp in seen.items():
                if ID_RE.match(str(rid)):
                    rc.seed(pid, rid, "replay")
        finally:
            rc.close()
    cfg.pop("phone", None)
    cfg["old_out_pending"] = True
    save_config(home, cfg)
    for f in ("pair.key", "seen.json"):
        _rm(_path(home, f))
    audit(home, "migrated", clock=clock, pair=pid, reason="one phone became one client (watch, approve, dispatch)")
    return cfg


# ---------------------------------------------------------------- gt core, from its hooks folder

_CORE = {}


def _core_module(home, name):
    """gt core's `name`.py from <home>/.claude/golden-thread/hooks, loaded under a private module name, after a
    realpath check that the file really is there (not a link). None when it is absent."""
    d = os.path.join(os.path.abspath(home), ".claude", "golden-thread", "hooks")
    p = os.path.join(d, name + ".py")
    try:
        st = os.lstat(p)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode) or os.path.dirname(os.path.realpath(p)) != os.path.realpath(d):
        return None
    hit = _CORE.get(p)
    if hit is not None and hit[0] == (st.st_mtime_ns, st.st_size):
        return hit[1]
    if d not in sys.path:
        sys.path.append(d)
    spec = importlib.util.spec_from_file_location("_gt_relay_core_" + name, p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    _CORE[p] = ((st.st_mtime_ns, st.st_size), mod)
    return mod


def mc_remote_state(home):
    """gt core's machine switch for network paths (gt_anchor.mc_remote_state): -> (allowed, why). gt core absent,
    or any error: not allowed (fail closed)."""
    try:
        A = _core_module(home, "gt_anchor")
        if A is None:
            return False, "remote paths off (mc_remote): gt core's gt_anchor.py is not in its hooks folder"
        ok, why = A.mc_remote_state(os.path.abspath(home))
        return bool(ok is True), str(why)
    except Exception as exc:                                # noqa: BLE001
        return False, "remote paths off (mc_remote): %s" % type(exc).__name__


def require_mc_remote(home):
    ok, why = mc_remote_state(home)
    if not ok:
        raise Refused(why, 2, "off")


def anchor_module(home):
    return _core_module(home, "gt_anchor")


def confirm_action(home, action, fields=None):
    """gt unlock's confirm_action from gt core's hooks folder: ONE fresh factor, the authority words the prompt.
    -> True, or Refused. A terminal only (the authority's requester rule)."""
    for name in ("GT_UNLOCK_HOME", "GT_UNLOCK_TEST_SERVER_PID", "GT_UNLOCK_STDIN_ANSWERS"):
        os.environ.pop(name, None)
    try:
        cl = _core_module(home, "gt_unlock_client")
        if cl is None:
            raise Refused("gt core's unlock client is not in its hooks folder: install gt", 2, "presence")
        res = cl.confirm(action, dict(fields or {}), answer=cl.tty_answer)
    except Refused:
        raise
    except Exception as exc:                                # noqa: BLE001 -- never a pass
        raise Refused("the confirmation failed (%s): nothing was done" % type(exc).__name__, 2, "presence")
    if not isinstance(res, dict) or res.get("confirmed") is not True:
        raise Refused("not confirmed (%s): nothing was done" % str((res or {}).get("message") or "no")[:160], 2,
                      "presence")
    return True


# ---------------------------------------------------------------- receipts (D2 P6)

class Receipts:
    """relay-receipts.db: receipts(client, id, thread, body_sha, status, outcome, at) and decisions(thread,
    request_id, decision, action_hash, at). Mode 600, never through a link."""

    def __init__(self, home, clock=time.time):
        self.clock = clock
        _ensure(home)
        path = _path(home, "relay-receipts.db")
        if os.path.islink(path):
            raise Refused("relay-receipts.db is a link: refused", 3)
        if not os.path.exists(path):
            os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600))
        os.chmod(path, 0o600)
        self.path = path
        self.db = sqlite3.connect(path, timeout=10, isolation_level=None)
        self.db.execute("CREATE TABLE IF NOT EXISTS receipts (client TEXT NOT NULL, id TEXT NOT NULL, thread TEXT "
                        "NOT NULL, body_sha TEXT NOT NULL, status TEXT NOT NULL, outcome TEXT, at INTEGER NOT NULL, "
                        "PRIMARY KEY (client, id))")
        self.db.execute("CREATE TABLE IF NOT EXISTS decisions (thread TEXT NOT NULL, request_id TEXT NOT NULL, "
                        "decision TEXT NOT NULL, action_hash TEXT, at INTEGER NOT NULL, PRIMARY KEY (thread, "
                        "request_id))")
        self.ident = self._ident()

    def _ident(self):
        try:
            st = os.lstat(self.path)
        except OSError:
            return None
        return st.st_dev, st.st_ino

    def replaced(self):
        """The file this connection holds is no longer the one at the path: sqlite refuses every write to it."""
        return self._ident() != self.ident

    def close(self):
        try:
            self.db.close()
        except Exception:                                   # noqa: BLE001
            pass

    def get(self, client, rid):
        r = self.db.execute("SELECT thread, body_sha, status, outcome FROM receipts WHERE client=? AND id=?",
                            (client, rid)).fetchone()
        if r is None:
            return None
        try:
            outcome = json.loads(r[3]) if r[3] else {}
        except ValueError:
            outcome = {}
        return {"thread": r[0], "body_sha": r[1], "status": r[2], "outcome": outcome}

    def begin(self, client, rid, thread, body_sha):
        """INSERT OR IGNORE a pending receipt. -> True when this call inserted it."""
        cur = self.db.execute("INSERT OR IGNORE INTO receipts (client, id, thread, body_sha, status, outcome, at) "
                              "VALUES (?, ?, ?, ?, 'pending', NULL, ?)", (client, rid, thread, body_sha,
                                                                         int(self.clock())))
        return cur.rowcount == 1

    def finish(self, client, rid, ok, message, code=None, cap=200):
        self.db.execute("UPDATE receipts SET status=?, outcome=?, at=? WHERE client=? AND id=?",
                        ("ok" if ok else "refused", json.dumps({"ok": bool(ok), "message": str(message)[:cap],
                                                                "code": code}), int(self.clock()), client, rid))

    def seed(self, client, rid, code):
        """A finished refusal for an id that must never run (migration: the old seen ids)."""
        self.db.execute("INSERT OR IGNORE INTO receipts (client, id, thread, body_sha, status, outcome, at) VALUES "
                        "(?, ?, '', '', 'refused', ?, ?)", (client, rid, json.dumps(
                            {"ok": False, "message": "already used (replay)", "code": code}), int(self.clock())))

    def interrupt_pending(self):
        """Receipts left pending by a crash: refused/interrupted, never re-run. -> how many."""
        cur = self.db.execute("UPDATE receipts SET status='refused', outcome=? WHERE status='pending'", (json.dumps(
            {"ok": False, "message": "interrupted (the Mac stopped while handling it); not re-run",
             "code": "interrupted"}),))
        return cur.rowcount

    def prune(self):
        """Finished receipts older than RECEIPTS_KEEP go; then the oldest finished ones above RECEIPTS_MAX."""
        now = int(self.clock())
        self.db.execute("DELETE FROM receipts WHERE status != 'pending' AND at < ?", (now - RECEIPTS_KEEP,))
        n = self.db.execute("SELECT COUNT(*) FROM receipts").fetchone()[0]
        if n > RECEIPTS_MAX:
            self.db.execute("DELETE FROM receipts WHERE rowid IN (SELECT rowid FROM receipts WHERE status != 'pending' "
                            "ORDER BY at, rowid LIMIT ?)", (n - RECEIPTS_MAX,))
        self.db.execute("DELETE FROM decisions WHERE at < ?", (now - RECEIPTS_KEEP,))

    def decision(self, thread, request_id):
        r = self.db.execute("SELECT decision, action_hash FROM decisions WHERE thread=? AND request_id=?",
                            (thread, request_id)).fetchone()
        return {"decision": r[0], "action_hash": r[1]} if r else None

    def decided(self, thread, request_id, decision, action_hash):
        self.db.execute("INSERT OR IGNORE INTO decisions (thread, request_id, decision, action_hash, at) VALUES "
                        "(?, ?, ?, ?, ?)", (thread, request_id, decision, action_hash, int(self.clock())))


# ---------------------------------------------------------------- the pace, and the order of a pass

def poll_wait(now, page_open, alert_at):
    """Seconds until the next read: POLL_ACTIVE while the page is open and for ALERT_FAST_SECONDS after a "needs you"
    alert went out (`alert_at`, or None), else POLL_IDLE."""
    if page_open or (alert_at is not None and 0 <= now - alert_at < ALERT_FAST_SECONDS):
        return POLL_ACTIVE
    return POLL_IDLE


def act_then_delete(act, delete):
    """act()'s result, with delete() called once act() has ended, also when it raised. A stop in between leaves the
    request files there: their receipts answer them at the next start, and nothing runs a second time."""
    try:
        return act()
    finally:
        delete()


# ---------------------------------------------------------------- the view cursor (D2 P7)

def view_cursor(after, held, newest, known, cap=None):
    """Delta or snapshot for a view request. `held`: the compact events held for the session, oldest first;
    `newest`: its newest seq; `known`: the phone saw this session before. -> {"snapshot", "reason", "after",
    "events", "newest", "truncated"}. Snapshot (line_window, as much of it as fits) when after is 0, the session is
    unknown, after is past newest, after is older than the oldest held - 1, newest - after > CURSOR_GAP, or the delta
    is over the cap; else the events with seq > after. "truncated": a snapshot that left older lines out."""
    cap = VIEW_MAX - 4096 if cap is None else cap
    held = [e for e in held if isinstance(e, dict) and isinstance(e.get("seq"), int)]
    oldest = held[0]["seq"] if held else newest + 1
    reason = None
    if isinstance(after, bool) or not isinstance(after, int) or after < 0:
        reason = "bad-after"
    elif after == 0:
        reason = "first"
    elif not known:
        reason = "unknown-session"
    elif after > newest:
        reason = "ahead"
    elif after < oldest - 1:
        reason = "pruned"
    elif newest - after > CURSOR_GAP:
        reason = "gap"
    if reason is None:
        delta = [e for e in held if e["seq"] > after]
        if len(json.dumps(delta, sort_keys=True).encode("utf-8")) + 2 > cap:
            reason = "oversize"
        else:
            return {"snapshot": False, "reason": None, "after": after, "events": delta, "newest": newest,
                    "truncated": False}
    lines = line_window(held)
    evs, cut = fit(lines, cap)
    return {"snapshot": True, "reason": reason, "after": 0, "events": evs, "newest": newest,
            "truncated": cut or _left_out(held, lines)}


# ---------------------------------------------------------------- transports

class TransportError(Exception):
    def __init__(self, msg, rate=False):
        super().__init__(msg)
        self.rate = bool(rate)          # GitHub said "rate limit": the relay backs off


class LocalTransport:
    """A directory standing in for the repository branch (tests, dry runs). sha = git's blob sha of the content.
    commits counts what would be commits on GitHub; compact() starts it again (the branch's history dropped)."""

    def __init__(self, root):
        self.root = os.path.abspath(root)
        self.commits = 0

    def compact(self, message=""):
        self.commits = 0
        return True

    @staticmethod
    def _sha(data):
        return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()

    def _full(self, path):
        full = os.path.normpath(os.path.join(self.root, path))
        if not full.startswith(self.root + os.sep):
            raise TransportError("path outside the transport")
        return full

    def list_dir(self, path):
        full = self._full(path)
        if not os.path.isdir(full):
            return []
        out = []
        for name in sorted(os.listdir(full)):
            p = os.path.join(full, name)
            if os.path.isfile(p) and not os.path.islink(p):
                with open(p, "rb") as fh:
                    out.append((name, self._sha(fh.read()), os.path.getsize(p)))
        return out

    def get(self, path):
        full = self._full(path)
        if not os.path.isfile(full):
            return None
        with open(full, "rb") as fh:
            data = fh.read()
        return data, self._sha(data)

    def put(self, path, data, sha=None, message=""):
        full = self._full(path)
        cur = self.get(path)
        if (cur[1] if cur else None) != sha:
            raise TransportError("conflict: the file changed")
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as fh:
            fh.write(data)
        self.commits += 1
        return self._sha(data)

    def delete(self, path, sha, message=""):
        cur = self.get(path)
        if cur is None:
            return
        if cur[1] != sha:
            raise TransportError("conflict: the file changed")
        os.remove(self._full(path))
        self.commits += 1


def find_gh():
    """`gh` as an absolute path: the console server runs under a bare PATH (owner, 2026-11-19: the relay logged "gh could
    not run (FileNotFoundError)" and the phone sat on "Waiting for the Mac"). PATH first, then the usual install folders."""
    import shutil
    found = shutil.which("gh")
    if found:
        return found
    for d in ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", os.path.expanduser("~/.local/bin")):
        p = os.path.join(d, "gh")
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return "gh"


ENDED_KEEP_S = 24 * 3600          # an ended session stays in the phone's list for a day (owner, 2026-11-19: dead ones piled up)
ENDED_KEEP_N = 5                  # and at most this many of them


def recent_sessions(rows, now):
    """The phone's session list: every session that has not ended, then the newest ended ones that ended within a day,
    at most ENDED_KEEP_N. Order is kept (newest first). A row with no readable end time counts as old."""
    def ended_at(r):
        e = r.get("ended")
        if not e:
            return None
        try:
            import datetime as _dt
            return _dt.datetime.fromisoformat(str(e).replace("Z", "+00:00")).timestamp()
        except (ValueError, TypeError):
            return 0
    out, ended = [], 0
    for r in rows:
        dead = r.get("state") == "ended" or bool(r.get("ended"))      # whatever its state word, an end time means it is over
        if not dead:
            out.append(r)
            continue
        t = ended_at(r)
        if t and now - t <= ENDED_KEEP_S and ended < ENDED_KEEP_N:
            out.append(r)
            ended += 1
    return out


class GhTransport:
    """The repository branch through `gh api` (the gh login already on this Mac). argv only, never a shell."""

    def __init__(self, repo, branch, gh=None, runner=None, timeout=30, api=None):
        if not REPO_RE.match(repo or "") or not BRANCH_RE.match(branch or ""):
            raise Refused("bad repository or branch name")
        if api is not None and _api_problem(api):
            raise Refused(_api_problem(api))
        self.repo, self.branch, self.gh, self.timeout = repo, branch, gh or find_gh(), timeout
        self._look_for_gh = gh is None                      # a kept transport finds a `gh` installed or moved later
        # GitHub Enterprise: gh's --hostname is the API base's host (api.github.com is gh's default, github.com)
        host = API_RE.match(api).group(1).lower() if api else "api.github.com"
        self.host = None if host == "api.github.com" else host
        self.runner = runner or subprocess.run

    def _api(self, method, path, body=None, ok404=False):
        argv = [self.gh, "api"] + (["--hostname", self.host] if self.host else []) + [
                "-X", method, "-H", "Accept: application/vnd.github+json",
                "-H", "X-GitHub-Api-Version: 2022-11-28", "repos/%s/%s" % (self.repo, path)]
        if body is not None:
            argv += ["--input", "-"]
        env = {k: v for k, v in os.environ.items() if k not in ("GH_TOKEN", "GITHUB_TOKEN")}
        try:
            p = self.runner(argv, input=json.dumps(body) if body is not None else None, capture_output=True,
                            text=True, timeout=self.timeout, env=env)
        except (OSError, subprocess.SubprocessError) as exc:
            if self._look_for_gh and isinstance(exc, FileNotFoundError):
                self.gh = find_gh()                         # for the next call
            raise TransportError("gh could not run (%s)" % type(exc).__name__)
        if p.returncode != 0:
            said = (p.stdout or "") + (p.stderr or "")
            if ok404 and "404" in said:
                return None
            if re.search(r"rate limit|HTTP 429|abuse detection", said, re.I):
                raise TransportError("GitHub's rate limit (gh api %s)" % method, rate=True)
            raise TransportError("gh api %s failed (exit %d)" % (method, p.returncode))
        try:
            return json.loads(p.stdout) if (p.stdout or "").strip() else {}
        except ValueError:
            raise TransportError("gh api answered something that is not JSON")

    def _cpath(self, path):
        # percent-encoded: a name written by someone else ("?", "#", an accent, a lone surrogate) stays a name
        return "contents/%s" % urllib.parse.quote(path, safe="/", errors="replace")

    def list_dir(self, path):
        r = self._api("GET", "%s?ref=%s" % (self._cpath(path), self.branch), ok404=True)
        if not isinstance(r, list):
            return []
        return [(str(e.get("name")), str(e.get("sha")), int(e.get("size") or 0))
                for e in r if isinstance(e, dict) and e.get("type") == "file"]

    def get(self, path):
        r = self._api("GET", "%s?ref=%s" % (self._cpath(path), self.branch), ok404=True)
        if not isinstance(r, dict) or r.get("type") != "file" or r.get("encoding") != "base64":
            return None
        try:
            return base64.b64decode("".join(str(r.get("content", "")).split())), str(r.get("sha"))
        except ValueError:
            raise TransportError("unreadable content")

    def put(self, path, data, sha=None, message="gt phone relay"):
        body = {"message": message, "content": base64.b64encode(data).decode("ascii"), "branch": self.branch}
        if sha:
            body["sha"] = sha
        r = self._api("PUT", self._cpath(path), body)
        return str(((r or {}).get("content") or {}).get("sha") or "")

    def delete(self, path, sha, message="gt phone relay"):
        self._api("DELETE", self._cpath(path), {"message": message, "sha": sha, "branch": self.branch}, ok404=True)

    def create_branch(self):
        """An ORPHAN branch holding only phone/README.txt: none of main's files. Run once by `setup`."""
        if self._api("GET", "git/ref/heads/%s" % self.branch, ok404=True):
            return False
        blob = self._api("POST", "git/blobs", {"encoding": "utf-8", "content":
                                                "gt phone relay files (sealed). The bridge never reads this branch.\n"})
        tree = self._api("POST", "git/trees", {"tree": [{"path": "phone/README.txt", "mode": "100644", "type": "blob",
                                                         "sha": blob["sha"]}]})
        commit = self._api("POST", "git/commits", {"message": "gt phone relay: start", "tree": tree["sha"],
                                                   "parents": []})
        self._api("POST", "git/refs", {"ref": "refs/heads/%s" % self.branch, "sha": commit["sha"]})
        return True

    def compact(self, message="gt phone relay: compacted"):
        """Drop the branch's history: one PARENTLESS commit of the head's own tree, the branch moved onto it. The
        files stay as they are (same tree, same blob shas). Refuses (False) when the head moved while it worked:
        a phone request landed, so it is tried again later. Only this relay's own branch: never main."""
        sha = re.compile(r"[0-9a-f]{40}\Z")
        if self.branch == "main":
            return False
        ref = self._api("GET", "git/ref/heads/%s" % self.branch)
        head = str(((ref or {}).get("object") or {}).get("sha") or "")
        com = self._api("GET", "git/commits/%s" % head) if sha.match(head) else None
        tree = str(((com or {}).get("tree") or {}).get("sha") or "")
        if not sha.match(tree):
            raise TransportError("the branch head could not be read")
        new = str((self._api("POST", "git/commits", {"message": message, "tree": tree, "parents": []}) or {})
                  .get("sha") or "")
        again = str(((self._api("GET", "git/ref/heads/%s" % self.branch) or {}).get("object") or {}).get("sha") or "")
        if not sha.match(new) or again != head:
            return False
        self._api("PATCH", "git/refs/heads/%s" % self.branch, {"sha": new, "force": True})
        return True


_HTTP_CAP = 16 * 1024 * 1024          # a GitHub answer larger than this is refused, not read into memory twice
# GitHub's secondary limit can be a 403 with no header that says so: only its message does (as the `gh` route reads it)
_RATE_SAID = re.compile(r"rate limit|abuse detection", re.I)
_ETAG_KEEP = 256                      # remembered ETag answers (oldest dropped first)
_TOKEN_RE = re.compile(r"[A-Za-z0-9_]{20,255}\Z")
_ETAG_RE = re.compile(r'(W/)?"[\x21\x23-\x7e]{0,200}"\Z')


def _https_connect(host, timeout):
    """A verified-TLS connection (certificate and host name checked by the default context)."""
    import http.client
    import ssl
    return http.client.HTTPSConnection(host, timeout=timeout, context=ssl.create_default_context())


class HttpTransport(GhTransport):
    """GhTransport over one kept-open HTTPS connection to api.github.com, with ETags (If-None-Match), in place of
    starting `gh` per request. The token comes from `gh auth token` once, is held in memory only, is sent only to
    api.github.com over verified TLS, and never appears in an error, a log line or repr(). With no usable token,
    or a GitHub Enterprise host, every call goes through `gh api` exactly as GhTransport does. The poll thread and the
    feed's write thread share it: one lock holds each request and its answer together (and the token and the ETags)."""

    def __init__(self, repo, branch, gh=None, runner=None, timeout=30, api=None, connect=None, clock=None,
                 idle=50):
        GhTransport.__init__(self, repo, branch, gh=gh, runner=runner, timeout=timeout, api=api)
        self._lock = threading.Lock()
        import time
        self._connect = connect or _https_connect
        self._clock = clock or time.monotonic
        self._idle = idle
        self._token = None
        self._token_failed = None
        self._conn = None
        self._used = 0.0
        self._etags = {}
        self.stats = {"requests": 0, "not_modified": 0, "gh_fallback": 0}

    def __repr__(self):
        return "HttpTransport(%r, %r)" % (self.repo, self.branch)

    def _gh_token(self):
        if self.host is not None:                       # Enterprise: stay on gh, never send a token elsewhere
            return None
        if self._token:
            return self._token
        now = self._clock()
        if self._token_failed is not None and now - self._token_failed < 300:
            return None
        env = {k: v for k, v in os.environ.items() if k not in ("GH_TOKEN", "GITHUB_TOKEN")}
        try:
            p = self.runner([self.gh, "auth", "token", "--hostname", "github.com"], capture_output=True, text=True,
                            timeout=self.timeout, env=env)
        except (OSError, subprocess.SubprocessError):
            p = None
        tok = (p.stdout or "").strip() if p is not None and p.returncode == 0 else ""
        if not _TOKEN_RE.match(tok):                    # malformed (or none): never put it in a header
            self._token_failed = now
            return None
        self._token = tok
        return tok

    def _drop(self):
        conn, self._conn = self._conn, None
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    @staticmethod
    def _header(resp, name):
        get = getattr(resp, "getheader", None)
        try:
            v = get(name) if get else None
        except Exception:
            v = None
        return str(v) if v is not None else ""

    def _api(self, method, path, body=None, ok404=False):
        with self._lock:
            token = self._gh_token()
            if token:
                return self._exchange(token, method, path, body, ok404)
            self.stats["gh_fallback"] += 1
        return GhTransport._api(self, method, path, body, ok404)

    def _exchange(self, token, method, path, body, ok404):
        """One request and its answer on the kept connection. Called with the lock held."""
        import http.client
        url = "/repos/%s/%s" % (self.repo, path)
        headers = {"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
                   "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "gt-phone-relay"}
        data = json.dumps(body).encode("utf-8") if body is not None else None
        if data is not None:
            headers["Content-Type"] = "application/json"
        cached = self._etags.get(url) if method == "GET" else None
        if cached:
            headers["If-None-Match"] = cached[0]
        if self._conn is not None and self._clock() - self._used > self._idle:
            self._drop()                                # an idle connection may be half-closed: start fresh
        status, raw, resp = None, b"", None
        for attempt in (0, 1):
            fresh = self._conn is None
            if fresh:
                try:
                    self._conn = self._connect("api.github.com", self.timeout)
                except (OSError, ValueError, http.client.HTTPException) as exc:
                    self._conn = None
                    raise TransportError("could not connect to GitHub (%s)" % type(exc).__name__)
            try:
                self.stats["requests"] += 1
                self._conn.request(method, url, body=data, headers=headers)
                resp = self._conn.getresponse()
                status = int(resp.status)
                raw = resp.read() or b""
                break
            except (OSError, http.client.HTTPException) as exc:
                self._drop()
                if method == "GET" and not fresh and attempt == 0:
                    continue                            # a stale kept-open connection: a read is tried once more
                raise TransportError("the connection to GitHub failed (%s)" % type(exc).__name__)
        self._used = self._clock()
        if getattr(resp, "will_close", False):
            self._drop()
        if len(raw) > _HTTP_CAP:
            raise TransportError("GitHub answered more than the relay reads")
        if status == 304 and cached:
            self.stats["not_modified"] += 1
            return json.loads(cached[1])
        if 200 <= status < 300:
            try:
                out = json.loads(raw.decode("utf-8")) if raw.strip() else {}
            except ValueError:
                raise TransportError("GitHub answered something that is not JSON")
            etag = self._header(resp, "ETag")
            if method == "GET":
                if etag and _ETAG_RE.match(etag):
                    self._etags.pop(url, None)
                    self._etags[url] = (etag, raw.decode("utf-8"))
                    while len(self._etags) > _ETAG_KEEP:
                        self._etags.pop(next(iter(self._etags)))
                else:
                    self._etags.pop(url, None)
            return out
        if status == 404 and ok404:
            self._etags.pop(url, None)
            return None
        if status == 401:
            self._token = None                          # asked of gh again on the next call
            self._drop()
            raise TransportError("GitHub refused the token (HTTP 401, %s)" % method)
        if status == 429 or (status == 403 and (self._header(resp, "X-RateLimit-Remaining") == "0"
                                                or self._header(resp, "Retry-After")
                                                or _RATE_SAID.search(raw[:4096].decode("utf-8", "replace")))):
            raise TransportError("GitHub's rate limit (HTTP %d, %s)" % (status, method), rate=True)
        raise TransportError("GitHub answered HTTP %d (%s)" % (status, method))


_SERVERS = []
SERVER_KEYS = ("repo", "branch", "api", "keep_open", "home_server")    # the config's server part


def _servers_lib():
    """gt_phone_servers.py beside this file, loaded once."""
    if not _SERVERS:
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gt_phone_servers.py")
        mod = sys.modules.get("gt_phone_servers")
        try:
            same = mod is not None and os.path.realpath(getattr(mod, "__file__", "") or "") == os.path.realpath(p)
        except (OSError, TypeError, ValueError):
            same = False
        if not same:
            spec = importlib.util.spec_from_file_location("_gt_relay_servers", p)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
        _SERVERS.append(mod)
    return _SERVERS[0]


def _away_transport(cfg):
    # The kept-open transport is opt-in (`"keep_open": true`) until its token handling has had its security review.
    if cfg.get("keep_open") is True:
        return HttpTransport(cfg["repo"], cfg["branch"], api=cfg.get("api"))
    return GhTransport(cfg["repo"], cfg["branch"], api=cfg.get("api"))


def transport_for(cfg):
    """Away only (GitHub): as before. Home only: one GiteaTransport. Both: a HomeAwayTransport of the two."""
    if "home_server" not in cfg:
        return _away_transport(cfg)
    hs = cfg.get("home_server") if isinstance(cfg.get("home_server"), dict) else {}
    lib = _servers_lib()
    home_t = lib.GiteaTransport(hs.get("api"), hs.get("repo"), hs.get("branch"), hs.get("token_file"),
                                error=TransportError)
    if "repo" not in cfg:
        return home_t
    return lib.HomeAwayTransport(home_t, _away_transport(cfg), error=TransportError)


# ---------------------------------------------------------------- the feed (what the phone sees)

def _plain(value, cap=LINE_CAP):
    """The console's plain(): a line with a dollar amount or a token count is not shown at all."""
    t = str(value if value is not None else "")[:cap]
    return "" if FIGURES.search(t) else t


def _cut_title(s):
    """A title as titles are cut: control characters to spaces, whitespace collapsed, 80 characters."""
    if not isinstance(s, str):
        return ""
    return " ".join(re.sub(r"[\x00-\x1f\x7f]", " ", s).split())[:80]


def clean_labels(x):
    """Return non-empty, sanitized labels keyed by valid session ids."""
    if not isinstance(x, dict):
        return {}
    out = {}
    for sid, label in x.items():
        if not SID_RE.match(str(sid)) or not isinstance(label, str):
            continue
        label = "".join(c for c in label if ord(c) >= 32 and ord(c) != 127).strip()[:40]
        if label:
            out[sid] = label
    return out


def _row_pct(v):
    """A session row's context_pct: an int from 0 to 100 (never a bool), else None."""
    return v if isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 100 else None


def _cut(value, cap):
    t = str(value if value is not None else "")
    return t if len(t) <= cap else t[:cap] + " [cut]"


def _phone_questions(qs):
    """A question card's questions as the phone may see them: text only, bounded (the Mac already scrubbed them)."""
    out = []
    for q in (qs if isinstance(qs, list) else [])[:6]:
        if not isinstance(q, dict):
            continue
        opts = [{"label": str(o.get("label") or "")[:100], "description": str(o.get("description") or "")[:200]}
                for o in (q.get("options") or [])[:8] if isinstance(o, dict) and o.get("label")]
        out.append({"question": str(q.get("question") or "")[:600], "header": str(q.get("header") or "")[:60],
                    "multiSelect": bool(q.get("multiSelect")), "options": opts})
    return out


def _input(inp):
    """A tool input as the phone may see it in the history: the one-line keys the console summarises, strings only,
    capped with the " [cut]" mark (an approval card uses approval_input, which shows all of it or says it cannot)."""
    if not isinstance(inp, dict):
        return {}
    return {k: _cut(inp[k], 500) for k in SUMMARY_KEYS if isinstance(inp.get(k), str)}


# letters and marks that draw as nothing (the Mac's _BLANK, what the categories below do not catch)
_BLANK_GLYPHS = ((0x034F, 0x034F), (0x115F, 0x1160), (0x17B4, 0x17B5), (0x180B, 0x180F), (0x2800, 0x2800), (0x3164, 0x3164),
                 (0xFE00, 0xFE0F), (0xFFA0, 0xFFA0), (0x1BCA0, 0x1BCA3), (0x1D173, 0x1D17A), (0xE0000, 0xE0FFF))


def _drawn(text):
    """True when every character of `text` is one a phone draws as itself: no control (but newline and tab), no
    format, bidi, surrogate, private-use or line/paragraph separator character, nothing the Mac marked as hidden or
    cut. A text that is not drawn as itself cannot be approved from what the phone shows."""
    import unicodedata
    if "[hidden: " in text or text.endswith(" [cut]"):
        return False
    return not any(c not in "\n\t " and (unicodedata.category(c) in ("Cc", "Cf", "Cs", "Co", "Cn", "Zs", "Zl", "Zp")
                                        or any(a <= ord(c) <= b for a, b in _BLANK_GLYPHS)) for c in text)


def approval_input(tool, inp, summary=""):
    """-> (the fields an approval card shows, whole). whole is True only when those fields ARE the tool input
    (Write/Edit/NotebookEdit content aside, LOW-6) and fit the card: PHONE_WHOLE_CHARS characters and
    PHONE_WHOLE_LINES line breaks in all, PHONE_WHOLE_KEYS fields, scalars and text only, every character drawn.
    Not whole: the phone gets the history's capped copy, marked, and may not allow the request (TOO_LONG_WHY)."""
    if not isinstance(inp, dict):
        return {}, False
    skip = CONTENT_KEYS.get(str(tool or ""), ())
    if set(inp) == {"_truncated"}:          # the Mac cut a JSON over 4096 bytes: only a content tool's path is known
        head = "%s: " % tool
        path = str(summary or "")[len(head):] if skip and str(summary or "").startswith(head) else ""
        if path and len(path) <= PHONE_WHOLE_CHARS and "\n" not in path and _drawn(path):
            return {"file_path": path}, True
        return {}, False
    shown, chars, lines = {}, 0, 0
    for k, v in inp.items():
        if k in skip:
            continue
        if not isinstance(k, str) or len(k) > 64 or not _drawn(k) or len(shown) >= PHONE_WHOLE_KEYS:
            return _input(inp), False
        if v is None or isinstance(v, (bool, int, float)):
            shown[k] = v
            continue
        if not isinstance(v, str) or not _drawn(v):
            return _input(inp), False
        chars, lines = chars + len(v), lines + v.count("\n")
        if chars > PHONE_WHOLE_CHARS or lines > PHONE_WHOLE_LINES:
            return _input(inp), False
        shown[k] = v
    return shown, True


def _whole_phone_plan(plan):
    return (isinstance(plan, str) and bool(plan) and _drawn(plan) and
            len(plan) <= PHONE_WHOLE_CHARS and plan.count("\n") <= PHONE_WHOLE_LINES)


OUTPUT_CAP = 16000                                          # 10g: a tool_result's output, characters sent to the phone
DIFF_CAP = 8000                                             # 10g: each of an Edit call's old_string and new_string


def _capped(v, cap):
    """10g: (text cut to `cap` by _cut, whether it was cut). Text only; a list of text blocks is joined; anything
    else is sent as nothing."""
    if isinstance(v, list):
        v = "\n".join(b["text"] for b in v if isinstance(b, dict) and isinstance(b.get("text"), str))
    s = v if isinstance(v, str) else ""
    return _cut(s, cap), len(s) > cap


def compact_event(e, answer_cap=ANSWER_CAP):
    """One console event -> the phone's copy: the console's shape {seq, kind, cat, min_level, ts, data} with each
    kind's whitelisted fields only (never a cost event, a token count or a figure; a tool's output and an Edit's
    old and new strings only capped: OUTPUT_CAP, DIFF_CAP, marked when cut). None to leave it out."""
    if not isinstance(e, dict) or not isinstance(e.get("seq"), int) or not isinstance(e.get("data"), dict):
        return None
    k, d = e.get("kind"), e["data"]
    if k == "user":
        out = {"text": _cut(d.get("text") or "", TEXT_CAP)}
        if d.get("source") == "phone":
            out["source"] = "phone"
    elif k in ("assistant_text", "thinking"):
        out = {"partial": bool(d.get("partial")), "message_id": str(d.get("message_id") or "")[:128]}
        if k == "assistant_text":
            out["text"] = _cut(d.get("text") or "", answer_cap)
    elif k == "tool_use":
        out = {"tool_use_id": str(d.get("tool_use_id") or "")[:128], "name": str(d.get("name") or "")[:128],
               "input_summary": _plain(d.get("input_summary")), "input": _input(d.get("input"))}
        inp = d.get("input")
        if out["name"] == "Edit" and isinstance(inp, dict):   # 10g: the diff, each side capped and marked when cut
            for src, dst in (("old_string", "old"), ("new_string", "new")):
                if isinstance(inp.get(src), str):
                    text, was_cut = _capped(inp[src], DIFF_CAP)
                    out[dst] = text
                    if was_cut:
                        out[dst + "_cut"] = True
    elif k == "tool_result":
        out = {"tool_use_id": str(d.get("tool_use_id") or "")[:128], "is_error": bool(d.get("is_error")),
               "summary": _plain(d.get("summary"))}
        raw = d.get("output") if d.get("output") is not None else d.get("content")
        if raw is not None:                                 # 10g: the output, capped and marked when cut
            text, was_cut = _capped(raw, OUTPUT_CAP)
            if text:
                out["output"] = text
            if was_cut or d.get("output_cut") is True:
                out["output_cut"] = True
    elif k == "approval_request":
        out = {"request_id": str(d.get("request_id") or "")[:128], "kind": str(d.get("kind") or "tool")[:20],
               "tool": str(d.get("tool") or "")[:128], "summary": _plain(d.get("summary")),
               "input": _input(d.get("input"))}
        if isinstance(d.get("expires_at"), (int, float)) and not isinstance(d.get("expires_at"), bool):
            out["expires_at"] = int(d["expires_at"])
        if d.get("agent_id"):
            out["agent_id"] = str(d["agent_id"])[:64]
    elif k == "approval_decision":
        out = {"request_id": str(d.get("request_id") or "")[:128],
               "decision": "allow" if d.get("decision") == "allow" else "deny",
               "by": _plain(d.get("by"), 64), "reason": _plain(d.get("reason"))}
        if d.get("auto"):
            out.update(auto=True, tool=str(d.get("tool") or "")[:128], summary=_plain(d.get("summary")))
    elif k == "mode_change":
        out = {x: d[x] for x in ("from", "to", "status") if isinstance(d.get(x), str)}
        out.update({x: int(d[x]) for x in ("minutes", "expires_at") if isinstance(d.get(x), int)
                    and not isinstance(d.get(x), bool)})
        if d.get("reason"):
            out["reason"] = _plain(d["reason"])
    elif k in ("error", "end"):
        t = str(d.get("text") or d.get("reason") or "")
        t = "limit reached" if LIMIT_RE.search(t) else _plain(t, 1000)
        out = {"text": t} if k == "error" else {"reason": t}
    elif k == "system":
        out = {"subtype": str(d.get("subtype") or "")[:64], "brief": _plain(d.get("brief"))}
    elif k in ("window_open", "window_close", "window_reminder"):
        out = {"mode": str(d.get("mode") or "")[:20], "reason": _plain(d.get("reason"))}
    else:
        return None                                         # cost, and anything this relay does not know
    ev = {"seq": e["seq"], "kind": k, "cat": str(e.get("cat") or "")[:20], "min_level": str(e.get("min_level") or "")[:20],
          "data": out}
    if isinstance(e.get("ts"), str):
        ev["ts"] = e["ts"][:40]
    return ev


class EventStore:
    """GTCON.merge in Python: the pieces of one streamed message (kind, message_id) are joined in seq order and the
    final replaces them. The newest `keep` events are held, and more when line_window needs them (EVENTS_HELD_MAX at
    most). `last`: the highest seq read (the next read's since). `cut`: older events were let go."""

    def __init__(self, keep=EVENTS_KEPT, skip=()):
        self.keep, self.list, self.at, self.last = keep, [], {}, 0
        self.skip, self.latest_skipped, self.cut = tuple(skip), None, False

    @staticmethod
    def _key(e):
        d = e.get("data") or {}
        return (e.get("kind"), d.get("message_id")) if e.get("kind") in ("assistant_text", "thinking") and \
            d.get("message_id") else None

    def merge(self, events):
        for e in sorted((x for x in events or [] if isinstance(x, dict) and isinstance(x.get("seq"), int)),
                        key=lambda x: x["seq"]):
            self.last = max(self.last, e["seq"])
            if e.get("kind") in self.skip:                   # not held: it would push the messages out of the window
                self.latest_skipped = e
                continue
            k, d = self._key(e), e.get("data") or {}
            if k is None or k not in self.at:
                if k is not None:
                    self.at[k] = len(self.list)
                self.list.append(e)
                continue
            i = self.at[k]
            cur = self.list[i]
            if not d.get("partial"):
                self.list[i] = e
            elif (cur.get("data") or {}).get("partial"):
                joined = dict(cur, data=dict(cur["data"], text=str(cur["data"].get("text") or "") +
                                             str(d.get("text") or "")))
                self.list[i] = joined
        n = self._hold() if len(self.list) > self.keep else len(self.list)
        if len(self.list) > n:
            self.list = self.list[-n:]
            self.cut = True
            self.at = {}
            for i, e in enumerate(self.list):
                k = self._key(e)
                if k is not None:
                    self.at[k] = i
        return self.list

    def _hold(self):
        """How many of the newest events to hold. Twice the lines sent: a line can stop counting later (a card that is
        allowed, a streamed answer whose final is shorter), and older ones then take its place."""
        rows = [(i, x) for i, x in enumerate(map(compact_event, self.list)) if x]
        held = [x for _i, x in rows]
        lines = _last_lines(held, 2 * LINES_TO_PHONE)
        n = len(self.list)
        if _left_out(held, lines):                          # by place, not seq: a final stands where its pieces began
            n = max(self.keep, n - rows[-len(lines)][0])
        return min(n, EVENTS_HELD_MAX)


_TOOL_KINDS = ("tool_use", "tool_result")
_LINE_KINDS = ("approval_request", "end", "mode_change", "window_open", "window_close", "window_reminder")
_FENCE = re.compile(r"\s{0,3}(```|~~~)\s*[A-Za-z0-9_+.#-]{0,30}\s*\Z")     # as the page's `blocks` reads one


def _split_lines(text):
    return re.split(r"\r\n?|\n", str(text or ""))


def _event_lines(e, allowed):
    """The lines one compact event shows on the page at its default level (a tool run is counted in _last_lines)."""
    k, d = e.get("kind"), e.get("data") or {}
    if k == "error":
        return 1
    if e.get("cat") == "system":
        return 0
    if k in ("user", "assistant_text"):
        return max(1, sum(1 for x in _split_lines(d.get("text")) if x.strip()))
    if k == "approval_decision":
        return 0 if d.get("decision") == "allow" else 1
    if k == "approval_request" and d.get("request_id") in allowed:
        return 0
    return 1 if k in _LINE_KINDS else 0


def _line_tail(e, n):
    """A copy of a prompt or an answer with its last n lines that hold text. Cut inside a fenced block, the fence line
    stands in place of the first line kept, so the rest still shows as code."""
    lines = _split_lines(e["data"].get("text"))
    at = [i for i, x in enumerate(lines) if x.strip()][-n]
    fence = None                                            # the line that opened the block the cut falls in
    for x in lines[:at]:
        if fence is None:
            fence = x if _FENCE.match(x) else None
        elif x.strip() == _FENCE.match(fence).group(1):
            fence = None
    tail = lines[at:]
    if fence is not None and n >= 2:
        # the first line kept closes that block: nothing of the code is left, so neither fence is sent
        tail = tail[1:] if tail[0].strip() == _FENCE.match(fence).group(1) else [fence] + tail[1:]
    return dict(e, data=dict(e["data"], text="\n".join(tail)))


def _last_lines(events, left):
    allowed = {(e.get("data") or {}).get("request_id") for e in events
               if e.get("kind") == "approval_decision" and (e.get("data") or {}).get("decision") == "allow"}
    out, in_run = [], False
    for e in reversed(events):
        tool = e.get("kind") in _TOOL_KINDS and e.get("cat") != "system"
        n = (0 if in_run else 1) if tool else _event_lines(e, allowed)
        if n > left:
            if left and e.get("kind") in ("user", "assistant_text"):
                out.append(_line_tail(e, left))
            break
        out.append(e)
        left -= n
        in_run = tool or (in_run and not n)                 # what shows nothing does not end a run
    out.reverse()
    return out


def _left_out(events, lines):
    """Whether `lines` (_last_lines of `events`) lacks older ones."""
    return len(lines) < len(events) or bool(lines and lines[0] is not events[0])


def line_window(events):
    """The last LINES_TO_PHONE lines of a session, as the page shows them: compact events in, oldest first, the newest
    of them out. The oldest prompt or answer is cut to the lines that fit; a run of tool calls is one line."""
    return _last_lines(events, LINES_TO_PHONE)


THUMBS_FEED_MAX = 96 * 1024     # base64 of all the pictures in one feed: the newest messages keep theirs


def add_thumbs(events, source, thumb):
    """Put each sent message's small pictures into its compact event, newest first, within THUMBS_FEED_MAX. `source`:
    the console's events (they name the Mac's files; a path is never sent). `thumb`: path -> {"m", "d"} or None."""
    named = {e.get("seq"): e["data"]["images"] for e in source
             if e.get("kind") == "user" and isinstance((e.get("data") or {}).get("images"), list)}
    left = THUMBS_FEED_MAX
    for ev in reversed(events):
        if ev["kind"] != "user" or ev["seq"] not in named:
            continue
        out = []
        for path in named[ev["seq"]][:5]:
            t = thumb(path)
            if t and len(t["d"]) <= left:
                left -= len(t["d"])
                out.append({"m": t["m"], "d": t["d"]})
        if out:
            ev["data"] = dict(ev["data"], thumbs=out)
    return events


def feed_window(store, thumb=None):
    """The live feed's events, compact and ready to send: line_window of what the store holds, plus the newest skipped
    event while it is still the latest thing that happened (the phone's 'working' line, not a line of the session)."""
    out = line_window([x for x in (compact_event(e) for e in store.list) if x])
    sk = store.latest_skipped
    if sk and (not store.list or sk["seq"] > store.list[-1]["seq"]):
        out += [x for x in (compact_event(sk),) if x]
    return add_thumbs(out, store.list, thumb) if thumb else out


def fit(events, cap_bytes):
    """The newest events whose JSON fits in cap_bytes (the oldest dropped first). -> (events, dropped_any)."""
    out, size = [], 2
    for e in reversed(events):
        n = len(json.dumps(e, sort_keys=True).encode("utf-8")) + 1
        if size + n > cap_bytes:
            return list(reversed(out)), True
        out.append(e)
        size += n
    return list(reversed(out)), False


GT_CMDS_MAX, GT_CMD_DESC = 150, 90
_PLUGIN_RE = re.compile(r"gt(?:-[a-z0-9]+)?\Z")
_SKILL_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,40}\Z")


def gt_commands(home):
    """The gt slash commands for the phone's autocomplete: [{"c": "/gt:gt-open", "d": "Load a project ..."}], read
    from the skills of the installed gt* plugins (so it follows what is installed). Names come only from a strict
    pattern; a description is one short line of text from a file this machine installed, shown as text, never markup."""
    try:                                    # Claude Code's own registry: an ordinary file, not one of the relay's mode-600 ones
        with open(os.path.join(home, ".claude", "plugins", "installed_plugins.json"), encoding="utf-8") as fh:
            reg = json.load(fh)
    except (OSError, ValueError):
        reg = {}
    plugins = reg.get("plugins") if isinstance(reg, dict) else None
    out = []
    for key, entries in sorted((plugins if isinstance(plugins, dict) else {}).items()):
        plugin = str(key).split("@")[0]
        if not _PLUGIN_RE.match(plugin) or not isinstance(entries, list) or not entries:
            continue
        path = (entries[-1] or {}).get("installPath") if isinstance(entries[-1], dict) else None
        if not isinstance(path, str):
            continue
        try:
            names = sorted(os.listdir(os.path.join(path, "skills")))
        except OSError:
            continue
        for name in names:
            if not _SKILL_RE.match(name):
                continue
            desc = ""
            try:
                with open(os.path.join(path, "skills", name, "SKILL.md"), encoding="utf-8") as fh:
                    head = fh.read(2000)
                m = re.search(r'^description:\s*"?(.*?)"?\s*$', head, re.M)
                if m:
                    desc = re.split(r"\s*Use when", m.group(1))[0]
            except (OSError, UnicodeError):
                pass
            desc = "".join(c for c in desc if c >= " " and c != "\x7f")[:GT_CMD_DESC]
            out.append({"c": "/%s:%s" % (plugin, name), "d": desc})
            if len(out) >= GT_CMDS_MAX:
                return out
    return out


_INVISIBLE_CATS = {"Cc", "Cf", "Zs", "Zl", "Zp", "Mn", "Me"}
_INVISIBLE_EXTRA = {"\u115f", "\u1160", "\u3164", "\uffa0", "\u2800"}  # Hangul fillers and the blank braille cell


def strip_invisible_lead(text):
    """`text` without its leading run of whitespace and invisible characters (Unicode Cc, Cf, Zs, Zl, Zp, Mn, Me, the
    Hangul fillers and U+2800), which Python's strip() keeps (U+FEFF, U+200B, U+2060, U+180E ...) and a reader of the line
    may drop. The same rule as gt_ui_session.strip_invisible_lead (the bridge does not import the core's module)."""
    i = 0
    while i < len(text) and (text[i].isspace() or text[i] in _INVISIBLE_EXTRA
                             or unicodedata.category(text[i]) in _INVISIBLE_CATS):
        i += 1
    return text[i:]


def gt_canonical(text, cmds):
    """The short form /gt-open args -> /gt:gt-open args, when exactly one installed gt command has that name;
    anything else comes back unchanged (and is then judged by GT_COMMAND like any other prompt)."""
    s = text.lstrip()
    m = re.match(r"/([a-z0-9][a-z0-9-]{0,40})(?=\s|\Z)", s)
    if not m:
        return text
    hits = [c["c"] for c in cmds if c["c"].split(":", 1)[1] == m.group(1)]
    return hits[0] + s[m.end():] if len(hits) == 1 else text


def _clean_suggestion(label, prompt):
    if not isinstance(label, str) or not isinstance(prompt, str):
        return None
    label, prompt = label.strip()[:22], prompt.strip()[:500]
    if not label or not prompt or strip_invisible_lead(prompt).startswith("/") or FIGURES.search(label + " " + prompt):
        return None                                         # a slash command runs at the Mac only
    if any((ord(c) < 32 and c not in "\n\t") or c == "\x7f" for c in label + prompt):
        return None
    return {"label": label, "prompt": prompt}


def suggestions(events, state, pane=()):
    """Suggested next prompts once a turn ended on an answer: Yes / No when it closes on a question, then
    Continue, Explain, Summarize, then the console's own pane buttons (those that are not slash commands). Each
    still goes through every phone-prompt guard when it is sent. -> [{"label", "prompt"}]"""
    if state != "idle":
        return []
    last = None
    for e in reversed(events or []):
        if e.get("kind") in ("user", "assistant_text", "tool_use", "approval_request", "error"):
            last = e
            break
    d = (last or {}).get("data") or {}
    if not last or last.get("kind") != "assistant_text" or d.get("partial") or not str(d.get("text") or "").strip():
        return []
    paras = [p for p in re.split(r"\n\s*\n", str(d["text"]).strip()) if p.strip() and not p.lstrip().startswith("```")]
    tail = re.sub(r"[\s*_`)\]\"'”]+$", "", paras[-1]) if paras else ""
    pairs = (SUGGEST_YES_NO if tail.endswith("?") else ()) + SUGGEST_BASE
    out, seen = [], set()
    for label, prompt in list(pairs) + [(b.get("label"), b.get("prompt")) for b in pane or [] if isinstance(b, dict)]:
        s = _clean_suggestion(label, prompt)
        if s and s["label"].lower() not in seen:
            seen.add(s["label"].lower())
            out.append(s)
        if len(out) >= SUGGEST_MAX:
            break
    return out


def push_kind(alert, pending=(), notices=None):
    """The feed's newest alert -> the fixed kind its push carries (sw.js holds the words of each and where a tap opens
    the page). A waiting card says whether it is an approval or a question; a Mac notification says, from its type
    only, when a job stopped, a job failed or an engine is not available. Never any of the alert's text."""
    kind = alert.get("kind") if isinstance(alert, dict) else None
    if kind == "needs-you":
        cards = [p for p in (pending or ()) if isinstance(p, dict)]
        if cards:
            return "question" if cards[0].get("kind") == "question" else "approval"
        return kind
    if kind == "notice":
        t = alert.get("type")
        if not isinstance(t, str) and callable(notices):
            try:
                got = notices()
                t = got[-1].get("type") if got and isinstance(got[-1], dict) else None
            except Exception:                               # noqa: BLE001 -- the plain notice kind stands
                t = None
        t = t.lower() if isinstance(t, str) else ""
        if "engine" in t or "model" in t:
            return "engine"
        if "fail" in t or "error" in t:
            return "job-failed"
        if "stop" in t or "halt" in t or "kill" in t or "cancel" in t:
            return "stopped"
        return kind
    return kind if isinstance(kind, str) else "notice"


PUSH_SETTING = {"needs-you": "approval", "approval": "approval", "question": "question", "failed": "failed",
                "finished": "finished", "reply": "reply", "stuck": "stuck", "cap": "cap", "idle": "idle",
                "notice": "notice", "engine": "notice", "stopped": "notice", "job-failed": "notice"}
PUSH_OFF_BY_DEFAULT = ("reply", "idle")
PUSH_TITLE_MAX = 40            # phonepushwho: the asking session's title in an approval or question push


def push_title(value):
    """phonepushwho: a session's title as an approval or question push may carry it: text only, control, format,
    bidi, separator, private-use and surrogate characters to spaces, whitespace collapsed, cut to PUSH_TITLE_MAX.
    None when nothing is left."""
    import unicodedata as _ud
    if not isinstance(value, str):
        return None
    t = "".join(" " if _ud.category(ch) in ("Cc", "Cf", "Zl", "Zp", "Co", "Cs") else ch for ch in value)
    t = " ".join(t.split())[:PUSH_TITLE_MAX].rstrip()
    return t or None


def push_info(alert, out, notices=()):
    """What a push says beyond its kind: the session's id and name, and why. Missing parts are left out.
    phonepushwho (owner 2026-12-29): for a waiting card (the 'approval' and 'question' pushes) the name is the asking
    session's own title or rename label only, cleaned and cut by push_title: never its folder, a first prompt or any
    text of the request. No title: no name, and the phone shows the fixed words."""
    info = {}
    sid = alert.get("session")
    cards = [p for p in (out.get("pending") or ()) if isinstance(p, dict)]
    asking = alert.get("kind") == "needs-you" and bool(cards)
    if alert.get("kind") == "needs-you" and cards:
        sid = sid or cards[0].get("session_id") or cards[0].get("session")
        if cards[0].get("name"):
            info["w"] = "wants to use %s" % cards[0]["name"]
    for row in list(out.get("sessions") or []) + list(out.get("terminal") or []):
        if sid and isinstance(row, dict) and row.get("session_id") == sid:
            info["s"] = sid
            if asking:
                name = push_title(row.get("title")) or push_title(row.get("label"))
            else:
                name = row.get("title") or row.get("label") or row.get("folder")
            if name:
                info["n"] = str(name)
    if alert.get("kind") == "stuck":
        info["w"] = "no tool activity for 10 minutes or more"
    elif alert.get("kind") == "cap":
        info["w"] = str(alert.get("text") or "")
    elif alert.get("kind") == "notice":
        for item in reversed(list(notices)):                # the newest waiting record of this alert's type
            if str(alert.get("text") or "").startswith(item.get("label") or "\0"):
                info["w"] = str(item.get("message") or "")
                break
    return info


def mac_name():
    """This Mac's name for the phone's header (the Computer Name), plain characters only."""
    name = ""
    if sys.platform == "darwin":
        try:
            p = subprocess.run(["/usr/sbin/scutil", "--get", "ComputerName"], capture_output=True, text=True,
                               timeout=5, stdin=subprocess.DEVNULL)
            name = (p.stdout or "").strip()
        except (OSError, subprocess.SubprocessError):
            name = ""
    if not name:
        import platform
        name = platform.node().split(".")[0]
    name = re.sub(r"[^A-Za-z0-9 ._'-]", "", name)[:40].strip()
    return name or "this Mac"


def vault_config(home):
    """vault-config.json as a dict ({} when unreadable)."""
    try:
        with open(os.path.join(os.path.abspath(home), ".claude", "vault-config.json"), encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def phone_setting_problem(key, value):
    """-> None when the phone may set `key` to `value`, else (code, why). Only PHONE_SETTABLE's keys and values."""
    allowed = dict(PHONE_SETTABLE)
    if not isinstance(key, str) or key not in allowed:
        return "mac-only", "that setting is changed at the Mac only"
    if not isinstance(value, str) or value not in allowed[key]:
        return "value", "%s takes only %s" % (key, ", ".join(allowed[key]))
    return None


def write_phone_setting(home, key, value):
    """Write ONE whitelisted key into vault-config.json and nothing else: the file is read, that key set, the rest
    kept as it was, and written back atomically with its own mode (as gt_settings.py set writes it: indent 2).
    Never a general settings writer: a key or value outside PHONE_SETTABLE is refused before the file is opened.
    -> the value before (None when unset)."""
    bad = phone_setting_problem(key, value)
    if bad:
        raise Refused(bad[1], code=bad[0])
    path = os.path.join(os.path.abspath(home), ".claude", "vault-config.json")
    try:
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode):
            raise Refused("vault-config.json is not a regular file: change it at the Mac", code="config")
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        raise Refused("vault-config.json could not be read: change it at the Mac", code="config")
    if not isinstance(d, dict):
        raise Refused("vault-config.json is damaged: change it at the Mac", code="config")
    was = d.get(key)
    d[key] = value
    tmp = "%s.%s.tmp" % (path, secrets.token_hex(4))
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0),
                     stat.S_IMODE(st.st_mode))
        try:
            os.write(fd, (json.dumps(d, indent=2) + "\n").encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise Refused("vault-config.json could not be written (locked?): change it at the Mac", code="config")
    return was if isinstance(was, str) else None


# ---------------------------------------------------------------- the console, through its public calls

class Console:
    """What the relay asks of gt_ui_session.SessionManager. Reading a pending request's raw input (for the protected
    check) uses the manager's internals until it has a public request_facts(); anything missing fails closed."""

    def __init__(self, mgr, home=None):
        self.mgr = mgr
        self.home = home

    def protected_from_phone(self):
        """Whether a paired phone may allow requests for protected places (owner ruling 2026-12-24).
        vault-config.json has phone_protected: true only when it is exactly "on" (the owner's own choice wins).
        It has none: phone_protected follows security_mode, true only when security_mode is absent or exactly
        "match-claude" (the Claude phone app already allows these), false under GT security.
        Anything unreadable = off: denied (fail closed)."""
        try:
            with open(os.path.join(os.path.abspath(self.home or os.path.expanduser("~")), ".claude",
                                   "vault-config.json"), encoding="utf-8") as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            return False
        if not isinstance(d, dict):
            return False
        if "phone_protected" in d:
            return d["phone_protected"] == "on"
        return "security_mode" not in d or d["security_mode"] == "match-claude"

    def remote_allowed(self, sid):
        """ui_session_remote (owner, 2026-11-19): "per-session" means only a session switched on at the Mac is open to the
        phone; "all" or no such key is today's rule, every live session. A config that cannot be read closes the session
        (fail closed, like phone_protected). The phone neither lists nor reads (view) a closed session."""
        return self.remote_filter()(sid)

    def remote_filter(self):
        """-> sid -> open to the phone, with vault-config.json read once (for a list of sessions)."""
        try:
            with open(os.path.join(os.path.abspath(self.home or os.path.expanduser("~")), ".claude",
                                   "vault-config.json"), encoding="utf-8") as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            return lambda sid: False
        if not isinstance(d, dict) or d.get("ui_session_remote") != "per-session":
            return lambda sid: True
        f = getattr(self.mgr, "remote_ok", None)

        def one(sid):
            try:
                return bool(callable(f) and f(sid))
            except Exception:                                   # noqa: BLE001 -- per-session and unknown: closed
                return False
        return one

    def _is_terminal(self, sid):
        try:
            return self.mgr.mode_state(sid).get("mode") == "terminal"
        except Exception:
            return False

    def live_ids(self):
        """-> every live session id the phone may drive, newest first (several at once, like the Claude app)."""
        open_ = self.remote_filter()
        rows = [r for r in self.mgr.list_sessions() if r.get("state") not in ("ended", None)
                and (r.get("started") or self._is_terminal(r.get("session_id")))
                and open_(r.get("session_id"))]
        rows.sort(key=lambda r: r.get("started") or "", reverse=True)
        return [r["session_id"] for r in rows][:MAX_LIVE_TO_PHONE]

    def live(self):
        """-> the newest live session id the phone may drive, or None."""
        ids = self.live_ids()
        return ids[0] if ids else None

    def live_one(self, sid):
        """Whether this ONE session is live as live_ids counts it (not ended, and started or a terminal session),
        read from that session alone (owner 2026-12-26, phonelatency): never the whole session list. The console
        session is looked up as facts() does (the manager's sessions under its lock); a session not found there is
        live only as a terminal session (mode_state). Anything unreadable: not live (fail closed). Whether it is open
        to the phone is remote_allowed's, checked by the caller."""
        s = None
        try:
            with self.mgr.lock:
                s = self.mgr.sessions.get(sid)
        except Exception:                                       # noqa: BLE001 -- not there: only a terminal one
            s = None
        if s is not None:
            if getattr(s, "state", None) in ("ended", None):
                return False
            return bool(getattr(s, "started", None)) or self._is_terminal(sid)
        return self._is_terminal(sid)

    def set_label(self, sid, label):
        """The owner's name for a session, saved in the console's own label store (the manager's set_label)."""
        setter = getattr(self.mgr, "set_label", None)
        if not callable(setter):
            raise Refused("renaming a session is not available on this Mac", code="policy")
        return setter(sid, label)

    def in_ask(self, sid):
        try:
            m = self.mgr.mode_state(sid)
            w = self.mgr.window_state(sid)
        except Exception:                                       # noqa: BLE001 -- unknown = not Ask
            return False, "the session's mode could not be read"
        mode = m.get("mode")
        # owner 2026-12-05 and 12-13: the phone follows the session's mode, as the Claude app does. Its own mode
        # window (Accept edits, Auto) does not block input.
        # Any other open permission window still holds.
        mode_window = mode in ("acceptEdits", "auto") and w.get("mode") == "window"
        known = mode in ("ask", "acceptEdits", "auto", "plan")
        is_term = (mode == "terminal" and m.get("sendable") is True)
        if (not (known or is_term)) or m.get("pending") or (w.get("open") and not mode_window):
            return False, "the session cannot take phone input at the Mac right now (%s)" % (mode or "unknown")
        return True, ""

    def facts(self, sid, rid):
        """-> (kind, tool, protected reason or None). Fails closed: unreadable = protected."""
        f = getattr(self.mgr, "request_facts", None)
        if callable(f):
            r = f(sid, rid)
            return r.get("kind"), r.get("tool"), r.get("protected")
        try:
            with self.mgr.lock:
                s = self.mgr.sessions.get(sid)
            with s.lock:
                p = dict(s.pending[rid])
            raw = p.get("raw")
            card = p.get("card") or {}
            if card.get("blocked_path") or card.get("decision_reason") or card.get("requires_user_interaction"):
                return p.get("kind"), p.get("tool"), "the CLI flagged this request"
            why = self.mgr._protected(p.get("tool"), raw)
            return p.get("kind"), p.get("tool"), why
        except Exception:                                       # noqa: BLE001
            return None, None, "the request could not be checked"

    def exact_rows(self, sid, card):
        """-> [[name, text], ...], the Mac's exact rows for a tool or plan card (what its own dialog prints), or
        None: no such method, it raised, it answered anything else, or the Mac hid a line of this card."""
        try:
            if not isinstance(card, dict) or card.get("kind") not in ("tool", "plan"):
                return None
            f = getattr(getattr(self, "mgr", None), "exact_card", None)
            if not callable(f):
                return None
            if "[hidden: " in json.dumps(card.get("input")):
                return None
            plan = card.get("plan")
            if plan is not None and "[hidden: " in (plan if isinstance(plan, str) else str(plan)):
                return None
            rows = f(sid, card.get("request_id"))
        except Exception:                                       # noqa: BLE001
            return None
        if not isinstance(rows, list) or not rows:
            return None
        out = []
        for r in rows:
            if not isinstance(r, (list, tuple)) or len(r) != 2 or not isinstance(r[0], str) \
                    or not isinstance(r[1], str):
                return None
            out.append([r[0], r[1]])
        return out

    def _shown_whole(self, sid, card):
        """Exact rows that fit one feed; with NO exact rows, the earlier rule. Rows too big are never whole."""
        rows = self.exact_rows(sid, card)
        if rows is not None:
            try:
                return len(json.dumps(rows)) <= CARD_ROWS_MAX
            except Exception:                                   # noqa: BLE001
                return False
        if card.get("kind") == "plan":
            return _whole_phone_plan(card.get("plan"))
        return bool(approval_input(card.get("tool"), card.get("input"), card.get("summary"))[1])

    def phone_may_approve(self, sid, card):
        ok, why = self.in_ask(sid)
        if not ok:
            return False, why
        if card.get("kind") == "question":
            return True, ""                  # owner 2026-11-13: a question bubbles up to the phone (type "answer")
        if card.get("kind") == "plan":
            if not self._shown_whole(sid, card):
                return False, TOO_LONG_WHY
            kind, _, _ = self.facts(sid, card.get("request_id"))
            if kind != "plan":
                return False, "answered at the Mac"
            return True, ""
        if card.get("kind") != "tool":
            return False, "a %s is answered at the Mac" % (card.get("kind") or "request")
        kind, _, prot = self.facts(sid, card.get("request_id"))
        if kind != "tool":
            return False, "answered at the Mac"
        if prot and not self.protected_from_phone():
            return False, ("protected (%s): denied. To allow these from the phone, turn on phone_protected at the Mac "
                           "(terminal: gt_settings.py set phone_protected on)" % prot)
        if not self._shown_whole(sid, card):
            return False, TOO_LONG_WHY      # never overridden by phone_protected: the phone cannot show what it allows
        return True, ""

    def may_reveal(self, sid, card):
        """True only for a tool or plan card the Mac holds back as a suspected credential (open_first) that the phone
        may open with "Show it": the session takes phone input, the request's kind matches, and its only protected
        reason is the Mac's own for this hold (any other still needs phone_protected). Fails closed."""
        try:
            if not isinstance(card, dict) or card.get("kind") not in ("tool", "plan") or not card.get("open_first"):
                return False
            ok, _ = self.in_ask(sid)
            if not ok:
                return False
            rid = card.get("request_id")
            kind, _, prot = self.facts(sid, rid)
            if kind != card.get("kind"):
                return False
            if prot:
                f = getattr(self.mgr, "_protected_reason", None)
                own = f(sid, rid) if callable(f) else None
                if prot != own and not self.protected_from_phone():
                    return False
            return True
        except Exception:                                       # noqa: BLE001 -- unknown = not revealed
            return False

    def reveal_rows(self, sid, card):
        """-> [[name, text], ...], the Mac's rows of a held card with nothing hidden (mgr.reveal_card), or None."""
        try:
            f = getattr(getattr(self, "mgr", None), "reveal_card", None)
            if not callable(f) or not isinstance(card, dict):
                return None
            rows = f(sid, card.get("request_id"))
        except Exception:                                       # noqa: BLE001
            return None
        if not isinstance(rows, (list, tuple)) or not rows:
            return None
        out = []
        for r in rows:
            if not isinstance(r, (list, tuple)) or len(r) != 2 or not isinstance(r[0], str) \
                    or not isinstance(r[1], str):
                return None
            out.append([r[0], r[1]])
        return out


# ---------------------------------------------------------------- the relay

CLIENT_ATTRS = ("acks", "last_state_hash", "last_state_put", "state_sha", "urgent_sig", "deferred", "views",
                "view_shas", "last_prune", "quickask_state")      # what each client has of its own (swapped in while it is served)


class PhoneRelay:
    def __init__(self, home, mgr, transport=None, clock=time.time, machine=None, log=None, extras=None, mac=None,
                 audit=None, integrity=None, mc_remote=None, anchor=None, quick_ask=None, live=None, look=None):
        self.pushed, self.push_send = {}, None           # newest alert id pushed per phone; a test's sender
        self.home = os.path.abspath(home)
        self.mc_remote = mc_remote       # () -> (allowed, why); default gt core's gt_anchor.mc_remote_state
        self.anchor = anchor             # gt_anchor, or None: loaded from gt core's hooks folder when first needed
        self.cstate = {}                 # pair id -> its CLIENT_ATTRS while another client is served
        self.cur = None                  # {"pid", "client", "key", "pub"} of the client being served
        self.receipts = None
        self.old_ignored = 0             # request files at the pre-client path: ignored, counted, never a failure
        self.pair_seen = {}              # pairing file name -> (sha, when first seen with it); in memory only
        self.pair_sweep_after = 3600     # a pairing file unchanged for longer than this is deleted (seconds)
        self.audit_module = audit        # gt_exec_audit, or None: loaded when a command is journaled (tests pass one)
        self.integrity_module = integrity    # gt_integrity, or None: loaded when first needed (tests may pass one)
        self.console = Console(mgr, home=self.home)
        self.clock, self.machine, self.log = clock, machine, log
        self.transport = transport
        self.made = None                 # (the config's server part, the transport made for it)
        self.used = None                 # the transport the last pass used (its status() goes to runtime.json)
        self.extras = extras             # gt_ui's readings for the feed: () -> {"usage", "projects", "pane"}
        # the console's own gt_quick_ask, handed over by attach (review F4, 0.23.0: it was loaded from gt core's hooks
        # folder, which on an installed Mac holds neither it nor gt_ui_session, so every phone Quick Ask was refused)
        self.quick_ask = quick_ask
        self.mac = mac                   # this Mac's name (mac_name() at the first snapshot)
        self.lock = threading.Lock()
        self._stop = threading.Event()
        self.thread = None
        self.recent = []                 # request times (rate)
        self.prompts = []                # prompt times
        self.cut_tries = []              # accept_audit_cut request times (rate)
        self.cut_accepted = set()        # (count, head) pairs this process accepted: never accepted twice
        self.fails = []                  # times of files that opened with K but were not signed by the phone
        self.taken = []                  # (path, sha) of the request files this pass took: deleted after the answers
        self.alert_at = None             # when the last "needs you" alert went to a phone (poll_wait)
        self.lockout = None              # the lockout reason, once it tripped in this poll (raised after the batch)
        self.view_times = []             # view requests (rate)
        self.quickask_times = []         # quick asks (rate)
        self.quickask_busy = threading.Lock()      # one quick ask at a time
        self.quickask_state = None       # this phone's last quick ask and its answer
        self.writes = []                 # commit times (the hourly write budget)
        self.acks = []
        self.last_state_hash, self.last_state_put, self.state_sha = None, 0, None
        self.urgent_sig = None
        self.deferred = False            # a change waits for its gap (coalesced into the next write)
        self.backoff_until, self.backoff_n = 0, 0
        self.last_seen = None
        self.last_poll = None
        self.store, self.store_sid = None, None
        self.focus = {}                  # client pid -> the live session that phone looks at
        self.unsent = {}                 # pair id -> request ids whose rows did not fit its last feed (LATER_WHY)
        self.sfiles, self.sfiles_sig = None, None    # gt_phone_session_files.SessionFiles (first use); its file's stat
        self.sfiles_server = "away"      # the server of the client being served in this pass (for the feed's "files")
        try:                             # the one-line status per session and the coalesced alerts (gt_phone_alerts)
            import gt_phone_alerts
            self.alerts = gt_phone_alerts.Tracker()
        except Exception:                # noqa: BLE001 -- a missing or broken module leaves the feed without them
            self.alerts = None
        self.views = {}                  # sid -> {"at", "n", "last"}: the view files on the branch
        self.view_shas = {}
        self.last_prune = 0
        self.cache = {}                  # name -> (at, value): sessions, extras, stats, audit
        self._gtcmds_refresh()           # read once at start: the first prompt then has the list without a lookup
        self.io = None                   # (transport, K, pair id) during a poll
        self.live = live                 # gt_ui's gt_live_gate.Gate, or None: no content, leftovers still withdrawn
        self.live_lease = {}             # pair id -> when an accepted hello last said its page is open
        self.shown = {}                  # pair id -> its last accepted hello, dropped by a presence (J8: reply pushes held)
        self.live_tips = {}              # pair id -> what the branch's live.json may hold (never content itself)
        self.live_writes = []            # content write times (their own hourly allowance)
        self.live_build, self.live_started, self.live_failed = None, 0, None
        # (read, write) of gt_ui's look store, or None: the feed then says cap 0 and look_set is refused
        self.look = look if isinstance(look, tuple) and len(look) == 2 and all(map(callable, look)) else None
        self.look_times = []             # (time, pair id) of look_sets (rate)
        self.look_big = set()            # ids of look_sets whose plaintext was over LOOK_MAX
        self.quiet_acks = set()          # ack ids that do not make the next feed urgent
        rt = {}
        try:
            rt = _read_json(_path(self.home, "runtime.json"), {})
        except Refused:
            pass
        self.commits = rt.get("commits") if isinstance(rt.get("commits"), int) else 0
        self.last_compact = rt.get("last_compact") if isinstance(rt.get("last_compact"), int) else 0
        revs = rt.get("live_rev") if isinstance(rt.get("live_rev"), dict) else {}
        self.live_rev = {k: v for k, v in revs.items() if PAIR_ID_RE.match(str(k)) and type(v) is int}
        self.feeds_saved = self._feed_names(rt.get("feeds"))     # pair id -> the server its feed is on (two servers)
        self.left = self._feed_names(rt.get("feeds_left"))       # pair id -> the server it left: cleaned each pass
        self.feed_ts = {}                # pair id -> ts of the last request that counted for where its feed goes
        self.expired_on = {}             # pair id -> (expires_at, the servers that have its expired notice)
        self.feeds_given = None          # the transport the saved feeds were last handed to
        self.feeds_dirty = False         # a feed moved or a left entry went: runtime.json is written after the pass
        if self.transport is not None:
            self._feeds_back(self.transport)

    # -- gates
    def active(self):
        """-> (cfg, {pid: (client, key, pub)}) when the relay may run, else Refused. Also migrates a single phone
        of 0.23.0-early into one client."""
        home_check(self.home, self.machine)
        cfg = migrate(self.home, self.clock)
        if not setting_on(self.home):
            raise Refused("the phone_relay setting is off (the kill switch)", 2, "off")
        if cfg.get("enabled") is not True:
            raise Refused("the relay is off here%s" % (": " + cfg["lockout"] if cfg.get("lockout") else ""), 2, "off")
        ok, why = (self.mc_remote or (lambda: mc_remote_state(self.home)))()
        if ok is not True:
            raise Refused(why, 2, "off")
        cls = {}
        for pid, c in clients(cfg).items():
            key = load_client_key(self.home, pid)
            try:
                pub = unb64u(c["pub"], 200)
            except ValueError:
                continue
            if key is not None and len(pub) == 65:
                cls[pid] = (c, key, pub)
        if not cls:
            raise Refused("no phone is paired", 3, "unpaired")
        return cfg, cls

    def _receipts(self):
        if self.receipts is not None and self.receipts.replaced():
            self.receipts.close()
            self.receipts = None
            self._audit("receipts-reopened", reason="relay-receipts.db was replaced or removed: opened again")
        if self.receipts is None:
            self.receipts = Receipts(self.home, self.clock)
            n = self.receipts.interrupt_pending()
            if n:
                self._audit("interrupted", reason="%d request(s) were being handled when the Mac stopped: answered "
                                                  "interrupted, never re-run" % n)
        return self.receipts

    @contextlib.contextmanager
    def _serving(self, pid, client, key, pub):
        """Swap client `pid`'s own state in while it is served (its acks, feed and views)."""
        mine = self.cstate.get(pid) or {"acks": [], "last_state_hash": None, "last_state_put": 0, "state_sha": None,
                                        "urgent_sig": None, "deferred": False, "views": {}, "view_shas": {},
                                        "last_prune": 0, "quickask_state": None}
        for k in CLIENT_ATTRS:
            setattr(self, k, mine[k])
        self.cur = {"pid": pid, "client": client, "key": key, "pub": pub}
        try:
            yield
        finally:
            self.cstate[pid] = {k: getattr(self, k) for k in CLIENT_ATTRS}
            self.cur = None

    def _pub(self):
        if not self.cur:
            raise Refused("no client is being served", code="state")
        return self.cur["pub"]

    def _audit(self, event, **kw):
        audit(self.home, event, clock=self.clock, **kw)

    def _ack(self, rid, ok, message, cap=200):
        self.acks.append({"id": rid, "ok": bool(ok), "message": str(message)[:cap], "at": int(self.clock())})
        self.acks = self.acks[-ACKS_KEPT:]

    def _window(self, lst, seconds):
        now = self.clock()
        lst[:] = [t for t in lst if t > now - seconds]
        return lst

    def _fail(self, name, why, counts=False):
        """Audit an unreadable file. Only `counts` (it opened with K, so K may have leaked, but the phone did not sign
        it) moves toward the lockout; the lockout turns the relay off at once and is raised by poll_once after the
        requests already opened in this poll are handled (self.lockout)."""
        self._audit("unreadable", file=name, reason=why)
        if not counts:
            return
        self.fails.append(self.clock())
        if len(self._window(self.fails, 3600)) >= FAILS_PER_HOUR and not self.lockout:
            cfg = load_config(self.home)
            cfg["enabled"] = False
            cfg["lockout"] = "locked out after %d files in an hour that opened with the pairing key but were not " \
                             "signed by the phone" % FAILS_PER_HOUR
            save_config(self.home, cfg)
            self._audit("lockout", reason=cfg["lockout"])
            self.lockout = cfg["lockout"]

    def phone_open(self):
        """The phone page is open: a correctly signed request within PHONE_OPEN_SECONDS."""
        return bool(self.last_seen) and self.clock() - self.last_seen < PHONE_OPEN_SECONDS

    # -- the write budget (every commit counts: the branch must not fill with them)
    @staticmethod
    def _feed_names(doc):
        """Only 16 hex digits -> 'home' or 'away' survive (runtime.json is read back with this)."""
        if not isinstance(doc, dict):
            return {}
        return {k: v for k, v in doc.items()
                if isinstance(k, str) and re.fullmatch(r"[0-9a-f]{16}", k) and isinstance(v, str)
                and v in ("home", "away")}

    def _feeds_back(self, t):
        """Give the feeds read from runtime.json to a transport before its first use; its own entries win."""
        if getattr(self, "feeds_given", None) is t:
            return
        self.feeds_given = t
        saved = getattr(self, "feeds_saved", None)
        restore, feeds = getattr(t, "restore", None), getattr(t, "feeds", None)
        if not saved or not callable(restore) or not callable(feeds):
            return
        try:
            merged = dict(saved)
            merged.update(feeds())
            restore(merged)
        except Exception:                                  # noqa: BLE001 -- the feeds then start on away
            pass

    def _follow(self, t, pid, body, path, rc, now):
        """The feed follows the phone: a fresh, signed, new request moves this phone's feed to the server it came
        from. Called inside _serving, on the poll thread, just before the request is handled."""
        came, move = getattr(t, "came_from", None), getattr(t, "move", None)
        if not (callable(came) and callable(move)):
            return
        try:
            ts, exp = body["ts"], body["exp"]
            if ts > now + MAX_SKEW or exp < ts or exp - ts > MAX_LIFETIME or now > exp:
                return
            if rc.get(pid, body["id"]) is not None:
                return
            last = self.feed_ts.get(pid)
            if last is not None and ts < last:             # a late copy from the server the phone has left
                return
            self.feed_ts[pid] = ts
            name = came(path)
            if name not in ("home", "away"):
                return
            if not move(pid, name):
                return
        except Exception:                                  # noqa: BLE001 -- the feed stays where it is
            return
        self._moved(pid, name)

    def _moved(self, pid, name):
        """This phone's feed now goes to `name`: forget what was on the old server (live_rev stays)."""
        self.last_state_hash, self.state_sha, self.urgent_sig = None, None, None
        self.views, self.view_shas = {}, {}
        self.live_tips.pop(pid, None)
        try:                                               # the new server's page files are not known: looked at again
            if self._page_at().get(pid, 0) is None:
                self._page_at().pop(pid, None)
        except Exception:                                  # noqa: BLE001 -- never costs the move
            pass
        if self.left.get(pid) == name:                     # moved back first: nothing here is deleted
            self.left.pop(pid, None)
        else:
            self.left[pid] = "away" if name == "home" else "home"
        self.feeds_dirty = True
        self._audit("feed_moved", pair=pid, reason="the feed follows the phone: now on the %s server" % name)

    def _left_behind(self, t):
        """For each phone in left: live.json, the view files and the page files (PAGE_FILES) are deleted on the server
        it left (state.json stays).
        The entry goes once the listing shows none of them. A failure is tried again next pass."""
        on = getattr(t, "on", None)
        left = getattr(self, "left", None)
        if not left or not callable(on):
            return
        server_of = getattr(t, "server_of", None)
        for pid in sorted(left):
            name = left[pid]
            try:
                if callable(server_of) and server_of(pid) == name:
                    left.pop(pid, None)                    # its current server: nothing is deleted by this
                    self.feeds_dirty = True
                    continue
                part = on(name)
                d = out_dir(pid)
                found = 0
                for fname, sha, _size in list(part.list_dir(d)):
                    if fname != "live.json" and not VIEW_RE.match(fname) and fname not in PAGE_FILES:
                        continue
                    found += 1
                    try:
                        part.delete("%s/%s" % (d, fname), sha, "gt phone relay: left behind after the feed moved")
                        self._wrote()
                    except Exception:                      # noqa: BLE001 -- tried again next pass
                        pass
                if not found:
                    left.pop(pid, None)
                    self.feeds_dirty = True
            except Exception:                              # noqa: BLE001 -- tried again next pass
                continue

    # -- the phone's page files (PAGE_FILES): deleted at expiry, on the server left, an hour after the last `page`
    def _page_at(self):
        """pair id -> when its last `page` request came (or when this relay first looked, when none is known);
        None: its page files are gone and nothing is looked for until the next `page` request. In memory only."""
        d = getattr(self, "page_at", None)
        if not isinstance(d, dict):
            d = self.page_at = {}
        return d

    def _page_asked(self, pid, body, rc, now):
        """A fresh `page` request of this pairing (in its time window, its id not used before): its hour starts
        again. Called just before the request is handled. Never raises."""
        try:
            if body.get("type") != "page":
                return
            ts, exp = body["ts"], body["exp"]
            if ts > now + MAX_SKEW or exp < ts or exp - ts > MAX_LIFETIME or now > exp:
                return
            if rc.get(pid, body["id"]) is not None:
                return
            self._page_at()[pid] = now
        except Exception:                                  # noqa: BLE001 -- the request is handled all the same
            pass

    def _page_clean(self, part, pid):
        """Delete this phone's page files on one server; any other name is left alone. -> True when the listing was
        read and none of them is left. A failure is False: tried again at a later pass. Never raises."""
        d = out_dir(pid)
        try:
            entries = list(part.list_dir(d))
        except Exception as exc:                           # noqa: BLE001 -- tried again
            if getattr(exc, "rate", False):
                self._rate_hit(exc)
            return False
        done = True
        for name, sha, _size in entries:
            if name not in PAGE_FILES:
                continue
            try:
                part.delete("%s/%s" % (d, name), sha, "gt phone relay: page file removed")
                self._wrote()
            except Exception as exc:                       # noqa: BLE001 -- the other one still goes
                if getattr(exc, "rate", False):
                    self._rate_hit(exc)
                done = False
        return done

    def _page_expired(self, t, pid):
        """The pairing expired: its page files go, on every server. Tried each pass until none is left."""
        try:
            at = self._page_at()
            if at.get(pid, 0) is None:
                return
            f = getattr(t, "parts", None)
            done = True
            for _name, part in (list(f()) if callable(f) else [("away", t)]):
                done = self._page_clean(part, pid) and done
            if done:
                at[pid] = None
        except Exception:                                  # noqa: BLE001 -- never costs the pass
            pass

    def _page_write(self, t, pid, client, key):
        """Publish only open, shown page wishes. The reader's get() reads its cached result; it never builds a page."""
        reader = getattr(self, "pages", None)
        if reader is None or "page" not in (client.get("scopes") or ()) or not self._page_shown(pid):
            return
        wishes = getattr(self, "page_wishes", {}).get(pid, {})
        now = self.clock()
        for name in PAGE_NAMES:
            if name not in wishes:
                continue
            if len(self._window(self.page_writes, 3600)) >= PAGE_WRITES_PER_HOUR or \
                    len(self._window(self.writes, 3600)) >= int(WRITES_PER_HOUR * LIVE_SHARE) or \
                    now < self.backoff_until:
                return
            try:
                content = reader.get(name)
                if content is None or not isinstance(content, dict):
                    continue
                data = json.dumps(content, sort_keys=True).encode("utf-8")
                if len(data) > PAGE_MAX:
                    continue
                bare = dict(content)
                bare.pop("at", None)
                digest = hashlib.sha256(json.dumps(bare, sort_keys=True).encode("utf-8")).hexdigest()
                entry = self.page_state.get((pid, name), {})
                if entry.get("digest") == digest or now - entry.get("written", -PAGE_GAP) < PAGE_GAP:
                    continue
                path = "%s/page-%s.json" % (out_dir(pid), name)
                sealed = seal(key, "m2p", pid, path, data)
                try:
                    sha = t.put(path, sealed, entry.get("sha"), "gt phone relay: page")
                except TransportError as exc:
                    if exc.rate:
                        raise
                    previous = t.get(path)
                    sha = t.put(path, sealed, previous[1] if previous else None, "gt phone relay: page")
                self.page_state[(pid, name)] = {"digest": digest, "written": now, "at": int(now), "sha": sha}
                self.page_writes.append(now)
                self._wrote()
            except TransportError as exc:
                self._rate_hit(exc)
            except Exception:                              # noqa: BLE001 -- a page cannot cost the feed
                continue

    def _page_files_due(self, t, cls):
        """PAGE_FILES_TTL after a pairing's last `page` request its page files are deleted on its server. A relay
        that knows of no request (a restart) counts from its first look."""
        at = self._page_at()
        now = self.clock()
        for pid in sorted(cls):
            try:
                if client_expired(cls[pid][0], now):       # _expired's
                    continue
                if pid not in at:
                    at[pid] = now
                    continue
                if at[pid] is None or now - at[pid] < PAGE_FILES_TTL or now < self.backoff_until:
                    continue
                if self._page_clean(t, pid):
                    at[pid] = None
            except Exception:                              # noqa: BLE001 -- tried again next pass
                continue

    def _budget(self, urgent):
        n = len(self._window(self.writes, 3600))
        return n < (WRITES_PER_HOUR if urgent else int(WRITES_PER_HOUR * 0.8))

    def _wrote(self):
        self.writes.append(self.clock())
        self.commits += 1

    def _rate_hit(self, exc):
        """GitHub said rate limit: wait BACKOFF_FIRST seconds, doubling to BACKOFF_MAX."""
        if getattr(exc, "rate", False):
            self.backoff_until = self.clock() + min(BACKOFF_MAX, BACKOFF_FIRST * 2 ** self.backoff_n)
            self.backoff_n = min(self.backoff_n + 1, 8)
            self._audit("rate-limit", reason="GitHub's rate limit: waiting %d s" % (self.backoff_until - self.clock()))

    # -- one pass
    def _transport(self, cfg):
        """The transport for this pass. An injected one wins. Else the same object (with its connection and ETags) until
        the config's server part changes; a new one then takes the old feeds()."""
        if self.transport:
            self._feeds_back(self.transport)
            self.used = self.transport
            return self.transport
        part = json.dumps({k: cfg.get(k) for k in SERVER_KEYS}, sort_keys=True, default=str)
        made = getattr(self, "made", None)
        if made is None or made[0] != part:
            t = transport_for(cfg)
            old = made[1] if made is not None else None
            if callable(getattr(old, "feeds", None)) and callable(getattr(t, "restore", None)):
                t.restore(old.feeds())
            elif old is None:
                self._feeds_back(t)                        # the first one made: what runtime.json remembered
            self.made = made = (part, t)
        self.used = made[1]
        return self.used

    def poll_once(self):
        """Read every client's requests, act on each, write each client's feed back. -> {"handled": n} or Refused."""
        cfg, cls = self.active()
        t = self._transport(cfg)
        if self.clock() < self.backoff_until:
            raise Refused("waiting out GitHub's rate limit", 4, "rate-wait")
        self.last_poll = self.clock()
        rc = self._receipts()
        self.taken = []
        list_t0 = self.clock()
        try:
            top = t.list_dir(IN_DIR)
        except TransportError as exc:
            self._rate_hit(exc)
            self._audit("transport", reason=str(exc))
            raise Refused(str(exc), 4, "transport")
        list_ms = self._hop_ms(list_t0)
        self.backoff_n = 0
        pair_swept = set()                                 # pairing files deleted in this poll
        # a relay built without __init__ (tests, a bare instance) has none of these yet: start them empty,
        # as every other late-added attribute of the pass is read (getattr), never an AttributeError
        if not isinstance(getattr(self, "pair_seen", None), dict):
            self.pair_seen = {}
        if not isinstance(getattr(self, "expired_on", None), dict):
            self.expired_on = {}
        if not isinstance(getattr(self, "pair_sweep_after", None), (int, float)):
            self.pair_sweep_after = 3600
        listed = set(entry[0] for entry in top)
        for gone in [k for k in self.pair_seen if k not in listed]:
            del self.pair_seen[gone]                       # no longer on the branch: forgotten
        for name, sha, _size in top:                       # the pre-client path: ignored and counted, not a failure
            if PAIR_FILE_RE.match(name):                   # pairing is read by `pair`, at the Mac
                seen = self.pair_seen.get(name)
                if seen is None or seen[0] != sha:         # new, or changed: its hour starts (again)
                    self.pair_seen[name] = (sha, list_t0)
                    continue
                if list_t0 - seen[1] <= self.pair_sweep_after:
                    continue                               # young: left alone, and it still postpones compaction
                try:                                       # abandoned: it would hold compaction back for good
                    t.delete("%s/%s" % (IN_DIR, name), sha, "gt phone relay: an abandoned pairing file removed")
                    self._wrote()
                except TransportError as exc:
                    self._rate_hit(exc)                    # still there: tried again at the next poll
                    continue
                self.pair_seen.pop(name, None)
                pair_swept.add(name)
                self._audit("pair_swept", file=name[:80], reason="a pairing file left unchanged for over an hour "
                                                                 "was deleted")
                continue
            self._delete(t, "%s/%s" % (IN_DIR, name), sha)
            self.old_ignored += 1
            self._audit("ignored", file=name[:80], reason="a request at the old single-phone path (re-pair or reload "
                                                          "the page)")
        if cfg.get("old_out_pending"):
            try:
                got = t.get(OLD_OUT_PATH)
                if got is not None:
                    t.delete(OLD_OUT_PATH, got[1], "gt phone relay: the single-phone feed removed")
                    self._wrote()
                cfg = load_config(self.home)
                cfg.pop("old_out_pending", None)
                save_config(self.home, cfg)
            except TransportError as exc:
                self._rate_hit(exc)
        try:
            # the answers go out first: each delete is a commit of its own, and the phone waits for none of them
            handled, inbox_empty = act_then_delete(lambda: self._serve_clients(t, cls, rc),
                                                   lambda: self._delete_taken(t))
            if handled > 0:                                # timed only when this poll found a request to handle
                self._audit("hop", hop="list", ms=list_ms)
            self._session_files(t, cls, handled)           # every other write of the pass has ended; never raises
            rc.prune()
            self._maybe_compact(t, inbox_empty and not [entry for entry in top if entry[0] not in pair_swept])
        finally:                                           # after the last write, also when the pass raised
            self._drop_revoked(t, cls)
        return {"handled": handled}

    def _drop_revoked(self, t, cls):
        """A phone of this pass (`cls`) that is no longer paired (`revoke` ran at a terminal meanwhile) keeps nothing in
        phone/out/<pid>/, whatever the pass wrote after the revoke had emptied it. The config is read again. A phone
        that could not be emptied, or checked, stays on revoked_left and is tried again. Never raises."""
        todo = getattr(self, "revoked_left", None)
        if todo is None:
            todo = self.revoked_left = {}                  # pair id -> whether its failure has been audited
        for pid in cls:
            todo.setdefault(pid, False)
        try:
            paired = clients(load_config(self.home))
        except Exception:                                  # noqa: BLE001 -- nothing is known: after the next pass
            return
        for pid in sorted(todo):
            if pid in paired:
                del todo[pid]
                continue
            try:
                if (self.mc_remote or (lambda: mc_remote_state(self.home)))()[0] is not True:
                    raise Refused("mc_remote is off: nothing may reach the server", code="off")
                n, whole = 0, True
                f = getattr(t, "parts", None)
                for _name, part in (list(f()) if callable(f) else [("away", t)]):
                    got, done = self._empty_dir(part, out_dir(pid))
                    n, whole = n + got, whole and done
                if clear_session_files(self.home, t, self.clock, pid) != 0 or not whole:
                    raise TransportError("not every file could be deleted")
                del todo[pid]
                self.cstate.pop(pid, None)
                if n:
                    self._audit("revoked-files", pair=pid,
                                reason="revoked while a pass ran: %d file(s) written after that were deleted" % n)
            except Exception as exc:                       # noqa: BLE001 -- tried again; the pass's own result stands
                if not todo.get(pid):
                    todo[pid] = True
                    self._audit("revoked-files-left", pair=pid,
                                reason="%s. To delete them: gt_phone_relay.py revoke %s" % (type(exc).__name__, pid))

    def _empty_dir(self, part, d):
        """Delete the files of directory `d` on one server, up to FILES_TRIES listings. -> (deleted, none left)."""
        n = 0
        for i in range(FILES_TRIES):
            if i:
                time.sleep(FILES_TRY_GAP)
            try:
                for name, sha, _size in list(part.list_dir(d)):
                    part.delete("%s/%s" % (d, name), sha, "gt phone relay: client revoked")
                    self._wrote()
                    n += 1
                return n, True
            except Exception as exc:                       # noqa: BLE001 -- listed again
                if getattr(exc, "rate", False):
                    self._rate_hit(exc)
                    break
        return n, False

    def _serve_clients(self, t, cls, rc):
        """Each client's requests acted on and every feed written; all writes have ended when this returns or raises.
        -> (requests handled, whether every inbox was empty)."""
        import queue
        import threading
        handled, inbox_empty = 0, True
        todo, pending, worker = queue.Queue(), [], None
        try:
            for pid in sorted(cls):
                client, key, pub = cls[pid]
                with self._serving(pid, client, key, pub):
                    self.io = (t, key, pid)
                    try:                                   # the feed's "files" are this server's
                        self.sfiles_server = self._server(t, pid)
                    except Exception:                      # noqa: BLE001 -- never costs the feed
                        self.sfiles_server = "away"
                    if client_expired(client, self.clock()):
                        self._expired(t, key, pid, pub, client)
                        continue
                    self.expired_on.pop(pid, None)
                    n, empty = self._poll_client(t, key, pid, pub, rc)
                    handled += n
                    inbox_empty = inbox_empty and empty
                    self._page_write(t, pid, client, key)  # publish an open view before its digest enters the feed
                    self._prune(t)                         # first: the feed then lists only the views that are there
                    self._refuse_unshowable(pid)           # rows too big for any feed: denied at once, with the reason
                    job = self._publish_prepare(t, key, pid)   # acks of a batch handled before a lockout go out too
                    if job is not None:
                        if worker is None:
                            worker = threading.Thread(target=self._write_loop, args=(t, todo),
                                                      name="gt-state-write", daemon=True)
                            worker.start()
                        pending.append((pid, client, key, pub, job))
                        todo.put(job)                      # only the network write runs on the second thread
                if self.lockout:
                    why, self.lockout = self.lockout, None
                    raise Refused(why, 2, "lockout")
            if worker is not None:                         # a prompt write still lands before live; a slow one is
                todo.put(None)                             # overtaken instead of holding live up
                worker.join(getattr(self, "write_grace", 0.2))
                self._apply_writes(t, pending)
            try:                                           # after every pairing's feed and acks are sent or in flight
                self._live(t, cls)
            except Exception as exc:                       # noqa: BLE001 -- live never costs the feed
                self._live_error(exc)
            self._left_behind(t)                           # what a moved feed left on its old server
            try:                                           # page files an hour after the last `page` request
                self._page_files_due(t, cls)
            except Exception:                              # noqa: BLE001 -- never costs the feed
                pass
        finally:                                           # every write is joined and applied on the poll thread
            if worker is not None:
                todo.put(None)
                worker.join()
                self._apply_writes(t, pending)
            if getattr(self, "feeds_dirty", False):        # a feed moved: remembered across a restart
                self.feeds_dirty = False
                try:
                    self._runtime()
                except Exception:                          # noqa: BLE001 -- written again at the next runtime write
                    pass
        return handled, inbox_empty

    def _delete_taken(self, t):
        """Delete the request files this pass took. One that fails is read again and answered from its receipt."""
        taken, self.taken = self.taken, []
        for path, sha in taken:
            try:
                self._delete(t, path, sha)
            except Exception as exc:                       # noqa: BLE001 -- the others still go
                self._audit("error", reason="a read request was not deleted: %s" % type(exc).__name__)

    def _poll_client(self, t, key, pid, pub, rc):
        """Read and act on one client's requests. A file is noted in self.taken just before it is acted on (or once it
        proved unreadable), so one whose handling fails is not tried for ever and one never reached stays."""
        try:
            entries = t.list_dir(in_dir(pid))
        except TransportError as exc:
            self._rate_hit(exc)
            self._audit("transport", reason=str(exc))
            raise Refused(str(exc), 4, "transport")
        batch = []
        for name, sha, size in entries[:MAX_FILES_PER_POLL * 2]:
            if self.lockout:                               # tripped: read no more; what was opened is still handled
                break
            path = "%s/%s" % (in_dir(pid), name)
            m = REQ_FILE_RE.match(name)
            if not m or size > MAX_REQUEST_FILE:
                self.taken.append((path, sha))
                self._fail(name, "bad name or size")       # needs no key: never counted
                continue
            if len(batch) >= MAX_FILES_PER_POLL:
                break
            got = t.get(path)
            if got is not None and len(got[0]) > MAX_REQUEST_FILE:
                self.taken.append((path, sha))
                self._fail(name, "bad name or size")       # needs no key: never counted
                continue
            opened = self._open(key, pid, pub, path, got[0], m.group(1)) if got is not None else None
            if opened is None:
                self.taken.append((path, sha))
                continue
            if max(size, len(got[0])) > MAX_FILE and opened[0].get("type") != "attach":
                self.taken.append((path, sha))             # signed by the phone, but only a picture may be this large
                self._audit("refused", type=str(opened[0].get("type"))[:20], id=opened[0].get("id"), pair=pid,
                            code="too-large", reason="a request other than attach is at most %d bytes" % MAX_FILE)
                continue
            batch.append((opened[0], opened[1], path, sha))
        for body, bsha, rpath, sha in sorted(batch, key=lambda b: (b[0]["ts"], b[0]["id"])):
            self.taken.append((rpath, sha))
            act_t0 = self.clock()
            self._page_asked(pid, body, rc, act_t0)
            self._follow(t, pid, body, rpath, rc, act_t0)
            self._handle(body, bsha, pid, rc)
            self._audit("hop", hop="act", ms=self._hop_ms(act_t0))
        return len(batch), not entries

    def _hop_ms(self, t0):
        """Milliseconds since t0 on self.clock(): an integer, never below 0."""
        try:
            return max(0, int(round((self.clock() - t0) * 1000)))
        except (TypeError, ValueError, OverflowError):
            return 0

    def _expired(self, t, key, pid, pub, client):
        """An expired client: its requests are refused (enrollment-expired) and audited; it gets ONE sealed
        {expired: true}, then no feed."""
        try:
            entries = t.list_dir(in_dir(pid))
        except TransportError as exc:
            self._rate_hit(exc)
            entries = []
        for name, sha, size in entries[:MAX_FILES_PER_POLL]:
            if self.lockout:
                break
            path = "%s/%s" % (in_dir(pid), name)
            got = t.get(path) if REQ_FILE_RE.match(name) and size <= MAX_REQUEST_FILE else None
            self._delete(t, path, sha)
            if got is not None:
                opened = self._open(key, pid, pub, path, got[0], REQ_FILE_RE.match(name).group(1))
                if opened is not None:
                    self._audit("refused", type=str(opened[0].get("type"))[:20], id=opened[0]["id"], pair=pid,
                                code="enrollment-expired", reason="the pairing expired: renew it at the Mac")
        self._page_expired(t, pid)                         # its page files go with it; a failure is tried again
        if client.get("expired_sent"):
            return
        doc = {"v": FEED_VERSION, "at": int(self.clock()), "expired": True, "acks": [], "events": [], "pending": [],
               "client": {"pair": pid, "expires_at": client.get("expires_at")}}
        path = out_path(pid)
        data = seal(key, "m2p", pid, path, json.dumps(doc, sort_keys=True).encode("utf-8"))
        parts = getattr(t, "parts", None)
        if callable(parts):                                # two servers: the notice goes on each
            exp_at = client.get("expires_at")
            done = self.expired_on.get(pid)
            if done is None or done[0] != exp_at:
                done = self.expired_on[pid] = (exp_at, set())
            missing = False
            for name, part in list(parts()):
                if name in done[1]:
                    continue
                try:
                    cur = part.get(path)
                    part.put(path, data, cur[1] if cur else None, "gt phone relay: pairing expired")
                    self._wrote()
                    done[1].add(name)
                except Exception as exc:                   # noqa: BLE001 -- that server is tried again next pass
                    if isinstance(exc, TransportError):
                        self._rate_hit(exc)
                    missing = True
            if missing:
                return
        else:
            try:
                cur = t.get(path)
                t.put(path, data, cur[1] if cur else None, "gt phone relay: pairing expired")
                self._wrote()
            except TransportError as exc:
                self._rate_hit(exc)
                return
        cfg = load_config(self.home)
        c = (cfg.get("clients") or {}).get(pid)
        if isinstance(c, dict):
            c["expired_sent"], c["state"] = True, "expired"
            save_config(self.home, cfg)
        self._audit("expired", pair=pid, reason="the pairing expired: one sealed notice written, then no feed")

    def _delete(self, t, path, sha):
        try:
            t.delete(path, sha, "gt phone relay: read")
            self._wrote()                                  # a commit too: counted, never held back
        except TransportError as exc:
            self._rate_hit(exc)                            # the seen ids stop a second run of it

    def _open(self, key, pid, pub, path, raw, fid):
        name = os.path.basename(path)
        stage = "sealed"                                   # sealed -> opened (with K) -> signed (by the phone)
        try:
            plain = unseal(key, "p2m", pid, path, raw)
            stage = "opened"
            outer = json.loads(plain.decode("utf-8"))
            if not isinstance(outer, dict) or set(outer) != {"body", "sig"} or not isinstance(outer["body"], str):
                raise ValueError("bad outer shape")
            if not verify_sig(pub, outer["body"].encode("utf-8"), unb64u(outer["sig"], 128)):
                raise ValueError("bad signature")
            stage = "signed"
            body = json.loads(outer["body"])
            if not isinstance(body, dict) or body.get("id") != fid or body.get("pair") != pid:
                raise ValueError("id or pairing does not match the file")
            if body.get("v") != 1 or not isinstance(body.get("type"), str):
                raise ValueError("bad version or type")
            for k in ("ts", "exp"):
                if isinstance(body.get(k), bool) or not isinstance(body.get(k), int):
                    raise ValueError("bad time")
            if body["type"] == "look_set" and len(outer["body"].encode("utf-8", "replace")) > LOOK_MAX:
                self.look_big.add(fid)
            return body, hashlib.sha256(outer["body"].encode("utf-8")).hexdigest()
        except (ValueError, UnicodeDecodeError, RecursionError) as exc:
            self._fail(name, str(exc)[:80] or type(exc).__name__, counts=stage == "opened")
            return None

    @staticmethod
    def _thread(body):
        """What a request is bound to beside its body: its type and the console session it names."""
        sid = body.get("session")
        return "%s|%s" % (str(body.get("type"))[:20], sid[:16] if isinstance(sid, str) else "-")

    def _client_types(self):
        return scope_types((self.cur or {}).get("client", {}).get("scopes") or ())

    def _seen_client(self, pid):
        """last_seen in the client's record, written at most once a minute."""
        now = int(self.clock())
        c = (self.cur or {}).get("client") or {}
        if isinstance(c.get("last_seen"), int) and now - c["last_seen"] < LAST_SEEN_EVERY:
            return
        try:
            cfg = load_config(self.home)
            rec = (cfg.get("clients") or {}).get(pid)
            if isinstance(rec, dict):
                rec["last_seen"] = now
                save_config(self.home, cfg)
                c["last_seen"] = now
        except (OSError, Refused):
            pass

    def _handle(self, body, bsha, pid, rc=None):
        """One opened, signature-checked request. Its receipt is looked up and written BEFORE any time, rate, scope or
        shape check: a retry with the same id, body and thread gets the stored answer and nothing runs again."""
        rc = rc or self._receipts()
        rid, typ = body["id"], body["type"]
        self.step_ms = {}                                # this request's own step times, never another's
        cap = LOOK_ACK_MAX if typ == "look_set" else 200
        if typ == "look_set":
            if len(self.quiet_acks) > 500:
                self.quiet_acks.clear()
            self.quiet_acks.add(rid)
        thread = self._thread(body)
        now = self.clock()
        r = rc.get(pid, rid)
        if r is not None:
            if r["body_sha"] == bsha and r["thread"] == thread and r["status"] != "pending":
                o = r["outcome"] or {}
                self._ack(rid, bool(o.get("ok")), o.get("message") or "", cap)
                self._audit("again", type=typ[:20], id=rid, pair=pid, reason="a retry: the stored answer, nothing run")
                return
            msg = "that request id was already used for another request: refused"
            self._ack(rid, False, msg)
            self._audit("refused", type=typ[:20], id=rid, pair=pid, code="id-reused", reason=msg)
            return
        if not rc.begin(pid, rid, thread, bsha):
            self._ack(rid, False, "that request id is already being handled")
            return
        ok, message, code = False, "", None
        try:
            if body["ts"] > now + MAX_SKEW or body["exp"] < body["ts"] or body["exp"] - body["ts"] > MAX_LIFETIME:
                raise Refused("bad time window", code="time")
            if now > body["exp"]:
                raise Refused("expired before the Mac read it", code="expired")
            self.last_seen = now                           # a fresh, correctly signed request: the phone is here
            self._seen_client(pid)
            if typ == "look_set" and len(self._window(self.recent, 60)) >= RATE_PER_MINUTE // 2:
                raise Refused("rate limit: look changes leave room for approvals", code="rate")
            if len(self._window(self.recent, 60)) >= RATE_PER_MINUTE:
                raise Refused("rate limit: %d requests a minute" % RATE_PER_MINUTE, code="rate")
            self.recent.append(now)
            if typ in MAC_ONLY or typ.startswith(MAC_ONLY_PREFIXES):
                raise Refused("%s is done at the Mac only" % typ, code="mac-only")
            if typ in RESERVED_TYPES:
                raise Refused(RESERVED_TYPES[typ], code="reserved")
            if typ not in ALL_TYPES or typ not in SHAPES:
                raise Refused("unknown request type", code="unknown")
            if typ not in self._client_types():
                raise Refused("this phone was not paired with the right to send %s" % typ, code="scope")
            want = COMMON | SHAPES[typ]
            if set(body) != want and not (typ in PASSKEY_IN_ACTION and set(body) == want - {"passkey"}):
                raise Refused("the request has missing or extra fields", code="shape")
            held, st = self._held_state()
            if held and typ not in HELD_ALLOWED and not (held == "TRIPPED" and typ == "integrity_restore"):
                raise Refused(self._held_words(held, st), code="held")
            if typ not in LOCKED_ALLOWED and self._bridge_locked():
                raise Refused(self._locked_fields(True)["locked_why"] + ": %s refused" % typ, code="locked")
            began = time.monotonic()
            message = getattr(self, "_do_" + typ)(body)
            ok = True
            self._audit("done", type=typ, id=rid, pair=pid, reason=message,
                        ms=int((time.monotonic() - began) * 1000), **self._detail(body), **self.step_ms)
        except Refused as exc:
            message, code = str(exc), exc.code
            self._audit("refused", type=typ[:20], id=rid, pair=pid, code=exc.code, reason=str(exc), **self._detail(body), **self.step_ms)
        except Exception as exc:                            # noqa: BLE001 -- the session's own refusal, as data
            message, code = "the console refused: %s" % type(exc).__name__, "console"
            self._audit("refused", type=typ[:20], id=rid, pair=pid, code="console", reason=type(exc).__name__,
                        **self._detail(body), **self.step_ms)
        finally:
            self.look_big.discard(rid)
            try:
                rc.finish(pid, rid, ok, message, code, cap)
            except Exception:                               # noqa: BLE001 -- a lost receipt write: answered all the same
                pass
        self._ack(rid, ok, message, cap)

    @staticmethod
    def _detail(body):
        out = {}
        if isinstance(body.get("session"), str):
            out["session"] = body["session"][:16]
        if isinstance(body.get("request_id"), str):
            out["request_id"] = body["request_id"][:128]
        if isinstance(body.get("text"), str):
            out["prompt_sha256"] = hashlib.sha256(body["text"].encode("utf-8", "replace")).hexdigest()
            out["prompt_chars"] = len(body["text"])
        if body.get("type") == "look_set" and isinstance(body.get("set"), dict):     # names and a count, never values
            names = body["set"]
            out["look_keys_n"] = len(names)
            if len(names) <= 40:
                out["look_keys"] = ",".join(sorted(k for k in names if LOOK_KEY_RE.match(k)))
        if body.get("type") == "start" and isinstance(body.get("model"), str):
            out["start_model"] = body["model"][:40]
        if body.get("type") == "quickask" and isinstance(body.get("engine"), str):
            out["engine"] = body["engine"][:60]
        if body.get("type") == "setting":                 # the key and value, never more (short, printable)
            for k, cap in (("key", 40), ("value", 20)):
                if isinstance(body.get(k), str):
                    out["setting_" + k] = body[k][:cap]
        if body.get("type") == "integrity_restore" and isinstance(body.get("trip_id"), str):
            out["trip_id"] = body["trip_id"][:16]
        if body.get("type") == "accept_audit_cut":        # the head the phone approved (hash: its first 16 hex)
            if isinstance(body.get("count"), int) and not isinstance(body.get("count"), bool):
                out["journal_count"] = body["count"]
            if isinstance(body.get("head"), str):
                out["journal_head"] = body["head"][:16]
        return out

    def _exec_audit(self):
        """gt_exec_audit (gt core's command journal). Not loadable -> Refused: a phone request that would start or allow
        work is never carried out without its journal entry (owner, 2026-11-14: traceability, fail closed)."""
        if self.audit_module is not None:
            return self.audit_module
        try:
            try:
                import gt_exec_audit as m
            except ImportError:                              # not on this process's path: gt core's script folder
                import importlib.util
                p = os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "hooks", "gt_exec_audit.py")
                spec = importlib.util.spec_from_file_location("gt_exec_audit", p)
                m = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(m)
        except Exception:                                    # noqa: BLE001 -- absent or broken: fail closed
            raise Refused("nothing was started: the command journal is not available on the Mac", code="audit")
        self.audit_module = m
        return m

    def _journal(self, body, sid, prompt, argv, ref):
        """Journal one phone request that starts or allows work, BEFORE it is carried out. -> (module, audit id).
        surface phone; origin: the verified identity (the paired phone's public-key fingerprint, 12 hex, which the request's
        signature was just checked against, and the pair id: neither is a secret); approval: signed (the phone's own ECDSA
        signature over the request). The text is scrubbed by the journal. Any failure -> Refused, so nothing runs."""
        A = self._exec_audit()
        try:
            pub = self._pub()
            fp = fingerprint(pub)
            aid = A.begin("phone", {"token_id": fp[:12], "session_id": sid, "host": "phone-relay pair " + str(body.get("pair"))[:16]},
                          "phone:" + fp[:12], {"method": "signed", "approver": "paired phone " + fp[:12]}, prompt, argv,
                          str(getattr(self.console.mgr, "project_dir", None) or self.home), ref=ref)
        except Refused:
            raise
        except Exception:                                    # noqa: BLE001 -- AuditUnavailable, AuditRefused, anything: fail closed
            raise Refused("nothing was started: the command journal could not be written", code="audit")
        return A, aid

    @staticmethod
    def _journal_end(j, status, detail=None):
        try:
            j[0].finish(j[1], status, exit_code=None, detail=detail)
        except Exception:                                    # noqa: BLE001 -- it already ran; a lost end record is never a crash
            pass

    def _session(self, body):
        """The one session a request names, checked directly (phonelatency): open to the phone, then live. The
        whole session list is never built here; the refusals and codes are the ones the list check gave."""
        sid = body["session"]
        if not isinstance(sid, str) or not SID_RE.match(sid):
            raise Refused("bad session id", code="shape")
        if not self.console.remote_allowed(sid):
            raise Refused("that session is not open to the phone: switch it on at the Mac (/remote)", code="remote-off")
        if not self.console.live_one(sid):
            raise Refused("that is not a live console session (start one at the Mac)", code="no-session")
        return sid

    def _gtcmds_as_is(self):
        """The gt commands as the cache holds them now, expired or not, [] when none was read yet: never a lookup
        (phonelatency). The feed and _gtcmds_refresh, run after the prompt is handed over, keep it fresh."""
        hit = (getattr(self, "cache", None) or {}).get("gtcmds")
        cmds = hit[1] if isinstance(hit, tuple) and len(hit) > 1 else None
        return cmds if isinstance(cmds, list) else []

    def _gtcmds_refresh(self):
        """After the prompt went to its session: the gt commands read again when the cached list has expired."""
        try:
            self._cached("gtcmds", 300, lambda: gt_commands(self.home))
        except Exception:                                   # noqa: BLE001 -- a refresh never costs the prompt
            pass

    def _steps(self, **ms):
        """The milliseconds of the steps of the prompt being handled, for its audit line (numbers only)."""
        if not isinstance(getattr(self, "step_ms", None), dict):
            self.step_ms = {}
        self.step_ms.update({"ms_" + k: max(0, int(v)) for k, v in ms.items()})

    def _card(self, sid, body):
        rid, h = body["request_id"], body["action_hash"]
        if not isinstance(rid, str) or not RID_RE.match(rid) or not isinstance(h, str) or not HASH_RE.match(h):
            raise Refused("bad request id or action hash", code="shape")
        card = next((c for c in self.console.mgr.pending(sid) if c.get("request_id") == rid), None)
        if card is None:
            raise Refused("no such pending request (answered, expired or never shown)", code="gone")
        if card.get("action_hash") != h:
            raise Refused("the action changed: hash mismatch", code="hash")
        return card

    def _do_hello(self, body):
        """Reached only after the receipt, time, rate, type, scope and shape checks: the ONE thing that says a
        pairing's page is open for the live file."""
        if self.cur:
            self.live_lease[self.cur["pid"]] = self.clock()
            self.shown[self.cur["pid"]] = self.clock()      # J8: the page is being looked at (until a presence)
        return "hello"

    def _do_page(self, body):
        """Open or close this pairing's wish for one page; never fetch its contents in the request handler."""
        name, opened = body["name"], body["open"]
        if name not in PAGE_NAMES or type(opened) is not bool:
            raise Refused("page needs name (work or builds) and open (true or false)", code="shape")
        pid = (self.cur or {}).get("pid")
        if not pid:
            raise Refused("no pairing is being served", code="state")
        wishes = self.page_wishes.setdefault(pid, {})
        if opened:
            wishes[name] = self.clock()
        else:
            wishes.pop(name, None)
        return "page opened" if opened else "page closed"

    def _do_presence(self, body):
        """J8: the page says it was hidden or closed. Only ends this pairing's "shown" (a held reply push may go
        out on the next look); the live lease, phone_open() and write timing are not touched."""
        state = body.get("state")
        if not isinstance(state, str) or state not in PRESENCE_STATES:
            raise Refused("presence state must be one of: " + ", ".join(PRESENCE_STATES), code="shape")
        pid = (self.cur or {}).get("pid")
        if pid:
            self.shown.pop(pid, None)
        return "presence"

    def _push_detail(self, kind, sid, reply=None):
        """phone_push_detail descriptive: what happened in session `sid`, for the `t` of ONE encrypted push payload
        (the session's title is the payload's own `n`): "asking to run <tool>" (the tool's name, never its input),
        "asks: <the question's first line>", or "replied: <closing question, else first line>" (`reply`: the reply's
        text). None means the fixed words: the setting is basic, the kind has no detail, or anything is in doubt.
        Never raises. The caller must not audit, log or store what this returns."""
        try:
            if not isinstance(kind, str) or not push_detail_on(self.home):
                return None
            if kind in ("approval", "question", "needs-you"):
                cards = [c for c in (self.console.mgr.pending(sid) or []) if isinstance(c, dict)]
                if not cards:
                    return None
                c = cards[0]
                if c.get("kind") == "question":
                    qs = c.get("questions")
                    q = qs[0].get("question") if isinstance(qs, list) and qs and isinstance(qs[0], dict) else None
                    lines = _push_lines(q) if isinstance(q, str) else []
                    line = push_scrub(lines[0], PUSH_DETAIL_MAX - 6) if lines else None
                    return "asks: " + line if line else None
                if c.get("kind") == "plan":
                    return "has a plan for you to approve"
                tool = c.get("tool")
                if c.get("kind") == "tool" and isinstance(tool, str) and _PUSH_TOOL.fullmatch(tool):
                    return "asking to run " + tool
                return None
            if kind == "reply":
                line = push_reply_line(reply) if isinstance(reply, str) else None
                line = push_scrub(line, PUSH_DETAIL_MAX - 9) if line else None
                return "replied: " + line if line else None
        except Exception:                                   # noqa: BLE001 -- in doubt: the fixed words
            return None
        return None

    # -- away mode (awayrelay23): the relay only carries between the unlock daemon and the phone
    def _unlock_call(self, method, params):
        """One wire method of the unlock daemon through gt core's gt_unlock_client.call (never starts it)."""
        cl = _core_module(self.home, "gt_unlock_client")
        if cl is None:
            raise RuntimeError("gt core's unlock client is not in its hooks folder")
        return cl.call(method, params, start=False, timeout=5.0)

    def _away_block(self):
        """The feed's `away` block: the daemon's phone_asks, each ask unchanged; one out of bounds is left out, never
        cut. Only for a pairing that may answer (approve scope). Daemon absent or refusing: no asks."""
        if "away_answer" not in self._client_types():
            return None

        def read():
            res = self._unlock_call("phone_asks", {})
            if not isinstance(res, dict):
                return None
            away = res.get("away") if isinstance(res.get("away"), dict) else {}
            raw = res.get("asks") if isinstance(res.get("asks"), list) else []
            asks = []
            for a in raw:
                if len(asks) >= AWAY_ASKS_MAX:
                    break
                if not isinstance(a, dict):
                    continue
                aid, purpose, text, created = a.get("ask_id"), a.get("purpose"), a.get("text"), a.get("created")
                if not (isinstance(aid, str) and AWAY_ASK_RE.match(aid) and isinstance(purpose, str)
                        and AWAY_PURPOSE_RE.match(purpose) and isinstance(text, str)
                        and 0 < len(text) <= AWAY_TEXT_MAX and type(created) is int):
                    continue
                asks.append({"ask_id": aid, "purpose": purpose, "text": text, "created": created})
            why = away.get("why")
            return {"available": True, "on": away.get("on") is True,
                    "why": str(why)[:300] if isinstance(why, str) else "", "asks": asks}
        return self._cached("away", AWAY_CACHE, read) or {"available": False, "on": False, "asks": []}

    def _do_away_answer(self, body):
        """Carry the phone's signed answer to the unlock daemon's phone_answer, every field unchanged. The daemon
        decides (it checks the pinned passkey itself); the relay never does. Reached only after the receipt, time,
        rate, type, scope and shape checks of a paired phone's signed request, so it runs once."""
        ask_id, decision, shown, passkey = body["ask_id"], body["decision"], body["text_sha256"], body["passkey"]
        if not (isinstance(ask_id, str) and AWAY_ASK_RE.match(ask_id) and isinstance(decision, str)
                and decision in ("allow", "deny") and isinstance(shown, str) and HASH_RE.match(shown)
                and (passkey is None or isinstance(passkey, dict))):
            raise Refused("away_answer needs ask_id, decision (allow or deny), text_sha256 and passkey (an assertion "
                          "or null)", code="shape")
        j = None
        if decision == "allow":                             # an allow lets work go on: journaled first (fail closed)
            j = self._journal(body, "away", "away mode: allow ask %s" % ask_id[:16],
                              ["gt-phone", "away-answer", "allow"], "phone-request:" + str(body["id"]))
        try:
            res = self._unlock_call("phone_answer", {"ask_id": ask_id, "decision": decision, "text_sha256": shown,
                                                     "passkey": passkey})
        except Exception as exc:                            # noqa: BLE001 -- the daemon's refusal, or no daemon
            if j is not None:
                self._journal_end(j, "refused", "the unlock authority did not take the answer")
            code = getattr(exc, "code", None) or type(exc).__name__
            msg = getattr(exc, "message", None) or str(exc) or type(exc).__name__
            raise Refused("the Mac's unlock authority did not take that answer (%s): %s"
                          % (str(code)[:40], str(msg)[:200]), code="away")
        finally:
            self.cache.pop("away", None)                    # the next feed asks the daemon again
            self.urgent_sig = None
        if not isinstance(res, dict) or res.get("ok") is not True or res.get("decision") != decision:
            if j is not None:
                self._journal_end(j, "refused", "the unlock authority gave no clear answer")
            raise Refused("the Mac's unlock authority gave no clear answer", code="away")
        if j is not None:
            self._journal_end(j, "ok", "the unlock authority took the allow")
        return "allowed" if decision == "allow" else "denied"

    def _refuse_unshowable(self, pid):
        """Deny (only ever deny) each waiting tool or plan request whose exact rows are over CARD_ROWS_MAX: the phone
        can never show it in full, so Claude is told at once to send it smaller. Only while this pairing's page is
        shown and it may approve: with nobody looking at the phone the request waits at the Mac, which can show it.
        A request with no exact rows is never refused here."""
        try:
            client = (self.cur or {}).get("client")
            scopes = client.get("scopes") if isinstance(client, dict) else None
            if not isinstance(scopes, (list, tuple, set, frozenset, dict)) or "approve" not in scopes:
                return
            if not self._page_shown(pid):
                return
            sids = list(self.console.live_ids())
        except Exception:                                   # noqa: BLE001 -- the feed goes on
            return
        for sid in sids:
            try:
                cards = list(self.console.mgr.pending(sid))
            except Exception:                               # noqa: BLE001
                continue
            for card in cards:
                try:
                    if not isinstance(card, dict) or card.get("kind") not in ("tool", "plan"):
                        continue
                    rows = self.console.exact_rows(sid, card)
                    if rows is None or len(json.dumps(rows)) <= CARD_ROWS_MAX:
                        continue
                    rid = card.get("request_id")
                    self.console.mgr.decide(sid, rid, False, by="phone", reason=TOO_BIG_REASON,
                                            action_hash=card.get("action_hash"))
                    self._audit("refused-unshowable", pair=pid, id=rid, reason=TOO_BIG_REASON)
                except Exception:                           # noqa: BLE001 -- one card never costs the feed
                    pass

    SFILE_EVENTS = 100                   # the events held to build one session's file (more when its lines need them)

    def _sf_sig(self):
        """(st_mtime_ns, st_size, st_ino) of session-files.json, or None when it is not there."""
        try:
            st = os.stat(_path(self.home, "session-files.json"))
            return (st.st_mtime_ns, st.st_size, st.st_ino)
        except OSError:
            return None

    def _session_store(self):
        """-> the SessionFiles of this relay (made on first use), or None. revoke() writes the same record through
        its own SessionFiles: when the file is not what it was after this relay's own last call, a new one is made
        (it forgets the pace; accepted)."""
        try:
            sig = self._sf_sig()
            if getattr(self, "sfiles", None) is None or sig != getattr(self, "sfiles_sig", None):
                import gt_phone_session_files
                self.sfiles = gt_phone_session_files.SessionFiles(_path(self.home, "session-files.json"), self.clock,
                                                                  TransportError)
                self.sfiles_sig = sig
            return self.sfiles
        except Exception:                                   # noqa: BLE001 -- missing or broken: no session files
            self.sfiles = None
            return None

    @staticmethod
    def _parts(t):
        f = getattr(t, "parts", None)
        return list(f()) if callable(f) else [("away", t)]

    @staticmethod
    def _server(t, pid):
        f = getattr(t, "server_of", None)
        return f(pid) if callable(f) else "away"

    @staticmethod
    def _sf_record(r, keep):
        """A session's events read -> (the EventStore, the compact events held, the newest seq)."""
        st = EventStore(keep, skip=FEED_SKIP)
        st.merge(r.get("events"))
        held = [x for x in (compact_event(e) for e in st.list) if x]
        return st, held, max(int(r.get("last") or 0), held[-1]["seq"] if held else 0)

    def _sf_doc(self, sid, rows):
        """One session's file: what _do_view writes for a first request. None when the session cannot be read (left
        out this pass)."""
        try:
            r = self.console.mgr.events(sid)
            st, held, newest = self._sf_record(r, self.SFILE_EVENTS)
            cv = view_cursor(0, held, newest, False)
            row = next((x for x in rows if x["session_id"] == sid), {"session_id": sid})
            return {"v": FEED_VERSION, "at": int(self.clock()), "session": row, "state": str(r.get("state"))[:20],
                    "snapshot": True, "reason": "session-file", "after": 0, "newest": newest, "events": cv["events"],
                    "truncated": st.cut or cv["truncated"]}
        except Exception:                                   # noqa: BLE001 -- unknown or unreadable
            return None

    def _sf_index(self):
        """The feed's "files": the session files of the phone being served on its server, open sessions only."""
        try:
            store = self._session_store()
            pid = (self.cur or {}).get("pid")
            if store is None or not pid:
                return {}
            open_ = self.console.remote_filter()
            idx = store.index(pid, getattr(self, "sfiles_server", None) or "away")
            return {s: v for s, v in idx.items() if open_(s)}
        except Exception:                                   # noqa: BLE001 -- never costs the feed
            return {}

    def _session_files(self, t, cls, handled):
        """Keep every live session's sealed file up to date and delete what is due (gt_phone_session_files decides
        pace, names, sizes and deletion). Never raises; never calls _rate_hit."""
        seen = set()

        def failed(exc):
            name = type(exc).__name__
            if name in seen:
                return
            seen.add(name)
            try:
                self._audit("session-files-error", reason=name)
            except Exception:                               # noqa: BLE001
                pass

        try:
            store = self._session_store()
            if store is None:
                return
            try:
                parts = self._parts(t)
                gone = [p for p in store.pairs() if p not in cls]
            except Exception as exc:                        # noqa: BLE001
                failed(exc)
                return
            for pid in gone:                                # a revoked phone
                try:
                    self.commits += int(store.drop(parts, pid) or 0)
                except Exception as exc:                    # noqa: BLE001
                    failed(exc)
            for pid in sorted(cls):
                try:
                    client, key, pub = cls[pid]
                    with self._serving(pid, client, key, pub):
                        if client_expired(client, self.clock()) or "watch" not in (client.get("scopes") or ()):
                            self.commits += int(store.drop(parts, pid) or 0)
                            continue
                        server = self._server(t, pid)
                        live = self.console.live_ids()
                        store.note_live(pid, live)
                        self.commits += int(store.sweep(parts, pid, server, self.console.remote_filter()) or 0)
                        if handled:                         # an answer to the phone goes first
                            continue
                        rows = self._sessions()
                        when = {r["session_id"]: r.get("last_prompt") or "" for r in rows}
                        focus = self._focused(live)
                        order = sorted((s for s in live if s != focus), key=lambda s: when.get(s, ""), reverse=True)
                        if focus is not None:               # last: the feed already carries it
                            order.append(focus)
                        for sid in store.due(pid, server, order, self._page_shown(pid)):
                            if server == "away" and not (self._budget(False)
                                                         and self.clock() >= self.backoff_until):
                                break
                            doc = self._sf_doc(sid, rows)
                            if doc is None:
                                continue
                            if not self.console.remote_allowed(sid):    # again, right before the write
                                continue
                            with files_lock(self.home) as free:         # `cls` is from the start of the pass
                                if not free or not self._files_open(pid):
                                    break                               # revoked or switched off since, or being so
                                done = store.write(t, pid, key, server, sid, doc, seal)
                                if done != "same" and not self._files_open(pid):
                                    # closed while it was written, by someone who did not wait: it goes again
                                    if (self.mc_remote or (lambda: mc_remote_state(self.home)))()[0] is True:
                                        store.drop(parts, pid)
                                    store.keep_record()
                                    break
                            if done == "written":
                                if server == "away":
                                    self._wrote()
                                else:
                                    self.commits += 1
                except Exception as exc:                    # noqa: BLE001 -- the pass goes on
                    failed(exc)
        except Exception as exc:                            # noqa: BLE001
            failed(exc)
        finally:
            try:
                self.sfiles_sig = self._sf_sig()            # the record as this relay's own last call left it
            except Exception:                               # noqa: BLE001
                pass

    def _files_open(self, pid):
        return files_open(self.home, pid, self.mc_remote, self.clock)

    def _close_files(self):
        """The relay stops for good (switched off, locked out, no phone left): the session files go with it. With
        mc_remote off nothing may reach a server, so they stay on the record and `clear-files` names them."""
        if getattr(self, "revoked_left", None):             # the last chance in this process for a revoked phone's files
            self._drop_revoked(self.transport or self.used, ())
        try:
            if session_files_left(self.home) == 0:
                return
            ok = (self.mc_remote or (lambda: mc_remote_state(self.home)))()[0] is True
            left = clear_session_files(self.home, (self.transport or self.used or _transport_or_none(self.home))
                                       if ok else None, self.clock)
            self._audit("session-files-closed", reason=left_words(left) or "every session file was deleted")
        except Exception as exc:                            # noqa: BLE001 -- the relay stops all the same
            self._audit("session-files-error", reason=type(exc).__name__)

    def _page_shown(self, pid):
        """This pairing's page is shown: its last accepted hello is younger than PAGE_SHOWN_SECONDS and no
        presence came from it since."""
        at = self.shown.get(pid)
        return at is not None and self.clock() - at < PAGE_SHOWN_SECONDS

    def _do_push(self, body):
        """This phone's Web Push subscription (all three empty: turn it off). Only a browser push service is
        accepted (gt_phone_push.endpoint_ok); a new one is answered with one test alert. No authority."""
        import gt_phone_push
        pid = (self.cur or {}).get("pid") or ""
        folder = relay_dir(self.home)
        parts = (body["endpoint"], body["p256dh"], body["auth"])
        self.urgent_sig = None
        if parts == ("", "", ""):
            gt_phone_push.forget(folder, pid)
            return "alerts off"
        subscription = gt_phone_push.check_subscription(*parts)
        if subscription is None:
            raise Refused("that is not a browser push subscription this Mac accepts", code="shape")
        gt_phone_push.save(folder, pid, subscription)
        self._push_later(pid, "test")
        return "alerts on"

    def _push_wanted(self, kind):
        key = PUSH_SETTING.get(kind)
        if key is None:
            return True
        try:                                                # this home's stored choice, read fresh each push
            with open(os.path.join(self.home, ".claude", "vault-config.json"), encoding="utf-8") as fh:
                value = json.load(fh).get("phone_push_" + key)
        except Exception:                                   # noqa: BLE001 -- unreadable: the shipped default
            value = None
        return value != "off" if value in ("on", "off") else key not in PUSH_OFF_BY_DEFAULT

    def _notice_words(self):
        """The waiting notifications with their words, for a push only; the feed never carries them."""
        try:
            gn = _core_module(self.home, "gt_notify")
            return [{"label": gn.TYPE_LABEL.get(i.get("type")), "message": i.get("message")}
                    for i in gn.pending(self.home)] if gn else []
        except Exception:                                   # noqa: BLE001
            return []

    def _push_later(self, pid, kind, info=None):
        """Sent off the poll thread: a slow push service never delays the feed."""
        if kind == "needs-you":
            self.alert_at = self.clock()                    # the answer may come soon: next_wait reads faster

        def run():
            try:
                import gt_phone_push
                self.last_push_info = info
                if self.push_send:
                    result = self.push_send(relay_dir(self.home), pid, kind)
                else:
                    result = gt_phone_push.send(relay_dir(self.home), pid, kind, info=info)
                if result not in ("sent", "none"):
                    self._audit("push", type="push", id=kind, pair=pid, reason=str(result))
            except Exception:                               # noqa: BLE001 -- a push never costs the relay
                pass
        threading.Thread(target=run, daemon=True).start()

    def _push(self, out):
        """The feed's `push` block, and one push for the newest alert this phone has not been pushed. The first
        look after a start only notes where the alerts stand, so nothing old is sent again."""
        pid = (self.cur or {}).get("pid") or ""
        try:
            import gt_phone_push
            folder = relay_dir(self.home)
            on = gt_phone_push.load(folder, pid) is not None
            out["push"] = {"key": gt_phone_push.public_key(folder), "on": on}
        except Exception:                                   # noqa: BLE001
            return
        alerts = out.get("alerts") or []
        top = max([a["id"] for a in alerts], default=0)
        seen = self.pushed.get(pid)
        if on and seen is not None and top > seen:
            for alert in sorted((a for a in alerts if a["id"] > seen), key=lambda a: a["id"], reverse=True):
                kind = push_kind(alert, out.get("pending"), self._notices)
                if not self._push_wanted(kind):
                    continue                                # the owner's setting for this kind is off
                if kind == "reply" and self._page_shown(pid):
                    return                                  # J8: held; pushed[pid] stays, so a later look sends it
                self.pushed[pid] = max(top, seen or 0)
                self._push_later(pid, kind, push_info(alert, out, self._notice_words()))
                return
        self.pushed[pid] = max(top, seen or 0)

    def _do_mac_run(self, body):
        """Journal and queue a command for review at the Mac. Never launch it or send it as a prompt."""
        sid = self._session(body)
        text = body["text"]
        if not isinstance(text, str) or not 1 <= len(text) <= 2000 or not text.isprintable():
            raise Refused("a Mac command must be one printable line of at most 2,000 characters", code="shape")
        shapes = _core_module(self.home, "gt_secret_shapes")
        try:
            if shapes is None or not callable(shapes.secret_findings):
                raise ValueError("scanner unavailable")
            bare = "".join(c for c in text if unicodedata.category(c) not in ("Cf", "Co", "Cs", "Cn"))
            if any(shapes.secret_findings(s) for s in
                   {text, bare, unicodedata.normalize("NFKC", bare)}):
                raise Refused("a Mac command cannot contain a credential", code="credential")
        except Refused:
            raise
        except Exception:
            raise Refused("the credential scanner is unavailable: nothing was queued", code="scanner")
        if self._bridge_locked():
            raise Refused("this Mac's bridge is locked: nothing was queued", code="locked")
        integrity = getattr(self, "integrity", None)
        if integrity is None:
            integrity = _core_module(self.home, "gt_integrity")
        if integrity is not None:
            try:
                state = integrity.trip_state(self.home)
                if not isinstance(state, dict) or state.get("state") in ("TRIPPED", "UPDATING"):
                    raise Refused("gt is held: nothing was queued", code="held")
            except Refused:
                raise
            except Exception:
                raise Refused("gt's integrity state could not be read: nothing was queued", code="held")
        pid = body["pair"]
        with _mac_run_locked(self.home):
            now = int(self.clock())
            paired = clients(load_config(self.home))
            client = paired.get(pid)
            if client is None or client_expired(client, now) or "dispatch" not in client.get("scopes", ()):
                raise Refused("this phone cannot queue a command", code="scope")
            rows = _mac_run_current(_mac_run_rows(self.home), now)
            if len(rows) >= MAC_RUN_MAX:
                raise Refused("five commands already wait at the Mac", code="queue-full")
            j = self._journal(body, sid, text, ["gt-phone", "mac-run", "session=" + sid],
                              "phone-request:" + str(body["id"]))
            try:
                _mac_run_save(self.home, rows + [{"id": body["id"], "at": now, "pair": pid,
                                                   "session": sid, "text": text}])
            except BaseException:
                self._journal_end(j, "failed", "the Mac command was not queued")
                raise
            self._journal_end(j, "ok", "queued for review at the Mac; nothing was run")
        return "queued for review at the Mac"

    def _do_note(self, body):
        """A note for a terminal session, shown to it at its next prompt as a message, never an instruction."""
        import gt_phone_terminal
        why = gt_phone_terminal.queue_note(self.home, body["session"], body["text"], now=self.clock())
        if why:
            raise Refused(why, code="no-session")
        self.urgent_sig = None
        return "note queued: it shows at the next prompt typed in that terminal"

    def _do_focus(self, body):
        """Which live session this phone looks at (its feed's `session`, events and composer). No authority: every prompt and
        answer still names its own session and is checked against the live list."""
        sid = body["session"]
        if not isinstance(sid, str) or not SID_RE.match(sid):
            raise Refused("bad session id", code="shape")
        if sid not in self.console.live_ids():
            raise Refused("that session is not live or not open to the phone", code="no-session")
        pid = (self.cur or {}).get("pid") or ""
        self.focus[pid] = sid
        self.urgent_sig = None                              # the next feed goes out at once
        return "focused"

    def _do_rename(self, body):
        """Name a session (owner 2026-12-22). The label goes to the Mac console's own label store, the one the feed's
        `labels` (clean_labels) is read from, so the name shows on the Mac and the phone alike. An empty label clears it.
        Only a session open to the phone may be renamed; the label passes the same filter the feed applies."""
        sid, label = body["session"], body["label"]
        if not isinstance(sid, str) or not SID_RE.match(sid):
            raise Refused("bad session id", code="shape")
        if not isinstance(label, str) or len(label) > 200:
            raise Refused("a session name is text", code="shape")
        label = label.strip()
        if label and clean_labels({sid: label}).get(sid) != label:
            raise Refused("that name holds characters or a length a session name may not have", code="shape")
        if not self.console.remote_filter()(sid):
            raise Refused("that session is not open to the phone", code="no-session")
        setter = getattr(self.console, "set_label", None)
        if not callable(setter):
            raise Refused("renaming a session is not available on this Mac", code="policy")
        self._console_policy(setter, sid, label or None)
        self.cache.pop("extras", None)                      # the next feed reads the new name, not the cached one
        self.cache.pop("sessions", None)
        self.urgent_sig = None                              # the next feed goes out at once
        return "renamed" if label else "name cleared"

    def _focused(self, ids):
        """The session this client looks at: its choice while it is still live, else the newest."""
        want = self.focus.get(((self.cur or {}).get("pid")) or "")
        return want if want in ids else (ids[0] if ids else None)

    def _clean_prompt(self, text, first=False):
        """The rules every phone prompt passes, a first prompt included -> the text to send, or Refused.
        first: a `start`'s first prompt. A new session has no context to clear, compact or read, so there only a gt
        command may be a slash command (LOW-9)."""
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_PROMPT:
            raise Refused("a prompt is 1 to %d characters" % MAX_PROMPT, code="shape")
        if any((ord(c) < 32 and c not in "\n\t") or c == "\x7f" for c in text):
            raise Refused("a prompt may not hold control characters", code="shape")
        if strip_invisible_lead(text).startswith("/"):     # no invisible character may hide a slash from the test below
            text = strip_invisible_lead(text)
        text = gt_canonical(text, self._gtcmds_as_is())     # as cached: no lookup before the prompt is sent
        if text.lstrip().startswith("/") and not GT_COMMAND.match(text.lstrip()):
            # 10f: a short allowlist of Claude Code built-ins that only read or reset this session's own context.
            # /compact alone takes one line of arguments; the others take none. Everything else (and any multi-line
            # form) still runs only at the Mac, and the console may still answer use_terminal.
            import re as _re
            if first:
                raise Refused("a new session may start with a gt command (/gt:...); Claude Code's own slash commands "
                              "do not run as a first prompt", code="mac-only")
            if not _re.fullmatch(r"/(?:clear|context|cost|status|compact(?:[ \t][^\n\r]{0,500})?)", text.strip()):
                raise Refused("only gt commands (/gt:...) and /compact, /clear, /context, /cost, /status run from the "
                              "phone; Claude Code's other slash commands run at the Mac", code="mac-only")
        return text

    def _console_policy(self, fn, *args, **kw):
        """Run a SessionManager policy method; its own refusals (GuardError, LimitError, SessionError) become the
        phone's answer in the manager's words; anything else is the generic console refusal."""
        try:
            return fn(*args, **kw)
        except Exception as exc:                            # noqa: BLE001
            if type(exc).__name__ in ("GuardError", "LimitError", "SessionError", "ApprovalError", "ValueError"):
                raise Refused(str(exc)[:300], code="policy")
            raise

    def _do_start(self, body):
        """A new console session for this phone. The policy (the switch, the owner's lists, the folder, the limits, Ask
        mode, open to the phone) is SessionManager.phone_start; this checks the first prompt like any phone prompt,
        journals the start BEFORE it happens, and reports in the manager's words."""
        for k in ("model", "folder", "text"):
            if not isinstance(body[k], str):
                raise Refused("model, folder and text are text", code="shape")
        text = self._clean_prompt(body["text"], first=True)
        j = self._journal(body, "new", text, ["gt-phone", "start", "model=" + body["model"][:40]],
                          "phone-request:" + str(body["id"]))
        try:
            sid = self._console_policy(self.console.mgr.phone_start, body["model"], body["folder"], text)
        except BaseException:
            self._journal_end(j, "refused", "the console refused the start")
            raise
        finally:
            self._gtcmds_refresh()
        self._journal_end(j, "launched", "session started for the phone")
        self.prompts.append(self.clock())
        return "session started (%s)" % sid[:8]

    def _engine_answer(self, res):
        if res.get("needs_confirm"):
            raise Refused("confirm: %s. Send it again as a confirmation to go ahead." % res.get("plan", "this needs a confirmation"),
                          code="confirm")
        if not res.get("ok"):
            raise Refused(str(res.get("text", "refused"))[:300], code="engine")
        if res.get("engines"):
            return "; ".join("%s %s" % (e["engine"], "up" if e["up"] else "down") for e in res["engines"])[:300]
        return str(res.get("text", "done"))[:300]

    def _do_engine(self, body):
        text = body["text"]
        if not isinstance(text, str) or not text.strip() or len(text) > 500:
            raise Refused("an engine request is 1 to 500 characters", code="shape")
        j = self._journal(body, "engine", text, ["gt-phone", "engine", "text"], "phone-request:" + str(body["id"]))
        try:
            answer = self._engine_answer(self._console_policy(self.console.mgr.phone_engine, text=text))
        except BaseException:
            self._journal_end(j, "refused", "the engine request was not carried out")
            raise
        self._journal_end(j, "launched", str(answer)[:200])
        return answer

    def _do_engine_run(self, body):
        """The confirmation of a plan the phone was shown: the same fixed actions, the same table, confirmed."""
        if not isinstance(body["verb"], str) or not isinstance(body["engine"], str):
            raise Refused("verb and engine are text", code="shape")
        verb, engine = body["verb"], body["engine"]
        j = self._journal(body, "engine", "engine %s %s" % (verb[:40], engine[:40]), ["gt-phone", "engine", verb, engine],
                          "phone-request:" + str(body["id"]))
        try:
            answer = self._engine_answer(self._console_policy(
                self.console.mgr.phone_engine, request={"verb": verb, "engine": engine}, confirmed=True))
        except BaseException:
            self._journal_end(j, "refused", "the engine request was not carried out")
            raise
        self._journal_end(j, "launched", str(answer)[:200])
        return answer

    def _do_clear(self, body):
        # Clear context from the phone: exactly a phone prompt of "/clear", so every check, rate limit and
        # journal line is the prompt path's.
        return self._do_prompt(dict(body, text="/clear"))

    def _do_prompt(self, body):
        t0 = time.monotonic()
        sid = self._session(body)
        text = self._clean_prompt(body["text"])
        ok, why = self.console.in_ask(sid)
        if not ok:
            raise Refused(why, code="not-ask")
        if len(self._window(self.prompts, 3600)) >= PROMPTS_PER_HOUR:
            raise Refused("rate limit: %d phone prompts an hour" % PROMPTS_PER_HOUR, code="rate")
        try:
            import inspect
            tagged = "source" in inspect.signature(self.console.mgr.send).parameters
        except (TypeError, ValueError):
            tagged = False
        t1 = time.monotonic()
        self._steps(check=(t1 - t0) * 1000)
        j = self._journal(body, sid, text, ["gt-phone", "prompt", "session=" + sid], "phone-request:" + str(body["id"]))
        t2 = time.monotonic()
        self._steps(journal=(t2 - t1) * 1000)
        try:
            r = (self._console_policy(self.console.mgr.send, sid, text, source="phone")
                 if tagged else self._console_policy(self.console.mgr.send, sid, text))
        except BaseException:
            self._journal_end(j, "failed", "the console refused the prompt")
            raise
        finally:
            self._steps(send=(time.monotonic() - t2) * 1000)
            self._gtcmds_refresh()                          # after the hand-over, never before it
        if isinstance(r, dict) and r.get("use_terminal"):
            self._journal_end(j, "refused", "the command does not run in a page session")
            raise Refused("that command does not run in a page session", code="mac-only")
        self._journal_end(j, "launched", "prompt handed to the console session")
        self.prompts.append(self.clock())
        return "prompt sent"

    def _do_attach(self, body):
        """An image from the phone, handled like a prompt: same scope, ask-mode check, hourly cap, journal."""
        import base64
        import binascii
        sid = self._session(body)
        text = self._clean_prompt(body["text"]) if body.get("text") else ""
        mime, data = body["mime"], body["data"]
        if mime not in ATTACH_MIMES:
            raise Refused("only images (png, jpeg, gif, webp) can be sent from the phone", code="attach")
        if not isinstance(data, str) or len(data) > ATTACH_MAX_BYTES * 4 // 3 + 8:
            raise Refused("the attachment is too large: at most %d bytes" % ATTACH_MAX_BYTES, code="attach")
        try:
            raw = base64.b64decode(data, validate=True)
        except (binascii.Error, ValueError):
            raise Refused("the attachment is not valid base64", code="attach")
        if not raw or len(raw) > ATTACH_MAX_BYTES:
            raise Refused("the attachment is too large: at most %d bytes" % ATTACH_MAX_BYTES, code="attach")
        ok, why = self.console.in_ask(sid)
        if not ok:
            raise Refused(why, code="not-ask")
        if len(self._window(self.prompts, 3600)) >= PROMPTS_PER_HOUR:
            raise Refused("rate limit: %d phone prompts an hour" % PROMPTS_PER_HOUR, code="rate")
        j = self._journal(body, sid, text or "[image]", ["gt-phone", "attach", "session=" + sid],
                          "phone-request:" + str(body["id"]))
        try:
            r = self._console_policy(self.console.mgr.send, sid, text,
                                     images=[{"type": "image", "source": {"type": "base64", "media_type": mime,
                                                                          "data": data}}])
        except BaseException:
            self._journal_end(j, "failed", "the console refused the image")
            raise
        if isinstance(r, dict) and r.get("use_terminal"):
            self._journal_end(j, "refused", "the command does not run in a page session")
            raise Refused("that command does not run in a page session", code="mac-only")
        self._journal_end(j, "launched", "image handed to the console session")
        self.prompts.append(self.clock())
        return "image sent"

    def _decided(self, body, decision):
        """The console's decisions table: the same answer to the same request again -> "already ..." (mgr.decide is
        not called twice); the opposite answer -> refused. None when it was not decided from here."""
        sid, rid = body.get("session"), body.get("request_id")
        if not isinstance(sid, str) or not isinstance(rid, str):
            return None
        d = self._receipts().decision(sid, rid)
        if d is None:
            return None
        if d["decision"] != decision:
            raise Refused("that request was already %s from the phone; the opposite answer is refused"
                          % ("allowed" if d["decision"] == "allow" else "denied"), code="decided")
        if d.get("action_hash") != body.get("action_hash"):
            raise Refused("the action changed: hash mismatch", code="hash")
        return "already %s" % ("allowed" if decision == "allow" else "denied")

    def _record_decision(self, body, decision):
        try:
            self._receipts().decided(body["session"], body["request_id"], decision, body.get("action_hash"))
        except Exception:                                   # noqa: BLE001 -- the decision stands; idempotency is lost
            self._audit("error", reason="the decision could not be recorded")

    def _passkey_check(self, body, sid):
        """A fresh passkey assertion (user verified on the phone) over exactly this approval, or Refused. The count
        is saved before the approval is carried out."""
        chal = passkey_approve_challenge(body["pair"], body["session"], body["request_id"], body["action_hash"])
        self._passkey_verify(body, chal, "to approve from it", "nothing was allowed")

    def _passkey_verify(self, body, chal, purpose, nothing):
        """The shared passkey check (approve, accept_audit_cut, integrity_restore): this client's pinned passkey record,
        a WebAuthn assertion with UP and UV over exactly `chal` (each action's own domain-separated challenge), checked
        by gt_approval.verify_assertion; the sign count is saved before the action runs. Every failure, an exception
        included, is Refused (code passkey): fails closed."""
        try:
            cfg = load_config(self.home)
            client = (cfg.get("clients") or {}).get(body["pair"])
            record = (client or {}).get("passkey") if isinstance(client, dict) else None
        except Exception:                                    # noqa: BLE001 -- an unreadable config allows nothing
            raise Refused("the passkey check could not read this phone's record: %s" % nothing, code="passkey")
        if not isinstance(record, dict):
            raise Refused("this phone has no passkey: pair it again %s" % purpose, code="passkey")
        if body.get("passkey") is None:
            raise Refused("the request carries no passkey check (an older page): reload the phone page and try again; "
                          "%s" % nothing, code="passkey")
        try:
            res = _passkey_lib().verify_assertion(record, body["passkey"], {"challenge": chal}, int(self.clock()))
        except Exception as exc:                            # noqa: BLE001 -- the verifier absent or broken
            raise Refused("the passkey check could not run (%s): %s" % (type(exc).__name__, nothing), code="passkey")
        if not isinstance(res, dict) or res.get("ok") is not True:
            raise Refused("the passkey check failed (%s): %s" % ((res or {}).get("code") if isinstance(res, dict) else
                                                                 "no result", nothing), code="passkey")
        record["sign_count"] = max(record.get("sign_count", 0), res.get("sign_count") or 0)
        save_config(self.home, cfg)

    def _verifier_trusted(self, gi=None, st=None):
        """While gt is TRIPPED, the passkey verifier (gt_approval.py beside this file, inside a sealed root when
        installed) decides a phone request only when neither the latch's problems nor a fresh verify name it; when the
        state cannot be read while the latch is there, nothing is trusted. -> None, or Refused. core's REMOTE_REFUSED
        (design 27 T11) names the relay's own files; this adds its verifier on the relay's side."""
        try:
            gi = gi if gi is not None else self._integrity()
            if gi is None:
                if self._latch_there():
                    raise Refused("gt is TRIPPED and its integrity code cannot load, so the phone's passkey verifier is "
                                  "not trusted: do this at the Mac; nothing was changed", code="integrity")
                return None
            st = st if st is not None else gi.trip_state(self.home)
            if st.get("state") != "TRIPPED":
                return None
            probs = list(st.get("problems") or []) + list((gi.verify(self.home) or {}).get("trip") or [])
        except Refused:
            raise
        except Exception as exc:                            # noqa: BLE001 -- cannot tell: not trusted
            raise Refused("the passkey verifier's integrity could not be checked (%s): nothing was changed"
                          % type(exc).__name__, code="integrity")
        bad = [str(p).split(":", 1)[0] for p in probs if VERIFIER_RE.search(str(p).split(":", 1)[0])]
        if bad:
            raise Refused("refused: the problem set names the phone's passkey verifier (%s); restore that at the Mac "
                          "(gt_integrity.py restore, then clear); nothing was changed" % bad[0], code="at-mac")
        return None

    # ---- "Show it" (owner 2026-12-24): which pair opened which held request. In memory only, never a row or value.
    REVEALED_MAX = 200

    def _revealed(self):
        d = getattr(self, "revealed", None)                 # (pair id, request id) -> action_hash
        if not isinstance(d, dict):
            d = self.revealed = {}
        return d

    def _revealed_sent(self):
        s = getattr(self, "revealed_sent", None)            # (pair id, request id, action_hash) whose rows a feed carried
        if not isinstance(s, set):
            s = self.revealed_sent = set()
        return s

    def _revealed_key(self, card):
        """-> (pair id, request id, action_hash) when the pair being served revealed this very card, else None."""
        pid = (getattr(self, "cur", None) or {}).get("pid") or ""
        rid, h = card.get("request_id"), card.get("action_hash")
        if not pid or not isinstance(rid, str) or not isinstance(h, str) or not h:
            return None
        if self._revealed().get((pid, rid)) != h:
            return None
        return (pid, rid, h)

    def _revealed_here(self, sid, card):
        """"" = this pair did not reveal the card (or it is no longer eligible); "later" = revealed, its rows not yet
        in a feed; "shown" = revealed and sent."""
        key = self._revealed_key(card)
        rev = getattr(self.console, "may_reveal", None)
        if key is None or not callable(rev) or rev(sid, card) is not True:
            return ""
        return "shown" if key in self._revealed_sent() else "later"

    def _do_reveal(self, body):
        """"Show it": the phone asks to see a request the Mac held back as a suspected credential. Nothing is sent
        here: the rows follow in this pair's feed only. The ack and the audit carry no row and no value."""
        sid = self._session(body)
        card = self._card(sid, body)
        rev = getattr(self.console, "may_reveal", None)
        if not callable(rev) or rev(sid, card) is not True:
            raise Refused("this request is answered at the Mac", code="mac-only")
        rows = self.console.reveal_rows(sid, card)
        if rows is None:
            raise Refused("the Mac could not show this request: answer it at the Mac", code="mac-only")
        try:
            size = len(json.dumps(rows))
        except Exception:                                   # noqa: BLE001
            size = CARD_ROWS_MAX + 1
        if size > CARD_ROWS_MAX:
            raise Refused(TOO_LONG_WHY, code="mac-only")
        pid = (getattr(self, "cur", None) or {}).get("pid") or ""
        if not pid:
            raise Refused("this request is answered at the Mac", code="mac-only")
        seen, sent = self._revealed(), self._revealed_sent()
        key = (pid, body["request_id"])
        seen.pop(key, None)
        while len(seen) >= self.REVEALED_MAX:               # the oldest go first
            old = next(iter(seen))
            del seen[old]
            for k in [k for k in sent if k[:2] == old]:
                sent.discard(k)
        for k in [k for k in sent if k[:2] == key]:
            sent.discard(k)
        seen[key] = body["action_hash"]
        self._audit("reveal", pair=pid, request=body["request_id"])
        return "shown on this phone"

    def _do_approve(self, body):
        again = self._decided(body, "allow")
        if again:
            return again
        sid = self._session(body)
        card = self._card(sid, body)
        ok, why = self.console.phone_may_approve(sid, card)
        if not ok:
            opened = self._revealed_here(sid, card)         # only the pair that pressed "Show it" on this very action
            if not opened:
                raise Refused(why, code="mac-only")
            if opened != "shown":                           # revealed, but its rows were in no feed yet
                raise Refused(LATER_WHY, code="mac-only")
        unsent = getattr(self, "unsent", None)
        unsent = unsent.get((self.cur or {}).get("pid") or "") if isinstance(unsent, dict) else None
        if unsent and body["request_id"] in unsent:         # its rows were not in this phone's feed: not shown yet
            raise Refused(LATER_WHY, code="mac-only")
        self._passkey_check(body, sid)
        j = self._journal(body, sid, "phone allows %s: %s" % (card.get("tool") or "a tool request", card.get("summary") or ""),
                          ["gt-phone", "approve", str(card.get("tool") or "?"), "action_hash=" + body["action_hash"]],
                          "phone-request:%s approval:%s" % (body["id"], body["request_id"]))
        try:
            self.console.mgr.decide(sid, body["request_id"], True, by="phone", action_hash=body["action_hash"])
        except BaseException:
            self._journal_end(j, "failed", "the Mac did not take the approval")
            raise
        self._record_decision(body, "allow")
        self._journal_end(j, "launched", "approval given; the session carries the tool out")
        return "allowed %s" % (card.get("tool") or "the request")

    def _do_answer(self, body):
        """Answer a question Claude asked (AskUserQuestion): {question text: offered option or typed text of up to
        1000 characters, or a list for a multi-select}. The Mac validates the answers (gt_ui_session._answers)."""
        again = self._decided(body, "allow")
        if again:
            return again
        sid = self._session(body)
        card = self._card(sid, body)
        if card.get("kind") != "question":
            raise Refused("that request is not a question", code="shape")
        ok, why = self.console.phone_may_approve(sid, card)
        if not ok:
            raise Refused(why, code="mac-only")
        a = body["answers"]
        if not isinstance(a, dict) or not 0 < len(a) <= 10:
            raise Refused("answers are {question: option}", code="shape")
        clean = {}
        for q, v in a.items():
            vs = v if isinstance(v, list) else [v]
            if not isinstance(q, str) or len(q) > 1000 or not 0 < len(vs) <= 20 or \
                    any(not isinstance(x, str) or not x or len(x) > 1000 for x in vs):
                raise Refused("answers are {question: option}", code="shape")
            clean[q] = vs if isinstance(v, list) else v
        j = self._journal(body, sid, "phone answers %d question(s): %s" % (len(clean), card.get("summary") or ""),
                          ["gt-phone", "answer", str(card.get("tool") or "?"), "action_hash=" + body["action_hash"]],
                          "phone-request:%s approval:%s" % (body["id"], body["request_id"]))
        try:
            self.console.mgr.decide(sid, body["request_id"], True, by="phone", action_hash=body["action_hash"],
                                    answers=clean)
            self._record_decision(body, "allow")
            self._journal_end(j, "launched", "answers given; the session goes on")
        except Exception as exc:                            # noqa: BLE001 -- the Mac's own words, never a trace
            self._journal_end(j, "failed", "the Mac did not take the answer")
            raise Refused("the Mac did not take that answer: %s" % str(exc)[:200], code="refused")
        return "answered %d question(s)" % len(clean)

    def _do_deny(self, body):
        again = self._decided(body, "deny")
        if again:
            return again
        sid = self._session(body)
        self._card(sid, body)
        self.console.mgr.decide(sid, body["request_id"], False, by="phone", reason="denied from the phone",
                                action_hash=body["action_hash"])
        self._record_decision(body, "deny")
        return "denied"

    def _anchor(self):
        if self.anchor is None:
            self.anchor = anchor_module(self.home)
        if self.anchor is None:
            raise Refused("gt core's gt_anchor.py is not in its hooks folder: no run window here", code="mac-only")
        return self.anchor

    def _do_window_close(self, body):
        """Close the run window (scope approve). It only takes away: gt_anchor.close("owner"), no presence. The
        window is the RELAY's home's (review L3), never the process's $HOME."""
        try:
            closed = self._anchor().close("owner", h=self.home)
        except Refused:
            raise
        except Exception as exc:                            # noqa: BLE001 -- gt_anchor's own refusal, by its type
            raise Refused("the run window could not be closed (%s)" % type(exc).__name__, code="anchor")
        finally:
            self.cache.pop("mc", None)
        return "run window closed; workers are stopped" if closed else "no run window was open"

    def _mc_block(self):
        """The run window for the feed: status only (open, end, runs and dollars against the caps); never mail,
        names or text. Unknown or no gt core: {"open": false, "known": false}."""
        def read():
            A = self._anchor()
            w = A.read_window(h=self.home)                  # the relay's home, never $HOME (review L3)
            ok = A.why_not_ok(w) is None
            out = {"known": True, "open": ok}
            if A.window_shape_ok(w):
                sl = A.read_slots(w["window_id"], h=self.home) or {}
                caps = w["caps"]
                out.update(ends_at=int(w["ends_at"]), runs_used=int(sl.get("runs_used") or 0), runs=int(caps["runs"]),
                           usd_spent=round(float(sl.get("usd_spent") or 0), 2), usd=float(caps["usd"]))
            return out
        return self._cached("mc", MC_CACHE, read) or {"known": False, "open": False}

    def _do_stop(self, body):
        sid = self._session(body)
        self.console.mgr.stop(sid, reason="stopped from the phone")
        return "session stopped"

    def _do_interrupt(self, body):
        sid = self._session(body)
        self.console.mgr.interrupt(sid)
        return "interrupted"

    def _do_setting(self, body):
        """One of the two console defaults in PHONE_SETTABLE, to one of its values; everything else is Mac only."""
        key, value = body["key"], body["value"]
        was = write_phone_setting(self.home, key, value)
        return "%s set to %s (was %s)" % (key, value, was or "default")

    def _session_mode(self, session_id):
        """10c: the session's current console permission mode, read from the Mac's session manager."""
        reader = getattr(getattr(self, "mgr", None), "mode_state", None)
        if not callable(reader):
            raise Refused("switching the permission mode is not available: do it at the Mac", code="unavailable")
        try:
            state = reader(session_id)
        except Exception:
            raise Refused("switching the permission mode is not available: do it at the Mac", code="unavailable")
        return state.get("mode") if isinstance(state, dict) else None

    def _set_session_mode(self, session_id, mode):
        """10c: set the session's permission mode through the Mac's session manager, named as the phone."""
        setter = getattr(getattr(self, "mgr", None), "set_mode", None)
        if not callable(setter):
            raise Refused("switching the permission mode is not available: do it at the Mac", code="unavailable")
        try:
            setter(session_id, mode, "the phone")
        except Exception:
            raise Refused("switching the permission mode is not available: do it at the Mac", code="unavailable")

    def _do_permission_mode(self, body):
        """Switch a session's permission mode from the phone, tightening only: the target must be a phone-allowed
        mode and strictly stricter than the current one. Anything else (loosening, same mode, unknown mode, a
        relay that cannot read or set the mode) is refused and moves nothing."""
        new = body["mode"]
        if not isinstance(new, str) or new not in PHONE_MODE_TARGETS:
            raise Refused("the phone can only switch to: %s" % ", ".join(PHONE_MODE_TARGETS), code="shape")
        reader, setter = getattr(self, "_session_mode", None), getattr(self, "_set_session_mode", None)
        if not callable(reader) or not callable(setter):
            raise Refused("switching the permission mode is not available: do it at the Mac", code="unavailable")
        cur = reader(body["session"])
        if cur not in PHONE_MODE_RANK or PHONE_MODE_RANK[new] >= PHONE_MODE_RANK[cur]:
            raise Refused("the phone can only make permissions stricter: loosen at the Mac", code="loosen")
        setter(body["session"], new)
        return "permission mode %s (was %s)" % (new, cur)

    def _do_model_set(self, body):
        """10e: change the model and/or effort of a running session. Either field may be empty (left as is), not both.
        Shape-checked here; the change itself goes through the session hook of the Mac side, which refuses unknown
        sessions. Fails closed when no hook is installed."""
        model, effort = body["model"], body["effort"]
        if not isinstance(model, str) or not isinstance(effort, str) or not isinstance(body["session"], str):
            raise Refused("model, effort and session are text", code="shape")
        if not model and not effort:
            raise Refused("name a model or an effort", code="shape")
        if model and not MODEL_ID_RE.match(model):
            raise Refused("that is not a model id", code="shape")
        if effort and effort not in EFFORT_LEVELS:
            raise Refused("effort is one of: " + ", ".join(EFFORT_LEVELS), code="shape")
        hook = getattr(self, "set_session_model", None)
        if hook is None:
            raise Refused("changing model or effort is not available on this Mac", code="unsupported")
        hook(body["session"], model or None, effort or None)
        return "model %s, effort %s" % (model or "unchanged", effort or "unchanged")

    def set_session_model(self, sid, model, effort):
        """10e, second half: the hook _do_model_set calls. Only a session open to the phone; the model change goes
        through SessionManager.set_model (its refusals become the phone's answer). Effort cannot change on a running
        session, so a request naming one is refused whole and nothing changes. An override set on the object wins."""
        if not self.console.remote_filter()(sid):
            raise Refused("that session is not open to the phone", code="no-session")
        if effort:
            raise Refused("effort cannot be changed on a running session", code="unsupported")
        setter = getattr(self.console.mgr, "set_model", None)
        if not callable(setter):
            raise Refused("changing the model is not available on this Mac", code="unsupported")
        return self._console_policy(setter, sid, model, "phone")

    def _do_accept_audit_cut(self, body):
        """Accept a cut of gt's command journal (gt_exec_audit) from the phone: the one presence-gated gt action that
        has a remote route (owner, 2026-11-14: as much as possible without a person at the Mac; a cut journal must be
        clearable from the phone). By the time this runs, _open has opened the file with K and verified the paired
        phone's ECDSA signature over the exact body, and _handle has checked replay (the id is used once), the time
        window and the request rate. The authority is that signature, checked here in this process, and nothing in the
        journal: a journal record proves nothing (any process running as this user could write one with begin("phone",
        ...)). The phone names the head it was shown (count, head), so its approval blesses that journal and no later
        cut. Then gt_exec_audit.accept_cut(method "signed", expect=(count, head)) checks again, in order: the chain is
        intact, there is a cut to accept, the head is exactly that one now, and (under the journal's lock) the begin
        record follows it directly. Fails closed: any error moves nothing.
        Owner 2026-11-26: a fresh passkey assertion (user verified on the phone) over passkey_cut_challenge(pair,
        request id, count, head) is checked first, after the hourly cap has counted the try; while gt is TRIPPED only
        when the verifier itself is not among the problems (_verifier_trusted)."""
        if len(self._window(self.cut_tries, 3600)) >= CUT_ACCEPTS_PER_HOUR:
            raise Refused("rate limit: %d journal-cut accepts an hour" % CUT_ACCEPTS_PER_HOUR, code="rate")
        self.cut_tries.append(self.clock())
        n, head = body["count"], body["head"]
        if isinstance(n, bool) or not isinstance(n, int) or not 0 <= n < 2 ** 53 or not isinstance(head, str) \
                or not HASH_RE.match(head):
            raise Refused("count is the journal's record count and head its newest record's SHA-256", code="shape")
        if (n, head) in self.cut_accepted:
            raise Refused("that journal head was already accepted", code="replay")
        self._verifier_trusted()
        self._passkey_verify(body, passkey_cut_challenge(body["pair"], body["id"], n, head),
                             "to accept a journal cut from it", "nothing was changed")
        A = self._exec_audit()
        try:
            pub = self._pub()
            fp = fingerprint(pub)[:12]
            pid = str(body.get("pair"))[:16]
            rep = A.verify_report()
            if not rep.get("ok"):
                raise Refused("the journal's chain is broken, so a cut cannot be accepted (look at the Mac: "
                              "gt_exec_audit.py verify); nothing was changed", code="chain")
            ok, _why = A.check_anchor()
            if ok:
                raise Refused("the journal holds its anchor: there is no cut to accept", code="no-cut")
            if tuple(A.chain_head()) != (n, head):
                raise Refused("the journal moved on since the phone read it: refresh and look again; nothing was "
                              "changed", code="stale")
            got_n, got_h, aid = A.accept_cut(
                "signed", "paired phone " + fp, {"origin": "phone", "token_id": fp, "host": "phone-relay pair " + pid},
                reason="phone request %s: accept the cut journal at %d records, head %s" % (body["id"], n, head[:16]),
                expect=(n, head), surface="phone")
        except Refused:
            raise
        except Exception as exc:                            # noqa: BLE001 -- AuditUnavailable, AuditRefused, anything
            why = str(exc) if isinstance(exc, getattr(A, "AuditUnavailable", ())) else type(exc).__name__
            raise Refused("the journal was not re-anchored: %s" % why[:200], code="audit")
        finally:
            self.cache.pop("journal", None)                 # the feed reads the journal again at once
        self.cut_accepted.add((n, head))
        return "journal re-anchored at %d records (journaled %s)" % (got_n, aid)

    # -- gt's integrity (design 27): the held gate, the phone restore (T11) and the feed block
    def _integrity(self):
        """gt core's gt_integrity, or None when it cannot load (absent or broken: the callers then fail closed)."""
        if self.integrity_module is not None:
            return self.integrity_module
        try:
            try:
                import gt_integrity as m
            except ImportError:                              # not on this process's path: gt's installed hooks folder
                import importlib.util
                p = os.path.join(self.home, ".claude", "golden-thread", "hooks", "gt_integrity.py")
                if not os.path.isfile(p):
                    raise ImportError(p)
                spec = importlib.util.spec_from_file_location("gt_integrity", p)
                m = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(m)
        except Exception:                                    # noqa: BLE001 -- absent or broken
            return None
        self.integrity_module = m
        return m

    def _latch_there(self):
        try:
            return os.path.lexists(os.path.join(self.home, ".claude", "golden-thread", "integrity-tripped.json"))
        except Exception:                                    # noqa: BLE001 -- cannot tell: held
            return True

    def _held_state(self):
        """-> ("TRIPPED" | "UPDATING" | None, gt_integrity.trip_state() or None), read fresh for every request. When
        core's integrity code cannot load or raises, never fail open: a bare stat of the trip latch, held if it is there
        (review C1, as every other surface does)."""
        gi = self._integrity()
        if gi is not None:
            try:
                st = gi.trip_state(self.home)
                return (st["state"] if st.get("state") in ("TRIPPED", "UPDATING") else None), st
            except Exception:                                # noqa: BLE001 -- the latch decides
                pass
        return ("TRIPPED" if self._latch_there() else None), None

    @staticmethod
    def _held_words(held, st):
        if held == "UPDATING":
            return ("gt is being updated (an install holds it): from the phone only hello, view, stop, interrupt and a "
                    "journal-cut accept until it finishes")
        tid = (st or {}).get("trip_id") or "?"
        return ("gt is TRIPPED (trip %s): its installed code does not match the sealed record, so from the phone only "
                "hello, view, stop, interrupt, a journal-cut accept and Restore run until the trip is cleared" % tid)

    def _do_integrity_restore(self, body):
        """T11: put the sealed bytes back and clear the trip, from the paired phone. By the time this runs, _open has
        opened the file with K and verified the paired phone's ECDSA signature over the exact body, and _handle has
        checked replay (the id is used once), the time window, the request rate and that gt is TRIPPED. That signature,
        checked here in this process, is the authority, never a file or a journal record. The phone names the trip id
        and the record digest it was shown, so its approval clears that trip and no later one. gt_integrity.remote_restore
        then checks again (the trip id is current, the digest is the record's, a fresh verify adds no relay or core
        integrity file to the problems), restores all or nothing from local copies of the record's bytes, verifies clean,
        journals the clear (method signed, the key's 12-hex fingerprint) and removes the latch. Fails closed: when core's
        integrity code cannot load, nothing is restored from here.
        Owner 2026-11-26: before remote_restore, a fresh passkey assertion (user verified on the phone) over
        passkey_restore_challenge(pair, request id, trip_id, digest), after the trip id and digest are found current and
        only when neither the latch nor a fresh verify names the verifier itself (_verifier_trusted): an altered
        gt_approval.py never decides a restore; that one is restored at the Mac."""
        tries = self._restore_tries()
        if len(tries) >= RESTORES_PER_HOUR:
            raise Refused("rate limit: %d integrity restores an hour" % RESTORES_PER_HOUR, code="rate")
        self._save_restore_tries(tries + [self.clock()])
        tid, dig = body["trip_id"], body["digest"]
        if not isinstance(tid, str) or not PAIR_ID_RE.match(tid) or not isinstance(dig, str) or not HASH_RE.match(dig):
            raise Refused("trip_id is the trip's 16 hex and digest the sealed record's SHA-256", code="shape")
        gi = self._integrity()
        if gi is None:
            raise Refused("gt's integrity code cannot load on the Mac, so nothing is restored from the phone: restore at "
                          "the Mac", code="integrity")
        try:
            st = gi.trip_state(self.home)
            if st.get("state") != "TRIPPED":
                raise Refused("gt is not tripped (%s): nothing to restore; nothing was changed" % st.get("state"),
                              code="not-tripped")
            if tid != st.get("trip_id") or dig != st.get("digest"):
                raise Refused("the trip or the record moved on since the phone read it: refresh and look again; nothing "
                              "was changed", code="stale")
            self._verifier_trusted(gi, st)
            self._passkey_verify(body, passkey_restore_challenge(body["pair"], body["id"], tid, dig),
                                 "to restore from it", "nothing was restored")
            pub = self._pub()
            ok, msg = gi.remote_restore(self.home, tid, dig, approver=fingerprint(pub)[:12])
        except Refused:
            raise
        except Exception as exc:                            # noqa: BLE001 -- the restore's own failure, by its type only
            raise Refused("nothing was restored: %s" % type(exc).__name__, code="integrity")
        finally:
            self.cache.pop("integrity", None)               # the feed reads the state again at once
        if not ok:
            raise Refused(_plain(msg), code="at-mac" if "at the Mac" in str(msg) and "relay" in str(msg) else "refused")
        return _plain(msg)

    # The restore times (RESTORES_PER_HOUR) live in restores.json beside seen.json (mode 600, atomic write, times older
    # than an hour pruned), so a relay restart does not open a fresh hour (review L2). The rule for a damaged or unsafe
    # file (not JSON, not a list of times, a link, readable by others): audit it, then count the limit as reached NOW
    # (the file is rewritten so), so it fails toward refusing and clears itself an hour later. A missing file is no tries.
    def _restore_tries(self):
        path, now = _path(self.home, "restores.json"), self.clock()
        try:
            raw = _read_private(path, 4096)
            v = [] if raw is None else json.loads(raw.decode("utf-8"))
            if not isinstance(v, list) or not all(isinstance(t, (int, float)) and not isinstance(t, bool) for t in v):
                raise ValueError("not a list of times")
        except (Refused, ValueError, UnicodeDecodeError, OSError) as exc:
            self._audit("restore-limit", reason="restores.json was damaged or unsafe (%s): the limit counts as reached "
                                                "for an hour" % (str(exc)[:80] or type(exc).__name__))
            self._save_restore_tries([now] * RESTORES_PER_HOUR)
            raise Refused("rate limit: the Mac's record of phone restores was damaged, so the limit counts as reached "
                          "for an hour; nothing was changed", code="rate")
        return [t for t in v if now - 3600 < t <= now + MAX_SKEW]

    def _save_restore_tries(self, tries):
        now = self.clock()
        _write_private(_path(self.home, "restores.json"),
                       json.dumps([t for t in tries if t > now - 3600][-RESTORES_PER_HOUR * 4:]))

    def _integrity_state(self):
        """The feed's `integrity` block: gt_integrity.feed_block() (state, record mode, file count, trip id, record
        digest: none of them a secret) plus `restorable` (TRIPPED and the problem set names no relay or core integrity
        file, so a phone restore may clear it; whether every file has a local copy is known only when it runs), up to 4
        problems as plain text and their count, and `why` when it is not restorable. Read at most every INTEGRITY_CACHE
        seconds. When core's integrity code cannot load: only the bare latch stat, never restorable from here."""
        def read():
            gi = self._integrity()
            if gi is None:
                raise RuntimeError("no gt_integrity")
            b = dict(gi.feed_block(self.home))
            probs = list(gi.trip_state(self.home).get("problems") or []) if b.get("state") == "TRIPPED" else []
            why = gi.remote_restore_refusal(probs) if b.get("state") == "TRIPPED" else None
            b.update(available=True, restorable=b.get("state") == "TRIPPED" and not why,
                     problems=[_plain(x) for x in probs[:4]], problems_n=len(probs))
            if why:
                b["why"] = _plain(why)
            return b
        v = self._cached("integrity", INTEGRITY_CACHE, read)
        if v is None:
            v = {"available": False, "state": "TRIPPED" if self._latch_there() else "UNKNOWN", "restorable": False}
        return v

    def _quickask_config(self) -> bool:
        """
        Return True if the quick‑ask feature is enabled in the user’s vault‑config.json.
        The file is looked for under ``self.home`` (or the user’s home directory if
        ``self.home`` is falsy) at ``.claude/vault-config.json``.
        """
        try:
            base = self.home or os.path.expanduser("~")
            cfg_path = os.path.join(base, ".claude", "vault-config.json")
            with open(cfg_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return (
                    data.get("ui_claude_requests", "on") == "on"
                    and data.get("console_quick_ask") != "off"
                )
            return False
        except (OSError, ValueError):
            return False

    def _do_quickask(self, body) -> str:
        """
        Validate a quick‑ask request, start the background worker and return a short
        acknowledgement string.  All validation steps follow the specification
        given in the prompt.
        """
        # 1. feature toggle
        if not self._quickask_config():
            raise Refused("Quick Ask is turned off on the Mac", code="off")

        # 2. shape check
        engine = body.get("engine")
        text = body.get("text")
        if not isinstance(engine, str) or not isinstance(text, str):
            raise Refused("engine and text are text", code="shape")

        # 3. allowed engine prefixes
        if not (engine.startswith("local:") or engine.startswith("claude:")):
            raise Refused(
                "hosted engines are asked at the Mac: pick a local or Claude engine",
                code="mac-only",
            )

        # 4. the console's gt_quick_ask (attach's quick_ask) and the question
        QA = self.quick_ask
        if QA is None:
            raise Refused("gt core on this Mac has no Quick Ask", code="mac-only")
        try:
            QA.validate_question(text)
        except ValueError as exc:
            raise Refused(str(exc), code="shape")

        # 5. rate‑limit
        if len(self._window(self.quickask_times, 3600)) >= QUICKASKS_PER_HOUR:
            raise Refused("rate limit: %d quick asks an hour" % QUICKASKS_PER_HOUR, code="rate")

        # 6. engine availability
        try:
            available = {e["id"] for e in QA.engines(self.home, hosted=False)}
        except Exception:
            raise Refused("that engine is not available now", code="gone")
        if engine not in available:
            raise Refused("that engine is not available now", code="gone")

        # 7. ensure only one quick‑ask runs at a time
        if not self.quickask_busy.acquire(blocking=False):
            raise Refused("a quick ask is still running", code="busy")

        # 8. set up journal, state and background thread
        try:
            journal_handle = self._journal(body, "", text, ["quickask", engine], body["id"])
            self.quickask_times.append(self.clock())
            state = {
                "id": body["id"],
                "engine": engine,
                "state": "running",
                "answer": "",
                "at": int(self.clock()),
            }
            self.quickask_state = state

            def _worker():
                status = "failed"
                try:
                    out = QA.ask(engine, text, self.home)
                    answer = QA.scrub_text(out["answer"], QUICKASK_ANSWER_CAP)
                    state["answer"] = answer
                    state["state"] = "done"
                    status = "ok"
                except ValueError as exc:
                    state["answer"] = QA.scrub_text(str(exc), QUICKASK_ANSWER_CAP)
                    state["state"] = "failed"
                    status = "failed"
                except Exception as exc:
                    state["answer"] = f"Quick Ask failed ({type(exc).__name__})"
                    state["state"] = "failed"
                    status = "failed"
                finally:
                    state["at"] = int(self.clock())
                    self._journal_end(journal_handle, status)
                    self.quickask_busy.release()

            threading.Thread(target=_worker, daemon=True).start()
            return "asked: the answer shows below"
        except Exception:
            # make sure the lock is not left held if anything fails before the thread starts
            self.quickask_busy.release()
            raise

    def _quickask_feed(self, now):
        """This phone's `quickask` block: None unless it may send one (dispatch) and Quick Ask is on. The engines are
        the local and Claude ones only; the last question's answer stays QUICKASK_TTL."""
        if "quickask" not in self._client_types() or not self._quickask_config():
            return None

        def rows():
            QA = self.quick_ask
            return [{"id": str(r["id"])[:80], "label": str(r.get("label"))[:60], "cost": str(r.get("cost_note"))[:60]}
                    for r in (QA.engines(self.home, hosted=False) if QA else [])][:20]
        last = self.quickask_state
        if last and last["state"] != "running" and now - last["at"] > QUICKASK_TTL:
            self.quickask_state = last = None
        return {"engines": self._cached("quickask-engines", 120, rows) or [], "last": dict(last) if last else None}

    # -- the shared look (`look` scope)
    def _look_open(self):
        """The look callbacks run only with a store handed over and gt's installed code read, now, as not tripped
        and not being updated. Anything that cannot be told closes them."""
        gi = self._integrity()
        if self.look is None or gi is None:
            return False
        try:
            return gi.trip_state(self.home).get("state") in ("CLEAN", "OFF")
        except Exception:                                   # noqa: BLE001 -- cannot tell: closed
            return False

    def _do_look_set(self, body):
        """Change the shared look. It calls the look writer and nothing else: never a setting, never an approval.
        The writer holds the allow list of key names and the value rules; this checks the shape and the sizes.
        No value is put in a message, the audit or a receipt."""
        pid = (self.cur or {}).get("pid") or ""
        now = self.clock()
        self.look_times[:] = [x for x in self.look_times if x[0] > now - 3600]
        mine = sum(1 for x in self.look_times if x[1] == pid)
        if mine >= LOOK_SETS_PER_HOUR or len(self.look_times) >= LOOK_SETS_PER_HOUR_ALL:
            raise Refused("rate limit: %d look changes an hour" % LOOK_SETS_PER_HOUR, code="rate")
        self.look_times.append((now, pid))
        if body["id"] in self.look_big:
            self.look_big.discard(body["id"])
            raise Refused("that look change is too large", code="shape")
        gen, base, patch = body["gen"], body["base"], body["set"]
        if not (isinstance(gen, str) and LOOK_GEN_RE.match(gen) and type(base) is int and 0 <= base < 2 ** 53
                and isinstance(patch, dict) and 0 < len(patch) <= 40
                and all(LOOK_KEY_RE.match(k) and k not in LOOK_NEVER and type(v) in (bool, int, float, str)
                        and not (type(v) is str and len(v) > 600) for k, v in patch.items())):
            raise Refused("that is not a look change", code="shape")
        if not self._look_open():
            raise Refused("the look cannot be changed from the phone on this Mac now", code="off")
        try:
            got = self.look[1](dict(patch), gen, base, "phone:" + pid)
        except ValueError as exc:
            if str(exc) == "stale":
                raise Refused("stale: the Mac's look moved on", code="stale")
            raise Refused("the Mac refused that look change", code="shape")
        except OSError:                                    # the store is held or cannot be read (its Unavailable)
            raise Refused("the look cannot be changed from the phone on this Mac now", code="off")
        out = {k: [n for n in got.get(k) or () if n in patch] for k in ("applied", "unchanged", "stale")}
        out.update(gen=str(got.get("gen"))[:16], rev=int(got.get("rev") or 0))
        return json.dumps(out, sort_keys=True, separators=(",", ":"))

    def _look_block(self):
        """The feed's `look` block for the pairing being served (it has the scope)."""
        if not self._look_open():
            return {"cap": 0}
        try:
            got = self.look[0]()
            gen, rev = got["gen"], got["rev"]
            shared = {k: v for k, v in got["shared"].items() if LOOK_KEY_RE.match(k) and k not in LOOK_NEVER
                      and type(v) in (bool, int, float, str)}
            if not (isinstance(gen, str) and LOOK_GEN_RE.match(gen) and type(rev) is int and 0 <= rev < 2 ** 53):
                return {"cap": 0}
            block = {"cap": 1, "gen": gen, "rev": rev, "shared": shared}
            return block if len(json.dumps(block)) <= LOOK_MAX else {"cap": 0}
        except Exception:                                   # noqa: BLE001 -- the look never costs the feed
            return {"cap": 0}

    def _do_view(self, body):
        """A read: one session's record (live or ended) into phone/out/view-<sid>.json. Nothing runs. A session closed
        to the phone (ui_session_remote per-session, not switched on at the Mac) is refused."""
        sid = body["session"]
        if not isinstance(sid, str) or not SID_RE.match(sid):
            raise Refused("bad session id", code="shape")
        if not self.console.remote_allowed(sid):
            raise Refused("that session is not open to the phone: switch it on at the Mac (/remote)", code="remote-off")
        if self.io is None:
            raise Refused("the relay is not polling", code="transport")
        t, key, pid = self.io
        try:
            r = self.console.mgr.events(sid)
        except Exception:                                   # noqa: BLE001 -- unknown or unreadable: refused
            raise Refused("no such session on the Mac", code="gone")
        last = int(r.get("last") or 0)
        after = body.get("after")
        if isinstance(after, bool) or not isinstance(after, int) or after < 0:
            raise Refused("after is the newest seq the phone holds (0 for all)", code="shape")
        cur = self.views.get(sid)
        if cur and cur.get("last") == last and cur.get("after") == after:
            cur["at"] = int(self.clock())
            return "view ready (unchanged)"
        if len(self._window(self.view_times, 3600)) >= VIEWS_PER_HOUR:
            raise Refused("rate limit: %d session views an hour" % VIEWS_PER_HOUR, code="rate")
        if not self._budget(True):
            raise Refused("the Mac is pacing its writes to GitHub: try again in a few minutes", code="rate")
        st, held, newest = self._sf_record(r, VIEW_EVENTS)
        cv = view_cursor(after, held, newest, sid in self.views or bool(cur))
        row = next((x for x in self._sessions() if x["session_id"] == sid), {"session_id": sid})
        doc = {"v": FEED_VERSION, "at": int(self.clock()), "session": row, "state": str(r.get("state"))[:20],
               "snapshot": cv["snapshot"], "reason": cv["reason"], "after": cv["after"], "newest": cv["newest"],
               "events": cv["events"], "truncated": cv["snapshot"] and (st.cut or cv["truncated"])}
        path = view_path(pid, sid)
        data = seal(key, "m2p", pid, path, json.dumps(doc, sort_keys=True).encode("utf-8"))
        try:
            try:
                self.view_shas[sid] = t.put(path, data, self.view_shas.get(sid), "gt phone relay: view")
            except TransportError as exc:
                if exc.rate:
                    raise
                got = t.get(path)
                self.view_shas[sid] = t.put(path, data, got[1] if got else None, "gt phone relay: view")
        except TransportError as exc:
            self._rate_hit(exc)
            raise Refused("the view could not be written (%s)" % exc, code="transport")
        self._wrote()
        self.view_times.append(self.clock())
        self.views[sid] = {"at": int(self.clock()), "n": len(cv["events"]), "last": last, "after": after,
                           "newest": cv["newest"]}
        self._prune(t, force=len(self.views) > VIEWS_KEPT)
        return "view ready"

    # -- pruning and compaction: the branch holds a few small files and, after a while, no history
    def _prune(self, t, force=False):
        now = self.clock()
        if not force and now - self.last_prune < PRUNE_EVERY:
            return 0
        self.last_prune = now
        keep = sorted((s for s, v in self.views.items() if now - v["at"] < VIEW_TTL),
                      key=lambda s: self.views[s]["at"], reverse=True)[:VIEWS_KEPT]
        for s in list(self.views):
            if s not in keep:
                self.views.pop(s)
        pid = (self.cur or {}).get("pid")
        if not pid:
            return 0
        try:
            entries = t.list_dir(out_dir(pid))
        except TransportError as exc:
            self._rate_hit(exc)
            return 0
        n = 0
        for name, sha, _ in entries:
            m = VIEW_RE.match(name)
            if m and m.group(1) not in keep:
                try:
                    t.delete("%s/%s" % (out_dir(pid), name), sha, "gt phone relay: prune")
                    self._wrote()
                    self.view_shas.pop(m.group(1), None)
                    n += 1
                except TransportError as exc:
                    self._rate_hit(exc)
                    break
        if n:
            self._audit("pruned", reason="%d old view file(s) removed" % n)
        return n

    def _maybe_compact(self, t, inbox_empty):
        now = self.clock()
        fn = getattr(t, "compact", None)
        if not callable(fn) or not inbox_empty or self.commits < COMPACT_AFTER or now - self.last_compact < COMPACT_GAP:
            return False
        try:
            done = fn("gt phone relay: compacted (history dropped)")
        except TransportError as exc:
            self._rate_hit(exc)
            self._audit("transport", reason="compaction: %s" % exc)
            return False
        if done:
            self._audit("compacted", reason="the branch's %d commits were folded into one" % self.commits)
            self.commits, self.last_compact = 0, int(now)
            self._runtime()
        return bool(done)

    # -- phone GT Live data: carry, pace, withdraw. The relay never parses or changes live content.
    def _live_error(self, exc):
        """Audited by the exception's type only, once until another type shows."""
        name = type(exc).__name__
        if name != self.live_failed:
            self.live_failed = name
            self._audit("live-error", reason=name)

    def _live_why(self, client, held, locked):
        """The policy, checked before every seal: None, or why this pairing may be sent no content."""
        if self.live is None:
            return "unavailable"
        cfg = vault_config(self.home)
        if cfg.get("phone_live") != "on" or cfg.get("phone_terminal_sessions") != "on":
            return "setting"
        scopes = client.get("scopes") or ()
        if "watch" not in scopes or "live" not in scopes:
            return "scope"
        if client_expired(client, self.clock()):
            return "expired"
        if held:
            return "held"
        return "bridge" if locked else None

    def _live(self, t, cls):
        """At most one live upload a pass, in this order: a withdrawal, a narrowing, content. Then a build if due."""
        now = self.clock()
        if self.live is not None:
            try:
                got = self.live.take()
                if got is not None:
                    self.live_build = got
            except Exception as exc:                        # noqa: BLE001 -- withdrawals still go on
                self._live_error(exc)
        if self.live_build is not None and now - self.live_build["rev"] / 1000.0 > LIVE_STALE:
            self.live_build = None
        held, locked = self._held_state()[0], self._bridge_locked()
        for gone in [p for p in self.live_tips if p not in cls]:
            self.live_tips.pop(gone)
        for gone in [p for p in self.live_rev if p not in cls]:
            self.live_rev.pop(gone)
        why, open_ = {}, []
        for pid in sorted(cls):
            why[pid] = self._live_why(cls[pid][0], held, locked)
            if why[pid] or now - self.live_lease.get(pid, float("-inf")) >= PHONE_OPEN_SECONDS:
                self.live_lease.pop(pid, None)
            else:
                open_.append(pid)
        if now >= self.backoff_until:
            for pid in sorted(cls):                         # once per pairing: what an earlier run left at the tip
                if pid not in self.live_tips:
                    try:
                        got = t.get(live_path(pid))
                    except TransportError as exc:          # read again next pass; the other pairings go on
                        self._rate_hit(exc)
                        continue
                    self.live_tips[pid] = {"tip": "absent" if got is None else "unknown",
                                           "sha": got[1] if got else None, "resha": False, "shown": frozenset(),
                                           "digest": None, "wrote": 0, "tried": 0}
            self._live_write_one(t, cls, why, open_)
        if self.live is not None and open_ and now - self.live_started >= LIVE_GAP:
            import gt_phone_terminal
            if self.live.start(gt_phone_terminal.bindings(self.home, now=now)):
                self.live_started = now

    def _live_write_one(self, t, cls, why, open_):
        now, tips, build = self.clock(), self.live_tips, self.live_build
        may_hold = lambda pid: pid in tips and tips[pid]["tip"] in ("content", "unknown")
        # 1 withdrawal: the policy failed or the page is gone, and the tip may hold content. Never paced.
        gone = [p for p in cls if p not in open_ and may_hold(p)]
        if gone:
            if self._budget(True):
                pid = min(gone, key=lambda p: (tips[p]["tried"], p))
                self._live_notice(t, cls, pid, why[pid] or "idle")
            return
        if build is None:
            return
        fresh = [p for p in open_ if p in tips and build["rev"] > self.live_rev.get(p, 0)]
        # 2 narrowing: something the tip shows is no longer to be shown. Written at once.
        narrow = [p for p in fresh if may_hold(p) and (build["live"] == "off" or tips[p]["tip"] == "unknown"
                                                       or not tips[p]["shown"] <= build["shown"])]
        if narrow:
            if self._budget(True):
                self._live_build_write(t, cls, min(narrow, key=lambda p: (tips[p]["tried"], p)), build)
            return
        # 3 content, paced
        if len(self._window(self.live_writes, 3600)) >= LIVE_WRITES_PER_HOUR or \
                len(self._window(self.writes, 3600)) >= int(WRITES_PER_HOUR * LIVE_SHARE):
            return
        for pid in sorted(fresh, key=lambda p: (tips[p]["wrote"], p)):
            st = tips[pid]
            changed = build["digest"] != st["digest"]
            if build["live"] == "off" and not changed:
                continue                                    # the same "off" is already there
            if now - st["wrote"] >= (LIVE_GAP * len(open_) if changed else LIVE_BEAT):
                if self._live_build_write(t, cls, pid, build):
                    self.live_writes.append(now)
                    st["wrote"] = now
                return

    def _live_build_write(self, t, cls, pid, build):
        data = build["data"]
        if len(data) > LIVE_MAX:
            return self._live_notice(t, cls, pid, "size")
        path = live_path(pid)
        try:                                                # `cls` is from the start of the pass: a revoke since then
            still = pid in clients(load_config(self.home)) and os.path.exists(key_path(self.home, pid))
        except (Refused, OSError, ValueError):
            still = False
        if not still:
            return False
        sealed = seal(cls[pid][1], "m2p", pid, path, data)
        if len(sealed) > LIVE_SEALED_MAX:
            return self._live_notice(t, cls, pid, "size")
        return self._live_put(t, pid, path, sealed, build["rev"], build["live"] == "ok", build["shown"],
                              build["digest"])

    def _live_notice(self, t, cls, pid, why):
        """The relay's own "off" file, with a rev above every file this pairing was sent."""
        now = self.clock()
        rev = max(self.live_rev.get(pid, 0) + 1, int(now * 1000))
        doc = {"v": 1, "rev": rev, "at": int(now), "exp": int(now) + LIVE_TTL, "live": "off", "why": why}
        path = live_path(pid)
        sealed = seal(cls[pid][1], "m2p", pid, path, json.dumps(doc, sort_keys=True).encode("ascii"))
        done = self._live_put(t, pid, path, sealed, rev, False, frozenset(), None)
        if done:
            self._audit("live-off", pair=pid, reason=why)
        return done

    def _live_put(self, t, pid, path, sealed, rev, content, shown, digest):
        """One upload, never retried in the same pass. The tip is marked off only once the transport says written."""
        st = self.live_tips[pid]
        st["tried"] = self.clock()
        if content:                                         # a failed answer may still have written it
            st["tip"], st["shown"] = "content", st["shown"] | shown
        self.live_rev[pid] = rev                            # kept before the upload: a rev is never used twice
        self._runtime()
        try:
            if st["resha"]:
                cur = t.get(path)
                st["sha"], st["resha"] = (cur[1] if cur else None), False
            st["sha"] = t.put(path, sealed, st["sha"], "gt phone relay: live")
        except TransportError as exc:
            st["resha"] = True
            self._rate_hit(exc)
            self._audit("transport", reason=str(exc))
            return False
        self._wrote()
        st.update(tip="content" if content else "off", shown=shown, digest=digest)
        return True

    # -- what the phone sees
    def _cached(self, name, seconds, fn, key=None):
        now = self.clock()
        hit = self.cache.get(name)
        if hit is not None and now - hit[0] < seconds and hit[2] == key:
            return hit[1]
        try:
            val = fn()
        except Exception:                                   # noqa: BLE001 -- a reading that fails is left out
            val = None
        self.cache[name] = (now, val, key)
        return val

    def _sessions(self, live=None, live_ids=()):
        """The session list (live and ended, newest first): the console's history rows, no figure, no pid; only the
        sessions open to the phone (ui_session_remote per-session: those switched on at the Mac), checked on every
        call, not cached."""
        def read():
            h = getattr(self.console.mgr, "history", None)
            rows = h(SESSIONS_TO_PHONE) if callable(h) else self.console.mgr.list_sessions()
            out = []
            has = getattr(self, "_ctx_has", None)
            if has is None:
                has = self._ctx_has = {}    # Mac-only: whether the manager's row carried a context reading
            ids = getattr(self.console.mgr, "_term_ids", None)     # which rows are terminal sessions, not console ones
            try:
                term = set(ids()) if callable(ids) else set()
            except Exception:                                      # noqa: BLE001 -- the list still goes out
                term = set()
            for r in rows or []:
                if not isinstance(r, dict) or not SID_RE.match(str(r.get("session_id") or "")):
                    continue
                has[r["session_id"]] = r.get("context_pct") is not None
                out.append({"session_id": r["session_id"], "state": str(r.get("state") or "ended")[:20],
                            "context_pct": _row_pct(r.get("context_pct")),
                            "context_tokens": r.get("context_tokens")
                            if type(r.get("context_tokens")) is int and r.get("context_tokens") > 0 else None,
                            "terminal": r["session_id"] in term,
                            "model": str(r["model"])[:80] if isinstance(r.get("model"), str) else None,
                            "preset": str(r["preset"])[:20] if isinstance(r.get("preset"), str) else None,
                            "started": str(r["started"])[:40] if isinstance(r.get("started"), str) else None,
                            "ended": str(r["ended"])[:40] if isinstance(r.get("ended"), str) else None,
                            "last_prompt": str(r["last_prompt"])[:40] if isinstance(r.get("last_prompt"), str)
                            and r.get("last_prompt") else None,
                            "first_prompt": str(r.get("first_prompt") or "").replace("\n", " ")[:80]})
            return recent_sessions(out, time.time())[:SESSIONS_TO_PHONE]   # no title here: it is never cached
        rows = self._cached("sessions", SESSIONS_CACHE, read, key=(live, tuple(live_ids))) or []
        open_ = self.console.remote_filter()
        labels = self._extras().get("labels") or {}

        def title(r):
            # the console tab's title as the console stored it (default names too), read on every feed, outside the
            # sessions cache; nothing else is a title (no transcript title, first prompt or folder name); none: no key
            t = labels.get(r["session_id"])
            return {"title": t} if isinstance(t, str) and t else {}

        def asks(r):
            # C5: what a waiting terminal session asks, read on every feed (outside the sessions cache); none: no key
            a = self._row_asks(r)
            return {"asks": a} if a else {}
        return [dict(r, live=r["session_id"] in live_ids, focus=r["session_id"] == live,
                     **({"label": labels[r["session_id"]]} if r["session_id"] in labels else {}), **title(r),
                     **asks(r))
                for r in rows if open_(r["session_id"])]

    def _row_asks(self, r):
        """Design-phone-rich C5: what a waiting terminal session asks, for its feed row: {"tool", "brief"} from the
        manager's asking(session_id), checked again here (tool: text of 1 to 40 characters, brief: text of at most
        120, no control characters). Only for a client with the watch scope. None (no key) for a console row, a row
        that is not waiting, a manager without `asking`, an answer of any other shape, and on any error: it costs
        the key, never the feed."""
        try:
            scopes = ((self.cur or {}).get("client") or {}).get("scopes")
            if not isinstance(scopes, (list, tuple, set, frozenset)) or "watch" not in scopes:
                return None
            if not isinstance(r, dict) or r.get("state") != "waiting":
                return None
            sid = r.get("session_id")
            f = getattr(self.console.mgr, "asking", None)
            if not callable(f) or not self.console._is_terminal(sid):
                return None
            a = f(sid)
            if not isinstance(a, dict):
                return None
            tool, brief = a.get("tool"), a.get("brief")
            if not isinstance(tool, str) or not isinstance(brief, str):
                return None
            if not 0 < len(tool) <= 40 or len(brief) > 120:
                return None
            if any(ord(c) < 32 or 0x7f <= ord(c) <= 0x9f for c in tool + brief):
                return None
            return {"tool": tool, "brief": brief}
        except Exception:                                   # noqa: BLE001 -- costs the key, never the feed
            return None

    def _real_session_id(self, sid, claude_id=None):
        """Claude's own session id for a row: the row's claude_session_id, else the manager's real_id (terminal
        rows), else resume_info (console rows). Used on the Mac only, never sent. None when unknown."""
        if isinstance(claude_id, str) and claude_id:
            return claude_id
        mgr = self.console.mgr
        fn = getattr(mgr, "real_id", None)
        if callable(fn):
            try:
                v = fn(sid)
            except Exception:
                v = None
            if isinstance(v, str) and v:
                return v
        fn = getattr(mgr, "resume_info", None)
        if callable(fn):
            try:
                v = fn(sid)
            except Exception:
                v = None
            if isinstance(v, dict):
                for k in ("claude_session_id", "resume_id", "session_id", "id"):
                    if isinstance(v.get(k), str) and v[k]:
                        return v[k]
            elif isinstance(v, str) and v:
                return v
        return None

    def _transcript_title(self, sid):
        """The title Claude keeps in the session's own transcript: customTitle, else aiTitle (the last of each
        wins). Read-only and bounded: at most four files named for the session id, the head and tail of each, no
        symlink followed, no model call. None when there is no transcript or no title in it."""
        import glob
        import json
        import os
        sid = str(sid or "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", sid):
            return None
        head, tail = 65536, 262144
        root = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
        try:
            paths = sorted(glob.glob(os.path.join(glob.escape(root), "projects", "*", sid + ".jsonl")))[:4]
        except (OSError, ValueError):
            paths = []
        found = {}
        for p in paths:
            try:
                if os.path.islink(p) or not os.path.isfile(p):
                    continue
                with open(p, "rb") as f:
                    f.seek(0, 2)
                    size = f.tell()
                    f.seek(0)
                    if size <= head + tail:
                        data = f.read(head + tail)
                    else:
                        data = f.read(head)
                        f.seek(size - tail)
                        data += b"\n" + f.read(tail)
            except OSError:
                continue
            for line in data.decode("utf-8", "replace").splitlines():
                if '"aiTitle"' not in line and '"customTitle"' not in line:
                    continue
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(d, dict):
                    continue
                for k in ("customTitle", "aiTitle"):
                    v = d.get(k)
                    if isinstance(v, str) and v.strip():
                        found[k] = v
        for k in ("customTitle", "aiTitle"):
            if k in found:
                t = " ".join(re.sub(r"[\x00-\x1f\x7f]", " ", found[k]).split())[:80]
                if t:
                    return t
        return None

    def _context_levels(self):
        """The person's own [yellow, red] for the context bar (the console's reading of the settings), or nothing."""
        try:
            import gt_ui_attach
            points = gt_ui_attach.context_points(str(self.home))
        except Exception:                                   # noqa: BLE001 -- the page keeps its presets
            return {}
        return {"context_points": points} if _points(points) else {}

    def _extras(self):
        def read():
            x = self.extras() if callable(self.extras) else {}
            return x if isinstance(x, dict) else {}
        x = self._cached("extras", EXTRAS_CACHE, read) or {}
        out = {}
        out["labels"] = clean_labels(x.get("labels"))
        u = x.get("usage") if isinstance(x.get("usage"), dict) else {}
        w, age = u.get("weekly_pct"), u.get("age_s")
        if u.get("available") and isinstance(w, int) and not isinstance(w, bool) and 0 <= w <= 100 and \
                isinstance(age, int) and age >= 0:
            # read_at, not an age: the feed does not change every second
            out["usage"] = {"available": True, "weekly_pct": w, "read_at": int((time.time() - age) // 60 * 60)}
            # the usage alerts, checked: {k, pct, at} only, at most one per k (the first), no key when none
            alerts, seen = [], set()
            for a in (u.get("alerts") if isinstance(u.get("alerts"), list) else []):
                if not isinstance(a, dict):
                    continue
                k, pct, at = a.get("k"), a.get("pct"), a.get("at")
                if not isinstance(k, str) or k not in ("five_hour", "weekly", "spend") or k in seen:
                    continue
                if _row_pct(pct) is None or not isinstance(at, int) or isinstance(at, bool) or at < 0:
                    continue
                seen.add(k)
                alerts.append({"k": k, "pct": pct, "at": at})
            five = _row_pct(u.get("five_hour"))
            if five is not None:
                out["usage"]["five_hour"] = five
            if alerts:
                out["usage"]["alerts"] = alerts
            if isinstance(u.get("stale"), bool):
                out["usage"]["stale"] = u["stale"]
            if _row_pct(u.get("five_hour")) is not None:
                out["usage"]["five_hour"] = u["five_hour"]
                if _points(u.get("five_hour_points")):
                    out["usage"]["five_hour_points"] = u["five_hour_points"]
            if _points(u.get("weekly_points")):
                out["usage"]["weekly_points"] = u["weekly_points"]
        else:
            out["usage"] = {"available": False}
        out["projects"] = [p for p in (x.get("projects") or [])[:50]
                           if isinstance(p, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", p)]
        out["pane"] = [b for b in (x.get("pane") or [])[:12] if isinstance(b, dict)]
        return out

    def _settings(self):
        cfgv = vault_config(self.home)
        rows, settable = [], dict(PHONE_SETTABLE)
        for k, label in MAC_SETTINGS:
            v = cfgv.get(k)
            rows.append({"key": k, "label": label,
                         "value": v if isinstance(v, str) and re.fullmatch(r"[a-z0-9_-]{1,20}", v) else "default",
                         "where": "phone or Mac" if k in settable else "Mac only"})
        view = cfgv.get("ui_session_view")
        return {"card_default": "deny" if cfgv.get("ui_card_default") == "deny" else "allow",
                "view": view if view in VIEW_LEVELS else "typical", "mac": rows,
                "phone_may_change": [k for k, _ in PHONE_SETTABLE],
                "phone_values": {k: list(v) for k, v in PHONE_SETTABLE}}

    def _audit_summary(self):
        """The last day's audit, counted: requests done and refused, unreadable files, the last refusal (its type
        and code only). Read from the log's tail; never a reason text, an id or a prompt's hash."""
        path = _path(self.home, "audit.jsonl")
        try:
            st = os.lstat(path)
        except OSError:
            return {"day": {"done": 0, "refused": 0, "unreadable": 0}, "last_refused": None}

        def read():
            with open(path, "rb") as fh:
                fh.seek(max(0, st.st_size - 65536))
                lines = fh.read().decode("utf-8", "replace").splitlines()
            if st.st_size > 65536:
                lines = lines[1:]
            since = self.clock() - 86400
            day, last = {"done": 0, "refused": 0, "unreadable": 0}, None
            for line in lines:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                at = rec.get("at") if isinstance(rec, dict) else None
                if not isinstance(at, int) or at < since:
                    continue
                if rec.get("event") in day:
                    day[rec["event"]] += 1
                if rec.get("event") == "refused":
                    last = {"at": at, "type": str(rec.get("type") or "")[:20], "code": str(rec.get("code") or "")[:20]}
            return {"day": day, "last_refused": last}
        if not stat.S_ISREG(st.st_mode):
            return None
        return self._cached("audit", 3600, read, key=(st.st_size, st.st_mtime_ns))

    def _journal_state(self):
        """gt's command journal (gt_exec_audit) as the phone may see it: {"available", "cut"} and, when it is cut,
        "why" (plain text), "chain_ok", and the head the phone signs to accept it: "count" and "head" (hash). The
        hash and count are not secrets (the doctor shows the same). Read at most every JOURNAL_CACHE seconds."""
        def read():
            try:
                A = self._exec_audit()
                ok, why = A.check_anchor()
                if ok:
                    return {"available": True, "cut": False}
                rep = A.verify_report()
                n, h = A.chain_head()
            except Exception:                               # noqa: BLE001 -- unreadable: not offered
                return {"available": False, "cut": False}
            if isinstance(n, bool) or not isinstance(n, int) or not HASH_RE.match(str(h)):
                return {"available": False, "cut": False}
            return {"available": True, "cut": True, "why": _plain(why or "the journal fails its anchor"),
                    "chain_ok": bool(rep.get("ok")), "count": n, "head": str(h)}
        return self._cached("journal", JOURNAL_CACHE, read) or {"available": False, "cut": False}

    def _bridge_locked(self):
        """True when this Mac's bridge is locked (gt_bridge's LOCKED file exists in its home: BRIDGE_HOME, else
        ~/.agent-bridge). Existence only: the file's line (rule, item) is never read or sent. A locked Mac still reports
        to the phone, with this flag, and runs nothing."""
        d = os.environ.get("BRIDGE_HOME") or os.path.expanduser("~/.agent-bridge")     # gt_bridge.HOME, exactly
        try:
            return os.path.exists(os.path.join(d, "LOCKED"))
        except OSError:
            return False

    def _locked_fields(self, known=None):
        if not (self._bridge_locked() if known is None else known):
            return {"locked": False}
        return {"locked": True, "locked_why": "this Mac's bridge is locked: it reports status but runs nothing until "
                                              "the owner clears the lock at the Mac"}

    def snapshot(self):
        now = self.clock()
        if self.mac is None:
            self.mac = mac_name()
        rows = []
        try:
            rows = self.console.mgr.list_sessions()
        except Exception:                                   # noqa: BLE001
            rows = []
        ids = self.console.live_ids()
        sid = self._focused(ids)
        x = self._extras()
        out = {"v": FEED_VERSION, "at": int(now), "phone_seen": int(self.last_seen) if self.last_seen else None,
               "mac": dict({"name": self.mac, "relay": "on", "phone_open": self.phone_open()},
                           **self._locked_fields()),
               "session": None, "sessions": self._sessions(sid, ids), "pending": [], "events": [], "suggestions": [],
               "usage": x["usage"], "projects": x["projects"], "settings": self._settings(),
               "commands": self._cached("gtcmds", 300, lambda: gt_commands(self.home)) or [],
               "audit": self._audit_summary(), "journal": self._journal_state(), "integrity": self._integrity_state(),
               "views": {s: {"path": view_path((self.cur or {}).get("pid") or "", s), "at": v["at"], "n": v["n"],
                             "newest": v.get("newest")} for s, v in self.views.items()},
               "client": self._client_feed(now), "mc": self._mc_block(),
               "prompts_left": max(0, PROMPTS_PER_HOUR - len(self._window(self.prompts, 3600))),
               "acks": list(self.acks), "start": self._start_block(), "quickask": self._quickask_feed(now)}
        if "page" in self._client_types():
            pid = (self.cur or {}).get("pid")
            out["pages"] = {name: self.page_state.get((pid, name), {}).get("at") for name in PAGE_NAMES}
        if not isinstance(getattr(self, "unsent", None), dict):
            self.unsent = {}
        self.unsent[(self.cur or {}).get("pid") or ""] = set()     # replaced below when cards are built
        out["terminal"] = self._terminal_rows(now)
        out["files"] = self._sf_index()                    # the session files of this phone on its server
        if "look_set" in self._client_types():             # before the events are fitted: its room is reserved
            out["look"] = self._look_block()
        if sid is None:
            self.store, self.store_sid = None, None
            self._add_alerts(out, now, None, {}, None, None)
            return out
        ok, why = self.console.in_ask(sid)
        try:
            ms = self.console.mgr.mode_state(sid)
        except Exception:                                   # noqa: BLE001
            ms = {}
        if self.store is None or self.store_sid != sid:
            self.store, self.store_sid = EventStore(skip=FEED_SKIP), sid
        try:
            ev = self.console.mgr.events(sid, since=self.store.last)
            self.store.merge(ev.get("events"))
        except Exception:                                   # noqa: BLE001
            ev = {"state": "unknown"}
        stats = self._cached("stats", STATS_CACHE, lambda: self.console.mgr.stats(sid), key=sid) or {}
        row = next((r for r in rows if isinstance(r, dict) and r.get("session_id") == sid), {})

        def _num(v):
            return isinstance(v, (int, float)) and not isinstance(v, bool)

        def _run_rows(items, fallback):
            # View only: label, kind, and when it started ("since", whole epoch seconds, so the row does not change by
            # itself between two publishes); a row with no start time keeps the seconds it was given. Nothing that
            # could address or stop the agent goes to the phone.
            got = []
            for a in (items if isinstance(items, list) else []):
                if not isinstance(a, dict) or a.get("state") in ("queued", "finished"):
                    continue
                lab = next((a[k] for k in ("label", "description", "name", "title")
                            if isinstance(a.get(k), str) and a[k].strip()), fallback)
                kind = next((a[k] for k in ("kind", "type", "subagent_type")
                             if isinstance(a.get(k), str) and a[k].strip()), fallback)
                row = {"label": " ".join(str(lab).split())[:80], "kind": " ".join(str(kind).split())[:20]}
                started = a.get("started")
                if _num(started) and 0 < started < 1e11:
                    row["since"] = int(started)
                else:
                    secs = next((a[k] for k in ("running_s", "elapsed_s", "secs", "seconds")
                                 if _num(a.get(k)) and abs(a[k]) < 1e11), None)
                    row["secs"] = max(0, int(secs)) if secs is not None else None
                got.append(row)
            return got

        running = (_run_rows(stats.get("agents"), "agent")
                   + _run_rows(stats.get("dart") or stats.get("dart_jobs"), "dart"))[:12]
        out["session"] = {
            "id": sid, "state": str(ev.get("state"))[:20], "mode": ms.get("mode"), "phone_prompts": ok, "why": why,
            "mode_state": {k: ms.get(k) for k in ("mode", "pending", "expires_at", "minutes")},
            "model": str(row["model"])[:80] if isinstance(row.get("model"), str) else None,
            "started": str(row["started"])[:40] if isinstance(row.get("started"), str) else None,
            "stats": {"context_pct": stats.get("context_pct") if isinstance(stats.get("context_pct"), int) else None,
                      "context_tokens": stats.get("context_tokens")
                      if type(stats.get("context_tokens")) is int and stats.get("context_tokens") > 0 else None,
                      "cache_pct": stats.get("cache_pct") if isinstance(stats.get("cache_pct"), int) else None,
                      "agents": len(stats.get("agents") or []) if isinstance(stats.get("agents"), list) else 0,
                      "shells": stats.get("shells") if isinstance(stats.get("shells"), int) else 0,
                      **self._context_levels()},
            "running": running,
            "hint": self._phone_hint(stats.get("hint"))}
        waiting = {}
        rows_total, later = 0, set()                        # this feed's exact rows; the cards that follow later
        cards = [(lid, c) for lid in ([sid] + [i for i in ids if i != sid]) for c in self.console.mgr.pending(lid)]
        for lid, c in cards[:MAX_PENDING_TO_PHONE]:
            waiting[lid] = waiting.get(lid, 0) + 1
            may, mwhy = self.console.phone_may_approve(lid, c)
            shown, whole = approval_input(c.get("tool"), c.get("input"), c.get("summary"))
            p = {"session": lid, "request_id": c.get("request_id"), "kind": c.get("kind"), "tool": c.get("tool"),
                 "summary": _cut(c.get("summary") or "", LINE_CAP + 6), "action_hash": c.get("action_hash"),
                 "expires_at": int(c.get("expires_at") or 0), "phone_may_approve": may, "why": mwhy,
                 "input": shown, "whole": whole}
            rows = self.console.exact_rows(lid, c) if may else None
            opened = None
            rev = getattr(self.console, "may_reveal", None)
            if callable(rev) and rev(lid, c) is True:       # "Show it": no rows until this pair asked for them
                p["show_it"], rows = True, None
                opened = self._revealed_key(c)
                if opened is not None:
                    rows = self.console.reveal_rows(lid, c)
                    try:
                        fits = rows is not None and len(json.dumps(rows)) <= CARD_ROWS_MAX
                    except Exception:                       # noqa: BLE001
                        fits = False
                    if fits:
                        p["phone_may_approve"], p["why"] = True, ""
                    else:
                        rows, opened = None, None
            if rows is not None:
                size = len(json.dumps(rows))
                if rows_total + size <= CARD_ROWS_MAX:
                    rows_total += size
                    p["rows"], p["whole"] = rows, True
                    if opened is not None:
                        self._revealed_sent().add(opened)
                else:                                       # not sent: the phone may not allow what it was not shown
                    p["later"], p["phone_may_approve"], p["why"] = True, False, LATER_WHY
                    later.add(c.get("request_id"))
            elif c.get("kind") == "tool" and p["whole"] and p["phone_may_approve"]:
                # no exact rows: the whole input shares the same per-feed budget, so the feed can always carry it
                try:
                    size = len(json.dumps(shown))
                except Exception:                           # noqa: BLE001
                    size = CARD_ROWS_MAX + 1
                if rows_total + size <= CARD_ROWS_MAX:
                    rows_total += size
                else:                                       # not sent whole: the phone may not allow it yet
                    p["later"], p["phone_may_approve"], p["why"], p["whole"] = True, False, LATER_WHY, False
                    p["input"] = _input(c.get("input"))
                    later.add(c.get("request_id"))
            if c.get("kind") == "plan" and _whole_phone_plan(c.get("plan")):
                p["plan"] = c["plan"]
            if c.get("agent_id"):
                p["agent_id"] = str(c["agent_id"])[:64]
            if c.get("kind") == "question":
                p["questions"] = _phone_questions(c.get("questions"))
            out["pending"].append(p)
        self.unsent[(self.cur or {}).get("pid") or ""] = later
        out["events"], _ = fit(feed_window(self.store, getattr(self.console.mgr, "picture_thumb", None)),
                               FEED_MAX - len(json.dumps(out, sort_keys=True)) - 1024)
        out["suggestions"] = suggestions(out["events"], out["session"]["state"], x["pane"])
        self._add_alerts(out, now, sid, waiting, self.store.last, out["session"]["stats"]["context_pct"])
        try:
            away = self._away_block()                       # the unlock daemon's asks, sealed with the rest
        except Exception:                                   # noqa: BLE001 -- never costs the feed
            away = None
        if away is not None:
            out["away"] = away
        return out

    def _start_block(self):
        """What the phone's New session sheet may offer (SessionManager.phone_start_options), read at most every 20 s.
        A console without it, or any error, is "off"."""
        f = getattr(self.console.mgr, "phone_start_options", None)
        if not callable(f):
            return {"on": False}
        try:
            r = self._cached("startopts", 20, f)
            return r if isinstance(r, dict) else {"on": False}
        except Exception:                                   # noqa: BLE001
            return {"on": False}

    def _phone_hint(self, hint):
        """The hint bar's one line for the phone: the rule the console's picker chose for this session (its stats carry
        it, already honouring console_hints and the thresholds) as fixed words. None when there is none or on any error."""
        try:
            import gt_phone_alerts
            return gt_phone_alerts.phone_hint(hint)
        except Exception:                                   # noqa: BLE001 -- a hint bug never costs the feed
            return None

    def _notices(self):
        """The notifications waiting on this Mac that its Notifications settings let bubble (gt core's gt_notify, loaded
        from the hooks folder like every core module here). [] when gt_notify is not installed there or its queue
        cannot be read: the feed never depends on it. Only each item's id, type and level are used downstream."""
        try:
            gn = _core_module(self.home, "gt_notify")
            if gn is None:
                return []
            return [{"id": i.get("id"), "type": i.get("type"), "level": i.get("level")} for i in gn.pending(self.home)]
        except Exception:                                   # noqa: BLE001 -- a notification bug never costs the feed
            return []

    def _terminal_rows(self, now):
        """This Mac's terminal sessions (gt_phone_terminal; [] unless phone_terminal_sessions is on). Read-only rows:
        their ids open no focus, view or control route (a note may be queued for one). A phone paired with `live` can
        also read that session's conversation in live.json."""
        try:
            import gt_phone_terminal
            return gt_phone_terminal.rows(self.home, now=now)
        except Exception:                                   # noqa: BLE001 -- never costs the feed
            return []

    def _add_alerts(self, out, now, sid, waiting, activity, context_pct):
        """The feed's `alerts` (newest few, fixed text, rising ids) and a one-line `status` on each session row. The
        live session's pending cards, activity counter and context reading are what only this process knows."""
        out["alerts"] = []
        # each session row's context_pct: the manager's row when it has one, else the header's reading for the
        # focused session, else the last reading this relay saw for that session; no other reading is made
        ctx_seen = getattr(self, "_ctx_seen", None)
        if ctx_seen is None:
            ctx_seen = self._ctx_seen = {}
        if sid and _row_pct(context_pct) is not None:
            ctx_seen[sid] = context_pct
        ctx_has = getattr(self, "_ctx_has", None) or {}
        for r in out.get("sessions") or []:
            if not isinstance(r, dict):
                continue
            rs = r.get("session_id")
            if ctx_has.get(rs):
                r["context_pct"] = _row_pct(r.get("context_pct"))
            else:
                r["context_pct"] = _row_pct(ctx_seen.get(rs))
        if self.alerts is None:
            return
        try:
            self.alerts.notices(now, self._notices())       # gt_notify: fixed words by type and level, never a message
            w = (out.get("usage") or {}).get("weekly_pct")
            term = out.get("terminal") or []
            asking = {r["session_id"]: 1 for r in term if r["asking"]}
            seen = {r["session_id"]: int(now) for r in term}   # no per-tool hook, so never judged "stuck"
            if sid and isinstance(activity, int):
                seen[sid] = activity
            res = self.alerts.update(now, list(out.get("sessions") or []) + term,
                                     pending=dict(waiting or {}, **asking) or None,
                                     activity=seen or None,
                                     context={sid: context_pct} if sid and isinstance(context_pct, int) else None,
                                     weekly=w if isinstance(w, int) else None,
                                     usage=out.get("usage"))
        except Exception:                                   # noqa: BLE001 -- an alert bug never costs the feed
            return
        out["alerts"] = res["alerts"]
        self._push(out)
        for r in out.get("sessions") or []:
            r["status"] = str(res["status"].get(r.get("session_id"), ""))[:40]
        for r in out.get("terminal") or []:
            r["status"] = str(res["status"].get(r["session_id"], ""))[:40]

    def _client_feed(self, now):
        """This client's own rights and pairing time in its feed (its scopes, expires_at, expiring)."""
        c = (self.cur or {}).get("client") or {}
        exp = int(c.get("expires_at") or 0)
        feed = {"pair": (self.cur or {}).get("pid"), "name": c.get("name"), "scopes": list(c.get("scopes") or []),
                "expires_at": exp, "expiring": bool(exp) and now >= exp - EXPIRING_DAYS * 86400}
        try:                                               # a config that cannot be read: no "home"
            cfg = load_config(self.home)
            hs = cfg.get("home_server") if isinstance(cfg, dict) else None
        except Exception:
            hs = None
        if isinstance(hs, dict):                           # never the token file
            feed["home"] = {"api": hs.get("api"), "repo": hs.get("repo"), "branch": hs.get("branch")}
        return feed

    def _gap(self):
        """The least time before a write that is not urgent."""
        if not self.phone_open():
            return IDLE_GAP
        return FAST_GAP if self.prompts and self.clock() - self.prompts[-1] < FAST_SECONDS else STREAM_GAP

    def _urgent(self, snap):
        """A change the phone should see at once: an answer to its request, an approval card, a turn starting or
        ending, the mode. Streaming text and readings wait for their gap."""
        s, j, g = snap.get("session") or {}, snap.get("journal") or {}, snap.get("integrity") or {}
        sig = (tuple(a["id"] for a in snap.get("acks") or [] if a["id"] not in self.quiet_acks), tuple(p.get("request_id") for p in snap.get("pending") or []),
               s.get("id"), s.get("state"), s.get("mode"), s.get("phone_prompts"), tuple(sorted(snap.get("views") or {})),
               j.get("cut"), j.get("count"), g.get("state"), g.get("trip_id"), (snap.get("mc") or {}).get("open"),
               (snap.get("client") or {}).get("expiring"), ((snap.get("quickask") or {}).get("last") or {}).get("state"),
               tuple(a.get("ask_id") for a in ((snap.get("away") or {}).get("asks") or [])))
        urgent = sig != self.urgent_sig
        return urgent, sig

    def publish(self, t, key, pid, force=False):
        job = self._publish_prepare(t, key, pid, force)
        if job is None:
            return False
        self._net_write(t, job)                            # called from elsewhere: the write runs inline, as before
        return self._publish_finish(job)

    def _publish_prepare(self, t, key, pid, force=False):
        """Everything of publish up to the network write, on the calling (poll) thread. -> a job, or None."""
        snap = self.snapshot()
        body = dict(snap, at=0)
        h = hashlib.sha256(json.dumps(body, sort_keys=True).encode("utf-8")).hexdigest()
        now = self.clock()
        beat = HEARTBEAT if self.phone_open() else HEARTBEAT_IDLE
        if not force and h == self.last_state_hash and now - self.last_state_put < beat:
            self.deferred = False
            self._runtime()
            return None
        urgent, sig = self._urgent(snap)
        urgent = urgent or force
        gap = 0 if urgent else self._gap()
        if now - self.last_state_put < gap or not self._budget(urgent) or now < self.backoff_until:
            self.deferred = True                           # coalesced into a later write
            self._runtime()
            return None
        path = out_path(pid)
        data = seal(key, "m2p", pid, path, json.dumps(snap, sort_keys=True).encode("utf-8"))
        import threading
        return {"path": path, "data": data, "sha": self.state_sha, "h": h, "now": now, "sig": sig,
                "t0": self.clock(), "new_sha": None, "exc": None, "crash": None, "done": threading.Event()}

    def _net_write(self, t, job):
        """The network write only (t.put and its t.get retry). Touches no relay state: safe on a second thread."""
        path, data = job["path"], job["data"]
        try:
            try:
                try:
                    job["new_sha"] = t.put(path, data, job["sha"], "gt phone relay: state")
                except TransportError as exc:
                    if exc.rate:
                        raise
                    cur = t.get(path)                       # first run, or our sha is stale: read it once, retry
                    job["new_sha"] = t.put(path, data, cur[1] if cur else None, "gt phone relay: state")
            except TransportError as exc:
                job["exc"] = exc
            except BaseException as exc:                    # noqa: BLE001 -- re-raised on the poll thread
                job["crash"] = exc
        finally:
            job["done"].set()

    def _publish_finish(self, job):
        """Apply a write's result on the poll thread: counters, audit, state, runtime."""
        if job["crash"] is not None:
            raise job["crash"]
        if job["exc"] is not None:
            self._rate_hit(job["exc"])
            self._audit("transport", reason=str(job["exc"]))
            self.deferred = True
            return False
        self.state_sha = job["new_sha"]
        write_ms = self._hop_ms(job["t0"])
        self._wrote()
        self._audit("hop", hop="write", ms=write_ms)
        self.last_state_hash, self.last_state_put, self.urgent_sig, self.deferred = (
            job["h"], job["now"], job["sig"], False)
        self._runtime()
        return True

    def _write_loop(self, t, todo):
        while True:
            job = todo.get()
            if job is None:
                return
            self._net_write(t, job)

    def _apply_writes(self, t, pending):
        keep = []
        for item in pending:
            pid, client, key, pub, job = item
            if not job["done"].is_set():
                keep.append(item)
                continue
            with self._serving(pid, client, key, pub):
                self.io = (t, key, pid)
                self._publish_finish(job)
        pending[:] = keep

    def _runtime(self):
        doc = {
            "last_seen": int(self.last_seen) if self.last_seen else None,
            "last_poll": int(self.last_poll) if self.last_poll else None, "pid": os.getpid(),
            "commits": int(self.commits), "last_compact": int(self.last_compact),
            "writes_last_hour": len(self._window(self.writes, 3600)), "live_rev": self.live_rev}
        ft = getattr(self, "used", None) or self.transport
        feeds = getattr(ft, "feeds", None)
        left = getattr(self, "left", None) or {}
        if callable(feeds):                                # two servers: where each phone's feed is, and was
            try:
                self.feeds_saved = dict(feeds())
            except Exception:                              # noqa: BLE001 -- the last known ones are written
                pass
            doc["feeds"], doc["feeds_left"] = dict(getattr(self, "feeds_saved", None) or {}), dict(left)
        elif ft is None and (getattr(self, "feeds_saved", None) or left):
            doc["feeds"], doc["feeds_left"] = dict(getattr(self, "feeds_saved", None) or {}), dict(left)
        status = getattr(getattr(self, "used", None) or self.transport, "status", None)
        if callable(status):                               # two servers: how each one answers
            try:
                servers = status()
            except Exception:                              # noqa: BLE001 -- a reading only
                servers = None
            if isinstance(servers, dict):
                doc["servers"] = servers
        _write_private(_path(self.home, "runtime.json"), json.dumps(doc, sort_keys=True))

    def next_wait(self):
        """Seconds to the next poll: poll_wait's pace; sooner when a coalesced write is waiting; never before a
        rate-limit back-off ends."""
        now = self.clock()
        wait = poll_wait(now, self.phone_open(), self.alert_at)
        gap = self._gap()
        for st in list(self.cstate.values()) + [{"deferred": self.deferred, "last_state_put": self.last_state_put}]:
            if st.get("deferred"):
                wait = min(wait, max(1, int((st.get("last_state_put") or 0) + gap - now) + 1))
        if now < self.backoff_until:
            wait = max(wait, int(self.backoff_until - now) + 1)
        return wait

    # -- one relay per home: phone-relay/relay.lock
    def _single_take(self):
        """-> True when this relay holds the exclusive lock on relay.lock (taken now, or already held). Never blocks.
        False: another relay (this process or another) holds it, or the lock file cannot be opened (fail closed: no
        poll). A platform without fcntl has no such lock and runs as before."""
        if getattr(self, "single_fd", None) is not None:
            return True
        try:
            import fcntl
        except ImportError:
            return True
        fd = None
        try:
            _ensure(self.home)
            fd = os.open(_path(self.home, RELAY_LOCK), os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
            return False
        self.single_fd = fd
        return True

    def _single_release(self):
        fd = getattr(self, "single_fd", None)
        self.single_fd = None
        if fd is not None:
            try:
                os.close(fd)                               # closing lets the lock go
            except OSError:
                pass

    # -- the loop (inside gt_ui's process)
    def run(self):
        """The loop, for the one relay of this home: relay.lock is taken before the first poll and kept until the loop
        ends. A relay that does not get it neither polls nor writes, says why in one audit line, and tries again every
        RELAY_LOCK_RETRY seconds, so it takes over once the other one stopped or its process exited."""
        said = False
        try:
            while not self._single_take():
                if not said:
                    said = True
                    try:
                        self._audit("relay-waiting", reason="another phone relay already runs on this home (it holds "
                                                            "phone-relay/%s): this one does not poll or write until "
                                                            "that one stops" % RELAY_LOCK)
                    except Exception:                       # noqa: BLE001 -- the wait goes on
                        pass
                    if self.log:
                        try:
                            self.log("phone relay waiting: another relay already runs on this home")
                        except Exception:                   # noqa: BLE001
                            pass
                if self._stop.wait(RELAY_LOCK_RETRY):
                    return
            if self._stop.is_set():
                return
            if said:
                try:
                    self._audit("relay-took-over", reason="the other phone relay on this home stopped: this one runs now")
                except Exception:                           # noqa: BLE001
                    pass
            self._loop()
        finally:
            self._single_release()

    def _loop(self):
        while not self._stop.is_set():
            try:
                self.poll_once()
                wait = self.next_wait()
            except Refused as exc:
                if exc.code in ("lockout", "off", "not-home", "unpaired"):
                    if self.log:
                        self.log("phone relay stopped: %s" % exc)
                    if exc.code != "not-home":              # another machine's files are not this one's to delete
                        self._close_files()
                    return
                wait = max(POLL_ERROR, self.next_wait())
            except Exception as exc:                        # noqa: BLE001 -- never kill gt_ui
                self._audit("error", reason=type(exc).__name__)
                wait = POLL_ERROR
            self._stop.wait(wait)

    def start(self):
        self.thread = threading.Thread(target=self.run, name="gt-phone-relay", daemon=True)
        self.thread.start()
        return self

    def stop(self):
        self._stop.set()
        if self.live is not None:
            try:
                self.live.stop()
            except Exception:                               # noqa: BLE001
                pass


# Keep the existing constructor's arguments unchanged; pages is an optional cached reader.
# Its get(name) is the only reader call the poll makes.
_phone_relay_init = PhoneRelay.__init__


def _phone_relay_init_with_pages(self, *args, pages=None, **kwargs):
    _phone_relay_init(self, *args, **kwargs)
    self.pages = pages
    self.page_wishes = {}                  # pair id -> open view names
    self.page_state = {}                   # (pair id, name) -> last published digest and time
    self.page_writes = []                  # page writes across all pairings, in the last hour


PhoneRelay.__init__ = _phone_relay_init_with_pages


PHONE_START_ROOT = "gt-phone-sessions"      # under the home folder: a normal working folder, outside ~/.claude


def phone_start_folder(home):
    """-> a new empty folder (mode 700) for a session started from the phone: <home>/gt-phone-sessions/<16 hex>.
    Never under ~/.claude (the path guard blocks a session's own writes under ~/.claude/golden-thread/). attach()
    hands this to the session manager as its `phone_new_folder`, which phone_start uses for the folder "new".
    Refused when the folder cannot be made or would resolve into ~/.claude (a link)."""
    base = os.path.abspath(home)
    root = os.path.join(base, PHONE_START_ROOT)
    path = None
    try:
        if os.path.islink(root):
            raise Refused("%s is a link: no folder was made for the phone's session" % PHONE_START_ROOT,
                          code="policy")
        os.makedirs(root, mode=0o700, exist_ok=True)
        os.chmod(root, 0o700)
        path = os.path.join(root, secrets.token_hex(8))
        os.mkdir(path, 0o700)
        real = os.path.realpath(path)
        guarded = os.path.realpath(os.path.join(base, ".claude"))
        if real == guarded or real.startswith(guarded + os.sep):
            os.rmdir(path)
            raise Refused("the folder for the phone's session would be under ~/.claude: none was made",
                          code="policy")
        return real
    except OSError as exc:
        raise Refused("no folder could be made for the phone's session (%s)" % type(exc).__name__, code="policy")


def with_terminals(home, mgr, attacher):
    if attacher is None:
        return mgr
    def enabled():
        return vault_config(home).get("phone_terminal_attach") == "on"
    import gt_phone_attach
    return gt_phone_attach.Composite(mgr, gt_phone_attach.TerminalSessions(attacher, enabled))


def attach(home, mgr, log=None, machine=None, extras=None, mc_remote=None, quick_ask=None, live=None, look=None,
           attacher=None):
    """gt_ui's one call: -> a started PhoneRelay, or (None, why) when it may not run here (mc_remote off among the
    reasons). Never raises. extras: gt_ui's readings for the feed (usage, projects, pane buttons), called at most
    every EXTRAS_CACHE s. quick_ask: the console's own gt_quick_ask module (None: the phone gets no Quick Ask).
    live: a gt_live_gate.Gate for phone GT Live data (None: no content is ever written). look: (read, write) of
    gt_ui_look when the store loads (None: the phone's shared controls are off)."""
    try:
        _crypto()                                           # a python without `cryptography` cannot poll: say so now
        try:                                                # the manager's phone_start asks this for the folder "new"
            mgr.phone_new_folder = lambda: phone_start_folder(home)
        except Exception:                                   # noqa: BLE001 -- the manager then makes its own (also outside ~/.claude)
            pass
        try:
            mgr = with_terminals(home, mgr, attacher)
        except Exception:
            pass
        r = PhoneRelay(home, mgr, log=log, machine=machine, extras=extras, mc_remote=mc_remote, quick_ask=quick_ask,
                       live=live, look=look)
        r.active()
        return r.start(), ""
    except Refused as exc:
        return None, str(exc)
    except Exception as exc:                                # noqa: BLE001
        return None, "the phone relay could not start (%s)" % type(exc).__name__


def _servers_view(home, cfg):
    """`servers` of the indicator: a key for each configured server; no address, no token file path."""
    try:
        rt = _read_json(_path(home, "runtime.json"), {})
    except Refused:
        rt = {}
    seen = rt.get("servers") if isinstance(rt, dict) and isinstance(rt.get("servers"), dict) else {}
    hs = cfg.get("home_server") if isinstance(cfg.get("home_server"), dict) else {}
    hide = []
    for v in (hs.get("token_file"), hs.get("api"), cfg.get("api")):
        if isinstance(v, str) and v:
            hide.append(v)
            if "://" in v:
                host = v.split("://", 1)[1].split("/", 1)[0]
                if host:
                    hide.append(host)
    view = {}
    for name, there in (("home", True), ("away", "repo" in cfg)):
        if not there:
            continue
        st = seen.get(name) if isinstance(seen.get(name), dict) else {}
        why = str(st.get("why") or "")
        for v in hide:
            why = why.replace(v, "...")
        view[name] = {"set": True, "ok": st.get("ok") if isinstance(st.get("ok"), bool) else None, "why": why[:200]}
    view["home"]["history"] = "not folded yet"
    return view


def indicator(home, clock=time.time, machine=None):
    """The 'phone connected' chip for gt_ui: {"on", "connected", "last_seen", "label", "why"}. Reads files only.
    With `home_server` in the config it also has "servers" (see _servers_view)."""
    out = {"on": False, "connected": False, "last_seen": None, "label": "Phone relay off", "why": ""}
    try:
        cfg = home_check(home, machine)
        if "home_server" in cfg:
            out["servers"] = _servers_view(home, cfg)
        if not setting_on(home) or cfg.get("enabled") is not True:
            out["why"] = cfg.get("lockout") or "off"
            return out
        if not clients(cfg) and not (cfg.get("phone") or {}).get("pub"):
            out.update(label="Phone relay on, no phone paired")
            return out
        rt = _read_json(_path(home, "runtime.json"), {})
    except Refused as exc:
        out["why"] = str(exc)
        return out
    seen = rt.get("last_seen")
    out.update(on=True, last_seen=seen)
    if isinstance(seen, int) and clock() - seen < CONNECTED_SECONDS:
        out.update(connected=True, label="Phone connected")
    else:
        out.update(label="Phone relay on, phone not seen recently")
    return out


# ---------------------------------------------------------------- pairing (at the Mac, behind presence)

# ---- the passkey check on every approval (owner 2026-11-26) ------------------------------------------------------

PASSKEY_TYPE = "webauthn-synced"
PASSKEY_EVIDENCE = ("cred_id", "client_data_json", "attestation_object")
_APPROVAL = []


def _passkey_lib():
    """gt_approval.py beside this file (stdlib only), loaded once."""
    if not _APPROVAL:
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gt_approval.py")
        spec = importlib.util.spec_from_file_location("_gt_relay_approval", p)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _APPROVAL.append(mod)
    return _APPROVAL[0]


def _passkey_challenge(*parts):
    """-> b64u SHA-256 of the JSON list, the same bytes the page builds with JSON.stringify."""
    return b64u(hashlib.sha256(json.dumps(list(parts), separators=(",", ":"), ensure_ascii=False)
                               .encode("utf-8", "surrogatepass")).digest())


def passkey_enrol_challenge(pair_id, pub_text):
    return _passkey_challenge("gt-phone-enrol-v1", pair_id, pub_text)


def passkey_approve_challenge(pair_id, session, request_id, action_hash):
    return _passkey_challenge("gt-phone-approve-v1", pair_id, session, request_id, action_hash)


# owner 2026-11-26: the two gt actions the phone may take while held carry the passkey too. Each challenge has its own
# tag (an assertion made for one action never verifies for another) and binds the phone request's own id (used once:
# the receipts refuse it again) and exactly what the owner was shown: the journal's count and head, or the trip id and
# the sealed record's digest. count is an integer: JSON.stringify and json.dumps write the same digits.
def passkey_cut_challenge(pair_id, phone_request_id, count, head):
    return _passkey_challenge("gt-phone-accept-cut-v1", pair_id, phone_request_id, count, head)


def passkey_restore_challenge(pair_id, phone_request_id, trip_id, digest):
    return _passkey_challenge("gt-phone-restore-v1", pair_id, phone_request_id, trip_id, digest)


def passkey_enrol(evidence, pair_id, pub_text, page_url, now):
    """-> the passkey record to pin for this phone, or None when the evidence does not verify. The relying party is
    the page's own host."""
    u = urllib.parse.urlsplit(page_url or "")
    if not u.hostname or not isinstance(evidence, dict) or set(evidence) != set(PASSKEY_EVIDENCE):
        return None
    port = "" if u.port in (None, 443) else ":%d" % u.port
    policy = {"rp_id": u.hostname, "origin": "https://%s%s" % (u.hostname, port), "client_id": pair_id,
              "challenge": passkey_enrol_challenge(pair_id, pub_text)}
    res = _passkey_lib().enrol(PASSKEY_TYPE, dict(evidence, v=1, endpoint=pair_id), policy, int(now))
    return res["record"] if res.get("ok") else None


def pair_begin(home, page_url, presence_ok, clock=time.time, machine=None, scopes=DEFAULT_SCOPES):
    """Open a pairing window: a new pair id and K. -> {"link", "pair_id", "expires_at"}. The link IS the secret:
    show it only as a QR code on this Mac's screen. presence_ok: gt unlock's confirm_action("pair", {scopes})
    passed at a person's terminal. page_url None: the relay config's (setup --page-url). The payload names the
    repository, the branch and, when it is not GitHub's, the API base: the hosted page holds none of them. Needs
    mc_remote on and fewer than MAX_CLIENTS clients; the scopes are fixed now, for the pairing's life."""
    if presence_ok is not True:
        raise Refused("pairing a phone needs a fresh confirmation at the Mac (Touch ID)", 2, "presence")
    scopes = clean_scopes(scopes)
    home_check(home, machine)
    cfg = migrate(home, clock)
    require_mc_remote(home)
    if len(clients(cfg)) >= MAX_CLIENTS:
        raise Refused("at most %d phones may be paired: revoke one first (gt_phone_relay.py sessions; revoke PID)"
                      % MAX_CLIENTS, 2, "max-clients")
    page_url = page_url if page_url is not None else cfg.get("page_url")
    why = _page_url_problem(page_url)
    if why:
        raise Refused(why)
    pid, key = secrets.token_hex(8), os.urandom(32)
    doc = {"v": 1, "p": pid, "k": b64u(key)}
    has_home = "home_server" in cfg
    if not (has_home and "repo" not in cfg):               # home only: no away server to name
        doc["r"], doc["b"] = cfg["repo"], cfg["branch"]
        if cfg.get("api") and cfg["api"] != API_DEFAULT:
            doc["a"] = cfg["api"]
    if has_home:                                           # never the token or the token file's path
        hs = cfg["home_server"] if isinstance(cfg["home_server"], dict) else {}
        doc["h"] = {"a": hs.get("api"), "b": hs.get("branch"), "r": hs.get("repo")}
    payload = json.dumps(doc, separators=(",", ":"), sort_keys=True).encode("ascii")
    exp = int(clock()) + PAIR_SECONDS
    _ensure(home)
    _write_private(_path(home, "pairing.json"), json.dumps({"pair_id": pid, "key": b64u(key), "expires_at": exp,
                                                           "scopes": list(scopes), "page_url": page_url}))
    audit(home, "pair-begin", clock=clock, pair=pid, reason="scopes " + ",".join(scopes))
    return {"link": page_url + "#gt-phone=" + b64u(payload), "pair_id": pid, "expires_at": exp}


def _page_url_problem(url):
    if not isinstance(url, str) or not re.fullmatch(r"https://[A-Za-z0-9.-]+(?::\d{1,5})?(?:/[A-Za-z0-9._~/-]*)?", url):
        return "the page URL must be a plain https address with no query or fragment"
    return None


def pair_poll(home, transport, clock=time.time):
    """Look for the phone's pairing request. -> {"state": "waiting" | "ready" | "expired", "name"}."""
    pend = _read_json(_path(home, "pairing.json"), {})
    if not pend.get("pair_id"):
        return {"state": "none"}
    if clock() > pend.get("expires_at", 0):
        _clear_pairing(home)
        audit(home, "pair-expired", clock=clock, pair=pend["pair_id"])
        return {"state": "expired"}
    if pend.get("pub"):
        return {"state": "ready", "name": pend.get("name")}
    path = "%s/pair-%s.json" % (IN_DIR, pend["pair_id"])
    try:
        got = transport.get(path)
    except TransportError:
        return {"state": "waiting"}
    if got is None:
        return {"state": "waiting"}
    try:
        transport.delete(path, got[1], "gt phone relay: pairing read")
    except TransportError:
        pass
    key = unb64u(pend["key"])
    try:
        outer = json.loads(unseal(key, "p2m", pend["pair_id"], path, got[0]).decode("utf-8"))
        body = json.loads(outer["body"])
        pub = unb64u(body["pub"], 200)
        if body.get("type") != "pair" or body.get("pair") != pend["pair_id"] or len(pub) != 65 or \
                not verify_sig(pub, outer["body"].encode("utf-8"), unb64u(outer["sig"], 128)):
            raise ValueError("bad pairing request")
        name = body.get("name") if isinstance(body.get("name"), str) and NAME_RE.match(body["name"]) else "phone"
    except (ValueError, KeyError, TypeError, UnicodeDecodeError):
        audit(home, "pair-refused", clock=clock, pair=pend["pair_id"], reason="unreadable pairing request")
        return {"state": "waiting"}
    record = None
    if body.get("passkey") is not None:                       # a phone with none pairs, but cannot approve
        record = passkey_enrol(body["passkey"], pend["pair_id"], body["pub"], pend.get("page_url"), clock())
        if record is None:
            audit(home, "pair-refused", clock=clock, pair=pend["pair_id"], reason="the passkey did not verify")
            return {"state": "waiting"}
    pend.update(pub=b64u(pub), name=name, passkey=record)
    _write_private(_path(home, "pairing.json"), json.dumps(pend))
    return {"state": "ready", "name": name}


def pair_confirm(home, code, clock=time.time, machine=None):
    """The owner typed the code the phone shows. One try: a wrong code ends the pairing."""
    cfg = home_check(home, machine)
    pend = _read_json(_path(home, "pairing.json"), {})
    if not pend.get("pub") or clock() > pend.get("expires_at", 0):
        _clear_pairing(home)
        raise Refused("no pairing request is waiting (or it expired)")
    key, pub = unb64u(pend["key"]), unb64u(pend["pub"])
    if not isinstance(code, str) or not hmac.compare_digest(code.strip(), confirm_code(key, pend["pair_id"], pub)):
        _clear_pairing(home)
        audit(home, "pair-refused", clock=clock, pair=pend["pair_id"], reason="wrong confirmation code")
        raise Refused("the code does not match: pairing cancelled (start again)")
    cfg = migrate(home, clock)
    if len(clients(cfg)) >= MAX_CLIENTS:
        _clear_pairing(home)
        raise Refused("at most %d phones may be paired: revoke one first" % MAX_CLIENTS, 2, "max-clients")
    try:
        scopes = clean_scopes(pend.get("scopes") or list(DEFAULT_SCOPES))
    except Refused:
        _clear_pairing(home)
        raise
    pid, now = pend["pair_id"], int(clock())
    _write_key(home, pid, key)
    c = {"pub": pend["pub"], "passkey": pend.get("passkey"), "name": pend.get("name") or "phone", "fingerprint": fingerprint(pub),
         "scopes": list(scopes), "paired_at": now, "expires_at": now + CLIENT_DAYS * 86400, "last_seen": None,
         "state": "active"}
    cfg.setdefault("clients", {})[pid] = c
    cfg.pop("lockout", None)
    save_config(home, cfg)
    _clear_pairing(home)
    audit(home, "paired", clock=clock, pair=pid, fingerprint=fingerprint(pub), reason="scopes " + ",".join(scopes))
    return dict(c, pair_id=pid)


# ---------------------------------------------------------------- the session files: closing them
# A session's sealed file must not outlive the right to read it. Whoever takes that right away (revoke, off, a setting)
# FIRST makes it true on disk (the phone out of the config, enabled false, the hold), THEN takes files_lock, which waits
# for a write in flight in the console's process, and deletes what the record names. The relay asks files_open under the
# same lock right before each write, so nothing can be written after that.
FILES_LOCK_WAIT = 45                    # seconds to wait for a write in flight (one request may take 30)
FILES_TRIES, FILES_TRY_GAP = 3, 1       # tries at deleting what the record names, and the seconds between two
FILES_HOLD = 120                        # seconds no session file is written while a setting is being switched off


@contextlib.contextmanager
def files_lock(home, wait=0):
    """One writer or remover of session files at a time, across processes. Yields False when it was not had in time."""
    try:
        import fcntl
    except ImportError:                                    # no such lock here: files_open alone holds
        yield True
        return
    _ensure(home)
    fd = os.open(_path(home, "session-files.lock"), os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
    try:
        end, got = time.monotonic() + wait, False
        while not got:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                got = True
            except OSError:
                if time.monotonic() >= end:
                    break
                time.sleep(0.05)
        yield got
    finally:
        os.close(fd)                                       # closing lets the lock go


def files_open(home, pid, remote=None, clock=time.time):
    """May session files be written for this phone at this moment? The phone is still paired and has its key, the relay
    and its settings are on, mc_remote is on, and no switch-off is under way. Read fresh; anything unreadable is no."""
    try:
        cfg = load_config(home)
        return (pid in clients(cfg) and os.path.exists(key_path(home, pid)) and cfg.get("enabled") is True
                and setting_on(home) and (remote or (lambda: mc_remote_state(home)))()[0] is True
                and clock() >= float(_read_json(_path(home, "session-files.hold"), {}).get("until") or 0))
    except (Refused, OSError, TypeError, ValueError):
        return False


def session_files_left(home, pid=None):
    """How many session files the record says are on a server (of one phone, or of all); None: it cannot be read."""
    try:
        pairs = _read_json(_path(home, "session-files.json"), {}).get("pairs") or {}
        return sum(1 for p, folders in pairs.items() if pid in (None, p) for e in folders.values()
                   for s in ("home", "away") if e.get(s) is not None)
    except (Refused, OSError, AttributeError):
        return None


def clear_session_files(home, transport, clock=time.time, pid=None):
    """Delete every session file the record names (of one phone, or of all): up to FILES_TRIES times, each from the
    record as it is then. The caller has already closed them (files_open). -> session_files_left afterwards."""
    if transport is None or not session_files_left(home, pid):
        return session_files_left(home, pid)
    with files_lock(home, FILES_LOCK_WAIT):
        for n in range(FILES_TRIES):
            if n:
                time.sleep(FILES_TRY_GAP)
            try:
                import gt_phone_session_files
                f = getattr(transport, "parts", None)
                parts = list(f()) if callable(f) else [("away", transport)]
                store = gt_phone_session_files.SessionFiles(_path(home, "session-files.json"), clock, TransportError)
                for p in store.pairs():
                    if pid in (None, p):
                        store.drop(parts, p)
            except Exception:                              # noqa: BLE001 -- what is left is counted below
                pass
            if not session_files_left(home, pid):
                break
    return session_files_left(home, pid)


def left_words(left):
    """What to say about session files that are still there ("" when none is)."""
    if left == 0:
        return ""
    return "%s could not be deleted: the server was not reached. To try again: gt_phone_relay.py clear-files" % (
        "The sealed session files (their record cannot be read)" if left is None else "%d sealed session file%s" % (
            left, "" if left == 1 else "s"))


def close_session_files(home, clock=time.time):
    """For a switch-off that is about to be written (`clear-files`): no session file is written for FILES_HOLD seconds,
    and those that are there are deleted, while the network may still be used. -> what clear_session_files says."""
    _ensure(home)
    _write_private(_path(home, "session-files.hold"), json.dumps({"until": int(clock()) + FILES_HOLD}))
    return clear_session_files(home, _transport_or_none(home), clock)


def _clear_pairing(home):
    try:
        os.remove(_path(home, "pairing.json"))
    except FileNotFoundError:
        pass


def revoke(home, pid, clock=time.time, transport=None, left=None):
    """Remove one client (no presence: it only takes access away): its record and key FIRST, so that a relay in the
    middle of a pass writes no further session file for it, then its passkey record and, when a transport is given, its
    branch files (phone/in/<pid>/, phone/out/<pid>/ and its session files). -> True when it was there. `left`: a list
    that gets a line for each thing that could not be deleted."""
    left = [] if left is None else left
    cfg = migrate(home, clock)
    had = (cfg.get("clients") or {}).pop(pid, None) if PAIR_ID_RE.match(str(pid)) else None
    save_config(home, cfg)
    if PAIR_ID_RE.match(str(pid)):
        _mac_run_drop_pair(home, pid)
        _rm(key_path(home, pid))
        why = left_words(clear_session_files(home, transport, clock, pid))
        if why:
            left.append(why)
    if transport is not None and PAIR_ID_RE.match(str(pid)):
        parts = getattr(transport, "parts", None)
        if callable(parts):                                # two servers: each one emptied, one failing alone
            for _name, part in list(parts()):
                for d in (in_dir(pid), out_dir(pid)):
                    try:
                        for name, sha, _size in list(part.list_dir(d)):
                            part.delete("%s/%s" % (d, name), sha, "gt phone relay: client revoked")
                    except Exception:                      # noqa: BLE001 -- the other server is still emptied
                        left.append("Files in %s (%s server) could not be deleted." % (d, _name))
        else:
            for d in (in_dir(pid), out_dir(pid)):
                try:
                    for name, sha, _size in transport.list_dir(d):
                        transport.delete("%s/%s" % (d, name), sha, "gt phone relay: client revoked")
                except TransportError:
                    left.append("Files in %s could not be deleted." % d)
    _rm(os.path.join(relay_dir(home), "push", "%s.json" % re.sub(r"[^0-9a-f]", "", str(pid))[:16]))
    audit(home, "revoked", clock=clock, pair=str(pid)[:16], reason="removed" if had else "no such client")
    return bool(had)


def unpair(home, clock=time.time, transport=None, left=None):
    """`revoke --all`: forget every phone (no presence needed: it only takes access away). `left`: as revoke's."""
    cfg = migrate(home, clock)
    n = 0
    for pid in list(clients(cfg)):
        n += revoke(home, pid, clock, transport, left)
    _clear_pairing(home)
    for f in ("pair.key", "seen.json"):
        _rm(_path(home, f))
    return n > 0


def renew(home, pid, presence_ok, clock=time.time, machine=None):
    """renew <pid>: confirm_action("renew") passed at a terminal -> active, expires CLIENT_DAYS from now (never
    more), whether it had expired or not."""
    if presence_ok is not True:
        raise Refused("renewing a phone needs a fresh confirmation at the Mac (Touch ID)", 2, "presence")
    home_check(home, machine)
    cfg = migrate(home, clock)
    c = clients(cfg).get(pid)
    if c is None:
        raise Refused("no phone %s is paired (gt_phone_relay.py sessions)" % str(pid)[:16], 3, "unpaired")
    now = int(clock())
    c.update(expires_at=now + CLIENT_DAYS * 86400, state="active", expired_sent=False)
    save_config(home, cfg)
    audit(home, "renewed", clock=clock, pair=pid)
    return dict(c, pair_id=pid)


def setup(home, repo, branch, presence_ok, clock=time.time, machine=None, page_url=None, api=None, home_api=None,
          home_repo=None, home_branch=None, home_token_file=None):
    """Mark THIS Mac as the home Mac (binds its hardware id). Turns nothing on. repo: a private repository of the
    relay's own (never the bridge's), the away server; None keeps the stored one (its branch and api too), "none"
    removes it; page_url: where the phone page is hosted (kept for pairing from gt_ui); api: the GitHub API base,
    when it is not https://api.github.com. home_*: the parts of `home_server`; only what is given changes;
    home_api="none" removes it. The result must have a server."""
    if presence_ok is not True:
        raise Refused("setup needs a presence check at the Mac (Touch ID)", 2, "presence")
    cfg = load_config(home)
    given = (("api", home_api), ("repo", home_repo), ("branch", home_branch), ("token_file", home_token_file))
    hs, new_home = None, False
    if home_api != "none" and any(v is not None for _k, v in given):
        hs = dict(cfg["home_server"]) if isinstance(cfg.get("home_server"), dict) else {}
        for k, v in given:
            if v is not None:
                hs[k] = v
        hs.setdefault("branch", BRANCH_DEFAULT)
        new_home = True
    home_set = new_home or (home_api != "none" and "home_server" in cfg)
    away = repo is not None and repo != "none"
    if away:
        if not REPO_RE.match(repo or "") or not BRANCH_RE.match(branch or "") or branch == "main":
            raise Refused("give --repo OWNER/NAME and a branch other than main")
        why = _repo_problem(home, repo) or (_page_url_problem(page_url) if page_url is not None else None) or \
            (_api_problem(api) if api is not None else None)
    else:
        if not home_set and not (repo is None and "repo" in cfg):
            raise Refused("give --repo OWNER/NAME and a branch other than main")
        why = _page_url_problem(page_url) if page_url is not None else None
    if why:
        raise Refused(why)
    if new_home:
        miss = [opt for k, opt in (("api", "--home-api"), ("repo", "--home-repo"),
                                   ("token_file", "--home-token-file")) if not hs.get(k)]
        if miss:
            raise Refused("the home server is not complete: give %s" % ", ".join(miss))
        why = _servers_lib().gitea_problem(hs.get("api"), hs.get("repo"), hs.get("branch"), hs.get("token_file"))
        if why:
            raise Refused(why)
    mid = machine() if callable(machine) else (machine if machine is not None else machine_id())
    if not mid:
        raise Refused("this machine's hardware id cannot be read: the relay runs on the home Mac only", 3, "not-home")
    if away:
        cfg.update(home=True, machine=machine_hash(mid), repo=repo, branch=branch, enabled=False, v=1)
        for k, v in (("page_url", page_url), ("api", api)):
            if v is not None:
                cfg[k] = v
    else:
        if repo == "none":
            for k in ("repo", "branch", "api"):
                cfg.pop(k, None)
        cfg.update(home=True, machine=machine_hash(mid), enabled=False, v=1)
        if page_url is not None:
            cfg["page_url"] = page_url
    if home_api == "none":
        cfg.pop("home_server", None)
    elif new_home:
        cfg["home_server"] = hs
    save_config(home, cfg)
    audit(home, "setup", clock=clock, repo=str(cfg.get("repo", "")), branch=str(cfg.get("branch", "")))
    return cfg


def set_enabled(home, on, presence_ok=False, clock=time.time, machine=None):
    """on needs presence and the home check; off never does (the kill switch)."""
    cfg = load_config(home)
    if on:
        if presence_ok is not True:
            raise Refused("turning the relay on needs a presence check at the Mac (Touch ID)", 2, "presence")
        cfg = home_check(home, machine)
        cfg.pop("lockout", None)
    cfg["enabled"] = bool(on)
    save_config(home, cfg)
    audit(home, "on" if on else "off", clock=clock)
    return cfg


# ---------------------------------------------------------------- command line

def _human_terminal():
    if os.environ.get("CLAUDECODE") or os.environ.get("CLAUDE_CODE_SESSION_ID"):
        raise Refused("this command refuses inside an agent session; run it in a plain terminal")
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise Refused("this command needs a terminal")


def _reexec_with_crypto():
    """The page's Run box starts this under whatever python the console server uses, which may lack `cryptography`
    (owner, 2026-11-19: the window opened the QR then closed on exit 3). Look for another python on this Mac that has
    it and run the same command there; never installs anything. Returns only when none is found."""
    try:
        import cryptography  # noqa: F401
        return
    except ImportError:
        pass
    if os.environ.get("GT_RELAY_REEXEC"):
        return
    import glob
    import shutil
    import subprocess
    cands = [shutil.which("python3"), "/usr/bin/python3", "/opt/homebrew/bin/python3", "/usr/local/bin/python3"]
    cands += sorted(glob.glob(os.path.expanduser("~/.venvs/*/bin/python")))
    seen = {os.path.realpath(sys.executable)}
    for c in cands:
        if not c or not os.path.isfile(c) or os.path.realpath(c) in seen:
            continue
        seen.add(os.path.realpath(c))
        try:
            ok = subprocess.run([c, "-c", "import cryptography"], capture_output=True, timeout=20).returncode == 0
        except (OSError, subprocess.SubprocessError):
            continue
        if ok:
            os.execve(c, [c] + sys.argv, dict(os.environ, GT_RELAY_REEXEC="1"))
            return                                          # (execve does not come back)


def pair_notes(home, pid, clock=time.time):
    """What the pair command says after pairing `pid`: each other active pairing and how to take it away."""
    other = [r for r in sessions(home, clock) if r["pid"] != pid and r["state"] == "active"]
    return "".join("still paired: %s (%s, rights %s). To remove it: gt_phone_relay.py revoke %s\n"
                   % (r["pid"], str(r["name"])[:32], ",".join(r["scopes"]), r["pid"]) for r in other)


def _cmd_pair(a, home, out):
    import gt_bridge_qr as qr
    _human_terminal()
    _reexec_with_crypto()
    cfg = home_check(home)
    scopes = clean_scopes(a.scopes)
    require_mc_remote(home)
    if "live" in scopes:
        out.write(LIVE_WORDS + "\n\n")
        out.flush()
    ok = confirm_action(home, "pair", {"scopes": ",".join(scopes)})
    info = pair_begin(home, a.page_url, ok, scopes=scopes)          # None: the page address setup kept
    t = transport_for(cfg)
    out.write("WARNING: anyone who scans this QR code within %d s can try to pair. Show it only to your own phone.\n"
              % PAIR_SECONDS)
    out.write(qr.render_terminal(qr.encode(info["link"])))
    out.flush()
    state = {"state": "waiting"}
    try:
        while state["state"] == "waiting":
            time.sleep(5)
            state = pair_poll(home, t)
    finally:
        out.write("\x1b[2J\x1b[3J\x1b[H")
    if state["state"] != "ready":
        raise Refused("pairing %s" % state["state"])
    code = input("Type the six-digit code your phone (%s) shows: " % state.get("name"))
    phone = pair_confirm(home, code)
    out.write("paired: %s (%s), key fingerprint %s, rights %s, until %s. Turn the relay on with: gt_phone_relay.py "
              "on\n" % (phone["name"], phone["pair_id"], phone["fingerprint"], ",".join(phone["scopes"]),
                        time.strftime("%Y-%m-%d", time.localtime(phone["expires_at"]))))
    out.write(pair_notes(home, phone["pair_id"]))


def _day(t):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(t)) if isinstance(t, (int, float)) else "?"


def _transport_or_none(home):
    """The branch, to delete a revoked client's files; None when it cannot be reached or mc_remote is off (review
    L3: nothing reaches GitHub without it; the local forget still happens and the branch files stay)."""
    if not mc_remote_state(home)[0]:
        return None
    try:
        return transport_for(home_check(home))
    except (Refused, KeyError):
        return None


def main(argv=None, out=None, home=None):
    out = out or sys.stdout
    home = home or os.path.expanduser("~")
    p = argparse.ArgumentParser(prog="gt_phone_relay.py", description="The phone path for the gt_ui console, "
                                "relayed through GitHub (home Mac only).")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("setup")
    s.add_argument("--home-mac", action="store_true", required=True)
    s.add_argument("--repo", help="the away server's GitHub repository, OWNER/NAME (none removes the away server)")
    s.add_argument("--branch", default=BRANCH_DEFAULT)
    s.add_argument("--home-api", help="the home server's API base, https://HOST/api/v1 (none removes the home "
                                      "server)")
    s.add_argument("--home-repo", help="the home server's repository, OWNER/NAME")
    s.add_argument("--home-branch", help="the home server's branch (default %s; never main)" % BRANCH_DEFAULT)
    s.add_argument("--home-token-file", help="the path of a private file on this Mac that holds the home server's "
                                             "token (the token itself is never given here)")
    s.add_argument("--page-url", help="where the phone page is hosted (https; kept for pairing)")
    s.add_argument("--api-base", help="the GitHub API base when it is not %s" % API_DEFAULT)
    s.add_argument("--create-branch", action="store_true", help="also create the orphan branch on GitHub")
    s = sub.add_parser("pair")
    s.add_argument("--page-url")
    s.add_argument("--scopes", default=",".join(DEFAULT_SCOPES),
                   help="comma list of: %s (fixed for the pairing's life)" % ", ".join(PAIRABLE_SCOPES))
    s = sub.add_parser("renew")
    s.add_argument("pid")
    s = sub.add_parser("revoke")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("pid", nargs="?")
    g.add_argument("--all", action="store_true")
    for c in ("on", "off", "unpair", "status", "sessions", "clear-files"):
        sub.add_parser(c)
    s = sub.add_parser("audit")
    s.add_argument("--last", type=int, default=20)
    a = p.parse_args(argv)
    try:
        if a.cmd == "setup":
            _human_terminal()
            away = None
            if a.create_branch:                             # only ever the GitHub (away) branch
                if a.repo is None:
                    stored = load_config(home)
                    if stored.get("repo") and stored.get("branch"):
                        away = (str(stored["repo"]), str(stored["branch"]), stored.get("api"))
                elif a.repo != "none":
                    away = (a.repo, a.branch, a.api_base)
                if away is None:
                    raise Refused("--create-branch makes the away server's GitHub branch only, and no away server "
                                  "is set: give --repo OWNER/NAME")
                require_mc_remote(home)                     # GitHub is a network path: mc_remote first (review L3)
            more = {k: v for k, v in (("home_api", a.home_api), ("home_repo", a.home_repo),
                                      ("home_branch", a.home_branch), ("home_token_file", a.home_token_file))
                    if v is not None}
            done = setup(home, a.repo, a.branch, confirm_action(home, "relay_setup"), page_url=a.page_url,
                         api=a.api_base, **more)
            if a.create_branch:
                made = GhTransport(away[0], away[1], api=away[2]).create_branch()
                out.write("branch %s %s\n" % (away[1], "created" if made else "already there"))
            if not isinstance(done, dict):
                done = {"repo": a.repo, "branch": a.branch}
            named = []
            hs = done.get("home_server")
            if isinstance(hs, dict):
                named.append("home (%s, branch %s)" % (hs.get("repo"), hs.get("branch")))
            if done.get("repo"):
                named.append("away (%s, branch %s)" % (done.get("repo"), done.get("branch")))
            if a.home_api is not None:                  # the published page's policy names the home server, or none
                out.write("publish the phone page again (gt_phone_repos.py apply): it connects to the home server it "
                          "was published for, and to GitHub\n")
            out.write("this Mac is the home Mac for the phone relay: %s; nothing is on yet\n" % ", ".join(named))
        elif a.cmd == "pair":
            _cmd_pair(a, home, out)
        elif a.cmd == "on":
            _human_terminal()
            require_mc_remote(home)
            set_enabled(home, True, confirm_action(home, "relay_on"))
            out.write("relay on%s\n" % ("" if setting_on(home) else
                                        "; the phone_relay setting is still off (gt_settings.py set phone_relay on)"))
        elif a.cmd == "off":
            set_enabled(home, False)                        # first: a relay in another process writes no more files
            left = left_words(clear_session_files(home, _transport_or_none(home)))
            out.write("relay off\n" + ("note: %s\n" % left if left else ""))
        elif a.cmd == "clear-files":
            left = left_words(close_session_files(home))
            out.write((left or "no session file is left on the server") + "\n")
            return 4 if left else 0
        elif a.cmd == "renew":
            _human_terminal()
            if not PAIR_ID_RE.match(a.pid or ""):
                raise Refused("give the phone's pid (gt_phone_relay.py sessions)")
            c = renew(home, a.pid, confirm_action(home, "renew", {"pair_id": a.pid}))
            out.write("renewed %s until %s\n" % (a.pid, time.strftime("%Y-%m-%d", time.localtime(c["expires_at"]))))
        elif a.cmd in ("unpair", "revoke"):
            t = _transport_or_none(home)
            if t is None:
                out.write("note: the branch was not reached (mc_remote off, or not set up); its files for the "
                          "phone stay there\n")
            left = []
            if a.cmd == "unpair" or a.all:
                out.write("every phone forgotten\n" if unpair(home, transport=t, left=left) else
                          "no phone was paired\n")
            else:
                out.write("phone %s revoked\n" % a.pid if revoke(home, a.pid, transport=t, left=left) else
                          "no phone %s was paired\n" % str(a.pid)[:16])
            for why in left:
                out.write("note: %s\n" % why)
        elif a.cmd == "sessions":
            for r in sessions(home):
                out.write("%s  %-12s %s  scopes %s  passkey %s  paired %s  expires %s  last seen %s  %s\n" % (
                    r["pid"], str(r["name"])[:12], r["fingerprint"], ",".join(r["scopes"]),
                    "yes" if r["passkey"] else "no", _day(r["paired_at"]), _day(r["expires_at"]),
                    _day(r["last_seen"]) if r["last_seen"] else "never", r["state"]))
        elif a.cmd == "status":
            out.write(json.dumps(indicator(home), sort_keys=True) + "\n")
        elif a.cmd == "audit":
            raw = _read_private(_path(home, "audit.jsonl"), 4 * 1024 * 1024) or b""
            for line in raw.decode("utf-8", "replace").splitlines()[-max(1, min(a.last, 1000)):]:
                out.write(line + "\n")
    except Refused as exc:
        sys.stderr.write("gt_phone_relay: %s\n" % exc)
        return exc.rc
    except TransportError as exc:
        sys.stderr.write("gt_phone_relay: %s\n" % exc)
        return 4
    return 0


if __name__ == "__main__":
    sys.exit(main())
