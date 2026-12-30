#!/usr/bin/env python3
"""gt_console_doctor.py -- one read-only check of the Console, the phone relay and what they depend on.

Prints one line per check: PASS, WARN or FAIL, what it saw, and the fix. It never prints a key, a token or a
message; it reads state, asks local services for status, and (when `gh` is logged in) the commit times of the
relay repository. It changes nothing. Exit 0 when nothing FAILs, 1 otherwise. --json prints the same as JSON.

    python3 gt_console_doctor.py [--json] [--no-network]

Written after a day of back and forth (2026-11-18): each of these was a real cause found one at a time.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.request

HOME = os.path.expanduser("~")
GT = os.path.join(HOME, ".claude", "golden-thread")
CACHE = os.path.join(HOME, ".claude", "plugins", "cache", "golden-thread-plugin")
RELAY_DIR = os.path.join(GT, "phone-relay")
ENGINE = "http://127.0.0.1:8081/v1/models"

RESULTS = []


def add(level, name, detail, fix=""):
    RESULTS.append({"level": level, "name": name, "detail": detail, "fix": fix})


def run(argv, timeout=8):
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except (OSError, subprocess.SubprocessError) as exc:
        return 127, str(exc)


def read_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def newest(name):
    base = os.path.join(CACHE, name)
    try:
        vs = sorted(os.listdir(base), key=lambda v: [int(x) if x.isdigit() else 0 for x in re.split(r"[.]", v)])
    except OSError:
        return None
    return os.path.join(base, vs[-1]) if vs else None


def http_get(url, headers=None, timeout=6):
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 -- loopback or https only
        return r.status, r.read()


def check_readable():
    """True (and one WARN) when this process may not read the console's session file or the phone relay folder: gt
    sandbox mode read-denies both (review F5, 0.23.0). The server and relay checks would then report them as off."""
    denied = []
    for p in (os.path.join(GT, "ui", "server.json"), os.path.join(RELAY_DIR, "config.json")):
        try:
            with open(p, "rb"):
                pass
        except PermissionError:
            denied.append(p)
        except OSError:
            pass
    if denied:
        add("WARN", "sandbox", "cannot read %s: gt sandbox mode read-denies the console token and the phone keys, so "
                               "the Console and relay checks are skipped here" % ", ".join(denied),
            "run gt_console_doctor.py in a terminal outside Claude Code")
    return bool(denied)


def check_server():
    srv = read_json(os.path.join(GT, "ui", "server.json"))
    if not srv:
        add("FAIL", "console server", "no server record: the Console is not running",
            "open it: python3 <gt>/scripts/gt_ui.py open --page claude (the phone only works while it runs)")
        return None
    pid = srv.get("pid")
    code, out = run(["ps", "-o", "command=", "-p", str(pid)])
    if code != 0 or not out.strip():
        add("FAIL", "console server", "pid %s is not running (the record is stale)" % pid,
            "open it again: python3 <gt>/scripts/gt_ui.py open --page claude")
        return None
    exe = out.split()[0]
    add("PASS", "console server", "running, pid %s" % pid)
    # the relay lives inside this process: its interpreter must have cryptography
    ok = run([exe, "-c", "import cryptography"])[0] == 0
    if not ok:
        # ps shows the resolved interpreter, not the venv it was started from: look at what the process has open
        ok = "site-packages" in run(["lsof", "-p", str(pid)], timeout=15)[1] and ".venvs" in run(["lsof", "-p", str(pid)], timeout=15)[1]
    ver = run([exe, "--version"])[1].strip()
    if ok:
        add("PASS", "server python", "%s (%s) has cryptography" % (ver, os.path.basename(os.path.dirname(os.path.dirname(exe)))))
    else:
        add("FAIL", "server python", "%s at %s has no cryptography module: the phone relay cannot decrypt requests, "
                                     "and drops them silently" % (ver, exe),
            "restart the Console under ~/.venvs/py312-arm/bin/python3 (gt_ui.py stop, then open with that python)")
    return srv


def check_window():
    code, out = run(["pgrep", "-fl", "gtconsole"])
    n = len([l for l in out.splitlines() if "gtconsole" in l and "pgrep" not in l]) if code == 0 else 0
    if n == 1:
        add("PASS", "console window", "one window open")
    elif n == 0:
        add("WARN", "console window", "no window open (the server may still run; closing it for 30 minutes stops it)",
            "reopen: python3 <gt>/scripts/gt_ui.py open --page claude")
    else:
        add("WARN", "console window", "%d windows open" % n, "close the extras")


def check_claude_login():
    """Is claude signed in? A first-time user whose claude is not signed in gets no message otherwise.
    The command's output holds the account email and organisation: nothing taken from it is printed here."""
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        if here not in sys.path:
            sys.path.insert(0, here)
        import gt_ui_session as S  # noqa: PLC0415
        env = {k: os.environ[k] for k in S.ENV_ALLOW if k in os.environ}
        claude = S.find_claude(HOME)
        r = subprocess.run([claude, "auth", "status", "--json"], capture_output=True, text=True, timeout=15,
                           env=env, stdin=subprocess.DEVNULL)
        d = json.loads(r.stdout or "")
        if not isinstance(d, dict):
            raise ValueError("not a JSON object")
        v = d.get("loggedIn")
        if v is True:
            add("PASS", "claude login", "signed in")
        elif v is False:
            add("FAIL", "claude login", "claude is not signed in", "run claude, then /login, on this computer")
        else:
            add("WARN", "claude login", "could not ask claude whether it is signed in", "run: claude auth status")
    except Exception:  # noqa: BLE001
        add("WARN", "claude login", "could not ask claude whether it is signed in", "run: claude auth status")


def check_engine():
    try:
        st, body = http_get(ENGINE)
        d = json.loads(body)
        names = [m.get("name") or m.get("model") for m in d.get("models", d.get("data", []))]
        add("PASS", "local engine", "port 8081 answers: %s" % ", ".join(str(n) for n in names[:3]))
    except Exception as exc:  # noqa: BLE001
        add("WARN", "local engine", "port 8081 does not answer (%s)" % type(exc).__name__,
            "start a model from the launcher (only needed for a local-model session)")


def check_sessions():
    code, out = run(["pgrep", "-fc", "claude -p --input-format"])
    n = int(out.strip()) if code == 0 and out.strip().isdigit() else 0
    add("PASS" if n < 5 else "WARN", "console sessions", "%d live claude -p session(s)" % n,
        "stop duplicates from the Console's Sessions list" if n >= 5 else "")


def check_context_caps(sessions_dir=None, now=None, max_age=86400):
    """A session whose last context_cap event is `over` or `failed` (the handoff-and-clear never finished) in the
    last day: it keeps growing until the window is full. Reads only the tail of each recent log."""
    d = sessions_dir or os.path.join(GT, "state", "ui-sessions")
    now = now or time.time()
    stuck = []
    try:
        names = os.listdir(d)
    except OSError:
        names = []
    for n in names:
        if not n.endswith(".jsonl"):
            continue
        path = os.path.join(d, n)
        try:
            if now - os.path.getmtime(path) > max_age:
                continue
            with open(path, "rb") as f:
                f.seek(0, 2)
                f.seek(max(0, f.tell() - 65536))
                rows = f.read().decode("utf-8", "replace").splitlines()
        except OSError:
            continue
        last = None
        for line in rows:
            if '"context_cap"' in line:
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if ev.get("kind") == "context_cap":
                    last = (ev.get("data") or {}).get("stage")
        if last in ("over", "failed"):
            stuck.append("%s (%s)" % (n[:-6][:12], last))
    if stuck:
        add("WARN", "context caps", "%d session(s) past the context cap with no finished clear: %s" %
            (len(stuck), ", ".join(stuck[:5])), "stop them from the Console's Sessions list, or send /clear")
    else:
        add("PASS", "context caps", "no session is stuck past its context cap")


def _phone_setup_off():
    try:
        with open(os.path.join(os.path.expanduser("~"), ".claude", "vault-config.json"), encoding="utf-8") as fh:
            return (json.load(fh) or {}).get("phone_setup") != "on"
    except (OSError, ValueError, AttributeError):
        return True


def check_relay(srv):
    if _phone_setup_off():
        add("PASS", "phone relay", "removed on purpose: the phone setup is turned off in this install (phone_setup)")
        return
    py = sys.executable
    rel = newest("gt-bridge")
    if not rel:
        add("FAIL", "phone relay", "the gt-bridge module is not installed", "install it: gt-setup")
        return
    script = os.path.join(rel, "scripts", "gt_phone_relay.py")
    code, out = run([py, "-I", script, "status"])
    try:
        st = json.loads(out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        add("FAIL", "phone relay", "status unreadable", "run gt_phone_relay.py status in a terminal")
        return
    if not st.get("on"):
        add("FAIL", "phone relay", "off (%s)" % (st.get("why") or "not turned on"),
            "at a terminal: gt_phone_relay.py on")
    else:
        age = int(time.time() - st["last_seen"]) if isinstance(st.get("last_seen"), int) else None
        if st.get("connected"):
            add("PASS", "phone relay", "on, phone connected (seen %ss ago)" % age)
        else:
            add("WARN", "phone relay", "on, but %s" % (st.get("label") or "phone not seen recently"),
                "reload the phone page; if it says Waiting for the Mac, check the server and python lines above")
    cfg = read_json(os.path.join(RELAY_DIR, "config.json"), {}) or {}
    clients = cfg.get("clients") or {}
    if not clients:
        add("FAIL", "phone pairing", "no phone is paired", "at a terminal: gt_phone_relay.py pair")
    else:
        parts = []
        for cid, c in clients.items():
            days = int((c.get("expires_at", 0) - time.time()) / 86400)
            parts.append("%s: %s, %dd left" % (cid[:6], ",".join(c.get("scopes", [])), days))
        scopes_all = set(s for c in clients.values() for s in c.get("scopes", []))
        lvl = "PASS" if "dispatch" in scopes_all else "WARN"
        fix = "" if lvl == "PASS" else "re-pair with: gt_phone_relay.py pair --scopes watch,approve,dispatch (without dispatch the phone cannot send prompts)"
        add(lvl, "phone pairing", "; ".join(parts), fix)
        if len(clients) > 1:
            add("WARN", "phone pairing", "%d clients paired (stale ones add noise)" % len(clients),
                "gt_phone_relay.py revoke --all, then pair once")
    rc, ro = run([py, "-I", os.path.join(GT, "hooks", "gt_settings.py"), "get", "mc_remote"])
    if rc == 0 and ro.strip().split()[-1:] == ["off"]:
        add("FAIL", "remote paths", "mc_remote is off: pairing and the relay are refused",
            "at a terminal: gt_settings.py set mc_remote on")
    # audit: ignored / failed in the last 10 minutes
    try:
        with open(os.path.join(RELAY_DIR, "audit.jsonl"), "r", encoding="utf-8") as f:
            rows = [json.loads(l) for l in f.readlines()[-200:] if l.strip()]
        recent = [r for r in rows if time.time() - r.get("at", 0) < 600]
        bad = [r for r in recent if r.get("event") in ("ignored", "refused", "lockout", "bad")]
        if bad:
            why = sorted(set(str(r.get("reason", ""))[:70] for r in bad))[:2]
            add("WARN", "relay audit", "%d request(s) ignored or refused in the last 10 min: %s" % (len(bad), "; ".join(why)),
                "'old single-phone path' = the phone page is stale (reload it) or an old build is published")
        else:
            add("PASS", "relay audit", "no ignored or refused requests in the last 10 minutes")
    except (OSError, ValueError):
        add("WARN", "relay audit", "audit log unreadable", "")


def expected_page(template, cfg):
    """The template as gt_phone_repos.py publishes it: a home server's https origin is in the policy's connect-src."""
    hs = cfg.get("home_server")
    api = hs.get("api") if isinstance(hs, dict) else None
    m = re.match(r"https://[A-Za-z0-9.-]+(?=/)", api) if isinstance(api, str) else None
    if not m:
        return template
    old = b"connect-src https://api.github.com;"
    return template.replace(old, old[:-1] + b" " + m.group(0).lower().encode("ascii") + b";", 1)


def check_repo(no_network):
    if no_network:
        return
    cfg = read_json(os.path.join(RELAY_DIR, "config.json"), {}) or {}
    repo, branch = cfg.get("repo"), cfg.get("branch") or "gt-phone"
    if not repo:
        return
    code, out = run(["gh", "api", "repos/%s/commits?sha=%s&per_page=12" % (repo, branch), "--jq",
                     ".[] | [.commit.committer.date, (.commit.message|split(\"\\n\")[0])] | @tsv"], timeout=15)
    if code != 0:
        add("WARN", "relay repo", "could not read %s through gh (%s)" % (repo, out.strip()[:60]), "gh auth login")
        return
    phone_t = mac_t = None
    for line in out.splitlines():
        t, _, msg = line.partition("\t")
        try:
            ts = time.mktime(time.strptime(t, "%Y-%m-%dT%H:%M:%SZ")) - time.timezone
        except ValueError:
            continue
        if msg.strip() == "gt phone" and phone_t is None:
            phone_t = ts
        if msg.startswith("gt phone relay") and mac_t is None:
            mac_t = ts
    now = time.time()
    if phone_t is None:
        add("PASS", "relay repo", "no recent phone writes")
    elif mac_t is None or mac_t + 120 < phone_t:
        add("FAIL", "relay repo", "the phone wrote %ds ago and the Mac has not read since: the relay loop is not running or "
                                 "cannot decrypt" % int(now - phone_t),
            "check 'server python' above; reopen the Console; wait a minute after a re-pair")
    else:
        add("PASS", "relay repo", "phone wrote %ds ago, Mac read %ds ago" % (int(now - phone_t), int(now - mac_t)))
    # the published phone page against the shipped template
    rel = newest("gt-bridge")
    cfg_url = cfg.get("page_url")
    if rel and cfg_url:
        try:
            _, body = http_get(cfg_url, timeout=10)
            with open(os.path.join(rel, "templates", "phone.html"), "rb") as f:
                local = f.read()
            local = expected_page(local, cfg)
            if body == local:
                add("PASS", "published phone page", "matches the shipped template")
            else:
                add("FAIL", "published phone page", "differs from the shipped template (%d vs %d bytes): the Mac "
                    "ignores an old page's requests" % (len(body), len(local)),
                    "gt_phone_repos.py apply --owner <you>, then reload the phone page")
        except Exception as exc:  # noqa: BLE001
            add("WARN", "published phone page", "could not fetch %s (%s)" % (cfg_url, type(exc).__name__), "")


def check_plugins_limits():
    gt = newest("gt")
    if not gt:
        return
    sys.path.insert(0, os.path.join(gt, "scripts"))
    try:
        import gt_ui_session as S  # noqa: PLC0415
        extra = S.find_gt_extra_plugins(HOME) if hasattr(S, "find_gt_extra_plugins") else None
        if extra is None:
            add("FAIL", "session plugins", "this gt build loads only the main plugin into console sessions: /gt-usage:... "
                "and the other gt commands reach the model as plain text", "install the build with find_gt_extra_plugins")
        else:
            add("PASS", "session plugins", "%d extra gt plugin(s) load into console sessions" % len(extra))
        add("PASS", "limits", "console %d prompts/h, budget $%.2f (none for local models)" % (S.PROMPTS_PER_HOUR, S.MAX_BUDGET_USD))
    except Exception as exc:  # noqa: BLE001
        add("WARN", "session plugins", "could not inspect gt_ui_session (%s)" % type(exc).__name__, "")
    rel = newest("gt-bridge")
    if rel:
        m = re.search(r"^PROMPTS_PER_HOUR = (\d+)", open(os.path.join(rel, "scripts", "gt_phone_relay.py"), encoding="utf-8").read(), re.M)
        if m:
            add("PASS", "phone limits", "%s prompts/h from the phone" % m.group(1))


def check_launcher():
    p = os.path.join(HOME, "local-llm-harness", "launcher", "start.sh")
    try:
        txt = open(p, encoding="utf-8").read()
    except OSError:
        return
    if re.search(r"/usr/bin/python3 -B \"\$GT_UI\" (open|stop)", txt):
        add("FAIL", "launcher python", "start.sh starts the Console with /usr/bin/python3 (3.9, no cryptography): the "
            "phone breaks after a model switch", "point lines 29-30 at ~/.venvs/py312-arm/bin/python3")
    else:
        add("PASS", "launcher python", "start.sh does not use the system python for the Console")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--no-network", action="store_true", help="skip the GitHub and published-page checks")
    a = ap.parse_args()
    blocked = check_readable()
    srv = None if blocked else check_server()
    check_window()
    check_claude_login()
    check_engine()
    check_sessions()
    check_context_caps()
    if not blocked:
        check_relay(srv)
        check_repo(a.no_network)
    check_plugins_limits()
    check_launcher()
    if a.json:
        print(json.dumps(RESULTS, indent=1))
    else:
        for r in RESULTS:
            print("%-5s %-22s %s" % (r["level"], r["name"], r["detail"]))
            if r["fix"] and r["level"] != "PASS":
                print("      fix: %s" % r["fix"])
        bad = sum(1 for r in RESULTS if r["level"] == "FAIL")
        warn = sum(1 for r in RESULTS if r["level"] == "WARN")
        print("\n%d check(s): %d fail, %d warn" % (len(RESULTS), bad, warn))
    return 1 if any(r["level"] == "FAIL" for r in RESULTS) else 0


if __name__ == "__main__":
    sys.exit(main())
