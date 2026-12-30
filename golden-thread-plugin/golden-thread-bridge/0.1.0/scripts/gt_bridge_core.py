"""gt_bridge_core: core of the agent bridge. Keys, seal/open, validation, repo scan.

No network, no git, no model. Everything here is a pure function of files and keys, so it can be
tested in a throwaway directory. The CLI and the hooks are built on top of it.
"""
import base64, hashlib, hmac as hmac_mod, json, os, re, time, unicodedata
from datetime import datetime, timedelta, timezone

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

FORMAT = "agent-bridge/2"
SALT = b"agent-bridge/2"
ENDPOINT_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,31}\Z")
ID_RE = re.compile(r"(\d{8}T\d{6}Z)-([0-9a-f]{8})\Z")
NAME_RE = re.compile(r"(\d{8}T\d{6}Z-[0-9a-f]{8})\.k([1-9][0-9]*)\.enc\Z")
NOTICE_NAME_RE = re.compile(r"\d{8}T\d{6}Z-[0-9a-f]{8}\.json\Z")
SID_RE = re.compile(r"[0-9A-Za-z-]{8,64}\Z")
PRES_RE = re.compile(r"([a-z0-9][a-z0-9-]{0,31})\.k([1-9][0-9]*)\.enc\Z")
ATT_RE = re.compile(r"([1-9][0-9]*)\.k([1-9][0-9]*)\.enc\Z")
TIME_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")
MAX_PLAIN = 10 * 1024 * 1024
STALE_SECONDS = 30 * 24 * 3600
FUTURE_SLACK = 600

# Class A rules lock the group down. Class B rules quarantine the item.
CLASS_A = {"unexpected-file", "plain-item", "undecryptable", "wrong-recipient", "id-mismatch",
           "duplicate-id", "config-tampered", "history-rewritten",
           "from-mismatch"}
CLASS_B = {"revoked-endpoint", "bad-format", "over-limit", "bad-time", "unsupported-version", "unsupported-type",
           "old-key", "stale", "sequence-gap"}


class Violation:
    def __init__(self, rule, item, detail=""):
        assert rule in CLASS_A | CLASS_B, rule
        self.rule, self.item, self.detail = rule, item, detail[:200]
        self.cls = "A" if rule in CLASS_A else "B"

    def __repr__(self):
        return f"<{self.cls} {self.rule} {self.item}>"


# ---------------------------------------------------------------- keys

def new_master():
    return os.urandom(32)


def _hkdf(master, info):
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=SALT, info=info.encode()).derive(master)
    return base64.urlsafe_b64encode(key)


def pair_key(master, sender, recipient, epoch):
    return _hkdf(master, f"agent-bridge/2 {sender}>{recipient}/k{epoch}")


def check_value(key):
    """8-byte check value carried in an enrollment bundle, so a corrupted key is caught at paste."""
    return hmac_mod.new(key, b"agent-bridge/2 check", hashlib.sha256).hexdigest()[:16]


LEVELS = ("queue", "status", "approve", "run")   # what the owner lets an endpoint's requests do, least first


# ---- approvals (0.23.0 step 6, brief section D): the shared shape. Pure functions; the callers own the file. ----
# BRIDGE_HOME/approvals.json = {mid: entry}; entry = {"sender", "body_sha256", "match", "created", "expires", "decision": null|"approve"|"deny", "via": null|"master-cli"|..., "at": null|iso}
# State of a request that is waiting: "pending" (no decision yet). Never holds a subject or a body.
def body_sha(body):
    return hashlib.sha256(str(body).encode("utf-8", "replace")).hexdigest()


def approval_match(mid, sha):
    """The 0-99 number a person types to approve THIS request: it binds the decision to the id and the exact text. Not a secret."""
    return int(hashlib.sha256(("%s|%s" % (mid, sha)).encode()).hexdigest()[:4], 16) % 100


import contextlib


@contextlib.contextmanager
def approvals_lock(path):
    """Exclusive lock around a read-modify-write of approvals.json. The `approve`/`deny` commands (bridge.lock) and the
    runner (runner.lock) hold different locks, so each takes THIS one for the whole read, change and save; a decision
    can then never be overwritten by the runner's write, nor an entry the runner just created by a stale copy."""
    import fcntl
    fd = os.open(path + ".lock", os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)                                  # closing releases the lock


def approval_new(sender, mid, body, ttl_seconds, now=None):
    """-> a pending entry. `now` is a datetime (default now_utc())."""
    now = now or now_utc()
    sha = body_sha(body)
    return {"sender": str(sender), "body_sha256": sha, "match": approval_match(mid, sha), "created": iso(now),
            "expires": iso(now + timedelta(seconds=int(ttl_seconds))), "decision": None, "via": None, "at": None}


def approval_state(entry, mid, body, now=None):
    """-> (state, why): "approve" (run it), "deny", "expired", "changed" (the body is not the one approved or the entry is
    damaged: never run), or "pending". Fails closed: anything unreadable is "changed"."""
    now = now or now_utc()
    try:
        if not isinstance(entry, dict) or entry.get("body_sha256") != body_sha(body):
            return "changed", "the text is not the text that was put up for approval"
        if entry.get("match") != approval_match(mid, entry["body_sha256"]):
            return "changed", "the match number does not belong to this id and text"
        if now > _t(entry["expires"]):
            return "expired", "past its expiry"
        d = entry.get("decision")
        if d == "approve" and entry.get("via"):
            return "approve", "approved via %s" % entry["via"]
        if d == "deny":
            return "deny", "denied"
        if d is None:
            return "pending", "waiting for a person"
    except (KeyError, TypeError, ValueError, OverflowError):
        pass
    return "changed", "the approval entry is damaged"


def approval_decide(entry, decision, via, typed_match, now=None):
    """-> (ok, why). Records a decision on a pending entry only if the typed match number is right, it has not expired and
    nobody has decided it. `via` names the human path ("master-cli"). Never raises."""
    now = now or now_utc()
    try:
        if decision not in ("approve", "deny") or not via:
            return False, "decision must be approve or deny, from a named path"
        if entry.get("decision") is not None:
            return False, "already decided (%s)" % entry["decision"]
        if now > _t(entry["expires"]):
            return False, "expired"
        typed = str(typed_match).strip()               # as a number: `06` (as alert and pending show it) and `6` both
        if not re.fullmatch(r"[0-9]{1,2}", typed) or type(entry["match"]) is not int or int(typed) != entry["match"]:
            return False, "wrong match number"
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        return False, "the approval entry is damaged"
    entry["decision"], entry["via"], entry["at"] = decision, str(via), iso(now)
    return True, decision


def level_of(config, endpoint):
    """An endpoint's level in a group config: the owner's own is run; missing, unknown or not listed is queue."""
    if not isinstance(config, dict) or not endpoint or not isinstance(endpoint, str):
        return "queue"
    if endpoint == config.get("owner"):
        return "run"
    e = next((x for x in config.get("endpoints") or [] if isinstance(x, dict) and x.get("id") == endpoint), {})
    return e.get("level") if e.get("level") in LEVELS else "queue"


def config_mac(key, config):
    """MAC of config.json (without its `macs` field) under the owner>endpoint pair key."""
    body = json.dumps({k: v for k, v in config.items() if k != "macs"}, sort_keys=True, separators=(",", ":"))
    return hmac_mod.new(key if isinstance(key, bytes) else key.encode(), b"agent-bridge/2 config " + body.encode(),
                        hashlib.sha256).hexdigest()


# ---------------------------------------------------------------- time and ids

def now_utc():
    return datetime.now(timezone.utc).replace(microsecond=0)


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def id_time(item_id):
    m = ID_RE.match(item_id)
    if not m:
        return None
    return datetime.strptime(m.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)


def new_id(now=None):
    now = now or now_utc()
    return now.strftime("%Y%m%dT%H%M%SZ") + "-" + os.urandom(4).hex()


# ---------------------------------------------------------------- seal and open

def seal(doc, key):
    data = json.dumps(doc, separators=(",", ":"), ensure_ascii=False).encode()
    if len(data) > MAX_PLAIN:
        raise ValueError("over-limit")
    return Fernet(key).encrypt(data).decode() + "\n"


def seal_bytes(data, key):
    if len(data) > MAX_PLAIN:
        raise ValueError("over-limit")
    return Fernet(key).encrypt(data).decode() + "\n"


def open_token(text, key, now=None):
    """Return (plaintext bytes, token age in seconds at `now`, default the wall clock). Raises InvalidToken."""
    token = text.strip().encode()
    f = Fernet(key)
    data = f.decrypt(token)  # no ttl here: staleness is class B, not an authentication failure
    age = (time.time() if now is None else now) - f.extract_timestamp(token)
    return data, age


def looks_like_token(text):
    t = text.rstrip("\n")
    return "\n" not in t and t.startswith("gAAAAA") and re.fullmatch(r"[A-Za-z0-9_=-]+", t) is not None


# ---------------------------------------------------------------- document validation

MESSAGE_KEYS = {"format", "type", "id", "seq", "created", "expires", "from", "to", "thread", "reply_to",
                "subject", "body", "attachments", "expects"}
EXPIRES_IN = 7 * 86400                    # a request's default life; at most STALE_SECONDS
FROM_KEYS = {"endpoint", "kind", "host", "session"}
TO_KEYS = {"endpoint", "session"}
ATT_KEYS = {"name", "path", "size", "sha256", "media_type"}


IGNORABLE = ((0x034F, 0x034F), (0x115F, 0x1160), (0x17B4, 0x17B5), (0x180B, 0x180D), (0x180F, 0x180F), (0x3164, 0x3164),
             (0xFE00, 0xFE0F), (0xFFA0, 0xFFA0), (0xE0100, 0xE01EF), (0x2800, 0x2800), (0x16FE4, 0x16FE4))
# Unicode's Default_Ignorable_Code_Point set is these ranges plus format (Cf) and unassigned (Cn) characters, which
# hidden() refuses by category; then the braille blank and the Khitan filler.


def hidden(ch, sending=False):
    """A character that shows as nothing or moves text: every control, format, private, surrogate and line or paragraph
    separator character by its Unicode category, and every default-ignorable one. Unassigned (Cn) depends on each
    Python's Unicode tables: only a sender judges it, and never inside the emoji blocks (a newer emoji is mail)."""
    o = ord(ch)
    return unicodedata.category(ch) in ("Cc", "Cf", "Cs", "Co", "Zl", "Zp") or any(a <= o <= b for a, b in IGNORABLE) or (
        sending and unicodedata.category(ch) == "Cn" and not (0x2600 <= o <= 0x27BF or 0x2B00 <= o <= 0x2BFF
                                                              or 0x1F000 <= o <= 0x1FAFF))


def first_hidden(s, sending=False):
    return next((ch for ch in s if hidden(ch, sending)), None)


EMOJI = "[\u2194\u2195\u2620\u2640\u2642\u2695\u2696\u26a7\u26d3\u26f9\u2708\u2744\u2764\u27a1\u2b1b\U0001F000-\U0001FAFF]"
FLAGS = "|".join("".join(chr(0xE0000 + ord(c)) for c in t) for t in ("gbeng", "gbsct", "gbwls"))   # the only three
JOINED = re.compile(f"(?<={EMOJI})\u200d(?={EMOJI})|(?<=\U0001F3F4)(?:{FLAGS})\U000E007F")   # a joiner between emoji;
                                                                                             # a real region flag's tags
BAD_BODY = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff]")  # the same, but a body may hold \n and \t


def _s(v, n, sending=False):
    return isinstance(v, str) and len(v) <= n and first_hidden(v, sending) is None


def validate_message(doc, sending=False):
    """Return None if the document is a well-formed message, else a short reason (class B)."""
    if not isinstance(doc, dict):
        return "not an object"
    if set(doc) != MESSAGE_KEYS:
        return "keys: " + ",".join(sorted(set(doc) ^ MESSAGE_KEYS))[:80]
    if not (isinstance(doc["seq"], int) and not isinstance(doc["seq"], bool) and doc["seq"] >= 1):
        return "seq"
    if _t(doc["created"]) is None:
        return "created"
    if _t(doc["expires"]) is None or not 0 < (_t(doc["expires"]) - _t(doc["created"])).total_seconds() <= STALE_SECONDS:
        return "expires"
    f, t = doc["from"], doc["to"]
    if not (isinstance(f, dict) and set(f) == FROM_KEYS and ENDPOINT_RE.match(str(f["endpoint"]))):
        return "from"
    if not all(f[k] is None or _s(f[k], 100) for k in ("kind", "host", "session")):
        return "from fields"
    if not (isinstance(t, dict) and set(t) == TO_KEYS and ENDPOINT_RE.match(str(t["endpoint"]))):
        return "to"
    if not (t["session"] is None or _s(t["session"], 100)):
        return "to.session"
    if not (isinstance(doc["thread"], str) and ID_RE.match(doc["thread"])):
        return "thread"
    if not (doc["reply_to"] is None or (isinstance(doc["reply_to"], str) and ID_RE.match(doc["reply_to"]))):
        return "reply_to"
    if not (isinstance(doc["subject"], str) and len(doc["subject"]) <= 200
            and _s(JOINED.sub("", doc["subject"]), 200, sending)):   # a joiner or a flag's tags only inside an emoji
        m = first_hidden(JOINED.sub("", doc["subject"]), sending) if isinstance(doc["subject"], str) else None
        return f"subject holds U+{ord(m):04X}, an invisible character: remove it" if m and \
            unicodedata.category(m) != "Cc" else "subject"
    b = doc["body"]
    if not (isinstance(b, dict) and set(b) == {"format", "text"} and b["format"] in ("markdown", "text")
            and isinstance(b["text"], str) and not BAD_BODY.search(b["text"]) and len(b["text"].encode()) <= 256 * 1024):
        return "body"
    a = doc["attachments"]
    if not (isinstance(a, list) and len(a) <= 5):
        return "attachments"
    total = 0
    for x in a:
        if not (isinstance(x, dict) and set(x) == ATT_KEYS and _s(x["name"], 200) and _s(x["path"], 300)
                and isinstance(x["size"], int) and 0 <= x["size"] <= 5 * 1024 * 1024
                and isinstance(x["sha256"], str) and re.fullmatch(r"[0-9a-f]{64}", x["sha256"])
                and _s(x["media_type"], 100)):
            return "attachment entry"
        total += x["size"]
    if total > 10 * 1024 * 1024:
        return "attachments total"
    e = doc["expects"]
    if not (isinstance(e, dict) and set(e) == {"ack", "reply"} and all(isinstance(v, bool) for v in e.values())):
        return "expects"
    return None


def _t(s):
    """A time written as created and expires are (UTC, to the second), else None."""
    try:
        return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) if TIME_RE.match(s) else None
    except (TypeError, ValueError):
        return None


def make_message(frm, to, subject, text, seq, thread=None, reply_to=None, attachments=None,
                 expects=None, fmt="markdown", now=None, expires_in=EXPIRES_IN):
    now = now or now_utc()
    mid = new_id(now)
    return {
        "format": FORMAT, "type": "message", "id": mid, "seq": seq, "created": iso(now),
        "expires": iso(now + timedelta(seconds=expires_in)),
        "from": {"endpoint": frm["endpoint"], "kind": frm.get("kind"), "host": frm.get("host"),
                 "session": frm.get("session")},
        "to": {"endpoint": to["endpoint"], "session": to.get("session")},
        "thread": thread or mid, "reply_to": reply_to,
        "subject": re.sub("[\ufe0e\ufe0f]", "", subject) if isinstance(subject, str) else subject,   # emoji style only
        "body": {"format": fmt, "text": text}, "attachments": attachments or [],
        "expects": expects or {"ack": True, "reply": False},
    }


# ---------------------------------------------------------------- task envelope (ADR-43 F1)

ENVELOPE_KEYS = {"gt-task", "task", "prompt", "eval", "deadline"}
TASK_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}\Z")
EVAL_LINE = re.compile(r"EVAL ([1-9][0-9]*) (PASS|FAIL)(?: .*)?\Z")      # ASCII digits, no leading zero
EVAL_CLAIM = "eval={} (the worker's own claim, not checked by the bridge)"   # a runner reply's first line


def parse_envelope(text):
    """A task envelope in a message body: JSON {"gt-task": 1, "prompt", optional "task", "eval" (at most 20 items of at
    most 300 characters) and "deadline"}. None: the body is not one (no gt-task key), it runs as plain text. A string:
    it is one but out of bounds, the reason it is refused (never half-parsed). Else the envelope, eval always a list.
    One leading byte-order mark and one surrounding markdown fence (```json ... ```) are removed first: models fence JSON."""
    if not isinstance(text, str):
        return None
    text = (text[1:] if text.startswith("\ufeff") else text).strip()
    fence = re.fullmatch(r"```[A-Za-z0-9_-]*\n(.*)\n```", text, re.S)
    text = (fence.group(1) if fence else text).strip()
    try:
        e = json.loads(text)
    except (ValueError, RecursionError, TypeError):  # JSON that names gt-task but does not parse: a broken envelope
        return "not JSON" if text.startswith("{") and '"gt-task"' in text else None
    if not isinstance(e, dict) or "gt-task" not in e:
        return None
    if e["gt-task"] != 1 or isinstance(e["gt-task"], bool):
        return "unknown envelope version"
    if set(e) - ENVELOPE_KEYS:
        return "unknown field " + ",".join(sorted(set(e) - ENVELOPE_KEYS))[:60]
    if not (isinstance(e.get("prompt"), str) and e["prompt"].strip()):
        return "no prompt"
    if "task" in e and not (isinstance(e["task"], str) and TASK_RE.match(e["task"])):
        return "task id"
    ev = e.get("eval", [])
    if not (isinstance(ev, list) and len(ev) <= 20 and all(isinstance(x, str) and x.strip() and len(x) <= 300 for x in ev)):
        return "eval items (at most 20, each text of at most 300 characters)"
    if "deadline" in e and _t(e["deadline"]) is None:
        return "deadline"
    return dict(e, eval=ev)


def envelope_prompt(e):
    """The worker's prompt: the task, then its numbered acceptance items and the verdict lines it must end with."""
    if not e["eval"]:
        return e["prompt"]
    items = "\n".join(f"{n}. {x}" for n, x in enumerate(e["eval"], 1))
    return (f"{e['prompt']}\n\nAcceptance checks:\n{items}\n\nEnd your reply with exactly one line per check, in order, "
            f"and nothing after them: `EVAL <n> PASS <short why>` or `EVAL <n> FAIL <short why>`.")


def eval_verdict(reply, n):
    """pass, fail or missing. Every line of the reply that starts with EVAL counts: there must be exactly n, and they
    must be its last n lines (trailing blank lines and CRs aside), reading EVAL 1 .. EVAL n in order, each PASS or FAIL
    in ASCII digits with no leading zero. Anything else (absent, garbled, repeated, out of order, an EVAL line earlier
    in the reply, words after the block): missing. Any FAIL: fail."""
    lines = [x.strip() for x in str(reply).splitlines()]
    while lines and not lines[-1]:
        lines.pop()
    looking = [i for i, x in enumerate(lines) if x.startswith("EVAL")]
    if not n or looking != list(range(len(lines) - n, len(lines))):
        return "missing"
    got = [EVAL_LINE.match(lines[i]) for i in looking]
    if not all(got) or [int(m.group(1)) for m in got] != list(range(1, n + 1)):
        return "missing"
    return "fail" if any(m.group(2) == "FAIL" for m in got) else "pass"


# ---------------------------------------------------------------- scan

class State:
    """Persistent reader state: ids processed, last seq per sender, ids ever archived, problems reported."""

    def __init__(self, path=None):
        self.path = path
        self.seen, self.last_seq, self.archived, self.reported = set(), {}, set(), set()
        if path and os.path.exists(path):
            with open(path) as fh:
                d = json.load(fh)
            self.seen, self.last_seq = set(d.get("seen", [])), d.get("last_seq", {})
            self.archived, self.reported = set(d.get("archived", [])), set(d.get("reported", []))

    def save(self):
        if self.path:                             # a temp name nobody can guess or plant, never followed
            tmp = "%s.%d.%s.tmp" % (self.path, os.getpid(), os.urandom(4).hex())
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
            with os.fdopen(fd, "w", newline="\n") as fh:
                json.dump({"seen": sorted(self.seen), "last_seq": self.last_seq, "archived": sorted(self.archived),
                           "reported": sorted(self.reported)}, fh)
            os.replace(tmp, self.path)

    @classmethod
    def from_archive(cls, root, me, keys_in, epoch, path=None, history=()):
        """The state a reader without its file rebuilds from its own archive/<me>/: every archived id is seen, and each
        sender's last seq at `epoch` (counters run per key epoch) is the highest it opens there with keys_in.
        `history`: paths that were ever archived here (git's log, which the caller reads): their ids only."""
        st, adir = cls(path), os.path.join(root, "archive", me)
        for m in filter(None, (NAME_RE.match(os.path.basename(p)) for p in history)):
            st.seen.add(m.group(1))
            st.archived.add(m.group(1))
        for name in sorted(os.listdir(adir)) if os.path.isdir(adir) and not os.path.islink(adir) else []:
            m, full = NAME_RE.match(name), os.path.join(adir, name)
            if not m or os.path.islink(full) or not os.path.isfile(full):
                continue
            st.seen.add(m.group(1))
            st.archived.add(m.group(1))
            raw = _read_token(adir, name)
            for sender, key in keys_in.items():
                try:
                    d = json.loads(open_token(raw, key)[0])
                except (InvalidToken, ValueError, UnicodeDecodeError, RecursionError):
                    continue
                if validate_message(d) is None and d["from"]["endpoint"] == sender:
                    st.last_seq[f"{sender}/k{epoch}"] = max(st.last_seq.get(f"{sender}/k{epoch}", 0), d["seq"])
                break
        return st


def valid_notice(doc):
    """Strict schema for a lockdown notice read from the repo. Everything else is ignored."""
    try:
        d = doc["detected_by"]
        return (doc["format"] == FORMAT and doc["type"] == "lockdown" and isinstance(doc["id"], str)
                and ID_RE.match(doc["id"]) is not None and doc["rule"] in CLASS_A
                and isinstance(d, dict) and isinstance(d.get("endpoint"), str)
                and ENDPOINT_RE.match(d["endpoint"]) is not None
                and isinstance(doc.get("item"), str) and len(doc["item"]) <= 200)
    except (KeyError, TypeError):
        return False


def safe_text(s, n=200):
    """Printable, injection-resistant rendering of repo-supplied text for lock files and messages."""
    return re.sub(r"[^A-Za-z0-9/._:@-]", "_", str(s))[:n]


class ScanResult:
    def __init__(self):
        self.messages = []        # (path, doc, sender) accepted, in seq order per sender
        self.violations = []      # Violation
        self.ignored = []         # replays (id already processed)
        self.late = []            # accepted with a seq not above the highest seen
        self.flags = {}           # rel -> "gap", "late" or "expired": delivered for a person to read, never run
        self.opened = {}          # rel -> (sender, seq or None): opened under this epoch's key, delivered or not
        self.needs_rebundle = []  # items labelled with a later epoch than this reader holds

    @property
    def lockdown(self):
        return [v for v in self.violations if v.cls == "A"]


def _read_token(root, rel):
    with open(os.path.join(root, rel), "rb") as fh:
        return fh.read(MAX_PLAIN * 2 + 4096).decode("ascii", "replace")


def finder(name):
    """The Finder's own files (.DS_Store, ._name): never mail, never a lockdown, never committed (the clone excludes them)."""
    return name == ".DS_Store" or name.startswith("._")


def _entries(root, rel, res, pattern, dirs=False, file_ok=False):
    """List a folder, flagging symlinks, unexpected directories and names that do not match.

    file_ok (inbox/, archive/ only): a plain file where an endpoint folder belongs is listed, not flagged; it holds
    no mail, and the relay drops what it queued for that inbox with a note (owner-accepted, relay v3 rounds 8-9)."""
    out, p = [], os.path.join(root, rel)
    if not os.path.isdir(p):
        return out
    for name in sorted(os.listdir(p)):
        full, r = os.path.join(p, name), f"{rel}/{name}"
        if (name == ".gitkeep" or finder(name)) and os.path.isfile(full) and not os.path.islink(full):
            continue
        if os.path.islink(full):
            res.violations.append(Violation("unexpected-file", r, "symlink"))
        elif os.path.isdir(full):
            if dirs:
                out.append(name)
            else:
                res.violations.append(Violation("unexpected-file", r, "directory"))
        elif not pattern.match(name):
            res.violations.append(Violation("unexpected-file", r, "name"))
        elif dirs and not file_ok:    # a folder was expected: a plain file here is what a symlink becomes when the clone has core.symlinks=false
            res.violations.append(Violation("unexpected-file", r, "file where a folder belongs"))
        else:
            out.append(name)
    return out


def _walk_attachments(root, res, endpoints):
    for ep in _entries(root, "attachments", res, ENDPOINT_RE, dirs=True):
        if ep not in endpoints:
            res.violations.append(Violation("unexpected-file", f"attachments/{ep}", "unknown endpoint"))
            continue
        for mid in _entries(root, f"attachments/{ep}", res, ID_RE, dirs=True):
            _entries(root, f"attachments/{ep}/{mid}", res, ATT_RE)


def scan(root, me, keys_in, epoch, endpoints, state, now=None, old_keys=None, revoked=(), auth_all=None):
    """Check the mailbox as endpoint `me` and return a ScanResult.

    keys_in: {sender: key} for K(sender>me) at this reader's epoch.
    old_keys: {epoch: {sender: key}} for earlier epochs this reader still holds (grace period).
    endpoints: enrolled ids. revoked: retired ids. state: State (mutated).
    auth_all: only for the owner's endpoint: callable(recipient) -> {sender: key} at the current epoch,
    so every inbox is authenticated, not only the owner's own.
    """
    now = (now or now_utc()).timestamp()
    old_keys = old_keys or {}
    res = ScanResult()
    allowed_top = {"inbox", "archive", "attachments", "presence", "lockdown", "tools", "config.json",
                   "PROTOCOL.md", "SPEC.md", ".gitkeep", ".git",
                   "README.md", "LICENSE"}    # what a host's "add a README / license" box creates; never read. Not .gitignore
                                              # or .gitattributes: they change what git commits and how it writes files
    for name in sorted(os.listdir(root)):
        if name not in allowed_top and not (finder(name) and os.path.isfile(os.path.join(root, name))):
            res.violations.append(Violation("unexpected-file", name, "top level"))
    # tools/, presence/, attachments/ and the two .md names: nothing writes them now; a repo from an older layout may
    # hold them, so they are still allowed, and every file in them is still checked by name
    _entries(root, "tools", res, re.compile(r"gt_bridge_chat\.py\Z"))
    _entries(root, "lockdown", res, NOTICE_NAME_RE)
    _entries(root, "presence", res, PRES_RE)
    _walk_attachments(root, res, endpoints)
    folders = {}
    archived_now = set()
    for folder in ("archive", "inbox"):
        for ep in _entries(root, folder, res, ENDPOINT_RE, dirs=True, file_ok=True):
            if ep in revoked:
                res.violations.append(Violation("revoked-endpoint", f"{folder}/{ep}"))
                continue
            if ep not in endpoints:
                res.violations.append(Violation("unexpected-file", f"{folder}/{ep}", "unknown endpoint"))
                continue
            names = _entries(root, f"{folder}/{ep}", res, NAME_RE)
            folders[(folder, ep)] = names
            if folder == "archive":
                for n in names:
                    archived_now.add(NAME_RE.match(n).group(1))
    state.archived |= archived_now
    for (folder, ep), names in folders.items():
        for name in names:
            rel = f"{folder}/{ep}/{name}"
            raw = _read_token(root, rel)
            if not looks_like_token(raw):
                res.violations.append(Violation("plain-item", rel))
            elif auth_all and (ep != me or folder == "archive") and int(NAME_RE.match(name).group(2)) == epoch:
                if not any(_opens(raw, k) for k in (auth_all(ep) if ep != me else keys_in).values()):   # the owner's
                    res.violations.append(Violation("undecryptable", rel))                            # archive too
            if folder == "inbox" and NAME_RE.match(name).group(1) in state.archived and (ep == me or auth_all):
                res.violations.append(Violation("duplicate-id", rel, "already archived"))
    decoded = {}
    for name in folders.get(("inbox", me), []):
        rel = f"inbox/{me}/{name}"
        if any(v.item == rel for v in res.violations):
            continue
        out = _decode_item(root, me, rel, name, keys_in, old_keys, epoch, now, res)
        if out:
            r, doc, sender = out
            decoded.setdefault(sender, []).append((doc["seq"], r, doc))
        elif rel in res.opened and res.opened[rel][1]:    # quarantined, but its sender wrote it: it still uses its seq
            decoded.setdefault(res.opened[rel][0], []).append((res.opened[rel][1], rel, None))
    for sender, items in decoded.items():
        for seq, rel, doc in sorted(items, key=lambda x: (x[0], x[1])):
            if doc is None:
                state.last_seq[f"{sender}/k{epoch}"] = max(state.last_seq.get(f"{sender}/k{epoch}", 0), seq)
                continue
            if doc["id"] in state.seen:
                res.ignored.append(rel)
                continue
            last = state.last_seq.get(f"{sender}/k{epoch}", 0)   # per key epoch: a rotation starts again at 1
            if seq > last + 1:
                res.violations.append(Violation("sequence-gap", rel, f"expected {last + 1}, got {seq}"))
                res.flags[rel] = "gap"
            elif seq <= last:
                res.late.append(rel)
                res.flags[rel] = "late"
            elif now > _t(doc["expires"]).timestamp():     # past its sender's deadline: delivered to read, never run
                res.flags[rel] = "expired"
            state.seen.add(doc["id"])
            state.last_seq[f"{sender}/k{epoch}"] = max(last, seq)
            res.messages.append((rel, doc, sender))
    return res


def _opens(raw, key):
    try:
        open_token(raw, key)
        return True
    except InvalidToken:
        return False


def _decode_item(root, me, rel, name, keys_in, old_keys, epoch, now, res):
    m = NAME_RE.match(name)
    item_id, item_epoch = m.group(1), int(m.group(2))
    if item_epoch > epoch:
        res.needs_rebundle.append(rel)
        return None
    raw = _read_token(root, rel)
    keys = keys_in if item_epoch == epoch else old_keys.get(item_epoch, {})
    plain, age, sender = None, 0, None
    for ep in sorted(keys):
        try:
            plain, age = open_token(raw, keys[ep], now)
            sender = ep
            break
        except InvalidToken:
            continue
    if item_epoch != epoch:
        if not keys:
            res.violations.append(Violation("old-key", rel, f"epoch {item_epoch}, no keys held"))
        elif plain is None:
            res.violations.append(Violation("undecryptable", rel, f"epoch {item_epoch}"))
        else:
            res.violations.append(Violation("old-key", rel, f"epoch {item_epoch}"))
        return None
    if plain is None:
        res.violations.append(Violation("undecryptable", rel))
        return None
    try:
        d = json.loads(plain.decode("utf-8"))
        seq = d.get("seq") if isinstance(d, dict) else None
    except (UnicodeDecodeError, ValueError, RecursionError):
        seq = None
    res.opened[rel] = (sender, seq if isinstance(seq, int) and not isinstance(seq, bool) and seq >= 1 else None)
    if age > STALE_SECONDS:
        res.violations.append(Violation("stale", rel, f"{int(age // 86400)} days"))
        return None
    try:
        doc = json.loads(plain.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        res.violations.append(Violation("bad-format", rel, "not JSON"))
        return None
    if isinstance(doc, dict) and isinstance(doc.get("format"), str) and doc["format"] != FORMAT:
        res.violations.append(Violation("unsupported-version", rel, doc["format"][:40]))
        return None
    if isinstance(doc, dict) and doc.get("type") != "message":
        res.violations.append(Violation("unsupported-type", rel, str(doc.get("type"))[:40]))
        return None
    bad = validate_message(doc)
    if bad:
        res.violations.append(Violation("bad-format", rel, bad))
        return None
    if doc["id"] != item_id:
        res.violations.append(Violation("id-mismatch", rel))
        return None
    if doc["to"]["endpoint"] != me:
        res.violations.append(Violation("wrong-recipient", rel))
        return None
    if doc["from"]["endpoint"] != sender:
        res.violations.append(Violation("from-mismatch", rel, f"opened as {sender}"))
        return None
    t = id_time(item_id)
    created = datetime.strptime(doc["created"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    ts = now - age
    if (t is None or created != t or created.timestamp() > now + FUTURE_SLACK
            or abs(ts - created.timestamp()) > 3600):
        res.violations.append(Violation("bad-time", rel))
        return None
    return rel, doc, sender

