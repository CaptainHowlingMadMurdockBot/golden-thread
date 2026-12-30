"""gt_farm_media_file: strict base64, PNG by magic number, size and side caps, metadata chunks dropped,
and an exclusive no-follow write into an already-opened folder. No engine."""
import base64
import binascii
import hashlib
import os
import re
import struct
import time
import zlib

MAX_BYTES = 5 * 1024 * 1024
MAX_SIDE = 8192

_PNG_SIG = b"\x89PNG\r\n\x1a\n"
_KEEP = {b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS", b"gAMA", b"cHRM", b"sRGB", b"pHYs"}
_REF_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
_EXT_RE = re.compile(r"[a-z0-9]{1,5}")


class FileError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def decode(b64):
    if not isinstance(b64, str) or b64 == "":
        raise FileError("engine_bad_reply", "not a non-empty ascii string")
    try:
        b64.encode("ascii")
    except UnicodeEncodeError:
        raise FileError("engine_bad_reply", "non-ascii input")
    if len(b64) > MAX_BYTES * 2:
        raise FileError("response_too_large", "input too long")
    try:
        raw = base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError):
        raise FileError("engine_bad_reply", "invalid base64")
    if len(raw) > MAX_BYTES:
        raise FileError("response_too_large", "decoded too large")
    return raw


def _check_idat_stream(data, width, height, color_type, depth, interlace):
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color_type]

    def row(w):
        return 1 + (w * channels * depth + 7) // 8

    if interlace == 0:
        expected = height * row(width)
    else:
        expected = 0
        for x0, y0, dx, dy in ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8),
                               (2, 0, 4, 4), (0, 2, 2, 4), (1, 0, 2, 2),
                               (0, 1, 1, 2)):
            pw = (width - x0 + dx - 1) // dx
            ph = (height - y0 + dy - 1) // dy
            if pw > 0 and ph > 0:
                expected += ph * row(pw)
    try:
        z = zlib.decompressobj()
        total = 0
        buf = bytes(data)
        while True:
            piece = z.decompress(buf, 65536)
            total += len(piece)
            if total > expected:
                raise FileError("engine_bad_reply", "idat inflates past image size")
            if z.eof:
                break
            if not z.unconsumed_tail:
                raise FileError("engine_bad_reply", "idat stream ends early")
            buf = z.unconsumed_tail
    except zlib.error:
        raise FileError("engine_bad_reply", "bad idat zlib stream")
    if total != expected:
        raise FileError("engine_bad_reply", "idat size mismatch")
    if z.unused_data:
        raise FileError("engine_bad_reply", "loose data after idat stream")
    if z.unconsumed_tail:
        raise FileError("engine_bad_reply", "unconsumed idat input")


def clean_png(data):
    if not isinstance(data, (bytes, bytearray)) or len(data) < 8 or data[:8] != _PNG_SIG:
        raise FileError("wrong_media_type", "not a PNG")
    out = bytearray(_PNG_SIG)
    pos = 8
    width = height = None
    depth = color_type = interlace = None
    ihdr_count = 0
    idat_count = 0
    iend_seen = False
    plte_seen = False
    plte_entries = 0
    trns_seen = gamma_seen = chroma_seen = srgb_seen = phys_seen = False
    idat_data = bytearray()
    n = len(data)
    while pos < n:
        if pos + 8 > n:
            raise FileError("engine_bad_reply", "truncated chunk header")
        (length,) = struct.unpack(">I", data[pos:pos + 4])
        kind = bytes(data[pos + 4:pos + 8])
        body_start = pos + 8
        body_end = body_start + length
        crc_end = body_end + 4
        if crc_end > n:
            raise FileError("engine_bad_reply", "chunk runs past end")
        body = bytes(data[body_start:body_end])
        (got,) = struct.unpack(">I", data[body_end:crc_end])
        if got != (zlib.crc32(kind + body) & 0xffffffff):
            raise FileError("engine_bad_reply", "crc mismatch")
        if pos == 8 and kind != b"IHDR":
            raise FileError("engine_bad_reply", "first chunk is not IHDR")
        if idat_count and kind == b"IDAT" and last_kind not in (b"IDAT", None):
            raise FileError("engine_bad_reply", "idat after non-idat")
        last_kind = kind
        if kind == b"IHDR":
            ihdr_count += 1
            if length != 13:
                raise FileError("engine_bad_reply", "bad ihdr length")
            if ihdr_count > 1:
                raise FileError("engine_bad_reply", "multiple ihdr")
            width, height = struct.unpack(">II", body[:8])
            if width == 0 or height == 0:
                raise FileError("engine_bad_reply", "zero side")
            if width > MAX_SIDE or height > MAX_SIDE:
                raise FileError("response_too_large", "side too large")
            depth, color_type, compression, filter_method, interlace = struct.unpack(">BBBBB", body[8:13])
            if compression != 0:
                raise FileError("engine_bad_reply", "bad compression method")
            if filter_method != 0:
                raise FileError("engine_bad_reply", "bad filter method")
            if interlace not in (0, 1):
                raise FileError("engine_bad_reply", "bad interlace")
            allowed = {0: {1, 2, 4, 8, 16}, 2: {8, 16}, 3: {1, 2, 4, 8},
                       4: {8, 16}, 6: {8, 16}}
            if color_type not in allowed or depth not in allowed[color_type]:
                raise FileError("engine_bad_reply", "bad depth for colour type")
        elif kind == b"PLTE":
            if ihdr_count == 0:
                raise FileError("engine_bad_reply", "plte before ihdr")
            if plte_seen:
                raise FileError("engine_bad_reply", "multiple plte")
            if color_type not in (2, 3, 6):
                raise FileError("engine_bad_reply", "plte not allowed for colour type")
            if length < 3 or length > 768 or length % 3 != 0:
                raise FileError("engine_bad_reply", "bad plte length")
            if color_type == 3 and length > 3 * (1 << depth):
                raise FileError("engine_bad_reply", "plte too long for colour type 3")
            plte_seen = True
            plte_entries = length // 3
        elif kind == b"tRNS":
            if ihdr_count == 0:
                raise FileError("engine_bad_reply", "trns before ihdr")
            if trns_seen:
                raise FileError("engine_bad_reply", "multiple trns")
            if color_type == 0:
                if length != 2:
                    raise FileError("engine_bad_reply", "bad trns length for colour type 0")
            elif color_type == 2:
                if length != 6:
                    raise FileError("engine_bad_reply", "bad trns length for colour type 2")
            elif color_type == 3:
                if not plte_seen:
                    raise FileError("engine_bad_reply", "trns before plte")
                if length < 1 or length > plte_entries:
                    raise FileError("engine_bad_reply", "bad trns length for colour type 3")
            else:
                raise FileError("engine_bad_reply", "trns not allowed for colour type")
            trns_seen = True
        elif kind == b"gAMA":
            if ihdr_count == 0:
                raise FileError("engine_bad_reply", "gama before ihdr")
            if gamma_seen:
                raise FileError("engine_bad_reply", "multiple gama")
            if length != 4:
                raise FileError("engine_bad_reply", "bad gama length")
            gamma_seen = True
        elif kind == b"cHRM":
            if ihdr_count == 0:
                raise FileError("engine_bad_reply", "chrm before ihdr")
            if chroma_seen:
                raise FileError("engine_bad_reply", "multiple chrm")
            if length != 32:
                raise FileError("engine_bad_reply", "bad chrm length")
            chroma_seen = True
        elif kind == b"sRGB":
            if ihdr_count == 0:
                raise FileError("engine_bad_reply", "srgb before ihdr")
            if srgb_seen:
                raise FileError("engine_bad_reply", "multiple srgb")
            if length != 1:
                raise FileError("engine_bad_reply", "bad srgb length")
            srgb_seen = True
        elif kind == b"pHYs":
            if ihdr_count == 0:
                raise FileError("engine_bad_reply", "phys before ihdr")
            if phys_seen:
                raise FileError("engine_bad_reply", "multiple phys")
            if length != 9:
                raise FileError("engine_bad_reply", "bad phys length")
            phys_seen = True
        elif kind == b"IDAT":
            if ihdr_count == 0:
                raise FileError("engine_bad_reply", "idat before ihdr")
            if color_type == 3 and not plte_seen:
                raise FileError("engine_bad_reply", "plte missing for colour type 3")
            idat_count += 1
            idat_data += body
        elif kind == b"IEND":
            if length != 0:
                raise FileError("engine_bad_reply", "bad iend length")
            iend_seen = True
        if kind in _KEEP:
            out += data[pos:crc_end]
        pos = crc_end
        if iend_seen:
            break
    if ihdr_count != 1 or idat_count < 1 or not iend_seen:
        raise FileError("engine_bad_reply", "missing required chunk")
    _check_idat_stream(bytes(idat_data), width, height, color_type, depth, interlace)
    return (bytes(out), width, height)


def clean_wav(data):
    """-> (bytes, rate, seconds): the WAV rewritten with only its `fmt ` and `data` chunks. PCM, one channel, 16 bits."""
    if (not isinstance(data, (bytes, bytearray)) or len(data) < 12
            or data[:4] != b"RIFF" or data[8:12] != b"WAVE"):
        raise FileError("wrong_media_type", "not a WAV")
    n = len(data)
    if n > MAX_BYTES:
        raise FileError("response_too_large", "wav too large")
    (size,) = struct.unpack("<I", data[4:8])
    if size != n - 8:
        raise FileError("engine_bad_reply", "riff size mismatch")
    fmt_body = None
    sound = None
    rate = None
    pos = 12
    while pos < n:
        if pos + 8 > n:
            raise FileError("engine_bad_reply", "truncated chunk header")
        name = bytes(data[pos:pos + 4])
        (length,) = struct.unpack("<I", data[pos + 4:pos + 8])
        body_start = pos + 8
        body_end = body_start + length
        if body_end > n:
            raise FileError("engine_bad_reply", "chunk runs past end")
        next_pos = body_end + (length % 2)
        if next_pos > n:
            raise FileError("engine_bad_reply", "missing pad byte")
        if name == b"fmt ":
            if fmt_body is not None:
                raise FileError("engine_bad_reply", "multiple fmt")
            if sound is not None:
                raise FileError("engine_bad_reply", "fmt after data")
            if length != 16:
                raise FileError("engine_bad_reply", "bad fmt length")
            body = bytes(data[body_start:body_end])
            fmt_code, channels, rate, byte_rate, align, bits = struct.unpack("<HHIIHH", body)
            if fmt_code != 1:
                raise FileError("engine_bad_reply", "not pcm")
            if channels != 1:
                raise FileError("engine_bad_reply", "not one channel")
            if rate < 8000 or rate > 48000:
                raise FileError("engine_bad_reply", "bad sample rate")
            if byte_rate != rate * 2:
                raise FileError("engine_bad_reply", "bad byte rate")
            if align != 2:
                raise FileError("engine_bad_reply", "bad block align")
            if bits != 16:
                raise FileError("engine_bad_reply", "not 16 bits")
            fmt_body = body
        elif name == b"data":
            if fmt_body is None:
                raise FileError("engine_bad_reply", "data before fmt")
            if sound is not None:
                raise FileError("engine_bad_reply", "multiple data")
            if length == 0 or length % 2 != 0:
                raise FileError("engine_bad_reply", "bad data length")
            sound = bytes(data[body_start:body_end])
        pos = next_pos
    if fmt_body is None:
        raise FileError("engine_bad_reply", "fmt missing")
    if sound is None:
        raise FileError("engine_bad_reply", "data missing")
    payload = (b"WAVE" + b"fmt " + struct.pack("<I", 16) + fmt_body
               + b"data" + struct.pack("<I", len(sound)) + sound)
    out = b"RIFF" + struct.pack("<I", len(payload)) + payload
    return (out, int(rate), len(sound) / (rate * 2))


def save(dirfd, ref, data, ext, now=None):
    if not isinstance(ref, str) or not _REF_RE.fullmatch(ref):
        raise FileError("engine_bad_reply", "bad ref")
    if not isinstance(ext, str) or not _EXT_RE.fullmatch(ext):
        raise FileError("engine_bad_reply", "bad ext")
    if now is None:
        now = time.time()
    ts = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now))
    digest = hashlib.sha256(data).hexdigest()[:8]
    base = "%s.%s.%s.%s" % (ref, ts, digest, ext)
    fd = None
    path = None
    try:
        for i in range(100):
            if i == 0:
                candidate = base
            else:
                candidate = base[:-len(ext) - 1] + "." + str(i) + "." + ext
            try:
                fd = os.open(candidate, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
                             | getattr(os, "O_BINARY", 0), 0o600, dir_fd=dirfd)
            except FileExistsError:
                continue
            path = candidate
            break
        if fd is None:
            raise FileError("engine_bad_reply", "no available name")
        os.fchmod(fd, 0o600)
        written = 0
        mv = memoryview(data)
        while written < len(mv):
            n = os.write(fd, mv[written:])
            if n == 0:
                raise FileError("engine_bad_reply", "short write")
            written += n
        os.close(fd)
        fd = None
        return path
    except FileError:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if path is not None:
            try:
                os.unlink(path, dir_fd=dirfd)
            except OSError:
                pass
        raise
    except OSError:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if path is not None:
            try:
                os.unlink(path, dir_fd=dirfd)
            except OSError:
                pass
        raise FileError("engine_bad_reply", "write failed")
