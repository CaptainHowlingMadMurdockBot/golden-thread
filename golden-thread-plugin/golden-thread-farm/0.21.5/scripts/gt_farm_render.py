"""gt_farm_render.py -- the ONE renderer the review terminal and the hosted-send approval window show bytes through
(0.23.0, hosted vault answers design rev 4 K4, unit U3).

Everything a model could have influenced reaches the owner's terminal only through here, as printable ASCII:

    escape      each character goes through gt core's gt_integrity.farm_escape (the signing prompt's rule): every code
                point outside printable ASCII 0x20-0x7E is shown as \\u{HEX}; CR, ESC, LF, TAB, NUL and DEL are named,
                other C0 as <C0 hh> and C1 as <C1 hh>; `\\` and `<` are escaped, so content can never imitate an
                escape. An undecodable byte (the file is not UTF-8 there) is shown as <BYTE hh>.
    trailing    trailing spaces show as <SP> (a trailing tab is <TAB> already); a last line with no newline ends in
                NO_FINAL_LF.
    wrap        a long line wraps at the terminal width, never inside an escape; each piece after the first starts
                with the continuation gutter CONT. The gutter (line number or mark) is generated here, before the
                content column, so content cannot draw one. row() does the same for one labelled line (a label the
                caller writes, a value escaped), so the terminal's own wrap cannot start a row with a value.
    kinds       control_kinds(data) names what makes a file "accepted only on its own" (CR, ESC, C0, DEL, C1,
                undecodable, format: the Unicode Cf class -- bidi controls, zero-width characters, a byte-order mark).

Standard library only, plus gt core's gt_integrity (found the way gt_farm_corpus_lib finds it). No I/O: callers print.
"""
from __future__ import annotations

import difflib
import os
import re
import shutil
import sys
import unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

NUM = 7                                   # line-number digits: an 8 MiB file has fewer than 10**7 lines
GUTTER = NUM + 3                          # "%7d | "
CONT = " " * (NUM - 1) + "~ | "           # the continuation gutter: same width, no number
DIFF_GUTTER = 6                           # "+   | " / "+ ~ | "
NO_FINAL_LF = "<no LF at end>"
EMPTY = "<empty file>"
MIN_CONTENT = 20

_escape = None


def _esc():
    global _escape
    if _escape is None:
        import gt_farm_corpus_lib as L     # noqa: PLC0415 -- one rule for finding gt core
        _escape = L._gi().farm_escape
    return _escape


def name(s):
    """One line of text a model could influence (a path, a row name, a refusal message), escaped whole."""
    return _esc()(s)


_SGR = {"flag": "\x1b[1;31m", "head": "\x1b[1m", "add": "\x1b[32m", "del": "\x1b[31m"}
_RESET = "\x1b[0m"
_GREEN = "\x1b[32m"
_DIM = "\x1b[2m"
_CONTEXT_RE = re.compile(r"\"[^\"]*\"|'[^']*'|(?: #| //).*\Z")


def paint(text, kind):
    """-> `text` (ALREADY escaped by escape_tokens or name()) with SGR colour codes for `kind`: "flag" bold red,
    "context" light syntax colours (quoted strings green, a comment from ` #` or ` //` dim), "head" bold, "add" green,
    "del" red; any other kind: `text` as it is. Only fixed `ESC[...m` codes are added, always ending with a reset, so
    removing them gives back exactly `text`; nothing is escaped, cut or reordered."""
    if kind in _SGR:
        return _SGR[kind] + text + _RESET
    if kind != "context":
        return text
    out, pos = [], 0
    for m in _CONTEXT_RE.finditer(text):
        out.append(text[pos:m.start()])
        seg = m.group(0)
        out.append((_DIM if seg[:1] == " " else _GREEN) + seg + _RESET)
        pos = m.end()
    out.append(text[pos:])
    return "".join(out) + _RESET


def term_width():
    return max(40, shutil.get_terminal_size((100, 24)).columns)


def _decode(data):
    return bytes(data).decode("utf-8", "surrogateescape")


def escape_tokens(s):
    """-> the escaped tokens of one line `s` (no LF), one per character, trailing spaces marked <SP>."""
    e = _esc()
    toks = []
    for ch in s:
        o = ord(ch)
        if 0xDC80 <= o <= 0xDCFF:                     # surrogateescape: the raw byte o - 0xDC00
            toks.append("<BYTE %02X>" % (o - 0xDC00))
        elif ch == " ":
            toks.append(" ")
        else:
            toks.append(e(ch))
    i = len(toks)
    while i and toks[i - 1] == " ":
        i -= 1
        toks[i] = "<SP>"
    return toks


def _wrap(toks, width):
    out, cur, n = [], [], 0
    for t in toks:
        if cur and n + len(t) > width:
            out.append("".join(cur))
            cur, n = [], 0
        cur.append(t)
        n += len(t)
    out.append("".join(cur))
    return out


def _lines(data):
    """-> [(line text, has_no_final_lf)] of `data`."""
    parts = _decode(data).split("\n")
    final_lf = parts[-1] == ""
    if final_lf:
        parts.pop()
    return [(s, (not final_lf) and i == len(parts) - 1) for i, s in enumerate(parts)]


def _tokens(item):
    s, no_lf = item
    return escape_tokens(s) + ([NO_FINAL_LF] if no_lf else [])


def render(data, width=None):
    """-> the display lines of `data` (bytes): numbered, escaped, wrapped to `width` columns (default: the terminal)."""
    cw = max(MIN_CONTENT, (width or term_width()) - GUTTER)
    lines = _lines(data)
    if not lines:
        return [" " * NUM + " | " + EMPTY]
    out = []
    for n, item in enumerate(lines, 1):
        for j, piece in enumerate(_wrap(_tokens(item), cw)):
            out.append(("%*d | " % (NUM, n) if j == 0 else CONT) + piece)
    return out


def row(*parts, width=None):
    """-> the display rows of one labelled line: `parts` alternate text written by the caller (even places, shown as
    is) and a value a model or session could shape (odd places, escaped like name()). The line is wrapped here at
    `width` (default: the terminal), never inside an escape, and each row after the first starts with the gutter CONT,
    so the terminal never wraps it and no value can start a row (padding to the edge only moves it behind CONT)."""
    w = max(GUTTER + MIN_CONTENT, width or term_width())
    toks = []
    for i, p in enumerate(parts):
        toks += escape_tokens(str(p)) if i % 2 else list(str(p))
    out, cur, n = [], [], 0
    for t in toks:
        if cur and n + len(t) > w - (GUTTER if out else 0):
            out.append((CONT if out else "") + "".join(cur))
            cur, n = [], 0
        cur.append(t)
        n += len(t)
    out.append((CONT if out else "") + "".join(cur))
    return out


def render_diff(old, new, width=None, context=3):
    """-> the display lines of a diff from `old` to `new` (bytes): hunk heads `@@ -a +b @@`, then each line with its
    tag (`-` removed, `+` added, ` ` context) in the gutter, escaped and wrapped like render(). [] when equal."""
    cw = max(MIN_CONTENT, (width or term_width()) - DIFF_GUTTER)
    a, b = _lines(old), _lines(new)
    out = []

    def emit(tag, item):
        for j, piece in enumerate(_wrap(_tokens(item), cw)):
            out.append(tag + (" ~ | " if j else "   | ") + piece)

    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    for group in sm.get_grouped_opcodes(context):
        out.append("@@ -%d +%d @@" % (group[0][1] + 1, group[0][3] + 1))
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                for item in a[i1:i2]:
                    emit(" ", item)
                continue
            for item in a[i1:i2]:
                emit("-", item)
            for item in b[j1:j2]:
                emit("+", item)
    return out


def control_kinds(data):
    """-> the sorted names of the control classes `data` holds (LF and TAB are not control): CR, ESC, C0, DEL, C1,
    undecodable, format. [] for plain text."""
    kinds = set()
    for ch in set(_decode(data)):
        o = ord(ch)
        if ch in "\n\t":
            continue
        if o == 0x0D:
            kinds.add("CR")
        elif o == 0x1B:
            kinds.add("ESC")
        elif o < 0x20:
            kinds.add("C0")
        elif o == 0x7F:
            kinds.add("DEL")
        elif 0x80 <= o <= 0x9F:
            kinds.add("C1")
        elif 0xDC80 <= o <= 0xDCFF:
            kinds.add("undecodable")
        elif o > 0x7F and unicodedata.category(ch) == "Cf":
            kinds.add("format")
    return sorted(kinds)


def has_control(data):
    """True when `data` may only be accepted on its own (control_kinds is not empty)."""
    return bool(control_kinds(data))
