"""gt_farm_corpus_lib.py -- the owner-signed hosted farm manifest: build it, diff it, install it, read it (0.23.0, U2).

Hosted vault answers, design rev 4 (K1, K2, K5, K6). The manifest is the ONE place hosted rows and reviewed files come
from: the broker serves a hosted row only from it and reads a passage only from its snapshots. The schema, its
canonical bytes and its digest are gt_integrity's (farm_corpus_check, farm_corpus_canonical, farm_corpus_digest); this
library never re-implements them, it builds input for them and keeps the installed copy.

    rows        each hosted row in full, from the services row: name, exact base_url (trailing / dropped, as
                gt_farm_send reads it), model, key reference, the provider extras the request carries
                (gt_farm_egress.provider_extras), and origin, hf_repo, api and provider (the maker, the Hugging Face
                repo, the adapter and who runs it: what the send checks and the price table judge the row by). The key reference is the bare name of a key FILE directly in
                ~/.claude/golden-thread/farm/keys/ (P4: that folder gets the sandbox denyRead rule). A Keychain item
                (keychain:SERVICE/ACCOUNT), the ChatGPT-plan token store (chatgpt-plan), a bare or relative name, a
                file anywhere else, a symlink and a missing file are refused (K1).
    files       vault-relative path + sha256 of the bytes the owner accepted (+ provenance owner|session). The bytes
                are kept as a snapshot; the size is kept beside it (not signed: the sha256 binds the bytes).
    unattended  {U, expires_at, engine}: the daily cap, an expiry at most 30 days out, and the engine row (so its host
                and model are bound by the row). Expired -> unattended is off (unattended_block returns None).
    marks       every engine's trust and clearance, local and hosted (owner 2026-11-30): where a machine can sign,
                the only place they are read (gt_farm_hostgate). A local engine is here and never in `rows`, which stay
                the hosted rows the broker serves; with marks, `rows` may be empty.
    classes     {class: row}: ONE engine per class. A class named twice -- a duplicate JSON key or a repeated pair --
                is refused, never resolved last-wins. The farm_job classes (variant V, U11) are shipped with gt-farm
                as fixed contracts (job_contracts); `default` is the farm packets' class.

WHERE IT LIVES (outside the vault, under ~/.claude/golden-thread/, which gt sandbox mode denies writes to -- P1):

    ~/.claude/golden-thread/farm/corpus/current.json        {v, digest, manifest, signature, sizes, installed_at}
    ~/.claude/golden-thread/farm/corpus/snapshots/<sha256>  the accepted bytes, content-addressed

Only the CURRENT manifest's snapshots are kept: install() writes the new snapshots, replaces current.json in one
os.replace, then deletes every snapshot the new manifest does not name. A manifest that is not the current one (an
older copy a caller still holds, a restored backup) fails closed in read_snapshot: its digest is not current.json's,
and its old snapshots are gone anyway. Deleting current.json turns hosted answers and unattended mode off (K5).

THE SESSION-WRITE NOTE (K2) is gt core's (gt_write_queue.session_written_since): a reviewed file that a session wrote
since its review is no longer reviewed. reviewed_live() combines that with the byte check.

Standard library only, plus gt core's gt_integrity and gt_write_queue (found the way gt_farm_send finds gt core).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
KEYS_REL = (".claude", "golden-thread", "farm", "keys")
CORPUS_REL = (".claude", "golden-thread", "farm", "corpus")
CURRENT = "current.json"
SNAPSHOTS = "snapshots"
MAX_FILE = 8 * 1024 * 1024              # one reviewed file; a bigger one is not snapshotted
MAX_CURRENT = 64 * 1024 * 1024
TOKEN_STORE_REFS = ("chatgpt-plan",)    # gt_farm_send.load_key's sign-in token store
_SHA = re.compile(r"\A[0-9a-f]{64}\Z")


class CorpusError(ValueError):
    """The manifest, a row, a file or the installed copy is not usable; the message names the first problem."""


class CorpusResign(CorpusError):
    """The manifest was signed before rows carried origin, hf_repo, api and provider (gt_integrity.FarmCorpusResign): it fails
    closed until the owner signs it again."""


# ------------------------------------------------------------------------------------------------- locations
def home_dir(home=None):
    return os.path.abspath(os.path.expanduser(home) if home else os.path.expanduser("~"))


def keys_dir(home=None):
    return os.path.join(home_dir(home), *KEYS_REL)


def corpus_dir(home=None):
    return os.path.join(home_dir(home), *CORPUS_REL)


def snapshots_dir(home=None):
    return os.path.join(corpus_dir(home), SNAPSHOTS)


def _versions(d):
    try:
        names = [v for v in os.listdir(d) if re.fullmatch(r"\d+\.\d+\.\d+", v)]
    except OSError:
        return []
    return sorted(names, key=lambda v: tuple(int(x) for x in v.split(".")), reverse=True)


def core_dir():
    """gt core's scripts folder (the one holding gt_integrity.py and gt_write_queue.py): the release beside this module
    in a source tree, the gt plugin beside gt-farm in the plugin cache, the plugin installed_plugins.json names, then
    the stable hooks dir. No environment variable chooses it. None when none has both."""
    cands = []
    root = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
    for name in ("golden-thread", "gt"):
        cands += [os.path.join(root, name, v, "scripts") for v in _versions(os.path.join(root, name))]
    try:
        with open(os.path.join(os.path.expanduser("~"), ".claude", "plugins", "installed_plugins.json"),
                  encoding="utf-8") as fh:
            ent = (json.load(fh).get("plugins", {}).get("gt@golden-thread-plugin") or [])
        cands += [os.path.join(str(e.get("installPath") or ""), "scripts") for e in ent]
    except (OSError, ValueError, AttributeError):
        pass
    cands.append(os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "hooks"))
    return next((c for c in cands if c and os.path.isfile(os.path.join(c, "gt_integrity.py"))
                 and os.path.isfile(os.path.join(c, "gt_write_queue.py"))), None)


def _core(name):
    d = core_dir()
    if not d:
        raise CorpusError("gt core (gt_integrity.py, gt_write_queue.py) was not found beside gt-farm")
    if d not in sys.path:
        sys.path.append(d)
    return __import__(name)


def _gi():
    return _core("gt_integrity")


def _wq():
    return _core("gt_write_queue")


# ------------------------------------------------------------------------------------------------ the schema
def strict_json(text):
    """-> the JSON value of `text`, refusing a duplicate key at any depth (a class named twice, a row field twice), a
    float and NaN/Infinity: the canonical form has neither, so a manifest holding one could not be signed as read."""
    def pairs(items):
        out = {}
        for k, v in items:
            if k in out:
                raise CorpusError("the key %r occurs twice (a class names one engine, a field occurs once)" % k)
            out[k] = v
        return out

    def no_float(s):
        raise CorpusError("a number with a fraction or exponent (%s): the manifest holds integers only" % s[:20])

    def no_const(s):
        raise CorpusError("%s is not a manifest value" % s)

    if isinstance(text, (bytes, bytearray)):
        try:
            text = bytes(text).decode("utf-8")
        except UnicodeDecodeError:
            raise CorpusError("the manifest is not UTF-8")
    try:
        return json.loads(text, object_pairs_hook=pairs, parse_float=no_float, parse_constant=no_const)
    except CorpusError:
        raise
    except (ValueError, RecursionError) as e:
        raise CorpusError("the manifest is not one JSON value (%s)" % str(e)[:80])


def check(m, now=None):
    """gt_integrity.farm_corpus_check, its FarmCorpusError as a CorpusError. With `now`, an expired or too distant
    unattended block is refused."""
    gi = _gi()
    try:
        return gi.farm_corpus_check(m, now)
    except gi.FarmCorpusError as e:
        raise (CorpusResign if isinstance(e, getattr(gi, "FarmCorpusResign", ())) else CorpusError)(str(e))


def canonical(m):
    return _gi().farm_corpus_canonical(m)


def digest(m):
    return _gi().farm_corpus_digest(m)


def parse_manifest(text, now=None):
    """-> the checked manifest in `text` (strict JSON, then the strict schema)."""
    return check(strict_json(text), now)


# ------------------------------------------------------------------------------------------------- rows
def key_ref_of(key_file, home=None):
    """-> the bare key FILE name a hosted row may sign, or CorpusError. Only an existing regular file (not a symlink)
    directly in ~/.claude/golden-thread/farm/keys/, named by its path there (`~/...` or absolute)."""
    kf = str(key_file or "").strip()
    if not kf:
        raise CorpusError("the row has no key file; a hosted row needs one in %s" % keys_dir(home))
    if kf.startswith("keychain:"):                      # owner 2026-11-26: signable, standard profile only
        parts = kf[len("keychain:"):].split("/")
        if len(parts) != 2 or not all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", x) for x in parts):
            raise CorpusError("a Keychain key reference is keychain:SERVICE/ACCOUNT (got %r)" % kf)
        return kf
    if kf in TOKEN_STORE_REFS:                          # owner 2026-11-26: signable; the gate allows it under the
        return kf                                       # standard profile only (gt_farm_hostgate)
    if re.match(r"\A[A-Za-z][A-Za-z0-9+.-]*:(?![\\/])", kf):
        raise CorpusError("a key reference with a scheme (%s) cannot be signed: only a key file in %s"
                          % (kf.split(":")[0] + ":", keys_dir(home)))
    p = kf
    if p.startswith("~"):
        p = os.path.join(home_dir(home), p[1:].lstrip("/\\")) if p[:2] in ("~", "~/", "~\\") else ""
    if not p or not os.path.isabs(p):
        raise CorpusError("the key file must be named by its full path in %s (got %r)" % (keys_dir(home), kf))
    d, name = os.path.split(os.path.normpath(p))
    kd = keys_dir(home)
    farm = os.path.dirname(kd)
    if os.path.realpath(d) == os.path.realpath(farm) and name.endswith(".key"):
        if os.path.islink(p) or not os.path.isfile(p):
            raise CorpusError("the key file %s is not a regular file" % p)
        return "farm:" + name
    if os.path.realpath(d) != os.path.realpath(kd):
        raise CorpusError("the key file %s is not directly in %s" % (kf, kd))
    try:
        st = os.lstat(os.path.join(kd, name))
    except OSError:
        raise CorpusError("the key file %s does not exist" % name)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise CorpusError("the key file %s is a link or not a regular file" % name)
    return name


def elsewhere(ref):
    """True for a key reference outside the keys folder (a sign-in, the Keychain or the farm folder): the strict
    profile cannot read-deny it, so only the standard profile uses it."""
    return ref in TOKEN_STORE_REFS or str(ref).startswith(("keychain:", "farm:"))


def key_path(ref, home=None):
    """-> what a signed key_ref names, as an engine's `key_file`."""
    if ref in TOKEN_STORE_REFS or ref.startswith("keychain:"):
        return ref
    if ref.startswith("farm:"):
        return os.path.join(os.path.dirname(keys_dir(home)), ref[len("farm:"):])
    return os.path.join(keys_dir(home), ref)


def manifest_row(engine, home=None, extras=None):
    """-> one manifest row from a services row (gt_farm_send.engine_from_row's dict, or the raw table row): name, exact
    base_url, model, key reference, provider extras (given, else gt_farm_egress.provider_extras(engine)). A local
    engine or a LOTR-transport row is not a hosted manifest row (its real host is not the base_url)."""
    if not isinstance(engine, dict) or not engine.get("name"):
        raise CorpusError("a services row needs a name")
    name = str(engine["name"])
    local = engine.get("local")
    if local is True or str(local or "").strip().lower() in ("yes", "y", "true", "on", "1"):
        raise CorpusError("row %s is a local engine; the manifest's rows are hosted rows only (a local engine is "
                          "signed as a trust mark)" % name)
    if str(engine.get("transport") or "").strip().lower() == "lotr":
        raise CorpusError("row %s sends through LOTR; its host is LOTR's pin, not a base_url the owner can sign"
                          % name)
    if extras is None:
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        try:
            import gt_farm_egress as EG                         # noqa: PLC0415
            extras = EG.provider_extras(engine)
        except Exception as e:                                  # noqa: BLE001
            raise CorpusError("the provider extras of row %s could not be computed (%s)" % (name, type(e).__name__))
    # origin, hf_repo, api and provider are signed WITH the row (owner-approved fix 2026-11-26): the broker's send
    # checks (the Hugging Face gate, ADR-49's first-party exemption, the adapter, the price behind the spend caps and
    # DART's allowance weights) read them from the signed row, never from the session-editable services table
    row = {"name": name, "base_url": str(engine.get("base_url") or "").strip().rstrip("/"),
           "model": str(engine.get("model") or "").strip(), "key_ref": key_ref_of(engine.get("key_file"), home),
           "extras": extras, "origin": str(engine.get("origin") or "").strip().lower(),
           "hf_repo": str(engine.get("hf_repo") or "").strip(),
           "api": str(engine.get("api") or "openai-chat").strip().lower(),
           "provider": str(engine.get("provider") or "").strip().lower()}
    check({"v": 1, "rows": [row], "files": []})
    return row


# ------------------------------------------------------------------------------------------------ files
def file_entry(vault, rel, provenance=None):
    """-> ({path, sha256[, provenance]}, bytes) for the vault file `rel` as it is now. The path must be exactly where it
    resolves (no symlinked file or folder on the way) and a regular file of at most MAX_FILE bytes."""
    gi = _gi()
    try:
        gi._fc_path(rel)
    except gi.FarmCorpusError as e:
        raise CorpusError(str(e))
    root = os.path.realpath(os.fspath(vault))
    lex = os.path.join(root, *rel.split("/"))
    if os.path.realpath(lex) != lex:
        raise CorpusError("%s is reached through a link; only a file that is really there is reviewed" % rel)
    try:
        fd = os.open(lex, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    except OSError as e:
        raise CorpusError("%s cannot be read (%s)" % (rel, e.strerror or type(e).__name__))
    with os.fdopen(fd, "rb") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise CorpusError("%s is not a regular file" % rel)
        if st.st_size > MAX_FILE:
            raise CorpusError("%s is over %d bytes" % (rel, MAX_FILE))
        data = fh.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        raise CorpusError("%s is over %d bytes" % (rel, MAX_FILE))
    e = {"path": rel, "sha256": hashlib.sha256(data).hexdigest()}
    if provenance is not None:
        e["provenance"] = provenance
    return e, data


def build_manifest(rows, files, unattended=None, classes=None, now=None, source_root=None,
                   standing=None, marks=None):
    """-> the checked manifest. `rows` and `files` are sorted here (a name or a path twice is refused); `classes` is a
    dict or a list of (class, row) pairs, and a class named twice is refused ("one engine per class"); `unattended` is
    {U, expires_at, engine}; `source_root` (design 46 part 2) the folder whose published gt files are L0, or None;
    `marks` the engines' trust marks (gt_integrity's MARK), sorted here, a name twice refused.
    Judged against `now` (default: the clock): an expired block, or one more than 30 days out, is refused."""
    rows = list(rows or [])
    names = [r.get("name") if isinstance(r, dict) else None for r in rows]
    dup = sorted({n for n in names if names.count(n) > 1 and n is not None})
    if dup:
        raise CorpusError("row %s occurs twice; a name means one row" % dup[0])
    rows.sort(key=lambda r: str(r.get("name") if isinstance(r, dict) else ""))
    files = list(files or [])
    paths = [f.get("path") if isinstance(f, dict) else None for f in files]
    dup = sorted({p for p in paths if paths.count(p) > 1 and p is not None})
    if dup:
        raise CorpusError("file %s occurs twice" % dup[0])
    files.sort(key=lambda f: str(f.get("path") if isinstance(f, dict) else ""))
    m = {"v": 1, "rows": rows, "files": files}
    if unattended is not None:
        m["unattended"] = dict(unattended)
    if classes is not None:
        pairs = list(classes.items()) if isinstance(classes, dict) else list(classes)
        out = {}
        for item in pairs:
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                raise CorpusError("classes are (class, row) pairs")
            k, v = item
            if k in out:
                raise CorpusError("class %s names two engines (%s, %s); each class has one engine" % (k, out[k], v))
            out[k] = v
        m["classes"] = out
    if source_root is not None:
        m["source_root"] = source_root
    if standing:
        m["standing"] = {"engines": sorted(set(standing))}
    if marks:
        marks = sorted(marks, key=lambda x: str(x.get("name") if isinstance(x, dict) else ""))
        names = [x.get("name") for x in marks if isinstance(x, dict)]
        dup = sorted({n for n in names if names.count(n) > 1 and n is not None})
        if dup:
            raise CorpusError("trust mark %s occurs twice; a name means one engine" % dup[0])
        m["marks"] = list(marks)
    return check(m, int(time.time()) if now is None else now)


def diff(old, new):
    """-> what `new` adds, changes and removes against `old` (the last signed manifest; None = none yet):
    {rows: {added, changed, removed}, files: {added, changed, removed}, classes: {...}, marks: {...},
    unattended: None | {old, new}}.
    Names and paths, sorted. A file whose sha256 or provenance differs is changed."""
    def by(m, key, field):
        return {x[field]: x for x in (m or {}).get(key, []) if isinstance(x, dict) and field in x}

    def three(a, b):
        return {"added": sorted(set(b) - set(a)), "removed": sorted(set(a) - set(b)),
                "changed": sorted(k for k in set(a) & set(b) if a[k] != b[k])}

    ua, ub = (old or {}).get("unattended"), (new or {}).get("unattended")
    return {"rows": three(by(old, "rows", "name"), by(new, "rows", "name")),
            "files": three(by(old, "files", "path"), by(new, "files", "path")),
            "classes": three((old or {}).get("classes") or {}, (new or {}).get("classes") or {}),
            "unattended": None if ua == ub else {"old": ua, "new": ub},
            "standing": three({n: 1 for n in standing_engines(old)}, {n: 1 for n in standing_engines(new)}),
            "marks": three(marks_of(old), marks_of(new))}


# ------------------------------------------------------------------------------------------- the installed copy
def _atomic_write(path, data, mode=0o600):
    d = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(prefix=".corpus.", suffix=".tmp", dir=d)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.chmod(tmp, mode)
        except OSError:
            pass
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _verify(manifest, signature, home):
    ok, why = _gi().verify_farm_corpus(manifest, signature, home)
    if not ok:
        raise CorpusError("the signature does not hold: %s" % why)


def install(manifest, signature, blobs, home=None, now=None):
    """Install a newly signed manifest. `blobs` is {path: bytes} for every file entry (file_entry's bytes). The
    manifest is checked (with `now`: an expired block is refused), its signature verified against the enrolled
    platform key, each blob's sha256 compared; then the snapshots are written, current.json replaced in one step, and
    every snapshot the new manifest does not name deleted. -> the digest."""
    now = int(time.time()) if now is None else now
    check(manifest, now)
    _verify(manifest, signature, home)
    shas, sizes = {}, {}
    for e in manifest["files"]:
        data = (blobs or {}).get(e["path"])
        if not isinstance(data, (bytes, bytearray)):
            raise CorpusError("no snapshot bytes for %s" % e["path"])
        if hashlib.sha256(data).hexdigest() != e["sha256"]:
            raise CorpusError("the bytes given for %s are not the reviewed bytes (sha256 differs)" % e["path"])
        shas[e["sha256"]] = bytes(data)
        sizes[e["sha256"]] = len(data)
    sd = snapshots_dir(home)
    os.makedirs(sd, mode=0o700, exist_ok=True)
    for sha, data in shas.items():
        p = os.path.join(sd, sha)
        try:
            with open(p, "rb") as fh:
                if hashlib.sha256(fh.read(MAX_FILE + 1)).hexdigest() == sha:
                    continue
        except OSError:
            pass
        _atomic_write(p, data)
    d = digest(manifest)
    body = {"v": 1, "digest": d, "manifest": manifest, "signature": signature, "sizes": sizes,
            "installed_at": int(now)}
    _atomic_write(os.path.join(corpus_dir(home), CURRENT),
                  json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii"))
    prune(home, keep=set(shas))
    return d


def prune(home=None, keep=None):
    """Delete every snapshot (and stray temp file) not in `keep` (default: the current manifest's). -> how many."""
    if keep is None:
        try:
            keep = {e["sha256"] for e in load_current(home, verify=False)["manifest"]["files"]}
        except CorpusError:
            keep = set()
    n = 0
    sd = snapshots_dir(home)
    try:
        names = os.listdir(sd)
    except OSError:
        return 0
    for name in names:
        if name in keep:
            continue
        try:
            os.unlink(os.path.join(sd, name))
            n += 1
        except OSError:
            pass
    return n


def load_current(home=None, verify=True):
    """-> {manifest, signature, digest, sizes, installed_at} of the installed manifest, or CorpusError when there is
    none (hosted answers are off), it is damaged, its digest is not the manifest's, or (verify) its signature does not
    hold under the enrolled key. Expiry is not judged here: see unattended_block."""
    p = os.path.join(corpus_dir(home), CURRENT)
    try:
        fd = os.open(p, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    except FileNotFoundError:
        raise CorpusError("no signed farm manifest is installed (hosted vault answers are off)")
    except OSError as e:
        raise CorpusError("the installed farm manifest cannot be read (%s)" % (e.strerror or type(e).__name__))
    with os.fdopen(fd, "rb") as fh:
        if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
            raise CorpusError("the installed farm manifest is not a regular file")
        raw = fh.read(MAX_CURRENT + 1)
    if len(raw) > MAX_CURRENT:
        raise CorpusError("the installed farm manifest is too large")
    body = strict_json(raw)
    if not isinstance(body, dict) or set(body) != {"v", "digest", "manifest", "signature", "sizes", "installed_at"} \
            or body["v"] != 1:
        raise CorpusError("the installed farm manifest is damaged")
    m = check(body["manifest"])
    if digest(m) != body["digest"]:
        raise CorpusError("the installed farm manifest's digest is not its manifest's")
    sizes = body["sizes"]
    shas = {e["sha256"] for e in m["files"]}
    if not isinstance(sizes, dict) or set(sizes) != shas or not all(
            isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= MAX_FILE for v in sizes.values()):
        raise CorpusError("the installed farm manifest's snapshot sizes are damaged")
    if verify:
        _verify(m, body["signature"], home)
    return {"manifest": m, "signature": body["signature"], "digest": body["digest"], "sizes": sizes,
            "installed_at": body["installed_at"]}


def last_signed(home=None):
    """-> the installed (last signed) manifest, or None when none is installed. A damaged one raises."""
    if not os.path.lexists(os.path.join(corpus_dir(home), CURRENT)):
        return None
    return load_current(home)["manifest"]


def read_snapshot(manifest, path, home=None, current=None):
    """-> the reviewed bytes of `path` from the snapshot store. Fails closed (CorpusError) unless `manifest` IS the
    installed one (same digest) -- an older manifest is refused even where its snapshot survived -- the path is in it,
    and the snapshot is a regular file of the recorded size whose sha256 is the entry's."""
    cur = current or load_current(home)
    if digest(check(manifest)) != cur["digest"]:
        raise CorpusError("this is not the current signed manifest (an older manifest fails closed)")
    ent = next((e for e in cur["manifest"]["files"] if e["path"] == path), None)
    if ent is None:
        raise CorpusError("%s is not in the signed manifest" % path)
    sha = ent["sha256"]
    if not _SHA.match(sha):
        raise CorpusError("damaged entry for %s" % path)
    p = os.path.join(snapshots_dir(home), sha)
    try:
        fd = os.open(p, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    except OSError:
        raise CorpusError("the snapshot of %s is missing" % path)
    with os.fdopen(fd, "rb") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_size != cur["sizes"][sha]:
            raise CorpusError("the snapshot of %s is not the recorded size" % path)
        data = fh.read(MAX_FILE + 1)
    if len(data) != cur["sizes"][sha] or hashlib.sha256(data).hexdigest() != sha:
        raise CorpusError("the snapshot of %s does not match its sha256" % path)
    return data


# --------------------------------------------------------------------------------------------- lookups
def row_by_name(m, name):
    return next((r for r in m.get("rows", []) if r.get("name") == name), None)


def marks_of(m):
    """-> {name: trust mark} of a manifest (none: {})."""
    return {x["name"]: x for x in (m or {}).get("marks") or [] if isinstance(x, dict) and "name" in x}


def class_engine(m, cls):
    """-> the one row a class is bound to, or None (the class is not in the manifest)."""
    name = (m.get("classes") or {}).get(cls)
    return row_by_name(m, name) if name else None


PACKET_CLASS = "default"            # U10: the manifest class whose engine takes a submitted farm packet


def packet_row(m):
    """-> the row a submitted farm packet goes to: the one bound to class `default`, else the manifest's only row, else
    None. The ONE rule: gt_farm_broker's op_packet sends by it, and gt_farm_send (the ladder's calibration standing) and
    gt_farm_calibrate (a hosted calibration, design 21 piece 4) name that engine by it."""
    return class_engine(m, PACKET_CLASS) or (m["rows"][0] if len(m.get("rows") or []) == 1 else None)


TASK_CLASS = re.compile(r"\A[a-z][a-z0-9-]{0,31}\Z")     # a farm packet's task class (a calibration class)

CLASS_KINDS = {"image-gen": "image", "audio-gen": "audio", "video-gen": "video"}


def class_kind(cls):
    """Return the media kind associated with the task class, or 'text' if not specified."""
    return CLASS_KINDS.get(cls, "text")


def class_rows(m, cls):
    """-> the signed rows a farm packet of task class `cls` may go to with no hold (owner 2026-11-26): the standing
    engines, narrowed to the one row the manifest's `classes` binds to `cls` when it binds one (a bound row that is
    not standing is not offered), then filtered so only rows whose adapter produces the class's media kind are offered.
    The ONE rule: gt_farm_broker's class route picks among these (DART), and gt_farm_send.broker_standing predicts with them."""
    standing = standing_engines(m)
    bound = (m.get("classes") or {}).get(cls)
    names = [bound] if bound else standing
    filtered = [r for r in (row_by_name(m, n) for n in names if n in standing) if r]

    if not filtered:
        return []

    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    import gt_farm_adapters as adapters  # noqa: PLC0415 -- beside this module

    kind = class_kind(cls)
    return [r for r in filtered if adapters.produces(r.get("api")) == kind]


def class_calibration(rows, cls, vault, whys=None, shipped=None):
    """Owner ruling 2026-11-26: only calibrated engines get a turn. -> (verdicts {name: {cls: verdict}} for the rows
    with a calibration record that judges `cls`, [names with none: no record, a stale or mismatched one, or `cls`
    never measured]). The judgement is gt_farm_calibration.automatic_ok over broker_info (the record of the row's
    MODEL, as the ladder's broker standing reads it); a row that cannot be judged counts as uncalibrated. A record that
    measured `cls` and found it not suitable is a verdict (DART rules the row out), not a missing calibration. Reads
    only; never calibrates. `whys` (a dict), when given, gets each row's reason as automatic_ok words it. `shipped` (a
    set), when given, gets the names judged on a calibration shipped with gt rather than one of the user's own."""
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    import gt_farm_calibration as cal                          # noqa: PLC0415 -- beside this module
    verdicts, missing = {}, []
    for r in rows:
        try:
            ok = cal.automatic_ok(cal.broker_info(r["name"], r["model"]), cls, vault, first="suggest")
        except Exception:                                      # noqa: BLE001 -- fail closed: not judged, no turn
            ok = {"ok": False, "verdict": None, "why": "its calibration could not be read"}
        if whys is not None:
            whys[r["name"]] = str(ok.get("why") or "")
        if shipped is not None and ok.get("shipped"):
            shipped.add(r["name"])
        if ok.get("ok"):
            verdicts[r["name"]] = {cls: ok.get("verdict") or "can-take"}
        elif ok.get("verdict"):                                # measured, but no standing: DART rules it out
            verdicts[r["name"]] = {cls: ok["verdict"] if ok["verdict"] in OUT_VERDICTS else "not-suitable"}
        else:
            missing.append(r["name"])
    return verdicts, missing


OUT_VERDICTS = ("not-suitable", "leads-only")       # verdicts DART never gives a turn (leads-only: not on this route)


def class_takers(verdicts, cls):
    """-> the names class_calibration judged able to take `cls` (what DART may pick), sorted."""
    return sorted(n for n, v in verdicts.items() if v.get(cls) not in OUT_VERDICTS + (None,))


def job_contracts(path=None):
    """U11, variant V (K6): -> {class: {system, input_label, temperature, max_tokens}}, the farm_job classes shipped in
    templates/packet-scaffold.json `farm_job_classes` (`path`: another copy, for a test). Each is a FIXED contract with
    no slot; the manifest's `classes` binds each to one engine (class_engine). Strict: a missing file, an unknown or
    missing field, a temperature that is not 0 to 1 with at most one decimal, max_tokens outside 1..4096 or a
    multi-line input label is CorpusError (fail closed: no job can be built)."""
    path = path or os.path.join(os.path.dirname(HERE), "templates", "packet-scaffold.json")
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh).get("farm_job_classes")
    except (OSError, ValueError, AttributeError):
        doc = None
    if not isinstance(doc, dict) or not doc:
        raise CorpusError("this gt-farm ships no farm_job classes")
    for name, c in doc.items():
        t = c.get("temperature") if isinstance(c, dict) else None
        n = c.get("max_tokens") if isinstance(c, dict) else None
        if not (re.fullmatch(r"[a-z][a-z0-9-]{0,31}", name) and isinstance(c, dict)
                and set(c) == {"system", "input_label", "temperature", "max_tokens"}
                and isinstance(c["system"], str) and c["system"].strip()
                and isinstance(c["input_label"], str) and c["input_label"].strip() and "\n" not in c["input_label"]
                and isinstance(t, (int, float)) and not isinstance(t, bool) and 0 <= t <= 1 and round(t, 1) == t
                and type(n) is int and 1 <= n <= 4096):
            raise CorpusError("the shipped farm_job class %r is not a fixed contract" % name[:40])
    return doc


def standing_engines(m):
    """-> the signed rows farm packets reach with no hold (owner 2026-11-26): no count and no expiry; signing a
    manifest without them ends it."""
    s = (m or {}).get("standing")
    return list(s.get("engines") or []) if isinstance(s, dict) else []


def unattended_block(m, now=None):
    """-> the unattended block when present and not expired at `now`, else None (unattended mode is off)."""
    u = m.get("unattended")
    now = time.time() if now is None else now
    if not isinstance(u, dict) or not isinstance(u.get("expires_at"), int) or u["expires_at"] <= now:
        return None
    return u


def live_matches(vault, rel, m):
    """True when the vault file `rel` exists now with exactly the bytes the manifest names for it."""
    ent = next((e for e in m.get("files", []) if e.get("path") == rel), None)
    if ent is None:
        return False
    try:
        return file_entry(vault, rel)[0]["sha256"] == ent["sha256"]
    except CorpusError:
        return False


def reviewed_live(vault, rel, m, since, home=None):
    """True when `rel` is in the manifest, its live bytes match, AND no session wrote it since `since` (the epoch
    seconds of its review) by the session-write note (gt_write_queue.session_written_since: folded real path, or the
    same (dev, inode) -- a hard link). Fails closed: a damaged or missing note counts as written."""
    if not live_matches(vault, rel, m):
        return False
    path = os.path.join(os.path.realpath(os.fspath(vault)), *rel.split("/"))
    return not _wq().SessionWrites(home).written_since(path, since)
