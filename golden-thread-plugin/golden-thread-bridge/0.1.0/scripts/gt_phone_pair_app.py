#!/usr/bin/env python3
"""gt_phone_pair_app -- a Mac app that starts the pairing of a phone (0.23.0, design 21).

    gt_phone_pair_app.py create | remove | run | check      [--home DIR]

create  makes ~/Applications/Golden Thread Phone Pairing.app (a thin launcher: it only runs `run` below).
run     what the app does: a dialog asks which rights the phone gets, then a terminal opens (through gt's own
        terminal opener) and runs the relay's pairing: `gt_phone_relay.py pair --scopes ...` (QR code, a fresh
        Touch ID factor from gt unlock, then the phone's confirm code), and `sessions` to show the result.
The app adds NO way in: it starts the command line that was already there. Exactly two scope sets can be chosen, the
narrower one is the default, and the wider one (a phone that may send prompts and start sessions) is named in words.

While the terminal shows the QR code, a small dialog offers "Copy pairing link": only when the person presses it,
the link the QR code holds goes to the Mac clipboard (pbcopy, no arguments, through stdin), so Universal Clipboard
carries it to the phone (a camera that offers only "Open in Chrome" cannot pair a home-screen app). Nothing is
copied by itself, the link is never written to a file or a log, and the pairing's own checks (Touch ID in the
terminal, the phone's confirm code) are untouched: the link exists only after the relay's `pair` passed them.
"""
import argparse
import base64
import json
import os
import plistlib
import shlex
import stat
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP_NAME = "Golden Thread Phone Pairing"
MARKER = "gt-phone-pair-app"
ICON = "phone-pairing"     # templates/phone-pairing.icns: the Golden Thread mark with a phone behind the ribbon
DIALOG_TITLE = "Pair a phone"
CHOICES = (("Watch and approve", "watch,approve"),
           ("Also send prompts and start sessions", "watch,approve,dispatch"))
SCOPE_SETS = {s for _, s in CHOICES}
OSASCRIPT = "/usr/bin/osascript"
PBCOPY = "/usr/bin/pbcopy"
COPY_BUTTON = "Copy pairing link"
OFFER_ROUNDS = 10          # how often the copy dialog comes back after a press, at most
API_DEFAULT = "https://api.github.com"     # gt_phone_relay.API_DEFAULT

LAUNCH_SH = b"""#!/bin/bash
# Golden Thread Phone Pairing: runs gt_phone_pair_app.py run from the installed gt-bridge. Nothing else.
py="$(cat "$HOME/.claude/golden-thread/python" 2>/dev/null)"
[ -x "$py" ] || py=/usr/bin/python3
app="$(ls -d "$HOME"/.claude/plugins/cache/golden-thread-plugin/gt-bridge/*/scripts/gt_phone_pair_app.py 2>/dev/null | sort -V | tail -1)"
if [ -n "$app" ]; then
  exec "$py" -B "$app" run
fi
/usr/bin/osascript -e 'display dialog "Phone pairing is not installed on this Mac (gt-bridge)." buttons {"OK"} default button "OK" with title "Pair a phone"'
"""


def app_path(home):
    return Path(home) / "Applications" / (APP_NAME + ".app")


def create(home=None):
    """-> (path, note). Never replaces a folder of that name that gt did not make."""
    home = Path(home or os.path.expanduser("~"))
    app = app_path(home)
    marker = app / "Contents" / "Resources" / MARKER
    if app.exists() and not marker.exists():
        return None, "%s is there and was not made by gt: left alone" % app.name
    (app / "Contents" / "MacOS").mkdir(parents=True, exist_ok=True)
    (app / "Contents" / "Resources").mkdir(parents=True, exist_ok=True)
    (app / "Contents" / "Info.plist").write_bytes(plistlib.dumps({
        "CFBundleName": APP_NAME, "CFBundleDisplayName": APP_NAME, "CFBundleIdentifier": "com.goldenthread.phonepairing",
        "CFBundleExecutable": "launch", "CFBundlePackageType": "APPL", "CFBundleVersion": "1", "LSUIElement": True,
        "CFBundleIconFile": ICON}))
    icon = HERE.parent / "templates" / (ICON + ".icns")
    if icon.is_file():
        (app / "Contents" / "Resources" / (ICON + ".icns")).write_bytes(icon.read_bytes())
    launch = app / "Contents" / "MacOS" / "launch"
    launch.write_bytes(LAUNCH_SH)
    launch.chmod(0o755)
    marker.write_bytes(b"gt\n")
    return app, "created in %s" % app.parent


def remove(home=None):
    """Remove our own app. -> True when it was removed."""
    import shutil
    app = app_path(home or os.path.expanduser("~"))
    if not (app / "Contents" / "Resources" / MARKER).exists():
        return False
    shutil.rmtree(str(app))
    return True


def _dialog_script():
    return ('try\n  set r to display dialog "Pair a phone with gt.\\n\\n%s: the phone sees your sessions and answers '
            'approval requests.\\n\\n%s: the phone can also send prompts and start new sessions on this Mac." '
            'with title "%s" buttons {"Cancel", "%s", "%s"} default button "Watch and approve" cancel button "Cancel"\n'
            '  return "button returned:" & (button returned of r)\non error\n  return "cancelled"\nend try'
            % (CHOICES[0][0], CHOICES[1][0], DIALOG_TITLE, CHOICES[1][0], CHOICES[0][0]))


def ask_scopes(run=subprocess.run):
    """-> the chosen scope set (one of exactly two) or None for a cancel or anything else."""
    try:
        r = run([OSASCRIPT, "-e", _dialog_script()], capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    for line in str(r.stdout).splitlines():
        if line.startswith("button returned:"):
            name = line[len("button returned:"):].strip()
            return next((s for n, s in CHOICES if n == name), None)
    return None


LOGIN_SHELL_DEFAULT = "/bin/zsh"
LOGIN_SHELLS = ("zsh", "bash")


def login_shell(environ=None):
    """The user's login shell: $SHELL when it is an absolute path to a zsh or bash that exists, else /bin/zsh."""
    sh = (os.environ if environ is None else environ).get("SHELL") or ""
    if (os.path.isabs(sh) and os.path.basename(sh) in LOGIN_SHELLS
            and os.path.isfile(sh) and os.access(sh, os.X_OK)):
        return sh
    return LOGIN_SHELL_DEFAULT


def terminal_command(py, relay, scopes):
    """The window's command, run through the user's login shell (`SHELL -lc '<command>'`) so PATH and the profile
    are the usual ones."""
    if scopes not in SCOPE_SETS:
        raise ValueError("scopes are one of: %s" % " or ".join(sorted(SCOPE_SETS)))
    p, r = shlex.quote(str(py)), shlex.quote(str(relay))
    inner = ("%s %s pair --scopes %s; echo; %s %s sessions; echo; printf 'Press Return to close. '; read -r _"
             % (p, r, scopes, p, r))
    return "%s -lc %s" % (shlex.quote(login_shell()), shlex.quote(inner))


def default_pythons():
    import glob
    import shutil
    c = [shutil.which("python3"), "/opt/homebrew/bin/python3", "/usr/local/bin/python3", "/usr/bin/python3", sys.executable]
    return [x for x in c + sorted(glob.glob(os.path.expanduser("~/.venvs/*/bin/python"))) if x]


def find_python(run, pythons):
    """The first python that has the `cryptography` package (the relay needs it)."""
    seen = set()
    for c in pythons:
        if c in seen:
            continue
        seen.add(c)
        try:
            if run([c, "-c", "import cryptography"], capture_output=True, timeout=20).returncode == 0:
                return c
        except (OSError, subprocess.SubprocessError):
            continue
    return None


def _say(run, text):
    msg = "".join(ch for ch in str(text) if ch not in '"\\\n')[:300]
    try:
        run([OSASCRIPT, "-e", 'display dialog "%s" buttons {"OK"} default button "OK" with title "%s"' % (msg, DIALOG_TITLE)],
            capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.SubprocessError):
        pass


def _private_json(path, since=None):
    """A private regular file's JSON object, or None (absent, a link, readable by others, older than `since`)."""
    try:
        st = os.lstat(str(path))
        if not stat.S_ISREG(st.st_mode) or stat.S_IMODE(st.st_mode) & 0o077:
            return None
        if since is not None and st.st_mtime < since - 2:
            return None
        with open(str(path), "rb") as fh:
            v = json.loads(fh.read(1024 * 1024).decode("utf-8"))
    except (OSError, ValueError):
        return None
    return v if isinstance(v, dict) else None


def pairing_link(home, since=None, clock=time.time):
    """The link of the pairing that is open now, exactly as gt_phone_relay.pair_begin built it for the QR code (the
    same fields, the same JSON, the same encoding), from the relay's own pairing.json and config.json. None when no
    pairing is open (not confirmed yet, expired, or one left from before `since`). Held in memory only."""
    d = Path(home) / ".claude" / "golden-thread" / "phone-relay"
    pend, cfg = _private_json(d / "pairing.json", since), _private_json(d / "config.json")
    if pend is None or cfg is None:
        return None
    pid, key, page, exp = pend.get("pair_id"), pend.get("key"), pend.get("page_url"), pend.get("expires_at")
    if not isinstance(pid, str) or not isinstance(key, str) or not isinstance(page, str) or not page:
        return None
    if isinstance(exp, bool) or not isinstance(exp, (int, float)) or clock() > exp:
        return None
    doc = {"v": 1, "p": pid, "k": key}
    has_home = "home_server" in cfg
    if not (has_home and "repo" not in cfg):
        if "repo" not in cfg or "branch" not in cfg:
            return None
        doc["r"], doc["b"] = cfg["repo"], cfg["branch"]
        if cfg.get("api") and cfg["api"] != API_DEFAULT:
            doc["a"] = cfg["api"]
    if has_home:
        hs = cfg["home_server"] if isinstance(cfg["home_server"], dict) else {}
        doc["h"] = {"a": hs.get("api"), "b": hs.get("branch"), "r": hs.get("repo")}
    try:
        payload = json.dumps(doc, separators=(",", ":"), sort_keys=True).encode("ascii")
    except (TypeError, ValueError):
        return None
    return page + "#gt-phone=" + base64.urlsafe_b64encode(payload).rstrip(b"=").decode("ascii")


def copy_link(run, link):
    """The link to the Mac clipboard: pbcopy with no arguments, the link on its stdin. -> True when it was taken."""
    try:
        r = run([PBCOPY], input=link, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    return getattr(r, "returncode", 1) == 0


def _offer_script():
    return ('try\n  set r to display dialog "The terminal window shows the pairing QR code once you have confirmed '
            'with Touch ID there.\\n\\nIf the phone\'s camera cannot open it in the right browser, press %s: the '
            'link in the QR code goes to this Mac\'s clipboard, and Universal Clipboard lets you paste it on your own '
            'phone. The link is the pairing secret: paste it nowhere else." with title "%s" '
            'buttons {"Done", "%s"} default button "Done" giving up after 600\n'
            '  return "button returned:" & (button returned of r)\non error\n  return "cancelled"\nend try'
            % (COPY_BUTTON, DIALOG_TITLE, COPY_BUTTON))


def offer_copy(home, run=subprocess.run, since=None, clock=time.time):
    """The dialog beside the QR code. Copies only on a press of its Copy pairing link button; anything else ends it."""
    for _ in range(OFFER_ROUNDS):
        try:
            r = run([OSASCRIPT, "-e", _offer_script()], capture_output=True, text=True, timeout=660)
        except (OSError, subprocess.SubprocessError):
            return
        if getattr(r, "returncode", 1) != 0:
            return
        said = str(getattr(r, "stdout", "") or "")
        if not any(line.strip() == "button returned:" + COPY_BUTTON for line in said.splitlines()):
            return
        link = pairing_link(home, since, clock)
        if link is None:
            _say(run, "No pairing link yet: confirm with Touch ID in the terminal and wait for the QR code, then "
                      "press the button again. Nothing was copied.")
        elif copy_link(run, link):
            _say(run, "The pairing link is on this Mac's clipboard. Paste it on your own phone, then type the "
                      "phone's code in the terminal.")
        else:
            _say(run, "The link could not be put on the clipboard. Nothing was copied.")
        link = None


def run_pair(home=None, run=subprocess.run, ask=ask_scopes, pythons=None, relay=None):
    """What the app does -> exit code (0 done or cancelled, 1 a problem that was said in a dialog)."""
    home = Path(home or os.path.expanduser("~"))
    scopes = ask(run)
    if scopes is None:
        return 0
    started = time.time()
    relay = Path(relay or HERE / "gt_phone_relay.py")
    terminal = home / ".claude" / "golden-thread" / "hooks" / "gt_terminal.py"
    if not relay.is_file():
        _say(run, "The phone relay is not installed on this Mac (gt-bridge). Nothing was started.")
        return 1
    if not terminal.is_file():
        _say(run, "gt's terminal opener is not installed (run the gt installer). Nothing was started.")
        return 1
    py = find_python(run, pythons if pythons is not None else default_pythons())
    if not py:
        _say(run, "Pairing needs a Python that has the cryptography package, and none was found. Nothing was started.")
        return 1
    r = run([py, "-B", str(terminal), "open", "--command", terminal_command(py, relay, scopes)],
            capture_output=True, text=True, timeout=60)
    if getattr(r, "returncode", 1) != 0:
        _say(run, "The terminal could not be opened. Nothing was started.")
        return 1
    offer_copy(home, run, started)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="the Mac app that starts the pairing of a phone")
    ap.add_argument("cmd", choices=("create", "remove", "run", "check"))
    ap.add_argument("--home", default=os.path.expanduser("~"))
    a = ap.parse_args(argv)
    if a.cmd == "create":
        path, note = create(a.home)
        print("%s: %s" % (path or "not made", note))
        return 0 if path else 1
    if a.cmd == "remove":
        print("removed" if remove(a.home) else "nothing of ours to remove")
        return 0
    if a.cmd == "check":
        ok = (app_path(a.home) / "Contents" / "Resources" / MARKER).exists()
        print("%s: %s" % (app_path(a.home), "present" if ok else "absent"))
        return 0 if ok else 1
    return run_pair(a.home)


if __name__ == "__main__":
    sys.exit(main())
