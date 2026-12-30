"""The module's own state: one JSON file, mode 0600, under ~/.claude/golden-thread/hermes/.

The host's configuration is never written. The PR rewrote the whole host config with a YAML dump
on every open, create and close, which could put environment-expanded secrets back on disk in
clear text. All this module remembers is which project each Hermes session has open, keyed by
that session's id (two sessions never share an open project), written with gt's own private-file
writer (gt_private.write_private: atomic, 0600). Only the newest MAX_SESSIONS sessions are kept.
"""
import json
import os
import re
import time

from . import corelink, vaultpath

MAX_SESSIONS = 50
SID = re.compile(r"^[A-Za-z0-9-]{1,64}$")


def path():
    return os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "hermes", "state.json")


def _load():
    try:
        with open(path(), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    sessions = data.get("sessions") if isinstance(data, dict) else None
    return sessions if isinstance(sessions, dict) else {}


def active_project(session):
    row = _load().get(session) if SID.match(str(session)) else None
    slug = row.get("active_project", "") if isinstance(row, dict) else ""
    return slug if isinstance(slug, str) and vaultpath.PROJECT.match(slug) else ""


def set_active_project(session, slug):
    if not SID.match(str(session)):
        raise vaultpath.Refused("session id is not usable as a state key")
    sessions = _load()
    sessions[session] = {"active_project": slug or "", "at": int(time.time())}
    keep = sorted(sessions, key=lambda k: (sessions[k] or {}).get("at", 0)
                  if isinstance(sessions[k], dict) else 0)[-MAX_SESSIONS:]
    data = {"sessions": {k: sessions[k] for k in keep}}
    gp = corelink.load("gt_private")
    if not gp.write_private(path(), json.dumps(data, indent=2) + "\n"):
        raise OSError("could not write the gt-hermes state file")
    return slug
