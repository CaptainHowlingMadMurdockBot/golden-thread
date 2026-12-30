#!/usr/bin/env python3
"""gt_exec_audit.py - the execution audit journal: who asked gt to run what, from where, approved how (0.23.0).

    gt_exec_audit.py verify [--anchor COUNT:HASH] [--json]   # check the hash chain across every month; exit 1 if broken
    gt_exec_audit.py tail [N]                                # the last N records (default 20), one JSON object a line
    gt_exec_audit.py show AUDIT_ID                           # the begin and finish records of one launch
    gt_exec_audit.py head                                    # COUNT HASH: the chain head an integrity manifest anchors
    gt_exec_audit.py anchor [--accept]                       # check the journal against exec.anchor; --accept re-anchors

Owner, 2026-11-14: "there needs to be some capture of execution prompts and origin so that there can be
traceability -- key for the security of this end-to-end". The surfaces that write here (Console page and fix-button
commands, the Farm and LOTR wizards, the phone relay, Mission Control and drone starts, gt_form, judge steps) write a
`begin` record BEFORE they launch and a `finish` record after. A Console session's claude launch and its start, send,
decide and attach actions (gt_ui_session, gt_ui_attach) and Quick Ask (gt_quick_ask) write nothing here yet. Standard library only, no network, no model.

The journal
  ~/.claude/golden-thread/audit/exec-YYYY-MM.jsonl (UTC month; a new file each month), directory 700, files 600,
  outside the vault (it is never synced or committed). Append-only JSONL: every write is O_APPEND, under an
  exclusive lock on audit/exec.lock (flock; msvcrt on Windows), fsync'd. Each record carries `seq` (0, 1, 2, ...
  across months) and `prev_hash`, the SHA-256 of the previous valid record's line (64 zeros for the first), so an
  edit, delete, reorder or a deleted month file breaks the chain and `verify` names the first bad line. The audit
  directory and journal files are opened without following a symlink (O_NOFOLLOW, and through the directory's fd
  on POSIX), must be owned by this user, and a journal with a second hard link is refused.

Fail closed
  `begin` raises AuditUnavailable when the record cannot be written (folder unwritable, a symlink, the lock not
  taken in 10 s, the credential scanner not loadable, a damaged tail) and AuditRefused (a subclass) for a bad
  argument or an approval whose command hash is not the command about to run. The caller then does NOT launch.
  One `except gt_exec_audit.AuditUnavailable` covers both. `finish` raises the same; the command has already run
  then, so callers log it and go on.

No secret is ever stored
  Every free-text value (prompt, argv words, cwd, detail, actor, origin fields) goes through `scrub()`: the shapes
  gt_secret_shapes knows (loaded by path, never from sys.path) are replaced value by value with `<hidden>`, URL
  user:password parts, queries and `=`-bearing fragments are hidden, a `--password VALUE` style argv pair has its
  value hidden, and a long random-looking run (32+ of [A-Za-z0-9_+=-] with upper, lower and digit) is hidden. A
  line the scanner still flags is replaced whole, then the whole text. Scrubbing happens before capping, so a cap
  never leaves half a key. The raw client token is never stored: only `token_hash` (12 hex of its SHA-256), and the
  token is replaced wherever it appears in the text. `prompt.sha256` is the hash of the full raw prompt and
  `approval.command_hash` the hash of the raw argv (see command_hash()): hashes, not values; a very short secret
  inside them could in principle be guessed, which is why the scrubbed text, not the hash, is what is shown.

Torn writes
  A writer that died mid-line leaves an unterminated or unparseable last line. `verify` reports it as a torn tail
  and stays ok. The next writer ends that line and lists its hash in the new record's `torn` field, so the damaged
  line is pinned in the chain; an unparseable line that no following record accounts for fails verify.

Anchoring (ADR-51)
  The chain alone proves nothing about a clean cut of the newest records (truncate the tail, delete the newest
  month). So every append, under the same lock, rewrites `audit/exec.anchor` atomically (temp file, fsync, rename):
  {count, hash} of the newest record. Only this module writes it. `check_anchor(floor=None)` compares the journal
  to it: the journal must still hold record count-1 with that hash. A new record is no false alarm: the journal is
  written first and the anchor second, so the journal is never behind it, and a journal ahead of the anchor is
  accepted once the anchored record is found in the chain. A missing anchor next to a non-empty journal FAILS
  (deleting the anchor is how you would hide a cut). `floor` is (count, hash) that gt_integrity.seal() copied
  into its signed record: a second, locked anchor, so a cut below the last seal is caught even if the live anchor
  was rewritten too. `anchor --accept` (CLI) re-anchors to the current head after verify finds the chain intact, and only
  after a presence check (Touch ID, or a typed confirmation at a real terminal); it fails closed, and the approval is
  journaled with its origin. An append never moves the anchor over a cut journal, so a cut is not laundered by the next write.
  gt_integrity.seal() does the same when there is no anchor yet.
  The one remote route (owner, 2026-11-14: as much as possible without a person at the Mac): the phone relay's signed
  `accept_audit_cut` request. The relay verifies the paired phone's ECDSA signature itself and only then calls
  accept_cut(method "signed", expect=(count, hash)): the head the phone was shown and signed. A journal record never
  authorises anything (any process running as this user could write one); the CLI takes no method and stays
  presence-gated.

Records (one JSON object a line, keys sorted, ASCII)
  begin : v, gt, seq, prev_hash, kind, audit_id, ts {utc, local}, pid, surface, origin {token_hash, token_id,
          session_id, origin, host, remote_addr}, actor, approval {method, approver, command_hash, hash_source},
          prompt {text, sha256, chars, cut, ref} | null, argv [...], argv_count, argv_cut, cwd, scrubbed [labels]
  finish: v, gt, seq, prev_hash, kind, audit_id, ts, pid, status, exit_code, duration_s, begin_found, detail,
          scrubbed [labels]
  `scrubbed` lists the labels of what was hidden (labels only, never a value).

Exit codes: 0 ok, 1 broken chain or journal unavailable, 2 usage error.
"""
import datetime
import hashlib
import importlib.util
import json
import os
import re
import secrets
import stat
import sys
import time

try:
    import fcntl
except ImportError:                                         # Windows
    fcntl = None
try:
    import msvcrt
except ImportError:                                         # POSIX
    msvcrt = None

HERE = os.path.dirname(os.path.abspath(__file__))
SCHEMA = 1
GENESIS = "0" * 64

SURFACES = ("console-page", "console-session", "wizard", "fix-button", "phone", "mc", "claude-session", "integrity",
            "form", "judge", "offered-command", "other")
# offered-command (0.23.0, design parity J8): a command a page offered that is no gt script, run by gt_ui's run route
# held like a "!" line (console on and unlocked, Touch ID naming it), in the session's own folder or the vault.
# form (0.23.0, design 27 D10): gt_form's secret child and gt_workflow's inline terminal steps; judge: one record per
# judge-step attempt (engine, rung, cost in finish).
# The integrity surface (0.23.0, design 27 P2): gt_integrity writes its trips, clears and restores here, write-only,
# for traceability. A journal record never authorises anything; the latch is the state.
INTEGRITY_KINDS = ("trip", "clear", "restore", "seal", "txn")
METHODS = ("none", "confirm", "touch-id", "signed")
STATUSES = ("ok", "failed", "launched", "cancelled", "timeout", "refused", "unknown")

PROMPT_CAP = 2000           # characters of scrubbed prompt kept
DETAIL_CAP = 2000
FIELD_CAP = 256             # actor, approver, origin fields, ref
CWD_CAP = 1024
ARGV_WORDS = 64
ARGV_WORD_CAP = 512
ARGV_TOTAL_CAP = 4000
SCRUB_WINDOW = 20000        # characters of one value scrubbed at all; cut back to whitespace before scrubbing
ARGV_WORD_MAX = 4096        # a longer argv word is stored as a marker, not cut (a cut could keep half a key)
MAX_LINE = 32768            # a record line this module writes is never longer
MAX_TORN = 16               # unparseable lines one record may account for
LOCK_WAIT = 10.0
FILE_RE = re.compile(r"^exec-(\d{4})-(\d{2})\.jsonl$")
ID_RE = re.compile(r"^\d{8}T\d{6}Z-[0-9a-f]{12}$")
LOCK_NAME = "exec.lock"
ANCHOR_NAME = "exec.anchor"
HIDDEN = "<hidden>"
HIDDEN_LINE = "<hidden: this line looked like a credential>"
HIDDEN_ALL = "<hidden: this text looked like a credential>"

_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_O_BINARY = getattr(os, "O_BINARY", 0)
_DIR_FD = os.name != "nt" and os.open in os.supports_dir_fd and bool(_O_DIRECTORY) and bool(_O_NOFOLLOW)


class AuditUnavailable(RuntimeError):
    """The journal cannot be written (or read). The caller must not launch."""


class AuditRefused(AuditUnavailable):
    """A bad argument, or an approval hash that is not the hash of the command about to run."""


# --- where it lives ----------------------------------------------------------------------------------------------
def _home():
    return os.path.expanduser("~")


def audit_dir():
    return os.path.join(_home(), ".claude", "golden-thread", "audit")


def _version():
    """The release this file shipped in: the folder two levels up is named for it."""
    return os.path.basename(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _month_name(utc_dt):
    return "exec-%04d-%02d.jsonl" % (utc_dt.year, utc_dt.month)


def _month_key(name):
    m = FILE_RE.match(name)
    return (int(m.group(1)), int(m.group(2))) if m else None


class _Dir:
    """The audit folder, opened once without following a symlink. On POSIX every file is opened relative to the
    folder's fd, so a folder swapped for a link after the check is not followed either."""

    def __init__(self, path, create):
        self.path = path
        self.fd = None
        self.missing = False
        if create:
            parent = os.path.dirname(path)
            try:
                os.makedirs(parent, mode=0o700, exist_ok=True)
            except OSError as exc:
                raise AuditUnavailable("the audit folder's parent could not be made (%s)" % type(exc).__name__)
            try:
                os.mkdir(path, 0o700)
            except FileExistsError:
                pass
            except OSError as exc:
                raise AuditUnavailable("the audit folder could not be made (%s)" % type(exc).__name__)
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            if create:
                raise AuditUnavailable("the audit folder is missing")
            self.missing = True
            return
        except OSError as exc:
            raise AuditUnavailable("the audit folder could not be checked (%s)" % type(exc).__name__)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise AuditUnavailable("the audit folder is a link or not a folder; nothing is followed")
        if _DIR_FD:
            try:
                self.fd = os.open(path, os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW)
                st = os.fstat(self.fd)
            except OSError as exc:
                self.close()
                raise AuditUnavailable("the audit folder could not be opened (%s)" % type(exc).__name__)
            if not stat.S_ISDIR(st.st_mode):
                self.close()
                raise AuditUnavailable("the audit folder is not a folder")
        self._own(st)
        if create and os.name != "nt" and st.st_mode & 0o077:     # the writer only; a read changes nothing
            try:                                            # tighten only: never adds a bit the owner took away
                if self.fd is not None:
                    os.fchmod(self.fd, stat.S_IMODE(st.st_mode) & 0o700)
                else:
                    os.chmod(path, stat.S_IMODE(st.st_mode) & 0o700)
            except OSError as exc:
                self.close()
                raise AuditUnavailable("the audit folder's mode could not be set to 700 (%s)" % type(exc).__name__)

    def _own(self, st):
        if hasattr(os, "geteuid") and st.st_uid != os.geteuid():
            self.close()
            raise AuditUnavailable("the audit folder belongs to another user")

    def open_fd(self, name, flags, mode=0o600):
        flags |= _O_NOFOLLOW | _O_BINARY
        if self.fd is not None:
            # macOS: an O_CREAT in a folder another process made a moment ago can fail ENOENT once (seen with
            # six first writers racing); the folder is there, so a short retry is the whole fix.
            for attempt in range(50):
                try:
                    return os.open(name, flags, mode, dir_fd=self.fd)
                except FileNotFoundError:
                    if not flags & os.O_CREAT or attempt == 49:
                        raise
                    time.sleep(0.002)
        full = os.path.join(self.path, name)
        try:
            if stat.S_ISLNK(os.lstat(full).st_mode):
                raise OSError("link")
        except FileNotFoundError:
            pass
        return os.open(full, flags, mode)

    def names(self):
        if self.missing:
            return []
        try:
            listed = os.listdir(self.fd if self.fd is not None else self.path)
        except OSError as exc:
            raise AuditUnavailable("the audit folder could not be listed (%s)" % type(exc).__name__)
        return sorted((n for n in listed if FILE_RE.match(n)), key=_month_key)

    def close(self):
        if self.fd is not None:
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def _check_file(fd, writing):
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode):
        raise AuditUnavailable("a journal file is not a regular file")
    if hasattr(os, "geteuid") and st.st_uid != os.geteuid():
        raise AuditUnavailable("a journal file belongs to another user")
    if writing and st.st_nlink > 1:
        raise AuditUnavailable("a journal file has a second hard link; nothing is written through it")
    if writing and os.name != "nt" and st.st_mode & 0o077:
        os.fchmod(fd, stat.S_IMODE(st.st_mode) & 0o600)
    return st


class _Lock:
    def __init__(self, d):
        self.d = d
        self.fd = None
        self.kind = None

    def __enter__(self):
        try:
            self.fd = self.d.open_fd(LOCK_NAME, os.O_RDWR | os.O_CREAT, 0o600)
            _check_file(self.fd, writing=True)
        except AuditUnavailable:
            self._close()
            raise
        except OSError as exc:
            self._close()
            raise AuditUnavailable("the audit lock could not be opened (%s)" % type(exc).__name__)
        if fcntl is None and msvcrt is None:
            self._close()
            raise AuditUnavailable("no file lock is available on this system")
        deadline = time.monotonic() + LOCK_WAIT
        while True:
            try:
                if fcntl is not None:
                    fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    self.kind = "flock"
                else:
                    os.lseek(self.fd, 0, os.SEEK_SET)
                    msvcrt.locking(self.fd, msvcrt.LK_NBLCK, 1)
                    self.kind = "msvcrt"
                return self
            except OSError:
                if time.monotonic() > deadline:
                    self._close()
                    raise AuditUnavailable("the audit lock was not free within %d s" % LOCK_WAIT)
                time.sleep(0.005)

    def _close(self):
        if self.fd is not None:
            try:
                if self.kind == "flock":
                    fcntl.flock(self.fd, fcntl.LOCK_UN)
                elif self.kind == "msvcrt":
                    os.lseek(self.fd, 0, os.SEEK_SET)
                    msvcrt.locking(self.fd, msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
            os.close(self.fd)
            self.fd = None

    def __exit__(self, *exc):
        self._close()


# --- scrubbing ---------------------------------------------------------------------------------------------------
_SHAPES = None


def _shapes():
    """gt_secret_shapes, loaded by path from this folder (never from sys.path). Raises AuditUnavailable."""
    global _SHAPES
    if _SHAPES is None:
        p = os.path.join(HERE, "gt_secret_shapes.py")
        try:
            spec = importlib.util.spec_from_file_location("gt_secret_shapes_for_audit", p)
            m = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(m)
            m.secret_findings("")
        except Exception as exc:                            # noqa: BLE001 -- fail closed
            raise AuditUnavailable("the credential scanner could not load (%s); nothing is recorded or launched"
                                   % type(exc).__name__)
        _SHAPES = m
    return _SHAPES


_USERINFO = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s@\"'<>]+@")
_QUERY = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://[^\s?#\"'<>]*)\?[^\s#\"'<>]*")
_FRAGMENT = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://[^\s#\"'<>]*)#[^\s\"'<>=]*=[^\s\"'<>]*")
_PEM = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S)
_RANDOM = re.compile(r"(?<![A-Za-z0-9_+=-])[A-Za-z0-9_+=-]{32,}(?![A-Za-z0-9_+=-])")
_SECRET_FLAG = re.compile(r"(?i)^-{1,2}[a-z0-9_-]*(?:pass(?:word|wd|phrase)?|pwd|secret|token|credential|"
                          r"(?:api|access|private|auth|signing|encryption|client)[_-]?key)$")
_SECRET_FLAG_EQ = re.compile(r"(?i)^(-{1,2}[a-z0-9_-]*(?:pass(?:word|wd|phrase)?|pwd|secret|token|credential|"
                             r"(?:api|access|private|auth|signing|encryption|client)[_-]?key)=)(.+)$")


def _looks_random(s):
    return any(c.isupper() for c in s) and any(c.islower() for c in s) and any(c.isdigit() for c in s)


def _value_sub(rx, text, group, keep):
    """Replace match group `group` with HIDDEN unless keep(match) says the value is a stand-in."""
    out, last, hit = [], 0, False
    for m in rx.finditer(text):
        if keep(m):
            continue
        s, e = m.span(group)
        if s < last:
            continue
        out.append(text[last:s])
        out.append(HIDDEN)
        last, hit = e, True
    if not hit:
        return text, False
    out.append(text[last:])
    return "".join(out), True


def _window(s, w=SCRUB_WINDOW):
    """Cut to `w` characters, then back to the last whitespace in the final 512 (a key has none), so a value the
    cut went through is dropped whole instead of half kept. -> (text, cut)."""
    if len(s) <= w:
        return s, False
    s = s[:w]
    i = max(s.rfind(c, w - 512) for c in " \t\n\r")
    return (s[:i] if i > 0 else s), True


def scrub(text, extra=()):
    """-> (scrubbed text, sorted labels of what was hidden). Value by value first, then line, then whole text.
    `extra` are exact strings to replace (the raw client token). Only the first SCRUB_WINDOW characters are kept
    and looked at. Raises AuditUnavailable if the scanner is gone."""
    g = _shapes()
    s = "" if text is None else str(text)
    labels = set()
    for x in extra:                                         # before the window: a token the cut halves is still found
        if x and len(str(x)) >= 4 and str(x) in s:
            s = s.replace(str(x), "<session token>")
            labels.add("session token")
    s, _ = _window(s)
    s2 = _PEM.sub(HIDDEN, s)
    if s2 != s:
        labels.add("private key block")
        s = s2
    for rx, rep, label in ((_USERINFO, r"\1<hidden>@", "URL user part"),
                           (_QUERY, r"\1?<query hidden>", "URL query"),
                           (_FRAGMENT, r"\1#<fragment hidden>", "URL fragment")):
        s2 = rx.sub(rep, s)
        if s2 != s:
            labels.add(label)
            s = s2
    for name, rx in g.HIGH_CONFIDENCE:
        s, hit = _value_sub(rx, s, 0, lambda m: m.group(0) in g.DOCUMENTED)
        if hit:
            labels.add(name)
    s, hit = _value_sub(g.KEYWORD_LITERAL, s, 3,
                        lambda m: bool(g.SAFE_KEYWORD.match(m.group(1))) or g.is_placeholder(m.group(3)))
    if hit:
        labels.add("credential assigned a literal value")
    for rx, label in ((g.BASIC_AUTH, "basic-auth pair with a literal password"),
                      (g.URL_CREDENTIALS, "URL with a literal password"),
                      (g.BEARER, "bearer token with a literal value")):
        s, hit = _value_sub(rx, s, 1, lambda m: g.is_placeholder(m.group(1)))
        if hit:
            labels.add(label)
    s, hit = _value_sub(_RANDOM, s, 0, lambda m: not _looks_random(m.group(0)))
    if hit:
        labels.add("long random-looking value")
    if g.secret_findings(s):
        s = "\n".join(HIDDEN_LINE if g.secret_findings(line) else line for line in s.split("\n"))
        labels.add("line hidden")
        if g.secret_findings(s):
            s = HIDDEN_ALL
    return s, sorted(labels)


def _cap(s, n):
    return (s[:n], True) if len(s) > n else (s, False)


def _clean(value, cap, labels, extra):
    if value is None:
        return None
    s, lab = scrub(value, extra)
    labels.update(lab)
    return _cap(s, cap)[0]


def scrub_argv(argv, extra=()):
    """-> (scrubbed words, labels, cut). A `--password VALUE` / `--token=VALUE` pair has its value hidden whatever
    its length; every word then goes through scrub(); at most ARGV_WORDS words, ARGV_WORD_CAP and ARGV_TOTAL_CAP."""
    g = _shapes()
    labels, out, total, cut = set(), [], 0, False
    words = [str(w) for w in argv]
    hide_next = False
    for w in words:
        if len(w) > ARGV_WORD_MAX:
            w = "<hidden: a word of %d characters>" % len(w)
            labels.add("over-long word")
            hide_next = False
        elif hide_next and not w.startswith("-"):
            hide_next = False
            if not g.is_placeholder(w):
                w = HIDDEN
                labels.add("secret flag value")
        elif _SECRET_FLAG.match(w):
            hide_next = True
        else:
            hide_next = False
            m = _SECRET_FLAG_EQ.match(w)
            if m and not g.is_placeholder(m.group(2)):
                w = m.group(1) + HIDDEN
                labels.add("secret flag value")
        s, lab = scrub(w, extra)
        labels.update(lab)
        s, c = _cap(s, ARGV_WORD_CAP)
        if len(out) >= ARGV_WORDS or total + len(s) > ARGV_TOTAL_CAP:
            cut = True
            break
        cut = cut or c
        out.append(s)
        total += len(s)
    return out, sorted(labels), cut


def command_hash(argv):
    """SHA-256 of the argv as shown to the approver: JSON, list of strings, separators (",", ":"),
    ensure_ascii=False, UTF-8. An approval surface must hash exactly this to have its hash accepted by begin()."""
    words = [str(w) for w in argv]
    return hashlib.sha256(json.dumps(words, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


# --- reading the chain -------------------------------------------------------------------------------------------
def _line_hash(line):
    return hashlib.sha256(line).hexdigest()


def _parse(line):
    """-> the record dict when `line` (bytes, no newline) is a well-formed record, else None."""
    try:
        r = json.loads(line.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    if (not isinstance(r, dict) or not isinstance(r.get("prev_hash"), str) or isinstance(r.get("seq"), bool)
            or not isinstance(r.get("seq"), int) or not isinstance(r.get("audit_id"), str)
            or r.get("kind") not in ("begin", "finish")):
        return None
    return r


def _reverse_lines(fd):
    """Yield (line bytes, terminated) from the end of the file backwards. The first one is the unterminated tail
    when the file does not end with a newline."""
    size = os.fstat(fd).st_size
    pos, buf, first = size, b"", True
    while pos > 0:
        n = min(65536, pos)
        pos -= n
        os.lseek(fd, pos, os.SEEK_SET)
        chunk = b""
        while len(chunk) < n:
            got = os.read(fd, n - len(chunk))
            if not got:
                break
            chunk += got
        buf = chunk + buf
        parts = buf.split(b"\n")
        buf = parts[0]
        for i, p in enumerate(reversed(parts[1:])):
            if first:
                first = False
                if p == b"":                               # the file ends with a newline: nothing after it
                    continue
                yield p, False
                continue
            yield p, True
        if len(buf) > 4 * 1024 * 1024:
            raise AuditUnavailable("a journal line is longer than 4 MB; run verify")
    if size:
        if first:
            yield buf, False
        else:
            yield buf, True


def _head_state(d):
    """Under the lock: -> (next seq, prev hash, [hashes of trailing unparseable lines], newest file name,
    newest file terminated)."""
    names = d.names()
    torn, newest, terminated = [], (names[-1] if names else None), True
    for idx, name in enumerate(reversed(names)):
        fd = d.open_fd(name, os.O_RDONLY)
        try:
            _check_file(fd, writing=False)
            for line, term in _reverse_lines(fd):
                if idx == 0 and not term:
                    terminated = False
                r = _parse(line)
                if r is None:
                    torn.append(_line_hash(line))
                    if len(torn) > MAX_TORN:
                        raise AuditUnavailable("the journal tail is damaged (more than %d bad lines); run verify"
                                               % MAX_TORN)
                    continue
                return r["seq"] + 1, _line_hash(line), list(reversed(torn)), newest, terminated
        finally:
            os.close(fd)
    return 0, GENESIS, list(reversed(torn)), newest, terminated


def _now():
    utc = datetime.datetime.now(datetime.timezone.utc)
    return utc, {"utc": utc.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (utc.microsecond // 1000),
                 "local": utc.astimezone().isoformat(timespec="milliseconds")}


def _encode(rec):
    return json.dumps(rec, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def _fit(rec):
    """-> the record's line, at most MAX_LINE bytes. ASCII escaping can grow text six-fold, so a record over the
    limit has its long fields halved in turn (prompt text, argv, detail, cwd) and is marked "trimmed"."""
    line = _encode(rec)
    for _ in range(40):
        if len(line) <= MAX_LINE:
            return line
        rec["trimmed"] = True
        p = rec.get("prompt")
        if isinstance(p, dict) and len(p.get("text") or "") > 64:
            p["text"], p["cut"] = p["text"][:len(p["text"]) // 2], True
        elif len(rec.get("argv") or []) > 4:
            rec["argv"], rec["argv_cut"] = rec["argv"][:len(rec["argv"]) // 2], True
        elif any(len(w) > 64 for w in rec.get("argv") or []):
            rec["argv"], rec["argv_cut"] = [w[:len(w) // 2] for w in rec["argv"]], True
        elif len(rec.get("detail") or "") > 64:
            rec["detail"] = rec["detail"][:len(rec["detail"]) // 2]
        elif len(rec.get("cwd") or "") > 64:
            rec["cwd"] = rec["cwd"][:len(rec["cwd"]) // 2]
        else:
            break
        line = _encode(rec)
    if len(line) > MAX_LINE:
        raise AuditUnavailable("the record would exceed %d bytes" % MAX_LINE)
    return line


def _anchor_may_advance(d, seq, prev):
    """Under the lock, before a record is appended at `seq` after `prev`: may the anchor move to the new head? Not
    when the journal is already cut: a head behind the anchor, a head that differs at the anchored count, a missing
    anchor beside a non-empty journal, a damaged anchor. Moving it then would launder the cut with the next ordinary
    write, so it stays and check_anchor() goes on failing until `anchor --accept` (which needs presence).
    A journal ahead of the anchor (a writer died between the journal and the anchor) must still hold the anchored
    record, checked with the full chain."""
    try:
        a = read_anchor(d)
    except AuditUnavailable:
        return False
    if a is None:
        return seq == 0
    if a[0] == seq:
        return a[1] == prev
    if a[0] > seq:
        return False
    rep = verify_report(d.path, anchor=a)
    return bool(rep["ok"])


def _append(build, out=None):
    """Take the lock, read the head, build the record with build(seq, prev, utc, ts), append one line.
    -> the record. `out` (a dict), when given, gets the record's seq and its line hash. build() may raise
    AuditRefused to write nothing (it runs under the lock, before the write). Raises AuditUnavailable for any
    failure."""
    try:
        with _Dir(audit_dir(), create=True) as d, _Lock(d):
            seq, prev, torn, newest, terminated = _head_state(d)
            utc, ts = _now()
            target = _month_name(utc)
            if newest and _month_key(newest) > _month_key(target):
                target = newest                             # the clock went back a month: keep file order = chain order
            rec = build(seq, prev, utc, ts)
            if torn:
                rec["torn"] = torn
            line = _fit(rec)
            data = (b"\n" if (target == newest and not terminated) else b"") + line + b"\n"
            fd = d.open_fd(target, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                _check_file(fd, writing=True)
                while data:
                    data = data[os.write(fd, data):]
                os.fsync(fd)
            finally:
                os.close(fd)
            if out is not None:
                out.update(seq=rec["seq"], hash=_line_hash(line))
            if _anchor_may_advance(d, seq, prev):
                _write_anchor(d, rec["seq"] + 1, _line_hash(line))
            return rec
    except AuditUnavailable:
        raise
    except Exception as exc:                                # noqa: BLE001 -- fail closed, name the class only
        raise AuditUnavailable("the audit record could not be written (%s)" % type(exc).__name__)


# --- the API -----------------------------------------------------------------------------------------------------
_STARTED = {}               # audit_id -> monotonic start, for finish() in the same process


def _new_id(utc):
    return utc.strftime("%Y%m%dT%H%M%SZ-") + secrets.token_hex(6)


def _origin(origin, labels, extra):
    o = origin if isinstance(origin, dict) else {}
    out = {}
    tok = o.get("token")
    if tok:
        out["token_hash"] = hashlib.sha256(str(tok).encode("utf-8", "replace")).hexdigest()[:12]
    for k in ("token_id", "session_id", "origin", "host", "remote_addr"):
        v = o.get(k)
        out[k] = _clean(v, FIELD_CAP, labels, extra) if v not in (None, "") else None
    return out


def begin(surface, origin, actor, approval, prompt, argv, cwd, ref=None):
    """Record that `argv` is about to run, BEFORE launching it. -> audit_id (pass it to finish()).

    surface  one of SURFACES.
    origin   dict, any of: token (the raw client token: only its hash is stored, and it is replaced in all text),
             token_id, session_id, origin (the browser Origin header as the server saw it), host (Host header),
             remote_addr. Missing keys are stored as null.
    actor    who asked (a short id or name; scrubbed, capped).
    approval dict: method (one of METHODS), approver (id or None), command_hash (optional: the hash the approver
             saw; when given it must equal command_hash(argv), else AuditRefused and nothing runs).
    prompt   the request text that led to the command, or None. Scrubbed and capped; sha256 of the full text kept.
    argv     list of words (the exact command), scrubbed word by word.
    cwd      the folder it runs in.
    ref      a transcript or attempt reference (a path or id), or None.
    Raises AuditUnavailable / AuditRefused: the caller must not launch."""
    return _begin(surface, origin, actor, approval, prompt, argv, cwd, ref)


def _begin(surface, origin, actor, approval, prompt, argv, cwd, ref=None, expect=None, out=None):
    """begin(), plus for accept_cut's head-bound path: `expect` (count, hash) is checked UNDER THE LOCK against the
    head the record would follow, and a mismatch writes nothing (AuditRefused); `out` gets the record's seq and line
    hash."""
    if surface not in SURFACES:
        raise AuditRefused("unknown surface %r" % (surface,))
    ap = approval if isinstance(approval, dict) else {}
    method = ap.get("method", "none")
    if method not in METHODS:
        raise AuditRefused("unknown approval method %r" % (method,))
    if not isinstance(argv, (list, tuple)) or not argv or not all(isinstance(w, str) for w in argv):
        raise AuditRefused("argv must be a non-empty list of strings")
    computed = command_hash(argv)
    given = ap.get("command_hash")
    if given is not None and given != computed:
        raise AuditRefused("the approved command is not the command about to run; nothing was launched")
    _shapes()
    labels = set()
    tok = (origin or {}).get("token") if isinstance(origin, dict) else None
    extra = (str(tok),) if tok else ()
    words, lab, argv_cut = scrub_argv(argv, extra)
    labels.update(lab)
    p = None
    if prompt is not None:
        raw = str(prompt)
        text, lab = scrub(raw, extra)
        labels.update(lab)
        text, cut = _cap(text, PROMPT_CAP)
        p = {"text": text, "sha256": hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest(),
             "chars": len(raw), "cut": cut or len(raw) > SCRUB_WINDOW,
             "ref": _clean(ref, FIELD_CAP, labels, extra) if ref else None}
    org = _origin(origin, labels, extra)
    fields = {
        "surface": surface, "origin": org,
        "actor": _clean(actor, FIELD_CAP, labels, extra) if actor is not None else None,
        "approval": {"method": method,
                     "approver": _clean(ap.get("approver"), FIELD_CAP, labels, extra)
                     if ap.get("approver") is not None else None,
                     "command_hash": computed, "hash_source": "approver" if given is not None else "computed"},
        "prompt": p, "argv": words, "argv_count": len(argv), "argv_cut": argv_cut,
        "cwd": _clean(cwd, CWD_CAP, labels, extra) if cwd is not None else None,
    }
    if p is None and ref:
        fields["ref"] = _clean(ref, FIELD_CAP, labels, extra)
    holder = {}

    def build(seq, prev, utc, ts):
        if expect is not None and (seq, prev) != (expect[0], expect[1]):
            raise AuditRefused("the journal moved on from the head the approval names (now %d records, the approval "
                               "names %d); nothing was changed" % (seq, expect[0]))
        holder["id"] = _new_id(utc)
        rec = {"v": SCHEMA, "gt": _version(), "seq": seq, "prev_hash": prev, "kind": "begin",
               "audit_id": holder["id"], "ts": ts, "pid": os.getpid(), "scrubbed": sorted(labels)}
        rec.update(fields)
        return rec

    _append(build, out)
    while len(_STARTED) >= 4096:                            # a caller that never finishes cannot grow this forever
        _STARTED.pop(next(iter(_STARTED)))
    _STARTED[holder["id"]] = time.monotonic()
    return holder["id"]


def _records(audit_id, kinds, first):
    """-> the records for audit_id whose kind is one of `kinds`, newest first, in the two newest month files (only
    the newest one when `first`); None when the journal cannot be read."""
    out = []
    try:
        with _Dir(audit_dir(), create=False) as d:
            for name in list(reversed(d.names()))[:2]:
                fd = d.open_fd(name, os.O_RDONLY)
                try:
                    _check_file(fd, writing=False)
                    needle = ('"audit_id":"%s"' % audit_id).encode("ascii")
                    for line, _ in _reverse_lines(fd):
                        if needle in line:
                            r = _parse(line)
                            if r and r.get("kind") in kinds and r.get("audit_id") == audit_id:
                                out.append(r)
                                if first:
                                    return out
                finally:
                    os.close(fd)
    except (AuditUnavailable, OSError):
        return None
    return out


def _find_begin(audit_id):
    """-> the begin record for audit_id in the two newest month files, or None."""
    return (_records(audit_id, ("begin",), first=True) or [None])[0]


def open_begin(audit_id):
    """-> the begin record of a launch that has no finish record, else None (finished, unknown, unreadable). ANY finish
    record closes it: a copy of the begin line appended after its finish never reopens it."""
    if not isinstance(audit_id, str) or not ID_RE.match(audit_id):
        return None
    recs = _records(audit_id, ("begin", "finish"), first=False)
    if not recs or any(r.get("kind") == "finish" for r in recs):
        return None
    return recs[0]


def finish(audit_id, status, exit_code=None, detail=None):
    """Record how the launch ended. status one of STATUSES ("launched" when the command went to a Terminal whose
    end this process does not see). Raises AuditUnavailable / AuditRefused; the command already ran, so callers
    log the failure and go on."""
    if not isinstance(audit_id, str) or not ID_RE.match(audit_id):
        raise AuditRefused("not an audit id")
    if status not in STATUSES:
        raise AuditRefused("unknown status %r" % (status,))
    if exit_code is not None and (isinstance(exit_code, bool) or not isinstance(exit_code, int)):
        raise AuditRefused("exit_code must be an integer or None")
    _shapes()
    labels = set()
    det = _clean(detail, DETAIL_CAP, labels, ()) if detail is not None else None
    started = _STARTED.pop(audit_id, None)
    begin_rec = None if started is not None else _find_begin(audit_id)

    def build(seq, prev, utc, ts):
        duration = None
        if started is not None:
            duration = round(time.monotonic() - started, 3)
        elif begin_rec is not None:
            try:
                b = datetime.datetime.strptime(begin_rec["ts"]["utc"], "%Y-%m-%dT%H:%M:%S.%fZ").replace(
                    tzinfo=datetime.timezone.utc)
                duration = round((utc - b).total_seconds(), 3)
            except (KeyError, TypeError, ValueError):
                duration = None
        return {"v": SCHEMA, "gt": _version(), "seq": seq, "prev_hash": prev, "kind": "finish",
                "audit_id": audit_id, "ts": ts, "pid": os.getpid(), "status": status, "exit_code": exit_code,
                "duration_s": duration, "begin_found": started is not None or begin_rec is not None,
                "detail": det, "scrubbed": sorted(labels)}

    _append(build)
    return True


# --- the anchor (ADR-51) -----------------------------------------------------------------------------------------
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")


def _write_anchor(d, count, head):
    """Under the lock: replace exec.anchor with {count, hash} atomically. Raises AuditUnavailable."""
    tmp = "exec.anchor.%d.tmp" % os.getpid()
    data = _encode({"v": SCHEMA, "count": int(count), "hash": head})
    try:
        fd = d.open_fd(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            _check_file(fd, writing=True)
            view = data + b"\n"
            while view:
                view = view[os.write(fd, view):]
            os.fsync(fd)
        finally:
            os.close(fd)
        if d.fd is not None:
            os.rename(tmp, ANCHOR_NAME, src_dir_fd=d.fd, dst_dir_fd=d.fd)
        else:
            os.replace(os.path.join(d.path, tmp), os.path.join(d.path, ANCHOR_NAME))
    except OSError as exc:
        try:
            if d.fd is not None:
                os.unlink(tmp, dir_fd=d.fd)
            else:
                os.unlink(os.path.join(d.path, tmp))
        except OSError:
            pass
        raise AuditUnavailable("the journal anchor could not be written (%s)" % type(exc).__name__)


def read_anchor(d=None):
    """-> (count, hash) from exec.anchor, or None when there is no anchor file. Raises AuditUnavailable when the
    file is there but unreadable, a link, or not a well-formed anchor."""
    own = d is None
    d = d or _Dir(audit_dir(), create=False)
    try:
        if d.missing:
            return None
        try:
            fd = d.open_fd(ANCHOR_NAME, os.O_RDONLY)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise AuditUnavailable("the journal anchor could not be opened (%s)" % type(exc).__name__)
        try:
            _check_file(fd, writing=False)
            raw = os.read(fd, 4096)
        finally:
            os.close(fd)
    finally:
        if own:
            d.close()
    try:
        a = json.loads(raw.decode("ascii"))
        if (isinstance(a, dict) and isinstance(a.get("count"), int) and not isinstance(a["count"], bool)
                and a["count"] >= 0 and isinstance(a.get("hash"), str) and _HASH_RE.match(a["hash"])
                and (a["count"] > 0 or a["hash"] == GENESIS)):
            return a["count"], a["hash"]
    except (ValueError, UnicodeDecodeError):
        pass
    raise AuditUnavailable("the journal anchor is damaged")


def _anchor_holds(d, anchor, folder=None):
    """Cheap when the journal is exactly at the anchor (read only the newest record); else the full chain check."""
    seq, prev, _, _, _ = _head_state(d)
    if seq == anchor[0] and prev == anchor[1]:
        return None
    return verify_report(folder, anchor=anchor)


def check_anchor(floor=None, folder=None):
    """-> (ok, reason). The check gt_integrity runs. Fails closed: a journal cut below the anchor (or below `floor`,
    the anchor sealed into the integrity record), a journal that is gone while an anchor or floor says it had
    records, a missing anchor beside a non-empty journal, a damaged anchor, an unreadable journal. An empty journal
    with no anchor is ok (nothing was ever written). A newer record than the anchor is ok."""
    try:
        with _Dir(folder or audit_dir(), create=False) as d:
            names = [] if d.missing else d.names()
            anchor = read_anchor(d)
            if anchor is None:
                if names:
                    return False, ("the journal anchor (exec.anchor) is missing while the journal has records: "
                                   "it was deleted, or the journal was written before anchoring existed")
                if floor is not None and int(floor[0]) > 0:
                    return False, "the journal is gone: the sealed record says it had %d records" % int(floor[0])
                return True, None
            if floor is not None and anchor[0] < int(floor[0]):
                return False, ("the journal anchor is older than the sealed floor (%d < %d): it was rewritten"
                               % (anchor[0], int(floor[0])))
            if d.missing or not names:
                if anchor[0] > 0:
                    return False, "the journal is gone: the anchor says it had %d records" % anchor[0]
                return True, None
            for a in ([anchor] + ([(int(floor[0]), str(floor[1]))] if floor is not None else [])):
                rep = _anchor_holds(d, a, folder)
                if rep is not None and not rep["ok"]:
                    return False, rep["reason"]
            return True, None
    except AuditUnavailable as exc:
        return False, str(exc)
    except (OSError, ValueError, TypeError) as exc:
        return False, "the journal could not be checked (%s)" % type(exc).__name__


def accept_anchor(folder=None):
    """The public re-anchor: accept_cut("confirm") with its presence check and its journal record (review G6: this
    used to move the anchor with no check and no record). -> (count, hash). Raises AuditRefused (no person present) /
    AuditUnavailable (chain broken). gt's own seal adopts an unanchored journal with _anchor_head, which asks nobody."""
    n, h, _aid = accept_cut("confirm", "owner", {"origin": "local-terminal"}, folder=folder)
    return n, h


def _anchor_head(folder=None):
    """Re-anchor to the journal's current head, after verify_report() finds the chain intact. No presence check and
    no record: only for callers that have made their own (accept_cut) or that are gt itself adopting a journal
    (gt_integrity.journal_floor). -> (count, hash). Raises AuditUnavailable when the chain is broken."""
    folder = folder or audit_dir()
    rep = verify_report(folder)
    if not rep["ok"]:
        raise AuditUnavailable("the journal chain is broken, so it is not anchored: %s" % rep["reason"])
    with _Dir(folder, create=True) as d, _Lock(d):
        seq, prev, _, _, _ = _head_state(d)
        _write_anchor(d, seq, prev)
        return seq, prev


def _expect_head(expect):
    """-> (count, hash) from a caller's head, or AuditRefused: count a plain int 0..2^53-1, hash 64 lowercase hex."""
    try:
        n, h = expect
    except (TypeError, ValueError):
        raise AuditRefused("the approved head must be (count, hash)")
    if isinstance(n, bool) or not isinstance(n, int) or not 0 <= n < 2 ** 53 or not isinstance(h, str) \
            or not _HASH_RE.match(h) or (n == 0) != (h == GENESIS):
        raise AuditRefused("the approved head must be (count, hash): a record count and the newest record's SHA-256")
    return n, h


def _anchor_to(folder, count, head):
    """Under the lock: move exec.anchor to exactly (count, head), after the full chain check finds that record in
    it. -> (count, head). Raises AuditUnavailable."""
    with _Dir(folder, create=False) as d, _Lock(d):
        rep = verify_report(folder, anchor=(count, head))
        if not rep["ok"]:
            raise AuditUnavailable("the journal is not anchored: %s" % rep["reason"])
        _write_anchor(d, count, head)
        return count, head


def accept_cut(method, approver, origin, reason=None, folder=None, expect=None, surface="other"):
    """Re-anchor after a cut, JOURNALED with who approved it, how and from where. The caller has already had the
    approval (a presence check, or a verified signature); this records it. method one of METHODS; approver an id or
    name; origin a dict as for begin() (origin: "local-terminal", "phone", ...). The chain must be intact. A begin record
    goes in first, the anchor moves, a finish record closes it. -> (count, hash, audit_id). Raises AuditUnavailable /
    AuditRefused.

    expect (count, hash): the head the approver saw and approved. Required for method "signed" (a remote approval:
    the phone relay, after it has verified the paired phone's signature over exactly this head), so a stale approval
    can never bless a later cut. Then: there must be a cut to accept (check_anchor fails), the head must be exactly
    `expect` now, the begin record is written only if it directly follows `expect` (checked under the lock; else
    nothing is written), and the anchor moves to that begin record, not to whatever the head is later. The local CLI
    (`anchor --accept`, presence-gated) never passes "signed". "signed" is refused from a process under a Claude Code
    session (_under_claude): this function cannot see the phone's signature, only the relay that verified it can call."""
    folder = folder or audit_dir()
    if method not in METHODS:
        raise AuditRefused("unknown approval method %r" % (method,))
    if method == "signed":
        # G6: a remote approval is the phone relay's, which checks the paired phone's signature in ITS process before
        # it calls here (gt_phone_relay._do_accept_audit_cut). This function cannot see that signature, so it
        # refuses a caller that runs under a Claude Code session: a session cannot journal a phone approval that
        # never happened. (Not a boundary against a detached same-user process; the journal says who was asked.)
        if _under_claude():
            raise AuditRefused("the phone relay runs under a Claude Code session: run gt_ui.py stop, then gt_ui.py "
                               "open in a terminal; nothing was changed")
    else:
        # G6: every local approval is a presence check made HERE, not a claim by the caller. A caller used to name
        # "touch-id" and an approver and the journal believed it; now the check runs, and the method and approver
        # written to the journal are the ones it found.
        sys.stderr.write("gt: opening a prompt to re-anchor gt's execution journal after a cut. Approve only if you "
                         "asked for this; nothing changes unless you do.\n")
        ok, how, msg = _presence("re-anchor gt's execution journal after a cut")
        if not ok:
            raise AuditRefused("re-anchoring needs a person present (%s%s); nothing was changed"
                               % (how, ": " + msg if msg else ""))
        # The check answers "gt unlock" for a Touch ID, a code, a step-up reused inside its window, so the journal
        # records "confirm" and the check's own words, never a Touch ID that may not have happened (review G6c).
        method = "confirm"
        approver = "owner at the Mac (%s)" % how
    if method == "signed" and expect is None:
        raise AuditRefused("a signed (remote) approval must name the journal head it approves; nothing was changed")
    if expect is not None:
        expect = _expect_head(expect)
    rep = verify_report(folder)
    if not rep["ok"]:
        raise AuditUnavailable("the journal chain is broken, so it is not anchored: %s" % rep["reason"])
    if expect is not None:
        if method == "signed":
            ok, _why = check_anchor(folder=folder)
            if ok:
                raise AuditRefused("the journal holds its anchor: there is no cut to accept; nothing was changed")
        with _Dir(folder, create=False) as d:
            now = (0, GENESIS) if d.missing else tuple(_head_state(d)[:2])
        if now != expect:
            raise AuditRefused("the journal head is not the one the approval names (now %d records, the approval names "
                               "%d): a stale approval; nothing was changed" % (now[0], expect[0]))
    try:
        old = read_anchor()
    except AuditUnavailable:
        old = None
    argv = ["gt_exec_audit.py", "anchor", "--accept"]
    out = {}
    aid = _begin(surface, origin, "anchor-accept",
                 {"method": method, "approver": approver, "command_hash": command_hash(argv)},
                 reason or "re-anchor the execution journal after a cut", argv, os.getcwd(), ref=None,
                 expect=expect, out=out)
    try:
        if expect is not None:
            n, h = _anchor_to(folder, out["seq"] + 1, out["hash"])
        else:
            n, h = _anchor_head(folder)
    except BaseException as exc:
        try:
            finish(aid, "failed", None, "the anchor was not moved (%s)" % type(exc).__name__)
        except AuditUnavailable:
            pass
        raise
    finish(aid, "ok", 0, "re-anchored from %s to %d records%s" % (
        "no anchor" if old is None else "%d records" % old[0], n,
        "" if expect is None else " (the approved head: %d records, %s)" % (expect[0], expect[1][:16])))
    return n, h, aid


def integrity_event(kind, trip_id=None, method="none", fp12=None):
    """One integrity event (a trip, a clear, a restore, a seal, a txn) as a begin/finish pair on the `integrity` surface.
    kind one of INTEGRITY_KINDS; trip_id the latch's 16 hex or None; method one of METHODS (how a person approved, if
    one did); fp12 at most the first 12 characters of a key fingerprint. NO signature material is ever passed or
    stored: not a signature, not a nonce, not a public key. -> audit_id. Raises AuditUnavailable / AuditRefused."""
    if kind not in INTEGRITY_KINDS:
        raise AuditRefused("unknown integrity event %r" % (kind,))
    if trip_id is not None and not re.fullmatch(r"[0-9a-f]{16}", str(trip_id)):
        raise AuditRefused("a trip id is 16 hex characters")
    if fp12 is not None and not re.fullmatch(r"[A-Za-z0-9:+/=_-]{1,12}", str(fp12)):
        raise AuditRefused("fp12 is at most 12 characters of a fingerprint")
    argv = ["gt_integrity.py", kind] + ([trip_id] if trip_id else [])
    aid = _begin("integrity", {"origin": "gt-integrity"}, "gt-integrity",
                 {"method": method, "approver": fp12}, None, argv, None)
    finish(aid, "ok", 0, "integrity %s%s" % (kind, (" " + trip_id) if trip_id else ""))
    return aid


def _under_claude():
    """True when this process runs under a Claude Code session (any ancestor), or when that cannot be told: fails
    closed, so an empty chain, a walk that stopped on an unreadable parent (POSIX), a chain longer than gt_unlockd.CHAIN_LIMIT (never reaching the root: cut) or any error
    counts as a session's. The walk is the authority's own (ancestry with limit CHAIN_LIMIT + 1)."""
    try:
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        import gt_ipc
        import gt_unlockd
        chain = gt_ipc.ancestry(os.getpid(), limit=gt_unlockd.CHAIN_LIMIT + 1)
        if not chain or len(chain) > gt_unlockd.CHAIN_LIMIT:
            return True
        top = chain[-1]                                     # a walk that stopped on a parent it could not read is cut
        if not gt_ipc.IS_WINDOWS and top.get("ppid") not in (None, 0, 1, top.get("pid")):
            return True                                     # (POSIX roots are pid 1; a Windows root's parent may be gone)
        return any(gt_unlockd._is_claude(i) for i in chain)
    except BaseException:                                   # noqa: BLE001 -- never a pass
        return True


def _presence(reason):
    """The presence check for `anchor --accept`: gt core's own (gt_integrity.require_presence, forced): Touch ID or
    Windows Hello through the unlock authority when gt unlock is on, else a typed confirmation at a real terminal that an
    assistant's shell does not have. Fails closed: anything that goes wrong is a refusal. -> (ok, how, message)."""
    try:
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        import gt_integrity as gi
        ok, how, msg = gi.require_presence(reason, force=True)
        return bool(ok), str(how), str(msg)
    except BaseException as exc:                            # noqa: BLE001 -- never a pass
        return False, "presence", "presence could not be checked (%s)" % type(exc).__name__


def _lines_of(d, names):
    """Yield (file name, line bytes, terminated) for every line of `names`, in order."""
    for name in names:
        fd = d.open_fd(name, os.O_RDONLY)
        try:
            _check_file(fd, writing=False)
            with os.fdopen(os.dup(fd), "rb") as fh:
                for raw in fh:
                    term = raw.endswith(b"\n")
                    yield name, (raw[:-1] if term else raw), term
        finally:
            os.close(fd)


def verify_report(path=None, anchor=None):
    """-> dict: ok, first_bad (global line index or None), count (valid records), torn_tail, torn_accounted,
    reason, files, head {count, hash}, anchor_checked. `path` is the audit folder (default) or one journal file
    (then the first record's prev_hash and seq are taken as given). `anchor` is (count, hash) from chain_head()."""
    rep = {"ok": True, "first_bad": None, "count": 0, "torn_tail": False, "torn_lines": 0, "torn_accounted": 0, "reason": None,
           "files": [], "head": None, "anchor_checked": False}
    single = None
    folder = audit_dir() if path is None else str(path)
    if path is not None and not os.path.isdir(folder):
        single, folder = os.path.basename(folder), os.path.dirname(os.path.abspath(folder))
    try:
        with _Dir(folder, create=False) as d:
            names = d.names() if single is None else [single]
            rep["files"] = names
            prev, seq, pending, idx = (None if single else GENESIS), (None if single else -1), [], -1
            last_hash, anchor_hit = GENESIS, None
            rows = list(_lines_of(d, names)) if names and not d.missing else []

            def bad(i, why):
                rep.update(ok=False, first_bad=i, reason=why)
                return rep

            for idx, (name, line, term) in enumerate(rows):
                r = _parse(line)
                if r is None:
                    pending.append((idx, _line_hash(line)))
                    continue
                if pending:
                    if r.get("torn") != [h for _, h in pending]:
                        return bad(pending[0][0], "a damaged line no later record accounts for")
                    rep["torn_accounted"] += len(pending)
                    pending = []
                elif "torn" in r:
                    return bad(idx, "a record claims damaged lines that are not there")
                if prev is not None and r["prev_hash"] != prev:
                    return bad(idx, "prev_hash does not match the previous record (edited, deleted or reordered)")
                if seq is not None and r["seq"] != seq + 1:
                    return bad(idx, "seq is not one more than the previous record")
                if not ID_RE.match(r["audit_id"]):
                    return bad(idx, "not an audit id")
                try:
                    rm = tuple(int(x) for x in r["ts"]["utc"][:7].split("-"))
                except (KeyError, TypeError, ValueError):
                    return bad(idx, "no UTC timestamp")
                if rm > _month_key(name):
                    return bad(idx, "a record sits in an earlier month's file than its timestamp")
                last_hash = _line_hash(line)
                prev, seq = last_hash, r["seq"]
                rep["count"] += 1
                if anchor is not None and r["seq"] == int(anchor[0]) - 1:
                    anchor_hit = last_hash
            if pending:                                     # a run of damaged lines at the very end: a writer died
                rep["torn_tail"] = True                     # mid-record; the next write accounts for them
                rep["torn_lines"] = len(pending)
            rep["head"] = {"count": (seq + 1) if seq is not None and seq >= 0 else rep["count"], "hash": last_hash}
            if anchor is not None:
                rep["anchor_checked"] = True
                n, h = int(anchor[0]), str(anchor[1])
                if n == 0:
                    ok = h == GENESIS
                else:
                    ok = anchor_hit == h
                if not ok:
                    rep.update(ok=False, first_bad=None,
                               reason="the anchored head (record %d) is missing or differs: the journal was cut "
                                      "or rewritten" % (n - 1))
    except AuditUnavailable as exc:
        rep.update(ok=False, reason=str(exc))
    except OSError as exc:
        rep.update(ok=False, reason="the journal could not be read (%s)" % type(exc).__name__)
    return rep


def verify(path=None, anchor=None):
    """-> (ok, first_bad_index, count). A torn last line is reported by verify_report() and leaves ok True."""
    rep = verify_report(path, anchor)
    return rep["ok"], rep["first_bad"], rep["count"]


def chain_head():
    """-> (count, head_hash): the number of records so far and the SHA-256 of the newest record's line
    ((0, GENESIS) when empty). The ADR-51 integrity manifest stores this pair when gt writes the manifest and
    later passes it to verify(anchor=...), which catches a cut of the newest records the chain alone cannot."""
    try:
        with _Dir(audit_dir(), create=False) as d:
            if d.missing:
                return 0, GENESIS
            seq, prev, _, _, _ = _head_state(d)
            return seq, prev
    except OSError as exc:
        raise AuditUnavailable("the journal could not be read (%s)" % type(exc).__name__)


def tail(n=20):
    """-> the last n valid records, oldest first (they were scrubbed when written)."""
    n = max(0, int(n))
    out = []
    if n == 0:
        return out
    try:
        with _Dir(audit_dir(), create=False) as d:
            for name in reversed(d.names()):
                fd = d.open_fd(name, os.O_RDONLY)
                try:
                    _check_file(fd, writing=False)
                    for line, _ in _reverse_lines(fd):
                        r = _parse(line)
                        if r is not None:
                            out.append(r)
                            if len(out) >= n:
                                return list(reversed(out))
                finally:
                    os.close(fd)
    except OSError as exc:
        raise AuditUnavailable("the journal could not be read (%s)" % type(exc).__name__)
    return list(reversed(out))


def show(audit_id):
    """-> every record (begin, finish) with this audit id, in journal order."""
    if not isinstance(audit_id, str) or not ID_RE.match(audit_id):
        raise AuditRefused("not an audit id")
    found = []
    try:
        with _Dir(audit_dir(), create=False) as d:
            needle = ('"audit_id":"%s"' % audit_id).encode("ascii")
            for _, line, _ in _lines_of(d, d.names()):
                if needle in line:
                    r = _parse(line)
                    if r is not None and r.get("audit_id") == audit_id:
                        found.append(r)
    except OSError as exc:
        raise AuditUnavailable("the journal could not be read (%s)" % type(exc).__name__)
    return found


# --- CLI ---------------------------------------------------------------------------------------------------------
def _usage():
    print(__doc__.split("\n\n")[1], file=sys.stderr)
    return 2


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        return _usage()
    cmd, rest = args[0], args[1:]
    try:
        if cmd == "verify":
            anchor, as_json = None, False
            while rest:
                a = rest.pop(0)
                if a == "--json":
                    as_json = True
                elif a == "--anchor" and rest:
                    v = rest.pop(0)
                    m = re.match(r"^(\d+):([0-9a-f]{64})$", v)
                    if not m:
                        return _usage()
                    anchor = (int(m.group(1)), m.group(2))
                else:
                    return _usage()
            rep = verify_report(anchor=anchor)
            if as_json:
                print(json.dumps(rep, sort_keys=True))
            else:
                if rep["ok"]:
                    print("ok: %d records across %d file(s)%s%s" % (
                        rep["count"], len(rep["files"]),
                        "; torn last line (a writer died mid-record; the next write accounts for it)"
                        if rep["torn_tail"] else "",
                        "; %d damaged line(s) accounted for" % rep["torn_accounted"] if rep["torn_accounted"] else ""))
                else:
                    where = "" if rep["first_bad"] is None else " at line %d" % rep["first_bad"]
                    print("BROKEN%s: %s" % (where, rep["reason"]))
            return 0 if rep["ok"] else 1
        if cmd == "tail":
            if len(rest) > 1 or (rest and not rest[0].isdigit()):
                return _usage()
            for r in tail(int(rest[0]) if rest else 20):
                print(json.dumps(r, sort_keys=True))
            return 0
        if cmd == "show":
            if len(rest) != 1:
                return _usage()
            recs = show(rest[0])
            for r in recs:
                print(json.dumps(r, sort_keys=True, indent=2))
            if not recs:
                print("no record with that id", file=sys.stderr)
                return 1
            return 0
        if cmd == "anchor":
            # No method, approver or head is taken from the command line: the CLI's approval is the presence check
            # below and nothing else. A remote ("signed") approval exists only in-process, from the phone relay.
            if rest not in ([], ["--accept"]):
                return _usage()
            if rest:
                rep = verify_report()
                if not rep["ok"]:                           # no point asking a person to approve a broken chain
                    print("refused: the journal chain is broken, so it is not anchored: %s" % rep["reason"],
                          file=sys.stderr)
                    return 1
                sid = os.environ.get("CLAUDE_CODE_SESSION_ID") or None
                n, h, aid = accept_cut("confirm", "owner at the Mac",
                                       {"origin": "local-terminal", "session_id": sid}, folder=None)
                print("anchored: %d %s (journaled %s, presence checked)" % (n, h, aid))
                return 0
            ok, why = check_anchor()
            print("ok: the journal holds its anchor" if ok else "BROKEN: %s" % why)
            return 0 if ok else 1
        if cmd == "head":
            if rest:
                return _usage()
            n, h = chain_head()
            print("%d %s" % (n, h))
            return 0
    except (AuditUnavailable, AuditRefused) as exc:
        print("refused: %s" % exc, file=sys.stderr)
        return 1
    return _usage()


if __name__ == "__main__":
    sys.exit(main())
