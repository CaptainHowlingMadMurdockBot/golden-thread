#!/usr/bin/env python3
"""gt_farm_wizard.py -- the server side of the Farming page's "Add an engine" wizard (gt-farm 0.21.5, gt 0.23.0;
wizard-ux-spec P2: local engines on this Mac).

    python3 gt_farm_wizard.py prepare  < {"kind": "farm-engine-add" | "farm-engine-remove", "payload": {...}}
    python3 gt_farm_wizard.py apply    < {"kind", "payload", "base", "change_sha256"}
    python3 gt_farm_wizard.py detect
    python3 gt_farm_wizard.py test --kind engine --id NAME
    python3 gt_farm_wizard.py test --kind scan --id OWNER/NAME
    python3 gt_farm_wizard.py source NAME ARGS_JSON      (gt's form sources farm.providers, farm.detected,
                                                         farm.engines; read-only, no arguments)

Each prints ONE JSON object and exits 0; `"status"` in it is the HTTP status gt_ui answers with (200 when absent).
gt_ui runs it (its closed WIZARD_SCRIPTS table) the way it runs a page's data script: no shell, `-B -E -s`, a clean
environment (HOME, PATH, LANG), cwd the plugin folder, a time limit, the request on stdin, and the answer through
its own credential scrub. It never sees the session token and never reads a key.

THE TWO CHANGES (no edit kind: remove, then add again; owner decision C10)
  farm-engine-add     payload exactly {"name", "base_url", "model", "hf_repo"}. ONE row for an engine on THIS Mac:
                      base_url must be http://127.0.0.1:PORT/v1 (or localhost, written as 127.0.0.1); anything else
                      is refused (owner decision C3: no LAN rows from the page). The row is `transport
                      chat-completions`, `local yes`, `pool local`, the model id the engine reports and the model's
                      Hugging Face repo, reduced to owner/name (a pasted page's query and fragment are dropped, so a
                      `?token=` never travels). It NEVER writes `trust` (new rows are read-only: results held for
                      review), `key_file` (decision C2), `origin` (a local row is never first-party) or
                      `hf_override` (decision C6: terminal only). A table without an hf_repo column gets one in its
                      header (existing rows parse unchanged: a missing cell is a blank).
  farm-engine-add     (hosted, wizard-ux-spec P3) payload exactly {"transport": "lotr", "provider", "name", "model",
                      "base_url", "hf_repo"}. `provider` is a preset key from templates/engine-profiles.json
                      `providers` (gemini, openai, other). A preset fills the address,
                      chat path and provider label, so its base_url must be ""; "other" takes a pasted https address
                      (port 443, no userinfo, query or fragment, not an IP or an internal name: the hosted script's
                      host_problem rules), reduced to the base without /v1. `origin` is NEVER taken from the page: a
                      payload carrying it is refused (400). The wizard computes it: the maker's id (google, openai)
                      exactly when the host is one of that maker's hosts on the owner's first-party list
                      (gt_farm_hfscan.first_party_hosts), written with no hf_repo: a first-party engine, whose
                      provenance is checked in place of a file scan; otherwise the model's Hugging Face page (reduced
                      to owner/name) is required and no origin is written. LOTR must be installed, set up and
                      running (the prerequisite answer names which, with its fix). The row is not written here:
                      apply hands gt_ui `terminal_argv`, gt_farm_hosted_setup.py with checked words only, and gt_ui's
                      core launcher runs it in a Terminal (the key goes to LOTR's own hidden prompt there, then the
                      connection, the row and one public check packet; the page reads the script's --result-file).
                      Every launch is journaled first (gt core's gt_exec_audit.begin; fail closed: no journal, no
                      launch). A table that lacks a column the script needs gets it in its header first, by the
                      command apply hands over (below): the page cannot write the table (the preview says so).
  farm-engine-remove  payload {"name"} or {"name", "row"} or {"name", "row", "columns"}: removes that row's line. With
                      "row" (the page's Undo), the line must still be exactly that text, so an edited row is never
                      removed. "columns" (only hf_repo and origin, the columns an add can give the table) are taken
                      back out of the header too, each only while it is the table's last column and no other row has
                      a value in it. Only a local loopback
                      row or a `transport: lotr` row, and only from the shared table (a per-machine override is left
                      to its owner). A lotr row's key and LOTR connection are kept (the answer says how to remove them).

  prepare  checks the payload (exact key sets, shapes), the table (found, inside the vault, the columns, the name
           free) and the row (built, then read back by gt_farm_send.engine_from_row, which must accept it with no
           engine_problems). Writes nothing. -> {ok, summary, changes[], diff[], base, route, commands[],
           copy_note}. `base` is the table's SHA-256 (and, for a remove, the row's text): apply refuses (409) a table
           that changed after the Touch ID dialog's text.
  apply    ONLY after gt_ui's presence check bound to `change_sha256` passed. Rechecks `base`, then hands the change
           to the writer. The vault write queue REFUSES the service table (a row names the key a request is signed
           with and the host it goes to: unit U0a), and this page has no terminal, so the real writer (TableWriter)
           never writes the table: it stages the whole new file as a proposal (mode 600, outside the vault) and
           answers ok false with `commands`: the exact `gt_farm_table_write.py apply ...` command for the owner's own
           terminal, which shows the before and after rows, asks for the typed code and gt unlock, keeps a dated
           backup and writes the file atomically (and refuses if the table changed since this page read it).
           Nothing in the vault, and nothing outside the proposal folder, is written here. A writer a caller
           passes in (tests) that reports pending writes refuses (409, queue-busy: owner decision C8). On a write
           that lands -> {ok, state, applied, message, result, row, undo, test, audit_id}. The write is journaled (gt_exec_audit, surface "wizard", with the `client` block gt_ui passes):
           begin before it, fail closed (503 journal-unavailable, nothing written), finish once after it.
  detect   gt's own engine records (~/.claude/golden-thread/farm/engines/NAME/record.json) and one GET /v1/models,
           1 s each, on 127.0.0.1 ONLY: each recorded port, then 8080 (llama.cpp, gt's default), 11434 (Ollama) and
           1234 (LM Studio). No address comes from the page and no LAN is swept (decision C4). -> {found[], lotr},
           each found engine marked "added" when a row already names that port; `lotr` is the hosted path's
           prerequisite (installed, set up, gateway running: a connect to LOTR's own local socket, nothing else).
  test     engine: `gt_farm_send.py engines check NAME --json --no-latency` for a local row on this Mac (reachable,
           authenticated, model, calibrated; it sends no notes), answered as fixed words, never the check's text.
           scan: gt_farm_hfscan.check(OWNER/NAME, refresh=True), a public GET to huggingface.co that writes only the
           scan cache, answered as fixed words.
"""
import argparse
import hashlib
import importlib.util
import json
import os
import re
import shlex
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
if os.path.dirname(os.path.abspath(__file__)) not in sys.path:   # a library load by path finds gt_farm_env
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gt_farm_env  # noqa: E402 -- standard library only; first, before any other farm, core or gateway module
gt_farm_env.enter(__name__)  # a farm program closes its environment here (design 28 move 8); imported: no-op

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

KINDS = ("farm-engine-add", "farm-engine-remove")
ADD_KEYS = {"name", "base_url", "model", "hf_repo"}
NAME_RE = re.compile(r"^[a-z][a-z0-9-]{1,31}$")
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$")
HF_PART = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$")
HF_HOSTS = ("huggingface.co", "www.huggingface.co", "hf.co")
LOOPBACK = "127.0.0.1"
LOOPBACK_URL = re.compile(r"^http://(?:127\.0\.0\.1|localhost):([0-9]{2,5})/v1/?$")
PORTS = (1024, 65535)
DETECT_PORTS = ((8080, "llama.cpp"), (11434, "Ollama"), (1234, "LM Studio"))
DETECT_TIMEOUT = 1.0
MAX_MODELS = 20
SUMMARY_MAX = 140
REQUIRED_COLUMNS = ("name", "base_url", "model", "local")
NOTE = "added from the Farming page"
CHECK_TIMEOUT = 45
BAD = "the page sent something this step does not take; reload the page"
TABLE_CHANGED = "Your service table changed since this preview, so nothing was added. Look again."
CHECK_WORDS = {"reachable": "not reachable", "model": "model id differs", "authenticated": "the login was refused",
               "calibrated": "not tested yet"}
OPEN_WARNING = "open: no key (any machine that can reach it can use it)"
SCAN_WORDS = {"clean": "Clean scan: ready.",
              "issues": "The scan found problems in this repo: gt will not send to it.",
              "unscanned": "Hugging Face has not scanned this repo yet: gt will not send to it until the scan is clean.",
              "not-found": "No such repo.",
              "error": "Hugging Face did not answer; try again."}
# ---- the hosted path (P3)
HOSTED_KEYS = {"transport", "provider", "name", "model", "base_url", "hf_repo"}
UNDO_COLUMNS = ("hf_repo", "origin")    # the columns an add may give the table, and so the only ones its Undo may take back
HOSTED_TRANSPORT = "lotr"
ZONE = "personal"                       # the hosted script's default zone, and the home the send gate reads the pin in
HOSTED_SCRIPT = "gt_farm_hosted_setup.py"
# a word the core launcher passes: the complement of gt_ui's WIZARD_UNSAFE (it refuses, it never quotes)
PLAIN_WORD = re.compile(r"[^;|&$<>`\"'\\(){}\[\]*?!#~%\x00-\x1f\x7f]{1,1024}")
# key-shaped text (a pasted key in a model or address field): refused before anything is built, never echoed
KEYISH = re.compile(r"(?:^|[^A-Za-z0-9])(?:sk|pk|rk)-[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9]{10,}|AKIA[A-Z0-9]{12,}"
                    r"|AIza[0-9A-Za-z_-]{20,}|[A-Za-z0-9_-]{40,}|bearer\s", re.I)
KEY_REFUSED = "That looks like a key. A key never goes through this page: the Terminal asks for it at LOTR's own prompt."
LOTR_WORDS = {
    "missing": "Hosted engines keep their key in LOTR, which is not set up: the gt-lotr module is not installed here.",
    "not-set-up": "Hosted engines keep their key in LOTR, which is not set up yet.",
    "stopped": "Hosted engines keep their key in LOTR, which is not running right now.",
}
LOTR_FIX = {"missing": "Install the gt-lotr module (ask Claude: /gt:gt-setup), then come back.",
            "not-set-up": "Set up LOTR on the LOTR page, then come back.",
            "stopped": "Start the gateway on the LOTR page, then come back."}
SOCKET_TIMEOUT = 0.5


class Refused(Exception):
    def __init__(self, status, error, **extra):
        super().__init__(error)
        self.status, self.error, self.extra = status, error, extra


# ------------------------------------------------------------------------------------------------ helpers
def _fs():
    import gt_farm_send as fs
    return fs


def same_text(a, b):
    """Equal but for the final newline (the write queue ends every file it writes with one)."""
    return a is not None and b is not None and a.rstrip("\r\n") == b.rstrip("\r\n")


def sha256_text(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest() if text is not None else None


def _read(path):
    try:
        with open(path, encoding="utf-8", newline="") as fh:
            return fh.read()
    except FileNotFoundError:
        return None


def table_location():
    """-> (vault, absolute table path, vault-relative path). Refused when gt does not know the table, or it is
    outside the vault (the write queue writes only inside the vault)."""
    fs = _fs()
    vault = fs.vault_path(None)
    path = fs.services_path(None, vault)
    if not vault or not os.path.isdir(vault):
        raise Refused(400, "gt does not know where your vault is yet, so the page cannot add an engine. Set it up "
                           "with /gt:gt-init first.")
    if not path:
        raise Refused(400, "gt does not know where your service table is yet (the farm_services setting), so the "
                           "page cannot add an engine. Ask Claude to set up the farm, or run: gt_farm_send.py setup "
                           "--check")
    real_v, real_p = os.path.realpath(vault), os.path.realpath(path)
    if os.path.commonpath([real_v, real_p]) != real_v or not real_p.endswith(".md"):
        raise Refused(400, "Your service table is not a Markdown file inside your vault, so the page cannot change "
                           "it through the vault write queue. Copy the line instead.", code="outside-vault")
    rel = os.path.relpath(real_p, real_v).replace(os.sep, "/")
    return vault, path, rel


def _cells(line):
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _key(cell):
    return re.sub(r"[\s-]+", "_", cell.strip("*` ").lower())


def locate(lines):
    """-> (header index, keys, [(index, cells)], last row index) of the first Markdown table with a `name`
    column (the table gt_farm_send._parse_table reads), or None."""
    header, rule, data, last, empty = None, None, [], None, None
    for i, line in enumerate(lines):
        s = line.strip()
        if not s.startswith("|"):
            if header is not None and data:
                break
            if header is not None and empty is None:
                empty = (header, rule, last)            # a table with no rows yet: the first row goes after it
            header, rule, data, last = None, None, [], None
            continue
        cells = _cells(s)
        if header is None:
            keys = [_key(c) for c in cells]
            if "name" in keys:
                header, last = (i, keys), i
            continue
        last = i
        if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
            rule = i if rule is None else rule
            continue
        data.append((i, cells))
    if header is None and empty is not None:
        header, rule, last = empty
    if header is None:
        return None
    return header[0], header[1], data, last, rule


def split_lines(text):
    """-> (lines, newline). The table's own newline is kept, so an add then a remove restores it byte for byte."""
    nl = "\r\n" if "\r\n" in text else "\n"
    return text.split(nl), nl


def row_name(cells, keys):
    at = keys.index("name")
    return cells[at].strip("` ") if len(cells) > at else ""


def port_of(url):
    """The port of a loopback base_url (127.0.0.1 or localhost, any scheme), else None."""
    m = re.match(r"^[a-z]+://(?:127\.0\.0\.1|localhost):([0-9]{1,5})(?:/|$)", str(url or "").strip().lower())
    return int(m.group(1)) if m else None


def loopback_url(value):
    """-> "http://127.0.0.1:PORT/v1", or Refused: only an engine on this Mac (decision C3)."""
    m = LOOPBACK_URL.match(value or "") if isinstance(value, str) else None
    port = int(m.group(1)) if m else 0
    if not m or not PORTS[0] <= port <= PORTS[1]:
        raise Refused(400, "Only an engine on this Mac (127.0.0.1) can be added from this page. For an engine on "
                           "another computer, make a forward to this Mac first; it then shows up here.",
                      code="not-loopback")
    return "http://%s:%d/v1" % (LOOPBACK, port), port


def hf_repo(text):
    """A pasted Hugging Face page, or owner/name -> "owner/name" (query and fragment dropped). "" for empty.
    Refused for anything else."""
    if not isinstance(text, str) or len(text) > 500:
        raise Refused(400, BAD)
    t = text.strip()
    if not t:
        return ""
    t = t.split("#", 1)[0].split("?", 1)[0].strip()
    had_scheme = re.match(r"^[a-z][a-z0-9+.-]*://", t, re.I)
    t = re.sub(r"^[a-z][a-z0-9+.-]*://", "", t, flags=re.I)
    parts = [p for p in t.split("/") if p]
    if parts and (had_scheme or "." in parts[0] or ":" in parts[0] or "@" in parts[0]):
        if parts[0].lower() not in HF_HOSTS:
            parts = []
        else:
            parts = parts[1:]
    if len(parts) >= 2 and parts[0] == "models":
        parts = parts[1:]
    bad = Refused(400, "Paste a Hugging Face model page, like huggingface.co/owner/model.", code="hf-shape")
    if len(parts) < 2 or not all(HF_PART.match(p) and ".." not in p for p in parts[:2]):
        raise bad
    return "%s/%s" % (parts[0], parts[1])


def default_name(model, taken):
    """A short engine name from a model id (its last part, lower-case, words joined by single dashes), free in
    `taken`."""
    stem = str(model or "").split("/")[-1].split(":")[0]
    stem = re.sub(r"\.gguf$", "", stem, flags=re.I).lower()
    tag = str(model or "").split(":")[1] if ":" in str(model or "") else ""
    if tag and tag not in ("latest",):
        stem += "-" + tag.lower()
    stem = re.sub(r"[^a-z0-9]+", "-", stem).strip("-")
    if not stem or not stem[0].isalpha():
        stem = "engine-" + stem if stem else "local-engine"
    stem = stem[:32].rstrip("-")
    if len(stem) < 2:
        stem = "local-engine"
    return free_name(stem, taken)


def free_name(name, taken):
    if name not in taken:
        return name
    for n in range(2, 100):
        cand = "%s-%d" % (name[:32 - len(str(n)) - 1].rstrip("-"), n)
        if cand not in taken:
            return cand
    return name


def table_rows(path):
    """-> [row dict] of the table and this machine's override (what gt_farm_send reads); [] when absent."""
    if not path or not os.path.isfile(path):
        return []
    try:
        return _fs().parse_services(path)
    except SystemExit:
        raise Refused(400, "Your service table could not be read, so nothing was prepared.")


def _scan_line(repo):
    if not repo:
        return ("No Hugging Face page: gt will not send to this engine until its row names one with a clean scan "
                "(or you set the owner override in a terminal).")
    try:
        import gt_farm_hfscan as HF
        e = HF.cached(repo)
    except Exception:                                   # noqa: BLE001
        e = None
    if not e:
        return "Scan: %s is checked before any notes are sent; until it is clean, gt will not send to it." % repo
    st = e.get("state")
    if st == "clean":
        return "Scan: %s has a clean Hugging Face scan." % repo
    if st == "issues":
        return "Scan: the scan found problems in %s, so gt will refuse to send to this engine." % repo
    return "Scan: %s: %s" % (repo, SCAN_WORDS.get(st, "not scanned yet"))


def _check_row(keys, cells):
    """engine_from_row must accept the row exactly as gt_farm_send will read it, with no engine_problems."""
    fs = _fs()
    row = {k: v.strip("` ") for k, v in zip(keys, cells)}
    try:
        eng = fs.engine_from_row(row)
    except SystemExit as e:
        raise Refused(400, "gt could not use that row (%s), so nothing was prepared." % str(e)[:200])
    if fs.engine_problems(eng):
        raise Refused(400, "gt could not use that row, so nothing was prepared.")
    if eng.get("local_claim"):                  # marked local, address not on this machine: say so, prepare nothing
        raise Refused(400, "%s Nothing was prepared." % eng["local_claim"])
    return eng


def _row_is_local(row):
    import gt_farm_egress as EG
    try:
        return EG.is_local(row)
    except Exception:                           # noqa: BLE001
        return False


def local_claim_errors(rows):
    """-> ["<name> is marked local but the address is not on this machine ..."] for the rows of the table that say
    `local: yes` on an address that is not local. Display only: the engine is already treated as hosted."""
    import gt_farm_egress as EG
    out = []
    for r in rows:
        try:
            why = EG.local_claim_problem(r)
        except Exception:                       # noqa: BLE001 -- one unreadable row never hides the others
            why = ""
        if why:
            out.append(why)
    return out


# -------------------------------------------------------------------------------------------- the changes
def check_add(payload):
    if not isinstance(payload, dict) or set(payload) != ADD_KEYS or not all(isinstance(payload[k], str)
                                                                            for k in ADD_KEYS):
        raise Refused(400, BAD)
    name = payload["name"].strip()
    if not NAME_RE.match(name):
        raise Refused(400, "A name is 2 to 32 lower-case letters, digits or dashes, starting with a letter.",
                      code="name-shape")
    base_url, port = loopback_url(payload["base_url"].strip())
    model = payload["model"].strip()
    if not MODEL_RE.match(model):
        raise Refused(400, "The model id is letters, digits and . _ : / @ + - only.", code="model-shape")
    return {"name": name, "base_url": base_url, "port": port, "model": model, "hf_repo": hf_repo(payload["hf_repo"])}


def build_add(text, p):
    """-> (new text, row line, diff lines, column_added). `text` None is an absent table (a new one is made)."""
    vals = {"name": p["name"], "transport": "chat-completions", "base_url": p["base_url"], "model": p["model"],
            "pool": "local", "local": "yes", "hf_repo": p["hf_repo"], "notes": NOTE}
    if text is None:
        keys = ["name", "transport", "base_url", "model", "pool", "local", "hf_repo", "notes"]
        cells = [vals[k] for k in keys]
        row = "| " + " | ".join(cells) + " |"
        new = "# Farm service table\n\n| %s |\n|%s\n%s\n" % (" | ".join(keys), "---|" * len(keys), row)
        _check_row(keys, cells)
        return new, row, ["+ (a new table) " + row], False
    lines, nl = split_lines(text)
    loc = locate(lines)
    if loc is None:
        raise Refused(400, "Your service table has no Markdown table with a name column, so nothing was prepared.")
    hdr, keys, data, last, rule = loc
    missing = [k for k in REQUIRED_COLUMNS if k not in keys]
    if missing:
        raise Refused(400, "Your service table has no %s column, so nothing was prepared. Add it to the header row "
                           "and try again." % "/".join(missing))
    added = False
    diff = []
    if p["hf_repo"] and "hf_repo" not in keys:
        lines[hdr] = lines[hdr].rstrip()
        lines[hdr] = (lines[hdr] if lines[hdr].endswith("|") else lines[hdr] + " |") + " hf_repo |"
        if rule is not None:
            lines[rule] = lines[rule].rstrip()
            lines[rule] = (lines[rule] if lines[rule].endswith("|") else lines[rule] + "|") + "---|"
        keys = keys + ["hf_repo"]
        added = True
        diff.append("~ the header gains an hf_repo column (existing rows read it as blank)")
    cells = [vals.get(k, "") for k in keys]
    row = "| " + " | ".join(cells) + " |"
    _check_row(keys, cells)
    lines.insert(last + 1, row)
    diff.append("+ " + row)
    return nl.join(lines), row, diff, added


def find_row(text, name):
    """-> (line index, line text) of NAME's row in the shared table, or None."""
    lines, _nl = split_lines(text)
    loc = locate(lines)
    if loc is None:
        return None
    _h, keys, data, _last, _rule = loc
    for i, cells in data:
        if row_name(cells, keys) == name:
            return i, lines[i], dict(zip(keys, [c.strip("` ") for c in cells]))
    return None


def check_remove(payload):
    if not isinstance(payload, dict) or set(payload) not in ({"name"}, {"name", "row"}, {"name", "row", "columns"}) or \
            not all(isinstance(v, str) for k, v in payload.items() if k != "columns"):
        raise Refused(400, BAD)
    cols = payload.get("columns", [])
    if not isinstance(cols, list) or not all(isinstance(c, str) for c in cols) or not set(cols) <= set(UNDO_COLUMNS):
        raise Refused(400, BAD)                                        # only a column this page's add can have added
    name = payload["name"].strip()
    if not NAME_RE.match(name):
        raise Refused(400, BAD)
    row = payload.get("row")
    if row is not None and (len(row) > 2000 or "\n" in row or "\r" in row):
        raise Refused(400, BAD)
    return {"name": name, "row": row, "columns": cols}


def _drop_last_cell(line):
    s = line.rstrip()
    return s[:s.rfind("|", 0, len(s) - 1) + 1] if s.endswith("|") else s


def build_remove(text, p, path):
    if text is None:
        raise Refused(404, "%s is not in your service table." % p["name"])
    hit = find_row(text, p["name"])
    if hit is None:
        if any(r.get("name") == p["name"] for r in table_rows(path)):
            raise Refused(400, "%s is in this Mac's own table, not the shared one; remove it there." % p["name"])
        raise Refused(404, "%s is not in your service table." % p["name"])
    i, line, row = hit
    if p["row"] is not None and line != p["row"]:
        raise Refused(409, "%s's line was edited since it was added, so it was not removed. Look again."
                      % p["name"], code="row-edited")
    local_ok = str(row.get("local") or "").strip().lower() in ("yes", "y", "true", "on", "1") and \
        port_of(row.get("base_url")) is not None
    if not local_ok and not is_hosted_row(row):
        raise Refused(400, "Only an engine on this Mac or a hosted engine set up through LOTR can be removed from "
                           "this page in this release; edit the table for the others.", code="not-loopback")
    lines, nl = split_lines(text)
    del lines[i]
    diff = ["- " + line]
    # Undo of an add that gave the table a column: take the column back out, but only while it is the last one
    # and no other row has a value in it (never a column another row uses). Last added, first out.
    hdr, keys, data, _last, rule = locate(lines)
    for col in reversed(p.get("columns") or ()):
        if col not in keys or keys[-1] != col:
            continue
        idx = len(keys) - 1
        rows = [(j, cells) for j, cells in locate(lines)[2]]
        if any(len(cells) > idx and cells[idx].strip() for _j, cells in rows):
            continue
        for j, cells in rows:
            if len(cells) > idx:
                lines[j] = _drop_last_cell(lines[j])
        lines[hdr] = _drop_last_cell(lines[hdr])
        if rule is not None:
            lines[rule] = _drop_last_cell(lines[rule])
        keys = keys[:-1]
        diff.append("~ the header loses the %s column this page added (no other row uses it)" % col)
    return nl.join(lines), line, diff


def prepare(kind, payload):
    vault, path, rel = table_location()
    text = _read(path)
    if kind == "farm-engine-add" and is_hosted_payload(payload):
        return prepare_hosted(payload, vault, path, rel, text)
    if kind == "farm-engine-add":
        p = check_add(payload)
        taken = {r.get("name") for r in table_rows(path)}
        if p["name"] in taken:
            raise Refused(400, "%s is already in your table." % p["name"], suggest=free_name(p["name"], taken),
                          code="name-taken")
        for r in table_rows(path):
            if port_of(r.get("base_url")) == p["port"] and str(r.get("local") or "").lower() in ("yes", "y", "true",
                                                                                                  "on", "1"):
                raise Refused(400, "The engine on port %d is already in your table as %s." % (p["port"], r["name"]),
                              code="port-taken")
        new, row, diff, added = build_add(text, p)
        changes = ["This line is added to your service table (%s), by you at a terminal: after Touch ID this page hands "
                   "you one command; it shows this change, asks you to confirm, and writes it." % rel,
                   _scan_line(p["hf_repo"]),
                   "Data: it runs on this Mac and listens only here, so your notes stay on this Mac.",
                   "Results are held for your review (read-only).",
                   "No key: nothing to paste.",
                   "Then gt checks that it answers (free: it sends only filler text)."]
        if added:
            changes.insert(1, "Your table gets an hf_repo column so gt can check the model's scan.")
        summary = ("add farm engine %s on %s:%d" % (p["name"], LOOPBACK, p["port"]))[:SUMMARY_MAX]
        note = "Add this line at the end of the table in %s%s:" % (
            path, " (and an hf_repo column to its header)" if added else "")
        return {"ok": True, "summary": summary, "changes": changes, "diff": diff, "route": "direct",
                "base": {"table": rel, "sha256": sha256_text(text)}, "commands": [row], "copy_note": note}
    if kind == "farm-engine-remove":
        p = check_remove(payload)
        _new, line, diff = build_remove(text, p, path)
        row = find_row(text, p["name"])[2]
        changes = ["This line is removed from your service table (%s), by you at a terminal: after Touch ID this page "
                   "hands you one command; it shows this change, asks you to confirm, and writes it." % rel,
                   "Its test records are kept."]
        if is_hosted_row(row):
            changes.append(kept_words(p["name"], row))
            summary = ("remove farm engine %s (LOTR connection %s)" % (p["name"], row.get("connection")))[:SUMMARY_MAX]
        else:
            if engine_record(p["name"]):
                changes.append("The engine itself stays installed on this Mac; only gt's line for it goes.")
            summary = ("remove farm engine %s (%s:%s)" % (p["name"], LOOPBACK, port_of(row.get("base_url"))))[:SUMMARY_MAX]
        return {"ok": True, "summary": summary, "changes": changes, "diff": diff, "route": "direct",
                "base": {"table": rel, "sha256": sha256_text(text), "row": line},
                "commands": [], "copy_note": "Delete this line from the table in %s:" % path}
    raise Refused(400, BAD)


# ------------------------------------------------------------------------------------------ the table writer
class TableWriter:
    """The Farming page's writer for the service table. The vault write queue refuses the table (unit U0a: a row names
    the key a request is signed with, so a steered session must not be able to rewrite one), and this page runs with
    no terminal, so it never writes the table. write() stages the whole new file as a proposal
    (gt_farm_table_write.stage_proposal: mode 600, outside the vault) and keeps `command`, the exact command the owner
    runs in their own terminal; it answers (False, words). pending() is 0: there is no queue to wait behind."""

    def __init__(self, vault):
        self.vault = vault
        self.command = ""

    def pending(self):
        return 0

    def write(self, rel, text):
        """-> (False, words), always: the change is handed over, not made."""
        try:
            import gt_farm_table_write as TW
            self.command, _proposal = TW.stage_proposal(self.vault, os.path.join(self.vault, rel), text)
        except (ValueError, OSError, RuntimeError) as exc:      # noqa: BLE001 -- Unavailable is a RuntimeError
            return False, "the change could not be prepared for your terminal (%s)" % type(exc).__name__
        if not self.command:
            return False, ("this page cannot write the service table, and the command for your terminal holds a "
                           "character that is not printable ASCII, so it is not shown")
        return False, ("this page cannot write the service table: that takes you at a terminal, because a row "
                       "decides which key goes to which host. Run the command below in your own terminal: it shows the "
                       "change, asks you to confirm, keeps the old file and writes the new one")


def _calibrate_command(name):
    return "python3 %s %s --dry-run" % (os.path.join(HERE, "gt_farm_calibrate.py"), name)


def apply(kind, payload, base, change_sha, queue=None, client=None, audit=None):
    if kind not in KINDS or not isinstance(change_sha, str) or not re.match(r"^[0-9a-f]{64}$", change_sha):
        raise Refused(400, BAD)
    if not isinstance(base, dict) or not isinstance(base.get("table"), str):
        raise Refused(400, BAD)
    vault, path, rel = table_location()
    if rel != base["table"]:
        raise Refused(409, TABLE_CHANGED, code="table-changed")
    text = _read(path)
    if sha256_text(text) != base.get("sha256"):
        raise Refused(409, TABLE_CHANGED, code="table-changed")
    if kind == "farm-engine-add" and is_hosted_payload(payload):
        return apply_hosted(payload, base, change_sha, vault, path, rel, text, queue=queue, client=client,
                            audit=audit)
    if kind == "farm-engine-add":
        p = check_add(payload)
        if p["name"] in {r.get("name") for r in table_rows(path)}:
            raise Refused(409, "%s is already in your table." % p["name"], code="name-taken")
        new, row, _diff, added = build_add(text, p)
        dropped = added
    else:
        p = check_remove(payload)
        if base.get("row") is None:
            raise Refused(400, BAD)
        new, row, rdiff = build_remove(text, dict(p, row=base["row"]), path)
        added = False
        dropped = len(rdiff) > 1
        hosted_row = find_row(text, p["name"])[2]
    queue = queue or TableWriter(vault)
    if queue.pending():
        raise Refused(409, "Other vault changes are waiting to be written, and this Touch ID covers only this "
                           "line, so nothing was changed. Let them finish (gt_broker.py drain), then try again.",
                      code="queue-busy")
    if sha256_text(_read(path)) != base.get("sha256"):    # read again just before queuing: the queue checks after
        raise Refused(409, TABLE_CHANGED, code="table-changed")
    # the journal (owner requirement 2026-11-14): begin BEFORE the write, fail closed; finish once, after it
    mod, aid = journal_open(queue_argv(queue, vault, rel), "%s %s: one line%s in %s, handed over as gt_farm_table_write.py apply; change %s"
                            % (kind, p["name"], " and its hf_repo column" if dropped else "", rel, change_sha[:16]), change_sha, client, audit, copy=row,
                            words=JOURNAL_OFF_WRITE)
    try:
        ok, words = queue.write(rel, new)
    except Exception as exc:                            # noqa: BLE001 -- recorded, then the usual 500 answer
        journal_finish(mod, aid, "failed", "the write stopped (%s)" % type(exc).__name__)
        raise
    if not ok:
        lost = journal_finish(mod, aid, "failed", words)
        cmd = getattr(queue, "command", "") or ""
        out = {"ok": False, "state": "failed", "applied": False, "audit_id": aid,
               "message": ("Nothing was changed: %s." % words) if cmd else
               "Nothing was changed: %s. Copy the line instead." % words,
               "commands": ([cmd] if cmd else []) + [row]}
        if lost:
            out["journal"] = lost
        return out
    try:
        out = local_written(kind, p["name"], path, rel, new, row, hosted_row if kind != "farm-engine-add" else None,
                            added)
    except Exception as exc:                            # noqa: BLE001 -- written; the read-back stopped
        journal_finish(mod, aid, "ok", "written; the read-back stopped (%s)" % type(exc).__name__)
        raise
    lost = journal_finish(mod, aid, "ok", out["state"])
    out["audit_id"] = aid
    if lost:
        out["journal"] = lost
    return out


def queue_argv(queue, vault, rel):
    """The write the journal records: gt_farm_table_write's `apply` of the service table `rel` (its proposal file is
    staged afterwards, so it is not named). The owner runs it in their own terminal; this page only hands it over."""
    return [sys.executable, "-B", os.path.join(HERE, "gt_farm_table_write.py"), "apply", "--vault", vault, "--services",
            os.path.join(vault, rel)]


def local_written(kind, name, path, rel, new, row, hosted_row, added=False):
    """The answer once the queue took the write: applied, or queued behind another session."""
    now = _read(path)
    undo_payload = dict({"name": name, "row": row}, **({"columns": ["hf_repo"]} if added else {}))
    if kind == "farm-engine-add":
        landed = now is not None and any(r.get("name") == name for r in table_rows(path))
        if not landed:
            return {"ok": True, "state": "queued", "applied": True, "row": row,
                    "message": "Queued: another session is using your service table; the line lands when it lets "
                               "go. Check again in a minute.",
                    "undo": {"kind": "farm-engine-remove", "payload": undo_payload}}
        return {"ok": True, "state": "applied", "applied": True, "confirmed": same_text(now, new), "row": row,
                "message": "Added %s to %s." % (name, rel), "result": "Added %s to %s." % (name, rel),
                "undo": {"kind": "farm-engine-remove", "payload": undo_payload},
                "test": {"test": "engine", "id": name}, "next": {"calibrate": _calibrate_command(name)}}
    gone = now is not None and find_row(now, name) is None
    msg = "Removed %s from %s. Its test records are kept." % (name, rel)
    out = {"ok": True, "state": "applied" if gone else "queued", "applied": True, "confirmed": same_text(now, new),
           "message": msg if gone else "Queued: another session is using your service table; the line goes when "
                                       "it lets go.", "result": msg if gone else ""}
    if is_hosted_row(hosted_row):
        out["message"] += " " + kept_words(name, hosted_row)
    elif engine_record(name):
        out["commands"] = ["python3 %s remove %s" % (os.path.join(HERE, "gt_farm_engine.py"), name)]
        out["message"] += " The engine itself is still installed; to remove it too, run the command below."
    return out


# ------------------------------------------------------------------------------------------- hosted (P3)
def _hs():
    import gt_farm_hosted_setup as hs
    return hs


def _hf():
    import gt_farm_hfscan as HF
    return HF


def is_hosted_payload(payload):
    """A hosted add names its transport; a local add (P2) never does."""
    return isinstance(payload, dict) and "transport" in payload


def is_hosted_row(row):
    return isinstance(row, dict) and str(row.get("transport") or "").strip().lower() == HOSTED_TRANSPORT


def kept_words(name, row):
    cid = (row or {}).get("connection") or "%s@%s" % (name, ZONE)
    return ("The key (llm-key-%s) and the LOTR connection %s are kept. To remove the connection: the LOTR page, "
            "Remove. To replace the key: lotr secret put llm-key-%s --force." % (name, cid, name))


def providers():
    """-> {key: preset} from templates/engine-profiles.json `providers`. A preset never says first-party: that is
    computed from the owner's list against the host."""
    path = os.path.join(os.path.dirname(HERE), "templates", "engine-profiles.json")
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh).get("providers") or {}
    except (OSError, ValueError, AttributeError):
        return {}
    out = {}
    for k, v in (d.items() if isinstance(d, dict) else ()):
        if isinstance(v, dict) and re.fullmatch(r"[a-z][a-z0-9-]{0,31}", str(k)):
            out[k] = v
    return out


def listed_maker(host):
    """-> the maker when `host` is on the owner's first-party list (the configured vault's copy replaces the shipped
    one), else None. Callers pass only an https host on port 443 (a preset's, or one base_from_page accepted)."""
    try:
        return _hf().first_party_hosts().get((host or "").lower()) or None
    except Exception:                                   # noqa: BLE001 -- an unreadable list grants nothing
        return None


def first_party_source():
    try:
        return "your list" if _hf().vault_first_party_file() else "the shipped list"
    except Exception:                                   # noqa: BLE001
        return "the shipped list"


def socket_up(path):
    """True when something accepts a connection on LOTR's own local socket (no data is sent), False when nothing
    does, None when this platform has no such socket (the gateway is then not judged here)."""
    if os.name == "nt" or not hasattr(socket, "AF_UNIX") or not path:
        return None
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(SOCKET_TIMEOUT)
    try:
        s.connect(path)
        return True
    except OSError:
        return False
    finally:
        s.close()


def lotr_state():
    """The hosted path's prerequisite: gt-lotr installed, a gateway home set up (gateway.json in the home the send
    gate reads the pin from) and its gateway running (a local gateway: its socket answers). -> {state: ok | missing
    | not-set-up | stopped, installed, set_up, running, mode, words?, fix?}. Files and one local socket only."""
    try:
        scripts = _fs()._lotr_scripts()
    except Exception:                                   # noqa: BLE001
        scripts = None
    installed = bool(scripts) and os.path.isfile(os.path.join(scripts, "lotr.py"))
    home = os.path.dirname(_hf().lotr_registry_path())
    try:
        with open(os.path.join(home, "gateway.json"), encoding="utf-8") as fh:
            cfg = json.load(fh)
    except (OSError, ValueError):
        cfg = None
    set_up = isinstance(cfg, dict)
    mode = cfg.get("mode") if set_up and cfg.get("mode") in ("local", "hub", "client", "hybrid") else "local"
    running = None
    if set_up and mode in ("local", "hub"):
        sock = cfg.get("socket") if isinstance(cfg.get("socket"), str) and cfg.get("socket") else \
            os.path.join(home, "lotrd.sock")
        running = socket_up(sock)
    state = "missing" if not installed else "not-set-up" if not set_up else "stopped" if running is False else "ok"
    out = {"state": state, "installed": installed, "set_up": set_up, "running": running, "mode": mode}
    if state != "ok":
        out.update(words=LOTR_WORDS[state], fix=LOTR_FIX[state])
    return out


def _host_words(why):
    """gt_farm_hosted_setup.host_problem's reason, in the page's words (its own text names command-line flags)."""
    if "literal IP" in why:
        return "That address is a number (an IP address). Use the service's name, like api.example.com."
    if "single-label" in why or "local" in why or "internal" in why:
        return "That is a local or internal name. A hosted service has a public name, like api.example.com."
    if "does not end in a name" in why:
        return "That address does not end in a name (like .com), so it reads as a number."
    return "That address's host name is not valid."


def base_from_page(text):
    """A pasted address -> (base_url without /v1 or /chat/completions, host). https only, port 443, no userinfo, no
    query or fragment, and the hosted script's host_problem rules (no IP, single-label or internal name)."""
    if not isinstance(text, str) or len(text) > 300:
        raise Refused(400, BAD)
    t = text.strip()
    if not t:
        raise Refused(400, "Paste the service's address, like api.example.com/v1.", code="address-missing")
    if KEYISH.search(t):
        raise Refused(400, KEY_REFUSED, code="key-shaped")
    if "?" in t or "#" in t:
        raise Refused(400, "Paste the address without a ? or # part.", code="address-shape")
    if not re.match(r"^[a-z][a-z0-9+.-]*:", t, re.I):
        t = "https://" + t                              # no scheme typed: https is assumed (never plain http)
    try:
        u = urllib.parse.urlsplit(t)
        port = u.port
    except ValueError:
        raise Refused(400, "That is not a web address.", code="address-shape")
    if u.scheme.lower() != "https":
        raise Refused(400, "The address must be an https address (a key never goes over plain http).",
                      code="address-https")
    if "@" in u.netloc:
        raise Refused(400, "The address must not hold a user name or password.", code="address-userinfo")
    if port not in (None, 443):
        raise Refused(400, "Only the normal https port (443) is used for a hosted service.", code="address-port")
    host = (u.hostname or "").lower()
    why = _hs().host_problem(host, False)
    if why:
        raise Refused(400, _host_words(why), code="address-host")
    path = u.path.rstrip("/")
    for tail in ("/chat/completions", "/v1"):
        if path.lower().endswith(tail):
            path = path[:-len(tail)].rstrip("/")
    base = "https://" + host + path
    if not _hs().URL_RE.fullmatch(base):
        raise Refused(400, "That address holds characters gt does not pass on.", code="address-shape")
    return base, host


def check_hosted(payload, vault):
    """-> the checked hosted add. The page never says first-party: a payload carrying `origin` is refused."""
    if not isinstance(payload, dict):
        raise Refused(400, BAD)
    if "origin" in payload:
        raise Refused(400, "The page never says whether a service is first-party: gt works that out from the "
                           "address. Reload the page.", code="origin-from-page")
    payload = dict({"base_url": "", "hf_repo": ""}, **payload)     # a guide drops a field left empty
    if set(payload) != HOSTED_KEYS or not all(isinstance(payload[k], str) for k in HOSTED_KEYS) or \
            payload["transport"] != HOSTED_TRANSPORT:
        raise Refused(400, BAD)
    hs = _hs()
    pre = providers().get(payload["provider"])
    if pre is None:
        raise Refused(400, "Pick one of the services on the list.", code="provider")
    name = payload["name"].strip()
    if not NAME_RE.match(name):
        raise Refused(400, "A name is 2 to 32 lower-case letters, digits or dashes, starting with a letter.",
                      code="name-shape")
    model = payload["model"].strip()
    if KEYISH.search(model):
        raise Refused(400, KEY_REFUSED, code="key-shaped")
    if not MODEL_RE.match(model) or not hs.TOKEN_RE.fullmatch(model):
        raise Refused(400, "The model id is letters, digits and . _ : / + - only.", code="model-shape")
    if pre.get("base_url"):
        if payload["base_url"].strip():
            raise Refused(400, BAD)                     # a preset's address comes from the preset, never the page
        base = pre["base_url"]
        if not hs.URL_RE.fullmatch(base) or hs.host_problem(hs.host_of(base), False) or \
                urllib.parse.urlsplit(base).port not in (None, 443):
            raise Refused(500, "The %s preset's address is not usable; nothing was prepared." % payload["provider"])
        host = hs.host_of(base)
    else:
        base, host = base_from_page(payload["base_url"])
    maker = listed_maker(host)
    hf = hf_repo(payload["hf_repo"])
    if maker:
        hf = ""                                         # first-party: provenance only, so no repo is asked or written
    elif not hf:
        raise Refused(400, "%s is not a first-party service (a maker's own model on its own address), so gt needs "
                           "the model's Hugging Face page, with a clean scan, before it sends anything." % host,
                      code="hf-required")
    chat = pre.get("chat_path") if pre.get("chat_path") in hs.CHAT_PATHS else hs.CHAT_PATHS[0]
    label = pre.get("provider") if isinstance(pre.get("provider"), str) and hs.TOKEN_RE.fullmatch(pre["provider"]) \
        else None
    ns = argparse.Namespace(vault=vault, services=None, name=name, model=model, base_url=base, provider=label,
                            zone=ZONE, rate=None, secret_name=None, hf_repo=hf or None,
                            origin=_hf().maker_id(maker) if maker else None, chat_path=chat, result_file=None,
                            allow_private_host=False, replace_key=False, dry_run=False, check=False, no_send=False,
                            yes=False)
    return {"name": name, "provider": payload["provider"], "label": pre.get("label") or payload["provider"],
            "model": model, "base_url": base, "host": host, "maker": maker, "hf_repo": hf, "chat_path": chat,
            "ns": ns}


def lotr_registry():
    try:
        with open(_hf().lotr_registry_path(), encoding="utf-8") as fh:
            reg = json.load(fh)
    except (OSError, ValueError):
        return []
    conns = reg.get("connections") if isinstance(reg, dict) else None
    return [c for c in conns if isinstance(c, dict)] if isinstance(conns, list) else []


def data_sentences(p, pin):
    """The data-policy sentences for the preview. They name the host LOTR pins for the connection (design 26 K8):
    the registry's pin when the connection exists (a resumed setup), else the host the setup will pin."""
    import gt_farm_egress as EG
    cid = "%s@%s" % (p["name"], ZONE)
    try:
        if pin:
            lines = EG.data_policy_summary({"name": p["name"], "transport": HOSTED_TRANSPORT, "connection": cid})
        else:
            lines = EG.data_policy_summary({"name": p["name"], "base_url": "https://%s/" % p["host"]})
    except Exception:                                   # noqa: BLE001
        lines = []
    host = pin["host"] if pin else p["host"]
    if not lines:
        lines = ["Your code will be sent to %s." % host]
    lead = ("LOTR pins %s for the connection %s: sends go only there." if pin else
            "LOTR will pin %s for the connection %s: sends go only there.") % (host, cid)
    return ["Data: " + lines[0]] + lines[1:] + [lead, "Only public or scrubbed material is sent to a hosted engine."]


def hosted_plan(p, vault, path, rel, text):
    """The row the setup will write (built by gt_farm_hosted_setup.edit_table itself, on the table as it will be),
    any header columns it needs first, whether this resumes an earlier unfinished run, and the launcher argv."""
    hs = _hs()
    if text is None:
        raise Refused(400, "Your service table does not exist yet, so there is nowhere to add the engine. Ask Claude "
                           "to set up the farm (gt_farm_send.py setup), then try again.", code="no-table")
    name, cid = p["name"], "%s@%s" % (p["name"], ZONE)
    rows = table_rows(path)
    reg = lotr_registry()
    taken = {r.get("name") for r in rows} | {str(c.get("id") or "").split("@")[0] for c in reg}
    existing = next((r for r in rows if r.get("name") == name), None)
    resume = False
    if existing is not None:
        if not (is_hosted_row(existing) and existing.get("connection") == cid and existing.get("model") == p["model"]):
            raise Refused(400, "%s is already in your table." % name, suggest=free_name(name, taken), code="name-taken")
        resume = True
    pin = None
    entry = [c for c in reg if c.get("id") == cid]
    if entry:
        pin = _hf().lotr_pin({"transport": HOSTED_TRANSPORT, "connection": cid})
        if pin is None or str(entry[0].get("base_url") or "").rstrip("/") != p["base_url"].rstrip("/"):
            raise Refused(400, "A LOTR connection named %s already points somewhere else, so this name cannot be used "
                               "for %s." % (cid, p["host"]), suggest=free_name(name, taken), code="name-taken")
        resume = True
    p["ns"].services = os.path.abspath(path)
    lines, nl = split_lines(text)
    loc = locate(lines)
    if loc is None:
        raise Refused(400, "Your service table has no Markdown table with a name column, so nothing was prepared.")
    hdr, keys, _data, _last, rule = loc
    missing = [k for k in hs.required_columns(p["ns"]) if k not in keys]
    fixed = text
    if missing:
        h = lines[hdr].rstrip()
        lines[hdr] = (h if h.endswith("|") else h + " |") + "".join(" %s |" % k for k in missing)
        if rule is not None:
            r = lines[rule].rstrip()
            lines[rule] = (r if r.endswith("|") else r + "|") + "---|" * len(missing)
        fixed = nl.join(lines)
    new, action, problem = hs.edit_table(fixed, p["ns"])
    if problem:
        raise Refused(400, "Your service table cannot take the row (%s), so nothing was prepared." % problem,
                      code="table-problem")
    hit = find_row(new, name)
    row = hit[1] if hit else ""
    eng = _check_row(locate(split_lines(new)[0])[1], _cells(row))
    # The row as it will be decides first-party, not the page's maker alone: a re-run over a row that already names an
    # hf_repo keeps it (the hosted script never clears a person's value), and gt_farm_hfscan.first_party_why then says
    # the row is open weights. The LOTR pin may not exist yet, so only that row-side reason is asked of it here.
    kept = eng.get("hf_repo") or ""
    first_party = p["maker"] if p["maker"] and not (kept and _hf().first_party_why(eng)) else ""
    argv = [sys.executable, os.path.join(HERE, HOSTED_SCRIPT), "--vault", os.path.abspath(vault),
            "--services", os.path.abspath(path), "--name", name, "--model", p["model"], "--base-url", p["base_url"],
            "--chat-path", p["chat_path"]]
    if p["ns"].provider:
        argv += ["--provider", p["ns"].provider]
    if p["maker"]:
        argv += ["--origin", p["ns"].origin]
    if p["hf_repo"]:
        argv += ["--hf-repo", p["hf_repo"]]
    bad = [w for w in argv[1:] if not PLAIN_WORD.fullmatch(w)]
    copy = " ".join(shlex.quote(w) for w in ["python3"] + argv[1:])
    return {"row": row, "action": action, "missing": missing, "fixed": fixed, "resume": resume, "pin": pin,
            "argv": argv, "bad_words": bool(bad), "copy": copy, "first_party": first_party, "hf_repo": kept}


def hosted_changes(p, plan, rel, vault):
    name, host = p["name"], p["host"]
    changes = []
    if plan["resume"]:
        changes.append("%s was started before and not finished; this finishes it (nothing is added twice)." % name)
    changes.append("This line is %s your service table (%s) by the Terminal setup, after your key is stored, and "
                   "you confirm it there:" % ("added to" if plan["action"] == "added" else "kept in", rel))
    if plan["missing"]:
        changes.append("First, your table's header gains the column%s %s, so the row fits: this page cannot write the "
                       "table, so it hands you one command to run in your own terminal for that, and starts the "
                       "setup after you have." % ("s" if len(plan["missing"]) > 1 else "", ", ".join(plan["missing"])))
    if plan["first_party"]:
        changes.append("Scan: first-party (provenance only, no file scan): %s's own model on %s, from %s. There are no "
                       "weights to scan, so only the maker and host are checked." % (plan["first_party"], host,
                                                                                     first_party_source()))
    elif p["maker"]:
        changes.append("Scan: not first-party: your row keeps its Hugging Face page %s (gt never clears a value you "
                       "set), so the model counts as open weights. Empty that cell yourself if it is %s's own hosted "
                       "model." % (plan["hf_repo"], p["maker"]))
        changes.append(_scan_line(plan["hf_repo"]))
    else:
        changes.append(_scan_line(p["hf_repo"]))
    changes += data_sentences(p, plan["pin"])
    if host.endswith(".cn"):
        changes.append("Warning: %s is a host in China; gt's send rules may refuse to send to it." % host)
    changes += ["Results are held for your review (read-only).",
                "Key: you paste it in a Terminal window that opens next, after typing back a code it shows (the "
                "code names %s). It is stored for LOTR only, as llm-key-%s, and never comes back to this page."
                % (host, name),
                "Then, with your yes in the Terminal, one tiny public test packet is sent (it may cost a fraction "
                "of a cent)."]
    return changes


def prepare_hosted(payload, vault, path, rel, text):
    p = check_hosted(payload, vault)
    lotr = lotr_state()
    if lotr["state"] != "ok":
        raise Refused(400, "%s %s" % (lotr["words"], lotr["fix"]), code="lotr-" + lotr["state"])
    plan = hosted_plan(p, vault, path, rel, text)
    prefix = {"added": "+ ", "updated": "~ ", "unchanged": "= "}[plan["action"]]
    diff = (["~ the header gains: %s (existing rows read them as blank)" % ", ".join(plan["missing"])]
            if plan["missing"] else []) + [prefix + plan["row"]]
    note = ("Run this in your own terminal. It shows a code to type back, then LOTR asks for your key at its own "
            "hidden prompt.")
    if plan["bad_words"]:
        note = ("Your vault or table path holds a character the Terminal launcher does not pass, so copy this and run "
                "it in your own terminal. It shows a code to type back, then LOTR asks for your key.")
    summary = ("add farm engine %s on %s through LOTR (key typed in Terminal)" % (p["name"], p["host"]))[:SUMMARY_MAX]
    return {"ok": True, "summary": summary, "changes": hosted_changes(p, plan, rel, vault), "diff": diff,
            "route": "command" if plan["bad_words"] else "terminal",
            "base": {"table": rel, "sha256": sha256_text(text)}, "commands": [plan["copy"]], "copy_note": note,
            "row": plan["row"], "host": p["host"], "first_party": plan["first_party"], "resume": plan["resume"],
            "columns": undo_columns(plan)}


def undo_columns(plan):
    """The header columns this add gives the table that its Undo may take back (hf_repo, origin), in the order added."""
    return [c for c in plan["missing"] if c in UNDO_COLUMNS]


# ---- the launch journal (owner requirement 2026-11-14): every hosted-wizard Terminal run is journaled FIRST, through
# gt core's gt_exec_audit (begin -> audit_id; AuditUnavailable = refuse). Fail closed: no journal, no launch.
JOURNAL_OFF = ("The launch journal (gt core's gt_exec_audit) is not available, so nothing was started: every Terminal "
               "run from this page is journaled first. Copy the command and run it yourself, or update gt.")
JOURNAL_OFF_WRITE = ("The command journal (gt core's gt_exec_audit) is not available, so nothing was changed: every "
                     "change from this page is journaled first. Copy the line and edit the table yourself, or update "
                     "gt.")
# what gt_ui may pass as `client` (gt_exec_audit.begin's origin keys, as the server saw them) plus the approval method;
# the raw token is never passed here (gt_ui passes its hash as token_id)
CLIENT_KEYS = ("token_id", "session_id", "origin", "host", "remote_addr")


def audit_module():
    """gt core's gt_exec_audit.py (the core scripts folder, else the stable hooks folder), or None."""
    fs = _fs()
    cands = []
    try:
        cands.append(fs.core_scripts_dir())
    except Exception:                                   # noqa: BLE001
        pass
    cands.append(getattr(fs, "HOOKS_DIR", None))
    for d in cands:
        f = os.path.join(d, "gt_exec_audit.py") if d else ""
        if f and os.path.isfile(f) and not os.path.islink(f):
            try:
                spec = importlib.util.spec_from_file_location("gt_exec_audit", f)
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                return mod
            except Exception:                           # noqa: BLE001 -- a broken journal is no journal
                return None
    return None


def client_origin(client):
    """gt_exec_audit.begin's `origin`: what gt_ui saw of the request (it passes `client`). Plain short strings only;
    a gt_ui that passes nothing yields an origin of nulls (the journal stores missing keys as null)."""
    out = {}
    if isinstance(client, dict):
        for k in CLIENT_KEYS:
            v = client.get(k)
            if isinstance(v, str) and 0 < len(v) <= 200 and not KEYISH.search(v) and PLAIN_WORD.fullmatch(v):
                out[k] = v
    return out


def audit_command_hash(mod, argv):
    """The hash begin() checks the approval against: the journal's own formula (JSON list, compact, UTF-8)."""
    fn = getattr(mod, "command_hash", None)
    if callable(fn):
        return fn(argv)
    return hashlib.sha256(json.dumps([str(w) for w in argv], ensure_ascii=False,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def journal_open(argv, prompt, ref, client, audit=None, copy=None, words=JOURNAL_OFF, command_hash=False):
    """gt_exec_audit.begin(surface "wizard") BEFORE a launch or a write -> (module, audit_id). Refused (503) when
    the journal cannot record: then nothing is launched or written. `command_hash`: name the argv's hash as the
    approved one (the hosted launch); else the journal computes it."""
    commands = [copy] if copy else []
    mod = audit if audit is not None else audit_module()
    if mod is None:
        raise Refused(503, words, code="journal-unavailable", commands=commands)
    method = client.get("approval") if isinstance(client, dict) and client.get("approval") in ("touch-id", "confirm") \
        else "touch-id"
    approval = {"method": method, "approver": "owner"}
    if command_hash:
        approval["command_hash"] = audit_command_hash(mod, argv)
    try:
        aid = mod.begin("wizard", client_origin(client), "owner (Farming page)", approval, prompt, list(argv),
                        os.path.expanduser("~"), ref=ref)
    except Exception:                                   # noqa: BLE001 -- AuditUnavailable or anything else: refuse
        raise Refused(503, words, code="journal-unavailable", commands=commands)
    if not isinstance(aid, str) or not aid:
        raise Refused(503, words, code="journal-unavailable", commands=commands)
    return mod, aid


def journal_begin(p, plan, change_sha, client, audit=None):
    """The hosted launch's begin -> (module, audit_id). Refused (503) when the journal cannot record."""
    prompt = "farm-engine-add %s on %s%s; change %s" % (p["name"], p["host"],
                                                        " (first-party %s)" % plan["first_party"] if plan.get("first_party") else "",
                                                        change_sha[:16])
    return journal_open(plan["argv"], prompt, change_sha, client, audit, copy=plan["copy"], command_hash=True)


def journal_finish(mod, aid, status, detail=None, exit_code=None):
    """-> None, or why the finish record was not written (the run already happened, so this never raises)."""
    try:
        mod.finish(aid, status, exit_code=exit_code, detail=detail)
        return None
    except Exception as exc:                            # noqa: BLE001 -- the outcome stands either way
        return "the command journal's finish record for %s was not written (%s)" % (aid, type(exc).__name__)


def apply_hosted(payload, base, change_sha, vault, path, rel, text, queue=None, client=None, audit=None):
    """After the presence check: recheck everything, journal the launch, hand over any header columns as a command for
    the owner's terminal (the page cannot write the table), then answer `terminal_argv` (gt_ui's core launcher opens the Terminal and adds --result-file)."""
    p = check_hosted(payload, vault)
    lotr = lotr_state()
    if lotr["state"] != "ok":
        raise Refused(400, "%s %s" % (lotr["words"], lotr["fix"]), code="lotr-" + lotr["state"])
    plan = hosted_plan(p, vault, path, rel, text)
    if plan["bad_words"]:
        raise Refused(400, "Your vault or table path holds a character the Terminal launcher does not pass, so "
                           "nothing was started. Copy the command and run it yourself.", code="unsafe-word",
                      commands=[plan["copy"]])
    queue = queue or TableWriter(vault)
    if queue.pending():
        raise Refused(409, "Other vault changes are waiting to be written, and the setup writes only its own row, so "
                           "nothing was started. Let them finish (gt_broker.py drain), then try again.",
                      code="queue-busy")
    mod, aid = journal_begin(p, plan, change_sha, client, audit)
    if plan["fixed"] != text:
        if sha256_text(_read(path)) != base.get("sha256"):
            journal_finish(mod, aid, "refused", "table-changed")
            raise Refused(409, TABLE_CHANGED, code="table-changed")
        ok, words = queue.write(rel, plan["fixed"])
        if not ok or not same_text(_read(path), plan["fixed"]):
            journal_finish(mod, aid, "refused", "header-not-written")
            cmd = getattr(queue, "command", "") or ""
            return {"ok": False, "state": "failed", "applied": False,
                    "message": "Nothing was started: your table's header could not be updated (%s)." % (
                        words if not ok else "the write was held"),
                    "commands": [cmd] if cmd else []}
    return {"ok": True, "state": "terminal", "applied": False, "terminal_argv": plan["argv"], "result_file": True,
            "say": ("gt-farm: set up %s on %s. Type the code shown here, then paste your key when LOTR asks "
                    "(nothing shows while you paste)." % (p["name"], p["host"]))[:200],
            "audit_id": aid, "row": plan["row"], "host": p["host"], "columns": undo_columns(plan)}


# ------------------------------------------------------------------------------------------------ detect
def engines_dir():
    return os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "farm", "engines")


def engine_record(name):
    try:
        with open(os.path.join(engines_dir(), name, "record.json"), encoding="utf-8") as fh:
            rec = json.load(fh)
        return rec if isinstance(rec, dict) and rec.get("name") == name else None
    except (OSError, ValueError):
        return None


def records():
    """gt's own engines (gt_farm_engine.py install): [(name, port, alias)]. The port is the record's integer port;
    the host is always 127.0.0.1 (the engine refuses any other), whatever else the file says."""
    out = []
    try:
        names = sorted(os.listdir(engines_dir()))
    except OSError:
        return out
    for n in names:
        rec = engine_record(n)
        if not rec or not NAME_RE.match(n):
            continue
        params = rec.get("params") if isinstance(rec.get("params"), dict) else {}
        port = params.get("port")
        if isinstance(port, bool) or not isinstance(port, int) or not PORTS[0] <= port <= PORTS[1]:
            continue
        alias = params.get("alias") if isinstance(params.get("alias"), str) and MODEL_RE.match(params["alias"]) else ""
        out.append((n, port, alias))
    return out


def _opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))     # never through a proxy


def probe(port, timeout=DETECT_TIMEOUT, opener=None):
    """-> [model id] the engine on 127.0.0.1:PORT lists at /v1/models, or None when nothing answers. GET only."""
    if isinstance(port, bool) or not isinstance(port, int) or not PORTS[0] <= port <= PORTS[1]:
        return None
    url = "http://%s:%d/v1/models" % (LOOPBACK, port)
    try:
        # OpenerDirector.open(fullurl, data, timeout): a URL fetch, not a file, so its first argument is named
        with (opener or _opener()).open(fullurl=urllib.request.Request(url, method="GET"), timeout=timeout) as r:
            if r.status != 200:
                return None
            d = json.loads(r.read(256 * 1024).decode("utf-8", "replace"))
    except (OSError, ValueError, urllib.error.URLError):
        return None
    items = d.get("data") if isinstance(d, dict) else None
    if not isinstance(items, list):
        items = d.get("models") if isinstance(d, dict) and isinstance(d.get("models"), list) else []
    ids = []
    for it in items[:MAX_MODELS * 2]:
        mid = it.get("id") or it.get("name") or it.get("model") if isinstance(it, dict) else None
        if isinstance(mid, str) and MODEL_RE.match(mid) and mid not in ids:
            ids.append(mid)
    return ids[:MAX_MODELS]


def detect(ports=None, timeout=DETECT_TIMEOUT, opener=None):
    try:
        _v, path, _rel = table_location()
        rows = table_rows(path)
    except Refused:
        rows = []
    taken = {r.get("name") for r in rows}
    by_port = {}
    for r in rows:
        pt = port_of(r.get("base_url"))
        if pt is not None and str(r.get("local") or "").lower() in ("yes", "y", "true", "on", "1") \
                and _row_is_local(r):                  # a row demoted to hosted does not count as already added
            by_port.setdefault(pt, r.get("name"))
    targets = []
    for name, port, alias in records():
        targets.append((port, "gt", name, alias))
    for port, source in (DETECT_PORTS if ports is None else ports):
        if port not in [t[0] for t in targets]:
            targets.append((port, source, None, ""))
    found = []
    for port, source, rec_name, alias in targets:
        models = probe(port, timeout, opener)
        if models is None and rec_name is None:
            continue
        model = (models or [alias or ""])[0] if (models or alias) else ""
        added = port in by_port
        name = rec_name if rec_name and rec_name not in taken else default_name(rec_name or model, taken)
        if added:
            name = by_port[port]
        found.append({"port": port, "source": source, "name": name, "model": model, "models": models or [],
                      "answering": models is not None, "added": added, "row": by_port.get(port),
                      "base_url": "http://%s:%d/v1" % (LOOPBACK, port)})
    return {"ok": True, "found": found, "nothing": not any(f["answering"] and not f["added"] for f in found),
            "lotr": lotr_state(), "errors": local_claim_errors(rows)}


# --------------------------------------------------------------------------------------------------- test
def engine_check(name, runner=None):
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise Refused(400, BAD)
    _v, path, _rel = table_location()
    row = next((r for r in table_rows(path) if r.get("name") == name), None)
    if row is None:
        raise Refused(404, "%s is not in your service table." % name)
    if port_of(row.get("base_url")) is None or str(row.get("local") or "").lower() not in ("yes", "y", "true", "on",
                                                                                            "1"):
        raise Refused(400, "Only an engine on this Mac is tested from this page; a hosted engine is tested by its "
                           "setup's own check.", code="not-loopback")
    argv = [sys.executable, "-B", os.path.join(HERE, "gt_farm_send.py"), "engines", "check", name, "--json",
            "--no-latency"]
    try:
        rc, out = (runner or _run_check)(argv)
        d = json.loads(out.strip().splitlines()[-1])
        r = next(e for e in d.get("engines") or [] if isinstance(e, dict) and e.get("name") == name)
        ck = r.get("checks") or {}
    except Exception:                                   # noqa: BLE001 -- the page gets fixed words, never a trace
        return {"ok": True, "id": name, "state": "unknown", "word": "unknown",
                "plain": "gt could not check it just now. Check again.", "checks": []}
    checks, warnings = [], []
    for n in ("reachable", "model", "calibrated"):
        c = ck.get(n) if isinstance(ck.get(n), dict) else {}
        checks.append({"name": n, "ok": c.get("ok") is True, "words": "ok" if c.get("ok") is True else CHECK_WORDS[n]})
    auth = ck.get("authenticated") if isinstance(ck.get("authenticated"), dict) else {}
    if auth.get("state") == "open":
        warnings.append(OPEN_WARNING)
    reach_ok = checks[0]["ok"]
    model_ok = checks[1]["ok"]
    if not reach_ok:
        state, plain = "failed", "not reachable"
    elif auth and auth.get("ok") is False:
        state, plain = "failed", CHECK_WORDS["authenticated"]
    elif not model_ok:
        state, plain = "failed", "model id differs"
    else:
        state, plain = "works", "It answers, with the model the table names."
    out = {"ok": True, "id": name, "state": state, "word": "works" if state == "works" else "not working",
           "plain": plain, "checks": checks, "warnings": warnings,
           "checked_at": time.strftime("%Y-%m-%d %H:%M"), "tested": checks[2]["ok"]}
    if state == "works" and not checks[2]["ok"]:
        out["next"] = {"calibrate": _calibrate_command(name)}
    return out


def _run_check(argv):
    p = subprocess.run(argv, capture_output=True, text=True, timeout=CHECK_TIMEOUT, stdin=subprocess.DEVNULL)
    return p.returncode, p.stdout


def scan_check(repo_text, fetch=None):
    repo = hf_repo(repo_text)
    if not repo:
        raise Refused(400, "Paste a Hugging Face model page, like huggingface.co/owner/model.", code="hf-shape")
    import gt_farm_hfscan as HF
    res = HF.check(repo, refresh=True, fetch=fetch)
    st = res.get("state") if res.get("state") in SCAN_WORDS else "error"
    return {"ok": True, "id": repo, "state": st, "plain": SCAN_WORDS[st], "clean": st == "clean",
            "checked_at": res.get("at")}


def test(kind, ident):
    if kind == "engine":
        return engine_check(ident)
    if kind == "scan":
        return scan_check(ident)
    raise Refused(400, BAD)


# ------------------------------------------------------------------------------------------------ form sources
# gt 0.23.0, design 27 D10 F2: the farm rows of gt_form's closed source table. Read-only: the provider presets, the
# engines found on THIS Mac's loopback ports (the wizard's own detect; a row that is not a loopback address is
# never listed), and the names in the service table.
SOURCE_NAMES = ("farm.providers", "farm.detected", "farm.engines")


def source(name, raw_args):
    if name not in SOURCE_NAMES:
        raise Refused(400, "that is not a farm source")
    try:
        args = json.loads(raw_args) if isinstance(raw_args, str) and len(raw_args) <= 4096 else None
    except ValueError:
        args = None
    if args != {}:
        raise Refused(400, "farm sources take no arguments")
    items = []
    try:
        if name == "farm.providers":
            for k, v in sorted(providers().items()):
                items.append({"value": k, "label": str(v.get("label") or v.get("provider") or k)})
        elif name == "farm.detected":
            for f in detect().get("found") or []:
                url, port = f.get("base_url"), f.get("port")
                if not isinstance(url, str) or not LOOPBACK_URL.fullmatch(url) or port_of(url) != port:
                    continue                            # loopback only, whatever a record or a probe says
                items.append({"value": url, "label": "%s on port %s" % (f.get("model") or f.get("source"), port),
                              "name": f.get("name"), "model": f.get("model"), "models": f.get("models") or [],
                              "port": port, "answering": bool(f.get("answering")), "added": bool(f.get("added"))})
        else:
            _v, path, _rel = table_location()
            for r in table_rows(path):
                if isinstance(r.get("name"), str) and r["name"]:
                    items.append({"value": r["name"], "label": r["name"]})
    except Refused as r:
        return {"ok": False, "state": "unavailable", "why": r.error}
    return {"ok": True, "items": items[:500]}


# ---------------------------------------------------------------------------------------------------- CLI
def _answer(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False, sort_keys=True) + "\n")
    sys.stdout.flush()


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    verb = argv[0] if argv else ""
    try:
        if verb in ("prepare", "apply"):
            raw = sys.stdin.read(64 * 1024 + 1)
            if len(raw) > 64 * 1024:
                raise Refused(400, BAD)
            try:
                req = json.loads(raw)
            except ValueError:
                raise Refused(400, BAD)
            if not isinstance(req, dict) or req.get("kind") not in KINDS:
                raise Refused(400, BAD)
            if verb == "prepare":
                if set(req) != {"kind", "payload"}:
                    raise Refused(400, BAD)
                out = prepare(req["kind"], req["payload"])
            else:
                # `client` (optional) is what gt_ui saw of the request (token hash, Origin/Host, remote address,
                # approval method), for the launch journal only
                if set(req) not in ({"kind", "payload", "base", "change_sha256"},
                                    {"kind", "payload", "base", "change_sha256", "client"}):
                    raise Refused(400, BAD)
                out = apply(req["kind"], req["payload"], req["base"], req["change_sha256"], client=req.get("client"))
        elif verb == "detect" and len(argv) == 1:
            out = detect()
        elif verb == "test" and len(argv) == 5 and argv[1] == "--kind" and argv[3] == "--id":
            out = test(argv[2], argv[4])
        elif verb == "source" and len(argv) in (2, 3):
            out = source(argv[1], argv[2] if len(argv) == 3 else "{}")
        else:
            raise Refused(400, "usage: gt_farm_wizard.py prepare|apply < JSON, detect, or test --kind K --id ID")
    except Refused as r:
        out = dict(r.extra, ok=False, status=r.status, error=r.error)
    except Exception as exc:                                   # noqa: BLE001 -- never a traceback on the page
        out = {"ok": False, "status": 500, "error": "the wizard stopped (%s)" % type(exc).__name__}
    _answer(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
