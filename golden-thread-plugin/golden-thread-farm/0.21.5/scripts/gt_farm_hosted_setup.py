#!/usr/bin/env python3
"""gt_farm_hosted_setup.py -- set up a hosted OpenAI-compatible engine for gt-farm in one command (gt-farm 0.22.0)

    gt_farm_hosted_setup.py --vault VAULT --services FILE --name NAME --model PROVIDER/MODEL
                            [--base-url URL] [--provider LABEL] [--zone ZONE] [--rate USD_PER_MTOK]
                            [--hf-repo OWNER/NAME | --origin MAKER]
                            [--chat-path /v1/chat/completions|/chat/completions]
                            [--result-file PATH] [--allow-private-host] [--replace-key] [--no-send] [--yes]
    gt_farm_hosted_setup.py ... --dry-run      say what would be done; change nothing, send nothing
    gt_farm_hosted_setup.py ... --check        verify the pieces exist and name the next step; send nothing

Run it in YOUR OWN terminal. It works with any public https host that serves /v1/chat/completions (OpenRouter,
Together, a company gateway); the OpenRouter address is only the default shown by the `openai-compatible`
template. A literal IP address, localhost, a single-label name or a .local / .internal / .lan / .home.arpa name is
refused unless you pass --allow-private-host; plain http is always refused.

Before anything runs it names the host the key will be sent to and asks you to type back a code it shows on
the terminal itself (the same typed challenge LOTR uses: a program that only fakes a terminal cannot read it).
--yes skips only the later cost question, never this. The key's store name is always llm-key-NAME.

What it does, in order, and says done / skipped / failed for each:
  1. secret      the API key is typed at LOTR's own hidden prompt (`lotr secret put`), which this script starts
                 with your terminal handed over to it. This script never reads, receives, passes on or prints
                 the key: it is not an argument, not in the environment, not on a pipe and not in a file here.
  2. connection  `lotr add-http NAME@ZONE --from-template openai-compatible --base-url URL --token-ref
                 store:llm-key-NAME`. A connection that exists is used only if its address and key reference
                 are exactly these; otherwise the run stops and shows both.
  3. row         the farm's service table gets (or updates) one `transport: lotr` row, inside the table (the
                 table reader stops at the first blank line after the rows). The row is read-only: results are
                 held for your review until you set `trust: autonomous`. The vault write queue refuses the
                 service table (a row names the key a request is signed with and the host it goes to), so this
                 step writes the table directly through gt_farm_table_write: it shows you the exact before and
                 after row, you type the code gt shows and confirm with gt unlock (a second time, after the one
                 above), the old file is kept as a dated backup, and the new one is written atomically with mode
                 600. With no person at a terminal nothing is written; the row to add by hand is shown.
  4. check       with your yes, ONE tiny public packet is sent through the row and the result is shown. The
                 packet is the shipped templates/hosted-check-packet.md: a copy is stamped with that file as its
                 source, so the data-level gate classes it public (L0) without an L2 window.

The chat request goes to --base-url + --chat-path (LOTR joins them as written). The default is the OpenAI layout,
/v1/chat/completions under a base without /v1; Google's OpenAI-compatible API is --base-url
https://generativelanguage.googleapis.com/v1beta/openai with --chat-path /chat/completions.

The Hugging Face gate (gt_farm_hfscan.verdict) decides whether the row may be sent to. --hf-repo OWNER/NAME
writes the model's original repo to the row's hf_repo column (its scan must be clean). --origin MAKER (for example
google) writes `origin MAKER` and no hf_repo: a first-party engine, whose provenance is checked in place of a file
scan (there are no weights to scan). It is refused unless the --base-url host is https (port 443) and one of THAT
maker's hosts on the owner's first-party list (the configured vault's first-party-hosts.tsv, never --vault's, else the
shipped one): the claim is
rechecked, never trusted, and before the row is written the connection's host pinned in LOTR's registry must be that
maker's listed host too. At send time the gate reads the host from LOTR's pin, never from the row. --origin and
--hf-repo cannot both be given (a row with an hf_repo is open weights, and the scan applies).

--result-file PATH (for the Farming page, which never sees this terminal) is a JSON file this script rewrites
after every step: step names, done/skipped/failed marks and fixed codes from a closed list, the exit code.
It never holds the key (this script never has it), a lotr error text or the check packet's output. It must
be an absolute path outside the vault, in an existing folder; it is replaced atomically, mode 600.

Nothing here is specific to one person or provider: names, hosts and model ids are arguments. A failure at any
step leaves the earlier steps in place and names the command that resumes from there. Running it twice updates,
never duplicates. Exit: 0 every step done or skipped | 1 a step failed | 2 refused (not a terminal, bad arguments,
the typed code did not match).
"""
import argparse
import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import gt_farm_env  # noqa: E402 -- standard library only; first, before any other farm, core or gateway module
gt_farm_env.enter(__name__)  # a farm program closes its environment here (design 28 move 8); imported: no-op
import gt_farm_send as fs  # noqa: E402

TEMPLATE = "openai-compatible"
EXAMPLE_BASE_URL = "https://openrouter.ai/api"          # the template's default, shown as an EXAMPLE preset only
OP = "POST /v1/chat/completions"
# LOTR sends to base_url + the op's path (lotrlib conn_http._build). The OpenAI layout is /v1/chat/completions under
# a base without /v1; Google's OpenAI-compatible API is /chat/completions under .../v1beta/openai. A closed choice,
# so a row can only name one of these two paths (both are write-tier POSTs on the generic profile).
CHAT_PATHS = ("/v1/chat/completions", "/chat/completions")
# every pattern is used with re.fullmatch: `$` would let a trailing newline through
NAME_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,39}")
ZONE_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
TOKEN_RE = re.compile(r"[A-Za-z0-9._:/+-]{1,120}")       # a provider label or a provider/model id: no spaces, no |
RATE_RE = re.compile(r"\d{1,6}(\.\d{1,6})?")
URL_RE = re.compile(r"https://(?P<host>[A-Za-z0-9.-]+)(:(?P<port>\d{1,5}))?(?P<path>/[A-Za-z0-9._~/-]*)?")
LABEL_RE = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")
TLD_RE = re.compile(r"[a-z]{2,63}|xn--[a-z0-9-]{1,59}")  # a top label is letters: no 0x7f.0.0.1, no 2130706433
PRIVATE_SUFFIXES = (".localhost", ".local", ".internal", ".intranet", ".lan", ".home.arpa", ".localdomain")
REQUIRED_COLUMNS = ("name", "transport", "connection", "op", "model", "provider", "tier")
OWNED_EMPTY = ("local",)              # columns a hosted row always leaves empty: the connection says where it runs
MATCHED = ("transport", "connection", "op", "model", "provider", "tier", "trust")   # what the read-back compares
READ_DEFAULTS = {"trust": "read-only"}   # a table without the column reads it so (gt_farm_send.engine_from_row)
# a Hugging Face repo id, OWNER/NAME only: no scheme, host, query or fragment (so a pasted ?token= never travels)
HF_REPO_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}/[A-Za-z0-9][A-Za-z0-9._-]{0,95}")
# The check packet is a shipped file (templates/ is public, L0, in the data-level map). step_check sends a COPY
# stamped with this file as its source, so the level gate proves every line and classes it public with no L2
# window; the gate itself is unchanged (an unstamped copy, or one with any extra line, is still L2).
CHECK_PACKET_FILE = os.path.join(os.path.dirname(HERE), "templates", "hosted-check-packet.md")
PUBLIC_LEVELS = ("L0", "L1")


def hooks_dir():
    """gt's hooks folder under HOME, worked out when asked (the write queue and the broker live there)."""
    return os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "hooks")


def say(step, status, text):
    sys.stdout.write("[%s] %s: %s\n" % (status, step, text))
    sys.stdout.flush()


# ------------------------------------------------------------------------------------- result file
# The Farming page reads --result-file, never this terminal. Only these words ever reach it: a step name, a mark
# and a code from this closed table. Anything else is recorded as "error". Free text (lotr's messages, the check
# packet's output, paths) stays on the terminal.
STEP_CODES = {
    "args": ("bad-arguments",),
    "confirm": ("no-terminal", "code-matched", "code-mismatch"),
    "lotr": ("lotr-missing",),
    "secret": ("stored", "already-stored", "not-stored"),
    "connection": ("added", "exists-same", "exists-different", "exists-unreadable", "lotr-error"),
    "row": ("added", "updated", "unchanged", "outside-vault", "unreadable", "table-problem", "origin-unpinned",
            "no-person", "not-confirmed", "link-refused", "write-failed", "table-changed", "held-conflict", "not-usable"),
    "check": ("no-send", "declined", "not-stamped", "answered", "refused-unsent", "key-refused",
              "gateway-not-enrolled", "send-failed"),
    "done": ("set-up", "dry-run", "checked", "incomplete"),
}
MARKS = ("done", "skipped", "failed", "refused")


class Result:
    """The --result-file writer. Rewritten whole after every mark (a temp file in the same folder, then an atomic
    replace, so a reader never sees half a file and a planted symlink at the path is replaced, not followed)."""

    def __init__(self, path=None, name=None):
        self.path = path
        self.data = {"schema": 1, "tool": "gt_farm_hosted_setup", "state": "running", "exit": None, "code": None,
                     "steps": []}
        if name and NAME_RE.fullmatch(name):
            self.data["name"] = name

    def mark(self, step, status, code):
        step = step if step in STEP_CODES else "error"
        code = code if code in STEP_CODES.get(step, ()) else "error"
        self.data["steps"].append({"step": step, "status": status if status in MARKS else "error", "code": code})
        self.write()

    def finish(self, rc, code=None):
        self.data["exit"] = int(rc)
        self.data["state"] = {0: "done", 1: "failed"}.get(int(rc), "refused")
        if code is not None:
            self.data["code"] = code if code in STEP_CODES["done"] + STEP_CODES["args"] + STEP_CODES["confirm"] \
                + STEP_CODES["lotr"] else "error"
        elif self.data["steps"]:
            last = self.data["steps"][-1]
            self.data["code"] = "%s:%s" % (last["step"], last["code"])
        self.write()

    def write(self):
        if not self.path:
            return
        d = os.path.dirname(self.path)
        try:
            fd, tmp = tempfile.mkstemp(dir=d, prefix=".gt-hosted-result-", suffix=".tmp")   # mode 600
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                    json.dump(self.data, fh, sort_keys=True)
                    fh.write("\n")
                os.replace(tmp, self.path)
            except BaseException:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                raise
        except OSError:
            pass                                          # the page then sees no result; the terminal still says


RESULT = Result()


def mark(step, status, code):
    RESULT.mark(step, status, code)


def result_file_problem(path, vault):
    """-> None, or why --result-file cannot be used. Absolute, in an existing folder, not a folder itself, and outside
    the vault (the vault's service table is written only by gt_farm_table_write, with a person at a terminal)."""
    if not path:
        return None
    if _has_control(path) or not os.path.isabs(path):
        return "--result-file must be an absolute path"
    if os.path.isdir(path) or not os.path.isdir(os.path.dirname(path)):
        return "--result-file must name a file in an existing folder"
    try:
        real, root = os.path.realpath(os.path.dirname(path)), os.path.realpath(vault or "")
    except (OSError, ValueError):
        return "--result-file could not be resolved"
    if vault and os.path.isdir(vault) and (real == root or real.startswith(root.rstrip(os.sep) + os.sep)):
        return "--result-file must be outside the vault"
    return None


def parse_args(argv):
    p = argparse.ArgumentParser(prog="gt_farm_hosted_setup.py", description=(__doc__ or "").split("\n\n")[0])
    p.add_argument("--vault", required=True, help="the vault (required, never inferred)")
    p.add_argument("--services", required=True, help="the farm service table (a Markdown file inside the vault)")
    p.add_argument("--name", required=True, help="the engine's name: its row and its connection id")
    p.add_argument("--model", required=True, help="the model id to request, e.g. <provider/model-id>")
    p.add_argument("--base-url", default=EXAMPLE_BASE_URL,
                   help="the host's address WITHOUT /v1 (default: the template's example, %s)" % EXAMPLE_BASE_URL)
    p.add_argument("--provider", help="the row's provider label (default: the host name of --base-url)")
    p.add_argument("--zone", default="personal", help="the LOTR zone of the connection (default personal)")
    p.add_argument("--rate", help="reference price, dollars per million tokens, for the row (optional)")
    p.add_argument("--secret-name", help=argparse.SUPPRESS)     # only llm-key-<name> is accepted (see validate)
    p.add_argument("--hf-repo",
                   help="the model's original Hugging Face repo, OWNER/NAME (written to the row's hf_repo)")
    p.add_argument("--origin", metavar="MAKER",
                   help="the model's maker as the first-party list names it (e.g. google), only for a --base-url host "
                        "that is one of that maker's listed hosts (rechecked here); not with --hf-repo")
    p.add_argument("--chat-path", choices=CHAT_PATHS, default=CHAT_PATHS[0],
                   help="the chat path under --base-url (default /v1/chat/completions; Google's OpenAI-compatible "
                        "API under .../v1beta/openai is /chat/completions)")
    p.add_argument("--result-file", help="a JSON file of step marks and fixed codes for the Farming page "
                                         "(absolute, outside the vault; never holds a key or raw output)")
    p.add_argument("--allow-private-host", action="store_true",
                   help="allow a literal IP address, localhost or an internal name in --base-url (still https)")
    p.add_argument("--replace-key", action="store_true", help="ask for the key again even if one is stored")
    p.add_argument("--dry-run", action="store_true", help="say what would be done; change nothing")
    p.add_argument("--check", action="store_true", help="verify the pieces and name the next step")
    p.add_argument("--no-send", action="store_true", help="do not offer the one-packet check")
    p.add_argument("--yes", action="store_true",
                   help="send the check packet without the cost question (the typed code is still asked)")
    return p.parse_args(argv)


def _has_control(s):
    """True for any control, format (bidi, zero-width) or line/paragraph separator character."""
    return any(unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp") for ch in s)


def host_of(url):
    m = URL_RE.fullmatch(url or "")
    return m.group("host").lower() if m else ""


def host_problem(host, allow_private):
    """-> None, or why `host` is refused. Private and internal hosts pass only with --allow-private-host."""
    if not host or host.endswith(".") or not all(LABEL_RE.fullmatch(x) for x in host.split(".")):
        return "--base-url has a malformed host name"
    if allow_private:
        return None
    flag = " (pass --allow-private-host if you mean it)"
    try:
        ipaddress.ip_address(host)
        return "--base-url is a literal IP address%s" % flag
    except ValueError:
        pass
    if "." not in host:
        return "--base-url host %s is a single-label or local name%s" % (host, flag)
    if any(host.endswith(s) for s in PRIVATE_SUFFIXES):
        return "--base-url host %s is a local or internal name%s" % (host, flag)
    if not TLD_RE.fullmatch(host.rsplit(".", 1)[1]):
        return "--base-url host %s does not end in a name (it reads as an address)%s" % (host, flag)
    return None


def validate(a):
    """-> a list of plain-words problems with the arguments (nothing in them is secret)."""
    bad = []
    for k, v in sorted(vars(a).items()):
        if isinstance(v, str) and _has_control(v):
            bad.append("--%s holds a control character (a newline, escape or invisible mark)" % k.replace("_", "-"))
    if bad:
        return bad
    if not NAME_RE.fullmatch(a.name or ""):
        bad.append("--name is one lower-case word: letters, digits, . _ - (at most 40)")
    if not ZONE_RE.fullmatch(a.zone or ""):
        bad.append("--zone is one word: letters, digits, _ -")
    if not a.model or not TOKEN_RE.fullmatch(a.model):
        bad.append("--model is a model id with no spaces, e.g. <provider/model-id>")
    m = URL_RE.fullmatch(a.base_url or "")
    if not m:
        bad.append("--base-url must be an https address without /v1 (or a query)")
    else:
        why = host_problem(m.group("host").lower(), getattr(a, "allow_private_host", False))
        if why:
            bad.append(why)
    if a.provider is not None and not TOKEN_RE.fullmatch(a.provider):
        bad.append("--provider is a short label with no spaces")
    if a.rate is not None and not RATE_RE.fullmatch(a.rate):
        bad.append("--rate is a number of dollars per million tokens")
    if a.secret_name is not None and a.secret_name != "llm-key-%s" % a.name:
        bad.append("--secret-name: the key's store name is always llm-key-%s (this script never uses another "
                   "stored credential)" % a.name)
    hf_repo = getattr(a, "hf_repo", None)
    if hf_repo is not None and not HF_REPO_RE.fullmatch(hf_repo):
        bad.append("--hf-repo is the model's Hugging Face repo as OWNER/NAME (no address, no query)")
    origin = getattr(a, "origin", None)
    if origin is not None:
        import gt_farm_hfscan as HF
        if not HF.ORIGIN_RE.fullmatch(origin.strip().lower()):
            bad.append("--origin is the model's maker as one lower-case word from the first-party list (e.g. google)")
        elif hf_repo:
            bad.append("--origin and --hf-repo cannot both be given: a row with an hf_repo is open weights and the "
                       "Hugging Face scan applies; a first-party row names its maker and no repo")
    if not bad and not (os.path.isdir(a.vault)):
        bad.append("--vault %s is not a folder" % a.vault)
    if not bad and origin is not None:
        why = first_party_problem(a)
        if why:
            bad.append(why)
    if not bad:
        why = result_file_problem(getattr(a, "result_file", None), a.vault)
        if why:
            bad.append(why)
    return bad


def listed_maker(a):
    """-> the maker when --base-url is https on port 443 (or none) at a host on the owner's first-party list, else None.
    The same list and the same rule the send gate uses (gt_farm_hfscan.first_party_hosts)."""
    m = URL_RE.fullmatch(a.base_url or "")
    if not m or m.group("port") not in (None, "443"):
        return None
    import gt_farm_hfscan as HF
    return HF.first_party_hosts().get(m.group("host").lower()) or None      # the configured vault's list, never --vault's


def origin_of(a):
    """The --origin value as the row stores it (lower-case), or ""."""
    return (getattr(a, "origin", None) or "").strip().lower()


def first_party_problem(a):
    """-> None, or why `--origin MAKER` is refused: the claim is rechecked against the owner's list, never taken from
    the caller (design 26 P3): the --base-url host must be https port 443 and one of THAT maker's listed hosts."""
    import gt_farm_hfscan as HF
    maker = listed_maker(a)
    if maker and HF.maker_id(maker) == origin_of(a):
        return None
    host = host_of(a.base_url) or "--base-url"
    if maker:
        return ("--origin %s: %s is %s's host on the first-party list, not %s's, so the row cannot claim it"
                % (origin_of(a), host, maker, origin_of(a)))
    return ("--origin %s: %s is not one of %s's hosts on the first-party list (the configured vault's first-party-hosts.tsv, "
            "else the shipped list) on https port 443, so the row cannot claim it; give --hf-repo instead"
            % (origin_of(a), host, origin_of(a)))


def provider_label(a):
    if a.provider:
        return a.provider
    host = host_of(a.base_url)
    parts = host.split(".")
    return (parts[-2] if len(parts) >= 2 else host).lower()


def connection_id(a):
    return "%s@%s" % (a.name, a.zone)


def secret_name(a):
    return "llm-key-%s" % a.name


# ---------------------------------------------------------------------------------------- terminal

def has_terminal():
    """True when stdin and stdout are a person's terminal. Fails closed: if gt's terminal helper cannot be
    found, a plain isatty() on both streams decides (never 'yes' by default)."""
    try:
        d = fs.core_scripts_dir()
        if d and d not in sys.path:
            sys.path.append(d)
        import gt_tty
        return bool(gt_tty.has_terminal(sys.stdin) and gt_tty.has_terminal(sys.stdout))
    except Exception:                                    # noqa: BLE001 -- unknown means ask the OS
        try:
            return bool(sys.stdin.isatty() and sys.stdout.isatty())
        except (AttributeError, OSError, ValueError):
            return False


def typed_challenge(reason, tty=None, code=None):
    """-> None when the person at the terminal typed back the code shown there, else the refusal text.
    COPIED from gt-lotr 0.5.1 lotr.py `_typed_challenge` (itself copied from gt_grant.py): the farm must not
    import LOTR's command line. isatty() alone is satisfied by `script -q /dev/null ...`; the code is shown on,
    and read from, the terminal itself (/dev/tty), so a bare wrapper that cannot read its own output fails.
    LIMIT: a program that drives a pseudo-terminal and answers can still pass. `tty` (tests) is an object with
    read(n) and write(bytes)."""
    import secrets
    code = code or "%04d" % secrets.randbelow(10000)
    own = None
    if tty is None:
        try:
            if os.name == "nt":
                raise OSError("no /dev/tty")
            own = tty = open("/dev/tty", "r+b", buffering=0)
        except OSError:
            return "refused: this needs a terminal it can show a code on; run it in your own terminal."
    try:
        tty.write(("\n%s\nType %s to confirm (anything else cancels): " % (reason, code)).encode())
        buf = b""
        while b"\n" not in buf:
            chunk = tty.read(64)
            if not chunk:
                break
            buf += chunk
    finally:
        if own is not None:
            own.close()
    return None if buf.decode("utf-8", "replace").strip() == code else \
        "refused: the code did not match; nothing changed."


# ------------------------------------------------------------------------------------------- lotr

def lotr_command():
    """-> [python, lotr.py] or None. The installed gt-lotr, as the farm finds it."""
    d = fs._lotr_scripts()
    path = os.path.join(d, "lotr.py") if d else ""
    return [sys.executable, path] if path and os.path.isfile(path) else None


def run_lotr(lotr, args):
    """Run a lotr command with its output captured -> (returncode, parsed JSON or None, text). No key is ever
    passed here: this is for commands that take none."""
    p = subprocess.run(lotr + ["--json"] + list(args), capture_output=True, text=True)
    text = (p.stdout or "") + (p.stderr or "")
    try:
        data = json.loads(p.stdout)
    except (ValueError, TypeError):
        data = None
    return p.returncode, data, text


def error_of(data, text):
    err = (data or {}).get("error") if isinstance(data, dict) else None
    if isinstance(err, dict):
        return err.get("code") or "error", err.get("message") or "", list(err.get("hints") or [])
    return "error", (text or "").strip()[-300:], []


def run_lotr_with_terminal(lotr, args):
    """Hand the terminal to lotr (stdin, stdout and stderr are inherited): the person types the key to LOTR's
    own hidden prompt. Nothing is captured, so this script cannot see it."""
    return subprocess.run(lotr + list(args)).returncode


def secret_present(lotr, ref):
    rc, data, _ = run_lotr(lotr, ["secret", "check", ref])
    return rc == 0 and isinstance(data, dict) and bool(data.get("present"))


def lotr_registry_path():
    """LOTR's registry for the home `lotr add-http` (run without --home/--zone, from this closed process) writes to:
    ~/.config/gt-lotr/personal (lotrlib.util.lotr_home with no LOTR_HOME)."""
    return os.path.join(os.path.expanduser("~"), ".config", "gt-lotr", "personal", "registry.json")


def existing_connection(lotr, cid):
    """-> ({"base_url", "token_ref"}, None) for an existing connection, or (None, why it cannot be read).
    base_url comes from `lotr connections` (LOTR's own view); no lotr command shows a token_ref, so that one
    comes from LOTR's registry file (a reference such as store:NAME, never a value). Both must be readable."""
    rc, data, text = run_lotr(lotr, ["connections"])
    conns = data.get("connections") if isinstance(data, dict) else None
    if rc != 0 or not isinstance(conns, list):
        return None, "lotr connections did not answer (%s)" % error_of(data, text)[1][:200]
    row = next((c for c in conns if isinstance(c, dict) and c.get("id") == cid), None)
    if row is None:
        return None, "lotr connections does not list %s" % cid
    try:
        with open(lotr_registry_path(), encoding="utf-8") as fh:
            reg = json.load(fh)
        entry = next(c for c in reg.get("connections") or [] if isinstance(c, dict) and c.get("id") == cid)
        ref = (entry.get("auth") or {}).get("token_ref")
    except (OSError, ValueError, StopIteration, AttributeError) as e:
        return None, "LOTR's registry %s could not be read for %s (%s)" % (lotr_registry_path(), cid,
                                                                           type(e).__name__)
    return {"base_url": row.get("base_url"), "token_ref": ref}, None


# --------------------------------------------------------------------------------------- table row

def _cells(line):
    """The cells of one table line. An escaped pipe (`\\|`) is text inside a cell, not a separator, and is kept
    as written so a row the script does not own round-trips unchanged."""
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    return [c.strip() for c in re.split(r"(?<!\\)\|", s)]


def _key(c):
    return re.sub(r"[\s-]+", "_", c.strip("*` ").lower())


def locate_table(text):
    """-> (header_idx, keys, [(line_idx, cells)], last_idx) for the first Markdown table with a `name` column,
    or None. The same rule as the farm's reader: the table ends at the first line that does not start with |."""
    lines = text.split("\n")
    header = None
    rows = []
    for i, line in enumerate(lines):
        s = line.strip()
        if not s.startswith("|"):
            if header is not None and rows:
                break
            header = None
            continue
        cells = _cells(s)
        if header is None:
            keys = [_key(c) for c in cells]
            if "name" in keys:
                header = (i, keys)
            continue
        if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
            continue
        rows.append((i, cells))
    if header is None:
        return None
    last = rows[-1][0] if rows else header[0] + 1
    return header[0], header[1], rows, last


def row_values(a):
    """The cells this script owns. `origin` is always owned (blank unless --origin MAKER was given and rechecked), so a
    re-run never keeps a stale first-party claim; hf_repo and the rate only when given (a person's value stays)."""
    vals = {"name": a.name, "transport": "lotr", "connection": connection_id(a), "op": op_of(a), "model": a.model,
            "provider": provider_label(a), "tier": "remote", "trust": "read-only", "origin": origin_of(a)}
    if a.rate is not None:
        vals["reference_rate_per_mtok"] = str(a.rate)
    if getattr(a, "hf_repo", None):
        vals["hf_repo"] = a.hf_repo
    return vals


def op_of(a):
    """The row's LOTR operation: POST and the chosen chat path (default the OpenAI layout's)."""
    path = getattr(a, "chat_path", None) or CHAT_PATHS[0]
    return "POST " + (path if path in CHAT_PATHS else CHAT_PATHS[0])


def health_args(a):
    """LOTR's keyless health check GETs base_url + a path. The template's /v1/models is right for a base without
    /v1; under a base that already carries its version (Google's .../v1beta/openai, chat path /chat/completions)
    the models list is /models."""
    return [] if op_of(a).split(" ", 1)[1] == CHAT_PATHS[0] else ["--health", "GET /models"]


def chat_url(a):
    """The address a chat request reaches: LOTR's composition, base_url + the op's path (no / doubled)."""
    return (a.base_url or "").rstrip("/") + op_of(a).split(" ", 1)[1]


def required_columns(a):
    """REQUIRED_COLUMNS, plus origin and hf_repo when this run writes them (a table without the column would drop the
    value silently)."""
    return REQUIRED_COLUMNS + (("origin",) if getattr(a, "origin", None) else ()) + \
        (("hf_repo",) if getattr(a, "hf_repo", None) else ())


def edit_table(text, a):
    """-> (new_text, action, problem). action is 'added', 'updated' or 'unchanged'; problem is a plain-words
    reason the table cannot take the row (and new_text is then None)."""
    loc = locate_table(text)
    if loc is None:
        return None, None, "the service table has no Markdown table with a `name` column"
    hdr_idx, keys, rows, last = loc
    missing = [k for k in required_columns(a) if k not in keys]
    if missing:
        return None, None, ("the service table has no %s column: add %s to its header row (and a blank cell to "
                            "each row) and run this again" % ("/".join("`%s`" % m for m in missing),
                                                              "it" if len(missing) == 1 else "them"))
    vals = row_values(a)
    cells = [vals.get(k, "") for k in keys]
    new_line = "| " + " | ".join(cells) + " |"
    lines = text.split("\n")
    name_at = keys.index("name")
    for i, cs in rows:
        if len(cs) > name_at and cs[name_at].strip("` ") == a.name:
            # keep columns this script does not own (pool, notes ...) as the person set them; `local` is always
            # cleared, because a hosted row that says `local: yes` would be routed as a home engine
            old = dict(zip(keys, cs))
            merged = [vals[k] if k in vals else "" if k in OWNED_EMPTY else old.get(k, "") for k in keys]
            if [old.get(k, "") for k in keys] == merged and len(cs) == len(keys):
                return text, "unchanged", None
            lines[i] = "| " + " | ".join(merged) + " |"
            return "\n".join(lines), "updated", None
    lines.insert(last + 1, new_line)
    return "\n".join(lines), "added", None


class Changed(Exception):
    """The service table changed on disk after this script read it."""


def _read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def queue_status(vault):
    """-> (names of the queued request files, requests waiting in the sandbox inbox), or None when the broker does not
    answer in its JSON shape (`gt_broker.py status --json`; read-only)."""
    b = os.path.join(hooks_dir(), "gt_broker.py")
    p = subprocess.run([sys.executable, b, "status", "--vault", vault, "--json"], capture_output=True, text=True)
    try:
        d = json.loads(p.stdout)
    except (ValueError, TypeError):
        return None
    files = d.get("files") if isinstance(d, dict) else None
    inbox = d.get("inbox") if isinstance(d, dict) else None
    if p.returncode != 0 or not isinstance(files, list) or isinstance(inbox, bool) or not isinstance(inbox, int):
        return None
    return [str(f) for f in files], inbox


def _withdraw(dest, req_id):
    """Remove this script's own queued request file (and nothing else) -> True when it is gone."""
    if not dest or not req_id or os.path.basename(dest) != req_id + ".json":
        return False
    try:
        os.remove(dest)
        return True
    except OSError:
        return not os.path.exists(dest)


def table_write(vault, services, text, base_text=None):
    """Replace the SERVICE TABLE with `text` through gt_farm_table_write -> (ok, code, message). Never through the vault
    write queue, which refuses the table (a row names the key a request is signed with). Written only with a person at
    a terminal: the exact before/after rows are shown, the typed code and gt unlock confirm, the old file is kept as a
    dated 0600 backup, the new one is written atomically. Raises Changed when the file differs from `base_text` (what
    was edited), or changed while the person confirmed. Codes: no-person, not-confirmed, link-refused, outside-vault,
    unreadable, write-failed, table-problem (a change too large to be a row edit)."""
    import gt_farm_table_write as TW
    ok, code, msg = TW.write_table(vault, services, text, base_text=base_text)
    if code == TW.TABLE_CHANGED:
        raise Changed()
    if ok:
        return True, "", msg
    return False, ("table-problem" if code == TW.TOO_LARGE else code), msg


def queue_write(vault, rel, text, services=None, base_text=None):
    """Replace a vault file for a caller that cannot tell a service table from other files (gt_farm_agent_setup writes
    the table and farm-share.tsv through here) -> (ok, code, message). The farm service table, and anything the queue
    would refuse as it (gt_farm_table_write.is_service_table), goes to table_write: the queue refuses it. Anything else
    is replaced through the vault write queue and ONLY that request is drained:

    The broker drains the whole queue, so (design 26 C8: consent covers exactly what was named) the queue must hold
    nothing else: before queuing, any queued or inboxed request refuses the write (code queue-busy); after queuing,
    the queue must be exactly this request, or it is withdrawn and the write refused. With `services` and
    `base_text`, the file is read again immediately before queuing and Changed is raised if it differs from what
    was edited (the queue records the file's hash at enqueue time, so a change before then would otherwise be
    overwritten without a conflict). LIMIT: a request queued in the instant between the last check and the drain
    is applied by that drain (the broker has no single-request drain)."""
    import gt_farm_table_write as TW
    if TW.is_service_table(vault, rel):
        return table_write(vault, os.path.join(vault, rel), text, base_text=base_text)
    q = os.path.join(hooks_dir(), "gt_write_queue.py")
    b = os.path.join(hooks_dir(), "gt_broker.py")
    if not (os.path.isfile(q) and os.path.isfile(b)):
        return False, "queue-missing", "gt's write queue was not found in %s" % hooks_dir()
    st = queue_status(vault)
    if st is None:
        return False, "queue-missing", "the write queue's status could not be read, so nothing was queued"
    files, inbox = st
    if files or inbox:
        return False, "queue-busy", ("%d other write(s) are waiting in the vault write queue, and applying this row "
                                     "would apply them too, so nothing was queued. Let them drain (gt_broker.py "
                                     "drain) and run this again" % (len(files) + inbox))
    tmp = tempfile.mkdtemp(prefix="gt-hosted-")
    try:
        f = os.path.join(tmp, "services.md")
        with open(f, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        if services is not None and _read(services) != base_text:
            raise Changed()
        p = subprocess.run([sys.executable, q, "--vault", vault, "--path", rel, "--op", "replace-file",
                            "--content-file", f, "--hint", "hosted engine row", "--json"], capture_output=True,
                           text=True)
        if p.returncode != 0:
            return False, "queue-refused", "the write queue refused: " + (p.stdout + p.stderr).strip()[-300:]
        try:
            out = json.loads(p.stdout)
            req_id, dest = str(out["id"]), str(out["queued"])
        except (ValueError, TypeError, KeyError):
            return False, "queue-refused", ("the write queue did not name the request it queued, so it was not "
                                            "applied here (the next drain applies it)")
        st = queue_status(vault)
        if out.get("inbox") or st is None or st != ([req_id + ".json"], 0):
            gone = _withdraw(dest, req_id)
            return False, "queue-busy", ("another write reached the vault write queue while this row was queued, so "
                                         "nothing was applied and %s" % (
                                             "this row's request was withdrawn" if gone else
                                             "this row's request could NOT be withdrawn (%s): the next drain applies "
                                             "it" % dest))
        d = subprocess.run([sys.executable, b, "drain", "--vault", vault], capture_output=True, text=True)
        if d.returncode != 0:
            return False, "queue-refused", "the queue did not drain: " + (d.stdout + d.stderr).strip()[-300:]
        return True, "", (d.stdout.strip().splitlines() or ["queued"])[-1]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def row_state(services, name):
    """-> ('absent'|'bad'|'ok', why). 'ok' means the row parses and builds an engine."""
    try:
        rows = fs._parse_table(services)
    except SystemExit as e:
        return "bad", str(e)
    row = next((r for r in rows if r.get("name") == name), None)
    if row is None:
        return "absent", ""
    try:
        eng = fs.engine_from_row(row)
    except SystemExit as e:
        return "bad", str(e)
    if eng.get("transport") != "lotr":
        return "bad", "the row's transport is %r, not lotr" % eng.get("transport")
    return "ok", ""


def row_matches(services, a):
    """True when the table on disk has the `a.name` row with exactly the values this script writes (the cells
    in MATCHED, and the rate when one was given), so an older row left by a held write is not taken as ours."""
    try:
        rows = fs._parse_table(services)
    except SystemExit:
        return False
    row = next((r for r in rows if r.get("name") == a.name), None)
    if row is None:
        return False
    want = row_values(a)
    rate = "reference_rate_per_mtok"
    keys = MATCHED + ((rate,) if rate in want and rate in row else ()) + \
        tuple(k for k in ("origin", "hf_repo") if want.get(k))
    return all((row.get(k) or ("" if k in row else READ_DEFAULTS.get(k, ""))) == want[k] for k in keys)


# ------------------------------------------------------------------------------------------- steps

def step_secret(a, lotr, ref, name):
    if not a.replace_key and secret_present(lotr, ref):
        say("secret", "skipped", "%s already holds a value (pass --replace-key to type a new one)" % ref)
        mark("secret", "skipped", "already-stored")
        return True
    args = ["secret", "put", name] + (["--force"] if a.replace_key else [])
    say("secret", "next", "LOTR will now ask for the key. It is not shown, and this script never sees it.")
    rc = run_lotr_with_terminal(lotr, args)
    if rc != 0:
        say("secret", "failed", "nothing was stored. To try again: lotr secret put %s%s"
            % (name, " --force" if a.replace_key else ""))
        mark("secret", "failed", "not-stored")
        return False
    say("secret", "done", "the key is stored as %s (typed at LOTR's own prompt)" % ref)
    mark("secret", "done", "stored")
    return True


def step_connection(a, lotr, ref):
    cid = connection_id(a)
    args = ["add-http", cid, "--from-template", TEMPLATE, "--base-url", a.base_url, "--token-ref", ref] + health_args(a)
    rc, data, text = run_lotr(lotr, args)
    if rc == 0 and isinstance(data, dict) and data.get("ok", True):
        say("connection", "done", "%s added from the %s template" % (cid, TEMPLATE))
        mark("connection", "done", "added")
        return True
    code, msg, hints = error_of(data, text)
    if code == "duplicate_connection":
        # anything that can run lotr can make a connection, so an existing one is used only when it sends the
        # key this script stores to the host the person asked for, and a re-run with a new address is not lost
        have, why = existing_connection(lotr, cid)
        wanted = "base_url %s, token_ref %s" % (a.base_url, ref)
        if have is None:
            say("connection", "failed", "%s already exists but could not be compared with what you asked for "
                "(%s). Asked for: %s. Check it with: lotr connections" % (cid, why, wanted))
            mark("connection", "failed", "exists-unreadable")
            return False
        found = "base_url %s, token_ref %s" % (have.get("base_url"), have.get("token_ref"))
        if have.get("base_url") != a.base_url or have.get("token_ref") != ref:
            say("connection", "failed", "%s already exists and does NOT match. It has: %s. You asked for: %s. "
                "Nothing was sent and no key was used. If the existing one is not yours or is out of date, remove "
                "its entry from LOTR's registry (%s) and run this again" % (cid, found, wanted,
                                                                         lotr_registry_path()))
            mark("connection", "failed", "exists-different")
            return False
        say("connection", "skipped", "%s already exists with the same %s, so it is not added again"
            % (cid, found))
        mark("connection", "skipped", "exists-same")
        return True
    say("connection", "failed", "%s: %s. To resume: lotr add-http %s --from-template %s --base-url %s "
        "--token-ref %s%s" % (code, msg, cid, TEMPLATE, a.base_url, ref,
                              ("  (" + "; ".join(hints[:2]) + ")") if hints else ""))
    mark("connection", "failed", "lotr-error")
    return False


def pinned_maker(a):
    """-> the maker when the connection's host, as LOTR's registry pins it, is one of the --origin maker's listed hosts
    (the check the send gate makes, gt_farm_hfscan.first_party for a lotr row), else None."""
    import gt_farm_hfscan as HF
    return HF.first_party({"origin": origin_of(a), "transport": "lotr", "connection": connection_id(a),
                           "local": False, "hf_repo": ""})


def local_claim_lines(text):
    """-> the plain-words error for each table row that says `local: yes` on an address that is not on this machine
    (a company domain, a private or ULA IPv6 address, a public host). Display only; [] when none or unreadable."""
    out = []
    loc = locate_table(text)
    if loc is None:
        return out
    try:
        import gt_farm_egress as EG
        for _i, cs in loc[2]:
            why = EG.local_claim_problem(dict(zip(loc[1], (c.strip("` ") for c in cs))))
            if why:
                out.append(why)
    except Exception:                           # noqa: BLE001 -- display only: never stops the setup
        return out
    return out


def step_row(a):
    services = os.path.abspath(os.path.expanduser(a.services))
    vault = os.path.abspath(os.path.expanduser(a.vault))
    rel = os.path.relpath(services, vault).replace(os.sep, "/")
    if rel.startswith("..") or os.path.isabs(rel):
        say("row", "failed", "the service table must be inside the vault %s (it is %s)" % (vault, services))
        mark("row", "failed", "outside-vault")
        return False
    if origin_of(a) and not pinned_maker(a):
        say("row", "failed", "--origin %s, but the host LOTR's registry pins for %s is not one of %s's listed hosts "
            "(or the registry could not be read: %s), so no row claiming it is written. Check it with: lotr "
            "connections" % (origin_of(a), connection_id(a), origin_of(a), lotr_registry_path()))
        mark("row", "failed", "origin-unpinned")
        return False
    try:
        text = _read(services)
    except OSError as e:
        say("row", "failed", "cannot read the service table: %s" % e)
        mark("row", "failed", "unreadable")
        return False
    for why in local_claim_lines(text):         # an error line per row marked local on an address that is not local
        say("row", "error", why)
    new, action, problem = edit_table(text, a)
    if problem:
        say("row", "failed", problem)
        mark("row", "failed", "table-problem")
        return False
    by_hand = "| " + " | ".join(row_values(a).get(k, "") for k in locate_table(text)[1]) + " |"
    if action == "unchanged":
        say("row", "skipped", "the %s row is already as it should be" % a.name)
    else:
        say("row", "note", "writing the service table directly, not through the vault write queue (which refuses it): "
            "you will be shown the exact change, then type the code gt shows and confirm with gt unlock; the old "
            "file is kept as a backup")
        try:
            ok, code, msg = table_write(vault, services, new, base_text=text)
        except Changed:
            say("row", "failed", "the service table changed while this ran, so nothing was written (your edit "
                "stays). Run this again, or add this row by hand: " + by_hand)
            mark("row", "failed", "table-changed")
            return False
        except OSError as e:
            ok, code, msg = False, "unreadable", "the service table could not be read again (%s)" % e
        if not ok:
            import gt_farm_table_write as TW
            if code == "no-person":
                msg = TW.no_person_words(TW.script_command(os.path.abspath(__file__), INVOCATION))
            say("row", "failed", msg + ". Your service table was not changed. Add this row by hand: " + by_hand)
            mark("row", "failed", code if code in STEP_CODES["row"] else "table-problem")
            return False
    state, why = row_state(services, a.name)
    if state == "ok" and not row_matches(services, a):
        say("row", "failed", "the write was held as a conflict or otherwise not applied (see the #conflict task "
            "and spool/broker/conflicts in the vault): the table on disk does not have this row as asked. "
            "Add it by hand: " + by_hand)
        mark("row", "failed", "held-conflict")
        return False
    if state != "ok":
        say("row", "failed", "the row does not read back as a usable engine: %s" % (why or "it is missing"))
        mark("row", "failed", "not-usable")
        return False
    if action != "unchanged":
        say("row", "done", "the %s row was %s in %s (read-only: results are held for your review until you set "
            "`trust: autonomous`)" % (a.name, action, rel))
        mark("row", "done", action)
    else:
        mark("row", "skipped", "unchanged")
    if origin_of(a) and kept_hf_repo(a):
        say("row", "note", "the row keeps its hf_repo %s, so it is NOT first-party: the Hugging Face scan applies. Empty "
            "its hf_repo cell yourself if the model is %s's own hosted one" % (kept_hf_repo(a), origin_of(a)))
    return True


def confirm(question):
    try:
        return input(question + " [y/N] ").strip().lower() in ("y", "yes")
    except (EOFError, OSError):
        return False


def check_code(text):
    """-> the fixed code for a failed check send (the send's own words stay on the terminal)."""
    if re.search(r"\bnot sent\b|\bREFUSED\b", text):
        return "refused-unsent"
    if re.search(r"http_401|\b401\b|unauthori[sz]ed|invalid[ _-]api[ _-]key", text, re.I):
        return "key-refused"
    if re.search(r"gateway|app-connect|enrol|socket", text, re.I):
        return "gateway-not-enrolled"
    return "send-failed"


def stamp_check_packet(a, packet):
    """Copy the shipped check packet to `packet` and stamp the copy with the shipped file as its source
    (`gt_farm_send.py level PACKET --source FILE`) -> the level the gate gives it now ('' when it could not be read).
    The stamp lowers nothing by itself: at release the gate re-classes the source and proves every line."""
    try:
        shutil.copyfile(CHECK_PACKET_FILE, packet)
    except OSError:
        return ""
    p = subprocess.run([sys.executable, os.path.join(HERE, "gt_farm_send.py"), "level", packet, "--source",
                        CHECK_PACKET_FILE, "--vault", os.path.abspath(os.path.expanduser(a.vault)), "--json"],
                       capture_output=True, text=True)
    try:
        lvl = json.loads(p.stdout).get("level") if p.returncode == 0 else ""
    except (ValueError, TypeError, AttributeError):
        lvl = ""
    return lvl if isinstance(lvl, str) else ""


def step_check(a):
    if a.no_send:
        say("check", "skipped", "no check packet (--no-send)")
        mark("check", "skipped", "no-send")
        return True
    if not a.yes and not confirm("Send ONE tiny public check packet through %s now? It costs a fraction of a cent"
                                 % a.name):
        say("check", "skipped", "not sent. Later: gt_farm_send.py send --service %s PACKET" % a.name)
        mark("check", "skipped", "declined")
        return True
    # a folder of our own (mkdtemp: mode 700, a fresh name), so no planted file or symlink is ever written through;
    # on success it is kept with only the result in it, and the message names that file
    tmp = tempfile.mkdtemp(prefix="gt-hosted-check-")
    keep = False
    try:
        packet = os.path.join(tmp, "check.md")
        lvl = stamp_check_packet(a, packet)
        if lvl not in PUBLIC_LEVELS:
            say("check", "failed", "the check packet could not be classed public (level %s), so nothing was sent. "
                "Check the shipped file %s and run: gt_farm_send.py level PACKET --source %s"
                % (lvl or "unknown", CHECK_PACKET_FILE, CHECK_PACKET_FILE))
            mark("check", "failed", "not-stamped")
            return False
        out = os.path.join(tmp, "check-result.md")
        p = subprocess.run([sys.executable, os.path.join(HERE, "gt_farm_send.py"), "send", "--service", a.name,
                            "--services", os.path.abspath(os.path.expanduser(a.services)), "--vault",
                            os.path.abspath(os.path.expanduser(a.vault)), "--max-tokens", "800", "--out", out,
                            packet], capture_output=True, text=True)
        text = (p.stdout + p.stderr).strip()
        tail = "\n".join(text.splitlines()[-6:])
        if p.returncode == 0:
            keep = os.path.isfile(out)
            if keep:
                os.chmod(out, 0o600)
                os.remove(packet)
            say("check", "done", "the engine answered and the contract held. Result file (held for review, "
                "outside the vault): %s\n%s" % (out if keep else "(none was written)", tail))
            mark("check", "done", "answered")
            return True
        hint = ""
        if re.search(r"gateway|app-connect|enrol|socket", text, re.I):
            hint = " If the gateway is not enrolled for the farm, run once: lotr app-connect"
        say("check", "failed", "the send did not succeed (exit %d).%s\n%s" % (p.returncode, hint, tail))
        mark("check", "failed", check_code(text))
        return False
    finally:
        if not keep:
            shutil.rmtree(tmp, ignore_errors=True)


# ------------------------------------------------------------------------------- security (design 21 piece 7)
# What the person reads before a key is stored: the hosted_gate profile in force, the sandbox alert, and where the key
# will live, ranked best first, with a plain file named as the weakest case. Words only: nothing here decides or gates.
KEY_PLACES = ("Where a remote engine's key can live, best first: (1) a LOTR hub on another machine (a steered session "
              "here cannot reach it); (2) the LOTR gateway's own store on this machine, or the farm broker's keys "
              "folder (~/.claude/golden-thread/farm/keys), either one behind sandbox mode's read-deny; (3) a plain "
              "file with neither, the weakest case: any process running as you, a steered Claude session included, "
              "can read it.")
WINDOWS_LINE = "Native Windows has no OS sandbox, so the strict profile needs WSL2 there."


def _json_file(path):
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def lotr_store_dir():
    """LOTR's store: folder ($LOTR_STORE_DIR, else ~/.secrets), as gt_sandbox.lotr_store finds it."""
    env = os.environ.get("LOTR_STORE_DIR")
    return os.path.abspath(os.path.expanduser(env)) if env else os.path.join(os.path.expanduser("~"), ".secrets")


def lotr_mode():
    """The mode of this machine's LOTR home (local, hub or client), from its gateway.json; "" when unknown."""
    home = os.environ.get("LOTR_HOME") or os.path.join(os.path.expanduser("~"), ".config", "gt-lotr", "personal")
    return str(_json_file(os.path.join(os.path.expanduser(home), "gateway.json")).get("mode") or "").strip().lower()


def security_lines(a):
    """-> the lines the wizard shows about the gate profile and where this engine's key will live."""
    cfg = _json_file(os.path.join(os.path.expanduser("~"), ".claude", "vault-config.json"))
    try:
        import gt_farm_hostgate as HG
        prof = HG.profile(cfg)
    except Exception:                                   # noqa: BLE001 -- words only: say the stricter one
        prof = "strict"
    sandbox_on = str(cfg.get("sandbox_mode") or "").strip().lower() == "on"
    out = []
    if prof == "strict":
        out.append("hosted_gate is strict: this engine is used only while sandbox mode, the keys-folder read-deny and "
                   "the other hosted preconditions hold (gt_doctor.py --only hosted-p4 shows them).")
    elif sandbox_on:
        out.append("hosted_gate is standard (the default) and sandbox mode is on: the strongest setting on this "
                   "machine.")
    else:
        out.append("hosted_gate is standard (the default). For the strongest setting, turn sandbox mode on: "
                   "gt_settings.py set sandbox_mode on. Remote engines work without it.")
    out.append(WINDOWS_LINE)
    ref = "store:" + secret_name(a)
    if lotr_mode() == "client":
        out.append("Where the key will live: this machine's LOTR is a client of a hub, so add the engine on the hub "
                   "instead; the key then lives on that machine, the strongest place.")
    elif sandbox_on:
        out.append("Where the key will live: in the LOTR gateway's own store on this machine (%s, a file in %s). "
                   "Sandbox mode read-denies that folder to Claude's shell and file tools." % (ref, lotr_store_dir()))
    else:
        out.append("Where the key will live: in the LOTR gateway's own store on this machine (%s, a file in %s). "
                   "With sandbox mode off nothing read-denies it, so this is the weakest case: a plain file a "
                   "steered Claude session can read. Turn sandbox mode on, or keep the key on a LOTR hub on "
                   "another machine." % (ref, lotr_store_dir()))
    out.append(KEY_PLACES)
    return out


def say_security(a):
    for line in security_lines(a):
        say("security", "note", line)


# --------------------------------------------------------------------------------------------- modes

def plan_lines(a):
    ref = "store:" + secret_name(a)
    vals = row_values(a)
    return [
        "secret      lotr secret put %s   (typed by you at LOTR's hidden prompt)" % secret_name(a),
        "connection  lotr add-http %s --from-template %s --base-url %s --token-ref %s%s"
        % (connection_id(a), TEMPLATE, a.base_url, ref, "".join(" " + x if " " not in x else ' "%s"' % x
                                                                for x in health_args(a))),
        "row         in %s: %s" % (a.services, " | ".join("%s=%s" % (k, v) for k, v in vals.items())),
        "chat        requests go to %s" % chat_url(a),
        "check       one public packet through the row (asks first)",
        "scan        %s" % scan_plan(a),
        "the key will be sent as a bearer token to %s (https); a real run asks you to type a code first"
        % host_of(a.base_url),
    ]


def kept_hf_repo(a):
    """-> the hf_repo the row will still hold after this run: --hf-repo when given, else the existing row's own value
    (row_values does not own the column, so a re-run keeps a person's hf_repo), else ""."""
    if getattr(a, "hf_repo", None):
        return a.hf_repo
    try:
        loc = locate_table(_read(os.path.abspath(os.path.expanduser(a.services))))
    except (OSError, TypeError):
        return ""
    if loc is None or "hf_repo" not in loc[1]:
        return ""
    keys = loc[1]
    for _i, cs in loc[2]:
        row = dict(zip(keys, (c.strip("` ") for c in cs)))
        if row.get("name") == a.name:
            return row.get("hf_repo") or ""
    return ""


def scan_plan(a):
    """One line: how the Hugging Face gate will treat the row as it will be after this run (the send gate decides; this
    only says it ahead). An --origin re-run over a row that keeps its hf_repo is NOT first-party (gt_farm_hfscan._claim:
    a row with an hf_repo is open weights), and the line says so rather than drop the person's value."""
    kept = kept_hf_repo(a)
    if origin_of(a) and kept:
        return ("hf_repo %s stays on the row (this script never clears it), so it is open weights and its Hugging Face "
                "scan must be clean before anything is sent; --origin gives first-party only once the row's hf_repo "
                "cell is empty" % kept)
    if origin_of(a):
        return ("first-party (provenance only, no file scan): %s's own model, once LOTR's registry pins %s for %s"
                % (listed_maker(a), host_of(a.base_url), connection_id(a)))
    if kept:
        return "hf_repo %s: its Hugging Face scan must be clean before anything is sent" % kept
    return "no hf_repo and no origin: every send is refused until the row names a repo with a clean scan"


def do_check(a, lotr):
    ref = "store:" + secret_name(a)
    services = os.path.abspath(os.path.expanduser(a.services))
    nxt = None
    if lotr is None:
        say("lotr", "failed", "gt-lotr was not found; install the gt-lotr module")
        return 1
    say("lotr", "done", "gt-lotr found")
    if secret_present(lotr, ref):
        say("secret", "done", "%s holds a value (not read)" % ref)
    else:
        say("secret", "failed", "%s holds no value" % ref)
        nxt = nxt or "lotr secret put %s" % secret_name(a)
    rc, data, text = run_lotr(lotr, ["status"])
    conns = data.get("connections") if isinstance(data, dict) else None
    ids = [c.get("id") for c in conns if isinstance(c, dict)] if isinstance(conns, list) else []
    if rc == 0 and connection_id(a) in ids:                     # the exact id: ai@x never matches openai@x
        say("connection", "done", "%s is registered" % connection_id(a))
    else:
        say("connection", "failed", "%s is not registered" % connection_id(a))
        nxt = nxt or "this script without --check"
    if not os.path.isfile(services):
        say("row", "failed", "the service table %s does not exist" % services)
        nxt = nxt or "create the service table"
    else:
        state, why = row_state(services, a.name)
        if state == "ok":
            say("row", "done", "the %s row reads back as a usable lotr engine" % a.name)
        else:
            say("row", "failed", "the %s row is %s%s" % (a.name, "missing" if state == "absent" else "unusable",
                                                          (": " + why) if why else ""))
            nxt = nxt or "this script without --check"
    if nxt:
        say("next", "note", "run: %s" % nxt)
        return 1
    say("next", "note", "all in place. If a send fails with a gateway error, enrol the farm once: lotr app-connect")
    return 0


INVOCATION = []              # how this run was started: the command a no-person refusal hands back


def main(argv=None):
    global RESULT, INVOCATION
    INVOCATION = list(sys.argv[1:] if argv is None else argv)
    a = parse_args(INVOCATION)
    problems = validate(a)
    if problems:
        for p in problems:
            sys.stderr.write("refused: %s\n" % p)
        # the page still learns why, when the result file itself is usable (never which value was wrong)
        rf = a.result_file if a.result_file and not result_file_problem(a.result_file, a.vault) else None
        RESULT = Result(rf, a.name)
        RESULT.mark("args", "refused", "bad-arguments")
        RESULT.finish(2, "bad-arguments")
        return 2
    RESULT = Result(a.result_file, a.name)
    rc, code = run(a)
    RESULT.finish(rc, code)
    return rc


def run(a):
    """-> (exit code, overall result code or None to take the last step's)."""
    if a.dry_run:
        say("plan", "note", "a dry run: nothing is changed, nothing is sent, no key is asked for")
        for line in plan_lines(a):
            sys.stdout.write("  " + line + "\n")
        say_security(a)
        return 0, "dry-run"
    lotr = lotr_command()
    if a.check:
        say_security(a)
        rc = do_check(a, lotr)
        return rc, "checked" if rc == 0 else "incomplete"
    if not has_terminal():
        sys.stderr.write("refused: this asks for your API key at a hidden prompt, so it must run in YOUR OWN "
                         "terminal, not through Claude or a script. Open a terminal and run it there "
                         "(--check and --dry-run need no terminal).\n")
        mark("confirm", "refused", "no-terminal")
        return 2, "no-terminal"
    if lotr is None:
        say("lotr", "failed", "gt-lotr was not found; install the gt-lotr module (or set GT_LOTR_SCRIPTS)")
        mark("lotr", "failed", "lotr-missing")
        return 1, "lotr-missing"
    name, ref = secret_name(a), "store:" + secret_name(a)
    host = host_of(a.base_url)
    say_security(a)                  # design 21 piece 7: the profile, the sandbox alert, where the key will live
    # the person gate, before the first lotr call: isatty() alone is passed by `script -q /dev/null`, so the
    # person types back a code shown on the terminal itself. --yes never skips this.
    say("confirm", "next", "the key in %s will be sent as a bearer token to %s (https), through LOTR connection "
        "%s (%s). A key already stored there is used as it is." % (ref, host, connection_id(a), a.base_url))
    bad = typed_challenge("gt-farm: set up %s: the key in %s goes as a bearer token to %s (https)"
                          % (a.name, ref, host))
    if bad:
        sys.stderr.write("%s\n" % bad)
        mark("confirm", "refused", "code-mismatch")
        return 2, "code-mismatch"
    mark("confirm", "done", "code-matched")
    for step in (lambda: step_secret(a, lotr, ref, name), lambda: step_connection(a, lotr, ref),
                 lambda: step_row(a), lambda: step_check(a)):
        if not step():
            return 1, None
    say("done", "note", "set up. Results from this engine are held for your review (trust: read-only); to file them "
        "automatically set `trust: autonomous` on the row after calibrating it. The row's `agent` cell is blank (never "
        "probed); to use it as a code agent run: python3 gt_farm_calibrate.py %s --kind agent-code --set-agent --dry-run" % a.name)
    return 0, "set-up"


if __name__ == "__main__":
    sys.exit(main())
