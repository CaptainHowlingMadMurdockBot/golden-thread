"""The proxy's admission gate: SLOTS claude calls at a time, one per build lane.

An admission is an exclusive lock on one slot file, <state>/proxy.lock[.N]. The claude child inherits the descriptor, so the lock is held
until that child is gone even when the proxy is killed. How much is used is the provider's to say: its limit comes back
from the CLI and the proxy answers 429.
"""

import fcntl
import os

SLOTS = 5


class Refusal(Exception):
    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)


class Admission:
    def __init__(self, fd):
        self.fd = fd
        self._released = False

    @property
    def released(self):
        return self._released

    def release(self):
        if not self._released:
            self._released = True
            try:
                os.close(self.fd)
            except OSError:
                pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.release()


def admit(state_dir):
    """-> the Admission of a free slot, or Refusal("busy") while all are held, Refusal("state") when one cannot be taken."""
    for n in range(SLOTS):
        try:
            return _slot(state_dir, "proxy.lock.%d" % n if n else "proxy.lock")
        except Refusal as exc:
            if exc.reason != "busy" or n == SLOTS - 1:
                raise


def _slot(state_dir, name):
    try:
        os.makedirs(state_dir, mode=0o700, exist_ok=True)
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        fd = os.open(os.path.join(state_dir, name), flags, 0o600)
    except OSError:
        raise Refusal("state")

    # Every way out except success closes the descriptor, so no refusal and no unexpected error leaks the lock.
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Refusal("busy")
        try:
            os.set_inheritable(fd, True)        # the claude child holds it
        except OSError:
            raise Refusal("state")
    except BaseException:
        try:
            os.close(fd)
        except OSError:
            pass
        raise
    return Admission(fd)
