#!/usr/bin/env python3
"""gt_farm_adapters.py -- the farm's ONE request/reply adapter table (gt-farm, gt 0.22.0). Standard library only.

A service-table row's `api` column (default `openai-chat`) names how a model speaks. Each adapter says:

    build(messages, params) -> args     the request arguments for a chat message list; `params` may carry
                                        temperature, max_tokens, model and json_schema
    select                              the LOTR `select` string that keeps the reply, its token counts and
                                        its stop reason (finish_of) only
    input_names                         the input names that identify a chat operation in discovery
    parse(data) -> (text, in_tokens, out_tokens, model)
                                        raises ReplyShape when the reply is not in this API's shape; a token
                                        count the reply does not carry is None (the caller estimates it)
    supports                            {json_schema, tools, stream}: what the API can do, said once
    schema_input                        the operation input that carries a bound schema (where supports.json_schema)
    direct, path(engine), headers(key)  whether the farm can call this API on a base_url itself, the URL path under
                                        the base_url, and the auth/version headers (the key is only ever put in a
                                        header, never in a URL, a log or a ledger line)

A new provider is one adapter in ADAPTERS and nothing else. An `api` value that is not in the table is refused
by name (UnknownApi), never guessed from a model name or a URL. `choices[0].message.content` is read here and
nowhere else in the farm: the direct wire, the relay and the LOTR path all parse through `parse`.

gt core keeps its own reply seam (gt_model_calibrate.REPLY_ADAPTERS) because core may not import an optional
module; tests/test_farm_adapters.py asserts the two agree on every shape they both name.
"""
import json

DEFAULT_API = "openai-chat"
DEFAULT_MAX_TOKENS = 1024        # for an API that insists on max_tokens when the caller named none


class UnknownApi(ValueError):
    """The service row names an `api` this table does not have."""


class ReplyShape(ValueError):
    """The reply is not in the shape its adapter reads."""


def _split(messages):
    """-> (system text, the rest): system messages joined, every other message in order."""
    system = "\n\n".join(str(m.get("content") or "") for m in messages if m.get("role") == "system")
    return system, [m for m in messages if m.get("role") != "system"]


def _count(v):
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _blocks_text(blocks):
    """The text of a list of content blocks ({type?, text}); blocks of another type are skipped."""
    return "".join(str(b.get("text", "")) for b in blocks
                   if isinstance(b, dict) and b.get("type", "text") == "text")


# ---- openai-chat ------------------------------------------------------------------------------

def _build_openai(messages, params):
    args = {"messages": list(messages)}
    for k in ("temperature", "max_tokens", "model"):
        if params.get(k) is not None:
            args[k] = params[k]
    if params.get("max_tokens") is not None:        # newer OpenAI-compatible models reject `max_tokens` and want this
        args["max_completion_tokens"] = params["max_tokens"]       # one; older ones ignore it, so both go, equal
    if params.get("json_schema"):
        args["response_format"] = {"type": "json_schema",
                                   "json_schema": {"name": "return_contract", "schema": params["json_schema"]}}
    if params.get("tools"):                         # OpenAI function tools; role 'tool' and 'tool_calls' messages go through as given
        args["tools"] = params["tools"]
        if params.get("tool_choice") is not None:
            args["tool_choice"] = params["tool_choice"]
    return args


def _full_openai(data):
    """-> the whole reply of one chat turn: text, tool_calls [{id, name, arguments (raw JSON string)}], reasoning,
    finish_reason, in_tokens, out_tokens, reasoning_tokens, cost_usd (None when the reply carries none), model."""
    try:
        choice = data["choices"][0]
        msg = choice["message"]
        usage = data.get("usage") or {}
        model = data.get("model")
    except (KeyError, IndexError, TypeError, AttributeError):
        raise ReplyShape("no choices[0].message in the reply")
    calls = []
    for c in (msg.get("tool_calls") or []):
        fn = c.get("function") or {} if isinstance(c, dict) else {}
        args = fn.get("arguments")
        calls.append({"id": str(c.get("id") or ""), "name": str(fn.get("name") or ""),
                      "arguments": args if isinstance(args, str) else json.dumps(args if args is not None else {})})
        # Gemini sends a thought signature here and refuses the next turn (HTTP 400) unless it comes back
        if isinstance(c, dict) and isinstance(c.get("extra_content"), dict):
            calls[-1]["extra_content"] = c["extra_content"]
    reasoning = msg.get("reasoning_content") or msg.get("reasoning") or ""
    details = usage.get("completion_tokens_details") or {}
    cost = usage.get("cost")
    return {"text": msg.get("content") or "", "tool_calls": calls,
            "reasoning": reasoning if isinstance(reasoning, str) else "",
            "finish_reason": choice.get("finish_reason"),
            "in_tokens": _count(usage.get("prompt_tokens")), "out_tokens": _count(usage.get("completion_tokens")),
            "reasoning_tokens": _count(details.get("reasoning_tokens")) or 0,
            "cost_usd": float(cost) if isinstance(cost, (int, float)) and not isinstance(cost, bool) else None,
            "model": model}


def _parse_openai(data):
    try:
        msg = data["choices"][0]["message"]
    except (KeyError, IndexError, TypeError, AttributeError):
        raise ReplyShape("no choices[0].message.content in the reply")
    if not isinstance(msg, dict):
        raise ReplyShape("no choices[0].message.content in the reply")
    try:
        text = data["choices"][0]["message"]["content"]
    except KeyError:
        text = ""                                  # a message object without content is an empty answer
    usage = data.get("usage") or {}
    model = data.get("model")
    return text or "", _count(usage.get("prompt_tokens")), _count(usage.get("completion_tokens")), model


# ---- anthropic-messages -----------------------------------------------------------------------

def _build_anthropic(messages, params):
    system, rest = _split(messages)
    args = {"messages": rest, "max_tokens": params.get("max_tokens") or DEFAULT_MAX_TOKENS}
    if system:
        args["system"] = system
    for k in ("temperature", "model"):
        if params.get(k) is not None:
            args[k] = params[k]
    return args


def _parse_anthropic(data):
    try:
        text = _blocks_text(data["content"])
        usage = data.get("usage") or {}
        model = data.get("model")
    except (KeyError, TypeError, AttributeError):
        raise ReplyShape("no content[].text in the reply")
    return text, _count(usage.get("input_tokens")), _count(usage.get("output_tokens")), model


# ---- gemini-generate --------------------------------------------------------------------------

def _build_gemini(messages, params):
    system, rest = _split(messages)
    args = {"contents": [{"role": "model" if m.get("role") == "assistant" else "user",
                          "parts": [{"text": str(m.get("content") or "")}]} for m in rest]}
    if system:
        args["systemInstruction"] = {"parts": [{"text": system}]}
    cfg = {}
    if params.get("temperature") is not None:
        cfg["temperature"] = params["temperature"]
    if params.get("max_tokens"):
        cfg["maxOutputTokens"] = params["max_tokens"]
    if params.get("json_schema"):
        cfg.update(responseMimeType="application/json", responseSchema=params["json_schema"])
    if cfg:
        args["generationConfig"] = cfg
    if params.get("model") is not None:             # a path placeholder in the connection's operation
        args["model"] = params["model"]
    return args


def _parse_gemini(data):
    try:
        text = "".join(str(p.get("text", "")) for p in data["candidates"][0]["content"]["parts"])
        usage = data.get("usageMetadata") or {}
        model = data.get("modelVersion")
    except (KeyError, IndexError, TypeError, AttributeError):
        raise ReplyShape("no candidates[0].content.parts[].text in the reply")
    return text, _count(usage.get("promptTokenCount")), _count(usage.get("candidatesTokenCount")), model


# ---- mcp-text ---------------------------------------------------------------------------------

def _build_mcp(messages, params):
    """A model behind an MCP tool takes one prompt: strict tool schemas refuse anything else, so the roles
    are folded into the text and no sampling arguments are sent."""
    system, rest = _split(messages)
    parts = ([system] if system else []) + [str(m.get("content") or "") for m in rest]
    return {"prompt": "\n\n".join(parts)}


def _parse_mcp(data):
    try:
        if data.get("isError"):
            raise ReplyShape("the MCP tool reported an error result")
        text = _blocks_text(data["content"])
    except (KeyError, TypeError, AttributeError):
        raise ReplyShape("no content[] text blocks in the MCP tool result")
    return text, None, None, None


# ---- chatgpt-plan -----------------------------------------------------------------------------
# OpenAI's Responses API on the owner's ChatGPT plan (gt_chatgpt_login.py signs in; the row's key source is `chatgpt-plan`).
# The endpoint streams, so the broker reads the event stream (gt_farm_broker.plan_reply) and hands back an
# openai-chat-shaped object. No schema binding: the reply is checked against the packet's text contract.
# Tools (0.23.0): only the broker's grade sends them. It runs the loop in the openai-chat shape, so its checks read
# that, and freezes it through _build_plan here. No session-side route may treat this API as tool-capable
# (supports tools False).

def _build_plan(messages, params):
    system, rest = _split(messages)
    inp = []
    for m in rest:
        if m.get("role") == "tool":
            inp.append({"type": "function_call_output", "call_id": str(m.get("tool_call_id") or ""),
                        "output": str(m.get("content") or "")})
            continue
        role = "assistant" if m.get("role") == "assistant" else "user"
        kind = "output_text" if role == "assistant" else "input_text"
        calls = m.get("tool_calls") or []
        if m.get("content") or not calls:
            inp.append({"role": role, "content": [{"type": kind, "text": str(m.get("content") or "")}]})
        for c in calls:
            fn = c.get("function") or {}
            inp.append({"type": "function_call", "call_id": str(c.get("id") or ""), "name": str(fn.get("name") or ""),
                        "arguments": str(fn.get("arguments") or "{}")})
    args = {"instructions": system or "You are a careful assistant.", "input": inp, "store": False, "stream": True}
    if params.get("tools"):                         # this API's function tool is flat; strict off: the schemas are chat's
        args["tools"] = [{"type": "function", "name": t["function"]["name"],
                          "description": t["function"].get("description") or "",
                          "parameters": t["function"].get("parameters") or {"type": "object", "properties": {}},
                          "strict": False} for t in params["tools"]]
        if params.get("tool_choice") is not None:
            args["tool_choice"] = params["tool_choice"]
    if params.get("model") is not None:
        args["model"] = params["model"]
    return args


def _parse_plan(data):
    try:
        text = str(data["text"])
        usage = data.get("usage") or {}
        model = data.get("model")
    except (KeyError, TypeError, AttributeError):
        raise ReplyShape("no text in the plan stream's result")
    return text, _count(usage.get("input_tokens")), _count(usage.get("output_tokens")), model


# ---- gemini-image, gemini-audio, gemini-video -------------------------------------------------
# The wire shape is from the provider's public documentation and is not yet confirmed against a live endpoint.
# Media replies hand back text only: never the picture or sound bytes, never a video uri.

def _media_build(kind):
    def build(messages, params):
        import gt_farm_media as M
        return M.wire_body(messages, params.get("model"), kind, params.get("limits"))
    return build


def _media_reply_parts(data, kind):
    import gt_farm_media as M
    try:
        return M.reply_parts(data, kind)
    except M.MediaError as e:
        # Keep adapters compatible with the pre-mediawire image-only helper while audio/video
        # support is being merged into gt_farm_media.
        if kind == "image" or str(e) != "Only the image kind is supported.":
            raise
        if not isinstance(data, dict) or not isinstance(data.get("steps"), list):
            raise M.MediaError("The response has no steps list.")
        media = None
        chunks = []
        for step in data["steps"]:
            if not isinstance(step, dict):
                raise M.MediaError("A response step is malformed.")
            if step.get("type") != "model_output":
                continue
            content = step.get("content")
            if not isinstance(content, list):
                raise M.MediaError("A response step has malformed content.")
            for part in content:
                if not isinstance(part, dict):
                    raise M.MediaError("A response part is malformed.")
                part_type = part.get("type")
                if part_type == kind:
                    value = part.get("data") if kind == "audio" else part.get("uri")
                    if not isinstance(value, str) or not value:
                        raise M.MediaError("A media part has invalid data.")
                    if media is not None:
                        raise M.MediaError("More than one media part was returned.")
                    media = value
                elif part_type == "text":
                    value = part.get("text")
                    if not isinstance(value, str):
                        raise M.MediaError("A text part has invalid text.")
                    chunks.append(value)
        if media is None:
            raise M.MediaError("No media data was returned.")
        return media, "".join(chunks)[:M.TEXT_CAP]


def _media_parse(kind):
    def parse(data):
        import gt_farm_media as M
        if not isinstance(data, dict):
            raise ReplyShape("the reply is not a dictionary")
        try:
            _, text = _media_reply_parts(data, kind)
            model = data.get("model")
        except M.MediaError as e:
            raise ReplyShape(str(e))
        return text, None, None, model
    return parse


_build_gemini_image, _parse_gemini_image = _media_build("image"), _media_parse("image")
_build_gemini_audio, _parse_gemini_audio = _media_build("audio"), _media_parse("audio")
_build_gemini_video, _parse_gemini_video = _media_build("video"), _media_parse("video")


def _goog_key(key):
    return {"x-goog-api-key": key} if key else {}


def _bearer(key):
    return {"Authorization": "Bearer " + key} if key else {}


class Adapter(object):
    def __init__(self, name, build, select, input_names, parse, supports, schema_input=None, direct=False,
                 path=None, headers=_bearer, model_in_path=False, parse_full=None):
        self.name, self.build, self.select, self.parse = name, build, select, parse
        self.parse_full = parse_full
        self.input_names = frozenset(input_names)
        self.supports = dict({"json_schema": False, "tools": False, "stream": False}, **supports)
        self.schema_input, self.direct, self.model_in_path = schema_input, bool(direct), model_in_path
        self._path, self.headers = path, headers

    def path(self, engine):
        """-> the URL path under the engine's base_url ('' when this API has no direct support)."""
        if not self.direct or not self._path:
            return ""
        from urllib.parse import quote
        return self._path.format(model=quote(str(engine.get("model") or ""), safe=""))


ADAPTERS = {a.name: a for a in (
    Adapter("openai-chat", _build_openai, "choices[].message.content,choices[].finish_reason,usage,model", ("messages",), _parse_openai,
            {"json_schema": True, "tools": True, "stream": True}, schema_input="response_format", direct=True,
            path="/chat/completions", parse_full=_full_openai),
    Adapter("anthropic-messages", _build_anthropic, "content[].text,stop_reason,usage,model", ("messages",), _parse_anthropic,
            {"tools": False, "stream": True}, direct=True, path="/v1/messages",
            headers=lambda key: dict({"anthropic-version": "2023-06-01"}, **({"x-api-key": key} if key else {}))),
    Adapter("gemini-generate", _build_gemini, "candidates[].content.parts[].text,candidates[].finishReason,usageMetadata,modelVersion",
            ("contents",), _parse_gemini, {"json_schema": True, "tools": False, "stream": True},
            schema_input="generationConfig", direct=True, path="/models/{model}:generateContent",
            headers=lambda key: {"x-goog-api-key": key} if key else {}, model_in_path=True),
    Adapter("chatgpt-plan", _build_plan, "text,usage,model", ("messages",), _parse_plan,
            {"json_schema": False, "tools": False, "stream": True}, direct=True, path="/responses"),
    Adapter("mcp-text", _build_mcp, "content,isError", ("prompt",), _parse_mcp, {}),
)}

# the media adapters are kept out of ADAPTERS: only the text apis are the service table, but get() finds them by
# name. Audio and video share the picture row's path and headers.
MEDIA_ADAPTERS = {a.name: a for a in (
    Adapter(name, build, "steps,model", ("input",), parse,
            {"json_schema": False, "tools": False, "stream": False},
            direct=True, path="/interactions", headers=_goog_key)
    for name, build, parse in (
        ("gemini-image", _build_gemini_image, _parse_gemini_image),
        ("gemini-audio", _build_gemini_audio, _parse_gemini_audio),
        ("gemini-video", _build_gemini_video, _parse_gemini_video),
    ))}

# the only apis that do not produce text
MEDIA_APIS = {"gemini-image": "image", "gemini-audio": "audio", "gemini-video": "video"}


def produces(api):
    """-> "image", "audio", "video" for the three media apis, "text" for everything else."""
    if not api:
        return "text"
    return MEDIA_APIS.get(api.strip().lower(), "text")


# ---- why the engine stopped -------------------------------------------------------------------

_LENGTH = {"length", "max_tokens", "max_output_tokens", "model_length"}


def finish_of(api, resp):
    """-> "length" when the engine stopped because it ran out of completion tokens, "stop" when it ended on
    its own, any other reason lower-cased as the API names it, or None when the reply does not say. Never
    raises. A reasoning engine can spend the whole cap thinking and answer nothing: this is how the farm
    tells a cut reply from a finished one."""
    try:
        if api == "anthropic-messages":
            raw = resp.get("stop_reason")
        elif api == "gemini-generate":
            raw = resp["candidates"][0].get("finishReason")
        elif api == "openai-chat" or not api:
            raw = resp["choices"][0].get("finish_reason")
        else:
            return None
    except (KeyError, IndexError, TypeError, AttributeError):
        return None
    if not isinstance(raw, str) or not raw.strip():
        return None
    raw = raw.strip().lower()
    if raw in _LENGTH:
        return "length"
    if raw in ("stop", "end_turn", "stop_sequence"):
        return "stop"
    return raw


def get(api):
    """-> the adapter for a row's `api` ('' or None is the default). An unknown name is refused, naming it and
    the names that exist."""
    name = (api or DEFAULT_API).strip().lower() if isinstance(api, str) or api is None else str(api)
    if name in MEDIA_ADAPTERS:
        return MEDIA_ADAPTERS[name]
    try:
        return ADAPTERS[name or DEFAULT_API]
    except KeyError:
        raise UnknownApi("unknown api %r; the farm speaks %s"
                         % (name, ", ".join(sorted(tuple(ADAPTERS) + tuple(MEDIA_ADAPTERS)))))


def agent_capable(api):
    """-> True when the farm can run this API as a tool-using agent: the adapter says it supports tools AND it can
    parse a whole reply (parse_full). UnknownApi for a name the table does not have."""
    a = get(api)
    return bool(a.supports.get("tools")) and callable(a.parse_full)
