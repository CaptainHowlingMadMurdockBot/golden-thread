#!/usr/bin/env python3
"""gt_phone_alerts: the phone's one-line status for each console session and its alerts (gt 0.23.0, ADR-44 event feed).

The relay writes a state file for each paired phone; this module decides what that file says about each session and when
something is worth telling the phone. It is a pure function of what the relay already reads (no file, no network, no
clock of its own) so every rule here has a test.

Alerts (a fixed text each, never a word of the conversation):
  needs-you   a session waits for an approval or an answer
  failed      a session ended in a failure state
  finished    a session ended
  reply       a session went from running to idle: it replied
  stuck       a running session with no new activity for STUCK_S seconds
  idle        a session idle for IDLE_S seconds
  cap         a session's context, or the week's use, at CAP_PCT percent or more (again only after it falls under REARM_PCT);
              once a fresh usage reading carries the owner's numbers, each of 5-hour, weekly and spend alerts at its own
              number instead (again only after a fresh reading without it) and the fixed weekly rule is no longer used
At most one alert per session per COALESCE_S seconds: the highest-priority one that is due goes out, and a lower one waits
its turn if it is still true. Each condition fires once per episode. The newest KEEP alerts stay in the feed; each has a
rising id so a phone can tell which it has seen. The first look at a session never reports a finish that already happened.
There is no push: the phone sees these when its page reads the feed.

Notifications (owner ruling 2026-11-21): what gt_notify lets bubble on the Mac also reaches the phone, as an alert of kind
`notice` whose text is the notification's TYPE and LEVEL in fixed words (NOTICE_TEXT, NOTICE_LEVEL). Its message and ref
never leave the Mac. Each notification alerts once; an unknown type or level is ignored.
"""

STUCK_S = 600
IDLE_S = 1800
CAP_PCT = 80
REARM_PCT = 70
COALESCE_S = 60
KEEP = 10
QUIET_STEP_S = 300            # a status quotes quiet time in steps, so the state file is not rewritten every minute

PRIORITY = ("needs-you", "failed", "finished", "reply", "stuck", "cap", "idle")
TEXT = {"needs-you": "Waiting for you", "failed": "A session failed", "finished": "A session finished",
        "reply": "A session replied",
        "stuck": "A session may be stuck: no news for 10 minutes", "cap": "Close to a limit",
        "idle": "A session has been idle for 30 minutes"}
WEEKLY = "weekly"
# The same words as gt_notify's TYPE_LABEL and LEVEL_LABEL (tests/test_gt_ui_notify.py pins the two together). Kept here as
# a closed table so nothing but these words can reach a phone, whatever a caller passes.
NOTICE_TEXT = {"run_start": "Run started", "run_complete": "Run complete", "step_failure": "Step or tile failure",
               "security_stop": "Security stop", "approval_needed": "Approval needed",
               "checkpoint_parked": "Checkpoint or parked run", "scheduled_parked": "Scheduled run parked",
               "budget_cap": "Budget or spend cap reached", "dependency_unavailable": "Dependency unavailable",
               "shadow_invalidated": "Shadow invalidated", "system_error": "System error",
               "farm_held": "Farm held an item for review", "farm_service": "Farm service",
               "improvement": "Improvement suggestion"}
NOTICE_LEVEL = {"informational": "informational", "warning": "warning", "action_required": "action required",
                "critical": "critical"}
NOTICED_KEEP = 400            # notification ids remembered, so one alerts once
# The usage figures that can alert at the owner's own numbers, and the fixed words for each.
USAGE_LABEL = {"five_hour": "5-hour use", "weekly": "Weekly use", "spend": "Spend"}
# The hint bar's one line (execution plan 10.1): the phone is sent the RULE the Mac's picker chose (gt_console_hints) and
# these fixed words for it, never the picker's sentence with its changing figures, so the phone's state changes only when
# the rule does (the relay's write budget stays what it was). tests/test_gt_phone_hint.py pins the keys to the picker's.
HINT_TEXT = {"approval_waiting": "An approval is waiting for you",
             "job_needs_owner": "A job needs your answer",
             "job_stuck": "A job looks stuck: open the Jobs page on the Mac",
             "context_high": "The context is getting full: consider /gt:gt-minimize or /clear",
             "clear_due": "Many messages since the last clear: hand off and clear to save tokens",
             "cost_near_cap": "The session cost is near its cap",
             "thinking_slow": "Long thinking on a local model: it may be slow",
             "idle_cache": "Idle a while: the prompt cache may have expired, so the next message costs more"}


def phone_hint(hint):
    """The Mac's pick for the live session ({"id", "text", "level"} or None) -> what the phone is sent: the rule, its fixed
    words and info or warn; None for no pick, an unknown rule or anything malformed."""
    if not isinstance(hint, dict):
        return None
    rule = hint.get("id")
    if not isinstance(rule, str) or rule not in HINT_TEXT:
        return None
    return {"id": rule, "text": HINT_TEXT[rule], "level": "warn" if hint.get("level") == "warn" else "info"}


def _minutes(seconds):
    return int(seconds // QUIET_STEP_S) * (QUIET_STEP_S // 60)


class Tracker:
    def __init__(self):
        self.s = {}                      # session id -> what was seen last time
        self.cap = {}                    # session id (or WEEKLY) -> True while its cap alert has fired and not re-armed
        self.alerts = []
        self.n = 0
        self.noticed = []                # notification ids already turned into an alert (the newest NOTICED_KEEP)
        self.usage_fresh = False         # True once a fresh usage reading (with the owner's numbers) has been seen
        self.usage_fired = set()         # usage names whose alert has fired and not re-armed

    def _emit(self, now, sid, kind):
        self.n += 1
        self.alerts.append({"id": self.n, "at": int(now), "session": sid, "kind": kind, "text": TEXT[kind]})
        del self.alerts[:-KEEP]

    def notices(self, now, items):
        """items: the notifications waiting on the Mac that its settings let bubble ([{"id", "type", "level", ...}]).
        Each id becomes one alert of fixed words; nothing else of the item is read. -> the alerts."""
        for it in items if isinstance(items, (list, tuple)) else ():
            if not isinstance(it, dict):
                continue
            ident, kind, level = it.get("id"), it.get("type"), it.get("level")
            if not isinstance(ident, int) or isinstance(ident, bool) or ident in self.noticed:
                continue
            if not isinstance(kind, str) or not isinstance(level, str) or kind not in NOTICE_TEXT or level not in NOTICE_LEVEL:
                continue
            self.noticed.append(ident)
            del self.noticed[:-NOTICED_KEEP]
            self.n += 1
            self.alerts.append({"id": self.n, "at": int(now), "session": None, "kind": "notice", "level": level,
                                "text": "%s (%s)" % (NOTICE_TEXT[kind], NOTICE_LEVEL[level])})
            del self.alerts[:-KEEP]
        return list(self.alerts)

    def update(self, now, sessions, pending=None, activity=None, context=None, weekly=None, usage=None):
        """sessions: [{"session_id", "state"}]; pending / activity / context: {session id: count / counter / percent};
        weekly: the week's percent or None. -> {"alerts": [...], "status": {session id: one line}}."""
        pending, activity, context = pending or {}, activity or {}, context or {}
        status, seen = {}, set()
        for r in sessions or []:
            sid, state = r.get("session_id"), str(r.get("state") or "")
            if not isinstance(sid, str) or not sid:
                continue
            seen.add(sid)
            rec = self.s.get(sid)
            first = rec is None
            if first:
                rec = self.s[sid] = {"state": None, "since": now, "act": None, "act_at": now, "last_at": -COALESCE_S,
                                     "fired": set()}
            prev = rec["state"]
            if state != prev:
                rec["state"], rec["since"] = state, now
                rec["fired"] -= {"needs-you", "stuck", "idle"}
                # a known session's turn from running to idle is one reply, due until it goes out or the state moves on
                rec["reply"] = (not first) and prev == "running" and state == "idle"
            act = activity.get(sid)
            if act is not None and act != rec["act"]:
                rec["act"], rec["act_at"] = act, now
                rec["fired"].discard("stuck")                  # it moved: a later stall is a new episode
            ended = state == "ended" or "fail" in state or "error" in state
            asking = state in ("waiting_approval", "waiting_on_terminal_prompt") or (pending.get(sid) or 0) > 0
            if not asking:
                rec["fired"].discard("needs-you")              # answered: the next wait is a new episode
            cand = []
            if asking and not ended and "needs-you" not in rec["fired"]:
                cand.append("needs-you")
            if ended and not first and prev is not None and prev != state and "done" not in rec["fired"]:
                cand.append("failed" if ("fail" in state or "error" in state) else "finished")
            if rec.get("reply"):
                cand.append("reply")
            if state == "running" and rec["act"] is not None and now - rec["act_at"] >= STUCK_S and "stuck" not in rec["fired"]:
                cand.append("stuck")
            if state == "idle" and now - rec["since"] >= IDLE_S and "idle" not in rec["fired"]:
                cand.append("idle")
            pct = context.get(sid)
            if isinstance(pct, int) and not isinstance(pct, bool):
                if pct < REARM_PCT:
                    self.cap.pop(sid, None)
                elif pct >= CAP_PCT and not self.cap.get(sid):
                    cand.append("cap")
            if cand and now - rec["last_at"] >= COALESCE_S:
                kind = sorted(cand, key=PRIORITY.index)[0]
                self._emit(now, sid, kind)
                rec["last_at"] = now
                if kind in ("finished", "failed"):
                    rec["fired"].add("done")
                elif kind == "cap":
                    self.cap[sid] = True
                elif kind == "reply":
                    rec["reply"] = False
                else:
                    rec["fired"].add(kind)
            if ended:
                line = "failed" if ("fail" in state or "error" in state) else "ended"
            elif asking:
                line = "asking you"
            elif state == "running":
                quiet = now - rec["act_at"] if rec["act"] is not None else 0
                line = "running" + (" · no news for %d min" % _minutes(quiet) if quiet >= QUIET_STEP_S else "")
            elif state == "idle":
                quiet = now - rec["since"]
                line = "idle" + (" · %d min" % _minutes(quiet) if quiet >= QUIET_STEP_S else "")
            else:
                line = state[:20]
            status[sid] = line
        for sid in list(self.s):
            if sid not in seen:
                del self.s[sid]
                self.cap.pop(sid, None)
        if isinstance(usage, dict) and isinstance(usage.get("alerts"), list):
            self.usage_fresh = True
            present = set()
            for it in usage["alerts"]:
                if not isinstance(it, dict):
                    continue
                k, pct, at = it.get("k"), it.get("pct"), it.get("at")
                if not isinstance(k, str) or k not in USAGE_LABEL:
                    continue
                if not all(isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 100 for v in (pct, at)):
                    continue
                present.add(k)
                if k in self.usage_fired:
                    continue
                self.usage_fired.add(k)
                self.n += 1
                self.alerts.append({"id": self.n, "at": int(now), "session": None, "kind": "cap",
                                    "text": "%s is at %d%%. Your alert number is %d%%." % (USAGE_LABEL[k], pct, at)})
                del self.alerts[:-KEEP]
            self.usage_fired &= present
        if not self.usage_fresh and isinstance(weekly, int) and not isinstance(weekly, bool):
            if weekly < REARM_PCT:
                self.cap.pop(WEEKLY, None)
            elif weekly >= CAP_PCT and not self.cap.get(WEEKLY):
                self.cap[WEEKLY] = True
                self._emit(now, None, "cap")
        return {"alerts": list(self.alerts), "status": status}
