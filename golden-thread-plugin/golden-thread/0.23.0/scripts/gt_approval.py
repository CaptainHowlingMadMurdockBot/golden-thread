#!/usr/bin/env python3
"""gt_approval: a portable verifier for device-bound approval keys (help/approval-protocol.md, protocol version 1).

Standalone by design, so any app can vendor this one file: Python 3.8+ standard library only, imports nothing from gt,
never touches the network, reads no file and no environment variable at import, and keeps no state. Every input is
passed in (the trust roots, the policy, the revocation list, the clock, what was already used); every output is a
plain dict the caller stores. Hostile input gives a refusal dict, never an exception.

    import gt_approval as ga
    ga.enrol("android-keystore", evidence, policy, now, revocation)  -> {"ok", "code", "record" | "detail"}
    ga.verify_assertion(record, assertion, binding, now, last_sign_count=None, used=None)
    ga.recheck_revocation(record, revocation, now, max_age=86400)
    ga.verify(request)        # one JSON-shaped request, the CLI's input: {"op": "enrol" | "assert" | "recheck", ...}

    python3 gt_approval.py verify < request.json     # prints the result; exit 0 ok, 1 refused, 2 bad input

Credential types (CREDENTIAL_TYPES): apple-secure-enclave, android-keystore, webauthn-device-bound; hardware-key is a
reserved name. Crypto is verification only (ECDSA P-256 / P-384, RSA PKCS#1 v1.5 with SHA-256/384/512), in pure Python:
it handles public data only, so its timing leaks nothing secret.

Source labels in comments: [V] checked against the cited official page on 2026-11-12; [U] unverified (background
knowledge, or the official page does not say); [D] a design choice of this protocol."""
import base64
import calendar
import hashlib
import hmac
import json
import sys

PROTOCOL_VERSION = 1
STATEMENT_DS = b"gt-approval-protocol\x00"          # [D] domain separator of the approval statement M
ASSERT_DS = b"gt-approval-assert\x00"               # [D] domain separator of a raw-envelope signature
KEY_DESCRIPTION_OID = "1.3.6.1.4.1.11129.2.1.17"    # [V] source.android.com keystore/attestation
DECISIONS = ("allow", "deny")
MAX_CHAIN, MAX_CERT, MAX_REQUEST = 10, 16384, 262144
DEFAULT_REVOCATION_MAX_AGE = 86400                  # [V] the status endpoint served Cache-Control max-age=86400


class Refusal(Exception):
    """A refusal with a stable error code (help/approval-protocol.md, Error codes) and a human detail."""

    def __init__(self, code, detail=""):
        super().__init__(code)
        self.code, self.detail = code, detail


def _need(cond, code, detail=""):
    if not cond:
        raise Refusal(code, detail)


# ---------------------------------------------------------------------------------------------------------------------
# Encodings
# ---------------------------------------------------------------------------------------------------------------------
def b64u(b):
    return base64.urlsafe_b64encode(bytes(b)).rstrip(b"=").decode("ascii")


def unb64u(s, most):
    """Strict canonical unpadded base64url of at most `most` bytes, else Refusal(bad-encoding)."""
    _need(isinstance(s, str) and len(s) <= (most * 4 + 2) // 3 and len(s) % 4 != 1, "bad-encoding", "not base64url")
    _need(all(c.isascii() and (c.isalnum() or c in "-_") for c in s), "bad-encoding", "not base64url")
    b = base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
    _need(b64u(b) == s, "bad-encoding", "not canonical base64url")
    return b


def unb64(s, most):
    """Strict standard base64 (padding required) of at most `most` bytes: how Android's Base64.NO_WRAP writes DER."""
    _need(isinstance(s, str) and 0 < len(s) <= (most + 2) // 3 * 4 and len(s) % 4 == 0, "bad-encoding", "not base64")
    try:
        b = base64.b64decode(s, validate=True)
    except (ValueError, TypeError):
        raise Refusal("bad-encoding", "not base64")
    _need(base64.b64encode(b).decode() == s, "bad-encoding", "not canonical base64")
    return b


def pem_or_b64_der(s):
    """A certificate given as PEM text or as standard base64 DER -> DER bytes."""
    _need(isinstance(s, str), "bad-input", "a certificate is not text")
    if "-----BEGIN CERTIFICATE-----" in s:
        body = s.split("-----BEGIN CERTIFICATE-----", 1)[1].split("-----END CERTIFICATE-----", 1)[0]
        s = "".join(body.split())
    return unb64(s, MAX_CERT)


def load_roots(text):
    """The roots data file (google_attestation_roots.json) as text -> its PEM strings. The caller reads the file."""
    d = json.loads(text)
    _need(isinstance(d, dict) and d.get("schema") == "gt-approval-roots" and isinstance(d.get("roots"), list),
          "bad-input", "not a gt-approval-roots file")
    return [r["pem"] for r in d["roots"]]


# ---------------------------------------------------------------------------------------------------------------------
# The statement M and its challenge (protocol v1) [D]
# ---------------------------------------------------------------------------------------------------------------------
def _text_field(v, name, most=255):
    _need(isinstance(v, str) and v, "bad-input", f"{name} is not text")
    b = v.encode("utf-8")
    _need(len(b) <= most and "\x00" not in v and v.isprintable(), "bad-input", f"{name} is too long or not printable")
    return b


def _lp(b):
    return len(b).to_bytes(2, "big") + b


def statement_bytes(st):
    """M = DS || u8(version) || lp(request_id) || lp(action_hash) || lp(nonce) || u64be(expires) || lp(client_id)
    || lp(decision), lp(x) = u16be(len x) || x. action_hash is 32 bytes (64 lower-case hex); expires is Unix seconds."""
    _need(isinstance(st, dict), "bad-input", "the statement is not an object")
    want = {"client_id", "request_id", "action_hash", "nonce", "decision", "expires"}
    _need(set(st) == want, "bad-input", "the statement's keys are not exactly " + ", ".join(sorted(want)))
    h = st["action_hash"]
    _need(isinstance(h, str) and len(h) == 64 and all(c in "0123456789abcdef" for c in h), "bad-input",
          "action_hash is not 64 lower-case hex digits")
    _need(st["decision"] in DECISIONS, "bad-input", "decision is not allow or deny")
    e = st["expires"]
    _need(type(e) is int and 0 <= e < 2 ** 63, "bad-input", "expires is not Unix seconds")
    return (STATEMENT_DS + bytes([PROTOCOL_VERSION]) + _lp(_text_field(st["request_id"], "request_id"))
            + _lp(bytes.fromhex(h)) + _lp(_text_field(st["nonce"], "nonce")) + e.to_bytes(8, "big")
            + _lp(_text_field(st["client_id"], "client_id")) + _lp(st["decision"].encode()))


def challenge(st):
    """C = SHA-256(M): what the client signs (directly in the raw envelope, as clientDataJSON.challenge in WebAuthn)."""
    return hashlib.sha256(statement_bytes(st)).digest()


def challenge_b64u(st):
    return b64u(challenge(st))


def raw_tbs(c):
    """The bytes a raw-envelope signature covers: ASSERT_DS || u8(version) || C (32 bytes)."""
    return ASSERT_DS + bytes([PROTOCOL_VERSION]) + bytes(c)


# ---------------------------------------------------------------------------------------------------------------------
# DER reader (strict: definite minimal lengths, minimal tag numbers)
# ---------------------------------------------------------------------------------------------------------------------
def der_tlv(b, i, end):
    """-> (class, constructed, tag number, content start, content end, next index)."""
    _need(0 <= i < end <= len(b), "bad-der", "cut short")
    t = b[i]
    i += 1
    cls, cons, num = t >> 6, bool(t & 0x20), t & 0x1F
    if num == 0x1F:
        num = 0
        for k in range(4):
            _need(i < end, "bad-der", "tag cut short")
            c = b[i]
            i += 1
            _need(not (k == 0 and c == 0x80), "bad-der", "tag number with a leading zero")
            num = num << 7 | (c & 0x7F)
            if not c & 0x80:
                break
        else:
            raise Refusal("bad-der", "tag number too long")
        _need(num >= 31, "bad-der", "high-tag form for a low tag number")
    _need(i < end, "bad-der", "length cut short")
    ln = b[i]
    i += 1
    if ln & 0x80:
        n = ln & 0x7F
        _need(0 < n <= 4 and i + n <= end, "bad-der", "indefinite or oversized length")
        _need(b[i] != 0, "bad-der", "length with a leading zero")
        ln = int.from_bytes(b[i:i + n], "big")
        _need(ln >= 128, "bad-der", "long form for a short length")
        i += n
    _need(i + ln <= end, "bad-der", "content cut short")
    return cls, cons, num, i, i + ln, i + ln


def der_items(b, start, end):
    """The TLVs between start and end: [(class, constructed, number, s, e, header start)]."""
    out, i = [], start
    while i < end:
        cls, cons, num, s, e, i2 = der_tlv(b, i, end)
        out.append((cls, cons, num, s, e, i))
        i = i2
        _need(len(out) <= 256, "bad-der", "too many items")
    return out


def _expect(item, num, cons=None, cls=0):
    _need(item[0] == cls and item[2] == num and (cons is None or item[1] == cons), "bad-der",
          f"expected tag {cls}:{num}, found {item[0]}:{item[2]}")
    return item


def der_one(b, start=0, end=None):
    end = len(b) if end is None else end
    items = der_items(b, start, end)
    _need(len(items) == 1, "bad-der", "not exactly one item")
    return items[0]


def der_int(b, it, minimal=False):
    _expect(it, 2, False)
    v = b[it[3]:it[4]]
    _need(len(v) > 0, "bad-der", "empty INTEGER")
    if minimal:
        _need(len(v) == 1 or not (v[0] == 0 and v[1] < 0x80 or v[0] == 0xFF and v[1] >= 0x80), "bad-der",
              "INTEGER not minimally encoded")
    return int.from_bytes(v, "big", signed=True)


def der_enum(b, it):
    _expect(it, 10, False)
    return int.from_bytes(b[it[3]:it[4]], "big", signed=True)


def der_oid(b, it):
    _expect(it, 6, False)
    v = b[it[3]:it[4]]
    _need(v and not v[-1] & 0x80, "bad-der", "bad OID")
    out, n = [], 0
    for c in v:
        n = n << 7 | (c & 0x7F)
        if not c & 0x80:
            out.append(n)
            n = 0
    first = 0 if out[0] < 40 else 1 if out[0] < 80 else 2
    return ".".join(str(x) for x in [first, out[0] - 40 * first] + out[1:])


def der_bool(b, it):
    _expect(it, 1, False)
    v = b[it[3]:it[4]]
    _need(v in (b"\x00", b"\xff"), "bad-der", "BOOLEAN not DER")
    return v == b"\xff"


def der_octets(b, it):
    _expect(it, 4, False)
    return bytes(b[it[3]:it[4]])


def der_bits(b, it):
    _expect(it, 3, False)
    _need(it[4] > it[3] and b[it[3]] == 0, "bad-der", "BIT STRING with unused bits")
    return bytes(b[it[3] + 1:it[4]])


def der_time(b, it):
    s = bytes(b[it[3]:it[4]]).decode("ascii", "replace")
    if it[2] == 23:                                 # UTCTime YYMMDDHHMMSSZ
        _need(len(s) == 13 and s.endswith("Z") and s[:12].isdigit(), "bad-certificate", "bad UTCTime")
        y = int(s[:2])
        y += 2000 if y < 50 else 1900
        s = str(y) + s[2:]
    else:
        _expect(it, 24, False)
        _need(len(s) == 15 and s.endswith("Z") and s[:14].isdigit(), "bad-certificate", "bad GeneralizedTime")
    try:
        return calendar.timegm((int(s[:4]), int(s[4:6]), int(s[6:8]), int(s[8:10]), int(s[10:12]), int(s[12:14])))
    except (ValueError, OverflowError):
        raise Refusal("bad-certificate", "bad time")


# ---------------------------------------------------------------------------------------------------------------------
# Elliptic curves and RSA (verification only)
# ---------------------------------------------------------------------------------------------------------------------
class Curve:
    def __init__(self, name, oid, p, a, b, gx, gy, n, size):
        self.name, self.oid, self.p, self.a, self.b, self.gx, self.gy, self.n, self.size = name, oid, p, a, b, gx, gy, n, size


P256 = Curve("P-256", "1.2.840.10045.3.1.7", 2 ** 256 - 2 ** 224 + 2 ** 192 + 2 ** 96 - 1, -3,
             0x5ac635d8aa3a93e7b3ebbd55769886bc651d06b0cc53b0f63bce3c3e27d2604b,
             0x6b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c296,
             0x4fe342e2fe1a7f9b8ee7eb4a7c0f9e162bce33576b315ececbb6406837bf51f5,
             0xffffffff00000000ffffffffffffffffbce6faada7179e84f3b9cac2fc632551, 32)
P384 = Curve("P-384", "1.3.132.0.34", 2 ** 384 - 2 ** 128 - 2 ** 96 + 2 ** 32 - 1, -3,
             0xb3312fa7e23ee7e4988e056be3f82d19181d9c6efe8141120314088f5013875ac656398d8a2ed19d2a85c8edd3ec2aef,
             0xaa87ca22be8b05378eb1c71ef320ad746e1d3b628ba79b9859f741e082542a385502f25dbf55296c3a545e3872760ab7,
             0x3617de4a96262c6f5d9e98bf9292dc29f8f41dbd289a147ce9da3113b5f0b8c00a60b1ce1d7e819d7a431d7c90ea0e5f,
             0xffffffffffffffffffffffffffffffffffffffffffffffffc7634d81f4372ddf581a0db248b0a77aecec196accc52973, 48)
CURVES = {P256.oid: P256, P384.oid: P384}
HASHES = {"sha256": (hashlib.sha256, bytes.fromhex("3031300d060960864801650304020105000420")),
          "sha384": (hashlib.sha384, bytes.fromhex("3041300d060960864801650304020205000430")),
          "sha512": (hashlib.sha512, bytes.fromhex("3051300d060960864801650304020305000440"))}
SIG_ALGS = {"1.2.840.10045.4.3.2": ("ec", "sha256"), "1.2.840.10045.4.3.3": ("ec", "sha384"),
            "1.2.840.10045.4.3.4": ("ec", "sha512"), "1.2.840.113549.1.1.11": ("rsa", "sha256"),
            "1.2.840.113549.1.1.12": ("rsa", "sha384"), "1.2.840.113549.1.1.13": ("rsa", "sha512")}


def _on_curve(c, x, y):
    return 0 <= x < c.p and 0 <= y < c.p and (y * y - (x * x * x + c.a * x + c.b)) % c.p == 0


def _dbl(c, P):
    X, Y, Z = P
    if Z == 0 or Y == 0:
        return (0, 1, 0)
    p = c.p
    YY, ZZ = Y * Y % p, Z * Z % p
    S, M = 4 * X * YY % p, (3 * X * X + c.a * ZZ * ZZ) % p
    X3 = (M * M - 2 * S) % p
    return X3, (M * (S - X3) - 8 * YY * YY) % p, 2 * Y * Z % p


def _add(c, P, Q):
    if P[2] == 0:
        return Q
    if Q[2] == 0:
        return P
    p = c.p
    Z1Z1, Z2Z2 = P[2] * P[2] % p, Q[2] * Q[2] % p
    U1, U2 = P[0] * Z2Z2 % p, Q[0] * Z1Z1 % p
    S1, S2 = P[1] * Q[2] * Z2Z2 % p, Q[1] * P[2] * Z1Z1 % p
    if U1 == U2:
        return _dbl(c, P) if S1 == S2 else (0, 1, 0)
    H, R = (U2 - U1) % p, (S2 - S1) % p
    HH = H * H % p
    HHH, V = H * HH % p, U1 * HH % p
    X3 = (R * R - HHH - 2 * V) % p
    return X3, (R * (V - X3) - S1 * HHH) % p, P[2] * Q[2] * H % p


def _mul(c, k, P):
    R = (0, 1, 0)
    for bit in bin(k)[2:]:
        R = _dbl(c, R)
        if bit == "1":
            R = _add(c, R, P)
    return R


def _shamir(c, u1, P, u2, Q):
    PQ, R = _add(c, P, Q), (0, 1, 0)
    for i in range(max(u1.bit_length(), u2.bit_length()) - 1, -1, -1):
        R = _dbl(c, R)
        b1, b2 = u1 >> i & 1, u2 >> i & 1
        if b1 and b2:
            R = _add(c, R, PQ)
        elif b1:
            R = _add(c, R, P)
        elif b2:
            R = _add(c, R, Q)
    return R


def ecdsa_verify(c, point, hash_name, msg, r, s):
    """ECDSA over curve c: `point` is the uncompressed public point (04 || X || Y). High-S is ACCEPTED [D]:
    Android Keystore does not normalise S, and nothing in this protocol uses signature bytes as an identity."""
    if not (isinstance(point, (bytes, bytearray)) and len(point) == 1 + 2 * c.size and point[0] == 4):
        return False
    x, y = int.from_bytes(point[1:1 + c.size], "big"), int.from_bytes(point[1 + c.size:], "big")
    if not _on_curve(c, x, y) or not (0 < r < c.n and 0 < s < c.n):
        return False
    h = HASHES[hash_name][0](msg).digest()
    e = int.from_bytes(h, "big") >> max(0, 8 * len(h) - c.n.bit_length())
    w = pow(s, -1, c.n)
    X, Y, Z = _shamir(c, e * w % c.n, (c.gx, c.gy, 1), r * w % c.n, (x, y, 1))
    if Z % c.p == 0:
        return False
    zi = pow(Z, -1, c.p)
    return (X * zi * zi % c.p) % c.n == r


def rsa_pkcs1_verify(n, e, hash_name, msg, sig):
    """RSASSA-PKCS1-v1_5 verification; a modulus under 2048 bits or an even/small exponent is refused."""
    k = (n.bit_length() + 7) // 8
    if n.bit_length() < 2048 or e < 3 or e % 2 == 0 or len(sig) != k:
        return False
    s = int.from_bytes(sig, "big")
    if s >= n:
        return False
    fn, prefix = HASHES[hash_name]
    t = prefix + fn(msg).digest()
    if k < len(t) + 11:
        return False
    want = b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t
    return hmac.compare_digest(pow(s, e, n).to_bytes(k, "big"), want)


def ecdsa_der_decode(sig):
    """Strict DER ECDSA-Sig-Value -> (r, s); anything not canonical DER is Refusal(bad-signature-encoding)."""
    try:
        it = der_one(sig)
        _expect(it, 16, True)
        a, b = der_items(sig, it[3], it[4])
        r, s = der_int(sig, a, minimal=True), der_int(sig, b, minimal=True)
    except (Refusal, ValueError):
        raise Refusal("bad-signature-encoding", "the signature is not strict DER")
    _need(r > 0 and s > 0, "bad-signature-encoding", "r or s is not positive")
    return r, s


def _sig_rs(sig, fmt, c):
    if fmt == "der":
        return ecdsa_der_decode(sig)
    _need(fmt == "raw" and len(sig) == 2 * c.size, "bad-signature-encoding", "a raw signature is r || s, 64 bytes")
    return int.from_bytes(sig[:c.size], "big"), int.from_bytes(sig[c.size:], "big")


# ---------------------------------------------------------------------------------------------------------------------
# X.509
# ---------------------------------------------------------------------------------------------------------------------
def _spki(b, it):
    _expect(it, 16, True)
    alg, bits = der_items(b, it[3], it[4])
    a = der_items(b, alg[3], alg[4])
    oid, key = der_oid(b, a[0]), der_bits(b, bits)
    if oid == "1.2.840.10045.2.1":                  # id-ecPublicKey
        _need(len(a) == 2, "bad-certificate", "EC key without a named curve")
        curve = CURVES.get(der_oid(b, a[1]))
        _need(curve is not None, "unsupported-algorithm", "an EC curve other than P-256 or P-384")
        _need(len(key) == 1 + 2 * curve.size and key[0] == 4, "bad-certificate", "not an uncompressed EC point")
        _need(_on_curve(curve, int.from_bytes(key[1:1 + curve.size], "big"), int.from_bytes(key[1 + curve.size:], "big")),
              "bad-certificate", "the EC point is not on the curve")
        return {"kind": "ec", "curve": curve, "point": key}
    if oid == "1.2.840.113549.1.1.1":               # rsaEncryption
        k = der_one(key)
        _expect(k, 16, True)
        n_, e_ = der_items(key, k[3], k[4])
        return {"kind": "rsa", "n": der_int(key, n_), "e": der_int(key, e_)}
    raise Refusal("unsupported-algorithm", f"a public key of type {oid}")


def parse_certificate(der):
    """DER X.509 v3 certificate -> dict (tbs, signature, names, validity, key, extensions {oid: (critical, value)})."""
    try:
        _need(isinstance(der, (bytes, bytearray)) and 0 < len(der) <= MAX_CERT, "bad-certificate", "size")
        top = der_one(der)
        _expect(top, 16, True)
        tbs, alg, sig = der_items(der, top[3], top[4])
        f = der_items(der, tbs[3], tbs[4])
        i = 0
        version = 0
        if f[0][0] == 2 and f[0][2] == 0:
            version = der_int(der, der_one(der, f[0][3], f[0][4]))
            i = 1
        serial, inner_alg, issuer, validity, subject, spki = f[i:i + 6]
        _need(bytes(der[inner_alg[5]:inner_alg[4]]) == bytes(der[alg[5]:alg[4]]), "bad-certificate",
              "the signature algorithm differs inside and outside")
        nb, na = der_items(der, validity[3], validity[4])
        exts = {}
        for x in f[i + 6:]:
            if x[0] == 2 and x[2] == 3:
                _need(version == 2, "bad-certificate", "extensions in a certificate that is not v3")
                seq = der_one(der, x[3], x[4])
                for e in der_items(der, seq[3], seq[4]):
                    parts = der_items(der, e[3], e[4])
                    oid = der_oid(der, parts[0])
                    crit = der_bool(der, parts[1]) if len(parts) == 3 else False
                    _need(oid not in exts, "bad-certificate", "an extension appears twice")
                    exts[oid] = (crit, der_octets(der, parts[-1]))
        alg_items = der_items(der, alg[3], alg[4])
        return {"der": bytes(der), "tbs": bytes(der[tbs[5]:tbs[4]]), "sig_alg": der_oid(der, alg_items[0]),
                "signature": der_bits(der, sig), "serial": der_int(der, serial),
                "issuer": bytes(der[issuer[5]:issuer[4]]), "subject": bytes(der[subject[5]:subject[4]]),
                "not_before": der_time(der, nb), "not_after": der_time(der, na),
                "spki": bytes(der[spki[5]:spki[4]]), "key": _spki(der, spki), "extensions": exts}
    except Refusal as e:
        if e.code in ("unsupported-algorithm",):
            raise
        raise Refusal("bad-certificate", e.detail)
    except (ValueError, IndexError, TypeError):
        raise Refusal("bad-certificate", "the certificate does not parse")


def cert_signed_by(child, parent):
    alg = SIG_ALGS.get(child["sig_alg"])
    _need(alg is not None, "unsupported-algorithm", f"signature algorithm {child['sig_alg']}")
    kind, hn = alg
    key = parent["key"]
    if kind == "ec":
        if key["kind"] != "ec":
            return False
        try:
            r, s = ecdsa_der_decode(child["signature"])
        except Refusal:
            return False
        return ecdsa_verify(key["curve"], key["point"], hn, child["tbs"], r, s)
    return key["kind"] == "rsa" and rsa_pkcs1_verify(key["n"], key["e"], hn, child["tbs"], child["signature"])


def serial_hex(n):
    """A serial as the status list keys it: lower-case hex, no leading zeros [V]."""
    return format(n, "x")


def _revocation_check(serials, revocation, now, max_age):
    _need(isinstance(revocation, dict) and isinstance(revocation.get("entries"), dict), "revocation-missing",
          "no revocation status list was given")
    at = revocation.get("fetched_at")
    _need(type(at) is int, "revocation-missing", "the status list has no fetched_at (Unix seconds)")
    _need(at <= now + 300 and now - at <= max_age, "revocation-stale",
          f"the status list is {now - at} s old; the limit is {max_age} s")
    for s in serials:
        e = revocation["entries"].get(s)
        if e is not None:                           # [V] any listed status (REVOKED, SUSPENDED) is not valid
            st = e.get("status") if isinstance(e, dict) else e
            raise Refusal("revoked", f"certificate {s} is {str(st)[:20]}")


# ---------------------------------------------------------------------------------------------------------------------
# Android Key Attestation (KeyDescription) [V field names and tags: source.android.com keystore/attestation]
# ---------------------------------------------------------------------------------------------------------------------
_INT_TAGS = {2, 3, 10, 200, 400, 401, 402, 405, 504, 505, 701, 702, 705, 706, 718, 719}
_SET_TAGS = {1, 4, 5, 6, 203}
_NULL_TAGS = {303, 305, 503, 506, 507, 508, 509, 720}
_OCTET_TAGS = {709, 710, 711, 712, 713, 714, 715, 716, 717, 723, 724}
# Values from the KeyMint AIDL, not on the attestation page [U]: KeyPurpose SIGN=2, VERIFY=3; Algorithm EC=3;
# EcCurve P_256=1; Digest SHA_2_256=4; KeyOrigin GENERATED=0; HardwareAuthenticatorType PASSWORD=1, FINGERPRINT=2
# (KeyProperties.AUTH_BIOMETRIC_STRONG maps to FINGERPRINT, AUTH_DEVICE_CREDENTIAL to PASSWORD).
PURPOSE_SIGN, PURPOSE_VERIFY, ALG_EC, CURVE_P256, ORIGIN_GENERATED, AUTH_PASSWORD, AUTH_FINGERPRINT = 2, 3, 3, 1, 0, 1, 2
LEVELS = {0: "software", 1: "tee", 2: "strongbox"}   # [V] SecurityLevel


def _auth_list(b, it):
    _expect(it, 16, True)
    out, last = {}, -1
    for x in der_items(b, it[3], it[4]):
        _need(x[0] == 2 and x[1], "bad-extension", "an AuthorizationList entry is not [n] EXPLICIT")
        tag = x[2]
        _need(tag > last, "bad-extension", "AuthorizationList tags out of order or repeated")
        last = tag
        inner = der_one(b, x[3], x[4])
        if tag in _INT_TAGS:
            out[tag] = der_int(b, inner)
        elif tag in _SET_TAGS:
            _expect(inner, 17, True)
            out[tag] = {der_int(b, y) for y in der_items(b, inner[3], inner[4])}
        elif tag in _NULL_TAGS:
            _expect(inner, 5, False)
            _need(inner[3] == inner[4], "bad-extension", "NULL with content")
            out[tag] = True
        elif tag in _OCTET_TAGS:
            out[tag] = der_octets(b, inner)
        elif tag == 704:                            # RootOfTrust
            _expect(inner, 16, True)
            r = der_items(b, inner[3], inner[4])
            _need(len(r) >= 3, "bad-extension", "RootOfTrust is too short")
            out[tag] = {"verified_boot_key": der_octets(b, r[0]), "device_locked": der_bool(b, r[1]),
                        "verified_boot_state": der_enum(b, r[2])}
        else:                                       # an unknown tag: kept raw, never trusted
            out[tag] = bytes(b[inner[5]:inner[4]])
    return out


def parse_key_description(ext):
    """The KeyDescription extension value (DER) -> dict; Refusal(bad-extension) on anything malformed."""
    try:
        top = der_one(ext)
        _expect(top, 16, True)
        f = der_items(ext, top[3], top[4])
        _need(len(f) >= 8, "bad-extension", "KeyDescription is too short")
        return {"attestation_version": der_int(ext, f[0]), "attestation_security_level": der_enum(ext, f[1]),
                "keymint_version": der_int(ext, f[2]), "keymint_security_level": der_enum(ext, f[3]),
                "challenge": der_octets(ext, f[4]), "unique_id": der_octets(ext, f[5]),
                "software_enforced": _auth_list(ext, f[6]), "hardware_enforced": _auth_list(ext, f[7])}
    except Refusal as e:
        raise Refusal("bad-extension", e.detail)
    except (ValueError, IndexError, TypeError):
        raise Refusal("bad-extension", "KeyDescription does not parse")


def parse_application_id(raw):
    """AttestationApplicationId (the inner DER of tag 709) -> {packages: [(name, version)], digests: [hex]} [V]."""
    try:
        top = der_one(raw)
        _expect(top, 16, True)
        pk, dg = der_items(raw, top[3], top[4])[:2]
        _expect(pk, 17, True)
        _expect(dg, 17, True)
        pkgs = []
        for p in der_items(raw, pk[3], pk[4]):
            n, v = der_items(raw, p[3], p[4])[:2]
            pkgs.append((der_octets(raw, n).decode("utf-8"), der_int(raw, v)))
        return {"packages": pkgs, "digests": [der_octets(raw, d).hex() for d in der_items(raw, dg[3], dg[4])]}
    except (Refusal, ValueError, IndexError, UnicodeDecodeError):
        raise Refusal("bad-extension", "attestationApplicationId does not parse")


def _policy_bool(policy, key, default):
    v = policy.get(key, default)
    _need(isinstance(v, bool), "bad-input", f"policy.{key} is not true or false")
    return v


def _verify_chain(ders, roots, now, policy):
    certs = [parse_certificate(d) for d in ders]
    for child, parent in zip(certs, certs[1:]):
        _need(child["issuer"] == parent["subject"], "chain-broken", "an issuer is not the next certificate's subject")
        _need(cert_signed_by(child, parent), "chain-broken", "a certificate is not signed by the next one")
    pinned = [parse_certificate(pem_or_b64_der(r)) for r in roots]
    top = certs[-1]
    anchor = next((r for r in pinned if r["spki"] == top["spki"]), None)
    if anchor is not None:                          # [V] trust is by the root's public key
        _need(cert_signed_by(top, top), "chain-broken", "the root does not verify its own signature")
    else:                                           # the chain may stop just below a pinned root
        anchor = next((r for r in pinned if r["subject"] == top["issuer"] and cert_signed_by(top, r)), None)
        _need(anchor is not None, "untrusted-root", "the chain does not end at a pinned root")
        certs = certs + [anchor]
    if not _policy_bool(policy, "allow_expired_factory_certs", False):
        # [V] Google says factory certs under the RSA root stay trustworthy after expiry and RKP certs must be
        # checked; [D] this verifier checks every certificate's validity unless the caller opts out.
        for c in certs:
            _need(now >= c["not_before"], "cert-not-yet-valid", "a certificate is not valid yet")
            _need(now <= c["not_after"], "cert-expired", "a certificate has expired")
    return certs


def _android_enrol(evidence, policy, now, revocation):
    _need(set(evidence) == {"v", "type", "endpoint", "chain", "key_info"} and evidence["v"] == 1
          and evidence["type"] == "android-keystore", "bad-evidence", "not an android-keystore enrolment file")
    if "client_id" in policy:
        _need(evidence["endpoint"] == policy["client_id"], "bad-evidence", "the file is for another client")
    chain = evidence["chain"]
    _need(isinstance(chain, list) and 0 < len(chain) <= MAX_CHAIN, "bad-evidence", "chain is not 1-10 certificates")
    roots = policy.get("roots")
    _need(isinstance(roots, list) and roots, "bad-input", "policy.roots is empty: pass the pinned roots")
    want = unb64u(policy.get("challenge"), 128)
    certs = _verify_chain([unb64(c, MAX_CERT) for c in chain], roots, now, policy)
    max_age = policy.get("revocation_max_age", DEFAULT_REVOCATION_MAX_AGE)
    _need(type(max_age) is int and max_age > 0, "bad-input", "policy.revocation_max_age is not seconds")
    serials = [serial_hex(c["serial"]) for c in certs]
    _revocation_check(serials, revocation, now, max_age)
    # [V] only the first KeyDescription from the root counts; [D] it must be in the leaf, the key we pin.
    idx = next((i for i in range(len(certs) - 1, -1, -1) if KEY_DESCRIPTION_OID in certs[i]["extensions"]), None)
    _need(idx is not None, "no-attestation-extension", "no certificate carries the key attestation extension")
    _need(idx == 0, "attestation-not-leaf", "the attested certificate is not the leaf (an extended chain)")
    kd = parse_key_description(certs[0]["extensions"][KEY_DESCRIPTION_OID][1])
    leaf_key = certs[0]["key"]
    _need(leaf_key["kind"] == "ec" and leaf_key["curve"] is P256, "key-not-ec-p256", "the attested key is not EC P-256")
    _need(kd["attestation_version"] >= policy.get("min_attestation_version", 3), "attestation-version-too-old",
          f"attestationVersion {kd['attestation_version']}")
    lv, kmlv = kd["attestation_security_level"], kd["keymint_security_level"]
    _need(lv in (1, 2) and kmlv in (1, 2), "software-security-level", "the key is not in TEE or StrongBox")
    floor = {"tee": 1, "strongbox": 2}.get(policy.get("min_security_level", "tee"))
    _need(floor is not None, "bad-input", "policy.min_security_level is not tee or strongbox")
    _need(lv >= floor and kmlv >= floor, "security-level-too-low", f"the key is {LEVELS[lv]}")
    _need(hmac.compare_digest(kd["challenge"], want), "challenge-mismatch", "attestationChallenge is not the pairing nonce")
    hw, sw = kd["hardware_enforced"], kd["software_enforced"]
    _need(503 not in hw and 503 not in sw, "auth-not-required", "noAuthRequired is set")
    _need(hw.get(1) in ({PURPOSE_SIGN}, {PURPOSE_SIGN, PURPOSE_VERIFY}), "wrong-key-properties", "purpose is not sign")
    _need(hw.get(2) == ALG_EC and hw.get(10) == CURVE_P256 and hw.get(3) == 256, "wrong-key-properties",
          "the hardware-enforced algorithm is not EC P-256")
    _need(hw.get(702) == ORIGIN_GENERATED, "key-not-generated", "the key was imported, not generated in hardware")
    _need(504 in hw, "auth-not-required", "no hardware-enforced userAuthType")
    _need(hw[504] == AUTH_FINGERPRINT, "auth-type-not-biometric-strong",
          f"userAuthType {hw[504]}: only biometric (BIOMETRIC_STRONG), no device credential")      # [U] bit values
    for tag in (505,):                              # [U] a per-use key (timeout 0) carries no authTimeout
        _need(hw.get(tag, sw.get(tag, 0)) == 0, "auth-not-per-use", "authTimeout is set: not authentication per use")
    _need(506 not in hw and 506 not in sw, "auth-not-per-use", "allowWhileOnBody extends the authentication")
    # NOT ATTESTED [V: no KeyDescription tag records it; userSecureId 502 never appears in attestations]: whether a
    # new biometric enrolment invalidates the key. A biometric-only key is invalidated by default [V, developer page];
    # [D] the app must also report KeyInfo.isInvalidatedByBiometricEnrollment() as key_info, and the policy needs it.
    if _policy_bool(policy, "require_invalidate_on_enrolment", True):
        ki = evidence["key_info"]
        _need(isinstance(ki, dict) and ki.get("invalidated_by_biometric_enrollment") is True,
              "not-invalidated-on-enrolment", "the app reports the key survives a new biometric enrolment")
    rot = hw.get(704)
    if _policy_bool(policy, "require_verified_boot", True):
        _need(isinstance(rot, dict), "boot-not-verified", "no hardware-enforced rootOfTrust")
        _need(rot["device_locked"] is True, "bootloader-unlocked", "the bootloader is unlocked")
        _need(rot["verified_boot_state"] == 0, "boot-not-verified", "verifiedBootState is not Verified")
    raw_app = sw.get(709, hw.get(709))
    _need(raw_app is not None, "app-not-allowed", "no attestationApplicationId")
    app = parse_application_id(raw_app)
    allowed = policy.get("allowed_apps")
    _need(isinstance(allowed, list) and allowed, "bad-input", "policy.allowed_apps is empty")
    ok = len(app["packages"]) == 1 and app["digests"] and any(
        isinstance(a, dict) and a.get("package") == app["packages"][0][0]
        and set(app["digests"]) <= set(a.get("signing_cert_sha256") or []) for a in allowed)
    _need(ok, "app-not-allowed", "the key's app (package and signing certificate) is not on the allow-list")
    pt = leaf_key["point"]
    rec = _record("android-keystore", pt, policy)
    rec["attestation"] = {"security_level": LEVELS[lv], "attestation_version": kd["attestation_version"],
                          "keymint_version": kd["keymint_version"], "package": app["packages"][0][0],
                          "package_version": app["packages"][0][1], "signing_cert_sha256": sorted(app["digests"]),
                          "device_locked": rot["device_locked"] if rot else None,
                          "verified_boot_state": rot["verified_boot_state"] if rot else None,
                          "os_version": hw.get(705), "os_patch_level": hw.get(706), "chain_serials": serials,
                          "root_spki_sha256": hashlib.sha256(certs[-1]["spki"]).hexdigest()}
    return rec


def _record(typ, pt, policy, cred=None):
    cred = cred or hashlib.sha256(pt).digest()
    rec = {"type": typ, "alg": -7, "cred_id": b64u(cred), "x": b64u(pt[1:33]), "y": b64u(pt[33:65]), "sign_count": 0,
           "fingerprint": hashlib.sha256(cred).hexdigest()[:16]}
    for k in ("rp_id", "origin"):
        if k in policy:
            _need(isinstance(policy[k], str) and policy[k], "bad-input", f"policy.{k} is not text")
            rec[k] = policy[k]
    return rec


# ---------------------------------------------------------------------------------------------------------------------
# WebAuthn-shaped evidence (apple-secure-enclave, webauthn-device-bound; android-keystore assertions may use it)
# ---------------------------------------------------------------------------------------------------------------------
WA_UP, WA_UV, WA_BE, WA_AT, WA_ED = 0x01, 0x04, 0x08, 0x40, 0x80


def _cbor(buf, i=0, depth=0):
    """The CBOR WebAuthn needs: unsigned/negative ints, byte/text strings, arrays, maps (int/text keys, never twice),
    false/true/null; definite lengths; at most 8 deep and 64 items."""
    _need(depth <= 8 and i < len(buf), "bad-evidence", "cbor: too deep or cut short")
    mt, ai, i = buf[i] >> 5, buf[i] & 31, i + 1
    if ai < 24:
        n = ai
    else:
        _need(ai <= 27, "bad-evidence", "cbor: indefinite length")
        w = 1 << (ai - 24)
        _need(i + w <= len(buf), "bad-evidence", "cbor: cut short")
        n, i = int.from_bytes(buf[i:i + w], "big"), i + w
    if mt == 0:
        return n, i
    if mt == 1:
        return -1 - n, i
    if mt in (2, 3):
        _need(i + n <= len(buf), "bad-evidence", "cbor: cut short")
        b = bytes(buf[i:i + n])
        try:
            return (b if mt == 2 else b.decode("utf-8")), i + n
        except UnicodeDecodeError:
            raise Refusal("bad-evidence", "cbor: text is not UTF-8")
    if mt in (4, 5):
        _need(n <= 64, "bad-evidence", "cbor: too many items")
        if mt == 4:
            out = []
            for _ in range(n):
                v, i = _cbor(buf, i, depth + 1)
                out.append(v)
            return out, i
        out = {}
        for _ in range(n):
            k, i = _cbor(buf, i, depth + 1)
            _need(not isinstance(k, bool) and isinstance(k, (int, str)) and k not in out, "bad-evidence", "cbor: map key")
            out[k], i = _cbor(buf, i, depth + 1)
        return out, i
    _need(mt == 7 and ai in (20, 21, 22), "bad-evidence", "cbor: a tag, float or simple value")
    return {20: False, 21: True, 22: None}[ai], i


def _client_data(raw, kind, chal, origin):
    try:
        cd = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise Refusal("client-data-mismatch", "clientDataJSON is not JSON")
    _need(isinstance(cd, dict), "client-data-mismatch", "clientDataJSON is not an object")
    _need(cd.get("type") == kind, "client-data-mismatch", f"clientDataJSON type is not {kind}")
    got = cd.get("challenge")
    _need(isinstance(got, str) and got.isascii() and hmac.compare_digest(got.encode(), chal.encode()),
          "challenge-mismatch", "clientDataJSON challenge is not the expected one")
    _need(cd.get("origin") == origin, "client-data-mismatch", "clientDataJSON origin is not the enrolled one")
    _need(cd.get("crossOrigin") in (None, False), "client-data-mismatch", "a cross-origin ceremony")


def _flags(ad, rp_id, at, synced=False):
    _need(len(ad) >= 37, "bad-evidence", "authenticatorData is cut short")
    _need(hmac.compare_digest(ad[:32], hashlib.sha256(rp_id.encode()).digest()), "rp-id-mismatch",
          "the rp id hash is not the enrolled rp id's")
    f = ad[32]
    _need(f & WA_UP and f & WA_UV, "user-not-verified", "UP and UV are not both set")
    _need(synced or not f & WA_BE, "backup-eligible", "a synced (backup-eligible) credential: device-bound keys only")
    _need(bool(f & WA_AT) == at, "bad-evidence", "attested credential data where none belongs, or none where it must be")


def _webauthn_enrol(typ, evidence, policy, now, revocation):
    _need(set(evidence) == {"v", "endpoint", "cred_id", "client_data_json", "attestation_object"} and evidence["v"] == 1,
          "bad-evidence", "not a WebAuthn enrolment file")
    for k in ("origin", "rp_id", "challenge"):
        _need(isinstance(policy.get(k), str), "bad-input", f"policy.{k} is required")
    if "client_id" in policy:
        _need(evidence["endpoint"] == policy["client_id"], "bad-evidence", "the file is for another client")
    cred = unb64u(evidence["cred_id"], 255)
    cdj = unb64u(evidence["client_data_json"], 1024)
    att = unb64u(evidence["attestation_object"], 1536)
    _client_data(cdj, "webauthn.create", b64u(unb64u(policy["challenge"], 128)), policy["origin"])
    a, end = _cbor(att)
    _need(end == len(att), "bad-evidence", "bytes after the attestation object")
    # [D] fmt none only: neither the iOS app nor a browser passkey here sends an attestation statement.
    _need(isinstance(a, dict) and set(a) == {"fmt", "attStmt", "authData"} and a["fmt"] == "none" and a["attStmt"] == {}
          and isinstance(a["authData"], bytes), "bad-evidence", "the attestation is not fmt none with authData")
    ad = a["authData"]
    _flags(ad, policy["rp_id"], at=True, synced=typ == "webauthn-synced")
    n = int.from_bytes(ad[53:55], "big") if len(ad) >= 55 else -1
    _need(len(cred) >= 16 and n == len(cred) and ad[55:55 + n] == cred, "bad-evidence", "the attested credential id")
    key, end = _cbor(ad, 55 + n)
    if ad[32] & WA_ED:
        _, end = _cbor(ad, end)
    _need(end == len(ad), "bad-evidence", "bytes after the public key")
    _need(isinstance(key, dict) and set(key) == {1, 3, -1, -2, -3} and key[1] == 2 and key[3] == -7 and key[-1] == 1
          and isinstance(key[-2], bytes) and isinstance(key[-3], bytes) and len(key[-2]) == len(key[-3]) == 32,
          "key-not-ec-p256", "the key is not ES256 on P-256 (COSE kty 2, alg -7, crv 1)")
    pt = b"\x04" + key[-2] + key[-3]
    _need(_on_curve(P256, int.from_bytes(key[-2], "big"), int.from_bytes(key[-3], "big")), "key-not-ec-p256",
          "the public key is not on P-256")
    if typ == "apple-secure-enclave":               # MCCore WebAuthnShape: AAGUID zero, credential id = SHA-256(point)
        _need(ad[37:53] == b"\x00" * 16, "bad-evidence", "an apple-secure-enclave file has a zero AAGUID")
        _need(cred == hashlib.sha256(pt).digest(), "bad-evidence", "an apple-secure-enclave credential id is SHA-256(point)")
    rec = _record(typ, pt, policy, cred)
    rec["sign_count"] = int.from_bytes(ad[33:37], "big")
    return rec


# ---------------------------------------------------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------------------------------------------------
CREDENTIAL_TYPES = {
    # type: (enrol function, assertion envelopes it may use)
    "apple-secure-enclave": (lambda *a: _webauthn_enrol("apple-secure-enclave", *a), ("webauthn",)),
    "android-keystore": (_android_enrol, ("webauthn", "raw")),
    "webauthn-device-bound": (lambda *a: _webauthn_enrol("webauthn-device-bound", *a), ("webauthn",)),
    # owner 2026-11-16/26 (AA12): an account-bound synced passkey with user verification, for the phone relay only,
    # where the paired phone's own key signs the request too. Not a proof of a device-bound key.
    "webauthn-synced": (lambda *a: _webauthn_enrol("webauthn-synced", *a), ("webauthn",)),
    "hardware-key": None,                           # reserved name: not implemented, always refused
}


def _registry(typ):
    _need(isinstance(typ, str), "unknown-type", "the credential type is not text")
    _need(typ in CREDENTIAL_TYPES, "unknown-type", f"credential type {typ[:40]} is not in the registry")
    _need(CREDENTIAL_TYPES[typ] is not None, "reserved-type", f"credential type {typ} is reserved, not implemented")
    return CREDENTIAL_TYPES[typ]


def _now(now):
    _need(type(now) is int and now >= 0, "bad-input", "now is not Unix seconds")
    return now


def _result(fn):
    try:
        out = fn()
        out.update(ok=True, code="ok")
        return out
    except Refusal as e:
        return {"ok": False, "code": e.code, "detail": e.detail}
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError, RecursionError):
        return {"ok": False, "code": "bad-input", "detail": "the input does not have the protocol's shape"}


def enrol(cred_type, evidence, policy, now, revocation=None):
    """Enrolment (pairing): verify the evidence and return the record to PIN. Later approvals use only that record."""
    def run():
        fn = _registry(cred_type)[0]
        _need(isinstance(evidence, dict) and isinstance(policy, dict), "bad-input", "evidence and policy are objects")
        return {"record": fn(evidence, policy, _now(now), revocation)}
    return _result(run)


def verify_assertion(record, assertion, binding, now, last_sign_count=None, used=None):
    """One approval: `assertion` signed by the pinned `record` over the challenge from `binding` ({"statement": {...}}
    or {"challenge": b64u}). With a statement: refused at or after its expiry, or when its request_id or nonce is in
    `used`. -> {sign_count, consume: {request_id, nonce} | None, envelope}; the caller stores both."""
    def run():
        _need(isinstance(record, dict), "bad-input", "the record is not an object")
        envs = _registry(record.get("type"))[1]
        _need(record.get("alg") == -7, "bad-input", "the record's alg is not ES256 (-7)")
        pt = b"\x04" + unb64u(record.get("x"), 32) + unb64u(record.get("y"), 32)
        _need(isinstance(binding, dict) and len(binding) == 1, "bad-input", "binding is {statement} or {challenge}")
        consume = None
        t = _now(now)
        if "statement" in binding:
            st = binding["statement"]
            c = challenge(st)
            _need(t < st["expires"], "expired", "the approval window has closed")
            u = used if used is not None else {}
            _need(isinstance(u, dict), "bad-input", "used is {request_ids, nonces}")
            _need(st["request_id"] not in (u.get("request_ids") or ()), "replayed", "this request was already decided")
            _need(st["nonce"] not in (u.get("nonces") or ()), "replayed", "this nonce was already used")
            consume = {"request_id": st["request_id"], "nonce": st["nonce"]}
        else:
            c = unb64u(binding.get("challenge"), 32)
            _need(len(c) == 32, "bad-input", "a challenge is 32 bytes")
        _need(isinstance(assertion, dict), "bad-input", "the assertion is not an object")
        fmt = assertion.get("sig_format", "der")
        if "authenticatorData" in assertion:
            _need("webauthn" in envs, "envelope-not-allowed", "this type does not take the WebAuthn envelope")
            _need(set(assertion) <= {"authenticatorData", "clientDataJSON", "signature", "sig_format"}, "bad-input",
                  "unknown assertion keys")
            for k in ("rp_id", "origin"):
                _need(isinstance(record.get(k), str), "bad-input", f"the record has no {k}")
            ad, cdj = unb64u(assertion["authenticatorData"], 512), unb64u(assertion["clientDataJSON"], 1024)
            sig = unb64u(assertion["signature"], 80)
            _client_data(cdj, "webauthn.get", b64u(c), record["origin"])
            _flags(ad, record["rp_id"], at=False, synced=record.get("type") == "webauthn-synced")
            count = int.from_bytes(ad[33:37], "big")
            enrolled = record.get("sign_count", 0)
            base = enrolled if last_sign_count is None else max(enrolled, last_sign_count)
            # a counterless authenticator (always 0) stays at 0; once it counts, 0 is never taken again
            _need(count > base or count == 0 and base == 0 and enrolled == 0, "sign-count-not-rising",
                  "the sign count did not rise (a replayed or cloned key)")
            msg, env = ad + hashlib.sha256(cdj).digest(), "webauthn"
        else:
            _need(assertion.get("format") == "raw", "bad-input", "the assertion is neither WebAuthn nor raw")
            _need("raw" in envs, "envelope-not-allowed", "this type does not take the raw envelope")
            _need(set(assertion) <= {"format", "signature", "sig_format"}, "bad-input", "unknown assertion keys")
            sig = unb64u(assertion["signature"], 80)
            msg, env, count = raw_tbs(c), "raw", None
        r, s = _sig_rs(sig, fmt, P256)
        _need(ecdsa_verify(P256, pt, "sha256", msg, r, s), "bad-signature", "the signature does not verify under the pinned key")
        return {"sign_count": count, "consume": consume, "envelope": env}
    return _result(run)


def recheck_revocation(record, revocation, now, max_age=DEFAULT_REVOCATION_MAX_AGE):
    """Re-check a pinned android-keystore record's chain serials against a newer status list (the caller fetches it)."""
    def run():
        _need(isinstance(record, dict) and record.get("type") == "android-keystore", "bad-input", "not an android record")
        _revocation_check(record["attestation"]["chain_serials"], revocation, _now(now), max_age)
        return {}
    return _result(run)


def verify(req):
    """The CLI's request -> result. {"op": "enrol", "type", "evidence", "policy", "now", "revocation"?} |
    {"op": "assert", "record", "assertion", "binding", "now", "last_sign_count"?, "used"?} |
    {"op": "recheck", "record", "revocation", "now", "max_age"?}."""
    if not isinstance(req, dict) or req.get("op") not in ("enrol", "assert", "recheck"):
        return {"ok": False, "code": "bad-input", "detail": "op is not enrol, assert or recheck"}
    try:
        if req["op"] == "enrol":
            return enrol(req.get("type"), req.get("evidence"), req.get("policy"), req.get("now"), req.get("revocation"))
        if req["op"] == "assert":
            return verify_assertion(req.get("record"), req.get("assertion"), req.get("binding"), req.get("now"),
                                    req.get("last_sign_count"), req.get("used"))
        return recheck_revocation(req.get("record"), req.get("revocation"), req.get("now"),
                                  req.get("max_age", DEFAULT_REVOCATION_MAX_AGE))
    except Exception:                               # noqa: BLE001 -- a verifier never crashes on input
        return {"ok": False, "code": "bad-input", "detail": "the input could not be checked"}


def main(argv):
    if len(argv) != 1 or argv[0] != "verify":
        sys.stderr.write("usage: gt_approval.py verify < request.json\n")
        return 2
    data = sys.stdin.buffer.read(MAX_REQUEST + 1)
    try:
        _need(len(data) <= MAX_REQUEST, "bad-input", "the request is over 256 KB")
        req = json.loads(data.decode("utf-8"))
    except (Refusal, ValueError, UnicodeDecodeError, RecursionError):
        print(json.dumps({"ok": False, "code": "bad-input", "detail": "stdin is not one JSON request"}, sort_keys=True))
        return 2
    out = verify(req)
    print(json.dumps(out, sort_keys=True))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
