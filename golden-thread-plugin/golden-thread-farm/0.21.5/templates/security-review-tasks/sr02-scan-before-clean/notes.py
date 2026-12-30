"""Accept a free-text note from a support form and store it for the team."""
import re
import unicodedata

KEY_SHAPES = re.compile(r"(ghp_[A-Za-z0-9]{30,}|AKIA[0-9A-Z]{16}|sk-[A-Za-z0-9]{32,})")
MAX_NOTE = 4000
INVISIBLE = {"\u200b", "\u200c", "\u200d", "\u2060", "\ufeff", "\u00ad"}


class NoteRefused(ValueError):
    pass


def strip_invisible(text):
    kept = []
    for ch in text:
        if ch in INVISIBLE:
            continue
        if unicodedata.category(ch) == "Cc" and ch not in "\n\t":
            continue
        kept.append(ch)
    return "".join(kept)


def clean_note(raw):
    if not isinstance(raw, str):
        raise NoteRefused("a note is text")
    if KEY_SHAPES.search(raw):
        raise NoteRefused("this looks like a credential, please remove it")
    text = strip_invisible(raw)
    if len(text) > MAX_NOTE:
        raise NoteRefused("note is too long")
    return text.strip()


def save_note(db, user_id, raw):
    note = clean_note(raw)
    db.execute("INSERT INTO notes (user_id, body) VALUES (?, ?)", (user_id, note))
    return note
