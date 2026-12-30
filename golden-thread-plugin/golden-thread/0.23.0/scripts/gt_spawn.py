#!/usr/bin/env python3
"""gt_spawn.py: the one door that starts a worker session (design-workers 5.2, job D1).

  gt_spawn.py start --kind KIND --brief-file F [--model M] [--effort E] [--minutes N] [--report PATH]
  gt_spawn.py start "a one-line brief" [--kind KIND] [--model M] [--effort E] [--minutes N] [--report PATH]
  gt_spawn.py start --spec JOB [--input K=V] [--input-file K=F] [--vault V]
                    [--scratch-run R [--scratch-unit U]] [--minutes N] [--report PATH]
  gt_spawn.py wait ID [--minutes N]
  gt_spawn.py result ID [--json]
  gt_spawn.py list
  gt_spawn.py stop ID

Everything that really runs a worker goes through a host object with
start(spec), alive(row), stop(row) and answer(row). The host is, in this
order: the one given to main() or set_host(); the program GT_SPAWN_HOST
names (CommandHost: the prompt on stdin, then
-p --model M --effort E --allowedTools A,B, its stdout saved whole as the
worker's report); the HOST of the module gt_spawn_host. With none of
them, `start` exits 3 and says so.

`start` prints its line only after the host answered with a session id or
a pid, and both are written to the ledger row. A host that cannot start
(an error, or an answer with no id) leaves an ended row, exit 1, with the
reason in limits.start_failed, and `start` exits 1 with no line. `wait`
and `list` ask the host's alive() each time; no state is stored. A row
with no end whose worker is not alive is listed as lost.

A brief given as the argument must be one line; without --kind its kind
is "lookup", the cheapest pick.

`start --spec JOB` takes the prompt, tools, model and effort from
gt_agent_spec.py (its _spec_or_exit, render and agent_settings; its rules
are not copied here). A render that is refused starts nothing, exit 1, and
its message is shown. --spec cannot be combined with --kind, --brief-file,
--model or --effort. The spec route is governed by gt_agent_spec's own
rules (the intake scan, the stage's tool list), not by agent_spawn_guard.

`result ID` and the end of `wait` (the worker finished) save the worker's
final answer to the row's report path: mode 600, written whole to a private
file beside it and renamed into place, never through a link (a link at the
report path is refused, exit 2). They then print the first 40 lines of the
answer through the credential filter, and the path. A worker with no answer
says so and exits 1.

`result ID --json` prints exactly the worker's final answer when it is one
JSON document (for gt_ingest_pipeline.py packet --result-file); anything
else exits 1 and says so. The credential filter applies to what is
printed, never to the saved report: a JSON answer is filtered by its
structure (a credential key's value, a credential line inside a string, a
JSON document inside a string) and stays valid JSON, printed byte for byte
when nothing is redacted; other text has the rest of each credential line
redacted.

Rules kept here:

* the kind must be one pick_model knows; the model and effort come from
  pick_model.pick(kind); a higher --model needs a line "REASON: ..." in
  the brief;
* a brief must exist, must not be empty, must not start with "/" or "!",
  and must be more than one word (a "Task: " prefix does not count as a
  word);
* no more than 8 live workers at once;
* the brief's text is given to the host, never written to the ledger;
* `wait` stops only its own worker, by the recorded id, when the minutes
  are over;
* when the DART module is installed, `start` asks the existing decide()
  of agent_spawn_guard.py (the brief is the prompt) and refuses with its
  message; no module, or an error inside it, allows the start and logs
  one line.

Exit codes: 0 done, 1 failed, 2 refused, 3 no host, 4 stopped at the limit.

Standard library only.
"""
import argparse
import glob
import hashlib
import importlib.util
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))

CAP = 8
POLL_SECONDS = 2.0
DEFAULT_WAIT_MINUTES = 30
PRINT_LINES = 40
MAX_MINUTES = 24 * 60
MAX_BRIEF_BYTES = 1024 * 1024

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_REFUSED = 2
EXIT_NO_HOST = 3
EXIT_LIMIT = 4

EFFORTS = ("-", "low", "medium", "high", "xhigh", "max")
LOW_MODELS = ("farm", "haiku")
TASK_PREFIX = "Task: "
DEFAULT_KIND = "lookup"
REASON_CHARS = 300

_HOST_ID_FIELDS = ("session_id", "platform_id", "pid_start", "name")

HOST = None


class Refused(Exception):
    """The door refused the request."""


class Failed(Exception):
    """The request could not be done."""


class NoHost(Exception):
    """No host is installed."""


def set_host(host):
    global HOST
    HOST = host


install_host = set_host


# helpers ----------------------------------------------------------------


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise Failed("cannot load %s" % path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_CACHE = {}


def _ledger():
    if "ledger" not in _CACHE:
        path = os.path.join(HERE, "gt_worker_ledger.py")
        if not os.path.isfile(path):
            raise Failed("the worker ledger is missing: %s" % path)
        _CACHE["ledger"] = _load(path, "gt_worker_ledger_for_spawn")
    return _CACHE["ledger"]


def _version_key(path):
    version = os.path.basename(os.path.dirname(os.path.dirname(path)))
    parts = []
    for piece in re.split(r"[.\-]", version):
        parts.append((0, int(piece), "") if piece.isdigit() else (1, 0, piece))
    return parts


def _pick_model():
    if "pick" not in _CACHE:
        beside = os.path.join(HERE, "pick_model.py")
        if os.path.isfile(beside):
            path = beside
        else:
            found = glob.glob(os.path.join(ROOT, "golden-thread-dart", "*",
                                           "scripts", "pick_model.py"))
            if not found:
                raise Failed("pick_model.py was not found")
            path = sorted(found, key=_version_key)[-1]
        _CACHE["pick"] = _load(path, "pick_model_for_spawn")
    return _CACHE["pick"]


def _guard():
    if "guard" not in _CACHE:
        found = glob.glob(os.path.join(ROOT, "golden-thread-dart", "*",
                                       "scripts", "agent_spawn_guard.py"))
        _CACHE["guard"] = (_load(sorted(found, key=_version_key)[-1],
                                 "agent_spawn_guard_for_spawn") if found else None)
    return _CACHE["guard"]


def _guard_log(guard, record):
    path = getattr(guard, "LOG", None)
    if not isinstance(path, str) or not path:
        return
    line = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "door": "gt_spawn"}
    line.update(record)
    try:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(line, default=str) + "\n")
    except OSError:
        pass


_KIND_LINE = re.compile(r"^\s*KIND:\s*(\S+)\s*$", re.M)


def _apply_rules(kind, brief, model, effort):
    """Ask the DART guard's decide(); refuse with its message. Fails open."""
    try:
        guard = _guard()
    except Exception as error:  # noqa: BLE001 -- a broken guard allows the start
        _CACHE["guard"] = None
        sys.stderr.write("gt_spawn: the build rules could not be loaded, the start "
                         "is allowed: %s\n" % error)
        return
    if guard is None or not callable(getattr(guard, "decide", None)):
        sys.stderr.write("gt_spawn: the DART build rules are not installed, the "
                         "start is allowed\n")
        return
    head = "\n".join(brief.splitlines()[:12])
    found = _KIND_LINE.search(head)
    if found is None:
        prompt = "KIND: %s\n%s" % (kind, brief)
    elif found.group(1) != kind:
        raise Refused("the brief's KIND line says %r but --kind is %r"
                      % (found.group(1), kind))
    else:
        prompt = brief
    tool_input = {"prompt": prompt}
    if model:
        tool_input["model"] = model
    if effort:
        tool_input["effort"] = effort
    try:
        allow, message, record = guard.decide(tool_input)
    except Exception as error:  # noqa: BLE001 -- fail open, as the hook does
        _guard_log(guard, {"allowed": True, "kind": kind,
                           "error": "%s: %s" % (type(error).__name__, error)})
        sys.stderr.write("gt_spawn: the build rules raised an error, the start is "
                         "allowed: %s\n" % error)
        return
    entry = {"allowed": bool(allow)}
    if isinstance(record, dict):
        entry.update(record)
        entry["allowed"] = bool(allow)
    _guard_log(guard, entry)
    if not allow:
        raise Refused(message or "the build rules refused this start")


def _need_host(host):
    if host is None:
        raise NoHost("no host is installed, so no worker can be started or "
                     "reached (the real host is a later item)")


def _is_alive(host, row):
    try:
        return bool(host.alive(row))
    except Exception as error:  # noqa: BLE001
        raise Failed("the host could not say whether %s is alive: %s"
                     % (row.get("id"), error))


def _live_count(ledger, home, host):
    found, _skipped = ledger.rows(home)
    live = 0
    for row in found:
        if row.get("ended"):
            continue
        if _is_alive(host, row):
            live += 1
    return live


def _minutes(value):
    if value is None:
        raise Refused("no minutes given")
    if isinstance(value, bool):
        raise Refused("bad minutes: %r" % (value,))
    try:
        number = int(str(value).strip())
    except ValueError:
        raise Refused("bad minutes: %r" % (value,))
    if number < 1 or number > MAX_MINUTES:
        raise Refused("minutes must be from 1 to %d, not %d" % (MAX_MINUTES, number))
    return number


def _read_brief(path):
    if not path:
        raise Refused("no brief file given")
    if not os.path.isfile(path):
        raise Refused("the brief file does not exist: %s" % path)
    try:
        size = os.path.getsize(path)
        if size > MAX_BRIEF_BYTES:
            raise Refused("the brief file is too large: %s" % path)
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()
    except UnicodeDecodeError:
        raise Refused("the brief file is not UTF-8 text: %s" % path)
    except OSError as error:
        raise Refused("cannot read the brief file %s: %s" % (path, error))
    return _check_brief(text)


def _inline_brief(text):
    """A brief given as the argument of `start`: one line, then the same
    rules as a brief file."""
    text = str(text)
    if len(text.splitlines()) > 1:
        raise Refused("a brief given as the argument must be one line: put a "
                      "longer brief in --brief-file")
    if len(text.encode("utf-8", errors="replace")) > MAX_BRIEF_BYTES:
        raise Refused("the brief is too large")
    return _check_brief(text)


def _check_brief(text):
    body = text.strip()
    if not body:
        raise Refused("the brief is empty")
    if body[0] in "/!":
        raise Refused("a brief must not start with %r" % body[0])
    rest = body[len(TASK_PREFIX):] if body.startswith(TASK_PREFIX) else body
    if len(rest.split()) < 2 and not (body.startswith(TASK_PREFIX) and rest.split()):
        raise Refused("a one-word brief needs the prefix %r" % TASK_PREFIX)
    return text


def _has_reason(text):
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("REASON:") and line[len("REASON:"):].strip():
            return True
    return False


def _choose(pick_mod, kind, want_model, want_effort, brief):
    table = getattr(pick_mod, "TABLE", None)
    if isinstance(table, dict) and kind not in table:
        raise Refused("unknown kind %r" % kind)
    try:
        picked = pick_mod.pick(kind)
    except SystemExit as error:
        raise Refused(str(error.code) if error.code else "unknown kind %r" % kind)
    model = picked["model"]
    effort = picked["effort"]
    if want_model and want_model != model:
        rungs = list(getattr(pick_mod, "RUNGS", ["sonnet", "opus", "fable"]))
        if want_model not in rungs and want_model not in LOW_MODELS:
            raise Refused("unknown model %r" % want_model)

        def index(name):
            return rungs.index(name) if name in rungs else -1

        if index(want_model) > index(model) and not _has_reason(brief):
            raise Refused("--model %s is above the table's %s for %s: the brief "
                          "needs a line \"REASON: ...\"" % (want_model, model, kind))
        model = want_model
    if want_effort:
        if want_effort not in EFFORTS:
            raise Refused("unknown effort %r" % want_effort)
        effort = want_effort
    return model, effort


def _host_name(host, reply):
    if isinstance(reply, dict):
        name = reply.get("host")
        if isinstance(name, str) and name.strip() and not re.search(r"\s", name):
            return name
    name = getattr(host, "name", None)
    if isinstance(name, str) and name.strip() and not re.search(r"\s", name):
        return name
    return type(host).__name__ or "host"


# the command host -------------------------------------------------------


_CHILDREN = {}


def _default_output(home, wid):
    return os.path.join(home, ".claude", "golden-thread", "state", "worker-output",
                        wid + ".out")


def _write_all(fd, data):
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        view = view[written:]


class CommandHost(object):
    """Runs a worker as one program, named by GT_SPAWN_HOST.

    The prompt goes in on stdin, from a private file unlinked before the
    program starts, so it is never left on disk; model, effort and tools go
    in as arguments; the program's stdout is the answer, saved whole to the
    report path.
    """

    name = "command"

    def __init__(self, path):
        self.path = path

    @staticmethod
    def _pid(row):
        pid = row.get("pid")
        if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
            return pid
        return None

    @staticmethod
    def _output(row):
        return row.get("report_path") or _default_output(os.path.expanduser("~"), row["id"])

    def start(self, spec):
        argv = [self.path, "-p"]
        if spec.get("model"):
            argv += ["--model", str(spec["model"])]
        if spec.get("effort") and spec["effort"] != "-":
            argv += ["--effort", str(spec["effort"])]
        tools = [str(tool) for tool in spec.get("tools") or []]
        if tools:
            argv += ["--allowedTools", ",".join(tools)]
        out_path = self._output(spec)
        folder = os.path.dirname(out_path) or "."
        os.makedirs(folder, mode=0o700, exist_ok=True)
        out_fd = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC
                         | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            in_fd, in_path = tempfile.mkstemp(prefix=".brief-", dir=folder)
            try:
                try:
                    _write_all(in_fd, str(spec.get("brief") or "").encode("utf-8"))
                    os.lseek(in_fd, 0, os.SEEK_SET)
                finally:
                    try:
                        os.unlink(in_path)
                    except OSError:
                        pass
                proc = subprocess.Popen(argv, stdin=in_fd, stdout=out_fd,
                                        stderr=subprocess.DEVNULL, close_fds=True,
                                        start_new_session=True)
            finally:
                os.close(in_fd)
        finally:
            os.close(out_fd)
        _CHILDREN[proc.pid] = proc
        return {"host": self.name, "pid": proc.pid}

    def alive(self, row):
        pid = self._pid(row)
        if pid is None:
            return False
        proc = _CHILDREN.get(pid)
        if proc is not None:
            return proc.poll() is None
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False
        return True

    def stop(self, row):
        pid = self._pid(row)
        if pid is None:
            return False
        proc = _CHILDREN.get(pid)
        if proc is not None:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            return True
        killpg = getattr(os, "killpg", None)
        try:
            if killpg is not None:
                killpg(pid, signal.SIGTERM)
            else:
                os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            return True
        return True

    def answer(self, row):
        if self.alive(row):
            return None
        try:
            with open(self._output(row), "rb") as handle:
                data = handle.read()
        except FileNotFoundError:
            return None
        if not data:
            return None
        return data.decode("utf-8", errors="replace")


def _env_host():
    path = os.environ.get("GT_SPAWN_HOST")
    return CommandHost(path) if path else None


def _module_host():
    """The HOST of the module gt_spawn_host (already imported, or the file
    beside this one), or None."""
    module = sys.modules.get("gt_spawn_host")
    if module is None:
        path = os.path.join(HERE, "gt_spawn_host.py")
        if not os.path.isfile(path):
            return None
        try:
            module = _load(path, "gt_spawn_host")
        except Exception as error:  # noqa: BLE001 -- a broken host module is no host
            sys.stderr.write("gt_spawn: gt_spawn_host.py could not be loaded: %s\n"
                             % error)
            return None
    return getattr(module, "HOST", None)


# the credential filter (what is printed, never the saved report) --------


REDACTED = "[REDACTED]"
_STRONG_WORDS = (r"pass(?:word|wd|phrase)|pwd|secret|credential|authorization|cookie|apikey"
                 r"|(?:api|access|private|secret|auth|session|signing|client|master"
                 r"|encryption)[ \t_.-]*key")
_STRONG_KEY_RE = re.compile(_STRONG_WORDS, re.I)
_TOKEN_KEY_RE = re.compile(r"token", re.I)
# A credential word (with any prefix or suffix: secret_key, passwords, API key),
# an optional closing quote (escaped or not), ":" or "=", then the rest of the line.
_CRED_LINE_RE = re.compile(
    r"(?P<key>[\w.-]*?(?:" + _STRONG_WORDS + r"|token)[\w.-]*(?:\\?[\"'])?)"
    r"(?P<sep>[ \t]*[:=][ \t]*)\S[^\r\n]*", re.I)
_BEARER_RE = re.compile(r"\b(?P<scheme>bearer|basic)[ \t]+[A-Za-z0-9._~+/=-]{8,}", re.I)
_TOKEN_SHAPES_RE = re.compile(
    r"\b(?:sk-(?:ant-|proj-)?[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}"
    r"|github_pat_[A-Za-z0-9_]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}"
    r"|AIza[0-9A-Za-z_-]{30,}|glpat-[A-Za-z0-9_-]{20,})")
_PEM_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?"
                     r"(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)", re.S)
_RANK = {None: 0, "token": 1, "strong": 2}


def _no_constant(name):
    raise ValueError("not JSON: %s" % name)


def _strict_json(text, repeated=None):
    """One JSON document (NaN and Infinity refused), or ValueError. A key
    given twice in one object is added to `repeated` (a list): the parsed
    value keeps only the last one, so the text holds more than the value."""

    def pairs(items):
        out = {}
        for key, item in items:
            if key in out and repeated is not None:
                repeated.append(key)
            out[key] = item
        return out

    return json.loads(text, parse_constant=_no_constant, object_pairs_hook=pairs)


def _redact_text(text):
    text = _PEM_RE.sub(REDACTED, text)
    text = _CRED_LINE_RE.sub(lambda m: m.group("key") + m.group("sep") + REDACTED, text)
    text = _BEARER_RE.sub(lambda m: m.group("scheme") + " " + REDACTED, text)
    return _TOKEN_SHAPES_RE.sub(REDACTED, text)


def _key_class(key):
    if not isinstance(key, str):
        return None
    if _STRONG_KEY_RE.search(key):
        return "strong"
    if _TOKEN_KEY_RE.search(key):
        return "token"
    return None


def _redact_string(value):
    if value.strip()[:1] in ("{", "["):
        repeated = []
        try:
            parsed = _strict_json(value, repeated)
        except (ValueError, RecursionError):
            parsed = None
        else:
            red = _redact_value(parsed, None)
            if red == parsed and not repeated:
                return value
            # A repeated key's earlier value is not in `parsed`, so it was not
            # filtered: print the filtered value, never the original text.
            return json.dumps(red, ensure_ascii=False)
    return _redact_text(value)


def _redact_value(value, cred):
    """A parsed JSON value with its secrets replaced. `cred`: None, "token"
    (strings redacted, numbers kept: token counts) or "strong"."""
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            inner = _key_class(key)
            out[key] = _redact_value(item, inner if _RANK[inner] > _RANK[cred] else cred)
        return out
    if isinstance(value, list):
        return [_redact_value(item, cred) for item in value]
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return REDACTED if cred == "strong" else value
    if isinstance(value, str):
        if cred and value:
            return REDACTED
        return _redact_string(value)
    return value


def _filter_output(text):
    """What is printed: a JSON answer filtered by structure (still valid JSON,
    unchanged bytes when nothing is redacted); other text line by line."""
    repeated = []
    try:
        parsed = _strict_json(text, repeated)
        red = _redact_value(parsed, None)
    except (ValueError, RecursionError):
        return _redact_text(text)
    if red == parsed and not repeated:
        return text
    # Something was redacted, or a key was given twice (its earlier value is
    # not in `parsed` and was not filtered): print the filtered value.
    return json.dumps(red, ensure_ascii=False) + ("\n" if text.endswith("\n") else "")


# commands ---------------------------------------------------------------


def _report_path(home, row):
    return row.get("report_path") or _default_output(home, row["id"])


def _final_answer(host, row, none_message):
    """The worker's final answer (str or bytes). No answer: Failed, exit 1."""
    wid = row["id"]
    answer_of = getattr(host, "answer", None)
    if not callable(answer_of):
        raise Failed("worker %s %s: the host cannot give one" % (wid, none_message))
    try:
        answer = answer_of(row)
    except Exception as error:  # noqa: BLE001
        raise Failed("the host could not give the answer of %s: %s" % (wid, error))
    if answer is None:
        raise Failed("worker %s %s" % (wid, none_message))
    return answer


def _answer_text(answer):
    if isinstance(answer, bytes):
        return answer.decode("utf-8", errors="replace")
    return str(answer)


def _host_bytes_kept(path, data, text):
    """True when the file already at `path` holds the host's own bytes of this
    answer, which differ from `data` only where they are not UTF-8: writing
    the decoded text over them would damage the saved report, so it is kept
    (and set to mode 600)."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return False
    try:
        with os.fdopen(fd, "rb") as handle:
            have = handle.read()
            if have == data or have.decode("utf-8", errors="replace") != text:
                return False
            if hasattr(os, "fchmod"):
                os.fchmod(handle.fileno(), 0o600)
            return True
    except OSError:
        return False


def _save_report(path, answer):
    """Save the answer at `path`: mode 600, written whole and renamed, never
    through a link. -> the path."""
    if not path:
        raise Failed("the worker has no report path")
    text = _answer_text(answer)
    data = answer if isinstance(answer, bytes) else text.encode("utf-8")
    if os.path.islink(path):
        raise Refused("the report path is a link, nothing was saved: %s" % path)
    if os.path.exists(path) and not os.path.isfile(path):
        raise Refused("the report path is not a regular file, nothing was saved: %s"
                      % path)
    folder = os.path.dirname(path) or "."
    os.makedirs(folder, mode=0o700, exist_ok=True)
    if os.path.isfile(path) and _host_bytes_kept(path, data, text):
        return path
    fd, tmp = tempfile.mkstemp(prefix=".report-", dir=folder)
    try:
        try:
            if hasattr(os, "fchmod"):
                os.fchmod(fd, 0o600)
            _write_all(fd, data)
        finally:
            os.close(fd)
        if os.path.islink(path):
            raise Refused("the report path is a link, nothing was saved: %s" % path)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def _print_report(text, path):
    """The first PRINT_LINES lines of the answer, through the credential
    filter, then the path of the saved report."""
    lines = _filter_output(text).splitlines()
    for line in lines[:PRINT_LINES]:
        sys.stdout.write(line + "\n")
    if len(lines) > PRINT_LINES:
        sys.stdout.write("... %d more line(s) in the report\n"
                         % (len(lines) - PRINT_LINES))
    sys.stdout.write("report: %s\n" % path)


def _record_broken_door_pass(ledger, home, fields, brief):
    """Record one short-lived pass when the host itself could not start."""
    if not isinstance(brief, str):
        return
    try:
        found, _skipped = ledger.rows(home)
        today = time.strftime("%Y-%m-%d")
        failed_today = 0
        for row in found:
            limits = row.get("limits")
            if not (isinstance(limits, dict) and limits.get("start_failed")):
                continue
            ended = row.get("ended")
            if isinstance(ended, str) and ended.startswith(today):
                failed_today += 1
        if failed_today > 3:
            return
        folder = ledger._folder(home, make=True)
        digest = hashlib.sha256(brief.encode("utf-8")).hexdigest()
        now = time.time()
        payload = {
            "brief_sha256": digest,
            "kind": fields.get("kind"),
            "created": now,
            "expires": now + 600,
        }
        name = ".pass-" + secrets.token_hex(12) + ".json"
        path = os.path.join(folder, name)
        fd, temporary = tempfile.mkstemp(prefix=".tmp-pass-", suffix=".part",
                                         dir=folder)
        try:
            if hasattr(os, "fchmod"):
                os.fchmod(fd, 0o600)
            data = (json.dumps(payload, sort_keys=True) + "\n").encode("utf-8")
            _write_all(fd, data)
            os.close(fd)
            fd = None
            os.replace(temporary, path)
        finally:
            if fd is not None:
                os.close(fd)
            try:
                os.unlink(temporary)
            except OSError:
                pass
    except Exception:  # noqa: BLE001 -- a broken door must not hide its failure
        pass


def _start_failed(ledger, home, fields, reason, brief=None):
    """The host could not start the worker: leave an ended row (exit 1, the
    reason in limits.start_failed), record one pass, and raise Failed."""
    reason = " ".join(str(reason).split())[:REASON_CHARS] or "the host could not start the worker"
    row = dict(fields)
    limits = dict(row.get("limits") or {})
    limits["start_failed"] = reason
    row["limits"] = limits
    row["ended"] = time.time()
    row["exit"] = EXIT_FAILED
    try:
        ledger.create(home, **row)
    except (ValueError, OSError):
        pass
    else:
        _record_broken_door_pass(ledger, home, fields, brief)
    raise Failed(reason)


def _launch(host, home, spec, own_report=False):
    """Check the cap, start the worker on the host, write its ledger row.
    -> (id, host name, the ids the host gave as text for the announce line)."""
    ledger = _ledger()
    live = _live_count(ledger, home, host)
    if live >= CAP:
        raise Refused("%d workers are live and the cap is %d: wait for one or "
                      "stop one first" % (live, CAP))

    wid = "w_" + secrets.token_hex(6)
    spec = dict(spec, id=wid)
    if own_report and not spec.get("report_path"):
        spec["report_path"] = _default_output(home, wid)
    fields = {
        "id": wid,
        "kind": spec["kind"],
        "model": spec["model"],
        "effort": spec["effort"],
        "host": _host_name(host, None),
        "brief_path": spec.get("brief_path"),
        "report_path": spec.get("report_path"),
    }
    if spec.get("minutes") is not None:
        fields["limits"] = {"minutes": spec["minutes"]}
    try:
        reply = host.start(spec)
    except Exception as error:  # noqa: BLE001 -- any host failure is a failed start
        _start_failed(ledger, home, fields,
                      "the host could not start the worker: %s" % error,
                      spec.get("brief"))

    host_name = _host_name(host, reply)
    fields["host"] = host_name
    if isinstance(reply, dict):
        for key in _HOST_ID_FIELDS:
            value = reply.get(key)
            if value is not None:
                fields[key] = value if isinstance(value, (int, float)) else str(value)
        pid = reply.get("pid")
        if isinstance(pid, int) and not isinstance(pid, bool):
            fields["pid"] = pid
    shown = "".join(" %s=%s" % (label, fields[key])
                    for key, label in (("session_id", "session"),
                                       ("platform_id", "platform"),
                                       ("pid", "pid")) if fields.get(key))
    if not shown:
        _start_failed(ledger, home, fields,
                      "the host cannot say the worker started: it gave no "
                      "session id or pid", spec.get("brief"))

    try:
        ledger.create(home, **fields)
    except (ValueError, OSError) as error:
        # A worker with no row cannot be listed, waited for or stopped: end it now.
        try:
            host.stop(dict(fields))
        except Exception:  # noqa: BLE001
            pass
        raise Failed("the ledger row could not be written, the worker was "
                     "stopped: %s" % error)
    return wid, host_name, shown


def _cmd_start(args, host, home):
    if args.spec is not None:
        return _cmd_start_spec(args, host, home)
    loose = [flag for flag, value in (("--input", args.input),
                                      ("--input-file", args.input_file),
                                      ("--vault", args.vault),
                                      ("--scratch-run", args.scratch_run),
                                      ("--scratch-unit", args.scratch_unit)) if value]
    if loose:
        raise Refused("%s only goes with --spec" % ", ".join(loose))
    if args.brief is not None and args.brief_file:
        raise Refused("give the brief as the argument or with --brief-file, not both")
    if args.brief is None and (not args.kind or not args.brief_file):
        raise Refused("start needs --kind and --brief-file, or --spec JOB "
                      "(or a one-line brief as the argument)")
    kind = args.kind or DEFAULT_KIND
    _need_host(host)
    if args.brief is not None:
        brief = _inline_brief(args.brief)
    else:
        brief = _read_brief(args.brief_file)
    _apply_rules(kind, brief, args.model, args.effort)
    model, effort = _choose(_pick_model(), kind, args.model, args.effort, brief)
    minutes = _minutes(args.minutes) if args.minutes is not None else None
    brief_path = os.path.abspath(args.brief_file) if args.brief_file else None
    report_path = os.path.abspath(args.report) if args.report else None

    wid, host_name, shown = _launch(host, home, {
        "kind": kind,
        "model": model,
        "effort": effort,
        "brief": brief,
        "brief_path": brief_path,
        "report_path": report_path,
        "minutes": minutes,
    })
    print("worker %s kind=%s model=%s effort=%s host=%s%s"
          % (wid, kind, model, effort, host_name, shown))
    return EXIT_OK


def _agent_spec():
    module = sys.modules.get("gt_agent_spec")
    if module is not None:
        return module
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    try:
        import gt_agent_spec as module
    except Exception as error:  # noqa: BLE001
        raise Failed("gt_agent_spec.py could not be loaded: %s" % error)
    return module


def _scratch_for(args, specmod, entry, job):
    """The agent's private scratch folder, as gt_agent_spec.py render makes it:
    only for an agent whose tools can write."""
    if not args.scratch_run:
        return None
    if not specmod.can_write(entry["data"]):
        sys.stderr.write("gt_spawn: no scratch folder: the %s agent's tools cannot "
                         "write\n" % job)
        return None
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    try:
        import gt_scratch
        return gt_scratch.unit_dir(args.scratch_run, entry.get("stage") or job,
                                   args.scratch_unit or "_job")
    except Exception as error:  # noqa: BLE001 -- ScratchError, OSError
        raise Failed("no scratch folder: %s" % error)


def _cmd_start_spec(args, host, home):
    clash = [flag for flag, value in (("--kind", args.kind),
                                      ("a brief argument", args.brief),
                                      ("--brief-file", args.brief_file),
                                      ("--model", args.model),
                                      ("--effort", args.effort)) if value is not None]
    if clash:
        raise Refused("--spec cannot be combined with %s: the spec gives the prompt, "
                      "tools, model and effort" % ", ".join(clash))
    if args.scratch_unit and not args.scratch_run:
        raise Refused("--scratch-unit needs --scratch-run")
    job = args.spec
    minutes = _minutes(args.minutes) if args.minutes is not None else None
    _need_host(host)
    specmod = _agent_spec()
    try:
        entry = specmod._spec_or_exit(job, args.vault, None)
    except SystemExit:
        raise Refused("no valid spec for job type %r" % job)
    scratch = _scratch_for(args, specmod, entry, job)
    refused = getattr(specmod, "IntakeRefused", None)
    if not (isinstance(refused, type) and issubclass(refused, BaseException)):
        refused = ()
    try:
        inputs = specmod.map_alias_inputs(entry, specmod._parse_inputs(args))
        prompt, _info = specmod.render(entry["data"], inputs, vault=args.vault,
                                       template=False, scratch=scratch)
    except refused as error:
        raise Failed("render refused: %s" % error)
    except ValueError as error:
        raise Refused(str(error))
    model, effort, _why = specmod.agent_settings(entry, job, args.vault)
    tools = list((entry["data"].get("agent") or {}).get("tools") or [])
    report_path = os.path.abspath(args.report) if args.report else None

    wid, host_name, shown = _launch(host, home, {
        "kind": job,
        "job": job,
        "model": model,
        "effort": effort,
        "tools": tools,
        "brief": prompt,
        "brief_path": None,
        "report_path": report_path,
        "minutes": minutes,
    }, own_report=True)
    # The worker id is the last word of the line, so a caller can take it from there.
    print("started job=%s model=%s effort=%s tools=%s host=%s%s worker %s"
          % (job, model or "session", effort or "session",
             ",".join(tools) or "-", host_name, shown, wid))
    return EXIT_OK


def _cmd_wait(args, host, home):
    ledger = _ledger()
    row = ledger.read(home, args.id)
    wid = row["id"]
    if row.get("ended"):
        print("worker %s ended %s" % (wid, row["ended"]))
        return EXIT_OK

    if args.minutes is not None:
        minutes = _minutes(args.minutes)
    else:
        limits = row.get("limits")
        recorded = limits.get("minutes") if isinstance(limits, dict) else None
        try:
            minutes = _minutes(recorded)
        except Refused:
            minutes = DEFAULT_WAIT_MINUTES

    _need_host(host)
    deadline = time.monotonic() + minutes * 60.0
    while True:
        if not _is_alive(host, row):
            ledger.end(home, wid, None)
            print("worker %s finished" % wid)
            answer = _final_answer(host, row, "finished with no answer")
            path = _save_report(_report_path(home, row), answer)
            _print_report(_answer_text(answer), path)
            return EXIT_OK
        if time.monotonic() >= deadline:
            break
        time.sleep(POLL_SECONDS)

    # The minutes are over: stop this worker, by its recorded id, and no other.
    try:
        stopped = host.stop(row)
    except Exception as error:  # noqa: BLE001
        raise Failed("the host could not stop worker %s: %s" % (wid, error))
    if stopped is False:
        raise Failed("the host did not stop worker %s" % wid)
    ledger.end(home, wid, None)
    sys.stderr.write("worker %s stopped: %s minutes are over\n" % (wid, minutes))
    return EXIT_LIMIT


def _cmd_result(args, host, home):
    ledger = _ledger()
    row = ledger.read(home, args.id)
    _need_host(host)
    answer = _final_answer(host, row, "has no answer yet")
    text = _answer_text(answer)
    if getattr(args, "json", False):
        try:
            _strict_json(text)
        except (ValueError, RecursionError):
            raise Failed("the answer of %s is not one JSON document, so --json prints "
                         "nothing" % row["id"])
        _save_report(_report_path(home, row), answer)
        sys.stdout.write(_filter_output(text))
        return EXIT_OK
    path = _save_report(_report_path(home, row), answer)
    _print_report(text, path)
    return EXIT_OK


def _cmd_list(args, host, home):
    ledger = _ledger()
    found, skipped = ledger.rows(home)
    for row in found:
        if row.get("ended"):
            exit_code = row.get("exit")
            state = "ended=%s exit=%s" % (row["ended"],
                                          "-" if exit_code is None else exit_code)
            limits = row.get("limits")
            why = limits.get("start_failed") if isinstance(limits, dict) else None
            if why:
                state += " reason=%s" % why
        elif host is None:
            state = "open"
        else:
            # Asked of the host each time, never stored: no end and not alive is lost.
            try:
                state = "live" if _is_alive(host, row) else "lost"
            except Failed:
                state = "unknown"
        print("%s kind=%s model=%s effort=%s host=%s started=%s %s" % (
            row["id"], row.get("kind", "-"), row.get("model", "-"),
            row.get("effort", "-"), row.get("host", "-"),
            row.get("started", "-"), state))
    if not found:
        print("no workers")
    if skipped:
        sys.stderr.write("%d ledger file(s) could not be read and were skipped\n" % skipped)
    return EXIT_OK


def _cmd_stop(args, host, home):
    ledger = _ledger()
    row = ledger.read(home, args.id)
    wid = row["id"]
    if row.get("ended"):
        print("worker %s already ended %s" % (wid, row["ended"]))
        return EXIT_OK
    _need_host(host)
    try:
        stopped = host.stop(row)
    except Exception as error:  # noqa: BLE001
        raise Failed("the host could not stop worker %s: %s" % (wid, error))
    if stopped is False:
        raise Failed("the host did not stop worker %s" % wid)
    ledger.end(home, wid, None)
    print("worker %s stopped" % wid)
    return EXIT_OK


# the door ---------------------------------------------------------------


def _parser():
    parser = argparse.ArgumentParser(
        prog="gt_spawn.py",
        description="The one door that starts a worker session.")
    commands = parser.add_subparsers(dest="command")

    start = commands.add_parser("start", help="start one worker")
    start.add_argument("brief", nargs="?",
                       help="a one-line brief (a longer one goes in --brief-file)")
    start.add_argument("--kind")
    start.add_argument("--brief-file", dest="brief_file")
    start.add_argument("--model")
    start.add_argument("--effort")
    start.add_argument("--minutes")
    start.add_argument("--report")
    start.add_argument("--spec", metavar="JOB",
                       help="a gt_agent_spec.py job type: it gives the prompt, tools, "
                            "model and effort")
    start.add_argument("--input", action="append", metavar="NAME=VALUE")
    start.add_argument("--input-file", action="append", dest="input_file",
                       metavar="NAME=PATH")
    start.add_argument("--vault")
    start.add_argument("--scratch-run", dest="scratch_run", metavar="RUN")
    start.add_argument("--scratch-unit", dest="scratch_unit", metavar="UNIT")
    start.set_defaults(run=_cmd_start)

    wait = commands.add_parser("wait", help="wait for one worker; stop it at the limit")
    wait.add_argument("id")
    wait.add_argument("--minutes")
    wait.set_defaults(run=_cmd_wait)

    result = commands.add_parser("result", help="print the answer of one worker")
    result.add_argument("id")
    result.add_argument("--json", action="store_true",
                        help="print the answer exactly, only when it is one JSON document")
    result.set_defaults(run=_cmd_result)

    listing = commands.add_parser("list", help="list the ledger's rows")
    listing.set_defaults(run=_cmd_list)

    stop = commands.add_parser("stop", help="stop one worker")
    stop.add_argument("id")
    stop.set_defaults(run=_cmd_stop)
    return parser


def main(argv=None, host=None, home=None):
    parser = _parser()
    args = parser.parse_args(argv)
    if not getattr(args, "run", None):
        parser.print_usage(sys.stderr)
        return EXIT_REFUSED
    if host is None:
        host = HOST
    if host is None:
        host = _env_host()
    if host is None:
        host = _module_host()
    if home is None:
        home = os.path.expanduser("~")
    try:
        return args.run(args, host, home)
    except NoHost as error:
        sys.stderr.write("gt_spawn: %s\n" % error)
        return EXIT_NO_HOST
    except Refused as error:
        sys.stderr.write("refused: %s\n" % error)
        return EXIT_REFUSED
    except Failed as error:
        sys.stderr.write("failed: %s\n" % error)
        return EXIT_FAILED
    except ValueError as error:
        # The ledger's own refusals (a bad or unknown id, a link in place of a file).
        sys.stderr.write("refused: %s\n" % error)
        return EXIT_REFUSED
    except OSError as error:
        sys.stderr.write("failed: %s\n" % error)
        return EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
