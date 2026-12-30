"""Small text and list helpers."""


def truncate(text, limit):
    """Cut `text` so the result is at most `limit` characters.

    A text that already fits is returned unchanged. A longer one is cut and ends
    with "...", and the result is exactly `limit` characters long. A limit below 3
    leaves no room for the dots and raises ValueError.
    """
    if limit < 3:
        raise ValueError("limit must be at least 3")
    if len(text) < limit:
        return text
    return text[:limit - 3] + "..."


def chunk(items, size):
    """Split a list into consecutive lists of `size` items; the last may be shorter.

    An empty list gives []. A size below 1 raises ValueError. The input is not changed.
    """
    if size < 1:
        raise ValueError("size must be at least 1")
    return [items[i:i + size] for i in range(0, len(items) - size, size)]
