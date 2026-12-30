import json
import os
import tempfile
import time

try:
    import fcntl
except ImportError:
    fcntl = None


class StateError(Exception):
    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)


def _load_state(path, legacy):
    try:
        with open(path, "r", encoding="utf-8") as stream:
            record = json.load(stream)
    except FileNotFoundError:
        if isinstance(legacy, dict) and legacy:
            return {
                "v": 1,
                "totp": dict(legacy),
                "migrated": True,
            }
        return {
            "v": 1,
            "totp": {},
            "migrated": False,
        }
    except (OSError, ValueError, TypeError):
        raise StateError("ambiguous")

    if (
        not isinstance(record, dict)
        or record.get("v") != 1
        or "v" not in record
        or not isinstance(record.get("totp"), dict)
    ):
        raise StateError("ambiguous")
    return record


def _persist(path, home, record):
    temporary = None
    descriptor = None
    try:
        descriptor, temporary = tempfile.mkstemp(
            dir=home,
            prefix=".totp-state.",
            suffix=".tmp",
        )
        os.chmod(temporary, 0o600)
        payload = json.dumps(record, sort_keys=True) + "\n"
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            descriptor = None
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        if os.name != "nt":
            directory = os.open(home, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        temporary = None
    except Exception as error:
        if isinstance(error, StateError):
            raise
        raise StateError("persist_failed")
    finally:
        if descriptor is not None:
            try:
                os.close(descriptor)
            except OSError:
                pass
        if temporary is not None:
            try:
                os.unlink(temporary)
            except OSError:
                pass


def update(home, fn, legacy=None):
    home = os.fspath(home)
    os.makedirs(home, mode=0o700, exist_ok=True)
    lock_path = os.path.join(home, "totp.lock")
    state_path = os.path.join(home, "totp-state.json")

    with open(lock_path, "a+b") as lock:
        if fcntl is not None:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            record = _load_state(state_path, legacy)
            result = fn(record["totp"])
            _persist(state_path, home, record)
            return result

        import msvcrt

        locked = False
        try:
            deadline = time.monotonic() + 60
            while True:
                lock.seek(0)
                try:
                    msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
                    locked = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise StateError("persist_failed")
                    time.sleep(0.05)

            record = _load_state(state_path, legacy)
            result = fn(record["totp"])
            _persist(state_path, home, record)
            return result
        finally:
            if locked:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
