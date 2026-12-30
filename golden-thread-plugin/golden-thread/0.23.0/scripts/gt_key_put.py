#!/usr/bin/env python3
"""gt_key_put.py -- put a provider key where the gt-ai-translator reads it (gt 0.23.0).

    gt_key_put.py NAME --from-file PATH     read the key from a file you already have and store it
    gt_key_put.py NAME                      ask for the key (no echo) and store it
        NAME is OPENAI_API_KEY, GEMINI_API_KEY or GT_AI_<PROVIDER>_KEY.
        --store keychain|file               macOS: the Keychain (default). Elsewhere, or with `file`: the translator's file
                                            store, ~/.config/gt-aiproxy/keys/NAME (mode 600 in a mode-700 folder).

The key is read inside this process and handed to `security -i` on its STANDARD INPUT, never as a command-line argument (an
argument shows in `ps`), and it is never printed, logged or put in an error. The file may hold the bare key, `NAME=key` or
`export NAME="key"`; it is not changed or deleted. A file readable by others is reported (the file, not the key). After the
store the key is read back and compared in this process; only "stored" or a plain reason is printed.

Exit: 0 stored | 1 refused or failed | 2 usage. Standard library only.
"""
import argparse
import getpass
import os
import re
import stat
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gt_tty as _tty  # noqa: E402 -- a terminal, as Windows counts one (NUL is not)

NAME_RE = re.compile(r"^(OPENAI_API_KEY|GEMINI_API_KEY|GT_AI_[A-Z0-9_]+_KEY)$")
KEY_SHAPE = re.compile(r"^[\x21-\x7e]{1,4096}$")
SERVICE = "gt-aiproxy"                       # the service name proxy.js looks the key up under
READ_MAX = 16 * 1024
SECURITY = os.environ.get("GT_SECURITY_BIN") or "/usr/bin/security"      # a test points it at a stand-in


def say(msg, err=False):
    print(msg, file=sys.stderr if err else sys.stdout)


def read_source(path, name):
    """-> the key from PATH (bare, NAME=key, or export NAME="key"), or (None, why). Never returns or prints more than that."""
    try:
        st = os.stat(path)
        if not stat.S_ISREG(st.st_mode):
            return None, "that is not a regular file"
        if st.st_size > READ_MAX:
            return None, "that file is over %d bytes: it is not a key file" % READ_MAX
        loose = bool(st.st_mode & 0o077)
        with open(path, "rb") as fh:
            raw = fh.read(READ_MAX + 1).decode("utf-8", "replace")
    except OSError:
        return None, "the file could not be read"
    lines = [ln.strip() for ln in raw.replace("\r", "").split("\n") if ln.strip() and not ln.strip().startswith("#")]
    if len(lines) != 1:
        return None, "the file should hold exactly one key line (%d found)" % len(lines)
    v = re.sub(r"^export\s+", "", lines[0])
    m = re.match(r"^([A-Z][A-Z0-9_]*)\s*=\s*(.*)$", v)
    if m:
        if m.group(1) != name:
            return None, "the file names %s, not %s" % (m.group(1), name)
        v = m.group(2).strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        v = v[1:-1]
    return (v, loose), None


def quote(v):
    """One word for `security -i`: double quotes, backslash and quote escaped."""
    return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'


def store_keychain(name, key):
    cmd = "add-generic-password -U -s %s -a %s -w %s\n" % (SERVICE, name, quote(key))
    try:
        r = subprocess.run([SECURITY, "-i"], input=cmd.encode("utf-8"), capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return "the Keychain tool (security) could not be run"
    if r.returncode != 0:
        return "the Keychain refused the store (exit %d)" % r.returncode
    try:                                              # read it back and compare here; nothing is printed
        g = subprocess.run([SECURITY, "find-generic-password", "-s", SERVICE, "-a", name, "-w"], capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return "the key was stored but could not be read back to check it"
    if g.returncode != 0 or g.stdout.decode("utf-8", "replace").rstrip("\n") != key:
        return "the key was stored but the read-back did not match; run it again"
    return None


def store_file(name, key):
    base = os.path.join(os.path.expanduser("~"), ".config", "gt-aiproxy", "keys")
    try:
        os.makedirs(base, mode=0o700, exist_ok=True)
        os.chmod(os.path.dirname(base), 0o700)
        os.chmod(base, 0o700)
        path = os.path.join(base, name)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "w", encoding="ascii", newline="\n") as fh:
            fh.write(key)
        os.chmod(path, 0o600)
    except OSError:
        return "the key file could not be written"
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(prog="gt_key_put.py", add_help=True, description=__doc__.split("\n\n")[0])
    ap.add_argument("name")
    ap.add_argument("--from-file", dest="path")
    ap.add_argument("--store", choices=("keychain", "file"))
    a = ap.parse_args(argv)
    if not NAME_RE.match(a.name):
        say("refused: NAME must be OPENAI_API_KEY, GEMINI_API_KEY or GT_AI_<PROVIDER>_KEY", err=True)
        return 1
    store = a.store or ("keychain" if sys.platform == "darwin" else "file")
    if store == "keychain" and sys.platform != "darwin" and not os.environ.get("GT_SECURITY_BIN"):
        say("refused: the Keychain is macOS only; use --store file here", err=True)
        return 1
    loose = False
    if a.path:
        got, why = read_source(a.path, a.name)
        if got is None:
            say("refused: " + why, err=True)
            return 1
        key, loose = got
    else:
        if not _tty.has_terminal(sys.stdin):
            say("refused: no terminal to ask on; use --from-file PATH", err=True)
            return 2
        key = getpass.getpass("%s (typed without echo): " % a.name).strip()
    if not KEY_SHAPE.match(key):
        say("refused: a key is 1 to 4096 printable characters with no spaces", err=True)
        return 1
    why = store_keychain(a.name, key) if store == "keychain" else store_file(a.name, key)
    if why:
        say("failed: " + why, err=True)
        return 1
    say("stored %s in the %s (the key was not printed)" % (a.name, "Keychain, service " + SERVICE if store == "keychain" else "translator file store"))
    if loose:
        say("note: the file you read it from can be read by other users; consider chmod 600 on it, or removing it now that the "
            "key is stored", err=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
