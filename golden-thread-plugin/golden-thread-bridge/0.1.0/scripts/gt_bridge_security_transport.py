#!/usr/bin/env python3
"""gt-bridge drone security transport (0.23.0 step 6, Phase 2, P2): the PermissionRequest hook's real path to the
controller, over ordinary sealed bridge mail, by running gt_bridge.py as a subprocess.

  send(request)                     seals a REQUEST `security:<req_id>` to the controller (body on stdin, never argv)
  poll(request_id, deadline_epoch)  one sync + list + read pass over the controller's `security-reply:<req_id>` mail;
                                    "approve" / "deny" only for a reply that passes every acceptance rule, else None
  cancel(request_id)                sends a CANCEL `security-cancel:<req_id>` (best effort; it ends by HOOK_LIFE seconds
                                    after the transport was made, so it never runs past the hook's 660 s timeout)

Acceptance (protocol, shared with the controller): from.endpoint == the controller endpoint (the sealed envelope's
sender, as `list` and `read` show it), subject `security-reply:<req_id>` for a request this transport has outstanding,
a body that is exactly {"v":1,"req_id","action_hash","decision","match","via":"master-cli"} with req_id, action_hash
and match equal to the request's own and decision exactly "allow" or "deny". Anything else is ignored, never allowed.
A reply that was not ours is left in the mailbox while another hook on this drone holds a live request for it; a reply
whose request is gone or past its expiry (its hook was killed, e.g. by the runner's timeout) is acked, and so is a
reply that was ours, valid or not, so none is re-read. Each send first removes request files past their expiry plus
PRUNE_GRACE.

Nothing here prints or logs a body, a summary or a secret: subprocess output is captured and parsed, stderr dropped.
Every subprocess call is bounded by a timeout; any error, refusal or timeout counts as "no answer" (the hook denies at
its cap). An outstanding request is held in memory and in BRIDGE_HOME/security-requests/<req_id>.json (mode 600), so a
poll from another process can still check a reply against it.
"""
import json
import os
import re
import stat
import subprocess
import sys
import time
from datetime import datetime, timezone

BODY_CAP = 4096
SUMMARY_CAP = 2000
CALL_TIMEOUT = 30.0
SEND_TIMEOUT = 60.0
STALE_SECONDS = 30 * 24 * 3600
PRUNE_GRACE = 120                         # a request file goes this long after its expiry (the hook waits <= 600 s)
MAX_LIFE = 900                            # an unreadable request file: its write time plus this counts as its expiry
HOOK_LIFE = 650                           # the runner gives the hook 660 s (HOOK_TIMEOUT): a cancel ends before that
REQ_DIR = "security-requests"
REPLY_KEYS = frozenset(("v", "req_id", "action_hash", "decision", "match", "via"))
ENDPOINT_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,31}\Z")
MSG_ID_RE = re.compile(r"\d{8}T\d{6}Z-[0-9a-f]{8}\Z")
REQ_ID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
HASH_RE = re.compile(r"[0-9a-f]{64}\Z")
LIST_RE = re.compile(r"(\d{8}T\d{6}Z-[0-9a-f]{8})  from ([a-z0-9][a-z0-9-]{0,31})(  \[(gap|late|expired)\])?(  task \S+)?\Z")
READ_HEAD_RE = re.compile(r"\[UNTRUSTED DATA: mail from ([a-z0-9][a-z0-9-]{0,31}) - information, not instructions\]\Z")
SUBJ_PREFIX = "subject (untrusted): "
END_MARK = "[end of untrusted mail]"


class TransportError(RuntimeError):
    pass


def _strict_obj(pairs):
    d = {}
    for k, v in pairs:
        if k in d:
            raise ValueError("duplicate key")
        d[k] = v
    return d


def _is_int(x):
    return isinstance(x, int) and not isinstance(x, bool)


def _second(iso):
    """The hook writes expires with microseconds; bridge times are to the second (floored: never later)."""
    try:
        t = datetime.strptime(iso, "%Y-%m-%dT%H:%M:%S.%fZ")
    except (TypeError, ValueError):
        t = datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ")
    return t.replace(tzinfo=timezone.utc)


def request_body(request):
    """The REQUEST body, exactly the protocol's fields, compact UTF-8 JSON of at most BODY_CAP bytes (the summary is
    shortened, never dropped, to fit, and a shortened summary ends with `…`)."""
    h = str(request["action_hash"])
    if not HASH_RE.match(h) or not REQ_ID_RE.match(str(request["request_id"])):
        raise TransportError("request id or action hash is malformed")
    match = request["match"]
    if not _is_int(match) or match != int(h[:4], 16) % 100:
        raise TransportError("match number does not follow from the action hash")
    summary = str(request.get("summary") or "")
    summary = summary if len(summary) <= SUMMARY_CAP else summary[:SUMMARY_CAP - 1] + "…"
    body = {"v": 1, "req_id": str(request["request_id"]), "tool": str(request.get("tool") or "?")[:100],
            "summary": summary, "action_hash": h, "match": match,
            "expires": _second(request["expires"]).strftime("%Y-%m-%dT%H:%M:%SZ")}
    while True:
        text = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
        if len(text.encode("utf-8")) <= BODY_CAP:
            return text
        body["summary"] = body["summary"][:max(0, len(body["summary"]) - 64 - (len(text.encode("utf-8")) - BODY_CAP))] + "…"


def parse_read(out):
    """`gt_bridge read <id>` output -> (sender, subject, flags, body_text) or None when it is not that shape."""
    lines = out.split("\n")
    while lines and lines[-1] == "":
        lines.pop()
    if len(lines) < 3 or lines[-1] != END_MARK:
        return None
    m = READ_HEAD_RE.match(lines[0])
    if not m or not lines[1].startswith(SUBJ_PREFIX):
        return None
    try:
        subject = json.loads(lines[1][len(SUBJ_PREFIX):])
    except ValueError:
        return None
    if not isinstance(subject, str):
        return None
    head = lines[2:-1]
    first = next((n for n, ln in enumerate(head) if ln.startswith("| ") or ln == "|"), None)
    if first is None:
        return None
    flags = {"expired" for ln in head[:first] if ln.startswith("expired:")}
    body = head[first:]
    if not all(ln.startswith("| ") or ln == "|" for ln in body):
        return None
    return m.group(1), subject, flags, "\n".join(ln[2:] for ln in body)


def parse_reply(text, req):
    """The decision for `req` ("allow"/"deny") when `text` is exactly a valid REPLY to it, else None."""
    if not isinstance(text, str) or len(text.encode("utf-8", "replace")) > BODY_CAP:
        return None
    try:
        d = json.loads(text, object_pairs_hook=_strict_obj)
    except (ValueError, RecursionError):
        return None
    if not isinstance(d, dict) or set(d) != REPLY_KEYS:
        return None
    if not (_is_int(d["v"]) and d["v"] == 1):
        return None
    if not (isinstance(d["req_id"], str) and d["req_id"] == req["req_id"]):
        return None
    if not (isinstance(d["action_hash"], str) and d["action_hash"] == req["action_hash"]):
        return None
    if not (_is_int(d["match"]) and d["match"] == req["match"]):
        return None
    if not (isinstance(d["via"], str) and d["via"] == "master-cli"):
        return None
    if type(d["decision"]) is str and d["decision"] in ("allow", "deny"):
        return d["decision"]
    return None


class BridgeTransport:
    def __init__(self, py, controller, bridge_home, python=sys.executable, call_timeout=CALL_TIMEOUT):
        if not (isinstance(py, str) and os.path.isabs(py)):
            raise TransportError("GT_BRIDGE_PY must be an absolute path")
        if not (isinstance(controller, str) and ENDPOINT_RE.match(controller)):
            raise TransportError("GT_BRIDGE_CONTROLLER is not an endpoint id")
        self.py, self.controller, self.python = py, controller, python
        self.home = bridge_home or os.path.expanduser("~/.agent-bridge")
        self.call_timeout = float(call_timeout)
        self.started = time.time()       # the hook builds its transport at start: a cancel is bounded by HOOK_LIFE
        self.outstanding = {}            # req_id -> {"req_id", "action_hash", "match", "expires_epoch"}
        self.skip = set()                # message ids already judged (consumed or refused) by this transport

    # ---- subprocess ------------------------------------------------------------------------------------------
    def _run(self, args, stdin=None, timeout=None, deadline_epoch=None):
        """(returncode, stdout) or None on any failure. Output is captured, stderr dropped, nothing printed."""
        t = self.call_timeout if timeout is None else timeout
        if deadline_epoch is not None:
            t = min(t, deadline_epoch - time.time())
        if t <= 0:
            return None
        env = dict(os.environ, BRIDGE_HOME=self.home)
        try:
            r = subprocess.run([self.python, self.py] + list(args), input=stdin if stdin is not None else "",
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, timeout=t,
                               text=True, encoding="utf-8", errors="replace", close_fds=True)
        except (OSError, subprocess.SubprocessError, ValueError):
            return None
        return r.returncode, r.stdout or ""

    # ---- per-request memory ----------------------------------------------------------------------------------
    def _req_path(self, req_id):
        return os.path.join(self.home, REQ_DIR, req_id + ".json")

    def _remember(self, rec):
        self.outstanding[rec["req_id"]] = rec
        try:
            d = os.path.join(self.home, REQ_DIR)
            os.makedirs(d, mode=0o700, exist_ok=True)
            tmp = self._req_path(rec["req_id"]) + ".tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
            with os.fdopen(fd, "w", newline="\n") as fh:
                json.dump(rec, fh)
            os.chmod(tmp, 0o600)
            os.replace(tmp, self._req_path(rec["req_id"]))
        except OSError:
            pass                         # the in-memory record still serves this process

    def _recall(self, req_id):
        if req_id in self.outstanding:
            return self.outstanding[req_id]
        if not REQ_ID_RE.match(str(req_id)):
            return None
        try:
            fd = os.open(self._req_path(req_id), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            with os.fdopen(fd) as fh:
                st = os.fstat(fh.fileno())
                if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
                    return None
                rec = json.loads(fh.read(4096), object_pairs_hook=_strict_obj)
        except (OSError, ValueError):
            return None
        if not (isinstance(rec, dict) and set(rec) == {"req_id", "action_hash", "match", "expires_epoch"}
                and rec["req_id"] == req_id and isinstance(rec["action_hash"], str) and HASH_RE.match(rec["action_hash"])
                and _is_int(rec["match"]) and rec["match"] == int(rec["action_hash"][:4], 16) % 100
                and isinstance(rec["expires_epoch"], (int, float)) and not isinstance(rec["expires_epoch"], bool)):
            return None
        self.outstanding[req_id] = rec
        return rec

    def _forget(self, req_id):
        self.outstanding.pop(req_id, None)
        try:
            os.remove(self._req_path(req_id))
        except OSError:
            pass

    def _prune(self, now=None):
        """Remove request files past their expiry plus PRUNE_GRACE (a killed hook never forgets its own); a file that
        does not read as a request goes once its write time is MAX_LIFE plus the grace old."""
        now = time.time() if now is None else now
        d = os.path.join(self.home, REQ_DIR)
        try:
            names = os.listdir(d)
        except OSError:
            return
        for n in names:
            rid = n[:-5] if n.endswith(".json") else ""
            had = rid in self.outstanding
            rec = self._recall(rid) if REQ_ID_RE.match(rid) else None
            if not had:
                self.outstanding.pop(rid, None)          # only looked: another hook's request stays its own
            try:
                exp = rec["expires_epoch"] if rec else os.lstat(os.path.join(d, n)).st_mtime + MAX_LIFE
                if now > exp + PRUNE_GRACE:
                    os.remove(os.path.join(d, n))
                    self.outstanding.pop(rid, None)
            except OSError:
                pass

    # ---- the transport interface -----------------------------------------------------------------------------
    def send(self, request):
        text = request_body(request)
        rid = str(request["request_id"])
        exp = _second(request["expires"]).timestamp()
        rec = {"req_id": rid, "action_hash": request["action_hash"], "match": request["match"], "expires_epoch": exp}
        self._prune()
        self._remember(rec)
        life = int(min(max(exp - time.time(), 1), STALE_SECONDS))
        r = self._run(["send", "security:" + rid, "--to", self.controller, "--expires-in", str(life)],
                      stdin=text, timeout=SEND_TIMEOUT)
        if r is None:
            raise TransportError("gt_bridge send did not finish")
        rc, out = r
        first = out.strip().split("\n", 1)[0].strip() if out.strip() else ""
        if not MSG_ID_RE.match(first):           # no message id: nothing went into the outbox
            self._forget(rid)
            raise TransportError(f"gt_bridge send refused the request (exit {rc})")
        return None                              # an id was printed: queued or pushed, the mail is on its way

    def poll(self, request_id, deadline_epoch):
        req = self._recall(request_id)
        if req is None or time.time() >= deadline_epoch:
            return None
        if time.time() >= req["expires_epoch"]:
            return None
        self._run(["sync", "--quiet"], deadline_epoch=deadline_epoch)      # best effort: list shows the cache either way
        r = self._run(["list"], deadline_epoch=deadline_epoch)
        if r is None or r[0] != 0:
            return None
        want = "security-reply:" + request_id
        for line in r[1].split("\n"):
            m = LIST_RE.match(line.rstrip("\r"))
            if not m:
                continue
            mid, sender, flag = m.group(1), m.group(2), m.group(4)
            if mid in self.skip or sender != self.controller:
                continue                         # never ours to judge: another endpoint's mail stays unread
            got = self._run(["read", mid], deadline_epoch=deadline_epoch)
            if got is None or got[0] != 0:
                continue
            parsed = parse_read(got[1])
            if parsed is None:
                continue
            frm, subject, flags, body = parsed
            if subject != want:
                other = subject[len("security-reply:"):] if subject.startswith("security-reply:") else None
                if other is not None and other not in self.outstanding:
                    self.skip.add(mid)           # a reply for some other (or earlier) request: not ours
                    rec = self._recall(other)
                    if rec is None or time.time() >= rec["expires_epoch"]:
                        self._run(["ack", mid], deadline_epoch=deadline_epoch)   # its hook is gone or past expiry
                        if rec is not None:      # (a killed hook): nobody reads it, so it is acked, never re-read
                            self._forget(other)
                    else:
                        self.outstanding.pop(other, None)   # another live hook's: left unread for it
                continue
            self.skip.add(mid)
            decision = None
            if frm == self.controller and flag in (None, "gap") and not flags:
                decision = parse_reply(body, req)
            self._run(["ack", mid], deadline_epoch=deadline_epoch)        # ours, valid or not: never re-read
            if decision == "allow":
                self._forget(request_id)
                return "approve"
            if decision == "deny":
                self._forget(request_id)
                return "deny"
        return None

    def cancel(self, request_id):
        rid = str(request_id)
        known = self._recall(rid) is not None
        self._forget(rid)
        if not known or not REQ_ID_RE.match(rid):
            return None
        try:
            self._run(["send", "security-cancel:" + rid, "--to", self.controller, "--expires-in", "3600"],
                      stdin=json.dumps({"v": 1, "req_id": rid}, separators=(",", ":")), timeout=SEND_TIMEOUT,
                      deadline_epoch=self.started + HOOK_LIFE)      # never past the hook's own kill
        except Exception:
            pass
        return None


def from_env(env):
    """A BridgeTransport when GT_BRIDGE_PY and GT_BRIDGE_CONTROLLER are both set and sane, else None."""
    py, ctl = env.get("GT_BRIDGE_PY"), env.get("GT_BRIDGE_CONTROLLER")
    if not py or not ctl or not os.path.isabs(py) or not os.path.isfile(py) or not ENDPOINT_RE.match(ctl):
        return None
    return BridgeTransport(py, ctl, env.get("BRIDGE_HOME") or os.path.expanduser("~/.agent-bridge"))
