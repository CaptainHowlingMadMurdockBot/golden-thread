#!/usr/bin/env python3
"""gt_release_sig -- the signed release index: one RELEASE-INDEX.json per tree, signed with the release key
(ADR-51 integrity remainder, design 27 section 1 need 4; 0.23.0).

    gt_release_sig.py verify TREE [--pub FILE | --tree-key] [--label L] [--serial N] [--rollback] [--json]
                                         check the index signature and that the index covers the whole tree
    gt_release_sig.py fingerprint FILE   the SHA256 fingerprint of an OpenSSH public key line
    gt_release_sig.py status [--json]    the pinned release key on this machine, or "release key not pinned"
    gt_release_sig.py pin TREE [--label L] [--release-key-fp FP]
                                         pin the tree's RELEASE-KEY.pub: presence at a terminal, or the
                                         fingerprint given; with no terminal and no FP the pin is deferred
    gt_release_sig.py repin TREE [--label L]
                                         replace the pinned key (presence, every time)
    gt_release_sig.py rotate TREE --statement FILE --statement-sig FILE
                                         move the pin to a new key: a statement signed by the PINNED key,
                                         plus presence on this machine

THE INDEX. RELEASE-INDEX.json at the plugin root lists EVERY file of the tree with its SHA-256 and every
directory, a monotonic `serial` and a `label` (home or work). It is built over the PUBLISHED file set (the tree
dev/sync-gt-src.sh --stage-only stages), never over a development checkout. RELEASE-INDEX.sig is an SSHSIG (PROTOCOL.sshsig) over the index bytes, namespace
`gt-release@1`, made by the separate release key (an ecdsa-sha2-nistp256 Secure Enclave key, enrolled by
dev/sign_release.py; never the commit key, never the unlock key). check_tree() walks the DISK: any file or
directory the index does not name (a top-level plugin dir, a dot file, bytecode, a file added to a version
dir) is refused, as is a symlink anywhere or an index key with `..` or an absolute path. Only the index, its
signature and .DS_Store are not listed.

WHAT IT IS FOR. A gate at install time only. A verified index never authorises a write by itself: the install
holder (gt_integrity.py upgrade) reads the verdict, and presence decides. No decision here reads the clock.

THE PIN. ~/.claude/golden-thread/release-key.json holds the public key line, its fingerprint and the label.
The first pin needs presence (the prompt shows the fingerprint, to compare with the one in the README and the
work-Mac packet) or the fingerprint typed as --release-key-fp. With no terminal and no fingerprint the pin is
DEFERRED and reported ("release key not pinned"), never automatic. repin needs presence; rotate needs a
statement signed by the pinned key (namespace `gt-release-rotate@1`) and presence. A presence pin, a repin and a
rotation re-seal gt's integrity record inside that same presence (the record names the pinned fingerprint), only
when the record verified just before, and put the old pin back if the re-seal is refused. A pin by fingerprint
is written but not sealed, and reported every session until a presence-holding seal records it. A pin written before anything is sealed is unauthenticated: its only anchor is
the fingerprint the owner compares with the README.

Standard library only (ECDSA verification from gt_unlock_crypto beside this file).
Exit codes: 0 ok, 1 refused / does not verify, 2 usage, 3 unsigned (no signature file), 4 deferred.
"""
import base64
import hashlib
import json
import os
import re
import stat
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import gt_unlock_crypto as C                                    # noqa: E402

NAMESPACE = "gt-release@1"
ROTATE_NAMESPACE = "gt-release-rotate@1"
INDEX = "RELEASE-INDEX.json"
SIG = "RELEASE-INDEX.sig"
PUBFILE = "RELEASE-KEY.pub"
PINFILE = "release-key.json"
KIND = "gt-release-index"
SCHEMA = 2                      # 2: every file and directory of the tree (design 27 P1 review F1)
KEY_TYPE = b"ecdsa-sha2-nistp256"
CURVE = b"nistp256"
LABELS = ("home", "work")
SKIP_NAMES = (INDEX, SIG)
JUNK = (".DS_Store", "Thumbs.db")


class SigError(Exception):
    pass


# ------------------------------------------------------------------------------------------ wire format
def _s(b):
    return struct.pack(">I", len(b)) + b


def _mpint(i):
    b = i.to_bytes((i.bit_length() + 7) // 8, "big") if i else b""
    if b and b[0] & 0x80:
        b = b"\0" + b
    return _s(b)


class _Reader:
    def __init__(self, data):
        self.d, self.p = data, 0

    def take(self, n):
        if n < 0 or self.p + n > len(self.d):
            raise SigError("truncated")
        out = self.d[self.p:self.p + n]
        self.p += n
        return out

    def u32(self):
        return struct.unpack(">I", self.take(4))[0]

    def string(self):
        return self.take(self.u32())

    def done(self):
        return self.p == len(self.d)


def public_blob(q65):
    return _s(KEY_TYPE) + _s(CURVE) + _s(bytes(q65))


def public_line(q65, comment="gt-release"):
    return "%s %s %s" % (KEY_TYPE.decode(), base64.b64encode(public_blob(q65)).decode(), comment)


def q_from_blob(blob):
    r = _Reader(blob)
    if r.string() != KEY_TYPE or r.string() != CURVE:
        raise SigError("not an ecdsa-sha2-nistp256 key")
    q = r.string()
    if not r.done() or len(q) != 65 or q[0] != 4:
        raise SigError("malformed P-256 public key")
    C.p256_point(q)                                          # on the curve, or CryptoError
    return q


def parse_public(text_or_bytes):
    """-> the 65-byte public point from an OpenSSH public key line, or from 65 raw bytes."""
    if isinstance(text_or_bytes, (bytes, bytearray)) and len(text_or_bytes) == 65:
        C.p256_point(bytes(text_or_bytes))
        return bytes(text_or_bytes)
    text = text_or_bytes.decode("utf-8", "replace") if isinstance(text_or_bytes, (bytes, bytearray)) \
        else str(text_or_bytes or "")
    for line in text.splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and not line.lstrip().startswith("#"):
            if parts[0] != KEY_TYPE.decode():
                raise SigError("the release key must be %s, not %s" % (KEY_TYPE.decode(), parts[0]))
            try:
                return q_from_blob(base64.b64decode(parts[1], validate=True))
            except (ValueError, C.CryptoError) as e:
                raise SigError("malformed public key line (%s)" % e)
    raise SigError("no public key line")


def fingerprint(pub):
    """OpenSSH's form: SHA256:<base64 of the key blob's SHA-256, unpadded>."""
    q = parse_public(pub)
    return "SHA256:" + base64.b64encode(hashlib.sha256(public_blob(q)).digest()).decode().rstrip("=")


def signed_data(message, namespace, hash_alg=b"sha512"):
    """What the key signs (PROTOCOL.sshsig): magic, namespace, reserved, hash alg, H(message)."""
    h = hashlib.sha512(message).digest() if hash_alg == b"sha512" else hashlib.sha256(message).digest()
    return b"SSHSIG" + _s(namespace.encode()) + _s(b"") + _s(hash_alg) + _s(h)


def armor(q65, namespace, r, s):
    sig = _s(KEY_TYPE) + _s(_mpint(r) + _mpint(s))
    blob = (b"SSHSIG" + struct.pack(">I", 1) + _s(public_blob(q65)) + _s(namespace.encode())
            + _s(b"") + _s(b"sha512") + _s(sig))
    b64 = base64.b64encode(blob).decode()
    body = "\n".join(b64[i:i + 70] for i in range(0, len(b64), 70))
    return "-----BEGIN SSH SIGNATURE-----\n%s\n-----END SSH SIGNATURE-----\n" % body


def _unarmor(text):
    if isinstance(text, (bytes, bytearray)):
        text = text.decode("ascii", "replace")
    lines = [ln.strip() for ln in str(text or "").strip().splitlines()]
    if len(lines) < 3 or lines[0] != "-----BEGIN SSH SIGNATURE-----" or lines[-1] != "-----END SSH SIGNATURE-----":
        raise SigError("not an armored SSH signature")
    try:
        return base64.b64decode("".join(lines[1:-1]), validate=True)
    except ValueError:
        raise SigError("the signature is not valid base64")


def _mp(b):
    if b and b[0] & 0x80:
        raise SigError("negative mpint")
    if len(b) > 1 and b[0] == 0 and not b[1] & 0x80:
        raise SigError("non-minimal mpint")
    return int.from_bytes(b, "big")


def verify_sshsig(message, sig_text, pub, namespace):
    """-> (ok, why). The signature must carry exactly `pub`, `namespace`, and verify over `message`."""
    try:
        q = parse_public(pub)
        r = _Reader(_unarmor(sig_text))
        if r.take(6) != b"SSHSIG" or r.u32() != 1:
            return False, "not an SSHSIG version 1"
        blob = r.string()
        ns = r.string().decode("utf-8", "replace")
        r.string()                                           # reserved
        alg = r.string()
        sig = r.string()
        if not r.done():
            return False, "trailing bytes after the signature"
        if ns != namespace:
            return False, "namespace %r is not %r (a signature made for something else)" % (ns, namespace)
        if alg not in (b"sha512", b"sha256"):
            return False, "unsupported hash %r" % alg
        if blob != public_blob(q):
            return False, "signed by a different key than the pinned release key"
        sr = _Reader(sig)
        if sr.string() != KEY_TYPE:
            return False, "not an ecdsa-sha2-nistp256 signature"
        inner = _Reader(sr.string())
        if not sr.done():
            return False, "trailing bytes in the signature blob"
        rr, ss = _mp(inner.string()), _mp(inner.string())
        if not inner.done():
            return False, "trailing bytes in r||s"
        if not (0 < rr < C.N and 0 < ss < C.N):
            return False, "r or s out of range"
        raw = rr.to_bytes(32, "big") + ss.to_bytes(32, "big")
        if not C.es256_verify(q, signed_data(message, namespace, alg), raw, raw=True):
            return False, "the signature does not verify"
        return True, ""
    except (SigError, C.CryptoError, UnicodeError) as e:
        return False, str(e) or type(e).__name__


def verify_index(index_bytes, sig_text, pub):
    """-> (ok, why): RELEASE-INDEX.sig over exactly these index bytes, by `pub`, namespace gt-release@1."""
    return verify_sshsig(bytes(index_bytes), sig_text, pub, NAMESPACE)


# ------------------------------------------------------------------------------------------ the index
def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _lstat(path):
    try:
        return os.lstat(path)
    except OSError:
        return None


def scan(root):
    """Walk the WHOLE tree (no symlink followed) -> (files {rel: path}, dirs [rel], links [rel], other [rel]).
    Nothing is skipped but the index, its signature and Finder's .DS_Store: dot files, __pycache__, every
    top-level entry and every file of every version dir are seen, because install.sh copies whole directories
    and treats any top-level directory with a plugin.json as a plugin."""
    files, dirs, links, other = {}, [], [], []

    def rec(d, prefix):
        try:
            names = sorted(os.listdir(d))
        except OSError:
            other.append(prefix.rstrip("/") or ".")
            return
        for n in names:
            rel = prefix + n
            if not prefix and n in SKIP_NAMES:
                continue
            if n in JUNK:
                continue
            path = os.path.join(d, n)
            st = _lstat(path)
            if st is None:
                continue
            if stat.S_ISLNK(st.st_mode):
                links.append(rel)
            elif stat.S_ISDIR(st.st_mode):
                dirs.append(rel)
                rec(path, rel + "/")
            elif stat.S_ISREG(st.st_mode):
                files[rel] = path
            else:
                other.append(rel)
    rec(root, "")
    return files, dirs, links, other


def build_index(root, label, serial):
    """-> the index dict for the tree at `root`: every file (sha256, bytes) and every directory, by path. Refuses
    a symlink or a special file anywhere."""
    if label not in LABELS:
        raise SigError("label must be one of %s" % ", ".join(LABELS))
    if not isinstance(serial, int) or isinstance(serial, bool) or serial < 1:
        raise SigError("serial must be a positive integer")
    files, dirs, links, other = scan(root)
    if links or other:
        raise SigError("%s is a symlink or special file; a release tree holds real files and directories"
                       % (links + other)[0])
    return {"schema": SCHEMA, "kind": KIND, "label": label, "serial": serial, "dirs": sorted(dirs),
            "files": {rel: {"sha256": sha256_file(path), "bytes": os.path.getsize(path)}
                      for rel, path in sorted(files.items())}}


def index_bytes(index):
    """The canonical bytes of an index: sorted keys, indent 1, LF, one trailing newline."""
    return (json.dumps(index, indent=1, sort_keys=True) + "\n").encode("utf-8")


def parse_index(data):
    try:
        d = json.loads(bytes(data).decode("utf-8"))
    except (ValueError, UnicodeError):
        raise SigError("RELEASE-INDEX.json is not JSON")
    if not isinstance(d, dict) or d.get("kind") != KIND or d.get("schema") != SCHEMA:
        raise SigError("RELEASE-INDEX.json is not a gt release index (schema %s)" % SCHEMA)
    return d


def _bad_key(rel):
    if not isinstance(rel, str) or not rel or rel.startswith("/") or "\\" in rel or ":" in rel.split("/")[0]:
        return True
    parts = rel.split("/")
    return any(x in ("", ".", "..") for x in parts)


def check_tree(root, index, installed_serial=None, label=None, rollback=False):
    """-> [problem]. The index must name every file and directory on disk under `root` and nothing else (the walk
    is of the disk, so an unlisted file, dot file, bytecode, top-level directory or symlink anywhere is refused),
    each file with its sha; the serial must not be below `installed_serial` unless `rollback`; the label must be
    `label` when one is given. No clock is read."""
    problems = []
    if not isinstance(index, dict) or index.get("kind") != KIND:
        return ["the index is not a gt release index"]
    serial = index.get("serial")
    if not isinstance(serial, int) or isinstance(serial, bool) or serial < 1:
        problems.append("the index has no valid serial")
    elif installed_serial is not None and serial < int(installed_serial) and not rollback:
        problems.append("serial %d is below the installed serial %d: an old release (pass an explicit rollback "
                        "version to go back)" % (serial, int(installed_serial)))
    if label is not None and index.get("label") != label:
        problems.append("the index is labelled %r, this machine is pinned to %r (the other tree's index?)"
                        % (index.get("label"), label))
    listed = index.get("files") if isinstance(index.get("files"), dict) else {}
    ldirs = set(index.get("dirs") if isinstance(index.get("dirs"), list) else [])
    for k in sorted(set(listed) | ldirs, key=str):
        if _bad_key(k):
            problems.append("%r: the index names a path that leaves the tree" % (k,))
    files, dirs, links, other = scan(root)
    for rel in links:
        problems.append("%s: a symlink (refused)" % rel)
    for rel in other:
        problems.append("%s: not a regular file or directory (refused)" % rel)
    for rel in dirs:
        if rel not in ldirs:
            problems.append("%s/: a directory the index does not list" % rel)
    for rel in sorted(ldirs - set(dirs), key=str):
        if not _bad_key(rel) and rel not in links:
            problems.append("%s/: listed in the index but missing" % rel)
    for rel, path in sorted(files.items()):
        rec = listed.get(rel)
        if rec is None:
            problems.append("%s: a file the index does not list" % rel)
        elif not isinstance(rec, dict) or sha256_file(path) != rec.get("sha256"):
            problems.append("%s: differs from the index" % rel)
    for rel in sorted(set(listed) - set(files), key=str):
        if not _bad_key(rel) and rel not in links:
            problems.append("%s: listed in the index but missing" % rel)
    return problems


def tree_verdict(root, pub=None, installed_serial=None, label=None, rollback=False, allow_unsigned=False):
    """-> {verdict: SIGNED|UNSIGNED|ROLLBACK|REFUSED, fp, serial, label, problems, index_sha256}. `pub` None =
    unsigned check only. The verdict is information for the install holder; it never authorises a write."""
    out = {"verdict": "REFUSED", "fp": None, "serial": None, "label": None, "problems": [], "index_sha256": None}
    ip, sp = os.path.join(root, INDEX), os.path.join(root, SIG)
    try:
        with open(ip, "rb") as fh:
            data = fh.read()
        index = parse_index(data)
    except (OSError, SigError) as e:
        out["problems"].append("%s: %s" % (INDEX, e if isinstance(e, SigError) else "missing"))
        if allow_unsigned:
            out["verdict"] = "UNSIGNED"
        return out
    out["serial"], out["label"] = index.get("serial"), index.get("label")
    if not os.path.isfile(sp):
        if not allow_unsigned:
            out["problems"].append("%s: missing (an unsigned or stripped tree; --allow-unsigned to install it "
                                   "anyway, labelled UNSIGNED)" % SIG)
            return out
        out["verdict"] = "UNSIGNED"
    elif pub is None:
        out["problems"].append("release key not pinned: the signature cannot be checked")
        if not allow_unsigned:
            return out
        out["verdict"] = "UNSIGNED"
    else:
        with open(sp, encoding="ascii", errors="replace") as fh:
            ok, why = verify_index(data, fh.read(), pub)
        if not ok:
            out["problems"].append("%s: %s" % (SIG, why))
            return out
        out["fp"] = fingerprint(pub)
        out["index_sha256"] = hashlib.sha256(data).hexdigest()
        out["verdict"] = "SIGNED"
    probs = check_tree(root, index, installed_serial=installed_serial, label=label, rollback=rollback)
    if probs:
        out["problems"] += probs
        out["verdict"] = "REFUSED"
        return out
    if rollback and installed_serial is not None and isinstance(index.get("serial"), int) \
            and index["serial"] < int(installed_serial):
        out["verdict"] = "ROLLBACK"
    return out


# ------------------------------------------------------------------------------------------ the pin
def _gt_home(home=None):
    h = os.path.abspath(str(home) if home else os.path.expanduser("~"))
    return os.path.join(h, ".claude", "golden-thread")


def pin_path(home=None):
    return os.path.join(_gt_home(home), PINFILE)


def pinned(home=None):
    """-> the pin record {public, fp, label, how, ...} or None (never pinned, or unreadable)."""
    try:
        with open(pin_path(home), encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(d, dict) or not d.get("public"):
        return None
    try:
        if fingerprint(d["public"]) != d.get("fp"):
            return None
    except SigError:
        return None
    return d


def _write_pin(home, rec):
    path = pin_path(home)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:                                                     # paranoid.seal_all locks this file: clear it first
        import gt_integrity as gi                            # noqa: PLC0415
        if os.path.lexists(path) and gi.is_locked(path):
            gi._entry_lock(path, "file", False)
    except Exception:                                        # noqa: BLE001
        pass
    tmp = "%s.tmp%d" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(rec, fh, indent=1, sort_keys=True)
        fh.write("\n")
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def _commit_pin(home, rec, why):
    """Write the pin, then re-seal gt's integrity record INSIDE the presence this pin already had (review F4), so
    the sealed release-key fingerprint follows a legitimate pin, repin or rotation and nothing trips. When the
    re-seal is refused the old pin is put back exactly. -> (ok, message)."""
    path = pin_path(home)
    try:
        with open(path, "rb") as fh:
            old = fh.read()
    except OSError:
        old = None
    try:
        import gt_integrity as gi                            # noqa: PLC0415
        active = gi.active(home)
        pre = gi.precheck(home) if active else gi.NOTHING_SEALED
    except Exception as e:                                   # noqa: BLE001
        return False, "the integrity record could not be checked (%s); nothing was pinned" % type(e).__name__
    if not pre:
        return False, "the integrity record does not verify now, so no pin is written over it; re-run install.sh"
    _write_pin(home, rec)
    if not active:
        return True, ""
    try:
        ok, msg = gi.reseal(home, why=why, allow=("release-key",), pre_clean=pre)
    except Exception as e:                                   # noqa: BLE001
        ok, msg = False, "the integrity record could not be re-sealed (%s)" % type(e).__name__
    if ok:
        if gi.seal_all_on(home):
            gi._entry_lock(path, "file", True)
        return True, msg
    if old is None:
        try:
            os.unlink(path)
        except OSError:
            pass
    else:
        with open(path, "wb") as fh:
            fh.write(old)
    return False, "the pin was put back: %s" % msg


def _default_presence(home):
    def ask(reason):
        import gt_integrity                                  # noqa: PLC0415
        return gt_integrity.require_presence(reason, home, force=True)
    return ask


def _has_terminal():
    try:
        import gt_tty                                        # noqa: PLC0415
        return gt_tty.has_terminal(sys.stdin)
    except Exception:                                        # noqa: BLE001
        return False


def pin(home, pub, label, fp_confirmed=None, presence=None, terminal=None):
    """The FIRST pin. -> (status, message), status one of pinned | already | deferred | refused.
    A fingerprint given (`fp_confirmed`, --release-key-fp) must match the key; else presence at a terminal.
    No terminal and no fingerprint: deferred and reported, nothing written."""
    try:
        line = public_line(parse_public(pub))
        fp = fingerprint(line)
    except SigError as e:
        return "refused", "not a release key: %s" % e
    if label not in LABELS:
        return "refused", "label must be one of %s" % ", ".join(LABELS)
    cur = pinned(home)
    if cur:
        if cur.get("fp") == fp and cur.get("label") == label:
            return "already", "release key %s (%s) is already pinned" % (fp, label)
        return "refused", ("a different release key (%s, %s) is pinned; use `repin` (presence) or `rotate` (a "
                           "statement signed by the pinned key)" % (cur.get("fp"), cur.get("label")))
    if fp_confirmed is not None:
        if str(fp_confirmed).strip() != fp:
            return "refused", "the fingerprint given does not match the key (%s); nothing was pinned" % fp
        # no presence and no terminal: the pin is written but NOT sealed (review N4); every session reports it
        # until a presence-holding seal (an install, a repin) records its fingerprint
        _write_pin(home, {"schema": SCHEMA, "public": line, "fp": fp, "label": label, "how": "fingerprint"})
        return "pinned", ("pinned release key %s (%s) by fingerprint; not sealed until the next install or a repin"
                          % (fp, label))
    else:
        if not (_has_terminal() if terminal is None else terminal):
            return "deferred", ("release key not pinned: no terminal here, so the pin is deferred. Pin it from a "
                                "terminal, or pass --release-key-fp %s after comparing it with the README" % fp)
        ok, how, msg = (presence or _default_presence(home))(
            "pin the gt release key %s (%s); compare it with the fingerprint in the README" % (fp, label))
        if not ok:
            return "refused", "the release key was not pinned: %s" % (msg or "presence not given")
        how = "presence (%s)" % how
    ok, note = _commit_pin(home, {"schema": SCHEMA, "public": line, "fp": fp, "label": label, "how": how},
                           "release key pinned (presence)")
    if not ok:
        return "refused", note
    return "pinned", "pinned release key %s (%s)" % (fp, label)


def repin(home, pub, label, presence=None):
    """Replace the pinned key. Presence every time. -> (status, message)."""
    try:
        line = public_line(parse_public(pub))
        fp = fingerprint(line)
    except SigError as e:
        return "refused", "not a release key: %s" % e
    if label not in LABELS:
        return "refused", "label must be one of %s" % ", ".join(LABELS)
    ok, how, msg = (presence or _default_presence(home))(
        "REPLACE the pinned gt release key with %s (%s)" % (fp, label))
    if not ok:
        return "refused", "the release key was not replaced: %s" % (msg or "presence not given")
    cur = pinned(home)
    ok, note = _commit_pin(home, {"schema": SCHEMA, "public": line, "fp": fp, "label": label,
                                  "how": "repin (%s)" % how, "replaced": (cur or {}).get("fp")}, "release key repinned")
    if not ok:
        return "refused", note
    return "pinned", "pinned release key %s (%s)" % (fp, label)


def rotation_statement(old_pub, new_pub, label):
    """The bytes the OLD key signs to hand the pin to the new one."""
    return index_bytes({"kind": "gt-release-rotate", "schema": SCHEMA, "from": fingerprint(old_pub),
                        "to": fingerprint(new_pub), "new_public": public_line(parse_public(new_pub)),
                        "label": label})


def rotate(home, statement, statement_sig, presence=None):
    """Move the pin to a new key: `statement` (rotation_statement bytes) signed by the PINNED key, namespace
    gt-release-rotate@1, then presence on this machine. -> (status, message)."""
    cur = pinned(home)
    if not cur:
        return "refused", "no release key is pinned here: pin first"
    ok, why = verify_sshsig(bytes(statement), statement_sig, cur["public"], ROTATE_NAMESPACE)
    if not ok:
        return "refused", "the rotation statement is not signed by the pinned key: %s" % why
    try:
        st = json.loads(bytes(statement).decode("utf-8"))
        new_line = public_line(parse_public(st["new_public"]))
    except (ValueError, KeyError, TypeError, SigError, UnicodeError):
        return "refused", "the rotation statement is malformed"
    if st.get("kind") != "gt-release-rotate" or st.get("from") != cur["fp"] or st.get("to") != fingerprint(new_line):
        return "refused", "the rotation statement does not name the pinned key and the new one"
    if st.get("label") != cur.get("label"):
        return "refused", "the rotation statement is for the %r tree, this machine is pinned to %r" % (
            st.get("label"), cur.get("label"))
    ok, how, msg = (presence or _default_presence(home))(
        "ROTATE the gt release key from %s to %s (%s)" % (cur["fp"], st["to"], cur["label"]))
    if not ok:
        return "refused", "the release key was not rotated: %s" % (msg or "presence not given")
    ok, note = _commit_pin(home, {"schema": SCHEMA, "public": new_line, "fp": st["to"], "label": cur["label"],
                                  "how": "rotate (%s)" % how, "rotated_from": cur["fp"]}, "release key rotated")
    if not ok:
        return "refused", note
    return "pinned", "rotated the release key to %s (%s)" % (st["to"], cur["label"])


def status_line(home=None):
    cur = pinned(home)
    if not cur:
        return "release key not pinned"
    return "release key %s (%s), pinned by %s" % (cur["fp"], cur.get("label"), cur.get("how"))


# ------------------------------------------------------------------------------------------ CLI
def _opt(a, flag):
    if flag in a:
        k = a.index(flag)
        return a[k + 1] if k + 1 < len(a) else None
    return None


def _read(path, mode="r"):
    # read-only: "rb" or "r" only (newline= is refused in binary mode, so the mode is not passed on)
    if "b" in mode:
        with open(path, "rb") as fh:
            return fh.read()
    with open(path, "r") as fh:
        return fh.read()


def _tree_pub(tree):
    return _read(os.path.join(tree, PUBFILE))


def cmd_verify(a):
    if not a or a[0].startswith("-"):
        print("usage: gt_release_sig.py verify TREE [--pub FILE | --tree-key] [--label L] [--serial N] "
              "[--rollback] [--allow-unsigned] [--json]", file=sys.stderr)
        return 2
    tree = os.path.abspath(a[0])
    pub = None
    if _opt(a, "--pub"):
        pub = _read(_opt(a, "--pub"))
    elif "--tree-key" in a:
        try:
            pub = _tree_pub(tree)
        except OSError:
            pub = None
    else:
        cur = pinned()
        pub = cur["public"] if cur else None
    serial = _opt(a, "--serial")
    v = tree_verdict(tree, pub, installed_serial=int(serial) if serial else None, label=_opt(a, "--label"),
                     rollback="--rollback" in a, allow_unsigned="--allow-unsigned" in a)
    if "--json" in a:
        print(json.dumps(v, indent=1, sort_keys=True))
    else:
        print("release signature: %s%s, serial %s, label %s" % (
            v["verdict"], (" " + v["fp"]) if v["fp"] else "", v["serial"], v["label"]))
        for p in v["problems"][:40]:
            print("  " + p)
    if v["verdict"] in ("SIGNED", "ROLLBACK"):
        return 0
    if v["verdict"] == "UNSIGNED":
        return 3
    return 3 if not os.path.isfile(os.path.join(tree, SIG)) else 1


def _pin_args(a, verb):
    if not a or a[0].startswith("-"):
        print("usage: gt_release_sig.py %s TREE [--label home|work] [--release-key-fp FP]" % verb, file=sys.stderr)
        return None
    tree = os.path.abspath(a[0])
    try:
        pub = _tree_pub(tree)
    except OSError:
        print("%s has no %s" % (tree, PUBFILE), file=sys.stderr)
        return None
    label = _opt(a, "--label")
    if not label:
        try:
            label = json.loads(_read(os.path.join(tree, INDEX))).get("label")
        except (OSError, ValueError):
            label = None
    return tree, pub, label or "home"


def main(argv=None):
    a = list(sys.argv[1:] if argv is None else argv)
    if not a:
        print(__doc__.strip().splitlines()[0])
        return 2
    cmd, rest = a[0], a[1:]
    if cmd == "verify":
        return cmd_verify(rest)
    if cmd == "fingerprint" and rest:
        try:
            print(fingerprint(_read(rest[0])))
        except (OSError, SigError) as e:
            print("not a release key: %s" % e, file=sys.stderr)
            return 1
        return 0
    if cmd == "status":
        cur = pinned()
        if "--json" in rest:
            print(json.dumps(cur or {}, indent=1, sort_keys=True))
        else:
            print(status_line())
        return 0 if cur else 1
    if cmd in ("pin", "repin"):
        got = _pin_args(rest, cmd)
        if got is None:
            return 2
        _tree, pub, label = got
        if cmd == "pin":
            status, msg = pin(None, pub, label, fp_confirmed=_opt(rest, "--release-key-fp"))
        else:
            status, msg = repin(None, pub, label)
        print(msg)
        return {"pinned": 0, "already": 0, "deferred": 4}.get(status, 1)
    if cmd == "rotate":
        st, ss = _opt(rest, "--statement"), _opt(rest, "--statement-sig")
        if not st or not ss:
            print("usage: gt_release_sig.py rotate TREE --statement FILE --statement-sig FILE", file=sys.stderr)
            return 2
        status, msg = rotate(None, _read(st, "rb"), _read(ss))
        print(msg)
        return 0 if status == "pinned" else 1
    print("unknown command %r" % cmd, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
