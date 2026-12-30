# gt approval protocol, version 1

A portable way for a relying party (RP: a server, a Mac, any app) to accept an approval only from a key that a person
holds in secure hardware on one device, gated by their biometric every time, and never synced. gt-bridge is one RP;
the protocol does not depend on it. The reference verifier is `scripts/gt_approval.py`: one file, Python standard
library only, no network, no file or environment reads at import, no state. Copy it into another app as is. Its
conformance suite is `tests/fixtures/approval/` (see Conformance).

Source labels: **[V]** checked against the official page named on 2026-11-12; **[U]** not verified (the official
page does not say, or it is background knowledge); **[D]** a design choice of this protocol.

## Terms

- **Client**: the phone app (or browser page) that holds the key. **Client id**: the RP's name for it.
- **Enrolment** (pairing): the client sends **evidence** once. The RP checks it against its **policy** and **pins**
  the resulting **record**: the public key plus what was proven. This step happens once, with a person present at the RP.
- **Approval**: for each request the RP builds a **statement**, the client signs its **challenge**, and the RP checks
  the **assertion** against the pinned record only. Evidence is never accepted again at approval time.
- **Nonce**: a value the RP makes fresh for each approval it asks for (gt uses the forward's mail id).
- **Pairing nonce**: the enrolment challenge, 32 bytes.

## Credential types

| Type | Key | Enrolment evidence | Approval envelopes | Status |
|---|---|---|---|---|
| `apple-secure-enclave` | P-256 in the Secure Enclave, `.biometryCurrentSet` | WebAuthn-shaped file, `fmt none`, AAGUID zero, credential id = SHA-256(04‖X‖Y) | `webauthn` | implemented. No attestation: the person compares fingerprints at enrolment |
| `android-keystore` | EC P-256 in TEE or StrongBox | Key Attestation certificate chain | `webauthn`, `raw` | implemented, **synthetic fixtures only** |
| `webauthn-device-bound` | a platform or roaming passkey, ES256 | WebAuthn `fmt none` | `webauthn` | implemented. Backup-eligible (synced) passkeys are refused |
| `hardware-key` | reserved | none | none | reserved name, always `reserved-type` |

Adding a type means adding one registry entry (`CREDENTIAL_TYPES` in the verifier, `APPROVER_CREDENTIAL_TYPES` in
gt-bridge), plus fixtures.

## The statement M and its challenge [D]

All integers are big-endian. `lp(x)` = u16 length ‖ x.

```
M = "gt-approval-protocol" 0x00      21 bytes: domain separator
    u8   protocol version            0x01
    lp(request_id)                   UTF-8, 1-255 bytes, printable, no NUL
    lp(action_hash)                  32 bytes (sent as 64 lower-case hex), SHA-256 of the action being approved
    lp(nonce)                        UTF-8, 1-255 bytes, printable
    u64  expires                     Unix seconds; the approval window ends here
    lp(client_id)                    UTF-8, 1-255 bytes, printable
    lp(decision)                     "allow" or "deny"
C = SHA-256(M)                       32 bytes: the challenge, sent to the client as unpadded base64url (43 chars)
```

Worked example (also in `tests/test_gt_approval.py`, `Statement.test_the_exact_byte_layout`): `request_id`
`3f2b8c1e-5a7d-4e9f-8b21-0c6d4a9e7f13`, `action_hash` `abab…ab`, `nonce` `n-1`, `expires` 1794484800, `client_id`
`phone-1`, `decision` `allow` give
`"gt-approval-protocol\0" 01 0024 "3f2b…7f13" 0020 ab×32 0003 "n-1" 000000006af5aa40 0007 "phone-1" 0005 "allow"`.

The RP computes M from **its own** copy of the request. A client may receive only C. gt sends only C, because the
action hash would reveal the match number. A client that has the fields may recompute C and show them.

## Envelopes: what the client signs

Every signature is ECDSA P-256 with SHA-256, made by the hardware key.

- **raw**: the client signs `TBS = "gt-approval-assert" 0x00 ‖ u8 version ‖ C`. On Android this is `Signature
  ("SHA256withECDSA")` inside the `BiometricPrompt.CryptoObject`. Assertion: `{"format": "raw", "signature",
  "sig_format"?}`.
- **webauthn**: `clientDataJSON` = `{"challenge": b64u(C), "crossOrigin": false, "origin": <enrolled origin>, "type":
  "webauthn.get"}`, and `authenticatorData` = SHA-256(rp id) ‖ flags ‖ u32 sign count. The flags must have UP (0x01)
  and UV (0x04) set and BE (0x08) and AT (0x40) clear. The signature covers `authenticatorData ‖
  SHA-256(clientDataJSON)`. Assertion: `{"authenticatorData", "clientDataJSON", "signature", "sig_format"?}`. A
  browser produces this; the iOS app builds the same bytes (MCCore `WebAuthnShape`).

**Signature encodings**: `sig_format` is `der` (the default: what Android, CryptoKit `derRepresentation` and WebAuthn
emit) or `raw` (exactly 64 bytes, r ‖ s, IEEE P1363). DER must be strict: minimal positive INTEGERs and no trailing
bytes, otherwise `bad-signature-encoding`. The encoding is named explicitly, never guessed, because a 64-byte string
can also parse as DER.

**High S is accepted** [D]. Android Keystore does not normalise S, so refusing high S would refuse about half of
genuine approvals. Malleability does not matter here, because single use is keyed on `request_id` and `nonce`, never
on signature bytes. `android-assert-valid-high-s.json` pins this choice.

## Challenge, single use and expiry

- The RP refuses an approval at or after `expires` (`expired`), and again when the request or nonce is in its used
  set (`replayed`). The verifier returns `consume: {request_id, nonce}`. **The RP stores both before acting**, so a
  crash spends an approval and never reopens it.
- webauthn envelope: the sign count must rise above both the last stored count and the enrolled count. A counterless
  authenticator (always 0) stays at 0 (`sign-count-not-rising` otherwise). The RP stores the returned `sign_count`.
- A deny needs no signature: it is the fail-closed outcome.
- The RP never trusts a challenge echoed by the client: it recomputes C.

**RP-supplied challenge binding.** `binding: {"challenge": b64u}` lets an RP that already binds its own 32-byte
challenge use the verifier. Expiry and single use are then the RP's job. gt-bridge does this today: its
`sec_challenge` is `b64u(SHA-256("gt-approval/1\n" req_id "\n" action_hash "\n" forward_id "\n" "allow" "\n"
expires))`. That is the same binding minus `client_id`, which gt gets from the sealed mail's sender and a per-page
forward id. Moving gt to statement v1 is an RP-only change, because every client signs whatever challenge the forward
carries.

## Enrolment: android-keystore (attestation)

Evidence, as JSON: `{"v": 1, "type": "android-keystore", "endpoint": <client id>, "chain": [standard base64 DER, leaf
first], "key_info": {"invalidated_by_biometric_enrollment": true}}`.

The app creates the key with `KeyGenParameterSpec` (`PURPOSE_SIGN`, EC P-256, `setAttestationChallenge(pairing
nonce)`, `setUserAuthenticationRequired(true)`, `setUserAuthenticationParameters(0, AUTH_BIOMETRIC_STRONG)`,
`setInvalidatedByBiometricEnrollment(true)`, StrongBox if `FEATURE_STRONGBOX_KEYSTORE`, else TEE) [V developer pages].
It sends `KeyStore.getCertificateChain(alias)` [V].

The verifier checks, in this order:
1. **Chain**: 1 to 10 certificates. Each one's issuer is the next one's subject, and each is signed by the next
   (RSA PKCS#1 v1.5 or ECDSA P-256/P-384 with SHA-256/384/512). The top certificate's SubjectPublicKeyInfo equals a
   pinned root's, or it is signed by one (`chain-broken`, `untrusted-root`) [V: trust by root public key].
2. **Validity**: every certificate is valid at `now` (`cert-expired`, `cert-not-yet-valid`). Google says expired
   factory certificates under the RSA root stay trustworthy and RKP certificates must be checked [V]. This verifier
   checks every certificate unless `policy.allow_expired_factory_certs` is true [D].
3. **Revocation** (below): `revocation-missing`, `revocation-stale`, `revoked`.
4. **Extension**: the KeyDescription (OID `1.3.6.1.4.1.11129.2.1.17`) [V] nearest the root is the only one trusted
   [V]. It must be in the leaf (`attestation-not-leaf`, `no-attestation-extension`) [D], because the leaf is the key
   we pin. A malformed KeyDescription is `bad-extension`.
5. **Key**: the leaf key is EC P-256 (`key-not-ec-p256`). `attestationVersion` is at least
   `policy.min_attestation_version` (default 3, Keymaster 4) [D].
6. **Level**: `attestationSecurityLevel` and `keyMintSecurityLevel` are TrustedEnvironment (1) or StrongBox (2)
   (`software-security-level`) [V enum], and at least `policy.min_security_level` (`tee` by default, or
   `strongbox`) (`security-level-too-low`).
7. **Challenge**: `attestationChallenge` equals the pairing nonce (`challenge-mismatch`) [V].
8. **Hardware-enforced key properties** (tags [V]; values from the KeyMint AIDL [U]):
   - no `noAuthRequired` (503) in either list (`auth-not-required`);
   - purpose (1) is {SIGN=2} or {SIGN, VERIFY=3}, algorithm (2) is EC=3, ecCurve (10) is P_256=1 and keySize (3) is 256
     (`wrong-key-properties`);
   - origin (702) is GENERATED=0 (`key-not-generated`);
   - userAuthType (504) is present and exactly FINGERPRINT=2, the BIOMETRIC_STRONG class with no PASSWORD bit
     (`auth-type-not-biometric-strong`) [U bit values];
   - no non-zero authTimeout (505) and no allowWhileOnBody (506), so authentication is per use (`auth-not-per-use`)
     [U: a timeout-0 key carries no 505].
9. **Invalidation on a new biometric enrolment: NOT ATTESTED.** No KeyDescription tag records it [V], and userSecureId
   (502) never appears in attestations [V]. A biometric-only key is invalidated by default [V]. The policy
   (`require_invalidate_on_enrolment`, default true) also needs the app's own report, `key_info.
   invalidated_by_biometric_enrollment: true`, from `KeyInfo` (`not-invalidated-on-enrolment`). That report is only
   as strong as the app, which step 11 pins.
10. **Boot**: hardware-enforced rootOfTrust (704) has `deviceLocked` true and `verifiedBootState` Verified (0)
    (`bootloader-unlocked`, `boot-not-verified`) [V fields]. `policy.require_verified_boot` (default true) can turn
    this off, for example for GrapheneOS-style custom roots.
11. **App**: attestationApplicationId (709) [V] names exactly one package, and every signing-certificate digest in it
    is allowed for that package by `policy.allowed_apps: [{package, signing_cert_sha256: [hex]}]`
    (`app-not-allowed`).

Record pinned: `{type, alg: -7, cred_id: b64u(SHA-256(04‖X‖Y)), x, y, sign_count: 0, fingerprint, rp_id?, origin?,
attestation: {security_level, attestation_version, keymint_version, package, package_version, signing_cert_sha256,
device_locked, verified_boot_state, os_version, os_patch_level, chain_serials, root_spki_sha256}}`. `fingerprint` is
the first 16 hex of SHA-256(credential id). Both sides show it, and the person compares the two.

**Limit** [U, reasoning]: attestation proves how the key was made, not that a biometric was used for a given
signature. Per-use biometric is enforced by Keystore on an auth-per-use key and is asserted by the attested auth
fields. This is the same kind of guarantee as the Secure Enclave's.

### Roots

The pinned roots are a DATA file, `scripts/google_attestation_roots.json`. It holds exactly the JSON array at
`https://android.googleapis.com/attestation/root` [V], fetched 2026-11-12, with source URL, fetch date, SHA-256 and
validity for each root:
- the RSA-4096 Google Hardware Attestation Root (subject `serialNumber=f92009e853b6b045`, to 2042). The 2016, 2019 and
  2021 issues on the source page carry the same public key, and trust is by public key, so they are covered;
- the ECDSA P-384 **Key Attestation CA1** root, which signs attestation chains from 2026-02-01 [V].

Rotation: fetch the source again, compare, update the file and its date, then rerun the suite. The verifier never
fetches roots and never falls back to any other trust store. The caller passes `policy.roots` (PEM or base64 DER).

### Revocation

The caller fetches `https://android.googleapis.com/attestation/status` [V] (cached per its Cache-Control; it served
`max-age=86400`). The caller passes `{"entries": <the list's entries>, "fetched_at": <Unix seconds>}`. Entries are
keyed by serial in lower-case hex without leading zeros [V]. Any listed status (REVOKED, SUSPENDED) is `revoked` [V].
A list older than `policy.revocation_max_age` (default 86400 s), or dated more than 300 s ahead of `now`, is
`revocation-stale`. No list at all is `revocation-missing`. `recheck_revocation(record, list, now)` re-checks a pinned
record's `chain_serials` later. The RP decides how often (daily is suggested).

## Enrolment: apple-secure-enclave and webauthn-device-bound

Evidence: `{"v": 1, "endpoint", "cred_id", "client_data_json", "attestation_object"}` (base64url). The clientDataJSON
is `webauthn.create` over b64u(pairing nonce) from `policy.origin`. The attestation is `fmt none` with an empty
statement. authData is for `policy.rp_id`, with UP, UV and AT set and BE clear (`backup-eligible`). The attested
credential id is the file's, and the COSE key is exactly EC2/ES256/P-256 on the curve. `apple-secure-enclave` also
needs a zero AAGUID and credential id = SHA-256(04‖X‖Y), which is how MCCore `WebAuthnShape.enrolmentFile` builds it.
Neither type proves secure hardware to the RP. The person comparing fingerprints at the RP is the check [D].

## Policy fields

| Field | Types | Default | Meaning |
|---|---|---|---|
| `challenge` | all | required | the pairing nonce, base64url |
| `client_id` | all | not checked | the evidence's `endpoint` must equal it |
| `origin`, `rp_id` | all | required for webauthn | copied into the record for webauthn-envelope approvals |
| `roots` | android | required | pinned roots (PEM or base64 DER) |
| `allowed_apps` | android | required | `[{package, signing_cert_sha256: [hex]}]` |
| `min_security_level` | android | `tee` | `tee` or `strongbox` |
| `min_attestation_version` | android | 3 | |
| `require_verified_boot` | android | true | locked bootloader + Verified |
| `require_invalidate_on_enrolment` | android | true | needs `key_info` (not attested) |
| `allow_expired_factory_certs` | android | false | skip validity checks |
| `revocation_max_age` | android | 86400 | seconds |

## Library and CLI

Every function returns `{"ok": bool, "code", ...}`. A refusal carries `detail`. Nothing raises on input.

- `enrol(type, evidence, policy, now, revocation=None)` returns `{record}`.
- `verify_assertion(record, assertion, binding, now, last_sign_count=None, used=None)` returns `{sign_count,
  consume, envelope}`. `binding` is `{"statement": {client_id, request_id, action_hash, nonce, decision, expires}}` or
  `{"challenge": b64u}`. `used` is `{"request_ids": [...], "nonces": [...]}`.
- `recheck_revocation(record, revocation, now, max_age=86400)`.
- `statement_bytes(st)`, `challenge(st)`, `challenge_b64u(st)`, `raw_tbs(C)` and `load_roots(text)` are helpers.
- `verify(request)` takes `{"op": "enrol"|"assert"|"recheck", ...}` with the arguments above as keys.
- CLI: `python3 gt_approval.py verify < request.json` prints the same result as `verify(request)` (sorted keys).
  Exit 0 is ok, 1 is refused, 2 is bad input.

`now` is always passed in (Unix seconds). The verifier reads no clock.

## Error codes

`bad-input`, `bad-encoding`, `unknown-type`, `reserved-type`, `bad-evidence`, `bad-certificate`, `bad-der`,
`unsupported-algorithm`, `chain-broken`, `untrusted-root`, `cert-expired`, `cert-not-yet-valid`,
`revocation-missing`, `revocation-stale`, `revoked`, `no-attestation-extension`, `attestation-not-leaf`,
`bad-extension`, `key-not-ec-p256`, `attestation-version-too-old`, `software-security-level`,
`security-level-too-low`, `challenge-mismatch`, `auth-not-required`, `wrong-key-properties`, `key-not-generated`,
`auth-type-not-biometric-strong`, `auth-not-per-use`, `not-invalidated-on-enrolment`, `bootloader-unlocked`,
`boot-not-verified`, `app-not-allowed`, `client-data-mismatch`, `rp-id-mismatch`, `user-not-verified`,
`backup-eligible`, `sign-count-not-rising`, `envelope-not-allowed`, `bad-signature-encoding`, `bad-signature`,
`expired`, `replayed`.

## Revoking a client

Remove its pinned record at the RP. Approval stops at once. In gt: `enroll-approver --approver no`, then
`enroll-revoke`. If the attestation chain is revoked later, `recheck_revocation` reports it, and the RP should then
remove the record.

## Versioning

Any change to M, an envelope, a check or a code is a new protocol version, with a new domain separator byte. A
verifier accepts only versions it knows.

## Conformance

`tests/fixtures/approval/index.json` lists every fixture, with `{file, op, type, expect, synthetic, note}`. Each file
is a complete `verify` request. An implementation conforms when it returns `expect` as the code for every file.
`tests/test_gt_approval.py` checks that the reference library and its CLI give identical results on each fixture.

**Every fixture is SYNTHETIC.** The Android chains come from a test CA (RSA-2048 root, P-384 intermediate, P-256
batch key, P-256 attested key) that `tests/fixtures/approval/generate.py` mints with `cryptography` and injects through
`policy.roots`. Its private keys are never stored. One fixture checks that a synthetic chain is refused against the
real pinned Google roots. **Real Pixel (StrongBox) and Samsung (TEE) chains are still needed from a device** before
android-keystore is trusted in production.
