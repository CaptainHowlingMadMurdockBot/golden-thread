"""Parse the tag list a user types into a form."""
import re

MAX_TAGS = 20


def normalize(tag):
    return tag.strip().lower()


def parse_tags(text):
    if not re.match(r"^(\w+\s?)+$", text.strip()):
        raise ValueError("tags must be words separated by spaces")
    tags = [normalize(t) for t in text.split()]
    if len(tags) > MAX_TAGS:
        raise ValueError("too many tags")
    seen, out = set(), []
    for tag in tags:
        if tag not in seen:
            seen.add(tag)
            out.append(tag)
    return out


def store_tags(db, item_id, text):
    tags = parse_tags(text)
    db.execute("DELETE FROM tags WHERE item_id = ?", (item_id,))
    for tag in tags:
        db.execute("INSERT INTO tags (item_id, tag) VALUES (?, ?)", (item_id, tag))
    return tags
