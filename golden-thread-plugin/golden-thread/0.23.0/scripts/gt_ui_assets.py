#!/usr/bin/env python3
"""gt_ui_assets.py: asset links and pasted images for the gt console (0.23.0, owner requests 2026-11-14).

  * A file named in the console (an absolute path, ~/..., a path relative to the vault, or a bare file name that is
    unique under the vault) becomes a link that opens in a new window, with a preview on hover.
  * An image pasted into the prompt is checked, stored, and sent to Claude as a real image block.

The page asks; this module decides. Rules (A1 to A8):
  A1  a link is a capability: `resolve` turns a path into an unguessable id (128 bits) the server remembers, and only
      GET /asset/<id> serves it. The page cannot ask for a path directly.
  A2  only a regular file whose REAL path (symlinks followed) is under the vault, the owner's home or a temp folder,
      with an allowed extension, no larger than ASSET_MAX_BYTES, and not on the deny list (keys, .env, ~/.ssh, ~/.aws,
      ~/.config, gt's own state except its uploads folder, ...). Checked again at serve time.
  A3  text is served as text/plain with every credential-shaped line replaced (gt_ui_session.scrub_text); HTML is
      text, never a page; SVG is an image under a sandbox policy that runs nothing.
  A4  an upload must be a PNG, JPEG, GIF or WebP by its first bytes (the name and the claimed type are not trusted),
      at most IMAGE_MAX_BYTES, kept mode 600 in a folder of its own, and removed after UPLOAD_KEEP_DAYS days.
  A5  at most IMAGE_MAX_PER_MESSAGE images go with one message, each by the id this module issued.
Standard library only; no network.
"""
import base64
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from collections import OrderedDict
from pathlib import Path

ASSET_MAX_BYTES = 25 * 1024 * 1024
PREVIEW_CHARS = 4000
PREVIEW_LINES = 60
TEXT_SERVE_MAX = 2 * 1024 * 1024
IMAGE_MAX_BYTES = 5 * 1024 * 1024
IMAGE_MAX_PER_MESSAGE = 5
UPLOAD_KEEP_DAYS = 7
RESOLVE_MAX_TOKENS = 40
TOKEN_MAX_CHARS = 300
STORE_MAX = 2000
INDEX_MAX_FILES = 80000
INDEX_TTL = 60.0
INDEX_SKIP = {".git", "node_modules", ".obsidian", "__pycache__", ".venv", ".trash", "backups"}

IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
               ".webp": "image/webp", ".svg": "image/svg+xml"}
TEXT_EXT = {".md", ".txt", ".log", ".json", ".jsonl", ".csv", ".tsv", ".yaml", ".yml", ".toml", ".ini", ".cfg",
            ".py", ".js", ".ts", ".tsx", ".sh", ".zsh", ".html", ".htm", ".css", ".xml", ".sql", ".swift", ".go",
            ".rs", ".c", ".h", ".java", ".rb", ".cmd", ".bat", ".ps1", ".diff", ".patch", ".tsv"}
PDF_EXT = {".pdf"}
ALL_EXT = set(IMAGE_TYPES) | TEXT_EXT | PDF_EXT

DENY_NAME = re.compile(r"(^\.env|\.key$|\.pem$|\.p12$|\.pfx$|^id_(rsa|dsa|ecdsa|ed25519)|secret|credential|passw|"
                       r"\.kdbx$|^\.netrc$|\.sops\.|\.age$|^\.npmrc$|^\.pypirc$|token)", re.I)
# Every comparison below is case-folded: macOS and Windows disks ignore case, and Path.resolve() keeps the case that was
# typed, so ".SSH" or ".claude/GOLDEN-THREAD" would otherwise walk around an exact-case deny list (review finding F1).
DENY_DIRS = {".ssh", ".aws", ".gnupg", ".kube", ".docker", ".git", ".config", "keychains", ".password-store", ".codex",
             ".cursor", ".gemini", ".openai"}
HOME_DENY = (".claude.json", ".claude/.credentials.json", ".claude/settings.json", ".claude/settings.local.json",
             ".claude/vault-config.json")
DENY_PREFIXES = ((".claude", "projects"), ("library", "application support"), ("library", "keychains"),
                 ("library", "cookies"))                 # places other tools keep sessions and credentials (F6)
STATE_DIR_REL = (".claude", "golden-thread")          # gt's own state: nothing under it except its uploads folder
UPLOADS_MAX_BYTES = 200 * 1024 * 1024                 # the uploads folder never holds more than this (F7)


def _home(home=None):
    return Path(home or os.path.expanduser("~"))


def ui_dir(home=None):
    return _home(home) / ".claude" / "golden-thread" / "ui"


def uploads_dir(home=None):
    return ui_dir(home) / "uploads"


def vault_root(home=None):
    try:
        cfg = json.loads((_home(home) / ".claude" / "vault-config.json").read_text())
        v = cfg.get("vault_path") if isinstance(cfg, dict) else None
    except (OSError, ValueError):
        v = None
    if not v:
        return None
    p = Path(os.path.expanduser(str(v)))
    return p if p.is_dir() else None


def _temp_roots():
    out = []
    for p in ("/tmp", "/private/tmp", "/var/folders", "/private/var/folders", tempfile.gettempdir()):
        try:
            out.append(Path(p).resolve())
        except OSError:
            pass
    return out


def classify(path):
    """-> ("image" | "text" | "pdf", mime) for an allowed extension, else None."""
    ext = Path(path).suffix.lower()
    if ext in IMAGE_TYPES:
        return "image", IMAGE_TYPES[ext]
    if ext in TEXT_EXT:
        return "text", "text/plain; charset=utf-8"
    if ext in PDF_EXT:
        return "pdf", "application/pdf"
    return None


def _under(p, root):
    try:
        p.relative_to(root)
        return True
    except ValueError:
        pass
    a, b = os.path.normcase(str(p)).casefold(), os.path.normcase(str(root)).casefold().rstrip(os.sep)
    return a == b or a.startswith(b + os.sep)


def check(path, home=None):
    """A1/A2: -> (real Path, kind, mime, size) for a servable file, else None. `path` is a str or Path."""
    try:
        real = Path(path).resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return None
    if not real.is_file():
        return None
    c = classify(real)
    if c is None:
        return None
    h = _home(home)
    try:
        hr = h.resolve()
    except OSError:
        hr = h
    roots = [hr] + _temp_roots()
    v = vault_root(home)
    if v is not None:
        roots.append(v.resolve())
    if not any(_under(real, r) for r in roots):
        return None
    up = uploads_dir(home)
    try:
        upr = up.resolve()
    except OSError:
        upr = up
    in_uploads = _under(real, upr)
    parts = ()
    try:
        parts = real.relative_to(hr).parts
    except ValueError:
        if _under(real, hr):                              # same place, another case
            parts = tuple(real.parts[len(hr.parts):])
    fold = tuple(p.casefold() for p in parts)
    if fold:
        if any(p in DENY_DIRS for p in fold[:-1]):
            return None
        if "/".join(fold) in HOME_DENY:
            return None
        if any(fold[:len(pre)] == pre for pre in DENY_PREFIXES):
            return None
        if fold[:2] == STATE_DIR_REL and not in_uploads:
            return None
    elif any(p.casefold() in DENY_DIRS for p in real.parts[:-1]):
        return None
    if DENY_NAME.search(real.name) and not in_uploads:
        return None
    try:
        size = real.stat().st_size
    except OSError:
        return None
    if size > ASSET_MAX_BYTES:
        return None
    return real, c[0], c[1], size


class Store:
    """id -> {path, kind, mime, size, name}; bounded, thread-safe, forgotten when the server stops."""

    def __init__(self, maximum=STORE_MAX):
        self.max = maximum
        self.items = OrderedDict()
        self.by_path = {}
        self.lock = threading.Lock()

    def issue(self, real, kind, mime, size):
        key = str(real)
        with self.lock:
            aid = self.by_path.get(key)
            if aid and aid in self.items:
                self.items.move_to_end(aid)
                return aid
            aid = secrets.token_hex(16)
            self.items[aid] = {"path": key, "kind": kind, "mime": mime, "size": size, "name": real.name}
            self.by_path[key] = aid
            while len(self.items) > self.max:
                old, rec = self.items.popitem(last=False)
                self.by_path.pop(rec["path"], None)
            return aid

    def get(self, aid):
        with self.lock:
            return dict(self.items[aid]) if aid in self.items else None


class VaultIndex:
    """basename -> [paths] under the vault, built lazily and kept INDEX_TTL seconds; capped at INDEX_MAX_FILES."""

    def __init__(self, clock=time.time):
        self.clock = clock
        self.at = 0.0
        self.root = None
        self.names = {}

    def find(self, name, vault):
        if vault is None:
            return []
        now = self.clock()
        if self.root != str(vault) or now - self.at > INDEX_TTL:
            names, n = {}, 0
            for dp, dns, fns in os.walk(str(vault)):
                dns[:] = [d for d in dns if d not in INDEX_SKIP and not d.startswith(".")]
                for f in fns:
                    if Path(f).suffix.lower() in ALL_EXT:
                        names.setdefault(f, []).append(os.path.join(dp, f))
                        n += 1
                if n >= INDEX_MAX_FILES:
                    break
            self.names, self.root, self.at = names, str(vault), now
        return list(self.names.get(name, []))


_TOKEN_OK = re.compile(r"^[\w .,@+%~/\\:()\[\]#'-]{1," + str(TOKEN_MAX_CHARS) + "}$")


def _candidates(token, home, vault):
    t = token.strip().strip("`'\"()<>[],;")
    t = re.sub(r"[.,;:]+$", "", t)
    t = re.sub(r":\d+(?::\d+)?$", "", t)               # file.py:12 or file.py:12:3
    if not t or not _TOKEN_OK.match(t) or ".." in Path(t).parts:
        return []
    out = []
    if t.startswith("~/"):
        out.append(_home(home) / t[2:])
    elif t.startswith("/"):
        out.append(Path(t))
    else:
        if vault is not None:
            out.append(vault / t)
        out.append(_home(home) / t)
    return out


PROJECT_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,60}$")
PROJECT_WALK_MAX = 3000                                # files looked at under one project folder


def project_dir(project, home=None):
    """The vault's Projects/<slug> folder for a valid slug that exists, else None. The slug is a plain name, never a path."""
    vault = vault_root(home)
    if vault is None or not isinstance(project, str) or not PROJECT_SLUG.match(project):
        return None
    d = (vault / "Projects" / project)
    return d if d.is_dir() and not d.is_symlink() else None


def _in_project(tok, pdir):
    """Files named TOK (a bare name or a relative path) inside the project folder: -> [Path, ...], at most 2 (more than one
    means the name is ambiguous even in the project). A path is tried as given; a bare name is searched under the project."""
    t = re.sub(r":\d+(?::\d+)?$", "", re.sub(r"[.,;:]+$", "", tok.strip().strip("`'\"()<>[],;")))
    if not t or not _TOKEN_OK.match(t) or ".." in Path(t).parts or t.startswith(("/", "~")):
        return []
    direct = pdir / t
    if direct.is_file():
        return [direct]
    if "/" in t or "\\" in t or Path(t).suffix.lower() not in ALL_EXT:
        return []
    hits, n = [], 0
    for dp, dns, fns in os.walk(str(pdir)):
        dns[:] = [d for d in dns if d not in INDEX_SKIP and not d.startswith(".")]
        for f in fns:
            n += 1
            if f == t:
                hits.append(Path(dp) / f)
        if len(hits) > 1 or n >= PROJECT_WALK_MAX:
            break
    return hits[:2]


def resolve(tokens, store, index, home=None, project=None):
    """-> {token: {id, name, kind, size, rel}} for each token that names a servable file. A bare name that more
    than one vault file carries is not linked (a wrong link is worse than none), unless exactly one of them is in the
    loaded project's own folder (`project`, a Projects/ slug): then that one is the file meant."""
    vault = vault_root(home)
    pdir = project_dir(project, home)
    out = {}
    for tok in list(tokens)[:RESOLVE_MAX_TOKENS]:
        if not isinstance(tok, str) or len(tok) > TOKEN_MAX_CHARS:
            continue
        found = None
        if pdir is not None:                           # the loaded project's own file first: README.md means ITS README
            hits = _in_project(tok, pdir)
            if len(hits) == 1:
                found = check(hits[0], home)
        for cand in (_candidates(tok, home, vault) if not found else ()):
            found = check(cand, home)
            if found:
                break
        if not found:
            t = tok.strip().strip("`'\"()<>[],;")
            if t and "/" not in t and "\\" not in t and Path(t).suffix.lower() in ALL_EXT:
                hits = [h for h in index.find(t, vault)]
                good = [c for c in (check(h, home) for h in hits) if c]
                if len(good) == 1:
                    found = good[0]
        if not found:
            continue
        real, kind, mime, size = found
        out[tok] = {"id": store.issue(real, kind, mime, size), "name": real.name, "kind": kind, "size": size,
                    "rel": _shorten(real, home, vault)}
    return out


def _shorten(real, home, vault):
    for base in (vault, _home(home)):
        if base is not None:
            try:
                return real.relative_to(base.resolve()).as_posix()
            except (ValueError, OSError):
                pass
    return str(real)


def _scrub(text, cap):
    try:
        import gt_ui_session
        return gt_ui_session.scrub_text(text, cap)
    except Exception:                                   # noqa: BLE001  never serve unscrubbed text when it can't run
        return "[the credential scanner could not load; text not shown]"


def _open_regular(path, limit):
    """The file's first `limit` + 1 bytes, opened without following a link and without blocking, and only if it is a
    regular file (F5: a file swapped for a link or a FIFO after the check is not read). None otherwise."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        import stat as _stat
        if not _stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        with os.fdopen(fd, "rb", closefd=False) as f:
            return f.read(limit + 1)
    except OSError:
        return None
    finally:
        os.close(fd)


def read_text(rec, home=None, cap=TEXT_SERVE_MAX, token=None):
    """The file's text, decoded leniently, cut to `cap`, credential lines replaced (and the server's own session token,
    if given, wherever it appears); None if it changed or vanished."""
    c = check(rec["path"], home)
    if c is None or str(c[0]) != rec["path"]:
        return None
    data = _open_regular(rec["path"], cap)
    if data is None:
        return None
    if b"\x00" in data[:4096]:
        return "[binary file]"
    text = _scrub(data.decode("utf-8", "replace"), cap)
    if token:
        text = text.replace(token, "[session token]")
    return text


def preview(rec, home=None):
    """-> the hover preview: {name, kind, size, text?, truncated?}. An image is shown by its link, not read here."""
    out = {"name": rec["name"], "kind": rec["kind"], "size": rec["size"]}
    if rec["kind"] == "text":
        t = read_text(rec, home, cap=PREVIEW_CHARS * 4)
        if t is None:
            return None
        lines = t.split("\n")
        cut = len(lines) > PREVIEW_LINES or len(t) > PREVIEW_CHARS
        t = "\n".join(lines[:PREVIEW_LINES])[:PREVIEW_CHARS]
        out["text"], out["truncated"] = t, cut
    return out


def read_bytes(rec, home=None):
    """The raw bytes of an image or PDF after the checks again; None when it moved, changed kind or grew."""
    c = check(rec["path"], home)
    if c is None or str(c[0]) != rec["path"]:
        return None
    return _open_regular(rec["path"], ASSET_MAX_BYTES)


SVG_CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; sandbox"
IMG_CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src 'self'"
PDF_CSP = "default-src 'none'; frame-ancestors 'none'"
TEXT_CSP = "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'"


def serve(rec, home=None, token=None):
    """-> (status, ctype, body bytes, csp, disposition name) for GET /asset/<id>, or (404, ...). `token`: the server's
    session token, replaced in served text (a link must never be a way to read it)."""
    if rec["kind"] == "text":
        t = read_text(rec, home, token=token)
        if t is None:
            return 404, "text/plain; charset=utf-8", b"gone", TEXT_CSP, rec["name"]
        return 200, rec["mime"], t.encode("utf-8"), TEXT_CSP, rec["name"]
    data = read_bytes(rec, home)
    if data is None or len(data) > ASSET_MAX_BYTES:
        return 404, "text/plain; charset=utf-8", b"gone", TEXT_CSP, rec["name"]
    csp = SVG_CSP if rec["mime"] == "image/svg+xml" else PDF_CSP if rec["kind"] == "pdf" else IMG_CSP
    return 200, rec["mime"], data, csp, rec["name"]


# --- pasted images (A4, A5) ---------------------------------------------------------------------------------------
def sniff(data):
    """-> (extension, mime) from the first bytes, or None."""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png", "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg", "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif", "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp", "image/webp"
    return None


def clean_uploads(home=None, now=None, days=UPLOAD_KEEP_DAYS):
    d, cutoff, gone = uploads_dir(home), (now or time.time()) - days * 86400, 0
    if not d.is_dir():
        return 0
    for p in d.iterdir():
        try:
            if p.is_file() and p.stat().st_mtime < cutoff:
                p.unlink()
                gone += 1
        except OSError:
            pass
    return gone


def save_upload(b64, home=None, store=None):
    """-> ({id, name, size, mime}, None) or (None, "why not"). `b64` is the image's bytes, base64."""
    if not isinstance(b64, str) or not b64:
        return None, "no image data"
    if len(b64) > IMAGE_MAX_BYTES * 4 // 3 + 16:
        return None, "an image is at most %d MB" % (IMAGE_MAX_BYTES // (1024 * 1024))
    try:
        data = base64.b64decode(b64, validate=True)
    except (ValueError, TypeError):
        return None, "the image data is not base64"
    if len(data) > IMAGE_MAX_BYTES:
        return None, "an image is at most %d MB" % (IMAGE_MAX_BYTES // (1024 * 1024))
    kind = sniff(data)
    if kind is None:
        return None, "only PNG, JPEG, GIF and WebP images can be attached"
    d = uploads_dir(home)
    d.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(str(d), 0o700)
    except OSError:
        pass
    clean_uploads(home)
    try:
        held = sum(p.stat().st_size for p in d.iterdir() if p.is_file())
    except OSError:
        held = 0
    if held + len(data) > UPLOADS_MAX_BYTES:
        return None, "the uploads folder is full (%d MB); older images are removed after %d days" % (
            UPLOADS_MAX_BYTES // (1024 * 1024), UPLOAD_KEEP_DAYS)
    name = "paste-%s-%s%s" % (time.strftime("%Y%m%d-%H%M%S"), secrets.token_hex(3), kind[0])
    p = d / name
    fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    c = check(p, home)
    if c is None or store is None:
        return None, "the image could not be stored"
    return {"id": store.issue(c[0], c[1], c[2], c[3]), "name": name, "size": len(data), "mime": kind[1]}, None


# --- pictures of a sent message (owner, 2026-12-26) -----------------------------------------------------------------
# The message's event names the upload file of each picture (the console draws it from /asset/<id>), and the phone is
# sent a small copy made from that file. The path is always one this module made or checked, never one from a request.
PICTURE_NAME = re.compile(r"paste-\d{8}-\d{6}-[0-9a-f]{6}\.(?:png|jpg|gif|webp)\Z")
THUMB_PX, THUMB_MAX = 360, 16 * 1024          # the phone's copy: longer side, and bytes
SIPS = "/usr/bin/sips"
_THUMBS = {}                                  # path -> {"m": mime, "d": base64} or None; small, this process only


def _keep_one(raw, home):
    """The upload file holding exactly these bytes, writing it when none does -> its path, or None."""
    kind = sniff(raw)
    if kind is None or len(raw) > IMAGE_MAX_BYTES:
        return None
    d = uploads_dir(home)
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(str(d), 0o700)
    clean_uploads(home)
    held = 0
    for p in d.iterdir():
        if not p.is_file() or p.is_symlink():
            continue
        size = p.stat().st_size
        held += size
        if size == len(raw) and PICTURE_NAME.match(p.name) and p.read_bytes() == raw:
            return str(p.resolve())
    if held + len(raw) > UPLOADS_MAX_BYTES:
        return None
    p = d / ("paste-%s-%s%s" % (time.strftime("%Y%m%d-%H%M%S"), secrets.token_hex(3), kind[0]))
    fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(raw)
    return str(p.resolve())


def keep_pictures(blocks, home=None):
    """A prompt's image blocks -> the upload paths that hold them. Never raises: a picture that cannot be kept is
    left out, and the message keeps its text line."""
    out = []
    for b in (blocks or [])[:IMAGE_MAX_PER_MESSAGE]:
        try:
            data = b["source"]["data"]
            if len(data) > IMAGE_MAX_BYTES * 4 // 3 + 16:
                continue
            path = _keep_one(base64.b64decode(data, validate=True), home)
        except (OSError, KeyError, TypeError, ValueError):
            continue
        if path:
            out.append(path)
    return out


def _sips_thumb(src):
    """A JPEG copy of the picture at `src`, at most THUMB_PX on its longer side and THUMB_MAX bytes, or None."""
    if sys.platform != "darwin" or not os.path.isfile(SIPS):
        return None
    with tempfile.TemporaryDirectory(prefix="gt-thumb-") as folder:          # mode 700
        out = os.path.join(folder, "t.jpg")
        for px, quality in ((THUMB_PX, "60"), (THUMB_PX * 2 // 3, "50"), (THUMB_PX // 3, "40")):
            try:
                subprocess.run([SIPS, "-s", "format", "jpeg", "-s", "formatOptions", quality, "-Z", str(px), src,
                                "--out", out], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=15, check=True, env={"PATH": "/usr/bin:/bin"})
                with open(out, "rb") as f:
                    body = f.read(THUMB_MAX + 1)
            except (OSError, ValueError, subprocess.SubprocessError):
                return None
            if len(body) <= THUMB_MAX and sniff(body):
                return body
    return None


def phone_thumb(path, home=None):
    """-> {"m": mime, "d": base64 of a small copy} for a kept picture, else None. Only an image file directly in the
    uploads folder, under a name this module gives."""
    if not isinstance(path, str) or not PICTURE_NAME.match(os.path.basename(path)):
        return None
    c = check(path, home)
    if c is None or c[1] != "image" or c[0].parent != uploads_dir(home).resolve():
        return None
    real = str(c[0])
    if real not in _THUMBS:
        data = _open_regular(real, IMAGE_MAX_BYTES)
        if not data or sniff(data) is None:
            return None
        small = data if len(data) <= THUMB_MAX else _sips_thumb(real)
        if len(_THUMBS) >= 64:
            _THUMBS.pop(next(iter(_THUMBS)))
        _THUMBS[real] = None if small is None else {"m": sniff(small)[1], "d": base64.b64encode(small).decode("ascii")}
    return _THUMBS[real]


def image_note(ids, store, home=None):
    """For an attached TERMINAL session, which takes text only: -> (lines naming each checked file, None) or
    (None, "why not"). Same checks as image_blocks; the session reads the files itself, under its own permissions."""
    blocks, why = image_blocks(ids, store, home)
    if why:
        return None, why
    return "".join("\n[Image pasted in the gt Console, read this file: %s]" % store.get(i)["path"] for i in ids), None


def image_blocks(ids, store, home=None):
    """A5: -> ([content blocks for Claude], None) or (None, "why not"). Only ids this module issued for a file in the
    uploads folder; the bytes are read again and must still be an image."""
    if not isinstance(ids, list) or len(ids) > IMAGE_MAX_PER_MESSAGE:
        return None, "at most %d images go with one message" % IMAGE_MAX_PER_MESSAGE
    up = uploads_dir(home)
    try:
        upr = up.resolve()
    except OSError:
        upr = up
    blocks = []
    for aid in ids:
        rec = store.get(aid) if isinstance(aid, str) else None
        if rec is None or rec["kind"] != "image" or not _under(Path(rec["path"]), upr):
            return None, "an attached image is no longer available; paste it again"
        data = read_bytes(rec, home)
        kind = sniff(data) if data else None
        if kind is None or len(data) > IMAGE_MAX_BYTES:
            return None, "an attached image is no longer a valid image; paste it again"
        blocks.append({"type": "image", "source": {"type": "base64", "media_type": kind[1],
                                                   "data": base64.b64encode(data).decode("ascii")}})
    return blocks, None
