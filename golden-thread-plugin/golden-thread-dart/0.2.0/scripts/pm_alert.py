"""Post-mortem: tell the owner when a finding crosses its threshold (owner, 2026-12-13).

The data showed DART's edit-reply design failing and nobody was told. So each finding of a run gets an alert, in
plain words: what is failing, the share, and that the design needs review.

How it reaches the owner: through gt's own notification entry, gt_notify.notify (loaded from
~/.claude/golden-thread/hooks, as gt's phone relay loads it). gt shows the sentence in the gt console on this Mac,
and its phone relay turns the notification into an alert on a paired phone and pushes it. gt sends a phone fixed
words only (here "Step or tile failure (action required)"): the sentence itself never leaves the Mac. This module
opens no network connection and asks for no unlock.

Repeat policy: for each subject a state file (<out>/alerts.json) keeps the share it was last alerted at and the
lowest share measured since (`low`; only a window with MIN_ROUNDS or more rounds behind the share counts, fired or
not: rules_build.measures). The same subject alerts again when
  - its share is GROWTH (5 points) or more above that lowest share: it got worse, or it was fixed and came back, or
  - the last alert could reach no phone and now one can.
A run whose cutoff is older than the last alerted run's sends nothing, so re-running an old window cannot alert.

Contract: an alert is planned before the snapshot is written and the report records the plan. Delivery is best
effort and at least once. A subject is marked alerted only after its notification was recorded. If the run dies
between snapshot and send, or a send fails, the next day's run alerts it, if it still fires. If the send works and
the state write fails, the next day repeats it once. "No repeat" is not promised.

No phone: when gt_notify is not installed, the Notifications settings hold this type or level back, or no paired
phone has alerts on, the plan says so (it is printed in the report and kept in optimize.json) and the state file's
log records it."""

import importlib.util
import json
import os
import re
import stat
import sys
import time

import rules_build

TYPE, LEVEL = "step_failure", "action_required"      # gt_notify's closed tables; the phone shows their fixed words
GROWTH = 0.05
MIN_ROUNDS = 30
LOG_KEEP = 200
NAME_MAX = 60
SUBSCRIPTION = re.compile(r"[0-9a-f]{16}\.json\Z")
# subject's rule -> (what is failing, with {matched} {of} {pct} {name}; what needs review)
WORDS = {
    "held-out-failures": ("held-out tests are failing in {matched} of {of} rounds ({pct})",
                          "The held-out tests and the briefs need review: the data cannot tell which is at fault."),
    "reply-not-applied": ("engine replies are not being applied: {matched} against {of} answered rounds ({pct})",
                          "The edit-reply design needs review."),
    "tests-rejected": ("written tests are rejected as not loading or running in {matched} of {of} rounds ({pct})",
                       "The tests step and the grader's copy of the tests need review before the engines do."),
    "engine-yield": ("engine {name} did not pass {matched} of its {of} answered rounds ({pct})",
                     "This engine's place in the design needs review."),
}
OTHER = ("the finding {rule} matched {matched} of {of} rounds ({pct})", "The design needs review.")


def empty_state():
    return {"v": 1, "until": "", "findings": {}, "log": []}


def _share(measure):
    of = measure.get("of") or 0
    return (measure.get("matched") or 0) / of if of else 0.0


def message(subject, measure, until, days):
    """The one line the owner reads: what is failing, the share, and that the design needs review."""
    rule, _, name = subject.partition(":")
    what, review = WORDS.get(rule, OTHER)
    clean = "".join(c for c in name if c.isprintable())[:NAME_MAX]
    what = what.format(matched=measure.get("matched", 0), of=measure.get("of", 0), name=clean,
                       pct="%d%%" % round(100 * _share(measure)),
                       rule="".join(c for c in rule if c.isprintable())[:NAME_MAX])
    return "DART post-mortem: %s in the %s days to %s. %s" % (what, days, until, review)


def ref(until, ident):
    return "dart-optimize %s %s" % (until[:10], ident)


def plan(findings, measures, state, until, days, phone_ok, phone_why="", growth=GROWTH, min_rounds=MIN_ROUNDS):
    """What the alert step will do, decided before anything is sent (so the report can print it).
    -> {"phone", "phone_why", "growth", "skipped", "items": [{id, subject, share, action, why, message}],
        "lows": {subject: the lowest share since its alert, for the subjects that did not alert}}"""
    out = {"phone": bool(phone_ok), "phone_why": "" if phone_ok else phone_why, "growth": growth, "skipped": "",
           "items": [], "lows": {}}
    known = state.get("findings") or {}
    stale = bool(state.get("until")) and until < state["until"]
    if stale:
        out["skipped"] = ("this cutoff (%s) is older than the last alerted run's (%s)" % (until, state["until"]))
    for finding in findings:
        subject = rules_build.subject(finding)
        measure = measures.get(subject) or {}
        share = _share(measure)
        last = known.get(subject)
        low = _low(last) if last else share
        if stale:
            action, why = "none", "an older window"
        elif last is None:
            action, why = "alert", "first time over its threshold"
        elif share - low >= growth - 1e-9:
            action, why = "alert", "grew from %.1f%% to %.1f%%" % (100 * low, 100 * share)
        elif last.get("phone") is False and phone_ok:
            action, why = "alert", "a phone can receive it now; none could on %s" % last.get("until", "the last run")
        else:
            action, why = "none", "already alerted at %.1f%% for the window to %s; now %.1f%%" % (
                100 * last["share"], last.get("until", "?"), 100 * share)
        out["items"].append({"id": finding.get("id", ""), "subject": subject, "share": share, "action": action,
                             "why": why, "message": message(subject, measure, until, days) if action == "alert" else ""})
    if not stale:
        for subject, last in sorted(known.items()):
            measure = measures.get(subject) or {}
            alerting = any(i["subject"] == subject and i["action"] == "alert" for i in out["items"])
            if not alerting and measure.get("of", 0) >= min_rounds and _share(measure) < _low(last):
                out["lows"][subject] = _share(measure)
    return out


def _low(last):
    low = last.get("low")
    return low if isinstance(low, (int, float)) and not isinstance(low, bool) else last["share"]


def send(planned, state, until, notify, now=None):
    """Send what the plan says. `notify(type, level, message, ref)` -> {"ok", "error"} is gt_notify's entry, or None
    when gt is not installed. -> (the new state, the failures as sentences). Never raises for a notifier's failure.
    A subject is marked alerted only when its notification was recorded (or there was nothing to record it with), so a
    failed one is tried again by the next run."""
    if planned.get("skipped"):
        return state, []
    now = now or time.strftime("%Y-%m-%d %H:%M")
    state = {"v": 1, "until": until, "findings": dict(state.get("findings") or {}), "log": list(state.get("log") or [])}
    failures = []
    for subject, low in (planned.get("lows") or {}).items():
        if subject in state["findings"]:
            state["findings"][subject] = dict(state["findings"][subject], low=low)
    for item in planned.get("items") or []:
        if item.get("action") != "alert":
            continue
        error = None
        if notify is not None:
            try:
                got = notify(TYPE, LEVEL, item["message"], ref(until, item["id"]))
                if not (isinstance(got, dict) and got.get("ok")):
                    error = str((got or {}).get("error") if isinstance(got, dict) else got)
            except Exception as exc:                 # noqa: BLE001 -- a notifier problem never costs the run
                error = "%s: %s" % (type(exc).__name__, exc)
        if error:
            result = "failed: %s" % error
            failures.append("alert not recorded for %s %s: %s" % (item["id"], item["subject"], error))
        else:
            result = "recorded" if notify is not None else ""
            if not planned.get("phone"):
                result = (result + " on this Mac; " if result else "") + "no phone: %s" % planned.get("phone_why", "")
            state["findings"][item["subject"]] = {"share": item["share"], "low": item["share"], "until": until,
                                                  "at": now, "phone": bool(planned.get("phone"))}
        state["log"].append({"at": now, "until": until, "id": item["id"], "subject": item["subject"],
                             "share": item["share"], "phone": bool(planned.get("phone")), "result": result,
                             "message": item["message"]})
    state["log"] = state["log"][-LOG_KEEP:]
    return state, failures


def read_state(path):
    """The state file, or the empty state when it is missing or not what write_state wrote (the owner is then told
    again, never left out)."""
    try:
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, ValueError):
        return empty_state()
    if not isinstance(raw, dict) or not isinstance(raw.get("until", ""), str) or not isinstance(raw.get("log", []), list):
        return empty_state()
    findings = raw.get("findings")
    if not isinstance(findings, dict) or not all(
            isinstance(v, dict) and isinstance(v.get("share"), (int, float)) and not isinstance(v.get("share"), bool)
            for v in findings.values()):
        return empty_state()
    return {"v": 1, "until": raw.get("until", ""), "findings": findings, "log": raw.get("log", [])}


def write_state(path, state):
    """In one step: a reader sees the old file or the new one."""
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    tmp = "%s.%d.tmp" % (path, os.getpid())
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=1, sort_keys=True)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def load_notify(home):
    """gt's gt_notify from <home>/.claude/golden-thread/hooks, the way gt's phone relay loads it: a regular file
    that really is in that folder (not a link). None when it is not installed or cannot be loaded."""
    folder = os.path.join(os.path.abspath(home), ".claude", "golden-thread", "hooks")
    path = os.path.join(folder, "gt_notify.py")
    try:
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode) or os.path.dirname(os.path.realpath(path)) != os.path.realpath(folder):
            return None
        sys.dont_write_bytecode = True               # leave the installed release as it was installed
        spec = importlib.util.spec_from_file_location("_dart_optimize_gt_notify", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module if callable(getattr(module, "notify", None)) else None
    except Exception:                                # noqa: BLE001 -- no notifier is a state this tool reports
        return None


def notifier(home, gn):
    """-> notify(type, level, message, ref) recording through gt_notify for `home`, or None without gt_notify."""
    if gn is None:
        return None
    return lambda type_, level, text, ref_: gn.notify(type_, level, text, ref_, home=home)


def phone(home, gn):
    """Can a paired phone be told? -> (True, "") or (False, why). Three things must hold: gt_notify is installed,
    the owner's Notifications settings let this type and level through, and a paired phone has alerts on (the relay
    keeps one push subscription file for each). The subscription is only looked for, never read or used."""
    if gn is None:
        return False, "gt's notification code is not installed (~/.claude/golden-thread/hooks/gt_notify.py)"
    try:
        if not gn.bubbles(TYPE, LEVEL, gn.read_filter(home=home)):
            return False, "the Notifications settings do not let this type and level through"
    except Exception as exc:                         # noqa: BLE001
        return False, "the Notifications settings could not be read (%s)" % type(exc).__name__
    push = os.path.join(os.path.abspath(home), ".claude", "golden-thread", "phone-relay", "push")
    try:
        found = [n for n in os.listdir(push) if SUBSCRIPTION.match(n)]
    except OSError:
        found = []
    if not found:
        return False, ("no paired phone has alerts turned on (no push subscription under "
                       "~/.claude/golden-thread/phone-relay/push)")
    return True, ""
