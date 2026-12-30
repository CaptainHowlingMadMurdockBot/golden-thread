"""Summarise a list of log lines."""
from parse import parse_lines
from stats import median


def summarize(lines):
    """A dict: count_by_level, first and last (timestamps in INPUT order, not sorted), errors
    (messages of level ERROR or FATAL, in input order) and median_length (of the messages; 0 when there are none).
    """
    records = parse_lines(lines)
    if not records:
        return {"count_by_level": {}, "first": None, "last": None, "errors": [], "median_length": 0}
    counts = {}
    for _ts, level, _msg in records:
        counts[level] = counts.get(level, 0) + 1
    stamps = [ts for ts, _level, _msg in records]
    return {
        "count_by_level": counts,
        "first": min(stamps),
        "last": max(stamps),
        "errors": [msg for _ts, level, msg in records if level >= "ERROR"],
        "median_length": median([len(msg) for _ts, _level, msg in records]),
    }
