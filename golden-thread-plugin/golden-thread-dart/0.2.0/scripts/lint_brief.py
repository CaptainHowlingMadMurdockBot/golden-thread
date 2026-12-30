#!/usr/bin/env python3
"""Check a DART brief BEFORE it is launched. Each check is a cause that cost a build on 2026-12-20.
usage: lint_brief.py BRIEF.md [--tree TREE] [--read FILE ...]   exit 0 clean, 1 findings (printed one per line)"""
import argparse
import os
import re
import sys

sys.argv_saved = list(sys.argv)
PLUG = "golden-thread-plugin"
FENCE = chr(96) * 3


def findings(text, tree, reads):
    out = []
    body = "\n".join(l for l in text.split("\n") if not l.startswith("lint-ignore:")).rstrip("\n")
    last = body.split("\n")[-1].rstrip() if body else ""
    # R64: cut off mid-sentence (item 4 ended at "Refuse th")
    if not body:
        out.append("R64 the brief is empty")
    elif not re.search(r"[.)`\"'!?:|]$", last) and not last.startswith("#"):
        out.append("R64 the last line does not end like a finished sentence (cut off?): ..." + last[-60:])
    if text.count(FENCE) % 2:
        out.append("R64 an unclosed " + FENCE + " fence (cut off?)")
    # R64 again: a paragraph that stops mid-word just before a heading (item 4's brief lost its tail mid-file)
    lines = text.split("\n")
    for i, line in enumerate(lines[:-1]):
        nxt = next((x for x in lines[i + 1:] if x.strip()), "")
        if line.strip() and not line.startswith(("#", "-", "*", "|", "    ", FENCE)) and re.search(r"[A-Za-z0-9]$", line.rstrip()) \
                and nxt.startswith("#") and len(line) > 40 and not re.search(r"\b(Problem|Change|Why)\b", line):
            out.append("R64 line %d ends without punctuation right before a heading (cut off?): ...%s" % (i + 1, line[-50:]))
    # named paths must exist (R51)
    root = os.path.join(tree, PLUG) if tree and os.path.isdir(os.path.join(tree, PLUG)) else tree
    ignore = set(x.strip() for m in re.findall(r"(?m)^lint-ignore:\s*(.+)$", text) for x in m.split(","))
    for token in sorted(set(re.findall(r"`([\w./-]+\.(?:py|md|json|sh|html|txt|tsv))`", text))):
        if token in ignore:
            continue
        if root and not os.path.exists(os.path.join(root, token)) and not re.search(r"(create|new file|placeholder|add a new)", text, re.I):
            out.append("R51 names a file that is not in the tree: " + token)
    # R47b: a --read file with private literals must come with --excerpt
    for rel in reads:
        path = os.path.join(root, rel) if root else rel
        try:
            hit = [i for i, l in enumerate(open(path, encoding="utf-8", errors="replace"), 1) if re.search(r"192\.168\.\d", l)]
        except OSError:
            continue
        if hit:
            out.append("R47b %s has 192.168 on lines %s: pass --excerpt that avoids them" % (rel, hit[:5]))
    # R67: a test that runs land/commit/graded/committed_tests cannot, in the grader sandbox (no farm install, no scanner)
    if re.search(r"\b(land|commit|graded|committed_tests)\(", text) and not re.search(r"mock\.patch|patch .*on the .dart_step. module|must never let the real", text):
        out.append("R67 the brief touches land/commit/graded but does not say which functions the hidden tests must patch")
    # every named case needs an exact expected value
    if re.search(r"tests that must pass", text, re.I) is None:
        out.append("R50 no 'Tests that must pass' section: the test writer has nothing to hold the build to")
    if not re.search(r"(?im)^\**rare inputs\**\s*[:.-]", text):
        out.append("R70 no 'Rare inputs:' line: say how bad UTF-8, a short write, a bare CR, an empty value and a missing file behave "
                   "(or 'n/a: <why>'); three reviewer HOLDs on these cost a round on 7 of 9 items (2026-12-21)")
    # R72/R73: inspect only the tests section, through the next level-two heading
    all_lines = text.split("\n")
    tests_start = next((i for i, line in enumerate(all_lines)
                        if re.search(r"Tests that must pass", line, re.I)), None)
    if tests_start is not None:
        tests_end = next((i for i in range(tests_start + 1, len(all_lines))
                          if all_lines[i].startswith("## ")), len(all_lines))
        test_lines = all_lines[tests_start:tests_end]
        skip_patterns = (
            r"\b(skipUnless|skipIf|skipTest)\b",
            r"\b(skipped|skip(s)?)\b[^.\n]{0,40}\b(not importable|not installed|missing|unavailable)\b",
            r"\bif\b[^.\n]{0,30}\b(importable|installed|available)\b",
        )
        if any(not re.search(r"no test|never skip|does not skip", line, re.I)
               and any(re.search(pattern, line, re.I) for pattern in skip_patterns)
               for line in test_lines):
            out.append("R72 the tests may skip when an optional module is missing: the pass and skip counts then differ between runs "
                       "and the build is rejected (2026-12-22, row totpsigncrypto); test against fixed known answers and say no test skips")
        if any("`" not in line and re.search(r"\bthe\b[^`\n]{0,40}\b(function|method|helper|routine)\b", line, re.I)
               for line in test_lines):
            out.append("R73 a test line names a function only in words: name it in backticks with its signature so the test writer "
                       "calls the real one (2026-12-22, row gateallinbaseline)")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("brief")
    ap.add_argument("--tree", default=os.environ.get("DART_TREE") or os.getcwd())
    ap.add_argument("--read", action="append", default=[])
    a = ap.parse_args()
    text = open(a.brief, encoding="utf-8").read()
    got = findings(text, a.tree, a.read)
    for line in got:
        print(line)
    if not got:
        print("brief ok")
    return 1 if got else 0


if __name__ == "__main__":
    sys.exit(main())
