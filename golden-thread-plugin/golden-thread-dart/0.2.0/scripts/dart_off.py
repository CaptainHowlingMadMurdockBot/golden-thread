"""The owner's off list for DART engines and providers (dart-off.json): one reader, one writer. Beside it, the bench
(dart-bench.json): an engine that fails twice in a row is passed over for a while. The farm's picker (gt_farm_next)
reads both files. The off list is a bar; the bench is only a preference, ignored when no other engine may take it."""

import contextlib
import json
import os
import tempfile
import time

try:
    import fcntl
except ImportError:                                     # native Windows: no lock, the last write wins
    fcntl = None


OFF_FILE = os.path.join(
    os.path.expanduser("~"), ".claude/golden-thread/farm/dart-off.json"
)

BENCH_AFTER = 2                 # failures in a row
BENCH_S = 6 * 3600              # when the engine reports no reset time
BENCH_MAX_S = 8 * 86400         # a reset time further off than this is not believed


def _reject_constant(value):
    raise ValueError("non-standard JSON constant")


def load():
    """Load the owner's off list; a bad file turns nothing off."""
    empty = {"engines": [], "providers": []}
    try:
        with open(OFF_FILE, "r", encoding="utf-8") as file:
            data = json.load(file, parse_constant=_reject_constant)
    except (OSError, ValueError, TypeError, RecursionError):
        return empty

    if not isinstance(data, dict):
        return empty

    result = {}
    for kind in ("engines", "providers"):
        value = data.get(kind)
        result[kind] = list(value) if (
            isinstance(value, list)
            and all(isinstance(item, str) for item in value)
        ) else []
    return result


def off(name_or_provider):
    """Return whether a name or provider is turned off."""
    data = load()
    return (
        name_or_provider in data["engines"]
        or name_or_provider in data["providers"]
    )


def set_off(kind, name, on=False):
    """Turn an engine or provider off (on=False) or back on (on=True)."""
    if kind not in ("engines", "providers"):
        raise ValueError("kind must be 'engines' or 'providers'")

    data = load()
    entries = data[kind]
    if on:
        data[kind] = [entry for entry in entries if entry != name]
    elif name not in entries:
        entries.append(name)

    _write(OFF_FILE, data)
    return data


def _write(target, data):
    folder = os.path.dirname(target) or "."
    os.makedirs(folder, exist_ok=True)
    file_descriptor, temporary = tempfile.mkstemp(
        dir=folder, prefix=".dart-off-", suffix=".tmp"
    )
    try:
        with os.fdopen(file_descriptor, "w", encoding="utf-8") as file:
            json.dump(data, file)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, target)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


# -- the bench -----------------------------------------------------------------------------------------------------

def bench_file():
    return os.path.join(os.path.dirname(OFF_FILE), "dart-bench.json")


def _bench_load():
    """{engine: {"fails": n, "until": epoch or None}}; a bad file or entry benches nothing."""
    try:
        with open(bench_file(), "r", encoding="utf-8") as file:
            data = json.load(file, parse_constant=_reject_constant)
        entries = data["engines"].items()
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return {}
    return {name: entry for name, entry in entries
            if isinstance(entry, dict) and type(entry.get("fails")) is int
            and "until" in entry and (entry["until"] is None or type(entry["until"]) in (int, float))}


@contextlib.contextmanager
def _bench_lock():
    """One job at a time reads, counts and writes: two failures at once are two."""
    os.makedirs(os.path.dirname(bench_file()), exist_ok=True)
    with open(bench_file() + ".lock", "a", encoding="utf-8", newline="\n") as lock:
        if fcntl:
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def benched(engine, now=None):
    now = time.time() if now is None else now
    until = _bench_load().get(engine, {}).get("until")
    return until is not None and now < until


def bench_fail(engine, reset=None, now=None):
    """One failure of `engine`. The second in a row benches it, until the `reset` time (epoch seconds) it reported or
    for BENCH_S, and prints one line. -> True when this call benched it."""
    now = time.time() if now is None else now
    with _bench_lock():
        data = _bench_load()
        if benched(engine, now):
            return True                                 # keep asking: this engine must be passed over
        entry = data.get(engine) or {"fails": 0, "until": None}
        if entry["until"] is not None:
            entry = {"fails": 0, "until": None}         # served: it starts again
        entry["fails"] += 1
        if type(reset) in (int, float) and now < reset <= now + BENCH_MAX_S:
            entry["reset"] = reset
        newly = entry["fails"] >= BENCH_AFTER
        if newly:
            said = entry.get("reset")
            entry["until"] = said if type(said) in (int, float) and said > now else now + BENCH_S
        data[engine] = entry
        _write(bench_file(), {"engines": data})
    if newly:
        print("benched: %s failed %d times in a row; passed over while another engine may take the job, until %s" % (
            engine, entry["fails"], time.strftime("%Y-%m-%d %H:%M", time.localtime(entry["until"]))), flush=True)
    return newly


def bench_pass(engine, lift=False):
    """A pass: the count starts again. A bench in force stays (it may be a usage limit's reset time), unless `lift`:
    the owner's own "back on"."""
    if engine not in _bench_load():
        return
    with _bench_lock():
        data = _bench_load()
        if (lift or not benched(engine)) and data.pop(engine, None) is not None:
            _write(bench_file(), {"engines": data})
