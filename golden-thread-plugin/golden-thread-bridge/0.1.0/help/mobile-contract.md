# Mission Control mobile contract, version 1

What the first Mac sends a Mission Control (MC) mobile client (the browser page, later an iPhone app) and what a client may send back. `scripts/gt_bridge_snapshot.py` builds and checks it; every client tests against `tests/fixtures/mobile/`
(its `index.json` says which file is accepted or refused, and why). All mail is sealed with the page's pair keys, which
proves the sender; this contract covers only what is inside the seal.

## Snapshot (first Mac to client)

Body: one JSON object. Every key is required, and an unknown key at any level is refused.

| Key | Value |
|---|---|
| `schema` | `"gt-mc-snapshot"` |
| `schema_version` | `1` |
| `generated_at`, `expires_at` | UTC `YYYY-MM-DDTHH:MM:SSZ`; default lifetime 900 s, at most 3600 s |
| `dashboard` | `{as_of, available, why, checks: [{check, state, summary}]}`, at most 80 checks |
| `jobs` | this Mac's long jobs: `[{id, title, state, done, total, unit, eta_seconds, age_seconds}]`, at most 20 |
| `drones` | `[{endpoint, as_of, runner, requests_today, daily_cap, last_sync, flagged_waiting, sessions, jobs}]`, at most 50, sorted by endpoint |
| `drones[].sessions` | `[{name, status, age_s, folder}]`, at most 20 |
| `approvals` | waiting requests: `[{req_id, drone, tool, summary, digest, expires}]`, at most 50, by expiry |
| `truncated` | `{list name: items dropped}`; empty when nothing was dropped |
| `hash` | sha256 hex of the canonical form of every other key |

Field rules:
- `state` of a check is one of `fail warn unknown skipped note ok`; checks sort in that order.
- `state` of a job is one of `running done failed stalled`.
- Every number is an integer from 0 to 2^53-1. A float, a bool, NaN or Infinity is refused.
- `as_of`, `last_sync`, `eta_seconds`, `requests_today`, `daily_cap` and `age_s` may be `null`.
- Text is plain text with no control or format characters (the builder shows each as `<U+XXXX>`). Caps, in characters:
  why 300, check 80, summary 300 (2000 for an approval), title 80, unit 20, runner 20, name 60, status 20, folder 60.
- **Text is data.** Markup such as `<script>` is legal inside a string. A client sets it as text only, never as
  HTML, and never follows it as a link.
- An approval names the request (`req_id` uuid4, `drone`, `tool`), the summary from the forward, the 8-hex `digest`
  that the out-of-band alert also shows (sha256 of `"gt-summary/1\n" req_id "\n" tool "\n" summary`), and `expires`.
  The digest is `"withheld"` when the builder had to change the summary. **It never carries the match number**, the
  action hash or any command output. The owner types the match number from the alert, so it never travels with the
  card.

Built from named fields only: the gt_ui status cache (doctor rows: check, state and summary; never detail or fix),
`gt_job` files (never note, session or host), each drone's last status reply (never watchers or paths) and the
pending forwards. Each text field is checked for credential shapes with `gt_secret_shapes`, as written, with format characters removed, and in NFKC form. A field with a finding is replaced by `[hidden credential]`. If a
shape still turns up in the canonical text, or the scanner cannot load, nothing is built.

**Canonical form**: JSON with keys sorted, separators `,` and `:` and no whitespace, ASCII only (anything else as a
lowercase `\uXXXX` escape, with surrogate pairs above U+FFFF), the usual escapes for `"` and `\`. This is Python's
`json.dumps(sort_keys=True, separators=(",", ":"), ensure_ascii=True)`. A client checks the hash by parsing the
snapshot, removing `hash`, re-encoding the rest canonically and comparing.

**Cap and truncation**: the canonical form is at most 200 KB (204800 bytes). While it is over, items are dropped from
the end of lists in this order, a list only once every earlier list is empty: `drones.sessions` (the last drone's
first), `drones.jobs`, `dashboard.checks`, `jobs`, `drones`, `approvals` (latest expiry first). `truncated` counts what
each list lost. A dropped approval can still be decided at the first Mac's terminal.

**Versioning**: a client accepts only `schema_version` values it knows; any change in a key, type, meaning or cap is a
new version. There are no optional extras.

**Expiry**: refuse a snapshot when `now >= expires_at`, when `generated_at` is more than 300 s ahead of the client's
clock, or when its lifetime is not between 1 and 3600 s. Show the newest valid snapshot with "as of" and its age;
grey it once it expires.

## Requests (client to first Mac)

A request is a sealed mail `{subject, body text}` from the client's endpoint id. The fixtures write it as
`{sender, subject, body}`. A body is at most 4096 bytes, one JSON object, with no duplicate keys and no NaN.

| Kind | Subject | Body |
|---|---|---|
| status-refresh | `status` | exactly `status` (the runner sends a machine-made reply; no model; capped per day) |
| deny | `security-reply:<req_id>` | `{v: 1, req_id, decision: "deny", match: null, via: "endpoint:<sender>", presence, proof: null}` |
| approve | `security-reply:<req_id>` | `{v: 1, req_id, decision: "allow", match: 0-99, via, presence: "passkey", proof}` |

- `presence` is a short name (`[a-z0-9][a-z0-9-]{0,31}`). It is audit text, never authority.
- `proof` is exactly `{authenticatorData, clientDataJSON, signature}`: canonical unpadded base64url, at most 512,
  1024 and 80 bytes decoded. It is the WebAuthn assertion of the page's approver passkey over the `challenge` in the
  page's `security:<req_id>` forward.
- **Match-number rule**: an approve carries the number (0-99) the owner typed from the out-of-band alert. The client
  never fills it in, and the snapshot never holds it. A deny carries no number and no proof.
- A decision is judged only for a request whose forward this page received, and only once: the page's first decision
  uses up its forward, right or wrong. Anything else is refused, and the request can still be decided at the terminal.
- Everything else is off for a mobile client and refused (`unknown-subject`): actions, prompts, settings and workflow
  changes.

**Needs the master's Touch ID or presence, at the first Mac, never from the phone**: `enroll-create`,
`enroll-approver` (the grant and the passkey), `enroll-level`, `keys-rotate`, `enroll-revoke`, `lockdown --restart`,
terminal `approve`/`deny`, gt_ui setting and workflow changes, and any relayed action, should one ever be allowed. A
phone approval of a drone's request needs no Touch ID at the Mac: the verified device passkey is the presence.

**The one deliberate exception: accepting a cut command journal.** The phone relay (its own sealed channel, not this
mailbox contract) takes a signed `accept_audit_cut`; the MC page cannot. See `help/phone-relay-audit-cut.md`. Since
2026-11-26 it, and the relay's `integrity_restore`, also need a fresh passkey assertion with user verification, bound
to that action and that request, as the relay's "Allow once" does.

## Error codes

Snapshot: `not-json`, `duplicate-key`, `too-big`, `wrong-schema`, `wrong-version`, `bad-time`, `bad-lifetime`,
`expired`, `from-future`, `unknown-key:<where>`, `missing-key:<where>`, `bad-field:<where>`, `hash-mismatch`,
`credential-shaped` (needs a port of the shapes; a client without one skips only this check), `scanner-unavailable`.

Request: `bad-request`, `too-big`, `not-json`, `duplicate-key`, `unknown-subject`, `bad-body`, `unknown-key`,
`missing-key`, `wrong-version`, `req-id-mismatch`, `bad-decision`, `via-mismatch`, `bad-presence`,
`deny-carries-match-or-proof`, `page-allow-needs-passkey-proof`, `bad-match`, `bad-proof`. The first Mac then checks
what no client can: the passkey signature, the challenge, origin and rp id, the rising sign count, the match number,
expiry and single use.

A refused snapshot is dropped; the previous one stays, marked stale. A refused request is not sent.

## Device-bound approver keys (ADR-44(6))

- The page or app is a member that holds only its pair keys for this epoch, never the master key. It never signs
  config, enrols devices, changes levels, rotates keys or clears tamper locks.
- Only a `web-page` endpoint with signed `approver: true` (set by the presence-gated `enroll-approver`) can approve.
  A level never grants it.
- Its approver passkey is ES256 on P-256, user verified every time (Face ID, Touch ID or a security key), and
  device-bound. A synced passkey reports backup eligibility and is refused. Origin and rp id are fixed at enrolment.
  Changing them means a new passkey.
- Each approval is an assertion over a challenge the first Mac computed (request id, action hash, forward id, `allow`,
  expiry) and checks again itself. The sign count must rise. The forward is single use; approval ends at expiry.
- A lost device is revoked at the first Mac: `enroll-approver --approver no` (approval stops at once), then `enroll-revoke`, and the mailbox token is revoked on the git host.
- **Approver key types** (`help/approval-protocol.md`, the portable verifier `scripts/gt_approval.py`, fixtures `tests/fixtures/approval/`, all SYNTHETIC): a signed key's `type` is `webauthn-device-bound` (the default; the page's), `apple-secure-enclave` (the iOS app's, same bytes) or `android-keystore` (enrolled with `enroll-approver --passkey FILE --origin URL --android-app PACKAGE:SHA256 --revocation STATUS.json`, its attestation chain checked to the pinned Google roots); `hardware-key` is reserved. Every type approves with the same `proof` over the forward's `challenge`.
