"""Pure Python Ed25519, not constant time, for a daemon that signs a few
times a day. Verified against the RFC 8032 section 7.1 vectors.

RFC 8032 requires two SHA-512 computations over each signed message, one for
the nonce and one for the challenge. Both are handled by hashlib without any
Python-level iteration over message bytes.
"""

import hashlib as _hashlib


_Q = 2**255 - 19
_L = 2**252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _Q - 2, _Q) % _Q
_I = pow(2, (_Q - 1) // 4, _Q)
_BY = 4 * pow(5, _Q - 2, _Q) % _Q
_IDENTITY = (0, 1, 1, 0)


def _recover_x(y, sign):
    y_squared = y * y % _Q
    u = (y_squared - 1) % _Q
    v = (_D * y_squared + 1) % _Q
    x = (u * pow(v, 3, _Q) *
         pow(u * pow(v, 7, _Q) % _Q, (_Q - 5) // 8, _Q)) % _Q
    if v * x * x % _Q != u:
        x = x * _I % _Q
        if v * x * x % _Q != u:
            return None
    if x == 0 and sign:
        return None
    if x & 1 != sign:
        x = _Q - x
    return x


def _decode(encoded):
    if len(encoded) != 32:
        return None
    value = int.from_bytes(encoded, "little")
    y = value & ((1 << 255) - 1)
    if y >= _Q:
        return None
    x = _recover_x(y, value >> 255)
    if x is None:
        return None
    return (x, y, 1, x * y % _Q)


def _encode(point):
    x, y, z, _ = point
    inverse_z = pow(z, _Q - 2, _Q)
    x = x * inverse_z % _Q
    y = y * inverse_z % _Q
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


def _add(left, right):
    x1, y1, z1, t1 = left
    x2, y2, z2, t2 = right
    a = (y1 - x1) * (y2 - x2) % _Q
    b = (y1 + x1) * (y2 + x2) % _Q
    c = 2 * _D * t1 * t2 % _Q
    d = 2 * z1 * z2 % _Q
    e = (b - a) % _Q
    f = (d - c) % _Q
    g = (d + c) % _Q
    h = (b + a) % _Q
    return (e * f % _Q, g * h % _Q, f * g % _Q, e * h % _Q)


def _scalar_mult(point, scalar):
    result = _IDENTITY
    while scalar:
        if scalar & 1:
            result = _add(result, point)
        point = _add(point, point)
        scalar >>= 1
    return result


def _hash_two(first, second):
    digest = _hashlib.sha512()
    digest.update(first)
    digest.update(second)
    return digest.digest()


def _hash_three(first, second, third):
    digest = _hashlib.sha512()
    digest.update(first)
    digest.update(second)
    digest.update(third)
    return digest.digest()


_BX = _recover_x(_BY, 0)
_B = (_BX, _BY, 1, _BX * _BY % _Q)


def _expanded_seed(seed):
    if not isinstance(seed, bytes) or len(seed) != 32:
        raise ValueError("seed must be 32 bytes")
    digest = _hashlib.sha512(seed).digest()
    scalar_bytes = bytearray(digest[:32])
    scalar_bytes[0] &= 248
    scalar_bytes[31] &= 63
    scalar_bytes[31] |= 64
    return int.from_bytes(scalar_bytes, "little"), digest[32:]


def public_key(seed):
    scalar, _ = _expanded_seed(seed)
    return _encode(_scalar_mult(_B, scalar))


def sign(seed, message):
    scalar, prefix = _expanded_seed(seed)
    public = _encode(_scalar_mult(_B, scalar))
    nonce = int.from_bytes(_hash_two(prefix, message), "little") % _L
    encoded_r = _encode(_scalar_mult(_B, nonce))
    challenge = int.from_bytes(
        _hash_three(encoded_r, public, message), "little"
    ) % _L
    return encoded_r + ((nonce + challenge * scalar) % _L).to_bytes(32, "little")


def verify(public, message, signature):
    if (not isinstance(public, bytes) or len(public) != 32 or
            not isinstance(message, bytes) or
            not isinstance(signature, bytes) or len(signature) != 64):
        return False
    try:
        scalar = int.from_bytes(signature[32:], "little")
        if scalar >= _L:
            return False
        point_a = _decode(public)
        point_r = _decode(signature[:32])
        if point_a is None or point_r is None:
            return False
        challenge = int.from_bytes(
            _hash_three(signature[:32], public, message), "little"
        ) % _L
        return _encode(_scalar_mult(_B, scalar)) == _encode(
            _add(point_r, _scalar_mult(point_a, challenge))
        )
    except Exception:
        return False
