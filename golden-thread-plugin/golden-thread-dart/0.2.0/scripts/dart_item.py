#!/usr/bin/env python3
"""dart_item.py --title T --design FILE_OR_TEXT --edit PATH [--edit PATH] [--read PATH] [--excerpt PATH=1-20,40-60]
[--test-net] --tree TREE [--out DIR] [--dry-run]: take ONE bare item through DART to done.

You give a title and a design. This makes the three files dart_feed.py expects (rows.json, items.json, full/<ID>.json),
picks a safe row id from the title, puts them in a fresh OUT folder (default ~/.gt-scratch/keep/feed-item-<id>-<time>),
then runs dart_feed.py on them in the foreground (-j 1) and prints results.tsv. DART writes the tests, builds, reviews and
commits; nothing else is needed from you. --dry-run only writes the files and prints the command.

Paths are plain relative paths inside the plugin folder: no absolute path, no "..", no empty part."""
import argparse
import datetime
import json
import os
import re
import subprocess
import sys

TOOLS = os.path.dirname(os.path.abspath(__file__))
ROW_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]*")      # dart_feed.py's own rule for a row id
CUT = 500                                              # dart_feed.full_design: a design this long is read from full/
DOC_REL = "Projects/golden-thread/build-self-repair.md"
REGISTRY = "~/.gt-scratch/keep/dart-loop/remediations.tsv"


def row_id(title):
    """-> a row id from the title: letters and digits, at most 40 characters, never empty."""
    got = re.sub(r"[^A-Za-z0-9]+", "", title or "")[:40]
    return got or "item"


def check_path(rel):
    """Exits unless `rel` is a plain relative path inside the plugin folder."""
    parts = rel.split("/") if isinstance(rel, str) else [""]
    if not rel or os.path.isabs(rel) or any(p in ("", ".", "..") for p in parts):
        sys.exit("refused: %r is not a plain relative path inside the plugin folder" % (rel,))


def build_row(rid, edit, read, excerpt, net):
    if not edit:
        sys.exit("refused: name at least one --edit file")
    for rel in list(edit) + list(read):
        check_path(rel)
    row = {"id": rid, "edit": list(edit)}
    if read:
        row["read"] = list(read)
    if excerpt:
        for spec in excerpt:
            path = spec.split("=", 1)[0]
            check_path(path)
            if path not in edit and path not in read:
                sys.exit("refused: --excerpt names %r, which is not an --edit or --read file" % path)
        row["excerpt"] = list(excerpt)
    if net:
        row["test_net"] = True
    return row


def excerpt_bytes(full, ranges):
    """-> how many bytes the 1-based inclusive line ranges "a-b,c-d" of the file FULL hold."""
    with open(full, "rb") as fh:
        raw = fh.read().split(b"\n")
    if raw and raw[-1] == b"":
        raw.pop()
    total = 0
    for part in ranges.split(","):
        lo, _, hi = part.partition("-")
        lo, hi = int(lo), int(hi or lo)
        total += sum(len(line) + 1 for line in raw[max(lo, 1) - 1:hi])
    return total


def auto_excerpt(tree, edit, read, design):
    """-> the --excerpt specs dart_excerpts.choose picks for the large files ([] when all fit as they are).
    Exits when the files do not fit even after the cut: the item must be split."""
    if TOOLS not in sys.path:
        sys.path.insert(0, TOOLS)
    import dart_excerpts
    files = list(edit) + list(read)
    specs = list(dart_excerpts.choose(tree, files, design))
    limit = dart_excerpts.DEFAULT_LIMIT
    cut = dict(spec.rsplit("=", 1) for spec in specs)
    sizes = {}
    for rel in files:
        if rel in sizes:
            continue
        full = os.path.join(tree, rel)
        try:
            sizes[rel] = excerpt_bytes(full, cut[rel]) if rel in cut else os.path.getsize(full)
        except (OSError, ValueError):
            sizes[rel] = 0
    total = sum(sizes.values())
    if total > limit:
        largest = sorted(sizes.items(), key=lambda kv: (-kv[1], kv[0]))[:3]
        sys.exit("refused: the files are %d bytes, over the limit of %d, even after cutting; split the item into "
                 "smaller items. Largest files: %s"
                 % (total, limit, ", ".join("%s (%d bytes)" % kv for kv in largest)))
    return specs


def read_design(value):
    """A design is a file's text when VALUE names a file, else VALUE itself. Never empty."""
    text = value
    if os.path.isfile(value):
        with open(value, encoding="utf-8") as fh:
            text = fh.read()
    text = text.strip()
    if not text:
        sys.exit("refused: the design is empty")
    return text


def write_files(out, rid, title, design, row):
    """rows.json and items.json; the whole design goes to full/<id>.json when it is CUT characters or more."""
    os.makedirs(out, exist_ok=True)
    short = design if len(design) < CUT else design[:CUT]
    with open(os.path.join(out, "rows.json"), "w", encoding="utf-8") as fh:
        json.dump([row], fh, indent=1)
    with open(os.path.join(out, "items.json"), "w", encoding="utf-8") as fh:
        json.dump([{"id": rid, "title": title, "design": short}], fh, indent=1)
    if len(design) >= CUT:
        os.makedirs(os.path.join(out, "full"), exist_ok=True)
        with open(os.path.join(out, "full", rid + ".json"), "w", encoding="utf-8") as fh:
            json.dump({"design": design}, fh, indent=1)


def feed_argv(out, tree, full):
    argv = [sys.executable, "-B", os.path.join(TOOLS, "dart_feed.py"), os.path.join(out, "rows.json"),
            "--items", os.path.join(out, "items.json")]
    if full:
        argv += ["--full", os.path.join(out, "full")]
    return argv + ["--tree", tree, "--out", out, "-j", "1"]


def default_out(rid):
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    return os.path.join(os.path.expanduser("~"), ".gt-scratch", "keep", "feed-item-%s-%s" % (rid, stamp))


def vault_doc_path(home=None):
    """Return DOC_REL joined to the vault path from config, or DOC_REL alone if unavailable."""
    home = home or os.path.expanduser("~")
    cfg_path = os.path.join(home, ".claude", "vault-config.json")
    try:
        with open(cfg_path, encoding="utf-8") as fh:
            cfg = json.load(fh)
        vault = cfg.get("vault_path", "")
        if vault:
            return os.path.join(vault, DOC_REL)
    except Exception:
        pass
    return DOC_REL


def next_steps(out, results_text, now=None, home=None):
    """Return the next-steps text if the build did not commit, else ''."""
    if results_text:
        for line in results_text.strip().split("\n"):
            parts = line.split("\t")
            if len(parts) >= 2 and parts[1] == "committed":
                return ""
    stamp = (now or datetime.datetime.now()).strftime("%Y-%m-%d %H:%M")
    home = home or os.path.expanduser("~")
    doc = vault_doc_path(home)
    registry = os.path.expanduser(REGISTRY)
    return (
        "BUILD DID NOT COMMIT. Follow the self-repair process, do not just retry:\n"
        "  1. Same problem failed twice? Run the optimizer: python3 -B dart_optimize.py --jobs jobs.jsonl --until \"%s\" --days 3 --out %s/optimize\n"
        "  2. Look the cause up in the registry: %s\n"
        "  3. Build the fix as its own DART item, record it in the ledger and the registry, then retry.\n"
        "  Process document: %s"
    ) % (stamp, out, registry, doc)


def heal_note(out, results_text, jobs_path=None, registry=None):
    """Return a block showing what heal WOULD do for the first failing line; '' on any problem. Observe only."""
    try:
        if TOOLS not in sys.path:
            sys.path.insert(0, TOOLS)
        first = None
        for line in (results_text or "").split("\n"):
            fields = line.split("\t")
            if len(fields) >= 2 and fields[1] != "committed":
                first = fields
                break
        if first is None:
            return ""
        name = first[0]
        status = first[1]
        if not name or not status:
            return ""
        if len(first) > 2 and not first[2]:
            return ""
        detail = first[2] if len(first) > 2 else ""
        rec = {"name": name, "result": status + ": " + detail, "job_id": ""}
        import dart_repair
        import dart_heal
        jobs = jobs_path or os.path.join(os.path.expanduser("~"), ".gt-scratch", "keep", "dart", "jobs.jsonl")
        records = dart_repair._read_log(jobs)
        c = dart_repair.counts(records + [rec], rec)
        lvl = dart_repair.level(c)
        reg = registry or os.path.expanduser(REGISTRY)
        rows = dart_heal.read_rows(reg)
        findings = dart_heal.read_findings(os.path.join(out, "optimize", "optimize.json"))
        d = dart_heal.decide(cause=c["cause"] or "", level=lvl, rows=rows, findings=findings)
        lines = [
            "HEAL DECISION (observe only, nothing was done):",
            "  action: %s" % d["action"],
            "  why: %s" % d["why"],
            "  need_optimizer: %s" % ("yes" if d["need_optimizer"] else "no"),
        ]
        if isinstance(d["row"], str):
            lines.append("  registry row: %s" % d["row"])
        return "\n".join(lines)
    except Exception:
        return ""


def main(argv=None):
    ap = argparse.ArgumentParser(description="take one bare item through DART to done")
    ap.add_argument("--title", required=True)
    ap.add_argument("--design", required=True, help="a file, or the design text itself")
    ap.add_argument("--edit", action="append", default=[], help="a file the build may change (repeatable)")
    ap.add_argument("--read", action="append", default=[], help="a file the build may only read (repeatable)")
    ap.add_argument("--excerpt", action="append", default=[], help="PATH=1-20,40-60: send only these parts of PATH")
    ap.add_argument("--test-net", action="store_true", help="the tests start a stand-in server")
    ap.add_argument("--claude-first", action="store_true", help="Claude's one turn goes first (hosted engines paused)")
    ap.add_argument("--tree", required=True)
    ap.add_argument("--out", default="")
    ap.add_argument("--dry-run", action="store_true", help="write the files and print the command; run nothing")
    a = ap.parse_args(argv)
    rid = row_id(a.title)
    if not ROW_ID.fullmatch(rid):
        sys.exit("refused: %r is not a usable row id" % rid)
    row = build_row(rid, a.edit, a.read, a.excerpt, a.test_net)
    if a.claude_first:
        row["claude_first"] = True
    design = read_design(a.design)
    if not a.excerpt:                            # a typed --excerpt always wins
        specs = auto_excerpt(os.path.abspath(a.tree), a.edit, a.read, design)
        if specs:
            row["excerpt"] = specs
            print("cut %d large files to the parts the brief names" % len(specs))
    out = os.path.abspath(a.out or default_out(rid))
    if os.path.isdir(out) and os.listdir(out):
        sys.exit("refused: %s already holds files; give a fresh --out" % out)
    write_files(out, rid, a.title, design, row)
    cmd = feed_argv(out, os.path.abspath(a.tree), len(design) >= CUT)
    print("row %s, files in %s" % (rid, out))
    if a.dry_run:
        print("would run: " + " ".join(cmd))
        return 0
    if TOOLS not in sys.path:
        sys.path.insert(0, TOOLS)
    import dart_stage_store
    job = os.environ.get("DARTQ_JOB") or ""      # set by the queue's master for the job it starts
    dart_stage_store.note(dart_stage_store.key(rid), "queue", bool(job),
                          "queue job " + job if job else "not started by the queue")
    subprocess.run(cmd, cwd=TOOLS)
    results = os.path.join(out, "results.tsv")
    results_text = ""
    if os.path.isfile(results):
        with open(results, encoding="utf-8") as fh:
            results_text = fh.read()
        print(results_text.rstrip("\n"))
    else:
        print("no results.tsv: the feed wrote none (see %s/feed)" % out)
    steps = next_steps(out, results_text)
    if steps:
        print(steps)
        note = heal_note(out, results_text)
        if note:
            print(note)
        with open(os.path.join(out, "NEXT-STEPS.txt"), "w", encoding="utf-8") as fh:
            fh.write(steps + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
