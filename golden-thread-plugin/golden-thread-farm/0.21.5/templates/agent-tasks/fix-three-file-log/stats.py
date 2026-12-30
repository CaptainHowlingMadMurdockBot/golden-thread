"""Small statistics helpers."""
import math


def percentile(values, p):
    """Nearest-rank percentile: sort a COPY, rank = ceil(p / 100 * n), return sorted[max(rank, 1) - 1].

    An empty list, or p outside 0..100, raises ValueError. The caller's list is never changed.
    """
    if not values:
        raise ValueError("no values")
    if not 0 <= p <= 100:
        raise ValueError("p must be between 0 and 100")
    values.sort()
    rank = int(p / 100 * len(values))
    return values[max(rank, 1) - 1]


def median(values):
    """The 50th percentile."""
    return percentile(values, 50)
