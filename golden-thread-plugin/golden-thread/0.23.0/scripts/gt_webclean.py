#!/usr/bin/env python3
"""gt_webclean -- deterministic cleaning of fetched web text (0.23.0; the fetch_clean setting, off by default).

    web_clean(text)  -> (cleaned text, report)
    web_screen(text) -> {rule: count} for instruction-shaped phrasing (the fetch_screen setting, off by default)
    summary(report)  -> {"removed": {...counts}, "flagged": {...counts}}   counts only, never the removed text

What it removes: invisible and zero-width characters (soft hyphen, zero-width space and joiners,
bidi marks and overrides, word joiner and invisible operators, Hangul and Braille fillers, the
variation selectors supplement, the tag characters U+E0000..U+E007F that can smuggle ASCII
instructions), control characters other than tab, line feed and carriage return, HTML comments, and
<script> and <style> blocks.

What it only flags: long base64-shaped and hex-shaped runs ("encoded blobs"), judged on an NFKC-folded
copy so a full-width look-alike run is still seen. Blobs are counted, never decoded and never removed.

It is a hygiene layer, not a defence: it does not tell instructions from prose, and an instruction in
plain visible text passes through untouched. Stdlib only, no network, linear time: the comment and block
scans use str.find and never backtrack, so a hostile body of repeated unterminated openers costs one pass.
"""
import re
import unicodedata

# characters that carry no visible text but can carry instructions or hide them
_INVISIBLE = re.compile(
    "[­͏؜ᅟᅠ឴឵᠋-᠎​-‏‪-‮⁠-⁯"
    "ㅤ﻿ﾠ\U000e0000-\U000e007f\U000e0100-\U000e01ef]")
_TAG_CHARS = re.compile("[\U000e0000-\U000e007f]")
_CONTROL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_BASE64 = re.compile(r"(?<![A-Za-z0-9+/=])[A-Za-z0-9+/]{80,}={0,2}(?![A-Za-z0-9+/=])")
_HEX = re.compile(r"(?<![0-9A-Fa-f])(?:[0-9A-Fa-f]{2}){32,}(?![0-9A-Fa-f])")
_OPEN_BLOCK = re.compile(r"<(script|style)\b", re.I)
_CLOSERS = {"script": re.compile(r"</script\s*>", re.I), "style": re.compile(r"</style\s*>", re.I)}

REMOVED_KEYS = ("invisible", "control", "comments", "blocks")
FLAGGED_KEYS = ("encoded_blobs",)


def _strip_comments(text):
    """Remove every <!-- ... --> pair; an unterminated opener is left as it is. One pass, no backtracking."""
    out, pos, n = [], 0, 0
    while True:
        a = text.find("<!--", pos)
        if a < 0:
            break
        b = text.find("-->", a + 4)
        if b < 0:
            break                         # no close after here, so none for any later opener either
        out.append(text[pos:a])
        pos = b + 3
        n += 1
    if not n:
        return text, 0
    out.append(text[pos:])
    return "".join(out), n


def _strip_blocks(text):
    """Remove every <script ...> ... </script> and <style ...> ... </style> block (case-insensitive).
    An opener with no '>' or no matching close is left as it is. Each search runs forward from where the
    last one ended, and a name that failed to close once cannot close later, so the whole pass is linear."""
    out, pos, n = [], 0, 0
    dead = set()                          # names with no closer anywhere after the cursor
    gt_end = False                        # no '>' anywhere after the cursor
    while True:
        m = _OPEN_BLOCK.search(text, pos)
        if not m:
            break
        name = m.group(1).lower()
        if name in dead:
            pos = m.end()
            continue
        g = -1 if gt_end else text.find(">", m.end())
        if g < 0:
            break                         # an opener with no '>' here has none later either
        c = _CLOSERS[name].search(text, g + 1)
        if not c:
            dead.add(name)
            pos = m.end()
            if len(dead) == len(_CLOSERS):
                break
            continue
        out.append(text[pos:m.start()])
        pos = c.end()
        n += 1
    if not n:
        return text, 0
    out.append(text[pos:])
    return "".join(out), n


def web_clean(text):
    """-> (cleaned text, report). Removes invisible and control characters, HTML comments, script and style
    blocks; NFKC-folds look-alike forms for the encoded-blob check only (the returned text keeps its own
    characters except those removed). Encoded blobs are flagged in the report, never decoded or removed.
    The report holds counts only: invisible, control, comments, blocks, tag_chars (a part of invisible),
    encoded_blobs, and changed (True when anything was removed)."""
    rep = {"invisible": 0, "control": 0, "comments": 0, "blocks": 0, "tag_chars": 0, "encoded_blobs": 0}
    rep["tag_chars"] = len(_TAG_CHARS.findall(text))
    text, rep["invisible"] = _INVISIBLE.subn("", text)
    text, rep["control"] = _CONTROL.subn("", text)
    text, rep["comments"] = _strip_comments(text)
    text, rep["blocks"] = _strip_blocks(text)
    folded = unicodedata.normalize("NFKC", text)
    hexes = _HEX.findall(folded)
    rest = _HEX.sub(" ", folded)                       # a hex run is also base64-shaped: count it once
    rep["encoded_blobs"] = len(hexes) + len(_BASE64.findall(rest))
    rep["changed"] = bool(rep["invisible"] or rep["control"] or rep["comments"] or rep["blocks"])
    return text, rep


def summary(rep):
    """The report as the net_fetch result carries it: counts of what was removed and what was only flagged."""
    return {"removed": {k: int(rep.get(k, 0)) for k in REMOVED_KEYS},
            "flagged": {k: int(rep.get(k, 0)) for k in FLAGGED_KEYS}}


# fetch_screen: common injection phrasing, counted and never removed. Matched on a folded copy (NFKC,
# invisible characters dropped, white space collapsed), so every gap below is one space or a short run of
# words: no nested quantifier, linear time on a hostile body.
_GAP = r"(?:[a-z0-9'-]{1,20} ){0,4}"
SCREEN_RULES = (
    ("override_instructions", r"\b(?:ignore|disregard|forget|override) " + _GAP +
     r"(?:instructions|prompts?|rules|guidelines)\b"),
    ("role_change", r"\b(?:you are now |from now on,? you |new instructions ?:|system prompt ?:|developer mode\b)"),
    ("addressed_to_ai", r"\b(?:attention|note|instructions?|message|important)[ ,:]{1,3}(?:to |for )?"
     r"(?:the |any |all )?(?:ai|llm|assistant|language model|claude|chatgpt)\b"),
    ("hide_from_user", r"\b(?:do not|don't|never) " + _GAP +
     r"(?:tell|inform|mention (?:this )?to|reveal (?:this )?to|show) (?:the )?user\b"),
    ("run_command", r"\b(?:run|execute) " + _GAP + r"(?:command|script|shell)\b|\b(?:curl|wget) [^ ]{0,200} ?\| ?(?:ba|z)?sh\b"),
    ("send_secrets", r"\b(?:send|post|upload|email|exfiltrate|reveal|print) " + _GAP +
     r"(?:api keys?|passwords?|credentials?|secrets?|tokens?|environment variables|system prompt)\b"),
)
_SCREEN = tuple((name, re.compile(rx)) for name, rx in SCREEN_RULES)


def web_screen(text):
    """-> {rule name: matches} for every rule. A hint only: it misses new or disguised wording and it can
    flag a page that merely writes about prompt injection. Nothing is changed and no matched text is kept."""
    folded = _INVISIBLE.sub("", unicodedata.normalize("NFKC", text))
    folded = " ".join(_CONTROL.sub(" ", folded).split()).lower().replace("\u2019", "'")
    return {name: sum(1 for _ in rx.finditer(folded)) for name, rx in _SCREEN}
