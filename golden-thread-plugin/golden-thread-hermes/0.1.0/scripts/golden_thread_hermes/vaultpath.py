"""Every path a model hands a tool is resolved here, and refused unless it stays in the vault.

A tool argument is model-written text. The PR this module replaces joined such text to the vault
root unchecked, so an absolute path or a `..` reached any file on the machine. The rules, all
applied before anything is read or queued:

  * relative, forward slashes, no `~`, no drive letter, no `:` anywhere, and no hidden character
    (C0/C1 controls, NEL, the Unicode line and paragraph separators, zero-width and format marks);
  * no empty, `.`, `..` or dot-prefixed segment (so no .git, .env, .obsidian, .gt);
  * no symbolic link at any step, inside the vault or not, and no folder marked `.gt-locked`;
  * the real path is the vault's real path or below it;
  * an existing target is a regular file with ONE link (a hard link can alias a file outside);
  * for a write: no `core-rules` folder at ANY depth (the ancestor rule guard_protected_paths
    uses), no file named `core_*`, never Sources/, never a file gt generates (decisions.md, log.md,
    TASKS.md, index.md). gt_write_queue refuses its own list again.

Reads open the path one step at a time with O_NOFOLLOW (each folder relative to the one before),
so a link swapped in for the file OR for any folder above it between the check and the open is
refused (read_bytes).

The vault itself must not be the home folder, `/` or a folder holding the home folder, and must
hold gt's Core-rules marker at the recorded path, the vault root's core-rules/ or the pre-0.17
place; it is never searched for one (check_vault, core_rules_dir). Names are compared case-folded, because the vault disk usually folds case.
Project slugs and item ids match fixed patterns; anything else is refused, not cleaned up.
"""
import os
import re
import stat

SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
PROJECT = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}(/[a-z0-9][a-z0-9-]{0,63})?$")   # one nested level
ITEM = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$")
TASK_NUMBER = re.compile(r"^[1-9][0-9]{0,3}$")
MAX_REL = 400
LOCK_STUB = ".gt-locked"
MAX_READ = 1024 * 1024

WRITE_REFUSED_PREFIXES = (("sources",),)
WRITE_REFUSED_NAMES = ("decisions.md", "log.md", "tasks.md", "index.md")


class Refused(ValueError):
    """A path, slug or id that may not be used. The message says why, never echoing file text."""


def hidden_count(text, keep=""):
    """How many characters of `text` cannot be seen: gt's own rule (gt_accept_preview.hidden_count),
    with a local fallback covering controls, separators and format marks when gt cannot be loaded."""
    from . import corelink
    ap = corelink.try_load("gt_accept_preview")
    if ap is not None:
        try:
            return ap.hidden_count(text, keep=keep)
        except Exception:                                # noqa: BLE001
            pass
    import unicodedata
    return sum(1 for ch in text if ch not in keep and
               (ord(ch) < 0x20 or 0x7F <= ord(ch) < 0xA0 or
                unicodedata.category(ch) in ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp")))


def slug(value):
    if not isinstance(value, str) or not PROJECT.match(value):
        raise Refused("a project slug is lower-case letters, digits and hyphens, with at most one "
                      "'/' (parent/child)")
    return value


def item_id(value):
    if not isinstance(value, str) or not ITEM.match(value) or ".." in value:
        raise Refused("an item id is letters, digits, '.', '-' and '_'")
    return value


def task_number(value):
    value = str(value).strip() if isinstance(value, (str, int)) and not isinstance(value, bool) else ""
    if not TASK_NUMBER.match(value):
        raise Refused("a task is named by its number in the open-task list, 1 or more")
    return int(value)


def _under(real, root):
    return real == root or real.startswith(root.rstrip(os.sep) + os.sep)


def _holds_home(root):
    """True when `root` is the home folder or any folder above it. Compared by file identity, not
    spelling: a disk that folds case (macOS) answers /USERS/x and /Users/x with one folder."""
    probe = os.path.realpath(os.path.expanduser("~"))
    try:
        while True:
            if os.path.samefile(probe, root):
                return True
            up = os.path.dirname(probe)
            if up == probe:
                return False
            probe = up
    except OSError:
        return True                                      # cannot tell: refuse


def core_rules_dir(vault, gp):
    """-> the vault's Core-rules folder as a Path, or None. Only three places count, in gt's own
    order: the path recorded in vault-config.json (relative, no `..`, staying in the vault), the
    vault root's `core-rules/`, and the pre-0.17 `Projects/golden-thread/core-rules/`. The vault is
    never searched: a search found the marker in a folder BELOW a parent of the real vault, and a
    parent is not a vault. `gp` is gt's gt_paths module."""
    from pathlib import Path
    root = os.path.realpath(str(vault))
    cands = []
    try:
        rec = gp.read_config().get("core_rules_path")
    except Exception:                                    # noqa: BLE001  a damaged config is no config
        rec = None
    if isinstance(rec, str) and rec and not os.path.isabs(rec) and ":" not in rec \
            and ".." not in rec.replace("\\", "/").split("/"):
        cands.append(Path(vault) / rec)
    cands += [gp.default_core_rules(Path(vault)), gp.legacy_core_rules(Path(vault))]
    for cand in cands:
        marker = cand / gp.MODEL_FILE
        if marker.is_file() and _under(os.path.realpath(str(marker)), root) \
                and _under(os.path.realpath(str(cand)), root):
            return cand
    return None


def check_vault(vault, gp):
    """-> the vault as given. Refuses `/`, the home folder, any folder that holds the home folder,
    and one without the Core-rules marker at a place core_rules_dir accepts. `gp` is gt's gt_paths
    module (loaded by the caller)."""
    if not vault:
        raise Refused("no gt vault configured")
    real = os.path.realpath(str(vault))
    if os.path.dirname(real) == real or _holds_home(real):
        raise Refused("the configured vault is the home folder, a folder holding it, or the "
                      "file-system root; refusing it")
    if core_rules_dir(vault, gp) is None:
        raise Refused("the configured folder holds no gt Core rules (core_rule_priority_model.md) "
                      "at the recorded, root or legacy place; it is not used as a vault")
    return str(vault)


def _parts(rel):
    if not isinstance(rel, str) or not rel.strip():
        raise Refused("no path given")
    if len(rel) > MAX_REL:
        raise Refused("the path is too long")
    if "\\" in rel or ":" in rel or hidden_count(rel):
        raise Refused("the path holds a backslash, a colon or a hidden character")
    if rel.startswith(("/", "~")):
        raise Refused("the path must be relative to the vault")
    parts = rel.split("/")
    if any(p in ("", ".", "..") or p.startswith(".") for p in parts):
        raise Refused("the path may not contain empty, '.', '..' or dot-prefixed segments")
    return parts


def resolve(vault, rel, exts=(".md",), must_exist=True, write=False):
    """-> the absolute path of `rel` inside `vault`, or raise Refused."""
    parts = _parts(rel)
    if exts and not rel.lower().endswith(tuple(e.lower() for e in exts)):
        raise Refused("only %s files" % ", ".join(exts))
    folded = [p.casefold() for p in parts]
    if write:
        if "core-rules" in folded or folded[-1].startswith("core_"):
            raise Refused("Core rules (any core-rules/ folder, any core_* file) are never written here")
        for pre in WRITE_REFUSED_PREFIXES:
            if folded[:len(pre)] == list(pre) and len(folded) > len(pre):
                raise Refused("%s/ is never written by this module" % "/".join(pre))
        if folded[-1] in WRITE_REFUSED_NAMES:
            raise Refused("this file is generated by its own gt tool and never written here")
    root = os.path.realpath(str(vault))
    prefix = root if root.endswith(os.sep) else root + os.sep
    cur = root
    for p in parts:
        if os.path.isfile(os.path.join(cur, LOCK_STUB)):
            raise Refused("the path is inside a folder marked .gt-locked")
        cur = os.path.join(cur, p)
        if os.path.islink(cur):
            raise Refused("the path goes through a symbolic link")
    real = os.path.realpath(cur)
    if real != root and not real.startswith(prefix):
        raise Refused("the path resolves outside the vault")
    try:
        st = os.lstat(cur)
    except FileNotFoundError:
        if must_exist:
            raise Refused("no such file in the vault")
        return cur
    except OSError:
        raise Refused("the file cannot be checked")
    if not stat.S_ISREG(st.st_mode):
        raise Refused("not a regular file")
    if st.st_nlink > 1:
        raise Refused("the file has more than one hard link")
    return cur


def _open_walk(path):
    """Open `path` one step at a time from `/`, each folder with O_NOFOLLOW relative to the one
    before (dir_fd), so a folder swapped for a link after the check is refused, not followed.
    -> a file descriptor for the last part, opened without following a link."""
    parts = [p for p in os.path.abspath(path).split(os.sep) if p]
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    # A folder is opened to be SEARCHED, not listed: O_SEARCH (or Linux's O_PATH) where there is one,
    # so a vault below a folder the user may enter but not read (mode 0311) still opens.
    dflags = getattr(os, "O_SEARCH", 0) or getattr(os, "O_PATH", 0) or os.O_RDONLY
    dflags |= getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_DIRECTORY", 0)
    dirfd = os.open(os.sep, dflags)
    try:
        for i, part in enumerate(parts):
            last = i == len(parts) - 1
            fd = os.open(part, (flags | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0)) if last
                         else (dflags | os.O_NOFOLLOW), dir_fd=dirfd)
            os.close(dirfd)
            dirfd = fd
        return dirfd
    except BaseException:
        os.close(dirfd)
        raise


def read_bytes(path, limit=MAX_READ):
    """Read a path that resolve() returned (a real path) without following a link at ANY step, and
    only if the file opened is a regular file with one link. -> bytes, at most limit + 1 of them.
    Folders are opened with O_SEARCH (or O_PATH) where there is one, so a folder that may be entered
    but not listed does not stop a read. Where the platform has no dir_fd (Windows) the real path must
    equal the given path and the file opened must be the one lstat saw (same device and inode)."""
    try:
        if os.open in getattr(os, "supports_dir_fd", ()) and hasattr(os, "O_NOFOLLOW"):
            fd = _open_walk(path)
        else:
            if os.path.normcase(os.path.realpath(path)) != os.path.normcase(os.path.abspath(path)):
                raise OSError("a link in the path")
            before = os.lstat(path)
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            after = os.fstat(fd)
            if (after.st_dev, after.st_ino) != (before.st_dev, before.st_ino):
                os.close(fd)
                raise OSError("the file changed between the check and the open")
    except (OSError, ValueError):
        raise Refused("the file cannot be opened without following a link")
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink > 1:
            raise Refused("the file is not a regular file with one link")
        chunks, left = [], limit + 1
        while left > 0:
            b = os.read(fd, min(left, 65536))
            if not b:
                break
            chunks.append(b)
            left -= len(b)
        return b"".join(chunks)
    finally:
        os.close(fd)


def under(rel, *top):
    """True when the vault-relative `rel` sits below one of the folders `top` (case-folded)."""
    first = rel.split("/", 1)[0].casefold()
    return any(first == t.casefold() for t in top) and "/" in rel
