#!/usr/bin/env python3
"""gt_farm_batch.py -- label many items on the home engines in one go, and keep the evidence.

    gt_farm_batch.py run --class CLS --task TEXT --labels A,B[,C] --items FILE [--source PATH ...]
                         [--chunk N] [--truth FILE] [--vault DIR] [--out-dir DIR] [--dry-run]

FILE holds one item per line. The items are cut into chunks of N (default 40), each chunk becomes
one packet (### TASK / ### INPUTS / ### RETURN CONTRACT), and each packet goes through
`gt_farm_send.py ladder --class CLS`, so every rule of the ladder applies unchanged, and nothing is
filed here. DATA LEVELS (2026-11-13, gt_farm_levels.py): each item takes its level from the level map
(the --items file itself and every --source, which must exist; a path an item names or its text
can only raise that) and the secrets scan; ANY L3, L4, L5 or L6 item refuses the whole run before a packet is written (exit 2, the
item numbers and reasons only, never the text). Each packet is stamped with its sources, and the ladder's
one level check works the level out again over the whole packet. Since 0.23.0 a hosted engine is the broker's
alone: the ladder tries local engines, and for a class with a hosted level may then submit the packet to the broker,
which classes it again from its own text (batch names it no --source), so batch's refusal of an L3, L4, L5 or L6 item is
what keeps an item classed by its sources off that route. A packet is below L2 only when EVERY line is text of a
classed source or the shipped scaffold: --task TEXT and the --labels line are the writer's words, so they
must be lines of a --source file (a class note in the vault) or the packet is L2. After each chunk is parsed its held
result (in the farm review dir only) and the packet copy are DELETED; a dry run keeps the packet
files for reading. This script only builds, classes, sends, parses and measures.

What it keeps: a TSV of item -> label per chunk in the out-dir (default
~/.claude/golden-thread/farm/batch-out/<time>, never the vault), and one line per chunk in the
batch log ~/.claude/golden-thread/farm/batch.jsonl (file mode 600, folder 700): class, engine,
items, parsed, prompt and completion tokens, seconds, and, when --truth FILE (one label per line,
in item order) is given, how many labels match it. The log is evidence only and carries no
authority: nothing reads it to raise a level.

Exit: 0 every chunk parsed, 3 a chunk was refused, escalated or could not be parsed, 2 bad input or an L3, L4, L5 or L6 item.
Thin slice of design 20a: no availability table, no go-live record, no shadow scorer yet.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import gt_farm_env  # noqa: E402 -- standard library only; first, before any other farm, core or gateway module
gt_farm_env.enter(__name__)  # a farm program closes its environment here (design 28 move 8); imported: no-op
import gt_farm_levels as LV        # noqa: E402 -- data levels (2026-11-13)
SEND = os.path.join(HERE, "gt_farm_send.py")
LOG_DIR = os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "farm")
LOG = os.path.join(LOG_DIR, "batch.jsonl")


def build_packet(task, labels, items, start=1):
    """-> packet text. The task and the labels each stand on a line of their own, and every other line is the
    shipped packet scaffold (templates/packet-scaffold.json), written exactly as shipped: the level check proves a
    packet line by line and BYTE FOR BYTE (fix-pass 2), so a packet goes out below L2 only when the task line, the
    labels line and every item are lines of a classed --source, as written there. The items are numbered 1, 2, 3 ..
    in every packet (the one numbered block the proof allows; `start` is kept for callers and must be 1); run()
    maps a chunk's numbers back to the item's place in the whole list."""
    if start != 1:
        raise ValueError("a packet's items are numbered from 1 (fix-pass 2); map the numbers back instead")
    out = ["### TASK", task.strip(), "Return one finding per item, in order, using only the labels listed under LABELS.",
           "", "### LABELS", " | ".join(labels), "", "### INPUTS", ""]
    for i, x in enumerate(items, 1):
        out.append("%d. %s" % (i, x))
    out += ["", "### RETURN CONTRACT", "Answer ONLY in this shape. Omit preamble.", "", "FINDINGS:",
            "- claim: item <n> is <one of the labels under LABELS>", "source: NONE",
            "confidence: high | medium | low", "GAPS:", "- <anything you could not decide, and why>", ""]
    return "\n".join(out)


def parse_answer(text, labels, start, count):
    """-> {item number: label} for the numbers start..start+count-1 that the answer labels with an allowed label."""
    allowed = {l.lower(): l for l in labels}
    got = {}
    for m in re.finditer(r"item\s+(\d+)\s+is\s+([A-Za-z0-9_\-]+)", text, re.I):
        n, lab = int(m.group(1)), m.group(2).lower()
        if start <= n < start + count and lab in allowed and n not in got:
            got[n] = allowed[lab]
    return got


def default_scanner(vault):
    """gt core's secrets scan, loaded the way gt_farm_send loads it (a scan that cannot load is fail-closed: L5)."""
    try:
        import gt_farm_send as S
        return S.secret_scanner(vault)
    except Exception:                                    # noqa: BLE001 -- no scanner: every item reads L5
        return None, "gt_farm_send could not be loaded"


def item_levels(items, sources, vault, scanner, items_file=None):
    """-> [(level, why)] per item. Base: the --items file and every --source, each through the one path function and
    the secrets scan (a missing source raises LV.NoSource). A path an item names, and the item's text (the secrets
    scan -> L5, a term rule), may only RAISE that base. Paths and rules only; item text is never returned."""
    m = LV.load_map(vault)
    srcs = ([items_file] if items_file else []) + list(sources)
    base, bwhy = LV.classify_sources(srcs, vault, m, scanner) if srcs else (LV.UNCLASSED, ["no source: L2"])
    out = []
    for it in items:
        lv, why = base, list(bwhy[:1])
        for p in LV.paths_in(it):
            pl, pw = LV.level_of_path(p, vault, m)
            if LV.rank(pl) > LV.rank(lv):
                lv, why = pl, ["names a path at %s (%s)" % (pl, pw)]
        tl, tw = LV.level_of_text(it, vault, m, scanner)
        if tl and LV.rank(tl) > LV.rank(lv):
            lv, why = tl, tw
        out.append((lv, "%s: %s" % (LV.set_by(lv, why), "; ".join(LV.public_why(why)))))
    return out


def run_ladder(packet_path, cls, vault):
    """-> (exit code, output text). The injectable seam: tests replace it. The ladder's own level check decides
    whether a hosted engine may take the (stamped) packet."""
    if not vault:
        return 2, "refused: --vault is required (the ladder table and the level map read it); nothing was sent"
    cmd = [sys.executable, SEND, "ladder", "--class", cls, packet_path, "--vault", vault]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
    return p.returncode, p.stdout + p.stderr


def view_path(output):
    m = re.search(r"read\s+(\S+\.view\.md)\s+against the packet", output)
    return m.group(1) if m else None


def engine_of(output):
    m = re.search(r"->\s+(\S+)\s+\(ladder\)", output)
    return m.group(1) if m else None


def tokens_of(output):
    m = re.search(r"prompt\s+(\d+),\s*completion\s+(\d+)", output)
    return (int(m.group(1)), int(m.group(2))) if m else (None, None)


def append_log(rec):
    os.makedirs(LOG_DIR, mode=0o700, exist_ok=True)
    fd = os.open(LOG, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(rec, sort_keys=True) + "\n")


def run(a, runner=run_ladder, log=append_log, reader=None, scanner=None):
    labels = [x.strip() for x in a.labels.split(",") if x.strip()]
    if len(labels) < 2:
        print("need at least two labels in --labels")
        return 2
    try:
        items = [l.rstrip("\n") for l in open(a.items, encoding="utf-8") if l.strip()]
    except OSError as e:
        print("cannot read --items: %s" % e)
        return 2
    truth = None
    if a.truth:
        try:
            truth = [l.strip() for l in open(a.truth, encoding="utf-8") if l.strip()]
        except OSError as e:
            print("cannot read --truth: %s" % e)
            return 2
        if len(truth) != len(items):
            print("--truth has %d labels for %d items" % (len(truth), len(items)))
            return 2
    sources = list(getattr(a, "source", None) or [])
    scanner = scanner if scanner is not None else default_scanner(a.vault)
    try:
        levels = item_levels(items, sources, a.vault, scanner, items_file=a.items)
    except LV.NoSource as e:
        print("refused: %s; nothing was written or sent" % e)
        return 2
    kept = [(i, lv, w) for i, (lv, w) in enumerate(levels, 1) if lv in LV.PACKET_NEVER]
    if kept:
        what = " or ".join(LV.label(x) for x in sorted({lv for _i, lv, _w in kept}, key=LV.rank))
        print("refused: %d item%s %s %s, which never enters a packet; nothing was written or sent:"
              % (len(kept), "" if len(kept) == 1 else "s", "is" if len(kept) == 1 else "are", what))
        for i, _lv, w in kept[:20]:
            print("  item %d: %s" % (i, w))
        return 2
    out_dir = a.out_dir or os.path.join(LV.farm_dir(), "batch-out", time.strftime("%Y%m%dT%H%M%S"))   # never the vault
    os.makedirs(out_dir, mode=0o700, exist_ok=True)
    reader = reader or (lambda p: open(p, encoding="utf-8").read())
    n = max(1, a.chunk)
    bad = 0
    total = {"items": 0, "parsed": 0, "match": 0, "scored": 0}
    for k in range(0, len(items), n):
        chunk = items[k:k + n]
        start = k + 1
        pkt = build_packet(a.task, labels, chunk)
        pid = hashlib.sha256(pkt.encode()).hexdigest()[:8]
        srcs = [LV.resolve_source(x, a.vault) for x in [a.items] + sources]
        # the level a release will work out: the items' level, raised to L2 when any line of the packet (the task,
        # the labels, an item) is not a line of a source
        lvl = LV.top(LV.packet_level(pkt, a.vault, None, scanner, sources=srcs, exact=True)[0],
                     *[lv for lv, _ in levels[k:k + n]])
        path = os.path.join(out_dir, "packet-%s-%d.md" % (a.cls, start))
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600)   # private (review N11)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(pkt)
        os.chmod(path, 0o600)
        if a.dry_run:
            print("%s: %d items, packet %s, level %s (dry run, not sent)" % (os.path.basename(path), len(chunk), pid, lvl))
            continue
        LV.stamp(pkt, lvl, srcs)
        t0 = time.time()
        vp, got, gone = None, {}, 0
        try:
            code, text = runner(path, a.cls, a.vault)
            secs = round(time.time() - t0, 1)
            vp = view_path(text)
            if vp:
                try:
                    got = {n + k: lab for n, lab in parse_answer(reader(vp), labels, 1, len(chunk)).items()}
                except OSError:
                    got = {}
        finally:                                 # judged (parsed): the held result and the packet copy go
            gone = (LV.purge_held([vp]) if vp else 0) + LV.purge_held_for_packet(path)
            LV.unstamp(pkt)
            try:
                os.remove(path)
            except OSError:
                pass
        eng = engine_of(text)
        pt, ct = tokens_of(text)
        rec = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "class": a.cls, "engine": eng, "packet": pid,
               "items": len(chunk), "parsed": len(got), "prompt_tokens": pt, "completion_tokens": ct,
               "seconds": secs, "exit": code, "level": lvl, "held_deleted": gone}
        if truth is not None and got:
            ok = sum(1 for i, lab in got.items() if truth[i - 1].lower() == lab.lower())
            rec["scored"], rec["match"] = len(got), ok
            total["scored"] += len(got)
            total["match"] += ok
        log(rec)
        total["items"] += len(chunk)
        total["parsed"] += len(got)
        tsv = os.path.join(out_dir, "labels-%s-%d.tsv" % (a.cls, start))
        with open(tsv, "w", encoding="utf-8", newline="\n") as f:
            for i in range(start, start + len(chunk)):
                f.write("%d\t%s\n" % (i, got.get(i, "")))
        status = "ok" if len(got) == len(chunk) else "INCOMPLETE"
        if not vp or len(got) != len(chunk):
            bad += 1
        print("%s: %s on %s, %d of %d labelled, %ss%s -> %s" % (
            os.path.basename(path), status, eng or "no engine (exit %s)" % code, len(got), len(chunk), secs,
            "" if truth is None or not got else ", %d of %d match truth" % (rec["match"], rec["scored"]), tsv))
        if gone:
            print("  held result deleted (%d file%s); the labels above are what is kept" % (gone, "" if gone == 1 else "s"))
    if not a.dry_run:
        line = "total: %(parsed)d of %(items)d labelled" % total
        if total["scored"]:
            line += ", agreement %d of %d (%.2f)" % (total["match"], total["scored"], total["match"] / total["scored"])
        print(line)
    return 3 if bad else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--class", dest="cls", required=True)
    r.add_argument("--task", required=True)
    r.add_argument("--labels", required=True)
    r.add_argument("--items", required=True)
    r.add_argument("--chunk", type=int, default=40)
    r.add_argument("--truth")
    r.add_argument("--source", action="append", default=[],
                   help="a file or folder the items came from (repeat); classes them by the level map")
    r.add_argument("--vault")
    r.add_argument("--out-dir")
    r.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    return run(a)


if __name__ == "__main__":
    sys.exit(main())
