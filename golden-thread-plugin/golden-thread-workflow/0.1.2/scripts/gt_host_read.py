#!/usr/bin/env python3
"""gt_host_read.py: reach a NAMED host for a workflow step. Reads only until you switch a host's writes on.

  gt_host_read.py list
  gt_host_read.py run HOST READ_NAME          run one of the host's named read commands
  gt_host_read.py cat HOST PATH [--max N]     read a file on the host (only under the host's "paths")
  gt_host_read.py fetch HOST PATH             copy a file here, under ~/.claude/golden-thread/workflow/fetched/
  gt_host_read.py put HOST LOCAL REMOTE       WRITE: refused unless the host has "write": true, REMOTE is under "write_paths" and LOCAL is in workflow/outbox/

Hosts are listed by you, in ~/.claude/golden-thread/workflow/hosts.json:
  {"hosts": {"esxhost": {"address": "user@esxhost.local",
                        "reads": {"uptime": "uptime", "disk": "df -h"},
                        "paths": ["/var/log/"], "write": false, "write_paths": []}}}
A workflow names a host and a read; it never supplies a command, an address or an option. ssh runs with no password
prompt, no agent forwarding, a strict host key and a time limit. Credential-shaped lines in the output are masked.
"""
import os
import re
import hashlib
import shlex
import subprocess
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gt_file_read as fr  # noqa: E402

HOSTS = os.path.join(fr.HOME, ".claude", "golden-thread", "workflow", "hosts.json")
FETCHED = os.path.join(fr.HOME, ".claude", "golden-thread", "workflow", "fetched")
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,39}\Z")
ADDR_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]{0,120}\Z")   # no ":" (scp reads host:path)
PATH_RE = re.compile(r"^/[A-Za-z0-9._/@+=,-]{0,300}\Z")
REMOTE_SECRET_DIR = re.compile(r"(^|/)(\.ssh|\.gnupg|\.aws|\.kube|secrets?|credentials?)(/|$)", re.I)   # not "private": macOS keeps /var in /private
OUTBOX = os.path.join(fr.HOME, ".claude", "golden-thread", "workflow", "outbox")
SSH = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "-o", "ForwardAgent=no", "-o", "ForwardX11=no",
       "-o", "StrictHostKeyChecking=yes", "-o", "ClearAllForwardings=yes", "-o", "RequestTTY=no"]


def hosts():
    d = fr._load(HOSTS)
    h = d.get("hosts") if isinstance(d, dict) else None
    return h if isinstance(h, dict) else {}


def host(name):
    h = hosts().get(name) if isinstance(name, str) and NAME_RE.match(name) else None
    if not isinstance(h, dict) or not isinstance(h.get("address"), str) or not ADDR_RE.match(h["address"]):
        return None
    return h


def path_ok(p, prefixes):
    if not isinstance(p, str) or not PATH_RE.match(p) or ".." in p.split("/"):
        return False
    if fr.SECRET_NAME.search(p) or REMOTE_SECRET_DIR.search(p):
        return False
    return any(isinstance(x, str) and x.startswith("/") and p.startswith(x if x.endswith("/") else x + "/") or p == x
               for x in prefixes or [])


def ssh_out(h, remote, limit):
    """One ssh call; reads at most limit+1 bytes of stdout, then stops it (a huge or endless output costs nothing)."""
    try:
        p = subprocess.Popen(SSH + [h["address"], remote], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    except OSError as e:
        return {"ok": False, "error": "ssh did not start: %s" % type(e).__name__}, b""
    timer = threading.Timer(40, p.kill)
    timer.start()
    try:
        out = p.stdout.read(limit + 1)
    finally:
        timer.cancel()
        p.kill()
        p.wait()
    if b"\0" in out:
        return {"ok": False, "error": "binary output: a workflow reads text only"}, b""
    good = p.returncode == 0 or len(out) > limit
    return {"ok": good, "error": "" if good else "the host did not answer, or the command failed (exit %s)" % p.returncode}, out


def main(argv):
    if not argv:
        sys.stderr.write(__doc__)
        return 2
    verb, rest = argv[0], argv[1:]
    limit = fr.DEFAULT_MAX
    if "--max" in rest:
        i = rest.index("--max")
        limit = fr.clamp(rest[i + 1] if i + 1 < len(rest) else None)
        rest = rest[:i] + rest[i + 2:]
    if verb == "list":
        return fr.emit({"ok": True, "hosts": [{"name": n, "reads": sorted((h.get("reads") or {}).keys()),
                                                "paths": h.get("paths") or [], "write": h.get("write") is True}
                                               for n, h in sorted(hosts().items()) if isinstance(h, dict)]})
    if verb not in ("run", "cat", "fetch", "put") or not rest:
        sys.stderr.write(__doc__)
        return 2
    h = host(rest[0])
    if h is None:
        return fr.emit({"ok": False, "error": "no such host in hosts.json (name it there first)"})
    if verb == "run" and len(rest) == 2:
        cmd = (h.get("reads") or {}).get(rest[1]) if isinstance(h.get("reads"), dict) else None
        if not isinstance(cmd, str) or not cmd.strip():
            return fr.emit({"ok": False, "error": "that host has no read named %s" % rest[1][:40]})
        res, out = ssh_out(h, cmd, limit)
    elif verb in ("cat", "fetch") and len(rest) == 2:
        if not path_ok(rest[1], h.get("paths")):
            return fr.emit({"ok": False, "error": "that path is not under this host's allowed paths, or it looks like a key"})
        res, out = ssh_out(h, "head -c %d -- %s" % (limit + 1, shlex.quote(rest[1])), limit)
        if verb == "fetch" and res["ok"]:
            os.makedirs(FETCHED, mode=0o700, exist_ok=True)
            tag = hashlib.sha256(rest[1].encode()).hexdigest()[:8]     # two paths never share one file name
            dest = os.path.join(FETCHED, "%s-%s-%s" % (rest[0], tag, re.sub(r"[^A-Za-z0-9._-]", "_", rest[1].lstrip("/"))[-80:]))
            with open(dest, "wb") as fh:
                fh.write(out[:limit])
            return fr.emit({"ok": True, "saved": dest, "bytes": min(len(out), limit), "truncated": len(out) > limit})
    elif verb == "put" and len(rest) == 3:
        if h.get("write") is not True:
            return fr.emit({"ok": False, "error": "writes are not switched on for this host (hosts.json: write)"})
        if not path_ok(rest[2], h.get("write_paths")):
            return fr.emit({"ok": False, "error": "that remote path is not under this host's write_paths"})
        real = os.path.realpath(rest[1])
        if not real.startswith(os.path.realpath(OUTBOX) + os.sep) or not os.path.isfile(real):
            return fr.emit({"ok": False, "error": "put sends only files you placed in ~/.claude/golden-thread/workflow/outbox/"})
        scp = ["scp", "-q", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "-o", "ForwardAgent=no",
               "-o", "StrictHostKeyChecking=yes", "--", real, h["address"] + ":" + rest[2]]
        try:
            p = subprocess.run(scp, capture_output=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired) as e:
            return fr.emit({"ok": False, "error": "the copy did not finish: %s" % type(e).__name__})
        return fr.emit({"ok": p.returncode == 0, "error": "" if p.returncode == 0 else fr.mask(p.stderr[:300].decode("utf-8", "replace"))})
    else:
        sys.stderr.write(__doc__)
        return 2
    res.update({"host": rest[0], "truncated": len(out) > limit, "text": fr.mask(out[:limit].decode("utf-8", "replace"))})
    return fr.emit(res)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
