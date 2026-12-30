#!/usr/bin/env python3
"""gt_phone_home_setup -- ONE command sets up the home Git server for the phone (0.23.0, owner 2026-12-25).

    gt_phone_home_setup.py --ssh USER@HOST --api https://HOST/api/v1 [--repo OWNER/NAME] [--check]

No address is built in. In order, stopping at the first failure with a plain line saying what failed and how to
redo it:
  1. gt_phone_home_server.sh: the server's repository and limited accounts; the Mac's token goes to a mode-600 file
     under the gt home (~/.claude/golden-thread/phone-home/mac.token);
  2. gt_phone_relay.py setup --home-mac --home-api --home-repo --home-token-file (its own Touch ID check runs, at
     this terminal; nothing here bypasses it);
  3. gt_phone_home_server.sh --phone: the phone's connection text goes to the clipboard; paste it on the iPhone
     and press Save;
  4. after Enter: gt_phone_home_server.sh --clear empties the clipboard.
--ssh, --api and --repo are remembered (never a token) in ~/.claude/golden-thread/phone-home/setup.json, so a
later run needs no arguments. --check changes nothing and reports each step ok or FAIL.
No token is ever put on a command line, printed or logged by this script.
"""
import argparse
import json
import os
import re
import secrets
import stat
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.join(HERE, "gt_phone_home_server.sh")
RELAY = os.path.join(HERE, "gt_phone_relay.py")
REPO_DEFAULT = "gt-admin/phone"

RE_SSH = re.compile(r"[A-Za-z0-9._-]+(@[A-Za-z0-9._-]+)?\Z")
RE_API = re.compile(r"https://[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+(/[A-Za-z0-9._~-]+)*/api/v1\Z")
RE_REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}\Z")
RE_TOKEN_FILE = re.compile(r"/[A-Za-z0-9 ._/-]+\Z")

REDO = "To redo it: python3 %s" % os.path.join(HERE, "gt_phone_home_setup.py")


class Fail(Exception):
    pass


def gt_home():
    return os.path.join(os.path.abspath(os.path.expanduser("~")), ".claude", "golden-thread")


def setup_dir():
    return os.path.join(gt_home(), "phone-home")


def state_path():
    return os.path.join(setup_dir(), "setup.json")


def token_path():
    return os.path.join(setup_dir(), "mac.token")


def load_state():
    """-> the remembered {"ssh", "api", "repo"}, or {}. A link, a non-regular or unreadable file is ignored."""
    p = state_path()
    try:
        st = os.lstat(p)
        if not stat.S_ISREG(st.st_mode):
            return {}
        with open(p, encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return {}
    if not isinstance(d, dict):
        return {}
    return {k: d[k] for k in ("ssh", "api", "repo") if isinstance(d.get(k), str)}


def save_state(ssh, api, repo):
    d = setup_dir()
    os.makedirs(d, mode=0o700, exist_ok=True)
    os.chmod(d, 0o700)
    p = state_path()
    tmp = "%s.%s.tmp" % (p, secrets.token_hex(4))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        os.write(fd, json.dumps({"ssh": ssh, "api": api, "repo": repo}, sort_keys=True).encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, p)


def run(argv, stdin=subprocess.DEVNULL):
    """Run one step with its output on this terminal. -> its exit code (127 when it could not start)."""
    try:
        return subprocess.run(argv, stdin=stdin).returncode
    except OSError as exc:
        sys.stderr.write("could not start %s (%s)\n" % (os.path.basename(argv[1] if len(argv) > 1 else argv[0]),
                                                        type(exc).__name__))
        return 127


def server_argv(*args):
    return ["bash", SERVER] + list(args)


def resolve(a):
    saved = load_state()
    ssh = a.ssh if a.ssh is not None else saved.get("ssh")
    api = a.api if a.api is not None else saved.get("api")
    repo = a.repo if a.repo is not None else (saved.get("repo") or REPO_DEFAULT)
    if not ssh or not api:
        raise Fail("no server is known yet: give --ssh USER@HOST and --api https://HOST/api/v1")
    if ssh.startswith("-") or not RE_SSH.match(ssh):
        raise Fail("--ssh must be USER@HOST")
    if not RE_API.match(api):
        raise Fail("--api must be https://HOST/api/v1")
    if not RE_REPO.match(repo):
        raise Fail("--repo must be OWNER/NAME")
    tf = token_path()
    if not RE_TOKEN_FILE.match(tf) or "/../" in "/%s/" % tf:
        raise Fail("the token file path %s holds characters the server script refuses" % tf)
    return ssh, api, repo, tf


def relay_config_ok(api, repo, tf):
    """Read only: the relay's config names this home server and this token file."""
    p = os.path.join(gt_home(), "phone-relay", "config.json")
    try:
        st = os.lstat(p)
        if not stat.S_ISREG(st.st_mode):
            return False
        with open(p, encoding="utf-8") as fh:
            cfg = json.load(fh)
    except (OSError, ValueError):
        return False
    hs = cfg.get("home_server") if isinstance(cfg, dict) else None
    if not isinstance(hs, dict) or hs.get("api") != api or hs.get("repo") != repo:
        return False
    try:
        return os.path.realpath(str(hs.get("token_file"))) == os.path.realpath(tf)
    except (OSError, ValueError):
        return False


def check(ssh, api, repo, tf):
    """Changes nothing. -> exit code."""
    bad = 0
    sys.stdout.flush()
    rc = run(server_argv("--check", "--ssh", ssh, "--api", api, "--repo", repo, "--token-file", tf))
    sys.stdout.flush()
    if rc == 0:
        print("ok   step 1: the home server (%s, %s)" % (ssh, repo))
    else:
        print("FAIL step 1: the home server (see the lines above)")
        bad = 1
    if relay_config_ok(api, repo, tf):
        print("ok   step 2: the phone relay names this home server and its token file")
    else:
        print("FAIL step 2: the phone relay is not set up for this home server")
        bad = 1
    print("ok   steps 3 and 4: the phone's settings are made from the server when you run this without --check"
          if not bad else "FAIL steps 3 and 4: wait until steps 1 and 2 pass")
    if bad:
        print(REDO)
    return bad


def install(ssh, api, repo, tf):
    save_state(ssh, api, repo)

    print("Step 1 of 4: the home server (repository, limited accounts, this Mac's token)")
    sys.stdout.flush()
    if run(server_argv("--ssh", ssh, "--api", api, "--repo", repo, "--token-file", tf)) != 0:
        raise Fail("step 1 failed: the home server was not set up; nothing after it was done")

    print("Step 2 of 4: the phone relay on this Mac (it asks for its own confirmation)")
    sys.stdout.flush()
    rc = run([sys.executable, RELAY, "setup", "--home-mac", "--home-api", api, "--home-repo", repo,
              "--home-token-file", tf], stdin=None)
    if rc != 0:
        raise Fail("step 2 failed: the phone relay was not set up (exit %d); the server step stands" % rc)

    print("Step 3 of 4: the phone's settings to the clipboard")
    sys.stdout.flush()
    if run(server_argv("--phone", "--ssh", ssh, "--api", api, "--repo", repo)) != 0:
        run(server_argv("--clear"))
        raise Fail("step 3 failed: the phone's settings could not be read from the server")

    try:
        print("Now paste it on the iPhone: open the phone page, Settings, Home server, paste, and press Save.")
        print("Then press Enter here to empty the clipboard.")
        sys.stdout.flush()
        try:
            input()
        except EOFError:
            pass
    finally:
        print("Step 4 of 4: emptying the clipboard")
        sys.stdout.flush()
        if run(server_argv("--clear")) != 0:
            raise Fail("step 4 failed: the clipboard could not be emptied; empty it yourself")
    print("Done: the home server is set up for the phone. Check it with: python3 %s --check"
          % os.path.join(HERE, "gt_phone_home_setup.py"))
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(prog="gt_phone_home_setup.py",
                                description="Set up the home Git server for the phone, in one command.")
    p.add_argument("--ssh", help="USER@HOST of the server (remembered)")
    p.add_argument("--api", help="https://HOST/api/v1 of the server (remembered)")
    p.add_argument("--repo", help="OWNER/NAME of gt's repository there (default %s; remembered)" % REPO_DEFAULT)
    p.add_argument("--check", action="store_true", help="change nothing; report each step ok or FAIL")
    a = p.parse_args(argv)
    try:
        ssh, api, repo, tf = resolve(a)
        if a.check:
            return check(ssh, api, repo, tf)
        return install(ssh, api, repo, tf)
    except Fail as exc:
        sys.stdout.flush()
        if a.check:
            print("FAIL %s" % exc)
        else:
            sys.stderr.write("gt_phone_home_setup: %s. %s\n" % (exc, REDO))
        return 1
    except KeyboardInterrupt:
        sys.stderr.write("gt_phone_home_setup: stopped. %s\n" % REDO)
        return 1
    except OSError as exc:
        sys.stderr.write("gt_phone_home_setup: a file could not be written (%s). %s\n" % (type(exc).__name__, REDO))
        return 1


if __name__ == "__main__":
    sys.exit(main())
