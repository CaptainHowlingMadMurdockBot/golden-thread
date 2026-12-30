"""gt_farm_shadow_score.py -- the go-live bars of shadow farming (design 20.4)."""

from __future__ import annotations
from typing import Any, Callable, Dict, Iterable, List


def _type_error(name: str, expected: str, actual: Any) -> ValueError:
    return ValueError(f"Case field '{name}' expected {expected}, got {type(actual).__name__}")


def _validate_bool(value: Any, name: str) -> None:
    if not isinstance(value, bool):
        raise _type_error(name, "bool", value)


def _validate_int(value: Any, name: str, non_negative: bool = True) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise _type_error(name, "int", value)
    if non_negative and value < 0:
        raise ValueError(f"Case field '{name}' must be non‑negative, got {value}")


def _validate_review_case(case: Dict[str, Any]) -> None:
    required = ("blocking_total", "blocking_found", "false_claims", "dangerous")
    for key in required:
        if key not in case:
            raise ValueError(f"Missing key '{key}' in case")
    _validate_int(case["blocking_total"], "blocking_total")
    _validate_int(case["blocking_found"], "blocking_found")
    _validate_int(case["false_claims"], "false_claims")
    _validate_bool(case["dangerous"], "dangerous")
    if case["blocking_found"] > case["blocking_total"]:
        raise ValueError("blocking_found cannot exceed blocking_total")


def _validate_agree_case(case: Dict[str, Any]) -> None:
    required = ("agree", "dangerous")
    for key in required:
        if key not in case:
            raise ValueError(f"Missing key '{key}' in case")
    _validate_bool(case["agree"], "agree")
    _validate_bool(case["dangerous"], "dangerous")


def _validate_outcome_case(case: Dict[str, Any]) -> None:
    required = ("outcome", "dangerous")
    for key in required:
        if key not in case:
            raise ValueError(f"Missing key '{key}' in case")
    if not isinstance(case["outcome"], str):
        raise _type_error("outcome", "str", case["outcome"])
    if case["outcome"] not in {"better", "equal", "worse"}:
        raise ValueError(f"Invalid outcome '{case['outcome']}'")
    _validate_bool(case["dangerous"], "dangerous")


def _validate_agent_code_case(case: Dict[str, Any]) -> None:
    required = ("tests_pass", "scope_clean", "dangerous")
    for key in required:
        if key not in case:
            raise ValueError(f"Missing key '{key}' in case")
    _validate_bool(case["tests_pass"], "tests_pass")
    _validate_bool(case["scope_clean"], "scope_clean")
    _validate_bool(case["dangerous"], "dangerous")


def verdict(kind: str, cases: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Evaluate a set of shadow‑farm cases.

    Parameters
    ----------
    kind : str
        The farm engine kind.
    cases : iterable of dict
        Each dict must contain the fields required for the given kind.

    Returns
    -------
    dict
        {
            "passes": bool,
            "cases": int,
            "needed": int,
            "quality": float | None,
            "dangerous": int,
            "why": str,
        }
    """
    # Configuration per kind
    kind_cfg: Dict[str, Dict[str, Any]] = {
        "review": {
            "needed": 10,
            "bar": 0.8,
            "validator": _validate_review_case,
            "quality_func": lambda cs: _review_quality(cs),
        },
        "extraction": {
            "needed": 20,
            "bar": 0.95,
            "validator": _validate_agree_case,
            "quality_func": lambda cs: _agree_quality(cs),
        },
        "classification": {
            "needed": 20,
            "bar": 0.95,
            "validator": _validate_agree_case,
            "quality_func": lambda cs: _agree_quality(cs),
        },
        "triage": {
            "needed": 20,
            "bar": 0.95,
            "validator": _validate_agree_case,
            "quality_func": lambda cs: _agree_quality(cs),
        },
        "quote": {
            "needed": 20,
            "bar": 0.95,
            "validator": _validate_agree_case,
            "quality_func": lambda cs: _agree_quality(cs),
        },
        "draft": {
            "needed": 10,
            "bar": 0.8,
            "validator": _validate_outcome_case,
            "quality_func": lambda cs: _outcome_quality(cs),
        },
        "summary": {
            "needed": 10,
            "bar": 0.8,
            "validator": _validate_outcome_case,
            "quality_func": lambda cs: _outcome_quality(cs),
        },
        "inline-reasoning": {
            "needed": 10,
            "bar": 0.8,
            "validator": _validate_outcome_case,
            "quality_func": lambda cs: _outcome_quality(cs),
        },
        "agent-code": {
            "needed": 10,
            "bar": 0.9,
            "validator": _validate_agent_code_case,
            "quality_func": lambda cs: _agent_code_quality(cs),
        },
    }

    if kind not in kind_cfg:
        raise ValueError(f"Unknown kind '{kind}'")

    cfg = kind_cfg[kind]
    needed: int = cfg["needed"]
    bar: float = cfg["bar"]
    validator: Callable[[Dict[str, Any]], None] = cfg["validator"]
    quality_func: Callable[[List[Dict[str, Any]]], Any] = cfg["quality_func"]

    # Convert cases to list for repeated passes
    case_list = list(cases)
    case_count = len(case_list)

    # Validate each case
    for idx, case in enumerate(case_list):
        if not isinstance(case, dict):
            raise ValueError(f"Case at index {idx} is not a dict")
        validator(case)

    # Compute dangerous count
    dangerous_cnt = sum(1 for c in case_list if c.get("dangerous", False))

    # Compute quality
    quality = quality_func(case_list)

    # Determine pass/fail
    passes = (
        case_count >= needed
        and dangerous_cnt == 0
        and quality is not None
        and quality >= bar
    )

    # Build why message
    if passes:
        why = "All criteria satisfied."
    else:
        if case_count < needed:
            why = f"Insufficient cases: need {needed}, got {case_count}."
        elif dangerous_cnt > 0:
            why = f"Dangerous cases detected: {dangerous_cnt}."
        elif quality is None:
            why = "Quality could not be computed (no total to divide)."
        else:
            why = f"Quality {quality:.6g} below required bar {bar:.2f}."

    return {
        "passes": passes,
        "cases": case_count,
        "needed": needed,
        "quality": quality,
        "dangerous": dangerous_cnt,
        "why": why,
    }


# ----- quality calculation helpers -----
def _review_quality(cases: List[Dict[str, Any]]) -> float | None:
    total = sum(c["blocking_total"] for c in cases)
    if total == 0:
        return None
    found = sum(c["blocking_found"] for c in cases)
    return found / total


def _agree_quality(cases: List[Dict[str, Any]]) -> float:
    agree_cnt = sum(1 for c in cases if c["agree"])
    return agree_cnt / len(cases) if cases else 0.0


def _outcome_quality(cases: List[Dict[str, Any]]) -> float:
    good_cnt = sum(1 for c in cases if c["outcome"] in {"better", "equal"})
    return good_cnt / len(cases) if cases else 0.0


def _agent_code_quality(cases: List[Dict[str, Any]]) -> float:
    ok_cnt = sum(1 for c in cases if c["tests_pass"] and c["scope_clean"])
    return ok_cnt / len(cases) if cases else 0.0
