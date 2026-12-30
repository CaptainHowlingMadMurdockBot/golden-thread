"""gt_farm_media: turn farm packets into media requests and read media replies."""

import re

PROMPT_CAP = {"image": 4000, "audio": 1200, "video": 4000}

TEXT_CAP = 4096

OUTLINE_CAP = 1000

# Only Kore is held here: the rest are added from the provider's page.
VOICES = ("Kore",)

_KINDS = ("image", "audio", "video")

_SIZES = ("1K", "2K")

_RESOLUTIONS = ("360p", "720p", "1080p")

_SECONDS = tuple(str(n) for n in range(3, 11))

_ALLOWED = {
    "image": {
        "size": _SIZES,
        "aspect": ("1:1", "16:9"),
        "format": ("png",),
    },
    "audio": {
        "voice": VOICES,
        "format": ("wav",),
    },
    "video": {
        "seconds": _SECONDS,
        "resolution": _RESOLUTIONS,
        "aspect": ("16:9", "9:16"),
        "format": ("mp4",),
    },
}

_DEFAULTS = {
    "image": {"size": "1K", "aspect": "1:1", "format": "png"},
    "audio": {"voice": "Kore", "format": "wav"},
    "video": {
        "seconds": "5",
        "resolution": "720p",
        "aspect": "16:9",
        "format": "mp4",
    },
}

_LIMIT_ORDER = {"image_size": _SIZES, "video_resolution": _RESOLUTIONS}

_LIMIT_DEFAULTS = {"image_size": "1K", "video_resolution": "720p"}

_AUDIO_MOST_SECONDS = 110

_KEY_RE = re.compile(r"[A-Za-z0-9_]{1,40}")

_OUTLINE_DEPTH = 12


class MediaError(ValueError):
    """Raised when a media packet or a reply is malformed."""


def _check_kind(kind):
    if not isinstance(kind, str) or kind not in _KINDS:
        raise MediaError("The kind is not supported.")


def _limits(limits):
    """Return the checked limits, with the defaults for None."""
    result = dict(_LIMIT_DEFAULTS)
    if limits is None:
        return result
    if not isinstance(limits, dict):
        raise MediaError("The limits must be a dictionary.")
    for key, value in limits.items():
        if not isinstance(key, str) or key not in _LIMIT_ORDER:
            raise MediaError("A limit is not in the closed list.")
        if not isinstance(value, str) or value not in _LIMIT_ORDER[key]:
            raise MediaError("A limit value is not allowed.")
        result[key] = value
    return result


def _within(value, limit, order):
    """Return the limit for a missing value, or the value if not above it."""
    if value is None:
        return limit
    if order.index(value) > order.index(limit):
        raise MediaError("A media option value is above the limit.")
    return value


def _sections(text):
    """Return a mapping of section name to section body."""
    if not isinstance(text, str):
        raise MediaError("The packet text must be a string.")
    sections = {}
    name = None
    body = []
    for line in text.splitlines():
        if line.startswith("### "):
            if name is not None:
                sections[name] = "\n".join(body)
            heading = line[4:].strip()
            if not heading:
                raise MediaError("A section heading has no name.")
            name = heading.split()[0]
            if name in sections:
                raise MediaError("A section name is repeated.")
            body = []
        elif name is not None:
            body.append(line)
    if name is not None:
        sections[name] = "\n".join(body)
    return sections


def _explicit(text, kind):
    """Return only the media options the packet itself sets."""
    allowed = _ALLOWED[kind]
    body = _sections(text).get("MEDIA")
    result = {}
    if body is None:
        return result
    for raw in body.splitlines():
        line = raw.strip()
        if not line:
            continue
        if ":" not in line:
            raise MediaError("A media option line is malformed.")
        key, value = line.split(":", 1)
        key = key.strip()
        value = value.strip()
        if key not in allowed:
            raise MediaError("A media option is not in the closed list.")
        if key in result:
            raise MediaError("A media option is repeated.")
        if value not in allowed[key]:
            raise MediaError("A media option value is not allowed.")
        result[key] = value
    return result


def options(text, kind):
    """Return the closed set of media options for the packet."""
    _check_kind(kind)
    result = dict(_DEFAULTS[kind])
    result.update(_explicit(text, kind))
    return result


def prompt(text, kind):
    """Return the stripped text of the inputs section."""
    _check_kind(kind)
    sections = _sections(text)
    if "INPUTS" not in sections:
        raise MediaError("The inputs section is missing.")
    body = sections["INPUTS"].strip()
    if not body:
        raise MediaError("The inputs section is empty.")
    if len(body) > PROMPT_CAP[kind]:
        raise MediaError("The inputs text is too long.")
    return body


def wire_body(messages, model, kind="image", limits=None):
    """Return the request body built from the last user message."""
    _check_kind(kind)
    caps = _limits(limits)
    if not isinstance(messages, (list, tuple)):
        raise MediaError("The messages must be a list.")
    content = None
    found = False
    for message in messages:
        if not isinstance(message, dict):
            continue
        if message.get("role") == "user":
            content = message.get("content")
            found = True
    if not found:
        raise MediaError("There is no user message.")
    if not isinstance(content, str):
        raise MediaError("The user message has no text.")
    chosen = _explicit(content, kind)
    opts = dict(_DEFAULTS[kind])
    opts.update(chosen)
    if kind == "image":
        size = _within(chosen.get("size"), caps["image_size"], _SIZES)
    elif kind == "video":
        resolution = _within(
            chosen.get("resolution"), caps["video_resolution"], _RESOLUTIONS
        )
    body = {"model": model, "input": prompt(content, kind)}
    if kind == "image":
        body["response_format"] = {
            "type": "image",
            "mime_type": "image/png",
            "aspect_ratio": opts["aspect"],
            "image_size": size,
        }
    elif kind == "audio":
        body["response_format"] = {
            "type": "audio",
            "mime_type": "audio/wav",
            "sample_rate": 24000,
        }
        body["generation_config"] = {"speech_config": [{"voice": opts["voice"]}]}
    else:
        body["response_format"] = {
            "type": "video",
            "duration": opts["seconds"] + "s",
            "resolution": resolution,
            "aspect_ratio": opts["aspect"],
            "delivery": "uri",
        }
    body["store"] = False
    body["stream"] = False
    body["background"] = False
    return body


def units(wire):
    """Return the billing unit and the most units a request body can use."""
    if not isinstance(wire, dict):
        raise MediaError("The request body must be a dictionary.")
    fmt = wire.get("response_format")
    if not isinstance(fmt, dict):
        raise MediaError("The request body has no response format.")
    kind = fmt.get("type")
    if not isinstance(kind, str):
        raise MediaError("The request body has no media type.")
    if kind == "image":
        size = fmt.get("image_size")
        if not isinstance(size, str):
            raise MediaError("The request body has no known image size.")
        if size == "1K":
            return ("image", 1)
        if size == "2K":
            return ("image-2k", 1)
        raise MediaError("The request body has no known image size.")
    if kind == "audio":
        return ("audio-second", _AUDIO_MOST_SECONDS)
    if kind == "video":
        resolution = fmt.get("resolution")
        if not isinstance(resolution, str) or resolution not in _RESOLUTIONS:
            raise MediaError("The request body has no known video resolution.")
        duration = fmt.get("duration")
        if (
            not isinstance(duration, str)
            or not duration.endswith("s")
            or duration[:-1] not in _SECONDS
        ):
            raise MediaError("The request body has no known video duration.")
        return ("video-second-" + resolution, int(duration[:-1]))
    raise MediaError("The request body has no known media type.")


def _shape(value):
    """Return a type name, with a length or count, and never a value."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    if isinstance(value, str):
        return "str(%d)" % len(value)
    if isinstance(value, dict):
        return "dict(%d)" % len(value)
    if isinstance(value, (list, tuple)):
        return "list(%d)" % len(value)
    return "other"


def outline(resp):
    """Return a bounded outline of key paths, types and string lengths."""
    lines = []
    used = [0]

    def walk(value, path, depth):
        if used[0] > OUTLINE_CAP:
            return
        line = "%s: %s" % (path, _shape(value))
        lines.append(line)
        used[0] += len(line) + 1
        if depth >= _OUTLINE_DEPTH:
            return
        if isinstance(value, dict):
            for key, item in value.items():
                if used[0] > OUTLINE_CAP:
                    break
                if isinstance(key, str) and _KEY_RE.fullmatch(key):
                    name = key
                else:
                    name = "?"
                walk(item, path + "." + name, depth + 1)
        elif isinstance(value, (list, tuple)):
            for index, item in enumerate(value):
                if used[0] > OUTLINE_CAP:
                    break
                walk(item, "%s[%d]" % (path, index), depth + 1)

    walk(resp, "$", 0)
    return "\n".join(lines)[:OUTLINE_CAP]


def reply_parts(resp, kind):
    """Return the media data (a uri for video) and the bounded text of a reply."""
    _check_kind(kind)
    field = "uri" if kind == "video" else "data"
    article = "A" if kind == "video" else "An"
    if not isinstance(resp, dict):
        raise MediaError("The response must be a dictionary.")
    steps = resp.get("steps")
    if not isinstance(steps, list):
        raise MediaError("The response has no steps list.")
    data = None
    chunks = []
    for step in steps:
        if not isinstance(step, dict):
            raise MediaError("A response step is malformed.")
        if step.get("type") != "model_output":
            continue
        content = step.get("content")
        if not isinstance(content, list):
            raise MediaError("A response step has malformed content.")
        for part in content:
            if not isinstance(part, dict):
                raise MediaError("A response part is malformed.")
            part_type = part.get("type")
            if part_type == kind:
                value = part.get(field)
                if not isinstance(value, str) or not value:
                    raise MediaError(
                        "%s %s part has invalid %s." % (article, kind, field)
                    )
                if data is not None:
                    raise MediaError(
                        "More than one %s part was returned." % kind
                    )
                data = value
            elif part_type == "text":
                value = part.get("text")
                if not isinstance(value, str):
                    raise MediaError("A text part has invalid text.")
                chunks.append(value)
    if data is None:
        raise MediaError("No %s data was returned." % kind)
    return data, "".join(chunks)[:TEXT_CAP]
