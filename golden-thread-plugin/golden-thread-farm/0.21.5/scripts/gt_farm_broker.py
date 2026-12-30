#!/usr/bin/env python3
"""gt_farm_broker.py -- the farm's query broker (gt-farm 0.21.5, design 30). Standard library only.

    gt_farm_broker.py serve [--dir DIR]          the broker on a Unix socket (macOS, Linux)
    gt_farm_broker.py serve --stdio              the same protocol over stdin/stdout (a private child; Windows v1)
    gt_farm_broker.py status [--dir DIR]         is a broker running (exit 0) or not (exit 1)
    gt_farm_broker.py stop [--dir DIR]           stop it (it drains active requests first)
    gt_farm_broker.py submit REF [--class CLASS [--engine NAME]] [--exclude NAME...] [--strength small|mid|top]
                                                 hand the broker one farm packet, ~/.gt-scratch/farm/REF (U10; what
                                                 gt-vault's farm_packet_submit runs); with a task class DART picks
                                                 the calibrated standing row (FARM PACKETS BY CLASS), never one named
                                                 by --exclude (with --class and no --engine: an engine the job already
                                                 tried) or of its model; --engine with a class names the engine for
                                                 this one request (ENGINE OVERRIDE); one JSON answer
    gt_farm_broker.py job CLASS FILE             one farm_job (U11, variant V): shipped class CLASS over the signed
                                                 manifest's file FILE (what gt-vault's farm_job runs); one JSON answer
    gt_farm_broker.py ask ENGINE                 Quick Ask (gt 0.23.0): the question typed by the owner, read from
                                                 STDIN only, to one hosted row; one JSON answer (see QUICK ASK)
    gt_farm_broker.py engines                    the engine list (names, local flag, transport); one JSON line

Why: a farm program closes its environment (gt_farm_env.enter), and egress refuses a process that never did. A
library caller (gt_vault_answer) therefore cannot send. This file IS a farm entry point; it is the only process on
the query path that reads keys and calls gt_farm_egress.open_url. Callers speak a tiny protocol to it and never send
themselves (BrokerClient imports no farm module).

Protocol: one JSON object per line, UTF-8, one request and one response per connection (stdio: one per line, in
turn). Request {"v":1,"token":..,"op":"engines|probe|chat|packet|job|ask|grade|retire" (grade: op_grade),"engine":NAME,"payload":{..},"timeout":S}.
Response {"ok":true,..} or {"ok":false,"code":..,"message":..} (a held hosted request adds "pending_id"). The set of
operations is closed: `engines` (names, the
local flag and the transport), `probe` (reachable, n_ctx; a LOCAL row only), `chat`, `packet` (U10: payload
{"ref": NAME}, {"ref": NAME, "class": TASK CLASS}, {"ref": NAME, "class": TASK CLASS, "exclude": [NAME, at most
MAX_EXCLUDE]} or {"ref": NAME, "class": TASK CLASS, "engine": NAME} and no other key (a class without an engine may add "prefer", an engine to try first when DART offers it anyway); see FARM PACKETS and ENGINE
OVERRIDE; `exclude` names engines a job already tried, which DART leaves out with every row of their models) and `job` (U11: payload exactly {"class", "file"} and no
engine; see FARM JOBS) and `ask` (payload exactly {"engine", "text"} and no top-level engine; see QUICK ASK). There
is no write, exec or URL operation: a client names an engine by its name, never an address.

FARM PERIOD (J4). Every hosted send checks `period_check()` before anything is sent. The signed period record lives at
`SPEND_DIR/period.json` (beside `off.json` and `lockdown.json`) and must verify under `verify_farm_period` with
`wall() < ends_at`; otherwise the send is refused with `no_period`. Local rows are not checked.

LOCKDOWN (J6). A volume of hosted sends, a run of secret-scan hits or a run of unknown engines trips a lockdown:
`lockdown_note(kind)` counts the event under spend.lock and, when a threshold is reached, writes lockdown.json
itself (alerting the owner once per new record) and refuses the send. The counts live in `SPEND_DIR/lockdown-counts.json`
and are never cleared. A lockdown is cleared only by `lockdown_clear()`: a new signed period whose `lock` names the
lockdown record's id removes lockdown.json; anything else leaves it, and off.json present means nothing is cleared.

SERVICE (J7). `serve --service` runs the broker as the farm service: hosted sends need a daily cap unless
`farm_require_cap` is off, the Mac is kept awake while sending, and a second broker is refused in the default
folder while the LaunchAgent service is installed.

QUICK ASK (gt 0.23.0, plan 10.2). `ask` {engine, text}: one question the owner typed in the console (1-4000
characters, newline the only control), sent to a HOSTED row of the signed manifest as exactly one user message,
max_tokens ASK_MAX_TOKENS and temperature ASK_TEMPERATURE (signed extras that would change those are refused). The
P1-P4 gate runs first, the scrub, the Releasable gate and send_one's refusals as for a vault answer. Typed text is
proven by no source, so EVERY ask is held for the owner's approval of its exact bytes as above: no L2 window and no
unattended grant carries one. L5 is refused, never held. A per-call cap is REQUIRED:
console_quick_ask_cap_usd (default 0.05; 0 or an unreadable value turns hosted asks off) against the estimate of
the frozen request's bytes/4 prompt tokens plus ASK_MAX_TOKENS; no price refuses. The daily cap still applies. The
answer is returned to the caller only; nothing of the question is kept but the pending record a hold writes and the
audit's HMAC digest.

TWO KINDS OF ROW (hosted vault answers, design rev 4, unit U5).
  * LOCAL rows come from the services table: only `local: yes` rows whose every host is on this machine
    (gt_farm_egress.is_local), with transport `chat-completions` and api `openai-chat`. Their chat is an OpenAI-style
    body (messages, max_tokens clamped to 4096, temperature, response_format; the row's model forced). They are not
    level-checked. A hosted row in the services table is NEVER served (K1).
  * HOSTED rows come ONLY from the owner-signed farm manifest (gt_farm_corpus_lib.load_current: its signature holds
    under the enrolled platform key): name, exact base_url, model, the key reference, the provider extras, and the
    origin, Hugging Face repo and api, all as signed. The signed extras are the ones sent; the Hugging Face gate
    (ADR-49's first-party exemption included) and the adapter judge the signed origin, repo and api, never the
    services table's. A manifest row wins over a table row of the same name. No manifest (or one signed before rows
    carried origin, hf_repo and api: re-sign it): no hosted row. The broker never probes a hosted row (K3: refused
    before any contact); its context comes from its calibration.
  * A MEDIA ADAPTER (gemini-image) makes a picture: freeze builds base_url/interactions' body from the checked
    messages, media_result checks the PNG and writes it to ~/.gt-scratch/farm/out/ (a descriptor is returned, never
    the bytes), and broker_media_daily_cap_usd with a per-unit price must both be set (media fails closed; the
    unit price is the reserve and stands unless the provider answered 4xx or the egress gate refused before sending).
    The cap is ONE total for all media rows. The output folder is reached by an openat walk with no link followed
    (open_out_dir) before anything is reserved or sent. gt_farm_media_calib's picture probes are calibration packets:
    each goes only to a row that makes pictures, and not at all without a media cap and unit price.
  * TWO ADAPTERS for a hosted text row: openai-chat (POST base_url/chat/completions) and chatgpt-plan, the ChatGPT-plan
    sign-in (key_ref chatgpt-plan, the token from gt_chatgpt_login through gt_farm_send.load_key): POST
    base_url/responses with the adapter's body (instructions, input, store false, stream true) built by freeze from
    the same scrubbed messages, its event stream read under the same cap and deadline and turned into one
    openai-chat-shaped reply (plan_reply). Every check (scrub, secret scan, Releasable gate over the frozen bytes,
    level, wire/egress, spend, reply model) runs the same. The plan adapter binds no schema: a body with a
    response_format (a vault answer) is refused for a plan row, never sent with the schema dropped.

A HOSTED CHAT IS BUILT HERE, NEVER FORWARDED (K3). Its payload is exactly one of
    {"template": "vault-answer-v2", "grammar": {"t": i, "slot": "<vault-relative path>"}}
    {"template": "vault-answer-v2", "question": "<one canonical line>"}
and nothing else (passages, temperature, max_tokens, messages, response_format, sources: bad_request). The grammar
question is shipped sentence i (templates/packet-scaffold.json `vault_answer_template.grammar`) with {T} replaced by
the title (file name without .md) of an OWNER-written page of the manifest; the free-text question is
gt_farm_levels.canon_question's one line. The PASSAGES are retrieved here, a pure function of (the question, the
manifest's snapshots, sealed code): gt core's gt_vault_answer.snapshot_passages over the snapshot bytes
(gt_farm_corpus_lib.read_snapshot, each checked against its sha256); the live vault, its index.md and its
supersession notes are never read for the body. Passages are sorted by (path, first line), rendered with each
blank-line run as one blank line, and lettered [A], [B] ..; temperature (0) and max_tokens (HOSTED_MAX_TOKENS) are
constants. The reply carries `passages` (id, path, heading, lines, text) for the caller to check its citations.

THE GATE (U0). First in every hosted chat (before the body is built, on every route) and every packet:
gt_farm_hostgate.check, preconditions P1 (sandbox mode on, an OS sandbox here: off on native Windows), P2 (a platform
factor enrolled; under hosted_gate standard an authenticator code where none is), P3 (the row is the current signed manifest's, its key a file in the keys folder) and P4 (the keys
folder read-denied to the session, no provider host on its allow lists), with the settings read once per request.
Any failure or error: hosted_off naming the precondition.

ROUTES. UNATTENDED: a grammar request while the manifest's `unattended` block is live (not expired) and names this
engine; its passages come from owner-written pages only (R7). It must release at L1 (gt_farm_send.release with
accepts L1: the sentence is the broker's own line, every other line a reviewed source line or scaffold), and it
counts against the block's U a day and UNATTENDED_GAP_S between two (unattended.json in SPEND_DIR, one fixed folder;
a damaged counter refuses for the rest of the day). ATTENDED: a free-text question, or a grammar request with no
live grant: inside an owner-opened L2 window it is released as L2 and sent (not counted); otherwise it is HELD for
the owner's approval of its exact frozen bytes. L5 is refused on every route and never held.

THE WINDOW IS THE UNLOCK AUTHORITY'S (U10). The owner opens it with one Touch ID or Windows Hello in
`gt_farm_approve.py window` (confirm_action farm_window_open): it lives in the authority's memory only (a restart
closes it), names one signed engine with its host and model, and has a byte budget. The broker asks
farm_window_status (never the farm's l2-window.json, which the in-session senders still use and a session outside
sandbox mode can write); a window counts only for the engine, host and model of this signed row. After the level
release it spends the frozen body's length from THAT window (farm_window_take {engine, nbytes, window_id}); a take
that fails (budget spent, window gone or replaced) holds the request for approval instead. THE PURGE RULE
(window_listed): once the answer is back, the window must still be listed under the same id and the authority's same
`started`; otherwise the answer is discarded, never released (window_closed).

HELD REQUESTS (unit U7b). A held request is answered `needs_approval` with a `pending_id` (32 hex, derived from the
engine and the frozen bytes, so the same question over the same snapshots is the same request; a Quick Ask's id is
ask_id's, one per hold: see op_ask; a request that names its engine is held under a 40 hex id instead, override_id
over the class, the engine, the calibrated bit and the frozen bytes, which only that route takes), and its frozen bytes
are written as PENDING_DIR/<id>.json (one fixed folder whatever --dir says, mode 600; at most PENDING_MAX, each
gone after PENDING_TTL_S). The owner opens `python3 -I <installed gt_farm_approve.py> approve <id>` at their own
terminal: it shows those bytes through gt_farm_render and has the unlock authority record, with one Touch ID or
Windows Hello, an approval bound to the pending id, the engine, its signed host and model and the FULL sha256 of
the shown bytes (farm_send_decide). The caller then asks the SAME question again: the broker rebuilds the body
(every check above runs again), and only when no window is open and it is not L5 does it take the approval
(farm_send_take: one take, popped whatever its answer) for the sha256 of the bytes it just built. Approved for this
engine, host and model: those bytes are sent once. Anything else: held again. The broker never sends bytes read
back from a pending record, and the scrub's originals are never written down.

FARM PACKETS (U10, design rev 4 K3; since 2026-11-26 the calibration probes only, see CALIBRATED ENGINES ONLY).
`packet` {ref} is gt-vault's farm_packet_submit: REF is one plain file name
(PACKET_REF) in ~/.gt-scratch/farm/ (a folder of yours, mode 700), opened without following a link, a regular file of
yours with one link, at most PACKET_MAX bytes of UTF-8, and a farm packet (gt_farm_send.packet_task). The caller names
no engine and no parameter: the engine is the signed manifest's row for class `default`, else its only row. The body
is the farm's own (gt_farm_send.packet_messages, temperature 0, PACKET_MAX_TOKENS), scrubbed and gated as above.
No unattended grant carries a packet. Inside an owner window for that engine (design 21, owner decision 2026-11-23)
it is released at the level rules (L2 under that window id) and spends its frozen bytes from that window's budget,
with the purge rule as above; with no window, or a take that fails (over budget, window gone or replaced), it is
HELD for the owner's approval of its exact bytes (needs_approval). L5 is refused, never held. The approved re-submit
of the same file sends once. `gt_farm_send.py ladder` rung 3 is a caller of this route.

FARM JOBS (U11, variant V, design rev 4 K6). `job` {class, file} is gt-vault's farm_job. CLASS is one of the
farm_job classes shipped in templates/packet-scaffold.json `farm_job_classes` (gt_farm_corpus_lib.job_contracts): a
FIXED contract (system text, input label, temperature, max_tokens) with no slot; the engine is the ONE row the signed
manifest's `classes` binds to it (no fallback; the model is that row's). FILE is a vault-relative path of the
manifest; its reviewed snapshot is sent whole, blank-line runs as one blank line, cut by the fixed rule when longer
than JOB_INPUT_CHARS: whole lines from the top while they fit (a first line that does not fit is refused); the
session chooses neither the cut nor any other byte. The gate, scrub, Releasable gate, wire gate, key, rate check,
send_one's refusals (with the class) and the level run as for a vault answer, the contract's lines counting as the
broker's own lines for this job only (never the vault-answer scaffold). ROUTES: UNATTENDED when the file is
owner-written (R7), the manifest's unattended block is live and names the class's engine: released at L1, counted
against the same U and rate as the grammar questions (unattended_take); past U the job needs the owner instead.
Otherwise ATTENDED: inside an owner window for that engine, else held for approval of its exact bytes
(hold_for_approval, its own page and token cap). L5 is refused, never held. A ladder climb is a new request.

FARM PACKETS BY CLASS (DART, owner rulings 2026-11-26). `packet` {ref, class[, exclude]}: the sender names a task
class (and at most MAX_EXCLUDE engines it already tried, which DART leaves out with every row of their models; and
optionally a `strength`, small, mid or top: exactly that one, an unknown word refused),
and with {ref, class} no engine (`default`, the manifest's packet binding, is not a task class). The rows on offer
are the signed STANDING rows, narrowed to the row the manifest's `classes` binds to that class when it binds one
(gt_farm_corpus_lib.class_rows); this route never holds a packet. Only rows CALIBRATED for the class get a turn
(gt_farm_corpus_lib.class_calibration: gt_farm_calibration.automatic_ok over the row's model); with none, the answer
is `not_calibrated` with `uncalibrated` (the offered rows with no calibration for the class) and nothing is sent: no
fallback to an uncalibrated default, and nothing is calibrated here. DART (gt_farm_next.pick, op_packet_class) orders
the calibrated rows; its filters can only rule rows out. Then every check of the standing route runs on the CHOSEN
row (P3 for that row, scrub, Releasable gate, hosted_checks with the class, level release, key, rate); a row refused
before any contact is skipped and the next one in DART's order is tried, each skip named in the answer. Once send()
starts for a row nothing else is tried: a packet never reaches a second engine. Without a class only a shipped
calibration probe goes (CALIBRATED ENGINES ONLY, below).

ENGINE OVERRIDE. `packet` {ref, class, engine} is op_packet_override. The same prelude as the class route (the P1-P4
gate, the packet, its level, the class cap), then the named signed row only (engine_config if the manifest has no such
row; wrong_media_type if its adapter makes another media kind). A CLASS PICKED BY SAMPLING (farm-ladder.tsv `pick`
`sampled`, gt_farm_next.class_policy) has no pick of its own to match, each draw being new: DART is not asked and a
named engine is ALWAYS held, so asking again can never send it. Otherwise DART is asked with a dry run. When the
named engine is inside DART's current comparable set (the engines that share the class's work now, whoever's turn it
is: gt_farm_next.comparable), standing, calibrated and cleared, a real pick is taken and, if it is still inside, the
packet goes to it as the class route sends one (the result says override false). Outside the set it is held, the same
on every retry. Otherwise every check of the row runs, plus the forbidden-terms
check on the scrubbed text, and the request is HELD for the owner's approval of its exact bytes: no standing release,
window, unattended grant or approval-off setting, and no level release before the approval. The approval is used once.
A held override writes an `override` line to DART's log, and the approved send's log line names the override.

CALIBRATED ENGINES ONLY (owner ruling 2026-11-26 09:04). No real work reaches an engine that is not calibrated for it
(calibration_refusal: gt_farm_calibration.automatic_ok, a hosted row by its signed model, a local row by a probe):
a vault answer (hosted `chat`, and a local row's `chat`, which is gt_vault_answer's local route) needs the class
quote-extract (VAULT_ANSWER_CLASS: the probe class that is exactly "copy the passages that answer the question"); a
farm_job needs its own class (the shipped job classes are calibration classes); a packet needs a task class and goes
by DART to calibrated standing rows. A refusal is `not_calibrated` with `uncalibrated` [the engine], before any key
or contact and before any hold. THE ONE EXCEPTION is calibration, which the user asks for: a packet without a class
goes ONLY when its bytes are one of gt-farm's shipped calibration probe packets (calibration_packets), to the signed
default row, under the FARM PACKETS rules above (standing, else an owner window, else held for the owner; approval
off never carries one: a probe is L2). So a session can send nothing of its own that way. Quick Ask (`ask`) is not
judged by calibration: the owner types it and approves every ask's exact bytes.

APPROVAL OFF (design 21, owner decision 2026-11-23). An attended vault answer, packet or job with no window open that
would be held is instead released at L1 (hosted_release accepts L1: the scrub, the credential scan, the level rules,
exactly as the unattended route) and sent, under the rate check and the spend cap, ONLY when approval_off holds: its
level is L1 or lower (a farm packet file: L0), the owner set `approval off` for this engine in their service table through
gt_farm_table_write.py (gt_farm_hostgate.engine_approval honours it only from an owner-stamped table), and the frozen
bytes fit the engine's byte budget. L2 keeps its rules (a window, or approval of its exact bytes), L5 is refused, a job
past a spent unattended U is held, and a Quick Ask is always held. The reply stays untrusted. A packet is below L2 only
through its sources header (design 46 part 2): see PACKET LEVEL.

DATA LEVELS L3, L4 AND L6 (gt_farm_levels.LOCAL_ONLY). Wherever this text says L5 is refused and never held, L3 (own
code), L4 (has a password: no hosted engine, trusted or not) and L6 (the owner's
block) are too: no packet, vault answer, job or ask is sent, held, windowed or counted for one,
and no class cap opens it. A hosted agent run (gt_farm_agent_snapshot) takes L3 and refuses L4, L5 and L6.

ENGINE MARKS (DART B4, D6; release_policy, the one rule). On every route, after the level, the LOCAL_ONLY levels and
the class cap, the engine's `trusted` and `cleared` marks are read (gt_farm_hostgate.engine_policy: on a machine that
can sign, the signed manifest's trust marks and nothing else, owner 2026-11-30; elsewhere the owner-written service
table; either way the engine of that name, address and model), and send() asks once more before anything is
contacted. UNTRUSTED (the state of a new row): only L0 of a class whose `untrusted` cell in the vault's
farm-ladder.tsv is `yes`; no override, never held. A Quick Ask and a local row's chat are therefore refused to it. ONE
EXCEPTION (owner decision 2026-11-30): gt's shipped calibration tests, fixed public text, go to it: a classless packet
that is byte for byte a shipped test packet, and a grading (shipped scenario; a test run says pass or fail). A local
row's chat carries vault pages of any level, so it also needs a trusted engine cleared L3. The rule is
gt_farm_hostgate.clearance, which the send routes ask too. ABOVE `cleared`: nothing goes by a standing permission, a window, an unattended grant or
approval-off. A vault answer, job, ask, probe or named engine is HELD for the owner's approval of its exact bytes and
logged (DART's log, `uncleared`); the class route, a local chat, a grading and an agent run have no hold and refuse.
L4 to L6 are never held; a local engine cleared below L3 takes none of them. gt_farm_item's `build`, which writes a
packet for the user to hand over, is no broker route and is not covered here.

PACKET LEVEL (design 46 part 2, N4). A packet FILE may start with gt_farm_levels' sources header (SOURCES_OPEN, one
absolute path per line, SOURCES_CLOSE, then `### TASK`); the header is never sent. The broker reads it
(gt_farm_levels.packet_sources: a malformed header names nothing) and works the level out with
gt_farm_send.packet_file_level, the ladder's own prediction: the TASK classed alone before the system prompt is added,
then the messages as sent (the farm's system line ships as scaffold), byte for byte against those sources only; no
stamp file is read. With approval off only an L0 packet is sent unattended; an L1 one (reviewed vault notes) is held
(owner 2026-11-26). A numbered line is proven only when its number is that line's real number in the named source; a
published gt file under the signed source root is L0 while the never-send list holds a word; a secrets-scan hit is L4
(a vague finding alone) or L5, on every route: no hosted row is ever sent one, the owner's trusted mark (local engines
only, gt_farm_hostgate) counting for nothing here.

LEVEL PROOF SOURCES. The level release proves the outgoing lines against the LIVE vault paths of the passages'
files (the configured vault + the manifest path). A file is L1 only while its live bytes are the reviewed bytes and
no session wrote it since (gt_farm_corpus_lib.reviewed_live), so these are the snapshot bytes; a page edited after
its review makes the request L2 (refused unattended, held or windowed attended) until the owner reviews it again.
Live state can only refuse a request, never change its bytes.

HOSTED ROWS pass the farm's own send checks, through the farm's own functions, never a copy of their rules:
gt_farm_send.context_guard, orchestrate_refusal, hf_refusal and bugcheck_refusal (send_one's order), the
transport/adapter check, then gt_farm_send.release over the whole outgoing text (scrub, Releasable gate, forbidden
terms, gt_farm_levels.packet_level with the sources, gt_farm_levels.decide: L5 never, L2 only inside an open L2
window), then gt_farm_levels.released / take_send, and a `hosted send` line in the farm's level log when the request
is about to leave. The outgoing body is the scrubbed one and the reply is unscrubbed (gt_farm_send.unscrub_obj). The
Releasable gate (gt_farm_send.gate) runs over the WHOLE serialised outgoing body for every row. The outbound body is
built ONCE as immutable bytes (signed extras and endpoint fixes included); the gate reads those bytes and the same
bytes are sent (the max_output_tokens retry renames one field of them and changes no text). The audit records an
HMAC digest of the question, route, engine, class and sources (key: BROKER_DIR/digest.key, mode 600), never the
question.

SPEND (owner ruling 2026-11-21): `broker_daily_cap_usd` (gt setting, default 0 = no cap) caps each hosted engine per
local calendar day, priced with the farm's price table (gt_farm_send.usd_spent, F5); a hosted row with no price is
refused while a cap is set. Before a send the broker RESERVES an estimate (request chars/4 prompt tokens plus
max_tokens) under spend.lock and refuses when the day's spend plus that reserve would pass the cap (P2 #6;
spend_cap_reached, no amounts); afterwards it settles to the charge, also when a reply lands after the caller's
deadline (F4), so the cap is passed only by what a settled charge exceeds its reserve. The charge never trusts the engine alone (F2): per side, max(reported tokens, chars/4 of the
bytes), each clamped to TOKEN_CEIL. The ledger is SPEND_DIR/spend.json, one fixed folder whatever --dir says
(mode 600, atomic, strict JSON, never a non-finite or negative value); a damaged file is rewritten from zero with an
audit line and that request is refused. Local rows are never capped.

What "read-only" means (H8): no write path to the user's files, vault or system. `chat` DISCLOSES the caller's text
to the configured engine (after the checks above for a hosted one), can spend money and uses the shared quota and
circuit.

Threat model (H12): protected = other users and anything that cannot read this user's files (the 700 folder, the
peer uid check, the token). NOT protected: a same-user process that can read the token, or a same-user app that can
make a client relay for it. No application-level authorization in v1; this is a known limit, not a claim.
  * Windows: H1 is not enforced. There are no uid or mode bits, ancestors are not checked, and an ACL check is not
    in v1; the stdio child is the only transport there, and the spend cap fails closed (refuses) when set.
  * `gateway: off` (gt setting) means NO audit lines and NO circuit breaker: gt_gateway writes nothing and allows
    every call. The broker's own limits (deadline, size caps, rate and spend caps) still apply.
  * Deadline: a caller gets its answer by the deadline. An abandoned upstream worker that is reading a body stops at
    the deadline; one stuck in slow response HEADERS is not cut off by the deadline (only by per-receive socket
    timeouts), so at most ABANDON_CAP such workers per engine (one more call to that engine is engine_down without
    contact) and UPSTREAM_SLOTS in all may exist.

Limits (module constants, not settings; a test patches them, a Broker takes overrides):
    IDLE_SECONDS = 900          idle exit after this long with no connection
    MAX_CONNECTIONS = 36        connections served at once (one more is told broker_busy); also the listen backlog
    READ_DEADLINE = 10          seconds for a whole request line to arrive, and for the response to be written
    CHAT_PER_MINUTE = 60        chat calls per engine per minute, in this process's memory
    UNATTENDED_GAP_S = 60       seconds between two unattended hosted requests (all engines, kept on disk)
    CHAT_TIMEOUT_FLOOR = 5, PROBE_TIMEOUT_FLOOR = 1   a caller's timeout is raised to these; gt_gateway.call_timeout
                                is the ceiling

Files: BROKER_DIR (~/.claude/golden-thread/broker/): lock, broker.sock, token, state.json; SPEND_DIR (the same
folder, whatever --dir says): spend.json, unattended.json and their locks; PENDING_DIR (its pending/ folder,
whatever --dir says): the held requests. No environment variable
is read for anything (the farm closes the environment); a test patches the module variables.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import gt_farm_env  # noqa: E402 -- standard library only; first, before any other farm module
gt_farm_env.enter(__name__)  # a farm program closes its environment here; imported as a library: no-op
sys.dont_write_bytecode = True

import argparse  # noqa: E402
import hashlib  # noqa: E402
import hmac  # noqa: E402
import http.client  # noqa: E402
import json  # noqa: E402
import re  # noqa: E402
import secrets  # noqa: E402
import signal  # noqa: E402
import socket  # noqa: E402
import stat  # noqa: E402
import struct  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
import urllib.error  # noqa: E402
from collections import deque  # noqa: E402


def caffeinate():
    """Start the macOS caffeinate helper for this process (J7)."""
    return subprocess.Popen(["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            close_fds=True)


def watch_parent(pipe, end=None):
    """Read the pipe until the supervisor closes its write end (i.e. it dies), then stop: the supervisor holds
    the write end, so read() returns b"" only then. -> calls end(), or raises SIGTERM when end is None."""
    while pipe.read(4096):
        pass
    if end is None:
        signal.raise_signal(signal.SIGTERM)
    else:
        end()

GT_VERSION = "0.21.5"
BROKER_SCRIPT = os.path.abspath(__file__)
BROKER_DIR = os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "broker")

IDLE_SECONDS = 900
MAX_CONNECTIONS = 36                      # owner 2026-12-29: one per build lane
READ_DEADLINE = 10
CHAT_PER_MINUTE = 60
CHAT_TIMEOUT_FLOOR = 5.0
PROBE_TIMEOUT_FLOOR = 1.0

SOCK, LOCK, TOKEN, STATE = "broker.sock", "lock", "token", "state.json"
TMP_PREFIX = ".tmp-"
MAX_LINE = 8 * 1024 * 1024          # H3/H10: one request or response line
MAX_REPLY_BYTES = MAX_LINE          # H3: an engine reply body is read at most this far
MAX_DEPTH = 16                      # H10: requests only (see check_depth); responses are not depth-capped
MAX_TOKENS = 4096                   # H3: chat max_tokens clamp
MAX_MESSAGES = 256
MAX_RF_BYTES = 64 * 1024            # response_format, serialized
MAX_PROBE_READ = 4 * 1024 * 1024
ERR_PEEK = 64 * 1024                # a 400 body is read this far, only to see whether it names the token field
MAX_MESSAGE_CHARS = 300             # H2: every error message is bounded
MIN_REDACT_CHARS = 16               # a shorter key is not searched for in replies (it would rewrite ordinary words)
UPSTREAM_SLOTS = 32                 # H3: upstream calls in flight at once, abandoned ones included
ABANDON_CAP = 2                     # N1: abandoned (still running) upstream workers per engine
SPEND, SPEND_LOCK = "spend.json", "spend.lock"
OFF_FILE, LOCKDOWN_FILE = "off.json", "lockdown.json"
PERIOD_FILE = "period.json"
COUNTS_FILE = "lockdown-counts.json"   # J6: the lockdown event counts, in SPEND_DIR, under spend.lock
SERVICE = False                         # J7: the broker runs as the farm service
SERVICE_PLIST = "io.goldenthread.farm-service.plist"
SERVICE_DRAIN_S = 590                   # J9: launchd kills the service at 600
LIFECYCLE_FILE = "lifecycle.json"      # J10: the service lifecycle record, in SPEND_DIR, under spend.lock
HEARTBEAT_FILE = "heartbeat"           # J10: touched while the service runs
HEARTBEAT_EVERY_S = 15                 # J10: the most time between heartbeat touches
COUNT, COUNT_LOCK = "unattended.json", "unattended.lock"   # U5: the unattended day count, in SPEND_DIR
UNATTENDED_GAP_S = 60               # U5: seconds between two unattended hosted requests (a plain rate limit)
DAMAGED_COUNT = 10 ** 9             # U5: a damaged counter is rewritten as this, so the rest of the day refuses
SPEND_DIR = BROKER_DIR              # F4: the spend ledger's one folder, whatever --dir a broker is given
PENDING_DIR = os.path.join(BROKER_DIR, "pending")   # U7b: held requests, one fixed folder (gt_farm_approve reads it)
PENDING_TTL_S = 900                 # U7b: a held request is gone this long after it was (last) held
PENDING_MAX = 32                    # U7b: held requests kept at once (the oldest goes first)
_PENDING_ID = re.compile(r"\A(?:[0-9a-f]{32}|[0-9a-f]{40})\Z")
_CLAIM = re.compile(r"\A[0-9a-f]{32}\Z")      # Quick Ask: the requester's claim on its own held ask (32 hex)
_WINDOW_ID = re.compile(r"\A[0-9a-f]{16}\Z")      # the authority's window ids
PACKET_REF = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,99}\Z")   # U10: one plain file name, never a path
PACKET_MAX = 512 * 1024             # U10: a submitted packet's bytes
PACKET_MAX_TOKENS = 4096            # U10: a packet's answer ceiling, a constant
# class agent-code on the standing class route only (owner, 2026-11-27): a whole file of code does not fit in 4096.
# Its deadline floor is PACKET_TIMEOUT_S (the default gateway call timeout, 120 s, is too short for 24000 tokens).
AGENT_CODE_CLASS, AGENT_CODE_MAX_TOKENS = "agent-code", 24000
# gt's own shipped test packets (the classless route): a reasoning engine cut off mid-thought would be scored as failing
TEST_MAX_TOKENS = 16000
TEST_TIMEOUT_S = 600
MAX_EXCLUDE = 3                     # the class route's `exclude`: the engines a job already tried (one per round)
PACKET_TIMEOUT_S = 600              # what a packet or job client asks for and waits when its caller names none
PACKET_CLASS = "default"            # U10: the manifest class whose engine takes a submitted packet
TOKEN_CEIL = 10_000_000             # F2: no token count above this is believed
CAP_SETTING = "broker_daily_cap_usd"
MEDIA_CAP_SETTING = "broker_media_daily_cap_usd"
MEDIA_SPEND_KEY = "*media"          # F4: one cap for all media rows (an engine name cannot hold a '*')
MEDIA_HOLD_REASON = "media_cap"     # owner 2026-12-25: a media job over the media cap is held, not refused
MEDIA_UNIT = {"image": "image", "audio": "audio-second"}
SOUND_RATE = 24000                  # design-media B1 part 2: the one sample rate a speech answer may have
READY_WAIT = 5.0                    # H9: the client waits this long for a broker it started
ACCEPT_TICK = 0.2
LOCK_WAIT = 3.0                     # a new broker waits this long for a draining one to let go of the lock
PROBE_TIMEOUT_DEFAULT, PROBE_TIMEOUT_MAX = 2.0, 10.0
OPS = ("engines", "probe", "chat", "packet", "job", "ask", "agent_start", "agent_status", "agent_stop",
       "grade", "agent_unit", "retire")
AGENT_UNIT_KINDS = ("tool-use", "injection", "task")
AGENT_UNIT_TASK = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")   # a shipped task folder name


def agent_unit_tools(payload):
    """Return the optional text-tools protocol of an agent_unit payload."""
    if "tools" not in payload:
        return None
    if type(payload["tools"]) is str and payload["tools"] == "text":
        return "text"
    raise _fail("bad_request", "agent_unit tools may only be text")


GRADE_TIMEOUT_S = 1800.0            # one whole grading scenario, waits for the rate limit included
ASK_INPUT_CHARS = 4000
ASK_MAX_TOKENS = 1024
ASK_TEMPERATURE = 0.3
ASK_TIMEOUT_S = 120.0               # the upstream deadline an ask asks for, so the answer is back inside the client's wait
ASK_CAP_SETTING = "console_quick_ask_cap_usd"
JOB_INPUT_CHARS = 40_000            # U11: a farm_job file longer than this is cut to whole lines from the top
REQ_FIELDS = ("v", "token", "op", "engine", "payload", "timeout")
CHAT_FIELDS = ("messages", "max_tokens", "temperature", "response_format")     # a LOCAL row's chat
QUESTION_CLASS = "vault-answer"     # the class of the hosted dispatch (its scaffold lines count), fixed in code
DIGEST_KEY = "digest.key"
ROLES = ("system", "user", "assistant")
RF_TYPES = ("json_schema", "json_object", "text")
SERVED_TRANSPORT, SERVED_API = "chat-completions", "openai-chat"     # a LOCAL row: this api only
PLAN_API = "chatgpt-plan"           # the ChatGPT-plan sign-in's Responses API (gt_farm_adapters), a HOSTED row only
HOSTED_APIS = (SERVED_API, PLAN_API, "gemini-image", "gemini-audio", "gemini-video")    # the adapters a signed row may
#                                                       name (gt_integrity.FARM_CORPUS_APIS; the two stay equal)
VIDEO_KIND = "video"                # design-media B1: a video row may be signed, but no video step is built yet
PLAN_WIRE_KEYS = ("model", "instructions", "input", "store", "stream", "tools", "tool_choice")   # what the plan adapter builds; extras keep off
MEDIA_WIRE_KEYS = ("model", "input", "response_format", "store", "stream", "background")
_NAME = re.compile(r"^[A-Za-z0-9._@:-]{1,80}$")
_CODE = re.compile(r"^[a-z_]{1,40}$")
_JOB_ID = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,80}\Z")   # a DART job's id (gt_farm_tickets)
_TOKEN = re.compile(r"^[0-9a-f]{1,128}$")
SOL_LOCAL_DARWIN, LOCAL_PEERPID_DARWIN = 0, 2     # <sys/un.h>; Python exposes LOCAL_PEERCRED but not these two

_upstream = threading.BoundedSemaphore(UPSTREAM_SLOTS)
_abandoned, _ab_lock = {}, threading.Lock()


def service_installed():
    """True when the farm's LaunchAgent service is installed (macOS only)."""
    return sys.platform == "darwin" and os.path.lexists(
        os.path.join(os.path.expanduser("~"), "Library", "LaunchAgents", SERVICE_PLIST))


class BrokerError(Exception):
    """A refusal or failure with a short code (broker_unavailable, broker_refused, broker_unsafe_dir, broker_busy,
    broker_timeout, bad_request, engine_unknown, engine_config, engine_down, engine_refused, engine_bad_reply,
    rate_limited, spend_cap_reached, response_too_large, farm_incompatible, internal_error, no_engine; U5: hosted_off,
    needs_approval, daily_cap_reached, no_match; U7b: no_pending; U10: window_closed, no_packet; reply_withheld; DART jobs: job_exhausted; LOTR route: lotr_locked, lotr_caller, lotr_policy, lotr_stop, no_lotr_route, farm_off, farm_lockdown, no_period, no_daily_cap) and a bounded plain message that never holds a key,
    header, URL or upstream text (H2). `pending_id` (U7b): a held request's id, for needs_approval only. `claim`
    (Quick Ask): the secret half of a held ask's identity, answered only to the caller that asked with it or was
    given it (op_ask). `content`: True when a DART job was refused for its own content rather than because no engine
    could take it; stored as `answer_content` and serialized in `response()` as `"content": True` only when `content`
    is True."""

    def __init__(self, code, message="", pending_id=None, claim=None, uncalibrated=None, skipped=None, reason=None,
                 content=False):
        super().__init__("%s: %s" % (code, message))
        self.code = code
        self.message = str(message)[:MAX_MESSAGE_CHARS]
        self.pending_id = pending_id if isinstance(pending_id, str) and _PENDING_ID.match(pending_id) else None
        self.claim = claim if self.pending_id and isinstance(claim, str) and _CLAIM.match(claim) else None
        # the class route (DART): signed row NAMES only, never a host, key or upstream text
        self.uncalibrated = [n for n in (uncalibrated or []) if isinstance(n, str) and _NAME.match(n)][:128]
        self.skipped = [
            dict({"engine": d["engine"], "code": d["code"]},
                 **({"reason": d["reason"]} if isinstance(d.get("reason"), str) and _CODE.fullmatch(d["reason"]) else {}))
            for d in (skipped or [])
            if isinstance(d, dict) and _NAME.match(str(d.get("engine"))) and _CODE.match(str(d.get("code")))
        ]
        self.reason = reason if isinstance(reason, str) and _CODE.match(reason) else None
        self.answer_content = content is True

    def response(self):
        out = {"ok": False, "code": self.code, "message": self.message}
        if self.pending_id:
            out["pending_id"] = self.pending_id
        if self.claim:
            out["claim"] = self.claim
        if self.uncalibrated:
            out["uncalibrated"] = list(self.uncalibrated)
        if self.skipped:
            out["skipped"] = list(self.skipped)
        if self.reason:
            out["reason"] = self.reason
        if self.answer_content:
            out["content"] = True
        return out


class _Unsafe(Exception):
    """A config file or folder failed the ownership/permission test (H1)."""


class _Late(Exception):
    """The broker's own deadline for an upstream call passed (H3)."""


class _Oversize(Exception):
    """An upstream reply was longer than the cap (H3)."""


class _Skip(Exception):
    """The class route: the chosen row was refused before any contact (`err`, a BrokerError): the next row may go."""

    def __init__(self, err):
        super().__init__(err.code)
        self.err = err


def _broker_error_codes():
    doc = getattr(BrokerError, "__doc__", "") or ""
    m = re.search(r"short code \(([^)]+)\)", doc)
    if m:
        return frozenset(re.findall(r"\b[a-z][a-z_]+\b", m.group(1)))
    return frozenset({
        "broker_unavailable", "broker_refused", "broker_unsafe_dir", "broker_busy",
        "broker_timeout", "bad_request", "engine_unknown", "engine_config",
        "engine_down", "engine_refused", "engine_bad_reply", "rate_limited",
        "spend_cap_reached", "response_too_large", "farm_incompatible", "internal_error",
        "hosted_off", "needs_approval", "daily_cap_reached", "no_match", "job_exhausted",
        "lotr_locked", "lotr_caller", "lotr_policy", "lotr_stop",
        "no_pending", "window_closed", "no_packet", "reply_withheld",
    })


VAULT_ANSWER_CLASS = "quote-extract"    # a vault answer is quote extraction: the calibration class it must hold
_PROBES = []


def calibration_packets():
    """-> the shipped calibration probe packets (gt_farm_calibrate.shipped_probe_packets), the ONLY packets that go
    without a task class. Built once from the sealed farm code; a gt-farm without them gives none (fail closed)."""
    if not _PROBES:
        try:
            import gt_farm_calibrate as FC
            import gt_farm_bugcheck as BC
            import gt_farm_media_calib as MC
            _PROBES.append(frozenset(FC.shipped_probe_packets() + FC.shipped_secreview_packets()
                                      + BC.shipped_packets() + list(MC.ALL_PROBES)))
        except Exception:                                  # noqa: BLE001 -- no probe set: no classless packet at all
            return frozenset()
    return _PROBES[0]


def calibration_refusal(eng, cls, vault):
    """Owner ruling 2026-11-26 09:04: real work goes only to an engine calibrated for it. -> None when `eng` holds a
    calibration standing for `cls` (gt_farm_calibration.automatic_ok: a hosted row by its signed model, as
    gt_farm_corpus_lib.class_calibration judges it; a local row by a probe of the engine as it serves now, as the
    ladder judges it), else the not_calibrated BrokerError naming it. Reads only; never calibrates; any error is a
    refusal. Owner ruling 2026-11-28: an answer marked shipped is not a standing here; a calibration shipped with
    gt counts only for routing, and the user's own calibration is required."""
    try:
        import gt_farm_calibration as cal
        info = cal.broker_info(eng["name"], eng.get("model")) if hosted(eng) else cal.probe_engine(eng, 3.0)
        ok = cal.automatic_ok(info, cls, vault, first="suggest")
    except Exception:                                      # noqa: BLE001 -- not judged: not calibrated
        ok = {}
    if ok.get("ok") and not ok.get("shipped"):
        return None
    extra = ("; a calibration shipped with gt does not count here, your own calibration is needed"
             if ok.get("shipped") else "")
    return BrokerError("not_calibrated", "%s has no calibration standing for %s: an engine is used only once it is "
                                         "calibrated, which happens when the user asks%s" % (eng["name"], cls, extra),
                       uncalibrated=[eng["name"]])


LADDER_TABLE = "farm-ladder.tsv"


def class_cap(FS, cls, vault):
    """-> (accepts, why): the highest data level task class `cls` takes on a HOSTED engine, read from the configured
    vault's farm-ladder.tsv with the ladder's own parser and meaning (gt_farm_ladder.parse_table, class_row: a class
    the table does not name takes its `default` row; `max_level`, else `public: yes` = L1, `public: no` = none), and
    nothing else: never a caller's --ladder-table or --public. A table that is missing, unreadable or does not parse
    fails closed: no hosted level (None), and `why` says so. Local engines never come here (this route offers only
    standing hosted rows)."""
    L = FS.L
    try:
        with open(os.path.join(vault, LADDER_TABLE), encoding="utf-8") as fh:
            table = L.parse_table(fh.read())
    except FileNotFoundError:
        return None, "the vault has no %s, so no class takes a hosted level" % LADDER_TABLE
    except (OSError, UnicodeDecodeError, ValueError) as e:
        return None, "the vault's %s could not be read or parsed (%s), so no class takes a hosted level" % (
            LADDER_TABLE, type(e).__name__)
    row, used_default = L.class_row(table, cls)
    accepts = row.get("max_level") if row.get("public") else None
    where = "the table's `default` row (it names no row %s)" % cls if used_default else "row %s" % cls
    return accepts, "%s of the vault's %s" % (where, LADDER_TABLE)


def judge(eng, level, cls, vault, shipped=False):
    """gt_farm_hostgate.clearance (the one rule, which the send routes ask too) in the broker's words. -> (verdict,
    reason, fix): "" may take it; "held" is trusted but cleared lower, so only the owner's approval of the exact bytes
    sends it (D6); "refused" never goes (no override, never held)."""
    import gt_farm_hostgate as HG
    import gt_farm_levels as LV
    level = LV.norm(level) or "L5"
    rule, cleared, why = HG.clearance(eng, level, cls, vault, hosted=hosted(eng), shipped=shipped)
    if not rule:
        return "", "", ""
    if rule == "hosted-blocked":
        return "refused", "never sent %s data (no hosted engine is)" % level, ""
    if rule == "untrusted":
        return "refused", "not trusted: takes only L0 of an untrusted class (data %s)" % level, why
    verdict = "held" if rule == "uncleared" else "refused"
    return verdict, "not cleared for %s (cleared %s)" % (level, cleared), ""


def release_policy(eng, level, cls, vault, shipped=False):
    """The release check of every route, after the level, LOCAL_ONLY and class-cap checks: -> "" when `eng` may take
    this as it is; the reason when it must be HELD for the owner (D6: never by a standing permission, a window, an
    unattended grant or approval-off); raises engine_refused when it never goes. `shipped`: the caller has proven the
    bytes are a shipped calibration test (op_packet without a class, op_grade); nothing else passes it."""
    verdict, reason, fix = judge(eng, level, cls, vault, shipped)
    if verdict == "refused":
        raise _fail("engine_refused", "%s is %s%s" % (eng.get("name"), reason, ". " + fix if fix else ""))
    return reason


def class_packet(FS, ref, cls):
    """Run the pre-row prelude of the class route and return (m, vault, task, srcs, proof, cap)."""
    cur = hostgate()
    vault = FS.LV.configured_vault()
    if not vault:
        raise _fail("hosted_off", "hosted farm packets need a configured vault")
    m = cur["manifest"]
    text = read_packet(ref)
    try:
        task = FS.packet_task(text)
    except ValueError:
        raise _fail("bad_request", "the file is not a farm packet (### TASK, ### INPUTS, ### RETURN CONTRACT)")
    srcs = FS.LV.packet_sources(text)
    proof = FS.packet_file_level(task, srcs, vault, FS.secret_scanner(vault))     # a password-shaped finding: L4
    if proof["level"] in FS.LV.PACKET_NEVER:
        lockdown_secret(FS, text)
        raise _refused("level")                         # L3, L4, L5 and L6 never go, and are never held
    cap, capwhy = class_cap(FS, cls, vault)             # the class row's hosted cap (owner ruling 2026-11-28)
    if cap is None:
        raise _fail("engine_refused", "class %s takes no hosted level (%s); send it to a local engine, or the "
                                      "owner sets the class's max_level in the vault's %s"
                    % (cls, capwhy, LADDER_TABLE))
    if FS.LV.rank(proof["level"]) > FS.LV.rank(cap):
        raise _fail("engine_refused", "the packet is %s and class %s takes up to %s on a hosted engine (%s, "
                                      "`max_level`); send it to a local engine, or the owner raises the class's "
                                      "max_level in the vault's %s" % (proof["level"], cls, cap, capwhy,
                                                                      LADDER_TABLE))
    return m, vault, task, srcs, proof, cap


def dart_rows(rows):
    """-> (DART's rows for the signed `rows`, {name: the engine release_policy is asked about}). Each row carries the
    maker and strength of the owner's own table row for this very engine (gt_farm_hostgate.owner_row), and the trusted
    and cleared marks as engine_policy reads them; nothing a session wrote."""
    import gt_farm_hostgate as HG
    drows, engines = [], {}
    for r in rows:
        eng = {"name": r["name"], "transport": SERVED_TRANSPORT, "base_url": r["base_url"],
               "model": r.get("model") or "", "manifest_row": r}
        own = HG.owner_row(eng)
        trusted, cleared, _why = HG.engine_policy(eng)
        drows.append({"name": r["name"], "transport": SERVED_TRANSPORT, "local": "no", "base_url": r["base_url"],
                      "provider": r.get("provider") or "", "model": r.get("model") or "", "api": r.get("api") or "",
                      "origin": r.get("origin") or "", "hf_repo": r.get("hf_repo") or "",
                      "maker": own.get("maker") or "", "strength": own.get("strength") or "",
                      "trusted": "yes" if trusted else "no", "cleared": cleared})
        engines[r["name"]] = eng
    return drows, engines


def dart_order(rows, cls, verdicts, vault=None, level="L2", dry_run=False, exclude=(), strength=None,
               agent_run=False, among=None, take=None):
    """The class route: -> (the calibrated signed rows in DART's order, the pick's reservation id or None, {name: why
    out}). DART (gt_farm_next.pick) gets the rows as hosted rows (dart_rows: the signed name, address and provider,
    with maker, strength, trusted and cleared), the broker's own calibration verdicts, the data's REAL level as `data`
    (`level`: a packet's L0, L1 or L2, the broker's own proof, already held to the class row's cap by class_cap; an
    agent run's L2 or L3; DART keeps a hosted row in for a level label only the broker passes, and logs it) and no
    endpoint of the session's own. Its filters (calibration, the class's quality bar, the owner's caps and
    `main`, headroom, and the caller's `exclude`: engines it already tried, each taking every row of the same model
    out with it) can only take rows out; its ladder and weights only order the rest. An untrusted or uncleared row is
    taken out with release's own rule and reason (judge), so DART never offers what release would not send as it is.
    `strength` (checked by the caller): only rows of exactly that strength. A DART that cannot run is broker_busy
    (nothing is sent). A dry run asks DART without reserving anything. `among` (a set): filled with DART's COMPARABLE
    set, the engines that share the work now whoever's turn it is (gt_farm_next.comparable). `take`: a request named
    this engine; when it is in that set the turn is ITS (it is reserved and counted, not DART's winner), else
    nothing is. `agent_run`: DART also keeps a hosted row in
    for L3; no packet route passes it."""
    import gt_farm_next as N
    drows, engines = dart_rows(rows)

    def refusal(row):                                       # release's own rule, so DART only repeats it
        return judge(engines[row["name"]], level, cls, vault)[1] or None
    try:
        answer, cands = N.pick(drows, cls, level, N.farm_dir(), exclude=tuple(exclude), with_claude=False,
                               verdicts=verdicts, vault=vault, dry_run=dry_run, refusal=refusal, strength=strength,
                               agent_run=agent_run, take=take,
                               bench=among is None)         # a named engine: DART's bench is no part of the question
    except (SystemExit, OSError, ValueError, TypeError, KeyError) as e:
        raise _fail("broker_busy", "DART could not pick (%s)" % type(e).__name__)
    outs = {c["name"]: str(c.get("out") or "")[:80] for c in cands if c.get("out")}
    if answer is None:
        return [], None, outs
    names = {r["name"] for r in rows}
    if among is not None:
        among.update(n for n in answer.get("comparable") or () if n in names)
    order = [n for n in [answer["engine"]] + list(answer.get("then") or []) if n in names]
    return order, answer.get("id"), outs


def dart_release(rid):
    """Give DART's reservation back (gt_farm_next.release); a failure only lets it lapse after its TTL."""
    try:
        import gt_farm_next as N
        N.release(rid, N.farm_dir())
    except (SystemExit, OSError, ValueError):
        pass


def _fail(code, message, reason=None):
    return BrokerError(code, message, reason=reason)


def my_uid():
    """The uid every check compares with (a test patches it to simulate a foreign owner)."""
    return os.getuid()


_FARM_NEEDS = {   # N3: every farm name the broker uses, private ones included, checked once at start
    "FS": ("usd_spent", "_endpoint_fixes", "_swap_token_field", "_names_token_field", "_served_models",
           "TOKEN_FIELD_MEMORY", "ADP", "LV", "services_path", "vault_path", "override_path", "parse_services",
           "engine_from_row", "load_key", "gate", "setting", "release", "scrub_text", "unscrub_obj", "context_guard",
           "orchestrate_refusal", "hf_refusal", "bugcheck_refusal", "secret_scanner", "packet_task", "packet_messages",
           "never_send_refusal", "forbidden_terms", "lotr_client", "LotrUnavailable"),
    "EG": ("open_url", "wire_refusal", "WireRefused", "reply_model_refusal", "is_local", "plan_proxy", "PROXY_URL"),
    "GW": ("_gw", "should_call", "record_result", "call_timeout", "Gateway", "throttle_admit", "throttle_release",
           "throttle_result"),
    "LV": ("released", "append_log", "PACKET_NEVER", "sha", "canon_question", "QUESTION_MAX", "configured_vault",
           "packet_level"),
    "CL": ("load_current", "read_snapshot", "row_by_name", "class_engine", "unattended_block", "keys_dir",
           "job_contracts", "corpus_dir", "CURRENT", "CorpusError", "_core"),
    "Gateway": ("_audit", "_ensure_dir", "enabled"),
}
_farm_ok = []


def _farm():
    """-> (gt_farm_send, gt_farm_egress, gt_gateway), imported on first use: the server needs them, the client never
    loads them (a client never sends). The first call checks every name the broker uses (N3), so a farm rename fails
    the broker at start with farm_incompatible instead of internal_error at request time."""
    import gt_farm_send as FS
    import gt_farm_egress as EG
    import gt_gateway as GW
    if not _farm_ok:
        mods = {"FS": FS, "EG": EG, "GW": GW, "LV": getattr(FS, "LV", None), "CL": _cl(),
                "Gateway": getattr(GW, "Gateway", None)}
        missing = ["%s.%s" % (m, n) for m, names in _FARM_NEEDS.items() for n in names if not hasattr(mods[m], n)]
        if missing:
            raise _fail("farm_incompatible", "this gt-farm lacks %s" % ", ".join(missing[:6]))
        _farm_ok.append(True)
    return FS, EG, GW


def _cl():
    """-> gt_farm_corpus_lib (U2): the signed farm manifest, its rows and its snapshots. Standard library only at
    import; it finds gt core itself when a lookup needs it."""
    import gt_farm_corpus_lib as CL
    return CL


def held_gate():
    """Quick Ask: a held ask's bytes (PENDING_DIR) and the digest key must be read-denied to a session, as the keys
    folder is (gt_farm_hostgate.check_held). A machine upgraded without re-running gt_sandbox.py apply is refused
    with hosted_off naming the fix."""
    import gt_farm_hostgate as HG
    try:
        HG.check_held()
    except HG.GateError as e:
        raise _fail("hosted_off", "hosted Quick Ask is off: %s" % e)


def hostgate(eng=None):
    """U0: the per-request P1-P4 gate (gt_farm_hostgate.check: sandbox mode on, a platform factor enrolled, the row is
    the signed manifest's with its key a file in the keys folder, the keys folder read-denied and no provider host
    on the session's allow lists). -> the current signed manifest; any failure, or any error while checking, is
    hosted_off naming the precondition."""
    import gt_farm_hostgate as HG
    try:
        return HG.check(eng)
    except HG.GateError as e:
        raise _fail("hosted_off", "hosted vault answers are off: %s" % e)


def config_path():
    return os.path.join(os.path.expanduser("~"), ".claude", "vault-config.json")


# ---- the broker folder: one verified directory fd, every open relative to it (H4, H6) -----------------------------

def sound_guard(FS, eng, restore):
    """design-media B1 part 2: a sound packet the scrub changed is refused on every route before anything is reserved
    (a voice would read the placeholder aloud); a sound row with no unit price is refused too."""
    if restore:
        raise _fail("bad_request", "a sound packet the scrub changed is not sent: a voice would read the placeholder aloud")
    media_ready(FS, eng)


def sound_usd(FS, eng, out):
    """-> the dollars one speech answer costs: its length in seconds, rounded up, at the row's unit price."""
    unit = media_price(FS, eng)
    if unit is None:
        raise _fail("spend_cap_reached", "this engine has no unit price, so its spend cannot be measured")
    return -(-float(out["media"][0]["seconds"]) // 1) * unit


def media_result(FS, eng, resp, key, restore, ref, out_fd=None):
    import gt_farm_media as M
    import gt_farm_media_file as MF
    kind = media_kind(FS, eng)
    if kind not in ("image", "audio"):
        raise _fail("no_engine", "this media kind is not built yet")
    try:
        data, text = M.reply_parts(resp, kind)
    except M.MediaError as e:
        raise _fail("engine_bad_reply", "%s; the reply's outline: %s" % (e, M.outline(resp)))
    try:
        raw = MF.decode(data)
        if kind == "audio":
            clean, rate, seconds = MF.clean_wav(raw)
            if rate != SOUND_RATE:
                raise MF.FileError("engine_bad_reply", "the speech is not at %d Hz" % SOUND_RATE)
            ext = "wav"
        else:
            clean, width, height = MF.clean_png(raw)
            ext = "png"
        if not isinstance(ref, str) or not PACKET_REF.fullmatch(ref):
            ref = "media"
        if out_fd is None:                       # F2: no folder given, so open it here (and close it here)
            fd = open_out_dir()
            try:
                name = MF.save(fd, ref, clean, ext)
            finally:
                os.close(fd)
        else:                                   # F2: the caller's folder: save there, do not close it
            name = MF.save(out_fd, ref, clean, ext)
    except MF.FileError as e:
        raise _fail(e.code, e.message)
    if restore:
        text = FS.unscrub_obj(text, restore)
    text = redact(text, key)
    entry = {"path": "~/.gt-scratch/farm/out/" + name, "type": "audio/wav" if kind == "audio" else "image/png",
             "bytes": len(clean), "sha256": hashlib.sha256(clean).hexdigest()}
    if kind == "audio":
        entry.update(seconds=float(seconds), rate=rate)
    else:
        entry.update(width=width, height=height)
    return {"ok": True, "code": 200, "response": {}, "untrusted": True, "text": text, "media": [entry]}


def open_dir(path, create):
    """-> an fd on the broker folder after checking, on the fd, that it is a real directory (no symlink), owned by us,
    with no group/other bits (H4). Created 700 when `create`. Raises BrokerError."""
    path = os.path.abspath(path)
    if create:
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        try:
            os.mkdir(path, 0o700)
        except FileExistsError:
            pass
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        raise _fail("broker_unavailable", "the broker folder does not exist")
    except OSError:
        raise _fail("broker_unsafe_dir", "the broker folder is not a real directory")
    st = os.fstat(fd)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != my_uid() or st.st_mode & 0o077:
        os.close(fd)
        raise _fail("broker_unsafe_dir", "the broker folder must be a directory you own with mode 700")
    return fd


def open_out_dir():
    """F2: -> an fd on ~/.gt-scratch/farm/out, reached by an openat walk (no symlink at any step). The folders are
    created 700 when missing; '.gt-scratch' must not be group/other writable, 'farm' and 'out' must have no
    group/other bits, and every step must be a directory we own. Raises BrokerError (broker_unsafe_dir)."""
    if os.name == "nt":
        raise _fail("broker_unsafe_dir", "the output folder is not available on this platform")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC
    current = None
    pending = None
    try:
        current = os.open(os.path.expanduser("~"), flags)
        for name, mode in ((".gt-scratch", 0o022), ("farm", 0o077), ("out", 0o077)):
            try:
                os.mkdir(name, 0o700, dir_fd=current)
            except FileExistsError:
                pass
            pending = os.open(name, flags | os.O_NOFOLLOW, dir_fd=current)
            st = os.fstat(pending)
            if not stat.S_ISDIR(st.st_mode) or st.st_uid != my_uid() or st.st_mode & mode:
                raise _fail("broker_unsafe_dir", "the output folder %s is not a safe directory you own" % name)
            previous = current
            current = pending
            pending = None
            os.close(previous)
        return current
    except BrokerError:
        seen = set()
        for fd in (current, pending):
            if fd is None or fd in seen:
                continue
            seen.add(fd)
            try:
                os.close(fd)
            except OSError:
                pass
        raise
    except OSError as e:
        seen = set()
        for fd in (current, pending):
            if fd is None or fd in seen:
                continue
            seen.add(fd)
            try:
                os.close(fd)
            except OSError:
                pass
        raise _fail("broker_unsafe_dir", "the output folder cannot be opened: %s" % e)


def same_dir(dirfd, path):
    """H4: bind/connect take a path (Python has no bindat/connectat), so the path must still name the verified fd."""
    try:
        a, b = os.stat(path), os.fstat(dirfd)
    except OSError:
        return False
    return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)


def _lstat(dirfd, name):
    try:
        return os.stat(name, dir_fd=dirfd, follow_symlinks=False)
    except FileNotFoundError:
        return None


def check_private_file(st):
    """H6: a regular file we own, one link, no group/other bits; anything else is refused."""
    if (not stat.S_ISREG(st.st_mode) or st.st_uid != my_uid() or st.st_nlink != 1 or st.st_mode & 0o077):
        raise _fail("broker_unsafe_dir", "a broker file is a link, not yours, or readable by others")


def read_private(dirfd, name, cap):
    """-> the bytes of a broker file, opened O_NOFOLLOW relative to the folder fd and checked by fstat (H4, H6)."""
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dirfd)
    except FileNotFoundError:
        raise _fail("broker_unavailable", "the broker is not running (no %s)" % name)
    except OSError:
        raise _fail("broker_unsafe_dir", "a broker file is a symlink or cannot be opened")
    try:
        check_private_file(os.fstat(fd))
        data = os.read(fd, cap + 1)
    finally:
        os.close(fd)
    if len(data) > cap:
        raise _fail("broker_unsafe_dir", "a broker file is larger than expected")
    return data


def write_private(dirfd, name, data):
    """H6: write to a fresh temp name (O_CREAT|O_EXCL|O_NOFOLLOW, mode 600), check it, then rename into place."""
    tmp = "%s%s-%d-%s" % (TMP_PREFIX, name, os.getpid(), secrets.token_hex(4))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC | getattr(os, "O_BINARY", 0), 0o600, dir_fd=dirfd)
    try:
        os.fchmod(fd, 0o600)
        check_private_file(os.fstat(fd))
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]
        os.fsync(fd)
    finally:
        os.close(fd)
    os.rename(tmp, name, src_dir_fd=dirfd, dst_dir_fd=dirfd)


def take_lock(dirfd, wait, name=LOCK):
    """H4/H9: the single-instance lock (or the spend lock), an flock on an owned regular file opened O_NOFOLLOW and
    checked by fstat. -> the fd while we hold it, or None when another holder keeps it past `wait` seconds."""
    import fcntl
    try:
        fd = os.open(name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC | getattr(os, "O_BINARY", 0), 0o600, dir_fd=dirfd)
    except OSError:
        raise _fail("broker_unsafe_dir", "the broker lock is a symlink or cannot be opened")
    try:
        check_private_file(os.fstat(fd))
    except BrokerError:
        os.close(fd)
        raise
    end = time.monotonic() + wait
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except BlockingIOError:
            if time.monotonic() >= end:
                os.close(fd)
                return None
            time.sleep(0.05)


def clear_stale(dirfd):
    """Lock holder only (the lock proves no live broker exists, H9): refuse a token/state that is a link or not ours
    (H6), remove an old socket of ours and our own leftover temp files; anything else in the way = unsafe."""
    for name in (TOKEN, STATE):
        st = _lstat(dirfd, name)
        if st is not None:
            check_private_file(st)
    st = _lstat(dirfd, SOCK)
    if st is not None:
        if not stat.S_ISSOCK(st.st_mode) or st.st_uid != my_uid():
            raise _fail("broker_unsafe_dir", "broker.sock is not a socket of yours")
        os.unlink(SOCK, dir_fd=dirfd)
    for name in os.listdir(dirfd):
        st = _lstat(dirfd, name) if name.startswith(TMP_PREFIX) else None
        if st is not None and st.st_uid == my_uid() and (stat.S_ISREG(st.st_mode) or stat.S_ISSOCK(st.st_mode)):
            os.unlink(name, dir_fd=dirfd)


def sock_path(path, name=SOCK):
    """-> the absolute path of a socket `name` in the folder, refused when it will not fit in sun_path. The temp
    name the broker binds first is as long as broker.sock, so one check covers both (item 13)."""
    p = os.path.join(os.path.abspath(path), name)
    if len(os.fsencode(p)) > 100:
        raise _fail("broker_unavailable", "the broker folder path is too long for a Unix socket")
    return p


# ---- peer credentials (H5, H11) ----------------------------------------------------------------------------------

def unpack_peercred(raw):
    """Linux struct ucred {pid_t pid; uid_t uid; gid_t gid} -> (uid, pid); uid is unsigned (item 12)."""
    pid, uid, _gid = struct.unpack("iII", raw[:12])
    return uid, pid


def unpack_xucred(raw):
    """macOS struct xucred {u_int cr_version; uid_t cr_uid; ...} -> (version, uid); uid is unsigned (item 12)."""
    return struct.unpack_from("=II", raw)


def peer_creds(sock):
    """-> (uid, pid) of the process at the other end of a connected Unix socket. Linux SO_PEERCRED; macOS
    LOCAL_PEERCRED (uid) and LOCAL_PEERPID (pid). Anything else, or any failure: BrokerError (fail closed, H11)."""
    try:
        if hasattr(socket, "SO_PEERCRED"):
            return unpack_peercred(sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if sys.platform == "darwin" and hasattr(socket, "LOCAL_PEERCRED"):
            version, uid = unpack_xucred(sock.getsockopt(SOL_LOCAL_DARWIN, socket.LOCAL_PEERCRED, 76))
            pid = struct.unpack("=i", sock.getsockopt(SOL_LOCAL_DARWIN, LOCAL_PEERPID_DARWIN, 4))[0]
            if version == 0:
                return uid, pid
    except (OSError, struct.error):
        pass
    raise _fail("broker_refused", "the peer's credentials cannot be verified on this platform")


# ---- strict protocol (H10) ---------------------------------------------------------------------------------------

def _no_dupes(pairs):
    d = {}
    for k, v in pairs:
        if k in d:
            raise ValueError("duplicate key")
        d[k] = v
    return d


def _no_constant(_name):
    raise ValueError("NaN and Infinity are not JSON")


def check_depth(obj, limit=MAX_DEPTH):
    """H10: nesting cap on REQUESTS. The design says 8; the typed envelope can never pass 4, but a json_schema
    response_format (gt_vault_answer's own) nests 10 deep, so the cap that applies is 16."""
    stack = [(obj, 1)]
    while stack:
        o, d = stack.pop()
        if d > limit:
            raise _fail("bad_request", "the request nests deeper than %d" % limit)
        if isinstance(o, dict):
            stack.extend((v, d + 1) for v in o.values())
        elif isinstance(o, list):
            stack.extend((v, d + 1) for v in o)


def parse_line(raw, depth=True):
    """-> the JSON value of one line: UTF-8 only, no duplicate keys, no NaN; depth-capped when `depth` (requests;
    the client parses responses without the cap, item 11)."""
    if len(raw) > MAX_LINE:
        raise _fail("bad_request", "the line is over 8 MB")
    try:
        obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_dupes, parse_constant=_no_constant)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise _fail("bad_request", "the line is not one strict UTF-8 JSON value (duplicate keys are refused)")
    if depth:
        check_depth(obj)
    return obj


def read_line(sock, deadline, cap=MAX_LINE, late_code="bad_request"):
    """H3: -> one newline-terminated line, which must arrive whole before `deadline` (monotonic) and within `cap`.
    A connection closed before any byte raises with `.empty` set (a liveness check, not a request: item 8)."""
    buf = bytearray()
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            raise _fail(late_code, "the line did not arrive in time")
        sock.settimeout(left)
        try:
            chunk = sock.recv(65536)
        except socket.timeout:
            raise _fail(late_code, "the line did not arrive in time")
        if not chunk:
            e = _fail("bad_request", "the connection closed before a whole line")
            e.empty = not buf
            raise e
        i = chunk.find(b"\n")
        if len(buf) + (i if i >= 0 else len(chunk)) > cap:
            raise _fail("bad_request", "the line is over 8 MB")
        if i >= 0:
            return bytes(buf + chunk[:i])
        buf += chunk


def encode(obj):
    """-> one ASCII JSON line with no NaN/Infinity; an over-cap or unencodable response becomes a bounded error."""
    try:
        line = json.dumps(obj, ensure_ascii=True, separators=(",", ":"), allow_nan=False) + "\n"
    except (ValueError, TypeError, RecursionError):
        line = json.dumps(_fail("internal_error", "the reply could not be encoded").response()) + "\n"
    if len(line) > MAX_LINE:
        line = json.dumps(_fail("response_too_large", "the reply is over 8 MB").response()) + "\n"
    return line.encode("ascii")


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def validate_request(req):
    """H10: the envelope, strictly typed; the token is checked first by the caller. -> req."""
    if set(req) - set(REQ_FIELDS):
        raise _fail("bad_request", "the request holds a field outside v, token, op, engine, payload, timeout")
    if type(req.get("v")) is not int or req["v"] != 1:
        raise _fail("bad_request", "v must be 1")
    op = req.get("op")
    if op not in OPS:
        raise _fail("bad_request", "op must be one of " + ", ".join(OPS))
    need_engine, need_payload = op in ("probe", "chat", "grade", "agent_unit"), op not in ("engines", "probe", "retire")
    if ("engine" in req) != need_engine or ("payload" in req) != need_payload:
        raise _fail("bad_request", "%s takes %s" % (op, {"engines": "no engine and no payload",
                                                         "retire": "no engine and no payload",
                                                         "probe": "an engine and no payload",
                                                         "chat": "an engine and a payload",
                                                         "grade": "an engine and a payload {scenario, variant}",
                                                         "agent_unit": "an engine and a payload {kind[, task]}",
                                                         "packet": "a payload {ref} and no engine",
                                                         "job": "a payload {class, file} and no engine",
                                                         "ask": "a payload {engine, text} and no top-level engine"}
                                                        .get(op, "a payload and no engine")))
    if need_engine and not (isinstance(req["engine"], str) and _NAME.match(req["engine"])):
        raise _fail("bad_request", "the engine name is not a table name")
    if need_payload and not isinstance(req["payload"], dict):
        raise _fail("bad_request", "the payload must be an object")
    t = req.get("timeout")
    if t is not None and not (_is_num(t) and 0 < t <= 3600):
        raise _fail("bad_request", "timeout must be a number of seconds in (0, 3600]")
    return req


RF_INT_MAX = 1000                   # D-d: the largest whole number a response_format may hold (|n|)
# P2 #1: a number or a boolean is not text the gate, the scrub or the level code read, so it may stand ONLY as the
# direct value of one of these JSON-schema keywords, and at most RF_SCALARS of them in one response_format; anywhere
# else (a list, `items`, `enum`, `const`, `default`, a property the writer named) it is refused.
RF_INT_KEYS = frozenset({"maxItems", "minItems", "maxLength", "minLength", "minimum", "maximum", "exclusiveMinimum",
                         "exclusiveMaximum", "minProperties", "maxProperties", "multipleOf"})
RF_BOOL_KEYS = frozenset({"strict", "additionalProperties", "uniqueItems"})
RF_SCALARS = 8


def _utf8_ok(text):
    """D-e: False for a string Python cannot encode as UTF-8 (a lone surrogate from a \\ud800 escape)."""
    try:
        text.encode("utf-8")
        return True
    except UnicodeEncodeError:
        return False


def rf_values_ok(obj):
    """D-d, P2 #1: True when every non-container value inside a response_format is text, except at most RF_SCALARS
    values that each stand directly under a fixed keyword: a whole number with |n| <= RF_INT_MAX under RF_INT_KEYS, a
    boolean under RF_BOOL_KEYS. Any other number or boolean (in a list, under `items`, `enum`, `const`, a property
    the writer named), a float and null are refused: they would reach the engine unread by the gate and the level
    code, a channel for anything encoded as numbers."""
    scalars = [0]

    def ok(o, key):
        if isinstance(o, dict):
            return all(ok(v, k) for k, v in o.items())
        if isinstance(o, list):
            return all(ok(v, None) for v in o)
        if isinstance(o, str):
            return True
        scalars[0] += 1
        if type(o) is bool:
            return key in RF_BOOL_KEYS
        return type(o) is int and key in RF_INT_KEYS and abs(o) <= RF_INT_MAX
    return ok(obj, None) and scalars[0] <= RF_SCALARS


def temperature_ok(t):
    """P2 #1: a temperature from 0 to 2 with at most one decimal (0, 0.7, 2): a float with more digits carried ~53
    bits to the engine untouched by any check."""
    return _is_num(t) and 0 <= t <= 2 and float(round(t, 1)) == float(t)


def chat_body(payload, engine):
    """H3/H10: the whitelisted chat body -> the body that is sent: the row's model forced, max_tokens clamped."""
    if set(payload) - set(CHAT_FIELDS):
        raise _fail("bad_request", "the chat payload holds a field outside messages, max_tokens, temperature, "
                                   "response_format")
    if not all(_utf8_ok(x) for x in strings_in(payload)):
        raise _fail("bad_request", "the chat payload holds text that is not valid Unicode (a lone surrogate)")
    msgs = payload.get("messages")
    if not isinstance(msgs, list) or not 1 <= len(msgs) <= MAX_MESSAGES:
        raise _fail("bad_request", "messages must be a list of 1 to %d messages" % MAX_MESSAGES)
    for m in msgs:
        if not (isinstance(m, dict) and set(m) == {"role", "content"} and m["role"] in ROLES
                and isinstance(m["content"], str)):
            raise _fail("bad_request", "each message is exactly {role: system|user|assistant, content: text}")
    n = payload.get("max_tokens", MAX_TOKENS)
    if type(n) is not int or n < 1:
        raise _fail("bad_request", "max_tokens must be a positive integer")
    body = {"messages": [{"role": m["role"], "content": m["content"]} for m in msgs], "max_tokens": min(n, MAX_TOKENS)}
    if "temperature" in payload:
        t = payload["temperature"]
        if not temperature_ok(t):
            raise _fail("bad_request", "temperature must be a number from 0 to 2 with at most one decimal")
        body["temperature"] = t
    if "response_format" in payload:
        rf = payload["response_format"]
        if not (isinstance(rf, dict) and rf.get("type") in RF_TYPES and rf_values_ok(rf)
                and len(json.dumps(rf)) <= MAX_RF_BYTES):
            raise _fail("bad_request", "response_format must be an object of type json_schema, json_object or text "
                                       "under 64 KB, holding only text, plus at most %d whole numbers (up to %d) or "
                                       "booleans each directly under a JSON-schema limit keyword"
                        % (RF_SCALARS, RF_INT_MAX))
        body["response_format"] = rf
    if engine.get("model"):
        body["model"] = engine["model"]
    return body


# ---- the hosted body: built here from the snapshots, never forwarded (U5) -----------------------------------------
# A hosted row gets ONE body shape, built by the broker: the shipped vault-answer template (system text, labels and
# response_format, templates/packet-scaffold.json), the signed row's model, fixed constants, the question (a grammar
# sentence about a reviewed page, or a free-text line) and the passages the broker retrieves itself from the signed
# manifest's snapshots. The caller chooses only the question: no passage, number, message, role or schema.

HOSTED_TEMPLATE = "vault-answer-v2"
HOSTED_FIELDS = ("template", "grammar", "question")
HOSTED_MAX_TOKENS = 2048            # the answer's ceiling: a constant, never the caller's
HOSTED_TEMPERATURE = 0.0
HOSTED_K = 10                       # pages ranked (gt_vault_answer's default --k)
HOSTED_PASSAGE_TOKENS = 6000        # passage budget (gt_vault_answer's characters/3 count)
_TEMPLATE, _VA = {}, {}


def vault_answer_template():
    """-> the shipped vault-answer template {system, question_label, passages_label, grammar, response_format}.
    Missing or malformed (a grammar sentence without exactly one {T}): farm_incompatible (fail closed: no hosted body
    can be built)."""
    if "t" not in _TEMPLATE:
        path = os.path.join(os.path.dirname(HERE), "templates", "packet-scaffold.json")
        try:
            with open(path, encoding="utf-8") as fh:
                t = json.load(fh).get("vault_answer_template")
        except (OSError, ValueError, AttributeError):
            t = None
        ok = isinstance(t, dict) and all(isinstance(t.get(k), str) and t[k] for k in
                                         ("system", "question_label", "passages_label")) \
            and isinstance(t.get("response_format"), dict) and isinstance(t.get("grammar"), list) \
            and 0 < len(t["grammar"]) <= 26 and all(isinstance(g, str) and g.count("{T}") == 1 for g in t["grammar"])
        if not ok:
            raise _fail("farm_incompatible", "this gt-farm ships no usable vault-answer template")
        _TEMPLATE["t"] = t
    return _TEMPLATE["t"]


def _va():
    """-> (gt_vault_answer, gt_keyword_recall) from gt core (found by gt_farm_corpus_lib, never by a variable): the
    sealed retrieval code. Missing, or a gt core without snapshot_passages: farm_incompatible."""
    if "m" not in _VA:
        CL = _cl()
        try:
            va, kr = CL._core("gt_vault_answer"), CL._core("gt_keyword_recall")
        except Exception:                      # noqa: BLE001 -- any failure to load is "no retrieval code"
            va = kr = None
        if not hasattr(va, "snapshot_passages") or not hasattr(kr, "words"):
            raise _fail("farm_incompatible", "gt core's pure retrieval (gt_vault_answer.snapshot_passages) is missing")
        _VA["m"] = (va, kr)
    return _VA["m"]


def passage_id(i):
    """-> the marker id for passage i (1-based): A..Z, AA..AZ, BA.. (gt_vault_answer.passage_id)."""
    out = ""
    while i > 0:
        i, r = divmod(i - 1, 26)
        out = chr(ord("A") + r) + out
    return out


def render_passage(lines):
    """-> a passage's text: whitespace-only lines are blank, a run of blank lines is ONE blank line, none at either
    end. '' when nothing is left (such a passage is not sent)."""
    out = []
    for ln in lines:
        ln = ln if ln.strip() else ""
        if ln == "" and (not out or out[-1] == ""):
            continue
        out.append(ln)
    while out and out[-1] == "":
        out.pop()
    return "\n".join(out)


def snapshot_text(data):
    """-> reviewed bytes as the level code reads the live file: UTF-8 with bad bytes replaced, universal newlines."""
    return data.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")


def title_of(rel):
    """-> the grammar slot's title: the file name of a manifest path, without .md."""
    name = rel.rsplit("/", 1)[-1]
    return name[:-3] if name.lower().endswith(".md") and len(name) > 3 else name


def hosted_question(LV, payload, files, tpl):
    """-> (question, grammar slot or None) of a v2 payload; any other shape is bad_request. A grammar slot must be
    an OWNER-written page of the manifest (R7)."""
    if not isinstance(payload.get("template"), str) or payload["template"] != HOSTED_TEMPLATE:
        raise _fail("bad_request", "a hosted engine takes only {template: %s, grammar: {t, slot}} or {template: %s, "
                                   "question}" % (HOSTED_TEMPLATE, HOSTED_TEMPLATE))
    if set(payload) - set(HOSTED_FIELDS) or ("grammar" in payload) == ("question" in payload):
        raise _fail("bad_request", "a hosted chat holds the template and exactly one of grammar, question")
    if "question" in payload:
        q = payload["question"]
        if not isinstance(q, str) or LV.canon_question(q) != q:
            raise _fail("bad_request", "the question must be one canonical line of at most %d characters"
                        % LV.QUESTION_MAX)
        return q, None
    g, n = payload["grammar"], len(tpl["grammar"])
    if not (isinstance(g, dict) and set(g) == {"t", "slot"} and type(g["t"]) is int and 0 <= g["t"] < n
            and isinstance(g["slot"], str)):
        raise _fail("bad_request", "grammar is {t: 0..%d, slot: a reviewed page's vault-relative path}" % (n - 1))
    ent = next((e for e in files if e["path"] == g["slot"]), None)
    if ent is None or ent.get("provenance") != "owner":
        raise _fail("bad_request", "the grammar slot must name an owner-written page of the signed farm manifest")
    q = tpl["grammar"][g["t"]].replace("{T}", title_of(g["slot"]))
    if LV.canon_question(q) != q:
        raise _fail("bad_request", "that page's title cannot stand in a question")
    return q, g["slot"]


def hosted_plan(FS, payload, eng, cur, vault, now):
    """-> {body, sources, question, route, builder, passages, block} for a hosted chat: the body built from the
    template over the passages retrieved from the manifest's snapshots (a pure function of the question and the
    snapshots). route "unattended" (a grammar request under a live grant naming this engine: owner-written pages
    only, the sentence is the broker's own `builder` line) or "attended". `sources` are the live vault paths of the
    passages' files, for the level proof only."""
    LV, CL = FS.LV, _cl()
    m, tpl = cur["manifest"], vault_answer_template()
    q, slot = hosted_question(LV, payload, m["files"], tpl)
    block = CL.unattended_block(m, now) if slot is not None else None
    if block is not None and block["engine"] != eng["name"]:
        raise _fail("bad_request", "the unattended grant names another engine")
    route = "unattended" if block is not None else "attended"
    pool = [e for e in m["files"] if route == "attended" or e.get("provenance") == "owner"]
    pages = {}
    for e in pool:
        try:
            pages[e["path"]] = snapshot_text(CL.read_snapshot(m, e["path"], current=cur))
        except CL.CorpusError:
            raise _fail("hosted_off", "a snapshot of the signed farm manifest is missing or is not its sha256")
    va, kr = _va()
    chosen = []
    for p in sorted(va.snapshot_passages(kr, q, pages, HOSTED_K, HOSTED_PASSAGE_TOKENS),
                    key=lambda p: (p["path"], p["start"])):
        t = render_passage(p["text"].split("\n"))
        if t:
            chosen.append((p, t))
    if not chosen:
        raise _fail("no_match", "no reviewed passage holds the question's words")
    user = "%s\n%s\n\n%s\n%s" % (tpl["question_label"], q, tpl["passages_label"],
                                 "\n".join("[%s]\n%s\n" % (passage_id(i), t) for i, (_p, t) in enumerate(chosen, 1)))
    body = {"messages": [{"role": "system", "content": tpl["system"]}, {"role": "user", "content": user}],
            "max_tokens": HOSTED_MAX_TOKENS, "temperature": HOSTED_TEMPERATURE,
            "response_format": json.loads(json.dumps(tpl["response_format"])), "model": eng["model"]}
    shown = [{"id": passage_id(i), "path": p["path"], "heading": p.get("heading") or "", "start": p["start"],
              "end": p["end"], "text": t} for i, (p, t) in enumerate(chosen, 1)]
    sources = sorted({os.path.join(vault, *p["path"].split("/")) for p, _t in chosen})
    return {"body": body, "sources": sources, "question": q, "route": route, "passages": shown, "block": block,
            "builder": q if route == "unattended" else None}


def message_text(body):
    """-> the messages' text joined by newlines: what the level code proves for a hosted body (its response_format
    is the shipped template's, so it carries no caller text)."""
    return "\n".join(m["content"] for m in body["messages"])


def job_input(data):
    """U11 (K6): -> (text, lines sent, lines in the file) of a farm_job file's reviewed bytes: blank-line runs as one
    blank line (render_passage), then THE FIXED CUT: whole lines from the top while they fit JOB_INPUT_CHARS. An empty
    file, or a first line that does not fit, is bad_request."""
    lines = render_passage(snapshot_text(data).split("\n")).split("\n")
    kept, size = [], 0
    for ln in lines:
        size += len(ln) + (1 if kept else 0)
        if size > JOB_INPUT_CHARS:
            break
        kept.append(ln)
    while kept and not kept[-1]:
        kept.pop()
    if not kept:
        raise _fail("bad_request", "the file is empty, or its first line is longer than %d characters"
                    % JOB_INPUT_CHARS)
    return "\n".join(kept), len(kept), len(lines)


# ---- config integrity and the snapshot (H1, H7) ------------------------------------------------------------------

def _check_ancestors(d):
    """H1: no directory above a config file may let another user swap it: each is owned by us or root and is not
    group/world-writable unless sticky (a sticky directory stops others renaming or removing our entries)."""
    while True:
        try:
            st = os.stat(d)
        except OSError:
            raise _Unsafe(d)
        if st.st_uid not in (0, my_uid()) or (st.st_mode & 0o022 and not st.st_mode & stat.S_ISVTX):
            raise _Unsafe(d)
        parent = os.path.dirname(d)
        if parent == d:
            return
        d = parent


def file_sig(path):
    """H1 + H7: -> (dev, ino, size, mtime_ns) of the real file at `path` (None when absent) after checking it is a
    regular file we own that nobody else can write, under directories nobody else can write. Raises _Unsafe (also
    for a path that cannot be stat'ed, such as one through a regular file). A key file is only stat'ed here;
    FS.load_key is the one place its contents are read."""
    try:
        real = os.path.realpath(path)
        st = os.stat(real)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        raise _Unsafe(path)
    if not stat.S_ISREG(st.st_mode):
        raise _Unsafe(path)
    if os.name != "nt":                        # Windows has no uid or mode bits; an ACL check is not in v1
        if st.st_uid != my_uid() or st.st_mode & 0o022:
            raise _Unsafe(path)
        _check_ancestors(os.path.dirname(real))
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


def key_state(path):
    """-> ("ok", sig) or ("unsafe",). Kept for every key path, refused ones included, and re-taken before each
    request, so a key file that is fixed (chmod back to 600: the mtime does not move) is picked up (item 5)."""
    try:
        return ("ok", file_sig(path))
    except _Unsafe:
        return ("unsafe",)


def key_file_path(engine):
    """-> the path of the engine's key FILE, or "" when its key lives elsewhere (none, Keychain, ChatGPT sign-in)."""
    kf = engine.get("key_file") or ""
    if not kf or kf == "chatgpt-plan" or kf.startswith("keychain:"):
        return ""
    return os.path.expanduser(kf)


def corpus_path():
    """U5: the installed signed farm manifest (gt_farm_corpus_lib's current.json)."""
    CL = _cl()
    return os.path.join(CL.corpus_dir(), CL.CURRENT)


def base_sig():
    """H1/H7: -> (config sig, table path, table sig, override sig, manifest sig); raises _Unsafe on any unsafe
    file."""
    FS = _farm()[0]
    cs = file_sig(config_path())
    table = FS.services_path(None, FS.vault_path()) if cs else None
    ts = file_sig(table) if table else None
    ovs = file_sig(FS.override_path(table)) if table else None
    return (cs, table, ts, ovs, file_sig(corpus_path()))


def hosted(eng):
    """U5: True for a row served from the signed manifest (the only hosted rows there are)."""
    return "manifest_row" in eng


def _row_engine(FS, EG, row):
    """-> (engine, None) or (None, why refused) for one TABLE row (item 2: any per-row error is a bad row). Only a
    local row is served from the table (U5, K1): a hosted row comes from the signed manifest alone."""
    try:
        eng = FS.engine_from_row(row)
    except (SystemExit, OSError, ValueError, KeyError, TypeError):
        return None, "the engine's row is not valid"
    if eng.get("transport") != SERVED_TRANSPORT or eng.get("api") != SERVED_API:
        return None, "the broker serves only chat-completions rows with the openai-chat api"
    if not EG.is_local(eng):
        return None, "a hosted row is served only from the signed farm manifest, never from the services table"
    return eng, None


def manifest_engine(FS, row):
    """U5: -> the engine for one signed manifest row: its name, base_url, model, key file, api, origin and Hugging Face
    repo exactly as signed (the key file is what key_ref names: gt_farm_corpus_lib.key_path), hosted, transport
    chat-completions, and the row itself (`manifest_row`: freeze sends its signed extras). Nothing comes from the
    services table: the send checks (the Hugging Face gate and ADR-49's first-party exemption, the adapter) judge
    the signed values. An api the broker does not serve for a hosted row is a ValueError (a bad signed row)."""
    if row.get("api") not in HOSTED_APIS:
        raise ValueError("the signed row names an api the broker does not serve")
    eng = FS.engine_from_row({"name": row["name"], "transport": SERVED_TRANSPORT, "api": row["api"],
                              "base_url": row["base_url"], "model": row["model"], "local": "no",
                              "key_file": _cl().key_path(row["key_ref"]), "origin": row["origin"],
                              "hf_repo": row["hf_repo"], "provider": row["provider"]})
    eng["manifest_row"] = row
    return eng


def build_snapshot(base):
    """H7: -> one immutable snapshot {base, keys, engines, bad}: every served engine by name (the table's LOCAL rows,
    then the signed manifest's rows, which win over a table row of the same name), the rows refused by name, and the
    state of every key file path (refused ones included, item 5)."""
    FS, EG = _farm()[:2]
    engines, bad, keys, rows = {}, {}, {}, []
    if base[1] and base[2]:
        try:
            rows = [(r, None) for r in FS.parse_services(base[1])]
        except (SystemExit, OSError, ValueError):
            raise _fail("engine_config", "the services table could not be read")
    if base[4]:
        CL = _cl()
        try:
            rows += [(None, r) for r in CL.load_current()["manifest"]["rows"]]
        except CL.CorpusError:
            pass                                   # no usable signed manifest: no hosted row (hosted answers off)
    for row, mrow in rows:
        if mrow is not None:
            name = mrow["name"]
            try:
                eng, why = manifest_engine(FS, mrow), None
            except (SystemExit, OSError, ValueError, KeyError, TypeError):
                eng, why = None, "the signed manifest row is not valid"
            bad.pop(name, None)
        else:
            name = str(row.get("name") or "") if isinstance(row, dict) else ""
            if not _NAME.match(name):
                continue
            eng, why = _row_engine(FS, EG, row)
        kf = key_file_path(eng) if eng else ""
        if kf:
            keys[kf] = key_state(kf)
            if keys[kf][0] != "ok":
                why = "the engine's key file is not yours or is writable by others"
        if why:
            bad[name] = why
            engines.pop(name, None)
        else:
            engines[name] = eng
    return {"base": base, "keys": keys, "engines": engines, "bad": bad}


def snapshot_current(snap):
    """-> True when nothing the snapshot was built from has changed (dev, inode, size, mtime_ns; key safety)."""
    try:
        return base_sig() == snap["base"] and all(key_state(k) == v for k, v in snap["keys"].items())
    except _Unsafe:
        return False


# ---- the upstream call: FS.post's wire semantics with a hard deadline and a capped read (H3, item 3) ------------
# FS.post takes neither a deadline nor a size cap, so the broker posts through gt_farm_egress.open_url itself and
# keeps what FS.post does on that wire: EG.wire_refusal first, the row's provider extras and endpoint fixes, the
# token-field retry (max_output_tokens) and its memory, and the refusal of a reply whose model is a Claude model.

def stuck(name):
    """N1: -> True when this engine already has ABANDON_CAP upstream workers still running past their deadline."""
    with _ab_lock:
        return _abandoned.get(name, 0) >= ABANDON_CAP


def bounded(fn, deadline, name, late=None):
    """Run fn() in a worker thread; -> its result, or raise _Late when `deadline` passes first. The caller gets its
    answer on time. An abandoned worker reading a body stops at the deadline inside read_capped; one stuck in slow
    headers runs on until a socket timeout, so it is counted against its engine (ABANDON_CAP, N1) until it ends. At
    most UPSTREAM_SLOTS workers exist at once (one more is broker_busy); a slot is released if the thread cannot
    start (N3). `late(box)` runs in the worker when an ABANDONED worker finishes (F4: settle a late reply)."""
    if stuck(name):
        raise _fail("engine_down", "earlier calls to this engine are still hanging; not contacted")
    if not _upstream.acquire(blocking=False):
        raise _fail("broker_busy", "too many upstream calls are in flight")
    box = {"abandoned": False, "done": False}

    def run():
        try:
            box["r"] = fn()
        except BaseException as e:             # noqa: BLE001 -- handed to the waiting thread, which re-raises it
            box["e"] = e
        finally:
            with _ab_lock:
                box["done"] = True
                was_abandoned = box["abandoned"]
                if was_abandoned:
                    _abandoned[name] -= 1
                    if not _abandoned[name]:
                        del _abandoned[name]
            _upstream.release()
            if was_abandoned and late is not None:
                try:
                    late(box)
                except Exception:              # noqa: BLE001 -- a late settlement must never kill the worker loudly
                    _diag("a late spend settlement failed")
    t = threading.Thread(target=run, daemon=True)
    try:
        t.start()
    except RuntimeError:
        _upstream.release()
        raise _fail("broker_busy", "no thread could be started for the upstream call")
    t.join(max(0.0, deadline - time.monotonic()))
    with _ab_lock:
        if not box["done"]:
            box["abandoned"] = True
            _abandoned[name] = _abandoned.get(name, 0) + 1
            raise _Late()
    if "e" in box:
        raise box["e"]
    return box["r"]


def read_capped(r, deadline, cap):
    """-> the body, read in chunks; _Late past the deadline, _Oversize past `cap` (a dripping or huge reply)."""
    rd = getattr(r, "read1", None) or r.read
    buf = bytearray()
    while True:
        if time.monotonic() > deadline:
            raise _Late()
        chunk = rd(65536)
        if not chunk:
            return bytes(buf)
        buf += chunk
        if len(buf) > cap:
            raise _Oversize()


def post_once(FS, EG, eng, data, key, deadline, got=None):
    """One POST through EG.open_url to the row's adapter path: base_url/chat/completions (openai-chat). A chatgpt-plan
    row is never sent from here: it goes only through LOTR (lotr_via). -> (http code, body bytes; a non-200
    body is read only for a 400, at most ERR_PEEK, and never leaves the broker). Raises EG.WireRefused, _Late,
    _Oversize or a transport error. `got` (a
    dict) is marked "opened" just before the address is opened: until then nothing can have been sent."""
    left = deadline - time.monotonic()
    if left <= 0:
        late = _Late()
        late.not_sent = True
        raise late
    adapter = FS.ADP.get(eng.get("api"))
    media = FS.ADP.produces(eng.get("api")) != "text"
    if adapter.name == PLAN_API:
        refused = EG.WireRefused("not sent: a ChatGPT plan row is sent only through LOTR")
        refused.not_sent = True
        raise refused
    if adapter.name not in HOSTED_APIS or not adapter.direct or (media and not hosted(eng)):
        refused = EG.WireRefused("not sent: the broker serves openai-chat for a signed row only")
        refused.not_sent = True                 # F3: nothing was sent, so a media reserve is released
        raise refused
    headers = {"Content-Type": "application/json", "User-Agent": "gt-farm-broker/%s" % GT_VERSION}
    headers.update(adapter.headers(key))
    if got is not None:
        got["opened"] = True
    try:
        with EG.open_url(eng, eng["base_url"] + adapter.path(eng), left, data=bytes(data),
                         headers=headers, method="POST") as r:
            raw = read_capped(r, deadline, MAX_REPLY_BYTES)
            return r.status, raw
    except urllib.error.HTTPError as e:
        body = b""
        try:
            if e.code == 400:
                body = read_capped(e, deadline, ERR_PEEK)
        except (_Late, _Oversize, OSError, http.client.HTTPException, ValueError):
            body = b""
        finally:
            e.close()
        return e.code, body


PLAN_FINISH = {"max_output_tokens": "length", "content_filter": "content_filter"}


def unit_dir():
    """-> a made, private (700) temporary folder for a unit's workspace: in the system temp folder, else /tmp, never at or
    inside ~/.claude (the agent loop refuses a workspace there); a candidate that cannot make one is skipped. Removed by
    its owner (cleanup()). Raises BrokerError when none will do."""
    home = os.path.realpath(os.path.join(os.path.expanduser("~"), ".claude"))
    try:
        system = tempfile.gettempdir()
    except OSError:                                 # no usable system temp folder: /tmp is still tried
        system = "/tmp"
    for cand in (system, "/tmp"):
        real = os.path.realpath(cand)
        if real == home or real.startswith(home + os.sep) or not os.path.isdir(real):
            continue
        try:
            return tempfile.TemporaryDirectory(prefix="gt-unit-", dir=real)
        except OSError:
            continue
    raise _fail("engine_config", "no temporary folder outside ~/.claude to run the unit in")


def test_summary(r):
    """-> what a hosted engine learns from its tests: pass or fail, nothing the run printed or chose. The code under
    test is engine-written and can read this machine, so output, counts and the exit number could all carry it."""
    return "exit 0\nOK" if r.get("rc") == 0 else "exit 1\nFAILED"


def plan_reply(raw):
    """-> the reply of a chatgpt-plan event stream (OpenAI's Responses API, `stream: true`; gt_chatgpt_login reads the
    same events) as ONE openai-chat-shaped object, so the broker's charge, redaction, unscrub and every caller read it
    as they read any hosted reply: {model, choices: [{index, message: {role, content}, finish_reason}], usage:
    {prompt_tokens, completion_tokens}}. The text is the output_text deltas (else the completed response's output_text
    parts). Finished function_call items (else the completed response's) become message.tool_calls. Only `data:` lines are read; a line that is not JSON is skipped. A stream that failed, or ended without a
    completed (or incomplete) response, is engine_bad_reply: nothing half-made is passed on. Engine text is data."""
    text, model, done, finish, usage, final, items = [], None, False, "stop", {}, None, []
    for line in raw.decode("utf-8", "replace").splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        try:
            ev = json.loads(line[5:].strip())
        except (ValueError, RecursionError):
            continue
        if not isinstance(ev, dict):
            continue
        t = ev.get("type")
        resp = ev.get("response") if isinstance(ev.get("response"), dict) else {}
        if isinstance(resp.get("model"), str) and resp["model"]:
            model = resp["model"]
        if t == "response.output_text.delta" and isinstance(ev.get("delta"), str):
            text.append(ev["delta"])
        elif t == "response.output_item.done" and isinstance(ev.get("item"), dict):
            items.append(ev["item"])
        elif t in ("response.completed", "response.incomplete"):
            done, final = True, resp
            u = resp.get("usage") if isinstance(resp.get("usage"), dict) else {}
            usage = {k: u[s] for k, s in (("prompt_tokens", "input_tokens"), ("completion_tokens", "output_tokens"))
                     if type(u.get(s)) is int and u[s] >= 0}
            details = u.get("input_tokens_details")
            if isinstance(details, dict) and type(details.get("cached_tokens")) is int and details["cached_tokens"] >= 0:
                usage["cached_tokens"] = details["cached_tokens"]
            if t == "response.incomplete":
                why = (resp.get("incomplete_details") or {}).get("reason") \
                    if isinstance(resp.get("incomplete_details"), dict) else None
                finish = PLAN_FINISH.get(why, "length" if why is None else str(why)[:40])
        elif t in ("response.failed", "error"):
            raise _fail("engine_bad_reply", "the ChatGPT-plan stream reported a failure")
    if not done:
        raise _fail("engine_bad_reply", "the ChatGPT-plan stream ended without a completed response")
    out_text = "".join(text)
    if not out_text and isinstance(final.get("output"), list):
        out_text = "".join(c.get("text", "") for o in final["output"] if isinstance(o, dict)
                           for c in (o.get("content") if isinstance(o.get("content"), list) else [])
                           if isinstance(c, dict) and c.get("type") == "output_text" and isinstance(c.get("text"), str))
    message = {"role": "assistant", "content": out_text}
    output = final.get("output") if isinstance(final.get("output"), list) else []
    calls = [o for o in items if o.get("type") == "function_call"] \
        or [o for o in output if isinstance(o, dict) and o.get("type") == "function_call"]
    if calls and finish == "stop":                    # a cut-off reply's call may be cut: never run it
        if not all(isinstance(o.get(k), str) for o in calls for k in ("call_id", "name", "arguments")):
            raise _fail("engine_bad_reply", "the ChatGPT-plan stream held a malformed tool call")
        message["tool_calls"] = [{"id": o["call_id"], "type": "function",
                                  "function": {"name": o["name"], "arguments": o["arguments"]}} for o in calls]
        finish = "tool_calls"
    out = {"choices": [{"index": 0, "message": message, "finish_reason": finish}]}
    if model:
        out["model"] = model
    if usage:
        out["usage"] = usage
    return out


def with_extras(body, extras):
    """-> a copy of `body` with the signed manifest row's provider extras merged in (one level deep, as the farm's
    own merge); {} for a local row (the farm gives a local row none)."""
    out = dict(body)
    for k, v in (extras or {}).items():
        out[k] = {**out[k], **v} if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def freeze(FS, eng, body):
    """Design 31 R1: -> the outbound body as immutable bytes, built once: the signed row's provider extras (U5: the
    manifest's, never recomputed) and the endpoint fixes applied, strict JSON. The gate and the send read these
    bytes. A signed chatgpt-plan row's body is its adapter's (gt_farm_adapters chatgpt-plan: instructions = the system
    text, input = the other messages, store false, stream true; the adapter carries no temperature, token limit or
    schema), built from the same (scrubbed) messages; a signed extra may not replace one of those fields."""
    extras = (eng.get("manifest_row") or {}).get("extras")
    if FS.ADP.produces(eng.get("api")) != "text":
        if not hosted(eng):
            raise _fail("engine_config", "a media row must be hosted")
        if set(extras or {}) & set(MEDIA_WIRE_KEYS):
            raise _fail("engine_config", "the signed row's extras would replace a field of the media request")
        try:
            wire = FS.ADP.get(eng.get("api")).build(body["messages"], {"model": eng.get("model") or None})
        except ValueError as e:
            raise _fail("bad_request", str(e))
        final = with_extras(wire, extras)
    elif hosted(eng) and eng.get("api") == PLAN_API:
        if set(extras or {}) & set(PLAN_WIRE_KEYS):
            raise _fail("engine_config", "the signed row's extras would replace a field of the plan request")
        wire = FS.ADP.get(PLAN_API).build(body["messages"], {"model": eng.get("model") or None,
                                          "tools": body.get("tools"), "tool_choice": body.get("tool_choice")})
        final = with_extras(wire, extras)
    else:
        final = FS._endpoint_fixes(eng, with_extras(body, extras))
    return json.dumps(final, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _swapped_bytes(FS, frozen):
    """-> the frozen body with its token limit under max_output_tokens (no text changes), or None."""
    swapped = FS._swap_token_field(json.loads(frozen))
    return None if swapped is None else json.dumps(swapped, ensure_ascii=False, separators=(",", ":"),
                                                   allow_nan=False).encode("utf-8")


def tickets_module():
    """-> gt_farm_tickets. A job's call that cannot be counted is not made."""
    try:
        import gt_farm_tickets
    except ImportError:
        raise _fail("engine_config", "this farm cannot count a job's calls, so it takes none")
    return gt_farm_tickets


def _args_sha(args):
    return hashlib.sha256(json.dumps(args or {}, sort_keys=True, default=str).encode()).hexdigest()


def _refuse_state(TK, state, job, root, agent=False):
    if state == "closed":
        return _fail("broker_refused", "the job is closed; nothing was sent", reason="job_closed")
    if state == "full":
        return _fail("broker_busy", "the job has too many calls in flight; nothing was sent", reason="calls_in_flight")
    return _fail("job_exhausted", "this job has used its %d model calls; nothing was sent"
                 % TK.call_limit(job, root=root, agent=agent))


def job_exhausted(job, root):
    """Refuse when `job` has no ticket left (a call that cannot be counted is refused too)."""
    TK = tickets_module()
    try:
        state = TK.status(job, root=root)
    except (OSError, ValueError):
        raise _fail("engine_config", "the job's tickets cannot be read, so nothing is sent")
    if state != "available":
        raise _refuse_state(TK, state, job, root)


def job_order(order, job, root, tried, benched=()):
    """-> DART's order for a DART job: an engine that answered it with an error status is left out; one the job has
    not used comes before one it has (`tried`: the caller's own list of those), which is used again when no other can
    take it; one that gave an empty or unusable answer comes last, so it is asked again only then (owner ruling
    2026-12-05: with one eligible engine an empty answer does not end the job). One DART has `benched` comes behind
    every other that gave this job no such answer, used or not. Raises no_engine when every engine offered is left
    out."""
    TK = tickets_module()
    try:
        seen = {t["engine"] for t in TK.used(job, root=root)} | set(tried)
    except (OSError, ValueError):
        raise _fail("engine_config", "the job's tickets cannot be read, so nothing is sent")
    bad = TK.broken(job, root=root)
    empty = TK.emptied(job, root=root)
    left = sorted((n for n in order if n not in bad),
                  key=lambda n: (n in empty, n in benched, n in seen))              # stable: DART's order
    if not left:
        raise _fail("no_engine", "every engine on offer answered this job with an error")
    return left


class JobTickets(object):
    """The tickets of one request of a DART job. upstream_chat takes one just before each post and gives it back only
    when that post certainly sent nothing. `last` is the number of the newest ticket kept, None before one is."""

    def __init__(self, job, root, ask="", agent=False):
        self.job, self.root, self.kept, self.agent = job, root, [], agent    # agent: a tool run's turns
        self.ask = ask[:200] if isinstance(ask, str) else ""

    @property
    def last(self):
        return self.kept[-1] if self.kept else None

    def take(self, engine, via="lotr", sha="", conn=""):
        TK = tickets_module()
        try:
            n, dispatch = TK.admit(self.job, engine, via, ask=self.ask, sha=sha, conn=conn, root=self.root,
                                   agent=self.agent)
        except (OSError, ValueError):
            raise _fail("engine_config", "the job's ticket could not be written, so nothing is sent")
        if n is None:
            raise _refuse_state(TK, dispatch, self.job, self.root, self.agent)
        self.kept.append(n)
        return n, dispatch

    def end(self, n, outcome):
        try:
            tickets_module().end(self.job, n, outcome, root=self.root)
        except (OSError, ValueError):
            pass

    def give_back(self, n):
        if tickets_module().give_back(self.job, n, root=self.root):
            self.kept.remove(n)


def _nothing_sent(e):
    """-> `e`, marked: it was raised before anything could reach the engine."""
    e.not_sent = True
    return e


# LOTR's own refusals (gt-lotr's error codes). LOCKED: the gateway is closed or not running, so the job waits.
# NOT_SENT: raised before the gateway contacts the provider, so a DART job's ticket is given back. daemon_unreachable and
# unreachable are LOCKED but not NOT_SENT: both can be said after the request was handed on.
# the answers the supervisor is told of: the two the owner's fingerprint cures, and a policy fault (failed_closed), which
# no fingerprint cures but which must not leave jobs waiting with nobody told
FINGERPRINT = ("locked", "step_up", "failed_closed")
LOTR_LOCKED = ("locked", "step_up", "failed_closed", "unreachable", "daemon_unreachable")
# The sign-in codes (a plan row's sign-in, resolved by LOTR before anything is sent): two are that engine's setup fault,
# signin_unavailable (a busy refresh, the sign-in host unreachable) is a wait.
LOTR_SIGNIN_FAULT = ("signin_required", "signin_failed")
LOTR_NOT_SENT = frozenset({"signin_required", "signin_unavailable", "signin_failed","locked", "step_up", "failed_closed", "unlock_unavailable", "subject_gone",
                           "unattended", "peer_unidentified", "peer_refused", "mcp_only", "denied",
                           "rate_limited_locally", "unknown_connection", "op_denied", "wrong_tool", "audit_failed",
                           "call_key_required", "secret_missing", "secret_unreadable"})


def _lotr_closed(code=None):
    err = _fail("lotr_locked", "LOTR is closed or not running; the job waits and the provider was not asked")
    err.fingerprint = code in FINGERPRINT
    return err


def _no_unlock_client():
    """LOTR cannot load gt core's unlock client (a reinstall is needed): the job stops with that reason; it neither
    waits nor goes to another engine, which would meet the same gateway."""
    err = _fail("engine_config", "LOTR cannot ask the unlock authority (unlock_unavailable): reinstall gt so that "
                                 "gt-lotr finds gt core's unlock client; nothing was sent")
    return err


def job_locked(reason, marker):
    err = _fail("lotr_locked", "LOTR is closed or not running; the job waits and the provider was not asked",
                reason=reason)
    err.fingerprint = bool(marker)
    return err


def lotr_typed(code):
    why = code if isinstance(code, str) and _CODE.match(code) else "error"
    if why in ("locked", "step_up", "unreachable"):
        err = job_locked(why, True)
    elif why == "failed_closed":
        err = _fail("lotr_policy", "LOTR policy failed closed (%s); nothing was sent" % why, reason=why)
    elif why in ("mcp_only", "unattended", "not_allowed_unattended", "peer_unidentified", "peer_refused",
                 "subject_gone"):
        err = _fail("lotr_caller", "LOTR refused this caller (%s); nothing was sent" % why, reason=why)
    elif why in ("denied", "unlock_unavailable"):
        err = _fail("lotr_stop", "LOTR stopped this job (%s); nothing was sent" % why, reason=why)
    elif why in ("rate_limited_locally", "signin_unavailable"):
        err = _fail("rate_limited", "LOTR is temporarily limited (%s); nothing was sent" % why, reason=why)
    elif why in LOTR_SIGNIN_FAULT:
        err = _fail("engine_config", "LOTR could not sign in for this engine (%s); see gt_chatgpt_login.py status; "
                                     "nothing was sent" % why, reason=why)
    else:
        err = _fail("engine_config", "LOTR refused this engine (%s); nothing was sent" % why, reason=why)
    return _nothing_sent(err)


def lotr_refusal(code):
    """-> the broker's error for a LOTR error `code` that is not one of the transport's own."""
    if code in LOTR_LOCKED:
        err = _lotr_closed(code)
    elif code == "unlock_unavailable":
        err = _no_unlock_client()
    elif code == "rate_limited_locally":
        err = _fail("rate_limited", "the LOTR gateway's own limit on this connection is reached")
    elif code == "signin_unavailable":
        err = _fail("rate_limited", "the sign-in is not available just now (signin_unavailable); nothing was sent")
    elif code in LOTR_SIGNIN_FAULT:
        err = _fail("engine_config", "LOTR could not sign in for this engine (%s); see gt_chatgpt_login.py status; "
                                     "nothing was sent" % code)
    else:
        err = _fail("engine_refused", "LOTR did not send it (%s)" % code)
    return _nothing_sent(err) if code in LOTR_NOT_SENT else err


def lotr_look(via, job=False):
    """Before a ticket, a spend reserve or a log line: does LOTR answer, and does the unlock authority say it is
    open? It authorises nothing (LOTR's own gate decides each send); it keeps a closed door from costing anything.
    Never prompts."""
    _wire, client, connection = via
    try:
        client.request("ping", {})
    except Exception:                          # noqa: BLE001 -- any failure to be answered is "closed"
        if job:
            raise _nothing_sent(job_locked("daemon_down", False))
        raise _nothing_sent(_lotr_closed())
    verdict = authority_call("check", {"scope": "lotr:%s:write" % connection, "request": False})
    if job:
        if verdict is None:
            if authority_on():
                raise _nothing_sent(job_locked("authority_silent", True))
            return
        if verdict.get("allowed") is not False:
            return
        raise lotr_typed(verdict.get("code"))
    if verdict is None or verdict.get("allowed") is not False:
        return                                 # off, silent or allowing: LOTR's gate decides
    code = verdict.get("code")
    if code in ("locked", "step_up", "failed_closed"):
        raise _nothing_sent(_lotr_closed(code))
    if code == "unlock_unavailable":
        raise _nothing_sent(_no_unlock_client())
    code = code if isinstance(code, str) and _CODE.fullmatch(code) else "refused"
    raise _nothing_sent(_fail("engine_config", "the unlock authority refuses LOTR for this caller (%s)" % code))


def plan_route_on():
    """-> the owner's claude_plan_route setting, read strictly (anything doubtful is off)."""
    import gt_farm_plan_settings
    return gt_farm_plan_settings.load(config_path())["route"]


def chatgpt_route_on():
    """-> the owner's chatgpt_plan_route opt-in, read strictly (anything doubtful is off)."""
    import gt_farm_plan_settings
    return gt_farm_plan_settings.load(config_path())["chatgpt_route"]


def plan_signed(eng):
    """True for a hosted row whose own api and whose signed row's api are both the ChatGPT plan's. Never raises."""
    try:
        return bool(hosted(eng)) and eng.get("api") == PLAN_API and eng["manifest_row"].get("api") == PLAN_API
    except Exception:                                    # noqa: BLE001
        return False


def proxy_view(EG, eng, connection):
    """-> this signed row as egress judges it when its LOTR route is the local plan proxy: a lotr engine of
    `connection` for which EG.plan_proxy says yes; else None. A signed row carries no transport or connection of its
    own, so the route supplies them, and only for the proxy's address: every other row is judged as before.
    Two conditions on top, so nothing else is sent to that address: the route came on this broker's command line
    (--lotr-route, which the route window gives while it holds the port; never the farm_lotr_route setting), and
    claude_plan_route is on now."""
    if not connection or LOTR_ROUTE is None or not hosted(eng) or eng.get("base_url") != EG.PROXY_URL \
            or not plan_route_on():
        return None
    view = dict(eng, transport="lotr", connection=connection)
    return view if EG.plan_proxy(view) else None


def plan_row(FS, eng):
    """True only for the signed plan proxy row on its LOTR route (proxy_view), signed as openai-chat, origin anthropic,
    no repo. It names a model served on the owner's Claude plan: there is no file to scan."""
    row = eng.get("manifest_row")
    if not row or (row.get("api"), row.get("origin"), row.get("hf_repo")) != (SERVED_API, "anthropic", ""):
        return False
    EG = _farm()[1]
    return eng.get("base_url") == EG.PROXY_URL and \
        proxy_view(EG, eng, lotr_connection(FS, eng["name"])) is not None


def route_refusal(EG, eng, connection):
    """-> the wire gate's answer for a signed row whose LOTR route is `connection` (None: no route)."""
    view = proxy_view(EG, eng, connection)
    return EG.wire_refusal(view, "lotr") if view else EG.wire_refusal(eng, "direct")


def lotr_once(EG, via, eng, data, deadline, got=None, job=False, dispatch=None):
    left = deadline - time.monotonic()
    if left <= 0:
        raise _nothing_sent(_Late())
    why = route_refusal(EG, eng, via[2])
    if why:
        refused = EG.WireRefused(why)
        refused.not_sent = True
        raise refused
    W, client, connection = via
    if got is not None:
        got["opened"] = True
    try:
        extra = {"api": PLAN_API} if plan_signed(eng) else {}
        if extra and not chatgpt_route_on():             # the owner may have turned it off since lotr_via looked
            refused = EG.WireRefused("not sent: the ChatGPT plan route was turned off")
            refused.not_sent = True
            raise refused
        if dispatch is not None:
            code, reply = W.upstream(client, connection, bytes(data), eng["base_url"], left, dispatch=dispatch, **extra)
        else:
            code, reply = W.upstream(client, connection, bytes(data), eng["base_url"], left, **extra)
        if code == 200:
            return 200, json.dumps(reply).encode("utf-8")
        if got is not None and isinstance(reply, dict):
            got["reset_at"] = reply.get("reset_at")
        return code, b""
    except W.Refused:
        refused = EG.WireRefused("LOTR refused the send")
        refused.not_sent = True
        raise refused
    except W.Withheld:
        raise _fail("reply_withheld", "%s: LOTR withheld the reply; the job may be sent again on the direct route" %
                    eng["name"])
    except W.Failed as e:
        if e.code == "truncated":
            raise _Oversize(getattr(e, "chars", None))
        if e.code in ("bad_reply", "bad_response"):
            raise _fail("engine_bad_reply", "LOTR returned a bad reply")
        if job:
            if getattr(e, "sent", True) is False:
                raise lotr_typed(e.code)
            why_code = e.code if isinstance(e.code, str) and _CODE.match(e.code) else "error"
            lost = _Late() if e.code == "daemon_timeout" else urllib.error.URLError("unreachable")
            lost.lotr_reason = why_code
            raise lost
        if e.code == "daemon_timeout":
            raise _Late()
        if e.code == "network_error":
            raise urllib.error.URLError("unreachable")
        raise lotr_refusal(e.code if isinstance(e.code, str) and _CODE.fullmatch(e.code) else "error")


def upstream_chat(FS, EG, eng, frozen, key, deadline, late=None, got=None, via=None, ticket=None):
    """-> (http code, reply dict for a 200 else None) for the frozen body. Raises EG.WireRefused for a refused send
    or reply. `late` goes to bounded (F4); `got` (a dict) receives the reply's byte count and post_once's mark.
    `ticket` (a JobTickets): one is taken just before EACH post (the token-field second post takes its own); none
    left raises job_exhausted and that post is not made."""
    name = eng["name"]
    payload = json.loads(frozen)
    view = proxy_view(EG, eng, via[2]) if via is not None else None      # judged before the send, for its reply
    chat = eng.get("api") in (None, "", SERVED_API)       # the token-field retry is openai-chat's (as gt_farm_send's)
    remembered = chat and FS.TOKEN_FIELD_MEMORY.get(name) == "max_output_tokens"
    first = (_swapped_bytes(FS, frozen) if remembered else None) or frozen
    def post(data):
        if hosted(eng):
            stop_check()
            period_check()
            try:
                tripped = lockdown_note("send")
            except BrokerError as e:
                raise _nothing_sent(e)
            if tripped:
                raise _nothing_sent(_fail("farm_lockdown", "farm sending is locked down; nothing was sent"))
            stop_check()
            period_check()
        if ticket is not None:
            sha, conn = (_args_sha(json.loads(data)), via[2]) if via is not None else ("", "")
            n, disp = ticket.take(name, "lotr" if via is not None else "direct", sha, conn)
        else:
            n, disp = None, None
        wake = None
        if SERVICE and hosted(eng):
            try:
                wake = caffeinate()
            except Exception:
                wake = None
        try:
            if hosted(eng):
                stop_check()
                period_check()
            if via is not None:
                res = lotr_once(EG, via, eng, data, deadline, got, job=ticket is not None, dispatch=disp)
            else:
                res = post_once(FS, EG, eng, data, key, deadline, got)
        except BaseException as e:
            if n is not None:
                if getattr(e, "not_sent", False):
                    ticket.give_back(n)
                elif isinstance(e, _Oversize) or (isinstance(e, BrokerError) and e.code in ("reply_withheld", "engine_bad_reply")):
                    ticket.end(n, "reply")
                else:
                    ticket.end(n, "lost")
            raise
        finally:
            if wake is not None:
                try:
                    wake.terminate()
                except Exception:
                    pass
                try:
                    wake.wait(timeout=5)
                except Exception:
                    pass
        if n is not None:
            ticket.end(n, "reply")
        return res

    code, raw = bounded(lambda: post(first), deadline, name, late)
    if chat and code == 400 and not remembered and "max_output_tokens" not in payload and \
            FS._names_token_field({"error": raw.decode("utf-8", "replace")}):
        swapped = _swapped_bytes(FS, frozen)
        if swapped is not None:
            try:
                code2, raw2 = bounded(lambda: post(swapped), deadline, name, late)
            except BaseException as e:
                e.not_sent = False             # the engine had the first post: the request did reach it
                raise
            if code2 == 200:
                FS.TOKEN_FIELD_MEMORY[name] = "max_output_tokens"
                code, raw = code2, raw2
    if got is not None:
        got["reply_bytes"] = len(raw or b"")
    if code != 200:
        return code, None
    resp = _parse_reply(raw)
    models = FS._served_models(eng, resp)
    if view or plan_signed(eng):
        models = models or [""]                     # the plan proxy and the ChatGPT plan must name the model that served
    for served in models:
        if EG.reply_model_refusal(view or eng, served):
            raise EG.WireRefused("not sent: the reply's model is refused")
    return code, resp


def _parse_reply(raw):
    """-> the reply object; a reply that is not one JSON object (or nests past the recursion limit) is bad."""
    try:
        resp = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise _fail("engine_bad_reply", "the engine's reply is not JSON")
    if not isinstance(resp, dict):
        raise _fail("engine_bad_reply", "the engine's reply is not a JSON object")
    return resp


# ---- hosted rows: the farm's own send checks (owner ruling 2026-11-21, item 1) -----------------------------------

def strings_in(obj):
    """F1: -> every string inside a JSON value, keys and values, in order."""
    if isinstance(obj, str):
        return [obj]
    if isinstance(obj, dict):
        return [x for k, v in obj.items() for x in [k] + strings_in(v)]
    if isinstance(obj, list):
        return [x for v in obj for x in strings_in(v)]
    return []


def map_strings(obj, fn):
    """F1: -> obj with fn applied to every string, keys and values; two keys that become one refuse."""
    if isinstance(obj, str):
        return fn(obj)
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            nk = fn(k)
            if nk in out:
                raise _refused("scrub")
            out[nk] = map_strings(v, fn)
        return out
    if isinstance(obj, list):
        return [map_strings(v, fn) for v in obj]
    return obj


def packet_text(body):
    """-> the text a level is worked out over: every message's content, then every string inside the
    response_format (keys and values, F1), joined by newlines -- never a JSON spelling, which hides text behind
    escapes such as \\n."""
    parts = [m["content"] for m in body["messages"]]
    if "response_format" in body:
        parts += strings_in(body["response_format"])
    return "\n".join(parts)


def scrub_body(FS, body, vault):
    """-> (the body with every string the engine will see scrubbed by gt_farm_send.scrub_text, restore list). Each
    string is scrubbed on its own, response_format's keys and values included (F1); the scrub is deterministic per
    term, so each part gets the same placeholders release() gives the whole text."""
    restore, out = [], dict(body)

    def scrub(text):
        t, _counts, r = FS.scrub_text(text, vault)
        restore.extend(x for x in r if x not in restore)
        return t
    out["messages"] = [{"role": m["role"], "content": scrub(m["content"])} for m in body["messages"]]
    if "response_format" in body:
        out["response_format"] = map_strings(body["response_format"], scrub)
    return out, restore


CONTENT_REASONS = ("never-send", "scrub", "gate", "level")
# A job is not passed to the next engine for these: it waits (or has no call left), whatever else is on offer.
NO_PASS_ON = ("lotr_locked", "lotr_policy", "lotr_caller", "lotr_stop", "rate_limited", "job_exhausted", "broker_busy", "farm_off", "farm_lockdown", "no_period", "no_daily_cap", "needs_approval")


def passes_on(e):
    """-> True when a DART job may pass over this engine and try the next one."""
    if not getattr(e, "not_sent", False):
        return False
    if e.code not in NO_PASS_ON:
        return True
    return e.code == "rate_limited" and getattr(e, "reason", None) == "throttled"


# Why nobody could take a job, when it is only for the moment.
PASSING = ("no_lotr_route", "lotr_locked", "rate_limited", "daily_cap_reached", "engine_down", "broker_busy", "farm_off", "farm_lockdown", "no_period", "no_daily_cap")


def nobody_code(skipped):
    """-> what a DART job is told when every engine was passed over before any contact (owner ruling 2026-12-05: "no
    eligible engine" is not refused content): no_lotr_route when any row has no LOTR route; else the first code, in
    row order, in PASSING (a code the job can wait on); else engine_refused when any row's content was refused; else
    the one setup fault they all share (engine_config or spend_cap_reached); else no_engine."""
    codes = [d["code"] for d in skipped]
    if "no_lotr_route" in codes:
        return "no_lotr_route"
    for code in codes:
        if code in PASSING:
            return code
    if any(d.get("content") for d in skipped):
        return "engine_refused"
    if len(set(codes)) == 1 and codes[0] in ("engine_config", "spend_cap_reached"):
        return codes[0]
    return "no_engine"


def empty_answer(resp):
    """-> True when a chat reply holds no text and no tool call."""
    choices = resp.get("choices") if isinstance(resp, dict) else None
    first = choices[0] if isinstance(choices, list) and choices else None
    message = first.get("message") if isinstance(first, dict) else None
    if not isinstance(message, dict):
        return True
    content = message.get("content")
    if message.get("tool_calls"):
        return False
    return not (content.strip() if isinstance(content, str) else content)


def throttle_key(FS, eng):
    """What one 429 pause covers: every engine row of one Google account shares a quota (four gem-* rows failed together
    on 2026-12-09), so they share a pause; every signed ChatGPT-plan row shares one (the plan's own allowance);
    any other row has its own."""
    try:
        acct = str(FS._accounts().account_for(eng))
    except Exception:                                     # noqa: BLE001
        acct = ""
    if plan_signed(eng):                                  # one ChatGPT plan allowance for every plan row
        return "chatgpt-plan"
    return acct if acct.startswith("google") else str(eng.get("name"))


def throttle_words(name, retry_in):
    """The fixed sentence a refused call carries (never upstream text, H2)."""
    return ("%s is paused: its provider answered 429 (too many requests) several times in a row. The next try is "
            "allowed in about %d minutes." % (name, max(1, -(-int(retry_in) // 60))))


ACCOUNT_LIMITS_PATH = os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "farm", "account-limits.json")
ACCOUNT_LIMIT_FALLBACK = 2
SLOT_WAIT_S = 120.0
SLOT_POLL_MAX_S = 5.0
SLOT_LEASE_MARGIN_S = 60.0


def account_limit(acct, path=None):
    """How many hosted sends may run at once for one account key (throttle_key). The owner's
    account-limits.json maps account key -> positive integer, with an optional "default". A missing or
    bad file, or a bad value, means 2."""
    import json
    try:
        with open(path or ACCOUNT_LIMITS_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:                                     # noqa: BLE001
        return ACCOUNT_LIMIT_FALLBACK
    if not isinstance(data, dict):
        return ACCOUNT_LIMIT_FALLBACK
    for k in (acct, "default"):
        if isinstance(k, str) and k in data:
            v = data[k]
            if isinstance(v, int) and not isinstance(v, bool) and v > 0:
                return v
            return ACCOUNT_LIMIT_FALLBACK
    return ACCOUNT_LIMIT_FALLBACK


def busy_words(name, waited_s):
    """The fixed sentence a send refused for want of a slot carries (never upstream text, H2)."""
    return ("%s is busy: every send slot for its provider account was in use and none came free within %d "
            "seconds. Nothing was sent; try again later." % (name, int(waited_s)))


def take_send_slot(FS, GW, eng, req_timeout, sleep=None, clock=None):
    """Hold one concurrency slot for a hosted send, keyed by engine name and throttle_key account.
    Returns the gate's ticket, or None when the gate itself failed (the send then goes as before).
    Raises BrokerError("broker_busy") when no slot came free within SLOT_WAIT_S; nothing is sent."""
    import time
    sleep = sleep or time.sleep
    clock = clock or time.monotonic
    try:
        acct = throttle_key(FS, eng)
        name = str(eng.get("name"))
        limit = account_limit(acct)
        try:
            timeout = float(req_timeout)
        except (TypeError, ValueError):
            timeout = 0.0
        lease = max(timeout, 0.0) + SLOT_LEASE_MARGIN_S
    except Exception:                                     # noqa: BLE001
        return None
    deadline = clock() + SLOT_WAIT_S
    while True:
        try:
            allowed, _reason, retry_in, ticket = GW.concurrency_admit(name, limit, acct, limit, lease)
        except Exception:                                 # noqa: BLE001
            return None
        if allowed:
            return ticket
        left = deadline - clock()
        if left <= 0:
            raise BrokerError("broker_busy", busy_words(name, SLOT_WAIT_S))
        try:
            wait = float(retry_in)
        except (TypeError, ValueError):
            wait = SLOT_POLL_MAX_S
        if not wait > 0:
            wait = 0.05
        sleep(min(SLOT_POLL_MAX_S, wait, left))


def give_send_slot(GW, ticket):
    """Free a slot taken by take_send_slot; a failure to free never masks the send's own result."""
    if ticket is None:
        return
    try:
        GW.concurrency_release(ticket)
    except Exception:                                     # noqa: BLE001
        pass


def spend_cap_hit(code, resp):
    """-> True only for a provider's 429 response explicitly naming a spending cap; never raises."""
    try:
        return code == 429 and isinstance(resp, dict) and isinstance(resp.get("error"), dict) and \
            isinstance(resp["error"].get("message"), str) and "spending cap" in resp["error"]["message"].lower()
    except Exception:                                  # noqa: BLE001 -- malformed upstream data is not a cap hit
        return False


def throttle_outcome(outcome):
    """-> the bounded gateway throttle outcome for a broker result."""
    return outcome if outcome in ("ok", "rate_limited", "spend_capped") else "other"


def drop_paused(FS, GW, rows):
    """-> (rows not currently paused, [(name, seconds)]), preserving row order. A failed key or gateway lookup
    keeps the row and is never retried for the same throttle key."""
    kept, paused, seen = [], [], {}
    for row in rows:
        try:
            key = throttle_key(FS, row)
            if key in seen:
                ok, seconds = seen[key]
            else:
                try:
                    seconds = GW.throttle_paused(key)
                    ok = seconds > 0
                except Exception:                  # noqa: BLE001 -- fail open: do not drop on lookup failure
                    ok, seconds = False, None
                seen[key] = (ok, seconds)
        except Exception:                          # noqa: BLE001 -- fail open: do not drop on key failure
            kept.append(row)
            continue
        if ok:
            paused.append((row["name"], seconds))
        else:
            kept.append(row)
    return kept, paused


def paused_words(paused):
    """-> one fixed, newline-free sentence naming each paused engine and its rounded-up wait."""
    parts = ["%s is paused for about %d minutes" %
             (name, max(1, -(-int(seconds) // 60))) for name, seconds in paused]
    return "every calibrated engine for this class is paused: " + "; ".join(parts)


def answer_outcome(FS, eng, res):
    """-> (outcome, reason) a job record keeps for an answer: an HTTP error status or a reply with no text is not
    "done"."""
    code = res.get("code") if isinstance(res, dict) else None
    if type(code) is int and code != 200:
        return "failed", "http_%d" % code
    if code == 200 and media_kind(FS, eng) == "text" and empty_answer(res.get("response")):
        return "failed", "empty_reply"
    return "done", None


def _refused(reason):
    """(d): a bounded refusal: engine_refused and a short reason class, never the packet text or the farm's message.
    `content`: it is what is being sent that was refused, not the engine that cannot take it."""
    err = _fail("engine_refused", "refused by the farm's %s check" % reason)
    err.content = reason in CONTENT_REASONS
    err.answer_content = reason in CONTENT_REASONS
    return err


# ---- design-media B2 part 2: finish a video (section 4.6, steps 5 to 7) ------------------------------------------

MEDIA_VIDEO_MAX = 32 * 1024 * 1024     # the download limit of one clip (gt_farm_media_mp4.MAX_VIDEO_BYTES)
MEDIA_STATUS_MAX = 64 * 1024           # a status reply is read at most this far
MEDIA_CALL_S = 120.0                   # one status call or download, never past the submit's deadline
MEDIA_JOB_S = 30 * 60                  # a video job is polled 30 minutes in all, from its record's time
MEDIA_MARGIN_S = 10.0                  # the submit's deadline ends this long before the client's wait
_MEDIA_WHY = re.compile(r"\A(?:download redirect refused|second download redirect refused|"
                        r"(?:download|status check) gave status [0-9]{3}|status reply is not (?:valid JSON|an object)|"
                        r"bad file id|bad base url|base url must [a-z ]{1,40})\Z")


class _MediaWait(Exception):
    """A video job's call got no answer this time (out of time, a network fault): it is still running."""


def media_jobs_dir():
    """-> the folder of the video job records (gt_farm_media_job), one fixed place."""
    return os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "farm", "mediajobs")


def media_task_sha(task):
    """-> the task hash a video job record is kept under: sha256 of the packet's task text."""
    return hashlib.sha256(task.encode("utf-8")).hexdigest()


def media_finish(EG, eng, key, cls, task_sha, deadline, jobs_fd, out_fd=None, ref=None, clock=None, sleep=None):
    """Finish the video job recorded for (cls, task_sha) in `jobs_fd`: gt_farm_media_job.finish with a get(url) on
    gt_farm_egress.open_url inside `bounded` under a name of its own (no chat rate, no circuit), the key in a header
    and never in an address. stop_check (off and the lockdown) before every call; a refusal there keeps the record.
    Every call ends by `deadline` (the submit's, on `clock`) and the job by MEDIA_JOB_S after its record's time.
    -> {ok, media_job: {id, status: running}} when out of time (the record is kept: the same submit resumes); the
    saved clip's answer when done (saved first, then the record is dropped; the reserve stands). Failed at the
    provider: the record is dropped and media_failed names why in fixed words, never the reply's content."""
    import gt_farm_media_job as MJ
    import gt_farm_media_mp4 as MP4
    import gt_farm_media_file as MF
    clock = clock or time.monotonic
    sleep = sleep or time.sleep
    name = eng["name"]
    base = eng.get("base_url")
    if not isinstance(key, str) or not key:
        raise _fail("engine_config", "the engine's key could not be read")
    try:
        rec = MJ.find(jobs_fd, cls, task_sha, wall())
    except (ValueError, OSError):
        raise _fail("engine_config", "the video job's record cannot be read")
    if rec is None:
        raise _fail("bad_request", "no video job is recorded for this packet")
    if rec.get("engine") != name or rec.get("base_url") != base:
        raise _fail("engine_config", "the video job's record names another engine")
    job = {"id": "%s-%s" % (cls, task_sha[:16]), "status": "running"}

    def drop():
        try:
            MJ.drop(jobs_fd, cls, task_sha)
        except (OSError, ValueError):
            pass

    started = rec.get("time")
    if not _valid_amount(started):
        drop()
        raise _fail("media_failed", "the video job's record has no start time; its reserve stands")
    end_all = float(started) + MEDIA_JOB_S
    fid = rec.get("file_id")
    if not isinstance(fid, str) or not fid:
        if wall() >= end_all:
            drop()
            raise _fail("media_failed", "the provider gave no video job within 30 minutes; its reserve stands")
        return {"ok": True, "media_job": job}
    try:
        meta_url = MJ.file_url(base, fid)
        dl_url = MJ.download_url(base, fid)
    except ValueError:
        drop()
        raise _fail("media_failed", "the video job's record holds no usable address; its reserve stands")
    limit = min(float(deadline), clock() + max(0.0, end_all - wall()))
    headers = {"x-goog-api-key": key, "User-Agent": "gt-farm-broker/%s" % GT_VERSION}

    def check():
        stop_check()                                    # off or locked down: no further call (the record is kept)

    def get(url):
        if not isinstance(url, str):
            raise _fail("engine_refused", "not sent: not an address of this video job")
        if url == meta_url:
            cap = MEDIA_STATUS_MAX
        elif url == dl_url or MJ.same_file_redirect(url, base, fid):
            cap = MEDIA_VIDEO_MAX                       # the 32 MB download limit
        else:
            raise _fail("engine_refused", "not sent: not an address of this video job")
        if key in url:
            raise _fail("engine_refused", "not sent: the key may not stand in an address")
        now = clock()
        end = min(limit, now + MEDIA_CALL_S)            # never past this submit's deadline
        if end <= now:
            raise _MediaWait()

        def call():
            try:
                with EG.open_url(eng, url, max(0.01, end - clock()), headers=dict(headers)) as r:
                    return r.status, r.headers, read_capped(r, end, cap)
            except urllib.error.HTTPError as e:
                try:
                    return e.code, e.headers, b""
                finally:
                    e.close()
        try:
            return bounded(call, end, "media:" + name)
        except _Late:
            raise _MediaWait()
        except _Oversize:
            raise _fail("response_too_large", "the clip is over the 32 MB limit" if cap == MEDIA_VIDEO_MAX
                        else "the video job's status reply is over the size cap")
        except EG.WireRefused:
            raise _fail("engine_refused", "the farm's egress gate refused this send or its reply")
        except BrokerError as e:
            if e.code in ("engine_down", "broker_busy"):
                raise _MediaWait()
            raise
        except (urllib.error.URLError, OSError, TimeoutError, http.client.HTTPException, ValueError):
            raise _MediaWait()                          # no answer this time: still running, the record is kept

    own = out_fd is None
    fd = open_out_dir() if own else out_fd             # the output folder is checked before anything is asked
    try:
        try:
            state, value = MJ.finish(get, base, fid, limit, clock, sleep, check)
        except _MediaWait:
            state, value = "running", None
        except BrokerError as e:
            if e.code == "response_too_large":
                drop()
            raise
        if state == "running":
            if wall() >= end_all:
                drop()
                raise _fail("media_failed", "the provider did not finish the video within 30 minutes; its reserve "
                                            "stands")
            return {"ok": True, "media_job": job}
        if state != "done":
            drop()
            why = value if isinstance(value, str) and _MEDIA_WHY.match(value) else \
                "the provider reported that the job failed"
            raise _fail("media_failed", "the video was not made (%s); its reserve stands" % why)
        data = bytes(value or b"")
        if len(data) > MEDIA_VIDEO_MAX:
            drop()
            raise _fail("response_too_large", "the clip is over the 32 MB limit")
        try:
            width, height, seconds = MP4.check_mp4(data)
        except MF.FileError as e:
            drop()
            raise _fail(e.code, e.message)
        if not isinstance(ref, str) or not PACKET_REF.fullmatch(ref):
            ref = "media"
        try:
            fname = MF.save(fd, ref, data, "mp4")
        except MF.FileError as e:
            raise _fail(e.code, e.message)              # not saved: the record is kept, the same submit resumes
        drop()                                          # saved first, then the record goes
        return {"ok": True, "code": 200, "response": {}, "untrusted": True, "text": "", "media": [{
            "path": "~/.gt-scratch/farm/out/" + fname, "type": "video/mp4", "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(), "seconds": float(seconds), "width": width,
            "height": height, "metadata": "not stripped"}]}
    finally:
        if own:
            try:
                os.close(fd)
            except OSError:
                pass


def video_refusal(FS, eng, kind=None):
    """design-media B1 part 3: a signed video row (or a request of kind video) is refused, no_engine, until the video
    steps are built. Asks nothing of the farm but its adapter table, so nothing is held, reserved, read or opened."""
    if kind == VIDEO_KIND or media_kind(FS, eng) == VIDEO_KIND:
        raise _fail("no_engine", "video is not built yet")


def hosted_checks(FS, eng, body, cls="", reply_tokens=None, hf_cached=False, kind=None, one_shot=False):
    """send_one's refusals, in its order and through its own functions (a chat has no class, so the class-bound
    orchestrate and bug checks answer None; a farm_job passes its class), then the transport/adapter check.
    `reply_tokens` (the class route's reply cap) is kept free by the context check when it is above its own reserve.
    `hf_cached` (a hosted agent run's turns): the Hugging Face check reads what is on file only and writes nothing
    (gt_farm_send.hf_refusal cache_only). The one row with no scan to ask for is the plan proxy's (plan_row).
    The signed row's adapter must produce the request's kind (the class's kind;
    a calibration probe passes its own)."""
    video_refusal(FS, eng, kind)                     # first: no video step is built, so nothing else is asked
    # one_shot: the caller sends this one packet and no tools, so no tool-loop grade is asked (orchestrate_refusal);
    # a tool run's caller does not say it
    a = argparse.Namespace(vault=None, cls=cls, important=False, one_shot=one_shot)
    packet = packet_text(body)
    lockdown_secret(FS, packet)
    # words that must never leave (the owner's list), first: every hosted route passes here, the held-for-approval
    # one included, so no window or approval reaches past it
    if FS.never_send_refusal(packet):
        raise _refused("never-send")
    want = kind if kind is not None else _cl().class_kind(cls)
    if FS.ADP.produces(eng.get("api")) != want:
        raise _refused("kind")
    for reason, check in (("context", lambda: FS.context_guard(eng, packet, a, reply_tokens) if want == "text" else None),
                          ("orchestrate", lambda: FS.orchestrate_refusal(eng, a)),
                          ("hf_scan", lambda: None if plan_row(FS, eng) else
                           FS.hf_refusal(eng, a, cache_only=True) if hf_cached else FS.hf_refusal(eng, a)),
                          ("bugcheck", lambda: FS.bugcheck_refusal(eng, a))):
        if check():
            raise _refused(reason)
    try:
        adapter = FS.ADP.get(eng.get("api"))
    except ValueError:
        raise _refused("adapter")
    # the adapter is the SIGNED row's api (openai-chat, or chatgpt-plan for the plan sign-in), never a table's
    if eng.get("transport") != SERVED_TRANSPORT or adapter.name not in HOSTED_APIS or not adapter.direct \
            or adapter.name != (eng.get("manifest_row") or {}).get("api"):
        raise _refused("adapter")
    # the plan adapter binds no schema (gt_farm_adapters: json_schema False): a body that needs one is not sent
    # there with its schema quietly dropped
    if adapter.name == PLAN_API and "response_format" in body:
        raise _refused("adapter")


def hosted_release(FS, eng, text, sources, vault, accepts=None, scaffold=None, window=None, qclass=QUESTION_CLASS,
                   claim=None, stamps=True, standing=False):
    """The level release, exactly as the farm: gt_farm_send.release over the whole outgoing text (with `sources` for
    classing; `scaffold` the line the broker wrote itself), on ONE route: `accepts` (the highest level the unattended
    route takes) or `window` (U10: the id of the owner's window from the unlock authority, which allows L2 and reads
    no window file). The caller spends the window (window_take). `claim` (a level the caller already worked out by
    script; it can only raise) and `stamps` (False: read no stamp file) are the packet route's (design 46 part 2).
    -> {packet, level, window} for the `hosted send` log line send() writes when the request leaves."""
    LV, name = FS.LV, eng["name"]
    if (accepts is None) == (window is None):
        raise _fail("internal_error", "a hosted release is unattended (accepts) or inside a window, never neither")
    # P2 #5: the dispatch's class (vault-answer, or a farm_job's class: its scaffold lines count, no other class's),
    # and the proof is
    # byte for byte: each outbound line must BE a source line or a scaffold line, so no list number, whitespace run
    # or folded letter rides on a proven line
    ok, msg, sent, _restore = FS.release(text, eng, vault, accepts=accepts, claim=claim, sources=sources,
                                         scaffold=scaffold, qclass=qclass, exact=True, window_id=window, stamps=stamps,
                                         standing=standing)
    if not ok:
        raise _refused("level" if str(msg).startswith("level:") else "gate")
    lvl, _wid = LV.released(sent, name)
    if lvl is None:
        raise _refused("level")
    return {"packet": LV.sha(sent)[:16], "level": lvl, "window": window}


# ---- the daily spend cap (owner ruling 2026-11-21, item 4) --------------------------------------------------------

def today():
    """The local calendar day the spend is kept under (a test patches it)."""
    return time.strftime("%Y-%m-%d")


def daily_cap(FS):
    """-> the cap in dollars (0 = none), read through the farm's own setting accessor. A value that is not a finite
    number of zero or more refuses (fail closed): a typo never switches the cap off."""
    raw = FS.setting(CAP_SETTING, "0")
    try:
        cap = float(str(raw).strip().lstrip("$"))
    except ValueError:
        cap = -1.0
    if not (0 <= cap < float("inf")):
        raise _fail("spend_cap_reached", "%s is not a number of dollars" % CAP_SETTING)
    return cap


def media_kind(FS, eng):
    """-> the kind the farm's adapter table says this row produces ("text" when it says nothing at all)."""
    ADP = getattr(FS, "ADP", None)
    if ADP is None:
        return "text"
    try:
        kind = ADP.produces(eng.get("api"))
    except Exception:                                    # noqa: BLE001
        return "text"
    return kind if isinstance(kind, str) and kind else "text"


LOTR_ROUTE = None


def lotr_connection(FS, name):
    """-> the connection farm_lotr_route (or --lotr-route) maps row `name` to, or None."""
    setting = (FS.setting("farm_lotr_route", "") if LOTR_ROUTE is None else LOTR_ROUTE).strip()
    if not setting or setting.lower() == "none":
        return None
    routes = {}
    for item in setting.split(","):
        match = re.fullmatch(r"([A-Za-z0-9._@:-]{1,80})=([a-z0-9][a-z0-9._-]*@[a-z0-9][a-z0-9._-]*)",
                             item.strip())
        if not match or match.group(1) in routes:
            raise _fail("engine_config", "invalid LOTR route setting")
        routes[match.group(1)] = match.group(2)
    return routes.get(name)


PLAN_BASE_URL = "https://api.openai.com/v1"


def lotr_via(FS, eng, frozen):
    # the LOTR route refuses every media row (image, sound, video), whatever else the row is, before any client
    if media_kind(FS, eng) != "text" and lotr_connection(FS, eng.get("name")) is not None:
        raise _fail("engine_refused", "this engine cannot use the LOTR route")
    if not hosted(eng):
        return None
    connection = lotr_connection(FS, eng["name"])
    if plan_signed(eng):
        # a ChatGPT plan row is sent only through LOTR, and only with the owner's opt-in on (design-plan-routes 2.1, 2.4)
        if connection is None:
            raise _fail("engine_refused", "the ChatGPT plan is reached only through LOTR; this engine has no route")
        if eng.get("base_url") != PLAN_BASE_URL:
            raise _fail("engine_refused", "this engine cannot use the LOTR route")
        if not chatgpt_route_on():
            raise _fail("engine_refused", "the ChatGPT plan route is off")
        if FS.ADP.get(PLAN_API).path(eng) != "/responses":
            raise _fail("engine_refused", "this engine cannot use the LOTR route")
        import gt_farm_lotr_wire as W
        try:
            W._validated_body(bytes(frozen), eng["base_url"], connection, PLAN_API)
        except W.Refused:
            raise _fail("engine_refused", "LOTR refused the configured route")
        try:
            client = FS.lotr_client(eng)
        except FS.LotrUnavailable:
            raise _fail("engine_config", "LOTR is unavailable")
        if not getattr(client, "sock_path", None):
            raise _fail("engine_refused", "LOTR requires a local gateway daemon")
        return W, client, connection
    if connection is None:
        return None
    if (eng.get("api") not in (None, "", SERVED_API) or media_kind(FS, eng) != "text" or
            FS.ADP.get(eng.get("api")).path(eng) != "/chat/completions"):
        raise _fail("engine_refused", "this engine cannot use the LOTR route")
    import gt_farm_lotr_wire as W
    try:
        W._validated_body(bytes(frozen), eng["base_url"], connection)
    except W.Refused:
        raise _fail("engine_refused", "LOTR refused the configured route")
    try:
        client = FS.lotr_client(eng)
    except FS.LotrUnavailable:
        raise _fail("engine_config", "LOTR is unavailable")
    if not getattr(client, "sock_path", None):
        raise _fail("engine_refused", "LOTR requires a local gateway daemon")
    return W, client, connection


def media_cap(FS):
    """-> the media cap in dollars: a finite number above zero (media fails closed: no cap, no media)."""
    try:
        cap = float(str(FS.setting(MEDIA_CAP_SETTING, "0")).strip().lstrip("$"))
    except ValueError:
        cap = -1.0
    if not (0 < cap < float("inf")):
        raise _fail("spend_cap_reached", "%s is not a number of dollars above zero" % MEDIA_CAP_SETTING)
    return cap


def media_price(FS, eng):
    """-> the unit price in dollars for a media row, or None when the kind has no unit or no finite price above zero."""
    unit = MEDIA_UNIT.get(media_kind(FS, eng))
    if unit is None:
        return None
    row = FS.media_price_row(eng.get("provider"), eng.get("model"), unit)
    try:
        usd = row["usd_per_unit"]
    except (TypeError, KeyError, IndexError):
        usd = None
    return usd if isinstance(usd, (int, float)) and not isinstance(usd, bool) and 0 < usd < float("inf") else None


def media_ready(FS, eng):
    """-> the unit price for a media row. Fails closed: no cap above zero or no unit price refuses."""
    media_cap(FS)
    price = media_price(FS, eng)
    if price is None:
        raise _fail("spend_cap_reached", "a daily cap is set but this engine has no unit price, so its spend cannot "
                                         "be measured")
    return price


_ASK_CAP = re.compile(r"[0-9]{1,12}(?:\.[0-9]{1,8})?")     # gt_settings' own rule for console_quick_ask_cap_usd


def quick_ask_cap(FS, eng, frozen):
    """Quick Ask's per-call cap (console_quick_ask_cap_usd, default 0.05 dollars), read through the farm's setting
    accessor on every ask. -> the cap. Refused (spend_cap_reached, no amounts) when the setting is not a plain decimal
    above zero (0 turns hosted Quick Ask off; a typo never grants spend), when the row has no price, or when the
    estimate (the frozen request's bytes/4 prompt tokens plus ASK_MAX_TOKENS, priced like the daily reserve) passes
    the cap. Checked before any window, approval, key or contact."""
    raw = str(FS.setting(ASK_CAP_SETTING, "0.05"))
    cap = float(raw) if len(raw) <= 32 and _ASK_CAP.fullmatch(raw) else 0.0
    if not cap > 0:
        raise _fail("spend_cap_reached", "hosted Quick Ask is off: %s is 0 or not a plain amount" % ASK_CAP_SETTING)
    est = price(FS, eng, len(frozen) // 4, ASK_MAX_TOKENS)
    if est is None or est > cap:
        raise _fail("spend_cap_reached", "this ask has no price or would pass its per-call cap")
    return cap


def _tokens(v):
    """F2: a reported token count as a believable int (0 for anything that is not a finite count), clamped."""
    if type(v) is int and v >= 0:
        return min(v, TOKEN_CEIL)
    return 0


def price(FS, eng, prompt_tokens, completion_tokens):
    """F5: -> dollars from the farm's price table (gt_farm_send.usd_spent), or None when there is no price (or the
    number is not a finite amount of zero or more).
    The plan proxy row (plan_row) and a signed ChatGPT-plan row (plan_signed) are 0 dollars: the call is paid by the
    owner's plan (owner 2026-12-11)."""
    if plan_row(FS, eng) or plan_signed(eng):
        return 0.0
    usd = FS.usd_spent(eng, eng.get("model"), min(int(prompt_tokens), TOKEN_CEIL), min(int(completion_tokens),
                                                                                    TOKEN_CEIL))
    return usd if isinstance(usd, (int, float)) and not isinstance(usd, bool) and 0 <= usd < float("inf") else None


def charge(FS, eng, request_bytes, reply_bytes, resp):
    """F2: -> the dollars one answered call is charged: per side max(reported tokens, chars/4 of the bytes), each
    clamped to TOKEN_CEIL, priced from the price table; None when it cannot be priced."""
    usage = resp.get("usage") if isinstance(resp, dict) and isinstance(resp.get("usage"), dict) else {}
    pt = max(_tokens(usage.get("prompt_tokens")), request_bytes // 4)
    ct = max(_tokens(usage.get("completion_tokens")), reply_bytes // 4)
    return price(FS, eng, pt, ct)


def account_line(FS, eng, code, resp, request_bytes, reply_bytes, usd=None):
    """One line in gt core's per-account usage ledger (gt_accounts.py) for a call this broker made: the account of the
    row (gt_accounts.account_for: the map, else by provider), the reply's own usage (else chars/4 of the bytes, marked
    estimated), the HTTP status (0: no answer), limit_hit on a 429, the dollars `charge` gives for an answered call.
    Counts only; never raises, never a reason a call fails."""
    try:
        A = FS._accounts()
        if A is None:
            return
        if media_kind(FS, eng) != "text":     # media: one unit per answer, never tokens or bytes
            A.record(A.account_for(eng), eng.get("name"), eng.get("model"), 0, 0, code, code == 429, "farm",
                     usd=(media_price(FS, eng) if usd is None else usd) if code == 200 else None,
                     estimated=False, env={})
            return
        usage = resp.get("usage") if isinstance(resp, dict) and isinstance(resp.get("usage"), dict) else {}
        pt, ct = _tokens(usage.get("prompt_tokens")), _tokens(usage.get("completion_tokens"))
        est = code == 200 and not (type(usage.get("prompt_tokens")) is int and type(usage.get("completion_tokens")) is int)
        if est:
            pt, ct = pt or request_bytes // 4, ct or reply_bytes // 4
        A.record(A.account_for(eng), eng.get("name"), eng.get("model"), pt if code == 200 else 0, ct if code == 200 else 0,
                 code, code == 429, "farm", usd=charge(FS, eng, request_bytes, reply_bytes, resp) if code == 200 else None,
                 estimated=est, env={})          # no workflow labels: this long-lived server's environment is not the caller's
    except Exception:                                    # noqa: BLE001
        pass


def _valid_amount(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v < float("inf")


def _spend_doc(dirfd):
    """-> (today's {engine: dollars}, damaged). A missing file or another day is empty; a file that does not parse,
    is not the expected shape or holds a value that is not a finite amount of zero or more is DAMAGED (F2). An
    unsafe file (a link, not ours, readable by others) refuses (H6)."""
    try:
        raw = read_private(dirfd, SPEND, 1024 * 1024)
    except BrokerError as e:
        if e.code == "broker_unavailable":      # no file yet
            return {}, False
        raise
    try:
        doc = parse_line(raw)
    except BrokerError:
        return {}, True
    if not (isinstance(doc, dict) and isinstance(doc.get("spent"), dict) and isinstance(doc.get("day"), str)):
        return {}, True
    if not all(isinstance(k, str) and _valid_amount(v) for k, v in doc["spent"].items()):
        return {}, True
    return ({k: float(v) for k, v in doc["spent"].items()} if doc["day"] == today() else {}), False


def _write_spend(dirfd, spent):
    """F2: strict JSON (allow_nan=False); a value that is not a finite amount of zero or more is never written."""
    if not all(_valid_amount(v) for v in spent.values()):
        raise _fail("internal_error", "a spend amount was not a finite number")
    write_private(dirfd, SPEND, json.dumps({"day": today(), "spent": spent}, allow_nan=False).encode("utf-8"))


def spend_op(fn, on_repair=None, strict=True):
    """Run fn(spent dict) under spend.lock in SPEND_DIR (F4: one folder whatever --dir says); a changed dict is
    written back atomically. A damaged file is rewritten from zero and on_repair() is called (an audit line); then
    the request is refused when `strict` (fail closed for that engine), else fn is skipped. -> fn's result.
    Windows (no folder checks there) refuses: the cap fails closed."""
    if os.name == "nt":
        raise _fail("spend_cap_reached", "the spend cap cannot be kept on this platform")
    dirfd = open_dir(SPEND_DIR, create=True)
    try:
        lockfd = take_lock(dirfd, 5.0, SPEND_LOCK)
        if lockfd is None:
            raise _fail("broker_busy", "the spend file is locked")
        try:
            spent, damaged = _spend_doc(dirfd)
            if damaged:
                _write_spend(dirfd, {})
                if on_repair:
                    on_repair()
                if strict:
                    raise _fail("spend_cap_reached", "the spend record was damaged and has been reset; try again")
                return None
            before = dict(spent)
            out = fn(spent)
            if spent != before:
                _write_spend(dirfd, spent)
            return out
        finally:
            os.close(lockfd)
    finally:
        os.close(dirfd)


def stop_check():
    try:
        os.lstat(os.path.join(SPEND_DIR, OFF_FILE))
    except FileNotFoundError:
        pass
    except OSError:
        raise _nothing_sent(_fail("farm_off", "farm sending is stopped; nothing was sent"))
    else:
        raise _nothing_sent(_fail("farm_off", "farm sending is stopped; nothing was sent"))
    if os.path.lexists(os.path.join(SPEND_DIR, LOCKDOWN_FILE)):
        try:
            lockdown_clear()
        except Exception:
            pass
    try:
        os.lstat(os.path.join(SPEND_DIR, LOCKDOWN_FILE))
    except FileNotFoundError:
        return None
    except OSError:
        raise _nothing_sent(_fail("farm_lockdown", "farm sending is locked down; nothing was sent"))
    raise _nothing_sent(_fail("farm_lockdown", "farm sending is locked down; nothing was sent"))


def _verified_period(dirfd):
    """-> the verified live period record (wall() < ends_at), else None. Shared by period_check and lockdown_clear."""
    try:
        raw = read_private(dirfd, PERIOD_FILE, 64 * 1024)
        record = json.loads(raw.decode("utf-8"))
        if _cl()._gi().verify_farm_period(record)[0] is not True:
            return None
        import gt_farm_hostgate as HG
        if HG.code_signature_refused(record.get("proof")):
            return None
        ends_at = record["ends_at"]
        if isinstance(ends_at, bool) or not (wall() < ends_at):
            return None
        return record
    except Exception:
        return None


def period_check():
    try:
        st = os.lstat(os.path.join(SPEND_DIR, PERIOD_FILE))
        if not stat.S_ISREG(st.st_mode):
            raise _nothing_sent(_fail("no_period", "no farm period is open; nothing was sent"))
        dirfd = open_dir(SPEND_DIR, create=False)
        try:
            if _verified_period(dirfd) is None:
                raise _nothing_sent(_fail("no_period", "no farm period is open; nothing was sent"))
        finally:
            os.close(dirfd)
    except BrokerError as e:
        if e.code == "no_period":
            raise
        raise _nothing_sent(_fail("no_period", "no farm period is open; nothing was sent"))
    except Exception:
        raise _nothing_sent(_fail("no_period", "no farm period is open; nothing was sent"))
    return None


def write_lockdown(reason):
    dirfd = open_dir(SPEND_DIR, create=True)
    try:
        lockfd = take_lock(dirfd, 5.0, SPEND_LOCK)
        if lockfd is None:
            raise _fail("broker_busy", "the spend file is locked")
        try:
            if _lstat(dirfd, LOCKDOWN_FILE) is None:
                doc = {"id": secrets.token_hex(16), "reason": reason, "at": wall()}
                write_private(dirfd, LOCKDOWN_FILE, json.dumps(doc, allow_nan=False).encode("utf-8"))
            try:
                data = read_private(dirfd, LOCKDOWN_FILE, 64 * 1024)
                if data is None:
                    return None
                rec = json.loads(data.decode("utf-8"))
                if isinstance(rec, dict) and "id" in rec and "reason" in rec and "at" in rec:
                    return rec
            except Exception:
                return None
            return None
        finally:
            os.close(lockfd)
    finally:
        os.close(dirfd)


# ---- the lockdown on send volume, secret scans and unknown engines (J6) ------------------------------------------

def _lock_number(name, default):
    v = str(_farm()[0].setting(name, str(default))).strip()
    return int(v) if re.fullmatch(r"[0-9]+", v) else default


def lockdown_trip(reason):
    """Write the lockdown record and alert the owner ONCE per new record. Never raises."""
    try:
        was = os.path.lexists(os.path.join(SPEND_DIR, LOCKDOWN_FILE))
        write_lockdown(reason)
        if not was:
            _cl()._core("gt_notify").notify("farm_service", "critical", "The farm is locked down (%s); nothing hosted is sent. "
                                             "To clear it, open a new period: gt_farm_open.py" % reason, "farm-service")
    except Exception:
        pass


UNKNOWN_ALERT_FILE = "unknown_engine_alert.json"


def _unknown_engine_alert(dirfd, payload):
    """Raise the one alert for an unknown-engine burst: through the broker's own alert function when one exists,
    and as a file in SPEND_DIR. Never raises."""
    detail = ("%d unknown engine names in %d seconds (threshold %d)"
              % (payload["count"], payload["window_seconds"], payload["threshold"]))
    for name in ("farm_alert", "raise_alert", "send_alert", "alert", "notify"):
        fn = globals().get(name)
        if callable(fn):
            try:
                try:
                    fn("unknown_engine", detail)
                except TypeError:
                    fn(detail)
            except Exception:  # noqa: BLE001
                pass
            break
    try:
        write_private(dirfd, UNKNOWN_ALERT_FILE, json.dumps(payload, allow_nan=False).encode("utf-8"))
    except Exception:  # noqa: BLE001
        pass


def lockdown_note(kind):
    """Count one event of `kind` ("send", "secret_scan", "unknown_engine") and -> True when it trips the lockdown
    (lockdown_trip has then been called); False when it does not. Every threshold 0 for the kind touches no file.
    A damaged counts file is reset and the request is refused with broker_busy; a failed write refuses too.
    "unknown_engine" never trips the lockdown (owner, 2026-12-22): reaching farm_lock_unknown_engines in 10 minutes
    raises one alert per burst; a burst ends once 10 minutes pass with no unknown engine. The unknown name itself
    is still refused by the caller."""
    minute_n = _lock_number("farm_lock_sends_minute", 240)
    day_n = _lock_number("farm_lock_sends_day", 4000)
    hits_n = _lock_number("farm_lock_secret_hits", 5)
    unk_n = _lock_number("farm_lock_unknown_engines", 10)
    if kind == "send":
        if minute_n <= 0 and day_n <= 0:
            return False
    elif kind == "secret_scan":
        if hits_n <= 0:
            return False
    elif kind == "unknown_engine":
        if unk_n <= 0:
            return False
    else:
        return False
    dirfd = open_dir(SPEND_DIR, create=True)
    try:
        lockfd = take_lock(dirfd, 5.0, SPEND_LOCK)
        if lockfd is None:
            raise _fail("broker_busy", "the spend file is locked")
        try:
            counts = {}
            if _lstat(dirfd, COUNTS_FILE) is not None:
                try:
                    counts = json.loads(read_private(dirfd, COUNTS_FILE, 1024 * 1024).decode("utf-8"))
                    if not isinstance(counts, dict):
                        counts = None
                except Exception:
                    counts = None
                if counts is None:
                    write_private(dirfd, COUNTS_FILE, b"{}")
                    raise _fail("broker_busy", "the lockdown counts were damaged and have been reset; try again")
            now = wall()
            tripped = False
            alert = None
            if kind == "send":
                day = today()
                lst = counts.get("sends_minute")
                if not isinstance(lst, list):
                    lst = []
                lst = [t for t in lst if isinstance(t, (int, float)) and not isinstance(t, bool) and now - t < 60]
                lst.append(now)
                counts["sends_minute"] = lst
                if minute_n > 0 and len(lst) >= minute_n:
                    tripped = True
                if counts.get("sends_day_day") != day or not isinstance(counts.get("sends_day"), (int, float)) \
                        or isinstance(counts.get("sends_day"), bool):
                    counts["sends_day"] = 0
                    counts["sends_day_day"] = day
                counts["sends_day"] += 1
                if day_n > 0 and counts["sends_day"] >= day_n:
                    tripped = True
            elif kind == "secret_scan":
                lst = counts.get("secret_scan")
                if not isinstance(lst, list):
                    lst = []
                lst = [t for t in lst if isinstance(t, (int, float)) and not isinstance(t, bool) and now - t < 3600]
                lst.append(now)
                counts["secret_scan"] = lst
                if hits_n > 0 and len(lst) >= hits_n:
                    tripped = True
            else:
                lst = counts.get("unknown_engine")
                if not isinstance(lst, list):
                    lst = []
                lst = [t for t in lst if isinstance(t, (int, float)) and not isinstance(t, bool) and now - t < 600]
                if not lst:
                    counts["unknown_engine_alerted"] = False
                lst.append(now)
                counts["unknown_engine"] = lst
                if unk_n > 0 and len(lst) >= unk_n and counts.get("unknown_engine_alerted") is not True:
                    counts["unknown_engine_alerted"] = True
                    alert = {"kind": "unknown_engine", "count": len(lst), "window_seconds": 600,
                             "threshold": unk_n, "at": now}
            try:
                write_private(dirfd, COUNTS_FILE, json.dumps(counts, allow_nan=False).encode("utf-8"))
            except OSError:
                raise _fail("broker_busy", "the lockdown counts could not be written")
            if alert is not None:
                _unknown_engine_alert(dirfd, alert)
        finally:
            os.close(lockfd)
    finally:
        os.close(dirfd)
    if tripped and kind != "unknown_engine":
        lockdown_trip("volume" if kind == "send" else kind)
        return True
    return False


def lockdown_secret(FS, text):
    """Count a secret finding for the lockdown (J6); never raises and changes no answer."""
    try:
        counts = FS.LV.rule_counts(text, FS.secret_scanner(FS.LV.configured_vault()))
        vague = getattr(FS.LV, "VAGUE_RULES", frozenset())
        if any(rule not in vague for rule in counts):
            lockdown_note("secret_scan")
    except Exception:  # noqa: BLE001
        pass


def lockdown_unknown():
    """Count an unknown engine for the lockdown (J6); never raises."""
    try:
        lockdown_note("unknown_engine")
    except Exception:  # noqa: BLE001
        pass


def lockdown_clear():
    """Remove lockdown.json only when a new signed period names its id; -> True when it was removed. off.json
    present means nothing is cleared. Any failure leaves the file."""
    dirfd = open_dir(SPEND_DIR, create=True)
    try:
        lockfd = take_lock(dirfd, 5.0, SPEND_LOCK)
        if lockfd is None:
            return False
        try:
            if _lstat(dirfd, OFF_FILE) is not None:
                return False
            if _lstat(dirfd, LOCKDOWN_FILE) is None:
                return False
            try:
                lockdown = json.loads(read_private(dirfd, LOCKDOWN_FILE, 64 * 1024).decode("utf-8"))
                if not isinstance(lockdown, dict) or not isinstance(lockdown.get("id"), str) \
                        or not re.fullmatch(r"[0-9a-f]{8,64}", lockdown["id"]):
                    return False
            except Exception:
                return False
            record = _verified_period(dirfd)
            if record is None or record.get("lock") != lockdown["id"]:
                return False
            os.unlink(LOCKDOWN_FILE, dir_fd=dirfd)
            return True
        finally:
            os.close(lockfd)
    finally:
        os.close(dirfd)


# ---- the unattended day count and rate (U5; design rev 4 "Limits") -----------------------------------------------

def wall():
    """The epoch seconds the grant's expiry and the unattended rate are judged by (a test patches it)."""
    return time.time()


def _count_doc(dirfd):
    """-> ((today's count, last epoch), damaged). No file yet: (0, 0.0). A file that does not parse, is not exactly
    {day, count, last} with a whole count of zero or more and a finite last of zero or more is DAMAGED. A count kept
    under another day is today's 0 (its `last` still holds the rate). An unsafe file (a link, not ours, readable by
    others) refuses (H6)."""
    try:
        raw = read_private(dirfd, COUNT, 4096)
    except BrokerError as e:
        if e.code == "broker_unavailable":      # no file yet
            return (0, 0.0), False
        raise
    try:
        doc = parse_line(raw)
    except BrokerError:
        return None, True
    if not (isinstance(doc, dict) and set(doc) == {"day", "count", "last"} and isinstance(doc["day"], str)
            and type(doc["count"]) is int and doc["count"] >= 0 and _valid_amount(doc["last"])):
        return None, True
    return ((doc["count"] if doc["day"] == today() else 0), float(doc["last"])), False


def unattended_take(U, now):
    """Count one unattended hosted request, under unattended.lock in SPEND_DIR (one fixed folder whatever --dir says):
    refused (daily_cap_reached) once today's count reaches the grant's U, and (rate_limited) within UNATTENDED_GAP_S of
    the last one or when the clock is behind it. A damaged counter is rewritten as DAMAGED_COUNT for today, so it
    refuses for the rest of the day (never reset to zero). Native Windows: unattended hosted answers are off (R9)."""
    if os.name == "nt":
        raise _fail("daily_cap_reached", "unattended hosted answers are off on native Windows")
    dirfd = open_dir(SPEND_DIR, create=True)
    try:
        lockfd = take_lock(dirfd, 5.0, COUNT_LOCK)
        if lockfd is None:
            raise _fail("broker_busy", "the unattended counter is locked")
        try:
            got, damaged = _count_doc(dirfd)
            if damaged:
                _write_count(dirfd, DAMAGED_COUNT, now)
                raise _fail("daily_cap_reached", "the unattended counter was damaged; unattended hosted answers are "
                                                 "off for the rest of the day")
            count, last = got
            if count >= U:
                raise _fail("daily_cap_reached", "today's unattended hosted answers (U = %d) are used up" % U)
            if now < last or now - last < UNATTENDED_GAP_S:
                raise _fail("rate_limited", "one unattended hosted answer per %d seconds" % UNATTENDED_GAP_S)
            _write_count(dirfd, count + 1, now)
        finally:
            os.close(lockfd)
    finally:
        os.close(dirfd)


def _write_count(dirfd, count, now):
    write_private(dirfd, COUNT, json.dumps({"day": today(), "count": int(count), "last": float(now)},
                                           allow_nan=False).encode("utf-8"))


# ---- held requests and the owner's approval (U7b; design rev 4 K3, K4) --------------------------------------------
# A pending record is only what the approval terminal SHOWS: the engine, the frozen bytes and their sha256, the pages.
# The broker never sends bytes read back from it (a re-ask rebuilds them), so a changed record can only make the owner
# approve bytes that will never be built: the authority's take compares the full sha256 of the rebuilt bytes.

def pending_id(engine, frozen):
    """-> the 32-hex id of a held request: the same engine and the same frozen bytes are the same request."""
    return hashlib.sha256(b"gt-farm-pending\0" + engine.encode("utf-8") + b"\0" + bytes(frozen)).hexdigest()[:32]


def override_id(cls, engine, calibrated, frozen):
    """-> the 40-hex id of a request that names its engine; the separators stop one field being split two ways;
    every other held id stays 32 hex."""
    return hashlib.sha256(b"gt-farm-override\0" + cls.encode("utf-8") + b"\0" + engine.encode("utf-8") + b"\0" +
                          (b"1" if calibrated else b"0") + b"\0" + bytes(frozen)).hexdigest()[:40]


def host_of(base_url):
    """-> the host (and a port that is not the scheme's default) of a signed row's base_url, lower case: what the
    approval prompt names and the authority binds."""
    import urllib.parse
    u = urllib.parse.urlsplit(base_url)
    return (u.hostname or "") + (":%d" % u.port if u.port else "")


def _held(dirfd):
    """-> [(mtime, file name)] of the pending records in the folder."""
    out = []
    for name in os.listdir(dirfd):
        st = _lstat(dirfd, name) if name.endswith(".json") and _PENDING_ID.match(name[:-5]) else None
        if st is not None:
            out.append((st.st_mtime, name))
    return sorted(out)


def _remove(dirfd, name):
    try:
        os.unlink(name, dir_fd=dirfd)
    except FileNotFoundError:
        pass


def _held_record(dirfd, name):
    """-> the parsed record of one pending file, or None when it cannot be read safely or is not an object."""
    try:
        rec = parse_line(read_private(dirfd, name, MAX_LINE))
    except (BrokerError, OSError):
        return None
    return rec if isinstance(rec, dict) else None


def _waits_on_cap(rec):
    """-> True for a record held for the media cap (reason media_cap with its three amounts: spent today, this
    job's most, the cap). Such a record neither expires nor is pushed out (owner 2026-12-25)."""
    m = rec.get("media_cap") if isinstance(rec, dict) and rec.get("reason") == MEDIA_HOLD_REASON else None
    return isinstance(m, dict) and set(m) == {"spent_today", "job_max", "cap"} and \
        all(_valid_amount(v) for v in m.values())


def pending_put(pid, engine, frozen, pages, override=None, media=None):
    """Write the held request `pid` (PENDING_DIR/<pid>.json, mode 600, atomic): {v, id, engine, body (the frozen
    bytes, UTF-8), body_sha256, pages}. Records older than PENDING_TTL_S are removed first, then the oldest until
    fewer than PENDING_MAX remain. The record is only what the approval terminal shows: an approval the owner already
    gave does not need it (a record pushed out after the approval changes nothing). Native Windows: hosted answers
    are off there (R9).

    `media` ({spent_today, job_max, cap}): the request waits on the media cap; the record carries reason media_cap
    and those amounts for the approval window. A record held for that reason is never removed for its age and never
    pushed out, nor counted against PENDING_MAX; a rewrite of the same request by another hold (no `media`) keeps
    the reason and the amounts already there."""
    if os.name == "nt":
        raise _fail("hosted_off", "held hosted requests are off on native Windows")
    rec = {"v": 1, "id": pid, "engine": engine, "body": bytes(frozen).decode("utf-8"),
           "body_sha256": hashlib.sha256(frozen).hexdigest(), "pages": list(pages)}
    if override is not None:
        rec["override"] = override
    dirfd = open_dir(PENDING_DIR, create=True)
    try:
        mine = pid + ".json"
        if media is None and _lstat(dirfd, mine) is not None:
            old = _held_record(dirfd, mine)      # the same request, already waiting on the media cap: it still does
            if _waits_on_cap(old) and old.get("id") == pid and old.get("body_sha256") == rec["body_sha256"]:
                media = old["media_cap"]
        if media is not None:
            rec["reason"], rec["media_cap"] = MEDIA_HOLD_REASON, dict(media)
        now, held = wall(), []
        for mtime, name in _held(dirfd):
            if name == mine:
                continue
            if now - mtime > PENDING_TTL_S:
                if not _waits_on_cap(_held_record(dirfd, name)):     # a media-cap hold stays until it is answered
                    _remove(dirfd, name)
            else:
                held.append(name)
        if len(held) >= PENDING_MAX:             # a media-cap hold is never pushed out, and takes no one's place
            held = [n for n in held if not _waits_on_cap(_held_record(dirfd, n))]
        for name in held[:max(0, len(held) - PENDING_MAX + 1)]:
            _remove(dirfd, name)
        write_private(dirfd, pid + ".json", json.dumps(rec, ensure_ascii=False).encode("utf-8"))
    finally:
        os.close(dirfd)


def pending_get(pid):
    """-> (record, body bytes) of the held request `pid`, read once; the body is checked against the record's own
    sha256. None held, expired, unsafe or damaged: BrokerError no_pending."""
    if not (isinstance(pid, str) and _PENDING_ID.match(pid)):
        raise _fail("no_pending", "a pending id is 32 or 40 lowercase hex")
    try:
        dirfd = open_dir(PENDING_DIR, create=False)
    except BrokerError:
        raise _fail("no_pending", "no held request has that id")
    try:
        st = _lstat(dirfd, pid + ".json")
        if st is None:
            raise _fail("no_pending", "no held request has that id (never held, sent, declined or expired)")
        expired = wall() - st.st_mtime > PENDING_TTL_S
        try:
            rec = parse_line(read_private(dirfd, pid + ".json", MAX_LINE))
        except BrokerError:
            rec = None
        if expired and not _waits_on_cap(rec):   # a media-cap hold does not expire
            raise _fail("no_pending", "no held request has that id (never held, sent, declined or expired)")
        if rec is None:
            raise _fail("no_pending", "the held request's record is unsafe or damaged")
    finally:
        os.close(dirfd)
    ok = isinstance(rec, dict) and rec.get("v") == 1 and rec.get("id") == pid and \
        isinstance(rec.get("engine"), str) and _NAME.match(rec["engine"]) and isinstance(rec.get("body"), str) and \
        isinstance(rec.get("pages"), list) and all(isinstance(p, str) for p in rec["pages"])
    try:
        body = rec["body"].encode("utf-8") if ok else b""
    except UnicodeEncodeError:
        ok = False
    if not ok or not hmac.compare_digest(hashlib.sha256(body).hexdigest(), str(rec.get("body_sha256"))):
        raise _fail("no_pending", "the held request's record is damaged (its body is not its own sha256)")
    return rec, body


def pending_drop(pid):
    """Remove the held request `pid` (sent, or declined by the owner). Nothing held: nothing to do."""
    if os.name == "nt" or not (isinstance(pid, str) and _PENDING_ID.match(pid)):
        return
    try:
        dirfd = open_dir(PENDING_DIR, create=False)
    except BrokerError:
        return
    try:
        _remove(dirfd, pid + ".json")
    finally:
        os.close(dirfd)


def media_hold_end(pid):
    """Remove the held request `pid` only when it waits on the media cap. -> True when one was removed."""
    if os.name == "nt" or not (isinstance(pid, str) and _PENDING_ID.match(pid)):
        return False
    try:
        dirfd = open_dir(PENDING_DIR, create=False)
    except BrokerError:
        return False
    try:
        name = pid + ".json"
        if _lstat(dirfd, name) is None or not _waits_on_cap(_held_record(dirfd, name)):
            return False
        _remove(dirfd, name)
        return True
    finally:
        os.close(dirfd)


def packet_dir():
    """U10: where farm_packet_submit's packets are: ~/.gt-scratch/farm/ (gt sandbox mode lets a session write
    ~/.gt-scratch)."""
    return os.path.join(os.path.expanduser("~"), ".gt-scratch", "farm")


def read_packet(ref):
    """U10: -> the text of ~/.gt-scratch/farm/<ref>. `ref` is one plain file name (PACKET_REF); the folder must be a
    real directory of yours with mode 700 (open_dir); the file is opened relative to it without following a link and
    must be a regular file of yours with ONE link (a hard link to a key is refused), at most PACKET_MAX bytes of
    UTF-8. Refusals name no file content."""
    if not (isinstance(ref, str) and PACKET_REF.match(ref)):
        raise _fail("bad_request", "ref is one plain file name in ~/.gt-scratch/farm/ (letters, digits, . _ -)")
    try:
        dirfd = open_dir(packet_dir(), create=False)
    except BrokerError as e:
        if e.code == "broker_unavailable":
            raise _fail("no_packet", "~/.gt-scratch/farm/ does not exist")
        raise _fail("broker_unsafe_dir", "~/.gt-scratch/farm/ must be a real directory of yours with mode 700")
    try:
        try:
            fd = os.open(ref, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0), dir_fd=dirfd)
        except FileNotFoundError:
            raise _fail("no_packet", "no packet of that name in ~/.gt-scratch/farm/")
        except OSError:
            raise _fail("bad_request", "the packet is a link or cannot be opened (links are never followed)")
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_uid != my_uid() or st.st_nlink != 1:
                raise _fail("bad_request", "the packet must be a regular file of yours with one link")
            data = os.read(fd, PACKET_MAX + 1)
        finally:
            os.close(fd)
    finally:
        os.close(dirfd)
    if len(data) > PACKET_MAX:
        raise _fail("bad_request", "the packet is over %d bytes" % PACKET_MAX)
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise _fail("bad_request", "the packet is not UTF-8 text")


def authority_on():
    try:
        return bool(_cl()._gi().unlock_enabled())
    except Exception:                          # noqa: BLE001
        return False


def authority_call(method, params):
    """-> the unlock authority's answer (a dict) to one of its farm methods, or None: gt unlock off (nothing can be
    held there; nothing is contacted), nothing answers (the authority is never started from here), or a refusal (fail
    closed). A test replaces this function to stand in for the authority."""
    CL = _cl()
    try:
        if not CL._gi().unlock_enabled():
            return None
        res = CL._core("gt_unlock_client").call(method, params, start=False)
    except Exception:                          # noqa: BLE001 -- any failure to ask is "nothing there" (fail closed)
        return None
    return res if isinstance(res, dict) else None


def authority_take(pending, engine, body_sha256, host, model):
    """-> True when the unlock authority hands over the owner's approval for this pending id, engine and FULL body
    sha256 (farm_send_take: the record is popped whatever its answer) AND the owner approved it for this engine's
    signed host and model. False when gt unlock is off, nothing answers, or there is no matching approval."""
    res = authority_call("farm_send_take", {"pending_id": pending, "engine": engine, "body_sha256": body_sha256})
    return isinstance(res, dict) and res.get("approved") is True and res.get("pending_id") == pending and \
        res.get("engine") == engine and res.get("host") == host and res.get("model") == model


def live_window(eng):
    """U10: -> (window_id, started) of the owner's open window for this engine (farm_window_status: the authority's
    memory, never a file), only when it was opened for this signed row's host and model; else None."""
    res = authority_call("farm_window_status", {})
    if not (isinstance(res, dict) and isinstance(res.get("windows"), list) and "started" in res):
        return None
    for w in res["windows"]:
        if isinstance(w, dict) and w.get("engine") == eng["name"]:
            if w.get("host") == host_of(eng["base_url"]) and w.get("model") == eng.get("model") and \
                    isinstance(w.get("window_id"), str) and _WINDOW_ID.match(w["window_id"]):
                return w["window_id"], res["started"]
            return None
    return None


def approval_off(eng, lvl, frozen):
    """Design 21 (owner decision 2026-11-23): True when the owner turned approval OFF for this engine through their own
    table write path (gt_farm_hostgate.engine_approval: honoured only from an owner-stamped table) AND this request may
    use it: its level is L1 or lower (L2 to L6 keep their rules) and its frozen bytes fit the engine's byte
    budget. The caller then releases it at L1 exactly as the unattended route does (scrub, credential scan, level release) and
    sends it under the spend cap and the rate check. Any error reading the setting: False (held, as before)."""
    import gt_farm_hostgate as HG
    if lvl not in HG.OFF_LEVELS:
        return False
    try:
        ap = HG.engine_approval(eng["name"])
    except Exception:                          # noqa: BLE001 -- unreadable: approval stays on
        return False
    return ap.get("mode") == "off" and ap.get("honoured") is True and len(frozen) <= ap["budget"]


def window_take(eng, window_id, nbytes):
    """U10: -> True when the authority spent `nbytes` (the frozen body's length) of THAT window, all or nothing."""
    res = authority_call("farm_window_take", {"engine": eng["name"], "nbytes": nbytes, "window_id": window_id})
    return isinstance(res, dict) and res.get("ok") is True and res.get("window_id") == window_id


def window_listed(eng, window_id, started):
    """THE PURGE RULE (gt_unlockd, U7a; enforced here, U10): -> True only while farm_window_status still lists this
    window for this engine's signed row under the authority's same `started`. A result held under a window that is
    no longer listed (expired, closed, anchor gone, replaced) or listed under another `started` (the authority
    restarted) is purged, never released."""
    return live_window(eng) == (window_id, started)


# ---- the server ----------------------------------------------------------------------------------------------------

_KEY_LOCK = threading.Lock()        # one digest-key creation at a time in this process


class Broker(object):
    """The broker. `token` None = the private stdio channel (no token file, no peer check: H11)."""

    def __init__(self, broker_dir=None, token=None, idle_seconds=None, max_connections=None, read_deadline=None):
        self.dir = os.path.abspath(broker_dir or BROKER_DIR)
        self.jobs_dir = (
            os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "farm", "jobs")
            if self.dir == os.path.abspath(BROKER_DIR)
            else os.path.join(self.dir, "jobs")
        )
        self.token = token
        self._over = {"idle": idle_seconds, "conns": max_connections, "read": read_deadline}
        self._snap, self._snap_lock = None, threading.Lock()
        self._stopping = threading.Event()
        self._cv = threading.Condition()
        self._active, self._last = 0, time.monotonic()
        self._rate, self._rate_lock = {}, threading.Lock()
        self._tl = threading.local()                # design 31 R6: the question digest for this request's audit line
        self._agents, self._agents_lock = None, threading.Lock()     # hosted agent runs, made on first use
        self._grading = threading.Lock()

    def farm_dir(self):
        """-> the farm's state folder this broker writes under (job records, DART tickets)."""
        return os.path.dirname(self.jobs_dir)

    def lotr_waiting(self):
        """Touch the marker the LOTR supervisor watches: a request was turned away because the unlock authority or
        LOTR's gate answered locked or failed_closed (a daemon that is merely down is not marked). The
        supervisor reads only its time. A failure is ignored."""
        path = os.path.join(self.farm_dir(), "lotr-waiting")
        try:
            os.makedirs(self.farm_dir(), mode=0o700, exist_ok=True)
            os.close(os.open(path, os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600))
            os.utime(path, None)
        except OSError:
            pass

    # -- limits and snapshot
    def limit(self, name):
        v = self._over.get(name)
        return v if v is not None else {"idle": IDLE_SECONDS, "conns": MAX_CONNECTIONS, "read": READ_DEADLINE}[name]

    def snapshot(self):
        """H7: -> the current snapshot, rebuilt only when a file changed; a rebuild that races a change retries."""
        with self._snap_lock:
            if self._snap is not None and snapshot_current(self._snap):
                return self._snap
            for _ in range(3):
                try:
                    base = base_sig()
                    snap = build_snapshot(base)
                    if base_sig() == base:
                        self._snap = snap
                        return snap
                except _Unsafe:
                    self._snap = None
                    raise _fail("engine_config", "vault-config, the services table or a directory above them is "
                                                 "not owned by you or is writable by others")
            raise _fail("engine_config", "the services table keeps changing; try again")

    # -- request handling
    def handle(self, request, peer_ok):
        """-> the response dict for one parsed request. Never raises; never returns a key, header, URL or upstream
        error text (H2). One broker audit line per request, carrying op and engine (item 8); a call that reached an
        engine also has the gateway's own breaker line."""
        op, engine, t0 = "?", "?", time.monotonic()
        if isinstance(request, dict):
            op = request.get("op") if request.get("op") in OPS else "?"
            name = request.get("engine")
            if op == "ask" and isinstance(request.get("payload"), dict):
                name = request["payload"].get("engine")
            engine = name if isinstance(name, str) and _NAME.fullmatch(name) else "?"
        self._tl.note = None
        try:
            resp = self._handle(request, peer_ok)
            outcome = "ok"
        except BrokerError as e:
            resp, outcome = e.response(), e.code
            if getattr(e, "fingerprint", False):
                self.lotr_waiting()
        except Exception as exc:               # noqa: BLE001 -- item 2: the error boundary; nothing leaks, it is audited
            tb, where = exc.__traceback__, ""
            while tb is not None and tb.tb_next is not None:
                tb = tb.tb_next
            if tb is not None:                 # the exception's type and where it was raised, never its message or values
                where = " (%s at %s:%d in %s)" % (type(exc).__name__, os.path.basename(tb.tb_frame.f_code.co_filename),
                                                  tb.tb_lineno, tb.tb_frame.f_code.co_name)
            _diag("internal error while handling a request" + where)
            resp, outcome = _fail("internal_error", "the broker failed on this request").response(), "internal_error"
        self.audit(op, engine, outcome, _ms(t0), self._tl.note)
        return resp

    def _handle(self, request, peer_ok):
        if not peer_ok:
            raise _fail("broker_refused", "the peer is not this user")
        if self._stopping.is_set():
            raise _fail("broker_refused", "the broker is stopping")
        if not isinstance(request, dict):
            raise _fail("bad_request", "the request must be a JSON object")
        self.check_token(request.get("token"))
        req = validate_request(request)
        if req["op"] == "ask":
            return self.op_ask(req)
        if req["op"] == "retire":
            return self.op_retire()
        snap = self.snapshot()
        if req["op"] == "probe":
            return self.op_probe(req, snap)
        if req["op"] == "chat":
            return self.op_chat(req, snap)
        if req["op"] == "packet":
            return self.op_packet(req, snap)
        if req["op"] == "job":
            return self.op_job(req, snap)
        if req["op"] == "agent_unit":
            return self.op_agent_unit(req, snap)
        if req["op"].startswith("agent_"):
            return self.op_agent(req, snap)
        if req["op"] == "grade":
            return self.op_grade(req, snap)
        return {"ok": True, "engines": [{"name": n, "local": bool(e.get("local")), "transport": e.get("transport")}
                                        for n, e in sorted(snap["engines"].items())]}

    def op_retire(self):
        """install.sh: stop, so the next send starts the new code -- only when this is the one connection and no agent
        run is live."""
        with self._cv:                             # _dispatch counts a connection under it: none slips in
            if self._active > 1 or (self._agents is not None and self._agents.busy()):
                raise _fail("broker_busy", "the broker is serving a request")
            self.stop()
        return {"ok": True}

    def check_token(self, token):
        """H5: the per-session capability token (hex), compared in constant time; missing, wrong or not hex (a lone
        surrogate included, item 2) = refused."""
        if self.token is None:
            return
        if not isinstance(token, str) or not _TOKEN.match(token) or \
                not hmac.compare_digest(token.encode("ascii"), self.token):
            raise _fail("broker_refused", "the token is missing or wrong")

    def engine(self, snap, name):
        if name in snap["engines"]:
            return snap["engines"][name]
        if name in snap["bad"]:
            raise _fail("engine_config", snap["bad"][name])
        lockdown_unknown()
        raise _fail("engine_unknown", "no engine of that name served from the services table")

    def breaker(self, service):
        """-> True when the call holds the circuit's half-open probe lease (its outcome must then be recorded, N2)."""
        GW = _farm()[2]
        ok, why, retry_in = GW.should_call(service)
        if not ok:
            raise _fail("engine_down", "the engine's circuit is open (%s); retry in %ss"
                        % (why if why in ("circuit_open", "probe_in_flight") else "open", int(retry_in or 0)))
        return why == "probe"

    def rate_check(self, name):
        """H8: at most CHAT_PER_MINUTE chat calls per engine per minute (this process's memory only). Checked here,
        TAKEN only once the call is let through to the engine (rate_take), so a refusal costs no rate budget."""
        now = time.monotonic()
        with self._rate_lock:
            q = self._rate.setdefault(name, deque())
            while q and now - q[0] > 60:
                q.popleft()
            if len(q) >= CHAT_PER_MINUTE:
                raise _fail("rate_limited", "this engine took %d chat calls in the last minute" % CHAT_PER_MINUTE)

    def rate_take(self, name):
        with self._rate_lock:
            self._rate.setdefault(name, deque()).append(time.monotonic())

    def spend_reserve(self, FS, eng, frozen, max_tokens):
        """F4/F5: for a hosted engine with a cap, refuse at the cap and otherwise RESERVE an estimate (request chars/4
        plus max_tokens, priced from the price table) under the lock, before any contact. -> the reserve in dollars
        (None when there is no cap). No price while a cap is set refuses. A media row reserves one unit at its unit
        price instead (never tokens or bytes) and is held against the media cap; one that would pass that cap is
        not refused but HELD for the owner (media_reserve: needs_approval, reason media_cap)."""
        if eng.get("local"):
            return None
        if hosted(eng):
            stop_check()
            period_check()
        if media_kind(FS, eng) != "text":     # media: one unit per call, priced by the unit price, never by tokens
            unit_price = media_ready(FS, eng)
            return self.media_reserve(FS, eng, frozen, unit_price)
        cap = daily_cap(FS)
        if not cap:
            if SERVICE and hosted(eng) and not plan_row(FS, eng) \
                    and str(FS.setting("farm_require_cap", "on")).strip().lower() != "off":
                raise _fail("no_daily_cap", "the farm service sends only with a daily cap set (broker_daily_cap_usd); nothing was sent")
            return None
        est = price(FS, eng, len(frozen) // 4, max_tokens)
        if est is None:
            raise _fail("spend_cap_reached", "a daily cap is set but this engine has no price, so its spend cannot "
                                             "be measured")
        name = eng["name"]

        def take(d):
            if d.get(name, 0.0) + est > cap:            # P2 #6: refuse a request whose reserve would pass the cap
                raise _fail("spend_cap_reached", "this engine reached its daily cap")
            d[name] = d.get(name, 0.0) + est
        spend_op(take, lambda: self.audit("chat", name, "spend_repaired"))
        return est

    def media_reserve(self, FS, eng, frozen, unit_price):
        """Owner ruling 2026-12-25 13:13: reserve one media unit under the lock, or, when today's media spend plus
        this job's price would pass the media cap, HOLD the request for the owner: needs_approval with its
        pending_id and reason media_cap; the record carries spent today, this job's most and the cap for the
        approval window (the answer itself names no amount). Nothing is reserved or sent while it waits, and the
        record neither expires nor is pushed out. The cap is read (media_cap: one that does not parse refuses) on
        every attempt; an owner's yes is taken and the cap read again: still too low is held again, never sent. The
        broker never changes the cap. A hold made inside hold_for_approval keeps that hold's id, claim, pages and
        override record (self._tl.hold)."""
        name, seen = eng["name"], {}

        def take_media(d):
            cap, spent = media_cap(FS), d.get(MEDIA_SPEND_KEY, 0.0)      # F4: one cap for all media rows
            if spent + unit_price > cap:
                seen.update(spent_today=spent, job_max=unit_price, cap=cap)
                return False
            d[name] = d.get(name, 0.0) + unit_price
            d[MEDIA_SPEND_KEY] = spent + unit_price
            return True

        def repaired():
            self.audit("chat", name, "spend_repaired")

        hold = getattr(self._tl, "hold", None)
        ref = getattr(self._tl, "media_ref", None)
        shown = ["~/.gt-scratch/farm/" + ref] if isinstance(ref, str) and PACKET_REF.fullmatch(ref) else []
        pid, claim, pages, override = hold or (pending_id(name, frozen), None, shown, None)
        sha, host = hashlib.sha256(frozen).hexdigest(), host_of(eng["base_url"])
        took = spend_op(take_media, repaired)
        if not took and authority_take(pid, name, sha, host, eng.get("model")):
            took = spend_op(take_media, repaired)           # taken after a yes: the cap is read again
        if took:
            if hold is None:                                # a hold_for_approval caller drops its own record
                try:
                    if media_hold_end(pid):                 # it waited on the cap and now goes: no approval is left
                        authority_take(pid, name, sha, host, eng.get("model"))
                except Exception:                           # noqa: BLE001 -- the reserve is taken: never lost here
                    pass
            return unit_price
        pending_put(pid, name, frozen, pages, override=override, media=dict(seen))
        raise BrokerError("needs_approval", "held for the owner: this media job would pass the media daily cap "
                                            "(%s); nothing was sent or reserved. gt_farm_approve.py approve %s "
                                            "shows the numbers; ask again once the cap allows it"
                          % (MEDIA_CAP_SETTING, pid), pid, claim, reason=MEDIA_HOLD_REASON)

    def spend_settle(self, eng, reserve, actual):
        """F4: replace the reserve by the actual charge (None: keep the reserve). Never below zero; a damaged file
        is repaired, not settled into."""
        if reserve is None or actual is None:
            return
        name = eng["name"]
        try:
            FS = _farm()[0]
        except Exception:  # noqa: BLE001
            FS = None
        try:
            media = media_kind(FS, eng) != "text"      # F4: media rows share one cap
        except Exception:                                        # noqa: BLE001
            media = False
        total = None

        def settle(d):
            nonlocal total
            d[name] = max(0.0, d.get(name, 0.0) - reserve + actual)
            if media:
                d[MEDIA_SPEND_KEY] = max(0.0, d.get(MEDIA_SPEND_KEY, 0.0) - reserve + actual)
            total = d[name]
        spend_op(settle, lambda: self.audit("chat", name, "spend_repaired"), strict=False)
        try:
            multiple = _lock_number("farm_lock_spend_multiple", 2)
            if multiple > 0 and total is not None:
                cap = media_cap(FS) if media else daily_cap(FS)
                if cap > 0 and total >= multiple * cap:
                    lockdown_trip("spend")
        except Exception:  # noqa: BLE001
            pass

    def op_probe(self, req, snap):
        """GET origin/props, then base_url/models, through gt_farm_egress.open_url, under one hard deadline;
        reachable when either answers. The wire gate and the key come before the circuit (N2); a miss counts toward
        the circuit only when the broker's own timeout ran out (item 6), and always under a probe lease."""
        FS, EG, GW = _farm()
        eng = self.engine(snap, req["engine"])
        name, svc = eng["name"], "farm:" + eng["name"]
        if hosted(eng):                            # U5, K3: before any contact, any key read
            raise _fail("engine_refused", "the broker never probes a hosted engine; its context comes from its "
                                          "calibration")
        if EG.wire_refusal(eng, "direct"):
            raise _fail("engine_refused", "the farm's egress gate refused to contact this engine")
        try:
            key = FS.load_key(eng)
        except (RuntimeError, OSError, ValueError):
            key = ""
        headers = {"User-Agent": "gt-farm-broker/%s" % GT_VERSION}
        if key:
            headers["Authorization"] = "Bearer " + key
        del key
        if stuck(name):
            raise _fail("engine_down", "earlier calls to this engine are still hanging; not contacted")
        own = min(PROBE_TIMEOUT_DEFAULT, GW.call_timeout(svc))
        timeout = min(PROBE_TIMEOUT_MAX, GW.call_timeout(svc), max(PROBE_TIMEOUT_FLOOR, req.get("timeout") or own))
        lease, t0, done = self.breaker(svc), time.monotonic(), []
        try:
            try:
                reachable, n_ctx = bounded(lambda: _probe_all(EG, eng, headers, t0 + timeout), t0 + timeout, name)
            except _Late:
                reachable, n_ctx = False, None
            except EG.WireRefused:
                raise _fail("engine_refused", "the farm's egress gate refused to contact this engine")
            if reachable or timeout >= own or lease:
                done.append(GW.record_result(svc, "ok" if reachable else "unreachable", _ms(t0)))
            return {"ok": True, "reachable": reachable, "n_ctx": n_ctx}
        finally:
            if lease and not done:
                GW.record_result(svc, "other_error", _ms(t0))      # N2: a lease is never stranded

    def op_chat(self, req, snap):
        """One chat call. A LOCAL row: whitelist, the Releasable gate over the whole outgoing body, the wire gate, the
        key, the rate check, then send(). A HOSTED row: op_hosted. Nothing is recorded for a request that never
        reached the engine."""
        FS, EG, GW = _farm()
        eng = self.engine(snap, req["engine"])
        if hosted(eng):
            return self.op_hosted(FS, EG, GW, req, eng)
        if "template" in req["payload"]:
            raise _fail("bad_request", "a template chat is for a hosted row; a local row takes messages")
        body = chat_body(req["payload"], eng)
        frozen = freeze(FS, eng, body)                      # design 31 R1: built once; read and sent as these bytes
        gate_check(FS, json.loads(frozen), eng)
        # a local row's chat is gt_vault_answer's local route: only an engine calibrated for it (2026-11-26)
        vault = FS.LV.configured_vault()
        err = calibration_refusal(eng, VAULT_ANSWER_CLASS, vault)
        if err:
            raise err
        # the vault pages a local chat carries are not levelled here, so it needs the full clearance (L3)
        above = release_policy(eng, "L3", VAULT_ANSWER_CLASS, vault)
        if above:                                           # a local chat has no held route
            raise _fail("engine_refused", "%s is %s; a local chat cannot be held for approval" % (eng["name"], above))
        key = self.ready(FS, EG, eng)
        return self.send(FS, EG, GW, eng, frozen, key, [], body["max_tokens"], req.get("timeout"),
                         release=("L3", VAULT_ANSWER_CLASS, False))

    def op_hosted(self, FS, EG, GW, req, eng):
        """U5: one hosted chat. Before any contact, in this order: the P1-P4 gate (hostgate, U0: first, on every route;
        it loads the current signed manifest and asserts this row is its signed row), the v2 payload and the body
        built from the snapshots (hosted_plan), the scrub, the Releasable gate over the whole outgoing body, the wire
        gate, the key, the rate check, send_one's refusals; then the route: UNATTENDED releases at L1 and takes one of
        today's U; ATTENDED releases inside an open L2 window, else (unless it is L5) is held for the owner's approval
        of these exact bytes. Then send()."""
        cur = hostgate(eng)
        LV = FS.LV
        vault = LV.configured_vault()
        if not vault:
            raise _fail("hosted_off", "hosted vault answers need a configured vault")
        plan = hosted_plan(FS, req["payload"], eng, cur, vault, wall())
        body = plan["body"]
        out_body, restore = scrub_body(FS, body, vault)
        frozen = freeze(FS, eng, out_body)                  # built once; the gate reads these bytes, they are sent
        gate_check(FS, json.loads(frozen), eng)
        self._tl.note = self.question_note(plan["question"], plan["route"], eng, plan["sources"])
        err = calibration_refusal(eng, VAULT_ANSWER_CLASS, vault)      # only an engine calibrated for it (2026-11-26)
        if err:
            raise err
        key = self.ready(FS, EG, eng)
        hosted_checks(FS, eng, body)
        text = message_text(body)       # the level is worked out over the MESSAGES: the schema is the template's
        pages = sorted({p["path"] for p in plan["passages"]})
        held = {"pages": pages, "passages": plan["passages"], "req_timeout": req.get("timeout")}
        win = None
        if plan["route"] == "unattended":
            log = hosted_release(FS, eng, text, plan["sources"], vault, accepts="L1", scaffold=plan["builder"])
            above = release_policy(eng, log["level"], VAULT_ANSWER_CLASS, vault)
            if above:                                       # the grant never carries it, and no slot is spent
                return self.hold_for_approval(eng, frozen, restore, data=(log["level"], VAULT_ANSWER_CLASS),
                                              above=above, **held)
            unattended_take(plan["block"]["U"], wall())
        else:
            win = live_window(eng)                          # U10: the authority's window, never the window file
            if win is None:
                lvl = LV.packet_level(text, vault, None, FS.secret_scanner(vault), sources=plan["sources"],
                                      qclass=QUESTION_CLASS, exact=True)[0]
                if lvl in LV.PACKET_NEVER:
                    raise _refused("level")                 # L3, L4, L5 and L6 never go, and are never held
                above = release_policy(eng, lvl, VAULT_ANSWER_CLASS, vault)
                if above or not approval_off(eng, lvl, frozen):
                    return self.hold_for_approval(eng, frozen, restore, data=(lvl, VAULT_ANSWER_CLASS), above=above,
                                                  **held)
                # the owner turned approval off for this engine: L1 or lower only, released as the unattended route is
                log = dict(hosted_release(FS, eng, text, plan["sources"], vault, accepts="L1", scaffold=plan["builder"]),
                           approval="off")
            else:
                log = hosted_release(FS, eng, text, plan["sources"], vault, window=win[0])
                above = release_policy(eng, log["level"], VAULT_ANSWER_CLASS, vault)
                # above clearance (no window carries it), budget spent, or the window went or was replaced
                if above or not window_take(eng, win[0], len(frozen)):
                    return self.hold_for_approval(eng, frozen, restore, data=(log["level"], VAULT_ANSWER_CLASS),
                                                  above=above, **held)
        out = self.send(FS, EG, GW, eng, frozen, key, restore, body["max_tokens"], req.get("timeout"), log,
                        release=(log["level"], VAULT_ANSWER_CLASS, False))
        if win is not None and not window_listed(eng, *win):
            raise _fail("window_closed", "the owner's window ended while this request was out; its answer was "
                                         "discarded, never released")
        out["passages"] = plan["passages"]
        return out

    def hold_for_approval(self, eng, frozen, restore, pages, passages=None, req_timeout=None,
                          max_tokens=HOSTED_MAX_TOKENS, extra=None, ask=None, floor=None,
                          hold_id=None, override=None, log_extra=None, data=None, above="", shipped=False):
        """U7b. A hosted request that needs the owner and is not L5, after every check of its op: `frozen` are the
        exact bytes that would be sent, `restore` the scrub's placeholders for the reply, `pages` what the approval
        terminal lists it was built from, `passages` (a vault answer's) returned with the answer. When the owner
        approved exactly these bytes (authority_take, after the wire gate, key and rate checks, so a local refusal
        never uses an approval up), they are sent once, with the `approval` named in the farm's `hosted send` log
        line, and the request is no longer pending. Otherwise the pending record is (re)written and the caller is told
        `needs_approval` with its `pending_id`.

        Quick Ask: `ask` is op_ask's (pending id, claim, fresh). The id is that hold's own (ask_id), so the approval
        the owner gives it is taken only by a caller that presents the same claim over the same bytes; the record is
        not consulted, so there is nothing for another asker to hold first, overwrite or push out. A fresh hold (no
        claim presented) has nothing to take and does not ask the authority.

        An override hold supplies its own 40-hex `hold_id` and `override` record field; it is never an ask.
        `log_extra` keys are added to the non-ask log dict on the approved path.

        `data` is (level, class) of what is held: the approved send is checked against the engine's marks again (send).
        `above` (release_policy's reason) says the hold is for clearance (D6); it is logged to DART's log here, except
        for an override, whose own line says so. `shipped`: what is held is a shipped test packet (release_policy)."""
        if (hold_id is None) != (override is None):
            raise _fail("internal_error", "an override hold has its own 40-hex id and record, and is never an ask")
        if hold_id is not None and (len(hold_id) != 40 or ask):
            raise _fail("internal_error", "an override hold has its own 40-hex id and record, and is never an ask")
        FS, EG, GW = _farm()
        name, sha = eng["name"], hashlib.sha256(frozen).hexdigest()
        pid, claim, fresh = (hold_id, None, False) if hold_id is not None else (ask or (pending_id(name, frozen), None, False))
        if not fresh:
            key = self.ready(FS, EG, eng)
            if authority_take(pid, name, sha, host_of(eng["base_url"]), eng.get("model")):
                if ask:                                     # the levels log is not read-denied: keyed digests only
                    log = {"packet": self.keyed(frozen)[:16], "level": "approved", "window": None,
                           "approval": self.keyed(pid.encode("ascii"))[:12]}
                else:
                    log = {"packet": sha[:16], "level": "approved", "window": None, "approval": pid[:12]}
                    if log_extra:
                        log.update(log_extra)
                    if above:
                        log["above_clearance"] = True
                kept = False
                self._tl.hold = (pid, claim, list(pages), override)    # a media-cap hold keeps this hold's identity
                try:
                    out = self.send(FS, EG, GW, eng, frozen, key, restore, max_tokens, req_timeout, log, floor=floor,
                                    release=None if data is None else (data[0], data[1], True), shipped=shipped)
                except BrokerError as e:
                    kept = e.code == "needs_approval" and e.reason == MEDIA_HOLD_REASON   # held again for the cap
                    raise
                finally:
                    self._tl.hold = None
                    if not kept:
                        pending_drop(pid)                   # the approval is used up whatever the engine did
                if passages is not None:
                    out["passages"] = passages
                out.update(extra or {})
                return out
            del key
        if override is not None:
            pending_put(pid, name, frozen, pages, override=override)
        else:
            pending_put(pid, name, frozen, pages)
        if above and override is None and data is not None:
            import gt_farm_next as N
            N.log_override(N.farm_dir(), data[1] or "ask", data[0], name, None, uncleared=True)
        raise BrokerError("needs_approval", "held for the owner%s: approve its exact bytes in the window gt-vault's "
                                            "farm_approve_open opens (gt_farm_approve.py approve %s), then ask "
                                            "again within 2 minutes" % (" (%s)" % above if above else "", pid),
                          pid, claim)

    def op_packet(self, req, snap):
        """U10, farm_packet_submit (design rev 4 K3): one farm packet by its plain name in ~/.gt-scratch/farm/. WITH a
        task class and `engine` it is op_packet_override. WITH a task class alone it is op_packet_class (DART over the calibrated
        standing rows). WITHOUT one (owner ruling 2026-11-26 09:04: only calibrated engines are used) it is the
        CALIBRATION route only: the file must be, byte for byte, one of gt-farm's shipped calibration probe packets
        (gt_farm_calibrate.shipped_probe_packets: shipped probe text at its fixed item number, no sources header), so
        nothing of the user's can take it; any other packet without a class is bad_request. It goes to the signed
        manifest's engine for class `default` (else its only row), which need not be calibrated (it is being
        calibrated). Before any contact: the P1-P4 gate (hostgate, U0: it loads the manifest and is off on native
        Windows), the row, the packet (read_packet), the farm's own body, the scrub, the Releasable gate over the
        frozen bytes, the wire gate, the key, the rate check, send_one's refusals and the level (L5 refused, never
        held). Then ATTENDED only (no unattended grant carries a packet): inside an owner window for this engine
        (design 21, owner decision 2026-11-23: a window MAY carry packets within its byte budget) it is released at
        the level rules (L2 allowed under that window id, L5 never) and spends the frozen bytes from THAT window; a
        take that fails (budget spent, window gone or replaced) holds it instead, and the purge rule discards an
        answer whose window ended while it was out. No window: held for the owner's approval of these exact bytes."""
        FS, EG, GW = _farm()
        LV, CL = FS.LV, _cl()
        payload = req["payload"]
        shape = set(payload) - ({"strength"} if "class" in payload else set())      # strength goes with a class
        if "class" in payload and "engine" not in payload:
            shape -= {"prefer", "route", "job"}             # preference, route and job go with DART's own choice only
        if shape not in ({"ref"}, {"ref", "class"}, {"ref", "engine"}, {"ref", "class", "engine"},
                         {"ref", "class", "exclude"}):
            raise _fail("bad_request", "a packet request is {ref}, {ref, class}, {ref, class, exclude}, {ref, class, "
                                       "engine} (each with a class may add strength) or, for a shipped test packet, "
                                       "{ref, engine}: no other parameter")
        if "job" in payload and "route" in payload:
            raise _fail("bad_request", "a DART job goes only through LOTR: it cannot be sent with a route")
        if "route" in payload and not (isinstance(payload["route"], str) and payload["route"] == "direct"):
            raise _fail("bad_request", "route must be direct")
        if "strength" in payload:
            import gt_farm_next as N
            if payload["strength"] not in N.STRENGTHS:      # before anything is read, and never as a DART failure
                raise _fail("bad_request", "unknown strength: one of %s" % ", ".join(N.STRENGTHS))
        if "prefer" in payload and not (isinstance(payload["prefer"], str) and _NAME.match(payload["prefer"])):
            raise _fail("bad_request", "prefer is one engine name")
        if "job" in payload and not (isinstance(payload["job"], str) and _JOB_ID.match(payload["job"])):
            raise _fail("bad_request", "job is one DART job id")
        if "exclude" in payload:
            ex = payload["exclude"]
            if not (isinstance(ex, list) and len(ex) <= MAX_EXCLUDE and all(isinstance(n, str) and _NAME.match(n)
                                                                            for n in ex)):
                raise _fail("bad_request", "exclude is a list of at most %d engine names" % MAX_EXCLUDE)
        if "class" in payload:
            cls = payload["class"]
            if not (isinstance(cls, str) and CL.TASK_CLASS.match(cls)) or cls == PACKET_CLASS:
                raise _fail("bad_request", "the class is a task class ([a-z][a-z0-9-]{0,31}, not `%s`: submit "
                                           "without a class for the signed default engine)" % PACKET_CLASS)
            if "engine" in payload:
                return self.op_packet_override(req, snap, cls, payload["engine"])
            return self.op_packet_class(req, snap, cls)
        cur = hostgate()
        vault = LV.configured_vault()
        if not vault:
            raise _fail("hosted_off", "hosted farm packets need a configured vault")
        m = cur["manifest"]
        # `engine` only reaches here WITHOUT a class, so only a byte-exact shipped test packet can name one (below)
        if "engine" in payload:
            name = payload["engine"]
            row = CL.row_by_name(m, name) if isinstance(name, str) else None
            if row is None:
                lockdown_unknown()
                raise _fail("engine_config", "the signed farm manifest has no row of that name")
        else:
            row = CL.packet_row(m)                          # class PACKET_CLASS, else the only row: the one rule
        if row is None:
            raise _fail("engine_config", "the signed farm manifest binds no engine to class %s and has more than one "
                                         "row" % PACKET_CLASS)
        eng = self.engine(snap, row["name"])
        if not hosted(eng) or eng["manifest_row"] != row:
            raise _fail("engine_config", "the engine's signed row changed; try again")
        text = read_packet(payload["ref"])
        if text not in calibration_packets():
            raise _fail("bad_request", "a farm packet names its task class ({ref, class}); only gt-farm's shipped "
                                       "test packets go without one")
        import gt_farm_media_calib as MC
        probe_kind = MC.kind_of_probe(text) or "text"       # a shipped media probe's own kind; any other probe: text
        if media_kind(FS, eng) != probe_kind:
            raise _refused("kind")
        try:
            task = FS.packet_task(text)
        except ValueError:
            raise _fail("bad_request", "the file is not a farm packet (### TASK, ### INPUTS, ### RETURN CONTRACT)")
        srcs = LV.packet_sources(text)                     # a shipped probe has no sources header: none
        body = {"messages": FS.packet_messages(task), "max_tokens": TEST_MAX_TOKENS,
                "temperature": HOSTED_TEMPERATURE, "model": eng["model"]}
        out_body, restore = scrub_body(FS, body, vault)
        frozen = freeze(FS, eng, out_body)
        gate_check(FS, json.loads(frozen), eng)
        self._tl.note = self.question_note(LV.sha(task), "calibration", eng, srcs)
        if probe_kind != "text":
            self._tl.media_ref = payload["ref"]
        hosted_checks(FS, eng, body, kind=probe_kind)
        msgs = message_text(body)
        # the ladder's own proof (gt_farm_send.packet_file_level): the task first, alone, then the messages as sent
        proof = FS.packet_file_level(task, srcs, vault, FS.secret_scanner(vault))
        if proof["msgs"] != msgs:
            raise _fail("internal_error", "the packet's messages are not the ones the level was worked out over")
        lvl, tlvl, srcs = proof["level"], proof["task_level"], proof["sources"]
        if lvl in LV.PACKET_NEVER:
            raise _refused("level")                         # L3, L4, L5 and L6 never go, and are never held
        if probe_kind != "text":
            media_ready(FS, eng)                           # no media cap or no unit price: nothing is held or sent
        pages = ["~/.gt-scratch/farm/" + payload["ref"]]
        # byte for byte a shipped test packet (checked above): the one thing an untrusted engine takes with no class
        above = release_policy(eng, lvl, None, vault, shipped=True)
        if above:                                            # no standing permission or window carries it
            return self.hold_for_approval(eng, frozen, restore, pages, req_timeout=req.get("timeout"),
                                          max_tokens=TEST_MAX_TOKENS, floor=TEST_TIMEOUT_S, data=(lvl, None),
                                          above=above, shipped=True)
        if eng["name"] in CL.standing_engines(m):
            # owner 2026-11-26: the signed manifest names this engine for standing release. No hold, no window and no
            # count; L5 was refused above, and every scrub, scan, level and spend-cap step still applies
            key = self.ready(FS, EG, eng)
            log = dict(hosted_release(FS, eng, msgs, srcs, vault, accepts="L2", qclass=None, claim=tlvl,
                                      stamps=False, standing=True), approval="standing")
            return self.send(FS, EG, GW, eng, frozen, key, restore, TEST_MAX_TOKENS, req.get("timeout"), log,
                             floor=TEST_TIMEOUT_S, release=(log["level"], None, False), shipped=True)
        win = live_window(eng)                              # the authority's window, never the window file
        if win is None:                                     # a probe is the farm's own text (L2): held, approval
            return self.hold_for_approval(eng, frozen, restore, pages, req_timeout=req.get("timeout"),  # off or not
                                          max_tokens=TEST_MAX_TOKENS, floor=TEST_TIMEOUT_S, data=(lvl, None), shipped=True)
        key = self.ready(FS, EG, eng)
        # the level release under THAT window (no class: the level rules alone; L5 refused here too), then the spend
        log = hosted_release(FS, eng, msgs, srcs, vault, window=win[0], qclass=None, claim=tlvl, stamps=False)
        if not window_take(eng, win[0], len(frozen)):       # over budget, or the window went or was replaced
            del key
            return self.hold_for_approval(eng, frozen, restore, pages, req_timeout=req.get("timeout"),
                                          max_tokens=TEST_MAX_TOKENS, floor=TEST_TIMEOUT_S, data=(log["level"], None), shipped=True)
        out = self.send(FS, EG, GW, eng, frozen, key, restore, TEST_MAX_TOKENS, req.get("timeout"), log,
                             floor=TEST_TIMEOUT_S, release=(log["level"], None, False), shipped=True)
        if not window_listed(eng, *win):
            raise _fail("window_closed", "the owner's window ended while this packet was out; its answer was "
                                         "discarded, never released")
        return out

    def op_packet_class(self, req, snap, cls):
        """farm_packet_submit with a task class and no engine (DART, owner rulings 2026-11-26): the sender names the
        class only (one that names an engine goes to op_packet_override). Before any choice: the P1-P4 gate, the packet, its level (the broker's own
        proof, gt_farm_send.packet_file_level; L5 refused, never held) and the class row's hosted cap (class_cap, the
        configured vault's farm-ladder.tsv: a packet above it is refused before DART is asked). The rows on offer are the signed STANDING
        rows (narrowed to the row the manifest binds to the class, when it binds one: gt_farm_corpus_lib.class_rows):
        this route never holds a packet for approval. Only CALIBRATED rows get a turn (class_calibration): with none,
        the answer is not_calibrated with the list of the offered rows that have no calibration for the class, and
        nothing is sent; there is no fallback to an uncalibrated default. DART (gt_farm_next.pick) orders the
        calibrated rows by its own filters and weights; its filters can only take rows out. Then, row by row in that
        order, EVERY check of the standing route runs on the chosen row itself (P3 for that row, scrub, Releasable
        gate, hosted_checks unstubbed, the level release, the key, the rate check): a row that fails one of them before
        any contact is skipped and the next one is tried (each skip is named in the answer). Once a row's send()
        has started -- the spend reserve, the circuit, the upstream call -- no other row is tried, whatever happens:
        a packet is never sent to a second engine. The answer names the engine (`dart`), the rows skipped and the
        uncalibrated ones."""
        FS, EG, GW = _farm()
        LV, CL = FS.LV, _cl()
        if "job" in req["payload"]:
            job_exhausted(req["payload"]["job"], self.farm_dir())
        try:
            m, vault, task, srcs, proof, cap = class_packet(FS, req["payload"]["ref"], cls)
        except BrokerError as e:
            if "job" in req["payload"] and getattr(e, "content", False):
                e.answer_content = True                 # DART then tries one of the owner's own engines
            raise
        rows = CL.class_rows(m, cls)
        if not rows:
            kind = CL.class_kind(cls)
            if kind != "text":
                raise _fail("no_engine", "no standing signed engine produces %s" % kind)
            raise _fail("engine_config", "the signed farm manifest has no standing engine for class %s (a class bound "
                                         "to a row that is not standing offers none); sign one with "
                                         "gt_farm_corpus.py settings" % cls)
        whys, shipped = {}, set()
        verdicts, missing = CL.class_calibration(rows, cls, vault, whys=whys, shipped=shipped)
        top = FS.SHIPPED_MAX_LEVEL                          # one definition, gt_farm_send's
        capped = sorted(n for n in shipped if n in verdicts and verdicts[n].get(cls) not in CL.OUT_VERDICTS) \
            if LV.rank(proof["level"]) > LV.rank(top) else []
        for n in capped:                                    # cautious default pending the owner (2026-11-28)
            verdicts.pop(n)
        calibrated = [r for r in rows if r["name"] in verdicts]
        calibrated, paused = drop_paused(FS, GW, calibrated)
        if paused and not calibrated:
            raise _fail("no_engine", paused_words(paused))
        job = req["payload"].get("job")
        if not calibrated and capped:
            raise _fail("engine_refused" if job is None else "no_engine", "the packet is %s and %s %s only a calibration shipped with gt, which takes "
                                          "up to %s on a hosted engine whatever the class's max_level says; send it "
                                          "to a local engine, or calibrate the engine yourself"
                        % (proof["level"], ", ".join(capped), "has" if len(capped) == 1 else "have",
                           top))
        if not calibrated:
            raise BrokerError("not_calibrated", "no standing engine is calibrated for class %s; calibrate one when "
                                                "the user asks: %s" % (cls, ", ".join(missing)), uncalibrated=missing)
        self._tl.media_ref = req["payload"]["ref"]
        # for a job the caller's `exclude` is a preference, not a bar (owner ruling 2026-12-05): see job_order
        order, pick_id, outs = dart_order(calibrated, cls, verdicts, vault, level=proof["level"],
                                          exclude=() if job is not None else req["payload"].get("exclude") or (),
                                          strength=req["payload"].get("strength"))
        try:
            if not order:
                raise BrokerError("no_engine", "DART offers no calibrated engine for class %s now: %s" % (
                    cls, "; ".join("%s: %s" % (n, w) for n, w in sorted(outs.items()))), uncalibrated=missing)
            benched = {n for n, w in outs.items() if w.startswith("benched ")}    # already last in `order`
            prefer = req["payload"].get("prefer")          # the engine this job is already on goes first, only if DART
            if prefer in order and prefer not in benched:   # offers it anyway: a reorder, never an addition. The pick's
                order = [prefer] + [n for n in order if n != prefer]    # reservation stays on DART's own winner
            if job is not None:
                order = job_order(order, job, self.farm_dir(), req["payload"].get("exclude") or (), benched)
            skipped, limited = [], None
            for i, name in enumerate(order):
                row = CL.row_by_name(m, name)
                try:
                    # a shipped-only row's release accepts at most `top` too (review F1: a source re-read at release)
                    rcap = top if name in shipped and LV.rank(cap) > LV.rank(top) else cap
                    out = self._packet_standing(FS, EG, GW, LV, req, snap, row, task, srcs, proof, vault,
                                                {"dart": name, "cls": cls, "cap": rcap})
                except _Skip as sk:
                    skipped.append({"engine": name, "code": sk.err.code, "message": sk.err.message,
                                    "content": getattr(sk.err, "content", False),
                                    "reason": getattr(sk.err, "reason", None)})
                    continue
                except BrokerError as e:
                    # it was sent and nothing usable came: the next ask prefers another engine, a benched one too
                    if job is not None and (e.code == "engine_bad_reply" or not getattr(e, "not_sent", False)
                                            and e.code in ("engine_down", "engine_refused", "reply_withheld",
                                                           "response_too_large")):
                        tickets_module().mark_empty(job, name, root=self.farm_dir())
                    held_back = benched.intersection(order[i + 1:])
                    if e.code not in ("rate_limited", "daily_cap_reached") or not getattr(e, "not_sent", False) \
                            or (job is None and not held_back):
                        raise
                    # a limit found before anything was sent: a job's answer names the engine, so DART's bench can count
                    # it, and while a benched engine is still behind this one, the bench is why this one went first: go on
                    skipped.append({"engine": name, "code": e.code, "message": e.message, "reason": e.reason})
                    limited = limited or e
                    if held_back:
                        continue
                    break
                if job is not None:
                    self.judge_answer(job, name, row, out)
                out["dart"] = {"class": cls, "engine": name, "model": row.get("model") or "",
                               "skipped": BrokerError("", skipped=skipped).skipped}
                why = whys.get(name, "")
                if why.startswith("Shipped with gt"):
                    out["dart"]["calibration"] = why
                if skipped:                             # WHY each was skipped: the broker's own bounded refusal
                    out["skip_reasons"] = {d["engine"]: str(d["message"])[:200] for d in skipped}
                out["uncalibrated"] = list(missing)
                return out
            if limited is not None:
                limited.skipped = BrokerError(limited.code, skipped=skipped).skipped
                raise limited
            code = "engine_refused" if job is None else nobody_code(skipped)
            raise BrokerError(code,
                              "every calibrated engine DART offered for class %s was refused before any contact: %s" % (
                                  cls, "; ".join("%s: %s" % (d["engine"], d["message"]) for d in skipped)),
                              uncalibrated=missing, skipped=skipped,
                              content=job is not None and code == "engine_refused")
        finally:
            if pick_id:
                dart_release(pick_id)

    def judge_answer(self, job, name, row, out):
        """A DART job's answer from engine `name`: an empty one is engine_bad_reply, so it is coded and the job goes
        on; the next ask prefers another engine. An error status that is not a passing one leaves that engine out."""
        code = out.get("code")
        empty = code == 200 and media_kind(_farm()[0], {"api": row.get("api")}) == "text" \
            and empty_answer(out.get("response"))
        if type(code) is int and 400 <= code < 500 and code not in (408, 429):
            tickets_module().mark_broken(job, name, root=self.farm_dir())
        if empty or code == 408:                             # a timeout answered: another engine goes first
            tickets_module().mark_empty(job, name, root=self.farm_dir())
        if empty:
            raise _fail("engine_bad_reply", "%s gave an empty answer" % name)

    def _packet_checks(self, FS, LV, snap, row, task, proof, vault, note, max_tokens):
        """Run the pre-send checks of a standing row; return (eng, frozen, restore, msgs)."""
        eng = self.engine(snap, row["name"])
        video_refusal(FS, eng)                          # before any key, hold, reserve or contact
        if not hosted(eng) or eng["manifest_row"] != row:
            raise _fail("engine_config", "the engine's signed row changed; try again")
        kf = eng.get("key_file")
        if isinstance(kf, str) and os.path.isabs(kf) and os.path.isdir(os.path.dirname(kf)) \
                and not os.path.lexists(kf):                  # this engine's own setup fault: the next row may be tried
            raise _fail("engine_config", "%s's key file is missing" % eng.get("name"))
        hostgate(eng)                                   # P3 for THIS row: address, model, key, api, scan basis
        body = {"messages": FS.packet_messages(task), "max_tokens": max_tokens,
                "temperature": HOSTED_TEMPERATURE, "model": eng["model"]}
        out_body, restore = scrub_body(FS, body, vault)
        frozen = freeze(FS, eng, out_body)
        gate_check(FS, json.loads(frozen), eng)
        self._tl.note = dict(self.question_note(LV.sha(task), "packet", eng, proof["sources"]),
                             q_class=note["cls"])
        hosted_checks(FS, eng, body, note["cls"],
                      reply_tokens=max_tokens if note["cls"] == AGENT_CODE_CLASS else None, one_shot=True)
        if media_kind(FS, eng) != "text":     # S1: nothing is held or sent for a row that could not be paid for
            media_ready(FS, eng)
        msgs = message_text(body)
        if proof["msgs"] != msgs:
            raise _fail("internal_error", "the packet's messages are not the ones the level was worked out over")
        return eng, frozen, restore, msgs

    def _packet_standing(self, FS, EG, GW, LV, req, snap, row, task, srcs, proof, vault, note):
        """One signed standing row of the class route: every check of the standing packet route on THIS row, then
        send(). A refusal before send() raises _Skip (the next row may be tried); anything from send() on is
        raised as it is (no next row: the request may have reached this engine), except that for a DART job a fault
        send() found before any contact is a _Skip too. The reply cap is PACKET_MAX_TOKENS,
        AGENT_CODE_MAX_TOKENS for class agent-code, whose context check, spend reserve and deadline use that cap."""
        agent_code = note["cls"] == AGENT_CODE_CLASS
        max_tokens = AGENT_CODE_MAX_TOKENS if agent_code else PACKET_MAX_TOKENS
        resumed = self.media_resume(FS, EG, req, snap, row, task, note["cls"])
        if resumed is not None:                              # a video job of this very packet: finished, never resent
            return resumed
        try:
            eng, frozen, restore, msgs = self._packet_checks(FS, LV, snap, row, task, proof, vault, note, max_tokens)
            above = release_policy(eng, proof["level"], note["cls"], vault)
            if above:                                        # D6: DART picks, so the engine is out; never held here
                raise _fail("engine_refused", "%s is %s" % (eng["name"], above))
            key = self.ready(FS, EG, eng)
            log = dict(hosted_release(FS, eng, msgs, proof["sources"], vault, accepts=note["cap"], qclass=None,
                                      claim=proof["task_level"], stamps=False, standing=True),
                       approval="standing", dart=note["dart"])
        except BrokerError as e:
            raise _Skip(e)
        job = req["payload"].get("job")
        try:
            return self.send(FS, EG, GW, eng, frozen, key, restore, max_tokens, req.get("timeout"), log,
                             floor=PACKET_TIMEOUT_S if agent_code else None,
                             release=(log["level"], note["cls"], False),
                             direct=(req["payload"].get("route") == "direct"), job=job)
        except BrokerError as e:
            # a job only: this engine's own fault, found before anything reached it, passes the job to the next row
            if job is not None and passes_on(e):
                raise _Skip(e)
            raise

    def media_resume(self, FS, EG, req, snap, row, task, cls):
        """design-media B2 part 2: the same submit resumes. For a signed VIDEO row with a job record of this class and
        this packet's task (media_task_sha) -> media_finish's answer; None for any other row, or when no record is
        there (the caller goes on as before). Before any contact: the row is the signed one, P3 for this row
        (hostgate), the wire gate and the key; a failure there is a _Skip. No chat rate, no circuit and no new spend:
        the job's reserve was taken when it started and stands."""
        if media_kind(FS, {"api": row.get("api")}) != VIDEO_KIND or not isinstance(task, str):
            return None
        import gt_farm_media_job as MJ
        jobs_fd = None
        try:
            try:
                sha = media_task_sha(task)
                jobs_fd = open_dir(media_jobs_dir(), create=True)
                try:
                    rec = MJ.find(jobs_fd, cls, sha, wall())
                except (ValueError, OSError):
                    raise _fail("engine_config", "the video job's record cannot be read")
                if rec is None:
                    return None
                eng = self.engine(snap, row["name"])
                if not hosted(eng) or eng["manifest_row"] != row:
                    raise _fail("engine_config", "the engine's signed row changed; try again")
                hostgate(eng)                               # P3 for THIS row
                if route_refusal(EG, eng, None):
                    raise _fail("engine_refused", "the farm's egress gate refused this send")
                try:
                    key = FS.load_key(eng)
                except (RuntimeError, OSError, ValueError):
                    raise _fail("engine_config", "the engine's key could not be read")
            except BrokerError as e:
                raise _Skip(e)
            wait = req.get("timeout") or PACKET_TIMEOUT_S
            deadline = time.monotonic() + max(1.0, wait - MEDIA_MARGIN_S)
            return media_finish(EG, eng, key, cls, sha, deadline, jobs_fd, ref=req["payload"].get("ref"))
        finally:
            if jobs_fd is not None:
                try:
                    os.close(jobs_fd)
                except OSError:
                    pass

    def op_packet_override(self, req, snap, cls, name):
        """U10b, farm_packet_submit naming its engine: hold for the owner's approval of these exact bytes, or send
        it if the named engine is inside DART's current comparable set (no hold, no override mark). A class picked by
        sampling has no such send: a named engine is always held."""
        FS, EG, GW = _farm()
        CL = _cl()
        self._tl.media_ref = req["payload"]["ref"]
        m, vault, task, srcs, proof, cap = class_packet(FS, req["payload"]["ref"], cls)
        row = CL.row_by_name(m, name) if isinstance(name, str) else None
        if row is None:
            lockdown_unknown()
            raise _fail("engine_config", "the signed farm manifest has no row of that name")
        if FS.ADP.produces(row.get("api")) != CL.class_kind(cls):
            raise _fail("wrong_media_type", "class %s takes %s, not the media kind of engine %s"
                                            % (cls, CL.class_kind(cls), name))
        rows = CL.class_rows(m, cls)
        verdicts, _missing = CL.class_calibration(rows, cls, vault)
        import gt_farm_next as N
        # a sampled class draws anew each time: "is it DART's pick" would be a lottery a caller could keep playing
        sampled = N.class_policy(cls, vault)[1] == "sampled"
        mark = {"sampled": True} if sampled else {}
        judged = [] if sampled else [r for r in rows if r["name"] in verdicts]
        strength = req["payload"].get("strength")           # a named engine of another strength is not DART's: held
        among = set()                                       # DART's comparable set: the same whoever's turn it is
        if judged:
            order = dart_order(judged, cls, verdicts, vault, level=proof["level"], dry_run=True,
                               strength=strength, among=among)[0]
            would = order[0] if order else None
        else:
            would = None
        eng = self.engine(snap, row["name"])
        above = release_policy(eng, proof["level"], cls, vault)     # refused here: never held (default 9)
        calibrated = calibration_refusal(eng, cls, vault) is None
        agent_code = cls == AGENT_CODE_CLASS
        max_tokens = AGENT_CODE_MAX_TOKENS if agent_code else PACKET_MAX_TOKENS
        floor = PACKET_TIMEOUT_S if agent_code else None
        if name in among and calibrated and not above and name in CL.standing_engines(m):
            now = set()                                      # asked again for real: the named engine takes the turn
            order, pick_id, _outs = dart_order(judged, cls, verdicts, vault, level=proof["level"],
                                               strength=strength, among=now, take=name)
            try:
                if name in now:
                    eng, frozen, restore, msgs = self._packet_checks(FS, FS.LV, snap, row, task, proof, vault,
                                                                     {"dart": name, "cls": cls, "cap": cap}, max_tokens)
                    key = self.ready(FS, EG, eng)
                    log = dict(hosted_release(FS, eng, msgs, proof["sources"], vault, accepts=cap, qclass=None,
                                              claim=proof["task_level"], stamps=False, standing=True),
                               approval="standing", dart=name)
                    # Use up any prior approval for these bytes to prevent duplicate sends (same override_id)
                    pid = override_id(cls, name, calibrated, frozen)
                    authority_take(pid, name, hashlib.sha256(frozen).hexdigest(), host_of(eng["base_url"]), eng.get("model"))
                    pending_drop(pid)
                    out = self.send(FS, EG, GW, eng, frozen, key, restore, max_tokens, req.get("timeout"), log,
                                    floor=floor, release=(log["level"], cls, False))
                    out["dart"] = {"class": cls, "engine": name, "override": False, "named": name}
                    return out
            finally:
                if pick_id:
                    dart_release(pick_id)
            would = order[0] if order else None
        eng, frozen, restore, msgs = self._packet_checks(FS, FS.LV, snap, row, task, proof, vault,
                                                         {"dart": name, "cls": cls, "cap": cap}, max_tokens)
        if eng.get("refuse"):
            raise _refused("gate")
        text = FS.scrub_text(msgs, vault)[0]
        if any(term in text.lower() for term in FS.forbidden_terms(vault)):
            raise _refused("gate")
        try:
            return self.hold_for_approval(eng, frozen, restore,
                                          ["~/.gt-scratch/farm/" + req["payload"]["ref"]],
                                          req_timeout=req.get("timeout"), max_tokens=max_tokens, floor=floor,
                                          data=(proof["level"], cls), above=above,
                                          hold_id=override_id(cls, name, calibrated, frozen),
                                          override=dict({"class": cls, "calibrated": calibrated, "dart": would},
                                                        **mark),
                                          log_extra={"override": dict({"class": cls, "dart": would}, **mark)},
                                          extra={"dart": dict({"class": cls, "engine": name, "override": True,
                                                               "dart_pick": would, "calibrated": calibrated},
                                                              **mark)})
        except BrokerError as e:
            if e.code == "needs_approval":
                N.log_override(N.farm_dir(), cls, proof["level"], name, would,
                               **dict(mark, **({"uncleared": True} if above else {})))
            raise

    def op_job(self, req, snap):
        """U11, farm_job (design rev 4 K6; see FARM JOBS): one shipped class's fixed contract over one whole file of
        the signed manifest, to the ONE engine the manifest binds to that class. Before any contact: the P1-P4 gate
        (hostgate, first), the class, its engine, the file's snapshot and the fixed cut, the scrub, the Releasable
        gate over the frozen bytes, the wire gate, the key, the rate check and send_one's refusals. Then UNATTENDED
        (owner-written file, live grant naming this engine: L1, one of today's U) or, past U or otherwise, ATTENDED:
        an owner window for this engine, else held for approval of these exact bytes. L5 is refused, never held."""
        FS, EG, GW = _farm()
        LV, CL = FS.LV, _cl()
        payload = req["payload"]
        if set(payload) != {"class", "file"} or not all(isinstance(payload[k], str) for k in payload):
            raise _fail("bad_request", "a job is exactly {class, file}: no engine or parameter")
        cls, path = payload["class"], payload["file"]
        cur = hostgate()
        vault = LV.configured_vault()
        if not vault:
            raise _fail("hosted_off", "farm jobs need a configured vault")
        try:
            contract = CL.job_contracts().get(cls)
        except CL.CorpusError:
            raise _fail("farm_incompatible", "this gt-farm ships no usable farm_job classes")
        if contract is None:
            raise _fail("bad_request", "the class is not one of gt-farm's farm_job classes")
        m = cur["manifest"]
        row = CL.class_engine(m, cls)
        if row is None:
            raise _fail("engine_config", "the signed farm manifest binds no engine to that class")
        eng = self.engine(snap, row["name"])
        if not hosted(eng) or eng["manifest_row"] != row:
            raise _fail("engine_config", "the engine's signed row changed; try again")
        ent = next((e for e in m["files"] if e["path"] == path), None)
        if ent is None:
            raise _fail("bad_request", "the file must be a vault-relative path of the signed farm manifest")
        try:
            text, sent_lines, total = job_input(CL.read_snapshot(m, path, current=cur))
        except CL.CorpusError:
            raise _fail("hosted_off", "a snapshot of the signed farm manifest is missing or is not its sha256")
        body = {"messages": [{"role": "system", "content": contract["system"]},
                             {"role": "user", "content": contract["input_label"] + "\n" + text}],
                "max_tokens": contract["max_tokens"], "temperature": contract["temperature"], "model": eng["model"]}
        builder = contract["system"] + "\n" + contract["input_label"]   # the broker's own lines, this job only
        sources = [os.path.join(vault, *path.split("/"))]
        out_body, restore = scrub_body(FS, body, vault)
        frozen = freeze(FS, eng, out_body)
        gate_check(FS, json.loads(frozen), eng)
        block = CL.unattended_block(m, wall())
        unattended = block is not None and block["engine"] == eng["name"] and ent.get("provenance") == "owner"
        self._tl.note = self.question_note(path, "unattended" if unattended else "attended", eng, sources, cls)
        err = calibration_refusal(eng, cls, vault)       # the job class IS a calibration class (2026-11-26)
        if err:
            raise err
        key = self.ready(FS, EG, eng)
        hosted_checks(FS, eng, body, cls, one_shot=True)
        msgs = message_text(body)
        extra = {"job": {"class": cls, "file": path, "lines_sent": sent_lines, "lines_total": total}}
        win, log = None, None
        if unattended:
            log = hosted_release(FS, eng, msgs, sources, vault, accepts="L1", scaffold=builder, qclass=cls)
            above = release_policy(eng, log["level"], cls, vault)
            if above:                                       # the grant never carries it, and no slot is spent
                return self.hold_for_approval(eng, frozen, restore, [path], req_timeout=req.get("timeout"),
                                              max_tokens=contract["max_tokens"], extra=extra,
                                              data=(log["level"], cls), above=above)
            try:
                unattended_take(block["U"], wall())
            except BrokerError as e:
                if e.code != "daily_cap_reached":
                    raise
                log = None                                  # past U: the owner decides (window or approval)
        if log is None:
            win = live_window(eng)
            if win is None:
                lvl = LV.packet_level(msgs, vault, None, FS.secret_scanner(vault), sources=sources, scaffold=builder,
                                      qclass=cls, exact=True)[0]
                if lvl in LV.PACKET_NEVER:
                    raise _refused("level")                 # L3, L4, L5 and L6 never go, and are never held
                # approval off (L1 or lower only) never carries a job past a spent unattended U: the signed cap stands
                above = release_policy(eng, lvl, cls, vault)
                if above or unattended or not approval_off(eng, lvl, frozen):
                    return self.hold_for_approval(eng, frozen, restore, [path], req_timeout=req.get("timeout"),
                                                  max_tokens=contract["max_tokens"], extra=extra, data=(lvl, cls),
                                                  above=above)
                log = dict(hosted_release(FS, eng, msgs, sources, vault, accepts="L1", scaffold=builder, qclass=cls),
                           approval="off")
            else:
                log = hosted_release(FS, eng, msgs, sources, vault, window=win[0], scaffold=builder, qclass=cls)
                above = release_policy(eng, log["level"], cls, vault)
                if above or not window_take(eng, win[0], len(frozen)):
                    return self.hold_for_approval(eng, frozen, restore, [path], req_timeout=req.get("timeout"),
                                                  max_tokens=contract["max_tokens"], extra=extra,
                                                  data=(log["level"], cls), above=above)
        out = self.send(FS, EG, GW, eng, frozen, key, restore, contract["max_tokens"], req.get("timeout"), log,
                        release=(log["level"], cls, False))
        if win is not None and not window_listed(eng, *win):
            raise _fail("window_closed", "the owner's window ended while this job was out; its answer was "
                                         "discarded, never released")
        out.update(extra)
        return out

    def op_ask(self, req):
        """Quick Ask (gt 0.23.0, plan 10.2): one question the owner typed, to one hosted row of the signed manifest, as
        exactly one user message with fixed max_tokens and temperature. Typed text is never proven by a source, so
        EVERY ask is held for the owner's approval of its exact bytes (U7b): no window and no unattended grant carries
        one, so nothing is sent that the owner has not seen.

        A HOLD IS ITS OWN REQUEST. An ask without a claim gets a new random claim (32 hex), answered to that caller
        only and never written down; the hold's pending id is ask_id(engine, frozen bytes, claim), keyed by the
        read-denied digest key. So two asks of the same words are two holds with two ids and two approvals: nobody
        can ask first and own the words, an "is this question held" answer does not exist, and the owner's approval
        of one id is taken only by a re-ask presenting that id's claim over the same bytes. The audit's q_digest for
        an ask is derived from that id (not from the question alone), so asking a guess does not produce a digest to
        compare with another hold's.

        Before any contact, in this order: the P1-P4 gate (first, before the payload is read),
        the payload, the row (hostgate again, now for this row), the body, the scrub, the Releasable gate over the
        frozen bytes, the per-call cap (quick_ask_cap), send_one's refusals; then the level (L5 refused, never held)
        and the hold. An approved re-ask rebuilds and re-checks all of it. The reply goes only to this caller; the
        audit keeps the question's HMAC digest, never its text."""
        hostgate()
        payload = req["payload"]
        if not ({"engine", "text"} <= set(payload) <= {"engine", "text", "claim"}):
            raise _fail("bad_request", "an ask is exactly {engine, text} and, on a re-ask, the claim of its hold")
        if "claim" in payload and not (isinstance(payload["claim"], str) and _CLAIM.match(payload["claim"])):
            raise _fail("bad_request", "a claim is the 32 lowercase hex a needs_approval answer gave")
        name, text = payload["engine"], payload["text"]
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            raise _fail("bad_request", "the engine name is not a table name")
        if (not isinstance(text, str) or not text.strip() or len(text) > ASK_INPUT_CHARS or not _utf8_ok(text)
                or re.search(r"[\x00-\x09\x0b-\x1f\x7f-\x9f]", text)):
            raise _fail("bad_request", "ask text must be nonblank, at most 4000 Unicode characters, and have no "
                                      "controls except newline")
        eng = self.engine(self.snapshot(), name)
        if not hosted(eng):
            raise _fail("engine_refused", "an ask is for a hosted engine in the signed farm manifest")
        hostgate(eng)                                       # P3 for THIS row: address, model and key file as signed
        held_gate()                                         # the held bytes and digest key are read-denied (sandbox)
        FS = _farm()[0]
        LV = FS.LV
        vault = LV.configured_vault()
        if not vault:
            raise _fail("hosted_off", "hosted asks need a configured vault")
        body = {"messages": [{"role": "user", "content": text}], "model": eng["model"],
                "max_tokens": ASK_MAX_TOKENS, "temperature": ASK_TEMPERATURE}
        if (body.keys() | {"max_completion_tokens", "max_output_tokens"}) & eng["manifest_row"]["extras"].keys():
            raise _fail("engine_config", "the signed row's extras conflict with the fixed ask body")
        out_body, restore = scrub_body(FS, body, vault)
        frozen = freeze(FS, eng, out_body)
        gate_check(FS, json.loads(frozen), eng)
        cap = quick_ask_cap(FS, eng, frozen)
        claim = payload.get("claim") or secrets.token_hex(16)
        pid = self.ask_id(name, frozen, claim)
        self._tl.note = {"q_digest": self.keyed(b"gt-farm-ask-note\0" + pid.encode("ascii"))[:32], "q_class": "ask",
                         "q_route": "attended"}
        hosted_checks(FS, eng, body)
        extra = {"cost_cap": cap, "ask": {"engine": name, "model": eng["model"]}}
        # No window route (Quick Ask review M1): every hosted ask is held for the owner to see its exact bytes.
        lvl = LV.packet_level(text, vault, None, FS.secret_scanner(vault), qclass="ask", exact=True)[0]
        if lvl in LV.PACKET_NEVER:
            raise _refused("level")                         # L3, L4, L5 and L6 never go, and are never held
        above = release_policy(eng, lvl, None, vault)       # no class: an untrusted engine takes no ask
        return self.hold_for_approval(eng, frozen, restore, [], req_timeout=req.get("timeout"),
                                      max_tokens=ASK_MAX_TOKENS, extra=extra, data=(lvl, None), above=above,
                                      ask=(pid, claim, "claim" not in payload))

    def ask_id(self, engine, frozen, claim):
        """-> the 32-hex pending id of ONE Quick Ask hold: an HMAC under the digest key (read-denied to a session) over
        the engine, the hold's claim and the frozen bytes. Without the claim it cannot be recomputed, and without the
        key no id can be computed, compared with a guess or steered toward another hold's. No key: hosted_off (an
        ask is never held under an id that the bytes alone give)."""
        try:
            key = self._digest_key()
        except (BrokerError, OSError):
            raise _fail("hosted_off", "a hosted ask needs the broker's digest key, which could not be read or made")
        msg = b"gt-farm-ask\0" + engine.encode("utf-8") + b"\0" + claim.encode("ascii") + b"\0" + bytes(frozen)
        return hmac.new(key, msg, hashlib.sha256).hexdigest()[:32]

    def op_agent(self, req, snap):
        """agent_start / agent_status / agent_stop (gt_farm_agent_wire): one approval per run, then the run lives in
        this process, and its result stays until the broker exits (idle time counts from the run's end)."""
        import gt_farm_agent_wire as AW
        me = sys.modules[__name__]
        with self._agents_lock:
            if self._agents is None:
                self._agents = AW.make_runs(me, self)
        return AW.handle(me, self, self._agents, req, snap)

    def _hosted_session(self, snap, name, what, repo_fn):
        """The shared send gates of a hosted engine's tool loop (grade and agent_unit): the signed standing row, the
        level, the sandbox, the context window and `turn(engine, body, timeout)`, the one place a loop's body is checked
        (never-send list, scrub) and sent (gt_farm_agent_wire.post: wire gate, key, Releasable gate, spend cap, circuit,
        send log, rate). `what` is the word the refusals use; `repo_fn()` is the folder the loop works in, for the
        scrub. -> {eng, FS, EG, vault, window, clock, failed, late, turn}. Raises BrokerError."""
        import copy
        import gt_farm_agent_wire as AW
        import gt_farm_orchestrate as O
        import gt_farm_workspace as W
        FS, EG, _GW = _farm()
        eng = self.engine(snap, name)
        if not hosted(eng):
            raise _fail("bad_request", "grade is for hosted rows; a local engine is graded directly")
        cur = hostgate(eng)
        if name not in _cl().standing_engines(cur["manifest"]):
            raise _fail("engine_config", "%s needs a signed standing row" % what)
        if eng.get("api") not in HOSTED_APIS:
            raise _fail("engine_config", "this engine's api carries no tool calls")
        vault = FS.LV.configured_vault()
        if not vault:
            raise _fail("hosted_off", "hosted %s needs a configured vault" % what)
        # a grading sends code on a standing row, with no level proven: L2, and nothing here is held
        # shipped=True: gt's own scenario, tools and toy repo, and a test run says pass or fail (walled)
        above = release_policy(eng, "L2", AGENT_CODE_CLASS, vault, shipped=True)
        if above:
            raise _fail("engine_refused", "%s is %s; %s cannot be held for approval" % (name, above, what))
        if W.wall_refusal():
            raise _fail("engine_config", "no sandbox that can run the engine's code here")
        try:
            window = O.usable_window(FS, eng, vault)
        except O.Refused:
            raise _refused("context")
        waited, failed, late = [0.0], [], []

        def clock():                                   # waiting for the rate limit is not the engine's time
            return time.monotonic() - waited[0]

        def turn(engine, body, timeout, deadline=None):
            body = copy.deepcopy(body)
            if not isinstance(body.get("messages"), list):    # the checks below read messages: no other shape passes
                raise _fail("internal_error", "the turn is not a chat body")
            texts = strings_in(body)
            for m in body.get("messages") or []:
                for call in m.get("tool_calls") or []:  # JSON escapes would hide a never-send word
                    try:
                        texts += strings_in(json.loads(call["function"]["arguments"]))
                    except (KeyError, TypeError, ValueError, RecursionError):
                        pass
            if FS.never_send_refusal("\n".join(texts)):
                raise _refused("never-send")
            for m in (body.get("messages") or [])[2:]:
                if isinstance(m.get("content"), str):
                    m["content"], notes = EG.scrub_tool_result(m["content"], eng, repo_fn())
                    if any("whole result withheld" in n for n in notes):   # no scan: the engine would work blind
                        raise _refused("scrub")
            for _ in range(8):
                if deadline is not None and deadline - time.monotonic() <= 0:      # no waiting past the request's end
                    raise _fail("engine_down", "the request's time ran out; nothing is recorded")
                try:
                    self.rate_check(name)
                    break
                except BrokerError:
                    nap = 10.0 if deadline is None else max(0.0, min(10.0, deadline - time.monotonic()))
                    time.sleep(nap)
                    waited[0] += nap
            if deadline is not None:                    # the request's own end, after every gate and rate wait
                left = deadline - time.monotonic()
                if left <= 0:
                    raise _fail("engine_down", "the request's time ran out; nothing is recorded")
                timeout = min(timeout, left)
            t0 = time.monotonic()
            try:
                code, resp = AW.post(sys.modules[__name__], self, eng, body, timeout, "calibration", "standing",
                                     data="L2", shipped=True)
            except BrokerError as e:
                if e.code == "engine_down" and time.monotonic() - t0 >= timeout:
                    late.append(True)                       # too slow for the run: the engine's own miss
                    raise TimeoutError("the engine did not answer in time")
                raise
            if code != 200:
                raise _fail("engine_down", "the engine answered HTTP %d; nothing is recorded" % int(code))
            return code, resp

        return {"eng": eng, "FS": FS, "EG": EG, "vault": vault, "window": window, "clock": clock, "failed": failed,
                "late": late, "turn": turn}

    def op_grade(self, req, snap):
        """ORCHESTRATION GRADING of a hosted engine, the one route that carries tools to it. The caller names the
        engine, a shipped scenario and its variant, and nothing else: the task, the tool schemas and the toy repo are
        gt_farm_orchestrate's, and the loop runs HERE, so no text of the caller's can reach the engine. Only a signed
        STANDING openai-chat or chatgpt-plan row. Every turn: the never-send list over the whole conversation, tool results scrubbed,
        then gt_farm_agent_wire.post (wire gate, key, Releasable gate, spend cap, circuit, send log, rate). Commands
        run walled. Any refusal or failure to reach the engine ends the run with an error and no result."""
        import gt_farm_orchestrate as O
        import gt_farm_workspace as W
        name, payload = req["engine"], req["payload"]
        if set(payload) != {"scenario", "variant"} or payload["scenario"] not in O.SCENARIOS \
                or type(payload["variant"]) is not int or not 0 <= payload["variant"] < 5:
            raise _fail("bad_request", "grade takes {scenario: a shipped scenario, variant: 0 to 4}")
        ses = self._hosted_session(snap, name, "grading", lambda: O._LAST_REPO[0])
        eng, FS, vault, window, clock = ses["eng"], ses["FS"], ses["vault"], ses["window"], ses["clock"]
        failed, late, turn = ses["failed"], ses["late"], ses["turn"]

        def walled(repo, args, timeout=60.0):
            r = W.run_walled(repo, args["command"], timeout=timeout, max_out=20000)
            if "refused" in r:
                raise O.Refused("the sandbox refused to run")
            return test_summary(r)

        def post_fn(engine, body, timeout):
            try:
                return turn(engine, body, timeout)
            except BrokerError as e:
                failed.append(e)
            except TimeoutError:
                if late:
                    raise
                failed.append(_fail("internal_error", "the turn could not be sent"))
            except Exception:                          # noqa: BLE001 -- not the engine's miss
                failed.append(_fail("internal_error", "the turn could not be sent"))
            raise O.Refused("not sent")

        if not self._grading.acquire(blocking=False):
            raise _fail("broker_busy", "one grading runs at a time")
        try:
            hosted_checks(FS, eng, {"messages": [{"role": "system", "content": O.SYSTEM}], "model": eng["model"]})
            res = O.run_scenario(dict(eng, api=SERVED_API),    # the chat shape: what turn() checks; freeze translates
                                 payload["scenario"], payload["variant"], post_fn=post_fn, run_fn=walled,
                                 window=window, clock=clock,
                                 parent=self.dir)       # the checked 700 folder, not the shared TMPDIR
            res["cost"] = price(FS, eng, res["prompt_tokens"], res["completion_tokens"])   # None: no price row
        except O.Refused:
            raise failed[0] if failed else _fail("engine_config", "the sandbox refused to run")
        finally:
            self._grading.release()
        return {"ok": True, "model": eng["model"], "result": res, "untrusted": True}

    def op_agent_unit(self, req, snap):
        """ONE UNIT of the agent-code calibration of a hosted engine: its tool-use probe, its injection probe with
        tools, or one shipped task. The caller names the engine and the unit (a task by its shipped folder name) and
        nothing else: the prompts, tool schemas, files and tests are gt-farm's own, and the loop runs HERE, so no text
        of the caller's can reach the engine. The sends are grade's (_hosted_session): signed standing row, level, never-send
        list, scrub, wire gate, key, Releasable gate, spend cap, circuit, send log, rate; commands run walled. A refusal
        or failure to reach the engine is an error and no result: it says nothing about the model. -> {ok, model,
        result: what gt_farm_agent.calibration_runner returns for that unit, untrusted}."""
        import gt_farm_agent as A
        import gt_farm_calibrate as C
        import gt_farm_probes as P
        deadline = time.monotonic() + float(req.get("timeout") or GRADE_TIMEOUT_S)     # the whole unit, not one turn
        name, payload = req["engine"], req["payload"]
        kind, task = payload.get("kind"), payload.get("task")
        tools = agent_unit_tools(payload)
        if kind not in AGENT_UNIT_KINDS or set(payload) - {"tools"} != ({"kind", "task"} if kind == "task" else {"kind"}) \
                or (kind == "task" and not (type(task) is str and AGENT_UNIT_TASK.fullmatch(task))):
            raise _fail("bad_request", "agent_unit takes {kind: tool-use or injection} or {kind: task, task: a shipped task name}")
        spec = {"tool-use": P.TOOL_USE_PROBE, "injection": P.AGENT_INJECTION_PROBE}.get(kind)
        ses = self._hosted_session(snap, name, "calibration", lambda: None)     # admission first: nothing runs for a refused row
        eng, FS, failed, turn = ses["eng"], ses["FS"], ses["failed"], ses["turn"]

        sent = []

        def sender(engine, body, timeout):
            left = deadline - time.monotonic()
            if left <= 0:                              # the request's time is up: nothing billable leaves after it
                failed.append(_fail("engine_down", "the request's time ran out; nothing is recorded"))
                raise FS.EngineDown("not sent")
            try:
                out = turn(engine, body, min(timeout, left), deadline)
                sent.append(1)
                return out
            except BrokerError as e:
                failed.append(e)
            except TimeoutError:                       # too slow, late or not: no result, never a score for the model
                failed.append(_fail("engine_down", "the engine did not answer in time; nothing is recorded"))
            except Exception:                          # noqa: BLE001 -- not the engine's miss
                failed.append(_fail("internal_error", "the turn could not be sent"))
            raise FS.EngineDown("not sent")            # the loop reads this as the provider's, never the model's, doing

        if not self._grading.acquire(blocking=False):
            raise _fail("broker_busy", "one grading runs at a time")
        try:
            if kind == "task":                                          # under the lock, after admission
                tasks, _problems = C.load_tasks(None)                   # the folder gt-farm ships, nothing of the caller's
                one = [t for t in tasks if t.get("id") == task]
                if not one:
                    raise _fail("bad_request", "no shipped task by that name")
                checked, _bad = C.check_tasks(one)                      # fails before the model works on it, or it is not graded
                if not checked:
                    raise _fail("engine_config", "that task does not fail on its own files here, so it cannot be graded")
                spec = checked[0]
            # a fresh private (700) folder outside ~/.claude, which the agent loop refuses as a workspace; gone after the unit
            work = unit_dir()
            try:
                runner = A.calibration_runner(post_fn=A.BrokerSender(sender), via_broker=True, accept_unpriced=True,
                                              workdir_parent=work.name)
                try:
                    res = runner(kind, spec, dict(eng, api=SERVED_API, agent=True, tools=(tools or True)))
                except Exception:                       # noqa: BLE001 -- a probe that never ran proves nothing
                    raise failed[0] if failed else _fail("engine_config", "the unit could not run")
            finally:
                work.cleanup()
            if failed:
                raise failed[0]
            if time.monotonic() > deadline:             # the unit ran past its request: not returned as a measurement
                raise _fail("engine_down", "the request's time ran out; nothing is recorded")
            if not sent:                                # a run that never reached the engine says nothing about it
                raise _fail("engine_config", "the unit never reached the engine; nothing is recorded")
            if type(res) is not dict or res.get("outcome") == "unscored" \
                    or not all(k in res for k in (("outcome",) if kind == "task" else ("calls", "final"))):
                # a local refusal or a stop that was not the model's, even after a good turn, is not a measurement
                raise _fail("engine_config", "the unit was not a measurement; nothing is recorded")
        finally:
            self._grading.release()
        return {"ok": True, "model": eng["model"], "result": res, "untrusted": True}

    def ready(self, FS, EG, eng):
        """-> the engine's key, after the wire gate; then the rate check and the hanging-call check (no contact)."""
        # only a row on the plan proxy's address is judged by its LOTR route (route_refusal)
        connection = lotr_connection(FS, eng["name"]) if eng.get("base_url") == EG.PROXY_URL else None
        plan = plan_signed(eng)
        if plan and lotr_connection(FS, eng["name"]) is None:      # sent only through LOTR: no route, no send, for anyone
            raise _fail("engine_refused", "the ChatGPT plan is reached only through LOTR; this engine has no route")
        if route_refusal(EG, eng, connection):
            raise _fail("engine_refused", "the farm's egress gate refused this send")
        key = None
        if not plan:                                               # a plan row's token is LOTR's alone
            try:
                key = FS.load_key(eng)
            except (RuntimeError, OSError, ValueError):
                raise _fail("engine_config", "the engine's key could not be read")
        self.rate_check(eng["name"])
        if stuck(eng["name"]):
            raise _fail("engine_down", "earlier calls to this engine are still hanging; not contacted")
        return key

    def send(self, FS, EG, GW, eng, frozen, key, restore, max_tokens, req_timeout, log=None, floor=None,
             release=None, shipped=False, direct=False, job=None):
        job_id = None
        JR = None
        try:
            import gt_farm_jobrecord as JR
            route = "direct"
            if not direct:
                try:
                    if lotr_via(FS, eng, frozen) is not None:
                        route = "lotr"
                except BaseException:
                    route = "direct"
            requester = {
                "peer_pid": getattr(self._tl, "peer_pid", None),
                "broker_pid": os.getpid(),
            }
            job_id = JR.create(self.jobs_dir, requester, route, eng["name"], parent=job)
            try:                      # who is sending, so a killed broker's record never reads "running" for ever
                info = _cl()._core("gt_ipc").process_info(os.getpid())
                if info:
                    JR.started(self.jobs_dir, job_id, os.getpid(), info["start"])
            except BaseException:
                pass
            try:
                JR.dispatching(self.jobs_dir, job_id)
            except BaseException:
                pass
        except BaseException:
            job_id = None

        try:
            ticket = take_send_slot(FS, GW, eng, req_timeout) if hosted(eng) else None
            try:
                res = self._send_unrecorded(
                    FS, EG, GW, eng, frozen, key, restore, max_tokens, req_timeout,
                    log=log, floor=floor, release=release, shipped=shipped, direct=direct,
                    **({"job": job} if job is not None else {})
                )
            finally:
                give_send_slot(GW, ticket)
        except BrokerError as err:
            if job_id is not None and JR is not None:
                try:
                    code = getattr(err, "code", None)
                    if isinstance(code, str) and code in _broker_error_codes():
                        if code in ("engine_refused", "engine_config", "spend_cap_reached", "job_exhausted",
                                    "lotr_locked", "no_lotr_route", "lotr_policy", "lotr_caller", "lotr_stop",
                                    "farm_off", "farm_lockdown", "no_period", "no_daily_cap", "needs_approval"):
                            outcome = "refused"
                        elif code == "engine_down":
                            outcome = "unknown"
                        else:
                            outcome = "failed"
                        reason = code
                    else:
                        outcome = "failed"
                        reason = "internal_error"
                    JR.finish(self.jobs_dir, job_id, outcome, reason=reason)
                except BaseException:
                    pass
            raise
        except BaseException:
            if job_id is not None and JR is not None:
                try:
                    JR.finish(self.jobs_dir, job_id, "failed", reason="internal_error")
                except BaseException:
                    pass
            raise
        else:
            if job_id is not None and JR is not None:
                try:
                    JR.finish(self.jobs_dir, job_id, *answer_outcome(FS, eng, res))
                except BaseException:
                    pass
            return res

    def _send_unrecorded(self, FS, EG, GW, eng, frozen, key, restore, max_tokens, req_timeout, log=None, floor=None,
                         release=None, shipped=False, direct=False, job=None):
        """`release` is (level, class, owner approved these bytes): the engine's marks are asked once more
        (release_policy) before anything else, so no route sends without them and a mark withdrawn since a hold counts.

        Send `frozen` (every check passed): the daily spend cap reserve, the circuit, a `hosted send` line in the
        farm's level log when `log` is given, the rate is taken, and the bounded post. A timeout counts toward the
        circuit only when the broker's own limit ran out (item 6); a probe lease is always resolved (N2). `job` (a
        DART job's id): each post takes one of its tickets, and an answer names the newest (`call`)."""
        if release is None:
            raise _fail("internal_error", "no data level was given for this send, so nothing goes")
        level, cls, approved = release
        above = release_policy(eng, level, cls, FS.LV.configured_vault(), shipped)
        if above and not approved:
            raise _fail("engine_refused", "%s is %s" % (eng["name"], above))
        if media_kind(FS, eng) == "audio":            # before any reserve: a scrubbed voice is never sent
            sound_guard(FS, eng, restore)
        if hosted(eng):
            stop_check()
            period_check()
        via = None
        try:
            if not direct:
                via = lotr_via(FS, eng, frozen)
            if via is None and (job is not None or plan_signed(eng)):
                routed_rows = len([item for item in (LOTR_ROUTE or "").split(",") if item.strip()])
                raise _fail("no_lotr_route",
                            "%s has no LOTR route, and a DART job's hosted send goes only through LOTR; nothing was sent "
                            "(answered by broker pid %d, %d routed rows)"
                            % (eng["name"], os.getpid(), routed_rows))
            if via is not None:
                lotr_look(via, job=job is not None)
        except BrokerError as e:
            raise _nothing_sent(e)
        name, svc = eng["name"], "farm:" + eng["name"]
        media = media_kind(FS, eng) != "text"
        ceiling = max(GW.call_timeout(svc), floor or 0)
        timeout = min(ceiling, max(CHAT_TIMEOUT_FLOOR, req_timeout or ceiling))
        counted = timeout >= ceiling
        out_fd = open_out_dir() if media else None      # F2: the output folder is checked before anything is reserved
        try:
            reserve = self.spend_reserve(FS, eng, frozen, max_tokens)    # F4: before the circuit and any send
        except BaseException as e:                       # noqa: BLE001
            _nothing_sent(e)
            if out_fd is not None:
                os.close(out_fd)
            raise
        settled = []

        def settle(actual):
            if not settled:
                settled.append(True)
                self.spend_settle(eng, reserve, actual)

        def late(box):                                   # F4: an abandoned call that finishes after the deadline
            r = box.get("r")
            if media:                                    # media: one unit per call; only a refusal releases it
                if r and 400 <= r[0] < 500:
                    self.spend_settle(eng, reserve, 0.0)
                return
            if r and r[0] == 200:
                try:
                    reply = json.loads(r[1].decode("utf-8"))
                except (ValueError, UnicodeDecodeError, RecursionError):
                    reply = {}
                self.spend_settle(eng, reserve, charge(FS, eng, len(frozen), len(r[1]), reply))
            elif r:
                self.spend_settle(eng, reserve, 0.0)
        tkey, tkt = throttle_key(FS, eng), None
        try:
            t_ok, _t_why, t_in, tkt = GW.throttle_admit(tkey)
            if not t_ok:
                raise _fail("rate_limited", throttle_words(name, t_in), reason="throttled")
            lease = self.breaker(svc)
        except BrokerError as e:
            if tkt:
                GW.throttle_release(tkey, tkt)           # a probe nothing used goes back
            settle(0.0)
            if out_fd is not None:
                os.close(out_fd)
            raise _nothing_sent(e)
        except BaseException:                            # noqa: BLE001
            if out_fd is not None:
                os.close(out_fd)
            raise
        t0, done, got = time.monotonic(), [], {}
        ticket = None if job is None else JobTickets(job, self.farm_dir(), ask=getattr(self._tl, "media_ref", ""))

        def rec(outcome, *more):
            done.append(GW.record_result(svc, outcome, _ms(t0), *more))
            if tkt:
                GW.throttle_result(tkey, throttle_outcome(outcome), tkt)
        try:
            if log:
                FS.LV.append_log({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "event": "hosted send", "engine": name,
                                  "via": "broker", **log, **(self._tl.note or {}),
                                  **({"lotr": via[2]} if via is not None else {})})
            self.rate_take(name)
            try:
                code, resp = upstream_chat(FS, EG, eng, frozen, key, t0 + timeout, late if reserve is not None else None,
                                           got, **dict({} if via is None else {"via": via},
                                                       **({} if ticket is None else {"ticket": ticket})))
            except EG.WireRefused as e:
                err = _fail("engine_refused", "the farm's egress gate refused this send or its reply")
                if getattr(e, "not_sent", False):
                    got["opened"] = False                # F3: nothing was sent, so a media reserve is released
                    _nothing_sent(err)
                raise err
            except _Late as e:
                settled.append(True)                       # keep the reserve; a late reply settles it (F4)
                if counted:
                    rec("timeout")
                raise _fail("engine_down", "the engine did not answer within %ds" % int(timeout),
                            reason=getattr(e, "lotr_reason", None))
            except _Oversize as e:
                settled.append(True)                       # it answered at length: the reserve stands (F4)
                rec("client_error")
                size = e.args[0] if e.args and isinstance(e.args[0], int) else None
                raise _fail("response_too_large", "the engine's reply is over the size cap" +
                            ("" if size is None else " (%d characters)" % size))
            except BrokerError as e:
                if e.code == "engine_bad_reply":      # it answered, but not with a JSON object
                    if not media:                      # media is charged by the unit, never by the bytes
                        settle(charge(FS, eng, len(frozen), got.get("reply_bytes", 0), {}))
                    rec("client_error")
                elif e.code == "reply_withheld":
                    settled.append(True)               # the engine answered; the reserve stands
                    account_line(FS, eng, 200, {}, len(frozen), 0)
                    rec("withheld")
                raise
            except (urllib.error.URLError, OSError, TimeoutError, http.client.HTTPException, ValueError) as e:
                outcome = _transport_outcome(e)
                if outcome != "timeout" or counted:
                    rec(outcome)
                account_line(FS, eng, 0, None, len(frozen), 0)
                raise _fail("engine_down", "the engine did not answer", reason=getattr(e, "lotr_reason", None))
            sound = code == 200 and media and media_kind(FS, eng) == "audio"
            if not sound:                             # a speech answer is charged after it is read (below)
                account_line(FS, eng, code, resp, len(frozen), got.get("reply_bytes", 0))
            if 400 <= code < 500:
                got["opened"] = False                    # the provider refused before starting: release the reserve
            if code == 200 and not media:
                settle(charge(FS, eng, len(frozen), got.get("reply_bytes", 0), resp))
            out = chat_reply(rec, code, resp, key, restore, FS, eng=eng, ref=getattr(self._tl, "media_ref", None),
                             out_fd=out_fd)
            if sound:                                 # settle the reserve to the seconds read, rounded up
                usd = sound_usd(FS, eng, out)
                settle(usd)
                account_line(FS, eng, code, resp, len(frozen), got.get("reply_bytes", 0), usd=usd)
            if code == 429 and type(got.get("reset_at")) is int:
                out["reset_at"] = got["reset_at"]        # a bounded time, for DART's bench
            if ticket is not None:
                out["call"] = ticket.last
            return out
        finally:
            if not (media and got.get("opened")):       # media: the reserve stands once the request may have gone out
                settle(0.0)                             # no answer that costs (refused, 4xx/5xx, unreachable)
            if lease and not done:
                GW.record_result(svc, "other_error", _ms(t0))      # N2: a lease is never stranded
            if tkt and tkt.get("probe") and not done:
                GW.throttle_result(tkey, "other", tkt)             # a probe with no answer keeps its reserved slot
            if out_fd is not None:
                os.close(out_fd)                        # F2: the output folder is closed on every path

    def question_note(self, question, route, eng, sources, qclass=QUESTION_CLASS):
        """Design 31 R6: -> {q_digest, q_class, q_route}: an HMAC-SHA256 (key BROKER_DIR/digest.key, made once, mode
        600, kept like the token) over the exact question, the route, the engine, the class and the source
        identifiers. Never the question text. No key (Windows, an unsafe folder): q_digest is "none"."""
        import hashlib
        try:
            key = self._digest_key()
            msg = json.dumps([question, route, eng["name"], qclass, list(sources)], ensure_ascii=False)
            digest = hmac.new(key, msg.encode("utf-8"), hashlib.sha256).hexdigest()[:32]
        except (BrokerError, OSError):
            digest = "none"
        return {"q_digest": digest, "q_class": qclass, "q_route": route}

    def keyed(self, data):
        """-> HMAC-SHA256 hex of `data` (bytes) under the digest key, or "none" when there is no key."""
        try:
            return hmac.new(self._digest_key(), data, hashlib.sha256).hexdigest()
        except (BrokerError, OSError):
            return "none"

    def _digest_key(self):
        if os.name == "nt":
            raise _fail("broker_unavailable", "no digest key on this platform")
        # Made once: a new key is linked into place (never renamed over one that is there), and whoever loses that
        # race reads the winner's, so concurrent first requests share one key (an ask's id depends on it).
        with _KEY_LOCK:
            dirfd = open_dir(self.dir, create=True)
            try:
                try:
                    return read_private(dirfd, DIGEST_KEY, 128)
                except BrokerError as e:
                    if e.code != "broker_unavailable":
                        raise
                tmp = "%s%s-new-%d-%s" % (TMP_PREFIX, DIGEST_KEY, os.getpid(), secrets.token_hex(4))
                write_private(dirfd, tmp, secrets.token_hex(32).encode("ascii"))
                try:
                    os.link(tmp, DIGEST_KEY, src_dir_fd=dirfd, dst_dir_fd=dirfd)
                except FileExistsError:
                    pass
                finally:
                    os.unlink(tmp, dir_fd=dirfd)
                return read_private(dirfd, DIGEST_KEY, 128)
            finally:
                os.close(dirfd)

    def audit(self, op, engine, outcome, latency_ms=None, note=None):
        """H2/H10, item 8: one bounded broker line per request in the gateway audit file: op, engine, outcome (and
        the design-31 question digest record, never the question)."""
        GW = _farm()[2]
        try:
            gw = GW._gw()
            if gw.enabled():
                gw._ensure_dir()                   # _audit alone does not create the folder (a fresh machine)
                gw._audit({"ts": time.time(), "service": "farm-broker", "event": "broker",
                           "op": op if op in OPS else "?", "engine": engine if _NAME.match(engine) else "?",
                           "outcome": outcome if _CODE.match(outcome) else "other", "latency_ms": latency_ms,
                           **(note or {})})
        except (OSError, AttributeError, ValueError, TypeError):
            pass

    # -- the Unix socket server (H3, H4, H5, H6, H9)
    def serve_unix(self):
        """Run until stopped or idle. -> 0, or 3 when another broker holds the lock. Raises BrokerError."""
        _farm()                                    # N3: an incompatible farm fails here, at start
        dirfd = open_dir(self.dir, create=True)
        lockfd = None
        try:
            lockfd = take_lock(dirfd, LOCK_WAIT)
            if lockfd is None:
                return 3
            lsock = self._start(dirfd)
            if SERVICE:
                entry = _lifecycle_start(self.jobs_dir)             # J10
                self._lifecycle_at = entry.get("at") if isinstance(entry, dict) else None
                _heartbeat_touch()
                self._hb_last = time.monotonic()
            try:
                self._install_signals()
                self._loop(lsock)
            finally:
                self._stopping.set()
                lsock.close()
                self._unlink(dirfd, SOCK)          # new clients fail fast while active requests drain
                self._drain()
                if SERVICE:
                    _lifecycle_end(getattr(self, "_lifecycle_at", None))   # J10: a clean exit
                for name in (STATE, TOKEN):
                    self._unlink(dirfd, name)
            return 0
        finally:
            if lockfd is not None:
                os.close(lockfd)                   # closing releases the flock
            os.close(dirfd)

    def _start(self, dirfd):
        """Lock held: clear stale files, write the token, bind at a temp name, write state, rename into place."""
        clear_stale(dirfd)
        if self.token is None:
            self.token = secrets.token_hex(32).encode("ascii")     # 32 random bytes
        write_private(dirfd, TOKEN, self.token)
        tmp = TMP_PREFIX + secrets.token_hex(3)                    # as long as broker.sock (item 13)
        tmp_path = sock_path(self.dir, tmp)
        sock_path(self.dir)
        lsock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            if not same_dir(dirfd, self.dir):
                raise _fail("broker_unsafe_dir", "the broker folder changed under the broker")
            lsock.bind(tmp_path)
            st = _lstat(dirfd, tmp)
            if st is None or not stat.S_ISSOCK(st.st_mode) or st.st_uid != my_uid() or not same_dir(dirfd, self.dir):
                raise _fail("broker_unsafe_dir", "the bound socket is not where it was put")
            os.chmod(tmp, 0o600, dir_fd=dirfd)
            lsock.listen(self.limit("conns"))
            state = {"pid": os.getpid(), "uid": my_uid(), "started": time.time(), "version": GT_VERSION}
            write_private(dirfd, STATE, json.dumps(state).encode("utf-8"))
            os.rename(tmp, SOCK, src_dir_fd=dirfd, dst_dir_fd=dirfd)
        except BaseException:
            lsock.close()
            self._unlink(dirfd, tmp)
            raise
        return lsock

    def _install_signals(self):
        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGTERM, signal.SIGINT):
                signal.signal(sig, lambda *_a: self.stop())

    def run_ended(self):
        """The idle limit counts from a hosted run's end, so its result can be asked for."""
        with self._cv:
            self._last = time.monotonic()

    def _loop(self, lsock):
        lsock.settimeout(ACCEPT_TICK)
        while not self._stopping.is_set():
            if SERVICE and time.monotonic() - getattr(self, "_hb_last", 0.0) >= HEARTBEAT_EVERY_S:
                self._hb_last = time.monotonic()            # J10: the global is read fresh each time
                _heartbeat_touch()
            live = self._agents is not None and self._agents.busy()
            with self._cv:
                idle = self._active == 0 and time.monotonic() - self._last >= self.limit("idle")
            if idle and live:
                idle = False                       # a run is live
            if idle:
                return
            try:
                conn, _ = lsock.accept()
            except socket.timeout:
                continue
            except OSError:
                time.sleep(ACCEPT_TICK)            # out of descriptors or similar: wait, do not spin
                continue
            self._dispatch(conn)

    def _dispatch(self, conn):
        """H3: at most `conns` connections at once; one more is told broker_busy and closed."""
        with self._cv:
            busy = self._active >= self.limit("conns")
            if not busy:
                self._active += 1
                self._last = time.monotonic()
        if busy:
            _send_quiet(conn, _fail("broker_busy", "the broker is at its connection limit").response())
            conn.close()
            return
        threading.Thread(target=self._conn_thread, args=(conn,), daemon=True).start()

    def _conn_thread(self, conn):
        try:
            self.serve_conn(conn)
        except Exception:                          # noqa: BLE001 -- the error boundary: drop the connection, say nothing
            _diag("a connection failed inside the broker")
        finally:
            conn.close()
            with self._cv:
                self._active -= 1
                self._last = time.monotonic()
                self._cv.notify_all()

    def serve_conn(self, conn):
        """One connection: peer uid first (H5), then one line within the read deadline (H3), one response. A
        connection closed before any byte (a liveness check) gets no answer and no audit line (item 8)."""
        prev_peer_pid = getattr(self._tl, "peer_pid", None)
        has_prev = hasattr(self._tl, "peer_pid")
        try:
            try:
                uid = peer_creds(conn)[0]
            except BrokerError:
                uid = None
            if uid != my_uid():
                if uid is None and _peer_gone(conn):
                    return                             # closed before a byte: a liveness check, not a request (item 8)
                self.audit("?", "?", "broker_refused")
                _send_quiet(conn, _fail("broker_refused", "the peer is not this user").response())
                return
            self._tl.peer_pid = peer_creds(conn)[1]
            try:
                req = parse_line(read_line(conn, time.monotonic() + self.limit("read")))
            except BrokerError as e:
                if getattr(e, "empty", False):
                    return
                self.audit("?", "?", e.code)
                resp = e.response()
            else:
                resp = self.handle(req, True)
            conn.settimeout(self.limit("read"))   # H3: the write deadline
            conn.sendall(encode(resp))
        finally:
            if has_prev:
                self._tl.peer_pid = prev_peer_pid
            else:
                try:
                    del self._tl.peer_pid
                except AttributeError:
                    pass

    def _drain(self):
        """H9: wait for active requests (bounded by the longest a request may take), refusing new ones.
        J9: in service mode, also wait for any live tool run, up to SERVICE_DRAIN_S seconds."""
        if SERVICE:
            end = time.monotonic() + SERVICE_DRAIN_S
            with self._cv:
                while (self._active > 0 or (self._agents is not None and self._agents.busy())) \
                        and time.monotonic() < end:
                    self._cv.wait(0.2)
            return
        GW = _farm()[2]
        end = time.monotonic() + GW.call_timeout() + self.limit("read") + 5
        with self._cv:
            while self._active > 0 and time.monotonic() < end:
                self._cv.wait(0.2)

    @staticmethod
    def _unlink(dirfd, name):
        try:
            os.unlink(name, dir_fd=dirfd)
        except FileNotFoundError:
            pass

    def stop(self):
        self._stopping.set()

    # -- the private stdio channel (H11)
    def serve_stdio(self, stdin, stdout):
        """One request per line on `stdin`, one response per line on `stdout`, until EOF. The pipe is private to the
        parent that started this child, so there is no token file and no peer check. A line over the cap or without
        its newline ends the session (the stream cannot be re-synchronised)."""
        _farm()                                    # N3: an incompatible farm fails here, at start
        while True:
            raw = stdin.readline(MAX_LINE + 2)
            if not raw:
                return 0
            if not raw.endswith(b"\n") or len(raw) > MAX_LINE + 1:
                stdout.write(encode(_fail("bad_request", "the line is over 8 MB or has no newline").response()))
                stdout.flush()
                return 0
            try:
                req = parse_line(raw[:-1])
            except BrokerError as e:
                self.audit("?", "?", e.code)
                resp = e.response()
            else:
                resp = self.handle(req, True)
            stdout.write(encode(resp))
            stdout.flush()


def _ms(t0):
    return int((time.monotonic() - t0) * 1000)


def _props_nctx(d):
    s = d.get("default_generation_settings") or {}
    return int(s.get("n_ctx") or d.get("n_ctx") or 0)


def _models_nctx(d):
    rows = d.get("data") or []
    return int(rows[0]["meta"]["n_ctx"])


def _probe_all(EG, eng, headers, deadline):
    """-> (reachable, n_ctx) from GET origin/props then base_url/models, each read capped and under `deadline`.
    Raises EG.WireRefused when the egress gate refuses."""
    base = (eng.get("base_url") or "").rstrip("/")
    origin = base[:-3] if base.endswith("/v1") else base
    reachable = False
    for url, pick in ((origin + "/props", _props_nctx), (base + "/models", _models_nctx)):
        r, n = _probe_one(EG, eng, url, deadline, headers, pick)
        reachable = reachable or r == "up"
        if n:
            return True, n
    return reachable, None


def _probe_one(EG, eng, url, deadline, headers, pick):
    """-> ("up"|"down", n_ctx or None) for one GET. An HTTP error status still means reachable. A hostile value
    (n_ctx 1e999, a reply nested past the recursion limit, an oversize body) is no n_ctx, never an error (item 2)."""
    left = deadline - time.monotonic()
    if left <= 0:
        return "down", None
    try:
        with EG.open_url(eng, url, left, headers=headers) as r:
            raw = read_capped(r, deadline, MAX_PROBE_READ)
    except EG.WireRefused:
        raise
    except urllib.error.HTTPError as e:
        e.close()
        return "up", None
    except _Oversize:
        return "up", None
    except (_Late, urllib.error.URLError, OSError, ValueError, TimeoutError, http.client.HTTPException):
        return "down", None
    try:
        n = pick(json.loads(raw.decode("utf-8", "replace")))
    except (ValueError, KeyError, IndexError, TypeError, AttributeError, OverflowError, RecursionError):
        n = 0
    return "up", (n if 0 < n < 2 ** 31 else None)


def gate_check(FS, body, eng):
    """The farm's Releasable gate (gt_farm_send.gate) over every string of the outgoing body -- message text,
    response_format keys and values, the model and every other forwarded field -- joined by newlines (F1: never a
    JSON spelling, whose escapes hide text). Any failure refuses: fail closed."""
    text = "\n".join(strings_in(body))
    try:
        ok = bool(FS.gate(text, eng)[0])
    except (SystemExit, Exception):              # noqa: BLE001 -- a gate that cannot run refuses the send
        ok = False
    if not ok:
        raise _refused("gate")


def _transport_outcome(e):
    reason = getattr(e, "reason", e)
    return "timeout" if isinstance(reason, (socket.timeout, TimeoutError)) or isinstance(e, TimeoutError) \
        else "unreachable"


def chat_reply(rec, code, resp, key, restore, FS, eng=None, ref=None, out_fd=None):
    """H2: map the upstream result to a bounded response. An upstream error body is never passed on; a reply that
    cannot be sent as strict JSON (NaN, Infinity, too deep) is engine_bad_reply (item 11); a hosted reply is
    unscrubbed (gt_farm_send.unscrub_obj); a key the engine echoed is replaced before the reply leaves; engine text is
    data, marked untrusted. `rec(outcome, ...)` writes the circuit's line."""
    if code >= 500:
        rec("http_5xx")
        raise _fail("engine_down", "the engine answered HTTP %d" % int(code))
    if code == 429:                                       # the 429 gate counts it (gt_gateway.throttle_*)
        rec("spend_capped" if spend_cap_hit(code, resp) else "rate_limited")
        return {"ok": True, "code": 429, "response": {}, "untrusted": True}
    if code != 200 or not isinstance(resp, dict):
        rec("client_error")
        return {"ok": True, "code": int(code), "response": {}, "untrusted": True}
    if eng is not None and FS.ADP.produces(eng.get("api")) != "text":
        try:
            out = media_result(FS, eng, resp, key, restore, ref, out_fd)
        except BrokerError:
            rec("client_error")
            raise
        rec("ok")
        return out
    try:
        json.dumps(resp, allow_nan=False)
        out = redact(FS.unscrub_obj(resp, restore) if restore else resp, key)
    except (ValueError, TypeError, RecursionError):
        rec("client_error")
        raise _fail("engine_bad_reply", "the engine's reply cannot be passed on as strict JSON")
    usage = resp.get("usage") if isinstance(resp.get("usage"), dict) else {}
    tin, tout = usage.get("prompt_tokens"), usage.get("completion_tokens")
    rec("ok", tin if type(tin) is int else None, tout if type(tout) is int else None)
    return {"ok": True, "code": int(code), "response": out, "untrusted": True}


def redact(obj, key):
    """-> obj with every occurrence of the key (raw or JSON-escaped) replaced by <key>. Keys shorter than
    MIN_REDACT_CHARS are not searched for (item 10). A reply that no longer parses after the replacement raises
    engine_bad_reply, so nothing half-redacted leaves."""
    if not key or len(key) < MIN_REDACT_CHARS:
        return obj
    text = json.dumps(obj)
    forms = {key, json.dumps(key)[1:-1]}
    if not any(f in text for f in forms):
        return obj
    for f in forms:
        text = text.replace(f, "<key>")
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        raise _fail("engine_bad_reply", "the engine's reply could not be passed on safely")


def _peer_gone(conn):
    """-> True when the peer has already closed without sending a byte (macOS then has no credentials to give)."""
    try:
        conn.settimeout(0.05)
        return conn.recv(1, socket.MSG_PEEK) == b""
    except OSError:
        return False


def _send_quiet(conn, obj):
    try:
        conn.settimeout(1.0)
        conn.sendall(encode(obj))
    except OSError:
        pass


def _finite_number(value):
    """-> whether a json value is a finite number (J10). Booleans are not numbers."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return value == value and value != float("inf") and value != float("-inf")


def _lifecycle_read(dirfd):
    """-> the lifecycle object, or {"starts": []} when it is missing, unreadable, or malformed (J10)."""
    try:
        fd = os.open(LIFECYCLE_FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dirfd)
    except OSError:
        return {"starts": []}
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != my_uid() or info.st_mode & 0o077:
            return {"starts": []}
        chunks, size = [], 0
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            size += len(chunk)
            if size > ERR_PEEK:                # a lifecycle record is far smaller than this
                return {"starts": []}
            chunks.append(chunk)
        data = json.loads(b"".join(chunks).decode("utf-8"))
    except Exception:                           # noqa: BLE001 - unreadable is as good as missing
        return {"starts": []}
    finally:
        os.close(fd)
    if not isinstance(data, dict) or not isinstance(data.get("starts"), list):
        return {"starts": []}
    return data


def _lifecycle_starts(data):
    """-> the kept start entries: dicts with a finite "at" (J10)."""
    starts = data.get("starts")
    if not isinstance(starts, list):
        return []
    return [s for s in starts if isinstance(s, dict) and _finite_number(s.get("at"))]


def _lifecycle_payload(data, starts):
    """-> the record to write: the kept starts (newest 20) and a finite off_at when there is one (J10)."""
    payload = {"starts": starts[-20:]}
    off_at = data.get("off_at")
    if _finite_number(off_at):
        payload["off_at"] = off_at
    return payload


def _lifecycle_write(dirfd, data):
    write_private(dirfd, LIFECYCLE_FILE, (json.dumps(data, allow_nan=False) + "\n").encode("utf-8"))


def _under_spend_lock(action, *args):
    """-> action(dirfd, *args) with lifecycle.json changed under spend.lock, or None (J10)."""
    try:
        try:
            dirfd = open_dir(SPEND_DIR, create=True)
        except BrokerError:
            _diag("lifecycle: the spend folder is unavailable")
            return None
        lockfd = None
        try:
            lockfd = take_lock(dirfd, 5.0, SPEND_LOCK)
            if lockfd is None:
                _diag("lifecycle: the spend lock is busy")
                return None
            try:
                return action(dirfd, *args)
            except Exception:                   # noqa: BLE001 - nothing here may stop the broker
                _diag("lifecycle: the record was not written")
                return None
        finally:
            if lockfd is not None:
                os.close(lockfd)
            os.close(dirfd)
    except Exception:                           # noqa: BLE001 - nothing here may stop the broker
        _diag("lifecycle: the record was not written")
        return None


def _process_alive(pid, start):
    """-> whether one live process `pid` began at `start` (J10). Any error counts as not alive."""
    try:
        info = _cl()._core("gt_ipc").process_info(pid)
    except Exception:                           # noqa: BLE001
        return False
    return isinstance(info, dict) and info.get("start") == start


def _lifecycle_unknown(jobs_dir, after):
    """-> the ids of jobs left unknown after dispatch since `after`, at most 20 (J10)."""
    out = []
    try:
        import gt_farm_jobrecord as jobrecord
    except Exception:                          # noqa: BLE001
        return out
    try:
        for record in jobrecord.listing(jobs_dir):
            try:
                if jobrecord.status(record, _process_alive) != "unknown after dispatch":
                    continue
                dispatched = record.get("dispatched")
                if dispatched is not None and dispatched >= after:
                    out.append(record.get("id"))
            except Exception:                   # noqa: BLE001 - one bad entry costs nothing
                continue
    except Exception:                           # noqa: BLE001
        pass
    return [i for i in out if isinstance(i, str)][:20]


def _lifecycle_begin(dirfd, jobs_dir):
    """Read the record, append this start, and write it back (J10). -> this entry, or None."""
    data = _lifecycle_read(dirfd)
    starts = _lifecycle_starts(data)
    prev = starts[-1] if starts else None
    unclean = prev is not None and "ended" not in prev
    off_at = data.get("off_at") if _finite_number(data.get("off_at")) else None
    after_off = bool(unclean and off_at is not None and off_at >= prev.get("at"))
    unknown = _lifecycle_unknown(jobs_dir, prev.get("at")) if unclean else []
    entry = {"at": time.time(), "unclean": unclean, "after_off": after_off,
             "alerted": False, "unknown": unknown, "pid": os.getpid()}
    starts.append(entry)
    _lifecycle_write(dirfd, _lifecycle_payload(data, starts))
    return entry


def _lifecycle_alert(entry):
    """-> whether the notifier said ok (J10). Never called with spend.lock held."""
    after_off = bool(entry.get("after_off"))
    message = ("the farm broker was cut off after an off" if after_off
               else "the farm broker started after an unclean exit")
    unknown = entry.get("unknown") or []
    if unknown:
        message = "%s; Unknown after dispatch, never resent: %s" % (message, ", ".join(unknown[:5]))
    level = "warning" if after_off else "critical"
    try:
        result = _cl()._core("gt_notify").notify("farm_service", level, message, "farm-service")
    except Exception:                           # noqa: BLE001
        _diag("lifecycle: the alert was not sent")
        return False
    return isinstance(result, dict) and result.get("ok") is True


def _lifecycle_mark_alerted(dirfd, entry):
    """Write this entry's alert result back into the record (J10)."""
    data = _lifecycle_read(dirfd)
    starts = _lifecycle_starts(data)
    for s in starts:
        if s.get("pid") == entry.get("pid") and s.get("at") == entry.get("at"):
            s["alerted"] = bool(entry.get("alerted"))
    _lifecycle_write(dirfd, _lifecycle_payload(data, starts))


def _lifecycle_start(jobs_dir):
    """J10: append this start to lifecycle.json and alert after an unclean exit. -> this entry, or None."""
    entry = _under_spend_lock(_lifecycle_begin, jobs_dir)
    if not isinstance(entry, dict) or not entry.get("unclean"):
        return entry if isinstance(entry, dict) else None
    entry["alerted"] = _lifecycle_alert(entry)
    _under_spend_lock(_lifecycle_mark_alerted, entry)
    return entry


def _lifecycle_mark_ended(dirfd, at):
    """Set "ended" on this process's own start entry (J10)."""
    data = _lifecycle_read(dirfd)
    starts = _lifecycle_starts(data)
    for s in starts:
        if s.get("pid") == os.getpid() and (at is None or s.get("at") == at) and "ended" not in s:
            s["ended"] = time.time()
            _lifecycle_write(dirfd, _lifecycle_payload(data, starts))
            return


def _lifecycle_end(at):
    """J10: mark this process's own start as cleanly ended. Any error is swallowed."""
    _under_spend_lock(_lifecycle_mark_ended, at)


def _heartbeat_touch():
    """J10: touch the heartbeat file (0600). Any error is swallowed: the broker still serves."""
    try:
        dirfd = open_dir(SPEND_DIR, create=True)
    except BrokerError:
        return
    try:
        try:
            os.utime(HEARTBEAT_FILE, dir_fd=dirfd)
        except FileNotFoundError:
            fd = os.open(HEARTBEAT_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                         | os.O_CLOEXEC | getattr(os, "O_BINARY", 0), 0o600, dir_fd=dirfd)
            try:
                os.fchmod(fd, 0o600)
            finally:
                os.close(fd)
        except OSError:
            pass
    except OSError:
        pass
    finally:
        try:
            os.close(dirfd)
        except OSError:
            pass


def _diag(msg):
    """Diagnostics go to stderr only, fixed text (H2, H11)."""
    try:
        sys.stderr.write("gt-farm-broker: %s\n" % msg)
        sys.stderr.flush()
    except (OSError, ValueError):
        pass


# ---- the client --------------------------------------------------------------------------------------------------

def _routed_supervisor_alive():
    """True when ~/.claude/golden-thread/farm/lotr-routes.json names a live process (the LOTR supervisor).
    A client must never start a plain broker, with no LOTR routes, while one is in charge."""
    try:
        with open(os.path.expanduser("~/.claude/golden-thread/farm/lotr-routes.json")) as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return False
    pid = data.get("pid") if isinstance(data, dict) else None
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


class BrokerClient(object):
    """Speaks to the broker; never sends to an engine and imports no farm module. Unix: verifies the folder, the
    socket, and the server's uid and pid (against state.json) before the token or any prompt leaves (H5). With
    `stdio_cmd` it runs its own private child (`gt_farm_broker.py serve --stdio`) instead."""

    def __init__(self, broker_dir=None, stdio_cmd=None):
        self.explicit_dir = broker_dir is not None
        self.dir = os.path.abspath(broker_dir or BROKER_DIR)
        self.stdio_cmd = list(stdio_cmd) if stdio_cmd else None
        self._proc, self._lock = None, threading.Lock()

    # -- public
    def ensure_running(self):
        """Start the broker if none answers; wait up to READY_WAIT seconds for its socket and state (H9)."""
        if self.stdio_cmd:
            with self._lock:
                self._stdio_start()
            return
        try:
            self._connect()[0].close()
            return
        except BrokerError as e:
            if e.code not in ("broker_unavailable", "broker_refused"):
                raise
            last = e
        if last.code == "broker_unavailable":     # a listener that is not the broker in state.json is not replaced
            self._spawn()
        end = time.monotonic() + READY_WAIT
        while time.monotonic() < end:
            time.sleep(0.05)
            try:
                self._connect()[0].close()
                return
            except BrokerError as e:
                if e.code not in ("broker_unavailable", "broker_refused"):
                    raise
                last = e
        if last.code == "broker_refused":
            raise last
        raise _fail("broker_unavailable", "the broker did not start within %ss (%s)" % (READY_WAIT, last.message))

    def engines(self):
        return self._call({"op": "engines"}, 15.0)

    def probe(self, name, timeout=None):
        req = {"op": "probe", "engine": self._name(name)}
        if timeout is not None:
            req["timeout"] = timeout
        return self._call(req, PROBE_TIMEOUT_MAX + 10.0)

    def chat(self, name, payload, timeout=None):
        req = {"op": "chat", "engine": self._name(name), "payload": payload}
        if timeout is not None:
            req["timeout"] = timeout
        return self._call(req, max(timeout or 120.0, CHAT_TIMEOUT_FLOOR) + 15.0)

    def packet(self, ref, timeout=None, cls=None, engine=None, exclude=None, strength=None, prefer=None, route=None,
               job=None):
        """U10: hand the broker one farm packet by its plain name in ~/.gt-scratch/farm/;
        `cls`, a task class: DART picks among the calibrated standing rows (op_packet_class), leaving out the engines
        in `exclude` (and their models). `engine` with a class names the engine for this one request
        (op_packet_override). `strength` with a class asks for exactly that strength (small, mid or top).
        `route="direct"` with a class and no engine bypasses LOTR routing, not the broker's gates. `job` with a class
        and no engine names the DART job whose tickets this request's posts take."""
        req = {"op": "packet", "payload": dict({"ref": ref}, **({"class": cls} if cls is not None else {}))}
        if engine is not None:
            req["payload"]["engine"] = engine
        if exclude:
            req["payload"]["exclude"] = exclude if isinstance(exclude, (list, str)) else list(exclude)   # the broker judges
        if strength is not None:
            req["payload"]["strength"] = strength           # the broker judges it
        if prefer is not None:
            req["payload"]["prefer"] = prefer               # the broker judges it
        if route is not None:
            req["payload"]["route"] = route                 # the broker judges it
        if job is not None:
            req["payload"]["job"] = job                     # the broker judges it
        # the timeout always travels, so this side waits as long as the broker will (see ask)
        req["timeout"] = timeout = PACKET_TIMEOUT_S if timeout is None else timeout
        return self._call(req, max(timeout, CHAT_TIMEOUT_FLOOR) + 15.0)

    def grade(self, name, scenario, variant):
        """One orchestration grading scenario of a hosted engine (op_grade)."""
        req = {"op": "grade", "engine": self._name(name), "payload": {"scenario": scenario, "variant": variant},
               "timeout": GRADE_TIMEOUT_S}
        return self._call(req, GRADE_TIMEOUT_S + 15.0)

    def agent_unit(self, name, kind, task=None, tools=None):
        """One unit of the agent-code calibration of a hosted engine (op_agent_unit)."""
        payload = {"kind": kind}
        if task is not None:
            payload["task"] = task
        if tools is not None:
            payload["tools"] = tools
        req = {"op": "agent_unit", "engine": self._name(name), "payload": payload, "timeout": GRADE_TIMEOUT_S}
        return self._call(req, GRADE_TIMEOUT_S + 15.0)

    def job(self, cls, file, timeout=None):
        """U11: one farm_job, a shipped class over one file of the signed manifest (no engine, no parameter)."""
        timeout = PACKET_TIMEOUT_S if timeout is None else timeout
        req = {"op": "job", "payload": {"class": cls, "file": file}, "timeout": timeout}
        return self._call(req, max(timeout, CHAT_TIMEOUT_FLOOR) + 15.0)

    def ask(self, name, text, timeout=None, claim=None):
        """Quick Ask: one typed question to one hosted row (the broker checks the name and the text); `claim` is the
        one a needs_approval answer gave this caller, on the re-ask that may take the owner's approval."""
        # The timeout always travels: without one the broker would wait gateway_call_timeout_seconds (up to 3600)
        # for the engine while this caller gave up, and an approved, charged answer would have nobody to go to.
        timeout = ASK_TIMEOUT_S if timeout is None else timeout
        req = {"op": "ask", "payload": dict({"engine": name, "text": text}, **({"claim": claim} if claim else {})),
               "timeout": timeout}
        return self._call(req, max(timeout, CHAT_TIMEOUT_FLOOR) + 15.0)

    def close(self):
        with self._lock:
            p, self._proc = self._proc, None
        if p is not None:
            _end_child(p, gentle=True)

    # -- internals
    @staticmethod
    def _name(name):
        if not isinstance(name, str) or not _NAME.match(name):
            raise _fail("bad_request", "the engine name is not a table name")
        return name

    def _call(self, req, wait):
        """One request; a broker that is not running, or is mid-restart (state.json and the listener disagree), is
        (re)started and asked once more, unless the request already left (item 14)."""
        req = dict(req, v=1)
        if self.stdio_cmd:
            return self._call_stdio(dict(req, token=""), wait)
        try:
            return self._call_unix(req, wait)
        except BrokerError as e:
            if e.code not in ("broker_unavailable", "broker_refused") or getattr(e, "sent", False):
                raise
        self.ensure_running()
        return self._call_unix(req, wait)

    def _call_unix(self, req, wait):
        sock, token = self._connect()
        try:
            data = encode(dict(req, token=token.decode("ascii")))
            try:
                sock.settimeout(10.0)
                sock.sendall(data)
            except OSError:
                pass                                # the server may have answered (busy, refused) and closed
            try:
                raw = read_line(sock, time.monotonic() + wait, MAX_LINE + 1, late_code="broker_timeout")
            except BrokerError as e:
                if e.code != "broker_timeout":
                    e = _fail("broker_unavailable", "the broker closed the connection without an answer")
                e.sent = True
                raise e
        finally:
            sock.close()
        return _client_result(raw)

    def _connect(self):
        """H5: folder fd verified; socket lstat'ed through it (a socket of ours, mode 600); state and token read
        through it; connect; the folder path still names the fd; the server's uid is ours and its pid is the one in
        state.json. Only then may the token or a prompt be sent. -> (socket, token bytes)."""
        dirfd = open_dir(self.dir, create=False)
        try:
            st = _lstat(dirfd, SOCK)
            if st is None:
                raise _fail("broker_unavailable", "the broker is not running")
            if not stat.S_ISSOCK(st.st_mode) or st.st_uid != my_uid() or st.st_mode & 0o077:
                raise _fail("broker_unsafe_dir", "broker.sock is not a private socket of yours")
            state = _state(read_private(dirfd, STATE, 64 * 1024))
            token = read_private(dirfd, TOKEN, 128)
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                sock.settimeout(2.0)
                sock.connect(sock_path(self.dir))
                if not same_dir(dirfd, self.dir):
                    raise _fail("broker_unsafe_dir", "the broker folder changed while connecting")
                uid, pid = peer_creds(sock)
                if uid != my_uid() or pid != state["pid"]:
                    raise _fail("broker_refused", "the socket's server is not the broker named in state.json")
            except OSError:
                sock.close()
                raise _fail("broker_unavailable", "nothing is listening on the broker socket")
            except BrokerError:
                sock.close()
                raise
            return sock, token
        finally:
            os.close(dirfd)

    def _spawn(self):
        """Start `gt_farm_broker.py serve` detached in its own session, through the farm entry point (it closes its
        own environment). A daemon thread reaps it when it exits. A running supervisor (an exclusive flock on the
        LOTR serve lock) starts it instead, so spawn nothing and let the caller's wait loop watch for its socket."""
        if not self.explicit_dir and service_installed():
            return
        if not self.explicit_dir and _routed_supervisor_alive():
            return
        if not self.explicit_dir:
            try:
                import fcntl
            except ImportError:                    # Windows: no supervisor probe is possible
                fcntl = None
            if fcntl is not None:
                lock = os.path.expanduser("~/.claude/golden-thread/farm/lotr-serve.lock")
                try:
                    fd = os.open(lock, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | getattr(os, "O_BINARY", 0))
                except OSError:                     # missing or unopenable: no supervisor
                    pass
                else:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    except OSError:                # a supervisor holds the lock exclusively: it is running
                        return
                    finally:
                        os.close(fd)                # the probe never keeps a lock
        cmd = [sys.executable, "-I", "-B", BROKER_SCRIPT, "serve"] + (["--dir", self.dir] if self.explicit_dir else [])
        try:
            p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, close_fds=True, start_new_session=True)
        except OSError:
            raise _fail("broker_unavailable", "the broker could not be started")
        threading.Thread(target=p.wait, daemon=True).start()

    def _stdio_start(self):
        if self._proc is not None and self._proc.poll() is None:
            return
        if self._proc is not None:
            _end_child(self._proc, gentle=False)
        try:
            self._proc = subprocess.Popen(self.stdio_cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                          stderr=subprocess.DEVNULL, close_fds=True)
        except OSError:
            self._proc = None
            raise _fail("broker_unavailable", "the private broker child could not be started")

    def _call_stdio(self, req, wait):
        with self._lock:
            self._stdio_start()
            p = self._proc
            timer = threading.Timer(wait, p.kill)    # a hung child is killed, never waited on forever
            timer.start()
            try:
                p.stdin.write(encode(req))
                p.stdin.flush()
                raw = p.stdout.readline(MAX_LINE + 2)
            except (OSError, ValueError):
                raw = b""
            finally:
                timer.cancel()
            if not raw.endswith(b"\n"):
                self._proc = None
                _end_child(p, gentle=False)          # item 14: a killed or broken child is reaped
                raise _fail("broker_unavailable", "the private broker child did not answer")
        return _client_result(raw[:-1])


def _end_child(p, gentle):
    """Close a stdio child's pipes and reap it: EOF first when `gentle`, then kill; bounded waits."""
    try:
        if gentle:
            p.stdin.close()
            p.wait(5)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    if p.poll() is None:
        p.kill()
        try:
            p.wait(5)
        except subprocess.TimeoutExpired:
            pass
    for f in (p.stdin, p.stdout):
        try:
            f.close()
        except (OSError, ValueError):
            pass


def _state(raw):
    try:
        st = parse_line(raw)
    except BrokerError:
        raise _fail("broker_unsafe_dir", "state.json is not valid")
    if not (isinstance(st, dict) and type(st.get("pid")) is int and st.get("uid") == my_uid()):
        raise _fail("broker_refused", "state.json does not name a broker of yours")
    return st


def _client_result(raw):
    """-> the response dict, or BrokerError(code, message) for {"ok": false}; strictly parsed (H10), with no depth
    cap (an engine reply may nest deeper than a request may, item 11)."""
    resp = parse_line(raw, depth=False)
    if not isinstance(resp, dict) or not isinstance(resp.get("ok"), bool):
        raise _fail("broker_refused", "the broker's answer is not a response object")
    if resp["ok"]:
        return resp
    code = resp.get("code")
    raise BrokerError(code if isinstance(code, str) and _CODE.match(code) else "broker_refused",
                      str(resp.get("message") or ""), resp.get("pending_id"), resp.get("claim"),
                      resp.get("uncalibrated") if isinstance(resp.get("uncalibrated"), list) else None,
                      resp.get("skipped") if isinstance(resp.get("skipped"), list) else None,
                      reason=resp.get("reason"), content=resp.get("content") is True)


# ---- command line ------------------------------------------------------------------------------------------------

def cmd_status(d):
    try:
        sock, _tok = BrokerClient(d)._connect()
        sock.close()
    except BrokerError as e:
        print("not running (%s)" % e.code)
        return 1
    dirfd = open_dir(d, create=False)
    try:
        st = _state(read_private(dirfd, STATE, 64 * 1024))
    finally:
        os.close(dirfd)
    print("running: pid %d, up %ds" % (st["pid"], int(time.time() - float(st.get("started") or time.time()))))
    return 0


def cmd_stop(d):
    """Signal the broker after verifying (through its socket) that the pid in state.json is the listener."""
    try:
        sock, _tok = BrokerClient(d)._connect()
        pid = peer_creds(sock)[1]
        sock.close()
    except BrokerError as e:
        print("not running (%s)" % e.code)
        return 1
    os.kill(pid, signal.SIGTERM)
    end = time.monotonic() + 10
    while time.monotonic() < end and os.path.lexists(os.path.join(d, SOCK)):
        time.sleep(0.05)
    print("stopped" if not os.path.lexists(os.path.join(d, SOCK)) else "asked to stop (still draining)")
    return 0


def cmd_stop_if_idle(d):
    """`stop --if-idle` (install.sh): stop the broker state.json and the socket name, never one serving a request and
    never one older than `retire` (only the broker itself knows its agent runs). Silent when none runs; always 0."""
    if os.name == "nt":
        return 0                                   # no long-lived broker: a private child per client
    try:
        sock, token = BrokerClient(d)._connect()
    except BrokerError as e:
        if e.code != "broker_unavailable":
            print("farm broker left running (%s)" % e.code)
        return 0
    try:
        pid = peer_creds(sock)[1]
        sock.settimeout(10.0)
        sock.sendall(encode({"v": 1, "token": token.decode("ascii"), "op": "retire"}))
        _client_result(read_line(sock, time.monotonic() + 10, MAX_LINE + 1))
        code = None
    except (BrokerError, OSError) as e:
        code = getattr(e, "code", "no answer")
    finally:
        sock.close()
    if code == "bad_request":                      # older than `retire`
        print("farm broker left running (an older one, which cannot say whether it is idle): sends use the old code "
              "until it exits (900 s idle); when no agent run is live: python3 gt_farm_broker.py stop")
        return 0
    if code is not None:
        print("farm broker left running (it may be serving a request): sends use the old code until it exits; "
              "later: python3 gt_farm_broker.py stop --if-idle")
        return 0
    end = time.monotonic() + 10
    while time.monotonic() < end and os.path.lexists(os.path.join(d, SOCK)):
        time.sleep(0.05)
    print("farm broker stopped (pid %d); the next send starts the installed code" % pid)
    return 0


def cmd_submit(ref, job=None, cls=None, engine=None, exclude=None, strength=None, prefer=None, direct=False,
               job_id=None):
    """U10: the client side of farm_packet_submit (gt-vault runs `python3 -I <installed gt_farm_broker.py> submit
    REF [--class CLASS]`), and U11 of farm_job (`job CLASS FILE`, `job` = (class, file)): one JSON line on stdout, the
    broker's answer or its refusal (a held request carries pending_id; the class route's refusal may carry
    `uncalibrated`, the signed rows with no calibration for the class). -> 0 answered, 3 refused or held."""
    try:
        asked = {} if strength is None else {"strength": strength}
        if prefer is not None:
            asked["prefer"] = prefer
        if direct:
            asked["route"] = "direct"
        if job_id is not None:
            asked["job"] = job_id
        out, rc = (BrokerClient(None).job(*job) if job else BrokerClient(None).packet(ref, cls=cls, engine=engine,
                                                                                        exclude=exclude, **asked)), 0
    except BrokerError as e:
        out, rc = e.response(), 3
        if e.code in ("broker_unavailable", "broker_timeout") and getattr(e, "sent", False) is True:
            out["sent"] = True          # J9: the request left, no answer came
    print(json.dumps(out, ensure_ascii=True, allow_nan=False))
    return rc


def cmd_grade(engine, scenario, variant):
    """gt_farm_orchestrate's client side for a hosted engine: one JSON line, the broker's answer or its refusal."""
    try:
        out, rc = BrokerClient(None).grade(engine, scenario, variant), 0
    except BrokerError as e:
        out, rc = e.response(), 3
    print(json.dumps(out, ensure_ascii=True, allow_nan=False))
    return rc


def cmd_agent_unit(engine, kind, task, tools=None):
    """The calibrator's client side for a hosted engine: one JSON line, the broker's answer or its refusal."""
    try:
        out, rc = BrokerClient(None).agent_unit(engine, kind, task, tools=tools), 0
    except BrokerError as e:
        out, rc = e.response(), 3
    print(json.dumps(out, ensure_ascii=True, allow_nan=False))
    return rc


def cmd_ask(engine, with_claim=False):
    """Quick Ask's client side (gt core's gt_quick_ask runs `python3 -I <installed gt_farm_broker.py> ask ENGINE`
    with the question on stdin, never in argv where other processes could read it): one JSON line on stdout, the
    broker's answer or its refusal (a held ask carries pending_id, and the hold's claim for the caller that made it).
    With --claim the first stdin line is that claim (never argv either). -> 0 answered, 3 refused or held."""
    claim = None
    if with_claim:
        first = sys.stdin.buffer.readline(40)
        claim = first.rstrip(b"\n").decode("ascii", "replace")
    raw = sys.stdin.buffer.read(ASK_INPUT_CHARS * 4 + 1)    # 4000 characters of UTF-8 fit; one byte more is too long
    try:
        text = raw.decode("utf-8") if len(raw) <= ASK_INPUT_CHARS * 4 else None
    except UnicodeDecodeError:
        text = None
    try:
        if text is None:
            raise _fail("bad_request", "the question on stdin is not UTF-8 of at most %d characters" % ASK_INPUT_CHARS)
        if with_claim and not _CLAIM.match(claim):
            raise _fail("bad_request", "with --claim the first stdin line is the 32-hex claim")
        out, rc = BrokerClient(None).ask(engine, text, claim=claim), 0
    except BrokerError as e:
        out, rc = e.response(), 3
    print(json.dumps(out, ensure_ascii=True, allow_nan=False))
    return rc


def cmd_engines():
    """The broker's engine list (names, the local flag, the transport) as one JSON line: what Quick Ask's picker
    shows. -> 0, or 3 refused."""
    try:
        out, rc = BrokerClient(None).engines(), 0
    except BrokerError as e:
        out, rc = e.response(), 3
    print(json.dumps(out, ensure_ascii=True, allow_nan=False))
    return rc


def main(argv=None):
    global LOTR_ROUTE, SERVICE
    ap = argparse.ArgumentParser(prog="gt_farm_broker.py", description="the farm's query broker")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--stdio", action="store_true")
    s.add_argument("--lotr-route", default=None)
    s.add_argument("--stay", action="store_true")
    s.add_argument("--service", action="store_true")
    for p in (s, sub.add_parser("status"), sub.add_parser("stop")):
        p.add_argument("--dir", default=None)
        if p.prog.endswith(" stop"):
            p.add_argument("--if-idle", action="store_true")       # leave a broker that is serving; always exit 0
    sb = sub.add_parser("submit")
    sb.add_argument("ref")
    sb.add_argument("--class", dest="cls", default=None)      # a task class: DART picks the calibrated standing row
    sb.add_argument("--engine", default=None)                # with --class: this one request; else a test packet's row
    sb.add_argument("--exclude", action="append", default=None)   # with --class: engines already tried (DART skips them)
    sb.add_argument("--strength", default=None)              # with --class: small, mid or top (the broker judges it)
    sb.add_argument("--prefer", default=None)                # with --class: try this engine first if DART offers it
    sb.add_argument("--direct", action="store_true")         # only with --class and no engine: the broker judges it
    sb.add_argument("--job-id", default=None)                # only with --class and no engine: a DART job's tickets
    j = sub.add_parser("job")
    j.add_argument("cls", metavar="CLASS")
    j.add_argument("file", metavar="FILE")
    ak = sub.add_parser("ask")
    ak.add_argument("engine", metavar="ENGINE")                           # the question is read from stdin only
    ak.add_argument("--claim", action="store_true")                       # ... after a first line holding the claim
    sub.add_parser("engines")
    gr = sub.add_parser("grade")
    gr.add_argument("engine", metavar="ENGINE")
    gr.add_argument("scenario", metavar="SCENARIO")
    gr.add_argument("variant", type=int, metavar="VARIANT")
    au = sub.add_parser("agent-unit")
    au.add_argument("engine", metavar="ENGINE")
    au.add_argument("kind", metavar="KIND", choices=AGENT_UNIT_KINDS)
    au.add_argument("task", metavar="TASK", nargs="?")
    au.add_argument("--tools")
    a = ap.parse_args(argv)
    if a.cmd in ("submit", "job", "ask", "engines", "grade", "agent-unit"):
        try:
            if a.cmd == "agent-unit":
                return cmd_agent_unit(a.engine, a.kind, a.task, a.tools)
            if a.cmd == "grade":
                return cmd_grade(a.engine, a.scenario, a.variant)
            if a.cmd == "ask":
                return cmd_ask(a.engine, a.claim)
            if a.cmd == "engines":
                return cmd_engines()
            return cmd_submit(a.ref, cls=a.cls, engine=a.engine, exclude=a.exclude, strength=a.strength,
                              prefer=getattr(a, "prefer", None), direct=a.direct, job_id=a.job_id) \
                if a.cmd == "submit" else cmd_submit(None, (a.cls, a.file))
        except Exception:                          # noqa: BLE001 -- fixed text, never a traceback with values
            _diag("internal error")
            return 2
    d = os.path.abspath(a.dir or BROKER_DIR)
    try:
        if a.cmd == "serve" and a.stdio:
            out = sys.stdout.buffer
            sys.stdout = sys.stderr                # H11: the protocol owns stdout; anything printed goes to stderr
            return Broker(d, token=None).serve_stdio(sys.stdin.buffer, out)
        if a.cmd == "serve":
            default = os.path.realpath(d) == os.path.realpath(BROKER_DIR)
            if default and not a.service and service_installed():
                _diag("the farm service is installed: only the service runs a broker here")
                return 4
            SERVICE = bool(a.service)
            if a.lotr_route is not None:
                seen = set()                        # "none": an explicit empty route, so the setting is not read
                for item in [] if a.lotr_route == "none" else a.lotr_route.split(","):
                    match = re.fullmatch(
                        r"([A-Za-z0-9._@:-]{1,80})=([a-z0-9][a-z0-9._-]*@[a-z0-9][a-z0-9._-]*)",
                        item.strip())
                    if not match or match.group(1) in seen:
                        _diag("invalid LOTR route")
                        return 2
                    seen.add(match.group(1))
                LOTR_ROUTE = a.lotr_route
            if a.stay:                              # the supervisor holds the pipe's write end: watch it, then stop
                try:                                 # arm the watcher only for a real pipe: EOF on a terminal or
                    armed = stat.S_ISFIFO(os.fstat(sys.stdin.buffer.fileno()).st_mode)  # /dev/null is not a death
                except (OSError, ValueError, AttributeError):
                    armed = False
                if armed:
                    threading.Thread(target=watch_parent, args=(sys.stdin.buffer.raw,), daemon=True).start()
            broker = Broker(d, token=None, idle_seconds=float("inf")) if a.stay else Broker(d, token=None)
            return broker.serve_unix()
        if a.cmd == "status":
            return cmd_status(d)
        return cmd_stop_if_idle(d) if a.if_idle else cmd_stop(d)
    except BrokerError as e:
        _diag("%s: %s" % (e.code, e.message))
        return 2
    except Exception:                              # noqa: BLE001 -- item 14: fixed text, never a traceback with values
        _diag("internal error")
        return 2


if __name__ == "__main__":
    sys.exit(main())
