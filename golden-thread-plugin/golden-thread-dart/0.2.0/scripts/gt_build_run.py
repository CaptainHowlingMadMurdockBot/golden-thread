#!/usr/bin/env python3
"""Run one item through a workflow's ordered stage list.

    gt_build_run.py --workflow DEF.json --item ITEM --log EVENTS.jsonl --store EFFECTS.json

DEF.json is {"stages": ["a", "b", ...], "retries": {"<cause>": N}}.

Each stage is run by the sibling program gt_build_stage.py, called with
``--stage NAME --item ITEM``. It prints one JSON object: stage, item, the
outcome (ok|failed|parked|unknown), cause, evidence.

Every stage call is one once-only effect in the gt_build_effects store, keyed
by item, stage and attempt number, so a second run of the same item replays the
recorded outcomes and calls nothing that already finished.

Where a run ends (the "state" in the printed JSON line, and the exit code):
    done          0  every stage passed
    parked        4  a stage said parked; nothing is retried
    owner_needed  5  a stage failed with no retry left, gave an unknown
                     outcome, or was interrupted mid-call (the runner cannot
                     tell whether its side effect happened, so it never calls
                     it again)
    busy          6  another runner holds this item
Retrying is a state between attempts of one stage: a failed stage is called
again only while the failures for its cause number no more than the retry
count the definition gives that cause (no entry means 0). An unknown outcome
is never retried.

Bad arguments or a bad definition exit 2; an unreadable store or log exits 1.
Standard library only.
"""

import argparse
import hashlib
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import gt_build_effects as effects  # noqa: E402
import gt_build_events as events  # noqa: E402

try:
    import fcntl  # type: ignore
except ImportError:  # pragma: no cover
    fcntl = None

STAGE_PROGRAM = "gt_build_stage.py"
OUTCOMES = ("ok", "failed", "parked", "unknown")
# The event result for each outcome: gt_build_breaker counts "fail" and "parked".
EVENT_RESULT = {"ok": "ok", "failed": "fail", "parked": "parked", "unknown": "unknown"}
EVIDENCE_MAX = 500
ACTOR = "script"

EXIT = {"done": 0, "parked": 4, "owner_needed": 5, "busy": 6}


class DefinitionError(Exception):
    """The workflow definition cannot be used."""


def load_workflow(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except OSError as exc:
        raise DefinitionError("cannot read workflow: %s" % (exc.strerror or "I/O error"))
    except ValueError as exc:
        raise DefinitionError("workflow is not valid JSON: %s" % exc)
    if not isinstance(data, dict):
        raise DefinitionError("workflow must be a JSON object")
    stages = data.get("stages")
    if not isinstance(stages, list) or not stages:
        raise DefinitionError("workflow 'stages' must be a non-empty list")
    for name in stages:
        if not isinstance(name, str) or not name:
            raise DefinitionError("every stage must be a non-empty string")
    if len(set(stages)) != len(stages):
        raise DefinitionError("a stage is listed twice")
    retries = data.get("retries", {})
    if retries is None:
        retries = {}
    if not isinstance(retries, dict):
        raise DefinitionError("workflow 'retries' must be an object")
    for cause, count in retries.items():
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise DefinitionError("retry count for %r must be an int of at least 0" % cause)
    return list(stages), dict(retries)


def _text(value, limit=None):
    if value is None:
        return ""
    if not isinstance(value, str):
        try:
            value = json.dumps(value)
        except (TypeError, ValueError):
            value = str(value)
    return value[:limit] if limit else value


def call_stage(stage, item):
    """Run the stage program once -> {"outcome", "cause", "evidence"}. Never raises."""
    argv = [sys.executable, os.path.join(HERE, STAGE_PROGRAM), "--stage", stage, "--item", item]
    try:
        proc = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True)
    except (OSError, ValueError) as exc:
        return {"outcome": "unknown", "cause": "stage_not_run",
                "evidence": _text("%s: %s" % (type(exc).__name__, exc), EVIDENCE_MAX)}
    obj = None
    for line in reversed((proc.stdout or "").splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(parsed, dict):
            obj = parsed
            break
    if obj is None:
        return {"outcome": "unknown", "cause": "no_outcome",
                "evidence": "stage program exit %s, no JSON outcome" % proc.returncode}
    word = ""
    for field in ("outcome", "result", "status"):
        value = obj.get(field)
        if isinstance(value, str) and value in OUTCOMES:
            word = value
            break
    if not word:
        return {"outcome": "unknown", "cause": "bad_outcome",
                "evidence": _text(obj.get("evidence"), EVIDENCE_MAX)}
    return {"outcome": word, "cause": _text(obj.get("cause")),
            "evidence": _text(obj.get("evidence"), EVIDENCE_MAX)}


class Runner(object):
    def __init__(self, item, stages, retries, log, store):
        self.item = item
        self.stages = stages
        self.retries = retries
        self.log = log
        self.store = store

    # -- log ------------------------------------------------------------------
    def _events(self):
        return events.read(self.log, item=self.item)

    def _log(self, step, result, cause="", **extra):
        event = {"item": self.item, "step": step, "actor": ACTOR, "result": result}
        if cause:
            event["cause"] = cause
        event.update(extra)
        return events.append(self.log, event)

    def _log_once(self, step, result, key, cause=""):
        """A state note, written once however often the item is run again."""
        for event in self._events():
            if (event.get("step") == step and event.get("result") == result
                    and event.get("key") == key and "outcome" not in event):
                return
        self._log(step, result, cause, key=key)

    def _logged_outcome(self, key):
        for event in self._events():
            if event.get("key") == key and event.get("outcome") in OUTCOMES:
                return {"outcome": event["outcome"], "cause": _text(event.get("cause")),
                        "evidence": _text(event.get("evidence"))}
        return None

    def _store_record(self, key):
        try:
            with open(self.store, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            record = data["keys"].get(key)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None
        return record if isinstance(record, dict) else None

    # -- claim ----------------------------------------------------------------
    def claim(self):
        key = "%s::claim" % self.item

        def lookup(_key):
            for event in self._events():
                if event.get("step") == "run" and event.get("result") == "claimed":
                    return ("done", {"claimed": True})
            return ("absent", None)

        def act():
            self._log("run", "claimed", key=key)
            return {"claimed": True}

        state, _ = effects.run_once(self.store, key, lookup, act)
        return state == "done"

    # -- one stage attempt ----------------------------------------------------
    def attempt(self, stage, number):
        """-> the outcome dict, or None when the call cannot be made or repeated safely."""
        key = "%s::%s::%d" % (self.item, stage, number)

        def lookup(_key):
            logged = self._logged_outcome(key)
            if logged is not None:
                return ("done", logged)
            if self._store_record(key) is not None:
                # An intent (or a park) with no logged outcome: the call was cut
                # short and its side effect may or may not have happened.
                return ("unknown", None)
            return ("absent", None)

        def act():
            outcome = call_stage(stage, self.item)
            self._log(stage, EVENT_RESULT[outcome["outcome"]], outcome["cause"],
                      key=key, attempt=number, outcome=outcome["outcome"],
                      evidence=outcome["evidence"])
            return outcome

        state, result = effects.run_once(self.store, key, lookup, act)
        if state != "done" or not isinstance(result, dict) or result.get("outcome") not in OUTCOMES:
            return key, None
        return key, result

    # -- the run --------------------------------------------------------------
    def run(self):
        if not self.claim():
            return {"state": "owner_needed", "stage": "", "cause": "claim_interrupted"}
        for stage in self.stages:
            failures = {}
            number = 1
            while True:
                key, outcome = self.attempt(stage, number)
                if outcome is None:
                    self._log_once(stage, "owner_needed", key, "interrupted")
                    return {"state": "owner_needed", "stage": stage, "cause": "interrupted"}
                word, cause = outcome["outcome"], outcome["cause"]
                if word == "ok":
                    break
                if word == "parked":
                    return {"state": "parked", "stage": stage, "cause": cause}
                if word == "unknown":
                    self._log_once(stage, "owner_needed", key, "unknown_outcome")
                    return {"state": "owner_needed", "stage": stage, "cause": "unknown_outcome"}
                failures[cause] = failures.get(cause, 0) + 1
                allowed = self.retries.get(cause, 0) if cause else 0
                if failures[cause] > allowed:
                    self._log_once(stage, "owner_needed", key, cause or "failed")
                    return {"state": "owner_needed", "stage": stage, "cause": cause or "failed"}
                self._log_once(stage, "retrying", key, cause)
                number += 1
        self._log_once("run", "done", "%s::done" % self.item)
        return {"state": "done", "stage": "", "cause": ""}


def _item_lock(store, item):
    """Hold this item for one runner. -> fd, or None when another runner has it."""
    path = os.path.abspath(store)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    name = "%s.run-%s.lock" % (path, hashlib.sha1(item.encode("utf-8")).hexdigest()[:12])
    fd = os.open(name, os.O_RDWR | os.O_CREAT, 0o600)
    if fcntl is None:  # pragma: no cover
        return fd
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    return fd


def _parser():
    parser = argparse.ArgumentParser(
        prog="gt_build_run.py", description="Run one item through a workflow's stages."
    )
    parser.add_argument("--workflow", required=True)
    parser.add_argument("--item", required=True)
    parser.add_argument("--log", required=True)
    parser.add_argument("--store", required=True)
    return parser


def main(argv=None):
    args = _parser().parse_args(argv)  # argparse exits 2 on bad usage
    if not args.item:
        sys.stderr.write("gt_build_run: bad argument: --item is empty\n")
        return 2
    try:
        stages, retries = load_workflow(args.workflow)
    except DefinitionError as exc:
        sys.stderr.write("gt_build_run: bad workflow: %s\n" % exc)
        return 2
    try:
        lock = _item_lock(args.store, args.item)
    except OSError as exc:
        sys.stderr.write("gt_build_run: cannot lock item: %s\n" % (exc.strerror or "I/O error"))
        return 1
    if lock is None:
        sys.stdout.write(json.dumps({"item": args.item, "state": "busy", "stage": "", "cause": ""}) + "\n")
        return EXIT["busy"]
    try:
        try:
            result = Runner(args.item, stages, retries, args.log, args.store).run()
        except effects.StoreError as exc:
            sys.stderr.write("gt_build_run: %s\n" % exc)
            return 1
        except OSError as exc:
            sys.stderr.write("gt_build_run: cannot access state: %s\n" % (exc.strerror or "I/O error"))
            return 1
        except ValueError as exc:
            sys.stderr.write("gt_build_run: bad input: %s\n" % exc)
            return 2
    finally:
        os.close(lock)
    out = {"item": args.item}
    out.update(result)
    sys.stdout.write(json.dumps(out) + "\n")
    return EXIT[result["state"]]


if __name__ == "__main__":
    sys.exit(main())
