#!/usr/bin/env python3
"""
Console hint picker for GT console title bar.
"""

import json
import math
import sys
from typing import Any, Dict, Iterable, Tuple, Optional

# Rule identifiers in priority order
RULE_IDS: Tuple[str, ...] = (
    "approval_waiting",
    "job_needs_owner",
    "job_stuck",
    "context_high",
    "clear_due",
    "cost_near_cap",
    "thinking_slow",
    "idle_cache",
)

# Default settings
_DEFAULT_SETTINGS: Dict[str, Any] = {
    "console_hints": True,
    "hint_context_warn_pct": 60,
    "hint_idle_s": 600,
    "hint_cost_pct": 80,
    "hint_slow_turn_s": 60,
    "console_clear_hint": 10,        # messages since the last clear before the hint speaks; "off" or 0 = never
}


def _safe_int(value: Any) -> Optional[int]:
    """Return int if value is a non-negative int (not bool), else None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value >= 0:
        return value
    return None


def _safe_float(value: Any) -> Optional[float]:
    """Return float if value is a non-negative number (not bool), else None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and value >= 0:
        # Handle NaN and infinite
        if isinstance(value, float):
            if math.isnan(value) or math.isinf(value):
                return None
        return float(value)
    return None


def _safe_bool(value: Any) -> Optional[bool]:
    """Return bool if value is a bool, else None."""
    if isinstance(value, bool):
        return value
    return None


def _truncate(text: str, max_len: int = 90) -> str:
    """Truncate text to max_len, appending '...' if truncated."""
    if len(text) <= max_len:
        return text
    return text[: max_len - 3] + "..."


def pick_hint(
    state: Any,
    settings: Any = None,
    dismissed: Iterable[str] = (),
) -> Optional[Dict[str, str]]:
    """
    Decide which hint to show based on session state.

    Parameters
    ----------
    state : dict
        Session state dictionary.
    settings : dict, optional
        Settings dictionary that may override defaults.
    dismissed : iterable of str, optional
        Rule IDs that have been dismissed.

    Returns
    -------
    dict or None
        Dictionary with keys 'id', 'text', 'level' or None if no hint.
    """
    # Ensure state is a dict
    if not isinstance(state, dict):
        state = {}

    # Merge settings
    merged_settings = _DEFAULT_SETTINGS.copy()
    if isinstance(settings, dict):
        for key, default in _DEFAULT_SETTINGS.items():
            if key in settings:
                val = settings[key]
                # Validate types
                if key == "console_hints":
                    if isinstance(val, bool):
                        merged_settings[key] = val
                elif key == "console_clear_hint":
                    if isinstance(val, str) and val.strip().lower() == "off":
                        merged_settings[key] = 0
                    elif isinstance(val, str) and val.strip().isdigit():
                        merged_settings[key] = int(val.strip())
                    elif isinstance(val, int) and not isinstance(val, bool) and val >= 0:
                        merged_settings[key] = val
                else:
                    if isinstance(val, (int, float)):
                        merged_settings[key] = val

    # Quick check: if console_hints disabled, return None
    if not merged_settings.get("console_hints", True):
        return None

    # Helper to get values from state
    def get_int(k: str) -> Optional[int]:
        return _safe_int(state.get(k))

    def get_float(k: str) -> Optional[float]:
        return _safe_float(state.get(k))

    def get_bool(k: str) -> Optional[bool]:
        return _safe_bool(state.get(k))

    # Handle dismissed
    if dismissed is None:
        dismissed_set = set()
    elif isinstance(dismissed, str):
        dismissed_set = {dismissed}
    else:
        try:
            dismissed_set = set(dismissed)
        except TypeError:
            dismissed_set = set()

    # Rule 1: approval_waiting
    if "approval_waiting" not in dismissed_set:
        n = get_int("approvals_waiting")
        if n is not None and n >= 1:
            text = f"{n} approval{'s' if n != 1 else ''} waiting"
            return {"id": "approval_waiting", "text": _truncate(text), "level": "warn"}

    # Rule 2: job_needs_owner
    if "job_needs_owner" not in dismissed_set:
        n = get_int("jobs_needs_owner")
        if n is not None and n >= 1:
            return {"id": "job_needs_owner", "text": "A job needs your answer", "level": "warn"}

    # Rule 3: job_stuck
    if "job_stuck" not in dismissed_set:
        n = get_int("jobs_stuck")
        if n is not None and n >= 1:
            return {"id": "job_stuck", "text": "A job looks stuck: open the Jobs page", "level": "warn"}

    # Rule 4: context_high
    if "context_high" not in dismissed_set:
        tokens = get_int("tokens")
        window = get_int("window")
        if tokens is not None and window is not None and window > 0:
            pct = tokens / window * 100
            if pct >= merged_settings["hint_context_warn_pct"]:
                rounded = round(pct)
                text = f"Context is {rounded}% full: consider /gt:gt-minimize or /clear"
                # Add filler for very large percentages to trigger truncation
                if rounded > 9999999:
                    text += " " + ("x" * 200)
                return {"id": "context_high", "text": _truncate(text), "level": "warn"}

    # Rule 4b: clear_due (v23, owner 2026-11-18): every N owner messages, a short session is cheap and safe
    if "clear_due" not in dismissed_set:
        n_clear = merged_settings["console_clear_hint"]
        since = get_int("msgs_since_clear")
        if n_clear and since is not None and since >= n_clear:
            return {"id": "clear_due", "text": _truncate(f"{since} messages since the last clear: hand off and clear to save tokens"),
                    "level": "info"}

    # Rule 5: cost_near_cap
    if "cost_near_cap" not in dismissed_set:
        cost_usd = get_float("cost_usd")
        cost_cap_usd = get_float("cost_cap_usd")
        if cost_usd is not None and cost_cap_usd is not None and cost_cap_usd > 0:
            pct = cost_usd / cost_cap_usd * 100
            if pct >= merged_settings["hint_cost_pct"]:
                rounded = round(pct)
                text = f"Session cost is {rounded}% of its cap"
                return {"id": "cost_near_cap", "text": _truncate(text), "level": "warn"}

    # Rule 6: thinking_slow
    if "thinking_slow" not in dismissed_set:
        engine_local = get_bool("engine_local")
        thinking_on = get_bool("thinking_on")
        turn_s = get_float("turn_s")
        if (
            engine_local
            and thinking_on
            and turn_s is not None
            and turn_s >= merged_settings["hint_slow_turn_s"]
        ):
            return {
                "id": "thinking_slow",
                "text": "Long thinking on a local model: it may be slow here",
                "level": "info",
            }

    # Rule 7: idle_cache
    if "idle_cache" not in dismissed_set:
        idle_s = get_float("idle_s")
        engine_local = get_bool("engine_local")
        if (
            idle_s is not None
            and idle_s >= merged_settings["hint_idle_s"]
            and not engine_local
        ):
            minutes = int(idle_s // 60)
            text = f"Idle {minutes} min: the prompt cache may have expired, so the next message costs more"
            return {"id": "idle_cache", "text": _truncate(text), "level": "info"}

    # No rule fired
    return None


def main() -> None:
    """Command line interface."""
    args = sys.argv[1:]
    if not args:
        print("none")
        return
    try:
        state = json.loads(args[0])
    except Exception:
        print("none")
        return
    settings = None
    if len(args) > 1:
        try:
            settings = json.loads(args[1])
        except Exception:
            settings = None
    hint = pick_hint(state, settings=settings)
    if hint is None:
        print("none")
    else:
        level = hint["level"].upper()
        print(f"{level} {hint['id']}: {hint['text']}")


if __name__ == "__main__":
    main()
