#!/usr/bin/env python3
"""gt_ui_terms.py: the console's word lists for autocomplete (owner request 2026-11-21).

  * terms(project)   the words that matter in the loaded project: the owner's own list first (Projects/<slug>/console-terms.md,
                     one word or phrase per line, `#` starts a comment), then the vault's vocabulary pack, then the names of the
                     project's own files. Plain data, no model: the same project gives the same list.
  * files(root, q)   the files and folders under a session's folder (or the vault) whose path holds q, for the `@` picker.
                     Names only: nothing is opened or read. No links, no dot files, no build or cache folders.

Both lists are untrusted data to the page: it shows them as text and inserts them into the prompt box, nothing more. Standard
library only; no network.
"""
import os
import re
from pathlib import Path

TERMS_MAX = 400
TERM_MAX_CHARS = 60
DEF_MAX_CHARS = 200
LIST_FILE_MAX_BYTES = 64 * 1024
FILES_RESULT_MAX = 30
FILES_SCAN_MAX = 6000
FILES_DEPTH_MAX = 6
SKIP_DIRS = {".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".pytest_cache",
             ".mypy_cache", ".obsidian", ".idea", ".vscode", "target"}
TERM_OK = re.compile(r"^[\w][\w .+#@/:()'\-]{0,%d}$" % (TERM_MAX_CHARS - 1))
FILE_EXT_OK = {".md", ".txt", ".json", ".py", ".js", ".ts", ".html", ".css", ".sh", ".yml", ".yaml", ".toml", ".csv", ".tsv",
               ".cs", ".php", ".sql", ".ini", ".cfg", ".xml", ".log", ".jsonl"}


def _clean(t):
    t = re.sub(r"^[-*+]\s+", "", str(t).strip())
    return t if t and TERM_OK.match(t) else ""


def _meaning(d):
    """A meaning for the hover: plain text of at most DEF_MAX_CHARS, markup characters dropped, one line; '' when there is none."""
    t = re.sub(r"[<>\x00-\x1f\x7f`]", " ", str(d or ""))
    t = re.sub(r"\s+", " ", t).strip()
    return t[:DEF_MAX_CHARS - 1] + "\u2026" if len(t) > DEF_MAX_CHARS else t


def _split(line):
    """'term | meaning' or 'term \u2014 meaning' -> (term, meaning); a plain line -> (line, '')."""
    m = re.match(r"^(.*?)\s+(?:\||\u2014|\u2013)\s+(.*)$", line)
    return (m.group(1), m.group(2)) if m else (line, "")


def owner_list(pdir):
    """[(word, meaning)] from Projects/<slug>/console-terms.md, in file order; [] when there is none or it is not a plain
    small file. A line is `word`, `word | meaning` or `word \u2014 meaning`."""
    f = Path(pdir) / "console-terms.md"
    try:
        if f.is_symlink() or not f.is_file() or f.stat().st_size > LIST_FILE_MAX_BYTES:
            return []
        lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    out = []
    for ln in lines:
        ln = ln.split(" #", 1)[0] if not ln.lstrip().startswith("#") else ""      # `#` starts a comment
        word, meaning = _split(ln)
        t = _clean(word)
        if t:
            out.append((t, _meaning(meaning)))
    return out


def vocabulary(vault):
    """The words of the vault's vocabulary pack (the same source /gt:gt-context renders); [] when it cannot be read."""
    try:
        import gt_context
        sections, _problems = gt_context.gather(str(vault), ["vocabulary"])
    except Exception:                                      # noqa: BLE001 -- a missing or broken pack is no list, never an error
        return []
    out = []
    for sec in sections:
        for row in sec.get("rows", []):
            e = row.get("entry") or {}
            w = e.get("term") or e.get("word") or e.get("name") or e.get("id")
            t = _clean(w) if isinstance(w, str) else ""
            if t:
                out.append((t, _meaning(e.get("definition") or e.get("meaning") or e.get("def") or e.get("description"))))
    return out


def project_file_names(pdir):
    """Names of the files in the project folder (two levels), the way a person types them."""
    out, base = [], str(pdir)
    for dp, dns, fns in os.walk(base):
        dns[:] = sorted(d for d in dns if d not in SKIP_DIRS and not d.startswith("."))
        if dp[len(base):].count(os.sep) >= 2:
            dns[:] = []
        for f in sorted(fns):
            if not f.startswith(".") and Path(f).suffix.lower() in FILE_EXT_OK:
                out.append((f, ""))
        if len(out) >= TERMS_MAX:
            break
    return out


def terms(project, home=None, vault=None):
    """-> [{"t": word, "src": "list" | "vocab", "def": meaning (when there is one)}], the owner's list first, no
    repeats (any case), at most TERMS_MAX. The meaning is what the page shows on hover. File names are not offered
    here: `@` is the explicit file picker (files())."""
    import gt_ui_assets as AS
    pdir = AS.project_dir(project, home)
    v = vault if vault is not None else AS.vault_root(home)
    out, seen = [], set()

    def add(words, src):
        for w, meaning in words:
            k = w.lower()
            if k in seen or len(out) >= TERMS_MAX:
                continue
            seen.add(k)
            row = {"t": w, "src": src}
            if meaning:
                row["def"] = meaning
            out.append(row)
    if pdir is not None:
        add(owner_list(pdir), "list")
    if v is not None:
        add(vocabulary(v), "vocab")
    return out


def files(root, q, limit=FILES_RESULT_MAX):
    """-> [{"p": relative path, "d": True for a folder}] under `root` whose path holds q (any case), best first: a name that
    starts with q, then a name that holds it, then a path that holds it; shallower before deeper. Nothing is read."""
    try:
        base = os.path.realpath(str(root))
    except (OSError, ValueError):
        return []
    if not os.path.isdir(base):
        return []
    q = str(q or "").lower().lstrip("@").replace("\\", "/")
    if "\x00" in q or ".." in q.split("/"):
        return []
    scored, seen = [], 0
    for dp, dns, fns in os.walk(base):
        rel_dir = os.path.relpath(dp, base).replace(os.sep, "/")     # slashed once: shown and matched, never a path
        depth = 0 if rel_dir == "." else rel_dir.count("/") + 1
        dns[:] = sorted(d for d in dns if d not in SKIP_DIRS and not d.startswith(".") and not os.path.islink(os.path.join(dp, d)))
        if depth >= FILES_DEPTH_MAX:
            dns[:] = []
        for name, is_dir in [(d, True) for d in dns] + [(f, False) for f in sorted(fns)]:
            if name.startswith(".") or (not is_dir and os.path.islink(os.path.join(dp, name))):
                continue
            seen += 1
            rel = name if rel_dir == "." else (rel_dir + "/" + name)
            low, nlow = rel.lower(), name.lower()
            if q:
                if nlow.startswith(q):
                    rank = 0
                elif q in nlow:
                    rank = 1
                elif q in low:
                    rank = 2
                else:
                    continue
            else:
                rank = 0
            scored.append((rank, rel.count("/"), len(rel), rel, is_dir))
        if seen >= FILES_SCAN_MAX:
            break
    scored.sort()
    return [{"p": r + ("/" if d else ""), "d": d} for _, _, _, r, d in scored[:limit]]
