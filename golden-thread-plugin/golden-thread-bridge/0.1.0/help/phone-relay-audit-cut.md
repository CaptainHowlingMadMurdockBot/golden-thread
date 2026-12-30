# Accepting a cut command journal from the phone

A companion to `mobile-contract.md`. It covers the one request the phone relay takes beyond the mailbox contract.

gt's command journal (`gt_exec_audit`) fails its anchor when records go missing, and
`gt_exec_audit.py anchor --accept` at the Mac (Touch ID) re-anchors it. The owner ruled on 2026-11-14 that a cut must
also be clearable without a person at the Mac. So the phone relay (`scripts/gt_phone_relay.py`, its own sealed channel,
not the mailbox contract) takes one extra request, `accept_audit_cut` with body fields `count` and `head`:

- **Signed, verified the usual way.** It goes through the relay's normal checks, with nothing new built: the file
  opens with the pair key K, the ECDSA P-256 signature checks against the paired phone's public key, the id is used
  only once (replay), and the time window and rate limits apply. On top of that, it is limited to 3 an hour.
- **Bound to the head.** The relay's feed shows the cut (`journal`: `cut`, `why`, `chain_ok`, `count`, `head`).
  The phone signs exactly that `count` and `head`. The Mac accepts only when all of these hold:
  - the chain is intact;
  - the journal really fails its anchor;
  - the head is still exactly the one signed;
  - under the journal's lock, the acceptance record directly follows that head.

  So a stale or replayed approval can never bless a later cut. A broken chain is never accepted from the phone.
- **A fresh passkey check (owner, 2026-11-26).** As with "Allow once", the page first asks the passkey made at
  pairing, with user verification required: whatever unlock the phone has (Face ID, a fingerprint, Android
  biometrics, the screen lock), through standard WebAuthn and nothing vendor-specific. The request carries the
  assertion in a `passkey` field. Its challenge is SHA-256 of the JSON list
  `["gt-phone-accept-cut-v1", pair, request id, count, head]`: its own tag, so an assertion made for an approval or a
  Restore never verifies here, and the request's own id, which the relay takes only once, so an assertion cannot be
  moved to another request. The relay checks it against this phone's pinned passkey record before it touches the
  journal. A phone with no passkey record is refused with "pair it again"; a request without the field (an older
  page) is refused with "reload the phone page". Every refusal counts against the 3 an hour.
- **Journaled.** The relay calls `accept_cut` in-process with method `signed`, surface `phone`, the key's 12-hex
  fingerprint and the pair id, with begin and finish records. Any error moves nothing.
- **Why it is safe.**
  - The authority is the phone's signature, which the relay checks itself. A record in the journal never
    authorises anything: any process running as the user could write one.
  - The CLI `anchor --accept` takes no method from the command line and stays presence-gated.
  - Accepting only re-anchors. It cannot restore or hide records, and a same-user process could already rewrite
    `exec.anchor` itself. The locked defence is the integrity seal's floor, and the phone cannot move it.

## Restore (`integrity_restore`) takes the same passkey check

While gt is TRIPPED (design 27 T11) the relay also takes `integrity_restore` with `trip_id`, `digest` and `passkey`.
The challenge is SHA-256 of `["gt-phone-restore-v1", pair, request id, trip_id, digest]`, checked after the trip id and
digest are found current and before `gt_integrity.remote_restore`. The same refusals apply ("pair it again",
"reload the phone page", every one counted against its 3 an hour, nothing restored).

The verifier is `scripts/gt_approval.py` beside the relay, inside a sealed root when installed. While gt is TRIPPED
the relay uses it only when neither the latch's problems nor a fresh verify name it. If they do, both Restore and a
journal-cut accept are refused from the phone ("restore that at the Mac": `gt_integrity.py restore`, then `clear`),
so an altered verifier never decides one. If gt's integrity code cannot load while the latch is there, the relay
cannot tell, and refuses both. Every other trip stays restorable from the phone as before.

The MC page (`mobile-contract.md`) still cannot send it: its requests stay `status`, `approve` and `deny`.
