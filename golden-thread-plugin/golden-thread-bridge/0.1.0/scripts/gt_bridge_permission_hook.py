#!/usr/bin/env python3
"""gt-bridge drone PermissionRequest hook (0.23.0 step 6, brief H2): a security request bubbles up to the controller.

Claude Code runs this as a `PermissionRequest` command hook in the drone's `claude -p` run when a tool call needs
permission. The hook never prompts locally: it builds one request (id, time, tool, scrubbed summary, action hash, match
number, expiry), hands it to the transport, waits for the controller's decision and prints
  {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {"behavior": "allow"|"deny", ...}}}
The run pauses inside the hook and continues in the same run (proven by the H2 spikes on 2.1.319 and 2.1.292).

Fail closed: the default (stub) transport, a transport error, a timeout, an answer other than "approve"/"deny", bad
input or SIGTERM/SIGINT all deny. Stdout carries the one decision document and nothing else; anything a transport
prints goes to stderr. The wait is GT_HOOK_WAIT seconds (default 300, never above 600); the hook's own `timeout`
field in the settings file must be higher than that (e.g. 660) so Claude Code never kills it first.

Transport (wired by the lead; the stub here raises):
  send(request) -> None
  poll(request_id, deadline_epoch) -> "approve" | "deny" | None   (None = still pending)
  cancel(request_id) -> None                                       (best effort, on timeout/error/signal)

Audit: one JSON line per request appended (under an flock) to GT_HOOK_AUDIT, default BRIDGE_HOME/permission-audit.log.
The request and the audit line carry the scrubbed summary only: the tool name, the cwd's last path component and the
target with secret-shaped strings redacted (capped at 2000 characters): the command text for Bash, the URL for
WebFetch, the file for Read/Write/Edit/NotebookEdit (as `<cwd name>/...` inside the cwd, else in full) and the first
argument values for an MCP tool (at most 200 characters). Never file contents or the environment.
"""
import hashlib
import json
import os
import re
import signal
import sys
import threading
import time
import uuid
from datetime import datetime, timezone

try:
    import fcntl
except ImportError:          # gt-bridge is POSIX-only; without fcntl the audit append is unlocked (still O_APPEND)
    fcntl = None

DEFAULT_WAIT = 300
MAX_WAIT = 600
DEFAULT_POLL = 2.0
SUMMARY_CAP = 2000
SUMMARY_BYTES = 3800                       # the summary as JSON in UTF-8: the 4096-byte request body never has to cut it
RED = "[REDACTED]"
RED_CMD = "[REDACTED:holds-a-command]"      # a value that runs something is never silently hidden from the approver


class TransportUnavailable(RuntimeError):
    pass


class StubTransport:
    """The default until the sealed-mail transport is wired: every call fails, so the hook denies."""
    def send(self, request):
        raise TransportUnavailable("gt-bridge permission hook: no security transport is wired (stub); denying")

    def poll(self, request_id, deadline_epoch):
        raise TransportUnavailable("gt-bridge permission hook: no security transport is wired (stub); denying")

    def cancel(self, request_id):
        return None


class _Interrupted(Exception):
    pass


# ---- scrubbing -------------------------------------------------------------------------------------------------
_SECRET_WORD = r"(?:key|token|secret|passw(?:or)?d|passwd|pwd|credential|auth|cookie|session)"
RED_WORDS = "[REDACTED:several-words]"     # a redacted value that holds whitespace is labelled, never hidden plainly
_CMD = ("$(", "${", "`", "|", ";", "&", "<", ">", "(", ")", "\n", "\\n")
# one word: a balanced quote inside the word is part of it; a value that starts with a quote then a space is not taken;
# `;`, `|` or `&` followed by a non-space stays inside it (`"--password=P@ss&word1"` is hidden whole, and labelled), and
# so does a backslash-newline right before more of the word (the shell joins the two lines: labelled)
VAL = r"(?!['\"](?:\s|$))((?:\"[^\"\s]*\"|'[^'\s]*'|\\\r?\n(?=\S)|[^\s&;|]|[;|&](?=\S))+)"
# a separator may cross a backslash-newline (a shell line continuation): the value after it is labelled, never shown
_WS = r"(?:\s|\\\r?\n)"
_CONT = r"\\\r?\n"


def _label(v, sep=""):
    """The replacement for a redacted value `v` (the one place the invariant lives): RED_CMD when `v` holds `$(`, `${`,
    a backtick, `|`, `;`, `&`, `<`, `>`, `(`, `)` or a line break (also its two-character form), or when the kept
    separator holds a line break (the value is the next line's first word) or is `=` then a space or tab (the shell runs
    the "value" as a command); RED_WORDS when `v` holds other whitespace; RED otherwise. A label already in `v` is kept,
    so a second scrub gives the same text. A plain RED therefore never covers whitespace."""
    if RED_CMD in v or any(c in v for c in _CMD) or re.search(r"[\r\n]", sep) or re.search(r"=[ \t]+$", sep):
        return RED_CMD
    if RED_WORDS in v or re.search(r"\s", v):
        return RED_WORDS
    return RED


def _red(m):
    """`<name><sep>` kept, the value (group 3) replaced by its label."""
    return m.group(1) + m.group(2) + _label(m.group(3), m.group(2))


def _red_flag(m):
    """Rule 3: a flag found inside a word (`new-session`, `dbus-run-session`) is not a flag, so what follows may be a
    command: labelled, never plain. Group 1 is the part of the word before the flag's first `-` (empty for a flag)."""
    prefix, flag, sep, value = m.group(1, 2, 4, 5)
    return prefix + flag + sep + (RED_CMD if prefix else _label(value, sep))


def _pem(m):
    """The PEM marker and its body go; the label judges the body only (the END marker's, if it matched)."""
    return _label(m.group("b") if m.group("b") is not None else m.group("c"))


_SCRUB = [
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----(?:(?P<b>.*?)-----END [A-Z0-9 ]*PRIVATE KEY-----"
                r"|(?P<c>[A-Za-z0-9+/=]*))", re.S), _pem),
    (re.compile(r"(?i)\b(bearer|basic|token)(" + _WS + r"+)[A-Za-z0-9._~+/=-]+"),
     lambda m: m.group(1) + m.group(2) + _label("", m.group(2))),
    # a flag holding a secret word: linear, tried only from a run's start (group 1: what precedes the first `-`) and
    # taken whole (lookahead plus back-reference)
    (re.compile(r"(?i)(?<![\w-])(\w*)(-(?=[\w-]*" + _SECRET_WORD + r")(?=([\w-]*))\3)(" + _WS + r"+|=(?:" + _CONT + _WS
                + r"*)?)" + VAL), _red_flag),
    # a name holding a secret word: linear, tried only from a run's start and taken whole (lookahead plus back-reference)
    (re.compile(r"(?i)(?<![\w.-])(?=[\w.-]*" + _SECRET_WORD + r")(?=([\w.-]*))\1(" + _WS + r"*[=:]" + _WS + r"*)" + VAL),
     _red),
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://[^\s/:@]*)(:)([^\s/]*)(?=@)"), _red),   # URL userinfo password
    (re.compile(r"((?i:mysql\w*|mariadb\w*|sshpass)\b[^\n;&|]*?\s-p)(" + _WS + r"*)(?!-)(\S+)"), _red),  # -pPW, -p PW
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), RED),
    # long base64 / hex / url-safe tokens; a run that holds `/` but not digits and both cases is a path: only its long
    # segments go (next rule); a run right after `/`, `.` or a word character (a path's or a host's middle) is left
    (re.compile(r"(?<![\w.+/-])(?!/)[A-Za-z0-9+/_-]{32,}={0,2}"),
     lambda m: m.group() if "/" in m.group() and not (re.search(r"\d", m.group()) and re.search(r"[a-z]", m.group())
                                                      and re.search(r"[A-Z]", m.group())) else RED),
    (re.compile(r"[A-Za-z0-9+_-]{32,}={0,2}"), RED),        # any 32+ run without `/` (a path segment or host label too)
]
_INVISIBLE = re.compile("[\xad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e"
                        "\u2060-\u206f\u3164\ufe00-\ufe0f\ufeff\uffa0\ufff9-\ufffb\U000e0000-\U000e007f\U000e0100-\U000e01ef]")


_LABEL_RE = re.compile(r"\[REDACTED(?::holds-a-command|:several-words)?\]")


def _cut(s, n):
    """`s[:n]`, moved back to before a redaction label the cut would split: a cut label (`[REDACTED:holds-a-com`) would
    read as a plain value on the controller's second scrub and lose its warning."""
    n = max(n, 0)
    for m in _LABEL_RE.finditer(s, max(0, n - 32), n + 32):
        if m.start() < n < m.end():
            return s[:m.start()]
    return s[:n]


def _marks(seg):
    return "".join(f"<U+{ord(c):04X}>" for c in seg if _INVISIBLE.match(c))


def scrub(text):
    """Secret shapes redacted, looked for with the zero-width, bidi and tag characters removed (none splits a secret);
    then each such character outside a redaction is shown as <U+XXXX> where it stood, never silently dropped."""
    raw = str(text)
    s = _INVISIBLE.sub("", raw)
    at = [i for i, ch in enumerate(raw) if not _INVISIBLE.match(ch)]    # each character's place in raw; None: redaction
    for rx, rep in _SCRUB:
        out, src, end = [], [], 0
        for m in rx.finditer(s):
            r = rep(m) if callable(rep) else m.expand(rep)
            n = len(os.path.commonprefix([r, m.group()]))                 # what a rule keeps (`--password=`) keeps its place
            out += [s[end:m.start()], r]
            src += at[end:m.start() + n] + [None] * (len(r) - n)
            end = m.end()
        if out:
            s, at = "".join(out) + s[end:], src + at[end:]
    if _INVISIBLE.search(raw):
        shown, prev, last = [], -1, -1
        for ch, p in zip(s + "\0", at + [len(raw)]):                    # a stop character marks the end of raw
            if p is not None:
                q = last + 1 if prev is not None else p                   # after a redaction: only the run right before
                while prev is None and q > last + 1 and _INVISIBLE.match(raw[q - 1]):
                    q -= 1
                shown.append(_marks(raw[q:p]))
                last = p
            shown.append(ch)
            prev = p
        s = "".join(shown)[:-1]
    if len(s) > SUMMARY_CAP:
        s = _cut(s, SUMMARY_CAP - 3) + "..."
    return s


_PATH_KEY = {"Read": "file_path", "Write": "file_path", "Edit": "file_path", "MultiEdit": "file_path",
             "NotebookEdit": "notebook_path"}
ARGS_CAP = 200
_PATHISH = ("path", "file", "url", "uri", "command", "target")
_TOOL_RE = re.compile(r"[A-Za-z0-9_.:-]+")


def _where(path, cwd):
    """A target file for the approver: `<cwd name>/<relative>` inside the cwd, else the path in full."""
    p = os.path.normpath(path)
    if isinstance(cwd, str) and cwd and os.path.isabs(p):
        c = os.path.normpath(cwd)
        if p == c or p.startswith(c.rstrip("/") + "/"):
            return os.path.join(os.path.basename(c), os.path.relpath(p, c))
    return p


def summarize(tool, tool_input, cwd):
    """`<Tool> in <cwd name>`, then the scrubbed target: the command (Bash), the URL (WebFetch), the file (Read, Write,
    Edit, NotebookEdit) or the arguments (an MCP tool: path-like keys first, at most ARGS_CAP characters with what was
    cut counted, then every key name). The whole summary stays under SUMMARY_CAP characters and SUMMARY_BYTES bytes,
    cut with a visible `…`. A literal `<U+` in the input is shown as `<\\U+`, never like a marked invisible character."""
    def sc(text):                                          # a literal `<U+` never reads like a mark
        return scrub(str(text).replace("<U+", "<\\U+"))
    name = re.sub(r":\s+", ":", os.path.basename(os.path.normpath(cwd))) if isinstance(cwd, str) and cwd else "?"   # no `: ` in a name
    t = str(tool)[:100]
    s = f"{t if _TOOL_RE.fullmatch(t) else _cut(sc(t), 100)} in {_cut(sc(name), 100)}"   # a tool name is never a secret
    ti = tool_input if isinstance(tool_input, dict) else {}
    if tool == "Bash" and isinstance(ti.get("command"), str):
        s += f": {sc(ti['command'])}"
    elif tool == "WebFetch" and isinstance(ti.get("url"), str):
        s += f": {sc(ti['url'])}"
    elif tool in _PATH_KEY and isinstance(ti.get(_PATH_KEY[tool]), str) and ti[_PATH_KEY[tool]]:
        s += f": {sc(_where(ti[_PATH_KEY[tool]], cwd))}"
    elif str(tool).startswith("mcp__") and ti:
        keys = sorted(ti, key=lambda k: not any(w in str(k).lower() for w in _PATHISH))
        args = " ".join(re.sub(r"\r\n?|\n", r"\\n", sc("; ".join(   # scrubbed first; then a line break shows as the two characters \n
            f"{k}={ti[k] if isinstance(ti[k], str) else json.dumps(ti[k], ensure_ascii=False)}" for k in keys))).split())
        cut = f"… (+{len(args) - ARGS_CAP} chars)" if len(args) > ARGS_CAP else ""
        s += f": {_cut(args, ARGS_CAP)}{cut} (args {sc(', '.join(map(str, keys)))})"     # no `:`: no scrub rule takes it
    size = lambda x: len(json.dumps(x, ensure_ascii=False).encode("utf-8", "replace"))
    if len(s) <= SUMMARY_CAP - 16 and size(s) <= SUMMARY_BYTES:
        return s
    s = _cut(s, SUMMARY_CAP - 17)
    while size(s + "…") > SUMMARY_BYTES:                  # a character is at most 6 bytes as JSON: never cut too far
        s = _cut(s, len(s) - max(1, (size(s + "…") - SUMMARY_BYTES) // 6))
    return s + "…"


# ---- the request -----------------------------------------------------------------------------------------------
def action_hash(tool, tool_input):
    canon = json.dumps(tool_input, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256((str(tool) + canon).encode("utf-8")).hexdigest()


def _iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def build_request(hook_input, wait, now=None):
    now = time.time() if now is None else now
    tool = str(hook_input.get("tool_name") or "?")
    ti = hook_input.get("tool_input")
    ti = ti if isinstance(ti, dict) else {}
    h = action_hash(tool, ti)
    return {"request_id": str(uuid.uuid4()), "time": _iso(now), "tool": tool,
            "summary": summarize(tool, ti, hook_input.get("cwd")), "action_hash": h,
            "match": int(h[:4], 16) % 100, "expires": _iso(now + wait)}


def wait_seconds(env):
    try:
        w = float(env.get("GT_HOOK_WAIT", DEFAULT_WAIT))
    except (TypeError, ValueError):
        w = DEFAULT_WAIT
    if w != w:                                              # NaN
        w = DEFAULT_WAIT
    return int(min(max(w, 1), MAX_WAIT))


def poll_seconds(env):
    try:
        p = float(env.get("GT_HOOK_POLL", DEFAULT_POLL))
    except (TypeError, ValueError):
        p = DEFAULT_POLL
    return min(max(p, 0.01), 30.0) if p == p else DEFAULT_POLL


def audit_path(env):
    p = env.get("GT_HOOK_AUDIT")
    if p:
        return p
    home = env.get("BRIDGE_HOME") or os.path.expanduser("~/.agent-bridge")
    return os.path.join(home, "permission-audit.log")


def write_audit(path, rec):
    line = (json.dumps(rec, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
    try:
        if fcntl:
            fcntl.flock(fd, fcntl.LOCK_EX)
        os.write(fd, line)
    finally:
        os.close(fd)


def output(behavior, message=None):
    dec = {"behavior": behavior}
    if behavior == "deny" and message:
        dec["message"] = message
    return {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": dec}}


# ---- the decision ----------------------------------------------------------------------------------------------
def decide(hook_input, transport, wait, poll_interval, stop=None, state=None):
    """Returns (output_dict, request_or_None, via, waited_seconds). Never raises except _Interrupted; `state` gets
    the request as soon as it is built, so an interrupted caller can still audit it under its own id."""
    t0 = time.monotonic()
    state = {} if state is None else state
    state["t0"] = t0
    req, sent = None, False
    try:
        req = build_request(hook_input, wait)
        state["req"] = req
        deadline_epoch = time.time() + wait
        deadline = t0 + wait
        transport.send(req)
        sent = True
        while True:
            if stop is not None and stop.is_set():
                raise _Interrupted()
            ans = transport.poll(req["request_id"], deadline_epoch)
            if ans == "approve":
                return output("allow"), req, "controller", time.monotonic() - t0
            if ans == "deny":
                return output("deny", "Denied by the gt-bridge controller."), req, "controller", time.monotonic() - t0
            if ans is not None:
                raise ValueError("unexpected answer from the transport")
            left = deadline - time.monotonic()
            if left <= 0:
                _cancel(transport, req)
                return (output("deny", "No decision from the gt-bridge controller before expiry; denied."), req,
                        "hook-timeout", time.monotonic() - t0)
            if stop is not None:
                stop.wait(min(poll_interval, left))
            else:
                time.sleep(min(poll_interval, left))
    except _Interrupted:
        if sent:
            _cancel(transport, req)
        raise
    except Exception as e:                                  # fail closed
        if sent:
            _cancel(transport, req)
        print(f"gt-bridge permission hook: {type(e).__name__}: {scrub(e)[:300]}", file=sys.stderr)
        return output("deny", "The gt-bridge security request failed; denied."), req, "error", time.monotonic() - t0


def _cancel(transport, req):
    try:
        fn = getattr(transport, "cancel", None)
        if fn and req:
            fn(req["request_id"])
    except Exception:
        pass


def _record(req, hook_input, decision, via, waited):
    if req is None:
        tool = str((hook_input or {}).get("tool_name") or "?") if isinstance(hook_input, dict) else "?"
        req = {"request_id": str(uuid.uuid4()), "time": _iso(time.time()), "tool": tool, "action_hash": None,
               "match": None, "summary": scrub(tool)[:100]}
    return {"request_id": req["request_id"], "time": req["time"], "tool": req["tool"],
            "action_hash": req["action_hash"], "match": req["match"], "decision": decision, "via": via,
            "wait": round(waited, 3), "summary": req["summary"]}


def main(transport=None, stdin=None, stdout=None, env=None, poll_interval=None, install_signals=True):
    stdin = stdin or sys.stdin
    real_out = stdout or sys.stdout
    env = os.environ if env is None else env
    transport = transport or StubTransport()
    stop = threading.Event()
    saved = sys.stdout
    sys.stdout = sys.stderr                                 # nothing but the decision reaches stdout
    old = {}
    result = None
    try:
        if install_signals and threading.current_thread() is threading.main_thread():
            def _on_sig(signum, frame):
                stop.set()
                raise _Interrupted()
            for s in (signal.SIGTERM, signal.SIGINT):
                old[s] = signal.signal(s, _on_sig)
        hook_input, req, via, waited = None, None, "error", 0.0
        st = {}
        try:
            try:
                hook_input = json.loads(stdin.read())
                if not isinstance(hook_input, dict):
                    raise ValueError("hook input is not an object")
            except _Interrupted:
                raise
            except Exception:
                result = output("deny", "Unreadable permission request; denied.")
            if result is None:
                result, req, via, waited = decide(hook_input, transport, wait_seconds(env),
                                                  poll_interval if poll_interval is not None else poll_seconds(env), stop, st)
        except _Interrupted:
            result = output("deny", "The gt-bridge hook was stopped before a decision; denied.")
            via = "error"
            req = st.get("req")
            waited = time.monotonic() - st["t0"] if "t0" in st else 0.0
        for s in old:                                       # decided: a late signal must not cut the output
            signal.signal(s, signal.SIG_IGN)
        try:
            write_audit(audit_path(env), _record(req, hook_input, result["hookSpecificOutput"]["decision"]["behavior"],
                                                 via, waited))
        except Exception as e:
            print(f"gt-bridge permission hook: audit write failed: {type(e).__name__}", file=sys.stderr)
    except _Interrupted:                                    # a second signal while finishing up
        result = result or output("deny", "The gt-bridge hook was stopped before a decision; denied.")
    finally:
        for s in old:
            try:
                signal.signal(s, signal.SIG_IGN)
            except Exception:
                pass
        sys.stdout = saved
    real_out.write(json.dumps(result or output("deny", "denied")))
    real_out.flush()
    return 0


def select_transport(env=None):
    """The sealed-mail BridgeTransport when the runner gave GT_BRIDGE_PY and GT_BRIDGE_CONTROLLER, else the stub (deny).
    Any failure to build it falls back to the stub: fail closed."""
    env = os.environ if env is None else env
    if not env.get("GT_BRIDGE_PY") or not env.get("GT_BRIDGE_CONTROLLER"):
        return StubTransport()
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        if here not in sys.path:
            sys.path.insert(0, here)
        import gt_bridge_security_transport as st
        return st.from_env(env) or StubTransport()
    except Exception as e:
        print(f"gt-bridge permission hook: security transport unavailable ({type(e).__name__}); denying",
              file=sys.stderr)
        return StubTransport()


if __name__ == "__main__":
    sys.exit(main(transport=select_transport()))
