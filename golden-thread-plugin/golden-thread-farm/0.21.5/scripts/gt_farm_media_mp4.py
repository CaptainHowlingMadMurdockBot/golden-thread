"""gt_farm_media_mp4: MP4 structure checks only (box layout, one video track, size, duration,
self-contained data references, no fragments). Nothing is decoded and no file is opened."""
import struct

from gt_farm_media_file import FileError

MAX_VIDEO_BYTES = 32 * 1024 * 1024
MAX_SECONDS = 16
MAX_DEPTH = 8
MAX_BOXES = 10000

_TOP = {b"ftyp", b"moov", b"mdat", b"free", b"skip", b"wide", b"meta", b"uuid"}
# Plain containers: the body is a run of child boxes. meta is handled apart (optional version/flags).
_CONTAINERS = {b"moov", b"trak", b"mdia", b"minf", b"dinf", b"stbl", b"edts", b"udta", b"ilst",
               b"mvex", b"meco", b"iprp", b"ipco", b"sinf", b"schi"}


def _bad(message):
    return FileError("engine_bad_reply", message)


class _State(object):
    def __init__(self):
        self.boxes = 0
        self.ftyp = 0
        self.moov = 0
        self.mdat = 0
        self.mvhd = []
        self.tracks = []
        self.track = None


def _header(data, pos, end, depth, st):
    """Read one box header at pos inside [pos, end). Returns (kind, body_start, box_end)."""
    if depth > MAX_DEPTH:
        raise _bad("nesting too deep")
    if end - pos < 8:
        raise _bad("truncated box header")
    size, kind = struct.unpack(">I4s", data[pos:pos + 8])
    header = 8
    if size == 1:
        if end - pos < 16:
            raise _bad("truncated 64-bit box header")
        (size,) = struct.unpack(">Q", data[pos + 8:pos + 16])
        header = 16
        if size < 16:
            raise _bad("bad 64-bit box size")
    elif size < 8:
        raise _bad("bad box size")
    if size > end - pos:
        raise _bad("box runs past its parent")
    st.boxes += 1
    if st.boxes > MAX_BOXES:
        raise _bad("too many boxes")
    if kind == b"moof":
        raise _bad("fragmented file (moof)")
    return kind, pos + header, pos + size


def _walk(data, start, end, depth, path, st):
    pos = start
    while pos < end:
        if path and path[-1] == b"udta" and end - pos == 4 and data[pos:end] == b"\x00\x00\x00\x00":
            break  # QuickTime user-data terminator
        kind, body_start, box_end = _header(data, pos, end, depth, st)
        _visit(data, kind, body_start, box_end, depth, path, st)
        pos = box_end


def _visit(data, kind, start, end, depth, path, st):
    if not path:
        if kind not in _TOP:
            raise _bad("top-level box not allowed")
        if kind == b"ftyp":
            st.ftyp += 1
            if st.ftyp > 1:
                raise _bad("multiple ftyp")
            if end - start < 8:
                raise _bad("bad ftyp length")
        elif kind == b"moov":
            st.moov += 1
            if st.moov > 1:
                raise _bad("multiple moov")
        elif kind == b"mdat":
            st.mdat += 1
        elif kind == b"uuid":
            if end - start < 16:
                raise _bad("bad uuid length")
    sub = path + (kind,)
    if kind == b"dref":
        _dref(data, start, end, depth, st)
    elif kind == b"meta":
        _meta(data, start, end, depth, sub, st)
    elif kind == b"mvhd" and path == (b"moov",):
        st.mvhd.append(_mvhd(data[start:end]))
    elif kind == b"trak" and path == (b"moov",):
        track = {"tkhd": [], "mdia": 0, "hdlr": []}
        st.track = track
        try:
            _walk(data, start, end, depth + 1, sub, st)
        finally:
            st.track = None
        st.tracks.append(track)
    elif kind == b"tkhd" and path == (b"moov", b"trak"):
        st.track["tkhd"].append(_tkhd(data[start:end]))
    elif kind == b"mdia" and path == (b"moov", b"trak"):
        st.track["mdia"] += 1
        _walk(data, start, end, depth + 1, sub, st)
    elif kind == b"hdlr" and path == (b"moov", b"trak", b"mdia"):
        if end - start < 12:
            raise _bad("bad hdlr length")
        st.track["hdlr"].append(data[start + 8:start + 12])
    elif kind in _CONTAINERS:
        _walk(data, start, end, depth + 1, sub, st)


def _meta(data, start, end, depth, sub, st):
    # ISO form: 4 bytes of version/flags, then boxes. QuickTime form: boxes at once, hdlr first.
    if end - start >= 8 and data[start + 4:start + 8] == b"hdlr":
        _walk(data, start, end, depth + 1, sub, st)
        return
    if end - start < 4:
        raise _bad("bad meta length")
    _walk(data, start + 4, end, depth + 1, sub, st)


def _dref(data, start, end, depth, st):
    if end - start < 8:
        raise _bad("bad dref length")
    (count,) = struct.unpack(">I", data[start + 4:start + 8])
    if count < 1:
        raise _bad("dref has no entries")
    pos = start + 8
    seen = 0
    while pos < end:
        _kind, body_start, box_end = _header(data, pos, end, depth + 1, st)
        if box_end - body_start < 4:
            raise _bad("bad dref entry length")
        flags = int.from_bytes(data[body_start + 1:body_start + 4], "big")
        if not flags & 1:
            raise _bad("dref entry is not self-contained")
        seen += 1
        pos = box_end
    if seen != count:
        raise _bad("dref entry count mismatch")


def _mvhd(body):
    if len(body) < 1:
        raise _bad("bad mvhd length")
    version = body[0]
    if version == 0:
        if len(body) != 100:
            raise _bad("bad mvhd length")
        timescale, duration = struct.unpack(">II", body[12:20])
        unknown = 0xFFFFFFFF
    elif version == 1:
        if len(body) != 112:
            raise _bad("bad mvhd length")
        timescale, duration = struct.unpack(">IQ", body[20:32])
        unknown = 0xFFFFFFFFFFFFFFFF
    else:
        raise _bad("bad mvhd version")
    if timescale == 0:
        raise _bad("zero timescale")
    if duration == 0 or duration == unknown:
        raise _bad("no duration")
    if duration > MAX_SECONDS * timescale:
        raise _bad("duration too long")
    return duration / float(timescale)


def _tkhd(body):
    if len(body) < 1:
        raise _bad("bad tkhd length")
    version = body[0]
    if version == 0:
        if len(body) != 84:
            raise _bad("bad tkhd length")
        width, height = struct.unpack(">II", body[76:84])
    elif version == 1:
        if len(body) != 96:
            raise _bad("bad tkhd length")
        width, height = struct.unpack(">II", body[88:96])
    else:
        raise _bad("bad tkhd version")
    return (width >> 16, height >> 16)


def check_mp4(data):
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise FileError("wrong_media_type", "not an MP4")
    if not isinstance(data, bytes):
        data = bytes(data)
    if len(data) > MAX_VIDEO_BYTES:
        raise FileError("response_too_large", "video too large")
    if len(data) < 8 or data[4:8] != b"ftyp":
        raise FileError("wrong_media_type", "not an MP4")
    st = _State()
    _walk(data, 0, len(data), 1, (), st)
    if st.ftyp != 1:
        raise _bad("missing ftyp")
    if st.moov != 1:
        raise _bad("need exactly one moov")
    if st.mdat < 1:
        raise _bad("missing mdat")
    if len(st.mvhd) != 1:
        raise _bad("need exactly one mvhd")
    video = []
    for track in st.tracks:
        if len(track["tkhd"]) != 1 or track["mdia"] != 1 or len(track["hdlr"]) != 1:
            raise _bad("malformed track")
        if track["hdlr"][0] == b"vide":
            video.append(track)
    if len(video) != 1:
        raise _bad("need exactly one video track")
    width, height = video[0]["tkhd"][0]
    if width == 0 or height == 0:
        raise _bad("zero video size")
    return (width, height, st.mvhd[0])
