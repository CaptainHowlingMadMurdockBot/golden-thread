#!/usr/bin/env python3
"""Installer for the agent bridge (gt_bridge). Idempotent, with a backup of settings.json, and an --uninstall.

It copies the code to <home>/lib, writes the `gt_bridge` wrapper, a launchd agent that runs `gt_bridge sync`
every 30 seconds, and adds ONLY its own hook entries to settings.json (every other key and hook is
left exactly as it was; this is checked after writing). Nothing here touches the repo or the keys.

--runner (after the mailbox install): writes <home>/runner-settings.json (the sandbox and permission rules every run
uses, from gt_bridge_runner.settings; one --allow-domain per host a run may reach), a runner.json with no senders if
none exists (never overwritten). It writes NO launchd job (0.23.0, D2: there is no standing runner; the runner works
only inside a run window, `gt_bridge_runner.py serve` started from the anchor session) and prints the `launchctl bootout`
lines for an older runner tick, for the owner to run. --runner --uninstall unloads an old runner job if one is there and
removes its plist and settings; runner.json, state and log are kept. Neither touches ~/.claude.
--runner --engine <template> (opt-in; an install without it removes any engine): writes <home>/runner-engine.json
(mode 600) holding only {"provider": <template>}, so each run is wrapped in `node proxy.js session <template> -- ...`
when the translator daemon is installed and proves itself, else in its own `node proxy.js run <template> -- ...`
translator. node and proxy.js are never named here or stored: gt core's verify_translator finds and checks them before
every run. No token is read, stored or printed (each session makes its own). Refused when the translator fails its
check, node or the template is missing, or the translator cannot start a session for it.
--uninstall (refused while the runner is installed) removes everything the install made and keeps the keys, the
repository clone, the outbox, the mail state, the evidence and decrypted archives and runner.json. A failed run removes the folders and lock files it made.
"""
import os, sys
if os.name == "nt" or sys.platform in ("win32", "cygwin"):
    raise SystemExit("the bridge installer needs macOS, Linux or WSL2 (run it inside WSL2); the rest of gt works on native Windows")
import argparse, fcntl, glob, hashlib, json, os, plistlib, re, shlex, shutil, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
MARK_LOCK, MARK_NOTICE = ": agent-bridge-lock;", ": agent-bridge-notice;"
FILES = ("gt_bridge_core.py", "gt_bridge.py", "gt_bridge_runner.py", "gt_bridge_permission_hook.py", "gt_bridge_security_transport.py",
         "gt_job.py")                                  # gt_job: the runner's status reply reads its job files
RUNNER_DEFAULT = {"senders": [], "max_turns": 20, "max_budget_usd": 1.0, "max_requests_per_day": None, "max_daily_usd": None,
                  "allow_api_key": False, "timeout_seconds": 900,
                  "max_request_age_seconds": 3600, "max_status_per_day": 300}


def claude_version(binary="claude"):
    try:
        out = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=20).stdout
        return tuple(int(x) for x in out.split()[0].split("."))
    except Exception:
        return None


def hook_entries(home, bin_dir, block):
    # Paths are shell-quoted, never pasted into ${VAR:-default}: any path (spaces, }, $, quotes, backticks) round-trips.
    lock_cmd = (f'{MARK_LOCK} H="$BRIDGE_HOME"; [ -n "$H" ] || H={shlex.quote(home)}; export BRIDGE_HOME="$H"; '
                '[ -x "$H/gt_bridge_hook.sh" ] && "$H/gt_bridge_hook.sh" || exit 2')
    b = shlex.quote(os.path.join(bin_dir, "gt_bridge"))
    notice_cmd = f'{MARK_NOTICE} [ -x {b} ] && {b} notice 2>/dev/null | head -c 1900; exit 0'
    lock = {"type": "command", "command": lock_cmd, "timeout": 10}
    if block:
        lock["onFailure"] = "block"
    return {"UserPromptSubmit": [{"hooks": [lock]}, {"hooks": [{"type": "command", "command": notice_cmd, "timeout": 10}]}],
            "PreToolUse": [{"hooks": [dict(lock)]}]}


def our_hook(h):
    return isinstance(h, dict) and str(h.get("command", "")).startswith((MARK_LOCK, MARK_NOTICE))


def ours(entry):
    if not isinstance(entry, dict) or not isinstance(entry.get("hooks"), list):
        return False
    return any(our_hook(h) for h in entry["hooks"])


def strip_ours(entries):
    """The entries with ONLY the bridge's own hook objects removed. An entry is dropped only when removing ours empties it;
    the user's hooks, in the same entry or not, keep their order and every other key of the entry."""
    out = []
    for e in entries:
        if not ours(e):
            out.append(e)
            continue
        rest = [h for h in e["hooks"] if not our_hook(h)]
        if rest:
            out.append({**e, "hooks": rest})
    return out


def abs_path(v):
    """argparse type: ~ expanded, then made absolute against the cwd at install time. An empty value is refused."""
    if not v or not v.strip():
        raise argparse.ArgumentTypeError("an empty path is not allowed")
    return os.path.abspath(os.path.expanduser(v))


def backup_settings(path):
    """Copy settings.json to a backup name no other run can share (time to the microsecond, pid, counter), opened with O_EXCL so
    an existing backup, in particular the first one holding the pre-bridge file, is never overwritten."""
    with open(path, "rb") as fh:
        data = fh.read()
    now = time.time()
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now)) + f"-{int(now * 1e6) % 1000000:06d}-{os.getpid()}"
    for n in range(1000):
        backup = f"{path}.bak-agentbridge-{stamp}-{n}"
        try:
            fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        except FileExistsError:
            continue
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        shutil.copystat(path, backup)
        return backup
    raise SystemExit(f"refusing: could not pick a unique backup name for {path}; nothing changed")


def _read_settings(path):
    """(parsed, fingerprint) of settings.json; the fingerprint (mtime, size, sha256) is of the very bytes that were parsed."""
    path = os.path.realpath(path)
    if not os.path.exists(path):
        raise SystemExit(f"settings file not found: {path} (nothing changed)")
    try:
        with open(path, "rb") as fh:
            st, raw = os.fstat(fh.fileno()), fh.read()
        d = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError) as e:
        raise SystemExit(f"refusing: settings file {path} is not readable JSON ({type(e).__name__}); nothing changed")
    return d, (st.st_mtime_ns, st.st_size, hashlib.sha256(raw).hexdigest())


def _fingerprint(path):
    try:
        with open(path, "rb") as fh:
            st, raw = os.fstat(fh.fileno()), fh.read()
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size, hashlib.sha256(raw).hexdigest()


def _check_shape(d, path):
    """Every level the installer walks: settings an object, hooks an object, each event a list, each entry an object whose
    "hooks" is a list, each hook an object. Anything else is refused before any change."""
    bad = lambda where, what: SystemExit(f'refusing: {where} in settings file {path} is not {what}; fix it by hand, nothing changed')
    if not isinstance(d, dict):
        raise SystemExit(f"refusing: settings file {path} is not a JSON object; nothing changed")
    hooks = d.get("hooks", {})
    if not isinstance(hooks, dict):
        raise bad('"hooks"', "an object")
    for ev, entries in hooks.items():
        if not isinstance(entries, list):
            raise bad(f'"hooks.{ev}"', "a list")
        for i, e in enumerate(entries):
            if not isinstance(e, dict):
                raise bad(f'"hooks.{ev}[{i}]"', "an object")
            if not isinstance(e.get("hooks"), list):
                raise bad(f'"hooks.{ev}[{i}].hooks"', "a list")
            for j, h in enumerate(e["hooks"]):
                if not isinstance(h, dict):
                    raise bad(f'"hooks.{ev}[{i}].hooks[{j}]"', "an object")


def check_settings(path):
    """Refuse a settings.json this installer cannot edit safely, BEFORE anything is written. Returns the parsed file."""
    d, _ = _read_settings(path)
    _check_shape(d, os.path.realpath(path))
    return d


def _tmp_name(path):
    d, base = os.path.split(path)
    return os.path.join(d, f".{base}.agentbridge-{os.getpid()}-{os.urandom(6).hex()}.tmp")


def _fsync_dir(d):
    try:
        fd = os.open(d, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def atomic_write(path, data, mode, check=None):
    """Write bytes to path through a unique temp file in the same folder (O_EXCL), with `mode` set on it before the swap, the
    file then the folder fsynced. `check()` runs just before the swap and may refuse. The temp file never outlives a failure."""
    for _ in range(100):
        tmp = _tmp_name(path)
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
            break
        except FileExistsError:
            continue
    else:
        raise SystemExit(f"refusing: could not pick a unique temp name next to {path}; nothing changed")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fchmod(fh.fileno(), mode)
            os.fsync(fh.fileno())
        if check:
            check()
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    _fsync_dir(os.path.dirname(path))


def launchctl_cmd(home):
    """(path, why): the launchctl to call, or None with why = "temp" or "missing". In a home under the temp folder (a test)
    only a launchctl that itself lives under the temp folder is used, so a test never loads or unloads a real launchd job."""
    import tempfile
    exe = shutil.which("launchctl")
    if not exe:
        return None, "missing"
    try:
        home_real = os.path.realpath(home)
        exe_real = os.path.realpath(exe)
        temp_roots = [os.path.realpath(tempfile.gettempdir())]
        for root in ("/tmp", "/private/tmp", "/var/folders", "/private/var/folders"):
            if os.path.exists(root):
                temp_roots.append(os.path.realpath(root))
        def is_temp(path):
            for root in temp_roots:
                if path == root or path.startswith(root + os.sep):
                    return True
            return False
        if is_temp(home_real) and not is_temp(exe_real):
            return None, "temp"
    except (ValueError, OSError):
        return None, "temp"
    return exe, ""


LOCKNAME = ".gt_bridge_install.lock"
CREATED = []                    # folders and lock files this run made: a failed run removes them again
MADE = ".installed-folders.json"   # the folders an install made, for the uninstall


def jload_list(p):
    try:
        with open(p) as fh:
            v = json.load(fh)
        return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []
    except (OSError, ValueError):
        return []


def mkdirs(path, mode=0o777):
    missing = []
    p = os.path.abspath(path)
    while not os.path.exists(p):
        missing.append(p)
        p = os.path.dirname(p)
    os.makedirs(path, mode=mode, exist_ok=True)
    CREATED.extend(reversed(missing))


def undo_created():
    for p in reversed(CREATED):
        try:
            os.remove(p) if os.path.isfile(p) else os.rmdir(p)      # a folder goes only if it is empty again
        except OSError:
            pass


def temp_roots():
    import tempfile
    return {os.path.realpath(tempfile.gettempdir()) + os.sep, os.path.realpath("/tmp") + os.sep}


def check_temp_mix(paths):
    """Every path a run writes or removes is under the temp folder, or none is: a mix (a test home with a real LaunchAgents
    folder, say) is refused before anything is touched."""
    roots = temp_roots()
    under = {p: any((os.path.realpath(p) + os.sep).startswith(r) for r in roots) for p in paths}
    if len(set(under.values())) > 1:
        temp = [p for p, u in under.items() if u]
        real = [p for p, u in under.items() if not u]
        raise SystemExit("refusing: some paths are under the temp folder (" + ", ".join(temp) + ") and some are not ("
                         + ", ".join(real) + "); use all temp paths or none. nothing changed")


def take_lock(path, held):
    """An exclusive, non-blocking lock held until the process exits: a second install or uninstall stops at once."""
    d = os.path.dirname(path)
    if not os.path.isdir(d):
        return
    new = not os.path.lexists(path)
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0), 0o600)
    except OSError as e:
        raise SystemExit(f"refusing: cannot open the install lock {path} ({e.strerror}); nothing changed")
    if new:
        CREATED.append(path)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        raise SystemExit(f"refusing: another bridge install or uninstall is running (lock {path}); nothing changed, "
                         "re-run when it has finished")
    held.append(fd)


def plan_settings(path, home, bin_dir, block, remove):
    """Read, check and compute the edit WITHOUT writing: (real path, new content, fingerprint of what was read). Every refusal
    happens here, so callers can plan before they change anything else."""
    path = os.path.realpath(path)             # edit the real file, so a symlinked dotfile stays a symlink
    before, fp = _read_settings(path)
    _check_shape(before, path)
    after = json.loads(json.dumps(before))
    hooks = after.setdefault("hooks", {})
    want = hook_entries(home, bin_dir, block)
    for ev in ("UserPromptSubmit", "PreToolUse"):
        kept = strip_ours(hooks.get(ev, []))
        hooks[ev] = kept if remove else kept + want[ev]
        if not hooks[ev]:
            del hooks[ev]
    if not hooks:
        del after["hooks"]
    # nothing but our entries may change
    for k in set(before) | set(after):
        if k != "hooks" and before.get(k) != after.get(k):
            raise SystemExit(f"refusing: would change settings key {k}")
    for ev in set(before.get("hooks", {})) | set(after.get("hooks", {})):
        # every hook that is not the bridge's must still be there, in its entry, in order
        old = strip_ours(before.get("hooks", {}).get(ev, []))
        new = strip_ours(after.get("hooks", {}).get(ev, []))
        if old != new:
            raise SystemExit(f"refusing: would change other hooks under {ev}")
        mine = [h for e in after.get("hooks", {}).get(ev, []) for h in e["hooks"] if our_hook(h)]
        if remove and mine:
            raise SystemExit(f"refusing: bridge hooks would remain under {ev}")
    data = (json.dumps(after, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    json.loads(data.decode("utf-8"))          # must parse
    return path, data, fp


def commit_settings(plan):
    """Write a planned edit: refused (non-zero, nothing written) when the file changed since it was read; the original's mode
    is kept; a unique temp file is swapped in. Returns the backup's name."""
    path, data, fp = plan

    def unchanged():
        if _fingerprint(path) != fp:
            raise SystemExit(f"refusing: settings file {path} changed after it was read (another writer?); nothing written, re-run")
    unchanged()
    mode = os.stat(path).st_mode & 0o7777     # same permissions as the original, whatever the umask
    backup = backup_settings(path)
    try:
        atomic_write(path, data, mode, check=unchanged)
    except BaseException:
        try:
            getattr(os, "chflags", lambda *x: None)(backup, 0)   # copystat copied an immutable flag: clear it first
            os.unlink(backup)                 # nothing was written: do not leave a backup of a file that was not changed
        except OSError:
            pass
        raise
    return backup


def edit_settings(path, home, bin_dir, block, remove):
    return commit_settings(plan_settings(path, home, bin_dir, block, remove))


def human_only(home):
    """Friction, not a boundary: these installers change the hooks that enforce lockdown, so they refuse inside an agent session
    or without a terminal. (The test switch counts only when the state folder is under the temp folder.)"""
    import tempfile
    if os.environ.get("CLAUDECODE") or os.environ.get("CLAUDE_CODE_SESSION_ID"):
        sys.exit("refused: run this in a plain terminal, not inside an agent session")
    try:
        bypass = bool(os.environ.get("BRIDGE_TEST_NO_TTY")) and os.path.realpath(home).startswith(os.path.realpath(tempfile.gettempdir()) + os.sep)
    except (ValueError, OSError):
        bypass = False
    if not sys.stdin.isatty() and not bypass:
        sys.exit("refused: this needs a terminal (stdin is not one)")
    if not bypass:
        try:
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import gt_bridge
        except ImportError as e:                  # cannot look for an agent above this one: refuse, never wave it through
            sys.exit(f"refused: cannot check for an agent session ({e}); install the `cryptography` package for {sys.executable}")
        if gt_bridge.agent_ancestor():
            sys.exit("refused: run this in a plain terminal, not under an agent session")


def bootout(lc, target):
    """(ok, was_loaded, detail). A job that is not loaded counts as ok; any other failure means it may still be loaded."""
    r = subprocess.run([lc, "bootout", target], capture_output=True, text=True)
    if r.returncode == 0:
        return True, True, ""
    msg = (r.stderr or r.stdout or "").strip()
    if r.returncode in (3, 113) or re.search(r"no such process|could not find|not found", msg, re.I):
        return True, False, msg
    return False, True, msg or f"exit {r.returncode}"


def snapshot(paths):
    """{path: (bytes, mode)} for each existing regular file, {path: None} for each absent one; anything else is left out
    (and so never touched by restore)."""
    snap = {}
    for p in paths:
        if not os.path.lexists(p):
            snap[p] = None
        elif os.path.isfile(p) and not os.path.islink(p):
            with open(p, "rb") as fh:
                snap[p] = (fh.read(), os.stat(p).st_mode & 0o7777)
    return snap


def restore(snap):
    """Put every snapshotted file back as it was (absent ones removed). Returns the paths that could not be put back."""
    problems = []
    for p, v in snap.items():
        try:
            if v is None:
                if os.path.lexists(p):
                    os.remove(p)
            else:
                atomic_write(p, v[0], v[1])
        except (OSError, SystemExit):
            problems.append(p)
    return problems


def _err(e):
    if isinstance(e, SystemExit):
        return str(e.code) if e.code is not None else "exit"
    return f"{type(e).__name__}: {e}"


def restore_original(path, backup):
    """After the bridge's hooks are removed: when a backup this installer made holds the same settings, put its exact bytes
    back and drop every such backup; otherwise keep them. Returns what happened, for the user."""
    backups = sorted(glob.glob(path + ".bak-agentbridge-*"))
    try:
        with open(path, "rb") as fh:
            now = json.loads(fh.read())
        bare = lambda d: {k: v for k, v in d.items() if not (k == "hooks" and v == {})} if isinstance(d, dict) else d
        same = [b for b in backups if bare(json.loads(open(b, "rb").read())) == bare(now)]
    except (OSError, ValueError):
        same = []
    if not same:
        return f"backups kept (none matches the settings as they are now): {', '.join(backups)}"
    with open(same[0], "rb") as fh:
        atomic_write(path, fh.read(), os.stat(path).st_mode & 0o7777)
    for b in backups:
        os.remove(b)
    return "put back byte for byte from a backup holding the same settings; the bridge's backups are removed"


def uninstall(a, block, plist, domain):
    """Every check that can fail comes first (settings shape and the planned edit, then bootout); only then is anything removed.
    A failed bootout removes nothing. --no-launchd never calls launchctl, so it leaves the plist and the wrapper the job runs."""
    wrapper = os.path.join(a.bin, "gt_bridge")
    runner = os.path.join(a.home, "lib", "gt_bridge_runner.py")
    if os.path.lexists(os.path.join(a.home, "runner-settings.json")):
        sys.exit("refusing: the runner is installed (runner-settings.json); run this installer with --runner --uninstall first. "
                 "nothing changed")
    for rplist in glob.glob(os.path.join(a.agents, "*.plist")):            # any job, whatever its label, that runs this runner
        try:
            with open(rplist, "rb") as fh:
                runs = runner in plistlib.load(fh).get("ProgramArguments", [])
        except Exception:
            runs = False
        if runs:
            sys.exit(f"refusing: the runner is installed ({rplist}); run this installer with --runner --uninstall first. nothing changed")
    edit = not a.no_settings and os.path.exists(a.settings)
    plan = plan_settings(a.settings, a.home, a.bin, block, remove=True) if edit else None    # refuse before removing anything
    remove_files = [plist, wrapper]
    lc, was_loaded = None, False
    if a.no_launchd:
        if os.path.exists(plist):
            remove_files = []
            print(f"launchd: skipped (--no-launchd): left in place {plist} and {wrapper}, which the job runs (it may still be "
                  "loaded); run --uninstall without --no-launchd to unload and remove them")
    else:
        lc, why = a.lc
        if lc:
            ok, was_loaded, detail = bootout(lc, f"{domain}/{a.label}")
            if not ok:
                sys.exit(f"launchd: bootout FAILED ({detail}); the job {a.label} may be still loaded, so nothing was removed: "
                         f"{plist}, {wrapper} and the settings.json hooks are all left in place.\n"
                         f"retry: launchctl bootout {domain}/{a.label}  then re-run with --uninstall")
        else:
            print("launchd: skipped (temp home: the real launchctl is never called)")
    if plan is not None:
        try:
            backup = commit_settings(plan)
        except SystemExit as e:
            note = "the job was not unloaded"
            if was_loaded and lc and os.path.exists(plist):
                back = subprocess.run([lc, "bootstrap", domain, plist], capture_output=True, text=True).returncode == 0
                note = "the job was loaded again" if back else "the job is NOT loaded (it could not be loaded again)"
            sys.exit(f"{_err(e)}\nuninstall stopped: {note}; {plist} and {wrapper} are left in place; re-run with --uninstall")
        print("settings:", restore_original(plan[0], backup))
    full = bool(remove_files)                 # False: --no-launchd left a plist (and what it runs) in place
    if full:                                  # with --no-launchd and a plist left in place, the code the job runs stays too
        lib = os.path.join(a.home, "lib")              # a linked lib: the link goes, nothing is removed through it
        remove_files += ([lib] if os.path.islink(lib) else [os.path.join(lib, f) for f in FILES]) + \
            [os.path.join(a.home, "gt_bridge_hook.sh")]
    remove_files.append(os.path.join(a.home, LOCKNAME))
    if not a.no_settings:
        real = os.path.realpath(a.settings)
        remove_files.append(os.path.join(os.path.dirname(real), "." + os.path.basename(real) + LOCKNAME))
    left = []
    for f in remove_files:
        try:
            if os.path.lexists(f):
                os.remove(f)
        except OSError as e:
            left.append(f"{f} ({e.strerror})")
    if left:
        sys.exit("uninstall: could not remove " + ", ".join(left) + "; the job is unloaded and the hooks are removed; remove them by hand")
    made = jload_list(os.path.join(a.home, MADE))
    for f in ([os.path.join(a.home, MADE)] if full else []) + [os.path.join(a.home, "sync.log")]:   # the record stays
                                                                               # while --no-launchd leaves the plist behind
        if os.path.lexists(f):
            os.remove(f)
    for d in ("seen", "markers"):                  # the lock hook's session files: no hook, no use
        shutil.rmtree(os.path.join(a.home, d), ignore_errors=True)
    if not os.path.islink(os.path.join(a.home, "lib")):        # never through a linked lib
        shutil.rmtree(os.path.join(a.home, "lib", "__pycache__"), ignore_errors=True)   # left by an older wrapper
    for d in [os.path.join(a.home, "lib")] + sorted(made, key=len, reverse=True):
        try:
            os.rmdir(d)                            # only when empty
        except OSError:
            pass
    print("uninstalled. Kept on purpose, in", a.home + ": the keys, the repository clone, the outbox, the mail state, the evidence and decrypted archives, and the runner's "
          "runner.json, log and state files if it was ever installed")


def old_artifacts(previous):
    """The files of the install a previous plist ran: its wrapper, and the lib and hook script of the home that wrapper names."""
    if not previous:
        return []
    try:
        w = plistlib.loads(previous)["ProgramArguments"][0]
    except Exception:
        return []
    if not isinstance(w, str) or os.path.basename(w) != "gt_bridge":
        return []
    out = [w]
    try:
        with open(w) as fh:
            m = re.search(r'^\[ -n "\$BRIDGE_HOME" \] \|\| BRIDGE_HOME=(.*)$', fh.read(), re.M)
        home = shlex.split(m.group(1))[0] if m else None
    except (OSError, ValueError, IndexError):
        home = None
    if home:
        out += [os.path.join(home, "lib", f) for f in FILES] + [os.path.join(home, "gt_bridge_hook.sh")]
    return out


def install(a, block, plist, domain):
    """Every file this run changes (lib, hook script, wrapper, plist) is snapshotted before the first write; on any failure they
    are all put back as one unit and the previous job is loaded again, so a re-install never leaves old and new paths mixed.
    settings.json is planned (and refused) before anything is written, and written last, atomically."""
    plan = plan_settings(a.settings, a.home, a.bin, block, remove=False) if not a.no_settings else None
    lib = os.path.join(a.home, "lib")
    if os.path.islink(lib):                          # never written through: the code would land wherever it points
        sys.exit(f"refusing: {lib} is a link; the bridge never writes through it. Remove the link, then install again; "
                 "nothing changed")
    hook_sh = os.path.join(a.home, "gt_bridge_hook.sh")
    wrapper = os.path.join(a.bin, "gt_bridge")
    lc, why = a.lc
    use_launchd = not a.no_launchd and why != "temp"
    if not a.no_launchd and why == "temp":
        print("launchd: skipped (temp home: the real launchctl is never called)")
    snap = snapshot([os.path.join(lib, f) for f in FILES] + [hook_sh, wrapper] + ([plist] if use_launchd else []))
    previous = (snap.get(plist) or (None,))[0] if use_launchd else None
    stage = {"job": False}

    def fail(err):
        """End ALL OLD (every file put back, the previous job loaded again, settings.json untouched) or, when the old job
        cannot be loaded again, ALL REMOVED (plist, wrapper, lib, hook script and the bridge's hooks); never a mix."""
        stage["failed"] = True
        if not stage["job"] or not lc:
            problems = restore(snap)          # the job was never touched: everything old stays as it was
            note = "every file this run wrote was put back as it was" if not problems else "could NOT put back: " + ", ".join(problems)
            sys.exit(f"install FAILED: {err}\n{note}; the launchd job and settings.json were NOT changed by this run")
        subprocess.run([lc, "bootout", f"{domain}/{a.label}"], capture_output=True)    # unload this run's job first
        problems = restore(snap)
        if previous is not None and not problems:
            if subprocess.run([lc, "bootstrap", domain, plist], capture_output=True, text=True).returncode == 0:
                sys.exit(f"launchd: FAILED {err}\nevery file this run wrote was put back as it was; restored the previous {plist} "
                         "and loaded it again; settings.json was NOT changed by this run (the earlier install's hooks and job "
                         "are both still in place).\nfix the error and re-run")
            subprocess.run([lc, "bootout", f"{domain}/{a.label}"], capture_output=True)
        # ALL REMOVED: the old job cannot run, so nothing of the bridge may be left pointing at it
        targets = list(dict.fromkeys(list(snap) + [plist] + old_artifacts(previous)))
        left = []
        for f in targets:
            try:
                if os.path.lexists(f):
                    os.remove(f)
            except OSError as e:
                left.append(f"{f} ({e.strerror})")
        hooks_note = "settings.json had no bridge hooks."
        try:
            if not a.no_settings and any(ours(e) for ev in check_settings(a.settings).get("hooks", {}).values() for e in ev):
                b = edit_settings(a.settings, a.home, a.bin, block, remove=True)
                hooks_note = f"the bridge's hooks were REMOVED from settings.json (backup: {b})."
        except SystemExit as e:
            hooks_note = f"the bridge's hooks could NOT be removed from settings.json ({_err(e)}); run with --uninstall."
        sys.exit(f"launchd: FAILED {err}\n" + ("the previous job could not be loaded again, so " if previous is not None else "")
                 + "the bridge was REMOVED: its plist, wrapper, lib and hook script are gone"
                 + (" except " + ", ".join(left) if left else "") + f"; {hooks_note}\n"
                 "keys, repo clone and state are kept. fix the error and re-run the install")

    try:
        mkdirs(lib, mode=0o700)
        mkdirs(a.bin)
        for f in FILES:                                # a temp file and a rename: a link in the way is replaced,
            with open(os.path.join(HERE, f), "rb") as fh:  # never written through
                atomic_write(os.path.join(lib, f), fh.read(), 0o644)
        with open(os.path.join(HERE, "gt_bridge_hook.sh"), "rb") as fh:
            atomic_write(hook_sh, fh.read(), 0o755)
        atomic_write(wrapper, (f'#!/bin/sh\n[ -n "$BRIDGE_HOME" ] || BRIDGE_HOME={shlex.quote(a.home)}\nexport BRIDGE_HOME\n'
                               f'exec {shlex.quote(a.python)} -B {shlex.quote(os.path.join(lib, "gt_bridge.py"))} "$@"\n').encode(), 0o755)
        if use_launchd:
            # the launchd job first: if it fails to load, settings.json is never touched
            mkdirs(a.agents)
            stage["job"] = True
            buf = plistlib.dumps({"Label": a.label, "ProgramArguments": [wrapper, "sync", "--quiet"], "StartInterval": 30,
                                  "RunAtLoad": True, "StandardOutPath": os.path.join(a.home, "sync.log"),
                                  "StandardErrorPath": os.path.join(a.home, "sync.log"),
                                  "EnvironmentVariables": {"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"}})
            atomic_write(plist, buf, 0o644)
            subprocess.run([lc, "bootout", f"{domain}/{a.label}"], capture_output=True)
            r = subprocess.run([lc, "bootstrap", domain, plist], capture_output=True, text=True)
            if r.returncode != 0:
                fail(r.stderr.strip() or f"exit {r.returncode}")
            print("launchd: loaded")
        if plan is not None:
            print("settings backup:", commit_settings(plan))
    except (OSError, SystemExit) as e:
        if stage.get("failed"):
            raise                                 # fail() already rolled back
        fail(_err(e))
    print("hooks: onFailure=block" if block else "hooks: onFailure NOT set (Claude Code older than 2.1.295 or not found)")
    made = [p for p in CREATED if os.path.isdir(p)]                # parents included (~/.local for ~/.local/bin)
    old = jload_list(os.path.join(a.home, MADE))
    if made or old:                            # the folders an uninstall may remove again when they are empty
        atomic_write(os.path.join(a.home, MADE), json.dumps(sorted(set(old) | set(made))).encode(), 0o600)
    print("installed to", a.home, "and", wrapper)
    if os.path.realpath(a.bin) not in {os.path.realpath(p) for p in os.environ.get("PATH", "").split(os.pathsep) if p}:
        print(f"note: {a.bin} is not on your PATH; add it, or call {wrapper} by its full path where these notes say `gt_bridge`")


def read_engine(a, runner):
    """runner-engine.json for --engine: the template name only, checked by the runner's own rules, then by
    verify_translator and by starting one session for the template with /usr/bin/true as the child (engine_ready). No
    path is taken from an argument and no token is read or stored: each run gets its own from its own translator."""
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,30}", a.engine):
        sys.exit("refusing: --engine takes a translator template name such as openai; nothing changed")
    if not shutil.which("node"):
        sys.exit("refusing: node is not installed (the translator needs Node 18 or newer); nothing changed")
    engine = {"provider": a.engine}
    if not runner.engine_ok(engine):
        sys.exit("refusing: not a template name; nothing changed")
    why = runner.engine_ready(engine)
    if why:
        sys.exit(f"refusing: {why}; nothing changed")
    return engine


def install_runner(a, plist, domain):
    """Settings and plist are snapshotted first; on a failed load both are put back and the previous job loaded again."""
    sys.path.insert(0, HERE)
    import gt_bridge_runner as runner
    lib = os.path.join(a.home, "lib")
    if os.path.islink(lib):                          # the job would run whatever the link points at
        sys.exit(f"refusing: {lib} is a link; remove it and install the mailbox again; nothing changed")
    if not all(os.path.exists(os.path.join(lib, f)) for f in FILES):
        sys.exit(f"refusing: the mailbox is not installed in {a.home} (run this installer without --runner first); nothing changed")
    bad = [d for d in a.allow_domain if not runner.domain_ok(d)]
    if bad:
        sys.exit("refusing: not a plain host name: " + ", ".join(bad) + "; nothing changed")
    engine = read_engine(a, runner) if a.engine else None
    settings, cfg = os.path.join(a.home, "runner-settings.json"), os.path.join(a.home, "runner.json")
    engine_file = os.path.join(a.home, "runner-engine.json")
    snap = snapshot([settings, cfg, engine_file])
    data = json.dumps(runner.settings(os.path.expanduser("~"), os.getuid(), a.allow_domain), indent=1).encode()
    try:
        atomic_write(settings, data, 0o600)
        if engine:
            atomic_write(engine_file, json.dumps(engine, indent=1, sort_keys=True).encode(), 0o600)
        elif os.path.lexists(engine_file):            # an install without --engine runs on the sign-in again
            os.remove(engine_file)
        if not os.path.exists(cfg):
            atomic_write(cfg, json.dumps(RUNNER_DEFAULT, indent=1).encode(), 0o600)
            print("wrote runner.json with no senders: nothing runs until you list a sender in it")
        print("billing: ANTHROPIC_API_KEY is set: runs bill per token (set allow_api_key only if you mean it)"
              if os.environ.get("ANTHROPIC_API_KEY") and (json.load(open(cfg)) or {}).get("allow_api_key") is True else
              "billing: plan login; ANTHROPIC_API_KEY is set here but the runner ignores it (allow_api_key is not true)"
              if os.environ.get("ANTHROPIC_API_KEY") else "billing: plan login (no API key in the runner's environment)")
    except OSError as e:
        restore(snap)
        sys.exit(f"install FAILED: {_err(e)}; runner-settings.json, runner-engine.json and runner.json were put back")
    print(retired_tick_text(domain, a.label))
    print("runner settings:", settings, "| kill switch: touch", os.path.join(a.home, "runner.disabled"))


OLD_RUNNER_LABELS = ("com.goldenthread.bridge-runner",)


def retired_tick_text(domain, label=None):
    """What the owner runs once: the runner no longer ticks under launchd (0.23.0, D2). This installer never runs
    launchctl for it; it only prints the lines."""
    labels = list(dict.fromkeys(([label] if label else []) + list(OLD_RUNNER_LABELS)))
    return ("runner: no launchd job (there is no standing runner). Runs happen only inside a run window: from inside a "
            "Claude Code session, gt_anchor.py open --hours H, then gt_bridge_runner.py serve in its background.\n"
            "If an older release loaded a runner tick, remove it once (BREAKING, 0.23.0):\n"
            + "\n".join(f"  launchctl bootout {domain}/{x}" for x in labels))


def uninstall_runner(a, plist, domain):
    lc, why = a.lc
    files = [os.path.join(a.home, n) for n in ("runner-settings.json", "runner-settings.run.json", "runner-engine.json", "runner.err",
                                               "runner.lock")]
    if a.no_launchd or not lc:
        print("launchd: skipped" + (" (--no-launchd)" if a.no_launchd else " (temp home)"))
        if a.no_launchd and os.path.lexists(plist):     # the job may still be loaded: its plist stays, the settings go (nothing runs)
            print(f"left in place: {plist}; run --runner --uninstall without --no-launchd to unload and remove it")
        else:
            files.append(plist)
    else:
        ok, _, detail = bootout(lc, f"{domain}/{a.label}")
        if not ok:
            sys.exit(f"launchd: bootout FAILED ({detail}); nothing was removed. retry: launchctl bootout {domain}/{a.label}")
        files.append(plist)
    for f in files:
        if os.path.lexists(f):
            os.remove(f)
    print("runner removed (kept: runner.json, runner.log and the runner's state files runner-state.json, runner-spend.json, runs.json)")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--home", type=abs_path, default=os.path.expanduser("~/.agent-bridge"))
    p.add_argument("--bin", type=abs_path, default=os.path.expanduser("~/.local/bin"))
    p.add_argument("--settings", type=abs_path, default=os.path.expanduser("~/.claude/settings.json"))
    p.add_argument("--agents", type=abs_path, default=os.path.expanduser("~/Library/LaunchAgents"))
    p.add_argument("--label")
    p.add_argument("--python", default=sys.executable)
    p.add_argument("--no-launchd", action="store_true")
    p.add_argument("--no-settings", action="store_true")
    p.add_argument("--uninstall", action="store_true")
    p.add_argument("--runner", action="store_true")
    p.add_argument("--allow-domain", action="append", default=[])
    p.add_argument("--engine")
    a = p.parse_args()
    if a.engine and not (a.runner and not a.uninstall):
        sys.exit("refusing: --engine goes with --runner (install); nothing changed")
    human_only(a.home)
    try:
        crypto = a.uninstall or subprocess.run([a.python, "-c", "import cryptography"], capture_output=True).returncode == 0
    except OSError:
        print(f"refusing: no Python interpreter at {a.python}; nothing changed", file=sys.stderr)
        sys.exit(4)
    if not crypto:
        sys.exit(f"refusing: {a.python} has no `cryptography` package, which the bridge needs "
                 f"(`{a.python} -m pip install cryptography`, or pass --python); nothing changed")
    if a.runner:
        a.label = a.label or "com.goldenthread.bridge-runner"
        plist = os.path.join(a.agents, a.label + ".plist")
        check_temp_mix([a.home] + ([] if a.no_launchd else [a.agents]))
        a.lc = (None, "") if a.no_launchd else launchctl_cmd(a.home)
        if not a.no_launchd and a.lc[1] == "missing":
            sys.exit("refusing: launchctl not found; nothing changed. re-run where launchctl exists, or with --no-launchd")
        held = []
        take_lock(os.path.join(a.home, LOCKNAME), held)
        finish(lambda: (uninstall_runner if a.uninstall else install_runner)(a, plist, f"gui/{os.getuid()}"))
        return
    a.label = a.label or "com.goldenthread.bridge"
    ver = claude_version()
    block = bool(ver and ver >= (2, 1, 295))
    plist = os.path.join(a.agents, a.label + ".plist")
    domain = f"gui/{os.getuid()}"
    # every check that needs no change comes first: the temp/real mix, launchctl, then the locks
    paths = [a.home, a.bin] + ([] if a.no_launchd else [a.agents])
    if not a.no_settings:
        paths += [os.path.realpath(a.settings), os.path.dirname(os.path.realpath(a.settings))]      # the backups sit beside it
    check_temp_mix(paths)
    a.lc = (None, "") if a.no_launchd else launchctl_cmd(a.home)
    if not a.no_launchd and a.lc[1] == "missing":
        sys.exit("refusing: launchctl not found, so the launchd job cannot be " + ("unloaded" if a.uninstall else "loaded")
                 + "; nothing changed. re-run where launchctl exists, or with --no-launchd")
    held = []
    if not a.no_settings:
        real = os.path.realpath(a.settings)
        take_lock(os.path.join(os.path.dirname(real), "." + os.path.basename(real) + LOCKNAME), held)
    if not a.uninstall:
        mkdirs(a.home, mode=0o700)
        if os.stat(a.home).st_uid == os.getuid():
            os.chmod(a.home, 0o700)                 # an existing home stays private too (others never read the mail state)
    take_lock(os.path.join(a.home, LOCKNAME), held)
    finish(lambda: uninstall(a, block, plist, domain) if a.uninstall else install(a, block, plist, domain))


def finish(step):
    """Run one install step; a failure removes the folders and lock files this run made, so the machine is as it was."""
    try:
        step()
    except SystemExit as e:
        if e.code not in (0, None):
            undo_created()
        raise

if __name__ == "__main__":
    main()
