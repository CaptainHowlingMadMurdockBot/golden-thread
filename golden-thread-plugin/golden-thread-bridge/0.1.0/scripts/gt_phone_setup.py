#!/usr/bin/env python3
"""gt_phone_setup: the phone setup wizard. It chains existing commands in order and adds no way to turn anything on.

  gt_phone_setup.py status [--json]   what is done and what is not (read only)
  gt_phone_setup.py run               run each step that is not done, stopping at the first that fails
"""
import argparse, json, os, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import gt_phone_relay as R  # noqa: E402
import gt_phone_repos as P  # noqa: E402

DONE, TODO, UNKNOWN = "done", "todo", "unknown"
SETTING_STEPS = ("phone_setup", "mc_remote", "phone_relay")
VAULT_CONFIG = os.path.join(".claude", "vault-config.json")

STEPS = (
    ("phone_setup", "Phone setup is switched on", "Switch it on: gt_settings.py set phone_setup on"),
    ("mc_remote", "The Mac's remote is switched on", "Switch it on: gt_settings.py set mc_remote on"),
    ("repos", "The phone's two GitHub repositories are made", "Make them: gt_phone_repos.py apply"),
    ("relay_setup", "The phone relay is set up on this Mac",
     "Set it up: gt_phone_relay.py setup --home-mac (the repository and page come from the repositories step)"),
    ("phone_relay", "The phone relay is switched on in settings", "Switch it on: gt_settings.py set phone_relay on"),
    ("relay_on", "The phone relay is on", "Turn it on: gt_phone_relay.py on"),
)


# ---------------------------------------------------------------- states (read only, no network)

def _vault_state(home, key):
    try:
        with open(os.path.join(home, VAULT_CONFIG), encoding="utf-8") as fh:
            cfg = json.load(fh)
    except FileNotFoundError:
        return TODO
    except (OSError, ValueError, RecursionError):
        return UNKNOWN
    if not isinstance(cfg, dict):
        return UNKNOWN
    return DONE if cfg.get(key) == "on" else TODO


def _good_record(rec):
    if not isinstance(rec, dict):
        return False
    relay, pages = rec.get("relay"), rec.get("pages")
    return (isinstance(relay, dict) and isinstance(pages, dict)
            and all(isinstance(value, str) and value
                    for value in (relay.get("full_name"), relay.get("branch"),
                                  pages.get("pages_url"))))


def _repos_state(home):
    if not os.path.exists(P.record_path(home)):
        return TODO
    return DONE if _good_record(P.read_record(home)) else UNKNOWN


def _relay_setup_state(home):
    try:
        cfg = R.load_config(home)
    except Exception:
        return UNKNOWN
    if not isinstance(cfg, dict):
        return UNKNOWN
    if not os.path.exists(P.record_path(home)):
        return TODO
    rec = P.read_record(home)
    if not _good_record(rec):
        return UNKNOWN
    relay, pages = rec["relay"], rec["pages"]
    if not (cfg.get("repo") == relay["full_name"] and cfg.get("branch") == relay["branch"]
            and cfg.get("page_url") == pages["pages_url"]):
        return TODO
    try:
        R.home_check(home)
    except Exception:
        return TODO
    return DONE


def _relay_on_state(home):
    try:
        cfg = R.load_config(home)
    except Exception:
        return TODO
    if isinstance(cfg, dict) and cfg.get("enabled") is True and _relay_setup_state(home) == DONE:
        return DONE
    return TODO


def _state(sid, home):
    if sid in SETTING_STEPS:
        return _vault_state(home, sid)
    if sid == "repos":
        return _repos_state(home)
    if sid == "relay_setup":
        return _relay_setup_state(home)
    if sid == "relay_on":
        return _relay_on_state(home)
    return UNKNOWN


def status(home):
    steps = [{"id": sid, "title": title, "state": _state(sid, home), "fix": fix} for sid, title, fix in STEPS]
    nxt = next((s["id"] for s in steps if s["state"] != DONE), None)
    return {"steps": steps, "next": nxt}


# ---------------------------------------------------------------- commands

def _argv(sid, home):
    py = sys.executable
    if sid in SETTING_STEPS:
        return [py, P.gt_settings_path(os.path.dirname(HERE)), "set", sid, "on"]
    if sid == "repos":
        return [py, os.path.join(HERE, "gt_phone_repos.py"), "apply"]
    if sid == "relay_setup":
        rec = P.read_record(home) or {}
        relay, pages = rec.get("relay") or {}, rec.get("pages") or {}
        return [py, os.path.join(HERE, "gt_phone_relay.py"), "setup", "--home-mac",
                "--repo", str(relay.get("full_name", "")), "--branch", str(relay.get("branch", "")),
                "--page-url", str(pages.get("pages_url", "")), "--create-branch"]
    if sid == "relay_on":
        return [py, os.path.join(HERE, "gt_phone_relay.py"), "on"]
    return None


def step_of(argv):
    argv = list(argv or ())
    if len(argv) < 2:
        return None
    base = os.path.basename(argv[1])
    if base == "gt_settings.py" and argv[2:3] == ["set"] and argv[3:4] and argv[3] in SETTING_STEPS:
        return argv[3]
    if base == "gt_phone_repos.py":
        return "repos"
    if base == "gt_phone_relay.py":
        if argv[2:3] == ["setup"]:
            return "relay_setup"
        if argv[2:] == ["on"]:
            return "relay_on"
    return None


def run(home, out, call=subprocess.call):
    for sid, title, fix in STEPS:
        state = _state(sid, home)
        if state == DONE:
            out.write("done: %s\n" % title)
            continue
        if state == UNKNOWN:
            out.write("cannot tell: %s (a file it needs cannot be read; fix that file, then run it again)\n"
                      "  fix: %s\n" % (title, fix))
            return 1
        out.write("running: %s\n" % title)
        rc = call(_argv(sid, home))
        if rc == 0 and _state(sid, home) == DONE:
            out.write("done: %s\n" % title)
            continue
        out.write("not done: %s\n  fix: %s\n  then run it again\n" % (title, fix))
        return rc or 1
    out.write("Ready to pair: press Pair a phone on the console's Claude page.\n")
    return 0


# ---------------------------------------------------------------- main

def _text(doc, out):
    for s in doc["steps"]:
        out.write("%-8s %s\n" % (s["state"], s["title"]))
        if s["state"] != DONE:
            out.write("         fix: %s\n" % s["fix"])
    out.write("next: %s\n" % (doc["next"] or "nothing"))


def main(argv=None, out=None, home=None):
    out = out or sys.stdout
    home = home or os.path.expanduser("~")
    ap = argparse.ArgumentParser(prog="gt_phone_setup.py",
                                 description="The phone setup wizard: chains the existing commands, in order.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    st = sub.add_parser("status", help="what is done and what is not (read only)")
    st.add_argument("--json", action="store_true")
    sub.add_parser("run", help="run the steps that are not done")
    try:
        a = ap.parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2
    if a.cmd == "run":
        try:
            R._human_terminal()
        except R.Refused as exc:
            out.write("%s\n" % exc)
            return 2
        return run(home, out)
    doc = status(home)
    if a.json:
        out.write(json.dumps(doc, indent=1, sort_keys=True) + "\n")
    else:
        _text(doc, out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
