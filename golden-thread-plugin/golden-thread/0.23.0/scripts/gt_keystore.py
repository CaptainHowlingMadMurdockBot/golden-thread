#!/usr/bin/env python3
"""gt_keystore.py -- the Windows DPAPI key store, and the deny rules for gt's key folders (gt 0.23.0, D4).

    gt_keystore.py get                 Windows: NAME on stdin -> the key on stdout (exit 0); exit 3 when there is none
    gt_keystore.py put NAME            Windows: asks for the key without echo and stores it, encrypted for this user
    gt_keystore.py protect             every platform: the Read/Edit/Write deny rules in ~/.claude/settings.json for
                                       ~/.config/gt-aiproxy and ~/.config/gt-ai-translator (Edit/Write also for
                                       ~/.claude/golden-thread/interpreter.json); on macOS the keys folder is kept out
                                       of Time Machine. Idempotent; install.sh runs it.
    gt_keystore.py unprotect           the uninstall's half: those rules out (others kept), the keys folder removed
                                       only when empty (gt_uninstall.py runs it)

The key file is %APPDATA%\\gt-aiproxy\\keys\\NAME.dpapi: the key encrypted with CryptProtectData for the CurrentUser scope
(ctypes, crypt32.dll; no PowerShell, no Credential Manager). A service account has no such scope, so the translator's
Windows task runs as the user. gt-ai-translator's proxy.js and gt-aiproxy run `get` with -I under the interpreter a gt
caller checked and handed over; NAME is read from stdin, never argv, and the value is written only to stdout. NAME must
match ^[A-Z][A-Z0-9_]{0,63}$; a key is 1 to 4096 printable non-space ASCII characters. Nothing is ever printed but the
value on stdout (get) and plain reasons on stderr. Runs only from gt's installed hooks folder
(~/.claude/golden-thread/hooks), which gt seals; gt_components.HOOK_DIR_SCRIPTS lists it.
Exit: 0 done | 1 refused or failed | 2 usage | 3 no such key (get).
"""
import sys
sys.dont_write_bytecode = True
import getpass, importlib.util, json, os, re, stat, subprocess, tempfile   # noqa: E401,E402

HERE = os.path.dirname(os.path.abspath(__file__))
NAME = re.compile(r"\A[A-Z][A-Z0-9_]{0,63}\Z")
KEY = re.compile(r"\A[\x21-\x7e]{1,4096}\Z")
ENTROPY = b"gt-aiproxy"                           # bound to this use: another app's DPAPI blob is not accepted
# the folders Claude's file tools must not read or write: the key store and the translator's config (D4, design 2)
GUARDED = ("~/.config/gt-aiproxy", "~/.config/gt-ai-translator")
GUARDED_FILES = ("~/.claude/golden-thread/interpreter.json",)


class Refused(Exception):
    pass


def keys_dir():
    base = os.environ.get("APPDATA") if os.name == "nt" else None
    if not base:
        raise Refused("the DPAPI key store is Windows-only (APPDATA is not set)")
    return os.path.join(base, "gt-aiproxy", "keys")


# -- DPAPI (ctypes) ----------------------------------------------------------------------------------------------------
def _crypt(data, protect):
    """CryptProtectData / CryptUnprotectData, CurrentUser scope, no UI. -> bytes. Raises Refused."""
    if os.name != "nt":
        raise Refused("the DPAPI key store is Windows-only")
    import ctypes
    from ctypes import wintypes

    class BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def blob(b):
        buf = ctypes.create_string_buffer(b, len(b))
        return BLOB(len(b), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf
    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    src, _keep = blob(data)
    ent, _keep2 = blob(ENTROPY)
    out = BLOB()
    CRYPTPROTECT_UI_FORBIDDEN = 0x1
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    ok = fn(ctypes.byref(src), None, ctypes.byref(ent), None, None, CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out))
    if not ok:
        raise Refused("DPAPI could not %s the key (this user's DPAPI scope only)" % ("protect" if protect else "unprotect"))
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(out.pbData)


def get(name):
    """-> the key NAME, or None when there is no file for it. Raises Refused."""
    if not NAME.match(name or ""):
        raise Refused("not a key name")
    p = os.path.join(keys_dir(), name + ".dpapi")
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(st.st_mode) or st.st_size > 1 << 16:
        raise Refused("the key file for %s is not a regular file of at most 64 KiB" % name)
    with open(p, "rb") as fh:
        raw = _crypt(fh.read(), protect=False)
    key = raw.decode("latin-1")
    if not KEY.match(key):
        raise Refused("the key %s is not a key of the expected shape" % name)
    return key


def put(name, key):
    if not NAME.match(name or ""):
        raise Refused("not a key name: upper case, digits and _, at most 64")
    if not KEY.match(key or ""):
        raise Refused("not a key: 1 to 4096 printable characters, no space")
    d = keys_dir()
    os.makedirs(d, exist_ok=True)
    data = _crypt(key.encode("latin-1"), protect=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".gt-")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, os.path.join(d, name + ".dpapi"))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# -- protect: deny rules and the Time Machine exclusion --------------------------------------------------------------
def deny_rules():
    """The permissions.deny rules gt adds for its key folders (Read, Edit, Write) and the interpreter record."""
    rules = []
    for d in GUARDED:
        rules += ["%s(%s/**)" % (t, d) for t in ("Read", "Edit", "Write")]
    for f in GUARDED_FILES:
        rules += ["%s(%s)" % (t, f) for t in ("Edit", "Write")]
    return rules


def _sandbox():
    spec = importlib.util.spec_from_file_location("gt_sandbox_for_keystore", os.path.join(HERE, "gt_sandbox.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def record_path(home):
    """What protect() added, so unprotect() takes out only that: never a user's own identical rule."""
    return os.path.join(home, ".claude", "golden-thread", "keystore-rules.json")


def _read_record(home):
    try:
        with open(record_path(home), encoding="utf-8") as fh:
            v = json.load(fh)
    except (OSError, ValueError):
        return []
    return [r for r in v.get("added", []) if r in deny_rules()] if isinstance(v, dict) else []


def _write_record(home, added):
    p = record_path(home)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(p), prefix=".gt-")
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
        json.dump({"added": added}, fh)
    os.replace(tmp, p)


def _settings(sb, home):
    """settings.json as a dict; refused when it is a link (gt never replaces a link with a file) or unreadable."""
    sp = sb.settings_path(home)
    if os.path.islink(sp):
        raise Refused("%s is a link; gt never replaces it (nothing changed)" % sp)
    try:
        return sb.load_settings(home)
    except sb.SandboxError as e:
        raise Refused(str(e)) from None


def protect(h=None, tmutil="/usr/bin/tmutil"):
    """Adds the deny rules gt wants (keeping every other setting and rule) and records which ones it added, then on
    macOS excludes the keys folder from Time Machine (the folder is made, mode 700, if missing). -> list of what changed.
    Idempotent. A rule the user already had is not recorded, so unprotect() leaves it."""
    sb = _sandbox()
    home = os.path.abspath(h or os.path.expanduser("~"))
    keys = os.path.join(home, ".config", "gt-aiproxy", "keys")
    for p in (os.path.join(home, ".config"), os.path.dirname(keys), keys):   # checked before anything is written
        if os.path.islink(p):
            raise Refused("%s is a link; gt never follows one (nothing changed)" % p)
    d = _settings(sb, home)
    perms = d.setdefault("permissions", {})
    if not isinstance(perms, dict) or not isinstance(perms.setdefault("deny", []), list):
        raise Refused("%s holds a permissions block gt cannot read; nothing changed" % sb.settings_path(home))
    added = [r for r in deny_rules() if r not in perms["deny"]]
    changed = []
    if added:
        perms["deny"] += added
        _write_record(home, sorted(set(_read_record(home)) | set(added), key=deny_rules().index))
        sb.save_settings(d, home)
        changed.append("deny rules added: %s" % ", ".join(added))
    if sys.platform == "darwin":
        os.makedirs(keys, mode=0o700, exist_ok=True)
        for p in (os.path.dirname(keys), keys):
            os.chmod(p, 0o700)
        r = subprocess.run([tmutil, "isexcluded", keys], capture_output=True, text=True, timeout=30)
        if "[Excluded]" not in (r.stdout or ""):
            r = subprocess.run([tmutil, "addexclusion", keys], capture_output=True, text=True, timeout=30)
            if r.returncode != 0:
                raise Refused("tmutil addexclusion %s failed: %s" % (keys, (r.stderr or "").strip()[:200]))
            changed.append("Time Machine excludes %s" % keys)
    return changed


def unprotect(h=None):
    """The uninstall's half of protect(): takes out exactly the rules protect() recorded adding (a user's own identical
    rule stays), drops a permissions block left empty, and removes ~/.config/gt-aiproxy/keys and ~/.config/gt-aiproxy
    only when empty (a key is never removed). -> list of what changed."""
    sb = _sandbox()
    home = os.path.abspath(h or os.path.expanduser("~"))
    changed = []
    mine = _read_record(home)
    d = _settings(sb, home) if mine else {}
    perms = d.get("permissions") if isinstance(d.get("permissions"), dict) else None
    deny = perms.get("deny") if perms is not None else None
    if mine and isinstance(deny, list) and any(r in deny for r in mine):
        perms["deny"] = [r for r in deny if r not in mine]
        if not perms["deny"]:
            del perms["deny"]
        if not perms:
            del d["permissions"]
        sb.save_settings(d, home)
        changed.append("deny rules for the key folders removed")
    if os.path.exists(record_path(home)):
        os.remove(record_path(home))
    keys = os.path.join(home, ".config", "gt-aiproxy", "keys")
    for p in (keys, os.path.dirname(keys)):
        if os.path.isdir(p) and not os.path.islink(p) and not os.listdir(p):
            os.rmdir(p)
            changed.append("empty %s removed" % p)
    return changed


def main(argv):
    if argv[:1] in (["-h"], ["--help"]):
        print(__doc__.strip())
        return 0
    try:
        if argv == ["get"]:
            name = sys.stdin.readline(80).strip()
            key = get(name)
            if key is None:
                return 3
            sys.stdout.write(key + "\n")
            return 0
        if len(argv) == 2 and argv[0] == "put":
            if not NAME.match(argv[1]):
                raise Refused("not a key name: upper case, digits and _, at most 64")
            keys_dir()                                        # Windows only: refuse before asking for the value
            put(argv[1], getpass.getpass("the value for %s (not shown): " % argv[1]))
            print("stored %s, encrypted for this Windows user" % argv[1], file=sys.stderr)
            return 0
        if argv == ["unprotect"]:
            for line in unprotect() or ["nothing of gt's key-folder rules was left"]:
                print("gt-keystore: " + line)
            return 0
        if argv == ["protect"]:
            for line in protect() or ["deny rules and Time Machine exclusion already in place"]:
                print("gt-keystore: " + line)
            return 0
    except Refused as r:
        print("refused: %s" % r, file=sys.stderr)
        return 1
    print("usage: gt_keystore.py get | put NAME | protect | unprotect", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
