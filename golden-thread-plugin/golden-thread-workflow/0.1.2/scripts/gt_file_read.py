#!/usr/bin/env python3
"""gt_file_read.py: read one local file for a workflow step. Read only.

  gt_file_read.py read PATH [--max BYTES]

Prints one JSON line: {"ok", "path", "bytes", "truncated", "text"} (or {"ok": false, "error"}).
It reads only under the allowed folders (the vault, the gt folder, the folders in
~/.claude/golden-thread/workflow/read-roots.json), never a file that looks like a key or a secret store, never a
workflow run folder (runs/) or a workflow's own folder (workflow-data/), never a file with more than one name (a hard
link: it could be one of those under another name), and masks credential-shaped lines in what it returns. Shared by
gt_host_read.py and gt_git_read.py.
"""
import json
import os
import re
import sys

DEFAULT_MAX = 20000
HARD_MAX = 200000
HOME = os.path.expanduser("~")
SECRET_NAME = re.compile(
    r"(^|/)(\.env[^/]*|id_[a-z0-9]+[^/]*|[^/]*\.(pem|p12|pfx|p8|ppk|kdbx|gpg|jks|keystore|age|asc|sops\.[a-z]+)|"
    r"[^/]*key[^/]*|credentials?[^/]*|secrets?[^/]*|kubeconfig[^/]*|\.npmrc|\.pypirc|\.dockercfg|\.netrc|\.pgpass|"
    r"[^/]*(token|passw|private|unlock|relay|pairing)[^/]*|authorized_keys|known_hosts)$", re.I)
SECRET_DIR = re.compile(r"(^|/)(\.ssh|\.gnupg|\.aws|\.config/gh|\.kube|Keychains|secrets?|private|credentials?|keys?)(/|$)", re.I)
CRED_LINE = re.compile(
    r"(?i)((password|passwd|passphrase|secret|token|key|pwd|credential|bearer|authorization)[A-Za-z0-9_.-]*"
    r"|(?<![A-Za-z])(pass|auth)(?![A-Za-z]))[\"']?[ \t]*[:=][ \t]*\S+|-----BEGIN [A-Z ]*PRIVATE KEY-----|"
    r"\b(ghp|gho|ghs|ghu|github_pat|glpat|hf|gsk|npm)[_-][A-Za-z0-9_-]{16,}|\bsk[-_](live|test)?[-_]?[A-Za-z0-9_-]{16,}|"
    r"\bxox[abp]-[A-Za-z0-9-]{10,}|\bAIza[0-9A-Za-z_-]{30,}|\bAKIA[0-9A-Z]{16}\b|\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")
MAX_LINE = 2000      # a longer line is withheld whole: the pattern is only ever run on short lines (no slow input)
PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY")


def _load(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def roots():
    """The folders a workflow may read: the vault, gt's workflow and expiry-guard folders, and the owner's list."""
    gt = os.path.join(HOME, ".claude", "golden-thread")
    out = [os.path.join(gt, d) for d in ("workflow", "expiry-guard")]   # a code or share folder is the owner's to list
    cfg = _load(os.path.join(HOME, ".claude", "vault-config.json")) or {}
    for k in ("vault_path", "vault"):
        if isinstance(cfg.get(k), str):
            out.append(cfg[k])
    extra = _load(os.path.join(HOME, ".claude", "golden-thread", "workflow", "read-roots.json"))
    if isinstance(extra, dict) and isinstance(extra.get("roots"), list):
        out += [r for r in extra["roots"] if isinstance(r, str) and os.path.isabs(r)]
    return [os.path.realpath(r) for r in out if isinstance(r, str) and r]


def _never():
    """<workflow home>/runs and <workflow home>/workflow-data, for the default workflow home and GT_WORKFLOW_HOME.
    A run folder holds every step's output (a farm answer among them) and workflow-data what folder steps wrote. The
    workflow checker counts a step before a workflow's first farm step as not derived from any farm answer, so such a
    step must not be able to read the answer of another run or another workflow (inside one run, every step after a
    farm step is derived by its position; 2026-11-22). Compared without letter case: a case-insensitive disk takes
    RUNS for runs."""
    homes = [os.path.join(HOME, ".claude", "golden-thread", "workflow"), os.environ.get("GT_WORKFLOW_HOME") or ""]
    return [os.path.realpath(os.path.join(h, d)).lower() for h in homes if h for d in ("runs", "workflow-data")]


def allowed(path):
    """-> (real path, None) or (None, why). The key/secret name and folder rules apply to the part of the path BELOW the
    allowed root (a root such as /private/var/... may itself contain such a word). A run folder or a workflow's own
    folder is never read, whatever root holds it."""
    if not isinstance(path, str) or not path or "\0" in path:
        return None, "no path"
    real = os.path.realpath(os.path.expanduser(path))
    low = real.lower()
    if any(low == n or low.startswith(n.rstrip("/\\") + os.sep) or low.startswith(n.rstrip("/\\") + "/")
           for n in _never()):
        return None, "that is a workflow run folder or a workflow's own folder, which a workflow step never reads"
    for r in roots():
        if real == r or real.startswith(r.rstrip("/") + "/"):
            rel = real[len(r):]
            if SECRET_NAME.search(rel) or SECRET_DIR.search(rel + "/"):
                return None, "that looks like a key or a secret store, which a workflow never reads"
            return real, None
    return None, "outside the folders a workflow may read (add one in read-roots.json)"


def mask(text):
    if PRIVATE_KEY.search(text) or "\0" in text:
        return "[withheld: this looks like a private key or a binary file]"
    return "\n".join("[masked: looks like a credential]" if len(ln) > MAX_LINE or CRED_LINE.search(ln) else ln
                     for ln in text.splitlines())


def clamp(n):
    try:
        n = int(n)
    except (TypeError, ValueError):
        return DEFAULT_MAX
    return max(1, min(n, HARD_MAX))


def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    return 0 if obj.get("ok") else 1


def read_file(path, limit=DEFAULT_MAX):
    real, why = allowed(path)
    if why:
        return {"ok": False, "error": why}
    if not os.path.isfile(real):
        return {"ok": False, "error": "not a file"}
    try:
        with open(real, "rb") as fh:
            # a hard link is a second name for the same file, which no path check can see: a run folder's file linked
            # into an allowed folder would be read here (round 3, 2026-11-22). A file with two names is not read.
            if os.fstat(fh.fileno()).st_nlink > 1:
                return {"ok": False, "error": "that file has more than one name (a hard link), so where it really "
                                              "lives cannot be checked; a workflow reads only a file with one name"}
            raw = fh.read(limit + 1)
    except OSError as e:
        return {"ok": False, "error": "cannot read it: %s" % e.strerror}
    if b"\0" in raw:
        return {"ok": False, "error": "a binary file (or one in UTF-16): a workflow reads text only"}
    cut = len(raw) > limit
    text = mask(raw[:limit].decode("utf-8", "replace"))
    return {"ok": True, "path": real, "bytes": min(len(raw), limit), "truncated": cut, "text": text}


def main(argv):
    if len(argv) >= 2 and argv[0] == "read":
        limit = DEFAULT_MAX
        if "--max" in argv:
            i = argv.index("--max")
            limit = clamp(argv[i + 1] if i + 1 < len(argv) else None)
        return emit(read_file(argv[1], limit))
    sys.stderr.write("usage: gt_file_read.py read PATH [--max BYTES]\n")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
