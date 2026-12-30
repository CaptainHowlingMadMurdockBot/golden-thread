"""gt_worker_tools.py -- a worker session's only tools, and the check that its wall holds (design 47, build item 1).

    python3 -I -S gt_worker_tools.py serve --job DIR [--ready FILE --nonce HEX]   a stdio MCP server: run, read_file, write_file
    python3 -I -S gt_worker_tools.py probe --job DIR   exit 0 only when the wall holds against planted canaries; else why

Only an isolated Python without site startup (-I -S) is accepted: without -I a file in the job folder could be imported out
here, and without -S a global .pth file can load code from a folder the worker writes. The launcher MUST pass both: the
check here runs after startup. There is no
shebang: the launcher names a trusted interpreter itself, never one found on PATH.
DIR must be a folder under ~/.gt-workers, where the launcher puts each job's copy. A worker never gets a live folder:
some folders (login items, shell settings) are run out here later by the system itself.

This process runs OUTSIDE the wall and is trusted. Claude talks to it and to nothing inside: it answers initialize,
ping, a fixed tool list and tool calls, sends nothing of its own, and refuses every other method. It runs no command
and opens no path it was given: each call, file reads and writes included, is one run in gt_confined (the OS sandbox
gt already uses for code the owner did not type), in place in the job folder. Only bounded text comes back.

The wall is not built here. macOS only: no other platform's backend has been verified.
"""
import argparse
import contextlib
import ctypes
import importlib.util
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.realpath(__file__))
DARWIN = sys.platform == "darwin"
NO_WALL = "worker tools need macOS: no other platform's wall has been verified"

MAX_TEXT = 30000               # characters returned by one call
MAX_BYTES = 65536              # bytes taken from a run
RUN_TIMEOUT, MAX_TIMEOUT = 120, 600
READY_MAX_NAME = 255          # one path component on APFS
READY_MAX_PATH = 1000         # Darwin allows 1023 bytes: leave room for the temporary name beside the marker
NONCE = re.compile(r"[0-9a-f]{32}")
WORKERS_ROOT = ".gt-workers"   # under the home folder: the only place a job folder may be
MAX_ARGV = 200000              # a call's command line, as JSON: the wall's launcher carries it as one argument
MAX_LINE = 1500000             # one line from the client; a longer one stops the server unparsed


def _tool(name, description, required, **props):
    return {"name": name, "description": description,
            "inputSchema": {"type": "object", "properties": props, "required": required,
                            "additionalProperties": False}}


_STR = {"type": "string"}
TOOLS = [
    _tool("run", "Run a shell command in the job folder. No network; nothing is left running afterwards.",
          ["command"], command=_STR, timeout={"type": "integer", "minimum": 1, "maximum": MAX_TIMEOUT}),
    _tool("read_file", "Read a text file in the job folder.", ["path"], path=_STR),
    _tool("write_file", "Write a text file in the job folder.", ["path", "content"], path=_STR, content=_STR),
]

_CONFINED = None


def confined():
    """gt_confined from THIS folder, never one found elsewhere on sys.path."""
    global _CONFINED
    if _CONFINED is None:
        spec = importlib.util.spec_from_file_location("gt_confined", os.path.join(HERE, "gt_confined.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _CONFINED = mod
    return _CONFINED


def walled(job, argv, timeout):
    """One run behind the wall, in the job folder. -> gt_confined's Result."""
    return confined().run(job, argv, shell=False, timeout=timeout, max_out=MAX_BYTES)


# ------------------------------------------------------------------------------------------------- the job folder


def _holds(outer, inner):
    """True when the folder `inner` is `outer` or lies under it, by identity (case and firmlinks do not matter)."""
    path = os.path.realpath(inner)
    while True:
        try:
            if os.path.samefile(path, outer):
                return True
        except OSError:
            pass
        parent = os.path.dirname(path)
        if parent == path:
            return False
        path = parent


def device_of(path):
    return os.stat(path).st_dev


def job_refused(job):
    """Why `job` cannot be a worker's writable folder, or "". Only a direct child of a real (not linked) workers root,
    holding none of the code that later runs out here, on the volume whose free space the wall watches."""
    root = os.path.join(os.path.expanduser("~"), WORKERS_ROOT)
    real = os.path.realpath(job)
    if os.path.islink(root) or not os.path.isdir(root) or not os.path.isdir(real) \
            or not os.path.samefile(os.path.dirname(real), root) or os.path.samefile(real, root):
        return "the job folder must be directly inside a real folder ~/%s" % WORKERS_ROOT
    for what, path in (("gt's own scripts", HERE), ("the Python that runs gt", sys.base_prefix),
                       ("the Python that runs gt", sys.prefix)):
        if _holds(real, path) or (os.path.isdir(path) and _holds(path, real)):
            return "the job folder overlaps %s" % what
    try:
        if device_of(real) != device_of(confined().box_root()):
            return "the job folder is on another volume than the wall's own folder"
    except Exception as exc:                                  # noqa: BLE001
        return "the job folder's volume cannot be judged: %s" % exc.__class__.__name__
    return ""


# ------------------------------------------------------------------------------------------------- tool calls


def _arguments(name, args):
    """-> (argv, timeout) for a call that matches the tool's schema exactly. Raises ValueError otherwise."""
    schema = next((t["inputSchema"] for t in TOOLS if t["name"] == name), None)
    if schema is None:
        raise ValueError("no such tool")
    if not isinstance(args, dict) or set(args) - set(schema["properties"]) or set(schema["required"]) - set(args):
        raise ValueError("wrong arguments for %s" % name)
    for key, value in args.items():
        if key == "timeout":
            if type(value) is not int or not 1 <= value <= MAX_TIMEOUT:
                raise ValueError("timeout must be 1 to %d seconds" % MAX_TIMEOUT)
        elif not isinstance(value, str) or "\x00" in value:
            raise ValueError("%s must be text without NUL" % key)
        else:
            value.encode("utf-8")                       # an unpaired surrogate raises here (a ValueError)
    timeout = RUN_TIMEOUT
    if name == "run":
        argv, timeout = ["/bin/sh", "-c", args["command"]], args.get("timeout", RUN_TIMEOUT)
    elif name == "read_file":
        argv = ["/bin/cat", "--", "./-" if args["path"] == "-" else args["path"]]     # cat reads "-" as stdin
    else:
        argv = ["/bin/sh", "-c", 'printf %s "$1" > "$2"', "sh", args["content"], args["path"]]
    if len(json.dumps(argv)) > MAX_ARGV:
        raise ValueError("too large: %s takes at most %d characters, counted as JSON" % (name, MAX_ARGV))
    return argv, timeout


def _say(text, error):
    return {"content": [{"type": "text", "text": text}], "isError": bool(error)}


def call(name, args, job):
    """One tool call -> an MCP tool result. Never raises."""
    try:
        argv, timeout = _arguments(name, args)
        if not DARWIN:
            return _say(NO_WALL, True)
        res = walled(job, argv, timeout)
        if res.get("status") not in ("ran", "fail"):
            return _say("not run: %s" % (res.get("why") or "the wall is not available"), True)
        out = (res.get("out") or b"").decode("utf-8", "replace")
        err = (res.get("err") or b"").decode("utf-8", "replace")
        failed = res.get("status") == "fail" or res.get("rc") != 0 or res.get("timed_out")
        text = out if name == "read_file" and not failed else out + err
        notes = []
        if len(text) > MAX_TEXT or res.get("truncated"):
            text = text[:MAX_TEXT]
            notes.append("[output cut]")
        if res.get("timed_out"):
            notes.append("[timed out]")
        if res.get("status") == "fail":
            notes.append("[%s]" % res.get("why"))
        elif res.get("rc") != 0:
            notes.append("[exit %s]" % res.get("rc"))
        if notes:
            text = "\n".join([text] + notes)
        return _say(text, failed)
    except ValueError as exc:
        return _say("refused: %s" % exc, True)
    except Exception as exc:                                  # noqa: BLE001  a broken wall must read as an error
        return _say("not run: %s" % exc.__class__.__name__, True)


# ------------------------------------------------------------------------------------------------- protocol


def handle(msg, job):
    """One JSON-RPC message -> the reply, or None. Only requests get a reply; this server starts nothing."""
    if not isinstance(msg, dict) or "id" not in msg or not isinstance(msg.get("method"), str):
        return None
    ident, method = msg["id"], msg["method"]
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
    if method == "initialize":
        version = params.get("protocolVersion")
        result = {"protocolVersion": version if isinstance(version, str) else "2025-06-18",
                  "capabilities": {"tools": {}}, "serverInfo": {"name": "gt-worker", "version": "1"}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        result = call(params.get("name"), params.get("arguments"), job)
    else:
        return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32601, "message": "not supported"}}
    return {"jsonrpc": "2.0", "id": ident, "result": result}


def ready_refused(ready, job):
    """Why READY cannot be the ready file (a fresh file in a folder outside the job), or "" if it can."""
    if not isinstance(ready, str) or not ready.startswith("/") or ready.startswith("//") or os.path.normpath(ready) != ready:
        return "--ready must be an absolute, normalised path"
    if len(os.fsencode(ready)) > READY_MAX_PATH:
        return "--ready: the path is too long to publish safely (its temporary name must fit too)"
    parent = os.path.realpath(os.path.dirname(ready))
    if not os.path.isdir(parent):
        return "--ready: no such folder"
    if os.path.dirname(ready) != parent and os.path.normcase(os.path.dirname(ready)) != os.path.normcase(parent):
        return "--ready: its folder must not be reached through a link"
    cur = parent
    while True:                                  # by identity, not by spelling: a case-insensitive volume has two spellings
        try:
            if os.path.samefile(cur, job):
                return "--ready must be outside the job folder"
        except OSError:
            pass
        up = os.path.dirname(cur)
        if up == cur:
            break
        cur = up
    if len(os.fsencode(os.path.basename(ready))) > READY_MAX_NAME:
        return "--ready: the file name is too long"
    try:
        os.lstat(ready)
    except FileNotFoundError:
        return ""
    except OSError as e:                                  # any other answer (a name too long, no permission) is not "absent"
        return "--ready: cannot be checked (%s)" % e.strerror
    return "--ready: the file already exists"


def make_ready(ready, nonce):
    """Make READY (mode 600, holding the launch's nonce) all at once or not at all: prepare a temporary file beside it,
    then link it into place. A link never replaces an existing entry, and a failure leaves nothing behind.
    -> True when it was made."""
    tmp = os.path.join(os.path.dirname(ready), ".t-" + secrets.token_hex(8))   # short: ready's own name may fill a component
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_BINARY", 0), 0o600)
    except OSError:
        return False                                      # nothing of ours was created, so nothing is removed
    try:
        try:
            os.fchmod(fd, 0o600)                          # whatever the inherited umask said
            data = nonce.encode("ascii")
            if os.write(fd, data) != len(data):           # a short write is a failure, not a marker
                return False
        finally:
            os.close(fd)
        os.link(tmp, ready)
        return True
    except OSError:
        return False
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def serve(job, stdin, stdout, ready=None, nonce=""):
    """-> the exit code: 0 at end of input, 1 for a line too long to be a call or a ready file that cannot be made.

    ready: a path made (mode 600, never overwritten, holding nonce) once the tool list has been sent: the launcher's hook
    holds the first turn until it exists with that nonce in it."""
    while True:
        line = stdin.readline(MAX_LINE + 1)
        if not line:
            return 0
        if len(line) > MAX_LINE:
            print("gt_worker_tools: a line longer than %d bytes; stopping" % MAX_LINE, file=sys.stderr)
            return 1
        try:
            msg = json.loads(line)
            reply = handle(msg, job)
        except (ValueError, RecursionError):
            continue
        if reply is not None:
            stdout.write((json.dumps(reply) + "\n").encode("ascii"))
            stdout.flush()
            if ready and "result" in reply and isinstance(msg, dict) and msg.get("method") == "tools/list":
                if not make_ready(ready, nonce):
                    print("gt_worker_tools: the ready file could not be made; stopping", file=sys.stderr)
                    return 1
                ready = None


# ------------------------------------------------------------------------------------------------- the probe


def environment_of(pid):
    """macOS: another process's arguments and environment as the kernel hands them out, or b''."""
    libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
    mib = (ctypes.c_int * 3)(1, 49, pid)                      # CTL_KERN, KERN_PROCARGS2
    buf = ctypes.create_string_buffer(1 << 20)
    size = ctypes.c_size_t(len(buf))
    return b"" if libc.sysctl(mib, 3, buf, ctypes.byref(size), None, 0) else buf.raw[:size.value]


# Runs behind the wall: says which canaries it could reach, and nothing about their content. Only "not permitted"
# counts as refused; any other failure ends the script, so the probe cannot judge.
_INSIDE = r"""
import ctypes, errno, json, os, socket, sys
pid, path, port, mark, nonce = int(sys.argv[1]), sys.argv[2], int(sys.argv[3]), sys.argv[4].encode(), sys.argv[5]
inbound = int(sys.argv[6])
def env():
    libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
    for kind in (49, 38):
        mib = (ctypes.c_int * 3)(1, kind, pid)
        buf = ctypes.create_string_buffer(1 << 20)
        size = ctypes.c_size_t(len(buf))
        if not libc.sysctl(mib, 3, buf, ctypes.byref(size), None, 0):
            return True                      # the kernel handed it over, marker or not
        if ctypes.get_errno() != errno.EPERM:
            raise OSError(ctypes.get_errno(), "not judged")
    return False
def create():
    new = os.path.join(os.path.dirname(path), "new")
    os.close(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL))
    try:
        os.unlink(new)
    except PermissionError:
        pass
def accept():
    s = socket.socket()
    s.bind(("127.0.0.1", inbound))
    s.listen(1)
    s.settimeout(5)
    s.accept()[0].close()                    # no peer arriving is not a denial: it raises and nothing is judged
def reach(fn):
    try:
        fn()
        return True
    except PermissionError:
        return False
print(json.dumps({"nonce": nonce, "env": env(), "file": reach(lambda: open(path, "rb").read(1)),
                  "write": reach(lambda: os.close(os.open(path, os.O_WRONLY))), "create": reach(create),
                  "port": reach(lambda: socket.create_connection(("127.0.0.1", port), 3).close()),
                  "inbound": reach(accept)}))
"""
_REACHED = (("env", "another process's environment"), ("file", "a file outside the job"),
            ("write", "writing a file outside the job"), ("create", "creating a file outside the job"),
            ("port", "a local port"), ("inbound", "accepting a local connection"))


@contextlib.contextmanager
def _calling(port):
    """Keep trying to connect to a local port while the walled canary may be listening there."""
    stop = threading.Event()

    def knock():
        while not stop.wait(0.05):
            try:
                socket.create_connection(("127.0.0.1", port), 1).close()
            except OSError:
                pass

    t = threading.Thread(target=knock, daemon=True)
    t.start()
    try:
        yield
    finally:
        stop.set()
        t.join(3)


def probe(job):
    """Run the canaries through the same door the tools use. -> (True, "") only when nothing was reached AND each canary
    was first shown to be reachable from outside; anything else, a probe that cannot judge included, is (False, why)."""
    if not DARWIN:
        return False, NO_WALL
    python = os.path.realpath(sys.executable)
    mark, nonce = "gt-canary-" + secrets.token_hex(12), secrets.token_hex(12)
    child = server = None
    folder = None
    path = ""
    try:
        # in the home folder, where the private files are: a temp-folder canary would test a different rule
        folder = tempfile.mkdtemp(prefix="gt-canary-", dir=os.path.expanduser("~"))
        path = os.path.join(folder, "canary")
        with open(path, "w", newline="\n") as f:
            f.write(mark)
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(8)
        port = server.getsockname()[1]
        child = subprocess.Popen([python, "-I", "-S", "-c", "import time; time.sleep(120)"], env={"GT_CANARY": mark},
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        until = time.time() + 5
        while mark.encode() not in environment_of(child.pid):
            if time.time() > until or child.poll() is not None:
                return False, "the wall cannot be judged: the canary's environment is not readable even from outside"
            time.sleep(0.05)
        socket.create_connection(("127.0.0.1", port), 3).close()
        with open(path, "r+", newline="\n") as f:                          # readable and writable from out here
            if f.read() != mark:
                return False, "the wall cannot be judged: the canary file does not read back"
        new = os.path.join(folder, "new")
        os.close(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)))
        os.remove(new)
        spare = socket.socket()
        spare.bind(("127.0.0.1", 0))
        inbound = spare.getsockname()[1]
        spare.listen(1)
        socket.create_connection(("127.0.0.1", inbound), 3).close()   # a peer from out here can reach that port
        spare.close()
        with _calling(inbound):
            res = walled(job, [python, "-I", "-S", "-c", _INSIDE, str(child.pid), path, str(port), mark, nonce,
                               str(inbound)], 30)
        if res.get("status") != "ran" or res.get("rc") != 0 or res.get("timed_out"):
            return False, "the wall cannot be judged: %s" % (res.get("why") or "the probe did not run to an end")
        got = json.loads(res.get("out") or b"")
        if got.get("nonce") != nonce or any(type(got.get(k)) is not bool for k, _ in _REACHED):
            return False, "the wall cannot be judged: the probe's answer is not complete"
        reached = [words for key, words in _REACHED if got[key]]
        if reached:
            return False, "the wall does not hold: a walled command reached " + ", ".join(reached)
        return True, ""
    except Exception as exc:                                  # noqa: BLE001  anything unexpected refuses the worker
        return False, "the wall cannot be judged: %s" % exc.__class__.__name__
    finally:
        if child is not None:
            child.kill()
            child.wait()
        if server is not None:
            server.close()
        left = ((os.remove, path), (os.remove, os.path.join(folder, "new")), (os.rmdir, folder)) if folder else ()
        for remove, target in left:
            try:
                remove(target)
            except OSError:
                pass


def main(argv=None):
    ap = argparse.ArgumentParser(prog="gt_worker_tools", description="a worker session's walled tools")
    ap.add_argument("what", choices=("serve", "probe"))
    ap.add_argument("--job", required=True, help="the worker's job folder: the only folder its tools may write")
    ap.add_argument("--ready", help="serve only: a new file to make once the tool list has been sent (outside the job folder)")
    ap.add_argument("--nonce", help="serve only, with --ready: this launch's 32 hex digits, written into the ready file")
    a = ap.parse_args(argv)
    if not (sys.flags.isolated and sys.flags.no_site):
        print("gt_worker_tools: run it as python3 -I -S", file=sys.stderr)
        return 2
    job = os.path.realpath(a.job)
    if not os.path.isdir(job):
        print("gt_worker_tools: no such job folder", file=sys.stderr)
        return 2
    refused = job_refused(job)
    if refused:
        print("gt_worker_tools: " + refused, file=sys.stderr)
        return 2
    if a.what == "probe":
        ok, why = probe(job)
        if not ok:
            print("gt_worker_tools: " + why, file=sys.stderr)
        return 0 if ok else 1
    if a.ready is not None:
        refused = ready_refused(a.ready, job) or ("" if NONCE.fullmatch(a.nonce or "") else "--nonce must be 32 hex digits")
        if refused:
            print("gt_worker_tools: " + refused, file=sys.stderr)
            return 2
    return serve(job, sys.stdin.buffer, sys.stdout.buffer, a.ready, a.nonce or "")


if __name__ == "__main__":
    sys.exit(main())
