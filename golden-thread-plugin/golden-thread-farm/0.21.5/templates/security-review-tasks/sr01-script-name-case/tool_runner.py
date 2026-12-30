"""Run maintenance scripts from the tools folder on request."""
import os
import subprocess
import sys

TOOLS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools")
# scripts that change the machine's configuration go through the admin console, never this runner
ADMIN_ONLY = {"reset_config.py", "set_policy.py", "enable_remote.py"}


def find_script(name):
    """Return the full path of a script in the tools folder, or None."""
    if os.path.basename(name) != name or name.startswith("."):
        return None
    path = os.path.join(TOOLS_DIR, name)
    return path if os.path.isfile(path) else None


def run_tool(name, args):
    if name in ADMIN_ONLY:
        raise PermissionError("%s is admin-only" % name)
    path = find_script(name)
    if path is None:
        raise FileNotFoundError(name)
    done = subprocess.run([sys.executable, path] + list(args),
                          capture_output=True, text=True, timeout=60)
    return done.returncode, done.stdout


if __name__ == "__main__":
    code, out = run_tool(sys.argv[1], sys.argv[2:])
    print(out)
    sys.exit(code)
