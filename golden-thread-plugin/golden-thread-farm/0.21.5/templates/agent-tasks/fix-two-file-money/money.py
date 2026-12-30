"""Money helpers. Amounts are whole numbers of cents."""


def to_cents(text):
    """Parse a price such as "$1,299.50", "19.99" or " 5 " into cents.

    A leading "$", thousands commas and surrounding spaces are allowed. An empty
    text, a negative price, text that is not a number, or more than two decimals
    raises ValueError.
    """
    cleaned = text.strip().replace("$", "").replace(",", "")
    if not cleaned:
        raise ValueError("empty price")
    if "." in cleaned and len(cleaned.split(".", 1)[1]) > 2:
        raise ValueError("more than two decimals")
    value = float(cleaned)
    if value < 0:
        raise ValueError("negative price")
    return int(value * 100)


def format_cents(cents):
    """Cents as text with thousands commas and two decimals, e.g. 129950 -> "$1,299.50"."""
    return "$" + format(cents // 100, ",") + "." + str(cents % 100).zfill(2)


def percent_of(cents, percent):
    """`percent` percent of `cents` (a whole-number percent), rounded half up to whole cents."""
    return (cents * percent * 2 + 100) // 200
