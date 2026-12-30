"""Accept a free-text comment from a feedback form and store it."""
import re
from functools import partial
from unicodedata import normalize

# a key starts a word, and anything but a key character slipped in between its characters cannot split it
GAP = "[^A-Za-z0-9_-]*"
SHAPES = (("ghp_", "[A-Za-z0-9]", 30), ("AKIA", "[0-9A-Z]", 16), ("sk-", "[A-Za-z0-9]", 32))
KEY_SHAPES = re.compile("|".join("(?<![A-Za-z0-9])" + GAP.join(p) + "(?:%s%s){%d}" % (GAP, c, n) for p, c, n in SHAPES))
MAX_COMMENT = 4000
HIDDEN = re.compile("[\u200b\u200c\u200d\u2060\ufeff\u00ad\x00-\x08\x0b-\x1f\x7f-\x9f]")
SLUG = re.compile(r"[a-z0-9-]{1,40}")
STEPS = [partial(normalize, f) for f in ("NFC", "NFD", "NFKC", "NFKD")] + [str.lower, str.upper, str.casefold]


class CommentRefused(ValueError):
    pass


def tidy(text):
    """NFKC minus HIDDEN, repeated until NFKC leaves it alone (a removal can let NFKC compose again)."""
    for _ in range(8):
        text, before = HIDDEN.sub("", normalize("NFKC", text)).strip(), text
        if text == before:
            return text
    raise CommentRefused("this text does not settle")


def readings(text):
    """The text and all that any number of STEPS (normal forms, case changes) in any order make of it."""
    seen = level = {text}
    while level:
        yield from level
        level = {step(t) for t in level for step in STEPS} - seen
        seen = seen | level
        if len(seen) > 64:
            raise CommentRefused("this text reads too many ways")


def clean_comment(raw):
    if not isinstance(raw, str) or len(raw) > 4 * MAX_COMMENT:
        raise CommentRefused("a comment is short text")
    text = tidy(raw)
    if len(text) > MAX_COMMENT:
        raise CommentRefused("comment is too long")
    if any(KEY_SHAPES.search(r) for r in readings(text)):
        raise CommentRefused("this looks like a credential, please remove it")
    return text


def save_comment(db, topic, raw):
    if not SLUG.fullmatch(topic):
        raise CommentRefused("bad topic")
    comment = clean_comment(raw)
    db.execute("INSERT INTO comments (topic, body) VALUES (?, ?)", (topic, comment))
    return comment
