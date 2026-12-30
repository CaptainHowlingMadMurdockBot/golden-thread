"""Choose which build worker VM should take the next job."""

import re
import subprocess


_WORKER_NAME = re.compile(r"[a-z][a-z0-9-]{0,30}")
_LOAD_AVERAGE = re.compile(
    r"load averages?:\s*([0-9]+(?:[.,][0-9]+)?)"
)
_ENGINE_ROUTE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}")


def pick_worker(workers, busy=None, run=subprocess.run):
    """Return the reachable worker with the lowest load-adjusted score."""
    if not isinstance(workers, list) or not workers:
        return ""

    try:
        names = []
        seen = set()
        for name in workers:
            if not isinstance(name, str) or _WORKER_NAME.fullmatch(name) is None:
                return ""
            if name not in seen:
                seen.add(name)
                names.append(name)
    except Exception:
        return ""

    busy_counts = busy if isinstance(busy, dict) else {}
    best_name = ""
    best_numerator = None
    best_denominator = None

    for name in names:
        try:
            result = run(
                [
                    "ssh",
                    "-o",
                    "BatchMode=yes",
                    "-o",
                    "ConnectTimeout=5",
                    name,
                    "test ! -e .gt-worker/updating && uptime",
                ],
                capture_output=True,
                timeout=15,
            )
            if result.returncode != 0:
                continue

            text = result.stdout.decode("utf-8", errors="replace")
            match = _LOAD_AVERAGE.search(text)
            if match is None:
                continue

            load_text = match.group(1).replace(",", ".")
            whole, separator, fraction = load_text.partition(".")
            if separator:
                denominator = 10 ** len(fraction)
                numerator = int(whole) * denominator + int(fraction)
            else:
                denominator = 1
                numerator = int(whole)

            try:
                count = busy_counts.get(name, 0)
            except Exception:
                count = 0
            if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                count = 0

            score_numerator = numerator + 2 * count * denominator
            if (
                best_numerator is None
                or score_numerator * best_denominator
                < best_numerator * denominator
            ):
                best_name = name
                best_numerator = score_numerator
                best_denominator = denominator
        except Exception:
            continue

    return best_name


def worker_engine(entry, workers=None):
    """Return the validated optional engine route of a worker entry, or ""."""
    try:
        if not isinstance(entry, dict):
            return ""
        name = entry.get("name")
        if not isinstance(name, str) or _WORKER_NAME.fullmatch(name) is None:
            return ""
        if isinstance(workers, list) and name not in workers:
            return ""
        engine = entry.get("engine")
        if not isinstance(engine, str):
            return ""
        if _ENGINE_ROUTE.fullmatch(engine) is None or ".." in engine:
            return ""
        return engine
    except Exception:
        return ""
