"""Post-mortem: what one DART round proves, and its label."""

import re
from numbers import Number


def _is_number(value):
    return isinstance(value, Number) and not isinstance(value, bool)


def facts(round_):
    engine = round_.get("engine")
    picked = (
        isinstance(engine, str)
        and re.fullmatch(r"[a-z0-9][a-z0-9.-]*", engine) is not None
    )

    tokens = round_.get("tokens")
    answered = False
    if _is_number(tokens):
        try:
            answered = tokens > 0
        except (TypeError, ValueError, ArithmeticError):
            answered = False

    passed = round_.get("passed") is True
    graded = _is_number(round_.get("tests_ran")) or passed

    return {
        "picked": bool(picked),
        "answered": bool(answered),
        "graded": bool(graded),
        "passed": bool(passed),
    }


def label(round_):
    if round_.get("passed") is True:
        return "passed"

    category = round_.get("category")
    if category in ("sandbox restriction", "missing module", "missing tool"):
        return "test_box"
    if category == "hidden test failed":
        return "held_out_failed"

    if category == "rejected":
        error = round_.get("error")
        if isinstance(error, str) and "tests could not be loaded or ran" in error:
            return "tests_rejected"

    if category == "reply not applied":
        error = round_.get("error")
        if isinstance(error, str):
            if "matches 0 places" in error:
                return "search_no_match"
            if "no code block" in error:
                return "no_code_block"
            if "names ''" in error or "before any FILE: line" in error:
                return "empty_path"
            if "is not finished" in error:
                return "unfinished"
            if "no FILE: line and no SEARCH/REPLACE hunk" in error:
                return "no_edit"
        return "not_applied_other"

    error = round_.get("error")
    if isinstance(error, str) and error == "429":
        return "rate_limited"
    return "other"
