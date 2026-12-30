#!/usr/bin/env python3
"""gt_work_wizard.py -- the Work page's saves from a guide: add a task, create a project. gt_ui runs it only after its presence
check; it journals first and writes only through gt's own gt_task.py and vault_init.py (shipped with gt, never the vault's copy)."""
import os, sys, json, hashlib, re, shlex, subprocess
import importlib.machinery
import importlib.util
from pathlib import Path

class Refused(Exception):
    def __init__(self, status, message, code=None):
        self.status, self.message, self.code = status, message, code
        super().__init__(message)

_TOOL_MISMATCH = "this release's copy of the tool does not match its manifest, so nothing was changed"

# ---------- helpers ----------
def _vault_path():
    vp = os.getenv("GT_VAULT")
    if vp:
        p = Path(vp)
    else:
        cfg = Path(os.path.expanduser("~")) / ".claude" / "vault-config.json"
        if not cfg.is_file():
            raise Refused(400, "vault config missing")
        try:
            p = Path(json.loads(cfg.read_text())["vault_path"])
        except Exception:
            raise Refused(400, "invalid vault config")
    if not p.is_dir():
        raise Refused(400, "vault not a directory")
    return p.resolve()


def _release_root():
    """Return the release root (parent of the script's directory)."""
    return Path(__file__).resolve().parent.parent


def _verify_tool(rel_path):
    """Check the tool at rel_path and the whole templates/tools folder against MANIFEST.json.
    Raises Refused(503) on any mismatch.
    """
    root = _release_root()
    try:
        manifest = json.loads((root / "MANIFEST.json").read_text())
        files = manifest.get("files") if isinstance(manifest, dict) else None
    except Exception:
        raise Refused(503, _TOOL_MISMATCH)
    if not isinstance(files, dict):
        raise Refused(503, _TOOL_MISMATCH)
    _check_row(root, files, rel_path)
    for key in files:
        if isinstance(key, str) and key.startswith("templates/tools/"):
            _check_row(root, files, key)
    _check_tools_folder(root, files)


def _check_row(root, files, rel_path):
    """Check one manifest row: a regular file (not a link) whose sha256 matches."""
    row = files.get(rel_path)
    if not isinstance(row, dict):
        raise Refused(503, _TOOL_MISMATCH)
    expected_sha = row.get("sha256")
    if not isinstance(expected_sha, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_sha):
        raise Refused(503, _TOOL_MISMATCH)
    path = root / rel_path
    try:
        if path.is_symlink() or not path.is_file():
            raise Refused(503, _TOOL_MISMATCH)
        actual_sha = hashlib.sha256(path.read_bytes()).hexdigest()
    except Refused:
        raise
    except Exception:
        raise Refused(503, _TOOL_MISMATCH)
    if actual_sha != expected_sha:
        raise Refused(503, _TOOL_MISMATCH)


def _check_tools_folder(root, files):
    """Refuse any symlink, and any importable file with no manifest row, under templates/tools."""
    tools = root / "templates" / "tools"
    suffixes = tuple(importlib.machinery.all_suffixes())
    try:
        if tools.is_symlink():
            raise Refused(503, _TOOL_MISMATCH)
        for dirpath, dirnames, filenames in os.walk(tools, followlinks=False, onerror=_walk_error):
            here = Path(dirpath)
            for name in dirnames:
                if (here / name).is_symlink():
                    raise Refused(503, _TOOL_MISMATCH)
            dirnames[:] = [d for d in dirnames if d != "__pycache__"]
            for name in filenames:
                path = here / name
                if path.is_symlink():
                    raise Refused(503, _TOOL_MISMATCH)
                if name.endswith(suffixes) and path.relative_to(root).as_posix() not in files:
                    raise Refused(503, _TOOL_MISMATCH)
    except Refused:
        raise
    except Exception:
        raise Refused(503, _TOOL_MISMATCH)


def _walk_error(err):
    raise err

def _project_ok(project):
    pat = r'^[a-z0-9][a-z0-9_-]{0,63}(?:/[a-z0-9][a-z0-9_-]{0,63})?$'
    return isinstance(project, str) and re.fullmatch(pat, project)

def _readme_path(vault, project):
    return vault / "Projects" / project / "README.md"

def _validate_payload(payload):
    if not isinstance(payload, dict):
        raise Refused(400, "payload must be dict")
    if set(payload) != {"project", "text", "priority"}:
        raise Refused(400, "payload keys mismatch")
    project, text, prio = payload["project"], payload["text"], payload["priority"]
    if not _project_ok(project):
        raise Refused(400, "bad project")
    vault = _vault_path()
    readme = _readme_path(vault, project)
    if not readme.is_file() or readme.is_symlink():
        raise Refused(400, "README missing or not regular")
    if not str(readme.resolve()).startswith(str(vault.resolve()) + os.sep):
        raise Refused(400, "README outside vault")
    if not isinstance(text, str):
        raise Refused(400, "text not str")
    stripped = text.strip()
    if stripped != text or not (1 <= len(stripped) <= 500):
        raise Refused(400, "bad text length/whitespace")
    if "\n" in text or not all(c.isprintable() for c in text):
        raise Refused(400, "text not printable or multiline")
    if text.startswith("-") or "::" in text or "--" in text:
        raise Refused(400, "text contains forbidden pattern")
    if prio not in ("p1", "p2", "p3"):
        raise Refused(400, "bad priority")
    return vault, readme

def _sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_audit():
    here = Path(__file__).parent
    mod_path = here / "gt_exec_audit.py"
    if not mod_path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("gt_exec_audit", mod_path)
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
        return mod
    except Exception:
        return None

# ---------- a new project ----------
def _index_free(vault):
    """Creating a project adds a row to Projects/README.md: refuse while a live session holds a claim on it."""
    try:
        import gt_demote
        rows, unreadable = gt_demote._claim_rows(str(vault))
        held = unreadable or any("Projects/README.md" in files and gt_demote._is_live(status, last)
                                 for _sid, status, last, files in rows)
    except Exception:
        raise Refused(409, "the session claims could not be read; nothing was written", "claimed")
    if held:
        raise Refused(409, "another session holds Projects/README.md (or a session file is unreadable); "
                           "nothing was written", "claimed")


def _validate_project(payload):
    """Validate a project‑creation payload and ensure the slug does not already exist."""
    if not isinstance(payload, dict):
        raise Refused(400, "payload must be dict")
    allowed = {"slug", "title", "description"}
    if not {"slug", "title"}.issubset(payload):
        raise Refused(400, "payload missing required keys")
    if not set(payload).issubset(allowed):
        raise Refused(400, "payload contains unexpected keys")

    slug = payload["slug"]
    title = payload["title"]
    description = payload.get("description", "")

    # slug
    if not isinstance(slug, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", slug):
        raise Refused(400, "bad slug")

    # title
    if not isinstance(title, str):
        raise Refused(400, "title not a string")
    if title != title.strip():
        raise Refused(400, "title has surrounding whitespace")
    if not (1 <= len(title) <= 100):
        raise Refused(400, "title length out of range")
    if not all(c.isprintable() for c in title):
        raise Refused(400, "title contains non‑printable characters")
    if any(p in title for p in ("{{", "[[", "|")):
        raise Refused(400, "title contains forbidden pattern")
    if title.startswith("-") or title.startswith("#"):
        raise Refused(400, "title starts with a forbidden character")

    # description (optional)
    if not isinstance(description, str):
        raise Refused(400, "description not a string")
    if description != description.strip():
        raise Refused(400, "description has surrounding whitespace")
    if not (0 <= len(description) <= 500):
        raise Refused(400, "description length out of range")
    if not all(c.isprintable() for c in description):
        raise Refused(400, "description contains non‑printable characters")
    if "{{" in description:
        raise Refused(400, "description contains forbidden pattern")
    if description.startswith("-"):
        raise Refused(400, "description starts with a forbidden character")

    # vault layout checks
    vault = _vault_path()
    projects_dir = vault / "Projects"
    if not projects_dir.is_dir() or projects_dir.is_symlink():
        raise Refused(400, "Projects directory missing or invalid")

    # any existing directory named slug (recursive)
    for root, dirs, _ in os.walk(projects_dir, followlinks=False):
        if slug in dirs:
            raise Refused(409,
                          f"a project called {slug} already exists; nothing was written",
                          "exists")
    # direct existence (file, symlink, etc.)
    if os.path.lexists(projects_dir / slug):
        raise Refused(409,
                      f"a project called {slug} already exists; nothing was written",
                      "exists")

    _index_free(vault)
    return vault, {"slug": slug, "title": title, "description": description}


def _project_argv(vault, p):
    """Build the command line that creates the project."""
    argv = [
        sys.executable,
        "-B",
        str(_release_root() / "scripts" / "vault_init.py"),
        "create-project",
        "--vault",
        str(vault),
        "--name=" + p["slug"],
        "--title=" + p["title"],
    ]
    if p["description"]:
        argv.append("--description=" + p["description"])
    return argv


def _prepare_project(payload):
    """Prepare a description of the project‑creation change."""
    vault, data = _validate_project(payload)
    slug = data["slug"]
    title = data["title"]
    description = data["description"]

    changes = [
        f"Create folder Projects/{slug}/ with README.md, idea.md, research.md, decisions.md, design.md, source.md, runbook.md, CLAUDE.md, memory/",
        "Add a row in Projects/README.md",
    ]
    if description:
        changes.append(f"Add to Projects/{slug}/idea.md: {description}")
    changes.append("Add gt's sections to ~/.claude/CLAUDE.md, only if they are not there yet")

    diff = [f"+ Projects/{slug}/", f"+ # {title}"]
    argv = _project_argv(vault, data)

    return {
        "ok": True,
        "summary": f"create the project {slug}",
        "changes": changes,
        "diff": diff,
        "route": "direct",
        "base": {"slug": slug, "absent": True},
        "commands": [shlex.join(argv)],
        "copy_note": "Run this in a terminal to create the project yourself."
    }


def _apply_project(payload, base, change_sha, audit=None, client=None):
    """Apply the project‑creation change, journalling the operation."""
    if not (isinstance(change_sha, str) and re.fullmatch(r"[0-9a-f]{64}", change_sha)):
        raise Refused(400, "bad change_sha")
    if not (isinstance(base, dict) and
            base.get("slug") == payload.get("slug") and
            base.get("absent") is True):
        raise Refused(400, "base mismatch")

    vault, data = _validate_project(payload)          # will raise if the slug now exists
    slug = data["slug"]
    argv = _project_argv(vault, data)

    mod = audit or load_audit()
    off = "the command journal is not available, so nothing was changed"
    if not mod:
        raise Refused(503, off)

    client = client if isinstance(client, dict) else {}
    origin = {
        k: client[k] for k in ("token_id", "session_id", "origin", "host", "remote_addr")
        if isinstance(client.get(k), str) and 0 < len(client[k]) <= 200
    }
    method = client.get("approval") if client.get("approval") in ("touch-id", "confirm") else "touch-id"

    try:
        aid = mod.begin(
            "wizard",
            origin,
            "owner (Work page)",
            {"method": method, "approver": "owner"},
            f"project-create {slug}; change {change_sha[:16]}",
            list(argv),
            os.path.expanduser("~")
        )
    except Exception:
        raise Refused(503, off)

    if not isinstance(aid, str) or not aid:
        raise Refused(503, off)

    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=60)
        rc = done.returncode
    except (OSError, subprocess.SubprocessError):
        rc = -1

    try:
        mod.finish(aid, "ok" if rc == 0 else "failed", exit_code=rc)
    except Exception:
        pass

    proj_path = vault / "Projects" / slug
    readme_path = proj_path / "README.md"

    if rc == 0 and readme_path.is_file():
        return {
            "ok": True,
            "state": "applied",
            "applied": True,
            "message": f"Created project {slug}.",
            "audit_id": aid
        }

    if proj_path.is_dir():
        return {
            "ok": False,
            "state": "partial",
            "applied": False,
            "message": f"The project folder was partly created at Projects/{slug}/; please check it.",
            "audit_id": aid
        }

    return {
        "ok": False,
        "state": "failed",
        "applied": False,
        "message": f"The project creation failed (exit code {rc}).",
        "audit_id": aid
    }

# ---------- API ----------
def _argv(vault, payload):
    tool = str(_release_root() / "templates" / "tools" / "gt_task.py")
    return [sys.executable, "-B", tool, "add", payload["text"], "--vault", str(vault), "--project",
            payload["project"], "--p", payload["priority"][1], "--waiting", "user"]


def prepare(kind, payload):
    if kind == "project-create":
        return _prepare_project(payload)
    if kind != "task-add":
        raise Refused(400, "unsupported kind")
    vault, readme = _validate_payload(payload)
    sha = _sha256(readme)
    argv = _argv(vault, payload)
    return {
        "ok": True,
        "summary": f"add a {payload['priority']} task to {payload['project']}",
        "changes": [f"Add to Projects/{payload['project']}/README.md under ## Tasks: {payload['text']}"],
        "diff": [f"+ - [ ] {payload['text']} [p:: {payload['priority'][1]}]"],
        "route": "direct",
        "base": {"project": payload["project"], "sha256": sha},
        "commands": [shlex.join(argv)],
        "copy_note": "Run this in a terminal to add the task yourself."
    }

def apply(kind, payload, base, change_sha, audit=None, client=None):
    if kind == "project-create":
        # Verify vault_init.py before any journaling or execution
        _verify_tool("scripts/vault_init.py")
        return _apply_project(payload, base, change_sha, audit=audit, client=client)
    if kind != "task-add":
        raise Refused(400, "unsupported kind")
    # Verify gt_task.py before any journaling or execution
    _verify_tool("templates/tools/gt_task.py")
    if not (isinstance(change_sha, str) and re.fullmatch(r"[0-9a-f]{64}", change_sha)):
        raise Refused(400, "bad change_sha")
    if not isinstance(base, dict) or base.get("project") != payload.get("project"):
        raise Refused(400, "base mismatch")
    vault, readme = _validate_payload(payload)
    argv = _argv(vault, payload)
    if _sha256(readme) != base.get("sha256"):
        raise Refused(409, "the project's README changed since you were asked; nothing was written", "changed")
    mod = audit or load_audit()
    off = "the command journal is not available, so nothing was changed"
    if not mod:
        raise Refused(503, off)
    client = client if isinstance(client, dict) else {}
    origin = {k: client[k] for k in ("token_id", "session_id", "origin", "host", "remote_addr")
              if isinstance(client.get(k), str) and 0 < len(client[k]) <= 200}
    method = client.get("approval") if client.get("approval") in ("touch-id", "confirm") else "touch-id"
    try:
        aid = mod.begin("wizard", origin, "owner (Work page)", {"method": method, "approver": "owner"},
                        "task-add in %s; change %s" % (payload["project"], change_sha[:16]), list(argv),
                        os.path.expanduser("~"))
    except Exception:                                       # AuditUnavailable or anything else: refuse
        raise Refused(503, off)
    if not isinstance(aid, str) or not aid:
        raise Refused(503, off)
    queued = False
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=30)
        rc, queued = done.returncode, "queued, not written yet" in done.stdout + done.stderr
    except (OSError, subprocess.SubprocessError):
        rc = -1
    try:
        mod.finish(aid, "ok" if rc == 0 and not queued else "failed", exit_code=rc)
    except Exception:
        pass
    if queued:                                      # gt_task queued it; the broker has not applied it yet
        return {"ok": False, "state": "queued", "applied": False, "audit_id": aid,
                "message": "The task is queued but not written yet (another session may hold the file)."}
    if rc == 0:
        return {"ok": True, "state": "applied", "applied": True, "message": "Added to %s." % payload["project"],
                "audit_id": aid}
    return {"ok": False, "state": "failed", "applied": False,
            "message": "The task was not added (gt_task exited %d)." % rc, "audit_id": aid}

def main(argv=None):
    try:
        data = sys.stdin.buffer.read(65536)
        req = json.loads(data.decode())
        args = sys.argv[1:] if argv is None else argv
        verb = args[0] if args else None
        if verb == "prepare":
            res = prepare(req.get("kind"), req.get("payload"))
        elif verb == "apply":
            res = apply(req.get("kind"), req.get("payload"), req.get("base"),
                        req.get("change_sha256"), client=req.get("client"))
        else:
            raise Refused(400, "unknown verb")
        print(json.dumps(res))
    except Refused as e:
        out = {"ok": False, "error": e.message, "status": e.status}
        if e.code is not None:
            out["code"] = e.code
        print(json.dumps(out))
    except Exception as exc:
        out = {"ok": False, "error": f"the wizard failed ({type(exc).__name__})", "status": 500}
        print(json.dumps(out))

if __name__ == "__main__":
    sys.exit(main())
