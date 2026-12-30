#!/usr/bin/env python3
"""The plan-allowance meter: records every render, speaks only near a ceiling.

Claude Code hands a status line script a JSON blob on stdin each time it renders,
and that blob is the ONLY documented place `rate_limits.<window>.used_percentage`
appears. `/usage` prints token counts rather than percentages, and nothing persists
the percentages to disk, so sampling here is the only way to build a history.

It must also run from inside a session. A launchd user agent cannot list
`~/.claude/projects` -- `PermissionError` on listdir while `stat` succeeds, macOS
TCC, measured 2026-09-23 -- so a scheduled version of this would fail quietly and
for ever.

    <json on stdin>          render the line, record a reading. With a context figure the line always
                             starts with the context segment (percent, bar, tokens); without one it
                             is usually nothing
    gt_usage.py --now        where the allowance stands, and what a cut would save; since
                             0.1.10 also the work gt-farm kept off Claude in the last 7 days
                             (only when the savings ledger holds farm lines)
    gt_usage.py --history N  the last N readings
    gt_usage.py --reset [clear]
                             (0.23.0) start the farm figures (status bar, `--now`, console Farming page)
                             afresh from this moment; `clear` goes back to the last 7 days. Display only:
                             one small marker file (usage/farm-window.json); no ledger, reading or
                             monthly budget cap is touched
    gt_usage.py --context [DAYS]
                             (0.1.10) where OUTPUT tokens went over the last DAYS (default 7) of
                             local transcripts: share by model and by the context each reply
                             carried (<32k, 32-128k, 128-400k, >400k). Streams every
                             ~/.claude/projects/**/*.jsonl touched in the window, so it is its
                             own command, never on the status-line path; `--now` shows the
                             same section from a cache under a day old, else scans and caches
    gt_usage.py --off|--on   [all|status|login] stop or resume the display
    gt_usage.py --setup-statusline [--check]
                             add the status-line entry to ~/.claude/settings.json, only when
                             there is none (an existing statusLine is the user's and is kept);
                             --check says what it would do and writes nothing (0.1.7)

Contract with the harness, and why this file is dull on purpose: a status line runs
on every render, in the user's face. It never raises, never blocks, always exits 0,
and records at most one reading a minute however often it is called.
"""

import datetime
import json
import os
import re
import sys
import time

BASE = os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "usage")
LEDGER = os.path.join(BASE, "readings.jsonl")
GLANCE = os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "farm", "usage-glance.json")
LATEST = os.path.join(BASE, "latest.json")     # the newest reading alone (0.1.8): readers use this, not the ledger
TAIL_BYTES = 512 * 1024                        # the most of the ledger a reader scans
SAMPLE_SECONDS = 60
STALE_HOURS = 12.0
FRESH_SESSION_TOKENS = 44500        # measured median cold start across 74 sessions

# gt_settings.py is the single source of truth for what a setting means. A module's
# scripts are installed both in its own tree and in the stable hooks dir, so look in
# both -- and fall back to the registered defaults rather than inventing behaviour
# when gt is not importable at all.
for _candidate in (os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "hooks"),
                   os.path.dirname(os.path.abspath(__file__))):
    if _candidate not in sys.path:
        sys.path.insert(0, _candidate)
try:
    import gt_settings                                       # noqa: E402
except Exception:                                            # noqa: BLE001
    gt_settings = None

ALERTS = {                    # 5-hour, weekly, spend, context
    "early": (50.0, 40.0, 50.0, 70.0),
    "normal": (80.0, 75.0, 75.0, 85.0),
    "late": (90.0, 90.0, 90.0, 95.0),
    # Asked for explicitly: show the meter on every render whatever the numbers.
    # Not the default, because a line that is always there stops being read -- but a
    # person who chooses it is choosing to watch, which is a different thing.
    "always": (-1.0, -1.0, -1.0, -1.0),
}

# Whether the meter is SHOWN and what it ADVISES are different questions. In `always`
# mode every threshold is -1 so the line renders unconditionally -- but the advice
# attached to it must still be earned, or "cutting now is cheap" appears at 10% of a
# context window, where there is nothing to cut and the sentence is simply false.
CONTEXT_HINT_AT = ALERTS["normal"][3]

ACTIONS = [
    ("End a thread instead of carrying it",
     "When the work is finished, close the session. The next question then starts "
     "at about 45K instead of rebuilding everything you were carrying."),
    ("Cut before you step away, not after",
     "Compacting while the cache is still warm reads the prefix from cache and costs "
     "a fraction of the context size. After it expires you pay the full rebuild first."),
    ("Start a new session for unrelated work",
     "A resume costs whatever the conversation weighs, so carrying an old one into a "
     "new task is what makes it expensive."),
    ("Short breaks cost nothing",
     "Under the cache lifetime the prefix is still there. The cliff is the TTL, not "
     "the length of the break."),
]


def setting(name, fallback):
    if gt_settings is None:
        return fallback
    try:
        return gt_settings.get(name) or fallback
    except Exception:                                        # noqa: BLE001
        return fallback


THRESHOLD_NAMES = ("five_hour", "weekly", "spend", "context")     # same order as ALERTS


def thresholds_path():
    return os.path.join(BASE, "thresholds.json")


def valid_threshold(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return 0 <= value <= 100
    except Exception:                                        # noqa: BLE001
        return False


def threshold_overrides():
    """The owner's own values from thresholds.json: only the valid ones, never raises."""
    try:
        with open(thresholds_path(), "r", encoding="utf-8") as handle:
            blob = json.load(handle)
    except Exception:                                        # noqa: BLE001
        return {}
    if not isinstance(blob, dict):
        return {}
    found = {}
    for name in THRESHOLD_NAMES:
        value = blob.get(name)
        if valid_threshold(value):
            found[name] = float(value)
    return found


def setting_known(key):
    """True when this gt has the setting `key` in its registry. Never raises."""
    try:
        return gt_settings is not None and key in gt_settings.SETTINGS
    except Exception:                                        # noqa: BLE001
        return False


def setting_overrides():
    """The owner's own values from the gt settings (`usage_alert_<name>`): only whole numbers
    from 1 to 100. "0", a missing or unknown setting, no gt_settings or any error leaves the
    name out. Never raises."""
    found = {}
    try:
        if gt_settings is None:
            return found
        for name in THRESHOLD_NAMES:
            try:
                key = "usage_alert_" + name
                if not setting_known(key):
                    continue
                raw = gt_settings.get(key)
                if isinstance(raw, bool):
                    continue
                if isinstance(raw, int):
                    number = raw
                elif isinstance(raw, str):
                    text = raw.strip()
                    if not (text.isascii() and text.isdigit()):
                        continue
                    number = int(text)
                else:
                    continue
                if 1 <= number <= 100:
                    found[name] = float(number)
            except Exception:                                # noqa: BLE001
                continue
    except Exception:                                        # noqa: BLE001
        pass
    return found


def own_thresholds():
    """thresholds.json with the gt settings on top: the setting wins. Never raises."""
    try:
        own = dict(threshold_overrides())
    except Exception:                                        # noqa: BLE001
        own = {}
    try:
        own.update(setting_overrides())
    except Exception:                                        # noqa: BLE001
        pass
    return own


def thresholds():
    try:
        preset = ALERTS.get(setting("usage_alert", "normal"), ALERTS["normal"])
    except Exception:                                        # noqa: BLE001
        preset = ALERTS["normal"]
    try:
        own = own_thresholds()
        return tuple(own.get(name, preset[i]) for i, name in enumerate(THRESHOLD_NAMES))
    except Exception:                                        # noqa: BLE001
        return preset


def set_threshold(args):
    usage = ("usage: gt_usage.py --set-threshold NAME VALUE   "
             "(NAME: %s; VALUE: 0 to 100, or default)" % ", ".join(THRESHOLD_NAMES))
    if not args:
        print("missing NAME. " + usage)
        return 2
    name = args[0]
    if name not in THRESHOLD_NAMES:
        print("unknown threshold name %r. %s" % (name, usage))
        return 2
    if len(args) < 2:
        print("missing VALUE. " + usage)
        return 2
    raw = args[1].strip()
    own = threshold_overrides()
    key = "usage_alert_" + name
    known = setting_known(key)
    to_setting = None                 # the text to save in the gt setting, when gt knows it
    if raw.lower() == "default":
        own.pop(name, None)
        if known:
            to_setting = "0"
    else:
        try:
            value = float(raw)
        except (TypeError, ValueError):
            print("bad value %r: not a number. %s" % (raw, usage))
            return 2
        if not valid_threshold(value):
            print("bad value %r: must be between 0 and 100. %s" % (raw, usage))
            return 2
        if known and value == int(value) and 1 <= value <= 100:
            own.pop(name, None)       # the setting holds it; the file's entry goes
            to_setting = "%d" % int(value)
        else:
            own[name] = value
            if known:
                to_setting = "0"
    if to_setting is not None:
        import contextlib
        import io
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                result = gt_settings.set_value(key, to_setting)
        except Exception:                                    # noqa: BLE001
            result = 1
        if result != 0:
            print("could not save the setting %s" % key)
            return 1
    path = thresholds_path()
    temp = "%s.%d.tmp" % (path, os.getpid())
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(temp, "w", encoding="utf-8") as handle:
            json.dump(own, handle, indent=2, sort_keys=True)
            handle.write("\n")
        os.replace(temp, path)                               # all-or-nothing
    except OSError as error:
        try:
            os.remove(temp)
        except OSError:
            pass
        print("could not write %s: %s" % (path, error))
        return 1
    current = thresholds()
    print("  ".join("%s %s" % (label, current[i]) for i, label in enumerate(THRESHOLD_NAMES)))
    return 0


def shows(where):
    mode = setting("usage_meter", "both")
    return mode == "both" or mode == where


def dig(blob, *path, default=None):
    node = blob
    for key in path:
        if not isinstance(node, dict) or key not in node:
            return default
        node = node[key]
    return node


def wrap(text, width=68):
    out, line = [], ""
    for word in text.split():
        if len(line) + len(word) + 1 > width:
            out.append(line); line = word
        else:
            line = (line + " " + word).strip()
    if line:
        out.append(line)
    return out


def record(blob):
    """Append one reading. Never raises: a logging failure must not cost a render."""
    try:
        os.makedirs(BASE, exist_ok=True)
        now = time.time()
        if os.path.exists(LEDGER) and now - os.path.getmtime(LEDGER) < SAMPLE_SECONDS:
            return
        limits = dig(blob, "rate_limits", default={}) or {}
        usage = dig(blob, "context_window", "current_usage", default={}) or {}
        ctx_tokens, _ = _context_tokens(blob)
        row = {
            "ts": int(now),
            "five_hour": dig(limits, "five_hour", "used_percentage"),
            "five_hour_resets": dig(limits, "five_hour", "resets_at"),
            "seven_day": dig(limits, "seven_day", "used_percentage"),
            "seven_day_resets": dig(limits, "seven_day", "resets_at"),
            "spend": dig(limits, "spend_limit", "used_percentage"),
            "ctx_pct": dig(blob, "context_window", "used_percentage"),
            "ctx_full_pct": context_full_pct(blob),
            "ctx_tokens": int(ctx_tokens) if ctx_tokens is not None else None,
            "cache_write": usage.get("cache_creation_input_tokens"),
            "cache_read": usage.get("cache_read_input_tokens"),
            "cost_usd": dig(blob, "cost", "total_cost_usd"),
            "session": (dig(blob, "session_id", default="") or "")[:8],
            "account": active_account(),
        }
        if all(row[k] is None for k in ("five_hour", "seven_day", "spend", "cache_write")):
            return
        before = _session_before(row)     # this session's reading BEFORE this one: read before the append
        with open(LEDGER, "a") as fh:
            fh.write(json.dumps(row) + "\n")
        latest = dict(carried(row, now, before))
        current = thresholds()        # today's numbers, also for a carried row
        latest["alert_at"] = {name: current[i] for i, name in enumerate(THRESHOLD_NAMES)}
        write_latest(latest)
    except Exception:                                        # noqa: BLE001
        pass


def carried(row, now, before=None):
    """A copy of `row` for latest.json in which each plan figure (five_hour, seven_day, spend) that
    is None is taken from the previous latest.json, so a session whose blob has no rate_limits does
    not replace a good weekly figure with null. A carried five_hour / seven_day comes with its resets
    time and is kept even once that time is at or before `now` (owner rule: weekly usage must always
    show something); the resets time is what tells a reader the figure is stale, so every reader must
    compare it with the clock before treating the figure as current or alerting on it. `ts` stays
    honest: when the new row has no plan figure of its own and at least one is carried, `ts` is the
    previous row's, because every reader shows it as the age of the allowance. The ledger line is
    never carried. Never raises: on any trouble the row is returned as read.

    Several sessions write the same latest.json, and an idle one still holds an older figure. The rule
    is FRESHNESS (a figure can fall inside one window: seen live, 66% to 19%), for five_hour and for
    seven_day, each on its own: a session's figure is NEW when it differs from that same session's
    previous reading of it (the ledger's tail), when that reading was of another window, or when the
    session has no previous reading; a new figure wins, higher or lower. A repeated figure is old:
    when both rows have a figure and both resets times can be read and differ by at most 300 seconds,
    the previous latest.json figure and its resets time are kept, higher or lower. `spend` has no
    window and always follows the new row. Nothing is ever taken from a row of another account (a
    row without `account` counts as 'claude').

    `before` is _session_before(row) taken BEFORE the row was appended to the ledger (record() does
    that). Without it the ledger is read here, and a newest line of this session with the row's own
    `ts` is taken to be the row itself and skipped."""
    try:
        prev = latest_row()
        if not isinstance(prev, dict):
            return row
        if (row.get("account") or "claude") != (prev.get("account") or "claude"):
            return row                                   # another account's figures are never used
        figures = (("five_hour", "five_hour_resets"), ("seven_day", "seven_day_resets"), ("spend", None))
        if before is None:
            before = _session_before(row, skip_self=True)
        if not isinstance(before, dict):
            before = {}
        own = any(row.get(key) is not None for key, _ in figures)
        out = dict(row)
        got = False
        for key, resets in figures:
            if out.get(key) is not None:
                if resets is None:
                    continue                             # spend: no window, the new row stands
                new_fig, old_fig = _num(out.get(key)), _num(prev.get(key))
                new_at, old_at = _resets_seconds(out.get(resets)), _resets_seconds(prev.get(resets))
                if (new_fig is not None and old_fig is not None and new_at is not None
                        and old_at is not None and abs(new_at - old_at) <= SAME_WINDOW_SECONDS
                        and old_fig > new_fig
                        and not _new_reading(out, key, resets, before)):
                    out[key] = prev.get(key)             # same window, no new reading of this session: the higher stands
                    out[resets] = prev.get(resets)
                continue
            value = prev.get(key)
            if value is None:
                continue
            if resets is not None:
                out[resets] = prev.get(resets)   # kept even when passed: it marks the figure stale
            out[key] = value
            got = True
        if got and not own and prev.get("ts") is not None:
            out["ts"] = prev.get("ts")
        return out
    except Exception:                                        # noqa: BLE001
        return row


SAME_WINDOW_SECONDS = 300                   # two resets times this close are the same allowance window


def _new_reading(row, key, resets, before):
    """True when this session has an earlier reading of `key` in the same window and the row's figure
    differs from it: a real change (a drop included) that outranks a higher latest.json figure. A first
    reading, a repeated reading, or an earlier reading of another window is not new, so the higher
    figure of the two stands. Never raises."""
    try:
        old = before.get(key) if isinstance(before, dict) else None
        if not old:
            return False
        old_fig, new_fig = _num(old[0]), _num(row.get(key))
        old_at, new_at = _resets_seconds(old[1]), _resets_seconds(row.get(resets))
        if old_fig is None or new_fig is None or old_at is None or new_at is None:
            return False
        if abs(new_at - old_at) > SAME_WINDOW_SECONDS:
            return False
        return old_fig != new_fig
    except Exception:                                        # noqa: BLE001
        return False
WINDOW_FIGURES = (("five_hour", "five_hour_resets"), ("seven_day", "seven_day_resets"))


def _session_before(row, skip_self=False):
    """-> {figure: (value, resets time)}: for five_hour and seven_day, the newest reading of it that the
    row's own session (and account) wrote to the ledger's tail; a figure the session never read is left
    out. Call it BEFORE the row is appended. With skip_self, the newest line of that session is skipped
    when it carries the row's own `ts` (it is the row itself, already appended). Never raises."""
    out = {}
    try:
        session = row.get("session") or ""
        account = row.get("account") or "claude"
        skipped = not skip_self
        for old in reversed(readings()):
            if not isinstance(old, dict):
                continue
            if (old.get("session") or "") != session or (old.get("account") or "claude") != account:
                continue
            if not skipped:
                skipped = True
                if old.get("ts") == row.get("ts"):
                    continue
            for key, resets in WINDOW_FIGURES:
                if key not in out and old.get(key) is not None:
                    out[key] = (old.get(key), old.get(resets))
            if len(out) == len(WINDOW_FIGURES):
                break
    except Exception:                                        # noqa: BLE001
        pass
    return out


def _fresh(row, key, resets, before):
    """True when the row's figure `key` is NEW: its session has no previous reading of it, the previous
    reading differs, or it was of another allowance window. False for a repeated figure. Never raises."""
    try:
        had = before.get(key)
        if not had:
            return True
        new_fig, old_fig = _num(row.get(key)), _num(had[0])
        if new_fig is None or old_fig is None:
            return True
        if abs(new_fig - old_fig) > 1e-9:
            return True
        new_at, old_at = _resets_seconds(row.get(resets)), _resets_seconds(had[1])
        if new_at is not None and old_at is not None and abs(new_at - old_at) > SAME_WINDOW_SECONDS:
            return True
        return False
    except Exception:                                        # noqa: BLE001
        return True


def _resets_seconds(v):
    """A resets time as seconds since the epoch: a number, or text `_num` or `_utc` can read; else None."""
    n = _num(v)
    if n is not None:
        return n
    at = _utc(v)
    return at.timestamp() if at is not None else None


def write_latest(row):
    """The newest reading, whole, to latest.json (atomic replace). The pane footer, the allowance
    note, the session-start line and `--now` read this instead of scanning the ever-growing ledger.
    Never raises: a failure here must cost neither the ledger line nor the render."""
    tmp = LATEST + ".%d.tmp" % os.getpid()
    try:
        with open(tmp, "w") as fh:
            fh.write(json.dumps(row) + "\n")
        os.replace(tmp, LATEST)
    except Exception:                                        # noqa: BLE001
        try:
            os.remove(tmp)
        except OSError:
            pass


def latest_row():
    """The row in latest.json, or None when it is missing, unreadable or has no plan figure."""
    try:
        with open(LATEST) as fh:
            row = json.load(fh)
    except Exception:                                        # noqa: BLE001
        return None
    if isinstance(row, dict) and any(row.get(k) is not None for k in ("five_hour", "seven_day", "spend")):
        return row
    return None


def _real(v):
    """`v` when it is a finite number of a believable size (never a bool or a string), else None."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return v if -1e12 < v < 1e12 else None              # also rejects NaN and infinity


def _context_tokens(blob):
    """-> (the used count, the window size) as real numbers, or (None, None).

    The used count is `context_window.total_input_tokens`, or the sum of the current usage's input,
    cache creation and cache read tokens when that field is absent. The window size is
    `context_window.context_window_size`."""
    win = dig(blob, "context_window", default={}) or {}
    count = _real(win.get("total_input_tokens"))
    if count is None:
        usage = win.get("current_usage") if isinstance(win.get("current_usage"), dict) else {}
        count = _real(sum(_real(usage.get(k)) or 0 for k in (
            "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")))
    return count, _real(win.get("context_window_size"))


def context_full_pct(blob):
    """The context used as a share of the model's FULL window, or None when it cannot be worked out.

    `context_window.used_percentage` is a share of the auto-compact window, so it reads too high."""
    count, size = _context_tokens(blob)
    if count is None or size is None or count <= 0 or size <= 0:
        return None
    return count * 100.0 / size


def meter_points(meter):
    """[yellow, red] percentages of one meter ("context", "five_hour", "weekly") from the gt settings meter_<m>_yellow
    and meter_<m>_red; the defaults (21 and 25 for context, 50 and 70 for the others) when the pair is not two whole
    numbers from 1 to 100 with yellow below red. These are the only limits any meter is coloured by (owner 2026-12-28)."""
    pair = []
    for end in ("yellow", "red"):
        raw = setting("meter_%s_%s" % (meter, end), None)
        if isinstance(raw, str) and raw.isascii() and raw.isdigit():
            raw = int(raw)
        pair.append(raw if type(raw) is int and 1 <= raw <= 100 else None)
    if None not in pair and pair[0] < pair[1]:
        return pair
    return [21, 25] if meter == "context" else [50, 70]


def meter_coloured(text, pct, meter):
    """`text` in yellow or red when pct has reached that meter's point, else unchanged."""
    yellow, red = meter_points(meter)
    if round(pct) >= red:
        return "\x1b[31m" + text + "\x1b[0m"
    if round(pct) >= yellow:
        return "\x1b[33m" + text + "\x1b[0m"
    return text


def context_segment(blob):
    """`CONTEXT 31% ███░░░░░░░` in green, yellow or red ("cut now"). The percentage is the context used
    against the model's FULL window when that can be worked out (the auto-compact share reads too high), and
    the auto-compact share otherwise. "" without a usable context figure."""
    pct = context_full_pct(blob)
    if pct is None:
        pct = _real(dig(blob, "context_window", "used_percentage"))
        if pct is None:
            return ""
    low, high = meter_points("context")
    yellow, red = round(pct) >= low, round(pct) >= high
    filled = max(0, min(10, int(round(pct / 10.0))))
    full, empty = "\u2588", "\u2591"
    try:
        (full + empty).encode(getattr(sys.stdout, "encoding", None) or "utf-8")
    except (UnicodeError, LookupError):
        full, empty = "#", "-"
    text = "CONTEXT %.0f%% %s" % (pct, full * filled + empty * (10 - filled))
    if red:
        text += " cut now"
    color = "\x1b[31m" if red else "\x1b[33m" if yellow else "\x1b[32m"
    return color + text + "\x1b[0m"


def status_line(blob):
    """The whole status-line output: the context segment first, then line() without its context item."""
    if not shows("status"):
        return ""
    segment = context_segment(blob)
    rest = line(blob, show_context=not segment)
    return " | ".join(p for p in (segment, rest) if p)


def line(blob, show_context=True):
    """The allowance text, then (0.1.11) the farm segment -- USUALLY NOTHING. status_line() puts the
    context segment in front and passes show_context=False so context is not said twice."""
    if not shows("status"):
        return ""
    alert = allowance_line(blob)
    # The accounts follow the allowance's own visibility: with its alert, or always at `usage_alert always`. The alert
    # is this session's own account (weekly, context, cache), so the line adds only the other accounts.
    accounts = accounts_segment(blob) if alert or setting("usage_alert", "normal") == "always" else ""
    if not show_context:                              # after the visibility test: a context-only alert still counts
        alert = allowance_line(blob, show_context=False)
    if alert.startswith("usage:"):                    # the head names the account that runs this session
        alert = ABBR[active_account()] + "-" + alert
    parts = [p for p in (alert, accounts, farm_segment()) if p]
    return " | ".join(parts)


# -- the farm segment (0.23.0): three groups by KIND, over a window ---------------------------------
#
# local  (up/total engines, jobs done)   open  (hosted open-source models, any provider: cost)
# other  (hosted, not open-source -- Gemini and the like, any third source: cost)
# Per-provider and per-engine detail is in `--now` and the console's Farming page, never on the bar.
#
# What the bar reads is ONE small file, gt's usage-glance.json (never a ledger): the engine check writes its
# `local` block (up, total, as-of) and its `days` buckets (jobs and estimated dollars per UTC day and kind).
# The WINDOW is the last 7 days, or everything since a RESET. A reset is a marker in a small file of its own
# (farm-window.json beside the readings): display only. It never deletes a ledger or a reading and never
# touches a monthly budget cap (farm_budgets still refuses sends exactly as before); the figures simply count
# from that moment. The marker keeps the reset day's bucket as it stood, so the part of that day before the
# reset is left out too.
WINDOW_DAYS = 7
GROUPS = ("local", "open", "other")
LOCAL_STALE_HOURS = 2.0                     # a local up/total older than this is shown with a "?"
RETAIN_DAYS = 62                            # how many days of buckets the engine check keeps
RESET = os.path.join(BASE, "farm-window.json")
ISO = "%Y-%m-%dT%H:%M:%SZ"
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


def _utc(ts):
    try:
        return datetime.datetime.strptime(ts, ISO).replace(tzinfo=datetime.timezone.utc)
    except (TypeError, ValueError):
        return None


def _num(v):
    if isinstance(v, bool):
        return None
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    return n if n == n and abs(n) != float("inf") else None


def _count(v):
    n = _num(v)
    return int(n) if n is not None and n >= 0 else 0


def _read_json(path):
    """A JSON object from `path`, or {} for a missing, unreadable, bad or non-object file."""
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:                                        # noqa: BLE001
        return {}
    return data if isinstance(data, dict) else {}


def _fold(bucket):
    """-> {kind: {"usd", "jobs"}} for one day's bucket. A kind the bar does not know merges into `other`:
    the bar has three entries at most."""
    out = {k: {"usd": 0.0, "jobs": 0} for k in GROUPS}
    if not isinstance(bucket, dict):
        return out
    for kind, v in bucket.items():
        if not isinstance(v, dict):
            continue
        into = out[kind] if kind in ("local", "open") else out["other"]
        into["usd"] += max(_num(v.get("usd")) or 0.0, 0.0)
        into["jobs"] += _count(v.get("jobs"))
    return out


def read_reset(now=None):
    """-> (reset time, the reset day's bucket as it stood) or (None, None). Read defensively: a missing file,
    bad JSON, a time that is not a UTC stamp or lies more than a day ahead is no reset at all."""
    data = _read_json(RESET)
    at = _utc(data.get("reset_at"))
    now = now or datetime.datetime.now(datetime.timezone.utc)
    if at is None or at > now + datetime.timedelta(days=1):
        return None, None
    base = data.get("base") if isinstance(data.get("base"), dict) else {}
    kinds = base.get("kinds") if base.get("day") == at.strftime("%Y-%m-%d") else None
    return at, _fold(kinds)


def window(now=None):
    """-> {"label", "since", "base"}: the words for the detail views, the instant the figures count from
    (None for a plain 7-day window) and the reset day's starting bucket."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    at, base = read_reset(now)
    if at is None:
        return {"label": "last %d days" % WINDOW_DAYS, "since": None, "base": None}
    return {"label": "since reset " + at.astimezone().strftime("%Y-%m-%d"), "since": at, "base": base}


def group_totals(days, win, now=None):
    """-> {kind: {"usd", "jobs"}} over the window, from the engine check's per-day buckets."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    out = {k: {"usd": 0.0, "jobs": 0} for k in GROUPS}
    if not isinstance(days, dict):
        return out
    if win["since"] is not None:
        first = win["since"].strftime("%Y-%m-%d")
    else:
        first = (now - datetime.timedelta(days=WINDOW_DAYS - 1)).strftime("%Y-%m-%d")
    for day, bucket in days.items():
        if not isinstance(day, str) or not _DAY.fullmatch(day) or day < first:
            continue
        got = _fold(bucket)
        for kind in GROUPS:
            usd, jobs = got[kind]["usd"], got[kind]["jobs"]
            if day == first and win["base"] is not None:
                usd, jobs = usd - win["base"][kind]["usd"], jobs - win["base"][kind]["jobs"]
            out[kind]["usd"] += max(usd, 0.0)
            out[kind]["jobs"] += max(jobs, 0)
    return out


def _clip(n):
    return "%d" % n if n < 100000 else "99999+"


def _usd(v):
    return "~$%.2f" % v if v < 10000 else "~$9999+"


ABBR = {"claude": "cl", "google": "ggl", "openai": "oai", "openrouter": "or"}   # the four accounts, short on the bar
PREPAID = ("openrouter",)                           # topped up in advance: show the dollars available (an estimate
                                                  # from the cap and the ledger until the broker reads the real balance)
ACTIVE_ENV = "GT_ACTIVE_ACCOUNT"                  # which account runs this session; absent means claude


def _short(v):
    """A dollar figure as short as it reads: $0, $0.02, $18.76, $240."""
    if v <= 0:
        return "$0"
    return "$%.2f" % v if v < 100 else "$%d" % round(v)


def active_account():
    """The account that runs this session: GT_ACTIVE_ACCOUNT (claude, google, openai, openrouter), else claude."""
    v = os.environ.get(ACTIVE_ENV, "").strip().lower()
    return v if v in ABBR else "claude"


def _account_rows(data, now):
    """-> [(abbr, cap or None, spent, provider)] for the hosted accounts (providers) of this month's glance file,
    sorted. An account is the glance file's `provider`: the table's own column, never the model's name or its URL,
    so one model reached through two accounts is two entries. A row of another month, or a malformed one, is skipped."""
    if not isinstance(data, dict) or data.get("month") != now.strftime("%Y-%m"):
        return []
    provs = data.get("providers") if isinstance(data.get("providers"), dict) else {}
    out = []
    for name in sorted(provs):
        row = provs[name] if isinstance(provs[name], dict) else {}
        cap, spent = _num(row.get("budget_usd")), _num(row.get("month_usd"))
        if spent is None or spent < 0:
            continue
        out.append((ABBR.get(name, str(name)[:4]), cap if cap and cap > 0 else None, spent, name))
    return out


def accounts_segment(blob=None, now=None, active=None):
    """The OTHER accounts, short, joined by ` | `: `ggl 30% | oai $0 | or $18.76`. The account that runs the
    session is the line's own head (`cl-usage: weekly .. context .. cache ..`), so it is left out here. A hosted
    account with a monthly budget (`farm_budgets provider:NAME=dollars`) shows the share used, like the weekly figure
    (higher is worse); a prepaid one (OpenRouter) shows the dollars still available; with no budget, what it has
    cost this month. The dollar figures are estimates from the farm
    ledger, never a provider's own balance. claude, when it is not the active account, shows its last weekly
    reading. `usage_external off` hides the hosted ones."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    active = active or active_account()
    bits = []
    if active != "claude":
        row = _read_json(LATEST)
        seven = _num(row.get("seven_day")) if isinstance(row, dict) else None
        if seven is not None:
            bits.append("%s weekly %.0f%%" % (ABBR["claude"], seven))
    if setting("usage_external", "auto") != "off":
        for ab, cap, spent, name in _account_rows(_read_json(GLANCE), now):
            if name == active:
                continue
            if cap and name in PREPAID:                  # prepaid credit: the money still available, not a share used
                bits.append("%s %s" % (ab, _short(max(cap - spent, 0.0))))
            else:
                bits.append("%s %.0f%%" % (ab, min(spent / cap * 100, 999)) if cap else "%s %s" % (ab, _short(spent)))
    return " | ".join(bits)


def farm_segment(now=None):
    """The farm segment of the status line, or "": `farm: local 2/3 up, 14 jobs; open ~$0.42; other ~$1.10`.
    Three groups at most, by kind. Local shows engines up of total (a "?" when the check is older than two
    hours) and jobs done in the window; a hosted group shows its estimated cost and is hidden while it has no
    jobs. Reads ONLY the glance file and the reset marker. `usage_external off` hides all of it."""
    if setting("usage_external", "auto") == "off":
        return ""
    data = _read_json(GLANCE)
    if not data:
        return ""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    totals = group_totals(data.get("days"), window(now), now)
    bits = []
    loc = data.get("local") if isinstance(data.get("local"), dict) else {}
    total = _count(loc.get("total"))
    if total >= 1:
        up = min(_count(loc.get("up")), total)
        seen = _num(loc.get("at"))
        stale = seen is None or now.timestamp() - seen > LOCAL_STALE_HOURS * 3600
        text = "local %d/%d up%s" % (up, total, "?" if stale else "")
        if totals["local"]["jobs"]:
            text += ", %s job%s" % (_clip(totals["local"]["jobs"]), "" if totals["local"]["jobs"] == 1 else "s")
        bits.append(text)
    if not _account_rows(data, now):                 # the accounts segment carries the cost when it has rows
        for kind in ("open", "other"):
            if totals[kind]["jobs"]:
                bits.append("%s %s" % (kind, _usd(totals[kind]["usd"])))
    return "farm: " + "; ".join(bits) if bits else ""


def reset(now=None, clear=False):
    """`gt_usage.py --reset`: from now on the farm figures count from this moment (`--reset clear` goes back to the
    last 7 days). Display only: it writes one small marker and nothing else -- no ledger, no reading and no
    budget cap is touched. -> exit code."""
    if clear:
        try:
            os.remove(RESET)
        except FileNotFoundError:
            pass
        except OSError as exc:
            print("could not remove the reset marker (%s)" % exc.__class__.__name__)
            return 1
        print("farm figures: back to the last %d days" % WINDOW_DAYS)
        return 0
    now = now or datetime.datetime.now(datetime.timezone.utc)
    day = now.strftime("%Y-%m-%d")
    days = _read_json(GLANCE).get("days")
    bucket = days.get(day) if isinstance(days, dict) else None
    marker = {"v": 1, "reset_at": now.strftime(ISO), "base": {"day": day, "kinds": _fold(bucket)}}
    tmp = RESET + ".%d.tmp" % os.getpid()
    try:
        os.makedirs(BASE, exist_ok=True)
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(marker, fh, sort_keys=True)
            fh.write("\n")
        os.replace(tmp, RESET)
    except OSError as exc:
        try:
            os.remove(tmp)
        except OSError:
            pass
        print("could not write the reset marker (%s); nothing changed" % exc.__class__.__name__)
        return 1
    print("farm figures now count from %s (display only: no ledger and no budget cap was touched)"
          % now.astimezone().strftime("%Y-%m-%d %H:%M"))
    return 0


def allowance_line(blob, show_context=True):
    """The plan-allowance text, "" while every number is under its threshold."""
    loud_5h, loud_7d, loud_spend, loud_ctx = thresholds()
    five = dig(blob, "rate_limits", "five_hour", "used_percentage")
    seven = dig(blob, "rate_limits", "seven_day", "used_percentage")
    spend = dig(blob, "rate_limits", "spend_limit", "used_percentage")
    ctx = dig(blob, "context_window", "used_percentage")
    if ((five or 0) < loud_5h and (seven or 0) < loud_7d
            and (spend or 0) < loud_spend and (ctx or 0) < loud_ctx):
        return ""
    always = setting("usage_alert", "normal") == "always"
    bits = []
    if five is not None:
        bits.append(meter_coloured("5-hour %.0f%%" % five, five, "five_hour"))
    if seven is not None:
        bits.append(meter_coloured("weekly %.0f%%" % seven, seven, "weekly"))
    if spend is not None:
        bits.append("monthly %.0f%%" % spend)
    ctx_full = context_full_pct(blob)                 # the full window's share, when it can be worked out
    ctx_shown = ctx_full if ctx_full is not None else ctx
    if ctx_shown is not None and show_context:
        bits.append(meter_coloured("context %.0f%%" % ctx_shown, ctx_shown, "context"))
    hit = dig(blob, "prompt_cache", "hit_ratio")
    if always and hit is not None:
        # Only in `always` mode: someone watching the meter continuously is the one
        # person for whom the cache hit ratio is worth the width.
        bits.append("cache %.0f%%" % (hit * 100))
    tail = "  (cutting now is cheap; after the cache dies it is not)" \
        if (ctx or 0) >= CONTEXT_HINT_AT else ""
    if not bits:
        return "" if show_context else tail.strip()      # the advice outlives the context item
    return "usage: " + " · ".join(bits) + tail


def readings():
    """The ledger's rows -- its tail only (TAIL_BYTES): it grows without bound, and every reader
    wants recent rows."""
    if not os.path.exists(LEDGER):
        return []
    out = []
    with open(LEDGER, "rb") as fh:
        try:
            fh.seek(-TAIL_BYTES, os.SEEK_END)
            fh.readline()                                    # drop the partial first line
        except OSError:
            fh.seek(0)
        for text in fh.read().decode("utf-8", "replace").splitlines():
            try:
                out.append(json.loads(text))
            except ValueError:
                continue
    return out


def newest(rows):
    for row in reversed(rows):
        if any(row.get(k) is not None for k in ("five_hour", "seven_day", "spend")):
            return row
    return None


def farm_glance(days=7, tail_bytes=None, since_ts=None):
    """gt_savings.farm_glance from beside this file or the hooks dir, or None. Imported only
    here, never on the status-line path: a render must not pay for it."""
    try:
        import gt_savings                                    # noqa: E402
        return gt_savings.farm_glance(days, tail_bytes=tail_bytes, since_ts=since_ts)
    except Exception:                                        # noqa: BLE001
        return None


def farm_section(days=WINDOW_DAYS):
    """-> the `--now` lines for work gt-farm kept off Claude (0.1.10), or [] when there is none: the detail
    behind the status bar's three groups -- the window in words, the totals, then each engine with its provider.
    Counts from the reset moment when there is one (0.23.0). Tokens only: they are never turned into a percent
    of an allowance (the rule below)."""
    win = window()
    since_ts = win["since"].strftime(ISO) if win["since"] else None
    g = farm_glance(RETAIN_DAYS if since_ts else days, since_ts=since_ts)
    if not g:
        return []
    out = ["", "== work kept off Claude (gt-farm, %s)" % win["label"],
           "   %d packet%s, %s tokens, %s on your own engines%s"
           % (g["packets"], "" if g["packets"] == 1 else "s", "{:,}".format(g["tokens"]),
              "-" if g["local_share"] is None else "%.0f%%" % (100 * g["local_share"]),
              "" if not g["estimated"] else " (%d estimated)" % g["estimated"]),
           "   as Claude work: about %s token-equivalents (estimated)" % "{:,}".format(g["farm_eq"])]
    if g["usd_avoided"] is not None:
        out.append("   cost avoided at the reference rates: $%.4f (estimated)" % g["usd_avoided"])
    for e in (g.get("engines") or [])[:8]:
        who = "%s (%s)" % (e["service"][:20], e["provider"][:10] if e["provider"] else "none")
        out.append("   %-34s %-10s %s" % (
            who, "%d packet%s" % (e["packets"], "" if e["packets"] == 1 else "s"),
            "local" if e["local"] else "$%.4f spent (est.)" % e["usd_spent"]))
    out.append("   count afresh: gt_usage.py --reset (display only)")
    out.append("   the breakdown: /gt-usage:gt-usage-savings")
    return out


# -- where output went, by model and by context carried (0.1.10) -----------------------------
CONTEXT_CACHE = os.path.join(BASE, "context-bands.json")
CONTEXT_BANDS = ((32000, "<32k"), (128000, "32-128k"), (400000, "128-400k"), (None, ">400k"))


def context_band(ctx):
    for top, label in CONTEXT_BANDS:
        if top is None or ctx < top:
            return label
    return CONTEXT_BANDS[-1][1]


def context_bands(days=7, root=None, now_ts=None):
    """-> output tokens by model and by context band, from local transcripts.

    Each assistant reply's `usage` gives what it wrote (output_tokens) and what it carried:
    input + cache_read + cache_creation, the whole context sent with it. Claude Code writes one
    line per content block, each repeating the reply's usage, so a reply is counted once (by
    message id, its largest output figure). Lines are streamed and pre-filtered as bytes; a file
    or line that cannot be read or parsed is skipped and counted, never fatal."""
    root = root or os.path.join(os.path.expanduser("~"), ".claude", "projects")
    now_ts = time.time() if now_ts is None else now_ts
    cutoff = now_ts - days * 86400.0
    cut_iso = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(cutoff))
    replies, files, skipped = {}, 0, 0
    for dirpath, _dirs, names in os.walk(root):
        for name in names:
            if not name.endswith(".jsonl"):
                continue
            path = os.path.join(dirpath, name)
            try:
                if os.stat(path).st_mtime < cutoff:
                    continue
                fh = open(path, "rb")
            except OSError:
                skipped += 1
                continue
            files += 1
            try:
                with fh:
                    for raw in fh:
                        if b'"output_tokens"' not in raw or b'"assistant"' not in raw:
                            continue
                        try:
                            d = json.loads(raw)
                        except ValueError:
                            skipped += 1
                            continue
                        if not isinstance(d, dict) or d.get("type") != "assistant":
                            continue
                        ts = d.get("timestamp")
                        if isinstance(ts, str) and ts[:19] < cut_iso:
                            continue
                        m = d.get("message")
                        u = m.get("usage") if isinstance(m, dict) else None
                        model = (m.get("model") if isinstance(m, dict) else None) or "?"
                        if not isinstance(u, dict) or model == "<synthetic>":
                            continue
                        try:
                            ctx = sum(int(u.get(k) or 0) for k in (
                                "input_tokens", "cache_read_input_tokens",
                                "cache_creation_input_tokens"))
                            out = int(u.get("output_tokens") or 0)
                        except (TypeError, ValueError):
                            skipped += 1
                            continue
                        key = m.get("id") or d.get("requestId") or d.get("uuid") or (path, len(replies))
                        prev = replies.get(key)
                        if prev is None or out > prev[2]:
                            replies[key] = (model, ctx, out)
            except OSError:
                skipped += 1
    by_model, by_band = {}, {label: 0 for _top, label in CONTEXT_BANDS}
    for model, ctx, out in replies.values():
        by_model[model] = by_model.get(model, 0) + out
        by_band[context_band(ctx)] += out
    return {"ts": int(now_ts), "days": days, "replies": len(replies), "files": files,
            "skipped": skipped, "output": sum(by_model.values()), "by_model": by_model,
            "by_band": by_band}


def _share(part, whole):
    return "-" if not whole else "%.0f%%" % (100.0 * part / whole)


def context_section(r):
    """-> the lines for a context_bands() result."""
    out = ["== where output went (%d days, measured from local transcripts)" % r["days"]]
    if not r["output"]:
        out.append("   no assistant replies with usage in the window")
        return out
    out.append("   %s replies, %s output tokens%s"
               % ("{:,}".format(r["replies"]), "{:,}".format(r["output"]),
                  "" if not r["skipped"] else " (%d unreadable skipped)" % r["skipped"]))
    models = sorted(r["by_model"].items(), key=lambda kv: -kv[1])
    out.append("   by model")
    for model, n in models[:6]:
        out.append("      %-28s %5s" % (model[:28], _share(n, r["output"])))
    if len(models) > 6:
        out.append("      %-28s %5s" % ("(%d others)" % (len(models) - 6),
                                         _share(sum(n for _m, n in models[6:]), r["output"])))
    out.append("   by context carried (input + cache read + cache write per reply)")
    for _top, label in CONTEXT_BANDS:
        out.append("      %-28s %5s" % (label, _share(r["by_band"].get(label, 0), r["output"])))
    return out


CONTEXT_CACHE_HOURS = 24.0


def save_context(r):
    try:
        os.makedirs(BASE, exist_ok=True)
        tmp = CONTEXT_CACHE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(r, fh)
        os.replace(tmp, CONTEXT_CACHE)
    except OSError:
        pass


def context_report(days=7):
    r = context_bands(days)
    for text in context_section(r):
        print(text)
    save_context(r)
    return 0


def cached_context_section(days=7):
    """-> the `--now` lines: the last 7-day result when it is under a day old (one small file),
    else a fresh scan (measured 1.7 s over 750 MB of transcripts), cached for the next run.
    Any failure is one pointer line, never an error in the readout."""
    try:
        with open(CONTEXT_CACHE, encoding="utf-8") as fh:
            r = json.load(fh)
        if (not isinstance(r, dict) or r.get("days") != days
                or time.time() - r.get("ts", 0) > CONTEXT_CACHE_HOURS * 3600):
            r = None
    except (OSError, ValueError, TypeError):
        r = None
    try:
        if r is None:
            r = context_bands(days)
            save_context(r)
        lines = context_section(r)
    except Exception:                                        # noqa: BLE001
        return ["", "== where output went: gt_usage.py --context %d measures it" % days]
    age_h = (time.time() - r.get("ts", 0)) / 3600.0
    if age_h >= 1:
        lines[0] = lines[0][:-1] + ", %.0fh ago)" % age_h
    return [""] + lines


def now():
    rows = readings()
    latest = latest_row() or newest(rows)
    print("== Claude usage")
    if not latest:
        print("   no readings yet. One is recorded a minute while a session runs;")
        print("   this fills in on its own.")
    else:
        age_m = (time.time() - latest.get("ts", 0)) / 60.0
        when = ("just now" if age_m < 2 else
                "%.0f minutes ago" % age_m if age_m < 180 else
                "%.1f hours ago -- stale" % (age_m / 60.0))
        for label, key, reset in (("5-hour allowance", "five_hour", "five_hour_resets"),
                                  ("weekly allowance", "seven_day", "seven_day_resets"),
                                  ("monthly spend", "spend", None)):
            value = latest.get(key)
            if value is None:
                print("   %-18s not reported on this plan" % label)
                continue
            filled = int(round(value / 5.0))
            text = "   %-18s %5.1f%%  [%s]" % (label, value, "#" * filled + "." * (20 - filled))
            if reset and latest.get(reset):
                hours = (latest[reset] - time.time()) / 3600.0
                if hours > 0:
                    text += "  resets in %.0fh" % hours
            print(text)
        print("   measured           %s" % when)

    day = [r for r in rows if r.get("ts", 0) > time.time() - 86400
           and r.get("seven_day") is not None]
    if len(day) >= 2:
        print()
        print("== last 24 hours")
        print("   weekly allowance   %.1f%% -> %.1f%%  (%d readings)"
              % (day[0]["seven_day"], day[-1]["seven_day"], len(day)))

    for text in farm_section():
        print(text)

    for text in cached_context_section():
        print(text)

    print()
    print("== what you can do about it")
    for title, detail in ACTIONS:
        print("   %s" % title)
        for chunk in wrap(detail):
            print("      %s" % chunk)

    print()
    print("== showing and hiding this")
    print("   /gt:gt-settings usage_meter off       stop displaying it (still records)")
    print("   /gt:gt-settings usage_meter status    the status line only")
    print("   /gt:gt-settings usage_meter login     the session-start line only")
    print("   /gt:gt-settings usage_alert late      speak only very near a ceiling")
    print("   /gt:gt-settings usage_alert always    keep it on screen all the time")
    print("   /gt:gt-settings explain usage_alert   what each level means")

    print()
    for chunk in wrap("Worth knowing before acting on any of this: cache writes count "
                      "toward API rate limits and cache reads do not, but whether either "
                      "touches a subscription allowance is undocumented. Saving these "
                      "tokens is real; needing to save them is not established."):
        print("   " + chunk)
    return 0


def switch(argv):
    value = "off" if argv[0] == "--off" else "both"
    target = argv[1] if len(argv) > 1 else "all"
    if argv[0] == "--on" and target in ("status", "login"):
        value = target
    elif argv[0] == "--off" and target in ("status", "login"):
        value = "login" if target == "status" else "status"
    elif target != "all":
        print("what to switch: all (default), status, login")
        return 2
    if gt_settings is None:
        print("gt_settings is not importable here, so nothing was changed.")
        print("Set it with:  /gt:gt-settings usage_meter %s" % value)
        return 1
    print("Set it with:  /gt:gt-settings usage_meter %s" % value)
    print("(this module keeps its settings in gt's registry, so `gt-settings show`")
    print(" lists them beside everything else rather than in a file of its own)")
    return 0


def statusline_command():
    """The command the entry runs: the installed copy, through the interpreter install.sh
    resolved on native Windows (where `python3` in Git Bash is the Microsoft Store stub)."""
    script = os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "hooks",
                          "gt_usage.py")
    py = "python3"
    if os.name == "nt":
        try:
            with open(os.path.join(os.path.expanduser("~"), ".claude", "golden-thread",
                                   "python"), encoding="utf-8") as fh:
                py = fh.readline().strip() or sys.executable
        except OSError:
            py = sys.executable
        py, script = py.replace("\\", "/"), script.replace("\\", "/")
    import shlex
    return " ".join(shlex.quote(x) for x in (py, script))


def setup_statusline(check=False):
    """Add {"statusLine": ...} to user settings when there is none. -> exit code.

    The status line is the user's display, so this never replaces one that exists and is
    never run without being asked (install.sh offers it at a terminal, on a yes)."""
    path = os.path.join(os.path.expanduser("~"), ".claude", "settings.json")
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError) as exc:
        print("settings.json is unreadable (%s); nothing changed" % exc.__class__.__name__)
        return 1
    if not isinstance(data, dict):
        print("settings.json is not a JSON object; nothing changed")
        return 1
    if data.get("statusLine"):
        print("a status line is already configured (yours); kept: %s"
              % json.dumps(data["statusLine"])[:160])
        return 0
    entry = {"type": "command", "command": statusline_command()}
    if check:
        print("would add to %s: \"statusLine\": %s" % (path, json.dumps(entry)))
        return 0
    data["statusLine"] = entry
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.exists(path):
        bdir = os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "backups")
        os.makedirs(bdir, exist_ok=True)
        with open(path, "rb") as a, open(os.path.join(
                bdir, "settings.json.%s.pre-statusline" % time.strftime("%Y%m%d_%H%M%S")),
                "wb") as b:
            b.write(a.read())
    tmp = path + ".gt-tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(data, indent=2) + "\n")
    os.replace(tmp, path)
    print("status line added: %s (restart Claude Code to see it)" % entry["command"])
    return 0


def main(argv):
    if argv and argv[0] == "--setup-statusline":
        return setup_statusline(check="--check" in argv[1:])
    if argv and argv[0] == "--now":
        return now()
    if argv and argv[0] in ("--reset", "reset"):
        return reset(clear=argv[1:2] == ["clear"])
    if argv and argv[0] == "--history":
        count = int(argv[1]) if len(argv) > 1 else 20
        for row in readings()[-count:]:
            print("%s  5h %-5s weekly %-5s context %-4s  written %-9s read %s"
                  % (time.strftime("%m-%d %H:%M", time.localtime(row["ts"])),
                     row.get("five_hour"), row.get("seven_day"), row.get("ctx_pct"),
                     row.get("cache_write"), row.get("cache_read")))
        return 0
    if argv and argv[0] in ("--context", "context"):
        try:
            days = int(argv[1]) if len(argv) > 1 else 7
        except ValueError:
            print("usage: gt_usage.py --context [DAYS]")
            return 2
        return context_report(max(days, 1))
    if argv and argv[0] in ("--off", "--on"):
        return switch(argv)
    if argv and argv[0] == "--set-threshold":
        return set_threshold(argv[1:])

    try:
        raw = sys.stdin.read()
        blob = json.loads(raw) if raw.strip() else {}
    except Exception:                                        # noqa: BLE001
        blob = {}
    record(blob)
    text = status_line(blob)
    if text:
        try:
            sys.stdout.write(text)
        except UnicodeEncodeError:                       # a narrow stdout: keep the line, replace what it lacks
            enc = sys.stdout.encoding or "ascii"
            sys.stdout.write(text.encode(enc, "replace").decode(enc))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Exception:                                        # noqa: BLE001
        sys.exit(0)                                          # a status line never fails loudly
