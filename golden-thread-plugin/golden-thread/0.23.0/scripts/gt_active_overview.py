#!/usr/bin/env python3
"""gt_active_overview.py -- the Dashboard's Active View tile (gt 0.23.0, phase B): ONE JSON object, schema 1.

Read only, like the Active View page's data script it borrows the reader from (gt_active_data.read_active): no network, no
process, no writes, files opened without following links. The figure counts running and waiting items; a decision
waiting for the owner or a journal that cannot be read makes the tile "attention" / "unknown" (never "ok" by silence).
The items list the open questions (at most 50). Anything that fails is an unknown tile saying so.
"""
import json
import os
import sys
import time

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import gt_active_data as D                                   # noqa: E402

MAX_ITEMS = 50


def unknown(why):
    return {"schema": 1, "tile": {"state": "unknown", "figure": "unreadable", "label": D.T(why, 100)},
            "items": [], "more": 0}


def build(home):
    active, src = D.read_active(home, time.time())
    if src["state"] == "unknown":
        return unknown("the GT Live record: " + src["why"])
    if src["state"] in ("absent", "empty"):
        return {"schema": 1, "tile": {"state": "none", "figure": "no work recorded", "label": D.T(src["why"], 100)},
                "items": [], "more": 0}
    c = active["counts"]
    figure = "%d running, %d waiting" % (c["running"], c["waiting"])
    parts = []
    if c["decisions_open"]:
        parts.append("%d question(s) for you" % c["decisions_open"])
    if c["unknown_items"]:
        parts.append("%d item(s) unreadable" % c["unknown_items"])
    parts.append("%d closed, %d not started" % (c["closed"], c["not_started"]))
    state = "attention" if (c["decisions_open"] or c["unknown_items"]) else "information"
    items = [{"state": "attention", "name": D.T(q["question"], 120), "figure": "open",
              "detail": D.T(q["rec"] or "no recommendation stated", 300)}
             for q in active["decisions"] if q["state"] == "open"]
    return {"schema": 1, "tile": {"state": state, "figure": figure, "label": D.T("; ".join(parts), 200)},
            "items": items[:MAX_ITEMS], "more": max(0, len(items) - MAX_ITEMS)}


def main():
    try:
        out = build(os.environ.get("HOME") or os.path.expanduser("~"))
    except Exception as exc:                                # noqa: BLE001 -- the tile says unknown, never crashes
        out = unknown("the GT Live tile failed (%s)" % type(exc).__name__)
    sys.stdout.write(json.dumps(out, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
