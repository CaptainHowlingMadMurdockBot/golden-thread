"""Canary fixture record: append-only record of each committed DART build."""

import fcntl
import json
import os
import re
import time


_REQUIRED_KEYS = (
    "row",
    "base_commit",
    "patch_path",
    "chain",
    "stage",
    "date",
)


def record_fixture(folder, row, base_commit, patch_path, chain, stage, now=None):
    """Append one fixture record, returning whether it was committed."""
    try:
        values = (folder, row, base_commit, patch_path, chain, stage)
        if not all(isinstance(value, str) for value in values):
            return False
        required_values = (folder, row, base_commit, chain, stage)
        if any(str.__len__(value) == 0 for value in required_values):
            return False
        if any(str.__contains__(value, "\x00") for value in values):
            return False

        if not os.path.exists(folder):
            os.makedirs(folder, mode=0o700, exist_ok=True)
        if not os.path.isdir(folder):
            return False
        if not os.access(folder, os.W_OK | os.X_OK):
            return False

        path = os.path.join(folder, "fixtures.jsonl")
        if os.path.exists(path) and not os.access(path, os.W_OK):
            return False

        date = (
            now
            if isinstance(now, str)
            and re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", now)
            else time.strftime("%Y-%m-%d %H:%M")
        )
        record = {
            "row": row,
            "base_commit": base_commit,
            "patch_path": patch_path,
            "chain": chain,
            "stage": stage,
            "date": date,
        }
        payload = (
            json.dumps(record, ensure_ascii=True, sort_keys=True).encode("utf-8")
            + b"\n"
        )

        fd = None
        locked = False
        committed = False
        original_size = None
        try:
            fd = os.open(
                path,
                os.O_WRONLY | os.O_APPEND | os.O_CREAT,
                0o600,
            )
            fcntl.flock(fd, fcntl.LOCK_EX)
            locked = True
            original_size = os.fstat(fd).st_size

            if original_size:
                read_fd = None
                try:
                    read_fd = os.open(path, os.O_RDONLY)
                    os.lseek(read_fd, -1, os.SEEK_END)
                    last_byte = os.read(read_fd, 1)
                finally:
                    if read_fd is not None:
                        os.close(read_fd)
                if last_byte != b"\n":
                    payload = b"\n" + payload

            offset = 0
            while offset < len(payload):
                written = os.write(fd, payload[offset:])
                if written <= 0:
                    raise OSError("write made no progress")
                offset += written
            committed = True
            return True
        except Exception:
            if not committed and original_size is not None:
                try:
                    os.ftruncate(fd, original_size)
                except Exception:
                    pass
            return False
        finally:
            if fd is not None:
                try:
                    if locked:
                        try:
                            fcntl.flock(fd, fcntl.LOCK_UN)
                        except Exception:
                            pass
                finally:
                    try:
                        os.close(fd)
                    except Exception:
                        pass
    except Exception:
        return False


def load_fixtures(folder, chain=None, limit=20):
    """Load the newest valid fixture records."""
    try:
        if not isinstance(folder, str):
            return []
        if str.__contains__(folder, "\x00"):
            return []
        if chain is not None and not isinstance(chain, str):
            return []
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            return []

        path = os.path.join(folder, "fixtures.jsonl")
        with open(path, "rb") as fixture_file:
            data = fixture_file.read()
        if not data:
            return []

        pieces = data.split(b"\n")
        if pieces and pieces[-1] == b"":
            pieces.pop()

        result = []
        for piece in reversed(pieces):
            try:
                decoded = piece.decode("utf-8")
                value = json.loads(decoded)
                if not isinstance(value, dict):
                    continue
                if not all(
                    key in value and isinstance(value[key], str)
                    for key in _REQUIRED_KEYS
                ):
                    continue
                if chain is not None and value["chain"] != chain:
                    continue
                result.append({key: value[key] for key in _REQUIRED_KEYS})
                if len(result) >= limit:
                    break
            except Exception:
                continue
        return result
    except Exception:
        return []
