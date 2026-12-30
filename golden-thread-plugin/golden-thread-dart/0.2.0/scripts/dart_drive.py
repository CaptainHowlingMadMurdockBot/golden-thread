#!/usr/bin/env python3
"""Move DART workflow runs on by themselves, so nobody has to poll them.

  dart_drive.py add --run DIR --tree T [--home H]   follow a dart_workflow.py run folder
  dart_drive.py drop --run DIR [--home H]           stop following it (after you approved it)
  dart_drive.py job [--home H] -- COMMAND...        run a job, then start a tick detached
  dart_drive.py tick [--home H]                     move every followed run one step on
  dart_drive.py tick --loop SECONDS [--home H]      tick, sleep SECONDS, tick again; a tick that
                                                    fails does not end it; SIGTERM, SIGINT or SIGHUP
                                                    lets the current tick finish, then it exits 0
  dart_drive.py start --idea TEXT --tree DIR [--build KEY] [--home H]
                                                    start a dart-build workflow, then tick once
  dart_drive.py status [--home H]                   what each followed run waits on

A followed run is a dart_workflow.py run folder (draft.json, *_redraft.json,
build-item.json, queued.json). A tick looks at each one:

  queued.json      the build is followed in dartq; committed builds wait on you,
                   failed builds mark the draft that was built as tried
  untried draft    it is briefed and queued with dart_workflow.py brief and queue
  tried draft      the run waits on the model for a new *_redraft.json
  too many tries   the run waits on you

A run folder whose state.json is a dart-build or dart-build-item run waiting on a
step is handled by that step alone:

  kind claude/agent  the tick asks a model once for {"file", "text"}, writes the text
                     to <build folder>/<file> and completes the step with the engine
                     (run NAME --resume RUN --complete STEP=FILE)
  unusable reply     kept as replies/<RUN>-<STEP>-<n>.txt beside the lock; after two
                     the step is parked, listed under "needs_you", and never asked again
  any other kind     the run waits on a person and is left untouched

A tick also moves parked build workflows on. It takes the lock without waiting (another
tick holding it gives {"ok": true, "busy": true}), reads the engine's `runs --json`, takes
each run id once and lets <workflow home>/runs/<RUN>/state.json decide:

  dart-build / dart-build-item / dart-build-line
  waiting with kind job                                `run NAME --resume RUN`, once
  dart-build-line, status running, waiting on nothing,
  and its run.lock is there and free (it was cut off)  `run NAME --resume RUN`, once
  any other kind or workflow name                      left alone and counted
  a bad run id or an unreadable state.json             skipped and counted

The tick exits 1 when the engine's run list cannot be read.

status reads the same folders and acts on nothing.
"""

import argparse
import contextlib
import fcntl
import glob
import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time


_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

STATE_REL = os.path.join(".claude", "golden-thread", "state")
LOG_NAME = "dart-drive.log"
RUNS_NAME = "dart-drive-runs.json"
LOCK_NAME = "dart-drive.lock"
LOG_LIMIT = 1024 * 1024
MAX_TRIES = 3
STEP_TIMEOUT = 900
REASON_LIMIT = 300

QUEUED = "queued.json"
ITEM = "build-item.json"
DONE = "drive-done.json"
TRIED = "drive-tried.json"
DRIVE_QUEUED = "drive-queued.json"

STATE = "state.json"
REPLIES = "replies"
WORKFLOWS = ("dart-build", "dart-build-item")
PARKED_WORKFLOWS = WORKFLOWS + ("dart-build-line",)
LINE_WORKFLOW = "dart-build-line"
RUN_LOCK = "run.lock"
RUNNING = "running"
MODEL_KINDS = ("claude", "agent")
PARK_AFTER = 2
TEXT_LIMIT = 256 * 1024
ENGINE_SCRIPT = "gt_workflow.py"
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}")
_RUN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
WORKFLOW_REL = os.path.join(".claude", "golden-thread", "workflow")
HOOKS_REL = os.path.join(".claude", "golden-thread", "hooks")
JOB_KIND = "job"
STILL_WAITS = 4
LOOP_LIMIT = 86400
LOOP_SLICE = 0.2
LOOP_SIGNALS = ("SIGTERM", "SIGINT", "SIGHUP")
IDEA_LIMIT = 4000
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,79}")


class _UsageError(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise _UsageError(message)

    def exit(self, status=0, message=None):
        raise _UsageError((message or "bad arguments").strip())


# ---------------------------------------------------------------- helpers

def _home(value):
    return os.path.abspath(os.path.expanduser(value or os.environ.get("HOME") or "~"))


def _state_dir(home):
    return os.path.join(home, STATE_REL)


def _log_path(home):
    return os.path.join(_state_dir(home), LOG_NAME)


def _read_json(path):
    try:
        with open(path, "r", encoding="utf-8") as source:
            return json.load(source)
    except (OSError, ValueError):
        return None


def _write_json(path, data):
    folder = os.path.dirname(path) or "."
    os.makedirs(folder, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".drive-", suffix=".json", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as target:
            json.dump(data, target)
        os.chmod(temp, 0o600)
        os.replace(temp, path)
    except BaseException:
        try:
            os.remove(temp)
        except OSError:
            pass
        raise


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


def _say(message):
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    print("%s %s" % (stamp, message), flush=True)


def _tail(text):
    return (text or "").strip()[-REASON_LIMIT:].strip()


def _load_workflow():
    path = os.path.join(_HERE, "dart_workflow.py")
    spec = importlib.util.spec_from_file_location("_dart_drive_workflow", path)
    if spec is None or spec.loader is None:
        raise ImportError("cannot load " + path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@contextlib.contextmanager
def _locked(home):
    folder = _state_dir(home)
    os.makedirs(folder, exist_ok=True)
    fd = os.open(os.path.join(folder, LOCK_NAME), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


# ---------------------------------------------------------------- followed runs

def _load_runs(home):
    data = _read_json(os.path.join(_state_dir(home), RUNS_NAME))
    runs = data.get("runs") if isinstance(data, dict) else None
    keep = []
    for entry in runs if isinstance(runs, list) else []:
        if (isinstance(entry, dict) and isinstance(entry.get("run"), str)
                and isinstance(entry.get("tree"), str)):
            keep.append({"run": entry["run"], "tree": entry["tree"],
                         "added": entry.get("added")})
    return keep


def _save_runs(home, runs):
    _write_json(os.path.join(_state_dir(home), RUNS_NAME), {"runs": runs})


# ---------------------------------------------------------------- drafts

def _drafts(run):
    """Every draft as (path, stat, order key), ordered as dart_workflow.py orders them."""
    candidates = []
    draft = os.path.join(run, "draft.json")
    if os.path.isfile(draft):
        candidates.append(draft)
    for path in glob.glob(os.path.join(glob.escape(run), "*_redraft.json")):
        if os.path.isfile(path):
            candidates.append(path)
    found = []
    for path in candidates:
        try:
            info = os.stat(path)
        except OSError:
            continue
        order = (info.st_ctime_ns, info.st_mtime_ns,
                 path.endswith("_redraft.json"), os.path.basename(path))
        found.append((path, info, order))
    return found


def _newest(run):
    found = _drafts(run)
    if not found:
        return None
    return max(found, key=lambda item: item[2])[0]


def _draft_key(path):
    if not path:
        return None
    try:
        info = os.stat(path)
    except OSError:
        return None
    return "%s:%d:%d" % (os.path.basename(path), info.st_mtime_ns, info.st_size)


def _tried(run):
    data = _read_json(os.path.join(run, TRIED))
    if not isinstance(data, list):
        return set()
    return {key for key in data if isinstance(key, str)}


def _mark_tried(run, key):
    if not isinstance(key, str) or not key:
        return False
    tried = _tried(run)
    tried.add(key)
    _write_json(os.path.join(run, TRIED), sorted(tried))
    return True


def _queued_id(run):
    queued = _read_json(os.path.join(run, QUEUED))
    job_id = queued.get("id") if isinstance(queued, dict) else None
    return job_id if isinstance(job_id, str) and job_id else None


def _failed_key(run, job_id):
    """The draft that the failed build was made from."""
    record = _read_json(os.path.join(run, DRIVE_QUEUED))
    if (isinstance(record, dict) and record.get("id") == job_id
            and isinstance(record.get("draft"), str) and record["draft"]):
        return record["draft"]
    try:
        limit = os.stat(os.path.join(run, QUEUED)).st_mtime_ns
    except OSError:
        return None
    best = None
    for path, info, order in _drafts(run):
        if info.st_mtime_ns <= limit and (best is None or order > best[0]):
            best = (order, path)
    return _draft_key(best[1]) if best else None


# ---------------------------------------------------------------- a step that waits on a model

def ask(prompt, model=None):
    """Ask a model for one reply -> its text, or None when nothing came back.

    The prompt goes to a mode-600 temporary file and through `dart.py review FILE`: with the
    step's own model first when it names one, then plain, then once with --model opus."""
    folder = tempfile.mkdtemp(prefix="dart-drive-ask-")
    try:
        path = os.path.join(folder, "prompt.md")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as target:
            target.write(prompt)
        os.chmod(path, 0o600)
        tries = []
        if isinstance(model, str) and _MODEL.fullmatch(model):
            tries.append(["--model", model])
        tries.append([])
        if ["--model", "opus"] not in tries:
            tries.append(["--model", "opus"])
        for extra in tries:
            try:
                child = subprocess.run(
                    [sys.executable, "-B", os.path.join(_HERE, "dart.py"), "review", path] + extra,
                    cwd=_HERE,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    encoding="utf-8",
                    errors="replace",
                    timeout=STEP_TIMEOUT,
                )
            except (OSError, subprocess.SubprocessError) as error:
                _say("dart.py review %s did not run: %s" % (" ".join(extra) or "(plain)", error))
                continue
            if child.returncode == 0 and (child.stdout or "").strip():
                return child.stdout
            _say("dart.py review %s gave nothing (exit %d): %s"
                 % (" ".join(extra) or "(plain)", child.returncode, _tail(child.stderr)))
        return None
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _engine_script():
    """The workflow engine's script, or None: beside this file, in this checkout, or installed."""
    root = os.path.dirname(os.path.dirname(os.path.dirname(_HERE)))
    patterns = [
        os.path.join(glob.escape(_HERE), ENGINE_SCRIPT),
        os.path.join(glob.escape(root), "golden-thread-workflow", "*", "scripts", ENGINE_SCRIPT),
        os.path.join(glob.escape(os.path.expanduser("~")), ".claude", "plugins", "cache", "*",
                     "gt-workflow", "*", "scripts", ENGINE_SCRIPT),
    ]
    for pattern in patterns:
        found = sorted(path for path in glob.glob(pattern) if os.path.isfile(path))
        if found:
            return found[-1]
    return None


def engine(arguments):
    """Run the workflow engine with `arguments` -> its exit code (0 = done). Never raises."""
    script = _engine_script()
    if script is None:
        _say("the workflow engine (%s) was not found: turn on the workflow module and run the "
             "installer again" % ENGINE_SCRIPT)
        return 127
    try:
        child = subprocess.run(
            [sys.executable, "-B", script] + [str(argument) for argument in arguments],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            errors="replace",
            timeout=STEP_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError) as error:
        _say("the workflow engine did not run: %s" % error)
        return 1
    if child.returncode != 0:
        _say("the workflow engine exited %d: %s" % (child.returncode, _tail(child.stdout)))
    return child.returncode


def _waiting_step(run):
    """The step a dart-build / dart-build-item run waits on, read from state.json; None when the
    folder holds no such waiting run. Reads only."""
    state = _read_json(os.path.join(run, STATE))
    if not isinstance(state, dict):
        return None
    name = state.get("workflow")
    if not isinstance(name, str) or not name:
        name = state.get("name")
    waiting = state.get("waiting")
    if not isinstance(name, str) or name not in WORKFLOWS or not isinstance(waiting, dict):
        return None
    run_id = state.get("run")
    if not isinstance(run_id, str) or not run_id:
        run_id = state.get("id")
    if not isinstance(run_id, str) or not run_id:
        run_id = os.path.basename(run.rstrip(os.sep))
    step = waiting.get("step")
    kind = waiting.get("kind")
    found = {"name": name, "run": run_id, "step": step if isinstance(step, str) else "",
             "kind": kind if isinstance(kind, str) else "", "problem": "",
             "prompt": "", "model": None, "enum": [], "build": ""}
    if found["kind"] not in MODEL_KINDS:
        return found
    build = state.get("build")
    inputs = state.get("inputs")
    if not (isinstance(build, str) and build) and isinstance(inputs, dict):
        build = inputs.get("build")
    try:
        enum = waiting["schema"]["properties"]["file"]["enum"]
    except (KeyError, TypeError, IndexError):
        enum = None
    names = [entry for entry in enum if isinstance(entry, str) and entry] if isinstance(enum, list) else []
    prompt = waiting.get("prompt")
    model = waiting.get("model")
    problems = []
    if not _NAME.fullmatch(run_id) or not _NAME.fullmatch(found["step"]):
        problems.append("state.json names no usable run id or step")
    if not isinstance(prompt, str) or not prompt.strip():
        problems.append("the step has no prompt")
    if not names:
        problems.append("the step's schema lists no file names")
    if not isinstance(build, str) or not build or not os.path.isabs(build) or not os.path.isdir(build):
        problems.append("the build folder %r is missing or is not a folder" % (build,))
    found.update(
        prompt=prompt if isinstance(prompt, str) else "",
        model=model if isinstance(model, str) and _MODEL.fullmatch(model) else None,
        enum=names,
        build=build if isinstance(build, str) else "",
        problem="; ".join(problems),
    )
    return found


def _replies_dir(home):
    return os.path.join(_state_dir(home), REPLIES)


def _kept(home, step):
    """The unusable replies kept for this step, oldest name first."""
    if not home or not _NAME.fullmatch(step["run"]) or not _NAME.fullmatch(step["step"]):
        return []
    pattern = os.path.join(glob.escape(_replies_dir(home)),
                           "%s-%s-*.txt" % (step["run"], step["step"]))
    return sorted(glob.glob(pattern))


def _keep(home, step, text):
    """Keep one unusable reply as replies/<RUN>-<STEP>-<n>.txt, mode 600 -> its path."""
    folder = _replies_dir(home)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    number = len(_kept(home, step)) + 1
    while True:
        path = os.path.join(folder, "%s-%s-%d.txt" % (step["run"], step["step"], number))
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            number += 1
            continue
        break
    with os.fdopen(fd, "w", encoding="utf-8", errors="replace", newline="") as target:
        target.write(text)
    os.chmod(path, 0o600)
    return path


def _step_state(home, run, step):
    """(waiting, why, needs you) for a run waiting on `step`; reads only."""
    label = "step %s of %s" % (step["step"] or "?", step["name"])
    if step["kind"] not in MODEL_KINDS:
        return "person", "%s waits on you (kind %s): the tick leaves it alone" % (
            label, step["kind"] or "?"), False
    if step["problem"]:
        return "person", "%s cannot be answered by a model: %s" % (label, step["problem"]), True
    kept = len(_kept(home, step))
    if kept >= PARK_AFTER:
        return "person", (
            "%s is parked after %d unusable replies: read %s in %s, then answer the step yourself, "
            "or remove those files to have a model asked again"
            % (label, kept, "%s-%s-*.txt" % (step["run"], step["step"]), _replies_dir(home))
        ), True
    return "model", "%s waits on a model: the next tick asks one" % label, False


def _needs_you(home, run):
    """{"run", "step", "why"} when the run's model step is parked or cannot be asked, else None."""
    if not os.path.isdir(run):
        return None
    step = _waiting_step(run)
    if step is None:
        return None
    waiting, why, needs = _step_state(home, run, step)
    return {"run": run, "step": step["step"], "why": why} if needs else None


def _reply(step, reply):
    """(file, text, problem) from a model's reply; problem is "" when the reply can be used."""
    text = reply.strip()
    if text.startswith("```") and text.endswith("```") and "\n" in text:
        text = text[text.index("\n") + 1:-3].strip()
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return None, None, "the reply is not one JSON object"
    if not isinstance(data, dict):
        return None, None, "the reply is not one JSON object"
    name, body = data.get("file"), data.get("text")
    if not isinstance(name, str) or name not in step["enum"]:
        return None, None, "the reply's file is not one of the names the step allows"
    if (name in (".", "..") or "/" in name or "\\" in name or "\0" in name
            or os.sep in name or name != os.path.basename(name)):
        return None, None, "the reply's file %r is not a plain file name" % name
    if not isinstance(body, str):
        return None, None, "the reply's text is not a string"
    if len(body.encode("utf-8", "replace")) > TEXT_LIMIT:
        return None, None, "the reply's text is over %d KiB" % (TEXT_LIMIT // 1024)
    return name, body, ""


def _put(build, name, text):
    """Write text to <build>/<name> by temporary file and rename -> "" when written, else why not.
    A link is refused, and nothing is left in the build folder when the write is refused."""
    target = os.path.join(build, name)
    if os.path.islink(target):
        return "%s is a link: nothing written" % target
    if os.path.lexists(target) and not os.path.isfile(target):
        return "%s is not a plain file: nothing written" % target
    temp = None
    try:
        fd, temp = tempfile.mkstemp(prefix=".drive-", suffix=".tmp", dir=build)
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as out:
            out.write(text)
        if os.path.islink(target):
            _remove(temp)
            return "%s became a link: nothing written" % target
        os.replace(temp, target)
    except (OSError, ValueError) as error:
        if temp:
            _remove(temp)
        return "%s could not be written (%s)" % (target, error)
    return ""


def _unusable(home, run, step, reply, why):
    """Keep an unusable reply (it counts toward parking the step) and say why."""
    path = _keep(home, step, reply)
    kept = len(_kept(home, step))
    _say("%s: step %s: %s; reply kept as %s (%d of %d before the step is parked)"
         % (run, step["step"], why, path, min(kept, PARK_AFTER), PARK_AFTER))
    if kept >= PARK_AFTER:
        _say("%s: step %s is parked and needs you: no more model calls are made for it"
             % (run, step["step"]))


def _answer(home, run, step):
    """Ask a model once for the waiting step, write its file and complete the step.
    A step that waits on a person, cannot be asked, or is parked is left untouched."""
    waiting, why, needs = _step_state(home, run, step)
    if waiting != "model":
        return
    try:
        reply = ask(step["prompt"], step["model"])
    except Exception as error:
        _say("%s: step %s: asking the model failed: %s" % (run, step["step"], error))
        reply = None
    if not isinstance(reply, str) or not reply.strip():
        _unusable(home, run, step, reply if isinstance(reply, str) else "", "the model gave no reply")
        return
    name, text, problem = _reply(step, reply)
    if not problem:
        problem = _put(step["build"], name, text)
    if problem:
        _unusable(home, run, step, reply, problem)
        return
    target = os.path.join(step["build"], name)
    try:
        code = engine(["run", step["name"], "--resume", step["run"],
                       "--complete", "%s=%s" % (step["step"], target)])
    except Exception as error:
        _say("%s: step %s: the workflow engine failed: %s" % (run, step["step"], error))
        code = 1
    if code != 0:
        _unusable(home, run, step, reply,
                  "%s was written but the step was not completed (engine exit %s)" % (target, code))
        return
    _say("%s: step %s completed with %s" % (run, step["step"], target))


# ---------------------------------------------------------------- what a run waits on

def _state(run, home=None):
    """(waiting, why) for one run folder; reads only. waiting is job, model, person or gone."""
    if not os.path.isdir(run):
        return "gone", "the run folder is gone: the next tick stops following it"
    step = _waiting_step(run)
    if step is not None:
        return _step_state(home, run, step)[:2]
    done = _read_json(os.path.join(run, DONE))
    if isinstance(done, dict):
        return "person", (
            "build %s committed %s and is held: approve it, then run dart_drive.py drop --run %s"
            % (done.get("id"), done.get("commit"), run)
        )
    if os.path.exists(os.path.join(run, QUEUED)):
        job_id = _queued_id(run)
        if job_id:
            return "job", "build %s is queued or building" % job_id
        return "person", "queued.json cannot be read: check the queue with dartq.py status"
    newest = _newest(run)
    if newest is None:
        return "model", "no draft.json or *_redraft.json yet: write the draft"
    tried = _tried(run)
    if len(tried) >= MAX_TRIES:
        return "person", (
            "%d drafts failed: read %s and decide how to go on" % (len(tried), LOG_NAME)
        )
    if _draft_key(newest) in tried:
        return "model", "the newest draft failed: write a new *_redraft.json"
    return "job", "%s is ready: the next tick briefs and queues it" % os.path.basename(newest)


# ---------------------------------------------------------------- acting on a run

def _step(arguments):
    command = [sys.executable, "-B", os.path.join(_HERE, "dart_workflow.py")] + arguments
    try:
        child = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            errors="replace",
            timeout=STEP_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError) as error:
        return 1, {"ok": False, "problems": ["dart_workflow.py did not run: %s" % error]}
    lines = [line for line in (child.stdout or "").splitlines() if line.strip()]
    answer = None
    if lines:
        try:
            answer = json.loads(lines[-1])
        except ValueError:
            answer = None
    if not isinstance(answer, dict):
        answer = {"ok": False,
                  "problems": [_tail(child.stdout) or "dart_workflow.py printed nothing"]}
    return child.returncode, answer


def _problems(answer):
    problems = answer.get("problems") if isinstance(answer, dict) else None
    if isinstance(problems, list) and problems:
        return _tail("; ".join(str(problem) for problem in problems))
    return "no reason given"


def _settle(run, workflow):
    """Look at the queued build once; record a commit or mark the built draft tried."""
    queued_path = os.path.join(run, QUEUED)
    queued = _read_json(queued_path)
    job_id = _queued_id(run)
    if job_id is None:
        return
    dartq = workflow._load("dartq")
    code, answer = workflow._follow(dartq, job_id, 0)
    if code == 3:
        return
    if code == 0:
        code, answer = workflow._judge(queued.get("title"), answer)
    if code == 0:
        _write_json(os.path.join(run, DONE), {
            "id": job_id,
            "commit": answer.get("commit"),
            "stages": answer.get("stages"),
        })
        _say("%s: build %s committed %s, waiting on you" % (run, job_id, answer.get("commit")))
        return
    key = _failed_key(run, job_id)
    marked = _mark_tried(run, key)
    os.replace(queued_path, os.path.join(run, "queued-%s-failed.json" % job_id))
    _remove(os.path.join(run, ITEM))
    _remove(os.path.join(run, DRIVE_QUEUED))
    why = answer.get("why") if isinstance(answer, dict) else None
    if marked:
        _say("%s: build %s failed (%s), draft %s marked tried" % (run, job_id, _tail(str(why)), key))
    else:
        _say("%s: build %s failed (%s), no draft older than the queue entry to mark"
             % (run, job_id, _tail(str(why))))


def _launch(run, tree):
    """Brief and queue the newest untried draft."""
    key = _draft_key(_newest(run))
    item_path = os.path.join(run, ITEM)
    _remove(item_path)
    code, answer = _step(["brief", "--tree", tree, "--run", run])
    if _draft_key(_newest(run)) != key:
        _remove(item_path)
        _say("%s: a new draft arrived while briefing, it is briefed on the next tick" % run)
        return
    if code != 0 or not answer.get("ok"):
        _remove(item_path)
        _mark_tried(run, key)
        _say("%s: draft %s failed its check, marked tried: %s" % (run, key, _problems(answer)))
        return
    code, answer = _step(["queue", "--tree", tree, "--run", run])
    job_id = answer.get("id")
    if code != 0 or not answer.get("ok") or not isinstance(job_id, str) or not job_id:
        _say("%s: draft %s could not be queued, tried again next tick: %s"
             % (run, key, _problems(answer)))
        return
    _write_json(os.path.join(run, DRIVE_QUEUED), {"id": job_id, "draft": key})
    _say("%s: draft %s queued as build %s" % (run, key, job_id))


def resume(home, entry, workflow):
    """Move one followed run one step on; returns (waiting, why) afterwards."""
    run, tree = entry["run"], entry["tree"]
    if not os.path.isdir(run):
        return _state(run, home)
    step = _waiting_step(run)
    if step is not None:
        _answer(home, run, step)
        return _state(run, home)
    if os.path.exists(os.path.join(run, DONE)):
        return _state(run)
    if os.path.exists(os.path.join(run, QUEUED)):
        _settle(run, workflow)
        if os.path.exists(os.path.join(run, QUEUED)) or os.path.exists(os.path.join(run, DONE)):
            return _state(run)
    waiting, why = _state(run)
    if waiting == "job":
        _launch(run, tree)
        return _state(run)
    return waiting, why


# ---------------------------------------------------------------- starting a tick

def _cut(path):
    try:
        size = os.path.getsize(path)
    except OSError:
        return
    if size <= LOG_LIMIT:
        return
    keep = LOG_LIMIT // 2
    with open(path, "r+b") as log:
        log.seek(-keep, os.SEEK_END)
        data = log.read()
        newline = data.find(b"\n")
        if newline >= 0:
            data = data[newline + 1:]
        log.seek(0)
        log.write(data)
        log.truncate()


def start_tick(home):
    """Start `tick` detached: new session, stdin closed, output to the drive log."""
    path = _log_path(home)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    _cut(path)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.chmod(path, 0o600)
        subprocess.Popen(
            [sys.executable, "-B", os.path.abspath(__file__), "tick", "--home", home],
            stdin=subprocess.DEVNULL,
            stdout=fd,
            stderr=fd,
            start_new_session=True,
            close_fds=True,
            cwd=home if os.path.isdir(home) else "/",
        )
    finally:
        os.close(fd)


# ---------------------------------------------------------------- parked build workflows

def _workflow_home(home):
    value = os.environ.get("GT_WORKFLOW_HOME")
    if value:
        return os.path.abspath(os.path.expanduser(value))
    return os.path.join(home, WORKFLOW_REL)


def _engine_cli(home):
    """The default engine(args) -> (code, stdout): gt_workflow.py run by this Python, no shell."""
    def run(arguments):
        script = None
        for path in (os.path.join(_HERE, ENGINE_SCRIPT), os.path.join(home, HOOKS_REL, ENGINE_SCRIPT)):
            if os.path.isfile(path):
                script = path
                break
        if script is None:
            script = _engine_script()
        if script is None:
            _say("the workflow engine (%s) was not found: turn on the workflow module and run the "
                 "installer again" % ENGINE_SCRIPT)
            return 127, ""
        try:
            child = subprocess.run(
                [sys.executable, "-B", script] + [str(argument) for argument in arguments],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                encoding="utf-8",
                errors="replace",
                env=dict(os.environ, GT_WORKFLOW_HOME=_workflow_home(home)),
                timeout=STEP_TIMEOUT,
            )
        except (OSError, subprocess.SubprocessError) as error:
            _say("the workflow engine did not run: %s" % error)
            return 1, ""
        if child.returncode not in (0, STILL_WAITS):
            _say("the workflow engine exited %d: %s" % (child.returncode, _tail(child.stderr)))
        return child.returncode, child.stdout or ""
    return run


def _engine_call(engine, arguments):
    """Call engine(args) -> (code, stdout); a raise or a malformed result is exit 1."""
    try:
        result = engine(list(arguments))
    except Exception as error:
        _say("the workflow engine failed on %s: %s" % (arguments[0], error))
        return 1, ""
    if isinstance(result, (tuple, list)) and result:
        code = result[0]
        out = result[1] if len(result) > 1 else ""
    else:
        code, out = result, ""
    if isinstance(code, bool) or not isinstance(code, int):
        code = 1
    return code, out if isinstance(out, str) else ""


def _listed(out):
    """The "runs" list from `runs --json` output, or None when it cannot be read."""
    text = (out or "").strip()
    lines = [line for line in text.splitlines() if line.strip()]
    for candidate in [text] + lines[-1:]:
        try:
            data = json.loads(candidate)
        except (ValueError, RecursionError):
            continue
        if isinstance(data, dict) and isinstance(data.get("runs"), list):
            return data["runs"]
    return None


def _lock_free(path):
    """True when the run lock at `path` exists and nobody holds it. The lock is tried without
    waiting and let go at once; a lock file that is missing or cannot be opened is not free."""
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        return True
    finally:
        os.close(fd)


def _cut_off(runs, run_id, line, state):
    """The workflow name when the run is a dart-build-line run that was cut off (status running,
    waiting on nothing, run lock free), else None. Its steps are safe to run again."""
    name = state.get("workflow")
    if not isinstance(name, str) or not name:
        name = state.get("name")
    if not isinstance(name, str) or not name:
        name = line.get("name") if isinstance(line, dict) else None
    if name != LINE_WORKFLOW:
        return None
    status = state.get("status")
    if not isinstance(status, str) or not status:
        status = line.get("status") if isinstance(line, dict) else None
    if status != RUNNING:
        return None
    if not _lock_free(os.path.join(runs, run_id, RUN_LOCK)):
        return None
    return name


def _resume_parked(runs, run_id, line, engine):
    """Let state.json decide for one run -> skipped, idle, left, resumed, waiting or failed."""
    state = _read_json(os.path.join(runs, run_id, STATE))
    if not isinstance(state, dict):
        return "skipped"
    waiting = state.get("waiting")
    if not isinstance(waiting, dict):
        name = _cut_off(runs, run_id, line, state)
        if name is None:
            return "idle"
        code, out = _engine_call(engine, ["run", name, "--resume", run_id])
        if code == 0:
            return "resumed"
        if code == STILL_WAITS:
            return "waiting"
        _say("%s: resuming cut-off %s failed (engine exit %s): %s" % (run_id, name, code, _tail(out)))
        return "failed"
    name = state.get("workflow")
    if not isinstance(name, str) or not name:
        name = state.get("name")
    if not isinstance(name, str) or not name:
        name = line.get("name")
    if not isinstance(name, str) or name not in PARKED_WORKFLOWS or waiting.get("kind") != JOB_KIND:
        return "left"
    code, out = _engine_call(engine, ["run", name, "--resume", run_id])
    if code == 0:
        return "resumed"
    if code == STILL_WAITS:
        return "waiting"
    _say("%s: resuming %s failed (engine exit %s): %s" % (run_id, name, code, _tail(out)))
    return "failed"


def _parked(home, engine):
    """Resume every parked build run that waits on a job -> (exit code, answer fields)."""
    answer = {"resumed": [], "waiting": [], "left": 0, "skipped": 0}
    code, out = _engine_call(engine, ["runs", "--json"])
    listed = _listed(out) if code == 0 else None
    if listed is None:
        answer["problems"] = ["the workflow engine's run list could not be read (exit %s)" % code]
        return 1, answer
    runs = os.path.join(_workflow_home(home), "runs")
    seen = set()
    failed = []
    for line in listed:
        run_id = line.get("run") if isinstance(line, dict) else None
        if not isinstance(run_id, str):
            answer["skipped"] += 1
            continue
        if run_id in seen:
            continue
        seen.add(run_id)
        if not _RUN.fullmatch(run_id) or ".." in run_id:
            answer["skipped"] += 1
            _say("run id %r is not usable: skipped" % run_id[:REASON_LIMIT])
            continue
        try:
            outcome = _resume_parked(runs, run_id, line, engine)
        except Exception as error:
            outcome = "failed"
            _say("%s: the tick failed on this run: %s" % (run_id, error))
        if outcome == "skipped":
            answer["skipped"] += 1
            _say("%s: state.json cannot be read: skipped" % run_id)
        elif outcome == "left":
            answer["left"] += 1
        elif outcome == "resumed":
            answer["resumed"].append(run_id)
            _say("%s: resumed" % run_id)
        elif outcome == "waiting":
            answer["waiting"].append(run_id)
        elif outcome == "failed":
            failed.append(run_id)
    if failed:
        answer["failed"] = failed
    return 0, answer


@contextlib.contextmanager
def _lock_now(home):
    """The drive lock, taken without waiting: yields False when another tick holds it."""
    folder = _state_dir(home)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    try:
        os.chmod(folder, 0o700)
    except OSError:
        pass
    fd = os.open(os.path.join(folder, LOCK_NAME), os.O_RDWR | os.O_CREAT, 0o600)
    held = False
    try:
        try:
            os.fchmod(fd, 0o600)
        except OSError:
            pass
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            held = True
        except OSError:
            held = False
        yield held
    finally:
        try:
            if held:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _tick_once(home, engine=None, also=None):
    """One tick under the lock -> (exit code, answer). `also` is the followed-runs pass."""
    home = _home(home)
    if engine is None:
        engine = _engine_cli(home)
    with _lock_now(home) as held:
        if not held:
            return 0, {"ok": True, "busy": True}
        answer = {"ok": True}
        problems = []
        failed = False
        if also is not None:
            try:
                code, extra = also()
            except Exception as error:
                code, extra = 1, {"problems": ["the followed runs were not checked: %s" % error]}
                _say(extra["problems"][0])
            extra = dict(extra) if isinstance(extra, dict) else {}
            problems.extend(extra.pop("problems", []))
            answer.update(extra)
            failed = failed or code != 0
        code, parked = _parked(home, engine)
        problems.extend(parked.pop("problems", []))
        answer.update(parked)
        failed = failed or code != 0
    if failed:
        answer["ok"] = False
    if problems:
        answer["problems"] = problems
    return (1 if failed else 0), answer


def tick(home, engine=None, also=None):
    """Move parked build workflows on; prints one JSON line -> exit code (1: no run list)."""
    code, answer = _tick_once(home, engine, also)
    print(json.dumps(answer), flush=True)
    return code


def loop(home, seconds, engine=None, also=None):
    """Tick, sleep `seconds`, tick again, until a signal arrives -> exit code 0.

    Ticks run one after another in this process, so no two overlap. A tick that raises is
    reported and the loop goes on. A signal never cuts a tick short: the tick in flight
    finishes, no other one starts, and a sleep ends at once."""
    stop = []

    def halt(number, frame):
        stop.append(number)

    previous = {}
    for name in LOOP_SIGNALS:
        number = getattr(signal, name, None)
        if number is None:
            continue
        try:
            previous[number] = signal.signal(number, halt)
        except (OSError, ValueError):
            pass
    try:
        while not stop:
            try:
                tick(home, engine, also)
            except Exception as error:
                why = "the tick failed: %s" % _tail(str(error) or type(error).__name__)
                try:
                    _say(why)
                    print(json.dumps({"ok": False, "problems": [why]}), flush=True)
                except Exception:
                    pass
            deadline = time.monotonic() + seconds
            while not stop:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                time.sleep(min(left, LOOP_SLICE))
    finally:
        for number, handler in previous.items():
            try:
                signal.signal(number, handler if handler is not None else signal.SIG_DFL)
            except (OSError, ValueError, TypeError):
                pass
    return 0


def start(home, idea, tree, build=None, engine=None):
    """Start a dart-build workflow for `idea` in `tree`, then tick once -> exit code."""
    home = _home(home)
    problems = []
    if not isinstance(idea, str) or not idea.strip():
        problems.append("the idea is empty: pass --idea TEXT.")
    elif len(idea) > IDEA_LIMIT:
        problems.append("the idea is over %d characters." % IDEA_LIMIT)
    elif "\0" in idea:
        problems.append("the idea holds a NUL character.")
    folder = os.path.abspath(os.path.expanduser(tree)) if isinstance(tree, str) and tree else ""
    if not folder or "\0" in folder or not os.path.isdir(folder):
        problems.append("%s is not a folder: pass the work tree." % (tree,))
    if build is not None and (not isinstance(build, str) or not build or "\0" in build):
        problems.append("the build key is empty or not plain text.")
    if problems:
        print(json.dumps({"ok": False, "problems": problems}), flush=True)
        return 2
    if engine is None:
        engine = _engine_cli(home)
    words = ["run", "dart-build", "idea=" + idea, "tree=" + folder]
    if build is not None:
        words.append("build=" + build)
    code, out = _engine_call(engine, words)
    if code not in (0, STILL_WAITS):
        why = "the dart-build workflow did not start (engine exit %s)" % code
        if _tail(out):
            why += ": " + _tail(out)
        _say(why)
        print(json.dumps({"ok": False, "started": False, "problems": [why]}), flush=True)
        return 1
    tick_code, ticked = _tick_once(home, engine)
    answer = {"ok": tick_code == 0, "started": True, "tree": folder, "tick": ticked}
    if tick_code != 0:
        answer["problems"] = list(ticked.get("problems") or ["the tick failed"])
    print(json.dumps(answer), flush=True)
    return 1 if tick_code != 0 else 0


# ---------------------------------------------------------------- commands

def _home_parser(prog):
    parser = _Parser(prog=prog, add_help=False)
    parser.add_argument("--home", default=None)
    return parser


def _job(argv):
    if "--" in argv:
        split = argv.index("--")
        options, command = argv[:split], argv[split + 1:]
    else:
        options, command = argv, []
    args = _home_parser("dart_drive.py job").parse_args(options)
    home = _home(args.home)
    if not command:
        print("dart_drive.py job: give the command after --", file=sys.stderr)
        return 2
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        code = subprocess.call(command)
    except OSError as error:
        print("dart_drive.py job: %s cannot run: %s" % (command[0], error), file=sys.stderr)
        code = 127
    if code < 0:
        code = 128 - code
    try:
        start_tick(home)
    except Exception as error:
        print("dart_drive.py job: the tick did not start: %s" % error, file=sys.stderr)
    return code


def _followed(home, workflow):
    """Move every followed run one step on (the caller holds the lock) -> answer fields."""
    counts = {"job": 0, "model": 0, "person": 0}
    needs = []
    keep = []
    for entry in _load_runs(home):
        try:
            waiting, why = resume(home, entry, workflow)
        except Exception as error:
            waiting, why = "person", "the tick failed on this run: %s" % error
            _say("%s: %s" % (entry["run"], why))
        if waiting == "gone":
            _say("%s: the run folder is gone, no longer followed" % entry["run"])
            continue
        keep.append(entry)
        counts[waiting] = counts.get(waiting, 0) + 1
        need = _needs_you(home, entry["run"])
        if need:
            needs.append(need)
    _save_runs(home, keep)
    answer = dict(counts)
    if needs:
        answer["needs_you"] = needs
    return answer


def _tick(argv):
    parser = _home_parser("dart_drive.py tick")
    parser.add_argument("--loop", type=float, default=None)
    args = parser.parse_args(argv)
    home = _home(args.home)
    if args.loop is not None and not 0 < args.loop <= LOOP_LIMIT:
        raise _UsageError("--loop takes seconds, more than 0 and at most %d" % LOOP_LIMIT)

    def also():
        try:
            workflow = _load_workflow()
        except Exception as error:
            _say("dart_workflow.py cannot be loaded (%s): run the installer again" % error)
            return 1, {"problems": ["dart_workflow.py cannot be loaded"]}
        return 0, _followed(home, workflow)

    if args.loop is not None:
        return loop(home, args.loop, None, also)
    return tick(home, None, also)


def _start(argv):
    parser = _home_parser("dart_drive.py start")
    parser.add_argument("--idea", required=True)
    parser.add_argument("--tree", required=True)
    parser.add_argument("--build", default=None)
    args = parser.parse_args(argv)
    return start(_home(args.home), args.idea, args.tree, args.build, None)


def _status(argv):
    args = _home_parser("dart_drive.py status").parse_args(argv)
    home = _home(args.home)
    lists = {"job": [], "model": [], "person": []}
    needs = []
    for entry in _load_runs(home):
        waiting, why = _state(entry["run"], home)
        if waiting == "gone":
            waiting = "person"
        lists[waiting].append({"run": entry["run"], "why": why})
        need = _needs_you(home, entry["run"])
        if need:
            needs.append(need)
    answer = dict({"ok": True}, **lists)
    if needs:
        answer["needs_you"] = needs
    print(json.dumps(answer))
    return 0


def _add(argv):
    parser = _home_parser("dart_drive.py add")
    parser.add_argument("--run", required=True)
    parser.add_argument("--tree", required=True)
    args = parser.parse_args(argv)
    home = _home(args.home)
    run, tree = os.path.abspath(args.run), os.path.abspath(args.tree)
    problems = []
    if not os.path.isdir(run):
        problems.append("%s is not a folder: pass the dart_workflow.py run folder." % run)
    if not os.path.isdir(tree):
        problems.append("%s is not a folder: pass the work tree." % tree)
    if problems:
        print(json.dumps({"ok": False, "problems": problems}))
        return 1
    with _locked(home):
        runs = _load_runs(home)
        if not any(entry["run"] == run for entry in runs):
            runs.append({"run": run, "tree": tree, "added": int(time.time())})
            _save_runs(home, runs)
    waiting, why = _state(run, home)
    print(json.dumps({"ok": True, "run": run, "waiting": waiting, "why": why}))
    return 0


def _drop(argv):
    parser = _home_parser("dart_drive.py drop")
    parser.add_argument("--run", required=True)
    args = parser.parse_args(argv)
    home = _home(args.home)
    run = os.path.abspath(args.run)
    with _locked(home):
        runs = _load_runs(home)
        keep = [entry for entry in runs if entry["run"] != run]
        if len(keep) != len(runs):
            _save_runs(home, keep)
    print(json.dumps({"ok": True, "run": run, "dropped": len(keep) != len(runs)}))
    return 0


COMMANDS = {"job": _job, "tick": _tick, "start": _start, "status": _status, "add": _add,
            "drop": _drop}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] not in COMMANDS:
        print("dart_drive.py: give one of %s" % ", ".join(sorted(COMMANDS)), file=sys.stderr)
        return 2
    try:
        return COMMANDS[argv[0]](argv[1:])
    except _UsageError as error:
        print("dart_drive.py %s: bad arguments: %s" % (argv[0], error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
