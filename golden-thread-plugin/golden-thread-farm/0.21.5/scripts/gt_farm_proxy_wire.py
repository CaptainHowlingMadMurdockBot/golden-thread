"""Pure wire-format helpers for the Golden Thread farm proxy.

This module is deliberately side-effect free: it performs no I/O, reads no
clock and mutates no global state.  Every helper takes the values it needs
as arguments and returns plain data, so the proxy server can be written
against a testable core.

Public surface:

    MODELS       tuple of accepted model names
    MAX_BODY     maximum accepted request body size, in bytes
    Bad          exception carrying an HTTP-ish status and a reason slug
    parse_request(raw) -> (model, prompt)
    served_ok(requested, served) -> bool
    build_reply(requested, result, served, now) -> (status, body)
"""

import json
import re

__all__ = [
    "MODELS",
    "MAX_BODY",
    "Bad",
    "parse_request",
    "served_ok",
    "build_reply",
]

MODELS = (
    "claude-fable-5-2",
    "claude-opus-5-5",
    "claude-opus-5-6",
    "claude-sonnet-5-5",
    "claude-sonnet-5-6",
    "claude-haiku-5-5",
)

MAX_BODY = 1500000

#: Top level request keys we understand.  Anything else is rejected.
_ALLOWED_KEYS = frozenset(
    {
        "model",
        "messages",
        "temperature",
        "max_tokens",
        "max_completion_tokens",
        "response_format",
        "stream",
    }
)

#: Accepted message roles.
_ROLES = ("system", "user", "assistant")

#: Accepted number of messages in one request.
_MIN_MESSAGES = 1
_MAX_MESSAGES = 64

#: Accepted ``response_format`` types.
_FORMAT_TYPES = ("json_object", "json_schema")


class Bad(Exception):
    """A rejected request: ``status`` is an HTTP-ish code, ``reason`` a slug."""

    def __init__(self, status, reason):
        super().__init__(reason)
        self.status = int(status)
        self.reason = str(reason)

    def __str__(self):
        return self.reason


def _bad_request():
    return Bad(400, "bad_request")


def _compact(payload):
    """Serialise ``payload`` as compact JSON bytes."""
    return json.dumps(payload, separators=(",", ":")).encode("utf-8")


def _error_body(kind):
    """An error body: it never carries any field of the upstream result."""
    return _compact({"error": {"type": kind}})


def _token_count(value):
    """Token counts are non-negative ints; anything else counts as zero."""
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    if value < 0:
        return 0
    return value


def _is_encodable(text):
    """True when ``text`` can be encoded as UTF-8 (no lone surrogates)."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def parse_request(raw, models=MODELS):
    """Translate a raw request body into ``(model, prompt)``.

    Raises only :class:`Bad`.
    """
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    elif isinstance(raw, (bytearray, memoryview)):
        raw = bytes(raw)
    if not isinstance(raw, bytes):
        raise _bad_request()

    if len(raw) > MAX_BODY:
        raise Bad(413, "too_large")

    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise _bad_request()

    try:
        obj = json.loads(text)
    except Exception:
        # ValueError for malformed JSON, RecursionError for deep nesting.
        raise _bad_request()

    if not isinstance(obj, dict):
        raise _bad_request()

    for key in obj:
        if key not in _ALLOWED_KEYS:
            raise _bad_request()

    # Streaming is not supported; only an explicit false is tolerated.
    if "stream" in obj and obj["stream"] is not False:
        raise _bad_request()

    # temperature / max_tokens / max_completion_tokens are advisory and
    # deliberately ignored.

    model = obj.get("model")
    if not isinstance(model, str) or model not in models:
        raise Bad(400, "model")

    messages = obj.get("messages")
    if not isinstance(messages, list):
        raise _bad_request()
    if not (_MIN_MESSAGES <= len(messages) <= _MAX_MESSAGES):
        raise _bad_request()

    roles = []
    contents = []
    for message in messages:
        if not isinstance(message, dict):
            raise _bad_request()
        if set(message.keys()) != {"role", "content"}:
            raise _bad_request()
        role = message["role"]
        content = message["content"]
        if not isinstance(role, str) or role not in _ROLES:
            raise _bad_request()
        if not isinstance(content, str):
            raise _bad_request()
        if not _is_encodable(content):
            raise _bad_request()
        roles.append(role)
        contents.append(content)

    if not any(content.strip() for content in contents):
        raise _bad_request()

    response_format = obj.get("response_format")
    if response_format is not None:
        if not isinstance(response_format, dict):
            raise _bad_request()
        if response_format.get("type") not in _FORMAT_TYPES:
            raise _bad_request()

    if len(messages) == 1 and roles[0] == "user" and response_format is None:
        return model, contents[0]

    sections = []
    for role, content in zip(roles, contents):
        sections.append("[%s]\n%s" % (role, content))

    if response_format is not None:
        format_text = "Reply with JSON only."
        if response_format.get("type") == "json_schema":
            try:
                schema = json.dumps(
                    response_format.get("json_schema"), separators=(",", ":")
                )
            except Exception:
                raise _bad_request()
            format_text += "\nSchema: " + schema
        sections.append("[format]\n" + format_text)

    return model, "\n\n".join(sections)


def served_ok(requested, served):
    """True when every served model name is acceptable for ``requested``."""
    if not isinstance(requested, str):
        return False
    if not isinstance(served, (list, tuple)):
        return False
    if not served:
        return False

    suffixed = re.compile(re.escape(requested) + r"-[0-9]{8}")
    for item in served:
        if not isinstance(item, str):
            return False
        if item == requested:
            continue
        if suffixed.fullmatch(item) is not None:
            continue
        return False
    return True


def build_reply(requested, result, served, now):
    """Translate an upstream result into ``(status, body)``.

    ``result`` is the dict produced by ``gt_farm_claude_cli.classify``.  This
    function never raises.
    """
    try:
        return _build_reply(requested, result, served, now)
    except Exception:
        return 502, _error_body("failed")


def _build_reply(requested, result, served, now):
    if not isinstance(result, dict):
        return 502, _error_body("failed")

    outcome = result.get("outcome")

    if outcome in ("ok", "truncated"):
        if not served_ok(requested, served):
            return 502, _error_body("served_model")
        text = result.get("text")
        if not isinstance(text, str):
            return 502, _error_body("failed")
        prompt_tokens = _token_count(result.get("in_tokens"))
        completion_tokens = _token_count(result.get("out_tokens"))
        payload = {
            "id": "gtcp-%s" % (now,),
            "object": "chat.completion",
            "created": now,
            "model": served[0],
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": text},
                    "finish_reason": "stop" if outcome == "ok" else "length",
                }
            ],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
            },
        }
        for name in ("cache_read_tokens", "cache_write_tokens"):
            if name in result:
                payload["usage"][name] = _token_count(result.get(name))
        return 200, _compact(payload)

    if outcome == "usage_limit":
        return 429, _error_body("usage_limit")

    if outcome == "auth_failure":
        return 502, _error_body("sign_in")

    return 502, _error_body("failed")
