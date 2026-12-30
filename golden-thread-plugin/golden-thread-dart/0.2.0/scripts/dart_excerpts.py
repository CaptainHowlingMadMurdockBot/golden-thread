#!/usr/bin/env python3
"""Pick the parts of large files a build needs.

choose(tree, files, brief, limit) returns specs of the form
"PATH=a-b,c-d" (1-based inclusive line ranges), the form that
dart_item.py --excerpt takes. Standard library only; pure apart from
reading the named files.
"""

import argparse
import os
import re
import sys

DEFAULT_LIMIT = 150 * 1024
BIG_FILE = 60 * 1024
MIN_SHARE = 24 * 1024
HEAD_LINES = 60
CONTEXT = 35
MAX_LINES_PER_WORD = 60
STRONG = 10.0
WEAK = 1.0

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_ROUTE = re.compile(r"(?<![\w/.:<])/[A-Za-z0-9_][A-Za-z0-9_\-/{}:.]*")
_CAMEL = re.compile(r"[a-z0-9][A-Z]")
_HAS_LETTER = re.compile(r"[A-Za-z]")


def _safe_path(tree, path):
    """Return the full path of a usable file, or None."""
    if not isinstance(path, str) or not path or "\x00" in path:
        return None
    if "\n" in path or "\r" in path:
        return None
    if os.path.isabs(path) or path[0] in "/\\":
        return None
    if os.path.splitdrive(path)[0]:
        return None
    if ".." in re.split(r"[\\/]", path):
        return None
    norm = os.path.normpath(path)
    if norm in ("", os.curdir) or os.path.isabs(norm):
        return None
    parts = norm.split(os.sep)
    if os.pardir in parts:
        return None
    cur = tree
    for part in parts:
        cur = os.path.join(cur, part)
        if os.path.islink(cur):
            return None
    if not os.path.isfile(cur):
        return None
    return cur


def _brief_names(brief):
    """Return (strong, plain, routes): names the brief uses.

    strong: exact-case identifiers (underscore, camelCase, CapitalCase).
    plain: lower-case words of five or more letters (matched without case).
    routes: /route strings (matched as text).
    """
    strong = set()
    plain = set()
    routes = set()
    for match in _ROUTE.findall(brief):
        route = match.rstrip(".:/-")
        if len(route) >= 2 and _HAS_LETTER.search(route):
            routes.add(route)
    for tok in _IDENT.findall(brief):
        if "_" in tok:
            if _HAS_LETTER.search(tok) and tok.strip("_"):
                strong.add(tok)
        elif _CAMEL.search(tok):
            strong.add(tok)
        elif tok.isalpha() and len(tok) >= 5:
            plain.add(tok.lower())
    return strong, plain, routes


def _ranges(kept):
    """Turn a set of line numbers into joined inclusive ranges."""
    out = []
    start = prev = None
    for n in sorted(kept):
        if start is None:
            start = prev = n
        elif n == prev + 1:
            prev = n
        else:
            out.append((start, prev))
            start = prev = n
    if start is not None:
        out.append((start, prev))
    return out


def _cut(full, share, strong, plain, routes):
    """Return the ranges to keep from one large file, or None."""
    try:
        with open(full, "rb") as fh:
            data = fh.read()
    except OSError:
        return None
    raw = data.split(b"\n")
    if raw and raw[-1] == b"":
        raw.pop()
    total = len(raw)
    if total == 0:
        return None
    sizes = [len(r) + 1 for r in raw]
    texts = [r.decode("utf-8", "replace") for r in raw]

    # word -> list of 1-based lines it is on
    where = {}
    for idx, text in enumerate(texts):
        found = set()
        if strong or plain:
            for tok in set(_IDENT.findall(text)):
                if tok in strong:
                    found.add(("s", tok))
                if plain:
                    low = tok.lower()
                    if low in plain:
                        found.add(("p", low))
        for route in routes:
            if route in text:
                found.add(("r", route))
        for key in found:
            where.setdefault(key, []).append(idx + 1)

    weights = {}
    for key in sorted(where):
        lines = where[key]
        count = len(lines)
        if count > MAX_LINES_PER_WORD:
            continue
        base = WEAK if key[0] == "p" else STRONG
        each = base / count
        for n in lines:
            weights[n] = weights.get(n, 0.0) + each

    kept = set(range(1, min(HEAD_LINES, total) + 1))
    used = sum(sizes[n - 1] for n in kept)

    hits = sorted(weights.items(), key=lambda item: (-item[1], item[0]))
    for n, weight in hits:
        if weight <= 0:
            continue
        lo = max(1, n - CONTEXT)
        hi = min(total, n + CONTEXT)
        fresh = [m for m in range(lo, hi + 1) if m not in kept]
        if not fresh:
            continue
        cost = sum(sizes[m - 1] for m in fresh)
        if used + cost > share:
            continue
        kept.update(fresh)
        used += cost
    return _ranges(kept)


def choose(tree, files, brief, limit=DEFAULT_LIMIT):
    """Return excerpt specs for the large files in `files`."""
    tree = str(tree)
    brief = brief if isinstance(brief, str) else str(brief or "")
    usable = []
    seen = set()
    for path in files or []:
        full = _safe_path(tree, path)
        if full is None:
            continue
        key = os.path.normpath(path)
        if key in seen:
            continue
        try:
            size = os.path.getsize(full)
        except OSError:
            continue
        seen.add(key)
        usable.append((path, full, size))

    if sum(size for _, _, size in usable) <= limit:
        return []

    big = [item for item in usable if item[2] > BIG_FILE]
    if not big:
        return []
    small_total = sum(size for _, _, size in usable if size <= BIG_FILE)
    share = max(MIN_SHARE, (limit - small_total) // len(big))

    strong, plain, routes = _brief_names(brief)
    specs = []
    for path, full, size in big:
        if size <= share:
            continue
        ranges = _cut(full, share, strong, plain, routes)
        if not ranges:
            continue
        specs.append(
            path + "=" + ",".join("%d-%d" % (a, b) for a, b in ranges)
        )
    return specs


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Print --excerpt specs for the large files a build needs."
    )
    parser.add_argument("--tree", required=True, help="root folder of the files")
    parser.add_argument("--brief", required=True, help="file holding the brief")
    parser.add_argument(
        "--limit", type=int, default=DEFAULT_LIMIT, help="byte limit for all files"
    )
    parser.add_argument("paths", nargs="*", help="paths relative to --tree")
    args = parser.parse_args(argv)
    with open(args.brief, "r", encoding="utf-8", errors="replace") as fh:
        brief = fh.read()
    for spec in choose(args.tree, args.paths, brief, limit=args.limit):
        sys.stdout.write(spec + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
