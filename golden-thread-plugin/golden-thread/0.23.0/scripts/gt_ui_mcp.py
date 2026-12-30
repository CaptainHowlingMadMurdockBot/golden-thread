#!/usr/bin/env python3
"""The console's read-only MCP server list: names and statuses from `claude mcp list`, nothing else."""

import os, shutil
import subprocess


def claude_command():
    """Return the available Claude Code command path."""
    if shutil.which("claude"):
        return "claude"

    path = os.path.join(os.path.expanduser("~"), ".local", "bin", "claude")
    if os.path.isfile(path) and os.access(path, os.X_OK):
        return path

    return "claude"


def parse(text):
    """Parse `claude mcp list` output into a list of name/status dictionaries."""
    servers = []
    status_by_mark = {
        "\u2714": "connected",
        "\u2718": "failed",
        "!": "needs_auth",
        "\u2298": "disabled",
    }

    for line in text.splitlines():
        if ": " not in line or " - " not in line:
            continue

        name = line.split(": ", 1)[0][:80]
        separator = line.rfind(" - ")
        remainder = line[separator + 3:]
        if not remainder or remainder[0].isalnum():
            continue

        mark = remainder[0]
        servers.append({"name": name, "status": status_by_mark.get(mark, "unknown")})

    return servers


def list_servers(cwd=None, run=None, timeout=60):
    """Run `claude mcp list` and return structured results."""
    if run is None:
        run = subprocess.run

    try:
        proc = run(
            [claude_command(), "mcp", "list"],
            cwd=cwd,
            timeout=timeout,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "timeout"}
    except OSError:
        return {"ok": False, "error": "no_claude"}

    if proc.returncode != 0:
        return {"ok": False, "error": "failed"}

    return {"ok": True, "servers": parse(proc.stdout)}
