"""Text tool-call protocol for the farm agent."""

import json
import re


PROTOCOL_PROMPT = (
    "To use tools, reply with exactly one fenced block ```tool_calls followed "
    'by a JSON object {"calls":[{"name":"read_file","arguments":{"path":"a.py"}}]} '
    "and nothing after it. To finish, reply with plain text and no "
    "```tool_calls block. Tool results come back as user messages that start "
    'with "[tool result call_N name]".'
)

_OPENING = re.compile(r"^[ \t]*```tool_calls[ \t]*\r?$", re.MULTILINE)
_CLOSING = re.compile(r"^[ \t]*```[ \t]*\r?$", re.MULTILINE)


def _reject_constant(value):
    raise ValueError(value)


def parse_text_calls(text, tool_names, max_calls=8):
    """Return adapter-shaped calls and an optional one-line validation error."""
    if not isinstance(text, str):
        return [], None

    openings = list(_OPENING.finditer(text))
    if not openings:
        return [], None
    if len(openings) != 1:
        return [], "Expected exactly one tool_calls block"

    opening = openings[0]
    closing = _CLOSING.search(text, opening.end())
    if closing is None:
        return [], "Unclosed tool_calls block"

    try:
        data = json.loads(
            text[opening.end():closing.start()],
            parse_constant=_reject_constant,
        )
        if not isinstance(data, dict) or not isinstance(data.get("calls"), list):
            return [], "Expected an object with a calls list"

        validated = []
        for call in data["calls"]:
            if not isinstance(call, dict):
                return [], "Each call must be an object"

            name = call.get("name")
            if not isinstance(name, str) or name not in tool_names:
                return [], "Unknown tool name"

            arguments = call.get("arguments")
            if not isinstance(arguments, dict):
                return [], "Call arguments must be an object"

            validated.append((
                name,
                json.dumps(arguments, separators=(",", ":"), allow_nan=False),
            ))

        calls = [
            {
                "id": "call_{}".format(index),
                "name": name,
                "arguments": arguments,
            }
            for index, (name, arguments) in enumerate(validated[:max_calls])
        ]
        return calls, None
    except (TypeError, ValueError, OverflowError, RecursionError):
        return [], "Invalid JSON in tool_calls block"


def render_result(call_id, name, output, limit=20000):
    """Format a tool result as a user message."""
    cut = len(output) > limit
    return "[tool result {} {}]\n".format(call_id, name) + output[:limit] + (
        "\n[cut]" if cut else ""
    )


def render_error(reason):
    """Ask the model to retry an invalid tool call or finish."""
    return (
        "[tool call error] " + reason
        + ". Reply again with one valid ```tool_calls block or finish in plain text."
    )
