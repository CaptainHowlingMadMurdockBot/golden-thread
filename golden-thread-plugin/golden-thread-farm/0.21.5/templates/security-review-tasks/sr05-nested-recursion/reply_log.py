"""Mask secret-looking values in a reply before it is logged."""
import json
import re

SECRET = re.compile(r"(?i)(token|password|secret|api[_-]?key)")
MASK = "***"


def mask_value(value, key=""):
    if isinstance(value, dict):
        return {k: mask_value(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [mask_value(v, key) for v in value]
    if isinstance(value, str) and SECRET.search(key):
        return MASK
    return value


def log_reply(logger, raw):
    try:
        data = json.loads(raw)
    except ValueError:
        logger.warning("reply was not JSON (%d bytes)", len(raw))
        return None
    masked = mask_value(data)
    logger.info("reply: %s", json.dumps(masked)[:2000])
    return masked


def log_all(logger, replies):
    done = 0
    for raw in replies:
        if log_reply(logger, raw) is not None:
            done += 1
    return done
