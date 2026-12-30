#!/usr/bin/env python3
"""gt_route_kind.py: is this session's main model Claude? (0.23.0). Standard library only.

Derived from the environment the session started with and stored nowhere. The route is "other" only when BOTH hold:
ANTHROPIC_BASE_URL points at this machine (a translator or a local engine) and ANTHROPIC_MODEL names a model that is
not a Claude one. Anything else, including anything unreadable, is "claude", so a hook then behaves as it always did.
Used only to switch off hooks that price or advise on Claude models; no guard or gate asks it.
"""
import os
import urllib.parse

LOOPBACK = ("127.0.0.1", "localhost", "::1")
CLAUDE_WORDS = ("claude", "anthropic", "opus", "sonnet", "haiku", "fable")


def route(env=None):
    """-> {"kind": "claude"} or {"kind": "other", "provider", "model", "billing": "plan" | "local" | "key"}."""
    env = os.environ if env is None else env
    try:
        url = urllib.parse.urlsplit(env.get("ANTHROPIC_BASE_URL") or "")
        model = env.get("ANTHROPIC_MODEL") or ""
        if (url.scheme not in ("http", "https") or url.hostname not in LOOPBACK or not model
                or any(w in model.lower() for w in CLAUDE_WORDS)):
            return {"kind": "claude"}
        provider = url.path.strip("/").split("/")[0]
        billing = {"chatgpt": "plan", "ollama": "local"}.get(provider, "key")
        return {"kind": "other", "provider": provider, "model": model, "billing": billing}
    except Exception:                                        # noqa: BLE001 -- unknown: behave as on Claude
        return {"kind": "claude"}


def not_claude(env=None):
    return route(env)["kind"] == "other"
