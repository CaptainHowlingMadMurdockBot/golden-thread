#!/usr/bin/env python3
"""gt_farm_service: the farm broker as a macOS login service. Install it, turn it off and on, and watch it.

    gt_farm_service.py install          install the farm-watch job, then write the LaunchAgent
                                        io.goldenthread.farm-service and start it. Asks the owner check. Refused
                                        without a daily cap (broker_daily_cap_usd) or a signed farm manifest that holds.
    gt_farm_service.py remove           stop the service and delete its LaunchAgent and the farm-watch job
    gt_farm_service.py off [--no-wait]  stop farm sending: write broker/off.json FIRST, then boot the service out
    gt_farm_service.py on               start the service, then remove broker/off.json
    gt_farm_service.py status           what is loaded and what stops sending. Exit 0 when the service has a process
    gt_farm_service.py check            alert through gt_notify (type farm_service). The farm-watch job runs it every
                                        300 s. Exit 0 whether or not it alerts; 3 when an alert could not be recorded

None of these touches the farm period (broker/period.json) or a lockdown (broker/lockdown.json). `remove` leaves an
off.json where it is. install, remove and on do not run from a Claude session; off, status and check do.

Settings (~/.claude/vault-config.json; a file that cannot be read counts as the strict value of each):
farm_require_cap (on), farm_on_needs_check (off), farm_keys_via_lotr (on: every keyed hosted row needs a LOTR route).

What `check` reads from the broker, beside off.json, lockdown.json and period.json. Both are optional:
  broker/heartbeat        its modification time; older than 60 s is an outage
  broker/lifecycle.json   {"off_at": <epoch, written by `off` under spend.lock>,
                           "starts": [{"at": <epoch>, "unclean": bool, "after_off": bool, "alerted": bool,
                                       "unknown": [<job id>, ...]}]}
"""
import os
import sys

# Read before the farm closes its environment. It can only refuse (install, remove, on), never allow.
_IN_CLAUDE = bool(os.environ.get("CLAUDECODE"))

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import gt_farm_env  # noqa: E402 -- standard library only; first, before any other farm module
gt_farm_env.enter(__name__)
sys.dont_write_bytecode = True

import argparse  # noqa: E402
import importlib.util  # noqa: E402
import json  # noqa: E402
import plistlib  # noqa: E402
import re  # noqa: E402
import subprocess  # noqa: E402
import time  # noqa: E402
from types import SimpleNamespace  # noqa: E402

import gt_farm_broker as B  # noqa: E402
import gt_farm_corpus_lib as C  # noqa: E402
import gt_farm_jobrecord as JR  # noqa: E402

LABEL = "io.goldenthread.farm-service"
WATCH_JOB = "farm-watch"
WATCH_LABEL = "io.goldenthread.gt-farm-watch"
SUPERVISOR = "gt_farm_lotr_serve.py"
PERIOD, LIFECYCLE, HEARTBEAT, WATCH_STATE = "period.json", "lifecycle.json", "heartbeat", "service-watch.json"
LOCK_REASONS = ("secret_scan", "spend", "volume", "unknown_engine")
DRAIN_S = 610                       # the plist's ExitTimeOut (600) and a little more
HEARTBEAT_S = 60
RESTARTS, RESTART_WINDOW_S = 5, 600
DAY_S = 86400


def notifier():
    """gt core's gt_notify."""
    d = C.core_dir()
    if d and d not in sys.path:
        sys.path.append(d)
    import gt_notify
    return gt_notify


def _say(text):
    print("gt-farm-service: " + text, flush=True)


def _on(cfg, name, default):
    """-> False only when the setting (or, absent, its default) is "off"; True for a config that cannot be read."""
    if cfg is None:
        return True
    v = cfg.get(name)
    return (str(v).strip().lower() if v not in (None, "") else default) != "off"


def _cap(cfg):
    """-> the daily cap in dollars (0 = none), judged as the broker judges it; None when it cannot be read."""
    if cfg is None:
        return None

    def setting(name, default):
        v = cfg.get(name)
        return str(v).strip() if v not in (None, "") else default
    try:
        return B.daily_cap(SimpleNamespace(setting=setting))
    except B.BrokerError:
        return None


def _number(v):
    return type(v) in (int, float)


class Service:
    def __init__(self, home=None, run=None, sched=None, in_claude=None, now=time.time, sleep=time.sleep,
                 broker_up=None, lotr_up=None, platform=sys.platform):
        self.home = home or os.path.expanduser("~")
        self.gt = os.path.join(self.home, ".claude", "golden-thread")
        self.bdir = os.path.join(self.gt, "broker")
        self.plist = os.path.join(self.home, "Library", "LaunchAgents", LABEL + ".plist")
        self.lotr = os.path.join(self.home, ".config", "gt-lotr", "personal")
        self._sched = sched
        self._run = run
        self.in_claude = _IN_CLAUDE if in_claude is None else in_claude
        self.now, self.sleep, self.platform = now, sleep, platform
        self.broker_up = broker_up or self._broker_up
        self.lotr_up = lotr_up or self._lotr_up

    # ---- gt core and launchd ------------------------------------------------------------------------------------
    @property
    def sched(self):
        """gt_schedule: the installed hooks copy (its owner check answers only from there), else gt core's."""
        if self._sched is None:
            path = os.path.join(self.gt, "hooks", "gt_schedule.py")
            if not os.path.isfile(path):
                path = os.path.join(C.core_dir() or "", "gt_schedule.py")
            spec = importlib.util.spec_from_file_location("gt_schedule_for_farm_service", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            self._sched = mod
        return self._sched

    def run(self, args):
        """launchctl, through gt_schedule.run: starts are journaled, and a test or sandbox changes nothing."""
        return (self._run or self.sched.run)(args)

    def _domain(self):
        return "gui/%d" % os.getuid()

    def _loaded(self, label=LABEL):
        """-> (True | False | None when launchctl could not be asked, pid or None)."""
        r = self.run(["launchctl", "print", "%s/%s" % (self._domain(), label)])
        if r.returncode == 113:
            return False, None
        if r.returncode != 0:
            return None, None
        m = re.search(r"^\s*pid = (\d+)\s*$", r.stdout or "", re.M)
        return True, int(m.group(1)) if m else None

    def _stop(self, wait=True):
        """Boot the service out. With `wait`, until it is gone (its open sends finish first). -> True when done."""
        if self._loaded()[0] is False:
            return True
        r = self.run(["launchctl", "bootout", "%s/%s" % (self._domain(), LABEL)])
        if r.returncode not in (0, 36, 127):                  # refused outright: do not wait for it
            return self._loaded()[0] is False
        if not wait:
            return r.returncode in (0, 36) or self._loaded()[0] is False
        for _ in range(DRAIN_S):
            if self._loaded()[0] is False:
                return True
            self.sleep(1)
        return self._loaded()[0] is False

    def _bootstrap(self):
        return self.run(["launchctl", "bootstrap", self._domain(), self.plist])

    # ---- the broker folder --------------------------------------------------------------------------------------
    def _present(self, name):
        return os.path.lexists(os.path.join(self.bdir, name))

    def _record(self, name):
        """-> (the name is there, its JSON object or None when it is not a private, readable one)."""
        if not self._present(name):
            return False, None
        try:
            fd = B.open_dir(self.bdir, create=False)
            try:
                doc = json.loads(B.read_private(fd, name, 1024 * 1024).decode("utf-8"))
            finally:
                os.close(fd)
        except (B.BrokerError, OSError, ValueError, RecursionError):
            return True, None
        return True, doc if isinstance(doc, dict) else None

    def _write(self, name, doc):
        fd = B.open_dir(self.bdir, create=True)
        try:
            B.write_private(fd, name, json.dumps(doc, allow_nan=False).encode("utf-8"))
        finally:
            os.close(fd)

    def _write_off(self):
        self._write(B.OFF_FILE, {"at": self.now(), "by": "gt_farm_service off"})

    def _mark_off(self):
        """So the broker's next start reports a cut-off send as expected (design 4.6)."""
        fd = B.open_dir(self.bdir, create=True)
        try:
            lock = B.take_lock(fd, 5.0, B.SPEND_LOCK)
            if lock is None:
                raise OSError("spend.lock is held")
            try:
                doc = self._record(LIFECYCLE)[1] or {}
                doc["off_at"] = self.now()
                self._write(LIFECYCLE, doc)
            finally:
                os.close(lock)
        finally:
            os.close(fd)

    def _off_is_valid(self, doc):
        return doc is not None and _number(doc.get("at"))

    # ---- what the farm is set to --------------------------------------------------------------------------------
    def _config(self):
        """-> vault-config.json as a dict ({} when there is none), None when it cannot be read."""
        try:
            with open(os.path.join(self.home, ".claude", "vault-config.json"), encoding="utf-8") as fh:
                cfg = json.load(fh)
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            return None
        return cfg if isinstance(cfg, dict) else None

    def _manifest(self):
        """-> the installed manifest whose schema and signature hold, or None."""
        try:
            return C.load_current(self.home)["manifest"]
        except Exception:                                     # noqa: BLE001 -- any failure is "no manifest"
            return None

    def _period(self):
        """-> (live, ends_at of a period whose proof holds, else None)."""
        doc = self._record(PERIOD)[1]
        if doc is None or not C._gi().verify_farm_period(doc, self.home)[0]:
            return False, None
        return self.now() < doc["ends_at"], doc["ends_at"]

    def _starts(self):
        present, doc = self._record(LIFECYCLE)
        if present and doc is None:
            raise ValueError("lifecycle.json is damaged")
        starts = (doc or {}).get("starts") or []
        return [s for s in starts if isinstance(s, dict) and _number(s.get("at"))]

    def _installed_supervisor(self):
        """-> gt_farm_lotr_serve.py of the INSTALLED gt-farm, or None."""
        try:
            with open(os.path.join(self.home, ".claude", "plugins", "installed_plugins.json"), encoding="utf-8") as fh:
                for entry in json.load(fh)["plugins"]["gt-farm@golden-thread-plugin"]:
                    path = os.path.join(os.path.realpath(entry["installPath"]), "scripts", SUPERVISOR)
                    if os.path.isabs(entry["installPath"]) and os.path.isfile(path):
                        return path
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return None

    def _route_problem(self, rows, need_all):
        """-> why the signed rows cannot be served as set, or None."""
        import gt_farm_lotr_serve as S
        try:
            with open(os.path.join(self.lotr, "registry.json"), encoding="utf-8") as fh:
                connections = json.load(fh)["connections"]
        except (OSError, ValueError, KeyError, TypeError):
            connections = []
        try:
            S.routes_for(rows, connections)                   # two connections for one address stop the supervisor
            keyed = [r for r in rows if r.get("key_ref") != "chatgpt-plan"]
            unrouted = S.routes_for(keyed, connections)[1]
        except ValueError as e:
            return str(e)
        if need_all and unrouted:
            return ("farm_keys_via_lotr is on and these have no LOTR route: %s (add the connection, or set "
                    "farm_keys_via_lotr off)" % ", ".join(unrouted))
        return None

    def _broker_up(self):
        r = subprocess.run([sys.executable, "-I", "-B", os.path.join(HERE, "gt_farm_broker.py"), "status"],
                           capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
        return r.returncode == 0 and r.stdout.startswith("running: pid ")

    def _lotr_up(self):
        """-> None when there is no local gateway the service keeps, else whether it answers."""
        import gt_farm_lotr_serve as S
        sock = S._gateway_socket(self.lotr)
        return None if sock is None else S._ping(sock)

    # ---- install, remove ----------------------------------------------------------------------------------------
    def _document(self, python, supervisor):
        return {
            "Label": LABEL,
            "ProgramArguments": [python, "-I", supervisor, "--service"],
            "RunAtLoad": True,
            "KeepAlive": True,
            "ThrottleInterval": 30,
            "ExitTimeOut": 600,
            "StandardOutPath": os.path.join(self.gt, "farm-service.out"),
            "StandardErrorPath": os.path.join(self.gt, "farm-service.err"),
            "EnvironmentVariables": {"PATH": "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"},
        }

    def _watcher(self, verb):
        """gt_schedule installs (with its own owner check) or removes the farm-watch job."""
        if self.sched.main([verb, WATCH_JOB]) == 0:
            return 0
        _say("the %s job was NOT %s. Run: gt_schedule.py %s %s"
             % (WATCH_JOB, "installed, so nothing alerts" if verb == "install" else "removed", verb, WATCH_JOB))
        return 1

    def _from_claude(self, verb):
        if self.in_claude:
            _say("`%s` does not run from a Claude session; run it in your own terminal" % verb)
        return self.in_claude

    def install(self):
        if self._from_claude("install"):
            return 1
        cfg = self._config()
        if cfg is None:
            _say("NOT INSTALLED: ~/.claude/vault-config.json cannot be read")
            return 1
        why = []
        cap = _cap(cfg)
        if cap is None:
            why.append("broker_daily_cap_usd is not a number of dollars")
        elif cap == 0 and _on(cfg, "farm_require_cap", "on"):
            why.append("no daily cap: set broker_daily_cap_usd (or farm_require_cap off)")
        manifest = self._manifest()
        if manifest is None:
            why.append("no signed farm manifest that holds: sign one with gt_farm_corpus.py")
        else:
            problem = self._route_problem(manifest["rows"], _on(cfg, "farm_keys_via_lotr", "on"))
            if problem:
                why.append(problem)
        supervisor = self._installed_supervisor()
        if supervisor is None:
            why.append("gt-farm is not installed (no %s in the installed plugin)" % SUPERVISOR)
        python = self.sched.recorded_interpreter()
        if not python:
            why.append("no recorded interpreter: run gt's install.sh first")
        elif self.sched.interp_problem(python):
            why.append("the recorded interpreter is refused: %s" % self.sched.interp_problem(python))
        if why:
            for line in why:
                _say("NOT INSTALLED: " + line)
            return 1

        doc = self._document(python, supervisor)
        data = plistlib.dumps(doc)
        try:
            with open(self.plist, "rb") as fh:
                old = fh.read()
        except FileNotFoundError:
            old = None
        loaded, off = self._loaded()[0], self._present(B.OFF_FILE)
        if old != data:
            ok, no = self.sched.person_confirms(
                "Install the farm service? It starts at login, has no window, sends farm jobs while a farm period is "
                "open, and runs: %s -I %s --service" % (python, supervisor))
            if not ok:
                _say("NOT INSTALLED: %s" % no)
                return 1
            try:
                self.sched.journal_job_command("farm-service", doc)
            except self.sched.JournalDown as e:
                _say("NOT INSTALLED: %s" % e)
                return 1
        elif loaded and not off:
            _say("already installed and loaded")
            return self._watcher("install")

        if self._watcher("install") != 0:
            _say("NOT INSTALLED: the farm-watch job was not installed")
            return 1
        if not self._stop():
            if old is None:
                self._watcher("remove")
            _say("NOT INSTALLED: the running service did not stop; nothing was changed")
            return 1
        os.makedirs(self.gt, exist_ok=True)
        if old != data:
            try:
                os.makedirs(os.path.dirname(self.plist), exist_ok=True)
                self.sched.atomic_write(self.plist, data)
            except OSError as e:
                if loaded and old is not None and not off:
                    self._bootstrap()
                if old is None:
                    self._watcher("remove")
                _say("NOT INSTALLED: %s could not be written (%s)" % (self.plist, type(e).__name__))
                return 1
        if off:
            _say("installed, not started: farm sending is off. Run `gt_farm_service.py on`")
        else:
            r = self._bootstrap()
            if r.returncode != 0:
                if old is None:
                    os.unlink(self.plist)
                    self._watcher("remove")
                else:
                    self.sched.atomic_write(self.plist, old)
                    if loaded:
                        self._bootstrap()
                _say("NOT INSTALLED: launchctl bootstrap refused: %s" % (r.stderr or "").strip()[:200])
                return 1
            _say("installed and started: %s" % self.plist)
        return 0

    def remove(self):
        if self._from_claude("remove"):                      # with no plist, brokers outside the service run again
            return 1
        if not self._stop():
            _say("NOT REMOVED: the service did not stop")
            return 1
        try:
            os.unlink(self.plist)
        except FileNotFoundError:
            pass
        except OSError as e:
            _say("NOT REMOVED: %s could not be deleted (%s)" % (self.plist, type(e).__name__))
            return 1
        _say("the service is removed")
        if self._present(B.OFF_FILE):
            _say("farm sending stays off; `gt_farm_service.py on` clears it")
        return self._watcher("remove")

    # ---- off, on ------------------------------------------------------------------------------------------------
    def off(self, wait=True):
        try:
            self._write_off()
            written = True
        except (B.BrokerError, OSError):
            written = False
        if written:
            try:
                self._mark_off()
            except (B.BrokerError, OSError, ValueError):
                _say("lifecycle.json could not be marked; a cut-off send will be reported as unclean")
        stopped = self._stop(wait)
        present = self._present(B.OFF_FILE)
        if not present:
            _say("off.json could NOT be written: a broker started later could send")
        if not stopped:
            _say("the service has NOT stopped" + ("; off.json stops new sends" if present else ""))
        if present and stopped:
            _say("farm sending is off" + ("" if wait else " (open sends may still be finishing)"))
            return 0
        return 1

    def _notes(self):
        if self._present(B.LOCKDOWN_FILE):
            _say("still locked down: nothing is sent until you open a new period (gt_farm_open.py)")
        elif not self._period()[0]:
            _say("no live farm period: jobs wait until you open one (gt_farm_open.py)")

    def on(self):
        if self._from_claude("on"):
            return 1
        seen = self._record(B.OFF_FILE)
        off = self._present(B.OFF_FILE)
        installed = os.path.isfile(self.plist)
        if not installed and not off:
            _say("the service is not installed: run `gt_farm_service.py install`")
            return 1
        if off and _on(self._config(), "farm_on_needs_check", "off"):
            ok, no = self.sched.person_confirms("Turn farm sending back on?")
            if not ok:
                _say("farm sending stays off: %s" % no)
                return 1
        if installed:
            loaded = self._loaded()[0]
            if loaded is None:
                _say("launchctl could not be asked; nothing was changed")
                return 1
            if loaded and not off:
                _say("already on")
                self._notes()
                return 0
            if loaded and not self._stop():            # the instance an `off` is still draining
                _say("the service is still stopping; farm sending stays off. Try again shortly")
                return 1
        if not installed:
            if off:
                present, doc = self._record(B.OFF_FILE)
                if present and doc != seen[1]:
                    _say("off was run again meanwhile; farm sending stays off")
                    return 1
                try:
                    os.unlink(os.path.join(self.bdir, B.OFF_FILE))
                except OSError as e:
                    _say("off.json could not be removed (%s); farm sending stays off" % type(e).__name__)
                    return 1
            _say("off.json is removed. The service is not installed")
            return 0
        r = self._bootstrap()
        if r.returncode != 0 and self._loaded()[0] is not True:
            _say("launchctl bootstrap refused: %s" % (r.stderr or "").strip()[:200])
            return 1
        if off:
            present, doc = self._record(B.OFF_FILE)
            if present and doc != seen[1]:
                _say("off was run again meanwhile; farm sending stays off")
                return 1
            try:
                os.unlink(os.path.join(self.bdir, B.OFF_FILE))
            except OSError as e:
                _say("off.json could not be removed (%s); farm sending stays off" % type(e).__name__)
                return 1
        _say("farm sending is on")
        self._notes()
        return 0

    # ---- status -------------------------------------------------------------------------------------------------
    def status(self):
        loaded, pid = self._loaded()
        if loaded is None:
            service = "unknown (launchctl did not answer)"
        elif not loaded:
            service = "not loaded"
        else:
            service = "running (pid %d)" % pid if pid else "loaded, no process"
        print("service: %s" % service)
        print("installed: %s" % ("yes" if os.path.isfile(self.plist) else "no"))
        watcher = self._loaded(WATCH_LABEL)[0]
        print("watcher: %s" % ("unknown (launchctl did not answer)" if watcher is None else
                               "loaded" if watcher else "not loaded"))
        print("off: %s" % ("yes" if self._present(B.OFF_FILE) else "no"))
        print("lockdown: %s" % (self._lock_reason() if self._present(B.LOCKDOWN_FILE) else "no"))
        live, ends = self._period()
        print("period: %s" % ("live until %s" % self._when(ends) if live else "none live"))
        cap = _cap(self._config())
        print("daily cap: %s" % ("unreadable" if cap is None else "$%.2f" % cap if cap else "none"))
        print("signed manifest: %s" % ("holds" if self._manifest() is not None else "none that holds"))
        print("While a period is live, any program running as you can submit jobs.")
        return 0 if pid else 1

    def _lock_reason(self):
        reason = (self._record(B.LOCKDOWN_FILE)[1] or {}).get("reason")
        return reason if reason in LOCK_REASONS else "reason unknown"

    def _when(self, epoch):
        return time.strftime("%a %d %b %H:%M", time.localtime(epoch))

    # ---- check (design 5) ---------------------------------------------------------------------------------------
    # Each returns [(key, level, message)]. Messages are fixed words: nothing from a job, a key or a file's text.
    def _check_health(self):
        if self._off_is_valid(self._record(B.OFF_FILE)[1]):
            return []                                          # an intended state
        loaded, pid = self._loaded()
        bad = []
        if loaded is not True:
            bad.append("the service is not loaded")
        elif pid is None:
            bad.append("the service has no process")
        else:
            if not self.broker_up():
                bad.append("the broker does not answer")
            if self.lotr_up() is False:
                bad.append("the LOTR gateway does not answer")
            try:
                beat = os.lstat(os.path.join(self.bdir, HEARTBEAT)).st_mtime
            except FileNotFoundError:
                beat = None
            if beat is not None and self.now() - beat > HEARTBEAT_S:
                bad.append("the broker's heartbeat is older than %d s" % HEARTBEAT_S)
        if sum(1 for s in self._starts() if self.now() - s["at"] <= RESTART_WINDOW_S) > RESTARTS:
            bad.append("the broker restarted more than %d times in 10 minutes" % RESTARTS)
        return [("health", "critical", "Farm service: %s" % "; ".join(bad))] if bad else []

    def _check_starts(self):
        out = []
        for s in self._starts():
            if s.get("unclean") is not True or s.get("alerted") is True:
                continue
            ids = s.get("unknown") if isinstance(s.get("unknown"), list) else []
            named = ", ".join([j for j in ids if isinstance(j, str) and len(j) <= 40 and JR.JOB_RE.match(j)][:5])
            tail = " Unknown after dispatch, never resent%s" % (": " + named if named else "")
            if s.get("after_off") is True:
                out.append(("start:%d" % s["at"], "warning", "The farm broker was cut off after an off." + tail))
            else:
                out.append(("start:%d" % s["at"], "critical",
                            "The farm broker started after an unclean exit." + tail))
        return out

    def _check_lockdown(self):
        if not self._present(B.LOCKDOWN_FILE):
            return []
        return [("lockdown", "critical", "The farm is locked down (%s); nothing hosted is sent. To clear it, open a "
                                         "new period: gt_farm_open.py" % self._lock_reason())]

    def _check_cap(self):
        cfg = self._config()
        cap = _cap(cfg)
        if cap is None:
            return [("cap", "critical", "The daily cap cannot be read (broker_daily_cap_usd); hosted sends are refused")]
        if cap == 0 and _on(cfg, "farm_require_cap", "on"):
            return [("cap", "critical", "No daily cap is set (broker_daily_cap_usd); the service refuses hosted sends")]
        return []

    def _check_manifest(self):
        if self._manifest() is not None:
            return []
        return [("manifest", "critical", "No signed farm manifest that holds; nothing hosted is sent. Sign one with "
                                         "gt_farm_corpus.py")]

    def _jobs_waiting(self, ends):
        since = max(self.now() - DAY_S, ends or 0)
        root = os.path.join(self.gt, "farm", "jobs")
        return any(r.get("reason") == "no_period" and _number(r.get("ended")) and r["ended"] >= since
                   for r in JR.listing(root))

    def _check_period(self):
        live, ends = self._period()
        if live:
            if ends - self.now() > DAY_S:
                return []
            return [("period", "warning", "The farm period ends within 24 h (%s). Open a new one: gt_farm_open.py"
                     % self._when(ends))]
        if self._jobs_waiting(ends):
            return [("period", "action_required", "No live farm period and jobs are waiting. Open one: "
                                                  "gt_farm_open.py")]
        return [("period", "warning", "No live farm period; hosted jobs wait until you open one: gt_farm_open.py")]

    def _check_off(self):
        present, doc = self._record(B.OFF_FILE)
        if not present:
            return []
        odd = "" if self._off_is_valid(doc) else " (off.json is not a valid record)"
        return [("off", "warning", "Farm sending is off%s. Turn it on in your own terminal: gt_farm_service.py on"
                 % odd)]

    def rows(self):
        out = []
        for name, judge in (("health", self._check_health), ("restarts", self._check_starts),
                            ("lockdown", self._check_lockdown), ("daily cap", self._check_cap),
                            ("manifest", self._check_manifest), ("period", self._check_period),
                            ("off switch", self._check_off)):
            try:
                out.extend(judge())
            except Exception as e:                             # noqa: BLE001 -- unjudged is never healthy
                out.append(("unchecked:" + name, "critical", "gt could not check the farm service's %s (%s)"
                            % (name, type(e).__name__)))
        return out

    def check(self):
        """A warning is sent once a day while it lasts; a worse state every time (gt_notify folds repeats into the
        waiting one); an unclean start once."""
        state = self._record(WATCH_STATE)[1] or {}
        sent = state.get("sent") if isinstance(state.get("sent"), dict) else {}
        reported = state.get("starts") if isinstance(state.get("starts"), list) else []
        keep, failed, now = {}, False, self.now()
        for key, level, message in self.rows():
            print("%s: %s" % (level, message), flush=True)
            if key in reported:
                continue
            last = sent.get(key)
            if (level == "warning" and isinstance(last, dict) and last.get("message") == message
                    and _number(last.get("at")) and 0 <= now - last["at"] < DAY_S):
                keep[key] = last
                continue
            ref = "farm-service"
            if key == "off":                                   # a new ref each day, so it comes back each day
                ref = "farm-service off %s" % time.strftime("%Y-%m-%d", time.localtime(now))
            try:
                res = notifier().notify("farm_service", level, message, ref, home=self.home, now=int(now))
            except Exception as e:                             # noqa: BLE001
                res = {"ok": False, "error": type(e).__name__}
            if not res.get("ok"):
                failed = True
                _say("the alert could NOT be recorded: %s" % res.get("error"))
                continue
            keep[key] = {"at": now, "message": message}
            if key.startswith("start:"):
                reported.append(key)
        try:
            self._write(WATCH_STATE, {"sent": keep, "starts": reported[-50:]})
        except (B.BrokerError, OSError):
            _say("the watcher's notes could not be written; warnings will repeat")
        return 3 if failed else 0


def main(argv=None, service=None):
    ap = argparse.ArgumentParser(prog="gt_farm_service.py", description="the farm broker as a macOS login service")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("install", "remove", "on", "status", "check"):
        sub.add_parser(name)
    sub.add_parser("off").add_argument("--no-wait", action="store_true",
                                       help="do not wait for open sends to finish")
    a = ap.parse_args(argv)
    service = service or Service()
    if service.platform != "darwin":
        _say("the farm service is macOS only")
        return 0 if a.cmd == "check" else 1
    if a.cmd == "off":
        return service.off(wait=not a.no_wait)
    return getattr(service, a.cmd)()


if __name__ == "__main__":
    sys.exit(main())
