import unicodedata


# What the Touch ID sheet can show (500) plus the "enter your code" line: a TOTP prompt is never stricter.
LIMIT = 600
REQUESTER_LIMIT = 40
REASON_LIMIT = 2000


class SummaryTooLong(ValueError):
    pass


def clean(text):
    if not isinstance(text, str):
        text = ""
    text = "".join(" " if character.isspace() else character for character in text)
    text = "".join(
        character
        for character in text
        if unicodedata.category(character) not in {"Cc", "Cf", "Zl", "Zp"}
    )
    return " ".join(text.split())


def canonical_summary(text, requester):
    text = clean(text)
    requester = clean(requester)[:REQUESTER_LIMIT]
    result = "%s (asked by %s)" % (text, requester) if requester else text
    if len(result) > LIMIT:
        raise SummaryTooLong(result)
    return result


def reason_area(reason):
    return clean(reason)[:REASON_LIMIT]
