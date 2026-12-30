#!/usr/bin/env python3
"""lotr_agents_page.py -- the data for gt_ui's "LOTR agents" page (gt-lotr 0.5.2). Read only; prints one JSON object.

Lists the LOTR agents on this machine: the ones shipped with gt-lotr (agents/*.md beside this script's folder) and the
ones made here (~/.claude/agents/*.md that hold a gt-lotr tool). For each: its name, what it is for, its tools and a
plain role, and whether the tools match the role (a reader holds find + call_read only, a writer find + call_write only;
anything else is flagged). Nothing is written, run or contacted.
"""
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(os.path.dirname(os.path.abspath(__file__)))
PREFIX = "mcp__plugin_gt-lotr_gt-lotr__"
MAX_FILES = 80
FIELD = re.compile(r"^(name|description|tools|model_intent|maxTurns):\s*(.*)$")


def parse(path):
    try:
        text = path.read_text(encoding="utf-8", errors="replace")[:60000]
    except OSError:
        return None
    if not text.startswith("---"):
        return None
    head = text.split("\n---", 1)[0].splitlines()[1:]
    d = {}
    for ln in head:
        m = FIELD.match(ln)
        if m:
            d[m.group(1)] = m.group(2).strip().strip('"')
    return d, text


def role(tools):
    t = {x.strip()[len(PREFIX):] if x.strip().startswith(PREFIX) else x.strip() for x in tools.split(",") if x.strip()}
    if not any(x.startswith(PREFIX) for x in tools.split(",")) and not any(x in ("find", "call_read", "call_write", "call_consent") for x in t):
        return None, "", True
    if t == {"find", "call_read"}:
        return "Reader", "reads only", True
    if t == {"find", "call_write"}:
        return "Writer", "changes only", True
    if t == {"find", "call_write", "call_consent"}:
        return "Writer", "changes and confirm-first changes", True
    if "call_read" in t and ("call_write" in t or "call_consent" in t):
        return "Combined", "reads and changes (the combined mode)", True
    return "Other", "holds an unusual set of LOTR tools: check it", False


def row(path, shipped):
    got = parse(path)
    if not got:
        return None
    d, text = got
    r, plain, ok = role(d.get("tools", ""))
    if r is None:
        return None
    conn = re.search(r"connection `?([A-Za-z0-9][A-Za-z0-9._@:-]{0,79})`?", text)
    return {"name": d.get("name") or path.stem, "file": str(path) if not shipped else path.name, "shipped": shipped,
            "role": r, "plain": plain, "tools_ok": ok, "description": (d.get("description") or "")[:300],
            "connection": conn.group(1) if conn and not shipped else "", "model_intent": d.get("model_intent", ""),
            "tools": d.get("tools", "").replace(PREFIX, "")}


def gather():
    shipped, made = [], []
    adir = HERE.parent / "agents"
    for p in sorted(adir.glob("*.md"))[:MAX_FILES] if adir.is_dir() else []:
        r = row(p, True)
        if r:
            shipped.append(r)
    mine = Path(os.path.expanduser("~")) / ".claude" / "agents"
    for p in sorted(mine.glob("*.md"))[:MAX_FILES] if mine.is_dir() else []:
        r = row(p, False)
        if r:
            made.append(r)
    return {"page": "lotr-agents", "shipped": shipped, "made": made,
            "flagged": sum(1 for r in shipped + made if not r["tools_ok"]),
            "words": ("Agents that reach services through LOTR. A reader can only read and a writer can only change; the "
                      "gateway also refuses a call of the wrong kind. Make your own on the LOTR page, under Agent maker.")}


def main():
    sys.stdout.write(json.dumps(gather(), ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
