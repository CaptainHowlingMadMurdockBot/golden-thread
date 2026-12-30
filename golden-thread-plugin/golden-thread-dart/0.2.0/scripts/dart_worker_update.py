"""A build worker updates itself: deregister, stop, install, validate, confirm, start, register.

run_update(do)            -- drive the steps in order through do(step) -> bool.
worker_steps(home, cmds)  -- build a do() for a real worker home.
main()                    -- "once [--home H]": update if gt-incoming/ready differs from installed.
                             "check [--home H]": is there a new build (exit 0 yes, 3 no, 1 unusable commands).
                             "step NAME [--home H]": run exactly one step (the workflow drives the order).
                             "auto [--home H]": if there is a new build, run the dart-worker-update workflow from its tree.
                             "setup [--home H]": install this script, default commands.json and the systemd user units
                                                 (on a Mac also a launchd agent; nothing is loaded or enabled).
                             "verify --tree T [--home H]": are the installed hook scripts identical to the tree's.
                             "ready [--python 3.12] [--module NAME]... [--tool NAME]... [--home H]": may this worker
                                                 take work (exit 0 yes, 3 no with a "why", 2 bad argument).
                                                 Read-only: it writes nothing.

Command argv elements may use "{tree}", "{commit}" and "{home}"; they are replaced when the step runs.

The "stop" step first waits for home/.gt-jobs to be empty or absent.

Stdlib only. Commands are argv lists run without a shell. Nothing here stops a
process by name pattern: stopping is whatever the configured "stop" command does.
"""
import argparse
import json
import os
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
import time

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX
    fcntl = None

ORDER = ("deregister", "stop", "install", "validate", "confirm", "start", "register")
STEP_TIMEOUT = 1800
WORKER_DIR = ".gt-worker"
JOBS_DIR = ".gt-jobs"
STEP_NAMES = ("deregister", "stop", "install", "validate", "repair", "confirm", "start", "register")
COMMIT_RE = re.compile(r"[0-9a-f]{6,40}")
VERSION_RE = re.compile(r"[0-9]+(\.[0-9]+)*")
SCRIPT_NAME = "dart_worker_update.py"
UNIT_NAME = "gt-worker-update"
ENABLE_COMMAND = "systemctl --user enable --now " + UNIT_NAME + ".path"
LAUNCHD_LABEL = "com.goldenthread.worker-update"
PY_VERSION_RE = re.compile(r"[0-9]+[.][0-9]+")
MODULE_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.]*")
TOOL_RE = re.compile(r"[A-Za-z0-9._+-]+")
PROBE_TIMEOUT = 120
MODULE_PROBE = (
    "import importlib.util, sys\n"
    "try:\n"
    "    found = importlib.util.find_spec(sys.argv[1]) is not None\n"
    "except Exception:\n"
    "    found = False\n"
    "sys.exit(0 if found else 1)\n"
)

DEFAULT_COMMANDS = {
    "stop": ["true"],
    "start": ["true"],
    "confirm": ["true"],
    "install": ["bash", "{tree}/install.sh", "--with", "dart", "--with", "workflow", "--no-vault", "--accept-defaults"],
    "repair": ["bash", "{tree}/install.sh", "--with", "dart", "--with", "workflow", "--no-vault", "--accept-defaults"],
    "validate": ["python3", "-B", "{home}/.gt-worker/" + SCRIPT_NAME, "verify",
                 "--tree", "{tree}", "--home", "{home}"],
}

PATH_UNIT = """[Unit]
Description=Watch for a pushed golden-thread build

[Path]
PathChanged=%h/gt-incoming/ready

[Install]
WantedBy=default.target
"""

SERVICE_UNIT = """[Unit]
Description=Update this golden-thread build worker

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 -B %h/.gt-worker/dart_worker_update.py auto
SuccessExitStatus=3
TimeoutStartSec=infinity
"""


def _valid_commit(text):
    return isinstance(text, str) and COMMIT_RE.fullmatch(text) is not None


def _tree_for(home, commit):
    """The pushed tree for `commit`: its golden-thread-plugin folder if there is one."""
    base = os.path.join(home, "gt-incoming", "trees", commit)
    plugin = os.path.join(base, "golden-thread-plugin")
    return plugin if os.path.isdir(plugin) else base


def _highest_version(parent):
    """Name of the highest dotted-numeric version folder in `parent`, or ""."""
    try:
        names = os.listdir(parent)
    except OSError:
        return ""
    best_key, best = None, ""
    for name in names:
        if not VERSION_RE.fullmatch(name) or not os.path.isdir(os.path.join(parent, name)):
            continue
        key = tuple(int(p) for p in name.split("."))
        if best_key is None or key > best_key:
            best_key, best = key, name
    return best


def run_update(do):
    """Run the update steps in order. Returns {"ok": bool, "failed": step}."""
    for step in ("deregister", "stop"):
        if not do(step):
            return {"ok": False, "failed": step}

    # install, then validate; a failure of either gets one repair and one more validate.
    healthy = do("install") and do("validate")
    if not healthy:
        if not (do("repair") and do("validate")):
            # The worker stays deregistered: no start, no register.
            return {"ok": False, "failed": "validate"}

    for step in ("confirm", "start", "register"):
        if not do(step):
            return {"ok": False, "failed": step}
    return {"ok": True, "failed": ""}


def _child_output():
    """Send command output to our stderr so stdout stays one JSON line."""
    try:
        return sys.stderr.fileno()
    except (AttributeError, OSError, ValueError):
        return subprocess.DEVNULL


def _jobs_running(home):
    """True while home/.gt-jobs holds anything. An unreadable jobs dir counts as running."""
    try:
        return bool(os.listdir(os.path.join(home, JOBS_DIR)))
    except FileNotFoundError:
        return False
    except OSError:
        return True


def worker_steps(home, commands, job_wait=3000, poll=5):
    """Return do(step) -> bool for the worker living in `home`.

    "stop" waits up to `job_wait` seconds (checking every `poll`) for running jobs
    to finish; if they have not, it fails without running the stop command.
    """
    commands = commands if isinstance(commands, dict) else {}
    worker_dir = os.path.join(home, WORKER_DIR)
    marker = os.path.join(worker_dir, "updating")

    def jobs_done():
        deadline = time.monotonic() + job_wait
        while _jobs_running(home):
            left = deadline - time.monotonic()
            if left <= 0:
                return False
            time.sleep(max(0.01, min(poll, left)))
        return True

    def do(step):
        if step == "deregister":
            try:
                os.makedirs(worker_dir, exist_ok=True)
                with open(marker, "w", encoding="utf-8") as fh:
                    fh.write("updating\n")
            except OSError:
                return False
            return True
        if step == "register":
            try:
                os.remove(marker)
            except FileNotFoundError:
                pass
            except OSError:
                return False
            return True

        if step == "stop" and not jobs_done():
            return False

        argv = commands.get(step)
        if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
            return False  # a step with no (usable) command has not succeeded

        ready = _read_text(os.path.join(home, "gt-incoming", "ready"))
        commit = ready if _valid_commit(ready) else ""
        if not commit and any("{tree}" in a or "{commit}" in a for a in argv):
            return False  # nothing valid to substitute: do not run
        tree = _tree_for(home, commit) if commit else ""
        argv = [a.replace("{tree}", tree).replace("{commit}", commit).replace("{home}", home)
                for a in argv]
        try:
            proc = subprocess.run(
                argv,
                shell=False,
                timeout=STEP_TIMEOUT,
                stdin=subprocess.DEVNULL,
                stdout=_child_output(),
            )
        except (OSError, ValueError, subprocess.SubprocessError):
            return False
        return proc.returncode == 0

    return do


def _read_text(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def _write_atomic(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def once(home):
    """One update pass. Returns the result dict that main() prints."""
    worker_dir = os.path.join(home, WORKER_DIR)
    os.makedirs(worker_dir, exist_ok=True)
    installed_path = os.path.join(worker_dir, "installed")

    lock_fh = open(os.path.join(worker_dir, "update.lock"), "a+")
    try:
        if fcntl is None:
            return {"ok": False, "failed": "lock", "updated": False,
                    "error": "file locking unavailable on this platform"}
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return {"ok": False, "failed": "lock", "updated": False,
                    "error": "another update is running"}

        ready = _read_text(os.path.join(home, "gt-incoming", "ready"))
        if not ready or ready == _read_text(installed_path):
            return {"ok": True, "failed": "", "updated": False, "commit": ready}

        try:
            with open(os.path.join(worker_dir, "commands.json"), "r", encoding="utf-8") as fh:
                commands = json.load(fh)
            if not isinstance(commands, dict):
                raise ValueError("commands.json must be an object of step -> argv list")
        except (OSError, ValueError) as exc:
            # Do not deregister a worker we have no way of bringing back.
            return {"ok": False, "failed": "commands", "updated": False,
                    "commit": ready, "error": str(exc)}

        out = dict(run_update(worker_steps(home, commands)))
        out["commit"] = ready
        out["updated"] = False
        if out["ok"]:
            try:
                _write_atomic(installed_path, ready + "\n")
                out["updated"] = True
            except OSError as exc:
                out.update(ok=False, failed="installed", error=str(exc))
        return out
    finally:
        lock_fh.close()  # closing releases the flock


def _load_commands(worker_dir):
    """Return the commands.json object; raises OSError or ValueError if it is unusable."""
    with open(os.path.join(worker_dir, "commands.json"), "r", encoding="utf-8") as fh:
        commands = json.load(fh)
    if not isinstance(commands, dict):
        raise ValueError("commands.json must be an object of step -> argv list")
    return commands


def check(home):
    """Is there a new build? Returns (exit code, result dict): 0 new, 3 nothing new, 1 unusable commands."""
    worker_dir = os.path.join(home, WORKER_DIR)
    ready = _read_text(os.path.join(home, "gt-incoming", "ready"))
    if not ready or ready == _read_text(os.path.join(worker_dir, "installed")):
        return 3, {"ok": True, "commit": ready, "new": False}
    try:
        _load_commands(worker_dir)
    except (OSError, ValueError) as exc:
        return 1, {"ok": False, "commit": ready, "new": True, "error": str(exc)}
    return 0, {"ok": True, "commit": ready, "new": True}


def step(home, name):
    """Run exactly one step. A successful confirm records the ready commit as installed."""
    worker_dir = os.path.join(home, WORKER_DIR)
    os.makedirs(worker_dir, exist_ok=True)

    lock_fh = open(os.path.join(worker_dir, "update.lock"), "a+")
    try:
        if fcntl is None:
            return {"ok": False, "step": name, "error": "file locking unavailable on this platform"}
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return {"ok": False, "step": name, "error": "another update is running"}

        try:
            commands = _load_commands(worker_dir)
        except (OSError, ValueError):
            commands = {}  # deregister and register need no command; every other step fails

        ready = _read_text(os.path.join(home, "gt-incoming", "ready"))
        if name == "confirm" and not ready:
            return {"ok": False, "step": name, "error": "no build is ready to confirm"}

        ok = bool(worker_steps(home, commands)(name))
        out = {"ok": ok, "step": name}
        if ok and name == "confirm":
            try:
                _write_atomic(os.path.join(worker_dir, "installed"), ready + "\n")
            except OSError as exc:
                out.update(ok=False, error=str(exc))
        return out
    finally:
        lock_fh.close()  # closing releases the flock


def auto(home):
    """If a new build is ready, run the dart-worker-update workflow from its tree.

    Returns (exit code, result dict): 3 nothing new, 1 unusable/failed, 0 updated.
    """
    code, out = check(home)
    if code != 0:
        return code, out
    commit = out.get("commit", "")
    if not _valid_commit(commit):
        return 1, {"ok": False, "commit": commit, "new": True,
                   "error": "gt-incoming/ready is not a commit id"}

    tree = _tree_for(home, commit)
    wf_dir = os.path.join(tree, "golden-thread-workflow")
    version = _highest_version(wf_dir)
    script = os.path.join(wf_dir, version, "scripts", "gt_workflow.py")
    if not version or not os.path.isfile(script):
        return 1, {"ok": False, "commit": commit,
                   "error": "no golden-thread-workflow gt_workflow.py in " + tree}

    env = dict(os.environ)
    env["HOME"] = home
    env.pop("GT_WORKFLOW_CORE_SCRIPTS", None)
    try:
        subprocess.run(
            [sys.executable, "-B", script, "run", "dart-worker-update"],
            shell=False,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=_child_output(),
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        pass  # the outcome is judged by what is on disk, below

    worker_dir = os.path.join(home, WORKER_DIR)
    installed = _read_text(os.path.join(worker_dir, "installed"))
    ok = installed == commit and not os.path.lexists(os.path.join(worker_dir, "updating"))
    return (0 if ok else 1), {"ok": ok, "commit": commit}


def _launch_agent(home):
    """The launchd agent (a plistlib dict) that runs "auto" when gt-incoming/ready changes."""
    worker_dir = os.path.join(home, WORKER_DIR)
    return {
        "Label": LAUNCHD_LABEL,
        "ProgramArguments": ["/usr/bin/python3", "-B", os.path.join(worker_dir, SCRIPT_NAME),
                             "auto", "--home", home],
        "WatchPaths": [os.path.join(home, "gt-incoming", "ready")],
        "RunAtLoad": False,
        "StandardOutPath": os.path.join(worker_dir, "launchd.out.log"),
        "StandardErrorPath": os.path.join(worker_dir, "launchd.err.log"),
    }


def setup(home):
    """Install this script, a default commands.json and the systemd user units. Enables nothing.

    On a Mac it also writes a launchd agent plist and answers with "enable_mac".
    """
    enable_mac = ""
    try:
        worker_dir = os.path.join(home, WORKER_DIR)
        os.makedirs(worker_dir, exist_ok=True)

        src = os.path.abspath(__file__)
        dest = os.path.join(worker_dir, SCRIPT_NAME)
        if not (os.path.exists(dest) and os.path.samefile(src, dest)):
            tmp = dest + ".tmp"
            shutil.copyfile(src, tmp)
            os.replace(tmp, dest)

        commands_path = os.path.join(worker_dir, "commands.json")
        if not os.path.lexists(commands_path):
            _write_atomic(commands_path, json.dumps(DEFAULT_COMMANDS, indent=2, sort_keys=True) + "\n")

        unit_dir = os.path.join(home, ".config", "systemd", "user")
        os.makedirs(unit_dir, exist_ok=True)
        _write_atomic(os.path.join(unit_dir, UNIT_NAME + ".path"), PATH_UNIT)
        _write_atomic(os.path.join(unit_dir, UNIT_NAME + ".service"), SERVICE_UNIT)

        if sys.platform == "darwin":
            abs_home = os.path.abspath(home)
            agent_dir = os.path.join(abs_home, "Library", "LaunchAgents")
            os.makedirs(agent_dir, exist_ok=True)
            plist_path = os.path.join(agent_dir, LAUNCHD_LABEL + ".plist")
            text = plistlib.dumps(_launch_agent(abs_home), fmt=plistlib.FMT_XML).decode("utf-8")
            _write_atomic(plist_path, text)
            enable_mac = "launchctl bootstrap gui/$(id -u) " + shlex.quote(plist_path)
    except OSError as exc:
        return 1, {"ok": False, "enable": ENABLE_COMMAND, "error": str(exc)}
    out = {"ok": True, "enable": ENABLE_COMMAND}
    if enable_mac:
        out["enable_mac"] = enable_mac
    return 0, out


def verify(tree, home):
    """Are the hook scripts installed in `home` byte-identical to the ones in `tree`?"""
    dart_dir = os.path.join(tree, "golden-thread-dart")
    version = _highest_version(dart_dir)
    if not version:
        return 1, {"ok": False, "error": "no golden-thread-dart version in " + tree}
    base = os.path.join(dart_dir, version)
    try:
        with open(os.path.join(base, "module.json"), "r", encoding="utf-8") as fh:
            module = json.load(fh)
    except (OSError, ValueError) as exc:
        return 1, {"ok": False, "error": "module.json: " + str(exc)}
    names = module.get("hookdir_scripts") if isinstance(module, dict) else None
    if not isinstance(names, list) or not names:
        return 1, {"ok": False, "error": "module.json lists no hookdir_scripts"}

    hooks = os.path.join(home, ".claude", "golden-thread", "hooks")
    for name in names:
        leaf = os.path.basename(name) if isinstance(name, str) else ""
        if not leaf:
            return 1, {"ok": False, "first": str(name),
                       "error": "hookdir_scripts entry is not a script name: %r" % (name,)}
        try:
            with open(os.path.join(base, "scripts", leaf), "rb") as fh:
                want = fh.read()
        except OSError:
            return 1, {"ok": False, "first": leaf, "error": leaf + ": missing from the tree"}
        try:
            with open(os.path.join(hooks, leaf), "rb") as fh:
                have = fh.read()
        except OSError:
            return 1, {"ok": False, "first": leaf, "error": leaf + ": not installed in the hooks folder"}
        if want != have:
            return 1, {"ok": False, "first": leaf, "error": leaf + ": differs from the tree"}
    return 0, {"ok": True, "checked": len(names), "version": version}


def _lock_held(lock_path):
    """Is the update lock held by another process? Never creates or writes the file."""
    try:
        fh = open(lock_path, "rb")
    except FileNotFoundError:
        return False
    except OSError:
        return True  # a lock we cannot look at is not known to be free
    try:
        if fcntl is None:
            return False
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        return False
    finally:
        fh.close()  # closing releases the flock at once


def _module_found(exe, name):
    """Can the python at `exe` find module `name`? Runs an argv list, no shell."""
    try:
        proc = subprocess.run(
            [exe, "-B", "-c", MODULE_PROBE, name],
            shell=False,
            timeout=PROBE_TIMEOUT,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


def ready(home, python=None, modules=(), tools=()):
    """May this build worker take work? Returns (exit code, result dict). Writes nothing.

    0 ready; 3 not ready, with "why" and "detail"; 2 a bad argument (nothing runs).
    """
    modules = list(modules or ())
    tools = list(tools or ())
    if python is not None and not (isinstance(python, str) and PY_VERSION_RE.fullmatch(python)):
        return 2, {"ok": False, "error": "not a python version (X.Y): %r" % (python,)}
    for name in modules:
        if not (isinstance(name, str) and MODULE_RE.fullmatch(name)):
            return 2, {"ok": False, "error": "not a module name: %r" % (name,)}
    for name in tools:
        if not (isinstance(name, str) and TOOL_RE.fullmatch(name)):
            return 2, {"ok": False, "error": "not a tool name: %r" % (name,)}

    def refuse(why, detail):
        return 3, {"ok": False, "why": why, "detail": str(detail)}

    worker_dir = os.path.join(home, WORKER_DIR)
    if _lock_held(os.path.join(worker_dir, "update.lock")):
        return refuse("updating", "an update is running (update.lock is held)")

    pushed = _read_text(os.path.join(home, "gt-incoming", "ready"))
    installed = _read_text(os.path.join(worker_dir, "installed"))
    if not pushed:
        return refuse("no build", "gt-incoming/ready is missing or empty")
    if not installed:
        return refuse("no build", ".gt-worker/installed is missing or empty")
    if pushed != installed:
        return refuse("behind", "installed %s but %s is ready" % (installed, pushed))

    if not _valid_commit(pushed):
        return refuse("code", "gt-incoming/ready is not a commit id")
    code, checked = verify(_tree_for(home, pushed), home)
    if code != 0:
        return refuse("code", checked.get("error") or "installed hook scripts do not match the tree")

    exe = sys.executable
    if python is not None:
        exe = shutil.which("python" + python)
        if not exe:
            return refuse("python", "python" + python + " is not on PATH")
    for name in modules:
        if not exe or not _module_found(exe, name):
            return refuse("module", "module " + name + " cannot be found by " + str(exe or "python"))
    for name in tools:
        if shutil.which(name) is None:
            return refuse("tool", name + " is not on PATH")

    return 0, {"ok": True, "commit": pushed, "version": checked.get("version", "")}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Update this build worker.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_once = sub.add_parser("once", help="update once if a new commit is ready")
    p_once.add_argument("--home", default=os.path.expanduser("~"))
    p_check = sub.add_parser("check", help="is there a new build (exit 0 yes, 3 no, 1 unusable commands)")
    p_check.add_argument("--home", default=os.path.expanduser("~"))
    p_step = sub.add_parser("step", help="run exactly one update step")
    p_step.add_argument("name", choices=STEP_NAMES)
    p_step.add_argument("--home", default=os.path.expanduser("~"))
    p_auto = sub.add_parser("auto", help="update through the workflow if a new build is ready")
    p_auto.add_argument("--home", default=os.path.expanduser("~"))
    p_setup = sub.add_parser("setup", help="install this script, commands.json and systemd user units")
    p_setup.add_argument("--home", default=os.path.expanduser("~"))
    p_verify = sub.add_parser("verify", help="are the installed hook scripts identical to the tree's")
    p_verify.add_argument("--tree", required=True)
    p_verify.add_argument("--home", default=os.path.expanduser("~"))
    p_ready = sub.add_parser("ready", help="may this worker take work (exit 0 yes, 3 no, 2 bad argument)")
    p_ready.add_argument("--python", default=None, metavar="X.Y")
    p_ready.add_argument("--module", action="append", default=[], metavar="NAME")
    p_ready.add_argument("--tool", action="append", default=[], metavar="NAME")
    p_ready.add_argument("--home", default=os.path.expanduser("~"))
    args = parser.parse_args(argv)

    home = os.path.abspath(args.home)
    if args.cmd == "check":
        code, out = check(home)
    elif args.cmd == "auto":
        code, out = auto(home)
    elif args.cmd == "setup":
        code, out = setup(home)
    elif args.cmd == "verify":
        code, out = verify(os.path.abspath(args.tree), home)
    elif args.cmd == "ready":
        code, out = ready(home, python=args.python, modules=args.module, tools=args.tool)
    elif args.cmd == "step":
        out = step(home, args.name)
        code = 0 if out.get("ok") else 1
    else:
        out = once(home)
        code = 0 if out.get("ok") else 1
    print(json.dumps(out, sort_keys=True))
    sys.stdout.flush()
    return code


if __name__ == "__main__":
    sys.exit(main())
