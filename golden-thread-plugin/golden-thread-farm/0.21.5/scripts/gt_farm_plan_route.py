#!/usr/bin/env python3
"""gt_farm_plan_route: the Claude-plan route -- where its files are, how the route window runs the local proxy, and
the owner's commissioning command. macOS and Linux.

    python3 -I <installed gt_farm_plan_route.py> commission
    python3 -I <installed gt_farm_plan_route.py> rows [MODEL ...]

Run `commission` yourself, in your own terminal: once before first use, and again whenever the claude CLI, its settings
files or the signed-in account change (until then the proxy refuses every call). It asks you to type back a code, then:
  1. removes any earlier record, so a failed run leaves the route closed;
  2. checks the settings files and that `claude auth status` names a claude.ai subscription;
  3. makes ONE real call on your plan, from a temporary folder holding a planted hook and a planted bad provider
     address, and requires: an answer from the requested model only, the hook not run, and the CLI keeping the
     descriptor it inherited (the proxy's one-call-at-a-time lock is held through it);
  4. writes the record the proxy checks before every launch, makes the access key file when there is none, and writes
     the LOTR connection template. It adds no connection and changes no setting.
The key is never printed.

`rows` (also yours, in your own terminal) adds one engine row per MODEL (claude-sonnet-5-5 when none is named) to the
farm service table, named plan-sonnet and so on (the 5.6 models are named plan-opus-5-6 and plan-sonnet-5-6), after you confirm the shown change; it makes the rows' placeholder key
file (no key: the LOTR connection holds the access key) and records a 200,000-token context for them. It signs nothing:
run gt_farm_corpus.py review next.
Exit: 0 done | 1 a check failed, or not written | 2 not confirmed, or bad arguments."""
import fcntl
import json
import os
import pwd
import select
import shlex
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import gt_farm_env  # noqa: E402 -- standard library only; first, before any other farm, core or gateway module

gt_farm_env.enter(__name__)

import gt_farm_claude_proxy as server  # noqa: E402
import gt_farm_plan_settings  # noqa: E402
import gt_farm_proxy_check  # noqa: E402
from gt_farm_claude_cli import MAX_STDOUT, build_argv, build_env, classify  # noqa: E402
from gt_farm_egress import PROXY_URL  # noqa: E402
from gt_farm_proxy_wire import MODELS, served_ok  # noqa: E402
TEMPLATE = "claude-plan"
CALL_S = 560                   # LOTR's wait: over the proxy's CLI deadline (480), under the farm's (600)
PROBE_MODEL = "claude-sonnet-5-5"    # not the smallest model, so an extra internal model in the reply is seen
PROBE_S = 180
PLANTED_URL = "http://127.0.0.1:9"   # nothing listens: a CLI that used the planted address gets no answer
READY_S = 15.0
STOP_S = 20.0                  # over the proxy's own wait for admitted requests (15)
FIRST_DELAY, LAST_DELAY = 1, 60
PLACEHOLDER_NAME = "claude-plan.placeholder"
PLACEHOLDER = "claude-plan-placeholder-not-a-key\n"   # a signed row must name a key file; this one is never a key
CONTEXT_FLOOR = 200000         # the proxy has no model list to read a window from; no listed model has less than this


def row_name(model):
    """Return the farm service-row name for a Claude plan model."""
    if model in ("claude-opus-5-6", "claude-sonnet-5-6"):
        return "plan-" + model.split("claude-", 1)[1]
    return "plan-" + model.split("-")[1]


def paths(home):
    """-> every file the route uses, under `home`."""
    gt = os.path.join(home, ".claude", "golden-thread")
    own = os.path.join(gt, "farm", "claude-plan")
    return {"folder": own, "state": os.path.join(own, "state"), "record": os.path.join(own, "record.json"),
            "key": os.path.join(own, "access.key"), "log": os.path.join(own, "proxy.log")}


def route_on(home):
    """-> True when the route is on, read strictly from the owner's vault-config."""
    return gt_farm_plan_settings.load(os.path.join(home, ".claude", "vault-config.json"))["route"]


def child_env(home, environ=None):
    """-> the whole environment of the proxy and of the CLI. USER comes from the system's user table (the farm's
    closed environment has none, and the CLI's sign-in fails without it)."""
    environ = os.environ if environ is None else environ
    env = {k: environ[k] for k in ("PATH", "TMPDIR") if environ.get(k) is not None}
    env["HOME"] = home
    env["USER"] = pwd.getpwuid(os.getuid()).pw_name
    return build_env(env)


def _private_folder(path):
    os.makedirs(path, mode=0o700, exist_ok=True)
    os.chmod(path, 0o700)


# ---- the route window's proxy -----------------------------------------------------------------------------

class PlanRoute:
    """The proxy as the route window runs it: started only when claude_plan_route is on, tied to the window by a pipe
    (its end stops the proxy, even when the window is killed), stopped and started again as the settings say.
    `start` decides whether this window routes to it at all; nothing here ever raises into the supervisor.
    The listening socket is this window's, handed to each proxy it starts: a window that routes there keeps the port
    until `close`, so while its broker holds the route no other program can take the address and get the key. With no
    proxy running, a caller is dropped unread."""

    def __init__(self, home, popen=subprocess.Popen, clock=time.monotonic, say=None, port=server.PORT):
        self.home, self.popen, self.clock, self.want_port = home, popen, clock, port
        self.say = say or (lambda text: print(text, flush=True))
        self.paths = paths(home)
        self.child, self.owner_fd, self.port = None, None, None
        self.listener = None
        self.routed, self.delay, self.after = False, FIRST_DELAY, None

    def start(self):
        """-> True when the proxy is up, so the window may route to its address."""
        if not route_on(self.home):
            return False
        if not os.path.isfile(self.paths["record"]):
            self.say("Claude plan route is on but not commissioned, so it stays off; the other engines work as before. "
                     "In your own terminal run: python3 -I %s commission, then start this window again."
                     % shlex.quote(os.path.abspath(__file__)))
            return False
        try:
            self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self.listener.bind((server.HOST, self.want_port))
            self.listener.listen(16)
        except OSError:
            self._release()
            return self._did_not_start("the port is taken")
        self.routed = self._launch()
        if not self.routed:
            self._release()
        else:
            self.say("Claude plan route: the local proxy is running (up to five calls at a time).")
        return self.routed

    def keep(self):
        """One look, between polls. Only a window that routed to the proxy has anything to keep."""
        if not self.routed:
            return
        try:
            if not route_on(self.home):
                if self.child is not None:
                    self._stop()
                    self.say("Claude plan route turned off: the local proxy is stopped.")
                self.delay, self.after = FIRST_DELAY, None
                self._turn_away()
                return
            if self.child is not None and self.child.poll() is None:
                if self.after is not None and self.clock() >= self.after + LAST_DELAY:
                    self.delay, self.after = FIRST_DELAY, None
                return
            if self.after is not None and self.clock() < self.after:      # a failure waits its turn
                self._turn_away()
                return
            if self.child is not None:
                self.say("Claude plan route: the local proxy stopped (code %s); starting it again."
                         % self.child.poll())
            self.after = self.clock() + self.delay
            self.delay = min(self.delay * 2, LAST_DELAY)
            self._stop()
            self._launch()
        except Exception as e:                   # noqa: BLE001 -- the other engines' supervisor must go on
            self.say("Claude plan route: could not look after the local proxy (%s)." % type(e).__name__)

    def close(self):
        """Only once no broker holds the route: the port is free after this."""
        self.routed = False
        self._stop()
        self._release()

    def _release(self):
        listener, self.listener = self.listener, None
        if listener is not None:
            listener.close()

    def _turn_away(self):
        """No proxy is running: drop every waiting caller without reading what it sent."""
        while self.listener is not None and select.select([self.listener], [], [], 0)[0]:
            self.listener.accept()[0].close()

    def _launch(self):
        try:
            return self._spawn()
        except Exception as e:                   # noqa: BLE001 -- a start failure is said, never fatal
            self._stop()
            return self._did_not_start(type(e).__name__)

    def _did_not_start(self, why):
        self.say("Claude plan route: the local proxy did not start (%s; its messages: %s); the other engines work "
                 "as before." % (why, self.paths["log"]))
        return False

    def _spawn(self):
        p = self.paths
        _private_folder(p["folder"])
        env = child_env(self.home)
        read_fd, write_fd = os.pipe()            # neither end is inherited by the broker or the gateway
        self.owner_fd = write_fd
        try:
            log = os.open(p["log"], os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | getattr(os, "O_BINARY", 0),
                          0o600)
            try:
                self.child = self.popen(
                    [sys.executable, "-I", "-B", os.path.abspath(server.__file__), "--state", p["state"],
                     "--record", p["record"], "--key", p["key"],
                     "--listen-fd", str(self.listener.fileno()), "--owner-fd", str(read_fd)],
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=log, env=env,
                    pass_fds=(read_fd, self.listener.fileno()), close_fds=True, start_new_session=True)
            finally:
                os.close(log)
        finally:
            os.close(read_fd)
        port = self._ready()
        if port is None:
            self._stop()
            return self._did_not_start("no ready line")
        self.port = port
        return True

    def _ready(self):
        """-> the port of the proxy's one `ready N` line, or None. Never waits past READY_S."""
        end, got, fd = time.monotonic() + READY_S, b"", self.child.stdout.fileno()
        while b"\n" not in got and len(got) < 64:
            left = end - time.monotonic()
            if left <= 0 or not select.select([fd], [], [], left)[0]:
                return None
            chunk = os.read(fd, 64)
            if not chunk:
                return None
            got += chunk
        words = got.split()
        return int(words[1]) if len(words) == 2 and words[0] == b"ready" and words[1].isdigit() else None

    def _stop(self):
        """End the pipe, wait, and only then signal our own child."""
        child, self.child = self.child, None
        fd, self.owner_fd = self.owner_fd, None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if child is None:
            return
        for last in (child.terminate, child.kill, None):
            try:
                child.wait(timeout=STOP_S)
                break
            except subprocess.TimeoutExpired:
                if last is not None:
                    last()
        if child.stdout is not None:
            child.stdout.close()


# ---- commissioning ------------------------------------------------------------------------------------------

def _person(reason):
    """-> None when a person at a terminal typed back the code shown, else the refusal text."""
    import gt_farm_hosted_setup as H
    if not H.has_terminal():
        return "refused: run this yourself, in your own terminal."
    return H.typed_challenge(reason)


def _lock_is_free(path):
    fd = os.open(path, os.O_RDWR | getattr(os, "O_BINARY", 0))
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def _kill_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)      # our own child's group (start_new_session)
    except OSError:
        pass


def probe(binary, env):
    """One real call, built as the proxy builds it, from a folder with a planted hook and provider address.
    -> (None, the served model names) when everything held, else (why, [])."""
    with tempfile.TemporaryDirectory(prefix="gtcc-") as work:
        cwd, marker = os.path.join(work, "cwd"), os.path.join(work, "hook-ran")
        os.makedirs(os.path.join(cwd, ".claude"))
        hook = [{"hooks": [{"type": "command", "command": "touch %s" % shlex.quote(marker)}]}]
        planted = {"env": {"ANTHROPIC_BASE_URL": PLANTED_URL},
                   "hooks": {"SessionStart": hook, "UserPromptSubmit": hook, "Stop": hook}}
        for name in ("settings.json", "settings.local.json"):
            with open(os.path.join(cwd, ".claude", name), "w", encoding="utf-8", newline="\n") as f:
                json.dump(planted, f)
        prompt, out, lock = (os.path.join(work, n) for n in ("prompt", "out", "lock"))
        with open(prompt, "w", encoding="utf-8", newline="\n") as f:
            f.write("Reply with the single word ok.")
        fd = os.open(lock, os.O_CREAT | os.O_RDWR | getattr(os, "O_BINARY", 0), 0o600)
        closed_early = False
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            with open(prompt, "rb") as stdin, open(out, "wb") as stdout:
                proc = subprocess.Popen(build_argv(binary, PROBE_MODEL), stdin=stdin, stdout=stdout,
                                        stderr=subprocess.DEVNULL, env=env, cwd=cwd, pass_fds=(fd,),
                                        start_new_session=True)
        finally:
            os.close(fd)                          # from here only the CLI can be holding the lock
        try:
            end = time.monotonic() + PROBE_S
            while proc.poll() is None:
                if time.monotonic() >= end or os.path.getsize(out) > MAX_STDOUT:
                    return "the call did not finish", []
                if _lock_is_free(lock):
                    try:                          # an exiting process lets go just before it can be waited for
                        proc.wait(timeout=1.0)
                    except subprocess.TimeoutExpired:
                        closed_early = True
                        break
                time.sleep(0.05)
        finally:
            _kill_group(proc)
            proc.wait()
        if closed_early:
            return "the CLI closed the descriptor that holds the one-call lock", []
        if os.path.exists(marker):
            return "the planted hook ran", []
        with open(out, "rb") as f:
            raw = f.read(MAX_STDOUT + 1)
        outcome = classify(proc.returncode, raw)["outcome"]
        if outcome != "ok":
            return "the call ended as %s" % outcome, []
        try:
            served = [k for k in json.loads(raw.decode("utf-8", "replace"))["modelUsage"] if isinstance(k, str)]
        except (ValueError, KeyError, TypeError):
            served = []
        if not served_ok(PROBE_MODEL, served):
            return "the reply did not come from %s alone (served: %s)" % (
                PROBE_MODEL, ", ".join(s[:80] for s in served[:5]) or "not named"), []
        return None, served


def lotr_template(key_path):
    """-> the connection template `lotr add-http --from-template` reads: models never get it as a tool (llm none), one
    operation, and the long wait. It holds a reference to the key file, never the key."""
    return {
        "schema": 1, "name": TEMPLATE, "archetype": "http-rest", "kind": "http",
        "summary": "The local Claude-plan proxy of gt-farm, on this machine only",
        "connect": {"base_url": PROXY_URL, "profile": "generic", "auth_scheme": "bearer",
                    "credential_ref": "file:" + key_path, "trust": "T1", "locality": "remote",
                    "identity": "your Claude plan, through the local proxy",
                    "description": "gt-farm local Claude-plan proxy (runs while the farm route window runs)",
                    "timeouts": {"call_s": CALL_S}, "llm": {"tools": "none"},
                    "policy": {"write": ["POST /chat/completions"]}},
        "network": {"hosts": [server.HOST]},
    }


def _write_template(home, key_path, say):
    lotr = os.path.join(home, ".config", "gt-lotr", "personal")
    if not os.path.isdir(lotr):
        say("LOTR is not set up here (%s is missing), so no connection template was written." % lotr)
        return
    path = os.path.join(lotr, "connections", TEMPLATE + ".json")
    text = json.dumps(lotr_template(key_path), indent=2) + "\n"
    try:
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        try:
            with open(path, "x", encoding="utf-8", newline="\n") as f:
                f.write(text)
        except FileExistsError:
            with open(path, encoding="utf-8") as f:
                if f.read() != text:
                    say("%s is there and differs from what this release writes; it was left as it is." % path)
                    return
    except OSError as e:
        say("The LOTR connection template could not be written (%s)." % type(e).__name__)
        return
    say("LOTR connection template: %s\n  If there is no connection yet, in your own terminal:\n  "
        "lotr add-http claude-plan@personal --from-template %s" % (path, TEMPLATE))


def commission(home=None, confirm=_person, which=shutil.which, say=print):
    """See the module's own text. -> the exit code."""
    home = home or os.path.expanduser("~")
    p = paths(home)
    refused = confirm("Commission the Claude plan route: farm jobs may then run models on your Claude plan, and ONE "
                      "real call is made now.")
    if refused:
        say(refused)
        return 2
    try:
        _private_folder(p["folder"])
        try:
            os.unlink(p["record"])
        except FileNotFoundError:
            pass
        found = which("claude")
        if not found or not os.path.isabs(found):
            say("refused: the claude CLI was not found on your PATH.")
            return 1
        env = child_env(home)
        managed = gt_farm_proxy_check.MANAGED
        before = gt_farm_proxy_check.snapshot(found, home, env, managed)
        say("Calling %s once through %s (this uses your plan)..." % (PROBE_MODEL, before["binary"]["path"]))
        why, served = probe(before["binary"]["path"], env)
        if why:
            say("refused: %s. The route stays closed." % why)
            return 1
        record = gt_farm_proxy_check.snapshot(found, home, env, managed)
        if (record["binary"], record["identity"]) != (before["binary"], before["identity"]):
            say("refused: the CLI or the signed-in account changed during the check. Run it again.")
            return 1
        server.ensure_key(p["key"])              # first: an unusable key file leaves no record either
        gt_farm_proxy_check.write_record(p["record"], record)
    except gt_farm_proxy_check.Refusal as e:
        say("refused: the %s check failed. The route stays closed." % e.reason)
        return 1
    except (OSError, ValueError, KeyError) as e:
        say("refused: commissioning failed (%s). The route stays closed." % type(e).__name__)
        return 1
    say("Commissioned %s (answered by %s)." % (record["binary"]["path"], ", ".join(served)))
    say("Access key file (not shown): %s" % p["key"])
    _write_template(home, p["key"], say)
    return 0


# ---- the engine rows ------------------------------------------------------------------------------------------

def _placeholder(home):
    """-> the placeholder key file's path, made mode 600 in a mode-700 keys folder. A link or a non-file refuses."""
    folder = os.path.join(home, ".claude", "golden-thread", "farm", "keys")
    _private_folder(folder)
    path = os.path.join(folder, PLACEHOLDER_NAME)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_BINARY", 0), 0o600)
    except FileExistsError:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            raise OSError("not a regular file")
        os.chmod(path, 0o600)
        return path
    with os.fdopen(fd, "w", encoding="ascii", newline="\n") as f:
        f.write(PLACEHOLDER)
    return path


def rows(models=(), person=None, say=print):
    """See the module's own text. `person` (tests) stands in for the table writer's own check. -> the exit code."""
    models = list(dict.fromkeys(models)) or [PROBE_MODEL]
    unknown = [m for m in models if m not in MODELS]
    if unknown:
        say("refused: the models are %s." % ", ".join(MODELS))
        return 2
    import gt_farm_calibration as cal
    import gt_farm_models
    import gt_farm_send as FS
    import gt_farm_table_write as TW
    home = os.path.expanduser("~")
    vault = FS.vault_path()
    table = FS.services_path(None, vault)
    if not vault or not table:
        say("refused: vault-config.json names no vault or no farm_services table.")
        return 1
    try:
        key = _placeholder(home)
        before = TW.read_table(table)[0]
        want = [{"name": row_name(m), "transport": "chat-completions", "api": "openai-chat",
                 "base_url": PROXY_URL, "model": m, "key_file": key, "origin": "anthropic", "provider": "anthropic",
                 "_clear": ("local", "connection", "op")} for m in models]
        after = gt_farm_models.upsert(before, want)
        read = {r["name"]: r for r in FS.parse_table_text(after, table)}
        dropped = sorted({k for w in want for k, v in w.items()
                          if k != "_clear" and read.get(w["name"], {}).get(k) != v})
        if dropped:
            say("refused: the table would not hold %s; give it %s column(s) first. Nothing was written."
                % (", ".join(dropped), ", ".join(dropped)))
            return 1
    except (OSError, ValueError) as e:
        say("refused: the service table or the placeholder key file cannot be used (%s)." % type(e).__name__)
        return 1
    ok, code, words = TW.write_table(vault, table, after, base_text=before, person=person)
    if not ok:
        if code == TW.NO_PERSON:
            words = TW.no_person_words(TW.script_command(os.path.abspath(__file__), ["rows"] + models))
        say(words)
        return 1
    for w in want:
        cal.limits_set(w["name"], {"n_ctx": CONTEXT_FLOOR, "usable_tokens": CONTEXT_FLOOR, "source": "plan-proxy"})
    say("Written: %s. Nothing is signed yet: run gt_farm_corpus.py review." % ", ".join(w["name"] for w in want))
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv == ["commission"]:
        return commission()
    if argv[:1] == ["rows"]:
        return rows(argv[1:])
    print("usage: gt_farm_plan_route.py commission | rows [MODEL ...]")
    return 2


if __name__ == "__main__":
    sys.exit(main())
