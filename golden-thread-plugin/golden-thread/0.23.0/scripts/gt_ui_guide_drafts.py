"""
gt_ui_guide_drafts.py

A tiny, safe storage for half‑finished “guide” answers.

Public API:
* save(home, guide, guide_sha, step, answers, scan,
        draft_id=None, secret_fields=(), now=None) -> dict
* load(home, draft_id, now=None) -> dict | None
* listing(home, now=None) -> list[dict]
* delete(home, draft_id) -> bool
"""

from __future__ import annotations

import json
import os
import re
import secrets
import stat
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

# --------------------------------------------------------------------------- #
# Constants & regexes
# --------------------------------------------------------------------------- #

_GUIDE_RE = re.compile(r"[a-z][a-z0-9-]{1,39}\Z")
_GUIDE_SHA_RE = re.compile(r"[0-9a-f]{64}\Z")
_STEP_RE = re.compile(r"[a-z][a-z0-9_-]{0,39}\Z")
_DRAFT_ID_RE = re.compile(r"[A-Za-z0-9_-]{8,64}\Z")

_MAX_DRAFT_SIZE = 64 * 1024          # 64 KiB
_EXPIRY_SECONDS = 7 * 24 * 60 * 60  # 7 days
_MAX_DRAFTS = 20

# --------------------------------------------------------------------------- #
# Helper utilities
# --------------------------------------------------------------------------- #


def _drafts_folder(home: str) -> Path:
    """Return the absolute Path to the drafts folder (no symlink resolution)."""
    base = Path(home).expanduser()
    return base / ".claude" / "golden-thread" / "forms" / "drafts"


def _ensure_folder(folder: Path) -> bool:
    """
    Create the folder with mode 0o700 if it does not exist.
    Return False if the folder (or any component) is a symlink.
    """
    try:
        # Reject any symlink in the path, including the folder itself.
        # only gt's own part under the home: a home reached through a link (macOS /var) is the person's business
        for part in [folder] + list(folder.parents)[:3]:     # drafts, forms, golden-thread, .claude
            if part.is_symlink():
                return False
        folder.mkdir(parents=True, exist_ok=True)
        folder.chmod(0o700)
        return True
    except Exception:
        return False


def _draft_path(folder: Path, draft_id: str) -> Path:
    """Full path to a draft file."""
    return folder / f"{draft_id}.json"


def _valid_guide(guide: Any) -> bool:
    return isinstance(guide, str) and bool(_GUIDE_RE.fullmatch(guide))


def _valid_sha(sha: Any) -> bool:
    return isinstance(sha, str) and bool(_GUIDE_SHA_RE.fullmatch(sha))


def _valid_step(step: Any) -> bool:
    return isinstance(step, str) and bool(_STEP_RE.fullmatch(step))


def _valid_draft_id(did: Any) -> bool:
    return isinstance(did, str) and bool(_DRAFT_ID_RE.fullmatch(did))


def _scan_recursive(value: Any, scan: Callable[[str], bool]) -> bool:
    """Return True if any string inside *value* triggers *scan*."""
    if isinstance(value, str):
        return scan(value)
    if isinstance(value, dict):
        for k, v in value.items():
            if isinstance(k, str) and scan(k):
                return True
            if _scan_recursive(v, scan):
                return True
    if isinstance(value, (list, tuple)):
        for item in value:
            if _scan_recursive(item, scan):
                return True
    return False


def _without(value, names):
    """The answers with every secret field removed, at any depth."""
    if isinstance(value, dict):
        return {k: _without(v, names) for k, v in value.items() if k not in names}
    if isinstance(value, list):
        return [_without(v, names) for v in value]
    return value


def _generate_id() -> str:
    """Generate a random url‑safe id that satisfies the draft‑id regex."""
    while True:
        cand = secrets.token_urlsafe(12)
        if _valid_draft_id(cand):
            return cand


def _now_seconds(now: float | None) -> float:
    return now if now is not None else time.time()


def _load_raw(path: Path) -> dict | None:
    """Read JSON from *path*; return None on any error or if path is a symlink."""
    try:
        if not path.is_file() or path.is_symlink():
            return None
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _validate_loaded(data: dict) -> bool:
    """Validate the structure and types of a loaded draft."""
    try:
        if not isinstance(data, dict):
            return False
        if not _valid_draft_id(data.get("id")):
            return False
        if not _valid_guide(data.get("guide")):
            return False
        if not _valid_sha(data.get("guide_sha")):
            return False
        if not _valid_step(data.get("step")):
            return False
        if not isinstance(data.get("answers"), dict):
            return False
        saved = data.get("saved_at")
        if not isinstance(saved, (int, float)):
            return False
        return True
    except Exception:
        return False


def _cleanup(folder: Path, now: float) -> None:
    """
    Remove expired drafts, corrupt drafts, and enforce the maximum count.
    """
    drafts: list[tuple[float, Path]] = []
    for entry in folder.iterdir():
        if not entry.is_file() or entry.suffix != ".json" or entry.is_symlink():
            continue
        raw = _load_raw(entry)
        if raw is None or not _validate_loaded(raw):
            try:
                entry.unlink()
            except Exception:
                pass
            continue
        saved = raw["saved_at"]
        if saved + _EXPIRY_SECONDS < now:
            try:
                entry.unlink()
            except Exception:
                pass
            continue
        drafts.append((saved, entry))

    drafts.sort(key=lambda x: x[0])  # oldest first

    while len(drafts) > _MAX_DRAFTS:
        _, path = drafts.pop(0)
        try:
            path.unlink()
        except Exception:
            pass


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #


def save(
    home: str,
    guide: str,
    guide_sha: str,
    step: str,
    answers: Mapping[str, Any],
    scan: Callable[[str], bool],
    draft_id: str | None = None,
    secret_fields: Iterable[str] = (),
    now: float | None = None,
) -> dict:
    """
    Store a draft. Returns {"ok": True, "id": <id>} on success,
    otherwise {"ok": False, "why": <text>}.
    """
    # Validate inputs
    if not isinstance(home, str):
        return {"ok": False, "why": "invalid home"}
    folder = _drafts_folder(home)
    if not _ensure_folder(folder):
        return {"ok": False, "why": "invalid folder"}

    if not _valid_guide(guide):
        return {"ok": False, "why": "invalid guide name"}
    if not _valid_sha(guide_sha):
        return {"ok": False, "why": "invalid guide sha"}
    if not _valid_step(step):
        return {"ok": False, "why": "invalid step"}
    if not isinstance(answers, dict):
        return {"ok": False, "why": "answers must be a dict"}
    if draft_id is not None and not _valid_draft_id(draft_id):
        return {"ok": False, "why": "invalid draft id"}

    # Deep‑copy answers and strip secret fields
    try:
        answers_copy = json.loads(json.dumps(answers))
    except Exception:
        return {"ok": False, "why": "answers not JSON‑serialisable"}
    answers_copy = _without(answers_copy, set(secret_fields))

    # Scan for credentials
    try:
        if _scan_recursive(answers_copy, scan):
            return {"ok": False, "why": "credential detected"}
    except Exception:
        return {"ok": False, "why": "scanner error"}

    saved_at = _now_seconds(now)
    draft_dict = {
        "id": draft_id if draft_id is not None else _generate_id(),
        "guide": guide,
        "guide_sha": guide_sha,
        "step": step,
        "answers": answers_copy,
        "saved_at": saved_at,
    }

    # Serialize and size‑check
    try:
        payload = json.dumps(draft_dict, separators=(",", ":"), ensure_ascii=False)
    except Exception:
        return {"ok": False, "why": "serialization error"}
    if len(payload.encode("utf-8")) > _MAX_DRAFT_SIZE:
        return {"ok": False, "why": "draft too large"}

    draft_path = _draft_path(folder, draft_dict["id"])

    # Refuse to overwrite a symlink
    if draft_path.exists() and draft_path.is_symlink():
        return {"ok": False, "why": "invalid draft path"}

    tmp_path = draft_path.with_name(".%s.%s.tmp" % (draft_path.name, secrets.token_hex(6)))
    try:
        fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as tmp_f:
            tmp_f.write(payload)
        os.replace(str(tmp_path), str(draft_path))
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except Exception:
            pass
        return {"ok": False, "why": "write error"}

    # Cleanup old/expired drafts
    _cleanup(folder, saved_at)

    return {"ok": True, "id": draft_dict["id"]}


def load(home: str, draft_id: str, now: float | None = None) -> dict | None:
    """
    Load a draft. Returns the draft dict or None on any problem.
    """
    if not _valid_draft_id(draft_id):
        return None
    folder = _drafts_folder(home)
    if not folder.is_dir() or folder.is_symlink():
        return None
    path = _draft_path(folder, draft_id)
    raw = _load_raw(path)
    if raw is None or not _validate_loaded(raw) or raw["id"] != draft_id:
        return None
    if raw["saved_at"] + _EXPIRY_SECONDS < _now_seconds(now):
        return None
    return raw


def listing(home: str, now: float | None = None) -> list[dict]:
    """
    Return a list of drafts (without answers), newest first.
    Each entry contains: id, guide, step, saved_at.
    """
    folder = _drafts_folder(home)
    if not folder.is_dir() or folder.is_symlink():
        return []
    now_ts = _now_seconds(now)
    result: list[dict] = []
    for entry in folder.iterdir():
        if not entry.is_file() or entry.suffix != ".json" or entry.is_symlink():
            continue
        raw = _load_raw(entry)
        if raw is None or not _validate_loaded(raw):
            continue
        if raw["saved_at"] + _EXPIRY_SECONDS < now_ts:
            continue
        result.append(
            {
                "id": raw["id"],
                "guide": raw["guide"],
                "step": raw["step"],
                "saved_at": raw["saved_at"],
            }
        )
    result.sort(key=lambda x: x["saved_at"], reverse=True)
    return result


def delete(home: str, draft_id: str) -> bool:
    """
    Delete a draft. Returns True on success, False otherwise.
    """
    if not _valid_draft_id(draft_id):
        return False
    folder = _drafts_folder(home)
    if not folder.is_dir() or folder.is_symlink():
        return False
    path = _draft_path(folder, draft_id)
    try:
        if path.is_file() and not path.is_symlink():
            path.unlink()
            return True
    except Exception:
        pass
    return False
