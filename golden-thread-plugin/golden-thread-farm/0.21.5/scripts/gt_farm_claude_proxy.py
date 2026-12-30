"""Local proxy server for the Golden Thread farm.

Listens on the loopback interface only and forwards validated chat
completion requests to the commissioned claude CLI binary.  Standard
library only; macOS and Linux.

Every child process (the model call and ``claude auth status``) is
started, watched, killed and reaped by one path: ``FarmServer.run_child``.
Only that path signals a child: its group while the leader is unreaped, and
after the reap the same group again and again until no member is left.  The
admission is released after run_child has returned or raised, so always
after the reap.  A request is counted from its admission until its answer
is sent, and a stop waits for that count to reach zero.
"""

import argparse
import hmac
import json
import math
import os
import re
import secrets
import select
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:             # the route window runs this with -I, which leaves the script's folder out
    sys.path.insert(0, HERE)

import gt_farm_proxy_check
from gt_farm_claude_cli import MAX_STDOUT, build_argv, build_env, classify
from gt_farm_proxy_admit import Refusal, admit
from gt_farm_proxy_check import check
from gt_farm_proxy_wire import MAX_BODY, Bad, build_reply, parse_request

HOST = "127.0.0.1"
PORT = 8791
DEADLINE_S = 480
READ_S = 30

_PATH = "/v1/chat/completions"
_DIGITS = re.compile(r"[0-9]+")
_KEY_MAX = 4096
_CHUNK = 65536
_TICK_S = 0.1        # how often a running child is polled for exit
_GRACE_S = 2.0       # after the child exits, how long its stdout may stay open
_STOP_WAIT_S = 15.0  # how long stop_all waits for every admitted request to be answered
_EMPTY_S = 2.0       # how long the group of a reaped leader is killed again until it is empty
_IN = select.POLLIN | select.POLLHUP | select.POLLERR
_OUT = select.POLLOUT | select.POLLHUP | select.POLLERR
_AUTH_S = gt_farm_proxy_check._AUTH_TIMEOUT
_AUTH_MAX = gt_farm_proxy_check._MAX_AUTH_BYTES

# Ways a child ends other than by itself.  All but _CAPPED answer 502 "failed".
_STOP, _DEADLINE, _DISCONNECT, _INPUT, _CAPPED, _FAILED = (
    "stop", "deadline", "disconnect", "input", "capped", "failed")


def _err(word):
    """Compact JSON error body."""
    return json.dumps({"error": {"type": word}}, separators=(",", ":")).encode("utf-8")


def _word_from_body(body):
    try:
        return json.loads(body.decode("utf-8"))["error"]["type"]
    except Exception:
        return "failed"


def _kill_group(proc):
    """SIGKILL the process group of ``proc`` (its pgid is its pid)."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        pass


def _empty_group(proc):
    """After the leader is reaped: SIGKILL its group until no member is left.

    One group kill is not atomic on macOS: a process forked while it runs is
    not signalled and lives on, holding the admission lock it inherited.  The
    kill is repeated until it finds nobody (ESRCH).  While any member is left
    the group id cannot be reused, so only the last call has the pid-reuse
    window of any kill after a reap.  Bounded: a member that outlives the
    bound keeps the lock, so later calls are refused as busy, never doubled.
    """
    end = time.monotonic() + _EMPTY_S
    while True:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            return  # ESRCH: the group is empty (EPERM: nothing more we may do)
        if time.monotonic() >= end:
            return
        time.sleep(0.001)


def _reap(proc):
    """Wait until ``proc`` is reaped, killing its group again every second,
    then empty what is left of its group.

    There is no give-up: the admission is released only after this returns,
    so a release always follows a confirmed reap.
    """
    while True:
        try:
            proc.wait(timeout=1.0)
            break
        except subprocess.TimeoutExpired:
            _kill_group(proc)
    _empty_group(proc)


# ---- access key ---------------------------------------------------------

def _create_key(path):
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags, 0o600)
    key = secrets.token_urlsafe(32)
    try:
        data = key.encode("ascii")
        while data:
            data = data[os.write(fd, data):]
        os.fsync(fd)
    except BaseException:
        try:
            os.unlink(path)
        except OSError:
            pass
        raise
    finally:
        os.close(fd)
    return key


def _read_key(path):
    """Open without following a link, then judge the open descriptor itself."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise ValueError("key")
        data = b""
        while len(data) <= _KEY_MAX:
            got = os.read(fd, _KEY_MAX + 1 - len(data))
            if not got:
                break
            data += got
    finally:
        os.close(fd)
    try:
        key = data.decode("ascii").strip()
    except UnicodeDecodeError:
        raise ValueError("key")
    if len(data) > _KEY_MAX or len(key) < 32:
        raise ValueError("key")
    return key


def ensure_key(path):
    """Return the stripped key at ``path``, creating it when absent.

    Refuses (ValueError) a symlink, a non-regular file, another owner,
    any group/other mode bit, or a value shorter than 32 characters.
    The checks are made on the descriptor that is read, never on a name.
    """
    for _ in range(2):
        try:
            return _read_key(path)
        except FileNotFoundError:
            pass
        except OSError:  # ELOOP for a symlink, EACCES, ...
            raise ValueError("key")
        try:
            return _create_key(path)
        except FileExistsError:
            continue  # made by someone else in between: read theirs
        except OSError:
            raise ValueError("key")
    raise ValueError("key")


# ---- server -------------------------------------------------------------

class ChildResult:
    __slots__ = ("rc", "out", "capped", "why")

    def __init__(self, rc=None, out=b"", capped=False, why=None):
        self.rc, self.out, self.capped, self.why = rc, out, capped, why


class FarmServer(ThreadingMixIn, HTTPServer):
    """Threaded HTTP server bound to loopback that owns every child it starts."""

    daemon_threads = True
    allow_reuse_address = True
    timeout = 0.5

    def __init__(self, address, handler, cfg, bind=True):
        HTTPServer.__init__(self, address, handler, bind_and_activate=bind)
        self.cfg = cfg
        self.key_value = cfg["key_value"]
        self._lock = threading.Lock()
        self._idle = threading.Condition(self._lock)
        self._active = 0  # admitted requests whose answer is not yet sent
        self._stopped = False
        # stop_all writes one byte that is never read, so from then on this
        # pipe is readable in every supervising select: that is the stop.
        self._wake_r, self._wake_w = os.pipe()

    @property
    def stopped(self):
        return self._stopped

    def begin(self):
        """Count one request from its admission until its answer is sent.

        False once stopped: a request that comes after a stop is not admitted,
        so it spends nothing.  Every child runs inside a counted request.
        """
        with self._lock:
            if self._stopped:
                return False
            self._active += 1
            return True

    def end(self):
        with self._lock:
            self._active -= 1
            self._idle.notify_all()

    def stop_all(self):
        """Admit nothing new; have every running child's group killed; wait until
        every admitted request is over: child reaped, work folder removed,
        admission released, answer sent and logged."""
        with self._lock:
            if not self._stopped:
                self._stopped = True
                try:
                    os.write(self._wake_w, b"x")
                except OSError:
                    pass
            self._idle.wait_for(lambda: not self._active, _STOP_WAIT_S)

    def server_close(self):
        HTTPServer.server_close(self)
        with self._lock:
            # Only when no watch can use the pipe again: stopped, so no new
            # request, and no request left, so no running watch.
            if self._stopped and not self._active and self._wake_r >= 0:
                os.close(self._wake_r)
                os.close(self._wake_w)
                self._wake_r = self._wake_w = -1

    def handle_error(self, request, client_address):
        # Never print tracebacks or exception text.
        pass

    # ---- the one child path ---------------------------------------------

    def run_child(self, argv, env, data, conn, deadline_s, cap, pass_fds=()):
        """Launch, watch, kill and reap one child; return a ChildResult.

        ``data`` (bytes) goes on stdin; None means stdin is /dev/null.  The
        stopped check and the launch happen under the lock stop_all takes.
        Whatever happens after the launch, exceptions included, the child's
        group is killed, the child reaped and its group emptied before this
        returns or raises.
        """
        work_dir = tempfile.mkdtemp(prefix="gtcp-")
        try:
            proc = None
            try:
                with self._lock:
                    if self._stopped:
                        return ChildResult(why=_STOP)
                    proc = subprocess.Popen(
                        argv,
                        stdin=subprocess.DEVNULL if data is None else subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        env=env,
                        cwd=work_dir,
                        start_new_session=True,
                        pass_fds=tuple(pass_fds),
                        bufsize=0,
                    )
                return self._watch(proc, data, conn, deadline_s, cap)
            finally:
                if proc is not None:
                    # Reaped already only by _watch, which emptied the group then.
                    reaped = proc.returncode is not None
                    if not reaped:
                        _kill_group(proc)  # leader not reaped, so its pgid is still ours
                    for stream in (proc.stdin, proc.stdout):
                        try:
                            if stream is not None:
                                stream.close()
                        except Exception:
                            pass
                    if not reaped:
                        _reap(proc)
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

    def _watch(self, proc, data, conn, deadline_s, cap):
        """One poll loop over the prompt, the output, the client and the stop pipe.

        Returns when the child has exited and its output is drained, or with
        the reason it must be killed.  Never signals or reaps the child except
        when it is seen to exit: then its group is emptied at once, so a
        helper holding stdout does not hold the answer.  run_child does the
        rest.  poll, not select: select fails for descriptors from 1024 up.
        """
        end = time.monotonic() + float(deadline_s)
        out = bytearray()
        wfd, pending = None, b""
        if data is not None:
            wfd, pending = proc.stdin.fileno(), memoryview(data)
            os.set_blocking(wfd, False)
        rfd = proc.stdout.fileno()
        cfd = None if conn is None else conn.fileno()
        eof = False
        exited_at = None

        def result(why=None):
            return ChildResult(proc.returncode, bytes(out), why == _CAPPED, why)

        while True:
            if wfd is not None and not pending:
                proc.stdin.close()  # the whole prompt is delivered
                wfd = None
            if exited_at is None and proc.poll() is not None:
                exited_at = time.monotonic()
                _empty_group(proc)  # what is left of its group
                if wfd is not None:
                    return result(_INPUT)  # it left before taking the whole prompt
            if exited_at is not None and (eof or time.monotonic() - exited_at > _GRACE_S):
                return result()
            remaining = end - time.monotonic()
            if remaining <= 0:
                return result(_DEADLINE)
            poller = select.poll()
            for fd in [self._wake_r] + ([] if eof else [rfd]) + ([] if cfd is None else [cfd]):
                poller.register(fd, select.POLLIN)
            if wfd is not None:
                poller.register(wfd, select.POLLOUT)
            try:
                events = poller.poll(math.ceil(min(remaining, _TICK_S) * 1000))
            except (OSError, ValueError):
                return result(_FAILED)
            if any(ev & select.POLLNVAL for _, ev in events):
                return result(_FAILED)
            readable = {fd for fd, ev in events if ev & _IN}
            writable = {fd for fd, ev in events if ev & _OUT}
            if self._stopped or self._wake_r in readable:
                return result(_STOP)
            if cfd is not None and cfd in readable:
                try:
                    got = conn.recv(_CHUNK)
                except OSError:
                    got = b""
                if not got:
                    return result(_DISCONNECT)
                # Bytes after the request are discarded and the watch goes on.
            if rfd in readable:
                try:
                    chunk = os.read(rfd, _CHUNK)
                except (BlockingIOError, InterruptedError):
                    chunk = None
                except OSError:
                    chunk = b""
                if chunk == b"":
                    eof = True
                elif chunk:
                    out += chunk
                    if len(out) > cap:
                        return result(_CAPPED)
            if wfd is not None and wfd in writable:
                try:
                    pending = pending[os.write(wfd, pending[:_CHUNK]):]
                except (BlockingIOError, InterruptedError):
                    pass
                except OSError:
                    return result(_INPUT)

    def auth_status(self, conn):
        """An ``auth`` callable for check(): `claude auth status` as a supervised child."""
        def run(binary, env):
            res = self.run_child([binary, "auth", "status"], env, None, conn, _AUTH_S, _AUTH_MAX)
            if res.why is not None or res.rc != 0:
                raise gt_farm_proxy_check.Refusal("sign_in")
            return res.out
        return run


class ProxyHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    # ---- plumbing -----------------------------------------------------

    def log_message(self, format, *args):
        pass

    def log_error(self, format, *args):
        pass

    def handle_expect_100(self):
        # No interim answer: the first thing a client hears is the final one.
        return True

    def handle_one_request(self):
        """One entry point for every method; no do_<METHOD> dispatch."""
        self._model = self._wait_s = None
        self._counted = False  # set by _handle when the server counts this request
        try:
            self.raw_requestline = self.rfile.readline(65537)
            if len(self.raw_requestline) > 65536:
                self.requestline = self.request_version = self.command = ""
                self.send_error(414)
                return
            if not self.raw_requestline:
                self.close_connection = True
                return
            if not self.parse_request():
                return  # send_error has answered and logged
            try:
                status, word, body = self._handle()
            except Exception:
                status, word, body = 502, "failed", _err("failed")
            self._respond(status, body, word)
        except TimeoutError:
            self.close_connection = True
        finally:
            if self._counted:  # only now, with the answer sent and logged, may a stop finish
                self._counted = False
                self.server.end()

    def send_error(self, code, message=None, explain=None):
        word = "bad_request" if 400 <= code < 500 else "failed"
        self._respond(code, _err(word), word)

    def _log(self, status, word):
        try:
            stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            sys.stderr.write("%s %s %s %s\n" % (stamp, status, word, self._model or "-"))
            sys.stderr.flush()
        except Exception:
            pass

    def _respond(self, status, body, word):
        # The base parser passes HTTPStatus members, which before Python 3.11
        # format as "HTTPStatus.BAD_REQUEST"; the log carries the number.
        status = int(status)
        self._log(status, word)
        self.close_connection = True
        # A request line the base parser could not read leaves it in HTTP/0.9
        # mode, which drops the status line and headers; every answer has them.
        self.request_version = self.protocol_version
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            if status == 429 and self._wait_s:
                self.send_header("Retry-After", str(self._wait_s))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
            self.wfile.flush()
        except Exception:
            pass

    def _one(self, name):
        """The header's value when it appears exactly once, else None."""
        values = self.headers.get_all(name) or []
        return values[0] if len(values) == 1 else None

    # ---- body reading -------------------------------------------------

    def _read_body(self, length):
        """Read exactly ``length`` bytes within READ_S overall, else None."""
        deadline = time.monotonic() + READ_S
        data = bytearray()
        try:
            while len(data) < length:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self.connection.settimeout(remaining)
                # read1 makes at most one receive, so no call outlives the deadline
                chunk = self.rfile.read1(min(_CHUNK, length - len(data)))
                if not chunk:
                    return None
                data += chunk
        except OSError:  # socket.timeout included
            return None
        finally:
            try:
                self.connection.settimeout(None)
            except OSError:
                pass
        return bytes(data)

    # ---- request handling ---------------------------------------------

    def _handle(self):
        server = self.server
        cfg = server.cfg

        # 0. a header block read whole.  The parser stops at the first line that
        # is not a header and keeps the rest as payload, and a folded line is
        # kept inside another header's value: either way some header lines
        # would be invisible to every check below.
        headers = self.headers
        if headers.defects or headers.get_payload() or any(
                "\r" in v or "\n" in v for _, v in headers.raw_items()):
            return 400, "bad_request", _err("bad_request")

        # 1. method; 2. path exactly as sent (the base parser rewrites a leading //)
        if self.command != "POST":
            return 405, "method", _err("method")
        if self.requestline.split()[1] != _PATH:
            return 404, "path", _err("path")

        # 3. host / origin
        if self._one("Host") != "%s:%d" % (HOST, server.server_address[1]):
            return 403, "origin", _err("origin")
        if self.headers.get_all("Origin"):
            return 403, "origin", _err("origin")

        # 4. authorization
        auth = self._one("Authorization")
        expected = ("Bearer " + server.key_value).encode("utf-8")
        if auth is None or not hmac.compare_digest(auth.encode("utf-8"), expected):
            return 401, "access", _err("access")

        # 5. framing
        if self.headers.get_all("Transfer-Encoding"):
            return 400, "bad_request", _err("bad_request")
        cl = self._one("Content-Length")
        if cl is None or _DIGITS.fullmatch(cl) is None:
            return 400, "bad_request", _err("bad_request")
        digits = cl.lstrip("0") or "0"
        if len(digits) > len(str(MAX_BODY)) or int(digits) > MAX_BODY:
            return 413, "too_large", _err("too_large")

        # 6. body + parse
        raw = self._read_body(int(digits))
        if raw is None:
            return 400, "bad_request", _err("bad_request")
        try:
            model, prompt = parse_request(raw)
        except Bad as exc:
            return exc.status, exc.reason, _err(exc.reason)
        self._model = model

        # 7. admission (a free slot, one per build lane), released only after _call (and so the reap) is over.
        # Counted from here until the answer is sent (handle_one_request ends
        # the count), so a stop waits for the work folder, answer and log line.
        self._counted = server.begin()
        if not self._counted:
            return 502, "failed", _err("failed")
        try:
            admission = admit(cfg["state_dir"])
        except Refusal as exc:
            reason = getattr(exc, "reason", None) or str(exc)
            return 429, reason, _err(reason)
        try:
            return self._call(server, cfg, admission, model, prompt)
        finally:
            admission.release()

    def _call(self, server, cfg, admission, model, prompt):
        # 8. environment + commissioned binary
        try:
            env = build_env(os.environ)
            auth = cfg["auth"] if cfg["auth"] is not None else server.auth_status(self.connection)
            binary = check(cfg["record_path"], cfg["home"], env, cfg["managed"], auth)
        except Exception:
            return 502, "check", _err("check")

        # 9, 10. launch and supervise
        res = server.run_child(
            build_argv(binary, model), env, prompt.encode("utf-8"), self.connection,
            cfg["deadline_s"], MAX_STDOUT, pass_fds=(admission.fd,))
        if res.why not in (None, _CAPPED):
            return 502, "failed", _err("failed")

        # 11. served models and reply
        served = []
        try:
            parsed = json.loads(res.out.decode("utf-8", "replace"))
        except Exception:
            parsed = None
        if isinstance(parsed, dict) and isinstance(parsed.get("modelUsage"), dict):
            served = [key for key in parsed["modelUsage"] if isinstance(key, str)]
        rc = res.rc if res.rc is not None else -1
        now, result = int(time.time()), classify(rc, res.out, res.capped)
        status, body = build_reply(model, result, served, now)
        if type(result.get("reset_at")) is int and result["reset_at"] > now:   # when the plan says it comes back: the
            self._wait_s = result["reset_at"] - now                            # header is all the gateway passes on
        return status, ("ok" if status == 200 else _word_from_body(body)), body


def make_server(cfg, port=PORT, listen_fd=None):
    """Build a loopback-bound threaded server ready for serve_forever(). ``listen_fd``: an already listening socket
    of the route window, which then keeps the port when this process ends; it must be on HOST."""
    cfg = dict(cfg)
    cfg["key_value"] = ensure_key(cfg["key_path"])
    if listen_fd is None:
        return FarmServer((HOST, port), ProxyHandler, cfg)
    given = socket.socket(fileno=listen_fd)
    given.set_inheritable(False)                  # never the claude child's
    if given.getsockname()[0] != HOST:
        raise ValueError("listen")
    server = FarmServer((HOST, 0), ProxyHandler, cfg, bind=False)
    server.socket.close()
    server.socket, server.server_address = given, given.getsockname()
    return server


def _watch_owner_fd(fd, stop):
    """Ask for a stop when the owner file descriptor reaches EOF."""
    try:
        while os.read(fd, 4096):
            pass
    except OSError:
        pass
    stop.set()


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--state", required=True)
    parser.add_argument("--record", required=True)
    parser.add_argument("--key", required=True)
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--listen-fd", type=int, default=None)
    parser.add_argument("--owner-fd", type=int, default=None)
    args = parser.parse_args(argv)

    # Handlers before anything else, so a signal at any later moment ends in
    # the clean exit below.  They only set the flag; the stop runs here.
    stop = threading.Event()

    def on_signal(signum, frame):
        stop.set()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    home = os.environ.get("HOME")
    if not home:
        sys.exit(1)

    cfg = {
        "state_dir": args.state,
        "record_path": args.record,
        "key_path": args.key,
        "home": home,
        "managed": gt_farm_proxy_check.MANAGED,
        "deadline_s": DEADLINE_S,
        "auth": None,  # the handler then runs `claude auth status` as a supervised child
    }

    server = make_server(cfg, args.port, args.listen_fd)
    print("ready %d" % (server.server_address[1],))
    sys.stdout.flush()

    if args.owner_fd is not None:
        threading.Thread(target=_watch_owner_fd, args=(args.owner_fd, stop), daemon=True).start()

    while not stop.is_set():
        server.handle_request()
    server.stop_all()
    server.server_close()
    sys.exit(0)


if __name__ == "__main__":
    main()
