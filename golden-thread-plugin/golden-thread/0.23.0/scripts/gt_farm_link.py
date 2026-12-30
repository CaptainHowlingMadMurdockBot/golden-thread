#!/usr/bin/env python3
"""gt_farm_link.py -- how gt core finds the gt-farm module's scripts (0.21.4).

gt-farm is an optional module: it may be off, or not installed. Core never imports it at top level and
never fails because it is missing; it asks this file where its scripts are and gets None when they are
not there. The places, in order: $GT_FARM_SCRIPTS; the module beside this release in a source tree
(`golden-thread-farm/<newest>/scripts`); the plugin cache next to gt (`gt-farm/<newest>/scripts`); the
folder installed_plugins.json names for gt-farm; the stable hooks dir.

    from gt_farm_link import farm_scripts, farm_module, farm_script
"""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
MARKER = "gt_farm_calibration.py"


def _versions(d):
    try:
        names = [v for v in os.listdir(d) if re.fullmatch(r"\d+\.\d+\.\d+", v)]
    except OSError:
        return []
    return sorted(names, key=lambda v: tuple(int(x) for x in v.split(".")), reverse=True)


def farm_scripts(marker=MARKER):
    """-> the gt-farm scripts folder holding `marker`, or None."""
    cands = [os.environ.get("GT_FARM_SCRIPTS")]
    root = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
    for name in ("golden-thread-farm", "gt-farm"):
        cands += [os.path.join(root, name, v, "scripts") for v in _versions(os.path.join(root, name))]
    try:
        with open(os.path.join(os.path.expanduser("~"), ".claude", "plugins", "installed_plugins.json"),
                  encoding="utf-8") as fh:
            ent = (json.load(fh).get("plugins", {}).get("gt-farm@golden-thread-plugin") or [])
        cands += [os.path.join(str(e.get("installPath") or ""), "scripts") for e in ent]
    except (OSError, ValueError, AttributeError):
        pass
    cands.append(os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "hooks"))
    return next((c for c in cands if c and os.path.isfile(os.path.join(c, marker))), None)


def module_scripts(names, plugin_key, marker):
    """-> the first folder that holds the file `marker`, or None."""
    cands = []
    root = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
    for name in names:
        cands += [os.path.join(root, name, v, "scripts") for v in _versions(os.path.join(root, name))]
    try:
        with open(os.path.join(os.path.expanduser("~"), ".claude", "plugins", "installed_plugins.json"),
                  encoding="utf-8") as fh:
            ent = (json.load(fh).get("plugins", {}).get(plugin_key) or [])
        cands += [os.path.join(str(e.get("installPath")), "scripts") for e in ent if e.get("installPath")]
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    return next((c for c in cands if c and os.path.isfile(os.path.join(c, marker))), None)


def farm_script(name):
    """-> the full path of one gt-farm script, or None."""
    d = farm_scripts(name)
    return os.path.join(d, name) if d else None


def farm_overview(vault=None, timeout=60):
    """-> gt-farm's engine overview rows (gt_farm_calibration.overview: each engine, its live model, its calibration),
    or None when gt-farm is missing or the answer is unusable. Asked of `gt_farm_calibrate.py --status --json` in its
    own process: the overview probes each engine, and a program that only imports the farm cannot reach an engine
    from its own environment (gt-farm 0.21.5, design 28 P2a)."""
    import subprocess
    tool = farm_script("gt_farm_calibrate.py")
    if not tool:
        return None
    cmd = [sys.executable, tool, "--status", "--json"] + (["--vault", str(vault)] if vault else [])
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL,
                           errors="replace")
        doc = json.loads((p.stdout or "").strip().splitlines()[-1])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None
    rows = doc.get("engines") if isinstance(doc, dict) else None
    return rows if isinstance(rows, list) else None


def farm_module(name="gt_farm_calibration"):
    """-> the imported gt-farm module, or None when gt-farm is not installed or does not import."""
    d = farm_scripts(name + ".py")
    if not d:
        return None
    if d not in sys.path:
        sys.path.append(d)
    try:
        return __import__(name)
    except Exception:                                  # noqa: BLE001 - a missing module is a state, not a crash
        return None
