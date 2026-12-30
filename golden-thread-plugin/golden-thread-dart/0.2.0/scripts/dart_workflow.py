#!/usr/bin/env python3
"""The four steps of a workflow that builds one thing: ready, brief, queue, wait.

  dart_workflow.py ready --tree T                  can a build run here
  dart_workflow.py brief --tree T --run DIR        is the drafted brief good
  dart_workflow.py queue --tree T --run DIR        queue the build once
  dart_workflow.py wait --run DIR [--seconds N]    follow the queued build
  dart_workflow.py wait --run DIR --progress       follow it for as long as it moves

Every command prints exactly one JSON object as its last line.
"""

import argparse
import glob
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import time


_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

REQUIRED = (
    "dart_launch.py",
    "dart_lint.py",
    "dart_prior.py",
    "dartq.py",
    "dart_item.py",
    "dart_feed.py",
    "dart.py",
    "dart_step.py",
    "run_tracked.py",
    "dart_stages.py",
    "dart_stage_store.py",
    "dart_record.py",
)
TITLE = re.compile(r"[a-z][a-z0-9]{1,30}")
QUEUED_LINE = re.compile(r"^queued ([0-9a-f]{8}) .*$", re.MULTILINE)
BRIEF_LIMIT = 40000
REASON_LIMIT = 300
POLL_SECONDS = 5
GRACE_SECONDS = 10
DEFAULT_WAIT_SECONDS = 480
MAX_WAIT_SECONDS = 3600
FIRST_LOOK_SECONDS = 480
LOOK_SECONDS = 120
STALL_LOOKS = 3


class _UsageError(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise _UsageError(message)

    def exit(self, status=0, message=None):
        raise _UsageError((message or "bad arguments").strip())


def _sibling(name):
    return os.path.join(_HERE, name)


def _load(name):
    path = _sibling(name + ".py")
    spec = importlib.util.spec_from_file_location("_dart_workflow_" + name, path)
    if spec is None or spec.loader is None:
        raise ImportError("cannot load " + path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _clock():
    return time.time()


def _sleep(seconds):
    time.sleep(seconds)


def _read_json(path):
    try:
        with open(path, "r", encoding="utf-8") as source:
            return json.load(source)
    except (OSError, ValueError):
        return None


def _tail(text):
    return (text or "").strip()[-REASON_LIMIT:].strip()


def _git(tree, *arguments):
    try:
        result = subprocess.run(
            ["git", "-C", tree] + list(arguments),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return 1, ""
    return result.returncode, (result.stdout or "").strip()


def _ready(args):
    tree = args.tree
    problems = []

    for name in REQUIRED:
        if not os.path.isfile(_sibling(name)):
            problems.append(
                "%s is missing beside dart_workflow.py: turn on the DART module and run the installer again."
                % name
            )

    branch = ""
    code, top = _git(tree, "rev-parse", "--show-toplevel")
    is_top = (
        code == 0
        and bool(top)
        and os.path.isdir(tree)
        and os.path.realpath(top) == os.path.realpath(tree)
    )
    if not is_top:
        problems.append(
            "%s is not the top folder of a git work tree: pass --tree the folder that holds .git." % tree
        )
    else:
        code, branch = _git(tree, "symbolic-ref", "--short", "-q", "HEAD")
        if code != 0:
            branch = ""
        if not branch.startswith("build/"):
            problems.append(
                "the current branch is %s, not a build branch: run git switch -c build/NAME."
                % (branch or "detached")
            )

        if os.path.isdir(os.path.join(tree, "golden-thread-plugin")):
            folder = "golden-thread-plugin/tests"
        else:
            folder = "tests"
        code, listing = _git(tree, "ls-tree", "HEAD", folder)
        if code != 0 or " tree " not in listing.split("\t")[0] + " ":
            problems.append(
                "no %s folder is committed: add the tests folder and commit it before building." % folder
            )

    if os.path.isfile(_sibling("dartq.py")):
        try:
            paused = os.path.exists(str(_load("dartq").PAUSE))
        except Exception as error:
            paused = False
            problems.append(
                "dartq.py cannot be loaded (%s): run the installer again." % error
            )
        if paused:
            problems.append("the queue is paused: run dartq.py resume.")

    if problems:
        return 1, {"ok": False, "problems": problems}
    return 0, {"ok": True, "branch": branch}


def _newest_draft(run):
    candidates = []
    draft = os.path.join(run, "draft.json")
    if os.path.isfile(draft):
        candidates.append(draft)
    for path in glob.glob(os.path.join(glob.escape(run), "*_redraft.json")):
        if os.path.isfile(path):
            candidates.append(path)

    newest = None
    newest_key = None
    for path in candidates:
        try:
            info = os.stat(path)
        except OSError:
            continue
        key = (
            info.st_ctime_ns,
            info.st_mtime_ns,
            path.endswith("_redraft.json"),
            os.path.basename(path),
        )
        if newest_key is None or key > newest_key:
            newest, newest_key = path, key
    return newest


def _draft_problems(title, edit, text):
    problems = []
    if not TITLE.fullmatch(title):
        problems.append(
            "the title %r must be a lowercase letter followed by 1 to 30 lowercase letters or digits: rename it."
            % title
        )

    if not edit:
        problems.append("edit is empty: name the one file the build edits.")
    elif (
        ".." in edit
        or "\\" in edit
        or edit.startswith(("/", "-"))
        or os.path.isabs(edit)
    ):
        problems.append(
            "edit %r must be a relative path with no '..', no backslash and no leading '/' or '-': "
            "give the path from the top of the tree." % edit
        )
    else:
        parts = [part for part in edit.split("/") if part not in ("", ".")]
        if not parts:
            problems.append("edit %r names no file: name the one file the build edits." % edit)
        elif parts[0] == "tests":
            problems.append(
                "edit %r is under tests/: name the source file the build edits, not a test." % edit
            )

    if not text.strip():
        problems.append("the brief is empty: write the brief.")
    elif len(text) > BRIEF_LIMIT:
        problems.append(
            "the brief has %d characters, more than %d: shorten it." % (len(text), BRIEF_LIMIT)
        )
    return problems


def _brief(args):
    run = args.run
    item_path = os.path.join(run, "build-item.json")

    def refuse(problems):
        try:
            os.remove(item_path)
        except OSError:
            pass
        return 1, {"ok": False, "problems": problems}

    source = _newest_draft(run)
    if source is None:
        return refuse(
            ["no draft.json or *_redraft.json in %s: write the draft first." % run]
        )

    draft = _read_json(source)
    if not isinstance(draft, dict):
        return refuse(
            ["%s is not a JSON object: write it again with title, edit and brief." % source]
        )

    problems = []
    for key in ("title", "edit", "brief"):
        if not isinstance(draft.get(key), str):
            problems.append(
                "%s has no text value for %s: write it again with title, edit and brief."
                % (os.path.basename(source), key)
            )
    if problems:
        return refuse(problems)

    title, edit, text = draft["title"], draft["edit"], draft["brief"]
    problems = _draft_problems(title, edit, text)
    if problems:
        return refuse(problems)

    brief_path = os.path.join(run, "brief.md")
    try:
        with open(brief_path, "w", encoding="utf-8") as target:
            target.write(text)
    except OSError as error:
        return refuse(
            ["%s cannot be written (%s): check the run folder." % (brief_path, error.strerror or error)]
        )

    try:
        launch = _load("dart_launch")
        problems.extend(launch.prepare(title, brief_path, edit, args.tree)[0])
    except Exception as error:
        problems.append("the brief could not be linted (%s): run the installer again." % error)

    try:
        dartq = _load("dartq")
        prior = _load("dart_prior")
        for match in prior.same(title, dartq.ROOT, args.tree):
            problems.append("already queued or built: %s" % match)
    except Exception as error:
        problems.append(
            "earlier work with this title could not be checked (%s): fix that and run the brief step again."
            % error
        )

    if problems:
        return refuse(problems)

    try:
        with open(item_path, "w", encoding="utf-8") as target:
            json.dump({"title": title, "edit": edit}, target)
    except OSError as error:
        return refuse(
            ["%s cannot be written (%s): check the run folder." % (item_path, error.strerror or error)]
        )
    return 0, {"ok": True, "title": title, "edit": edit}


def _queue(args):
    run = args.run
    item = _read_json(os.path.join(run, "build-item.json"))
    if (
        not isinstance(item, dict)
        or not isinstance(item.get("title"), str)
        or not isinstance(item.get("edit"), str)
    ):
        return 1, {
            "ok": False,
            "problems": ["no build-item.json in %s: run the brief step first." % run],
        }

    queued_path = os.path.join(run, "queued.json")
    if os.path.exists(queued_path):
        queued = _read_json(queued_path)
        if isinstance(queued, dict):
            return 0, queued
        return 1, {
            "ok": False,
            "problems": [
                "queued.json in %s cannot be read: check the queue with dartq.py status before queuing again." % run
            ],
        }

    child = subprocess.run(
        [
            sys.executable,
            "-B",
            _sibling("dart_launch.py"),
            item["title"],
            os.path.join(run, "brief.md"),
            item["edit"],
            "--tree",
            args.tree,
        ]
        + (["--stages", args.stages] if args.stages is not None else []),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
    )
    output = child.stdout or ""
    match = QUEUED_LINE.search(output)
    if child.returncode != 0 or match is None:
        problem = _tail(output) or "dart_launch.py printed nothing: the build was not queued."
        return 1, {"ok": False, "problems": [problem]}

    result = {"ok": True, "id": match.group(1), "title": item["title"]}
    with open(queued_path, "w", encoding="utf-8") as target:
        json.dump(result, target)
    return 0, result


def _locate(dq, job_id):
    name = job_id + ".json"
    for where, folder in (("queued", dq.Q), ("running", dq.R), ("finished", dq.F)):
        path = os.path.join(str(folder), name)
        if os.path.isfile(path):
            spec = _read_json(path)
            return where, spec if isinstance(spec, dict) else {}
    return None, None


def _successor(dq, job_id):
    for folder in (dq.Q, dq.R, dq.F):
        pattern = os.path.join(glob.escape(str(folder)), "*.json")
        for path in sorted(glob.glob(pattern)):
            spec = _read_json(path)
            if isinstance(spec, dict) and spec.get("prior") == job_id:
                return os.path.splitext(os.path.basename(path))[0]
    return None


def _commit(tail):
    found = None
    for line in tail.splitlines():
        parts = line.split("\t")
        if len(parts) == 3 and parts[1] == "committed" and parts[2].strip():
            found = parts[2].strip()
    return found


def _why(dq, job_id, spec, tail):
    note = _read_json(os.path.join(str(dq.NEEDS), str(spec.get("title")) + ".json"))
    cause = ""
    if isinstance(note, dict) and note.get("id") == job_id:
        cause = str(note.get("cause") or "")
    if not cause:
        cause = str(dq.diagnose(tail)[2] or "")
    if not cause:
        lines = [line.strip() for line in tail.splitlines() if line.strip()]
        cause = lines[-1] if lines else "no output"
    return cause[:REASON_LIMIT]


def _follow(dq, job_id, seconds):
    deadline = _clock() + seconds
    current = job_id
    finished_at = None
    last_state = "queued"
    while True:
        now = _clock()
        where, spec = _locate(dq, current)
        if where is None:
            return 1, {
                "ok": False,
                "state": "failed",
                "why": "no dartq folder holds job %s" % current,
            }

        if where == "finished":
            tail = dq.out_tail(spec) if spec.get("out") else ""
            commit = _commit(tail)
            if commit is not None:
                return 0, {"ok": True, "state": "committed", "commit": commit}
            successor = _successor(dq, current)
            if successor is not None and successor != current:
                current = successor
                finished_at = None
                continue
            if finished_at is None:
                finished_at = now
            if now - finished_at >= GRACE_SECONDS:
                return 1, {
                    "ok": False,
                    "state": "failed",
                    "why": _why(dq, current, spec, tail),
                }
        else:
            finished_at = None
            last_state = "building" if where == "running" else "queued"
            if now >= deadline:
                return 3, {"ok": False, "state": last_state}

        _sleep(POLL_SECONDS)


def _file_signature(path):
    """Size, modification time and digest of a readable file, or None."""
    try:
        path = os.fspath(path)
    except TypeError:
        return None
    if not path:
        return None
    try:
        info = os.stat(path)
        digest = hashlib.sha1()
        with open(path, "rb") as source:
            while True:
                chunk = source.read(1 << 20)
                if not chunk:
                    break
                digest.update(chunk)
    except (OSError, ValueError):
        return None
    return (info.st_size, info.st_mtime_ns, digest.hexdigest())


def _stage_view(store, title):
    """The stage record's signature (None when missing or unreadable) and the last stage in it."""
    if store is None or not isinstance(title, str):
        return None, ""
    try:
        key = store.key(title)
        signature = _file_signature(store.path(key))
    except Exception:
        return None, ""
    stage = ""
    if signature is not None:
        try:
            results = store.results(key)
            if isinstance(results, dict) and results:
                stage = str(list(results)[-1])
        except Exception:
            stage = ""
    return signature, stage


def _look_time(now):
    try:
        return time.strftime("%H:%M:%S", time.localtime(now))
    except (OverflowError, OSError, ValueError, TypeError):
        return str(now)


def _follow_progress(dq, job_id, title):
    """Follow a job for as long as it moves; three still looks in a row give 'stalled'."""
    try:
        store = _load("dart_stage_store")
    except Exception:
        store = None

    current = job_id
    seen_jobs = {job_id}
    finished_at = None
    known = {}
    stage = ""
    moved_on = False
    stills = 0
    baselined = False
    next_look = _clock() + FIRST_LOOK_SECONDS
    while True:
        now = _clock()
        where, spec = _locate(dq, current)
        if where is None:
            return 1, {
                "ok": False,
                "state": "failed",
                "why": "no dartq folder holds job %s" % current,
            }

        if where == "finished":
            tail = dq.out_tail(spec) if spec.get("out") else ""
            commit = _commit(tail)
            if commit is not None:
                return 0, {"ok": True, "state": "committed", "commit": commit}
            successor = _successor(dq, current)
            if successor is not None and successor not in seen_jobs:
                seen_jobs.add(successor)
                current = successor
                finished_at = None
                moved_on = True
            else:
                if finished_at is None:
                    finished_at = now
                if now - finished_at >= GRACE_SECONDS:
                    return 1, {
                        "ok": False,
                        "state": "failed",
                        "why": _why(dq, current, spec, tail),
                    }
        else:
            finished_at = None
            job_title = title if isinstance(title, str) else spec.get("title")
            if not baselined:
                baselined = True
                signature = _file_signature(spec.get("out"))
                if signature is not None:
                    known["out"] = signature
                signature, found = _stage_view(store, job_title)
                if signature is not None:
                    known["stage"] = signature
                if found:
                    stage = found
            if now >= next_look:
                stage_signature, found = _stage_view(store, job_title)
                if found:
                    stage = found
                moved = moved_on or where == "queued"
                moved_on = False
                for name, signature in (
                    ("out", _file_signature(spec.get("out"))),
                    ("stage", stage_signature),
                ):
                    if signature is None:
                        continue
                    if known.get(name) != signature:
                        moved = True
                    known[name] = signature
                stills = 0 if moved else stills + 1
                try:
                    sys.stderr.write(
                        "%s %s %s\n"
                        % (
                            _look_time(now),
                            stage or ("queued" if where == "queued" else "no stage yet"),
                            "moved" if moved else "still",
                        )
                    )
                    sys.stderr.flush()
                except (OSError, ValueError):
                    pass
                if stills >= STALL_LOOKS:
                    out = spec.get("out")
                    look = "run dartq.py status"
                    if isinstance(out, str) and out:
                        look += " and read the out file %s" % out
                    return 4, {
                        "ok": False,
                        "state": "stalled",
                        "stage": stage,
                        "look": look + "; nothing was stopped.",
                    }
                next_look = now + LOOK_SECONDS

        _sleep(POLL_SECONDS)


def _wait(args):
    progress = bool(getattr(args, "progress", False))
    if not progress and not 0 <= args.seconds <= MAX_WAIT_SECONDS:
        return 1, {"ok": False, "problems": ["--seconds must be from 0 to 3600."]}
    queued = _read_json(os.path.join(args.run, "queued.json"))
    job_id = queued.get("id") if isinstance(queued, dict) else None
    if not isinstance(job_id, str) or not job_id:
        return 1, {
            "ok": False,
            "problems": ["no queued.json with a job id in %s: run the queue step first." % args.run],
        }
    if progress:
        code, answer = _follow_progress(_load("dartq"), job_id, queued.get("title"))
    else:
        code, answer = _follow(_load("dartq"), job_id, args.seconds)
    return _judge(queued.get("title"), answer) if code == 0 else (code, answer)


def _judge(title, answer):
    """A committed job's answer: with a stage list, every listed stage must have passed."""
    import dart_stage_store
    key = dart_stage_store.key(title) if isinstance(title, str) else ""
    need = dart_stage_store.required(key)
    if not need:
        return 0, answer
    results = dart_stage_store.results(key)
    shown = {stage: results[stage] for stage in need if stage in results}
    for stage in need:
        if shown.get(stage) is not True:
            why = ("stage failed: " if stage in shown else "stage missing: ") + stage
            return 1, dict(answer, ok=False, why=why, stages=shown)
    return 0, dict(answer, stages=shown)


def _dispatch(argv):
    parser = _Parser(prog="dart_workflow.py", add_help=False)
    commands = parser.add_subparsers(dest="command")

    ready = commands.add_parser("ready", add_help=False)
    ready.add_argument("--tree", required=True)

    brief = commands.add_parser("brief", add_help=False)
    brief.add_argument("--tree", required=True)
    brief.add_argument("--run", required=True)

    queue = commands.add_parser("queue", add_help=False)
    queue.add_argument("--tree", required=True)
    queue.add_argument("--run", required=True)
    queue.add_argument("--stages", default=None)

    wait = commands.add_parser("wait", add_help=False)
    wait.add_argument("--run", required=True)
    wait.add_argument("--seconds", type=int, default=DEFAULT_WAIT_SECONDS)
    wait.add_argument("--progress", action="store_true")

    args = parser.parse_args(argv)
    handlers = {"ready": _ready, "brief": _brief, "queue": _queue, "wait": _wait}
    if args.command not in handlers:
        raise _UsageError("give one of ready, brief, queue, wait")
    return handlers[args.command](args)


def main(argv=None):
    try:
        code, payload = _dispatch(sys.argv[1:] if argv is None else argv)
    except _UsageError as error:
        code, payload = 1, {"ok": False, "problems": ["bad arguments: " + str(error)]}
    except Exception as error:
        code, payload = 1, {"ok": False, "problems": ["unexpected error: " + str(error)]}
    print(json.dumps(payload))
    return code


if __name__ == "__main__":
    sys.exit(main())
