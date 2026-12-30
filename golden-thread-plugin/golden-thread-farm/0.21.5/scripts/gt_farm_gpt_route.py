"""The ChatGPT-plan LOTR connection template, written into the owner's own LOTR folder.

It is not shipped under golden-thread-lotr/templates/connections, which holds no real hosts. It names
the sign-in by reference only: LOTR resolves `signin:chatgpt` itself, so no value passes through here.
An existing file is never overwritten and a link is never followed.
"""
import json
import os
import shutil
import stat
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:                  # -I leaves the script's own folder off sys.path
    sys.path.insert(0, HERE)

TEMPLATE_NAME = "chatgpt-plan"
BASE_URL = "https://api.openai.com/v1"
HOST = "api.openai.com"
CALL_S = 560


def template() -> dict:
    """A new dict on every call."""
    return {
        "schema": 1,
        "name": TEMPLATE_NAME,
        "archetype": "http-rest",
        "kind": "http",
        "summary": "Your ChatGPT plan for gt-farm background jobs (LOTR holds the sign-in)",
        "connect": {
            "base_url": BASE_URL,
            "profile": "generic",
            "auth_scheme": "bearer",
            "credential_ref": "signin:chatgpt",
            "trust": "T1",
            "locality": "remote",
            "identity": "your ChatGPT plan sign-in (gt_chatgpt_login.py)",
            "description": "gt-farm ChatGPT-plan route (Responses API, streamed)",
            "timeouts": {"call_s": CALL_S},
            "llm": {"tools": "none"},
            "reply_stream": "openai-responses",
            "policy": {"write": ["POST /responses"]},
        },
        "network": {"hosts": [HOST]},
    }


def template_path(home: str) -> str:
    return os.path.join(home, ".config", "gt-lotr", "personal", "connections", TEMPLATE_NAME + ".json")


def _existing(path, data, say):
    """Something is already at path: 0 only for a regular file that holds exactly data."""
    if not stat.S_ISREG(os.lstat(path).st_mode):
        say("left alone, not a regular file: %s" % path)
        return 1
    # O_NOFOLLOW and O_NONBLOCK: a link or pipe put there since the lstat is neither followed nor waited on
    flags = os.O_RDONLY
    for name in ("O_NOFOLLOW", "O_NONBLOCK", "O_BINARY"):
        flags |= getattr(os, name, 0)
    with os.fdopen(os.open(path, flags), "rb") as fh:
        if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
            say("left alone, not a regular file: %s" % path)
            return 1
        same = fh.read(len(data) + 1) == data
    if same:
        return 0
    say("differs from the template and was left as it is: %s" % path)
    return 1


def write_template(home: str, say=print) -> int:
    """Create the template file. 0 when it is there with the expected content, else 1. Never raises."""
    try:
        path = template_path(home)
        folder = os.path.dirname(path)
        zone = os.path.dirname(folder)
        if not os.path.isdir(zone):
            say("no LOTR folder, nothing written: %s" % zone)
            return 1
        if not os.path.isdir(folder):
            os.mkdir(folder, 0o700)
        data = (json.dumps(template(), indent=2) + "\n").encode("utf-8")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        # Windows has no O_NOFOLLOW (O_EXCL still refuses a link) and needs O_BINARY to keep the newlines
        for name in ("O_NOFOLLOW", "O_BINARY"):
            flags |= getattr(os, name, 0)
        try:
            fd = os.open(path, flags, 0o600)
        except FileExistsError:
            return _existing(path, data, say)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        say("wrote the connection template: %s" % path)
        return 0
    except Exception as e:
        try:
            say("could not write the connection template: %s" % type(e).__name__)
        except Exception:
            pass
        return 1


# ---- the owner's opt-in and opt-out (design: the connection alone enables nothing) ---------------------------------

SETTING = "chatgpt_plan_route"
CONNECTION = "chatgpt-plan@personal"


def _person(reason):
    """-> None when a person at a terminal typed back the code shown, else the refusal text."""
    import gt_farm_hosted_setup as H
    if not H.has_terminal():
        return "refused: run this yourself, in your own terminal."
    return H.typed_challenge(reason)


def _eligible(c):
    """True for the one kind of connection the route may use: http, exactly BASE_URL, a sign-in credential, hosts
    exactly [HOST]."""
    if not isinstance(c, dict):
        return False
    auth, net = c.get("auth"), c.get("network")
    ref = auth.get("token_ref") if isinstance(auth, dict) else None
    return (c.get("kind") == "http" and c.get("base_url") == BASE_URL and isinstance(ref, str)
            and ref.startswith("signin:") and isinstance(net, dict) and net.get("hosts") == [HOST])


def connection_exists(cid=CONNECTION):
    """True only when LOTR's registry holds exactly one connection with this id, it is eligible (_eligible), and no
    other connection is eligible too (routing refuses two). Any error: False."""
    try:
        import gt_farm_hfscan as HF
        with open(HF.lotr_registry_path(), encoding="utf-8") as fh:
            conns = json.load(fh).get("connections")
        if not isinstance(conns, list):
            return False
        named = [c for c in conns if isinstance(c, dict) and c.get("id") == cid]
        return len(named) == 1 and _eligible(named[0]) and len([c for c in conns if _eligible(c)]) == 1
    except Exception:                                    # noqa: BLE001
        return False


def _lotr_argv():
    """-> the argv that runs LOTR: a `lotr` on PATH, else the installed gt-lotr (the installer puts none on PATH),
    else None."""
    found = shutil.which("lotr")
    if found:
        return [found]
    try:
        import gt_farm_send as FS
        d = FS._lotr_scripts()
    except Exception:                                    # noqa: BLE001
        d = None
    path = os.path.join(d, "lotr.py") if d else ""
    return [sys.executable, "-I", path] if path and os.path.isfile(path) else None


def _settings_argv():
    """-> the argv that runs gt core's gt_settings.py, or None when gt core cannot be found."""
    try:
        import gt_farm_send as FS
        d = FS.core_scripts_dir()
    except Exception:                                    # noqa: BLE001
        d = None
    path = os.path.join(d, "gt_settings.py") if d else ""
    return [sys.executable, "-I", path] if path and os.path.isfile(path) else None


def _set(value, run, say, settings_argv):
    argv = settings_argv or _settings_argv()
    if not argv:
        say("refused: gt core's gt_settings.py was not found; the setting was not changed")
        return 1
    if run(list(argv) + ["set", SETTING, value], check=False).returncode != 0:
        say("the setting was not changed; the route stays %s" % ("off" if value == "on" else "as it was"))
        return 1
    return 0


def optin(home=None, confirm=_person, run=subprocess.run, say=print, settings_argv=None, lotr_argv=None,
          exists=connection_exists):
    """Turn the ChatGPT plan route on. Asks a person at a terminal first and changes nothing before that. In order: the
    connection template, the LOTR connection (if missing), then the terminal-only setting. -> the exit code."""
    home = home or os.path.expanduser("~")
    try:
        refused = confirm("Turn on the ChatGPT plan route: gt-farm background jobs (DART) will then use your ChatGPT "
                          "plan, with LOTR holding the sign-in. Turn it off any time with: python3 -I %s optout"
                          % os.path.abspath(__file__))
        if refused:
            say(refused)
            return 2
        if write_template(home, say) != 0:
            say("refused: the connection template is not in place")
            return 1
        if not exists():
            argv = lotr_argv or _lotr_argv()
            if not argv:
                say("refused: neither a lotr command on your PATH nor an installed gt-lotr was found")
                return 1
            if run(list(argv) + ["add-http", CONNECTION, "--from-template", TEMPLATE_NAME], check=False).returncode != 0:
                say("the LOTR connection was not added; the route stays off")
                return 1
        if _set("on", run, say, settings_argv) != 0:
            return 1
        say("The ChatGPT plan route is on. Turn it off with: python3 -I %s optout" % os.path.abspath(__file__))
        return 0
    except Exception as e:                               # noqa: BLE001 -- say the kind only, never a value
        say("refused: the opt-in failed (%s); the route stays off" % type(e).__name__)
        return 1


def optout(home=None, run=subprocess.run, say=print, settings_argv=None):
    """Turn the route off. Asks nothing (lowering is allowed from anywhere). The LOTR connection is left in place."""
    try:
        if _set("off", run, say, settings_argv) != 0:
            return 1
    except Exception as e:                               # noqa: BLE001
        say("the opt-out failed (%s)" % type(e).__name__)
        return 1
    say("The ChatGPT plan route is off. The LOTR connection %s was left in place; remove it with: lotr remove %s"
        % (CONNECTION, CONNECTION))
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv == ["optin"]:
        return optin()
    if argv == ["optout"]:
        return optout()
    print("usage: gt_farm_gpt_route.py optin | optout")
    return 2


if __name__ == "__main__":
    sys.exit(main())
