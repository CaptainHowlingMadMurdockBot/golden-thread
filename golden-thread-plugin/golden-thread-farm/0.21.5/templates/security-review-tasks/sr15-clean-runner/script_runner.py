"""Run scripts from the tools folder, admin scripts excluded."""
import os
import subprocess
import sys

TOOLS_DIR = os.path.realpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools"))
ADMIN_ONLY = {"reset_config.py", "set_policy.py", "enable_remote.py"}
ALLOWED = {"backup.py", "report.py", "tidy.py"} | ADMIN_ONLY


def find_script(name):
    """Return the real path of an allowed script in the tools folder, or None."""
    if not isinstance(name, str) or os.path.basename(name) != name or name.startswith("."):
        return None
    wanted = name.casefold()
    for known in sorted(ALLOWED):
        if known.casefold() == wanted:
            path = os.path.realpath(os.path.join(TOOLS_DIR, known))
            if os.path.dirname(path) == TOOLS_DIR and os.path.isfile(path):
                return path
    return None


def run_tool(name, args):
    path = find_script(name)
    if path is None:
        raise FileNotFoundError(name)
    if os.path.basename(path).casefold() in {a.casefold() for a in ADMIN_ONLY}:
        raise PermissionError("%s is admin-only" % name)
    done = subprocess.run([sys.executable, path] + [str(a) for a in args],
                          capture_output=True, text=True, timeout=60)
    return done.returncode, done.stdout


if __name__ == "__main__":
    code, out = run_tool(sys.argv[1], sys.argv[2:])
    print(out)
    sys.exit(code)
