#!/usr/bin/env python3
"""gt_farm_ws_mcp.py WORKSPACE -- a one-tool MCP stdio server for the code test's agent session.

The session has no shell. Its only way to run code is `run`, which goes through gt_farm_workspace.run_walled: the
workspace is read-only, nothing but a scratch folder is writable, there is no network and no home folder, and where no
sandbox can do that the call is refused. The workspace is fixed by argv; the model cannot name another one.
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
sys.dont_write_bytecode = True
import gt_farm_env  # noqa: E402 -- standard library only; first, before any other farm, core or gateway module
gt_farm_env.enter(__name__)
import gt_farm_workspace as ws_lib  # noqa: E402

MAX_OUT, RUN_TIMEOUT_S = 20000, 120.0
TOOL = {"name": "run", "description": "Run a shell command in the project folder (for example the tests). The project "
        "is read-only to the command and it has no network. Change files with Edit or Write, not with a command.",
        "inputSchema": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"],
                        "additionalProperties": False}}


def call(workspace, args):
    """-> (text, is_error)."""
    cmd = args.get("command") if isinstance(args, dict) else None
    if not isinstance(cmd, str) or not cmd.strip():
        return "a command is required", True
    r = ws_lib.run_walled(workspace, cmd, timeout=RUN_TIMEOUT_S, max_out=MAX_OUT)
    if "refused" in r:
        return "refused, nothing was run: " + r["refused"], True
    head = "exit %s%s" % (r["rc"], " (timed out)" if r["timed_out"] else "")
    return ("%s\n%s%s" % (head, r["out"], "\n[stderr]\n" + r["err"] if r["err"] else ""))[-MAX_OUT:], False


def handle(workspace, msg):
    """-> the reply to one JSON-RPC message, or None for a notification."""
    if not isinstance(msg, dict) or "id" not in msg:
        return None
    method, params = msg.get("method"), msg.get("params") or {}
    out = {"jsonrpc": "2.0", "id": msg["id"]}
    if method == "initialize":
        out["result"] = {"protocolVersion": params.get("protocolVersion") or "2025-06-18",
                         "capabilities": {"tools": {}}, "serverInfo": {"name": "gtws", "version": "1"}}
    elif method == "tools/list":
        out["result"] = {"tools": [TOOL]}
    elif method == "tools/call" and params.get("name") == "run":
        text, bad = call(workspace, params.get("arguments"))
        out["result"] = {"content": [{"type": "text", "text": text}], "isError": bad}
    elif method == "ping":
        out["result"] = {}
    else:
        out["error"] = {"code": -32601, "message": "method not found"}
    return out


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or not os.path.isdir(argv[0]):
        print("usage: gt_farm_ws_mcp.py WORKSPACE", file=sys.stderr)
        return 2
    for line in sys.stdin:
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        reply = handle(argv[0], msg)
        if reply is not None:
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
