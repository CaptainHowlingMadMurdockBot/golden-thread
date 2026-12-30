"""Pure helpers for invoking the claude CLI as a transport."""

import json
import os
import re

CLAUDE_ENV_ALLOW = ("PATH", "HOME", "TMPDIR", "USER")
MAX_STDOUT = 4 * 1024 * 1024

MODEL_RE = re.compile(r"^claude-[a-z0-9][a-z0-9.-]{0,60}$")

LIMIT_CODES = ("rate_limit", "usage_limit", "usage_limit_reached", "quota_exceeded")
AUTH_CODES = ("no_credential", "authentication_failed")


class CliEnvError(ValueError):
    """Missing a required environment variable (HOME or USER)."""


def build_env(environ):
    """Return a fresh dict with only the allowed, set names from environ."""
    for name in ("HOME", "USER"):
        value = environ.get(name)
        if not value:
            raise CliEnvError("missing required environment variable: %s" % name)
    env = {}
    for name in CLAUDE_ENV_ALLOW:
        value = environ.get(name)
        if value is not None:
            env[name] = value
    return env


def build_argv(binary, model):
    """Build the claude CLI argv; the packet travels on stdin, never argv."""
    if not isinstance(binary, str) or not os.path.isabs(binary):
        raise ValueError("binary must be an absolute path")
    if not isinstance(model, str) or MODEL_RE.fullmatch(model) is None:
        raise ValueError("model does not match MODEL_RE")
    return [
        binary,
        "-p",
        "--safe-mode",
        "--tools",
        "",
        "--setting-sources",
        "",
        "--strict-mcp-config",
        "--no-session-persistence",
        "--output-format",
        "json",
        "--model",
        model,
    ]


def _token_count(value):
    """Coerce a JSON token field to a non-negative int."""
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value if value > 0 else 0
    if isinstance(value, float):
        try:
            count = int(value)
        except (ValueError, OverflowError):
            return 0
        return count if count > 0 else 0
    return 0


def _cost_usd(value):
    """Coerce a JSON cost field to a float (0.0 when unusable)."""
    if isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        try:
            amount = float(value)
        except (ValueError, OverflowError):
            return 0.0
        if amount != amount or amount in (float("inf"), float("-inf")):
            return 0.0
        return amount
    return 0.0


def _reset_at(obj):
    """Positive integer epoch seconds from resets_at/reset_at, else None."""
    for key in ("resets_at", "reset_at"):
        value = obj.get(key)
        if isinstance(value, bool):
            continue
        if isinstance(value, int) and value > 0:
            return value
    return None


def _reason_text(obj):
    """Concatenate the terminal/stop reason fields (never the reply text)."""
    parts = []
    for key in ("terminal_reason", "stop_reason"):
        value = obj.get(key)
        if isinstance(value, str):
            parts.append(value)
    return " ".join(parts)


def classify(returncode, stdout, stdout_capped=False):
    """Classify a completed claude CLI call. Never raises."""
    result = {
        "outcome": None,
        "text": "",
        "in_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "out_tokens": 0,
        "model": "",
        "cost_usd": 0.0,
        "reset_at": None,
        "detail": "",
    }
    try:
        if isinstance(stdout, (bytes, bytearray, memoryview)):
            raw = bytes(stdout)
            text = raw.decode("utf-8", "replace")
            size = len(raw)
        elif isinstance(stdout, str):
            text = stdout
            size = len(stdout)
        else:
            text = ""
            size = 0

        capped = bool(stdout_capped) or size > MAX_STDOUT

        parsed = None
        parse_failed = False
        if text.strip():
            try:
                parsed = json.loads(text)
            except Exception:
                parse_failed = True
        else:
            parse_failed = True

        if not isinstance(parsed, dict):
            if capped:
                result["outcome"] = "truncated"
                result["detail"] = "stdout exceeded capture limit"
                return result
            result["outcome"] = "transport_failure"
            if not text.strip():
                result["detail"] = "empty stdout"
            elif parse_failed:
                result["detail"] = "stdout is not valid JSON"
            else:
                result["detail"] = "stdout is not a JSON object"
            return result

        obj = parsed

        usage = obj.get("usage")
        if not isinstance(usage, dict):
            usage = {}
        result["cache_read_tokens"] = _token_count(
            usage.get("cache_read_input_tokens")
        )
        result["cache_write_tokens"] = _token_count(
            usage.get("cache_creation_input_tokens")
        )
        result["in_tokens"] = (
            _token_count(usage.get("input_tokens"))
            + _token_count(usage.get("cache_creation_input_tokens"))
            + _token_count(usage.get("cache_read_input_tokens"))
        )
        result["out_tokens"] = _token_count(usage.get("output_tokens"))
        result["cost_usd"] = _cost_usd(obj.get("total_cost_usd"))

        model_usage = obj.get("modelUsage")
        if isinstance(model_usage, dict) and model_usage:
            first_model = next(iter(model_usage))
            if isinstance(first_model, str):
                result["model"] = first_model

        is_error = bool(obj.get("is_error"))
        api_error = obj.get("api_error")
        status = obj.get("api_error_status")
        if isinstance(status, bool):
            status = None

        if is_error:
            if api_error in AUTH_CODES or status in (401, 403):
                result["outcome"] = "auth_failure"
                result["detail"] = "authentication or credential failure"
                return result
            if status == 429 or (
                isinstance(api_error, str) and api_error in LIMIT_CODES
            ):
                result["outcome"] = "usage_limit"
                result["detail"] = "rate or usage limit reached"
                result["reset_at"] = _reset_at(obj)
                return result
            result["outcome"] = "unknown_failure"
            if isinstance(api_error, str) and api_error:
                result["detail"] = api_error[:80]
            else:
                result["detail"] = "unrecognized error"
            return result

        reply = obj.get("result")
        if isinstance(reply, str):
            result["text"] = reply

        if capped:
            result["outcome"] = "truncated"
            result["detail"] = "stdout exceeded capture limit"
            return result

        reason = _reason_text(obj)
        if "max_tokens" in reason or "length" in reason:
            result["outcome"] = "truncated"
            result["detail"] = "terminal reason indicates truncation"
            return result

        if not isinstance(reply, str):
            result["outcome"] = "transport_failure"
            result["detail"] = "missing or invalid result"
            return result

        result["outcome"] = "ok"
        result["detail"] = "completed"
        return result
    except Exception:
        result["outcome"] = "transport_failure"
        result["detail"] = "invalid CLI response"
        return result
