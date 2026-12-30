#!/usr/bin/env python3
"""Where the boxes of a workflow's flowchart stand: the one owner of the layout file and its schema.

    gt_workflow_layout.py save NAME      the layout as JSON on stdin -> <home>/layouts/NAME.json
    gt_workflow_layout.py remove NAME    delete <home>/layouts/NAME.json if it is there

<home> is $GT_WORKFLOW_HOME when set, else ~/.claude/golden-thread/workflow. A layout is saved only for a workflow of
yours (<home>/workflows/NAME.json, a regular file; never a mirror or an adopted one). Prints exactly one JSON object:
{"ok": true}, or {"ok": false, "error": WORDS, "status": 400 | 404 | 500}. Standard library only; it runs with
-E -s and a clean environment, and imports nothing from beside it. A layout is cosmetic: nothing that runs, gates,
hashes or approves a workflow reads it.
"""
import json
import math
import os
import re
import sys

NAME_RE = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")
NAME_LEN = (2, 103)
STEP_RE = re.compile(r"[a-z][a-z0-9_]*")
SHA_RE = re.compile(r"sha256:[0-9a-f]{64}")
MAX_IN = 65536
COORD = 1e6
ZOOM = (0.05, 20)


class Refused(Exception):
    def __init__(self, status, error):
        Exception.__init__(self, error)
        self.status, self.error = status, error


def wf_home():
    h = os.environ.get("GT_WORKFLOW_HOME") or ""
    if h:
        return h
    return os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "workflow")


def check_name(name):
    if not NAME_RE.fullmatch(name) or not NAME_LEN[0] <= len(name) <= NAME_LEN[1]:
        raise Refused(400, "a workflow name is lower-case letters and digits in words joined by single hyphens, "
                           "starting with a letter, %d to %d characters" % NAME_LEN)


def number(v, lo, hi, what):
    """A JSON number within [lo, hi]: compared before any float conversion, so a huge integer is refused, not lost."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise Refused(400, "%s must be a number" % what)
    if isinstance(v, float) and not math.isfinite(v):
        raise Refused(400, "%s must be a finite number" % what)
    if not lo <= v <= hi:
        raise Refused(400, "%s must be from %s to %s" % (what, lo, hi))


def keys(obj, want, what):
    if not isinstance(obj, dict) or set(obj) != set(want):
        raise Refused(400, "%s must be an object with exactly the keys %s" % (what, ", ".join(want)))


def check_layout(doc):
    keys(doc, ("v", "run_sha", "viewport", "nodes"), "the layout")
    if isinstance(doc["v"], bool) or doc["v"] != 1 or not isinstance(doc["v"], int):
        raise Refused(400, "v must be 1")
    if not isinstance(doc["run_sha"], str) or not SHA_RE.fullmatch(doc["run_sha"]):
        raise Refused(400, "run_sha must be sha256: and 64 lower-case hex characters")
    vp = doc["viewport"]
    keys(vp, ("x", "y", "zoom"), "viewport")
    number(vp["x"], -COORD, COORD, "viewport x")
    number(vp["y"], -COORD, COORD, "viewport y")
    number(vp["zoom"], ZOOM[0], ZOOM[1], "zoom")
    nodes = doc["nodes"]
    if not isinstance(nodes, dict):
        raise Refused(400, "nodes must be an object")
    for sid, node in nodes.items():
        if not STEP_RE.fullmatch(sid):
            raise Refused(400, "a node is named by a step id: lower-case letters, digits and _, from a letter")
        keys(node, ("x", "y", "collapsed"), "a node")
        number(node["x"], -COORD, COORD, "a node's x")
        number(node["y"], -COORD, COORD, "a node's y")
        if not isinstance(node["collapsed"], bool):
            raise Refused(400, "collapsed must be true or false")


def read_layout():
    raw = sys.stdin.buffer.read(MAX_IN + 1)
    if len(raw) > MAX_IN:
        raise Refused(400, "a layout is at most %d bytes" % MAX_IN)
    if not raw.strip():
        raise Refused(400, "no layout was given")
    try:
        return json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise Refused(400, "the layout is not JSON")


def layouts_dir(home):
    d = os.path.join(home, "layouts")
    if os.path.islink(d):
        raise Refused(500, "the layouts folder is a link; nothing was written")
    try:
        os.mkdir(d, 0o700)
    except FileExistsError:
        pass
    except OSError as exc:
        raise Refused(500, "the layouts folder could not be made (%s)" % type(exc).__name__)
    if os.path.islink(d) or not os.path.isdir(d):
        raise Refused(500, "the layouts folder is not a folder; nothing was written")
    if os.name != "nt":
        try:
            os.chmod(d, 0o700)
        except OSError as exc:
            raise Refused(500, "the layouts folder could not be made private (%s)" % type(exc).__name__)
    return d


def save(name):
    check_name(name)
    home = wf_home()
    mine = os.path.join(home, "workflows", name + ".json")
    if os.path.islink(mine) or not os.path.isfile(mine):
        raise Refused(404, "there is no workflow of yours named %s" % name)
    doc = read_layout()
    check_layout(doc)
    text = json.dumps(doc, sort_keys=True, indent=1) + "\n"
    d = layouts_dir(home)
    tmp = None
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        for i in range(100):
            cand = os.path.join(d, ".%s.%d.%d.tmp" % (name, os.getpid(), i))
            try:
                fd = os.open(cand, flags, 0o600)
            except FileExistsError:
                continue
            tmp = cand
            break
        else:
            raise Refused(500, "no temporary file could be made in the layouts folder")
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(tmp, os.path.join(d, name + ".json"))
        tmp = None
    except OSError as exc:
        raise Refused(500, "the layout could not be written (%s)" % type(exc).__name__)
    finally:
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def remove(name):
    check_name(name)
    p = os.path.join(wf_home(), "layouts", name + ".json")
    try:
        os.unlink(p)
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise Refused(500, "the layout could not be removed (%s)" % type(exc).__name__)


def main(argv):
    try:
        if len(argv) != 2 or argv[0] not in ("save", "remove"):
            raise Refused(400, "usage: gt_workflow_layout.py save NAME | remove NAME")
        (save if argv[0] == "save" else remove)(argv[1])
        out = {"ok": True}
    except Refused as r:
        out = {"ok": False, "error": r.error, "status": r.status}
    except Exception as exc:                                # noqa: BLE001 -- one JSON object, never a traceback
        out = {"ok": False, "error": "the layout tool failed (%s)" % type(exc).__name__, "status": 500}
    sys.stdout.write(json.dumps(out) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
