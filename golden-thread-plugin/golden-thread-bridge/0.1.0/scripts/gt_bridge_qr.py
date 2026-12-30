#!/usr/bin/env python3
"""gt_bridge_qr: a small QR Code encoder written from the ISO/IEC 18004 rules, standard library only.

Byte mode only, error-correction level M, versions 1 to 20 (up to 666 bytes), the version chosen automatically as the
smallest that fits. Reed-Solomon over GF(256) (polynomial 0x11D), the eight masks scored by the four penalty rules,
format information (BCH 15,5) and version information (BCH 18,6, versions 7 and up).

    encode(data, mask=None) -> QRCode   (data: str, encoded as UTF-8, or bytes; raises PayloadTooLarge past 666 bytes)
    render_terminal(code, quiet=4, ansi=True) -> str   half-block characters, two module rows per text line
    render_svg(code, quiet=4, scale=8) -> str

render_terminal paints black on white with explicit ANSI colours, so the symbol reads the same on a dark terminal (a
camera needs dark modules on a light ground). With ansi=False it prints the bare characters, which read correctly
only on a light terminal. No ECI header is written: readers take the bytes as UTF-8 or Latin-1, so keep payloads
ASCII (a URL) when it matters.

Command line: gt_bridge_qr.py --text TEXT [--svg] ; prints the symbol. It is a helper: secrets go through
gt_bridge_enrol_link.py, which never prints its link.
Exit codes: 0 ok, 2 usage, 4 payload too large.
"""
import argparse, sys

__all__ = ["encode", "render_terminal", "render_svg", "PayloadTooLarge", "QRCode", "MAX_BYTES"]

# ---------------------------------------------------------------- GF(256) and Reed-Solomon

_EXP = [0] * 512
_LOG = [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _x
    _LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _mul(a, b):
    return 0 if a == 0 or b == 0 else _EXP[_LOG[a] + _LOG[b]]


def _generator(n):
    """Coefficients (highest degree first, leading 1 dropped) of the product of (x - a^i), i = 0..n-1."""
    g = [1]
    for i in range(n):
        nxt = [0] * (len(g) + 1)
        for j, c in enumerate(g):
            nxt[j] ^= c
            nxt[j + 1] ^= _mul(c, _EXP[i])
        g = nxt
    return g[1:]


def rs_ec(data, n):
    """The n Reed-Solomon check codewords of data (a list of ints)."""
    g = _generator(n)
    rem = [0] * n
    for d in data:
        factor = d ^ rem[0]
        rem = rem[1:] + [0]
        for j in range(n):
            rem[j] ^= _mul(g[j], factor)
    return rem


# ---------------------------------------------------------------- tables (level M)

# version: (ec codewords per block, ((blocks, data codewords), ...))
_BLOCKS = {
    1: (10, ((1, 16),)), 2: (16, ((1, 28),)), 3: (26, ((1, 44),)), 4: (18, ((2, 32),)), 5: (24, ((2, 43),)),
    6: (16, ((4, 27),)), 7: (18, ((4, 31),)), 8: (22, ((2, 38), (2, 39))), 9: (22, ((3, 36), (2, 37))),
    10: (26, ((4, 43), (1, 44))), 11: (30, ((1, 50), (4, 51))), 12: (22, ((6, 36), (2, 37))),
    13: (22, ((8, 37), (1, 38))), 14: (24, ((4, 40), (5, 41))), 15: (24, ((5, 41), (5, 42))),
    16: (28, ((7, 45), (3, 46))), 17: (28, ((10, 46), (1, 47))), 18: (26, ((9, 43), (4, 44))),
    19: (26, ((3, 44), (11, 45))), 20: (26, ((3, 41), (13, 42))),
}
_ALIGN = {
    1: (), 2: (6, 18), 3: (6, 22), 4: (6, 26), 5: (6, 30), 6: (6, 34), 7: (6, 22, 38), 8: (6, 24, 42),
    9: (6, 26, 46), 10: (6, 28, 50), 11: (6, 30, 54), 12: (6, 32, 58), 13: (6, 34, 62), 14: (6, 26, 46, 66),
    15: (6, 26, 48, 70), 16: (6, 26, 50, 74), 17: (6, 30, 54, 78), 18: (6, 30, 56, 82), 19: (6, 30, 58, 86),
    20: (6, 34, 62, 90),
}
MAX_VERSION = 20


def _data_codewords(v):
    return sum(n * d for n, d in _BLOCKS[v][1])


def _count_bits(v):
    return 8 if v < 10 else 16


def _capacity(v):
    return (_data_codewords(v) * 8 - 4 - _count_bits(v)) // 8


MAX_BYTES = _capacity(MAX_VERSION)


class PayloadTooLarge(ValueError):
    pass


# ---------------------------------------------------------------- format and version information

def _bch(value, gen, deg):
    v = value << deg
    while v.bit_length() > deg:
        v ^= gen << (v.bit_length() - 1 - deg)
    return v


def format_bits(mask):
    """15-bit format word for level M (indicator 00) and the mask, already XORed with 101010000010010."""
    data = (0b00 << 3) | mask
    return ((data << 10) | _bch(data, 0b10100110111, 10)) ^ 0b101010000010010


def version_bits(v):
    return (v << 12) | _bch(v, 0b1111100100101, 12)


# ---------------------------------------------------------------- the symbol

class QRCode:
    def __init__(self, version, mask, modules):
        self.version, self.mask, self.modules = version, mask, modules
        self.size = len(modules)

    def __repr__(self):
        return f"QRCode(version={self.version}, mask={self.mask}, size={self.size})"


def _bitstream(data, v):
    bits = []

    def put(val, n):
        bits.extend((val >> (n - 1 - i)) & 1 for i in range(n))
    put(0b0100, 4)
    put(len(data), _count_bits(v))
    for b in data:
        put(b, 8)
    cap = _data_codewords(v) * 8
    put(0, min(4, cap - len(bits)))
    put(0, -len(bits) % 8)
    out = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    pad = 0
    while len(out) < _data_codewords(v):
        out.append((0xEC, 0x11)[pad % 2])
        pad += 1
    return out


def _interleave(data, v):
    ec, groups = _BLOCKS[v]
    blocks, k = [], 0
    for n, d in groups:
        for _ in range(n):
            blocks.append(data[k:k + d])
            k += d
    ecs = [rs_ec(b, ec) for b in blocks]
    out = []
    for i in range(max(len(b) for b in blocks)):
        out.extend(b[i] for b in blocks if i < len(b))
    for i in range(ec):
        out.extend(e[i] for e in ecs)
    return out


class _Grid:
    def __init__(self, v):
        self.v = v
        self.n = 17 + 4 * v
        self.m = [[0] * self.n for _ in range(self.n)]
        self.fn = [[False] * self.n for _ in range(self.n)]

    def set(self, x, y, dark):
        self.m[y][x] = 1 if dark else 0
        self.fn[y][x] = True

    def draw_functions(self):
        n = self.n
        for i in range(n):                                     # timing (finders overwrite the ends)
            self.set(6, i, i % 2 == 0)
            self.set(i, 6, i % 2 == 0)
        for cx, cy in ((3, 3), (n - 4, 3), (3, n - 4)):        # finders with their separators
            for dy in range(-4, 5):
                for dx in range(-4, 5):
                    x, y = cx + dx, cy + dy
                    if 0 <= x < n and 0 <= y < n:
                        d = max(abs(dx), abs(dy))
                        self.set(x, y, d not in (2, 4))
        pos = _ALIGN[self.v]
        for i, ay in enumerate(pos):
            for j, ax in enumerate(pos):
                if (i == 0 and j == 0) or (i == 0 and j == len(pos) - 1) or (i == len(pos) - 1 and j == 0):
                    continue
                for dy in range(-2, 3):
                    for dx in range(-2, 3):
                        self.set(ax + dx, ay + dy, max(abs(dx), abs(dy)) != 1)
        self.draw_format(0)                                    # reserve; the real word is drawn after masking
        if self.v >= 7:
            bits = version_bits(self.v)
            for i in range(18):
                dark = (bits >> i) & 1
                a, b = n - 11 + i % 3, i // 3
                self.set(a, b, dark)
                self.set(b, a, dark)

    def draw_format(self, mask):
        n, bits = self.n, format_bits(mask)

        def bit(i):
            return (bits >> i) & 1
        for i in range(6):
            self.set(8, i, bit(i))
        self.set(8, 7, bit(6))
        self.set(8, 8, bit(7))
        self.set(7, 8, bit(8))
        for i in range(9, 15):
            self.set(14 - i, 8, bit(i))
        for i in range(8):
            self.set(n - 1 - i, 8, bit(i))
        for i in range(8, 15):
            self.set(8, n - 15 + i, bit(i))
        self.set(8, n - 8, True)                               # the dark module

    def free_modules(self):
        n = self.n
        right = n - 1
        while right >= 1:
            if right == 6:
                right = 5
            upward = ((right + 1) & 2) == 0
            for vert in range(n):
                for j in range(2):
                    x = right - j
                    y = n - 1 - vert if upward else vert
                    if not self.fn[y][x]:
                        yield x, y
            right -= 2

    def place(self, codewords):
        i, total = 0, len(codewords) * 8
        for x, y in self.free_modules():
            if i < total:
                self.m[y][x] = (codewords[i >> 3] >> (7 - (i & 7))) & 1
            i += 1                                             # remainder bits stay light
        if i // 8 != len(codewords):
            raise AssertionError("codeword count does not match the module count")

    def apply_mask(self, mask):
        f = _MASKS[mask]
        for y in range(self.n):
            for x in range(self.n):
                if not self.fn[y][x] and f(y, x):
                    self.m[y][x] ^= 1


_MASKS = (
    lambda i, j: (i + j) % 2 == 0,
    lambda i, j: i % 2 == 0,
    lambda i, j: j % 3 == 0,
    lambda i, j: (i + j) % 3 == 0,
    lambda i, j: (i // 2 + j // 3) % 2 == 0,
    lambda i, j: (i * j) % 2 + (i * j) % 3 == 0,
    lambda i, j: ((i * j) % 2 + (i * j) % 3) % 2 == 0,
    lambda i, j: ((i + j) % 2 + (i * j) % 3) % 2 == 0,
)


# ---------------------------------------------------------------- penalty rules

def _lines(m):
    return list(m) + [list(col) for col in zip(*m)]


def penalty_runs(m):
    """Rule 1, rows and columns: 3 + (length - 5) for each run of five or more same-colour modules."""
    score = 0
    for line in _lines(m):
        run, prev = 0, None
        for x in line:
            run = run + 1 if x == prev else 1
            prev = x
            if run == 5:
                score += 3
            elif run > 5:
                score += 1
    return score


def penalty_blocks(m):
    """Rule 2: 3 for each 2x2 block of one colour (overlapping blocks count)."""
    score = 0
    for y in range(len(m) - 1):
        for x in range(len(m[y]) - 1):
            if m[y][x] == m[y][x + 1] == m[y + 1][x] == m[y + 1][x + 1]:
                score += 3
    return score


_F1 = (1, 0, 1, 1, 1, 0, 1, 0, 0, 0, 0)
_F2 = tuple(reversed(_F1))


def penalty_finder(m):
    """Rule 3: 40 for each 1:1:3:1:1 dark-light pattern with four light modules on one side, in rows and columns."""
    score = 0
    for line in _lines(m):
        t = tuple(line)
        for i in range(len(t) - 10):
            w = t[i:i + 11]
            if w == _F1 or w == _F2:
                score += 40
    return score


def penalty_balance(m):
    """Rule 4: 10 for each full 5 % step the dark share is away from 50 %."""
    total = sum(len(r) for r in m)
    dark = sum(sum(r) for r in m)
    return 10 * (abs(dark * 100 - 50 * total) // (5 * total))


def penalty(m):
    m = [[1 if x else 0 for x in row] for row in m]
    return penalty_runs(m) + penalty_blocks(m) + penalty_finder(m) + penalty_balance(m)


# ---------------------------------------------------------------- encode

def encode(data, mask=None):
    raw = data.encode("utf-8") if isinstance(data, str) else bytes(data)
    v = next((v for v in range(1, MAX_VERSION + 1) if len(raw) <= _capacity(v)), None)
    if v is None:
        raise PayloadTooLarge(f"payload is {len(raw)} bytes; a version {MAX_VERSION}-M QR code holds at most "
                              f"{MAX_BYTES} bytes")
    if mask is not None and mask not in range(8):
        raise ValueError("mask must be 0..7")
    codewords = _interleave(_bitstream(raw, v), v)
    if len(codewords) != _data_codewords(v) + _BLOCKS[v][0] * sum(n for n, _ in _BLOCKS[v][1]):
        raise AssertionError("internal: codeword count")
    best = None
    for k in ([mask] if mask is not None else range(8)):
        g = _Grid(v)
        g.draw_functions()
        g.place(codewords)
        g.apply_mask(k)
        g.draw_format(k)
        score = penalty(g.m) if mask is None else 0
        if best is None or score < best[0]:
            best = (score, k, g)
    _, k, g = best
    return QRCode(v, k, [[bool(x) for x in row] for row in g.m])


# ---------------------------------------------------------------- renderings

def _padded(code, quiet):
    n = code.size + 2 * quiet
    out = [[False] * n for _ in range(n)]
    for y, row in enumerate(code.modules):
        for x, dark in enumerate(row):
            out[y + quiet][x + quiet] = dark
    return out


def render_terminal(code, quiet=4, ansi=True):
    """Two module rows per line: upper half block, lower half block, full block or space. With ansi=True every line
    is wrapped in black-on-bright-white so a dark terminal theme cannot invert it."""
    m = _padded(code, quiet)
    if len(m) % 2:
        m.append([False] * len(m[0]))
    chars = {(False, False): " ", (True, False): "▀", (False, True): "▄", (True, True): "█"}
    lines = []
    for y in range(0, len(m), 2):
        s = "".join(chars[(m[y][x], m[y + 1][x])] for x in range(len(m[y])))
        lines.append("\x1b[30;107m" + s + "\x1b[0m" if ansi else s)
    return "\n".join(lines) + "\n"


def render_svg(code, quiet=4, scale=8):
    n = code.size + 2 * quiet
    parts = []
    for y, row in enumerate(code.modules):
        x = 0
        while x < code.size:
            if row[x]:
                start = x
                while x < code.size and row[x]:
                    x += 1
                parts.append(f"M{start + quiet},{y + quiet}h{x - start}v1h-{x - start}z")
            else:
                x += 1
    px = n * scale
    return (f'<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<svg xmlns="http://www.w3.org/2000/svg" version="1.1" width="{px}" height="{px}" '
            f'viewBox="0 0 {n} {n}" shape-rendering="crispEdges">\n'
            f'<rect width="{n}" height="{n}" fill="#ffffff"/>\n'
            f'<path d="{"".join(parts)}" fill="#000000"/>\n</svg>\n')


def main(argv=None):
    p = argparse.ArgumentParser(prog="gt_bridge_qr.py",
                                description="Encode text as a QR code (byte mode, level M, versions 1-20, at most "
                                            f"{MAX_BYTES} bytes) and print it. Not for secrets: use "
                                            "gt_bridge_enrol_link.py for an enrolment link.")
    p.add_argument("--text", required=True, help="the text to encode (UTF-8)")
    p.add_argument("--svg", action="store_true", help="print SVG instead of terminal blocks")
    p.add_argument("--plain", action="store_true", help="no ANSI colours (reads correctly only on a light terminal)")
    a = p.parse_args(argv)
    try:
        code = encode(a.text)
    except PayloadTooLarge as e:
        print(f"gt_bridge_qr: {e}", file=sys.stderr)
        return 4
    sys.stdout.write(render_svg(code) if a.svg else render_terminal(code, ansi=not a.plain))
    return 0


if __name__ == "__main__":
    sys.exit(main())
