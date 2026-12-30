#!/usr/bin/env python3
"""gt_ui_host.py: the native gt console window on macOS -- build, verify, launch (0.23.0, design 27 D9).

On a Mac the console opens in a window named gt, with the gt icon in the Dock. gt builds that window HERE, from
source it ships (gt-console-host.swift, or the JXA script gt-console-host.js when there is no compiler), into
~/.claude/golden-thread/bin/gt.app. No binary is shipped. The fallback chain is:

  swift   the Swift host, compiled here (swiftc, ad-hoc signed, hardened runtime)
  jxa     the same contract in JavaScript for Automation (Apple's own /bin/sh and osascript run it)
  chrome  the clean Chrome-family window (gt_ui_window.open_window, unchanged)
  browser the default browser (gt_ui.py cmd_open)

Every failure falls through silently to the next tier, is remembered as a MARK (ui/host/tier-state.json: a failed
BUILD for 7 days, one failed LAUNCH for 10 minutes, or until the toolchain, macOS or source changes) and is shown by
`gt_ui_window.py check` and gt_doctor. Nothing here ever prompts or opens a dialog.

Integrity (design 27 sections 1.1, 2.5, 2.6, 2.9):
  * SEALED mode = installed-code integrity active AND paranoid.seal_all: the bundle is built only during an install
    (inside the install holder, before the seal), then D1 seals and locks every file and the record. A launch never
    builds. OPEN mode: built at install when the tools exist, else at first use; the record is accident detection.
  * Before ANY URL is handed over, the running process is checked: the Swift host's CDHash must equal the
    record's; the JXA host must be Apple's osascript at our bundle path. The check guards the hand-over only.
  * The URL (it carries the session token) goes in a mode-600 file in a mode-700 inbox that the host reads with
    openat on a held descriptor and unlinks before use; never argv, never an Apple Event.
"""
import errno
import hashlib
import json
import os
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCES = {"swift": HERE / "gt-console-host.swift", "jxa": HERE / "gt-console-host.js"}
SOURCE_NAMES = {"swift": "gt-console-host.swift", "jxa": "gt-console-host.js"}
BUNDLE_ID = "com.golden-thread.console"
TEST_BUNDLE_ID = BUNDLE_ID + ".test"        # tests only; their registrations are removed in tearDown
EXE = "gtconsole"                           # always this name: the linker signature embeds it (F2)
SCHEMA = 1
JXA_ENABLED = True                          # O4: kept, because it passes the same contract test
MARK_TTL = 7 * 86400                        # a BUILD failure: the tier is skipped this long
LAUNCH_MARK_TTL = 600                       # one failed LAUNCH: skipped for 10 minutes, then the gt app is tried again
MIN_MACOS = (12, 0)
MIN_SWIFT = (5, 5)
POLL = 0.05
START_WAIT = 6.0
MAX_WAIT = 30.0
BUILD_STALE = 600                           # a leftover build dir older than this is removed at the next build
INBOX_STALE = 60                            # URL files older than this are swept (the host takes none over 10 s)
# build() answers with these when a host is (still) running. They are not build failures: nothing is marked for them.
NOTE_RUNNING = "the gt window is running; it is rebuilt after it quits"
NOTE_RACED = "the gt window started during the build; it is rebuilt after it quits"
# check_pid answers with this when codesign gave no verdict (timed out, could not run): not a failed identity.
COULD_NOT_CHECK = "could not check the gt window: codesign did not answer"
NO_VERDICT_RC = (124, 126, 127)             # sysrun: timed out, could not run, not found

OPEN = "/usr/bin/open"
CODESIGN = "/usr/bin/codesign"
LSAPPINFO = "/usr/bin/lsappinfo"
LSREGISTER = ("/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/"
              "lsregister")
SW_VERS = "/usr/bin/sw_vers"
SYSCTL = "/usr/sbin/sysctl"
XCODE_SELECT = "/usr/bin/xcode-select"
XCRUN = "/usr/bin/xcrun"
OSASCRIPT_REQ = 'anchor apple and identifier "com.apple.osascript"'
URL_NAME = re.compile(r"[0-9a-f]{32}\.url\Z")
HEX40 = re.compile(r"[0-9a-f]{40}\Z")


# ---------------------------------------------------------------------------------------------- small helpers

class R:
    """A finished command: returncode, out, err (text)."""

    def __init__(self, returncode, out="", err=""):
        self.returncode, self.out, self.err = returncode, out or "", err or ""


def sysrun(argv, env=None, timeout=60):
    """The one place a command runs. Never a shell; output captured as text; a missing tool is exit 127."""
    try:
        p = subprocess.run(argv, env=env, timeout=timeout, stdin=subprocess.DEVNULL, capture_output=True)
    except FileNotFoundError:
        return R(127, "", "not found: %s" % argv[0])
    except subprocess.TimeoutExpired:
        return R(124, "", "timed out: %s" % os.path.basename(argv[0]))
    except OSError as e:
        return R(126, "", "%s: %s" % (os.path.basename(argv[0]), e.strerror))
    return R(p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace"))


class ToolEnv:
    """A private TMPDIR for every toolchain call (xcrun and swiftc leave TemporaryDirectory.* litter), removed after."""

    def __enter__(self):
        self.dir = tempfile.mkdtemp(prefix="gt-uihost-tmp.")
        env = dict(os.environ)
        env["TMPDIR"] = self.dir + "/"
        self.env = env
        return env

    def __exit__(self, *exc):
        shutil.rmtree(self.dir, ignore_errors=True)
        return False


def sha256_bytes(b):
    return hashlib.sha256(b).hexdigest()


def read_nofollow(path, limit=8 << 20):
    """A file's bytes, opened with O_NOFOLLOW (a symlink is refused)."""
    fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        chunks, n = [], 0
        while True:
            b = os.read(fd, 1 << 16)
            if not b:
                break
            chunks.append(b)
            n += len(b)
            if n > limit:
                raise OSError(errno.EFBIG, "too big", str(path))
        return b"".join(chunks)
    finally:
        os.close(fd)


def source_sha(kind):
    try:
        return sha256_bytes(read_nofollow(SOURCES[kind]))
    except OSError:
        return None


def real_user_home():
    try:
        import pwd
        return pwd.getpwuid(os.getuid()).pw_dir
    except (ImportError, KeyError):
        return os.path.expanduser("~")


def gt_version():
    return HERE.parent.name


class Paths:
    def __init__(self, home=None):
        self.home = Path(home or os.path.expanduser("~"))
        self.gt = self.home / ".claude" / "golden-thread"
        self.bin = self.gt / "bin"
        self.bundle = self.bin / "gt.app"
        self.record = self.bin / "gt.app.record.json"
        self.ui = self.gt / "ui"
        self.host = self.ui / "host"
        self.inbox = self.host / "inbox"
        self.marks = self.host / "tier-state.json"
        self.lock = self.host / ".lock"


class HostDirError(Exception):
    pass


def ensure_hostdir(P, create=True, missing_ok=False):
    """ui/host and ui/host/inbox: folders (not symlinks), ours, nothing for group or other. Made 0700 when missing
    (create); an existing one that fails is refused, never repaired. A read-only caller passes create=False and
    missing_ok=True: a folder that is not there yet is not an error and is not made."""
    for d in (P.host, P.inbox):
        if create and not os.path.lexists(str(d)):
            P.ui.mkdir(parents=True, exist_ok=True)
            try:
                os.mkdir(str(d), 0o700)
                os.chmod(str(d), 0o700)
            except FileExistsError:
                pass
        try:
            st = os.lstat(str(d))
        except OSError:
            if missing_ok and not create:
                continue
            raise HostDirError("%s is missing" % d)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise HostDirError("%s is not a plain folder" % d)
        if hasattr(os, "getuid") and st.st_uid != os.getuid():
            raise HostDirError("%s belongs to another user" % d)
        if st.st_mode & 0o077:
            raise HostDirError("%s is open to group or other (mode %o)" % (d, st.st_mode & 0o777))


class Lock:
    """fcntl.flock on ui/host/.lock: build, replace and launch are serialised across processes."""

    def __init__(self, P, timeout=330.0, sleep=time.sleep, clock=time.time):
        self.P, self.timeout, self.sleep, self.clock = P, timeout, sleep, clock
        self.fd = None

    def __enter__(self):
        import fcntl
        ensure_hostdir(self.P)
        self.fd = os.open(str(self.P.lock), os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
        end = self.clock() + self.timeout
        while True:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return True
            except OSError:
                if self.clock() >= end:
                    os.close(self.fd)
                    self.fd = None
                    return False
                self.sleep(0.05)

    def __exit__(self, *exc):
        if self.fd is not None:
            import fcntl
            try:
                fcntl.flock(self.fd, fcntl.LOCK_UN)
            finally:
                os.close(self.fd)
                self.fd = None
        return False


def _write_private(path, data):
    """tmp (O_EXCL, 0600) beside the target, then os.replace."""
    path = Path(path)
    tmp = path.with_name(".%s.%s.tmp" % (path.name, secrets.token_hex(4)))
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    os.replace(str(tmp), str(path))


# ---------------------------------------------------------------------------------------------- the toolchain

class Toolchain:
    def __init__(self, swiftc, sdk, version, ver, arch, layout, developer_dir):
        self.swiftc, self.sdk, self.version, self.ver = swiftc, sdk, version, ver
        self.arch, self.layout, self.developer_dir = arch, layout, developer_dir
        self.target = "%s-apple-macos%d.%d" % (arch, MIN_MACOS[0], MIN_MACOS[1])

    def __bool__(self):
        return True


class Unavailable:
    def __init__(self, reason, fix=""):
        self.reason, self.fix = reason, fix

    def __bool__(self):
        return False

    def __repr__(self):
        return "Unavailable(%r)" % self.reason


def _vtuple(s):
    out = []
    for part in (s or "").strip().split("."):
        if not part.isdigit():
            break
        out.append(int(part))
    return tuple(out)


def macos_version(run=None):
    """sw_vers -productVersion as a string ('' when unknown)."""
    r = (run or sysrun)([SW_VERS, "-productVersion"], timeout=20)
    v = r.out.strip() if r.returncode == 0 else ""
    return v if _vtuple(v) else ""


def current_arch(run=None):
    """arm64 when the hardware is Apple silicon (even under Rosetta), else x86_64. Never platform.machine()."""
    r = (run or sysrun)([SYSCTL, "-n", "hw.optional.arm64"], timeout=20)
    return "arm64" if r.returncode == 0 and r.out.strip() == "1" else "x86_64"


def probe(run=None, isfile=os.path.isfile, isdir=os.path.isdir, platform=None, macos=None):
    """Can a Swift host be built here? -> Toolchain or Unavailable(reason, fix). Nothing named swiftc or xcrun runs
    before `xcode-select -p` succeeded and the layout was found BY PATH, so a Mac without the tools never reaches the
    /usr/bin stubs (which would offer to install them). Called lazily, only when a build is due."""
    run = run or sysrun
    if (platform or sys.platform) != "darwin":
        return Unavailable("not macOS")
    mv = macos if macos is not None else macos_version(run)
    if _vtuple(mv) < MIN_MACOS:
        return Unavailable("macOS %s is older than %d.%d" % (mv or "(unknown)", MIN_MACOS[0], MIN_MACOS[1]))
    r = run([XCODE_SELECT, "-p"], timeout=20)
    dev = r.out.strip().rstrip("/") if r.returncode == 0 else ""
    if not dev or not isdir(dev):
        return Unavailable("no developer tools (xcode-select -p found none)", "xcode-select --install")
    if dev.endswith("CommandLineTools"):
        swiftc, xcrun, sdk = dev + "/usr/bin/swiftc", dev + "/usr/bin/xcrun", dev + "/SDKs/MacOSX.sdk"
        missing = [n for n, ok in (("swiftc", isfile(swiftc)), ("xcrun", isfile(xcrun)), ("the macOS SDK", isdir(sdk)))
                   if not ok]
        if missing:
            return Unavailable("the Command Line Tools are incomplete (no %s)" % ", ".join(missing),
                               "xcode-select --install")
        layout = "clt"
    else:
        swiftc = dev + "/Toolchains/XcodeDefault.xctoolchain/usr/bin/swiftc"
        sdk = dev + "/Platforms/MacOSX.platform/Developer/SDKs/MacOSX.sdk"
        missing = [n for n, ok in (("swiftc", isfile(swiftc)), ("the macOS SDK", isdir(sdk))) if not ok]
        if missing:
            return Unavailable("Xcode at %s is incomplete (no %s)" % (dev, ", ".join(missing)), "xcode-select --install")
        with ToolEnv() as env:                          # only the licence check: the SDK comes from the path above
            r = run([XCRUN, "--find", "swiftc"], env=env, timeout=20)
        if r.returncode == 69:
            return Unavailable("the Xcode licence is not accepted", "sudo xcodebuild -license")
        if r.returncode != 0:
            return Unavailable("xcrun failed (exit %d)" % r.returncode, "xcode-select --install")
        layout = "xcode"
    with ToolEnv() as env:
        r = run([swiftc, "--version"], env=env, timeout=20)
    m = re.search(r"Apple Swift version (\d+)\.(\d+)", r.out + "\n" + r.err)
    if r.returncode != 0 or not m:
        return Unavailable("swiftc --version failed (exit %d)" % r.returncode, "xcode-select --install")
    ver = (int(m.group(1)), int(m.group(2)))
    if ver < MIN_SWIFT:
        return Unavailable("Swift %d.%d is older than %d.%d" % (ver + MIN_SWIFT), "update the developer tools")
    line = next((x.strip() for x in (r.out + "\n" + r.err).splitlines() if "Apple Swift version" in x), m.group(0))
    return Toolchain(swiftc, sdk, line, ver, current_arch(run), layout, dev)


# ---------------------------------------------------------------------------------------------- marks

def mark_key(source_sha256, macos, swift_version, arch):
    return "%s|%s|%s|%s" % (source_sha256 or "-", macos or "-", swift_version or "-", arch or "-")


def mark_ttl(m):
    """How long a mark lasts, in seconds: its own `ttl` when it holds a usable one, else by its reason (a mark file
    written before LAUNCH_MARK_TTL existed has no ttl): 'build failed...' = MARK_TTL, anything else is a launch mark."""
    t = m.get("ttl") if isinstance(m, dict) else None
    if isinstance(t, (int, float)) and not isinstance(t, bool) and 0 < t <= MARK_TTL:
        return t
    reason = m.get("reason", "") if isinstance(m, dict) else ""
    return MARK_TTL if str(reason).startswith("build failed") else LAUNCH_MARK_TTL


def _clears_in(seconds):
    """The time a mark has left, in words that fit it: days, hours or minutes."""
    seconds = max(0, seconds)
    if seconds >= 86400:
        return "%d day(s)" % int(seconds // 86400)
    if seconds >= 3600:
        return "%d hour(s)" % int(seconds // 3600)
    return "%d minute(s)" % max(1, int((seconds + 59) // 60))


def read_marks(P, now=None):
    """{tier: {key, reason, at, ttl}} without the expired ones (each by its own ttl)."""
    now = time.time() if now is None else now
    try:
        st = os.lstat(str(P.marks))
        if not stat.S_ISREG(st.st_mode) or st.st_size > 65536:
            return {}
        d = json.loads(read_nofollow(P.marks).decode("utf-8"))
    except (OSError, ValueError):
        return {}
    out = {}
    if isinstance(d, dict):
        for tier, m in d.items():
            if (isinstance(m, dict) and isinstance(m.get("key"), str) and isinstance(m.get("at"), (int, float))
                    and not isinstance(m.get("at"), bool)):
                ttl = mark_ttl(m)
                if now - m["at"] < ttl:
                    out[tier] = {"key": m["key"], "reason": str(m.get("reason", ""))[:300], "at": m["at"],
                                 "ttl": ttl}
    return out


def is_marked(marks, tier, key, now=None):
    now = time.time() if now is None else now
    m = marks.get(tier)
    return bool(m and m["key"] == key and now - m["at"] < mark_ttl(m))


def write_mark(P, tier, key, reason, now=None, ttl=None):
    """Remember a failed tier. ttl: MARK_TTL (the default, a build failure) or LAUNCH_MARK_TTL (one failed launch);
    it is stored in the mark, so read_marks, is_marked, the check and the doctor agree on the time left."""
    now = time.time() if now is None else now
    ttl = MARK_TTL if ttl is None else max(1, min(ttl, MARK_TTL))
    ensure_hostdir(P)
    marks = read_marks(P, now)
    marks[tier] = {"key": key, "reason": str(reason)[:300], "at": now, "ttl": ttl}
    _write_private(P.marks, (json.dumps(marks, indent=1, sort_keys=True) + "\n").encode("utf-8"))


def applicable_marks(marks, shas, macos, arch, swift_version=None):
    """The marks (as read_marks returns them) whose key still matches what is known now, so a mark left behind by an
    older toolchain, macOS, arch or source is not reported as live. shas = {tier: the shipped source's sha256 or
    None}. A macos or swift_version that is None or "" is not known here (the doctor never runs the compiler): that
    part of the key is not compared. A malformed key, or a tier not in shas, never applies. Pure."""
    out = {}
    for tier, m in marks.items():
        parts = m["key"].split("|") if isinstance(m.get("key"), str) else []
        if len(parts) != 4 or tier not in shas:
            continue
        sha, mac, ver, ar = parts
        if sha != (shas[tier] or "-") or ar != (arch or "-"):
            continue
        if macos and mac != macos:
            continue
        if tier == "jxa":
            if ver != "-":
                continue
        elif swift_version and ver != swift_version:
            continue
        out[tier] = m
    return out


def live_marks(P, now=None, run=None):
    """The unexpired marks that still apply here, for gt_doctor: the shipped sources, `sw_vers` and `sysctl` (two
    small Apple tools) and, when the built host is a Swift one, the toolchain version its record names. It never
    probes or starts a compiler."""
    now = time.time() if now is None else now
    marks = read_marks(P, now)
    if not marks:
        return {}
    rec = read_record(P)
    ver = (rec.get("toolchain") or {}).get("version") if rec and rec.get("kind") == "swift" else None
    return applicable_marks(marks, {k: source_sha(k) for k in SOURCES}, macos_version(run), current_arch(run), ver)


def clear_marks(P):
    try:
        os.unlink(str(P.marks))
        return True
    except FileNotFoundError:
        return False


# ---------------------------------------------------------------------------------------------- the bundle

def info_plist(bundle_id=BUNDLE_ID):
    """Fixed bytes: the app and menu-bar name is gt."""
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
            '<plist version="1.0"><dict>\n'
            '<key>CFBundleIdentifier</key><string>%s</string>\n'
            '<key>CFBundleName</key><string>gt</string>\n'
            '<key>CFBundleDisplayName</key><string>gt</string>\n'
            '<key>CFBundleExecutable</key><string>%s</string>\n'
            '<key>CFBundleIconFile</key><string>gt</string>\n'
            '<key>CFBundlePackageType</key><string>APPL</string>\n'
            '<key>CFBundleShortVersionString</key><string>1</string>\n'
            '<key>CFBundleVersion</key><string>1</string>\n'
            '<key>LSMinimumSystemVersion</key><string>%d.%d</string>\n'
            '<key>NSPrincipalClass</key><string>NSApplication</string>\n'
            '<key>NSHighResolutionCapable</key><true/>\n'
            '<key>NSSupportsAutomaticTermination</key><false/>\n'
            '<key>NSSupportsSuddenTermination</key><false/>\n'
            '</dict></plist>\n' % (bundle_id, EXE, MIN_MACOS[0], MIN_MACOS[1])).encode("utf-8")


# launch.sh is caller-independent (rev 2 addendum): nothing baked in. It finds gt_ui.py and a python3 at run time, so
# the bytes -- and the stale check that hashes them -- are the same whoever built the bundle. /usr/bin/python3 is used
# only when developer tools exist (on a Mac without them it is a stub that offers to install them).
LAUNCH_SH = (
    "#!/bin/sh\n"
    "# gt window: started from the Dock, Finder or Spotlight, the host runs this once. `gt_ui.py open` checks this\n"
    "# host's code signature before it hands over the console URL. Nothing here is baked in at build time.\n"
    "U=$(ls -d \"$HOME\"/.claude/plugins/cache/golden-thread-plugin/gt/*/scripts/gt_ui.py 2>/dev/null"
    " | sort -V | tail -1)\n"
    "[ -n \"$U\" ] || { echo \"gt is not installed here (no gt_ui.py in the plugin cache)\" >&2; exit 1; }\n"
    "P=$(sed -n 's/.*\"python\" *: *\"\\([^\"]*\\)\".*/\\1/p' \"$HOME/.claude/golden-thread/interpreter.json\""
    " 2>/dev/null | head -1)\n"
    "# Source the shell profile so proxy env vars (HTTP_PROXY, ANTHROPIC_AUTH_TOKEN ...) reach the server.\n"
    "[ -f \"$HOME/.zshrc\" ] && . \"$HOME/.zshrc\" 2>/dev/null\n"
    "for c in \"$P\" /opt/homebrew/bin/python3 /usr/local/bin/python3; do\n"
    "  [ -n \"$c\" ] && [ \"$c\" != /usr/bin/python3 ] && [ -x \"$c\" ] && { \"$c\" -B \"$U\" stop --if-idle 2>/dev/null; exec \"$c\" -B \"$U\" open; }\n"
    "done\n"
    "/usr/bin/xcode-select -p >/dev/null 2>&1"
    " && { /usr/bin/python3 -B \"$U\" stop --if-idle 2>/dev/null; exec /usr/bin/python3 -B \"$U\" open; }\n"
    "echo \"no python3 found to open the gt console\" >&2\n"
    "exit 1\n").encode("utf-8")


def jxa_wrapper():
    """The JXA bundle's executable: Apple's /bin/sh runs Apple's osascript on host.js, passing only the bundle
    path (in the wrapper NSBundle.mainBundle is /usr/bin) and the host's own flags."""
    return ('#!/bin/sh\nexec /usr/bin/osascript -l JavaScript "$(dirname "$0")/../Resources/host.js" '
            '"$(cd "$(dirname "$0")/../.." && pwd)" "$@"\n').encode("utf-8")


def bundle_files(bundle):
    """({relative path: sha256}, [problems]) walking with lstat: a symlink, a non-regular file, anything group- or
    other-writable or owned by someone else is a problem."""
    files, problems = {}, []
    uid = os.getuid() if hasattr(os, "getuid") else None
    root = str(bundle)
    for dirpath, dirnames, filenames in os.walk(root):
        for name in sorted(dirnames + filenames):
            p = os.path.join(dirpath, name)
            rel = os.path.relpath(p, root).replace(os.sep, "/")
            try:
                st = os.lstat(p)
            except OSError:
                problems.append("unreadable: " + rel)
                continue
            if stat.S_ISLNK(st.st_mode):
                problems.append("symlink: " + rel)
                if name in dirnames:
                    dirnames.remove(name)
                continue
            if st.st_mode & 0o022:
                problems.append("group/other-writable: " + rel)
            if uid is not None and st.st_uid != uid:
                problems.append("owned by another user: " + rel)
            if stat.S_ISDIR(st.st_mode):
                continue
            if not stat.S_ISREG(st.st_mode):
                problems.append("not a regular file: " + rel)
                continue
            try:
                files[rel] = sha256_bytes(read_nofollow(p))
            except OSError:
                problems.append("unreadable: " + rel)
    return files, sorted(problems)


def read_record(P):
    try:
        st = os.lstat(str(P.record))
        if not stat.S_ISREG(st.st_mode) or st.st_size > 65536:
            return None
        d = json.loads(read_nofollow(P.record).decode("utf-8"))
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def write_record(P, rec):
    P.bin.mkdir(parents=True, exist_ok=True)
    _write_private(P.record, (json.dumps(rec, indent=1, sort_keys=True) + "\n").encode("utf-8"))


RECORD_REL = "golden-thread/bin/gt.app.record.json"      # its name in D1's sealed record (relative to ~/.claude)


def sealed_record_sha(P):
    """The record's sha256 as D1 sealed it (integrity/integrity.json, or the 0.22 place), or None."""
    for p in (P.gt / "integrity" / "integrity.json", P.gt / "integrity.json"):
        try:
            d = json.loads(read_nofollow(p).decode("utf-8"))
        except (OSError, ValueError):
            continue
        sha = (d.get("files") or {}).get(RECORD_REL) if isinstance(d, dict) else None
        return sha if isinstance(sha, str) else None
    return None


def verify(P, bundle_id=BUNDLE_ID, arch=None, sources=None, sealed=False):
    """-> (state, detail, record). state: ok | stale | missing | mismatch. A mismatched bundle is never launched.
    stale = the shipped source, the hardware arch (Swift only) or launch.sh's bytes differ from what was built.
    sealed: the record must be byte for byte the one D1 sealed, so a binary and record rewritten together fail."""
    if not os.path.lexists(str(P.bundle)) and not os.path.lexists(str(P.record)):
        return "missing", "not built yet", None
    try:
        ensure_hostdir(P, create=False, missing_ok=True)      # a check reads: it never makes the folders
    except HostDirError as e:
        return "mismatch", str(e), None
    rec = read_record(P)
    if rec is None:
        return "mismatch", "the record is missing or unreadable", None
    if sealed:
        try:
            mine = sha256_bytes(read_nofollow(P.record))
        except OSError:
            mine = None
        if not mine or mine != sealed_record_sha(P):
            return "mismatch", "the record is not the one integrity sealed", None
    kind = rec.get("kind")
    if rec.get("schema") != SCHEMA or rec.get("bundle_id") != bundle_id or kind not in SOURCES:
        return "mismatch", "the record is not this host's (schema, id or kind)", rec
    if not isinstance(rec.get("cdhash"), str) or not HEX40.match(rec["cdhash"]) or not isinstance(rec.get("files"), dict):
        return "mismatch", "the record has no CDHash or file list", rec
    try:
        st = os.lstat(str(P.bundle))
    except OSError:
        return "mismatch", "the bundle is missing", rec
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        return "mismatch", "the bundle is not a plain folder", rec
    files, problems = bundle_files(P.bundle)
    if problems:
        return "mismatch", problems[0], rec
    want = rec["files"]
    extra, gone = sorted(set(files) - set(want)), sorted(set(want) - set(files))
    if extra or gone:
        return "mismatch", ("extra file: " + extra[0]) if extra else ("missing file: " + gone[0]), rec
    changed = sorted(k for k in files if files[k] != want[k])
    if changed:
        return "mismatch", "changed after it was built: " + changed[0], rec
    srcs = sources or {k: source_sha(k) for k in SOURCES}
    if rec.get("source_sha256") != srcs.get(kind):
        return "stale", "the shipped %s source changed" % kind, rec
    if kind == "swift" and arch and rec.get("arch") != arch:
        return "stale", "built for %s, this Mac is %s" % (rec.get("arch"), arch), rec
    if rec.get("launch_sh_sha256") != sha256_bytes(LAUNCH_SH):
        return "stale", "launch.sh changed", rec
    return "ok", "%s host built %s by %s" % (kind, rec.get("built_at", "?"), rec.get("built_by", "?")), rec


# ---------------------------------------------------------------------------------------------- integrity mode

def inside_install_holder(home=None):
    """Is this process the gt install, run by the live install holder (the only writer of sealed code)?"""
    P = Paths(home)
    try:
        import gt_integrity as GI
        return bool(GI.live_holder(str(P.home))[0])     # the public proof: nonce, txn lock held, pid an ancestor
    except Exception:                                   # noqa: BLE001
        return False


def sealed_mode(home=None):
    """Integrity active AND paranoid.seal_all (bin/ is sealed only then): build only at install."""
    P = Paths(home)
    try:
        import gt_integrity_gate as G
        if not G.active(str(P.gt)):
            return False
        import gt_integrity as GI
        return bool(GI.seal_all_on(str(P.home)))
    except Exception:                                   # noqa: BLE001  no integrity tools = open mode
        return False


# ---------------------------------------------------------------------------------------------- processes

def _parse_lsappinfo(text):
    """[(pid, bundle path)] from `lsappinfo list` / `lsappinfo info` in either format:
    `bundle path="..."` + `pid = N`, or `"LSBundlePath"="..."` + `"pid"=N`."""
    out = []
    for block in re.split(r"\n(?=\s*\d+\) |\S[^\n]*ASN:0x)", "\n" + text):
        pid = re.search(r'(?:\bpid = |"pid"\s*=\s*)(\d+)', block)
        path = re.search(r'(?:bundle path="|"LSBundlePath"\s*=\s*")([^"]*)"', block)
        if "exited-with-subordinates" in block:      # the window quit; macOS keeps the entry for its leftover children
            continue
        if pid and path:
            out.append((int(pid.group(1)), path.group(1)))
    return out


def _real(p):
    try:
        return os.path.realpath(str(p))
    except OSError:
        return str(p)


def instances(P, run=None):
    """Running processes whose bundle realpath IS bin/gt.app. An instance of our id at another path is ignored
    (never delivered to)."""
    r = (run or sysrun)([LSAPPINFO, "list"], timeout=20)
    if r.returncode != 0:
        return []
    want = _real(P.bundle)
    return sorted({pid for pid, path in _parse_lsappinfo(r.out) if _real(path) == want})


def pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def check_pid(pid, rec, run=None):
    """The hand-over guard: is this running process the code the record names? -> (ok, why)."""
    run = run or sysrun
    if rec.get("kind") == "jxa":
        # the JXA host's process is Apple's osascript (its CDHash is osascript's): require Apple's identity; the
        # bundle realpath was matched by instances(); host.js is covered by verify() and, sealed, by D1
        r = run([CODESIGN, "--verify", "-R=" + OSASCRIPT_REQ, str(pid)], timeout=30)
        if r.returncode == 0:
            return True, ""
        if r.returncode in NO_VERDICT_RC:
            return False, COULD_NOT_CHECK
        return False, "the JXA host is not Apple's osascript"
    r = run([CODESIGN, "-dvvv", str(pid)], timeout=30)
    if r.returncode in NO_VERDICT_RC:
        return False, COULD_NOT_CHECK
    m = re.search(r"^CDHash=([0-9a-f]{40})\s*$", r.err + "\n" + r.out, re.M)
    if not m:
        return False, "the running gt window has no readable code signature"
    if m.group(1) != rec.get("cdhash"):
        return False, "the running gt window is not the code that was built (CDHash differs)"
    return True, ""


def launch_argv(P, fresh=True):
    """Never -b, never -n: the path is fixed. A fresh launch passes only the non-secret --gt-launch flag (the host
    then waits for a URL file and never runs launch.sh). A HOME other than the login one (tests) is passed as
    CFFIXED_USER_HOME, which is what the host's NSHomeDirectory() reads."""
    argv = [OPEN, "-a", str(P.bundle)]
    if fresh:
        if _real(P.home) != _real(real_user_home()):
            argv += ["--env", "CFFIXED_USER_HOME=" + str(P.home)]
        argv += ["--args", "--gt-launch"]
    return argv


# ---------------------------------------------------------------------------------------------- the inbox

def sweep_inbox(P, now=None):
    now = time.time() if now is None else now
    n = 0
    try:
        names = os.listdir(str(P.inbox))
    except OSError:
        return 0
    for name in names:
        if not (URL_NAME.match(name) or name.startswith(".tmp-")):
            continue
        p = os.path.join(str(P.inbox), name)
        try:
            st = os.lstat(p)
            if now - st.st_mtime > INBOX_STALE:
                os.unlink(p)
                n += 1
        except OSError:
            pass
    return n


def write_url_file(P, url):
    """<32 hex>.url, mode 0600, in the 0700 inbox. Written under a temporary name (O_EXCL) and LINKED into place, so
    the host never sees a half-written file and an existing name is never overwritten. -> its path."""
    ensure_hostdir(P)
    sweep_inbox(P)
    tmp = os.path.join(str(P.inbox), ".tmp-" + secrets.token_hex(8))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
    try:
        os.write(fd, (url + "\n").encode("utf-8"))
    finally:
        os.close(fd)
    try:
        final = os.path.join(str(P.inbox), secrets.token_hex(16) + ".url")
        os.link(tmp, final)
    finally:
        os.unlink(tmp)
    return final


def wait_consumed(path, pid, sleep=time.sleep, clock=time.time, alive=pid_alive):
    """Poll every 50 ms; past 6 s keep waiting (up to 30 s) only while the pid lives. Decided by unlink():
    ENOENT = the host took it; unlink succeeded = it did not. -> (consumed, pid alive)."""
    start = clock()
    while True:
        try:
            os.lstat(path)
        except FileNotFoundError:
            break
        el = clock() - start
        if el >= MAX_WAIT or not alive(pid):
            break
        sleep(POLL)
    try:
        os.unlink(path)
        consumed = False
    except FileNotFoundError:
        consumed = True
    return consumed, alive(pid)


# ---------------------------------------------------------------------------------------------- build

class BuildFailed(Exception):
    pass


def _tail(r, n=1200):
    return (r.err + "\n" + r.out).strip()[-n:]


def compile_swift(tc, src_bytes, bdir, run=None, extra=None):
    """swiftc the hashed copy (written into the build dir as main.swift, so its top-level code is the entry point
    even when a test build adds a file) to <bdir>/gtconsole. -> the executable's path."""
    run = run or sysrun
    src = os.path.join(bdir, "main.swift")
    with open(src, "wb") as f:
        f.write(src_bytes)
    out = os.path.join(bdir, EXE)
    argv = [tc.swiftc, "-O", "-swift-version", "5", "-target", tc.target, "-sdk", tc.sdk,
            "-module-cache-path", os.path.join(bdir, "mc"), "-o", out, src] + list(extra or [])
    with ToolEnv() as env:
        r = run(argv, env=env, timeout=300)
    if r.returncode != 0 or not os.path.isfile(out):
        raise BuildFailed("swiftc failed (exit %d): %s" % (r.returncode, _tail(r, 400)))
    return out


def _window_module():
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    import gt_ui_window
    return gt_ui_window


def _write_icns(dest, work, run):
    if not _window_module()._write_icns(dest, work, run=lambda argv, **kw: _as_cp(run(argv, timeout=60))):
        raise BuildFailed("iconutil could not make the icon")


def _as_cp(r):
    class CP:
        returncode = r.returncode
    return CP()


def assemble(app, kind, payload, bundle_id, work, run=None):
    """Lay out gt.app with fixed modes (dirs 0755, files 0644, executables 0755). payload: the compiled
    executable's path (swift) or host.js's bytes (jxa)."""
    run = run or sysrun
    macos, res = os.path.join(app, "Contents", "MacOS"), os.path.join(app, "Contents", "Resources")
    for d in (app, os.path.join(app, "Contents"), macos, res):
        os.makedirs(d, exist_ok=True)
        os.chmod(d, 0o755)
    exe = os.path.join(macos, EXE)
    if kind == "swift":
        shutil.move(payload, exe)
    else:
        with open(exe, "wb") as f:
            f.write(jxa_wrapper())
        with open(os.path.join(res, "host.js"), "wb") as f:
            f.write(payload)
        os.chmod(os.path.join(res, "host.js"), 0o644)
    os.chmod(exe, 0o755)
    with open(os.path.join(app, "Contents", "Info.plist"), "wb") as f:
        f.write(info_plist(bundle_id))
    os.chmod(os.path.join(app, "Contents", "Info.plist"), 0o644)
    with open(os.path.join(res, "launch.sh"), "wb") as f:
        f.write(LAUNCH_SH)
    os.chmod(os.path.join(res, "launch.sh"), 0o755)
    _write_icns(os.path.join(res, "gt.icns"), work, run)
    os.chmod(os.path.join(res, "gt.icns"), 0o644)


def sign(app, run=None):
    """Bundle-level ad-hoc signature with the hardened runtime and no entitlements. -> CDHash (40 hex)."""
    run = run or sysrun
    r = run([CODESIGN, "-s", "-", "--force", "-o", "runtime", app], timeout=120)
    if r.returncode != 0:
        raise BuildFailed("codesign failed: " + _tail(r, 300))
    r = run([CODESIGN, "--verify", "--strict", app], timeout=120)
    if r.returncode != 0:
        raise BuildFailed("codesign --verify --strict failed: " + _tail(r, 300))
    r = run([CODESIGN, "-dvvv", app], timeout=120)
    m = re.search(r"^CDHash=([0-9a-f]{40})\s*$", r.err + "\n" + r.out, re.M)
    if not m:
        raise BuildFailed("no CDHash in the signature")
    return m.group(1)


def _renamex_swap(a, b):
    """renamex_np(a, b, RENAME_SWAP) through ctypes: the bundle folder (and a Keep in Dock tile) survives."""
    import ctypes
    import ctypes.util
    libc = ctypes.CDLL(ctypes.util.find_library("c") or None, use_errno=True)
    f = libc.renamex_np
    f.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
    f.restype = ctypes.c_int
    if f(os.fsencode(a), os.fsencode(b), 0x2) != 0:
        e = ctypes.get_errno()
        raise OSError(e, os.strerror(e), a)


def replace_bundle(P, new_app, swap=None):
    """First build: rename into place. Later builds: swap Contents in place (the bundle folder's inode survives);
    anything else at the bundle's top level is removed. The caller holds the lock and has checked no instance runs."""
    swap = swap or _renamex_swap
    P.bin.mkdir(parents=True, exist_ok=True)
    b = str(P.bundle)
    if os.path.lexists(b) and (os.path.islink(b) or not os.path.isdir(b)):
        os.unlink(b)
    if not os.path.lexists(b):
        os.rename(new_app, b)
        return
    for name in os.listdir(b):
        if name != "Contents":
            p = os.path.join(b, name)
            shutil.rmtree(p) if os.path.isdir(p) and not os.path.islink(p) else os.unlink(p)
    old = os.path.join(b, "Contents")
    new = os.path.join(new_app, "Contents")
    if os.path.lexists(old):
        try:
            swap(new, old)
        except OSError:
            aside = os.path.join(new_app, "Contents.old")
            os.rename(old, aside)
            os.rename(new, old)
    else:
        os.rename(new, old)
    shutil.rmtree(new_app, ignore_errors=True)
    os.chmod(b, 0o755)


def _sweep_builds(P, now=None):
    now = time.time() if now is None else now
    try:
        names = os.listdir(str(P.host))
    except OSError:
        return
    for name in names:
        if name.startswith(".build-") and name.endswith(".noindex"):
            p = os.path.join(str(P.host), name)
            try:
                if now - os.lstat(p).st_mtime > BUILD_STALE:
                    shutil.rmtree(p, ignore_errors=True)
            except OSError:
                pass


def _utc(now):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))


def build(P, kind, tc=None, by="first-use", run=None, bundle_id=BUNDLE_ID, now=None, arch=None, swap=None,
          ls_clean=True):
    """Build kind (swift | jxa) into a fresh .noindex build dir, sign it, replace bin/gt.app, write the record and
    tidy LaunchServices. The caller holds the lock. -> (ok, note). A failed build keeps the old bundle."""
    run = run or sysrun
    now = time.time() if now is None else now
    if kind == "swift" and not tc:
        return False, "no Swift toolchain: %s" % getattr(tc, "reason", "not probed")
    if instances(P, run):
        return False, NOTE_RUNNING
    ensure_hostdir(P)
    _sweep_builds(P, now)
    old_state, _d, old_rec = verify(P, bundle_id, arch)
    bdir = tempfile.mkdtemp(prefix=".build-", suffix=".noindex", dir=str(P.host))
    os.chmod(bdir, 0o700)
    try:
        src = read_nofollow(SOURCES[kind])
        src_sha = sha256_bytes(src)
        app = os.path.join(bdir, "gt.app")
        if kind == "swift":
            payload = compile_swift(tc, src, bdir, run)
            arch = tc.arch
        else:
            payload = src
            arch = arch or current_arch(run)
        assemble(app, kind, payload, bundle_id, bdir, run)
        cdhash = sign(app, run)
        files, problems = bundle_files(app)
        if problems:
            raise BuildFailed("the built bundle is not clean: " + problems[0])
        previous = None
        exe_rel = "Contents/MacOS/" + EXE
        if (old_state == "mismatch" and old_rec and old_rec.get("kind") == kind == "swift"
                and old_rec.get("source_sha256") == src_sha and old_rec.get("arch") == arch
                and (old_rec.get("toolchain") or {}).get("version") == tc.version):
            same = (old_rec.get("files") or {}).get(exe_rel) == files.get(exe_rel)
            previous = "changed-after-build" if same else "toolchain-not-reproducible"
        if instances(P, run):
            return False, NOTE_RACED
        replace_bundle(P, app, swap)
        rec = {"schema": SCHEMA, "kind": kind, "bundle_id": bundle_id, "arch": arch, "source": SOURCE_NAMES[kind],
               "source_sha256": src_sha, "launch_sh_sha256": sha256_bytes(LAUNCH_SH), "gt_version": gt_version(),
               "cdhash": cdhash, "files": files, "built_at": _utc(now), "built_by": by, "previous": previous,
               "toolchain": ({"swiftc": tc.swiftc, "version": tc.version, "target": tc.target,
                              "sdk": os.path.basename(tc.sdk)} if kind == "swift" else None)}
        write_record(P, rec)
    except BuildFailed as e:
        return False, str(e)
    except OSError as e:
        return False, "the build could not write its files (%s)" % (e.strerror or type(e).__name__)
    finally:
        shutil.rmtree(bdir, ignore_errors=True)
    if ls_clean:
        ls_hygiene(P, bundle_id, run)
    note = "built the %s gt window" % kind
    if previous == "changed-after-build":
        note = "the gt window binary was changed after it was built; rebuilt"
    elif previous == "toolchain-not-reproducible":
        note = "rebuilt the gt window (this toolchain does not rebuild byte for byte)"
    return True, note


# ---------------------------------------------------------------------------------------------- LaunchServices

def ls_records(dump, bundle_id, user_home=None):
    """Paths registered under exactly bundle_id, from `lsregister -dump` (both `path: ~/... (0x..)` and absolute)."""
    user_home = user_home or real_user_home()
    out = []
    for block in re.split(r"\n-{20,}\n", dump):
        ident = re.search(r"^identifier:\s+(\S+)\s*$", block, re.M)
        if not ident or ident.group(1) != bundle_id:
            continue
        m = re.search(r"^path:\s+(.+?)(?:\s+\(0x[0-9a-fA-F]+\))?\s*$", block, re.M)
        if not m:
            continue
        p = m.group(1)
        if p == "~" or p.startswith("~/"):
            p = user_home + p[1:]
        out.append(p)
    return out


def refresh_registration(P, app, run=None):
    """`lsregister -f <app>`: LaunchServices re-reads the app's Info.plist. LaunchServices belongs to the login user:
    a HOME other than the login one (a test or sandbox) never touches it. -> True when it was refreshed."""
    if _real(P.home) != _real(real_user_home()):
        return False
    return (run or sysrun)([LSREGISTER, "-f", str(app)], timeout=60).returncode == 0


def ls_hygiene(P, bundle_id=BUNDLE_ID, run=None, user_home=None):
    """Unregister every record of OUR id whose realpath is not bin/gt.app. Other ids are untouched; nothing is
    deleted. LaunchServices belongs to the login user: a HOME other than the login one (a test or sandbox) never
    touches the production id's records. -> the paths unregistered."""
    run = run or sysrun
    if bundle_id == BUNDLE_ID and _real(P.home) != _real(real_user_home()):
        return []
    r = run([LSREGISTER, "-dump"], timeout=180)
    if r.returncode != 0:
        return []
    want = _real(P.bundle)
    gone = []
    for p in ls_records(r.out, bundle_id, user_home):
        if _real(p) != want and p not in gone:
            run([LSREGISTER, "-u", p], timeout=60)
            gone.append(p)
    return gone


# ---------------------------------------------------------------------------------------------- deciding

def decide(platform, macos, ui_window, sealed, jxa_enabled, host, instance, unmarked, buildable, notes=None):
    """The plan, pure. host = {"state": ok|stale|missing|mismatch, "kind": swift|jxa|None}; instance = a host runs
    at bin/gt.app; unmarked(tier) and buildable(tier) are callables (lazy: the Swift probe runs only when asked).
    -> [(tier, action)] with action in launch | build | rebuild | deliver | None (chrome, browser)."""
    notes = notes if notes is not None else []
    tail = [("chrome", None), ("browser", None)]
    if ui_window == "browser":
        return [("browser", None)]
    if ui_window == "chrome" or platform != "darwin" or _vtuple(macos) < MIN_MACOS:
        return tail
    state, kind = host.get("state"), host.get("kind")
    if instance:
        if state in ("ok", "stale") and unmarked(kind):
            return [(kind, "deliver")] + tail
        if state == "mismatch":
            notes.append("the running gt window does not match its record: Chrome this time")
        return tail
    plan = []
    for k in ("swift", "jxa") if jxa_enabled else ("swift",):
        if not unmarked(k):
            continue
        if kind == k and state == "ok":
            plan.append((k, "launch"))
        elif kind == k and state == "stale":
            if not sealed and buildable(k):
                plan.append((k, "build"))
            elif sealed:
                plan.append((k, "launch"))
                notes.append("the gt window is older than this gt: reinstall to update it")
            else:                                       # open mode, cannot be rebuilt here (no tools, licence lapsed)
                plan.append((k, "launch"))
                notes.append("the gt window is older than this gt and cannot be rebuilt here")
        elif state == "mismatch":
            if sealed:
                notes.append("the sealed gt window changed (integrity reports it)")
            elif buildable(k):
                plan.append((k, "rebuild"))
        elif not sealed and buildable(k):
            plan.append((k, "build"))
        elif sealed and state == "missing" and k == "swift":
            notes.append("run the gt install (gt_integrity.py upgrade <tree>) to build the gt window")
    return plan + tail


# ---------------------------------------------------------------------------------------------- opening

def _launch(P, rec, url, run, sleep, clock, fresh, pid=None, kill=os.kill, alive=pid_alive):
    """-> (ok, note, mark reason or None)."""
    if fresh:
        before = set(instances(P, run))
        r = run(launch_argv(P, fresh=True), timeout=60)
        if r.returncode != 0:
            why = "open could not start the gt window (exit %d)" % r.returncode
            return False, why, why
        start = clock()
        pid = None
        while clock() - start < START_WAIT:
            new = [p for p in instances(P, run) if p not in before]
            if new:
                pid = new[0]
                break
            sleep(POLL)
        if pid is None:
            why = "the gt window did not start"
            return False, why, why
    ok, why = check_pid(pid, rec, run)
    if fresh and not ok and rec.get("kind") == "jxa":
        # the new pid is Apple's /bin/sh (codesign Identifier com.apple.bash) until it execs osascript, a fraction of
        # a second later: poll for the identity, while the process lives, for START_WAIT. A Swift host is its own
        # binary from the first instant, so its CDHash is checked once.
        end = clock() + START_WAIT
        while not ok and alive(pid) and clock() < end:
            sleep(POLL)
            ok, why = check_pid(pid, rec, run)
    if not ok:
        if why == COULD_NOT_CHECK:
            # no verdict: no mark, no URL; stop only a window this call started itself
            if fresh:
                try:
                    kill(pid, signal.SIGTERM)
                except OSError:
                    pass
            return False, COULD_NOT_CHECK, None
        try:
            kill(pid, signal.SIGTERM)
        except OSError:
            pass
        return False, why, why
    path = write_url_file(P, url)
    if not fresh:
        run(launch_argv(P, fresh=False), timeout=30)          # bring the running host to the front
    consumed, still = wait_consumed(path, pid, sleep, clock, alive)
    if consumed:
        return True, "opened in the gt window", None
    if not still:
        why = "the gt window quit before it took the URL"
        return False, why, why
    return False, "the gt window did not take the URL in time", None


def open_native(url, home=None, platform=None, run=None, sleep=time.sleep, clock=time.time, ui_window=None,
                bundle_id=BUNDLE_ID, sealed=None, kill=os.kill, alive=pid_alive):
    """Try the native tiers for `url`. -> (True, note) when a gt window took it, else (False, why) and the caller
    goes on to the Chrome window. Never raises, never prompts."""
    platform = platform or sys.platform
    if platform != "darwin":
        return False, ""
    try:
        return _open_native(url, Paths(home), platform, run or sysrun, sleep, clock, ui_window, bundle_id, sealed,
                            kill, alive)
    except HostDirError as e:
        return False, "gt window unavailable: %s" % e
    except Exception as e:                              # noqa: BLE001  the console must always open somewhere
        return False, "gt window unavailable (%s)" % type(e).__name__


def _plan_inputs(P, run, now, bundle_id, sealed):
    macos = macos_version(run)
    arch = current_arch(run)
    state, detail, rec = verify(P, bundle_id, arch, sealed=sealed)
    marks = read_marks(P, now)
    cache = {}

    def toolchain():
        if "tc" not in cache:
            cache["tc"] = probe(run, macos=macos)
        return cache["tc"]

    def key(k):
        if k == "swift":
            if state == "ok" and rec and rec.get("kind") == "swift":
                return mark_key(rec.get("source_sha256"), macos, (rec.get("toolchain") or {}).get("version"), arch)
            tc = toolchain()
            return mark_key(source_sha("swift"), macos, tc.version if tc else None, arch)
        return mark_key(source_sha("jxa"), macos, None, arch)

    return {"macos": macos, "arch": arch, "state": state, "detail": detail, "rec": rec, "marks": marks,
            "toolchain": toolchain, "key": key,
            "unmarked": lambda k: not is_marked(marks, k, key(k), now),
            "buildable": lambda k: (not sealed) and (k == "jxa" or bool(toolchain())) and source_sha(k) is not None}


def _open_native(url, P, platform, run, sleep, clock, ui_window, bundle_id, sealed, kill, alive):
    if ui_window is None:
        ui_window = _window_module().read_settings(P.home)[0]
    if ui_window != "app":
        return False, ""
    sealed = sealed_mode(P.home) if sealed is None else sealed
    notes = []
    with Lock(P, sleep=sleep, clock=clock) as got:
        if not got:
            return False, "the gt window is busy (another launch holds its lock)"
        now = clock()
        x = _plan_inputs(P, run, now, bundle_id, sealed)
        pids = instances(P, run)
        plan = decide(platform, x["macos"], ui_window, sealed, JXA_ENABLED, {"state": x["state"],
                      "kind": (x["rec"] or {}).get("kind") if x["state"] in ("ok", "stale") else None},
                      bool(pids), x["unmarked"], x["buildable"], notes)
        if x["state"] == "mismatch" and not pids:
            notes.append("the gt window did not match its record (%s)" % x["detail"])
        for tier, action in plan:
            if tier not in ("swift", "jxa"):
                break
            rec = x["rec"]
            if action in ("build", "rebuild"):
                ok, note = build(P, tier, x["toolchain"]() if tier == "swift" else None, "first-use", run,
                                 bundle_id, now=now, arch=x["arch"])
                if not ok and note in (NOTE_RUNNING, NOTE_RACED):
                    notes.append(note)                      # a host still runs: not a build failure, no mark
                    continue
                if not ok:
                    write_mark(P, tier, x["key"](tier), "build failed: " + note, now)
                    notes.append(note)
                    continue
                if note.startswith("the gt window binary was changed"):
                    notes.append(note)
                state, detail, rec = verify(P, bundle_id, x["arch"], sealed=sealed)
                if state not in ("ok",):
                    notes.append("the new gt window did not verify (%s)" % detail)
                    continue
                x["rec"], x["state"] = rec, state
            ok, note, mark = _launch(P, rec, url, run, sleep, clock, action != "deliver",
                                     pids[0] if action == "deliver" else None, kill, alive)
            if ok:
                return True, "; ".join(notes + [note])
            notes.append(note)
    return False, "gt window unavailable: " + ("; ".join(notes) if notes else "no native host here")


# ---------------------------------------------------------------------------------------------- install, check

def install_build(home=None, run=None, out=print, bundle_id=BUNDLE_ID, now=None, app_icon=None):
    """`gt_ui_host.py build --by install`: build (or keep) the native host, and create the Mac launcher (the app icon in
    ~/Applications) or rebuild an existing one in place. `app_icon` is the person's answer to the install question:
    yes (the app in ~/Applications and a link on the Desktop), applications (the app only). One line; always exit 0 -- the install never fails over the window."""
    if sys.platform != "darwin":
        return 0
    if os.environ.get("GT_TEST_SANDBOX") and not os.environ.get("GT_UI_HOST_TEST_BUILD"):
        out("gt window: not built (test sandbox)")
        return 0
    run = run or sysrun
    P = Paths(home)
    now = time.time() if now is None else now
    line = None
    if sealed_mode(P.home) and not inside_install_holder(P.home):
        out("gt window: not built here (sealed: only the gt install builds it -- gt_integrity.py upgrade <tree>)")
        return 0
    try:
        with Lock(P) as got:
            if not got:
                line = "gt window: not built (another build holds the lock)"
            else:
                line = _install_build(P, run, bundle_id, now)
    except HostDirError as e:
        line = "gt window: not built (%s)" % e
    except Exception as e:                              # noqa: BLE001
        line = "gt window: not built (%s)" % type(e).__name__
    out(line)
    try:
        gt_ui_window = _window_module()
        lp = gt_ui_window.launcher_path(P.home, "darwin")
        existed = lp.exists()          # 0.23.0: with the person's yes the install creates the app icon in ~/Applications
        p, note = gt_ui_window.make_launcher(P.home, "darwin", allow_sealed=True)
        if not p:
            out("Console launcher: %s" % note)
        else:
            # LaunchServices caches the launcher's Info.plist (LSUIElement), so an existing launcher keeps its
            # Dock icon until it is told: -f re-reads it, and a new one is registered the same way. Only for the
            # login user's own registry.
            told = refresh_registration(P, lp, run)
            out("Console launcher: %s%s" % ("rebuilt in place" if existed else "created in %s" % lp.parent,
                                            " (one gt icon in the Dock)" if told and existed else ""))
            if app_icon != "applications" and (not existed or app_icon == "yes"):
                out("Desktop link: %s" % desktop_link(P.home, lp))
    except Exception as e:                              # noqa: BLE001
        out("Console launcher: not rebuilt (%s)" % type(e).__name__)
    return 0


def desktop_link(home, launcher):
    """A link on the Desktop to the launcher (a symbolic link, so it opens the app and moves with nothing). -> one plain
    sentence. Never replaces anything already there; a Desktop the process may not write (macOS privacy) is said, not fatal."""
    d = Path(home) / "Desktop"
    link = d / Path(launcher).name
    try:
        if not d.is_dir():
            return "not made (no Desktop folder)"
        if link.is_symlink():
            return "already there" if os.readlink(str(link)) == str(launcher) else \
                "not made (a different link of that name is on the Desktop)"
        if link.exists():
            return "not made (something named %s is already on the Desktop)" % link.name
        os.symlink(str(launcher), str(link))
        return "made on the Desktop (%s)" % link.name
    except OSError as e:
        return "not made (%s)" % type(e).__name__


def _install_build(P, run, bundle_id, now):
    x = _plan_inputs(P, run, now, bundle_id, sealed=False)
    rec, state = x["rec"], x["state"]
    if instances(P, run):
        return ("gt window: running, so not replaced now; it is rebuilt after it quits"
                + (" (sealed: at the next install)" if sealed_mode(P.home) else ""))
    tc = x["toolchain"]() if not (state == "ok" and rec and rec.get("kind") == "swift") else True
    want = []
    if tc and x["unmarked"]("swift"):
        want.append("swift")
    if JXA_ENABLED and x["unmarked"]("jxa"):
        want.append("jxa")
    if not want:
        return "gt window: not built (%s); the console uses the Chrome window" % (
            tc.reason if not tc else "every native tier is marked; gt_ui_window.py check")
    if state == "ok" and rec and rec.get("kind") == want[0]:
        return "gt window → %s (%s host, unchanged)" % (P.bundle, rec.get("kind"))
    why = []
    for k in want:
        ok, note = build(P, k, x["toolchain"]() if k == "swift" else None, "install", run, bundle_id, now=now,
                         arch=x["arch"])
        if not ok and note in (NOTE_RUNNING, NOTE_RACED):
            return "gt window: running, so not replaced now; it is rebuilt after it quits"
        if ok:
            extra = "" if k == "swift" else " (no Swift toolchain: %s)" % getattr(x["toolchain"](), "reason", "?")
            return "gt window → %s (%s host, built here, ad-hoc signed)%s" % (P.bundle, k, extra)
        write_mark(P, k, x["key"](k), "build failed: " + note, now)
        why.append("%s: %s" % (k, note))
    return "gt window: not built (%s); the console uses the Chrome window" % "; ".join(why)


def status(home=None, run=None, bundle_id=BUNDLE_ID, now=None, do_probe=True):
    """Lines for `gt_ui_window.py check`: mode, host state, toolchain, marks and the plan."""
    run = run or sysrun
    P = Paths(home)
    now = time.time() if now is None else now
    if sys.platform != "darwin":
        return ["native gt window: macOS only (this machine uses the Chrome window)"]
    sealed = sealed_mode(P.home)
    x = _plan_inputs(P, run, now, bundle_id, sealed)
    lines = ["native gt window: %s mode; host %s (%s)" % ("sealed" if sealed else "open", x["state"], x["detail"])]
    if do_probe:
        tc = x["toolchain"]()
        lines.append("  toolchain: %s" % (("%s (%s)" % (tc.version, tc.layout)) if tc else
                                          "unavailable: %s%s" % (tc.reason, (" -- fix: " + tc.fix) if tc.fix else "")))
    if x["marks"]:
        for tier, m in sorted(x["marks"].items()):
            left = _clears_in(mark_ttl(m) - (now - m["at"]))
            current = m["key"] == x["key"](tier)
            lines.append("  marked %s: %s (%s; clears in %s or when the toolchain, macOS or source changes)"
                         % (tier, m["reason"], "applies now" if current else "void: something changed", left))
        lines.append("  clear the marks: gt_ui_window.py check --reset")
    else:
        lines.append("  marks: none")
    pids = instances(P, run)
    try:
        win = _window_module().read_settings(P.home)[0]
    except Exception:                                   # noqa: BLE001
        win = "app"
    notes = []
    plan = decide("darwin", x["macos"], win, sealed, JXA_ENABLED,
                  {"state": x["state"], "kind": (x["rec"] or {}).get("kind") if x["state"] in ("ok", "stale") else None},
                  bool(pids), x["unmarked"], x["buildable"] if do_probe else (lambda k: k == "jxa" and not sealed),
                  notes)
    lines.append("  plan: " + " -> ".join(t if not a else "%s (%s)" % (t, a) for t, a in plan))
    for n in notes:
        lines.append("  note: " + n)
    return lines


def repro(home=None, run=None, out=print):
    """`check --repro`: build the Swift host twice from the same source and compare the executables."""
    run = run or sysrun
    tc = probe(run)
    if not tc:
        out("reproducibility: cannot build here (%s)" % tc.reason)
        return 1
    src = read_nofollow(SOURCES["swift"])
    shas = []
    for _ in range(2):
        d = tempfile.mkdtemp(prefix=".gt-repro-", suffix=".noindex")
        try:
            shas.append(sha256_bytes(read_nofollow(compile_swift(tc, src, d, run))))
        except BuildFailed as e:
            out("reproducibility: the build failed (%s)" % e)
            return 1
        finally:
            shutil.rmtree(d, ignore_errors=True)
    same = shas[0] == shas[1]
    out("reproducibility: %s (%s, %s)" % ("identical builds" if same else "builds DIFFER", tc.version, tc.arch))
    return 0 if same else 1


def main(argv=None):
    a = list(sys.argv[1:] if argv is None else argv)
    cmd = a[0] if a else "status"
    if cmd == "build":
        by = a[a.index("--by") + 1] if "--by" in a and a.index("--by") + 1 < len(a) else "install"
        if by != "install":
            print("usage: gt_ui_host.py build --by install [--app-icon yes|applications|no]", file=sys.stderr)
            return 2
        icon = a[a.index("--app-icon") + 1] if "--app-icon" in a and a.index("--app-icon") + 1 < len(a) else None
        return install_build(app_icon=icon if icon in ("yes", "applications", "no") else None)
    if cmd == "status":
        print("\n".join(status()))
        return 0
    if cmd == "reset":
        print("marks cleared" if clear_marks(Paths()) else "no marks")
        return 0
    if cmd == "repro":
        return repro()
    print("usage: gt_ui_host.py [status | build --by install | reset | repro]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
