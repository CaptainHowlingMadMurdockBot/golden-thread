#!/usr/bin/env python3
"""gt_published.py -- the ONE place that says which gt files are "published": what the public build ships and what
install lays down, with tests and dev tools left out. Standard library only; no I/O.

Who imports it:
  * dev/public_build.py (the public build's exclusions: publish_excluded and the EXCLUDED_* lists);
  * gt-farm's level code (gt_farm_levels: a file whose REAL path lies under the source root the owner signed into
    the farm manifest, and whose path under that root `is_published` accepts, is L0 public);
  * install.sh copies, per module release, exactly INSTALLED_DIRS and INSTALLED_FILES. install.sh is a shell script,
    so it cannot import this file; tests/test_published_rules.py fails when its copy lists and these disagree.

`is_published(rel)` -- rel is a path RELATIVE TO THE PLUGIN FOLDER (golden-thread-plugin/), with / separators -- is
deliberately narrower than what publish ships, so any doubt leaves a file unpublished:
  * a module release's installed content: <module>/<x.y.z>/<dir>/... for a dir in INSTALLED_DIRS other than tests,
    or <module>/<x.y.z>/<file> for a file in INSTALLED_FILES, where <module> is golden-thread or golden-thread-<name>;
  * a top-level plugin file publish ships (no subfolder) ending .md, .sh or .py;
and never: a path with an empty, . or .. part, a backslash or a NUL; any part named tests, dev, __pycache__ or .git
(any case); any other part starting with a dot (.claude-plugin as the installed dir excepted); CLAUDE.md,
BUILD-NOTE.md, SUBMISSIONS.md or .DS_Store (any case); a .pyc or .code-workspace file; anything publish_excluded drops.
Inclusion is matched case-sensitively, exclusion case-insensitively.
"""
import re

# ---- what the public build drops (owner rulings 2026-10-01 and 2026-10-27; dev/sync-gt-src.sh skips the same) -----
# Paths are relative to the repo root; PREFIX is the plugin's place in it. EXCLUDED_PLUGIN_DIRS match only at the
# plugin root: a folder called tests/ deeper down is shipped by publish (but is never published for the level code).
EXCLUDED_BASENAMES = ("CLAUDE.md", "SUBMISSIONS.md")
EXCLUDED_PLUGIN = ("CLAUDE.md", "BUILD-NOTE.md")
EXCLUDED_PLUGIN_DIRS = ("dev/", "tests/")
EXCLUDED_ROOT_PATHS = (".github/workflows/release-check.yml",)   # repo-root files that only make sense beside dev/

# ---- what install copies for each module release (install.sh: the cache, marketplace and only-verify lists) --------
INSTALLED_DIRS = (".claude-plugin", "skills", "scripts", "templates", "commands", "hooks", "demo", "packs", "agents",
                  "workflows", "help", "walkthroughs", "docs", "tests")
INSTALLED_FILES = ("module.json", "MANIFEST.json", "retired.json", "SPEC.md")

# ---- the level code's narrower set ------------------------------------------------------------------------------------
NEVER_PARTS = ("tests", "dev", "__pycache__", ".git")                       # compared casefolded
NEVER_NAMES = ("claude.md", "build-note.md", "submissions.md", ".ds_store")  # compared casefolded
NEVER_SUFFIXES = (".pyc", ".code-workspace")
TOP_SUFFIXES = (".md", ".sh", ".py")
LEVEL_DIRS = tuple(d for d in INSTALLED_DIRS if d != "tests")
MODULE_RE = re.compile(r"\Agolden-thread(?:-[a-z0-9]+)*\Z")
SEMVER_RE = re.compile(r"\A[0-9]+\.[0-9]+\.[0-9]+\Z")


def publish_excluded(rel, prefix=""):
    """-> True when the public build drops the repo-relative path `rel` (`prefix`: the plugin's folder in the repo,
    "" when the plugin folder is the root, else ending in /)."""
    if rel.endswith(".code-workspace"):
        return True
    if rel in EXCLUDED_BASENAMES or rel in EXCLUDED_ROOT_PATHS:
        return True
    if rel.startswith(prefix):
        inner = rel[len(prefix):]
        if inner in EXCLUDED_PLUGIN or any(inner.startswith(d) for d in EXCLUDED_PLUGIN_DIRS):
            return True
    return False


def is_published(rel):
    """-> True only when the plugin-relative path `rel` (/ separators) is a published gt file by the rules above.
    Anything else, any doubt included, is False."""
    if not isinstance(rel, str) or not rel or "\\" in rel or "\x00" in rel:
        return False
    parts = rel.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return False
    low = [p.casefold() for p in parts]
    if any(p in NEVER_PARTS for p in low) or low[-1] in NEVER_NAMES or low[-1].endswith(NEVER_SUFFIXES):
        return False
    if publish_excluded(rel, ""):
        return False
    for i, p in enumerate(parts):
        if p.startswith(".") and not (i == 2 and p == ".claude-plugin" and len(parts) > 3):
            return False
    if len(parts) == 1:
        return parts[0].endswith(TOP_SUFFIXES)
    if len(parts) < 3 or not MODULE_RE.match(parts[0]) or not SEMVER_RE.match(parts[1]):
        return False
    if len(parts) == 3:
        return parts[2] in INSTALLED_FILES
    return parts[2] in LEVEL_DIRS
