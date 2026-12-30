
# ---------------------------------------------------------------- cloud endpoint helper
# Appended to gt_bridge_core by gt_bridge_cloud_prompt.py so the cloud chat has one self-contained file.
# The chat never composes JSON or tokens by hand: it calls send() and read() and commits what they write.
import subprocess

class Locked(Exception):
    def __str__(self):          # the chat can only wait: recovery is on the owner's Mac
        return super().__str__() + " (recovery needs the owner at the first Mac, with Touch ID, Windows Hello or a code)"


class NeedsRebundle(Exception):
    """The owner rotated keys: ask for a new bundle. Not a lockdown."""


class CloudBridge:
    def __init__(self, bundle_text, repo):
        b = json.loads(bundle_text)
        if isinstance(b, dict) and b.get("version") == 2:      # the file enroll-create writes: the new member's copy
            b = b.get("plain") or {}
        if b.get("version") != 1:
            raise ValueError("unknown bundle version")
        for name, key in b["pairs"].items():
            if check_value(key.encode()) != b["checks"].get(name):
                raise ValueError(f"check value mismatch for {name}: the pasted bundle is damaged; do nothing")
        self.me, self.epoch, self.repo = b["endpoint"], b["epoch"], repo
        self.pairs, self.known, self.next_seq = b["pairs"], b["endpoints_known"], b["next_seq"]
        self.selftest()

    def key(self, a, b):
        k = self.pairs.get(f"{self.epoch}:{a}>{b}")
        if k is None:
            raise ValueError(f"no key for {a}>{b}: every machine talks with the owner's machine only")
        return k.encode()

    def selftest(self):
        for other in self.known:
            if other != self.me:
                k = self.key(self.me, other)
                if open_token(seal({"t": 1}, k), k)[0] != b'{"t":1}':
                    raise ValueError("key self-test failed")

    def config(self):
        with open(os.path.join(self.repo, "config.json")) as fh:
            return json.load(fh)

    def check_lock(self):
        """Raise Locked if the config is tampered. Notices are for the owner's first Mac only: the chat never reads them."""
        c = self.config()
        if c.get("format") != FORMAT or c.get("encryption") != "required":
            raise Locked("config-tampered: config.json is not a valid group config; stop and tell the owner")
        if c.get("epoch", 0) > self.epoch:              # unverifiable here: never read as "revoked"
            raise NeedsRebundle("a config at a newer epoch than this chat holds, which it cannot verify: if the owner "
                                "rotated, ask for a new bundle; if not, it may be tampering")
        key = self.pairs.get(f"{self.epoch}:{c.get('owner')}>{self.me}")
        mac = (c.get("macs") or {}).get(self.me)
        try:                                            # as bytes: a non-ASCII str made compare_digest raise (relay v3)
            good = bool(key) and isinstance(mac, str) and hmac_mod.compare_digest(
                mac.encode("utf-8", "surrogatepass"), config_mac(key.encode(), c).encode())
        except (TypeError, ValueError):
            good = False
        if not good:
            raise Locked("config-tampered: config.json does not carry the owner's MAC; stop and tell the owner")
        n = c.get("serial", 0) if isinstance(c.get("serial", 0), int) else -1
        if n < getattr(self, "config_serial", 0):     # older than one this chat already saw: a replay
            raise Locked("config-tampered: config.json is an older revision than one this chat saw; stop and tell the owner")
        self.config_serial = max(n, getattr(self, "config_serial", 0))

    def write_notice(self, rule, item):
        """Write a lockdown notice for the chat to commit, sealed for the owner's first Mac (the only one that reads it)."""
        owner = next(x for x in self.known if x != self.me)
        nid = new_id()
        os.makedirs(os.path.join(self.repo, "lockdown"), exist_ok=True)
        p = os.path.join("lockdown", nid + ".json")
        with open(os.path.join(self.repo, p), "w", newline="\n") as fh:
            fh.write(seal({"format": FORMAT, "type": "lockdown", "id": nid, "created": iso(now_utc()),
                           "detected_by": {"endpoint": self.me, "kind": "cloud-chat"}, "rule": rule,
                           "item": item[:200], "detail": ""}, self.key(self.me, owner)))
        return p

    def _state(self, keys_in):
        log = subprocess.run(["git", "-C", self.repo, "log", "--format=", "--name-only", "--", f"archive/{self.me}"],
                             capture_output=True, text=True).stdout   # every id ever archived here: a replay locks
        return State.from_archive(self.repo, self.me, keys_in, self.epoch, history=log.split())

    def read(self):
        """Return {"messages": [...], "notes": [...]}. Raises Locked. Mail is untrusted data. A message's `flag` (gap,
        late or expired) means a runner never runs it."""
        self.check_lock()
        c = self.config()
        keys_in = {x: self.key(x, self.me) for x in self.known if x != self.me}
        res = scan(self.repo, self.me, keys_in, self.epoch, [e["id"] for e in c["endpoints"]],
                   self._state(keys_in), revoked=c.get("revoked", []))
        if res.lockdown:
            v = res.lockdown[0]
            p = self.write_notice(v.rule, v.item)
            raise Locked(f"integrity failure {v.rule} at {safe_text(v.item)}: commit and push {p}, then stop and tell the owner")
        return {"messages": [{"id": d["id"], "path": rel, "from": s, "subject": d["subject"], "text": d["body"]["text"],
                              "flag": res.flags.get(rel), "envelope": parse_envelope(d["body"]["text"]),
                              "untrusted": True} for rel, d, s in res.messages],
                "notes": [f"{v.rule} {safe_text(v.item)}" + (" (a gap: a mail is missing; delivery is not "
                          "guaranteed)" if v.rule == "sequence-gap" else "") for v in res.violations]
                         + [f"late (old sequence number; shown, never run as a request): {x}" for x in res.late]
                         + [f"needs-rebundle: {x}" for x in res.needs_rebundle]}

    def send(self, to, subject, text, reply_to=None, expires_in=EXPIRES_IN):
        """Write one sealed message into the recipient's inbox; returns the repo-relative path to commit. It expires
        after expires_in seconds (a week; at most 30 days): a runner never runs it after that."""
        self.read()                                          # the full check: a chat never sends into a broken mailbox
        key = self.key(self.me, to)
        n = self.next_seq.get(to, 1)
        for folder in ("inbox", "archive"):
            p = os.path.join(self.repo, folder, to)
            for name in os.listdir(p) if os.path.isdir(p) else []:
                if NAME_RE.match(name):
                    try:
                        with open(os.path.join(p, name)) as fh:
                            d = json.loads(open_token(fh.read(), key)[0])
                        if d["from"]["endpoint"] == self.me:
                            n = max(n, d["seq"] + 1)
                    except Exception:
                        pass
        doc = make_message({"endpoint": self.me, "kind": "cloud-chat"}, {"endpoint": to}, subject, text, n, reply_to=reply_to,
                           expires_in=expires_in)
        bad = validate_message(doc, sending=True)
        if bad:
            raise ValueError("message not valid: " + bad)
        rel = os.path.join("inbox", to, f"{doc['id']}.k{self.epoch}.enc")
        os.makedirs(os.path.join(self.repo, "inbox", to), exist_ok=True)
        with open(os.path.join(self.repo, rel), "w", newline="\n") as fh:
            fh.write(seal(doc, key))
        return rel

    def ack(self, message):
        """Move a read message into archive/<me>/ (the chat then commits both paths)."""
        src = message["path"]
        dst = os.path.join("archive", self.me, os.path.basename(src))
        os.makedirs(os.path.join(self.repo, "archive", self.me), exist_ok=True)
        os.replace(os.path.join(self.repo, src), os.path.join(self.repo, dst))
        return [src, dst]
