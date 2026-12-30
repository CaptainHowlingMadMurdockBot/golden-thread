- **A weaker check is never reported as passed** (DART F1, draft 5 default 13). When a review is made by an engine the
  pick marked `weaker_check` (an override: no qualified reviewer), a `VERDICT: PASS` ends the unit as `unconfirmed`,
  not `pass`.
  - The mark comes from the pick: when any entry of the role resolver's `engines` carries `weaker_check`, every answer
    from that list is marked. Only an absent mark, `null` or `false` is unmarked. Nothing in the reviewing engine's
    reply sets or clears it.
  - The chain makes no further engine calls. The job goes to `needs-owner` with why `unconfirmed`, never `done`. The
    draft is kept as `result.md` under a first line saying it has not passed. The envelope, the owner card, the brief
    line and the routing log carry the mark.
  - A weaker `FAIL` retries and climbs as before; the card carries the mark.
  - Envelope change: every chain envelope now has a `weaker_check` key (true or false), and `unconfirmed` is a new
    status.
  - Nothing sets the mark yet: the pick that makes the override is a later change.
