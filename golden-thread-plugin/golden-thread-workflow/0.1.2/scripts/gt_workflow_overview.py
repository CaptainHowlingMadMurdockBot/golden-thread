#!/usr/bin/env python3
"""gt_workflow_overview.py -- the gt-console tile for Workflows (design 24), printed as one JSON object.

Read-only: no network, no subprocess, no writes. The logic lives in gt_workflow_ui.overview_figures; this
script does not start that page's watchdog or run its main.
"""
import json
import os
import sys

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)


def main():
    try:
        import gt_workflow as wf
        import gt_workflow_ui as ui
        out = ui.overview_figures(wf)
    except (Exception, SystemExit) as e:                          # noqa: BLE001 -- the tile reads "unknown"
        out = {"schema": 1, "tile": {"state": "unknown", "figure": "unavailable",
                                      "label": "the workflows could not be read (%s); try again, or run /gt:gt-doctor" % type(e).__name__},
               "items": [], "more": 0}
    sys.stdout.write(json.dumps(out, ensure_ascii=False, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
