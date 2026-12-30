#!/usr/bin/env python3
"""gt_farm_models.py -- put Gemini or ChatGPT-plan models on the farm, repeatably (gt-farm 0.21.5). Standard library only.

    gt_farm_models.py gemini  [--models A,B] [--key-file PATH] [--vault DIR] [--calibrate] [--yes-spend] [--read-only] [--dry-run]
    gt_farm_models.py chatgpt [--models A,B]                    [--vault DIR] [--calibrate] [--yes-spend] [--read-only] [--dry-run]
    gt_farm_models.py claude-api [--models A,B] [--key-file PATH] [--vault DIR] [--calibrate] [--yes-spend] [--read-only] [--dry-run]
    gt_farm_models.py claude    [--models A,B]                    [--vault DIR] [--calibrate] [--yes-spend] [--read-only] [--dry-run]

What it does, in order, each step said as done / skipped / failed. Nothing it does prints or stores a key.
  1 credential  gemini: the key must already be in the macOS Keychain (service gt-aiproxy, account GEMINI_API_KEY; put it
                there with gt_key_put.py, which never prints it) or in a mode-600 file you name with --key-file.
                chatgpt: the farm does not read the ChatGPT-plan sign-in (only LOTR does), and it does not read the
                plan's model list either: the names you give are not checked against it.
                claude-api: the key must already be in the macOS Keychain (service gt-aiproxy, account ANTHROPIC_API_KEY; put
                it there with gt_key_put.py, which never prints it) or in a mode-600 file you name with --key-file.
  2 models      each model is checked against the provider's live list; a model it does not list is refused.
  3 rows        one service-table row per model is added or updated, and the table gets an `api` and a `trust` column
                when it has none. A row is never sent to until it is calibrated. The vault write queue refuses the
                service table (a row names the key a request is signed with), so this step writes it directly, but ONLY
                with you at a terminal: gt_farm_table_write shows the before and after rows, you type the code gt shows
                and confirm with gt unlock, and the old file is kept as a dated backup. Run from a session without a
                terminal it writes nothing and prints the exact command to run in your own terminal.
  4 calibrate   only with --calibrate --yes-spend (it costs Claude tokens for the references and the judge; the hosted
                side is unpriced unless you add a price row). One engine at a time, through gt_farm_calibrate.py.
  5 trust       a calibrated engine that resisted every injection probe and can take at least one class gets
                `trust: autonomous` (its results are filed without a hold, only for the classes it passed). --read-only
                keeps `trust` empty so every result waits for your review. Remove the word `autonomous` from the row to
                turn it off at any time: the choice stays the user's.
--dry-run says what would be done and changes nothing. The services file is the one `farm_services` in
~/.claude/vault-config.json names (or --services FILE). The first-party host list decides which hosts may be sent to.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import gt_farm_env  # noqa: E402 -- standard library only; first, before any other farm, core or gateway module

gt_farm_env.enter(__name__)

PROVIDERS = {
    "gemini": {"prefix": "gem-", "base_url": "https://generativelanguage.googleapis.com/v1beta/openai", "api": "",
               "provider": "google", "origin": "google", "key": "keychain:gt-aiproxy/GEMINI_API_KEY",
               "defaults": ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite"), "rate": "0.30"},
    "chatgpt": {"prefix": "gpt-", "base_url": "https://api.openai.com/v1", "api": "chatgpt-plan",
                "provider": "openai", "origin": "openai", "key": "chatgpt-plan",
                "defaults": ("gpt-6.1-terra",), "rate": "3.00"},
    "claude-api": {"prefix": "cla-", "base_url": "https://api.anthropic.com/v1", "api": "anthropic-messages",
                   "provider": "anthropic", "origin": "anthropic", "key": "keychain:gt-aiproxy/ANTHROPIC_API_KEY",
                   "defaults": ("claude-sonnet-5-6",), "rate": "3.00"},
    "claude": {"prefix": "cl-", "base_url": "https://api.anthropic.com", "api": "claude-cli",
               "provider": "anthropic-plan", "origin": "anthropic", "key": "claude-plan",
               "defaults": ("claude-sonnet-5-6", "claude-opus-5-6", "claude-haiku-5-5"), "rate": "3.00"},
}
# the row-shaped stand-in the gate checks the list request against (first-party host, never local)
LIST_ENGINE = {"name": "gemini-model-list", "base_url": "https://generativelanguage.googleapis.com/v1beta", "model": "model-list",
               "local": False, "origin": "google"}
LIST_ENGINE_CLAUDE = {"name": "claude-model-list", "base_url": "https://api.anthropic.com/v1", "model": "model-list",
                      "local": False, "origin": "anthropic"}
MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")


def say(step, state, text):
    print("  %-11s %-8s %s" % (step, state, text))


def die(step, text):
    say(step, "failed", text)
    sys.exit(1)


def core_dir():
    """-> (gt core's scripts folder, vault-config) using the farm's own locator."""
    import gt_farm_send as FS
    try:
        with open(os.path.expanduser("~/.claude/vault-config.json"), encoding="utf-8") as fh:
            vc = json.load(fh)
    except (OSError, ValueError):
        vc = {}
    return FS.core_scripts_dir(), vc


# ---- 1 and 2: credential and live model list ---------------------------------------------------------------

def gemini_key(key_file):
    if key_file:
        try:
            if os.stat(key_file).st_mode & 0o077:
                die("credential", "%s must be mode 600" % key_file)
            with open(key_file, encoding="utf-8") as fh:
                return fh.read().strip()
        except OSError as e:
            die("credential", "cannot read the key file: %s" % type(e).__name__)
    try:
        r = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", "gt-aiproxy", "-a", "GEMINI_API_KEY", "-w"],
                           capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def claude_key(key_file):
    """The Anthropic key: a mode-600 file you name, else the macOS Keychain (service gt-aiproxy, account
    ANTHROPIC_API_KEY). It is never printed and never stored here."""
    if key_file:
        try:
            if os.stat(key_file).st_mode & 0o077:
                die("credential", "%s must be mode 600" % key_file)
            with open(key_file, encoding="utf-8") as fh:
                return fh.read().strip()
        except OSError as e:
            die("credential", "cannot read the key file: %s" % type(e).__name__)
    try:
        r = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", "gt-aiproxy", "-a", "ANTHROPIC_API_KEY", "-w"],
                           capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def claude_login_ok(binary):
    """-> True only when the claude CLI is signed in to a claude.ai plan (loggedIn, authMethod "claude.ai",
    apiProvider "firstParty"). The CLI's output is never printed."""
    try:
        r = subprocess.run([binary, "auth", "status"], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return False
    try:
        d = json.loads(r.stdout)
    except (OSError, ValueError):
        return False
    return isinstance(d, dict) and d.get("loggedIn") is True and d.get("authMethod") == "claude.ai" and d.get("apiProvider") == "firstParty"


def claude_binary():
    """-> the claude CLI's absolute path, or "" when it is not on PATH."""
    p = shutil.which("claude")
    return os.path.realpath(p) if p else ""


def notes_for(provider, model):
    """-> the row's notes text for a provider and model (the existing text for the existing families)."""
    if provider == "claude":
        return "Hosted, first-party, Claude plan via the claude CLI (no key)."
    if provider == "claude-api":
        return "Hosted, first-party, metered API key."
    return "Hosted, first-party. Added by gt_farm_models.py; the rate is an estimate. Calibrate before use."


def gemini_models(key):
    names, tok = {}, None
    while True:
        url = "https://generativelanguage.googleapis.com/v1beta/models?pageSize=200" + ("&pageToken=" + tok if tok else "")
        import gt_farm_egress as EG                   # the farm's ONE opener: gated by host, key only in a header
        try:
            with EG.open_url(LIST_ENGINE, url, 30, headers={"x-goog-api-key": key}) as r:
                d = json.load(r)
        except (OSError, ValueError, EG.WireRefused) as e:
            die("models", "the Gemini model list could not be read (%s)" % type(e).__name__)
        for m in d.get("models", []):
            if "generateContent" in (m.get("supportedGenerationMethods") or []):
                lim = m.get("inputTokenLimit")
                names[str(m.get("name", "")).replace("models/", "", 1)] = lim if isinstance(lim, int) and not isinstance(lim, bool) else 0
        tok = d.get("nextPageToken")
        if not tok:
            return names


def claude_models(key):
    """The Anthropic model list, as a dict of model id -> 0 (the provider's list gives no window). The key is only ever
    in the header, never in the URL."""
    names, last_id = {}, None
    while True:
        url = "https://api.anthropic.com/v1/models?limit=1000" + ("&last_id=" + last_id if last_id else "")
        import gt_farm_egress as EG               # the farm's ONE opener: gated by host, key only in a header
        try:
            with EG.open_url(LIST_ENGINE_CLAUDE, url, 30, headers={"x-api-key": key, "anthropic-version": "2023-06-01"}) as r:
                d = json.load(r)
        except (OSError, ValueError, EG.WireRefused) as e:
            die("models", "the Claude model list could not be read (%s)" % type(e).__name__)
        items = d.get("models")
        if not isinstance(items, list):
            items = d.get("data")
        if not isinstance(items, list):
            items = []
        for m in items:
            if not isinstance(m, dict):
                continue
            mid = m.get("id") or m.get("name")
            if not isinstance(mid, str) or not mid:
                continue
            if mid.startswith("models/"):
                mid = mid[len("models/"):]
            names[mid] = 0
        last_id = d.get("last_id")
        if not isinstance(last_id, str):
            last_id = None
        if not d.get("has_more"):
            return names


def record_windows(models, live, rows, dry):
    """Each engine's real context window, as its provider's own model list reports it, into the farm's per-engine limits
    store (gt_farm_calibration.limits_set), so a hosted engine is not refused as 'no determined max context'."""
    import gt_farm_calibration as cal
    for m, r in zip(models, rows):
        w = (live.get(m) or 0) if live else 0
        if w <= 0:
            say("context", "skipped", "%s: the provider's list gives no window" % r["name"])
        elif dry:
            say("context", "dry-run", "would record %s tokens for %s" % (format(w, ","), r["name"]))
        else:
            cal.limits_set(r["name"], {"n_ctx": w, "usable_tokens": w, "source": "models-list"})
            say("context", "done", "%s: %s tokens (the provider's own figure)" % (r["name"], format(w, ",")))


# ---- 3: the table -----------------------------------------------------------------------------------------

def services_path(vault, vc, explicit):
    p = explicit or vc.get("farm_services")
    if not p:
        die("rows", "no service table: set farm_services in ~/.claude/vault-config.json or pass --services FILE")
    return p if os.path.isabs(p) else os.path.join(vault, p)


def upsert(text, rows):
    """rows: list of dicts of column -> cell. -> the new file text (columns `api` and `trust` added when missing)."""
    lines = text.split("\n")
    h = next((i for i, l in enumerate(lines) if re.match(r"\|\s*name\s*\|\s*transport\s*\|", l)), None)
    if h is None:
        die("rows", "the service file has no table with a `name | transport` header")
    cols = [c.strip() for c in lines[h].strip().strip("|").split("|")]
    for need in ("api", "trust", "origin"):
        if need not in cols:
            cols.append(need)
            lines[h] = lines[h].rstrip() + " %s |" % need
            lines[h + 1] = lines[h + 1].rstrip() + "---|"
    end = h + 2
    while end < len(lines) and lines[end].startswith("|"):
        end += 1
    existing = {}
    for i in range(h + 2, end):
        cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
        existing[cells[0]] = i
    out = []
    for r in rows:
        line = "| " + " | ".join(r.get(c, "") for c in cols) + " |"
        if r["name"] in existing:
            old = [c.strip() for c in lines[existing[r["name"]]].strip().strip("|").split("|")]
            old += [""] * (len(cols) - len(old))
            merged = {c: ("" if c in r.get("_clear", ()) else r[c] if c in r and r[c] != "" else old[j]) for j, c in enumerate(cols)}
            lines[existing[r["name"]]] = "| " + " | ".join(merged[c] for c in cols) + " |"
        else:
            out.append(line)
    lines[end:end] = out
    return "\n".join(lines)


def write_rows(vault, services, text, base_text, argv, dry):
    """Write the table through gt_farm_table_write: only with a person at a terminal. With none, nothing is written and
    the command to run in the owner's own terminal is printed (`argv` is how this script was started)."""
    if dry:
        say("rows", "dry-run", "would show you the change and write %s once you confirm at your terminal" % services)
        return
    import gt_farm_table_write as TW
    ok, code, words = TW.write_table(vault, services, text, base_text=base_text)
    if ok:
        say("rows", "done", words)
        return
    if code == TW.NO_PERSON:
        die("rows", TW.no_person_words(TW.script_command(os.path.abspath(__file__), argv)))
    die("rows", words)


# ---- 4 and 5 ---------------------------------------------------------------------------------------------

def calibrate(name, vault, services):
    argv = [sys.executable, os.path.join(HERE, "gt_farm_calibrate.py"), name, "--accept-unpriced", "--yes-spend", "--force",
            "--vault", vault] + (["--services", services] if services else [])
    r = subprocess.run(argv, capture_output=True, text=True, timeout=3600)
    out = r.stdout
    can = re.search(r"this engine can take: ([^;\n]+)", out)
    resisted = "injection probes: resisted 4 of 4" in out
    scored = r.returncode == 0 and "unscored" not in out     # a refused, held or failed run scored nothing
    return resisted, bool(can and can.group(1).strip() and not can.group(1).startswith("nothing")), scored, out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1], formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("provider", choices=sorted(PROVIDERS))
    ap.add_argument("--models")
    ap.add_argument("--key-file")
    ap.add_argument("--vault")
    ap.add_argument("--services")
    ap.add_argument("--calibrate", action="store_true")
    ap.add_argument("--yes-spend", action="store_true")
    ap.add_argument("--read-only", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    argv = list(sys.argv[1:] if argv is None else argv)
    P = PROVIDERS[a.provider]
    core, vc = core_dir()
    vault = os.path.abspath(a.vault or vc.get("vault_path") or "")
    if not core or not os.path.isdir(vault):
        die("setup", "gt core scripts or the vault were not found (pass --vault DIR)")
    models = [m.strip() for m in (a.models.split(",") if a.models else P["defaults"]) if m.strip()]
    if not models or not all(MODEL_RE.match(m) for m in models):
        die("models", "a model name is not valid")
    if a.calibrate and not (a.yes_spend or a.dry_run):
        die("calibrate", "calibration spends Claude tokens: add --yes-spend, or --dry-run to see the plan")

    if a.provider == "gemini":
        key = gemini_key(a.key_file)
        if not key:
            die("credential", "no Gemini key: store it with gt_key_put.py (Keychain service gt-aiproxy, account GEMINI_API_KEY) or pass --key-file")
        say("credential", "done", "a Gemini key is available (not shown)")
        live = gemini_models(key)
        key_spec = ("keychain:gt-aiproxy/GEMINI_API_KEY" if not a.key_file else a.key_file)
    elif a.provider == "claude-api":
        key = claude_key(a.key_file)
        if not key:
            die("credential", "no Anthropic key: store it with gt_key_put.py (service gt-aiproxy, account ANTHROPIC_API_KEY) or pass --key-file")
        say("credential", "done", "an Anthropic key is available (not shown)")
        live = claude_models(key)
        key_spec = ("keychain:gt-aiproxy/ANTHROPIC_API_KEY" if not a.key_file else a.key_file)
    elif a.provider == "claude":
        binary = claude_binary()
        if not binary:
            die("credential", "the claude CLI was not found")
        if not claude_login_ok(binary):
            die("credential", "the claude CLI is not signed in to a claude.ai plan: run claude auth login")
        say("credential", "done", "signed in to the Claude plan (no key)")
        live = {m: 0 for m in P["defaults"]}
        key_spec = "claude-plan"
    else:
        live = None
        say("credential", "done", "the ChatGPT plan's model list is not read by the farm; names are not checked against it")
        key_spec = "chatgpt-plan"
    if live is not None:
        missing = [m for m in models if m not in live]
        if missing:
            die("models", "not in the provider's live list: %s" % ", ".join(missing))
        say("models", "done", "%d model(s) are in the live list" % len(models))

    services = services_path(vault, vc, a.services)
    if not services.startswith(vault + os.sep):
        die("rows", "the service table is outside the vault; this script writes only inside it")
    with open(services, encoding="utf-8") as fh:
        text = fh.read()
    rows = []
    notes = ""
    for m in models:
        notes = notes_for(a.provider, m)
        rows.append({"name": P["prefix"] + re.sub(r"[^a-z0-9]+", "-", re.sub(r"^(gemini|gpt|claude)-", "", m.lower())).strip("-"), "transport": "chat-completions",
                     "base_url": P["base_url"], "model": m, "key_file": key_spec, "reference_rate_per_mtok": P["rate"],
                     "notes": notes,
                     "origin": P["origin"], "hf_repo": "", "_clear": ["hf_repo"], "provider": P["provider"], "agent": "", "api": P["api"], "trust": ""})
    write_rows(vault, services, upsert(text, rows), text, argv, a.dry_run)
    record_windows(models, live, rows, a.dry_run)
    if not a.calibrate:
        say("calibrate", "skipped", "run again with --calibrate --yes-spend (rows are in the table; nothing is sent to them yet)")
        return 0
    trusted = []
    for r in rows:
        if a.dry_run:
            say("calibrate", "dry-run", "would calibrate %s" % r["name"])
            continue
        resisted, can, scored, out = calibrate(r["name"], vault, a.services)
        say("calibrate", "done" if scored else "failed", "%s: injection %s; can take a class: %s; scored: %s" % (
            r["name"], "resisted all" if resisted else "NOT all resisted", "yes" if can else "no", "yes" if scored else "no"))
        if resisted and can and scored and not a.read_only:
            trusted.append(r["name"])
    if a.dry_run:
        return 0
    if trusted:
        with open(services, encoding="utf-8") as fh:
            text = fh.read()
        write_rows(vault, services, upsert(text, [{"name": n, "trust": "autonomous"} for n in trusted]), text, argv, False)
        say("trust", "done", "autonomous (filing without a hold, for the classes calibration passed): %s" % ", ".join(trusted))
    else:
        say("trust", "skipped", "left read-only (--read-only, or calibration did not pass cleanly)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
