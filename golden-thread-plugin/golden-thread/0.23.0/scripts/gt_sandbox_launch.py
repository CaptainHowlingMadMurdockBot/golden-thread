#!/usr/bin/env python3
"""gt_sandbox_launch.py -- the one launcher for code that must not touch what it should not (0.22.0).

    run(argv, stdin=b"", timeout=10.0, read_paths=(), max_out=1048576, backend=None,
        write_paths=(), env=None, shell=False, cwd=None) -> dict

Starts `argv` with an EMPTY environment, `stdin` on its input, its output capped and a time limit,
and returns {rc, out, err, backend, isolated, timed_out, truncated}. It never raises.

BACKENDS, tried in this order, and the result always says which one ran:

  seatbelt  macOS `sandbox-exec` with a deny-by-default profile. MEASURED 2026-10-18 (Darwin 25.6.0):
            no writes, no network, no reads of the home folder, no view of other processes' command
            lines (the kern.proc sysctls are denied -- fencing only files and network left 652 of 991
            readable), and no Mach service lookups (the keychain daemon is refused). `sandbox-exec` is
            deprecated, so when it cannot apply a profile (a nested sandbox refuses it) the run falls
            back to `none` and says so.
  bwrap     Linux `bwrap` (bubblewrap) in new user, network, pid, ipc and uts namespaces: the whole file
            system read-only, the home folder (and /home, /root) replaced by an empty read-only tmpfs, a
            private /proc that shows only the child (the 2026-09-15 process-listing finding), no network,
            an empty environment. Offered only when `bwrap` exists AND a self-test shows this kernel lets
            it build those namespaces (many containers and hardened hosts refuse); otherwise `none`.
  appcontainer  Windows: the child runs in an AppContainer (no capabilities, so no network and no
            access to the user's files or any folder not shared with all packages) inside a Job Object
            (kill on close, one process, 512 MB). MEASURED 2026-10-19 (Windows 11 22621): writes, the
            home folder, the network and child processes are refused; the environment is SYSTEMROOT
            and LOCALAPPDATA only (Windows will not start an AppContainer without LOCALAPPDATA, a
            path and no secret). The container cannot read the user's folders, so a read path under
            the profile is COPIED (its top-level .py files) to a staging folder that only the container's
            identity may read, and the command line is rewritten to it; the user's own files are never
            re-permissioned. The interpreter must sit where an AppContainer can read it (Program Files,
            not a per-user install): a self-test decides, and a failure means `none`. NOT measured: whether
            native code in the container could read other processes' command lines (Python's ctypes will
            not load there, and tasklist and PowerShell do not start; wmic printed nothing).
  none      the command runs in a clean environment and nothing more. isolated=False.

WRITE MODE (agent farming). `write_paths` are then the ONLY writable places (a workspace and a temp dir); in
this mode the seatbelt profile also hides the other temp areas (/private/var/folders, /private/tmp, /Volumes)
and bwrap hides /tmp and /var/tmp, so a sibling folder cannot be read either. `env` is merged onto a minimal
safe base (PATH, LANG; KNOWN LINUX LIMIT: under bwrap a walled run can chmod its own write root, which locks it out of its
own workspace and nothing else; removing or moving the root is refused, and seatbelt denies the chmod; on macOS a fixed PATH with the real developer tools ahead of Apple's /usr/bin shims, and
GIT_CONFIG_NOSYSTEM=1); `shell=True` runs argv[0] as a command line through /bin/sh INSIDE the sandbox; `cwd`
is the working folder. In write mode this module never falls back to an unsandboxed run: when the backend is
`none`, was refused, or cannot honour write_paths (appcontainer: not implemented), the command is NOT run and
the result says isolated=False with a `reason`. Without those four arguments the behaviour is unchanged.

Nothing requires Docker. A caller that needs isolation checks `isolated`; this module never claims it
when it is not there. See research/3rdparty-ideas/isolation-backends.md for the measurements.

The profile reads: everything except the home folder, plus the interpreter and `read_paths`. It writes
nothing. In write mode the seatbelt profile instead reads NOTHING by default and opens only READ_ALLOW (the system
libraries and tools, measured), the interpreter, `read_paths` and the write paths, and the command tree is capped:
RLIMIT_NPROC (the user's process count now + 256, floor 512), RLIMIT_CPU (timeout + 10 s) and RLIMIT_FSIZE (1 GB). Output is capped WHILE it is read (POSIX; on Windows after the run): an unbounded writer costs no memory past
about twice the cap, and is stopped by `timeout`. A limit that cannot be set fails the launch (0.23.0 D7).

D7 (0.23.0) keyword-only options, all off by default (see CONFINED_ONLY and CODETEST_ONLY): gt_confined's box label
(`box_tag`), same-sandbox signals, the narrow shared-memory rule, an absolute process cap, the result channel fd
(`pass_fds`) and the confined stop order; the codetest engine session's `network` and `engine_session`. This launcher is
NOT the only door: gt_confined is the door for code the owner did not type, and the direct callers listed in
gt_confined's docstring keep the plain profile.
"""
import glob
import ntpath
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time

SANDBOX_EXEC = "/usr/bin/sandbox-exec"


# WRITE MODE reads (macOS). Write mode is deny-by-default for reads too: a sandboxed command could otherwise read
# /Library, /opt, /private/etc or /usr/local/etc. Only what an interpreter, the shell and the usual tools need is
# re-allowed, each entry MEASURED on Darwin 25.6.0 by running `python3 -m unittest`, a shell battery (ls, cat, grep,
# sed, awk, find, perl) and git inside the profile and removing entries until something broke. System-owned files only:
# nothing here holds a user's data, configuration or credentials. /etc, /Library (apart from the two below), /opt/homebrew/etc
# and /usr/local/etc stay unreadable.
READ_ALLOW = (
    ("/usr/lib", "shared libraries and the dyld cache fallback every program is linked against"),
    ("/System/Library", "system frameworks and the dyld shared cache: perl and awk fail without it"),
    ("/System/Cryptexes", "on macOS 13+ part of the system libraries live in the OS cryptex"),
    ("/System/Volumes/Preboot/Cryptexes", "the same cryptex under its other name"),
    ("/private/var/db/dyld", "the dyld shared cache on macOS 11+"),
    ("/usr/share", "locale, terminfo and zoneinfo data; perl and awk fail without it"),
    ("/usr/bin", "system tools; a #! script in here is read by its interpreter"),
    ("/bin", "sh and the basic tools"),
    ("/usr/sbin", "system tools"),
    ("/sbin", "system tools"),
    ("/usr/libexec", "helpers the system tools run"),
    ("/private/var/select", "/bin/sh reads its default-shell selection here; without it every command prints an error"),
    ("/Library/Developer/CommandLineTools", "the real git, its exec-path and its system gitconfig (the /usr/bin/git shim "
                                            "needs a Mach service this profile refuses, so the real binary is used)"),
    ("/Library/Apple/usr/libexec/oah", "Rosetta: an Intel interpreter (python3 from an Intel Homebrew) cannot start on Apple silicon without it"),
)
# Homebrew keeps an interpreter's libraries (sqlite, openssl, the Python framework) under these prefixes, reached through
# links. Only the library-bearing folders are allowed, never etc, var or share, where site configuration lives.
READ_ALLOW_BREW_PREFIXES = ("/opt/homebrew", "/usr/local")
READ_ALLOW_BREW_DIRS = ("Cellar", "opt", "lib", "Frameworks")
# Nothing under /dev is readable except these (a terminal is not among them).
READ_ALLOW_DEV = ("/dev/null", "/dev/zero", "/dev/random", "/dev/urandom", "/dev/dtracehelper")


def _read_allow_paths():
    out = [p for p, _why in READ_ALLOW if os.path.exists(p)]
    for base in READ_ALLOW_BREW_PREFIXES:
        out += [os.path.join(base, d) for d in READ_ALLOW_BREW_DIRS if os.path.isdir(os.path.join(base, d))]
    out += [os.path.join(d, "Contents", "Developer") for d in sorted(glob.glob("/Applications/Xcode*.app"))
            if os.path.isdir(os.path.join(d, "Contents", "Developer"))]
    return out


def _sb(p):
    return '(subpath "%s")' % os.path.realpath(p).replace('"', '')


def _homes():
    """The home folders to hide: the realpaths of $HOME and of the account's home in the password database, without
    empty values or duplicates. The password-database home counts only when it exists, is not "/" and is owned by this
    user (a service account whose home is /, /usr/sbin or /bin must not deny "/" or hide a system folder). Never raises:
    inside a sandbox `pwd` may report "uid not found", and then $HOME alone is used. Not used by _drop_home_paths: that
    would drop a home venv interpreter's own tree when HOME is a temp folder (the 2026-11-09 breakage)."""
    out = []
    h = os.path.expanduser("~")
    if h and h != "~":
        out.append(os.path.realpath(h))
    try:
        import pwd
        d = pwd.getpwuid(os.getuid()).pw_dir
        real = os.path.realpath(d) if d else ""
        if real and real != "/" and os.path.isdir(real) and os.stat(real).st_uid == os.getuid() and real not in out:
            out.append(real)
    except (ImportError, KeyError, OSError):
        pass
    return out


_DATA_VOLUME = "/System/Volumes/Data"


def _canon(p):
    """realpath, then on macOS the /System/Volumes/Data alias of a folder is read as the folder itself (the bare alias
    is "/"; /System/Volumes/DataX is another folder)."""
    p = os.path.realpath(p)
    if sys.platform == "darwin" and (p == _DATA_VOLUME or p.startswith(_DATA_VOLUME + "/")):
        p = p[len(_DATA_VOLUME):] or "/"
    return p


SIGNAL_RULES = {"self": "(allow signal (target self))",
                "same-sandbox": "(allow signal (target same-sandbox))"}
SHM_RULES = {"all": "(allow ipc-posix-shm*)",
             # D7: read-only, and only the notification page every process maps; multiprocessing.shared_memory fails
             "narrow": '(allow ipc-posix-shm-read-data ipc-posix-shm-read-metadata '
                       '(ipc-posix-name "apple.shm.notification_center"))'}
BOX_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
NETWORK_HOSTS = ("localhost", "*")            # SBPL takes localhost:N or *:N, never a specific IP (measured 2026-11-22)


def _sbq(p):
    """A realpath quoted for SBPL; a path holding a quote or a newline is refused (it could close the string)."""
    real = os.path.realpath(p)
    if '"' in real or "\n" in real or "\\" in real:
        raise ValueError("path not usable in a sandbox profile")
    return real


def _check_box_tag(box_tag):
    """box_tag = (TAGDIR, box_id): an absolute, existing, real (not linked) folder and a plain id. -> (tagdir, tag)."""
    tagdir, box_id = box_tag
    if not isinstance(tagdir, str) or not os.path.isabs(tagdir) or os.path.realpath(tagdir) != tagdir \
            or not os.path.isdir(tagdir) or os.path.islink(tagdir):
        raise ValueError("box_tag folder must be an existing absolute real folder")
    if not isinstance(box_id, str) or not BOX_ID_RE.fullmatch(box_id) or box_id == "ctl":
        raise ValueError("box_tag id is not a plain id")
    return _sbq(tagdir), os.path.join(_sbq(tagdir), box_id)


def _check_network(network):
    """network = {"port": N, "host": "localhost" | "*"} (the codetest engine session only). -> (host, port)."""
    if not isinstance(network, dict) or set(network) != {"port", "host"}:
        raise ValueError('network must be {"port": N, "host": "localhost" | "*"}')
    port, host = network["port"], network["host"]
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535 or host not in NETWORK_HOSTS:
        raise ValueError('network must be {"port": N, "host": "localhost" | "*"}')
    return host, port


def _engine_rules(engine_session, write_paths):
    """The codetest engine session's extras (D7 C6): the CLI binary as ONE literal read (it may sit under the home), the
    timezone database, and no writes to ws/.claude or the config dir's settings*.json. ws and cfg must be write paths."""
    if not isinstance(engine_session, dict) or set(engine_session) != {"binary", "ws", "cfg"}:
        raise ValueError("engine_session must be {binary, ws, cfg}")
    binary = engine_session["binary"]
    if not isinstance(binary, str) or not os.path.isabs(binary) or not os.path.isfile(os.path.realpath(binary)):
        raise ValueError("engine_session binary must be an existing file")
    wps = {os.path.realpath(p) for p in write_paths if p}
    ws, cfg = (os.path.realpath(engine_session[k]) for k in ("ws", "cfg"))
    if ws not in wps or cfg not in wps:
        raise ValueError("engine_session ws and cfg must be write paths")
    return ['(allow file-read* (literal "%s"))' % _sbq(binary),
            '(allow file-read* (subpath "/private/var/db/timezone"))',
            '(deny file-write* (subpath "%s"))' % _sbq(os.path.join(ws, ".claude")),
            '(deny file-write* (regex #"^%s/settings[^/]*\\.json$"))' % _SB_REGEX_META.sub(r"\\\1", _sbq(cfg))]


def _profile(read_paths, write_paths=(), signals="self", shm="all", box_tag=None, network=None, engine_session=None, test_net=False):
    """The seatbelt profile. The keyword arguments are D7's (0.23.0): `signals` and `shm` default to what every caller
    had before; `box_tag` (TAGDIR, box_id) labels a gt_confined box -- its rules come AFTER every other file rule
    (SBPL: the last match wins): no box reads or writes TAGDIR, and each reads only its own empty tag file;
    `network` and `engine_session` are the codetest engine session's (a static test keeps every other caller off them)."""
    if signals not in SIGNAL_RULES or shm not in SHM_RULES:
        raise ValueError("unknown signals or shm mode")
    if not isinstance(test_net, bool):
        raise ValueError("test_net is True or False")
    homes = " ".join('(subpath "%s")' % h.replace('"', '') for h in _homes())
    allow = [p for p in read_paths if p]
    rules = ['(version 1)', '(deny default)',
             '(allow process-exec*) (allow process-fork) ' + SIGNAL_RULES[signals]]
    if write_paths:
        # write mode: reads are denied by default and only READ_ALLOW, the interpreter, read_paths and the write paths
        # are opened. Metadata (stat) is allowed EVERYWHERE, the home folder included, because a command cannot even be
        # found on PATH without it: the explicit `file-read-metadata` allow is not overridden by the `deny file-read*`
        # below, so a sandboxed command can learn whether a home file exists, its size and its times (`ls -l ~/.zshrc`
        # succeeds); a home folder's listing and every file's contents stay refused. KNOWN GAP (D5 review F6, measured
        # 2026-11-15): adding `(deny file-read-metadata (subpath "/Users") <homes>)` hides that, but then an interpreter
        # reached through a home folder (a virtualenv's bin/python3, the suite's own) cannot be started (exit 126).
        rules += ['(allow file-read-metadata)',
                  '(deny file-read* (subpath "/Users") %s)' % homes,
                  '(allow file-read* %s)' % " ".join('(subpath "%s")' % p.replace('"', '') for p in _read_allow_paths()),
                  '(allow file-read* (literal "/") %s)' % " ".join('(literal "%s")' % d for d in READ_ALLOW_DEV)]
    else:
        rules += ['(allow file-read*)',
                  '(deny file-read* (subpath "/Users") %s)' % homes]
    rules += ['(allow file-write* (literal "/dev/null"))',
              '(allow sysctl-read) ' + SHM_RULES[shm],
              '(deny process-info*)',
              '(allow process-info-pidinfo (target self))',     # Apple's os_log asks for its own unique pid; only itself
              '(deny sysctl-read (sysctl-name "kern.procargs2") (sysctl-name-prefix "kern.proc"))']
    if signals == "same-sandbox":
        # A confined box may look up its OWN processes: the same target its signals already reach.
        rules.append('(allow process-info-pidinfo (target same-sandbox))')
    if allow:
        rules.append("(allow file-read* %s)" % " ".join(_sb(p) for p in allow))
    if write_paths:
        # the other temp areas stay hidden even where READ_ALLOW or a read path would reach them
        rules.append('(deny file-read* (subpath "/private/var/folders") (subpath "/private/tmp") '
                     '(subpath "/Volumes"))')
        if allow:
            rules.append("(allow file-read* %s)" % " ".join(_sb(p) for p in allow))
        wp = " ".join(_sb(p) for p in write_paths if p)
        # writes STRICTLY BELOW each write path, never on its own entry: a command could otherwise `rmdir ROOT; ln -s
        # VICTIM ROOT`, and every later realpath(ROOT) -- the caller's tools, the next run's grant, a walled delete's
        # grant -- would follow the link (D11 phase W review W3-1, W3-2). bwrap has the same property already: a bind
        # mount's root cannot be removed or renamed from inside.
        below = " ".join(_sb_below(p) for p in write_paths if p)
        rules.append("(allow file-read* %s) (allow file-write* %s)" % (wp, below))
    if engine_session is not None:
        rules += _engine_rules(engine_session, write_paths)
    if network is not None:
        host, port = _check_network(network)
        rules.append('(allow network-outbound (remote ip "localhost:%d"))' % port if host == "localhost"
                     else '(allow network-outbound (remote tcp "*:%d"))' % port)
    if test_net:
        # tests that start a stand-in server (macOS only): TCP on the reserved localhost ports, and unix sockets under
        # this run's own write paths. No caller chooses a port or an address.
        for port in TEST_PORTS:
            rules.append('(allow network-bind (local tcp "localhost:%d")) (allow network-inbound (local tcp "localhost:%d")) '
                         '(allow network-outbound (remote tcp "localhost:%d"))' % (port, port, port))
        for p in write_paths:
            if p:
                own = '(subpath "%s")' % _sbq(os.path.realpath(p))
                rules.append('(allow network-bind %s) (allow network-inbound %s) (allow network-outbound %s)' % (own, own, own))
    if box_tag is not None:
        tagdir, tag = _check_box_tag(box_tag)
        rules += ['(deny file-read* (subpath "%s"))' % tagdir,
                  '(deny file-write* (subpath "%s"))' % tagdir,
                  '(allow file-read-data (literal "%s"))' % tag]
    return "\n".join(rules)


_SB_REGEX_META = re.compile(r"([.^$|()\[\]{}*+?\\-])")


def _sb_below(p):
    """A seatbelt filter for everything strictly below the folder `p` (its realpath), not `p` itself."""
    return '(regex #"^%s/")' % _SB_REGEX_META.sub(r"\\\1", os.path.realpath(p).replace('"', ''))


_BWRAP_OK = {}


def _bwrap_usable():
    """True when `bwrap` can build the namespaces here (checked once): installed is not the same as allowed."""
    exe = shutil.which("bwrap")
    if not exe:
        return False
    if exe not in _BWRAP_OK:
        try:
            _BWRAP_OK[exe] = subprocess.run([exe, "--unshare-all", "--ro-bind", "/", "/", "true"],
                                            capture_output=True, timeout=10, env={}).returncode == 0
        except Exception:                                    # noqa: BLE001
            _BWRAP_OK[exe] = False
    return _BWRAP_OK[exe]


def _bwrap_cmd(exe, argv, read_paths, write_paths=(), env=None, cwd=None):
    """Everything read-only; home hidden under an empty tmpfs (then made read-only); `read_paths` re-allowed
    read-only on top of the hiding; a private /proc, so no other process is visible. `--die-with-parent` is set HERE
    (D7), so every caller of this function gets it, gt_disposable's _default_bwrap_cmd included; it is tied to the
    spawning THREAD (PR_SET_PDEATHSIG), which is why _spawn forks and waits in one blocking call. UNVERIFIED on a Linux
    host in build 1a (no VM run)."""
    hide = []
    cands = sorted(set(_homes()) | {"/home", "/root"}, key=lambda d: (len(d), d))
    for d in cands:
        # a folder inside one already hidden is hidden with it; one that does not exist cannot be mounted over
        if d != "/" and os.path.exists(d) and not any(d.startswith(h.rstrip("/") + "/") for h in hide):
            if write_paths and (d + "/").startswith(("/tmp/", "/var/tmp/")):
                continue               # a home under /tmp is hidden by the empty /tmp below; a mount point there would not exist
            hide.append(d)
    cmd = [exe, "--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
           "--ro-bind", "/", "/", "--proc", "/proc", "--dev", "/dev"]
    for d in hide:
        cmd += ["--tmpfs", d]
    if write_paths:
        cmd += ["--tmpfs", "/tmp", "--tmpfs", "/var/tmp"]     # before the binds, so a write path under /tmp stays
    for p in read_paths:
        if p:
            rp = os.path.realpath(p)
            cmd += ["--ro-bind-try", rp, rp]
    for p in write_paths:
        if p:
            rp = os.path.realpath(p)
            cmd += ["--bind", rp, rp]
    for k, v in sorted((env or {}).items()):
        cmd += ["--setenv", str(k), str(v)]
    if cwd:
        cmd += ["--chdir", os.path.realpath(cwd)]
    for d in hide:
        cmd += ["--remount-ro", d]
    return cmd + ["--"] + list(argv)


# ---------------------------------------------------------------------------------- Windows
_AC_NAME = "gt-island-scan"
_AC_OK = {}


def _readable_roots():
    """Folders every AppContainer can read where they are: Program Files and Windows."""
    env = os.environ
    return (env.get("ProgramFiles", "C:\\Program Files"), env.get("ProgramFiles(x86)", "C:\\Program Files (x86)"),
            env.get("SystemRoot", "C:\\Windows"))


def _needs_staging(path, roots=None):
    """A folder is staged unless an AppContainer can read it where it is. Decided by WHERE it lives, not by
    what the profile variable says: the test harness moves USERPROFILE to a throwaway folder, and a rule of
    "staged when under the profile" then skipped staging and the container could not open the script."""
    n = ntpath.normcase(path).rstrip("\\")
    for r in (roots if roots is not None else _readable_roots()):
        nr = ntpath.normcase(r).rstrip("\\")
        if nr and (n == nr or n.startswith(nr + "\\")):
            return False
    return True


def _map_argv(argv, mapping):
    """Rewrite any argument that is, or lies inside, a staged folder to its staged copy."""
    out = []
    for a in argv:
        for src, dst in mapping.items():
            s = src.rstrip("\\/")
            n, ns = ntpath.normcase(a), ntpath.normcase(s)
            if n == ns or n.startswith(ns + "\\"):
                a = dst.rstrip("\\/") + a[len(s):]
                break
        out.append(a)
    return out


def _win_api():
    """ctypes bindings for CreateProcess in an AppContainer and a Job Object; built on first use."""
    import ctypes
    import ctypes.wintypes as w
    from types import SimpleNamespace as NS
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    usr = ctypes.WinDLL("userenv", use_last_error=True)
    H, V, PSID = w.HANDLE, ctypes.c_void_p, ctypes.c_void_p

    class SA(ctypes.Structure):
        _fields_ = [("n", w.DWORD), ("sd", V), ("inherit", w.BOOL)]

    class SECCAP(ctypes.Structure):
        _fields_ = [("sid", PSID), ("caps", V), ("count", w.DWORD), ("reserved", w.DWORD)]

    class SI(ctypes.Structure):
        _fields_ = [("cb", w.DWORD), ("r", w.LPWSTR), ("desktop", w.LPWSTR), ("title", w.LPWSTR),
                    ("x", w.DWORD), ("y", w.DWORD), ("xs", w.DWORD), ("ys", w.DWORD), ("xc", w.DWORD),
                    ("yc", w.DWORD), ("fill", w.DWORD), ("flags", w.DWORD), ("show", w.WORD),
                    ("r2n", w.WORD), ("r2", V), ("hin", H), ("hout", H), ("herr", H)]

    class SIEX(ctypes.Structure):
        _fields_ = [("si", SI), ("attrs", V)]

    class PI(ctypes.Structure):
        _fields_ = [("hProcess", H), ("hThread", H), ("pid", w.DWORD), ("tid", w.DWORD)]

    class IOC(ctypes.Structure):
        _fields_ = [(c, ctypes.c_ulonglong) for c in "abcdef"]

    class BASIC(ctypes.Structure):
        _fields_ = [("pu", ctypes.c_longlong), ("ju", ctypes.c_longlong), ("flags", w.DWORD),
                    ("minws", ctypes.c_size_t), ("maxws", ctypes.c_size_t), ("active", w.DWORD),
                    ("aff", ctypes.c_size_t), ("prio", w.DWORD), ("sched", w.DWORD)]

    class EXT(ctypes.Structure):
        _fields_ = [("basic", BASIC), ("io", IOC), ("pmem", ctypes.c_size_t), ("jmem", ctypes.c_size_t),
                    ("ppeak", ctypes.c_size_t), ("jpeak", ctypes.c_size_t)]

    usr.CreateAppContainerProfile.argtypes = [w.LPCWSTR, w.LPCWSTR, w.LPCWSTR, V, w.DWORD, ctypes.POINTER(PSID)]
    usr.CreateAppContainerProfile.restype = ctypes.c_long
    usr.DeriveAppContainerSidFromAppContainerName.argtypes = [w.LPCWSTR, ctypes.POINTER(PSID)]
    usr.DeriveAppContainerSidFromAppContainerName.restype = ctypes.c_long
    adv.ConvertSidToStringSidW.argtypes = [PSID, ctypes.POINTER(w.LPWSTR)]
    k32.CreatePipe.argtypes = [ctypes.POINTER(H), ctypes.POINTER(H), ctypes.POINTER(SA), w.DWORD]
    k32.SetHandleInformation.argtypes = [H, w.DWORD, w.DWORD]
    k32.InitializeProcThreadAttributeList.argtypes = [V, w.DWORD, w.DWORD, ctypes.POINTER(ctypes.c_size_t)]
    k32.UpdateProcThreadAttribute.argtypes = [V, w.DWORD, ctypes.c_size_t, V, ctypes.c_size_t, V, V]
    k32.CreateProcessW.argtypes = [w.LPCWSTR, w.LPWSTR, V, V, w.BOOL, w.DWORD, V, w.LPCWSTR,
                                   ctypes.POINTER(SIEX), ctypes.POINTER(PI)]
    k32.CreateJobObjectW.argtypes = [V, w.LPCWSTR]
    k32.CreateJobObjectW.restype = H
    k32.SetInformationJobObject.argtypes = [H, ctypes.c_int, V, w.DWORD]
    k32.AssignProcessToJobObject.argtypes = [H, H]
    k32.ResumeThread.argtypes = [H]
    k32.WaitForSingleObject.argtypes = [H, w.DWORD]
    k32.TerminateProcess.argtypes = [H, w.UINT]
    k32.GetExitCodeProcess.argtypes = [H, ctypes.POINTER(w.DWORD)]
    k32.ReadFile.argtypes = [H, V, w.DWORD, ctypes.POINTER(w.DWORD), V]
    k32.WriteFile.argtypes = [H, V, w.DWORD, ctypes.POINTER(w.DWORD), V]
    k32.CloseHandle.argtypes = [H]
    return NS(ctypes=ctypes, w=w, k32=k32, adv=adv, usr=usr, H=H, V=V, SA=SA, SECCAP=SECCAP, SI=SI, SIEX=SIEX,
              PI=PI, EXT=EXT)


def _ac_sid(api):
    sid = api.V()
    hr = api.usr.CreateAppContainerProfile(_AC_NAME, _AC_NAME, "gt island scan", None, 0, api.ctypes.byref(sid))
    if hr & 0xFFFFFFFF == 0x800700B7:                        # already exists
        hr = api.usr.DeriveAppContainerSidFromAppContainerName(_AC_NAME, api.ctypes.byref(sid))
    if hr != 0:
        raise OSError("no AppContainer identity (%#x)" % (hr & 0xFFFFFFFF))
    text = api.w.LPWSTR()
    api.adv.ConvertSidToStringSidW(sid, api.ctypes.byref(text))
    return sid, text.value


def _stage(read_paths, sid_text):
    """Copy the top-level .py files of each read path an AppContainer cannot read in place to a staging folder that only
    the container's identity may read (never write); -> {original folder: staged folder}. Reused while the
    files are unchanged. The user's own files are not re-permissioned."""
    import hashlib
    base = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "gt-island-stage")
    mapping = {}
    for rp in read_paths:
        if not rp or not os.path.isdir(rp) or not _needs_staging(rp):
            continue
        files = sorted(f for f in os.listdir(rp) if f.endswith(".py") and os.path.isfile(os.path.join(rp, f)))
        h = hashlib.sha256((sid_text + "|" + os.path.realpath(rp)).encode())
        for f in files:
            st = os.stat(os.path.join(rp, f))
            h.update(("%s|%d|%d;" % (f, st.st_size, st.st_mtime_ns)).encode())
        dest = os.path.join(base, h.hexdigest()[:20])
        if not os.path.isdir(dest):
            os.makedirs(base, exist_ok=True)
            tmp = dest + ".part-%d" % os.getpid()
            os.makedirs(tmp)
            try:
                subprocess.run(["icacls", tmp, "/grant", "*%s:(OI)(CI)RX" % sid_text], capture_output=True,
                               check=True, timeout=30)
                for f in files:
                    shutil.copyfile(os.path.join(rp, f), os.path.join(tmp, f))
                os.replace(tmp, dest)
            except Exception:
                shutil.rmtree(tmp, ignore_errors=True)
                if not os.path.isdir(dest):
                    raise
        mapping[rp] = dest
    return mapping


def _win_run(argv, stdin, timeout, max_out, read_paths):
    """One child in an AppContainer inside a Job Object. Raises on setup trouble (the caller falls back)."""
    import threading
    api = _win_api()
    ct, w, k = api.ctypes, api.w, api.k32
    sid, sid_text = _ac_sid(api)
    argv = _map_argv(list(argv), _stage(list(read_paths), sid_text))
    sa = api.SA(ct.sizeof(api.SA), None, True)
    pipes = [api.H() for _ in range(6)]
    in_r, in_w, out_r, out_w, err_r, err_w = pipes
    for a, b in ((in_r, in_w), (out_r, out_w), (err_r, err_w)):
        if not k.CreatePipe(ct.byref(a), ct.byref(b), ct.byref(sa), 0):
            raise OSError("pipe")
    for h in (in_w, out_r, err_r):
        k.SetHandleInformation(h, 1, 0)                      # the parent's ends are not inherited
    caps = api.SECCAP(sid, None, 0, 0)
    size = ct.c_size_t(0)
    k.InitializeProcThreadAttributeList(None, 1, 0, ct.byref(size))
    attrs = ct.create_string_buffer(size.value)
    k.InitializeProcThreadAttributeList(attrs, 1, 0, ct.byref(size))
    k.UpdateProcThreadAttribute(attrs, 0, 0x20009, ct.byref(caps), ct.sizeof(caps), None, None)
    si = api.SIEX()
    si.si.cb = ct.sizeof(api.SIEX)
    si.si.flags = 0x100                                      # STARTF_USESTDHANDLES
    si.si.hin, si.si.hout, si.si.herr = in_r, out_w, err_w
    si.attrs = ct.cast(attrs, api.V)
    local = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    env = ct.create_string_buffer(("SystemRoot=%s\0LOCALAPPDATA=%s\0\0" % (os.environ.get("SystemRoot", "C:\\Windows"),
                                                                           local)).encode("utf-16-le"))
    pi = api.PI()
    ok = k.CreateProcessW(argv[0], ct.create_unicode_buffer(subprocess.list2cmdline(argv)), None, None, True,
                          0x00080000 | 0x4 | 0x400 | 0x08000000, env, os.environ.get("SystemRoot", "C:\\Windows"),
                          ct.byref(si), ct.byref(pi))
    if not ok:
        err = ct.get_last_error()
        for h in pipes:
            k.CloseHandle(h)
        raise OSError("CreateProcess failed (%d)" % err)
    job = k.CreateJobObjectW(None, None)
    info = api.EXT()
    info.basic.flags = 0x8 | 0x100 | 0x2000                   # one process, memory cap, kill on close
    info.basic.active = 1
    info.pmem = 512 * 1024 * 1024
    k.SetInformationJobObject(job, 9, ct.byref(info), ct.sizeof(info))
    k.AssignProcessToJobObject(job, pi.hProcess)
    k.ResumeThread(pi.hThread)
    for h in (in_r, out_w, err_w, pi.hThread):
        k.CloseHandle(h)
    got = {"out": bytearray(), "err": bytearray()}

    def pump(handle, key, cap):
        buf = ct.create_string_buffer(65536)
        n = w.DWORD()
        while k.ReadFile(handle, buf, 65536, ct.byref(n), None) and n.value:
            if len(got[key]) <= cap:
                got[key] += buf.raw[:n.value]

    def feed():
        n = w.DWORD()
        if stdin:
            k.WriteFile(in_w, stdin, len(stdin), ct.byref(n), None)
        k.CloseHandle(in_w)

    threads = [threading.Thread(target=pump, args=(out_r, "out", max_out), daemon=True),
               threading.Thread(target=pump, args=(err_r, "err", 8192), daemon=True),
               threading.Thread(target=feed, daemon=True)]
    for t in threads:
        t.start()
    timed_out = k.WaitForSingleObject(pi.hProcess, int(timeout * 1000)) == 0x102
    if timed_out:
        k.TerminateProcess(pi.hProcess, 1)
    code = w.DWORD()
    k.GetExitCodeProcess(pi.hProcess, ct.byref(code))
    k.CloseHandle(job)                                       # kills anything still in the job
    for t in threads:
        t.join(5)
    for h in (out_r, err_r, pi.hProcess):
        k.CloseHandle(h)
    out = bytes(got["out"])
    return _result(code.value, out[:max_out], bytes(got["err"])[:8192], "appcontainer", timed_out, len(out) > max_out)


def _appcontainer_usable():
    """True when a child can start in an AppContainer here (checked once). An interpreter in a per-user
    folder cannot be read from the container, so this is not the same as the API being present."""
    if "ok" not in _AC_OK:
        try:
            r = _win_run([sys.executable, "-I", "-c", "print(1)"], b"", 20.0, 1024, [])
            _AC_OK["ok"] = r["rc"] == 0 and r["out"].strip() == b"1"
        except Exception:                                    # noqa: BLE001
            _AC_OK["ok"] = False
    return _AC_OK["ok"]


def available_backends():
    out = []
    if sys.platform == "darwin" and os.path.exists(SANDBOX_EXEC):
        out.append("seatbelt")
    elif sys.platform.startswith("linux") and _bwrap_usable():
        out.append("bwrap")
    elif sys.platform == "win32" and _appcontainer_usable():
        out.append("appcontainer")
    return out + ["none"]


def _result(rc=-1, out=b"", err=b"", backend="none", timed_out=False, truncated=False):
    return {"rc": rc, "out": out, "err": err, "backend": backend, "isolated": backend != "none",
            "timed_out": timed_out, "truncated": truncated}


def _refused(backend, reason):
    """Write mode asked for something this launcher cannot fence: nothing was run."""
    r = _result(126, b"", ("not run: " + reason).encode(), backend)
    r["isolated"] = False
    r["reason"] = reason
    return r


BASE_PATH = "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

# macOS (0.23.0, D5). Apple's /usr/bin python3, git, clang, make and xcrun are xcrun shims. With Xcode installed they cannot
# run inside the write-mode profile (they need a Mach service it refuses: exit 71 with "set the path to the Xcode
# folder"); on a Mac with only the Command Line Tools they do run (gate G1, measured 2026-11-15). Either way the real
# developer folder goes before /usr/bin. The order is a plain lookup, not "first that runs": a broken python3 in
# /usr/local/bin masks the later ones, and gt-doctor's `sandbox-python` row names it. No folder is recorded anywhere.
DARWIN_PATH_HEAD = ("/usr/local/bin", "/opt/homebrew/bin")
DARWIN_PATH_TAIL = ("/usr/bin", "/bin", "/usr/sbin", "/sbin")
APPLE_DEV_BINS = ("/Library/Developer/CommandLineTools/usr/bin", "/Applications/Xcode.app/Contents/Developer/usr/bin")
SANDBOX_PYTHON_PROBE = ('python3 -c "import sys, sqlite3; sqlite3.connect(\':memory:\').execute(\'select 1\'); '
                        'print(sys.version_info[:2])"')


def _apple_dev_bin():
    """macOS: the real developer bin folder (Command Line Tools, then Xcode.app, then the other Xcode*.app sorted), the
    first that holds a python3, as its realpath, and only when that lies under a READ_ALLOW entry the profile opens
    that is not itself a link (a linked entry would be judged by where it points); else "". It does not run xcode-select (no subprocess, and DEVELOPER_DIR cannot steer it)."""
    cands = list(APPLE_DEV_BINS) + [os.path.join(d, "Contents", "Developer", "usr", "bin")
                                    for d in sorted(glob.glob("/Applications/Xcode*.app"))]
    for c in cands:
        if os.path.isfile(os.path.join(c, "python3")):
            real = os.path.realpath(c)
            return real if any(_under(real, r) for r in _read_allow_paths() if os.path.realpath(r) == r) else ""
    return ""


def _sandbox_path():
    """The base PATH of a sandboxed command. macOS: /usr/local/bin, /opt/homebrew/bin, the real developer bin, then
    /usr/bin, /bin, /usr/sbin, /sbin, each as its realpath and only when it exists (never an empty or relative entry:
    `::` would mean the working folder, which a farm agent writes). Elsewhere BASE_PATH."""
    if sys.platform != "darwin":
        return BASE_PATH
    out = []
    for d in DARWIN_PATH_HEAD + (_apple_dev_bin(),) + DARWIN_PATH_TAIL:
        real = os.path.realpath(d) if d and os.path.isabs(d) else ""
        if real and os.path.isabs(real) and os.path.isdir(real) and ":" not in real and real not in out:
            out.append(real)
    return ":".join(out)


def probe_sandbox_python(folder=None, timeout=30.0):
    """Run SANDBOX_PYTHON_PROBE (python3 and SQLite) in the write-mode sandbox, as gt-farm's acceptance runs a test
    command. `folder` (a later folder on the sandbox PATH) goes first instead. -> {ok, version (tuple or None), folder
    (where the python3 found lives, or ""), probed (False: no sandbox could run it here), why}."""
    path = (folder + ":" + _sandbox_path()) if folder else _base_env()["PATH"]
    found = shutil.which("python3", path=path)
    out = {"ok": False, "version": None, "folder": os.path.dirname(found) if found else "", "probed": True, "why": ""}
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="gt-sbpy-"))
    r = {}
    try:
        r = run([SANDBOX_PYTHON_PROBE], shell=True, write_paths=[tmp], cwd=tmp, timeout=timeout,
                env={"HOME": tmp, "TMPDIR": tmp, "PATH": path})
    finally:
        # tmp was a write path of the probe: delete it inside the wall. A probe that never ran left it empty.
        if not remove_walled(tmp, timeout=60) and r.get("reason"):
            try:
                os.rmdir(tmp)
            except OSError:
                pass
    if r.get("reason") or not r.get("isolated"):
        out.update(probed=False, why=r.get("reason") or "no isolating sandbox backend is usable here")
        return out
    m = re.fullmatch(r"\((\d+), (\d+)\)", r["out"].decode("utf-8", "replace").strip())
    if r["rc"] != 0 or not m:
        out["why"] = "python3 did not run in the sandbox (exit %s)" % r["rc"] if found else "no python3 on the sandbox PATH"
        return out
    out["version"] = (int(m.group(1)), int(m.group(2)))
    out["ok"] = True
    return out


def _base_env(extra=None):
    """The minimal safe environment for write mode: PATH (the fixed sandbox PATH) and LANG, plus what the caller adds.
    macOS also sets GIT_CONFIG_NOSYSTEM=1: Homebrew's git (ahead of Apple's on the PATH) reads /opt/homebrew/etc/gitconfig,
    which the profile refuses, and then fails every command (gate G2, measured 2026-11-15 on git 2.56.1)."""
    base = {"PATH": _sandbox_path(), "LANG": "C.UTF-8"}
    if sys.platform == "darwin":
        base["GIT_CONFIG_NOSYSTEM"] = "1"
    if os.name == "nt":
        base = {"PATH": os.environ.get("SystemRoot", "C:\\Windows") + "\\System32",
                "SystemRoot": os.environ.get("SystemRoot", "C:\\Windows")}
    base.update({str(k): str(v) for k, v in (extra or {}).items()})
    return base


def _user_process_count():
    """How many processes this user runs now (`ps -u UID -o pid=` lines); 1024 when that cannot be read. On Linux
    RLIMIT_NPROC counts every thread, not only processes, so threads are listed too (`ps -L`)."""
    try:
        argv = ["ps"] + (["-L"] if sys.platform.startswith("linux") else []) + ["-u", str(os.getuid()), "-o", "pid="]
        r = subprocess.run(argv, capture_output=True, timeout=10, env={})
        n = len([ln for ln in r.stdout.splitlines() if ln.strip()])
        return n if r.returncode == 0 and n > 0 else 1024
    except Exception:                                        # noqa: BLE001
        return 1024


FSIZE_LIMIT = 1 << 30            # write mode: no single file larger than 1 GB
NPROC_HEADROOM = 256             # write mode: at most this many more processes than the user runs now (floor 512)
CPU_MARGIN = 10                  # write mode: CPU seconds on top of the timeout


class LimitError(Exception):
    """A resource limit could not be set in the child: the launch fails (D7 C2), it never runs without the cap."""


def _write_mode_limits(timeout, nproc=None):
    """-> a preexec_fn that caps the child tree (POSIX, write mode only), or None. The numbers are fixed in the parent,
    before the fork, so the child does no more than three setrlimit calls: RLIMIT_NPROC stops a fork bomb from filling the
    user's process table before the timeout fires; RLIMIT_CPU ends a spinning command; RLIMIT_FSIZE a runaway file.
    `nproc` (gt_confined, D7 C2) is an ABSOLUTE cap set as soft = hard exactly: it is never min()-ed down silently, and a
    value above the hard limit fails the launch. A setrlimit that fails RAISES in the child (0.23.0 D7: it used to be
    swallowed, so a command could run uncapped); Popen then raises in the parent and _spawn refuses the run."""
    if os.name == "nt":
        return None
    try:
        import resource
    except ImportError:
        return None
    absolute = nproc is not None
    if absolute and (not isinstance(nproc, int) or isinstance(nproc, bool) or nproc < 1):
        raise ValueError("nproc must be a positive int")
    nproc = nproc if absolute else max(_user_process_count() + NPROC_HEADROOM, 512)
    cpu = int(timeout) + CPU_MARGIN

    def pre():
        for what, want in ((resource.RLIMIT_NPROC, nproc), (resource.RLIMIT_CPU, cpu), (resource.RLIMIT_FSIZE, FSIZE_LIMIT)):
            hard = resource.getrlimit(what)[1]
            v = want if (hard == resource.RLIM_INFINITY or (absolute and what == resource.RLIMIT_NPROC)) \
                else min(want, hard)
            resource.setrlimit(what, (v, v))          # raises: the launch fails rather than run without the cap
            if resource.getrlimit(what) != (v, v):
                raise LimitError("limit %d not applied" % what)
    return pre


STDERR_LIMIT = 8192             # the stderr a result keeps
KEEP_HEAD = 2048                # of a capped stream: this many bytes from the start, the rest from the END


def _head_tail(data, limit, head=KEEP_HEAD):
    """`data` unchanged when it fits in `limit` bytes; otherwise its first `head` bytes, a marker and its LAST bytes, the
    whole no longer than `limit`. The end is kept because a test runner prints its summary there; a cap that kept only the
    start dropped exactly the line the caller needed (2026-10-28)."""
    if len(data) <= limit:
        return data
    marker = ("\n[... %d bytes omitted ...]\n" % (len(data) - limit)).encode()
    room = limit - len(marker)
    if room < 8:
        return data[:limit]
    h = min(head, room // 2)
    return data[:h] + marker + data[len(data) - (room - h):]


def _kill_group(pid):
    """SIGKILL the child's whole process group and wait (briefly) until it is empty. The child runs in a session of its own
    (start_new_session), so this reaches a background loop it left behind (`( loop ) &`), not the launcher or the caller."""
    if os.name == "nt":
        return
    try:
        os.killpg(pid, signal.SIGKILL)
    except OSError:
        return
    for _ in range(100):
        try:
            os.killpg(pid, 0)
        except OSError:
            return
        time.sleep(0.01)


def _under(p, root):
    p, root = _canon(p), _canon(root)
    return p == root or p.startswith(root.rstrip(os.sep) + os.sep)


BREW_HIDDEN = READ_ALLOW_BREW_PREFIXES      # their etc/var stay closed: only their library folders are opened


def _prefix_too_broad(p):
    """True when granting read on `p` would reopen a folder the write-mode profile hides: `p` is one of them or holds
    one (so "/", "/Users", "/private", the home folder's parents, /Volumes). A deep folder inside them is the
    interpreter's own install tree and is not broad. /usr/local and /opt/homebrew count as hidden: only their library
    folders are opened (READ_ALLOW_BREW_DIRS), so "/usr" -- the prefix derived from /usr/bin/python3 -- would reopen
    their etc and var (D11 phase W review W2-1: a walled run read /usr/local/etc/openssl@1.1)."""
    p = _canon(p)
    hidden = tuple(_homes()) + ("/Users", "/Volumes", "/private/tmp", "/private/var/folders") + BREW_HIDDEN
    return any(_under(d, p) for d in hidden)


def _safe_prefixes(prefixes):
    return [p for p in prefixes if p and not _prefix_too_broad(p)]


def _drop_home_paths(paths):
    """Write mode: no read path may lie under the user's home folder. The profile allows `paths` AFTER it denies the home
    folder, so an interpreter prefix there (a virtualenv, ~/bin/python's prefix) would reopen the whole of it. What stays
    is a venv's site-packages (purelib/platlib) when the running interpreter sits in one, so a home venv's packages
    still import, and the single file pyvenv.cfg (python will not start without reading it); bin/ and the rest of its
    root stay unreadable. A home interpreter that cannot run
    without those is broken on purpose (HOME_INTERPRETER_HINT tells the user what to do) rather than the home opened."""
    home = os.path.expanduser("~")
    kept = [p for p in paths if p and not _under(p, home)]
    if _under(sys.prefix, home) and sys.prefix != sys.base_prefix:
        cfg = os.path.join(sys.prefix, "pyvenv.cfg")             # python reads this one file at start-up
        if os.path.isfile(cfg):
            kept.append(cfg)
        try:
            import sysconfig
            for key in ("purelib", "platlib"):
                d = sysconfig.get_paths().get(key)
                if d and os.path.isdir(d) and _under(d, sys.prefix) and d not in kept:
                    kept.append(d)
        except Exception:                                    # noqa: BLE001
            pass
    return kept


class _Capped:
    """One output stream kept within `limit` WHILE it is read: its first `limit` bytes and a rolling window of its last
    `limit` bytes; value() equals _head_tail(the whole stream, limit). Cutting only after the read let a child printing
    300 MB grow the parent by about 770 MB (D11 phase W review, F4)."""

    def __init__(self, limit):
        self.limit, self.total, self.first, self.last = limit, 0, bytearray(), bytearray()

    def add(self, chunk):
        self.total += len(chunk)
        if len(self.first) < self.limit:
            self.first += chunk[:self.limit - len(self.first)]
        self.last += chunk
        if len(self.last) > self.limit:
            del self.last[:len(self.last) - self.limit]

    def value(self):
        if self.total <= self.limit:
            return bytes(self.first)
        marker = ("\n[... %d bytes omitted ...]\n" % (self.total - self.limit)).encode()
        room = self.limit - len(marker)
        if room < 8:
            return bytes(self.first[:self.limit])
        h = min(KEEP_HEAD, room // 2)
        return bytes(self.first[:h]) + marker + bytes(self.last[len(self.last) - (room - h):])


def _feed(fh, data):
    try:
        if data:
            fh.write(data)
    except OSError:
        pass
    finally:
        try:
            fh.close()
        except OSError:
            pass


def _read_bounded(proc, stdin, timeout, max_out):
    """POSIX: what communicate(stdin, timeout) does, with each stream capped while it is read.
    -> (out, err, bytes of stdout seen, timed_out)."""
    import selectors
    import threading
    out_fd, err_fd = proc.stdout.fileno(), proc.stderr.fileno()
    caps = {out_fd: _Capped(max_out), err_fd: _Capped(STDERR_LIMIT)}
    threading.Thread(target=_feed, args=(proc.stdin, stdin), daemon=True).start()
    sel = selectors.DefaultSelector()
    for fd in caps:
        sel.register(fd, selectors.EVENT_READ)

    def drain(deadline):
        while sel.get_map():
            left = deadline - time.monotonic()
            if left <= 0:
                return False
            for key, _ev in sel.select(min(left, 1.0)):
                chunk = os.read(key.fd, 65536)
                if chunk:
                    caps[key.fd].add(chunk)
                else:
                    sel.unregister(key.fd)
        return True

    timed_out = False
    try:
        end = time.monotonic() + timeout
        if not drain(end):
            timed_out = True
        else:
            try:
                proc.wait(max(0.0, end - time.monotonic()))
            except subprocess.TimeoutExpired:
                timed_out = True
        if timed_out:
            _kill_group(proc.pid)
            drain(time.monotonic() + 5)
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            pass
    finally:
        sel.close()
        for f in (proc.stdout, proc.stderr):
            try:
                f.close()
            except OSError:
                pass
    return caps[out_fd].value(), caps[err_fd].value(), caps[out_fd].total, timed_out


def _stop(proc, grace):
    """D7 trip / timeout order for a confined run (C3, M4): the host's OWN child only. SIGCONT (a stopped runner cannot
    run its handler), then SIGTERM; after `grace` seconds the caller kills the group. A child already reaped is left."""
    if proc.poll() is not None:
        return
    for s in (signal.SIGCONT, signal.SIGTERM):
        try:
            os.kill(proc.pid, s)                     # proc is this process's own Popen child, still unreaped
        except OSError:
            return


def _read_confined(proc, stdin, timeout, max_out, opts):
    """The confined read loop (D7 C4): like _read_bounded, plus (1) the host stops waiting `exit_drain` seconds after its
    child exits, so a stray holding stdout cannot stall or flood the result; (2) on the timeout or a `watch()` trip, the
    _stop order, then the group killed after `stop_grace` (EPERM from a zombie-only group tolerated).
    -> (out, err, bytes of stdout seen, timed_out, tripped)."""
    import selectors
    import threading
    grace, watch = float(opts.get("stop_grace") or 0.0), opts.get("watch")
    drain = float(opts.get("exit_drain") if opts.get("exit_drain") is not None else 1.0)
    out_fd, err_fd = proc.stdout.fileno(), proc.stderr.fileno()
    caps = {out_fd: _Capped(max_out), err_fd: _Capped(STDERR_LIMIT)}
    threading.Thread(target=_feed, args=(proc.stdin, stdin), daemon=True).start()
    sel = selectors.DefaultSelector()
    for fd in caps:
        sel.register(fd, selectors.EVENT_READ)
    end = time.monotonic() + timeout
    exited_at = kill_at = give_up = None
    timed_out, tripped = False, None
    try:
        while True:
            now = time.monotonic()
            if exited_at is None and proc.poll() is not None:
                exited_at = now
            if exited_at is not None and (not sel.get_map() or now >= exited_at + drain):
                break
            if exited_at is None and kill_at is None:
                why = None
                if now >= end:
                    timed_out = True
                elif watch is not None:
                    try:
                        why = watch()
                    except Exception as exc:         # noqa: BLE001  a watchdog that fails trips
                        why = "watchdog error: %s" % exc.__class__.__name__
                    tripped = why or None
                if timed_out or tripped:
                    _stop(proc, grace)
                    kill_at = now + grace
            if exited_at is None and kill_at is not None and now >= kill_at and give_up is None:
                _kill_group(proc.pid)
                give_up = now + 5
            if give_up is not None and now >= give_up and exited_at is None:
                break
            for key, _ev in sel.select(0.1):
                chunk = os.read(key.fd, 65536)
                if chunk:
                    caps[key.fd].add(chunk)
                else:
                    sel.unregister(key.fd)
            if not sel.get_map() and exited_at is None:
                try:
                    proc.wait(0.1)
                except subprocess.TimeoutExpired:
                    pass
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            pass
    finally:
        sel.close()
        for f in (proc.stdout, proc.stderr):
            try:
                f.close()
            except OSError:
                pass
    return caps[out_fd].value(), caps[err_fd].value(), caps[out_fd].total, timed_out, tripped


def _spawn(cmd, stdin, timeout, max_out, backend, env=None, cwd=None, limits=None, opts=None):
    """Start `cmd` and wait for it IN THIS THREAD (the rule bwrap's --die-with-parent needs on Linux: PR_SET_PDEATHSIG
    fires when the THREAD that forked exits, so the spawn and the whole wait stay in one blocking call; there is no
    Popen-and-return path). `opts` is gt_confined's (pass_fds, stop_grace, exit_drain, watch)."""
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env=({} if env is None else env), cwd=cwd, start_new_session=(os.name != "nt"),
                                preexec_fn=limits, pass_fds=tuple((opts or {}).get("pass_fds") or ()))
    except OSError as exc:
        return _result(127, b"", ("could not start: %s" % exc.__class__.__name__).encode(), backend)
    except subprocess.SubprocessError:
        # the preexec_fn raised: a resource limit could not be set (D7 C2). Nothing ran.
        return _refused(backend, "a resource limit could not be set in the child, so the command was not run")
    if opts is not None and os.name != "nt":
        try:
            out, err, seen, timed_out, tripped = _read_confined(proc, stdin, timeout, max_out, opts)
        finally:
            if proc.poll() is None:
                _kill_group(proc.pid)        # only while the child is still ours (unreaped): never a reused pid
        r = _result(proc.returncode if proc.returncode is not None else -9, out, err, backend, timed_out,
                    seen > max_out)
        if tripped:
            r["tripped"] = tripped
        return r
    if os.name != "nt":
        try:
            out, err, seen, timed_out = _read_bounded(proc, stdin, timeout, max_out)
        finally:
            # the command has finished (or been killed): nothing it started may outlive it and keep writing files
            _kill_group(proc.pid)
        return _result(proc.returncode if proc.returncode is not None else -9, out, err, backend, timed_out,
                       seen > max_out)
    timed_out = False                                        # Windows: as before (no select on pipes there)
    try:
        try:
            out, err = proc.communicate(stdin, timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            if os.name != "nt":
                _kill_group(proc.pid)
            else:
                try:
                    proc.kill()
                except OSError:
                    pass
            try:
                out, err = proc.communicate(timeout=5)
            except Exception:                                # noqa: BLE001
                out, err = b"", b""
        # the command has finished (or been killed): nothing it started may outlive it and keep writing files
        _kill_group(proc.pid)
    finally:
        _kill_group(proc.pid)
    truncated = len(out) > max_out
    return _result(proc.returncode if proc.returncode is not None else -9, _head_tail(out, max_out),
                   _head_tail(err, STDERR_LIMIT), backend, timed_out, truncated)


# D7 (0.23.0) keyword-only parameters. The first group only gt_confined passes (a static test in
# test_gt_confined_callers.py enforces it, and forbids **kwargs passing them through): `signals="same-sandbox"`, `box_tag`,
# `pass_fds`, `nproc` (an absolute RLIMIT_NPROC), `stop_grace`, `exit_drain`, `watch`. `shm="narrow"` is an opt-in for any
# caller (gt_confined always takes it). `network` and `engine_session` only the codetest engine session passes. Every other
# caller gets exactly the profile it had before: `(target self)` signals, shm as before, no label, no network.
CONFINED_ONLY = ("signals", "box_tag", "pass_fds", "nproc", "stop_grace", "exit_drain", "watch", "test_net")
TEST_PORTS = tuple(range(47811, 47875))          # reserved for test_net; gt_confined refuses a run while one is in use
TEST_TURN_PORT = 47810       # held by the host while a test_net run is on; no box may use it (not in TEST_PORTS)
CODETEST_ONLY = ("network", "engine_session")


def run(argv, stdin=b"", timeout=10.0, read_paths=(), max_out=1048576, backend=None,
        write_paths=(), env=None, shell=False, cwd=None, *, signals="self", shm="all", box_tag=None, pass_fds=(),
        nproc=None, stop_grace=0.0, exit_drain=None, watch=None, network=None, engine_session=None, test_net=False):
    d7 = dict(signals=signals, shm=shm, box_tag=box_tag, pass_fds=tuple(pass_fds or ()), nproc=nproc,
              stop_grace=stop_grace, exit_drain=exit_drain, watch=watch, network=network, engine_session=engine_session,
              test_net=test_net)
    confined = (signals != "self" or shm != "all" or box_tag is not None or pass_fds or nproc is not None
                or stop_grace or exit_drain is not None or watch is not None or network is not None
                or engine_session is not None or test_net is not False)
    if write_paths or env is not None or shell or cwd or confined:
        return _run_ext(argv, stdin, timeout, read_paths, max_out, backend, write_paths, env, shell, cwd,
                        d7 if confined else None)
    return _run_plain(argv, stdin, timeout, read_paths, max_out, backend)


def _holds_tagdir(write_paths, box_tag):
    """True when a write path is the box tag folder, lies inside it, or contains it (D7 C1): no box may write a tag."""
    if not box_tag:
        return False
    tagdir = os.path.realpath(box_tag[0])
    return any(_under(tagdir, p) or _under(p, tagdir) for p in write_paths)


def _run_ext(argv, stdin, timeout, read_paths, max_out, backend, write_paths, env, shell, cwd, d7=None):
    """The write-mode / shell / env / cwd path. With write_paths it never runs unsandboxed. `d7` (None for every caller
    that passes none of the D7 keywords) carries the profile options and gt_confined's spawn options; with it the run is
    never unsandboxed either, and the nested-refusal heuristic is NOT applied (the caller reads its own START line, so
    a tree that prints "sandbox_apply" and exits 71 is not mistaken for a refusal)."""
    try:
        argv = list(argv)
        write_paths = [p for p in write_paths if p]
        prof_kw, spawn_opts = {}, None
        if d7 is not None:
            prof_kw = {k: d7[k] for k in ("signals", "shm", "box_tag", "network", "engine_session", "test_net")}
            spawn_opts = {k: d7[k] for k in ("pass_fds", "stop_grace", "exit_drain", "watch")}
            if _holds_tagdir(write_paths, d7["box_tag"]):
                return _refused("none", "a write path holds the box tag folder")
            _profile([], write_paths, **prof_kw)      # validates every option before anything starts (raises)
        want = backend or available_backends()[0]
        benv = _base_env(env)
        wd = os.path.realpath(cwd) if cwd else None
        if want not in available_backends() or want == "none":
            if write_paths or d7 is not None:
                return _refused("none", "no isolating sandbox backend is usable here, so write_paths cannot be enforced")
            cmd = ["/bin/sh", "-c", argv[0]] if shell else argv
            return _spawn(cmd, stdin, timeout, max_out, "none", benv, wd)
        if want == "appcontainer":
            if write_paths or shell or d7 is not None:
                return _refused("appcontainer", "the AppContainer backend cannot honour write_paths or shell yet")
            return _run_plain(argv, stdin, timeout, read_paths, max_out, "appcontainer")
        exe_argv = ["/bin/sh", "-c", argv[0]] if shell else [os.path.realpath(argv[0])] + argv[1:]
        # Every prefix DERIVED here (an interpreter's install tree, two levels above the file) goes through
        # _prefix_too_broad: the profile allows these AFTER the home deny, so "/", "/Users" or a temp area would reopen it.
        # The caller's own read_paths are its explicit choice and stay as given.
        derived = [sys.base_prefix, sys.prefix]
        if not shell:
            derived.append(os.path.dirname(os.path.dirname(exe_argv[0])))
        if write_paths:
            # the interpreters a command can reach: the one running us, and whatever python3 the base PATH finds
            for exe in (sys.executable, shutil.which("python3", path=benv.get("PATH"))):
                if exe:
                    derived.append(os.path.dirname(os.path.dirname(os.path.realpath(exe))))
        paths = list(read_paths) + _safe_prefixes(derived)
        if write_paths:
            paths = _drop_home_paths(paths)
        nproc = d7["nproc"] if d7 is not None else None
        limits = _write_mode_limits(timeout, nproc) if (write_paths or nproc is not None) else None
        if want == "seatbelt":
            cmd = [SANDBOX_EXEC, "-p", _profile(paths, write_paths, **prof_kw)] + exe_argv
            r = _spawn(cmd, stdin, timeout, max_out, "seatbelt", benv, wd, limits, spawn_opts)
            if d7 is not None:
                if r["rc"] == 71 and b"sandbox_apply" in r["err"]:
                    r["nested_hint"] = True           # the caller decides, from its own START line
                return r
            if r["rc"] == 71 and b"sandbox_apply" in r["err"]:
                if write_paths:
                    return _refused("seatbelt", "a nested sandbox refused the profile, so write_paths cannot be enforced")
                return _spawn(exe_argv, stdin, timeout, max_out, "none", benv, wd)
            return r
        if want == "bwrap":
            # Read side on Linux needs no allow-list: bwrap mounts the whole file system read-only with the home folder
            # (and /home, /root) replaced by an empty tmpfs, so there is no deny-by-default profile to tighten here.
            r = _spawn(_bwrap_cmd(shutil.which("bwrap"), exe_argv, paths, write_paths, benv, wd), stdin, timeout,
                       max_out, "bwrap", {}, None, limits, spawn_opts)
            if d7 is not None:
                return r                              # UNVERIFIED on Linux (no VM run in build 1a)
            if r["rc"] == 1 and r["err"].startswith(b"bwrap:"):
                if write_paths:
                    return _refused("bwrap", "bwrap refused the namespaces, so write_paths cannot be enforced")
                return _spawn(exe_argv, stdin, timeout, max_out, "none", benv, wd)
            return r
        return _refused("none", "unknown backend %s" % want)
    except Exception as exc:                                 # noqa: BLE001
        return _result(-1, b"", ("launcher error: %s" % exc.__class__.__name__).encode())


# The deleter remove_walled runs INSIDE the wall. It never builds a long path (a seatbelt check of a path over the
# system limit fails: `/bin/rm -rf` stopped with "File name too long" on a 1200-deep chain), never follows a link,
# never opens a FIFO, and keeps no recursion (Python's rmtree overflowed at that depth): it walks by chdir and names.
# It empties the folder; the folder's own entry is not writable inside the wall (_sb_below), so the caller removes it.
_REMOVE = r'''# gt_sandbox_launch.remove_walled
import os, sys
os.chdir(sys.argv[1])
up = []
while True:
    sub = None
    with os.scandir(".") as it:
        names = [(e.name, e.is_dir(follow_symlinks=False)) for e in it]
    for n, isdir in names:
        if not isdir:
            os.unlink(n)
        elif sub is None:
            sub = n
    if sub is not None:
        os.chdir(sub)
        up.append(sub)
    elif up:
        os.chdir("..")
        os.rmdir(up.pop())
    else:
        break
'''


def remove_walled(path, timeout=600.0):
    """Delete the folder `path`, which a walled run may have written, from INSIDE the write-mode wall with `path` its
    only write path, so the caller never opens, lists or stats what is in it (a FIFO, a link, a deep chain). -> True
    when it is gone. With no wall the command does not run and the folder is left (D11 phase W review F2, F3). The
    walled deleter empties the folder; its own entry, which no walled run can replace (writes are granted strictly
    below a write path), is then removed here with rmdir, which never follows a link (W3-1)."""
    r = run([sys.executable, "-I", "-B", "-c", _REMOVE, path], timeout=float(timeout), write_paths=(path,),
            env={"PATH": "/usr/bin:/bin"})
    if not (r.get("isolated") and r.get("rc") == 0):
        return False
    try:
        os.rmdir(path)
    except OSError:
        return False
    return True


def _run_plain(argv, stdin=b"", timeout=10.0, read_paths=(), max_out=1048576, backend=None):
    try:
        argv = list(argv)
        want = backend or available_backends()[0]
        if want == "seatbelt" and "seatbelt" in available_backends():
            real = os.path.realpath(argv[0])
            paths = list(read_paths) + _safe_prefixes([os.path.dirname(os.path.dirname(real)), sys.base_prefix])
            cmd = [SANDBOX_EXEC, "-p", _profile(paths), real] + argv[1:]
            r = _spawn(cmd, stdin, timeout, max_out, "seatbelt")
            if r["rc"] == 71 and b"sandbox_apply" in r["err"]:
                # a nested sandbox refused the profile: run clean and say it is not isolated
                return _spawn(argv, stdin, timeout, max_out, "none")
            return r
        if want == "bwrap" and "bwrap" in available_backends():
            real = os.path.realpath(argv[0])
            paths = list(read_paths) + [os.path.dirname(os.path.dirname(real)), sys.base_prefix]
            r = _spawn(_bwrap_cmd(shutil.which("bwrap"), [real] + argv[1:], paths), stdin, timeout, max_out, "bwrap")
            if r["rc"] == 1 and r["err"].startswith(b"bwrap:"):
                # the namespaces were refused after all: run clean and say it is not isolated
                return _spawn(argv, stdin, timeout, max_out, "none")
            return r
        if want == "appcontainer" and "appcontainer" in available_backends():
            try:
                return _win_run([os.path.realpath(argv[0])] + argv[1:], stdin, timeout, max_out, read_paths)
            except Exception:                                # noqa: BLE001
                # the container could not be set up: run clean and say it is not isolated
                return _spawn(argv, stdin, timeout, max_out, "none")
        return _spawn(argv, stdin, timeout, max_out, "none")
    except Exception as exc:                                 # noqa: BLE001
        return _result(-1, b"", ("launcher error: %s" % exc.__class__.__name__).encode())


if __name__ == "__main__":
    print("backends: " + ", ".join(available_backends()))
