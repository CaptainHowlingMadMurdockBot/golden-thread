#!/usr/bin/env python3
"""dart_optimize.py: the post-mortem of DART's builds in one command.

  dart_optimize.py --jobs FILE --until "YYYY-MM-DD HH:MM" [--days 3] [--out DIR] [--alert]

It reads the job log (jobs.jsonl; one submission is one line), prints a report and writes one snapshot:

  how far the submissions of the last --days days got (the funnel, by the state each ended in);
  the findings of four rules, ranked by the rounds each matched, numbered S1, S2, ... for pm_accept;
  with --alert, one alert to the owner for each finding that has crossed its threshold (pm_alert): what is failing,
  the share, and that the design needs review. No repeat unless the share has grown; when no phone can receive it,
  the report says so and it is recorded. Alert state is kept in DIR/alerts.json.

Windows: `at` in the file and --until are local wall-clock times with no zone, compared as written.
now = [until - days, until); before = [until - 2*days, until - days).

Snapshot: DIR/<date of --until>/ holding exactly optimize.json, suggestions.json and report.md (the printed text).
The three are written to DIR/.<date>.tmp/ and the folder is renamed into place last. Default DIR: out/optimize/
beside this file. One run at a time in a DIR (a lock file, DIR/.lock, is held for the run).

Exit codes: 0 snapshot written  |  1 a write failed: the temporary folder is removed, no snapshot, no alert
            2 --jobs missing or unreadable, or --until is not a time: nothing written
            3 the snapshot for that date exists, or another run holds DIR: nothing written or changed
A failed alert does not change the exit code: the snapshot is written, the failure is said on stderr and kept in the
alert state's log, and the next run tries again.

Nobody has to remember to run it: dart_step.py starts it in the background after any run that wrote a job's line
(dart_step.optimize_after_job), at most once a day, with --out ~/.gt-scratch/keep/dart/optimize.

The job log is only read. Error text is matched, never stored. Standard library only."""

import argparse
import fcntl
import json
import os
import shutil
import sys
import time
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import check_flow  # noqa: E402
import pm_accept  # noqa: E402
import pm_alert  # noqa: E402
import pm_labels  # noqa: E402
import pm_landing  # noqa: E402
import pm_optimize_report  # noqa: E402
import pm_rules  # noqa: E402
import pm_window  # noqa: E402
import rules_build  # noqa: E402

FILES = ("optimize.json", "suggestions.json", "report.md")
DEFAULT = object()


def default_out():
    return os.path.join(HERE, "out", "optimize")


def _say(text):
    print(text, file=sys.stderr)


def window_counts(rows):
    """Rows, rounds, answered, passed and dollars of one window (rounds only from rows whose `rounds` is usable)."""
    out = {"rows": len(rows), "rounds": 0, "answered": 0, "passed": 0, "usd": 0}
    for _line, row in rows:
        for round_ in check_flow.rounds_of(row) or ():
            facts = pm_labels.facts(round_)
            out["rounds"] += 1
            out["answered"] += facts["answered"]
            out["passed"] += facts["passed"]
            usd = round_.get("usd")
            if isinstance(usd, (int, float)) and not isinstance(usd, bool):
                out["usd"] += usd
    out["usd"] = round(out["usd"], 6)
    return out


def rates(rows):
    """First-pass rate overall and by chain, with the sample size. Pure; a malformed row counts as no_rounds."""
    n = no_rounds = passed = 0
    chains = {}
    flags = []
    for item in rows:
        try:
            row = item[1]
            if not isinstance(row, dict):
                raise ValueError("not a dict")
            rounds = check_flow.rounds_of(row)
            if not isinstance(rounds, list) or not rounds:
                raise ValueError("no rounds")
            first = bool(pm_labels.facts(rounds[0])["passed"])
        except Exception:                             # noqa: BLE001 -- a malformed row is counted, never raised
            no_rounds += 1
            continue
        chain = row.get("chain")
        if not isinstance(chain, str) or not chain:
            chain = "tools"
        slot = chains.setdefault(chain, [0, 0])
        slot[0] += 1
        slot[1] += 1 if first else 0
        n += 1
        passed += 1 if first else 0
        flags.append(1 if first else 0)
    floor, below_floor = None, False
    if len(flags) >= 30:
        size = 20
        floor = min(round(sum(flags[i:i + size]) / size, 3) for i in range(len(flags) - size))
        last = round(sum(flags[-size:]) / size, 3)
        below_floor = last < floor
    return {"n": n, "first_pass": round(passed / n, 3) if n else None, "no_rounds": no_rounds,
            "floor": floor, "below_floor": below_floor,
            "by_chain": {c: {"n": chains[c][0], "first_pass": round(chains[c][1] / chains[c][0], 3)}
                         for c in sorted(chains)},
            "unverified": n < 100}


def canary_line(fixtures, results):
    """Build the one report line for the canary set (plan item C5)."""
    if not isinstance(fixtures, list) or not isinstance(results, list):
        return "canaries: none recorded"
    # Count canaries by chain
    canary_counts = {}
    for item in fixtures:
        if isinstance(item, dict) and isinstance(item.get("chain"), str):
            chain = item["chain"]
        else:
            chain = "unknown"
        canary_counts[chain] = canary_counts.get(chain, 0) + 1
    if not canary_counts:
        return "canaries: none recorded"
    # Count replays by chain and verdict
    replay_counts = {}  # chain -> {"pass": n, "fail": n, "unreplayable": n}
    for item in results:
        if not isinstance(item, dict):
            continue
        if not isinstance(item.get("chain"), str):
            continue
        verdict = item.get("verdict")
        if verdict not in ("pass", "fail", "unreplayable"):
            continue
        chain = item["chain"]
        if chain not in replay_counts:
            replay_counts[chain] = {"pass": 0, "fail": 0, "unreplayable": 0}
        replay_counts[chain][verdict] = replay_counts[chain].get(verdict, 0) + 1
    # Build chain texts
    chain_texts = []
    for chain in sorted(canary_counts.keys()):
        count = canary_counts[chain]
        replays = replay_counts.get(chain, {"pass": 0, "fail": 0, "unreplayable": 0})
        denom = replays["pass"] + replays["fail"]
        if denom == 0:
            chain_texts.append("%s %d (no replays)" % (chain, count))
        else:
            rate = replays["pass"] / denom
            chain_texts.append("%s %d (pass rate %s of %d replays)" % (chain, count, str(round(rate, 2)), denom))
    return "canaries: " + "; ".join(chain_texts)


def analyse(lines, until, days):
    """Everything the snapshot holds except the ids and the alerts: a pure function of the log's lines."""
    split = pm_window.split(lines, until, days)
    now, before = split["now"], split["before"]
    found = [f for f in (rules_build.held_out(now), rules_build.not_applied(now), rules_build.tests_rejected(now)) if f is not None]
    found += rules_build.engine_yield(now)
    ranked = pm_rules.rank(found)
    counts = {"now": window_counts(now), "before": window_counts(before)}
    return {"inputs": {"until": until, "days": days, "lines": len(lines), "unreadable": split["unreadable"],
                       "no_time": split["no_time"]},
            "counts": counts, "funnel": check_flow.funnel(now), "funnel_before": check_flow.funnel(before),
            "findings": ranked["findings"], "covered": ranked["covered"],
            "not_passed": counts["now"]["rounds"] - counts["now"]["passed"], "measures": rules_build.measures(now),
            "rates": rates(now)}


def _lock(out_dir):
    """-> the held lock file, or None when another run holds this DIR."""
    handle = open(os.path.join(out_dir, ".lock"), "a")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def _write(path, text):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


REPAIR_RECORDS = os.path.join(os.path.expanduser("~"), ".gt-scratch", "keep", "dart", "repair", "records")


def release_lines(records_root=None, now=None):
    """Supplementary look: the chain check lines and a count of repair records. Reads only; never raises."""
    lines = []
    try:
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        import dart_release_check
        lines.extend(dart_release_check.report_lines(dart_release_check.check_chains()))
    except Exception:                                  # noqa: BLE001 -- one part must not hide the other
        pass
    try:
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        root = REPAIR_RECORDS if records_root is None else records_root
        if isinstance(root, str) and os.path.isdir(root):
            import dart_repair_release
            import dart_repair_state
            when = time.time() if now is None else now
            looked = 0
            found = []
            for name in sorted(os.listdir(root)):
                if not name.endswith(".json"):
                    continue
                row = name[:-len(".json")]
                try:
                    record = dart_repair_state.load(root, row)
                    plan = dart_repair_release.release_plan(record, when, lambda sha: None, head=None)
                    count = len(plan)
                except Exception:                      # noqa: BLE001 -- a bad record is skipped
                    continue
                looked += 1
                if count >= 1:
                    found.append("release: %s: %d waiting item(s) a landed fix would release" % (row, count))
            lines.extend(found)
            if looked >= 1:
                lines.append("release: %d repair record(s) looked at, nothing written" % looked)
    except Exception:                                  # noqa: BLE001 -- supplementary
        pass
    return lines


def main(argv=None, save=None, notify=DEFAULT, phone=None):
    """-> the exit code. `save` (pm_accept.save), `notify` (gt_notify's entry, or None for "not installed") and
    `phone` ((ok, why)) are what a test replaces; left alone they are the real ones for this HOME."""
    ap = argparse.ArgumentParser(description="the post-mortem of DART's builds: funnel, ranked findings, alerts")
    ap.add_argument("--jobs", required=True, help="the job log (jobs.jsonl); only read")
    ap.add_argument("--until", required=True, help='the cutoff, "YYYY-MM-DD HH:MM" (not included)')
    ap.add_argument("--days", type=int, default=3)
    ap.add_argument("--out", help="where snapshots go (default: out/optimize/ beside this file)")
    ap.add_argument("--alert", action="store_true", help="enable alerts and keep state in DIR/alerts.json")
    a = ap.parse_args(argv)
    save = save or pm_accept.save
    try:
        day = datetime.strptime(a.until, "%Y-%m-%d %H:%M").strftime("%Y-%m-%d")
    except ValueError:
        _say('refused: --until takes "YYYY-MM-DD HH:MM", got %r; nothing written' % a.until)
        return 2
    if a.days < 1:
        _say("refused: --days is 1 or more; nothing written")
        return 2
    try:
        with open(a.jobs, encoding="utf-8", errors="replace") as fh:
            lines = fh.read().split("\n")
    except OSError as exc:
        _say("refused: the job log %s cannot be read (%s); nothing written" % (a.jobs, type(exc).__name__))
        return 2
    if lines and lines[-1] == "":
        lines.pop()                                  # the file ends with a newline: that is not a line

    out_dir = os.path.abspath(a.out or default_out())
    alerting = a.alert
    if alerting:
        state_path = os.path.join(out_dir, "alerts.json")
    final, tmp = os.path.join(out_dir, day), os.path.join(out_dir, ".%s.tmp" % day)
    try:
        os.makedirs(out_dir, exist_ok=True)
        lock = _lock(out_dir)
    except OSError as exc:
        _say("failed: %s cannot be used (%s); nothing was kept" % (out_dir, type(exc).__name__))
        return 1
    if lock is None:
        _say("refused: another run is writing in %s; nothing written" % out_dir)
        return 3
    try:
        if os.path.lexists(final):
            _say("refused: the snapshot %s exists; nothing written or changed" % final)
            return 3
        data = analyse(lines, a.until, a.days)
        try:
            current = pm_window.split(lines, a.until, a.days)["now"]
            run_root = os.path.join(os.path.expanduser("~"), ".gt-scratch", "keep", "dart", "run")
            data["landing"] = pm_landing.line(pm_landing.landing(current, run_root))
        except Exception:                             # noqa: BLE001 -- landing is supplementary
            data["landing"] = "Landing: could not be read."
        try:
            tools = HERE
            if tools not in sys.path:
                sys.path.insert(0, tools)
            import dart_canary
            path = os.path.join(os.path.expanduser("~"), ".gt-scratch", "keep", "dart", "canary", "fixtures.jsonl")
            fixtures = dart_canary.fixtures(path, None, 1000)
            data["canaries"] = canary_line(fixtures, [])
        except Exception:                             # noqa: BLE001 -- canaries are supplementary
            data["canaries"] = "canaries: none recorded"
        data["inputs"]["jobs"] = os.path.abspath(a.jobs)

        state = planned = None
        try:
            shutil.rmtree(tmp, ignore_errors=True)       # what a killed run left
            os.makedirs(tmp)
            numbered = save(tmp, data["findings"])       # adds S1, S2, ... in the ranked order
            data["findings"] = numbered
            if alerting:
                home = os.path.expanduser("~")
                gn = pm_alert.load_notify(home) if notify is DEFAULT or phone is None else None
                if notify is DEFAULT:
                    notify = pm_alert.notifier(home, gn)
                ok, why = phone if phone is not None else pm_alert.phone(home, gn)
                if notify is None:
                    ok, why = False, why or "gt's notification code is not installed"
                state = pm_alert.read_state(state_path)
                planned = pm_alert.plan(numbered, data["measures"], state, a.until, a.days, ok, why)
                planned["console"] = notify is not None
                planned["state"] = state_path
            data["alerts"] = planned
            text = pm_optimize_report.render(data)
            text = text.rstrip("\n") + "\n\n" + data["canaries"] + "\n"
            _write(os.path.join(tmp, "optimize.json"), json.dumps(data, indent=1, sort_keys=True) + "\n")
            _write(os.path.join(tmp, "report.md"), text)
            if sorted(os.listdir(tmp)) != sorted(FILES):
                raise OSError("the snapshot folder does not hold exactly its three files")
            os.rename(tmp, final)
        except Exception as exc:                         # noqa: BLE001 -- any failure here means: no snapshot
            shutil.rmtree(tmp, ignore_errors=True)
            _say("failed: the snapshot could not be written (%s: %s); nothing was kept" % (type(exc).__name__, exc))
            return 1
        if alerting:
            try:
                state, failures = pm_alert.send(planned, state, a.until, notify)
                if not planned.get("skipped"):
                    pm_alert.write_state(state_path, state)
            except Exception as exc:                     # noqa: BLE001 -- said, never hidden; the snapshot stands
                failures = ["the alert state %s could not be written (%s: %s)" % (state_path, type(exc).__name__, exc)]
            for failure in failures:
                _say(failure)

        try:
            sys.stdout.write(text)
            sys.stdout.flush()
        except (OSError, ValueError) as exc:
            _say("failed: the report could not be written to stdout (%s: %s)" %
                 (type(exc).__name__, exc))

        try:
            for line in release_lines():
                _say(line)
        except Exception:                                  # noqa: BLE001 -- supplementary, never changes the result
            pass

        return 0
    finally:
        lock.close()


if __name__ == "__main__":
    sys.exit(main())
