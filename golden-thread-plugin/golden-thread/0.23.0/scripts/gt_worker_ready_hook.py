"""gt_worker_ready_hook.py -- the launcher's UserPromptSubmit hook: hold the first turn until the tool server is ready.

    python3 -I -S gt_worker_ready_hook.py READY SECONDS NONCE

Exit 0 once the file READY exists holding NONCE (the tool server makes it after it has sent claude its tool list; a
marker left by an earlier launch holds another nonce and does not count); exit 2, which blocks
the prompt, when it does not appear in time or the arguments are wrong. Without this hold, claude's first request leaves
before the tool server has connected and the model is offered no tools (seen with claude 2.1.334, design 47).
This is a convenience, not a gate: the file shows the server sent its tool list, not that claude registered it, and a
policy that turns hooks off skips this hook. The translator gate refuses any request without exactly the tool server's
tools, and the launcher refuses to start under managed settings (design 47, 2.1b and 2.2).
"""
import os
import re
import stat
import sys
import time

MAX_SECONDS = 120
NONCE = re.compile(r"[0-9a-f]{32}")


def made(ready, nonce):
    """True for a regular file of ours, mode 600, not a link, holding exactly this launch's nonce."""
    try:
        fd = os.open(ready, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return False
    try:
        st = os.fstat(fd)
        return (stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid() and stat.S_IMODE(st.st_mode) == 0o600
                and os.read(fd, len(nonce) + 1) == nonce.encode("ascii"))
    except OSError:
        return False
    finally:
        os.close(fd)


def wait(ready, nonce, seconds, now=time.monotonic, sleep=time.sleep):
    end = now() + seconds
    while True:
        if now() >= end:                       # checked first: a marker first seen after the deadline does not count
            return False
        if made(ready, nonce):
            return now() < end                 # and again after the look: a look that finished late does not count
        sleep(0.05)


def main(argv):
    if not (sys.flags.isolated and sys.flags.no_site):
        print("gt_worker_ready_hook: run it as python3 -I -S", file=sys.stderr)
        return 2
    if len(argv) != 3 or not argv[0].startswith("/") or os.path.normpath(argv[0]) != argv[0] or not NONCE.fullmatch(argv[2]):
        print("gt_worker_ready_hook: usage: READY SECONDS NONCE (READY an absolute normalised path, NONCE 32 hex digits)", file=sys.stderr)
        return 2
    try:
        seconds = float(argv[1])
    except ValueError:
        seconds = -1
    if not 0 < seconds <= MAX_SECONDS:
        print("gt_worker_ready_hook: SECONDS must be above 0 and at most %d" % MAX_SECONDS, file=sys.stderr)
        return 2
    if wait(argv[0], argv[2], seconds):
        return 0
    print("gt_worker_ready_hook: the tool server was not ready in %g s; the first turn is blocked" % seconds, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
