#!/usr/bin/env python3
"""gt_ui_verify.py: the console checks the page files it serves against the release manifest (0.23.0, owner request
2026-11-14: "be certain that no file has been compromised ... at the point of execution").

  V1  every page file the server reads to build a page (shell.html, the page's template, each included fragment) is
      hashed from the BYTES IT READ, and compared with its entry in MANIFEST.json beside the release. There is no gap
      between the check and the use: the text that is served is the text that was hashed.
  V2  states: ok (same hash), differs (a listed file with another hash), unlisted (a file under the release's
      templates that the manifest does not list: added or renamed after the release), outside (a module's own page,
      not part of this release), no-manifest (nothing to compare with; reported, never "clean").
  V3  setting ui_verify_pages: report (default: record and show, serve as usual), block (a page built from a file that
      differs or is unlisted is not served: HTTP 503 naming the file), off.
  V4  nothing here can make the console less safe: a failure to verify (no manifest, unreadable) is reported as such and,
      in block mode, refuses nothing it cannot positively call wrong.
A checksum cannot stop an attacker who can rewrite both the files and the manifest; the manifest must be signed at
release for that (the plan's phase 2). This closes the case of an edited page file with the manifest untouched.
Standard library only.
"""
import hashlib
import json
import os
import threading
from pathlib import Path

MODES = ("off", "report", "block")
BAD = ("differs", "unlisted")


def mode(home=None):
    try:
        cfg = json.loads((Path(home or os.path.expanduser("~")) / ".claude" / "vault-config.json").read_text())
        v = str(cfg.get("ui_verify_pages", "report")).strip().lower() if isinstance(cfg, dict) else "report"
    except (OSError, ValueError):
        v = "report"
    return v if v in MODES else "report"


def load_manifest(version_dir):
    """-> {rel: sha256} from <version_dir>/MANIFEST.json, or None when it is missing or unreadable."""
    try:
        files = json.loads((Path(version_dir) / "MANIFEST.json").read_text(encoding="utf-8")).get("files")
    except (OSError, ValueError, AttributeError, TypeError):     # unreadable, not JSON, or not an object: no manifest
        return None
    if not isinstance(files, dict):
        return None
    return {k: (v or {}).get("sha256") for k, v in files.items() if isinstance(v, dict)}


class Verifier:
    def __init__(self, version_dir):
        self.version_dir = Path(version_dir).resolve()
        self.states = {}
        self.lock = threading.Lock()
        self._manifest = None
        self._mtime = None

    def manifest(self):
        p = self.version_dir / "MANIFEST.json"
        try:
            m = p.stat().st_mtime_ns
        except OSError:
            return None
        if m != self._mtime:
            self._manifest, self._mtime = load_manifest(self.version_dir), m
        return self._manifest

    def rel(self, path):
        """The path inside the release by the name it was asked for (links NOT followed), else None. A link that leads
        out of the release is caught in judge(): resolving here would let it pass as an outside file (review F2)."""
        try:
            return Path(os.path.abspath(str(path))).relative_to(self.version_dir).as_posix()
        except ValueError:
            try:
                return Path(path).resolve().relative_to(self.version_dir).as_posix()
            except (ValueError, OSError):
                return None

    def judge(self, rel, data, path=None):
        man = self.manifest()
        if rel is not None and path is not None:
            try:
                real = Path(path).resolve()
                inside = real == self.version_dir or self.version_dir in real.parents
            except OSError:
                inside = False
            if not inside:                      # a name in the release that leads out of it: never "outside", never ok
                return "differs"
        if rel is None:
            return "outside"
        if man is None:
            return "no-manifest"
        want = man.get(rel)
        if want is None:
            return "unlisted"
        return "ok" if hashlib.sha256(data).hexdigest() == want else "differs"

    def record(self, path, seen=None):
        """The file's bytes, read once, judged from those bytes. `seen` (a list) collects (file, state)."""
        data = Path(path).read_bytes()
        rel = self.rel(path)
        state = self.judge(rel, data, path)
        with self.lock:
            self.states[rel or str(path)] = state
        if seen is not None:
            seen.append((rel or str(path), state))
        return data

    def read(self, path, seen=None):
        """V1: the file's text, from the same bytes that were hashed."""
        return self.record(path, seen).decode("utf-8")

    def report(self):
        with self.lock:
            st = dict(self.states)
        bad = [{"file": f, "state": s} for f, s in sorted(st.items()) if s in BAD]
        none = any(s == "no-manifest" for s in st.values())
        return {"state": "no-manifest" if none else "differs" if bad else "ok" if st else "not-checked",
                "checked": len(st), "problems": bad}


def scan(version_dir, subdir="templates/ui"):
    """Every file on disk under <version_dir>/<subdir>, judged the same way: used by `gt_ui.py status` and the doctor."""
    v = Verifier(version_dir)
    root = v.version_dir / subdir
    if root.is_dir():
        for p in sorted(root.rglob("*")):
            if p.is_file() and not p.name.startswith("."):
                v.record(p)
    man = v.manifest()
    if man is not None:                                         # a listed file that is gone
        for rel in man:
            if rel.startswith(subdir + "/") and not (v.version_dir / rel).is_file():
                v.states[rel] = "differs"
    return v.report()


def line(rep):
    if rep["state"] == "no-manifest":
        return "page files: not checked (no MANIFEST.json beside this release)"
    if rep["state"] == "not-checked":
        return "page files: not checked yet"
    if rep["state"] == "ok":
        return "page files: all %d match the release manifest" % rep["checked"]
    return "page files differ from the release manifest: " + ", ".join(
        "%s (%s)" % (p["file"], p["state"]) for p in rep["problems"][:8])
