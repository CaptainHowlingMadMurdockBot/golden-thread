#!/usr/bin/env python3
"""gt_translator_check.py -- check the gt-ai-translator module before a caller runs its proxy.js (gt 0.23.0, D4).

    gt_translator_check.py verify          print the node and proxy.js a caller may run, one per line (exit 0), or why not
    gt_translator_check.py interpreter     print the checked interpreter (realpath) a caller may hand over, or why not
    gt_translator_check.py interpreter --stable
                                           print the path a service unit names (the recorded path, unresolved), or why not

verify_translator(plugin_root=None, home=None) -> Checked(node, proxy_js, version_dir, status), or raises Refused.
check_interpreter(path=None, home=None) -> the interpreter's realpath, or raises Refused. stable_interpreter(path=None,
  home=None) -> the unresolved path a service unit names, or raises Refused. handoff(python) -> (argv words, fds to pass)
  for `proxy.js run`: --handoff-fd N (a pipe, POSIX) or --handoff-path PYTHON (Windows).

The proxy's own self-check was self-attestation (an attacker's copy leaves it out), so the callers check the file before
it runs, through this module, which runs only from gt's installed hooks folder (~/.claude/golden-thread/hooks, the
folder gt seals; gt_components.HOOK_DIR_SCRIPTS lists it so install.sh copies it there):

  root      gt_components module discovery under the plugin root install.sh recorded (plugin_root_from_settings), never
            from argv, an environment variable or a config file. Python callers may pass plugin_root/home (tests do).
  path      the discovered release folder's realpath equals the path itself: no link on the way to it.
  owner     every file checked and the folders holding them are this user's and not group- or other-writable (POSIX).
  content   sha256 of scripts/proxy.js and of every templates/*.json equals its MANIFEST.json row; a templates/*.json
            the MANIFEST does not list is refused too. The MANIFEST itself is checked against D1's sealed record once
            that covers the module; until then `status` says "MANIFEST-only".
  node      shutil.which("node") resolved with realpath, a regular file of this user's or root's, not group- or
            other-writable, Node 18 or newer. (Folders above the release folder and node's folder are not checked.)

The interpreter (check_interpreter, shared by every caller that hands one to the translator): the path recorded in
gt's ~/.claude/golden-thread/interpreter.json, or the caller's own sys.executable, resolved with realpath (the owner's
venv bin/python3 is a link: the check, the record and the run use its target; gt's helpers are stdlib-only). It must be
a real file; never a WindowsApps alias; the macOS /usr/bin/python3 Xcode stub only when it is the recorded one and runs.
POSIX: this user or root owns it and it is not group- or other-writable. Windows: the recorded path, in a standard
location (%ProgramFiles%, %LOCALAPPDATA%\\Programs\\Python); Microsoft Store Python and venvs are refused by name. The
3.9+ version probe is a sanity check, not a control. Every interpreter run gt makes for the translator (this probe, the
unit's `-I -S gt_translator_exec.py daemon`, node's helper spawns) adds -S to -I: -I alone
still imports site, which runs a venv's .pth lines; gt's helpers are standard library only, so -S costs nothing.

The realpath and the stable path (stable_interpreter): the checks, and what a caller hands over, use the realpath; a
service unit names the recorded path itself, unresolved, because Homebrew's and python.org's upgrades move the real file
(a Cellar or Versions folder) and a unit naming the old realpath would stop starting. The rule for the unresolved path:
check_interpreter passes on it, and every link on the way from it to the real file is this user's or root's and sits in
a folder of this user's or root's that is not other-writable (group-writable is allowed: Homebrew's bin/ and opt/ are
group admin; residual: another admin user of the Mac could re-point such a link). A folder link in the given path
itself is refused. The service
re-runs check_interpreter on its own sys.executable (the stable path) at every start, and install.sh's `daemon install
--refresh` re-checks it after an upgrade. Windows refuses links here (venvs are unsupported): stable == real.

Standard library only. Prints paths and reasons, never a file's content. Exit: 0 checked | 1 refused | 2 usage.
"""
import sys
sys.dont_write_bytecode = True
import collections, hashlib, importlib.util, json, os, re, shutil, stat, subprocess   # noqa: E401,E402

HERE = os.path.dirname(os.path.abspath(__file__))
MODULE = "ai-translator"                 # gt_components' name for the gt-ai-translator plugin
NODE_MIN = 18
Checked = collections.namedtuple("Checked", "node proxy_js version_dir status")


class Refused(Exception):
    """Why the translator must not run: one line, paths and names only."""


def _components():
    """gt_components from beside this file (the hooks folder, or the source tree): loaded by path, never from sys.path."""
    m = sys.modules.get("gt_components")
    if m is not None and os.path.dirname(os.path.abspath(getattr(m, "__file__", ""))) == HERE:
        return m
    spec = importlib.util.spec_from_file_location("gt_components_for_translator", os.path.join(HERE, "gt_components.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _sha(path):
    h = hashlib.sha256()
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    try:
        while True:
            b = os.read(fd, 1 << 20)
            if not b:
                return h.hexdigest()
            h.update(b)
    finally:
        os.close(fd)


def _owned(path, what, kind):
    """`path` (lstat: never followed) is a `kind` ('file' or 'dir') of this user, not group- or other-writable."""
    try:
        st = os.lstat(path)
    except OSError:
        raise Refused("%s %s is missing" % (what, path)) from None
    ok = stat.S_ISREG(st.st_mode) if kind == "file" else stat.S_ISDIR(st.st_mode)
    if not ok:
        raise Refused("%s %s is not a %s (a link is never followed)" % (what, path, "regular file" if kind == "file" else "folder"))
    if os.name == "posix" and (st.st_uid != os.getuid() or st.st_mode & 0o022):
        raise Refused("%s %s must be yours and not group- or other-writable" % (what, path))
    if kind == "file" and st.st_nlink != 1:
        raise Refused("%s %s has more than one link (a hard link)" % (what, path))


def _discover(plugin_root, home):
    gc = _components()
    root = plugin_root if plugin_root is not None else gc.plugin_root_from_settings(home)
    if not root or not os.path.isabs(root):
        raise Refused("gt is not wired here (install.sh recorded no plugin root): run install.sh")
    for m in gc.discover_modules(root):
        if m["name"] == MODULE:
            if m["reasons"]:
                raise Refused("the gt-ai-translator module.json is invalid: " + "; ".join(m["reasons"])[:300])
            return m["version_dir"]
    raise Refused("the gt-ai-translator module is not installed under %s" % root)


def _node():
    found = shutil.which("node")
    if not found:
        raise Refused("node is not installed (the translator needs Node %d or newer)" % NODE_MIN)
    node = os.path.realpath(found)
    try:
        st = os.stat(node)
    except OSError:
        raise Refused("node at %s cannot be read" % node) from None
    if not stat.S_ISREG(st.st_mode) or not os.access(node, os.X_OK):
        raise Refused("node at %s is not an executable file" % node)
    if os.name == "posix" and (st.st_mode & 0o022 or st.st_uid not in (0, os.getuid())):
        raise Refused("node at %s must be owned by you or root and not group- or other-writable" % node)
    try:
        out = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL,
                             env={k: os.environ[k] for k in ("PATH", "HOME", "SystemRoot") if k in os.environ}).stdout
        major = int(re.match(r"v(\d+)\.", out.strip()).group(1))
    except (OSError, subprocess.SubprocessError, AttributeError, ValueError):
        raise Refused("node at %s did not report its version" % node) from None
    if major < NODE_MIN:
        raise Refused("node at %s is version %d; the translator needs %d or newer" % (node, major, NODE_MIN))
    return node


def verify_translator(plugin_root=None, home=None):
    """-> Checked(node, proxy_js, version_dir, status). Raises Refused before anything of the module runs."""
    vd = _discover(plugin_root, home)
    if os.path.realpath(vd) != os.path.abspath(vd) or os.path.normcase(os.path.realpath(vd)) != os.path.normcase(vd):
        raise Refused("the gt-ai-translator release folder %s is reached through a link" % vd)
    for d in (vd, os.path.join(vd, "scripts"), os.path.join(vd, "templates")):
        _owned(d, "folder", "dir")
    mf = os.path.join(vd, "MANIFEST.json")
    _owned(mf, "the module manifest", "file")
    try:
        with open(mf, "rb") as fh:
            rows = json.loads(fh.read(1 << 20)).get("files")
    except (OSError, ValueError, AttributeError):
        raise Refused("the module manifest %s cannot be read" % mf) from None
    if not isinstance(rows, dict):
        raise Refused("the module manifest %s holds no file list" % mf)
    want = ["scripts/proxy.js"] + sorted("templates/" + n for n in os.listdir(os.path.join(vd, "templates")) if n.endswith(".json"))
    for rel in want:
        p = os.path.join(vd, *rel.split("/"))
        _owned(p, "the file", "file")
        row = rows.get(rel)
        if not isinstance(row, dict) or not isinstance(row.get("sha256"), str):
            raise Refused("%s is not in the module manifest" % rel)
        if _sha(p) != row["sha256"]:
            raise Refused("%s differs from the module manifest (changed since the release was built)" % rel)
    return Checked(_node(), os.path.join(vd, "scripts", "proxy.js"), vd, "MANIFEST-only")


def _record(home=None):
    """interpreter.json's "python" (an absolute path), or None when there is no usable record."""
    p = os.path.join(home or os.path.expanduser("~"), ".claude", "golden-thread", "interpreter.json")
    try:
        with open(p, "rb") as fh:
            v = json.loads(fh.read(1 << 16)).get("python")
    except (OSError, ValueError, AttributeError):
        return None
    return v if isinstance(v, str) and os.path.isabs(v) else None


def check_interpreter(path=None, home=None):
    """-> the realpath of the interpreter a caller may hand to the translator. `path`: the caller's sys.executable (the
    handoff); None: interpreter.json's record. Raises Refused."""
    recorded = _record(home)
    given = path or recorded
    if not given or not os.path.isabs(given):
        raise Refused("no interpreter: ~/.claude/golden-thread/interpreter.json records none (re-run install.sh)")
    real = os.path.realpath(given)
    try:
        st = os.stat(real)
    except OSError:
        raise Refused("the interpreter %s does not exist" % real) from None
    if not stat.S_ISREG(st.st_mode) or not os.access(real, os.X_OK):
        raise Refused("the interpreter %s is not an executable file" % real)
    low = real.replace("\\", "/").lower()
    if "/windowsapps/" in low:
        raise Refused("the interpreter %s is a Microsoft Store Python (WindowsApps): unsupported, install python.org's" % real)
    if os.name == "nt":
        if os.path.isfile(os.path.join(os.path.dirname(real), "pyvenv.cfg")) or \
                os.path.isfile(os.path.join(os.path.dirname(os.path.dirname(real)), "pyvenv.cfg")):
            raise Refused("the interpreter %s is a venv's: unsupported on Windows, use the installed Python" % real)
        roots = [os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"),
                 os.path.join(os.environ.get("LOCALAPPDATA") or "", "Programs", "Python")]
        if not any(r and os.path.normcase(real).startswith(os.path.normcase(os.path.realpath(r)) + os.sep) for r in roots):
            raise Refused("the interpreter %s is not in a standard location (%%ProgramFiles%%, "
                          "%%LOCALAPPDATA%%\\Programs\\Python)" % real)
        if recorded and os.path.normcase(os.path.realpath(recorded)) != os.path.normcase(real):
            raise Refused("the interpreter %s is not the one interpreter.json records" % real)
    else:
        if st.st_uid not in (0, os.getuid()) or st.st_mode & 0o022:
            raise Refused("the interpreter %s must be owned by you or root and not group- or other-writable" % real)
        if sys.platform == "darwin" and real == "/usr/bin/python3" and \
                not (recorded and os.path.realpath(recorded) == real):
            raise Refused("the interpreter is the macOS /usr/bin/python3 stub, which is not the one install.sh recorded")
    try:
        out = subprocess.run([real, "-I", "-S", "-c", "import sys; print('%d.%d' % sys.version_info[:2])"], capture_output=True,
                             text=True, timeout=30, stdin=subprocess.DEVNULL).stdout.strip()
        ver = tuple(int(x) for x in out.split("."))
    except (OSError, subprocess.SubprocessError, ValueError):
        raise Refused("the interpreter %s did not run" % real) from None
    if ver < (3, 9):
        raise Refused("the interpreter %s is Python %s; gt needs 3.9 or newer" % (real, out))
    return real


def _link_ok(p):
    """A link `p` (lstat) and its folder: this user's or root's, the folder not other-writable. Group-writable is
    allowed: Homebrew's bin/ and opt/ are group admin and writable, as the real file's own folders are, which the target
    check does not look at either (residual: another admin user of this Mac could re-point the link)."""
    st, dst = os.lstat(p), os.stat(os.path.dirname(p) or ".")
    owners = (0, os.getuid())
    return st.st_uid in owners and dst.st_uid in owners and not dst.st_mode & 0o002


def stable_interpreter(path=None, home=None):
    """-> the unresolved path a service unit names: `path` (the caller's sys.executable) or interpreter.json's record,
    after check_interpreter passes on it and every link from it to the real file passes _link_ok. Raises Refused."""
    given = path or _record(home)
    real = check_interpreter(given, home)
    if os.name == "nt":
        if os.path.normcase(os.path.abspath(given)) != os.path.normcase(real):
            raise Refused("the interpreter %s is reached through a link: name its real file (%s)" % (given, real))
        return real
    p, hops = os.path.abspath(given), 0
    for d in _parents(p):
        if os.path.islink(d):
            raise Refused("the interpreter %s has a link among its folders (%s): name a path without one" % (given, d))
    while os.path.islink(p):
        hops += 1
        try:
            ok = hops <= 40 and _link_ok(p)
        except OSError:
            ok = False
        if not ok:
            raise Refused("the interpreter %s is reached through a link (%s) that another user could re-point" % (given, p))
        p = os.path.normpath(os.path.join(os.path.dirname(p), os.readlink(p)))
        bad = [d for d in _parents(p) if os.path.islink(d) and not _link_ok(d)]
        if bad:
            raise Refused("the interpreter %s is reached through a folder link (%s) that another user could re-point"
                          % (given, bad[0]))
        p = os.path.join(os.path.realpath(os.path.dirname(p)), os.path.basename(p))
    if os.path.realpath(p) != real:
        raise Refused("the interpreter %s does not lead to %s" % (given, real))
    return os.path.abspath(given)


def _parents(p):
    """Every folder above `p`, nearest first, below the root."""
    d = os.path.dirname(p)
    while d and os.path.dirname(d) != d:
        yield d
        d = os.path.dirname(d)


def handoff(python):
    """How to hand the checked interpreter to `proxy.js run`: -> (argv words to put right after `run`, fds to pass).
    POSIX: an inherited pipe holding {"python": <python>} (`--handoff-fd N`; the caller passes the fd with pass_fds and
    closes it after the spawn). Windows, where Python cannot give node a CRT fd: `--handoff-path <python>` in argv (the
    path is not secret, and node checks it again against the file rules above). Unverified on a real Windows VM."""
    if os.name == "nt":
        return ["--handoff-path", python], ()
    r, w = os.pipe()
    try:
        os.write(w, json.dumps({"python": python}).encode())
    finally:
        os.close(w)
    os.set_inheritable(r, True)
    return ["--handoff-fd", str(r)], (r,)


def main(argv):
    if argv[:1] in (["-h"], ["--help"]):
        print(__doc__.strip())
        return 0
    if argv in (["interpreter"], ["interpreter", "--stable"]):
        try:
            print(stable_interpreter() if argv[1:] else check_interpreter())
        except Refused as r:
            print("refused: %s" % r, file=sys.stderr)
            return 1
        return 0
    if argv != ["verify"]:
        print("usage: gt_translator_check.py verify | interpreter [--stable]", file=sys.stderr)
        return 2
    try:
        c = verify_translator()
    except Refused as r:
        print("refused: %s" % r, file=sys.stderr)
        return 1
    print(c.node)
    print(c.proxy_js)
    print("checked (%s)" % c.status, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
