#!/usr/bin/env python3
"""gt_engines -- the owner's local engine table, and the fixed scripts that act on it (design 21, stage 2a).

A phone, and the always-on front-door model, never compose a command. Free text becomes ONE request
{"verb", "engine"} (the model's output is grammar-constrained and then checked again here); this module validates
the request against an owner-edited table and runs a fixed action from a short list:

    status ALIAS   list            read only
    boot ALIAS                     launchctl bootstrap/kickstart of the table's own plist, then wait for /health
    stop ALIAS                     launchctl bootout of the table's own label; refused while a live session uses it
    swap ALIAS                     stop the other engines in ALIAS's group, then boot ALIAS

Everything an action runs is built here from table values that were checked on load (alias, port, label, a plist
that sits in ~/Library/LaunchAgents and is named for its label). Nothing a phone or a model says reaches an argv.
The table is UNTRUSTED DATA: strict keys, short values, loopback ports only.

    gt_engines.py [--table FILE] list|status ALIAS|boot ALIAS|stop ALIAS|swap ALIAS     (the Mac: source "mac")
    gt_engines.py [--table FILE] request JSON [--confirm]      (a phone request: source "phone")
    gt_engines.py [--table FILE] ask TEXT                      (free text -> front door -> request, then perform)

Exit: 0 done, 1 refused or failed, 2 the table or the input is unusable.
"""
import argparse
import datetime
import json
import os
import re
import subprocess
import sys
import time
import urllib.request

DEFAULT_TABLE = os.path.join("~", ".config", "llm-engine", "engines.json")
LOG_PATH = os.path.join("~", ".config", "llm-engine", "engines-log.jsonl")
TABLE_MAX_BYTES = 64 * 1024
VERBS = ("boot", "stop", "swap", "status", "list")
ALL_VERBS = VERBS + ("none",)
ALIAS = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}\Z")
GROUP = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}\Z")
LOOPBACK = re.compile(r"http://(127\.0\.0\.1|localhost):[0-9]{2,5}\Z")
ENGINE_KEYS = {"port", "label", "plist", "phone", "group", "nicknames"}
PARTICIPLE = {"boot": "booted", "stop": "stopped", "swap": "swapped", "status": "checked", "list": "listed"}
BOOT_WAIT_SECONDS = 120
TEXT_MAX = 500


class EngineError(RuntimeError):
    pass


def _default_agents():
    return os.path.join(os.path.expanduser("~"), "Library", "LaunchAgents")


def load_table(path, launch_agents=None):
    """-> {"front_door": {"url", "alias"}, "engines": {alias: {...}}} or raises EngineError."""
    agents = os.path.realpath(launch_agents or _default_agents())
    p = os.path.expanduser(str(path))
    try:
        if os.path.getsize(p) > TABLE_MAX_BYTES:
            raise EngineError("the engine table is over %d KB" % (TABLE_MAX_BYTES // 1024))
        with open(p, encoding="utf-8") as fh:
            raw = json.load(fh)
    except EngineError:
        raise
    except (OSError, ValueError) as exc:
        raise EngineError("the engine table could not be read (%s)" % type(exc).__name__)
    if not isinstance(raw, dict) or set(raw) - {"front_door", "engines", "phone_start"}:
        raise EngineError("the engine table has unknown keys")
    fd = raw.get("front_door")
    if fd is not None:
        if not isinstance(fd, dict) or set(fd) != {"url", "alias"} or not isinstance(fd["url"], str) or \
                not LOOPBACK.match(fd["url"]) or not isinstance(fd["alias"], str) or not ALIAS.match(fd["alias"]):
            raise EngineError("front_door is {url: http://127.0.0.1:PORT, alias}")
    engines = raw.get("engines")
    if not isinstance(engines, dict) or not engines or len(engines) > 32:
        raise EngineError("engines is a short object of alias -> settings")
    out, ports = {}, set()
    for alias, e in engines.items():
        if not isinstance(alias, str) or not ALIAS.match(alias):
            raise EngineError("engine name %r is not valid" % str(alias)[:40])
        if not isinstance(e, dict) or set(e) - ENGINE_KEYS or "port" not in e:
            raise EngineError("%s: unknown or missing keys" % alias)
        port = e["port"]
        if isinstance(port, bool) or not isinstance(port, int) or not 1024 <= port <= 65535 or port in ports:
            raise EngineError("%s: port must be a unique number from 1024 to 65535" % alias)
        ports.add(port)
        label, plist = e.get("label"), e.get("plist")
        if (label is None) != (plist is None):
            raise EngineError("%s: label and plist go together" % alias)
        if label is not None:
            if not isinstance(label, str) or not LABEL.match(label) or not isinstance(plist, str):
                raise EngineError("%s: the launchd label is not valid" % alias)
            if os.path.realpath(os.path.dirname(os.path.expanduser(plist))) != agents or \
                    os.path.basename(plist) != label + ".plist":
                raise EngineError("%s: the plist must be ~/Library/LaunchAgents/<label>.plist" % alias)
        phone = e.get("phone", [])
        if not isinstance(phone, list) or any(v not in VERBS for v in phone) or len(set(phone)) != len(phone):
            raise EngineError("%s: phone is a list of: %s" % (alias, ", ".join(VERBS)))
        group = e.get("group")
        if group is not None and (not isinstance(group, str) or not GROUP.match(group)):
            raise EngineError("%s: group is a short lowercase name" % alias)
        nick = e.get("nicknames", [])
        if not isinstance(nick, list) or len(nick) > 5 or any(
                not isinstance(n, str) or not 1 <= len(n) <= 40 or not re.match(r"[A-Za-z0-9 ._'-]+\Z", n) for n in nick):
            raise EngineError("%s: nicknames are up to 5 short plain names" % alias)
        out[alias] = {"port": port, "label": label, "plist": plist, "phone": list(phone), "group": group,
                      "nicknames": list(nick)}
    return {"front_door": fd, "engines": out, "phone_start": _phone_start(raw.get("phone_start"), out)}


CLAUDE_MODELS = ("haiku", "sonnet", "opus")
FORBIDDEN_FOLDERS = (".claude", ".config", ".ssh", ".gnupg", "Library")      # under the home folder: never a session folder


def _phone_start(ps, engines):
    """The owner's lists for a phone-started session: models (first = default) and real project folders."""
    if ps is None:
        return {"models": [], "folders": []}
    if not isinstance(ps, dict) or set(ps) - {"models", "folders"}:
        raise EngineError("phone_start is {models: [...], folders: [...]}")
    models, folders = ps.get("models", []), ps.get("folders", [])
    if not isinstance(models, list) or len(models) > 8 or len(set(map(str, models))) != len(models):
        raise EngineError("phone_start models is a short list without repeats")
    for m in models:
        if not isinstance(m, str) or not (m in CLAUDE_MODELS or (m.startswith("local:") and m[6:] in engines)):
            raise EngineError("phone_start model %r is not haiku, sonnet, opus or local:<engine in this table>" % str(m)[:40])
    if not isinstance(folders, list) or len(folders) > 8:
        raise EngineError("phone_start folders is a short list")
    home = os.path.realpath(os.path.expanduser("~"))
    out = []
    for f in folders:
        if not isinstance(f, str) or not os.path.isabs(f) or "\x00" in f:
            raise EngineError("phone_start folders are absolute paths")
        real = os.path.realpath(f)
        if not os.path.isdir(real) or real == os.path.dirname(real) or real == home:
            raise EngineError("phone_start folder %r is not an existing project folder" % f[:60])
        if any(real == os.path.join(home, x) or real.startswith(os.path.join(home, x) + os.sep) for x in FORBIDDEN_FOLDERS):
            raise EngineError("phone_start folder %r is a credentials or settings place" % f[:60])
        if real in out:
            raise EngineError("phone_start folders repeat")
        out.append(real)
    return {"models": list(models), "folders": out}


def _http_json(url, body, timeout):
    req = urllib.request.Request(url, json.dumps(body).encode(), {"content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


def _health(port):
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/health" % port, timeout=2) as resp:
            return b'"ok"' in resp.read(256)
    except Exception:                                    # noqa: BLE001 -- unreachable means down
        return False


def _sh(argv):
    r = subprocess.run(argv, capture_output=True, text=True, timeout=30)
    return r.returncode, (r.stderr or "").strip()[:120]


class Engines:
    def __init__(self, table, health=_health, sh=_sh, sleep=time.sleep, clock=time.time, live=None,
                 log_path=LOG_PATH, uid=None):
        self.table, self.health, self.sh, self.sleep, self.clock = table, health, sh, sleep, clock
        self.live = live                                  # callable -> {alias: live sessions}; None = cannot tell
        self.log_path = os.path.expanduser(log_path)
        self.uid = (os.getuid() if hasattr(os, "getuid") else 0) if uid is None else uid      # Windows: no uid; launchctl is macOS

    # -- requests ---------------------------------------------------------------------------------------------
    def check_request(self, obj):
        if not isinstance(obj, dict) or set(obj) - {"verb", "engine"} or obj.get("verb") not in ALL_VERBS:
            raise EngineError("not a valid engine request")
        eng = obj.get("engine")
        if eng is not None and eng not in self.table["engines"]:
            raise EngineError("unknown engine")
        return {"verb": obj["verb"], "engine": eng}

    def parse_text(self, text, fetch=None):
        """Free text -> a checked request, by the front-door model. The model's grammar is a convenience; check_request
        is the rule."""
        fd = self.table.get("front_door")
        if not fd:
            raise EngineError("no front-door model is set in the engine table")
        names = sorted(self.table["engines"])
        hints = "; ".join("%s = %s" % (", ".join("'%s'" % n for n in e["nicknames"]), a)
                          for a, e in sorted(self.table["engines"].items()) if e["nicknames"])
        system = ("You turn a phone request into ONE JSON object. verb: boot (start an engine), stop, swap (stop the "
                  "other engines in its group and start the named one), status (is it up), list (what can run), none "
                  "(anything else, or anything not about engines). engine: one of %s.%s" %
                  (", ".join(names), (" Nicknames: " + hints + ".") if hints else ""))
        schema = {"type": "object", "additionalProperties": False, "required": ["verb"],
                  "properties": {"verb": {"enum": list(ALL_VERBS)}, "engine": {"enum": names}}}
        body = {"model": fd["alias"], "temperature": 0, "max_tokens": 80,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": str(text)[:TEXT_MAX]}],
                "response_format": {"type": "json_schema", "json_schema": {"name": "engine_request", "schema": schema}}}
        try:
            d = (fetch or _http_json)(fd["url"] + "/v1/chat/completions", body, 60)
            content = d["choices"][0]["message"]["content"]
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            raise EngineError("the front-door model did not answer")
        t = re.sub(r"^```(?:json)?\s*|\s*```$", "", str(content or "").strip())
        try:
            return self.check_request(json.loads(t))
        except ValueError:
            raise EngineError("the front-door model did not give a request")

    # -- actions ----------------------------------------------------------------------------------------------
    def perform(self, req, source="phone", confirmed=False, force_unknown_live=False):
        req = self.check_request(req)
        res = self._perform(req, source, confirmed, force_unknown_live)
        res.setdefault("needs_confirm", False)
        self._log(req, source, res)
        return res

    def _perform(self, req, source, confirmed, force):
        v, name = req["verb"], req["engine"]
        if v == "none":
            return {"ok": False, "text": "that is not an engine request"}
        if v == "list":
            return {"ok": True, "text": "engines", "engines": [
                {"engine": a, "up": bool(self.health(e["port"])), "phone": list(e["phone"]), "group": e["group"]}
                for a, e in sorted(self.table["engines"].items())]}
        if name is None:
            return {"ok": False, "text": "%s needs an engine name" % v}
        e = self.table["engines"][name]
        if source == "phone" and v not in e["phone"]:
            return {"ok": False, "text": "%s may not be %s from the phone" % (name, PARTICIPLE[v])}
        if v == "status":
            return {"ok": True, "text": "%s is %s" % (name, "up" if self.health(e["port"]) else "down")}
        if source == "phone" and v in ("stop", "swap") and not confirmed:
            return {"ok": False, "needs_confirm": True, "plan": self._plan(v, name),
                    "text": "this needs your confirmation first"}
        if v == "boot":
            return self._boot(name, e)
        if v == "stop":
            return self._stop(name, e, source, force)
        return self._swap(name, e, source, force)

    def _plan(self, v, name):
        if v == "stop":
            return "stop %s" % name
        others = self._group_others(name)
        return "stop %s, then start %s" % (", ".join(others) or "nothing else", name)

    def _group_others(self, name):
        g = self.table["engines"][name]["group"]
        return sorted(a for a, x in self.table["engines"].items() if a != name and g and x["group"] == g)

    def _depends(self, name, source, force):
        """-> (count, refusal): live sessions that use this engine. Unknown counts as 'cannot tell', which refuses."""
        try:
            lv = self.live() if self.live else None
        except Exception:                                 # noqa: BLE001
            lv = None
        if lv is None:
            if source == "mac" and force:
                return 0, None
            return 0, "cannot tell whether a live session uses %s" % name
        n = int(lv.get(name, 0) or 0)
        return n, ("%d live session(s) use %s" % (n, name)) if n else None

    def _target(self, name):
        return "gui/%d/%s" % (self.uid, self.table["engines"][name]["label"])

    def _stop(self, name, e, source, force):
        _, why = self._depends(name, source, force)
        if why:
            return {"ok": False, "text": "refused: " + why}
        if not e["label"]:
            return {"ok": False, "text": "%s has no launchd job, so no script can stop it" % name}
        if not self.health(e["port"]):
            return {"ok": True, "text": "%s was already stopped" % name}
        rc, err = self.sh(["launchctl", "bootout", self._target(name)])
        return {"ok": rc == 0, "text": "%s stopped" % name if rc == 0 else "could not stop %s: %s" % (name, err)}

    def _boot(self, name, e):
        if self.health(e["port"]):
            return {"ok": True, "text": "%s is already running" % name}
        if not e["label"]:
            return {"ok": False, "text": "%s has no launchd job, so no script can start it" % name}
        rc, _ = self.sh(["launchctl", "print", self._target(name)])
        if rc == 0:
            rc, err = self.sh(["launchctl", "kickstart", self._target(name)])
        else:
            rc, err = self.sh(["launchctl", "bootstrap", "gui/%d" % self.uid, os.path.expanduser(e["plist"])])
        if rc != 0:
            return {"ok": False, "text": "could not start %s: %s" % (name, err)}
        for waited in range(BOOT_WAIT_SECONDS):
            if self.health(e["port"]):
                return {"ok": True, "text": "%s started, ready in %d s" % (name, waited)}
            self.sleep(1)
        return {"ok": False, "text": "%s started but is not ready after %d s" % (name, BOOT_WAIT_SECONDS)}

    def _swap(self, name, e, source, force):
        running = [a for a in self._group_others(name) if self.health(self.table["engines"][a]["port"])]
        for a in running:                                 # check everything before anything stops
            x = self.table["engines"][a]
            if source == "phone" and "stop" not in x["phone"]:
                return {"ok": False, "text": "%s may not be stopped from the phone, so it cannot be swapped out" % a}
            if not x["label"]:
                return {"ok": False, "text": "%s has no launchd job, so no script can stop it" % a}
            _, why = self._depends(a, source, force)
            if why:
                return {"ok": False, "text": "refused: " + why}
        notes = []
        for a in running:
            r = self._stop(a, self.table["engines"][a], source, force)
            notes.append(r["text"])
            if not r["ok"]:
                return {"ok": False, "text": "; ".join(notes)}
        r = self._boot(name, e)
        return {"ok": r["ok"], "text": "; ".join(notes + [r["text"]])}

    # -- the log ----------------------------------------------------------------------------------------------
    def _log(self, req, source, res):
        row = {"time": datetime.datetime.now().astimezone().isoformat(timespec="seconds"), "source": source,
               "verb": req["verb"], "engine": req["engine"], "ok": bool(res.get("ok")),
               "needs_confirm": bool(res.get("needs_confirm")), "text": str(res.get("text", ""))[:160]}
        try:
            os.makedirs(os.path.dirname(self.log_path), exist_ok=True)
            fd = os.open(self.log_path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
            with os.fdopen(fd, "a", encoding="utf-8", newline="\n") as fh:
                fh.write(json.dumps(row) + "\n")
        except OSError:
            pass                                          # a log that cannot be written never blocks the action


def main(argv=None):
    ap = argparse.ArgumentParser(description="the engine table and its fixed scripts")
    ap.add_argument("--table", default=DEFAULT_TABLE)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    for v in ("status", "boot", "stop", "swap"):
        sub.add_parser(v).add_argument("alias")
    rq = sub.add_parser("request")
    rq.add_argument("json")
    rq.add_argument("--confirm", action="store_true")
    sub.add_parser("ask").add_argument("text")
    ap.add_argument("--no-live-check", action="store_true", help="Mac only: stop/swap without knowing the live sessions")
    a = ap.parse_args(argv)
    try:
        m = Engines(load_table(a.table))
        if a.cmd == "ask":
            req, src = m.parse_text(a.text), "phone"
        elif a.cmd == "request":
            req, src = json.loads(a.json), "phone"
        else:
            req, src = {"verb": a.cmd, "engine": getattr(a, "alias", None)}, "mac"
        res = m.perform(req, source=src, confirmed=getattr(a, "confirm", False), force_unknown_live=a.no_live_check)
    except (EngineError, ValueError) as exc:
        print(json.dumps({"ok": False, "text": str(exc)}))
        return 2
    print(json.dumps(res))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
