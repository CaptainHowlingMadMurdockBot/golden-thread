"""gt_farm_shadow – run step of shadow farming.

The module sends a packet to a *local* engine, compares its findings with a baseline,
records the result and returns a tiny status dict.  All operations are safe:
exceptions are caught and turned into a ``recorded=False`` result.
"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time

import gt_farm_shadow_store as ST
import gt_farm_egress as EG

# ----------------------------------------------------------------------
# Constants & helpers
# ----------------------------------------------------------------------
KINDS = {
    "extract": "extraction",
    "classify": "classification",
    "log-triage": "triage",
    "quote-extract": "quote",
}


def _norm(txt: str) -> str:
    """lower‑case and collapse whitespace."""
    return " ".join(txt.lower().split())


def parse(text: str):
    """Return a set of (claim, source) tuples or ``None`` if unparsable."""
    lines = text.splitlines()
    # locate the two markers (allow surrounding spaces)
    try:
        i_find = next(i for i, l in enumerate(lines) if l.strip() == "FINDINGS:")
        i_gap = next(i for i, l in enumerate(lines[i_find + 1 :], start=i_find + 1) if l.strip() == "GAPS:")
    except StopIteration:
        return None

    findings = set()
    claim = source = None
    for raw in lines[i_find + 1 : i_gap]:
        line = raw.strip()
        if not line:
            continue
        if line.startswith("- claim:"):
            claim = _norm(line.split(":", 1)[1])
        elif line.startswith("source:"):
            source = _norm(line.split(":", 1)[1])
        elif line.startswith("confidence:"):
            continue
        else:
            return None
        if claim is not None and source is not None:
            findings.add((claim, source))
            claim = source = None
    # allow empty list → empty set
    return findings


def mechanical_settle(baseline_set, farm_set, packet_text):
    """Design 20.4: settle a quote disagreement without a model -- is each claimed text in the packet? -> None when the
    claim sets are equal (only sources differ: nothing to check), else {"agree", "dangerous"}. A farm claim that is
    not in the packet is a false claim on a fact: dangerous. A real baseline claim the farm left out is a miss."""
    base = {c for c, _ in baseline_set}
    farm = {c for c, _ in farm_set}
    if base == farm:
        return None
    packet = _norm(packet_text)

    def real(claim):              # whole words only; a blank claim proves nothing (GLM review 2026-11-26)
        want = _norm(claim)
        return bool(want) and re.search(r"(?<!\w)%s(?!\w)" % re.escape(want), packet) is not None

    if any(not real(c) for c in farm - base):
        return {"agree": False, "dangerous": True}
    if any(real(c) for c in base - farm):
        return {"agree": False, "dangerous": False}
    return {"agree": True, "dangerous": False}


# ----------------------------------------------------------------------
# Default engine and send functions
# ----------------------------------------------------------------------
def _default_engine_fn(name, services):
    try:
        import gt_farm_send as FS
    except Exception:
        return None
    try:
        path = services or FS.vault_config().get("farm_services")
        rows = FS.parse_services(path)
        for row in rows:
            if row.get("name") == name:
                return row
    except Exception:
        return None
    return None


def _default_send_fn(packet_path, engine_name, services):
    script = os.path.join(os.path.dirname(__file__), "gt_farm_send.py")
    with tempfile.TemporaryDirectory() as td:
        out_file = os.path.join(td, "out.txt")
        cmd = [
            sys.executable,
            script,
            "send",
            "--service",
            engine_name,
            "--out",
            out_file,
            "--fresh",
            packet_path,
        ]
        if services:
            cmd += ["--services", services]
        start = time.monotonic()
        proc = subprocess.run(
            cmd,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=1200,
        )
        elapsed = time.monotonic() - start
        if proc.returncode != 0 or not os.path.exists(out_file):
            raise RuntimeError("engine send failed")
        with open(out_file, encoding="utf-8") as fh:
            return fh.read(), elapsed


# ----------------------------------------------------------------------
# Core run logic
# ----------------------------------------------------------------------
def run(
    packet_path,
    engine_name,
    cls,
    baseline_path,
    *,
    store_path=None,
    base_seconds=0.0,
    base_usd=0.0,
    services=None,
    send_fn=None,
    engine_fn=None,
):
    """Execute a shadow‑run.  Never raises; always returns a dict."""
    if store_path is None:
        store_path = os.path.expanduser(
            "~/.claude/golden-thread/farm/shadow.jsonl"
        )
    if engine_fn is None:
        engine_fn = _default_engine_fn
    if send_fn is None:
        send_fn = _default_send_fn

    # 1 – class check
    if cls not in KINDS:
        return {
            "recorded": False,
            "agree": None,
            "why": f"class {cls} needs the adjudicator, which is not built",
        }

    # 2 – engine lookup & locality
    row = engine_fn(engine_name, services)
    if row is None:
        return {
            "recorded": False,
            "agree": None,
            "why": "engine lookup failed",
        }
    try:
        if not EG.is_local(row):
            return {
                "recorded": False,
                "agree": None,
                "why": "only local engines may be shadowed",
            }
    except Exception:
        return {
            "recorded": False,
            "agree": None,
            "why": "engine locality check failed",
        }

    # 3 – packet hash & baseline parsing
    try:
        with open(packet_path, "rb") as fh:
            sha = hashlib.sha256(fh.read()).hexdigest()
    except Exception as exc:
        return {
            "recorded": False,
            "agree": None,
            "why": f"cannot read packet: {exc}",
        }

    try:
        with open(baseline_path, "r", encoding="utf-8") as fh:
            baseline_text = fh.read()
        baseline_set = parse(baseline_text)
    except Exception:
        baseline_set = None
    if baseline_set is None:
        return {
            "recorded": False,
            "agree": None,
            "why": "baseline missing findings",
        }

    # 4 – duplicate detection
    try:
        existing, _ = ST.read(store_path)
    except Exception:
        existing = []
    for line in existing:
        if (
            line.get("class") == KINDS[cls]
            and line.get("engine") == engine_name
            and line.get("packet") == sha
        ):
            return {
                "recorded": False,
                "agree": None,
                "why": "already recorded",
            }

    # 5 – send to engine
    try:
        reply_text, seconds = send_fn(packet_path, engine_name, services)
    except Exception as exc:
        return {
            "recorded": False,
            "agree": None,
            "why": f"send failed: {exc}",
        }

    # 6 – parse reply
    reply_set = parse(reply_text)
    if reply_set is None:
        return {
            "recorded": False,
            "agree": None,
            "why": "reply unusable",
        }

    # 7 – compare & record
    agree = reply_set == baseline_set
    settled, dangerous = agree, False
    if not agree and cls == "quote-extract":
        try:
            with open(packet_path, encoding="utf-8") as fh:
                checked = mechanical_settle(baseline_set, reply_set, fh.read())
        except (OSError, UnicodeError):
            checked = None
        if checked is not None:
            settled, agree, dangerous = True, checked["agree"], checked["dangerous"]
    record = {
        "class": KINDS[cls],
        "farm_class": cls,
        "engine": engine_name,
        "packet": sha,
        "settled": settled,
        "case": {"agree": agree, "dangerous": dangerous},
        "farm_seconds": float(seconds),
        "base_seconds": float(base_seconds),
        "farm_usd": 0.0,
        "base_usd": float(base_usd),
        "at": time.time(),
    }
    try:
        ST.append(store_path, record)
        recorded = True
    except Exception as exc:
        recorded = False
        why = f"store append failed: {exc}"
    else:
        why = ""

    return {"recorded": recorded, "agree": agree if recorded else None, "why": why}


# ----------------------------------------------------------------------
# CLI entry point
# ----------------------------------------------------------------------
def _run_cmd(args):
    res = run(
        args.packet,
        args.engine,
        args.cls,
        args.baseline,
        store_path=args.store,
        base_seconds=args.base_seconds,
        base_usd=args.base_usd,
        services=args.services,
    )
    print(json.dumps(res, sort_keys=True))
    return 0 if res["recorded"] else 2


def _report_cmd(args):
    lines, bad = ST.read(args.store or os.path.expanduser("~/.claude/golden-thread/farm/shadow.jsonl"))
    print(json.dumps({"pairs": ST.report(lines), "bad_lines": bad}, sort_keys=True))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="gt_farm_shadow")
    sub = parser.add_subparsers(dest="cmd", required=True)

    run_p = sub.add_parser("run", help="run a shadow comparison")
    run_p.add_argument("packet", help="packet file")
    run_p.add_argument("--engine", required=True, help="engine name")
    run_p.add_argument("--class", dest="cls", required=True, help="shadow class")
    run_p.add_argument("--baseline", required=True, help="baseline file")
    run_p.add_argument("--base-seconds", type=float, default=0.0)
    run_p.add_argument("--base-usd", type=float, default=0.0)
    run_p.add_argument("--services", help="services config")
    run_p.add_argument("--store", help="store path")
    run_p.set_defaults(func=_run_cmd)

    rep_p = sub.add_parser("report", help="report stored results")
    rep_p.add_argument("--store", help="store path")
    rep_p.set_defaults(func=_report_cmd)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
