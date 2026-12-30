import json
import re
import time
from urllib.parse import urlsplit

import gt_farm_hfscan as HF


# api -> the one op it is sent as. "chatgpt-plan" is the ChatGPT-plan sign-in (OpenAI's Responses API, which only
# streams): it goes only to a connection on a signin: credential that reads that stream, and no other api goes there.
OPS = {"openai-chat": "POST /chat/completions", "chatgpt-plan": "POST /responses"}
PLAN_STREAM = "openai-responses"
PLAN_FINISH = {"max_output_tokens": "length", "content_filter": "content_filter"}
PLAN_KEYS = ("model", "instructions", "input", "store", "stream", "tools", "tool_choice")


class Refused(Exception):
    pass


class Withheld(Exception):
    pass


class Failed(Exception):
    def __init__(self, code, message="", sent=True):
        self.code = code
        self.sent = sent
        super().__init__(message)


def _refused():
    raise Refused()


def _plan_item_allowed(item):
    """True when an input item is exactly one of the three shapes a plan body may carry."""
    if not isinstance(item, dict):
        return False
    keys = set(item)
    if keys == {"role", "content"}:
        if item["role"] not in ("user", "assistant"):
            return False
        content = item["content"]
        if not isinstance(content, list):
            return False
        for part in content:
            if not isinstance(part, dict) or set(part) != {"type", "text"}:
                return False
            if part["type"] not in ("input_text", "output_text"):
                return False
            if not isinstance(part["text"], str):
                return False
        return True
    if keys == {"type", "call_id", "name", "arguments"}:
        if item["type"] != "function_call":
            return False
        if not isinstance(item["call_id"], str):
            return False
        if not isinstance(item["name"], str):
            return False
        if not isinstance(item["arguments"], str):
            return False
        return True
    if keys == {"type", "call_id", "output"}:
        if item["type"] != "function_call_output":
            return False
        if not isinstance(item["call_id"], str):
            return False
        if not isinstance(item["output"], str):
            return False
        return True
    return False


def _plan_body_allowed(body):
    """True when a chatgpt-plan body holds exactly what gt_farm_adapters._build_plan emits."""
    if not isinstance(body, dict):
        return False
    for key in body:
        if key not in PLAN_KEYS:
            return False
    for key in ("model", "input", "stream", "store"):
        if key not in body:
            return False
    if not isinstance(body["model"], str) or not body["model"]:
        return False
    if not isinstance(body["input"], list):
        return False
    if body["stream"] is not True or body["store"] is not False:
        return False
    if "instructions" in body and not isinstance(body["instructions"], str):
        return False
    for item in body["input"]:
        if not _plan_item_allowed(item):
            return False
    if "tools" in body:
        tools = body["tools"]
        if not isinstance(tools, list):
            return False
        for tool in tools:
            if not isinstance(tool, dict):
                return False
            if set(tool) != {"type", "name", "description", "parameters", "strict"}:
                return False
            if tool["type"] != "function":
                return False
            if not isinstance(tool["name"], str) or not tool["name"]:
                return False
            if not isinstance(tool["description"], str):
                return False
            if not isinstance(tool["parameters"], dict):
                return False
            if tool["strict"] is not False:
                return False
    if "tool_choice" in body:
        choice = body["tool_choice"]
        if isinstance(choice, str):
            if choice not in ("auto", "none", "required"):
                return False
        elif isinstance(choice, dict):
            if set(choice) != {"type", "name"}:
                return False
            if choice["type"] != "function":
                return False
            if not isinstance(choice["name"], str) or not choice["name"]:
                return False
        else:
            return False
    return True


def check_route(signed_base_url, connection, api="openai-chat"):
    """-> True for the ChatGPT plan's api, else False, when LOTR's registry holds `connection` for exactly this address and
    api now. Refused otherwise. Files only: the Farming page asks the same question before it calls an engine usable."""
    if api not in OPS or not isinstance(signed_base_url, str) or not signed_base_url:
        _refused()

    entry = HF.lotr_entry({
        "name": connection,
        "transport": "lotr",
        "connection": connection,
    })
    if not isinstance(entry, dict):
        _refused()

    try:
        signed_base = signed_base_url.rstrip("/")
        entry_base = entry["base_url"].rstrip("/")
        hostname = urlsplit(signed_base_url).hostname
        hosts = entry["hosts"]
    except (KeyError, TypeError, ValueError):
        _refused()

    if not signed_base or entry_base != signed_base or not hostname:
        _refused()
    if not isinstance(hosts, list) or any(host != hostname for host in hosts):
        _refused()
    plan = api == "chatgpt-plan"
    if bool(entry.get("signin")) is not plan or (entry.get("reply_stream") or "") != (PLAN_STREAM if plan else ""):
        _refused()
    return plan


def _validated_body(frozen, signed_base_url, connection, api="openai-chat"):
    plan = check_route(signed_base_url, connection, api)

    if not isinstance(frozen, bytes):
        _refused()
    try:
        body = json.loads(frozen)
    except (TypeError, ValueError, UnicodeError):
        _refused()
    if not isinstance(body, dict):
        _refused()
    if plan:
        if not _plan_body_allowed(body):
            _refused()
    elif body.get("stream"):
        _refused()
    return body


def plan_final(resp):
    """Convert LOTR's final Responses object for a chatgpt-plan call into openai-chat reply shape."""
    if not isinstance(resp, dict):
        raise Failed("bad_reply")
    status = resp.get("status")
    if status not in ("completed", "incomplete"):
        raise Failed("bad_reply")

    output = resp.get("output")
    items = output if isinstance(output, list) else []

    text = ""
    calls = []
    for item in items:
        if not isinstance(item, dict):
            continue
        kind = item.get("type")
        if kind == "message":
            content = item.get("content")
            if not isinstance(content, list):
                continue
            for part in content:
                if not isinstance(part, dict) or part.get("type") != "output_text":
                    continue
                chunk = part.get("text")
                if isinstance(chunk, str):
                    text += chunk
        elif kind == "function_call":
            calls.append(item)

    finish = "stop"
    if status == "incomplete":
        details = resp.get("incomplete_details")
        reason = details.get("reason") if isinstance(details, dict) else None
        if not isinstance(reason, str):
            reason = None
        if reason is None:
            finish = "length"
        elif reason in PLAN_FINISH:
            finish = PLAN_FINISH[reason]
        else:
            finish = reason[:40]

    message = {"role": "assistant", "content": text}
    if finish == "stop" and calls:
        tool_calls = []
        for item in calls:
            call_id = item.get("call_id")
            name = item.get("name")
            arguments = item.get("arguments")
            if not isinstance(call_id, str) or not isinstance(name, str) or not isinstance(arguments, str):
                raise Failed("bad_reply")
            tool_calls.append({
                "id": call_id,
                "type": "function",
                "function": {"name": name, "arguments": arguments},
            })
        message["tool_calls"] = tool_calls
        finish = "tool_calls"

    result = {"choices": [{"index": 0, "message": message, "finish_reason": finish}]}

    model = resp.get("model")
    if isinstance(model, str) and model:
        result["model"] = model

    usage_src = resp.get("usage")
    usage = {}
    if isinstance(usage_src, dict):
        for src_key, dst_key in (("input_tokens", "prompt_tokens"), ("output_tokens", "completion_tokens")):
            value = usage_src.get(src_key)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                usage[dst_key] = value
        input_details = usage_src.get("input_tokens_details")
        if isinstance(input_details, dict):
            cached_tokens = input_details.get("cached_tokens")
            if isinstance(cached_tokens, int) and not isinstance(cached_tokens, bool) and cached_tokens >= 0:
                usage["cached_tokens"] = cached_tokens
    if usage:
        result["usage"] = usage
    return result


WAIT_CAP_S = 3600           # LOTR reports no longer wait than this (upstream.RETRY_AFTER_MAX_S)


def _limit(status, wait):
    """-> {"reset_at": epoch seconds} for a 429 that said how long to wait (`wait`: LOTR's retry_after_s), else None. A
    wait at LOTR's cap only says "an hour or more", so it is no reset time."""
    if status == 429 and type(wait) is int and 0 < wait < WAIT_CAP_S:
        return {"reset_at": int(time.time()) + wait}
    return None


def upstream(client, connection, frozen, signed_base_url, timeout_s, api="openai-chat", dispatch=None):
    """-> (200, the reply object) or (the provider's status, _limit's reset time or None). For api "chatgpt-plan" the
    object is the chat-shaped reply built from the final response LOTR kept from the stream. Refused = nothing was
    sent."""
    body = _validated_body(frozen, signed_base_url, connection, api)

    params = {
        "tool": "call_write",
        "connection": connection,
        "op": OPS[api],
        "args": body,
        "timeout_s": timeout_s,
        "max_result_chars": 600000,          # owner 2026-12-10: a 219,976 reply was thrown away at 200000
    }
    if dispatch is not None:
        params["dispatch"] = dispatch

    try:
        reply = client.request("call", params)
    except Exception as exc:
        status = getattr(exc, "upstream_status", None)
        if isinstance(status, int):
            return status, _limit(status, getattr(exc, "retry_after_s", None))
        raise Failed(getattr(exc, "code", None) or "error")

    if not isinstance(reply, dict):
        raise Failed("bad_reply")

    if reply.get("ok") is False:
        error = reply["error"]
        status = error.get("upstream_status")
        if isinstance(status, int):
            return status, _limit(status, error.get("retry_after_s"))
        code = error.get("code") or "error"
        if dispatch is not None:
            m = re.match(r"^http_([1-5][0-9]{2})$", code) if isinstance(code, str) else None
            if m:
                return int(m.group(1)), None
            sent = error.get("sent") is not False
            raise Failed(code, sent=sent)
        raise Failed(code)

    if reply.get("withheld"):
        raise Withheld()

    if reply.get("truncated"):
        failed = Failed("truncated")
        failed.chars = reply.get("original_chars")      # the size before LOTR cut it, for the broker's message
        raise failed

    data = reply.get("data")
    if not isinstance(data, dict):
        raise Failed("bad_reply")

    if api == "chatgpt-plan":
        return 200, plan_final(data)
    return 200, data
