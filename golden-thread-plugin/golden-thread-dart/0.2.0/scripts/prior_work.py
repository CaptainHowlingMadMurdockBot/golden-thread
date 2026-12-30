#!/usr/bin/env python3
"""Prior-work search: run BEFORE any build, spawn or design, so finished work is not done twice.

usage: prior_work.py --terms word [word ...] [--files path-or-basename ...] [--out REPORT.md]

Read-only. Searches four places and writes a report; the exit code is 0 when nothing relevant was found, 3 when
something was (the builder must then read the report and say what it reuses). Stdlib only.

  1. DART held and unapplied patches   ~/.gt-scratch/keep/dart/patches/
  2. every git worktree                 uncommitted or branch-only changes that touch the files or contain the terms
  3. the vault                          tasks (README), handoffs, research.md, decisions.md of Projects/golden-thread
  4. the DART job log                   jobs.jsonl rows whose job name or text matches
"""
import argparse
import glob
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import dart_jobs  # noqa: E402

HOME = os.path.expanduser("~")
PATCHES = os.path.join(HOME, ".gt-scratch/keep/dart/patches")
VAULT = os.path.join(HOME, "Code.noindex/Obsidian")
WORKTREES = [os.path.join(HOME, "gt-worktrees"), os.path.join(HOME, "Scratch.noindex/gt-worktrees")]
VAULT_DIRS = ["Projects/golden-thread/handoff", "Projects/golden-thread"]
VAULT_FILES = ["README.md", "research.md", "decisions.md"]
MAX_HITS = 12


def words(terms):
    return [t.lower() for t in terms if t]


def match(text, terms, need=None):
    low = text.lower()
    n = sum(1 for t in terms if t in low)
    return n >= (need or max(1, (len(terms) + 1) // 2))


def score(text, terms):
    low = text.lower()
    return sum(1 for t in terms if t in low)


NOISE = ("baseline", "changelog.d", "manifest.json", "marketplace.json")


def top(scored, n=MAX_HITS):
    """[(score, text)] -> the best-scoring texts first; drop anything below the best score minus one."""
    if not scored:
        return []
    scored.sort(key=lambda x: -x[0])
    best = scored[0][0]
    return [t for sc, t in scored if sc >= max(1, best - 1)][:n]


def run(args, cwd=None, timeout=20):
    try:
        r = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout)
        return r.stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def held_patches(terms, files):
    out = []
    for p in sorted(glob.glob(os.path.join(PATCHES, "*"))):
        name = os.path.basename(p)
        blob = name
        if os.path.isfile(p) and os.path.getsize(p) < 2_000_000:
            try:
                blob += open(p, encoding="utf-8", errors="replace").read()
            except OSError:
                pass
        elif os.path.isdir(p):
            blob += " ".join(os.listdir(p))
        sc = score(blob, terms) + 2 * sum(1 for f in files if f.lower() in blob.lower())
        if sc >= max(1, (len(terms) + 1) // 2):
            out.append((sc + (name.lower().count(terms[0]) * 3 if terms else 0), "%s (%s)" % (p, "held" if name.endswith(".held") else "patch")))
    return top(out)


def worktrees(terms, files):
    seen, out = set(), []
    for root in WORKTREES:
        for w in sorted(glob.glob(os.path.join(root, "*"))):
            real = os.path.realpath(w)
            if real in seen or not os.path.exists(os.path.join(w, ".git")):
                continue
            seen.add(real)
            names = run(["git", "status", "--short"], cwd=w).splitlines()
            touched = [l[3:] for l in names if l.strip()]
            touched = [f for f in touched if not any(n in f.lower() for n in NOISE)]
            hit = [f for f in touched if any(x.lower() in f.lower() for x in files)] if files else []
            by_term = [f for f in touched if score(f, terms) >= 1] if terms else []
            named = score(os.path.basename(w), terms)
            sc = 3 * len(hit) + len(by_term) + 4 * named
            if sc:
                br = run(["git", "branch", "--show-current"], cwd=w).strip() or "(detached)"
                out.append((sc, "%s [%s]: %d changed, matching: %s" % (w, br, len(touched), ", ".join((hit + by_term)[:4]) or "(named for the topic)")))
    return top(out)


def vault(terms):
    out = []
    for d in VAULT_DIRS:
        base = os.path.join(VAULT, d)
        if not os.path.isdir(base):
            continue
        cands = []
        if d.endswith("handoff"):
            cands = sorted(glob.glob(os.path.join(base, "*.md")))[-14:]
        else:
            cands = [os.path.join(base, f) for f in VAULT_FILES]
        for p in cands:
            try:
                for i, line in enumerate(open(p, encoding="utf-8", errors="replace"), 1):
                    sc = score(line, terms)
                    if len(line) < 3000 and sc >= max(2, len(terms) - 1):
                        out.append((sc, "%s:%d: %s" % (os.path.relpath(p, VAULT), i, line.strip()[:240])))
            except OSError:
                pass
    return top(out)


def jobs(terms):
    out = []
    for path in (dart_jobs.OLD_LOG, dart_jobs.LOG):
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if match(line, terms):
                        try:
                            r = json.loads(line)
                            out.append("%s %s: %s" % (r.get("ts", r.get("time", "?")), r.get("job", r.get("name", "?")),
                                                     str(r.get("result", r.get("status", "")))[:120]))
                        except ValueError:
                            out.append(line.strip()[:200])
        except OSError:
            pass
    return out[-MAX_HITS:]


REPORT_MARK = "# Prior-work report"
MAX_AGE_S = 24 * 3600


def check_report(path, now=None):
    """-> (ok, why, hits): the report a build or design spawn must carry. ok only for a file this tool wrote,
    under a day old. hits is the number of findings it lists (0 = nothing found)."""
    import time
    try:
        p = os.path.expanduser(path)
        age = (now or time.time()) - os.path.getmtime(p)
        with open(p, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return False, "the prior-work report %r cannot be read" % path, 0
    if not text.startswith(REPORT_MARK):
        return False, "%r is not a prior_work.py report" % path, 0
    if age > MAX_AGE_S:
        return False, "the prior-work report is over a day old: run prior_work.py again", 0
    hits = sum(int(n) for n in re.findall(r"^## .*\((\d+)\)\s*$", text, re.M))
    return True, "", hits


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--terms", nargs="+", required=True)
    ap.add_argument("--files", nargs="*", default=[])
    ap.add_argument("--out")
    a = ap.parse_args()
    terms, files = words(a.terms), a.files
    sections = [("DART held and unapplied patches", held_patches(terms, files)),
                ("Worktrees with changes on these files or terms", worktrees(terms, files)),
                ("Vault: tasks, handoffs, research", vault(terms)),
                ("DART job log", jobs(terms))]
    lines = ["# Prior-work report", "terms: %s" % " ".join(terms), "files: %s" % (" ".join(files) or "-"), ""]
    total = 0
    for title, hits in sections:
        lines.append("## %s (%d)" % (title, len(hits)))
        lines += ["- " + h for h in hits[:MAX_HITS]] or ["- none"]
        lines.append("")
        total += len(hits)
    text = "\n".join(lines)
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            f.write(text)
    print(text)
    return 3 if total else 0


if __name__ == "__main__":
    sys.exit(main())
