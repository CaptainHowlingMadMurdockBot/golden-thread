#!/usr/bin/env python3
"""gt_farm_secrets.py -- the sealed terminal where the OWNER accepts secret-scan lines the farm may then send (0.23.0;
owner 2026-11-28: "any line I have accepted").

    python3 gt_farm_secrets.py request FILE...                     a session names the files to review (no line shown)
    python3 -I <installed gt_farm_secrets.py> accept <hex id>      the owner, in their own terminal

WHY. The farm refuses a packet holding a secret-shaped line. A baseline file in a tree records the owner's accept for
the tree's own scan, but a session can write that file, so the farm never reads one. The farm honours only the record
this command writes, ~/.claude/golden-thread/farm/secrets-accepted.json, signed through gt unlock with Touch ID /
Windows Hello (gt_integrity.sign_farm_secrets; the authority checks the record, computes its fingerprint and words the
prompt itself, and answers only this installed file run exactly as `python3 -I <it> accept <hex id>` from a person's
terminal with no Claude Code session above it). Every farm scan verifies the signature itself
(gt_farm_levels.accepted_entries).

`request` writes ~/.claude/golden-thread/farm/secrets-requests/<id>.json (the absolute real paths, nothing else) and
prints the `accept` command line. It reads no file and shows no line, so a session can run it.

`accept` takes exactly that command line (no path argument, no option) and a terminal on stdin and stdout. It reads
the files the request names AND the files the current record names, scans each with gt core's gt_secrets (the farm's
detectors, the configured vault's rule set) and for the farm gate's internal host NAMES (rule host.internal-name,
never an address; in a file only the record names, only the host lines it already holds), and SHOWS EACH FLAGGED LINE whole, escaped, with one line either side
(a context line cut at CONTEXT_MAX characters and marked, so a huge one cannot push the findings away). Then:
`accept` takes every line shown, `one` asks line by line (`accept` / `no`), `q` quits. A line longer than
LINE_SHOW_MAX characters is not offered (it cannot be shown whole) and stays refused. The record is built from the
lines shown -- the gt_baseline entry of each (rule, real path, slow hash of the normalised line, count), no line or
value kept -- so what is signed is what was on screen; a line accepted before but gone from its file drops out. The
fingerprint is printed, then one Touch ID; the authority lists every entry (and, on macOS up to SHOW_LINES_MAX
entries, each entry's line, which it checks against the entry's hash) before it; the signature is verified before
the record is written (mode 600).

Exit: 0 signed, or nothing to accept | 1 quit, nothing accepted or refused | 2 usage.
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)                 # -I leaves the script's folder off sys.path
import gt_farm_env  # noqa: E402 -- standard library only; first, before any other farm or core module
gt_farm_env.enter(__name__)  # noqa: E402 -- run as the sealed program: every GT_* and unkept variable is gone

import json  # noqa: E402
import secrets as _rand  # noqa: E402
import shlex  # noqa: E402
from collections import Counter  # noqa: E402

import gt_farm_corpus_lib as L  # noqa: E402
import gt_farm_levels as LV  # noqa: E402
import gt_farm_render as R  # noqa: E402

ID_RE = re.compile(r"\A[0-9a-f]{8,64}\Z")             # the authority's FARM_ARGV_ID
USAGE = ("usage: python3 -I gt_farm_secrets.py accept <hex id>   (8 to 64 lowercase hex; nothing else)\n"
         "       python3 gt_farm_secrets.py request FILE...")
LINE_SHOW_MAX = 4000
CONTEXT_MAX = 160                   # a context line is cut here (marked); a flagged line is always shown whole
SHOW_LINES_MAX = 50                 # gt_unlockd_methods.FARM_SECRETS_SHOW_LINES
MAX_FILES = 256
_COLOUR = False                     # main() sets it just before accept(): colour the review screen (display only)


class Quit(Exception):
    pass


def request_dir():
    return os.path.join(LV.farm_dir(), "secrets-requests")


def request_path(run_id):
    return os.path.join(request_dir(), run_id + ".json")


def write_request(run_id, files):
    """The files to review under `run_id`: absolute real paths of existing files, at most MAX_FILES."""
    real = sorted({os.path.realpath(f) for f in files})
    if not 1 <= len(real) <= MAX_FILES or not all(os.path.isfile(f) for f in real):
        raise ValueError("a request names 1 to %d existing files" % MAX_FILES)
    LV.write_private_json(request_path(run_id), {"files": real})
    return real


def _request_files(run_id, say):
    try:
        with open(request_path(run_id), encoding="utf-8") as fh:
            doc = json.load(fh)
        files = doc["files"]
        if not isinstance(files, list) or len(files) > MAX_FILES or \
                not all(isinstance(f, str) and os.path.isabs(f) for f in files):
            raise ValueError
        return files
    except (OSError, ValueError, KeyError, TypeError):
        say("No readable request for %s: only the files of the current record are reviewed." % run_id)
        return []


def _record_files():
    """The files the current record names (display input only: every line is scanned and shown again)."""
    try:
        with open(LV.secrets_accepted_path(), encoding="utf-8") as fh:
            es = json.load(fh)["manifest"]["entries"]
        return [e["path"] for e in es if isinstance(e, dict) and isinstance(e.get("path"), str)
                and os.path.isabs(e["path"])]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def _vault():
    try:
        with open(os.path.join(os.path.expanduser("~"), ".claude", "vault-config.json"), encoding="utf-8") as fh:
            v = json.load(fh).get("vault_path")
        return v if isinstance(v, str) and v else None
    except (OSError, ValueError, AttributeError):
        return None


def _shown(s):
    return "".join(R.escape_tokens(s))


def show(i, total, f, say):
    def p(text, kind):
        return R.paint(text, kind) if _COLOUR else text

    say("=" * 60)
    say(p("[%d/%d] %s  line %d  (%s)" % (i, total, R.name(f["path"]), f["n"],
                                         ", ".join(R.name(r) for r in f["rules"])), "head"))
    for k in range(max(1, f["n"] - 1), min(len(f["lines"]), f["n"] + 1) + 1):
        s = f["lines"][k - 1]
        if k == f["n"]:
            say(p(">> %6d | %s" % (k, _shown(s)), "flag"))
        else:
            cut = len(s) > CONTEXT_MAX
            say("   %6d | %s%s" % (k, p(_shown(s[:CONTEXT_MAX]), "context"),
                                   " <context cut: %d characters>" % len(s) if cut else ""))


def _add_host_lines(by_line, text, path, requested, gs, say):
    """Add the farm gate's host-name rule to `by_line`: every host-name line of a file the request names; of a file
    only the record names, only the lines the record already accepts for it. Anything that goes wrong adds none."""
    try:
        import gt_farm_send as FS                        # noqa: PLC0415
        hits = [(n, FS.HOST_RULE) for n in sorted({n for n, _h in FS.host_findings(text)})]
        if path not in requested:
            new = set(LV.accepted_filter(hits, text, gs, path))
            hits = [h for h in hits if h not in new]
        for n, rule in hits:
            by_line.setdefault(n, []).append(rule)
    except Exception as e:                               # noqa: BLE001 -- fail closed: no host line is offered
        say("Host names not offered for %s (%s): they stay refused" % (R.name(path), type(e).__name__))


def findings(paths, say, requested=()):
    """-> [{path, n, rules, line, lines}] for every flagged line (one per line, its rules in scan order) that can be
    shown whole. The text is read the way the farm reads a source (gt_farm_levels._read_text). `requested`: the files
    the request names (only they offer a host-name line the record does not already hold)."""
    gs = L._core("gt_secrets")
    rules = gs.rules_from_slot(_vault())[0]
    if not rules:
        raise L.CorpusError("gt_secrets loaded no detectors")
    out = []
    requested = {os.path.realpath(x) for x in requested}
    for p in sorted({os.path.realpath(x) for x in paths}):
        text = LV._read_text(p)
        if text is None:
            say("Cannot be read, skipped: %s" % R.name(p))
            continue
        lines = text.splitlines()
        by_line = {}
        for n, rule in gs.scan_text(text, rules):
            by_line.setdefault(n, []).append(rule)
        _add_host_lines(by_line, text, p, requested, gs, say)
        for n in sorted(by_line):
            line = lines[n - 1] if 0 < n <= len(lines) else ""
            if len(line) > LINE_SHOW_MAX:
                say("%s line %d: longer than %d characters, cannot be shown whole: not offered (stays refused)"
                    % (R.name(p), n, LINE_SHOW_MAX))
                continue
            out.append({"path": p, "n": n, "rules": by_line[n], "line": line, "lines": lines, "gb": gs.gt_baseline})
    return out


def _choose(fs, ask, say):
    for i, f in enumerate(fs, 1):
        show(i, len(fs), f, say)
    say("=" * 60)
    while True:
        a = ask("Accept all %d line%s shown? accept = all, one = line by line, q = quit: "
                % (len(fs), "" if len(fs) == 1 else "s"))
        if a == "accept":
            return list(fs)
        if a == "one":
            break
    took = []
    for i, f in enumerate(fs, 1):
        show(i, len(fs), f, say)
        while True:
            a = ask("Accept this line? accept / no: ")
            if a in ("accept", "no"):
                break
        if a == "accept":
            took.append(f)
    return took


def accept(run_id, ask=input, out=print):
    def q(prompt):
        try:
            a = ask(prompt).strip()
        except EOFError:
            raise Quit()
        if a == "q":
            raise Quit()
        return a

    try:
        return _accept(run_id, q, out)
    except Quit:
        out("Quit: nothing was signed.")
    except L.CorpusError as e:
        out("Refused: %s. Nothing was signed." % R.name(str(e)))
    return 1


def _accept(run_id, ask, say):
    gi = L._gi()
    requested = _request_files(run_id, say)
    record_files = _record_files()
    paths = requested + record_files
    if not paths:
        say("No files to review: nothing was signed.")
        return 1
    fs = findings(paths, say, requested)
    if not fs:
        say("Nothing to accept in these files: nothing was signed.")
        return 0
    if sys.platform == "darwin":
        requested_real = {os.path.realpath(p) for p in requested}
        entries = set()
        per_file = {}
        for f in fs:
            for rule in f["rules"]:
                key = (rule, f["path"], f["gb"].norm_line(f["line"]))
                entries.add(key)
                per_file.setdefault(f["path"], set()).add(key)
        would_sign = len(entries)
        if would_sign > SHOW_LINES_MAX:
            new_count = len({k for k in entries if k[1] in requested_real})
            old_count = would_sign - new_count
            if 0 < new_count <= SHOW_LINES_MAX and old_count > 0:
                say("Over the limit: %d manifest entries would be signed; the preview limit is %d. This request "
                    "has %d line(s); the current record holds %d more from other files, which are retired."
                    % (would_sign, SHOW_LINES_MAX, new_count, old_count))
                say("Retired: %d line(s) of the current record are not shown and not signed; those files are "
                    "flagged again if scanned." % old_count)
                say("Why over the limit: the current record already holds %d signed line(s) and this request adds "
                    "%d; at most %d can be shown before Touch ID. Your answers: accept = take every line shown, "
                    "one = review each line, accept or no for each; q = quit, nothing is signed."
                    % (old_count, new_count, SHOW_LINES_MAX))
                fs = [f for f in fs if os.path.realpath(f["path"]) in requested_real]
                took = _choose(fs, ask, say)
            else:
                say("Over the limit: %d manifest entries would be signed; the preview limit is %d."
                    % (would_sign, SHOW_LINES_MAX))
                say("Why: the current record already holds %d signed line(s) and this request adds %d; at most %d "
                    "can be shown before Touch ID." % (old_count, new_count, SHOW_LINES_MAX))
                for path in sorted(per_file):
                    if path in requested_real:
                        say("%s: %d entries (this request)" % (R.name(path), len(per_file[path])))
                old_files = len([path for path in per_file if path not in requested_real])
                say("The current record: %d file(s), %d entries." % (old_files, old_count))
                say("Your answers: one = review line by line now, accept or no for each; q = quit, nothing is signed.")
                while True:
                    choice = ask("Over the limit: choose one for line-by-line review, or q = quit: ")
                    if choice == "one":
                        break
                took = []
                for i, f in enumerate(fs, 1):
                    show(i, len(fs), f, say)
                    while True:
                        choice = ask("Accept this line? accept / no: ")
                        if choice in ("accept", "no"):
                            break
                    if choice == "accept":
                        took.append(f)
        else:
            took = _choose(fs, ask, say)
    else:
        took = _choose(fs, ask, say)
    if not took:
        say("Nothing accepted: nothing was signed; the current record is unchanged.")
        return 1
    c, text_of = Counter(), {}
    for f in took:
        for rule in f["rules"]:
            k = (rule, f["path"], f["gb"].slow_hash(rule, f["path"], f["line"]))
            c[k] += 1
            text_of[k] = f["line"]
    m = {"v": 1, "entries": [{"rule": r, "path": p, "hash": h, "count": n} for (r, p, h), n in sorted(c.items())]}
    # the authority's details window shows each entry's line too (it checks each against the entry's hash); macOS
    # only (the window is macOS's). On macOS every line is shown or nothing is signed (recheck round 2)
    lines = None
    if sys.platform == "darwin":
        if len(m["entries"]) > SHOW_LINES_MAX:
            raise L.CorpusError("not_previewable: more than %d accepted lines at once cannot all be shown before Touch "
                                "ID; accept them in smaller batches" % SHOW_LINES_MAX)
        lines = [text_of[(e["rule"], e["path"], e["hash"])] for e in m["entries"]]
    try:
        gi.farm_secrets_check(m)
    except gi.FarmSecretsError as e:
        raise L.CorpusError(str(e))
    digest = gi.farm_secrets_digest(m)
    say("To sign: %d line%s in %d file%s. Fingerprint %s (the Touch ID prompt shows the same)."
        % (len(took), "" if len(took) == 1 else "s", len({f["path"] for f in took}),
           "" if len({f["path"] for f in took}) == 1 else "s", digest[:16]))
    while ask("Sign with Touch ID / Windows Hello now? y = sign, q = quit: ") != "y":
        pass
    try:
        sig = gi.sign_farm_secrets(m, lines=lines)
    except gi.IntegrityError as e:
        raise L.CorpusError(str(e))
    sig = {k: sig.get(k) for k in ("factor", "nonce", "sig", "requester")}
    ok, why = gi.verify_farm_secrets(m, sig)
    if not ok:
        raise L.CorpusError("the signature that came back does not hold: %s" % why)
    LV.write_private_json(LV.secrets_accepted_path(), {"v": 1, "manifest": m, "signature": sig})
    try:
        os.remove(request_path(run_id))
    except OSError:
        pass
    say("Signed and recorded: fingerprint %s. The farm now honours these lines." % digest[:16])
    return 0


def main(argv=None, out=print):
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "request":
        rid = _rand.token_hex(8)
        try:
            files = write_request(rid, argv[1:])
        except ValueError as e:
            print("%s\n%s" % (e, USAGE), file=sys.stderr)
            return 2
        out("Review request %s: %d file%s. The owner runs, in their own terminal:" % (rid, len(files),
                                                                                    "" if len(files) == 1 else "s"))
        out("python3 -I %s accept %s" % (shlex.quote(os.path.realpath(__file__)), rid))
        return 0
    if len(argv) != 2 or argv[0] != "accept" or not ID_RE.match(argv[1]):
        print(USAGE, file=sys.stderr)
        return 2
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("gt_farm_secrets.py accept runs only at a person's own terminal (stdin and stdout a terminal)",
              file=sys.stderr)
        return 1
    global _COLOUR
    _COLOUR = "NO_COLOR" not in os.environ and os.environ.get("TERM") != "dumb"
    return accept(argv[1])


if __name__ == "__main__":
    sys.exit(main())
