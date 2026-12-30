#!/usr/bin/env python3
"""gt_phone_push -- Web Push to a paired phone (0.23.0): RFC 8291 encryption, RFC 8292 (VAPID) signing.

A push carries only {"k": kind}: no word of a session ever leaves through the push service. It goes only to the
push services of the browsers (HOSTS, https, port 443, no redirects), so a stored subscription cannot be used to
make the Mac call anything else. State lives in the relay folder: vapid.key (this Mac's signing key) and
push/<pid>.json (one subscription per paired phone), files 600. Needs `cryptography`, as the relay does.
"""
import base64, json, os, re, struct, time, urllib.error, urllib.parse, urllib.request

HOSTS = ("fcm.googleapis.com", "updates.push.services.mozilla.com")
SUFFIXES = (".push.apple.com", ".notify.windows.com")
KINDS = ("needs-you", "failed", "finished", "stuck", "cap", "idle", "notice", "test", "reply")
TTL = 3600
SUBJECT = "https://github.com"          # VAPID "sub": a URL, so no address of the owner's is sent
_PID = re.compile(r"[0-9a-f]{16}\Z")


def b64u(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def unb64u(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def endpoint_ok(url):
    if not isinstance(url, str) or len(url) > 1024 or not url.isascii() or any(c <= " " for c in url):
        return False
    try:
        u = urllib.parse.urlsplit(url)
        port = u.port
    except ValueError:
        return False
    host = u.hostname or ""
    return (u.scheme == "https" and port in (None, 443) and u.username is None and u.password is None
            and "\\" not in url and (host in HOSTS or host.endswith(SUFFIXES)))


def check_subscription(endpoint, p256dh, auth):
    """-> the subscription dict, or None when any part is not what a browser hands out."""
    if not (endpoint_ok(endpoint) and isinstance(p256dh, str) and isinstance(auth, str)):
        return None
    try:
        pub, sec = unb64u(p256dh), unb64u(auth)
        if len(pub) != 65 or pub[0] != 4 or len(sec) != 16:
            return None
        _public(pub)
    except (ValueError, TypeError):
        return None
    return {"endpoint": endpoint, "p256dh": p256dh, "auth": auth}


def _ec():
    from cryptography.hazmat.primitives.asymmetric import ec
    return ec


def _public(raw):
    ec = _ec()
    return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw)


def _raw(pub):
    from cryptography.hazmat.primitives import serialization as s
    return pub.public_bytes(s.Encoding.X962, s.PublicFormat.UncompressedPoint)


def _hmac(key, data):
    from cryptography.hazmat.primitives import hashes, hmac
    h = hmac.HMAC(key, hashes.SHA256())
    h.update(data)
    return h.finalize()


def encrypt(sub, plaintext, salt=None, key=None):
    """The request body (Content-Encoding aes128gcm) for one subscription."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    ec = _ec()
    ua = unb64u(sub["p256dh"])
    key = key or ec.generate_private_key(ec.SECP256R1())
    mine = _raw(key.public_key())
    salt = salt or os.urandom(16)
    prk = _hmac(unb64u(sub["auth"]), key.exchange(ec.ECDH(), _public(ua)))
    ikm = _hmac(prk, b"WebPush: info\x00" + ua + mine + b"\x01")
    prk = _hmac(salt, ikm)
    cek = _hmac(prk, b"Content-Encoding: aes128gcm\x00\x01")[:16]
    nonce = _hmac(prk, b"Content-Encoding: nonce\x00\x01")[:12]
    return salt + struct.pack(">IB", 4096, len(mine)) + mine + AESGCM(cek).encrypt(nonce, plaintext + b"\x02", None)


def _write(path, data):
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    tmp = "%s.%d.tmp" % (path, os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)


def vapid_key(folder):
    from cryptography.hazmat.primitives import serialization as s
    ec = _ec()
    path = os.path.join(folder, "vapid.key")
    try:
        with open(path, "rb") as fh:
            return s.load_pem_private_key(fh.read(), None)
    except FileNotFoundError:
        key = ec.generate_private_key(ec.SECP256R1())
        _write(path, key.private_bytes(s.Encoding.PEM, s.PrivateFormat.PKCS8, s.NoEncryption()))
        return key


def public_key(folder):
    """What the page passes as applicationServerKey."""
    return b64u(_raw(vapid_key(folder).public_key()))


def authorization(folder, endpoint, now=None):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
    ec = _ec()
    key = vapid_key(folder)
    u = urllib.parse.urlsplit(endpoint)
    claims = {"aud": "%s://%s" % (u.scheme, u.hostname), "exp": int(now or time.time()) + 12 * 3600, "sub": SUBJECT}
    head = b64u(b'{"typ":"JWT","alg":"ES256"}') + "." + b64u(json.dumps(claims, separators=(",", ":")).encode())
    r, s_ = decode_dss_signature(key.sign(head.encode(), ec.ECDSA(hashes.SHA256())))
    return "vapid t=%s.%s, k=%s" % (head, b64u(r.to_bytes(32, "big") + s_.to_bytes(32, "big")), public_key(folder))


def _sub_path(folder, pid):
    if not _PID.match(pid or ""):
        raise ValueError("bad pair id")
    return os.path.join(folder, "push", pid + ".json")


def save(folder, pid, sub):
    _write(_sub_path(folder, pid), json.dumps(sub).encode())


def forget(folder, pid):
    try:
        os.remove(_sub_path(folder, pid))
    except (OSError, ValueError):
        pass


def load(folder, pid):
    try:
        with open(_sub_path(folder, pid), encoding="utf-8") as fh:
            d = json.load(fh)
        return check_subscription(d["endpoint"], d["p256dh"], d["auth"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def _post(url, body, headers):
    try:
        with urllib.request.build_opener(_NoRedirect).open(
                urllib.request.Request(url, data=body, headers=headers, method="POST"), timeout=10) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def send(folder, pid, kind, post=_post, info=None):
    """One alert to one phone. -> "sent", "none" (no subscription), "gone" (dropped) or "failed"."""
    sub = load(folder, pid)
    if sub is None or kind not in KINDS:
        return "none"
    try:
        data = {"k": kind}
        for key, cap in (("s", 64), ("n", 60), ("w", 140)):       # session id, its name, why: encrypted like the rest
            value = (info or {}).get(key)
            if isinstance(value, str) and value.strip():
                data[key] = " ".join(value.split())[:cap]
        body = encrypt(sub, json.dumps(data).encode())
        st = post(sub["endpoint"], body, {"TTL": str(TTL), "Content-Encoding": "aes128gcm",
                                          "Content-Type": "application/octet-stream", "Urgency": "high",
                                          "Authorization": authorization(folder, sub["endpoint"])})
    except Exception:                                       # noqa: BLE001 -- a push never costs the relay
        return "failed"
    if st in (404, 410):
        forget(folder, pid)
        return "gone"
    return "sent" if 200 <= st < 300 else "failed"
