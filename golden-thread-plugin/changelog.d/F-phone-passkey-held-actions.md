- Phone: "Accept this journal" (`accept_audit_cut`) and "Restore gt's files" (`integrity_restore`) now ask for the
  phone's passkey too, with user verification required, as "Allow once" does. Any unlock the phone offers counts
  (Face ID, a fingerprint, Android biometrics, the screen lock): plain WebAuthn, nothing vendor-specific. Each
  challenge has its own tag and binds that request's id and exactly what the card showed (count and head; trip id
  and record digest), so an assertion cannot be replayed or moved to another action. A phone with no passkey is told
  to pair again. A request without one is told to reload the page. Every refusal counts against the 3-an-hour caps.
  While gt is TRIPPED, the relay refuses both from the phone when the trip names its passkey verifier
  (`gt_approval.py`), or when gt's integrity code cannot load. Those are done at the Mac. A phone paired before
  passkeys must be paired again, and the published phone page must be republished.
  [tests: test_phone_accept_audit_cut, test_phone_integrity_restore, test_gt_phone_page, test_gt_phone_relay]
