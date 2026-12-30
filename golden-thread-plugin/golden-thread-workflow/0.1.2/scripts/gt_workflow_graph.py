# gt_workflow_graph.py
"""
Pure‑standard‑library module that turns a workflow JSON definition into a
deterministic flow‑chart graph, a plain‑language narration, paging,
live overlay, and SVG/HTML exports.

All functions are tolerant of malformed input – unknown fields are ignored,
wrong types are skipped.
"""

from __future__ import annotations

import argparse
import copy
import html
import json
import os
import re
import sys
import textwrap
from typing import Any, Dict, List, Set, Tuple

# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------
_REF_RE = re.compile(r"\{\{\s*([^{}]+?)\s*\}\}")
_STEP_REF_RE = re.compile(r"\bsteps\.[A-Za-z0-9_.]+\b")


def _escape_xml(text: str) -> str:
    return html.escape(text, quote=True)


def _safe_get(mapping: Any, key: str, default: Any = None) -> Any:
    if isinstance(mapping, dict):
        return mapping.get(key, default)
    return default


def _find_refs(obj: Any) -> Set[str]:
    """Collect {{…}} references and plain “steps.…” strings."""
    refs: Set[str] = set()
    if isinstance(obj, str):
        for m in _REF_RE.finditer(obj):
            refs.add(m.group(1).strip())
        for m in _STEP_REF_RE.finditer(obj):
            refs.add(m.group(0))
    elif isinstance(obj, dict):
        for v in obj.values():
            refs.update(_find_refs(v))
    elif isinstance(obj, list):
        for v in obj:
            refs.update(_find_refs(v))
    return refs


def _ref_source(ref: str) -> str | None:
    """Return the step id that is the source of a reference, if it looks like steps.<id>…."""
    if ref.startswith("steps."):
        parts = ref.split(".", 2)
        if len(parts) >= 2:
            return parts[1]
    return None


# ----------------------------------------------------------------------
# Core graph builder
# ----------------------------------------------------------------------
def build_graph(
    doc: Dict[str, Any],
    children: Dict[str, Dict[str, Any]] | None = None,
    effect_of: Any = None,
    cond_words: Any = None,
    approvals: Dict[str, str] | None = None,
    armed: List[Dict[str, Any]] | None = None,
    expand: Set[str] | None = None,
) -> Dict[str, Any]:
    """
    Convert a workflow definition into a graph description.

    Returns a dict with keys: name, title, nodes, edges, width, height.
    """
    doc = copy.deepcopy(doc)               # the walk stamps each step with its node id: never on the caller's own dict
    children = children or {}
    approvals = approvals or {}
    armed = armed or []
    expand = expand or set()

    # ------------------------------------------------------------------
    # Containers
    # ------------------------------------------------------------------
    nodes: List[Dict[str, Any]] = []
    edges: List[Dict[str, Any]] = []
    id_to_node: Dict[str, Dict[str, Any]] = {}
    step_defs: Dict[str, Tuple[Dict[str, Any], str]] = {}     # node id -> (its step, its workflow's prefix)
    step_counter = 0

    # ------------------------------------------------------------------
    # Entry nodes (manual + armed)
    # ------------------------------------------------------------------
    def _add_entry(eid: str, words: str) -> None:
        nonlocal step_counter
        node = {
            "id": eid,
            "kind": "entry",
            "title": words,
            "words": words,
            "effect": "",
            "actor": "person",
            "engine": "",
            "model": "",
            "depth": 0,
            "layer": 0,
            "x": 0,
            "y": 0,
            "step_index": step_counter,
        }
        step_counter += 1
        nodes.append(node)
        id_to_node[eid] = node

    _add_entry("entry_manual", "Manual run")
    for i, a in enumerate(armed):
        kind = _safe_get(a, "kind", "unknown")
        words = _safe_get(a, "words", f"Armed {kind}")
        _add_entry(f"entry_{i}_{kind}", words)

    # ------------------------------------------------------------------
    # Node creation
    # ------------------------------------------------------------------
    def _make_node(
        sid: str,
        step: Dict[str, Any],
        depth: int,
        parent_prefix: str = "",
    ) -> str:
        nonlocal step_counter
        full_id = f"{parent_prefix}/{sid}" if parent_prefix else sid
        kind = _safe_get(step, "kind", "unknown")
        title = _safe_get(step, "title", "")

        # effect
        if kind == "lotr":
            tier = _safe_get(step, "tier", "")
            effect = "read" if tier == "read" else "change"
        elif kind == "run":
            effect = effect_of(step) if callable(effect_of) else "change"
        else:
            effect = ""

        # actor
        if kind in ("you", "terminal", "form", "change", "check", "judge"):
            actor = "person"
        elif kind == "lotr" and _safe_get(step, "tier") in ("write", "consent"):
            actor = "person"
        elif kind in ("claude", "agent"):
            actor = "claude"
        else:
            actor = "unattended"

        # words (short plain sentence)
        if title:
            words = title
        else:
            if kind == "run":
                words = f"run script {_safe_get(step,'script','')}"
            elif kind == "lotr":
                words = f"{_safe_get(step,'op','')} via {_safe_get(step,'connection','')}"
            elif kind == "you":
                words = _safe_get(step, "question", "asks you")
            elif kind in ("claude", "agent"):
                words = _safe_get(step, "prompt", "asks AI")
            elif kind == "farm":
                words = f"farm task {_safe_get(step,'task','')}"
            else:
                words = f"{kind} step"

        node = {
            "id": full_id,
            "kind": kind,
            "title": title,
            "words": words,
            "effect": effect,
            "actor": actor,
            "engine": _safe_get(step, "engine", ""),
            "model": _safe_get(step, "model", ""),
            "depth": depth,
            "layer": 0,
            "x": 0,
            "y": 0,
            "step_index": step_counter,
        }
        if sid in approvals:
            node["approval"] = approvals[sid]
        step_counter += 1
        nodes.append(node)
        id_to_node[full_id] = node
        step_defs[full_id] = (step, parent_prefix)
        return full_id

    # ------------------------------------------------------------------
    # Recursive processing of a list of steps
    # ------------------------------------------------------------------
    def _process_steps(
        step_list: List[Any],
        prev_ids: List[str],
        depth: int,
        parent_prefix: str = "",
    ) -> List[str]:
        """
        Process steps sequentially.
        Returns list of exit node ids for this block.
        """
        if not isinstance(step_list, list):
            return prev_ids

        exits: List[str] = prev_ids
        # pending otherwise edges: (source ids, index of step that has when)
        pending_otherwise: List[Tuple[List[str], int]] = []

        for idx, raw_step in enumerate(step_list):
            if not isinstance(raw_step, dict):
                continue
            sid = _safe_get(raw_step, "id")
            if not isinstance(sid, str):
                continue
            kind = _safe_get(raw_step, "kind", "")

            # create node (no prefix for if/loop bodies – handled later)
            nid = _make_node(sid, raw_step, depth, parent_prefix)

            # control edges from current exits to this node
            for src in exits:
                edges.append(
                    {"from": src, "to": nid, "type": "control", "label": "", "back": False}
                )

            # WHEN handling
            when = _safe_get(raw_step, "when")
            if isinstance(when, dict):
                label = cond_words(when) if callable(cond_words) else ""
                # label the edges we just added
                for e in edges:
                    if e["to"] == nid and e["from"] in exits:
                        e["label"] = label
                # remember otherwise edge from same sources to the *next* step
                pending_otherwise.append((exits.copy(), idx))

            # on_fail handling
            on_fail = _safe_get(raw_step, "on_fail")
            if isinstance(on_fail, str):
                raw_step["_on_fail_label"] = f"on failure: {on_fail}"

            # IF handling
            if kind == "if":
                condition = _safe_get(raw_step, "condition", {})
                cond_label = cond_words(condition) if callable(cond_words) else ""
                then_body = _safe_get(raw_step, "then", [])
                else_body = _safe_get(raw_step, "else", [])
                # branches keep plain ids – do NOT add parent prefix
                then_exits = _process_steps(
                    then_body, [nid], depth + 1, parent_prefix
                )
                else_exits = _process_steps(
                    else_body, [nid], depth + 1, parent_prefix
                ) if else_body else [nid]
                exits = then_exits + else_exits
                continue  # skip normal exit handling

            # LOOP handling
            if kind == "loop":
                body = _safe_get(raw_step, "body", [])
                body_exits = _process_steps(
                    body, [nid], depth + 1, parent_prefix
                )
                # back edge from last body step to first body step
                if isinstance(body, list) and body:
                    first_body_id = f"{parent_prefix}/{_safe_get(body[0], 'id','')}" if parent_prefix else str(_safe_get(body[0], 'id',''))
                    last_body_id = body_exits[-1] if body_exits else first_body_id
                    repeat = _safe_get(raw_step, "repeat")
                    over = _safe_get(raw_step, "over")
                    if repeat is not None:
                        label = f"repeat {repeat}"
                    elif over is not None:
                        label = f"over: {over} items"
                    else:
                        label = ""
                    edges.append(
                        {
                            "from": last_body_id,
                            "to": first_body_id,
                            "type": "control",
                            "label": label,
                            "back": True,
                        }
                    )
                exits = body_exits
                continue

            # RUN‑WORKFLOW (sub‑workflow)
            if kind == "run-workflow":
                if sid in expand:
                    child_name = _safe_get(raw_step, "workflow")
                    child_doc = children.get(child_name, {})
                    child_steps = _safe_get(child_doc, "steps", [])
                    # build new prefix without leading slash
                    new_prefix = f"{parent_prefix}/{sid}" if parent_prefix else sid
                    child_exits = _process_steps(
                        child_steps, [nid], depth + 1, new_prefix
                    )
                    exits = child_exits
                else:
                    exits = [nid]
                continue

            # Normal step – next step will be linked later
            exits = [nid]

            # remember node id for later on_fail handling
            raw_step["_node_id"] = nid

        # Resolve pending otherwise edges
        for src_ids, when_idx in pending_otherwise:
            if when_idx + 1 < len(step_list):
                target_step = step_list[when_idx + 1]
                target_id = target_step.get("_node_id")
                if target_id:
                    for src in src_ids:
                        edges.append(
                            {
                                "from": src,
                                "to": target_id,
                                "type": "control",
                                "label": "otherwise",
                                "back": False,
                            }
                        )
        return exits

    # ------------------------------------------------------------------
    # Build the main flow
    # ------------------------------------------------------------------
    top_steps = _safe_get(doc, "steps", [])
    entry_ids = [n["id"] for n in nodes if n["kind"] == "entry"]
    flow_exits = _process_steps(top_steps, entry_ids, 0)

    # ------------------------------------------------------------------
    # on_failure edges (forward only)
    # ------------------------------------------------------------------
    def _add_on_fail(step_list: List[Any]) -> None:
        if not isinstance(step_list, list):
            return
        for i, step in enumerate(step_list):
            if not isinstance(step, dict):
                continue
            nid = step.get("_node_id")
            label = step.get("_on_fail_label")
            if nid and isinstance(label, str) and i + 1 < len(step_list):
                nxt = step_list[i + 1]
                nxt_id = nxt.get("_node_id")
                if nxt_id:
                    edges.append(
                        {
                            "from": nid,
                            "to": nxt_id,
                            "type": "control",
                            "label": label,
                            "back": False,
                        }
                    )
            for key in ("body", "then", "else"):
                _add_on_fail(_safe_get(step, key, []))

    _add_on_fail(top_steps)

    # ------------------------------------------------------------------
    # Chain edges (doc-level "then")
    # ------------------------------------------------------------------
    then_list = _safe_get(doc, "then", [])
    if isinstance(then_list, list) and then_list:
        lasts = list(dict.fromkeys(flow_exits))       # an `if` can end the flow in two places
        for i, wf_name in enumerate(then_list):
            if not isinstance(wf_name, str):
                continue
            chain_id = f"chain_{i}"
            chain_node = {
                "id": chain_id,
                "kind": "chain",
                "title": wf_name,
                "words": f"run chained workflow {wf_name}",
                "effect": "",
                "actor": "unattended",
                "engine": "",
                "model": "",
                "depth": 0,
                "layer": 0,
                "x": 0,
                "y": 0,
                "step_index": step_counter,
            }
            step_counter += 1
            nodes.append(chain_node)
            id_to_node[chain_id] = chain_node
            for last in lasts:
                edges.append(
                    {
                        "from": last,
                        "to": chain_id,
                        "type": "chain",
                        "label": "",
                        "back": False,
                    }
                )
            lasts = [chain_id]

    # ------------------------------------------------------------------
    # Data edges (from step producing a reference to step using it)
    # ------------------------------------------------------------------
    for node in nodes:
        nid = node["id"]
        if nid not in step_defs:
            continue
        step_def, prefix = step_defs[nid]
        for ref in _find_refs(step_def):
            src = _ref_source(ref)
            if not src:
                continue
            src_full = f"{prefix}/{src}" if prefix else src          # a step reads its own workflow's steps
            if src_full in step_defs:
                edges.append(
                    {
                        "from": src_full,
                        "to": nid,
                        "type": "data",
                        "label": ref,
                        "back": False,
                    }
                )

    # ------------------------------------------------------------------
    # Layout: a node's layer is its longest distance FROM an entry over forward control edges (cycles are bounded)
    forward = [(e["from"], e["to"]) for e in edges if e["type"] == "control" and not e.get("back", False)]
    dist = {n["id"]: 0 for n in nodes}
    for _ in range(len(nodes)):
        moved = False
        for src, dst in forward:
            if src in dist and dst in dist and dist[src] + 1 > dist[dst] and dist[src] + 1 < len(nodes):
                dist[dst] = dist[src] + 1
                moved = True
        if not moved:
            break
    for n in nodes:
        n["layer"] = dist[n["id"]]

    # order within layers
    layers: Dict[int, List[Dict[str, Any]]] = {}
    for n in nodes:
        layers.setdefault(n["layer"], []).append(n)

    for layer_idx in sorted(layers):
        layer_nodes = layers[layer_idx]
        layer_nodes.sort(key=lambda x: (x["step_index"], x["id"]))
        for pos, n in enumerate(layer_nodes):
            n["x"] = pos * 150
            n["y"] = layer_idx * 100

    width = max((len(layers[l]) for l in layers), default=1) * 150
    height = (max(layers) + 1) * 100

    return {
        "name": _safe_get(doc, "name", ""),
        "title": _safe_get(doc, "title", ""),
        "nodes": nodes,
        "edges": edges,
        "width": width,
        "height": height,
    }


# ----------------------------------------------------------------------
# Narration
# ----------------------------------------------------------------------
def narrate(graph: Dict[str, Any]) -> List[str]:
    """The flow as short numbered sentences (at most 72 columns): conditions, who acts, loops, chains."""
    nodes = sorted(graph.get("nodes", []), key=lambda n: (n.get("layer", 0), n.get("step_index", 0)))
    edges = graph.get("edges", [])
    kind_of = {n["id"]: n.get("kind") for n in nodes}
    name_of = {n["id"]: (n.get("words") or n.get("title") or n["id"]) for n in nodes}

    def entry(nid):
        return kind_of.get(nid) == "entry" or str(nid).startswith("entry")

    also = [name_of[n["id"]] for n in nodes if entry(n["id"]) and n["id"] != "entry_manual"]
    head = "When you run it" + "".join(", or %s" % w for w in also) + ":"
    lines: List[str] = textwrap.wrap(head, width=72)
    who = {"person": "needs you", "claude": "Claude does it"}
    steps = [n for n in nodes if not entry(n["id"]) and n.get("kind") != "chain"]
    for i, n in enumerate(steps, 1):
        into = [e.get("label") or "" for e in edges
                if e.get("type") == "control" and not e.get("back") and e.get("to") == n["id"]]
        conds = [x for x in into if x and x != "otherwise" and not x.startswith("on failure")]
        words = name_of[n["id"]]
        if conds:
            words = "If %s: %s" % (conds[0], words)
        by = {"you": "asks you", "lotr": "needs your approval"}.get(n.get("kind")) if n.get("actor") == "person" else None
        phrase = "%d. %s (%s)" % (i, words, by or who.get(n.get("actor"), "runs on its own"))
        lines.extend(textwrap.wrap(phrase, width=72, subsequent_indent="   "))
        for e in edges:
            if e.get("from") != n["id"]:
                continue
            label = e.get("label") or ""
            more = None
            if e.get("back"):
                more = "Then back to \"%s\", %s." % (name_of.get(e.get("to"), e.get("to")), label)
            elif label.startswith("on failure"):
                more = "%s." % label.capitalize()
            if more:
                lines.extend(textwrap.wrap(more, width=72, initial_indent="   ", subsequent_indent="   "))
    for e in edges:
        if e.get("type") == "chain":
            lines.extend(textwrap.wrap("Then runs the workflow %s." % name_of.get(e.get("to"), e.get("to")), width=72))
    return lines


# ----------------------------------------------------------------------
# Paging
# ----------------------------------------------------------------------
def page(graph: Dict[str, Any], n: int, size: int = 500) -> Dict[str, Any]:
    """
    Return the n‑th page (0‑based) of the graph, containing at most `size` nodes.
    Edges that reference nodes outside the page are omitted.
    """
    nodes = graph.get("nodes", [])
    start = n * size
    end = start + size
    page_nodes = nodes[start:end]
    page_ids = {n["id"] for n in page_nodes}
    page_edges = [
        e
        for e in graph.get("edges", [])
        if e.get("from") in page_ids and e.get("to") in page_ids
    ]
    new_graph = dict(graph)
    new_graph["nodes"] = page_nodes
    new_graph["edges"] = page_edges
    return new_graph


# ----------------------------------------------------------------------
# Live overlay
# ----------------------------------------------------------------------
def overlay(graph: Dict[str, Any], run_state: Dict[str, Any]) -> Dict[str, Any]:
    """
    Attach run status information to the graph.
    Returns a mapping: node id → {"status":…, "at":…}, plus a top‑level "run" entry.
    Only the allow‑listed fields are used.
    """
    result: Dict[str, Any] = {"run": run_state.get("status", "")}
    steps_state = run_state.get("steps", {})
    if not isinstance(steps_state, dict):
        steps_state = {}
    for nid, info in steps_state.items():
        if not isinstance(info, dict):
            continue
        result[nid] = {"status": info.get("status", ""), "at": info.get("at", "")}
    return result


# ----------------------------------------------------------------------
# SVG export
# ----------------------------------------------------------------------
def to_svg(graph: Dict[str, Any]) -> str:
    """
    Render a very simple SVG representation of the graph.
    All text is XML‑escaped.
    """
    width = graph.get("width", 800)
    height = graph.get("height", 600)
    parts: List[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}">'
    ]

    node_by_id = {n["id"]: n for n in graph.get("nodes", [])}

    # edges
    for e in graph.get("edges", []):
        src = node_by_id.get(e.get("from"))
        dst = node_by_id.get(e.get("to"))
        if not src or not dst:
            continue
        x1, y1 = src["x"] + 50, src["y"] + 20
        x2, y2 = dst["x"] + 50, dst["y"] + 20
        label = _escape_xml(e.get("label", ""))
        if e.get("back"):
            mx, my = (x1 + x2) / 2, min(y1, y2) - 40
            path = f"M{x1},{y1} Q{mx},{my} {x2},{y2}"
            parts.append(f'<path d="{path}" stroke="black" fill="none"/>')
        else:
            parts.append(
                f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="black" stroke-width="1"/>'
            )
        if label:
            mx, my = (x1 + x2) / 2, (y1 + y2) / 2 - 5
            parts.append(
                f'<text x="{mx}" y="{my}" font-size="10" text-anchor="middle">{label}</text>'
            )

    # nodes (rectangles)
    for n in graph.get("nodes", []):
        x, y = n["x"], n["y"]
        title = _escape_xml(n.get("title", ""))
        kind = _escape_xml(n.get("kind", ""))
        parts.append(
            f'<rect x="{x}" y="{y}" width="100" height="40" fill="#eef" stroke="#333"/>'
        )
        parts.append(
            f'<text x="{x+5}" y="{y+15}" font-size="10" fill="#000">{title}</text>'
        )
        parts.append(
            f'<text x="{x+5}" y="{y+30}" font-size="8" fill="#555">{kind}</text>'
        )
    parts.append("</svg>")
    return "\n".join(parts)


# ----------------------------------------------------------------------
# HTML export
# ----------------------------------------------------------------------
def to_html(graph: Dict[str, Any]) -> str:
    """
    Wrap the SVG in a minimal HTML document with a strict CSP.
    """
    svg = to_svg(graph)
    title = _escape_xml(graph.get("title", "Workflow"))
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{title}</title>
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src 'none'">
</head>
<body>
{svg}
</body>
</html>"""


# ----------------------------------------------------------------------
# Command‑line interface
# ----------------------------------------------------------------------
def _load_json(path: str) -> Dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _engine():
    """gt_workflow, the sibling that loads definitions and words their conditions."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import gt_workflow
    return gt_workflow


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gt_workflow_graph.py", description="A workflow as a flowchart (read-only).")
    parser.add_argument("workflow", help="a workflow's name, or a .json file")
    group = parser.add_mutually_exclusive_group()
    for flag in ("--json", "--narrate", "--svg", "--html"):
        group.add_argument(flag, action="store_true")
    parser.add_argument("--page", type=int, default=None, help="one page of 500 nodes (a fallback for huge graphs)")
    parser.add_argument("--expand", action="append", default=[], help="open this sub-workflow step in place")
    args = parser.parse_args(argv)

    W = _engine()

    def load(name):
        doc, _, err = W.load_any(name)
        return doc, err

    if args.workflow.endswith(".json"):
        doc, err = _load_json(args.workflow), None
    else:
        doc, err = load(args.workflow)
    if not isinstance(doc, dict) or not doc:
        print("gt_workflow_graph: %s" % (err or "not a workflow definition"), file=sys.stderr)
        return 3

    children, todo = {}, [doc]
    while todo and len(children) < 50:
        for st in todo.pop().get("steps") or []:
            name = st.get("workflow") if isinstance(st, dict) and st.get("kind") == "run-workflow" else None
            if isinstance(name, str) and name not in children:
                child = load(name)[0]
                if child:
                    children[name] = child
                    todo.append(child)

    def effect_of(st):
        return W.run_effect(st.get("script"), st.get("args"))

    graph = build_graph(doc, children, effect_of=effect_of, cond_words=W.cond_text, expand=set(args.expand))
    if args.page is not None:
        graph = page(graph, args.page)
    if args.narrate:
        print("\n".join(narrate(graph)))
    elif args.svg:
        sys.stdout.write(to_svg(graph))
    elif args.html:
        sys.stdout.write(to_html(graph))
    else:
        json.dump(graph, sys.stdout, ensure_ascii=False, indent=2)
    return 0


if __name__ == "__main__":
    sys.exit(main())
