"""Make a 300px-wide, 64-colour palette PNG thumbnail beside a visualization HTML file."""
import os
import pathlib
import shutil
import subprocess
import sys
import struct
import tempfile
import zlib

_TIMEOUT = 60
_WIDTH = 300
_COLOURS = 64               # palette size of the thumbnail
_MAX_BYTES = 32000          # a thumbnail over this is quantized again with 32, then 16 colours
_PNG = b"\x89PNG\r\n\x1a\n"
_MAC_CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
_CHROME_FLAGS = ("--headless", "--use-mock-keychain", "--password-store=basic",
                 "--use-angle=swiftshader", "--enable-unsafe-swiftshader",
                 "--ignore-gpu-blocklist", "--window-size=1920,1080", "--virtual-time-budget=8000",
                 # without this, about one render in three is shot before the 3D scene has drawn: an empty grid
                 "--run-all-compositor-stages-before-draw")
_TRIES = 3                  # renders per thumbnail when the scene comes out blank anyway
_BRIGHT = 90                # a channel above this counts as drawn (the empty grid's dots are dimmer)
_MIN_DRAWN = 150            # bright pixels in the scene area of the 300px picture; a drawn scene has 1000+, an empty one under 10


def _decode(data):
    """PNG bytes -> (width, height, bpp, rows), each row an unfiltered bytearray of width * bpp bytes. None when it
    is not an 8-bit, non-interlaced RGB or RGBA PNG of at most 4,000,000 pixels. May raise on a damaged file."""
    if data[:8] != _PNG:
        return None
    pos, idat, ihdr = 8, b"", None
    while pos + 8 <= len(data):
        size, kind = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + size]
        pos += 12 + size
        if kind == b"IHDR":
            ihdr = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            idat += body
        elif kind == b"IEND":
            break
    if ihdr is None:
        return None
    width, height, depth, ctype, _, _, interlace = ihdr
    if depth != 8 or interlace or ctype not in (2, 6) or width * height > 4_000_000:
        return None
    bpp = 3 if ctype == 2 else 4
    raw = zlib.decompress(idat)
    stride = width * bpp
    rows, prev, at = [], bytearray(stride), 0
    for _ in range(height):
        ftype = raw[at]
        line = bytearray(raw[at + 1:at + 1 + stride])
        at += 1 + stride
        for i in range(stride):
            a = line[i - bpp] if i >= bpp else 0
            b = prev[i]
            c = prev[i - bpp] if i >= bpp else 0
            if ftype == 1:
                line[i] = (line[i] + a) & 255
            elif ftype == 2:
                line[i] = (line[i] + b) & 255
            elif ftype == 3:
                line[i] = (line[i] + ((a + b) >> 1)) & 255
            elif ftype == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        rows.append(line)
        prev = line
    return width, height, bpp, rows


def _chunk(kind, body):
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)


def _box(colours, counts):
    """One median-cut box -> (pixel count * widest channel range, that channel, pixel count, colours)."""
    pixels = sum(counts[colour] for colour in colours)
    spans = [max(colour[k] for colour in colours) - min(colour[k] for colour in colours) for k in range(3)]
    channel = spans.index(max(spans))
    return (pixels * spans[channel], channel, pixels, colours)


def _quantize(counts, limit):
    """counts {(r, g, b): pixels} -> (palette of at most limit colours, {colour: palette index}). With at most
    limit distinct colours the palette is exactly those colours; otherwise median cut, weighted by pixel count."""
    colours = sorted(counts)
    if len(colours) <= limit:
        return colours, {colour: i for i, colour in enumerate(colours)}
    boxes = [_box(colours, counts)]
    while len(boxes) < limit:
        at = max(range(len(boxes)), key=lambda i: boxes[i][0])
        score, channel, pixels, members = boxes[at]
        if score <= 0:                                  # only one-colour boxes are left
            break
        members = sorted(members, key=lambda colour: (colour[channel], colour))
        seen, cut = 0, len(members) - 1
        for i, colour in enumerate(members):
            seen += counts[colour]
            if seen * 2 >= pixels:                      # the weighted median falls in this colour
                cut = i + 1
                break
        cut = max(1, min(cut, len(members) - 1))        # both halves non-empty
        boxes[at:at + 1] = [_box(members[:cut], counts), _box(members[cut:], counts)]
    palette, index = [], {}
    for _, _, pixels, members in boxes:
        entry = tuple((sum(colour[k] * counts[colour] for colour in members) + pixels // 2) // pixels
                      for k in range(3))
        for colour in members:
            index[colour] = len(palette)
        palette.append(entry)
    return palette, index


def _palette_png(data):
    """RGB or RGBA PNG bytes -> the same picture as an 8-bit palette PNG of at most _COLOURS colours (alpha dropped,
    no dithering), with fewer colours when that is still over _MAX_BYTES. None when data cannot be decoded here.
    Never raises."""
    try:
        decoded = _decode(data)
        if decoded is None:
            return None
        width, height, bpp, rows = decoded
        if not width or not height:
            return None
        pixels = [list(zip(row[0::bpp], row[1::bpp], row[2::bpp])) for row in rows]
        counts = {}
        for line in pixels:
            for colour in line:
                counts[colour] = counts.get(colour, 0) + 1
        out = None
        for limit in (_COLOURS, 32, 16):
            palette, index = _quantize(counts, limit)
            raw = b"".join(b"\x00" + bytes([index[colour] for colour in line]) for line in pixels)
            out = (_PNG + _chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 3, 0, 0, 0))
                   + _chunk(b"PLTE", bytes(value for colour in palette for value in colour))
                   + _chunk(b"IDAT", zlib.compress(raw, 9)) + _chunk(b"IEND", b""))
            if len(out) <= _MAX_BYTES:
                break
        return out
    except Exception:
        return None


def _scene_drawn(png_path):
    """True when the 3D scene area of the small PNG has something drawn in it. True too when the file cannot be
    decoded here (not an 8-bit RGB or RGBA PNG): a check that cannot run must not throw a picture away."""
    try:
        with open(png_path, "rb") as fh:
            data = fh.read()
        decoded = _decode(data)
        if decoded is None:
            return True
        width, height, bpp, rows = decoded
        x0, y0, y1 = int(width * 0.36), int(height * 0.17), int(height * 0.85)    # right of the text column
        bright = 0
        for y in range(y0, y1):
            row = rows[y]
            for x in range(x0, width):
                o = x * bpp
                if max(row[o], row[o + 1], row[o + 2]) > _BRIGHT:
                    bright += 1
        return bright >= _MIN_DRAWN
    except Exception:
        return True


def _default_runner(argv, timeout=_TIMEOUT):
    return subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, timeout=timeout, check=False)


def _chrome():
    if os.path.isfile(_MAC_CHROME) and os.access(_MAC_CHROME, os.X_OK):
        return _MAC_CHROME
    return shutil.which("chrome") or shutil.which("google-chrome")


def _invoke(runner, argv):
    """Call runner with a timeout argument, tolerating simple fake runners."""
    for call in (lambda: runner(argv, timeout=_TIMEOUT), lambda: runner(argv, _TIMEOUT), lambda: runner(argv)):
        try:
            return call()
        except TypeError:
            continue
    return runner(argv)


def _failed(result):
    code = getattr(result, "returncode", 0)
    return isinstance(code, int) and code != 0


def render(html_path, runner=None):
    """Render html_path with headless Chrome, shrink the shot to 300px with sips, and write
    <same name>.png beside the html. -> the png path, or None. Never raises."""
    try:
        if isinstance(html_path, os.PathLike):
            html_path = os.fspath(html_path)
        if not isinstance(html_path, str) or not html_path.lower().endswith(".html"):
            return None
        if not os.path.isfile(html_path):
            return None
        chrome = _chrome()
        sips = shutil.which("sips")
        if not chrome or not sips:
            return None
        runner = runner or _default_runner
        html_path = os.path.abspath(html_path)
        target = os.path.splitext(html_path)[0] + ".png"
        url = pathlib.Path(html_path).as_uri()
        with tempfile.TemporaryDirectory(prefix="gt-vis-thumb-") as tmp:
            shot = os.path.join(tmp, "shot.png")
            small = os.path.join(tmp, "small.png")
            drawn = False
            for _ in range(_TRIES):
                for stale in (shot, small):
                    if os.path.exists(stale):
                        os.remove(stale)
                if _failed(_invoke(runner, [chrome] + list(_CHROME_FLAGS) + ["--screenshot=" + shot, url])):
                    return None
                if not os.path.isfile(shot):
                    return None
                if _failed(_invoke(runner, [sips, "--resampleWidth", str(_WIDTH), shot, "--out", small])):
                    return None
                if not os.path.isfile(small):
                    return None
                if _scene_drawn(small):
                    drawn = True
                    break
            if not drawn:               # every try caught the 3D scene before it drew: no picture beats a blank one
                return None
            staged = target + ".tmp-" + str(os.getpid())
            try:
                with open(small, "rb") as fh:
                    packed = _palette_png(fh.read())
                if packed:
                    with open(staged, "wb") as fh:
                        fh.write(packed)
                else:                   # not a PNG this module can decode: keep the picture from sips as it is
                    shutil.copyfile(small, staged)
                os.replace(staged, target)
            finally:
                if os.path.exists(staged):
                    try:
                        os.remove(staged)
                    except OSError:
                        pass
        return target
    except Exception:
        return None


def main():
    path = render(sys.argv[1]) if len(sys.argv) > 1 else None
    if path:
        print(path)


if __name__ == "__main__":
    main()
